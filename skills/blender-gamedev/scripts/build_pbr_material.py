"""Build a metal/rough PBR material from texture files or a measured preset (Blender 5.3+).

Texture mode: pass --textures dir (or image paths); maps are matched strictly at the final filename
suffix token (e.g. T_<Asset>_BC, _N, _ORM, _nor_gl, _nor_dx, _roughness, _metallic, _ao, _height,
_emissive, _op, plus optional trailing UDIM 1001..1999 or 1k/2k/4k/8k tag). Multi-asset directories
(such as shared //textures) are filtered by --prefix <stem>, or auto-matched against <mat_stem>
(stripped of M_/MI_/MAT_) or single target object stem (stripped of SM_/SK_), refusing ambiguous
cross-asset binding unless --allow-any is set. Superseded _AO/_R/_M files are skipped before image
loading whenever _ORM is present.
Color spaces are assigned portably via colorspace_settings.interop_id ("srgb_rec709_display" /
"data", falling back to "sRGB" / "Non-Color"). DirectX normals (--dx-normal or *_dx suffix) stage a
packed Non-Color OpenGL normal image (G = 1 - G) in memory without writing to disk. Opaque materials
default to mat.use_backface_culling = not thin_wall (override with --double-sided). Preserves tagged
NPR outline material slots and handles OBJECT-linked material slots cleanly.

Preset mode: --preset gold|silver|copper|iron|aluminum|chrome|titanium|brass|plastic|rubber|
wood|concrete|glass|water|skin|fabric|paint|ceramic [--color R G B (sRGB 0-1)].

Usage:
  blender -b f.blend -P build_pbr_material.py -- --name M_Crate --textures //textures [--prefix Crate]
      [--objects SM_Crate] [--tile 1] [--uv-map UVMap] [--detail-textures //textures --detail-uv UVMap_Detail]
      [--detail-scale 8] [--detail-angle 0] [--interpolation Linear|Closest|Cubic|Smart]
      [--alpha clip|blend] [--alpha-cutoff 0.5] [--displacement bump|both] [--thin-wall] [--double-sided] [--save out.blend]
  blender -b f.blend -P build_pbr_material.py -- --name M_Gold --preset gold --objects Ring
  MCP: import build_pbr_material as m; m.run(name="M_Crate", textures="textures/crate", objects=["SM_Crate"])
"""
from __future__ import annotations

import math
import os
import re
import sys

import bpy
import numpy as np

sys.dont_write_bytecode = True  # before the first local import on a raw Blender -P invocation
sys.path.insert(0, os.path.dirname(__file__))
import _bpyx as bx  # noqa: E402

IMG_EXT = (".png", ".jpg", ".jpeg", ".tga", ".tif", ".tiff", ".exr", ".webp", ".bmp")

TOKENS: dict[str, str] = {
    "orm": "orm", "arm": "orm",
    "normaldx": "normal_dx", "nordx": "normal_dx", "ndx": "normal_dx", "normaldirectx": "normal_dx",
    "normal": "normal", "normalgl": "normal", "norgl": "normal", "normalopengl": "normal",
    "nor": "normal", "nrm": "normal", "n": "normal",
    "basecolor": "basecolor", "basecolour": "basecolor", "albedo": "basecolor",
    "diffuse": "basecolor", "diff": "basecolor", "color": "basecolor", "colour": "basecolor",
    "col": "basecolor", "bc": "basecolor", "d": "basecolor",
    "roughness": "roughness", "rough": "roughness", "rgh": "roughness", "r": "roughness",
    "metallic": "metallic", "metalness": "metallic", "metal": "metallic", "mtl": "metallic", "m": "metallic",
    "ao": "ao", "occlusion": "ao", "ambientocclusion": "ao", "occ": "ao",
    "height": "height", "displacement": "height", "disp": "height", "bump": "height", "h": "height",
    "emissive": "emission", "emission": "emission", "emit": "emission", "glow": "emission", "e": "emission",
    "opacity": "opacity", "alpha": "opacity", "mask": "opacity", "transparency": "opacity", "op": "opacity",
}
_UDIM_RE = re.compile(r"^1\d{3}$")
_RES_TAGS = {"1k", "2k", "4k", "8k", "512", "1024", "2048", "4096"}
_STRICT_T_SINGLE = {"d", "h"}
_TEXTURE_LEAD_PREFIXES = {"t", "tx", "tex"}

PRESETS: dict[str, tuple[tuple[float, float, float], float, float]] = {
    "gold": ((1.0, 0.766, 0.336), 0.25, 1.0),
    "silver": ((0.972, 0.960, 0.915), 0.20, 1.0),
    "copper": ((0.955, 0.638, 0.538), 0.30, 1.0),
    "iron": ((0.560, 0.570, 0.580), 0.45, 1.0),
    "aluminum": ((0.913, 0.922, 0.924), 0.35, 1.0),
    "chrome": ((0.550, 0.556, 0.554), 0.08, 1.0),
    "titanium": ((0.542, 0.497, 0.449), 0.35, 1.0),
    "brass": ((0.910, 0.778, 0.423), 0.30, 1.0),
    "plastic": ((0.214, 0.214, 0.214), 0.40, 0.0),
    "rubber": ((0.023, 0.023, 0.023), 0.85, 0.0),
    "wood": ((0.287, 0.153, 0.074), 0.65, 0.0),
    "concrete": ((0.262, 0.258, 0.246), 0.90, 0.0),
    "glass": ((1.0, 1.0, 1.0), 0.00, 0.0),
    "water": ((1.0, 1.0, 1.0), 0.00, 0.0),
    "skin": ((0.651, 0.426, 0.338), 0.50, 0.0),
    "fabric": ((0.300, 0.300, 0.300), 0.90, 0.0),
    "paint": ((0.500, 0.050, 0.050), 0.35, 0.0),
    "ceramic": ((0.800, 0.800, 0.780), 0.15, 0.0),
}


