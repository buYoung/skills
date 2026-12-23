"""Headless-only batch runner across multiple 3D assets: report, convert, or run a script with sharding.

Always run in a background Blender process (via run_in_blender.py or blender -b); refuses
foreground/live MCP sessions because loading files replaces the active .blend scene.
Preserves relative directory structure under --out/--save-to, detects actual target-volume case
sensitivity and Unicode NFC/NFD equivalence (macOS APFS/HFS+), verifies physical (st_dev, st_ino)
identities across all existing destinations and inputs to catch hard-linked aliases, isolates
multi-file sidecar exports (gltf, usd, and obj/fbx with path_mode=COPY/STRIP when processing >1
input) into per-asset subdirectories while keeping single-file conversions flat, and rejects any
collision or input overwrite across the full unsharded input list before sharding or writing.
glTF texture directories must stay inside the asset's own output directory; the exporter always
receives them relative to the output file, so the staging pass writes only into its own folder.
Sidecar exports are first written to a hidden staging folder beside the delivery (.batch_stage_*,
removed afterwards and never scanned) to learn the exact texture/buffer files; an existing file
with different bytes (a texture, or the asset's own .bin/.mtl companion) that another delivered
document under the output root still references is never overwritten (that asset is refused; a
non-copy OBJ is exported under hidden .batch_stage_* names in the delivery folder and installed
only after that check). References are resolved per document as the readers do: .gltf URIs, .mtl
texture statements (Blender 5.3's option arities, quote removal and fallbacks) and .obj mtllib
relative to their own file, .usd* via pxr, .fbx by file name. Exporter overrides that write one file
per frame, object or collection (or another format) are refused before any write. Hard-linked
outputs are detached so writes never reach another path's file.
Streams one @@JSON@@ record per processed file on CLI, followed by a summary record.
GLB/glTF and FBX conversion applies modifiers by default. When that drops a mesh's shape keys the export
still succeeds, and the file's record names the mesh, keys and applied modifiers under `warnings`.

Supported inputs: .blend .fbx .glb .gltf .obj .stl .ply .usd .usda .usdc .usdz .abc (folder, glob, or files)
Usage:
  python3 run_in_blender.py batch_process.py -- --in "assets/**/*.fbx" --op convert --to glb --out export/ [--include-lods|--no-include-lods] [--include-colliders|--no-include-colliders]
  python3 run_in_blender.py batch_process.py -- --in assets/ --op report
  python3 run_in_blender.py batch_process.py -- --in "src/*.blend" --op script --script qa_check.py --kwargs '{"profile":"game"}' [--save-to out/]
  parallel sharding: --shard 0/4, 1/4, 2/4, 3/4
"""
from __future__ import annotations

import argparse
import filecmp
import glob
import importlib.util
import json
import os
import re
import shutil
import sys
import tempfile
import time
import unicodedata
from collections.abc import Sequence
from urllib.parse import unquote

import bpy

sys.dont_write_bytecode = True  # before the first local import on a raw Blender -P invocation
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bpyx as bx  # noqa: E402

def _import_fbx(filepath: str):
    """Prefer Blender 5.x native C++ ufbx importer; fall back to legacy Python importer only if absent."""
    if "fbx_import" in dir(bpy.ops.wm):
        return bpy.ops.wm.fbx_import(filepath=filepath)
    return bpy.ops.import_scene.fbx(filepath=filepath)


IMPORTERS = {
    ".fbx": _import_fbx,
    ".glb": lambda p: bpy.ops.import_scene.gltf(filepath=p),
    ".gltf": lambda p: bpy.ops.import_scene.gltf(filepath=p),
    ".obj": lambda p: bpy.ops.wm.obj_import(filepath=p),
    ".stl": lambda p: bpy.ops.wm.stl_import(filepath=p),
    ".ply": lambda p: bpy.ops.wm.ply_import(filepath=p),
    ".abc": lambda p: bpy.ops.wm.alembic_import(filepath=p),
    ".usd": lambda p: bpy.ops.wm.usd_import(filepath=p),
    ".usda": lambda p: bpy.ops.wm.usd_import(filepath=p),
    ".usdc": lambda p: bpy.ops.wm.usd_import(filepath=p),
    ".usdz": lambda p: bpy.ops.wm.usd_import(filepath=p),
}

GLTF_GAME_DEFAULTS = {
    "export_apply": True,
    "use_renderable": True,
    "export_def_bones": True,
}
FBX_GAME_DEFAULTS = {
    "use_mesh_modifiers": True,
    "use_armature_deform_only": True,
    "add_leaf_bones": False,
    "mesh_smooth_type": "FACE",
    "colors_type": "LINEAR",
    "use_visible": True,
}

EXPORTERS = {
    "glb": lambda p, kw: bpy.ops.export_scene.gltf(
        filepath=p, **({"export_format": "GLB"} | GLTF_GAME_DEFAULTS | kw)
    ),
    "gltf": lambda p, kw: bpy.ops.export_scene.gltf(
        filepath=p, **({"export_format": "GLTF_SEPARATE", "export_texture_dir": ""} | GLTF_GAME_DEFAULTS | kw)
    ),
    "fbx": lambda p, kw: bpy.ops.export_scene.fbx(filepath=p, **(FBX_GAME_DEFAULTS | kw)),
    "obj": lambda p, kw: bpy.ops.wm.obj_export(filepath=p, **kw),
    "stl": lambda p, kw: bpy.ops.wm.stl_export(filepath=p, **kw),
    "usd": lambda p, kw: bpy.ops.wm.usd_export(filepath=p, **kw),
    "usdz": lambda p, kw: bpy.ops.wm.usd_export(filepath=p, **kw),
    "blend": lambda p, kw: bpy.ops.wm.save_as_mainfile(filepath=p, copy=True),
}

# Formats that always emit sibling texture/buffer sidecars (AtlasBC.png, .bin, textures/*).
SIDECAR_ISOLATED_FORMATS = {"gltf", "usd"}
COPY_PATH_MODES = {"COPY", "STRIP"}
# Delivered documents that may reference external texture/buffer files.
REFERENCE_DOC_EXTS = {".gltf", ".mtl", ".usd", ".usda", ".usdc", ".fbx"}
# Companion files are referenced only by their own kind of document (.gltf buffers, .obj mtllib).
COMPANION_REFERENCE_EXTS = {".bin": {".gltf"}, ".mtl": {".obj"}}
# Hidden staging folders created beside a delivery during one publish (never scanned as deliveries).
STAGE_PREFIX = ".batch_stage_"
# MTL statements that name a texture file (after options), relative to the .mtl's own directory: the ones
# Blender loads (map_*, bump, refl) plus the other map statements of the format (disp, decal, norm).
MTL_MAP_PREFIXES = ("map_", "bump", "disp", "decal", "refl", "norm")
# Texture options as Blender 5.3's MTL importer reads them: these take up to that many numbers (a token that
# is not a whole number is not consumed) ...
MTL_NUMERIC_OPTIONS = {b"-o": 3, b"-s": 3, b"-bm": 1}
# ... and these drop exactly that many tokens, whatever they are.
MTL_TOKEN_OPTIONS = {
    b"-mm": 2, b"-t": 3, b"-type": 1, b"-blendu": 1, b"-blendv": 1, b"-boost": 1, b"-cc": 1, b"-clamp": 1,
    b"-imfchan": 1, b"-texres": 1,
}
# A number token as Blender's float parser accepts it (after one optional leading '+').
MTL_NUMBER = re.compile(rb"-?(?:(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?|(?i:inf(?:inity)?|nan))")
# Exporter overrides that make one export call write other files than the planned output (one file per
# frame, object or collection, or another file format); a publish can neither check nor roll those back.
MULTI_FILE_OVERRIDES = {
    "obj": ("export_animation",),
    "stl": ("use_batch",),
    "fbx": ("batch_mode",),
    "glb": ("export_format",),
    "gltf": ("export_format",),
}
SINGLE_FILE_VALUES = {"batch_mode": {"OFF"}, "export_format": {"GLB"}}
GLTF_SINGLE_FILE_VALUES = {"export_format": {"GLTF_SEPARATE", "GLTF_EMBEDDED"}}