def _set_colorspace(img: bpy.types.Image, is_data: bool) -> str:
    """Assign portable OCIO interop_id ('data' / 'srgb_rec709_display') with name fallback."""
    interop = "data" if is_data else "srgb_rec709_display"
    fallback = "Non-Color" if is_data else "sRGB"
    try:
        img.colorspace_settings.interop_id = interop
    except Exception:
        pass
    if bool(img.colorspace_settings.is_data) != is_data:
        img.colorspace_settings.name = fallback
    return img.colorspace_settings.name


def _norm_stem(raw: str) -> str:
    toks = [t for t in re.split(r"[_\-. ]+", raw.lower()) if t]
    if len(toks) > 1 and toks[0] in ("t", "tx", "tex", "m", "mi", "mat", "sm", "sk"):
        toks = toks[1:]
    if len(toks) > 1 and re.fullmatch(r"lod\d+", toks[-1]):
        toks = toks[:-1]
    return "".join(toks)


def _parse_texture_filename(path: str) -> tuple[str, int, str] | None:
    """Return (map_key, specificity, normalized_asset_stem) matching ONLY at the final map suffix."""
    stem = os.path.splitext(os.path.basename(path))[0].lower()
    toks = [t for t in re.split(r"[_\-. ]+", stem) if t]
    if not toks:
        return None

    end = len(toks) - 1
    if end >= 1 and (_UDIM_RE.match(toks[end]) or toks[end] in _RES_TAGS):
        end -= 1

    # Check 2-token compound suffix at `end` first (e.g. _nor_dx, _nor_gl, _base_color, _ambient_occlusion).
    if end >= 1:
        pair = toks[end - 1] + toks[end]
        if pair in TOKENS:
            asset_toks = toks[: end - 1]
            if len(asset_toks) > 1 and asset_toks[0] in _TEXTURE_LEAD_PREFIXES:
                asset_toks = asset_toks[1:]
            elif len(asset_toks) == 1 and asset_toks[0] in _TEXTURE_LEAD_PREFIXES:
                asset_toks = []
            return TOKENS[pair], len(pair), "".join(asset_toks)

    tok = toks[end]
    if tok not in TOKENS:
        return None
    if len(tok) == 1:
        # Single-letter map suffixes require an asset stem; _D / _H additionally require T_<Asset>_<D|H>.
        if end == 0:
            return None
        if tok in _STRICT_T_SINGLE and (end < 2 or toks[0] not in _TEXTURE_LEAD_PREFIXES):
            return None

    asset_toks = toks[:end]
    if len(asset_toks) > 1 and asset_toks[0] in _TEXTURE_LEAD_PREFIXES:
        asset_toks = asset_toks[1:]
    elif len(asset_toks) == 1 and asset_toks[0] in _TEXTURE_LEAD_PREFIXES:
        asset_toks = []
    return TOKENS[tok], len(tok), "".join(asset_toks)


def classify(path: str) -> tuple[str, int] | None:
    """Return (map_key, token_specificity) from the final filename suffix token, or None."""
    parsed = _parse_texture_filename(path)
    if parsed is None:
        return None
    return parsed[0], parsed[1]


def _resolve_path(path: str) -> str:
    if path.startswith("//") and not bpy.data.filepath:
        return os.path.abspath(path[2:])
    return os.path.abspath(bpy.path.abspath(path))


def _candidate_stems(mat_name: str, target_objs: list) -> list[str]:
    cands: list[str] = []
    if mat_name and mat_name != "M_Material":
        stripped_mat = re.sub(r"^(?:M|MI|MAT)_", "", mat_name, flags=re.IGNORECASE)
        ns = _norm_stem(stripped_mat)
        if ns:
            cands.append(ns)
        # Also allow <Stem>_Game / <Stem>_Mat / <Stem>_PBR to match <Stem> textures (e.g. M_Crate_Game -> Crate).
        sub = re.sub(r"_(?:game|mat|pbr|material)$", "", stripped_mat, flags=re.IGNORECASE)
        ns_sub = _norm_stem(sub)
        if ns_sub and ns_sub not in cands:
            cands.append(ns_sub)
    if target_objs:
        obj_stems = []
        for o in target_objs:
            so = re.sub(r"^(?:SM|SK)_", "", o.name, flags=re.IGNORECASE)
            so = re.sub(r"_LOD\d+$", "", so, flags=re.IGNORECASE)
            ns_o = _norm_stem(so)
            if ns_o and ns_o not in obj_stems:
                obj_stems.append(ns_o)
        if len(obj_stems) == 1 and obj_stems[0] not in cands:
            cands.append(obj_stems[0])
    return cands


def _find_textures(
    textures,
    prefix: str | None = None,
    mat_name: str = "M_Material",
    target_objs: list | None = None,
    allow_any: bool = False,
) -> tuple[dict[str, str | bool], str | None]:
    items = [textures] if isinstance(textures, str) else list(textures)
    dir_files: list[str] = []
    explicit_files: list[str] = []
    saw_dir = False
    for raw in items:
        path = _resolve_path(raw)
        if os.path.isdir(path):
            saw_dir = True
            dir_files.extend(
                os.path.join(path, fn)
                for fn in sorted(os.listdir(path))
                if fn.lower().endswith(IMG_EXT)
            )
        elif os.path.isfile(path):
            explicit_files.append(path)

    parsed_dir: list[tuple[str, str, int, str]] = []
    for fp in dir_files:
        hit = _parse_texture_filename(fp)
        if hit is not None:
            map_key, spec, astem = hit
            parsed_dir.append((astem, map_key, spec, fp))

    matched_stem: str | None = None
    if prefix is not None:
        pref_norm = _norm_stem(prefix)
        raw_pref = prefix.lower()
        parsed_dir = [
            item for item in parsed_dir
            if item[0] == pref_norm or os.path.basename(item[3]).lower().startswith(raw_pref)
        ]
        explicit_filtered: list[str] = []
        for fp in explicit_files:
            hit = _parse_texture_filename(fp)
            if hit is not None and (hit[2] == pref_norm or os.path.basename(fp).lower().startswith(raw_pref)):
                explicit_filtered.append(fp)
        explicit_files = explicit_filtered
        matched_stem = pref_norm
        if not parsed_dir and not explicit_files:
            raise ValueError(f"no recognizable texture maps matching --prefix {prefix!r} in {textures}")
    elif saw_dir and parsed_dir:
        distinct_stems = sorted({item[0] for item in parsed_dir if item[0]})
        cands = _candidate_stems(mat_name, target_objs or [])
        if len(distinct_stems) > 1:
            chosen = next((c for c in cands if c in distinct_stems), None)
            if chosen is not None:
                parsed_dir = [item for item in parsed_dir if item[0] == chosen]
                matched_stem = chosen
            elif not allow_any:
                raise ValueError(
                    f"multiple asset texture stems found in {textures} ({distinct_stems}) and none match "
                    f"material {mat_name!r} (candidates {cands or ['<none>']}); pass --prefix <stem> or --allow-any"
                )
        elif len(distinct_stems) == 1:
            matched_stem = distinct_stems[0]

    best: dict[str, tuple[int, str]] = {}
    for _, key, spec, fp in parsed_dir:
        if key not in best or spec > best[key][0]:
            best[key] = (spec, fp)
    for fp in explicit_files:
        hit = classify(fp)
        if hit is None:
            continue
        key, spec = hit
        if key not in best or spec > best[key][0]:
            best[key] = (spec, fp)

    maps: dict[str, str | bool] = {k: fp for k, (_, fp) in best.items()}
    if "normal_dx" in maps and "normal" not in maps:
        maps["normal"] = maps["normal_dx"]
        maps["_dx"] = True
    maps.pop("normal_dx", None)
    # Avoid staging unused standalone _AO / _R / _M datablocks when packed _ORM supersedes them.
    if "orm" in maps:
        for sup in ("ao", "roughness", "metallic"):
            maps.pop(sup, None)
    return maps, matched_stem


def _gltf_output_group():
    name = "glTF Material Output"
    grp = bpy.data.node_groups.get(name)
    if grp is None:
        grp = bpy.data.node_groups.new(name, "ShaderNodeTree")
        grp.interface.new_socket("Occlusion", in_out="INPUT", socket_type="NodeSocketFloat")
        grp.nodes.new("NodeGroupOutput")
        grp.nodes.new("NodeGroupInput").location = (-200, 0)
    return grp


def _make_opengl_normal_image(src_path: str) -> bpy.types.Image:
    """Create a packed exportable OpenGL normal image (G = 1 - G) without writing any file on disk."""
    try:
        tmp = bpy.data.images.load(src_path, check_existing=False)
    except (OSError, RuntimeError) as exc:
        raise RuntimeError(f"failed to load DirectX normal map {src_path!r}: {exc}") from None

    try:
        _set_colorspace(tmp, is_data=True)
        w, h = int(tmp.size[0]), int(tmp.size[1])
        if w <= 0 or h <= 0:
            raise ValueError(f"normal image {src_path!r} has invalid dimensions ({w}x{h})")
        buf = np.empty(w * h * 4, dtype=np.float32)
        tmp.pixels.foreach_get(buf)
        px = buf.reshape(h, w, 4)
        px[..., 1] = np.clip(1.0 - px[..., 1], 0.0, 1.0)
        flipped = px.ravel()
    finally:
        bpy.data.images.remove(tmp)

    base_stem = os.path.splitext(os.path.basename(src_path))[0]
    img_name = f"{base_stem}_OpenGL.png"
    og = bpy.data.images.new(img_name, w, h, alpha=False, is_data=True)
    _set_colorspace(og, is_data=True)
    og.pixels.foreach_set(flipped)
    og.pack()
    _set_colorspace(og, is_data=True)
    return og


def _is_outline_material(mat) -> bool:
    return mat is not None and (
        (bool(mat.get("npr_outline_hull")) and mat.get("npr_outline_owner") == "toon_setup")
        or bool(mat.get("npr_outline_hull"))
    )