def gather_inputs(inp: str | Sequence[str]) -> list[str]:
    """Expand folders, globs, and file paths into a sorted unique list of normalized asset paths."""
    items = [inp] if isinstance(inp, str) else list(inp or [])
    found: list[str] = []
    for entry in items:
        resolved = os.path.abspath(bpy.path.abspath(entry))
        if os.path.isdir(resolved):
            for root, dirs, names in os.walk(resolved):
                dirs[:] = [d for d in dirs if not d.startswith(STAGE_PREFIX)]
                for name in names:
                    found.append(os.path.join(root, name))
        else:
            found.extend(glob.glob(resolved, recursive=True))
    allowed = set(IMPORTERS) | {".blend"}
    return sorted({
        os.path.normpath(os.path.abspath(f))
        for f in found
        if os.path.isfile(f) and os.path.splitext(f)[1].lower() in allowed and not _is_publish_scratch(f)
    })


def _is_publish_scratch(path: str) -> bool:
    """A staging folder or temporary file of another publish, or a previous file set aside (never an input)."""
    parts = os.path.normpath(os.path.abspath(path)).split(os.sep)
    return any(p.startswith(STAGE_PREFIX) for p in parts) or ".batch-prev-" in parts[-1]


def _is_case_insensitive_fs(path: str, cache: dict[str, bool] | None = None) -> bool:
    """Detect whether the volume containing `path` is case-insensitive without creating any file."""
    cur = os.path.realpath(path)
    while cur and not os.path.isdir(cur):
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    if cache is not None and cur in cache:
        return cache[cur]

    result: bool | None = None
    if cur and os.path.isdir(cur):
        try:
            for entry in os.listdir(cur):
                swapped = entry.swapcase()
                if swapped == entry:
                    continue
                p1 = os.path.join(cur, entry)
                p2 = os.path.join(cur, swapped)
                if os.path.islink(p1) or os.path.islink(p2):
                    continue
                result = os.path.exists(p2) and os.path.samefile(p1, p2)
                break
        except OSError:
            pass

    if result is None:
        probe = cur
        while probe:
            parent, base = os.path.split(probe)
            if base and base.swapcase() != base:
                swapped = os.path.join(parent, base.swapcase())
                try:
                    result = os.path.exists(swapped) and os.path.samefile(probe, swapped)
                except OSError:
                    result = False
                break
            if parent == probe:
                break
            probe = parent

    if result is None:
        result = os.name == "nt"
    if cache is not None and cur:
        cache[cur] = result
    return result


def _path_key(path: str, fs_cache: dict[str, bool]) -> str:
    """Canonical path identity key honoring volume case sensitivity and macOS Unicode NFC/NFD equivalence."""
    real = os.path.realpath(path)
    case_insens = _is_case_insensitive_fs(os.path.dirname(real), fs_cache)
    if sys.platform == "darwin" or case_insens:
        real = unicodedata.normalize("NFC", real)
    if case_insens:
        return real.casefold()
    return os.path.normcase(real)


def _file_inode(path: str) -> tuple[int, int] | None:
    """Return physical (st_dev, st_ino) for an existing file path, or None if missing."""
    try:
        st = os.stat(path)
        return (st.st_dev, st.st_ino)
    except OSError:
        return None


def _is_same_or_nested(parent_key: str, child_key: str) -> bool:
    """Return True if `child_key` equals `parent_key` or sits inside `parent_key`."""
    if parent_key == child_key:
        return True
    prefix = parent_key.rstrip(os.sep) + os.sep
    return child_key.startswith(prefix)


def _writes_sidecars(ext: str, exp_kw: dict) -> bool:
    """Return True when the exporter may write texture/buffer files beside the primary output."""
    if ext in SIDECAR_ISOLATED_FORMATS:
        return True
    path_mode = str(exp_kw.get("path_mode", "")).upper()
    if ext == "obj" and path_mode in COPY_PATH_MODES:
        return True
    if ext == "fbx" and path_mode in COPY_PATH_MODES and not exp_kw.get("embed_textures", False):
        return True
    return False


def _needs_isolated_dir(ext: str, exp_kw: dict, total_files: int) -> bool:
    """Isolate multi-file sidecar exports into per-asset subdirs whenever batching >1 input."""
    return total_files > 1 and _writes_sidecars(ext, exp_kw)


def _multi_file_override(ext: str, exp_kw: dict) -> str | None:
    """Return the `key=value` override that would make the exporter write files the plan does not know."""
    for key in MULTI_FILE_OVERRIDES.get(ext, ()):
        if key not in exp_kw:
            continue
        value = exp_kw[key]
        allowed = (GLTF_SINGLE_FILE_VALUES if ext == "gltf" else SINGLE_FILE_VALUES).get(key)
        if (str(value).upper() not in allowed) if allowed is not None else bool(value):
            return f"{key}={value}"
    return None


def _plan_destinations(
    all_files: list[str],
    target_dir: str | None,
    ext: str,
    exp_kw: dict | None = None,
) -> dict[str, str]:
    """Map every unsharded input to a collision- and sidecar-safe output path before sharding/writing."""
    exp_kw = exp_kw or {}
    override = _multi_file_override(ext, exp_kw)
    if override is not None:
        raise ValueError(
            f"--set {override} makes one {ext} export write other files than the planned output (one per "
            "frame, object or collection, or another format), which a publish cannot check or roll back; "
            "export them one file per call (e.g. one input per frame)"
        )
    fs_cache: dict[str, bool] = {}
    isolate_dir = _needs_isolated_dir(ext, exp_kw, len(all_files))

    base_root: str | None = None
    if target_dir is not None and len(all_files) > 1:
        try:
            common = os.path.commonpath([os.path.dirname(f) for f in all_files])
            if os.path.isdir(common):
                base_root = common
        except ValueError:
            base_root = None

    # Build complete immutable input identity sets (canonical path + physical inode) BEFORE planning.
    input_key_map = {_path_key(src, fs_cache): src for src in all_files}
    input_inode_map: dict[tuple[int, int], str] = {}
    for src in all_files:
        ino = _file_inode(src)
        if ino is not None:
            input_inode_map[ino] = src

    plan: dict[str, str] = {}
    file_owners: dict[str, list[str]] = {}
    dest_inode_owners: dict[tuple[int, int], list[tuple[str, str]]] = {}
    iso_dir_owners: dict[str, list[str]] = {}
    iso_dir_raw: dict[str, str] = {}

    for src in all_files:
        stem = os.path.splitext(os.path.basename(src))[0]
        if target_dir is not None:
            rel = os.path.relpath(src, base_root) if base_root else os.path.basename(src)
            rel_stem = os.path.splitext(rel)[0]
            if isolate_dir:
                asset_dir = os.path.normpath(os.path.join(target_dir, rel_stem))
                dst = os.path.normpath(os.path.join(asset_dir, f"{stem}.{ext}"))
            else:
                asset_dir = None
                dst = os.path.normpath(os.path.join(target_dir, f"{rel_stem}.{ext}"))
        else:
            src_dir = os.path.dirname(src)
            if isolate_dir:
                asset_dir = os.path.normpath(os.path.join(src_dir, stem))
                dst = os.path.normpath(os.path.join(asset_dir, f"{stem}.{ext}"))
            else:
                asset_dir = None
                dst = os.path.normpath(os.path.join(src_dir, f"{stem}.{ext}"))

        # Collect primary output plus deterministic sibling sidecars (.mtl for .obj, .bin for .gltf).
        planned_paths = [dst]
        dst_no_ext = os.path.splitext(dst)[0]
        if ext == "obj":
            planned_paths.append(f"{dst_no_ext}.mtl")
        elif ext == "gltf":
            planned_paths.append(f"{dst_no_ext}.bin")
            tex_dir_opt = exp_kw.get("export_texture_dir", "")
            if tex_dir_opt:
                # Flat single-file and isolated outputs alike: textures stay inside the asset's own directory.
                bundle_dir = asset_dir if asset_dir is not None else os.path.dirname(dst)
                resolved_tex = _path_key(os.path.join(os.path.dirname(dst), str(tex_dir_opt)), fs_cache)
                if not _is_same_or_nested(_path_key(bundle_dir, fs_cache), resolved_tex):
                    raise ValueError(
                        f"export_texture_dir={tex_dir_opt!r} escapes the asset output directory {bundle_dir}"
                    )

        for out_path in planned_paths:
            out_key = _path_key(out_path, fs_cache)
            if out_key in input_key_map:
                aliased = input_key_map[out_key]
                raise ValueError(
                    f"source/output aliasing refused: destination {out_path} would overwrite input {aliased}"
                )
            out_ino = _file_inode(out_path)
            if out_ino is not None:
                if out_ino in input_inode_map:
                    raise ValueError(
                        f"source/output aliasing refused: destination {out_path} shares physical file with "
                        f"input {input_inode_map[out_ino]}"
                    )
                dest_inode_owners.setdefault(out_ino, []).append((src, out_path))
            file_owners.setdefault(out_key, []).append(src)

        if asset_dir is not None:
            dir_key = _path_key(asset_dir, fs_cache)
            for in_key, in_src in input_key_map.items():
                if _is_same_or_nested(dir_key, in_key) or _is_same_or_nested(in_key, dir_key):
                    raise ValueError(
                        f"source/output aliasing refused: isolated export directory {asset_dir} overlaps input {in_src}"
                    )
            if os.path.isdir(asset_dir):
                for walk_root, _, walk_files in os.walk(asset_dir):
                    for wf in walk_files:
                        wino = _file_inode(os.path.join(walk_root, wf))
                        if wino is not None and wino in input_inode_map:
                            raise ValueError(
                                f"source/output aliasing refused: isolated export directory {asset_dir} "
                                f"contains hard link to input {input_inode_map[wino]}"
                            )
            iso_dir_owners.setdefault(dir_key, []).append(src)
            iso_dir_raw[dir_key] = asset_dir

        plan[src] = dst

    file_collisions = {k: srcs for k, srcs in file_owners.items() if len(srcs) > 1}
    if file_collisions:
        sample_dst, sample_srcs = next(iter(file_collisions.items()))
        raise ValueError(
            f"destination collision across {len(file_collisions)} output path(s): "
            f"{sample_srcs} -> {sample_dst}"
        )

    inode_collisions = {
        ino: pairs
        for ino, pairs in dest_inode_owners.items()
        if len({src for src, _ in pairs}) > 1
    }
    if inode_collisions:
        _, sample_pairs = next(iter(inode_collisions.items()))
        raise ValueError(
            f"destination hard-link collision across {len(inode_collisions)} physical file(s): "
            f"{[p for _, p in sample_pairs]} resolve to the same inode"
        )

    dir_collisions = {k: srcs for k, srcs in iso_dir_owners.items() if len(srcs) > 1}
    if dir_collisions:
        sample_dir, sample_srcs = next(iter(dir_collisions.items()))
        raise ValueError(
            f"sidecar directory collision across {len(dir_collisions)} asset(s): "
            f"{sample_srcs} -> {iso_dir_raw[sample_dir]}"
        )

    iso_keys = sorted(iso_dir_owners)
    for i, dir_a in enumerate(iso_keys):
        for dir_b in iso_keys[i + 1:]:
            if _is_same_or_nested(dir_a, dir_b) or _is_same_or_nested(dir_b, dir_a):
                raise ValueError(
                    f"nested sidecar directory collision: {iso_dir_raw[dir_a]} vs {iso_dir_raw[dir_b]}"
                )

    return plan


def _companion_outputs(dst: str, ext: str) -> list[str]:
    """Deterministic files owned by one primary output (the primary plus .mtl/.bin companions)."""
    stem = os.path.splitext(dst)[0]
    if ext == "obj":
        return [dst, f"{stem}.mtl"]
    if ext == "gltf":
        return [dst, f"{stem}.bin"]
    return [dst]


def _detach_hard_link(path: str) -> None:
    """Give a hard-linked existing file its own inode (same bytes) so a later write cannot reach other links."""
    try:
        st = os.lstat(path)
    except OSError:
        return
    if os.path.islink(path) or st.st_nlink <= 1:
        return
    tmp = f"{path}.batch-detach-{os.getpid()}"
    shutil.copy2(path, tmp)
    os.replace(tmp, path)


def _install_file(src: str, final: str) -> None:
    """Atomically place `src` bytes at `final` by replacing the directory entry (never writing through it)."""
    os.makedirs(os.path.dirname(final), exist_ok=True)
    tmp = f"{final}.batch-install-{os.getpid()}"
    shutil.copyfile(src, tmp)
    os.replace(tmp, final)


def _same_bytes(a: str, b: str) -> bool:
    try:
        return os.path.isfile(a) and os.path.isfile(b) and filecmp.cmp(a, b, shallow=False)
    except OSError:
        return False