def _assign_base_material(ob, mat) -> None:
    """Assign `mat` as base material in slot 0 while handling OBJECT-linked slots and outline hulls."""
    mats = ob.data.materials
    if len(ob.material_slots) == 0:
        mats.append(mat)
        ob.material_slots[0].link = "DATA"
        return

    slot0 = ob.material_slots[0]
    eff0 = slot0.material
    data0 = mats[0] if len(mats) > 0 else None

    if not _is_outline_material(eff0) and not _is_outline_material(data0):
        if slot0.link == "OBJECT":
            if ob.data.users > 1:
                slot0.material = mat
            else:
                slot0.link = "DATA"
                if len(mats) == 0:
                    mats.append(mat)
                else:
                    mats[0] = mat
        else:
            if len(mats) == 0:
                mats.append(mat)
            else:
                mats[0] = mat
        return

    outline_mat = eff0 if _is_outline_material(eff0) else data0
    outline_idx = next(
        (i for i in range(1, len(ob.material_slots)) if ob.material_slots[i].material == outline_mat),
        None,
    )
    if outline_idx is None:
        mats.append(outline_mat)
        outline_idx = len(mats) - 1
        ob.material_slots[outline_idx].link = "DATA"

    if slot0.link == "OBJECT" and ob.data.users > 1:
        slot0.material = mat
    else:
        slot0.link = "DATA"
        if len(mats) == 0:
            mats.append(mat)
        else:
            mats[0] = mat

    for mod in ob.modifiers:
        if mod.type == "SOLIDIFY" and (mod.name == "NPR_Outline" or (mod.use_flip_normals and mod.offset > 0)):
            mod.material_offset = outline_idx

    face_attr = ob.data.attributes.get("NPR_OutlineFace")
    if face_attr is not None and face_attr.domain == "FACE":
        for i, poly in enumerate(ob.data.polygons):
            if bool(face_attr.data[i].value):
                poly.material_index = outline_idx


def _canonical_path(path: str) -> str:
    return os.path.realpath(_resolve_path(path))


def _library_dir(lib) -> str:
    """Absolute directory of a (possibly nested) linked library file."""
    path = lib.filepath
    if path.startswith("//"):
        if lib.parent is not None:
            base = _library_dir(lib.parent)
        else:
            base = os.path.dirname(bpy.data.filepath) if bpy.data.filepath else os.getcwd()
        path = os.path.join(base, path[2:])
    return os.path.dirname(os.path.abspath(path))


def _image_real_path(img) -> str:
    """Canonical file of an existing image; `//` paths of linked images are relative to their own library."""
    if img.library is not None and img.filepath.startswith("//"):
        return os.path.realpath(os.path.join(_library_dir(img.library), img.filepath[2:]))
    return _canonical_path(img.filepath)


def _find_matching_existing_image(path_str: str, is_data: bool, path_cache=None) -> bpy.types.Image | None:
    """Reuse an existing FILE image ONLY if both canonical path and colorspace role already match."""
    target_real = _canonical_path(path_str)
    if path_cache is None:
        path_cache = {}
    try:
        target_stat = os.stat(target_real)
    except OSError:
        target_stat = None
    req_interop = "data" if is_data else "srgb_rec709_display"
    req_name = "Non-Color" if is_data else "sRGB"
    for img in bpy.data.images:
        if img.source != "FILE" or img.packed_file is not None or not img.filepath:
            continue
        cs_ok = (
            getattr(img.colorspace_settings, "interop_id", "") == req_interop
            or img.colorspace_settings.name == req_name
        )
        if not cs_ok:
            continue
        if int(img.size[0]) <= 0 or int(img.size[1]) <= 0:
            continue
        if img not in path_cache:
            real = _image_real_path(img)
            try:
                stat = os.stat(real)
            except OSError:
                stat = None
            path_cache[img] = real, stat
        real, stat = path_cache[img]
        if real == target_real or (stat is not None and target_stat is not None and os.path.samestat(stat, target_stat)):
            return img
    return None


def _stage_images(maps: dict[str, str | bool], dx: bool) -> dict[str, tuple[bpy.types.Image, str]]:
    """Pre-load and convert all requested textures privately BEFORE clearing or mutating the target material."""
    data_flags = {
        "basecolor": False,
        "emission": False,
        "orm": True,
        "roughness": True,
        "metallic": True,
        "ao": True,
        "normal": True,
        "opacity": True,
        "height": True,
    }
    staged: dict[str, tuple[bpy.types.Image, str]] = {}
    created_images: list[bpy.types.Image] = []
    path_cache = {}
    try:
        for key, path_val in maps.items():
            if key not in data_flags:
                continue
            path_str = str(path_val)
            is_data = data_flags[key]
            if key == "normal" and dx:
                og_img = _make_opengl_normal_image(path_str)
                created_images.append(og_img)
                staged[key] = (og_img, og_img.colorspace_settings.name)
            else:
                img = _find_matching_existing_image(path_str, is_data, path_cache)
                if img is None:
                    try:
                        img = bpy.data.images.load(path_str, check_existing=False)
                    except (OSError, RuntimeError) as exc:
                        raise RuntimeError(f"failed to load {key} map {path_str!r}: {exc}") from None
                    created_images.append(img)
                    if int(img.size[0]) <= 0 or int(img.size[1]) <= 0:
                        raise ValueError(
                            f"{key} map {path_str!r} has invalid image dimensions ({img.size[0]}x{img.size[1]})"
                        )
                    cs_name = _set_colorspace(img, is_data=is_data)
                else:
                    cs_name = img.colorspace_settings.name
                staged[key] = (img, cs_name)
    except Exception:
        for im in created_images:
            if im.users == 0:
                bpy.data.images.remove(im)
        raise
    return staged