def _staging_relative_texture_dir(dst: str, tex_dir: str) -> str:
    """Express an accepted glTF texture directory relative to the output file's directory.

    The exporter joins this option with the output file's directory, so an absolute path would make the
    staging export write straight into the delivery. Preflight already proved the directory is inside
    the asset's output directory; the relative form keeps both export passes inside their own folder.
    """
    parent = os.path.realpath(os.path.dirname(dst))
    real_tex = os.path.realpath(os.path.join(os.path.dirname(dst), tex_dir))
    depth = len([p for p in parent.split(os.sep) if p])
    rel_parts = [p for p in real_tex.split(os.sep) if p][depth:]
    rel = os.path.join(*rel_parts) if rel_parts else ""
    if os.path.isabs(rel) or rel.split(os.sep)[0] == os.pardir:
        raise ValueError(f"export_texture_dir={tex_dir!r} does not resolve inside {os.path.dirname(dst)}")
    return rel


def _ws_end(line: bytes, i: int) -> int:
    """Skip whitespace (Blender's OBJ/MTL readers treat every byte up to the space as whitespace)."""
    while i < len(line) and line[i] <= 0x20:
        i += 1
    return i


def _word_end(line: bytes, i: int) -> int:
    while i < len(line) and line[i] > 0x20:
        i += 1
    return i


def _keyword_rest(line: bytes, keyword: bytes) -> bytes | None:
    """The rest of `line` after `keyword` and one whitespace byte, read as Blender 5.3's parsers do."""
    p = _ws_end(line, 0)
    end = p + len(keyword)
    if line[p:end] != keyword or end >= len(line) or line[end] > 0x20:
        return None
    return line[end + 1:]


def _mtl_map_path(rest: bytes) -> bytes:
    """The image path Blender 5.3's MTL importer reads after a map keyword: options consumed, quotes removed.

    -o/-s take up to three numbers and -bm one (a token that is not a whole number stays); -mm drops exactly
    two tokens, -t three, and the other options one, whatever they are. The rest of the line is the path,
    inner spaces kept, so "map_Kd Blue Atlas.png" names "Blue Atlas.png" and "map_Kd -t 0.1 Atlas.png" none.
    """
    p = 0
    while True:
        p = _ws_end(rest, p)
        option = rest[p:_word_end(rest, p)]
        end = p + len(option)
        if end >= len(rest):
            break  # an option keyword must be followed by a character
        if option in MTL_NUMERIC_OPTIONS:
            p = end + 1
            for _ in range(MTL_NUMERIC_OPTIONS[option]):
                q = _ws_end(rest, p)
                q += rest[q:q + 1] == b"+"
                token_end = _word_end(rest, q)
                p = token_end if MTL_NUMBER.fullmatch(rest[q:token_end]) else q
        elif option in MTL_TOKEN_OPTIONS:
            p = end + 1
            for _ in range(MTL_TOKEN_OPTIONS[option]):
                p = _word_end(rest, _ws_end(rest, p))
        else:
            break
    return rest[p:].strip(b" \t\n\v\f\r").replace(b'"', b"")


def _texture_candidates(mtl_dir: str, path: str) -> list[str]:
    """Files Blender 5.3 tries, in order, for a map statement's image path; it loads the first that exists.

    The path relative to the .mtl's folder, the path itself and with underscores read as spaces (absolute
    paths; a relative one would depend on the importing process's working directory), then the file name
    in the .mtl's folder.
    """
    if not path:
        return []
    tex = f"{mtl_dir}{os.sep}{path}"
    found = [tex]
    if os.path.isabs(path):
        found.append(path)
        spaced = path.replace("_", " ")
        if spaced not in (path, tex):
            found.append(spaced)
    base = f"{mtl_dir}{os.sep}{re.split(r'[\\/]', path)[-1]}"
    if base != tex:
        found.append(base)
    return found


def _loaded_texture(mtl_dir: str, path: str, fs_cache: dict[str, bool]) -> list[str]:
    """Keys of the texture a map statement resolves to now (the first existing candidate), if any."""
    readings = [path] + ([path.replace("\\", "/")] if "\\" in path else [])
    keys = []
    for reading in readings:
        existing = next((c for c in _texture_candidates(mtl_dir, reading) if os.path.exists(c)), None)
        if existing is not None:
            keys.append(_path_key(existing, fs_cache))
    return keys


def _mtllib_paths(doc: str, line: bytes) -> list[str]:
    """Material libraries an OBJ `mtllib` line names.

    Blender 5.3 reads the whole trimmed rest as one name, drops one pair of enclosing quotes and joins it
    to the .obj's folder; readers following the format's list form read each whitespace-separated name.
    """
    base = os.path.dirname(doc)
    paths = []
    rest = _keyword_rest(line, b"mtllib")
    if rest is not None:
        name = rest.strip(b" \t\n\v\f\r")
        if len(name) > 2 and name.startswith(b'"') and name.endswith(b'"'):
            name = name[1:-1]
        if name:
            paths.append(os.path.normpath(f"{base}{os.sep}{os.fsdecode(name)}"))
    parts = line.decode("utf-8", "surrogateescape").strip().split(None, 1)
    if len(parts) == 2 and parts[0].lower() == "mtllib":
        whole = parts[1].strip()
        for name in [whole] + [token for token in whole.split() if token != whole]:
            paths.append(os.path.join(base, name.replace("\\", "/")))
    return paths