INTERPOLATION_MODES = ("Linear", "Closest", "Cubic", "Smart")
SECONDARY_BSDF_LOBES: dict[str, object] = {
    "Coat Weight": 0.0,
    "Coat Roughness": 0.03,
    "Coat IOR": 1.5,
    "Coat Tint": (1.0, 1.0, 1.0, 1.0),
    "Sheen Weight": 0.0,
    "Sheen Roughness": 0.5,
    "Sheen Tint": (1.0, 1.0, 1.0, 1.0),
    "Subsurface Weight": 0.0,
    "Subsurface Radius": (1.0, 0.2, 0.1),
    "Subsurface Scale": 0.05,
    "Emission Color": (1.0, 1.0, 1.0, 1.0),
    "Emission Strength": 0.0,
}


def _snapshot_secondary_lobes(mat: bpy.types.Material | None) -> dict[str, object]:
    """Capture non-default secondary Principled BSDF lobes (Coat/Sheen/Subsurface/Emission) before rebuilding."""
    if mat is None or mat.node_tree is None:
        return {}
    bsdf = bx.node(mat.node_tree, "BSDF_PRINCIPLED")
    if bsdf is None:
        return {}
    out: dict[str, object] = {}
    for sock_name, default_val in SECONDARY_BSDF_LOBES.items():
        if sock_name not in bsdf.inputs:
            continue
        sock = bsdf.inputs[sock_name]
        if sock.is_linked:
            continue
        val = sock.default_value
        if hasattr(val, "__len__"):
            tup = tuple(float(x) for x in val)
            def_tup = tuple(float(x) for x in default_val)  # type: ignore[arg-type]
            if any(abs(a - b) > 1e-4 for a, b in zip(tup, def_tup)):
                out[sock_name] = tup
        else:
            if abs(float(val) - float(default_val)) > 1e-4:  # type: ignore[arg-type]
                out[sock_name] = float(val)
    return out


def run(
    name: str = "M_Material",
    textures=None,
    prefix: str | None = None,
    allow_any: bool = False,
    preset: str | None = None,
    color=None,
    objects=None,
    tile: float = 1.0,
    uv_map: str | None = None,
    detail_textures=None,
    detail_prefix: str | None = None,
    detail_uv: str | None = None,
    detail_scale: float = 8.0,
    detail_angle_deg: float = 0.0,
    detail_normal_strength: float = 0.5,
    detail_roughness_blend: float = 0.2,
    detail_albedo_blend: float = 0.0,
    interpolation: str = "Linear",
    preserve_lobes: bool = True,
    alpha: str | None = None,
    alpha_cutoff: float = 0.5,
    displacement: str = "bump",
    dx_normal: bool = False,
    thin_wall: bool = False,
    double_sided: bool = False,
) -> dict:
    bx.object_mode()
    if preset and preset not in PRESETS:
        raise ValueError(f"unknown preset {preset!r}; choose from {sorted(PRESETS)}")
    if interpolation not in INTERPOLATION_MODES:
        raise ValueError(f"unknown --interpolation {interpolation!r}; choose from {INTERPOLATION_MODES}")
    if not (0.0 <= float(alpha_cutoff) <= 1.0):
        raise ValueError(f"--alpha-cutoff must be within [0, 1], got {alpha_cutoff}")

    rgba_override = None
    if color is not None:
        if len(color) not in (3, 4):
            raise ValueError("color must contain RGB or RGBA components")
        rgba_override = bx.srgb_to_linear(tuple(float(c) for c in color))

    target_objs = []
    if objects:
        names = [objects] if isinstance(objects, str) else list(objects)
        target_objs = [o for o in bx.objects(names, types=("MESH",)) if o.type == "MESH"]

    maps: dict[str, str | bool] = {}
    matched_stem: str | None = None
    dx = bool(dx_normal)
    if textures:
        maps, matched_stem = _find_textures(
            textures,
            prefix=prefix,
            mat_name=name,
            target_objs=target_objs,
            allow_any=allow_any,
        )
        dx = bool(dx_normal or maps.pop("_dx", False))
        if not maps:
            raise ValueError(f"no recognizable texture maps in {textures}")

    detail_maps: dict[str, str | bool] = {}
    detail_dx = False
    if detail_textures:
        detail_maps, _ = _find_textures(
            detail_textures,
            prefix=detail_prefix,
            mat_name=f"{name}_Detail",
            target_objs=[],
            allow_any=True if detail_prefix is None else allow_any,
        )
        detail_dx = bool(dx_normal or detail_maps.pop("_dx", False))
        if not detail_maps:
            raise ValueError(f"no recognizable detail texture maps in {detail_textures}")

    # Stage ALL image loads and DX->OpenGL conversion BEFORE touching or clearing `mat`.
    staged_images = _stage_images(maps, dx) if maps else {}
    staged_detail = _stage_images(detail_maps, detail_dx) if detail_maps else {}

    existing_mat = bpy.data.materials.get(name)
    prior_lobes: dict[str, object] = {}
    if preserve_lobes and preset is None:
        prior_lobes = _snapshot_secondary_lobes(existing_mat)
        if not prior_lobes and target_objs:
            for s in target_objs[0].material_slots:
                if s.material is not None and not _is_outline_material(s.material):
                    prior_lobes = _snapshot_secondary_lobes(s.material)
                    if prior_lobes:
                        break

    mat = existing_mat or bpy.data.materials.new(name)
    nt = mat.node_tree
    if nt is None:
        raise RuntimeError(f"material {mat.name!r} has no shader node tree")
    nt.nodes.clear()
    for stale_key in ("tx_layers", "tx_layers_lobes"):
        if stale_key in mat:
            del mat[stale_key]

    out = nt.nodes.new("ShaderNodeOutputMaterial")
    out.location = (420, 0)
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.location = (80, 0)
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

    if prior_lobes:
        for sock_name, val in prior_lobes.items():
            if sock_name in bsdf.inputs:
                bsdf.inputs[sock_name].default_value = val

    found: dict[str, object] = {}
    colorspaces: dict[str, str] = {}

    if preset:
        base, rough, metal = PRESETS[preset]
        rgba = rgba_override or (*base, 1.0)
        bsdf.inputs["Base Color"].default_value = rgba
        bsdf.inputs["Roughness"].default_value = rough
        bsdf.inputs["Metallic"].default_value = metal
        mat.diffuse_color = rgba
        mat.roughness = rough
        mat.metallic = metal
        if preset in ("glass", "water"):
            bsdf.inputs["Transmission Weight"].default_value = 1.0
            bsdf.inputs["IOR"].default_value = 1.33 if preset == "water" else 1.5
        elif preset == "skin":
            bsdf.inputs["Subsurface Weight"].default_value = 1.0
            bsdf.inputs["Subsurface Radius"].default_value = (1.0, 0.35, 0.2)
            bsdf.inputs["Subsurface Scale"].default_value = 0.01
        elif preset == "fabric":
            bsdf.inputs["Sheen Weight"].default_value = 0.5
        elif preset == "paint":
            bsdf.inputs["Coat Weight"].default_value = 1.0
            bsdf.inputs["Coat Roughness"].default_value = 0.05
        found["preset"] = preset
    elif rgba_override is not None:
        rgba = rgba_override
        bsdf.inputs["Base Color"].default_value = rgba
        mat.diffuse_color = rgba

    if thin_wall and "Thin Wall" in bsdf.inputs:
        bsdf.inputs["Thin Wall"].default_value = True

    eff_uv0 = uv_map
    if eff_uv0 is None and staged_detail and target_objs and target_objs[0].data.uv_layers:
        eff_uv0 = target_objs[0].data.uv_layers[0].name

    alpha_src = None
    base_bc_out = None
    base_rough_out = None
    base_norm_out = None

    if staged_images:
        if eff_uv0:
            uv0_node = nt.nodes.new("ShaderNodeUVMap")
            uv0_node.uv_map = eff_uv0
            uv0_node.location = (-1300, 0)
            uv0_src = uv0_node.outputs["UV"]
        else:
            coord = nt.nodes.new("ShaderNodeTexCoord")
            coord.location = (-1300, 0)
            uv0_src = coord.outputs["UV"]

        if abs(float(tile) - 1.0) > 1e-6:
            mapping = nt.nodes.new("ShaderNodeMapping")
            mapping.location = (-1100, 0)
            mapping.inputs["Scale"].default_value = (tile, tile, tile)
            nt.links.new(uv0_src, mapping.inputs["Vector"])
            vec0_out = mapping.outputs["Vector"]
        else:
            vec0_out = uv0_src

        def place_tex(key: str, y: int):
            img, cs = staged_images[key]
            tex = nt.nodes.new("ShaderNodeTexImage")
            tex.image = img
            tex.interpolation = interpolation
            tex.location = (-700, y)
            tex.label = key
            nt.links.new(vec0_out, tex.inputs["Vector"])
            if key == "normal" and dx:
                found["normal"] = img.name
                found["normal_source_dx"] = os.path.basename(str(maps[key]))
                found["normal_flipped_from_dx"] = True
                found["normal_packed"] = bool(img.packed_file)
            else:
                found[key] = os.path.basename(str(maps[key]))
            colorspaces[key] = cs
            return tex

        ao_out = None
        if "basecolor" in staged_images:
            bc_tex = place_tex("basecolor", 400)
            base_bc_out = bc_tex.outputs["Color"]
            nt.links.new(base_bc_out, bsdf.inputs["Base Color"])
            if alpha and "opacity" not in staged_images:
                alpha_src = bc_tex.outputs["Alpha"]

        if "orm" in staged_images:
            tex = place_tex("orm", 100)
            sep = nt.nodes.new("ShaderNodeSeparateColor")
            sep.location = (-400, 100)
            nt.links.new(tex.outputs["Color"], sep.inputs["Color"])
            base_rough_out = sep.outputs["Green"]
            nt.links.new(base_rough_out, bsdf.inputs["Roughness"])
            nt.links.new(sep.outputs["Blue"], bsdf.inputs["Metallic"])
            ao_out = sep.outputs["Red"]
        else:
            if "roughness" in staged_images:
                base_rough_out = place_tex("roughness", 100).outputs["Color"]
                nt.links.new(base_rough_out, bsdf.inputs["Roughness"])
            if "metallic" in staged_images:
                nt.links.new(place_tex("metallic", -100).outputs["Color"], bsdf.inputs["Metallic"])
            if "ao" in staged_images:
                ao_out = place_tex("ao", 250).outputs["Color"]

        if ao_out is not None:
            grp = nt.nodes.new("ShaderNodeGroup")
            grp.node_tree = _gltf_output_group()
            grp.location = (420, -250)
            nt.links.new(ao_out, grp.inputs["Occlusion"])

        if "normal" in staged_images:
            nm = nt.nodes.new("ShaderNodeNormalMap")
            if eff_uv0:
                nm.uv_map = eff_uv0
            nm.location = (-200, -350)
            tex = place_tex("normal", -350)
            nt.links.new(tex.outputs["Color"], nm.inputs["Color"])
            base_norm_out = nm.outputs["Normal"]
            nt.links.new(base_norm_out, bsdf.inputs["Normal"])

        if "emission" in staged_images:
            nt.links.new(place_tex("emission", -550).outputs["Color"], bsdf.inputs["Emission Color"])
            bsdf.inputs["Emission Strength"].default_value = 1.0

        if "opacity" in staged_images:
            alpha_src = place_tex("opacity", -750).outputs["Color"]

        if "height" in staged_images:
            ht = place_tex("height", -950)
            disp = nt.nodes.new("ShaderNodeDisplacement")
            disp.location = (200, -500)
            disp.inputs["Scale"].default_value = 0.02
            disp.inputs["Midlevel"].default_value = 0.5
            nt.links.new(ht.outputs["Color"], disp.inputs["Height"])
            nt.links.new(disp.outputs["Displacement"], out.inputs["Displacement"])
            mat.displacement_method = "BOTH" if displacement == "both" else "BUMP"

    if staged_detail:
        eff_detail_uv = detail_uv
        if eff_detail_uv is None and target_objs and len(target_objs[0].data.uv_layers) > 1:
            eff_detail_uv = target_objs[0].data.uv_layers[1].name
        eff_detail_uv = eff_detail_uv or "UVMap_Detail"

        uv1_node = nt.nodes.new("ShaderNodeUVMap")
        uv1_node.uv_map = eff_detail_uv
        uv1_node.location = (-1300, -1200)
        if abs(float(detail_scale) - 1.0) > 1e-6 or abs(float(detail_angle_deg)) > 1e-6:
            d_map = nt.nodes.new("ShaderNodeMapping")
            d_map.location = (-1100, -1200)
            d_map.inputs["Scale"].default_value = (float(detail_scale), float(detail_scale), 1.0)
            d_map.inputs["Rotation"].default_value = (0.0, 0.0, math.radians(float(detail_angle_deg)))
            nt.links.new(uv1_node.outputs["UV"], d_map.inputs["Vector"])
            vec1_out = d_map.outputs["Vector"]
        else:
            vec1_out = uv1_node.outputs["UV"]

        detail_found: dict[str, str] = {}

        def place_detail_tex(dkey: str, y: int):
            dimg, dcs = staged_detail[dkey]
            dtex = nt.nodes.new("ShaderNodeTexImage")
            dtex.image = dimg
            dtex.interpolation = interpolation
            dtex.location = (-700, y)
            dtex.label = f"detail_{dkey}"
            nt.links.new(vec1_out, dtex.inputs["Vector"])
            detail_found[dkey] = dimg.name if (dkey == "normal" and detail_dx) else os.path.basename(str(detail_maps[dkey]))
            colorspaces[f"detail_{dkey}"] = dcs
            return dtex

        if "basecolor" in staged_detail and float(detail_albedo_blend) > 1e-5:
            dbc = place_detail_tex("basecolor", -1150)
            if base_bc_out is not None:
                mix_bc = nt.nodes.new("ShaderNodeMix")
                mix_bc.data_type = "RGBA"
                mix_bc.blend_type = "MULTIPLY"
                mix_bc.location = (-220, 350)
                mix_bc.inputs[0].default_value = float(detail_albedo_blend)
                nt.links.new(base_bc_out, mix_bc.inputs[6])
                nt.links.new(dbc.outputs["Color"], mix_bc.inputs[7])
                nt.links.new(mix_bc.outputs[2], bsdf.inputs["Base Color"])
            else:
                nt.links.new(dbc.outputs["Color"], bsdf.inputs["Base Color"])

        detail_rough_sock = None
        if "orm" in staged_detail:
            dorm = place_detail_tex("orm", -1350)
            dsep = nt.nodes.new("ShaderNodeSeparateColor")
            dsep.location = (-450, -1350)
            nt.links.new(dorm.outputs["Color"], dsep.inputs["Color"])
            detail_rough_sock = dsep.outputs["Green"]
        elif "roughness" in staged_detail:
            detail_rough_sock = place_detail_tex("roughness", -1350).outputs["Color"]

        if detail_rough_sock is not None:
            if base_rough_out is not None and float(detail_roughness_blend) > 1e-5:
                mix_r = nt.nodes.new("ShaderNodeMix")
                mix_r.data_type = "FLOAT"
                mix_r.location = (-180, 80)
                mix_r.inputs[0].default_value = float(detail_roughness_blend)
                nt.links.new(base_rough_out, mix_r.inputs[2])
                nt.links.new(detail_rough_sock, mix_r.inputs[3])
                nt.links.new(mix_r.outputs[0], bsdf.inputs["Roughness"])
            elif base_rough_out is None:
                nt.links.new(detail_rough_sock, bsdf.inputs["Roughness"])

        if "normal" in staged_detail:
            dtex_n = place_detail_tex("normal", -1550)
            dnm = nt.nodes.new("ShaderNodeNormalMap")
            dnm.uv_map = eff_detail_uv
            dnm.inputs["Strength"].default_value = float(detail_normal_strength)
            dnm.location = (-360, -1550)
            nt.links.new(dtex_n.outputs["Color"], dnm.inputs["Color"])
            if base_norm_out is None:
                # Direct single NormalMap on UV1 -> glTF 2.0 exports normalTexture with texCoord = 1!
                nt.links.new(dnm.outputs["Normal"], bsdf.inputs["Normal"])
            else:
                # Combine world-space perturbed normals: normalize(N_base + N_detail - N_geom)
                geo_n = nt.nodes.new("ShaderNodeNewGeometry")
                geo_n.location = (-360, -1750)
                v_add = nt.nodes.new("ShaderNodeVectorMath")
                v_add.operation = "ADD"
                v_add.location = (-180, -1450)
                nt.links.new(base_norm_out, v_add.inputs[0])
                nt.links.new(dnm.outputs["Normal"], v_add.inputs[1])
                v_sub = nt.nodes.new("ShaderNodeVectorMath")
                v_sub.operation = "SUBTRACT"
                v_sub.location = (-60, -1450)
                nt.links.new(v_add.outputs["Vector"], v_sub.inputs[0])
                nt.links.new(geo_n.outputs["Normal"], v_sub.inputs[1])
                v_norm = nt.nodes.new("ShaderNodeVectorMath")
                v_norm.operation = "NORMALIZE"
                v_norm.location = (20, -1450)
                nt.links.new(v_sub.outputs["Vector"], v_norm.inputs[0])
                nt.links.new(v_norm.outputs["Vector"], bsdf.inputs["Normal"])

        found["detail_maps"] = detail_found
        found["detail_uv"] = eff_detail_uv

    gltf_alpha_mode = "OPAQUE"
    if alpha_src is not None:
        if alpha == "clip":
            thresh = nt.nodes.new("ShaderNodeMath")
            thresh.operation = "GREATER_THAN"
            thresh.label = "Alpha Clip Mask"
            thresh.location = (-220, -750)
            thresh.inputs[1].default_value = float(alpha_cutoff)
            nt.links.new(alpha_src, thresh.inputs[0])
            nt.links.new(thresh.outputs["Value"], bsdf.inputs["Alpha"])
            gltf_alpha_mode = "MASK"
        else:
            nt.links.new(alpha_src, bsdf.inputs["Alpha"])
            gltf_alpha_mode = "BLEND"

    if alpha:
        mat.surface_render_method = "BLENDED" if alpha == "blend" else "DITHERED"
    else:
        mat.surface_render_method = "DITHERED"

    # Default single-sided culling for opaque/cutout game materials unless --thin-wall / --double-sided / BLEND.
    is_transmissive = preset in ("glass", "water") or gltf_alpha_mode == "BLEND"
    mat.use_backface_culling = not (thin_wall or double_sided or is_transmissive)

    assigned: list[str] = []
    for ob in target_objs:
        _assign_base_material(ob, mat)
        assigned.append(ob.name)

    res: dict[str, object] = {
        "ok": True,
        "material": mat.name,
        "maps": found,
        "colorspaces": colorspaces,
        "interpolation": interpolation,
        "alpha_mode": gltf_alpha_mode,
        "backface_culling": mat.use_backface_culling,
        "surface_render_method": mat.surface_render_method,
        "assigned": assigned,
    }
    if prior_lobes:
        res["preserved_lobes"] = sorted(prior_lobes.keys())
    if matched_stem:
        res["matched_stem"] = matched_stem
    if gltf_alpha_mode == "MASK":
        res["alpha_cutoff"] = round(float(alpha_cutoff), 4)
    return res