def _doc_references(doc: str, target: str, fs_cache: dict[str, bool]) -> bool:
    """Return True if delivered document `doc` may reference `target` (unreadable documents count as references)."""
    ext = os.path.splitext(doc)[1].lower()
    target_key = _path_key(target, fs_cache)
    base = os.path.dirname(doc)
    if ext == ".obj":
        # Blender also loads the .mtl that shares the .obj's name, whatever mtllib says.
        if _path_key(os.path.splitext(doc)[0] + ".mtl", fs_cache) == target_key:
            return True
        try:
            with open(doc, "rb") as fh:
                for line in fh:
                    if line.lstrip()[:6].lower() != b"mtllib":
                        continue  # skip geometry lines without decoding them
                    if any(_path_key(p, fs_cache) == target_key for p in _mtllib_paths(doc, line.rstrip(b"\n"))):
                        return True
        except OSError:
            return True
        return False
    if ext == ".mtl":
        # Each map statement resolves, relative to the .mtl's own folder, to the file Blender would load.
        try:
            with open(doc, "rb") as fh:
                for line in fh:
                    line = line.rstrip(b"\n")
                    p = _ws_end(line, 0)
                    keyword = line[p:_word_end(line, p)]
                    if not keyword.decode("utf-8", "surrogateescape").lower().startswith(MTL_MAP_PREFIXES):
                        continue
                    rest = _keyword_rest(line, keyword)
                    if rest is None:
                        continue
                    path = os.fsdecode(_mtl_map_path(rest))
                    if target_key in _loaded_texture(base, path, fs_cache):
                        return True
        except OSError:
            return True
        return False
    if ext == ".gltf":
        try:
            with open(doc, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return True
        for key in ("images", "buffers"):
            for item in data.get(key) or []:
                uri = item.get("uri") if isinstance(item, dict) else None
                if isinstance(uri, str) and uri and not uri.startswith("data:"):
                    if _path_key(os.path.join(base, unquote(uri)), fs_cache) == target_key:
                        return True
        return False
    if ext in (".usd", ".usda", ".usdc"):
        try:
            from pxr import UsdUtils

            _, assets, _ = UsdUtils.ComputeAllDependencies(doc)
            return any(_path_key(str(p), fs_cache) == target_key for p in assets)
        except Exception:
            pass
    try:
        with open(doc, "rb") as fh:
            raw = fh.read()
    except OSError:
        return True
    return os.path.basename(target).encode("utf-8") in raw


def _claimants(target: str, scan_root: str, exclude: set[str], fs_cache: dict[str, bool]) -> list[str]:
    """List delivered documents under `scan_root` (other than `exclude`) that reference `target`."""
    doc_exts = COMPANION_REFERENCE_EXTS.get(os.path.splitext(target)[1].lower(), REFERENCE_DOC_EXTS)
    found: list[str] = []
    for root, dirs, names in os.walk(scan_root):
        dirs[:] = [d for d in dirs if not d.startswith(STAGE_PREFIX)]
        for name in names:
            if os.path.splitext(name)[1].lower() not in doc_exts or name.startswith(STAGE_PREFIX):
                continue
            doc = os.path.join(root, name)
            if _path_key(doc, fs_cache) in exclude:
                continue
            if _doc_references(doc, target, fs_cache):
                found.append(doc)
    return found


def _publish(ext: str, dst: str, exp_kw: dict, scan_root: str) -> bool:
    """Export `dst` without changing files other delivered documents use or writing through hard links."""
    parent = os.path.dirname(dst)
    if parent:
        os.makedirs(parent, exist_ok=True)
    fs_cache: dict[str, bool] = {}
    own = _companion_outputs(dst, ext)
    own_keys = {_path_key(p, fs_cache) for p in own}
    dst_key = _path_key(dst, fs_cache)
    kw = dict(exp_kw)
    if ext == "gltf" and kw.get("export_texture_dir"):
        kw["export_texture_dir"] = _staging_relative_texture_dir(dst, str(kw["export_texture_dir"]))
    if not _writes_sidecars(ext, kw):
        if len(own) == 1:
            for path in own:
                _detach_hard_link(path)
            return EXPORTERS[ext](dst, kw) == {"FINISHED"} and os.path.exists(dst)
        return _publish_with_companions(ext, dst, kw, scan_root, own, own_keys, fs_cache)

    shared_own: set[str] | None = None

    def claim_exclude() -> set[str]:
        """Own documents minus own companions another document also uses (e.g. Alt.obj naming A.mtl)."""
        nonlocal shared_own
        if shared_own is None:
            shared_own = {
                _path_key(p, fs_cache)
                for p in own[1:]
                if os.path.lexists(p) and _claimants(p, scan_root, own_keys, fs_cache)
            }
        return own_keys - shared_own

    # Stage beside the delivery: same volume and folder ownership, so Blender's texture copies (which keep
    # the source file's group) succeed or fail exactly as they will in the real export.
    stage = tempfile.mkdtemp(prefix=STAGE_PREFIX, dir=parent)
    try:
        staged_dst = os.path.join(stage, os.path.basename(dst))
        if EXPORTERS[ext](staged_dst, kw) != {"FINISHED"} or not os.path.exists(staged_dst):
            return False
        sidecars: dict[str, str] = {}
        companions: dict[str, str] = {}
        for root, _, names in os.walk(stage):
            for name in names:
                staged = os.path.join(root, name)
                final = os.path.normpath(os.path.join(parent, os.path.relpath(staged, stage)))
                final_key = _path_key(final, fs_cache)
                if final_key == dst_key:
                    continue
                (companions if final_key in own_keys else sidecars)[final] = staged

        # Companions (.bin/.mtl) are rewritten by the delivery export itself; a change to one that another
        # document (e.g. a material variant .gltf sharing the .bin) also references is refused like a sidecar.
        conflicts: list[str] = []
        for final, staged in sorted({**sidecars, **companions}.items()):
            if os.path.lexists(final) and not _same_bytes(final, staged):
                # A file reached through a shared own companion counts as used by that companion's users too.
                users = _claimants(final, scan_root, claim_exclude(), fs_cache)
                if users:
                    conflicts.append(f"{final} (used by {users[:3]})")
        if conflicts:
            raise ValueError(
                f"refusing to overwrite {len(conflicts)} existing sidecar file(s) with different content that other "
                f"delivered document(s) still reference: {conflicts[:3]}; use a separate output directory or "
                "distinct image names"
            )

        for final, staged in sidecars.items():
            _install_file(staged, final)
        for path in own:
            _detach_hard_link(path)
        if EXPORTERS[ext](dst, kw) != {"FINISHED"} or not os.path.exists(dst):
            return False
        drift = [final for final, staged in sidecars.items() if not _same_bytes(final, staged)]
        if drift:
            raise RuntimeError(f"delivered sidecar file(s) differ from the staged export: {drift[:3]}")
        return True
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def _publish_with_companions(
    ext: str, dst: str, kw: dict, scan_root: str, own: list[str], own_keys: set[str], fs_cache: dict[str, bool]
) -> bool:
    """Export a primary + companion (.obj + .mtl) privately; install it only if no shared companion changes.

    The export is written under hidden temporary names in the delivery folder itself (.batch_stage_*), so
    texture paths come out exactly as delivered; only the .obj's mtllib line names the temporary .mtl and is
    set to the delivered name. Nothing reaches a delivered path before the check: if the new .mtl differs
    from an existing one that another delivered document also references (e.g. Alt.obj naming A.mtl in
    mtllib), the temporary files are deleted and the asset is refused. Otherwise each file replaces the
    delivered one by a directory-entry swap (hard links keep their own bytes). A companion the export does
    not write (export_materials=False) leaves the existing one untouched.
    """
    parent = os.path.dirname(dst)
    tag = f"{STAGE_PREFIX}{os.getpid()}_{os.urandom(4).hex()}_"
    staged = [os.path.join(parent, tag + os.path.basename(p)) for p in own]
    try:
        if EXPORTERS[ext](staged[0], kw) != {"FINISHED"} or not os.path.isfile(staged[0]):
            return False
        companions = [(final, temp) for final, temp in zip(own[1:], staged[1:]) if os.path.lexists(temp)]
        if companions:
            with open(staged[0], "rb") as fh:
                data = fh.read()
            for final, temp in companions:
                line = b"\nmtllib " + os.fsencode(os.path.basename(temp)) + b"\n"
                if data.count(line) != 1:
                    raise RuntimeError(f"the exported .obj does not name its material library {os.path.basename(temp)!r}")
                data = data.replace(line, b"\nmtllib " + os.fsencode(os.path.basename(final)) + b"\n")
            with open(staged[0], "wb") as fh:
                fh.write(data)
        conflicts = [
            f"{final} (used by {users[:3]})"
            for final, temp in companions
            if os.path.lexists(final) and not _same_bytes(final, temp)
            for users in [_claimants(final, scan_root, own_keys, fs_cache)]
            if users
        ]
        if conflicts:
            raise ValueError(
                f"refusing to change {len(conflicts)} existing companion file(s) that other delivered "
                f"document(s) also reference: {conflicts[:3]}; the previous files were kept"
            )
        for final, temp in companions:
            os.replace(temp, final)
        os.replace(staged[0], dst)
        return True
    finally:
        for leftover in glob.glob(os.path.join(glob.escape(parent), glob.escape(tag) + "*")):
            os.remove(leftover)


_LOD1_PLUS_RE = re.compile(r"_LOD[1-9]\d*$", re.IGNORECASE)
_LOD_ANY_RE = re.compile(r"_LOD\d+$", re.IGNORECASE)
_COLLIDER_OBJ_RE = re.compile(r"^(?:UCX|UBX|USP|UCP)_|_COL(?:_\d+)?$", re.IGNORECASE)
_HELPER_OBJ_RE = re.compile(r"^(?:PREVIEW_|WGT[-_])|_(?:high|cage|guide)(?:\.\d+)?$", re.IGNORECASE)
_HELPER_COL_RE = re.compile(r"^(?:PREVIEW_|WGTS?[_-])|_(?:high|bake|ref)$", re.IGNORECASE)
_COLLIDER_COL_RE = re.compile(r"^COL_Collision$|_collision$", re.IGNORECASE)


def _is_rigify_control_armature(ob: bpy.types.Object) -> bool:
    if ob.type != "ARMATURE":
        return False
    nm = ob.name
    if nm.startswith(("RIG_", "RIG-")) or nm.lower().startswith("metarig"):
        return True
    if ob.data is not None and bool(ob.data.get("rig_id")) and not nm.startswith("GAME_"):
        if any(b.name.startswith(("ORG-", "MCH-")) for b in ob.data.bones):
            return True
    return False


def _is_authoring_helper(ob: bpy.types.Object) -> bool:
    """Identify non-deliverable authoring helpers excluded from game export."""
    if ob.type == "CURVES":
        return True
    if _is_rigify_control_armature(ob):
        return True
    if bool(ob.get("is_preview_helper")) or bool(ob.get("is_bake_cage")) or bool(ob.get("is_guide_mesh")):
        return True
    if _HELPER_OBJ_RE.search(ob.name):
        return True
    cols = list(ob.users_collection)
    if cols and all(_HELPER_COL_RE.search(c.name) for c in cols):
        return True
    return False


def _is_collider_proxy(ob: bpy.types.Object) -> bool:
    if bool(ob.get("generated_collider")) or _COLLIDER_OBJ_RE.search(ob.name):
        return True
    cols = list(ob.users_collection)
    return bool(cols) and any(_COLLIDER_COL_RE.search(c.name) for c in cols)


def _is_lod_higher(ob: bpy.types.Object) -> bool:
    return bool(ob.get("generated_lod")) or bool(_LOD1_PLUS_RE.search(ob.name))


def _enable_layer_collections_recursive(layer_col, keep_cols: set[str]) -> None:
    if layer_col.collection.name in keep_cols:
        layer_col.exclude = False
        layer_col.hide_viewport = False
        layer_col.collection.hide_viewport = False
        layer_col.collection.hide_render = False
    for child in layer_col.children:
        _enable_layer_collections_recursive(child, keep_cols)


def _prepare_export_scene(include_lods: bool = True, include_colliders: bool = True) -> None:
    """Prepare disposable headless scene before export: include LODs/colliders, strip authoring helpers."""
    sc = bpy.context.scene
    scene_obs = list(sc.objects)

    # Track modifier target dependencies (e.g. live Boolean cutters on static meshes before export_apply)
    # so active modifier operands stay hidden rather than unlinked while `export_apply=True` evaluates.
    mod_targets: set[int] = set()
    for ob in scene_obs:
        if _is_authoring_helper(ob):
            continue
        for md in ob.modifiers:
            if not md.show_viewport and not md.show_render:
                continue
            for attr in ("object", "target", "mirror_object"):
                tgt = getattr(md, attr, None)
                if isinstance(tgt, bpy.types.Object):
                    mod_targets.add(tgt.as_pointer())

    deliverable_cols: set[str] = set()
    to_unlink: list[bpy.types.Object] = []
    to_unhide: list[bpy.types.Object] = []

    for ob in scene_obs:
        if _is_authoring_helper(ob):
            if ob.as_pointer() in mod_targets and ob.type != "ARMATURE":
                ob.hide_render = True
                ob.hide_set(True)
            else:
                to_unlink.append(ob)
            continue
        if _is_collider_proxy(ob):
            if include_colliders:
                to_unhide.append(ob)
                deliverable_cols.update(c.name for c in ob.users_collection)
            else:
                to_unlink.append(ob)
            continue
        if _is_lod_higher(ob):
            if include_lods:
                to_unhide.append(ob)
                deliverable_cols.update(c.name for c in ob.users_collection)
            else:
                to_unlink.append(ob)
            continue
        if _LOD_ANY_RE.search(ob.name):
            to_unhide.append(ob)
            deliverable_cols.update(c.name for c in ob.users_collection)
            continue
        if not ob.hide_render:
            deliverable_cols.update(c.name for c in ob.users_collection)

    if deliverable_cols:
        # Enable ancestor collections up to scene root as well.
        col_parents: dict[str, set[str]] = {}
        for c in bpy.data.collections:
            for ch in c.children:
                col_parents.setdefault(ch.name, set()).add(c.name)
        stack = list(deliverable_cols)
        while stack:
            cname = stack.pop()
            for p_name in col_parents.get(cname, ()):
                if p_name not in deliverable_cols:
                    deliverable_cols.add(p_name)
                    stack.append(p_name)
        _enable_layer_collections_recursive(bpy.context.view_layer.layer_collection, deliverable_cols)

    for ob in to_unlink:
        for c in list(ob.users_collection):
            c.objects.unlink(ob)
        if ob.name in sc.collection.objects:
            sc.collection.objects.unlink(ob)

    bpy.context.view_layer.update()
    for ob in to_unhide:
        ob.hide_viewport = False
        ob.hide_render = False
        ob.hide_set(False)
    bpy.context.view_layer.update()


def _is_filtered_from_export(ob: bpy.types.Object, ext: str, opts: dict) -> bool:
    """Return True when the exporter's own object filters leave `ob` out of the file."""
    if opts.get("use_selection") and not ob.select_get():
        return True
    if opts.get("use_visible") and not ob.visible_get():
        return True
    if ext != "fbx" and opts.get("use_renderable"):
        return ob.hide_render or all(c.hide_render for c in ob.users_collection)
    return False


def _gltf_mesh_loses_shape_keys(ob: bpy.types.Object, export_skins: bool) -> bool:
    """Evaluate `ob` as the glTF exporter does and report whether the applied mesh has no shape keys left."""
    armatures = [(md, md.show_viewport) for md in ob.modifiers if md.type == "ARMATURE"] if export_skins else []
    try:
        for md, _ in armatures:
            md.show_viewport = False
        depsgraph = bpy.context.evaluated_depsgraph_get()
        ob_eval = ob.evaluated_get(depsgraph)
        mesh = ob_eval.to_mesh(preserve_all_data_layers=True, depsgraph=depsgraph)
        try:
            return mesh.shape_keys is None
        finally:
            ob_eval.to_mesh_clear()
    finally:
        for md, show_viewport in armatures:
            md.show_viewport = show_viewport


def _fbx_applied_modifiers(ob: bpy.types.Object, use_subsurf: bool) -> list[str]:
    """Name the modifiers that make the FBX exporter convert `ob` to a new mesh, which never has shape keys."""
    applied: list[str] = []
    kept_subsurf: str | None = None
    for md in ob.modifiers:
        if md.type == "ARMATURE" or not (md.show_render or md.show_viewport):
            continue
        if use_subsurf and md.type == "SUBSURF" and md.subdivision_type == "CATMULL_CLARK":
            # Only the last one is written as FBX subdivision data; an earlier one is applied.
            if kept_subsurf is not None:
                applied.append(kept_subsurf)
            kept_subsurf = md.name
        else:
            applied.append(md.name)
    return applied


def _shape_key_loss_warnings(ext: str, exp_kw: dict) -> list[str]:
    """Describe each mesh whose shape keys this GLB/glTF or FBX export drops because it applies modifiers."""
    if ext in ("glb", "gltf"):
        opts, apply_key = GLTF_GAME_DEFAULTS | exp_kw, "export_apply"
        if not opts.get("export_morph", True):
            return []
    elif ext == "fbx":
        opts, apply_key = FBX_GAME_DEFAULTS | exp_kw, "use_mesh_modifiers"
    else:
        return []
    if not opts[apply_key]:
        return []

    warnings: list[str] = []
    for ob in list(bpy.context.view_layer.objects):
        if ob.type != "MESH" or ob.data.shape_keys is None or _is_filtered_from_export(ob, ext, opts):
            continue
        keys = ob.data.shape_keys.key_blocks[1:]
        if ext == "fbx":
            applied = _fbx_applied_modifiers(ob, bool(opts.get("use_subsurf")))
            lost = bool(keys and applied)
        else:
            keys = [k for k in keys if not k.mute and k != k.relative_key]  # the exporter skips these anyway
            export_skins = bool(opts.get("export_skins", True))
            applied = [
                md.name for md in ob.modifiers if md.show_viewport and not (export_skins and md.type == "ARMATURE")
            ]
            lost = bool(keys and applied) and _gltf_mesh_loses_shape_keys(ob, export_skins)
        if lost:
            warnings.append(
                f"{ob.name}: applying modifiers {applied} drops {len(keys)} shape key(s) {[k.name for k in keys[:5]]} "
                f"from the {ext} export; --set {apply_key}=false keeps the shape keys but exports the mesh without "
                "those modifiers"
            )
    return warnings


def _load_asset(path: str) -> None:
    ext = os.path.splitext(path)[1].lower()
    if ext == ".blend":
        bpy.ops.wm.open_mainfile(filepath=path, load_ui=False)
    else:
        bpy.ops.wm.read_factory_settings(use_empty=True)
        IMPORTERS[ext](path)


def _scene_inventory() -> dict:
    tris = 0
    lods = 0
    colliders = 0
    helpers = 0
    materials: set[str] = set()
    kinds: dict[str, int] = {}
    for ob in bpy.context.scene.objects:
        kinds[ob.type] = kinds.get(ob.type, 0) + 1
        if _is_authoring_helper(ob):
            helpers += 1
        elif _is_collider_proxy(ob):
            colliders += 1
        elif _LOD_ANY_RE.search(ob.name) or bool(ob.get("generated_lod")):
            lods += 1
        if ob.type == "MESH":
            tris += bx.mesh_tris(ob, evaluated=True)
            materials.update(s.material.name for s in ob.material_slots if s.material)
    missing_images = [
        img.name
        for img in bpy.data.images
        if img.source == "FILE" and not img.packed_file and not os.path.exists(bpy.path.abspath(img.filepath))
    ]
    return {
        "objects": kinds,
        "tris": tris,
        "lods": lods,
        "colliders": colliders,
        "helpers": helpers,
        "materials": len(materials),
        "images": len(bpy.data.images),
        "missing_images": missing_images[:10],
        "actions": len(bpy.data.actions),
    }


def _load_script_module(script_path: str):
    path = script_path
    if not os.path.isfile(path):
        sibling = os.path.join(os.path.dirname(os.path.abspath(__file__)), script_path)
        if os.path.isfile(sibling):
            path = sibling
    abs_path = os.path.abspath(path)
    if not os.path.isfile(abs_path):
        raise FileNotFoundError(f"batch script not found: {script_path}")
    script_dir = os.path.dirname(abs_path)
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)
    spec = importlib.util.spec_from_file_location("_batch_target", abs_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot create module spec for {script_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    if not hasattr(mod, "run"):
        raise AttributeError(f"{script_path} does not expose run(**kwargs)")
    return mod


_STRING_KV_KEYS = {"export_texture_dir", "collection", "export_copyright", "filepath"}


def _parse_kv_value(raw: str, key: str = ""):
    """Parse --set key=value while preserving quoted strings and path/directory-typed strings."""
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ("'", '"'):
        return raw[1:-1]
    if (
        "/" in raw
        or "\\" in raw
        or key in _STRING_KV_KEYS
        or key.endswith(("_dir", "_path", "_filepath"))
    ):
        return raw
    low = raw.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if len(raw) > 1 and raw[0] == "0" and raw.isdigit():
        return raw
    try:
        return int(raw)
    except ValueError:
        pass
    try:
        return float(raw)
    except ValueError:
        return raw


def _parse_shard(shard: str) -> tuple[int, int]:
    parts = shard.split("/")
    if len(parts) != 2:
        raise ValueError(f"invalid --shard {shard!r}: expected i/n (e.g. 0/4)")
    try:
        idx, total = int(parts[0]), int(parts[1])
    except ValueError as exc:
        raise ValueError(f"invalid --shard {shard!r}: expected integer i/n (e.g. 0/4)") from exc
    if total <= 0 or not (0 <= idx < total):
        raise ValueError(f"invalid --shard {shard!r}: need 0 <= i < n and n > 0")
    return idx, total


def _preflight_refusal(
    op: str,
    stream: bool,
    error: str,
    total_matched: int | None = None,
) -> dict:
    res: dict = {"ok": False, "op": op, "files": 0}
    if total_matched is not None:
        res["total_matched"] = total_matched
    res["failed"] = []
    res["results"] = "streamed" if stream else []
    res["error"] = error
    return res


def run(
    inp=None,
    op: str = "report",
    to: str = "glb",
    out: str = "",
    script: str | None = None,
    kwargs=None,
    save_to: str | None = None,
    shard: str | None = None,
    set=None,  # noqa: A002
    include_lods: bool = True,
    include_colliders: bool = True,
    stream: bool = False,
) -> dict:
    """Process matched asset files in headless Blender with report, convert, or script execution."""
    if not bpy.app.background:
        return _preflight_refusal(
            op,
            stream,
            "batch_process.py is headless-only (run via run_in_blender.py or blender -b); "
            "refused in foreground/live MCP session to avoid replacing the active .blend",
        )
    if op not in ("report", "convert", "script"):
        return _preflight_refusal(op, stream, f"invalid --op {op!r}: choose report, convert, or script")
    if op == "convert" and to not in EXPORTERS:
        return _preflight_refusal(op, stream, f"invalid --to {to!r}: choose from {list(EXPORTERS)}")
    if op == "script" and not script:
        return _preflight_refusal(op, stream, "--op script requires --script PATH")

    exp_kw: dict = {}
    try:
        for pair in set or []:
            if not isinstance(pair, str) or "=" not in pair:
                raise ValueError(f"invalid --set entry {pair!r}: expected key=value")
            k, v = pair.split("=", 1)
            if not k:
                raise ValueError(f"invalid --set entry {pair!r}: empty key")
            exp_kw[k] = _parse_kv_value(v, key=k)

        shard_pair: tuple[int, int] | None = None
        if shard is not None:
            shard_pair = _parse_shard(shard)

        if isinstance(kwargs, str):
            try:
                run_kw = json.loads(kwargs)
            except json.JSONDecodeError as exc:
                raise ValueError(f"invalid --kwargs JSON: {exc}") from exc
        elif kwargs is None:
            run_kw = {}
        else:
            run_kw = kwargs
        if not isinstance(run_kw, dict):
            raise ValueError(f"--kwargs must decode to a JSON object/dict, got {type(run_kw).__name__}")

        mod = _load_script_module(script) if op == "script" else None
    except (ValueError, TypeError, FileNotFoundError, AttributeError, ImportError) as exc:
        return _preflight_refusal(op, stream, str(exc))

    all_files = gather_inputs(inp)
    if not all_files:
        return _preflight_refusal(op, stream, f"no matching input files found for {inp!r}")

    out_dir = os.path.abspath(bpy.path.abspath(out)) if out else None
    save_dir = os.path.abspath(bpy.path.abspath(save_to)) if save_to else None

    # Plan and validate destinations & sidecars against EVERY unsharded input before sharding or writing.
    dst_plan: dict[str, str] = {}
    try:
        if op == "convert":
            dst_plan = _plan_destinations(all_files, out_dir, to, exp_kw=exp_kw)
        elif op == "script" and save_dir is not None:
            dst_plan = _plan_destinations(all_files, save_dir, "blend")
    except ValueError as exc:
        return _preflight_refusal(op, stream, str(exc), total_matched=len(all_files))

    files = list(all_files)
    if shard_pair is not None:
        idx, total = shard_pair
        files = all_files[idx::total]
    results: list[dict] = []
    t_start = time.time()

    for filepath in files:
        rec: dict = {"file": filepath}
        t0 = time.time()
        try:
            _load_asset(filepath)
            if op == "report":
                rec.update(_scene_inventory())
                rec["ok"] = True
            elif op == "convert":
                if to != "blend":
                    _prepare_export_scene(
                        include_lods=bool(include_lods),
                        include_colliders=bool(include_colliders),
                    )
                warnings = _shape_key_loss_warnings(to, exp_kw)
                if warnings:
                    rec["warnings"] = warnings
                dst = dst_plan[filepath]
                published = _publish(to, dst, exp_kw, out_dir or os.path.dirname(dst))
                rec.update(out=dst, ok=published)
            elif op == "script":
                child_res = mod.run(**run_kw)
                rec["result"] = child_res
                child_ok = not (isinstance(child_res, dict) and child_res.get("ok") is False)
                rec["ok"] = child_ok
                if not child_ok and isinstance(child_res, dict) and "error" in child_res:
                    rec["error"] = child_res["error"]
                if save_dir is not None and child_ok:
                    dst = dst_plan[filepath]
                    parent = os.path.dirname(dst)
                    if parent:
                        os.makedirs(parent, exist_ok=True)
                    bpy.ops.wm.save_as_mainfile(filepath=dst, copy=True)
                    rec["saved"] = dst
        except Exception as exc:
            rec.update(ok=False, error=f"{type(exc).__name__}: {exc}")
        rec["sec"] = round(time.time() - t0, 2)
        results.append(rec)
        if stream:
            bx.emit(rec)

    return {
        "ok": all(item.get("ok") is True for item in results),
        "op": op,
        "files": len(files),
        "total_matched": len(all_files),
        "failed": [item["file"] for item in results if item.get("ok") is not True],
        "sec": round(time.time() - t_start, 2),
        "results": "streamed" if stream else results,
    }


class _BatchArgumentParser(argparse.ArgumentParser):
    """Emit structured preflight error JSON instead of raw stderr text when CLI flags are invalid."""

    def error(self, message: str) -> None:
        raw_args = bx.argv()
        op_val = "report"
        if "--op" in raw_args:
            idx = raw_args.index("--op")
            if idx + 1 < len(raw_args):
                op_val = raw_args[idx + 1]
        bx.emit(_preflight_refusal(op_val, True, f"CLI argument error: {message}"))
        sys.exit(1)


if __name__ == "__main__":
    lines = [ln.strip() for ln in (__doc__ or "").splitlines() if ln.strip()]
    p = _BatchArgumentParser(description=lines[0] if lines else "")
    p.add_argument("--in", dest="inp", nargs="+", required=True, help="folders, globs, or file paths")
    p.add_argument("--op", default="report", choices=["report", "convert", "script"])
    p.add_argument("--to", default="glb", choices=list(EXPORTERS))
    p.add_argument("--out", default="", help="output root directory for --op convert (preserves subpaths; isolates multi-file sidecars per asset)")
    p.add_argument("--script", default=None, help="skill script path or filename for --op script")
    p.add_argument("--kwargs", default=None, help="JSON dict forwarded to script.run()")
    p.add_argument("--save-to", default=None, help="output root for modified .blend files in --op script")
    p.add_argument("--shard", default=None, help="parallel shard slice i/n (e.g. 0/4)")
    p.add_argument("--set", nargs="*", default=None, help="exporter key=value overrides")
    p.add_argument(
        "--include-lods",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="include generated LOD0..LODN meshes during --op convert (default: True)",
    )
    p.add_argument(
        "--include-colliders",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="include UCX_/UBX_/USP_/UCP_/_COL collision proxies during --op convert (default: True)",
    )
    p.set_defaults(stream=True)
    bx.cli(run, p)