if __name__ == "__main__":
    p = bx.add_common(bx.parser(__doc__))
    p.add_argument("--name", default="M_Material")
    p.add_argument("--textures", nargs="*", default=None)
    p.add_argument("--prefix", default=None, help="asset texture stem filter for multi-asset directories")
    p.add_argument("--allow-any", action="store_true", help="allow binding across un-matched stems in shared folders")
    p.add_argument("--preset", choices=sorted(PRESETS), default=None)
    p.add_argument("--color", nargs=3, type=float, default=None, help="sRGB 0-1 override")
    p.add_argument("--tile", type=float, default=1.0)
    p.add_argument("--uv-map", default=None, help="explicit base UV map name (UV0)")
    p.add_argument("--detail-textures", nargs="*", default=None, help="secondary detail texture directory or files (UV1)")
    p.add_argument("--detail-prefix", default=None, help="asset stem filter for --detail-textures")
    p.add_argument("--detail-uv", default=None, help="secondary detail UV map name (default: UVMap_Detail)")
    p.add_argument("--detail-scale", type=float, default=8.0, help="repeating detail UV scale")
    p.add_argument("--detail-angle", dest="detail_angle_deg", type=float, default=0.0, help="detail UV rotation in degrees")
    p.add_argument("--detail-normal-strength", type=float, default=0.5, help="detail normal map strength")
    p.add_argument("--detail-roughness-blend", type=float, default=0.2, help="detail roughness mix factor")
    p.add_argument("--detail-albedo-blend", type=float, default=0.0, help="detail albedo multiply factor")
    p.add_argument("--interpolation", choices=list(INTERPOLATION_MODES), default="Linear",
                   help="texture sampler interpolation (Closest exports glTF NEAREST 9728)")
    p.add_argument("--no-preserve-lobes", dest="preserve_lobes", action="store_false",
                   help="do not carry over secondary Principled BSDF lobes when rebuilding existing materials")
    p.add_argument("--alpha", choices=["clip", "blend"], default=None)
    p.add_argument("--alpha-cutoff", type=float, default=0.5, help="glTF MASK alphaCutoff for --alpha clip")
    p.add_argument("--displacement", choices=["bump", "both"], default="bump")
    p.add_argument("--dx-normal", action="store_true")
    p.add_argument("--thin-wall", action="store_true")
    p.add_argument("--double-sided", action="store_true", help="disable backface culling on opaque/cutout materials")
    bx.cli(run, p)
