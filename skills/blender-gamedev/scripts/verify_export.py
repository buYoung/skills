"""Clean-session GLB/glTF/FBX round-trip delivery verifier against manifest flags and/or reference .blend.

Resets to an empty factory scene in headless mode (`read_factory_settings(use_empty=True)`) — or
imports into a temporary collection in live sessions. It accepts GLB/glTF, FBX, OBJ and USD-family
files; choose expectations the format can carry. With a reference, samples use frame numbers,
not an automatic FPS conversion. Checks include:
  - Delivered object, LOD (`_LOD0..N`), and collision proxy (`UCX_`/`UBX_`/`USP_`/`UCP_`/`_COL`) sets
  - Zero leaked authoring helpers (`*_high`, `*_cage`, `*_guide`, `PREVIEW_*`, `WGT-*`, `RIG_*`, `ORG-`/`MCH-`, `_end` leaf bones)
  - Metric world dimensions, `ground_z`, `(1, 1, 1)` armature scale, and per-object pivot origins
  - Deform bone count, Action clip names, and sampled poses / deformed bounds across frames
  - Morph target (`shape_keys`) names, animated frame weights, and non-zero peak deformation deltas
  - `UV0`/`UV1` count, color attributes, custom normals, `'Closest'` (`NEAREST` / `9728`) texture samplers, and PBR textures

Usage:
  blender -b -P verify_export.py -- --file export.glb [--reference-blend src.blend]
      [--expect-objects SM_Chest_LOD0] [--expect-lods 3] [--expect-colliders 1]
      [--expect-bones 28] [--expect-clips Open] [--expect-morphs Open]
      [--expect-uvs 2] [--expect-nearest] [--expect-colors VC_Wind] [--expect-custom-normals]
  MCP: import verify_export; print(verify_export.run(file="/tmp/out.glb", expect_lods=3))
"""
from __future__ import annotations

import json
import math
import os
import re
import struct
import subprocess
import sys
from collections.abc import Sequence

import bpy
import numpy as np
from mathutils import Quaternion, Vector

sys.dont_write_bytecode = True  # before the first local import on a raw Blender -P invocation
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bpyx as bx  # noqa: E402

_LOD_RE = re.compile(r"_LOD\d+$", re.IGNORECASE)
_LOD1_PLUS_RE = re.compile(r"_LOD[1-9]\d*$", re.IGNORECASE)
_COLLIDER_RE = re.compile(r"^(?:UCX|UBX|USP|UCP)_|_COL(?:_\d+)?$", re.IGNORECASE)
_LEAKED_HELPER_RE = re.compile(r"^(?:PREVIEW_|WGT[-_]|RIG[_-])|_(?:high|cage|guide)(?:\.\d+)?$", re.IGNORECASE)
_STRIP_NUMERIC_SUFFIX_RE = re.compile(r"\.\d{3}$")


def _import_fbx(filepath: str):
    if "fbx_import" in dir(bpy.ops.wm):
        return bpy.ops.wm.fbx_import(filepath=filepath)
    return bpy.ops.import_scene.fbx(filepath=filepath)


def _read_gltf_json_header(filepath: str) -> dict | None:
    """Parse raw glTF 2.0 JSON chunk from `.glb` or `.gltf` for sampler/extension/material inspection."""
    ext = os.path.splitext(filepath)[1].lower()
    try:
        if ext == ".gltf":
            with open(filepath, encoding="utf-8") as fh:
                return json.load(fh)
        if ext == ".glb":
            with open(filepath, "rb") as fh:
                header = fh.read(12)
                if len(header) < 12:
                    return None
                magic, _ver, _length = struct.unpack("<III", header)
                if magic != 0x46546C67:  # 'glTF'
                    return None
                chunk_hdr = fh.read(8)
                if len(chunk_hdr) < 8:
                    return None
                chunk_len, chunk_type = struct.unpack("<II", chunk_hdr)
                if chunk_type != 0x4E4F534A:  # 'JSON'
                    return None
                raw_json = fh.read(chunk_len)
                return json.loads(raw_json.decode("utf-8"))
    except (OSError, ValueError, struct.error):
        return None
    return None


def _is_collider_ob(ob: bpy.types.Object) -> bool:
    if bool(ob.get("generated_collider")) or _COLLIDER_RE.search(ob.name):
        return True
    return any(c.name.lower().endswith("_collision") or c.name == "COL_Collision" for c in ob.users_collection)


def _is_helper_ob(ob: bpy.types.Object) -> bool:
    if ob.type == "CURVES":
        return True
    if _LEAKED_HELPER_RE.search(ob.name) or ob.name.lower().startswith("metarig"):
        return True
    if bool(ob.get("is_preview_helper")) or bool(ob.get("is_bake_cage")) or bool(ob.get("is_guide_mesh")):
        return True
    return False


def _eval_meshes_world_bounds(obs: list[bpy.types.Object], per_mesh=None) -> tuple[list[float], float | None]:
    if not obs:
        return [0.0, 0.0, 0.0], None
    bpy.context.view_layer.update()
    depsgraph = bpy.context.evaluated_depsgraph_get()
    xs: list[float] = []
    ys: list[float] = []
    zs: list[float] = []
    for ob in obs:
        if ob.type != "MESH":
            continue
        eo = ob.evaluated_get(depsgraph)
        mw = eo.matrix_world
        if (ob.mode == "OBJECT" and not ob.modifiers and ob.data.shape_keys is None and len(eo.data.vertices)
                and all(mw[i][j] == 0.0 for i in range(3) for j in range(3) if i != j)):
            box = eo.bound_box
            if box and not all(tuple(p) == (-1.0, -1.0, -1.0) for p in box):
                # Corners 0 and 6 are the local minimum and maximum respectively.
                ends = [(box[0][i] * mw[i][i] + mw[i][3], box[6][i] * mw[i][i] + mw[i][3]) for i in range(3)]
                for axis, pair in zip((xs, ys, zs), ends):
                    axis.extend((min(pair), max(pair)))
                if per_mesh is not None:
                    per_mesh[ob.name] = [xs[-2], ys[-2], zs[-2], xs[-1], ys[-1], zs[-1]]
                continue
        me = eo.to_mesh()
        try:
            if not me.vertices:
                continue
            mw = eo.matrix_world
            co = np.empty(len(me.vertices) * 3, dtype=np.float32)
            me.vertices.foreach_get("co", co)
            pts = co.reshape(-1, 3)
            m3 = np.array(mw.to_3x3(), dtype=np.float64)
            tr = np.array(mw.translation, dtype=np.float64)
            w_pts = pts.astype(np.float64) @ m3.T + tr
            xs.append(float(w_pts[:, 0].min()))
            xs.append(float(w_pts[:, 0].max()))
            ys.append(float(w_pts[:, 1].min()))
            ys.append(float(w_pts[:, 1].max()))
            zs.append(float(w_pts[:, 2].min()))
            zs.append(float(w_pts[:, 2].max()))
            if per_mesh is not None:
                per_mesh[ob.name] = [xs[-2], ys[-2], zs[-2], xs[-1], ys[-1], zs[-1]]
        finally:
            eo.to_mesh_clear()
    if not xs:
        return [0.0, 0.0, 0.0], None
    dims = [round(max(xs) - min(xs), 5), round(max(ys) - min(ys), 5), round(max(zs) - min(zs), 5)]
    return dims, round(min(zs), 5)


def _trace_pbr_textures(mat: bpy.types.Material) -> dict:
    """Inspect connected PBR image nodes, interpolation filters, and missing files on `mat`."""
    info = {
        "textures": [],
        "interpolations": {},
        "sockets": [],
        "missing_files": [],
    }
    if mat is None or mat.node_tree is None:
        return info

    seen_nodes: set[int] = set()

    def _walk_tree(nt, active: frozenset[int]) -> None:
        for node in nt.nodes:
            if getattr(node, "mute", False):
                continue
            if node.type == "TEX_IMAGE":
                if node.as_pointer() in seen_nodes:
                    continue
                seen_nodes.add(node.as_pointer())
                linked = any(o.is_linked for o in node.outputs)
                if not linked:
                    continue
                img = node.image
                interp = getattr(node, "interpolation", "Linear")
                if img is not None:
                    info["textures"].append(img.name)
                    info["interpolations"][img.name] = interp
                    if img.source == "FILE" and not img.packed_file and not os.path.exists(bpy.path.abspath(img.filepath)):
                        info["missing_files"].append(img.filepath)
                else:
                    info["interpolations"][node.name] = interp
                for out_s in node.outputs:
                    for lk in out_s.links:
                        to_n = lk.to_node
                        if to_n.type in ("BSDF_PRINCIPLED", "NORMAL_MAP", "EMISSION"):
                            info["sockets"].append(f"{to_n.type}.{lk.to_socket.name}")
                        elif to_n.type == "SEPARATE_COLOR":
                            info["sockets"].append("ORM_SEPARATE")
            elif node.type == "GROUP" and getattr(node, "node_tree", None) is not None:
                inner = node.node_tree
                if inner.as_pointer() not in active:
                    _walk_tree(inner, active | {inner.as_pointer()})

    _walk_tree(mat.node_tree, frozenset({mat.node_tree.as_pointer()}))
    info["textures"] = sorted(set(info["textures"]))
    info["sockets"] = sorted(set(info["sockets"]))
    return info


def _typed_names(reference, imported):
    """Exact IDs win; only use a unique Blender duplicate suffix of the same type."""
    available = set(imported)
    mapped = {n: n for n in reference if n in available}
    available.difference_update(mapped.values())
    for name in reference:
        if name not in mapped:
            aliases = [n for n in available if _strip_dup_suffix(n) == name]
            if len(aliases) == 1:
                mapped[name] = aliases[0]
                available.remove(aliases[0])
    return mapped


def _sample_clip(clip, actors, actions, sample, frames):
    """Select the clip's own slots, even when another Action is currently playing."""
    candidates = [a for a in actions if _clip_matches(clip, [a.name, _strip_dup_suffix(a.name)])]
    saved, used = [], set()
    scene = bpy.context.scene
    frame, sub = scene.frame_current, scene.frame_subframe
    try:
        for actor in actors:
            ad = actor.animation_data
            bindings = []
            if ad is not None:
                bindings = [(ad.action, ad.action_slot)]
                bindings.extend((s.action, s.action_slot) for t in ad.nla_tracks for s in t.strips)
            binding = next(((a, s) for a, s in bindings if a in candidates and s is not None), None)
            if binding is None:
                id_type = "KEY" if isinstance(actor, bpy.types.Key) else "OBJECT"
                possible = [(a, s) for a in candidates for s in a.slots if s.target_id_type == id_type
                            and s.name_display in {actor.name, _strip_dup_suffix(actor.name)}]
                binding = possible[0] if len(possible) == 1 else None
            if binding is None:
                continue
            had_ad = ad is not None
            ad = actor.animation_data_create()
            saved.append((actor, had_ad, ad.action, ad.action_slot, ad.use_nla))
            ad.use_nla = False
            ad.action, ad.action_slot = binding
            used.add(binding[0])
        if not used:
            return {}
        start = int(round(min(a.frame_range[0] for a in used)))
        end = int(round(max(a.frame_range[1] for a in used)))
        return sample(frames or sorted({start, (start + end) // 2, end}))
    finally:
        for actor, had_ad, action, slot, nla in reversed(saved):
            ad = actor.animation_data
            if not had_ad:
                actor.animation_data_clear()
            else:
                ad.action = action
                if action is not None:
                    ad.action_slot = slot
                ad.use_nla = nla
        scene.frame_set(frame, subframe=sub)


def _motion_differences(reference, imported, meshes, rigs, tol):
    """Compare movement from the first sample, not rest-axis differences between formats."""
    if not reference or reference.keys() != imported.keys():
        return {"frames": "clip has no matching playable slots or sample frames"}
    first = min(reference, key=int)
    r0, i0 = reference[first], imported[first]
    differences = {}

    def moved(target, fr, a, a0, b, b0):
        if max(abs((x-x0) - (y-y0)) for x, x0, y, y0 in zip(a, a0, b, b0)) > tol:
            differences.setdefault(target, fr)

    def turned(target, fr, a, a0, b, b0):
        ra = Quaternion(a) @ Quaternion(a0).inverted()
        rb = Quaternion(b) @ Quaternion(b0).inverted()
        angle = ra.rotation_difference(rb).angle
        if min(angle, 2 * math.pi - angle) > math.radians(1):
            differences.setdefault(target, fr)

    for fr, r in reference.items():
        i = imported[fr]
        for n, m in meshes.items():
            if n in r["bounds"] and m in i["bounds"] and n in r0["bounds"] and m in i0["bounds"]:
                moved(n, fr, r["bounds"][n], r0["bounds"][n], i["bounds"][m], i0["bounds"][m])
            turned(n, fr, r["rotations"][n], r0["rotations"][n], i["rotations"][m], i0["rotations"][m])
            for key, v in r["morph_weights"].get(n, {}).items():
                w = i["morph_weights"].get(m, {}).get(key)
                if w is not None and abs(v - w) > 0.01:
                    differences.setdefault(f"{n}.{key}", fr)
        for n, m in rigs.items():
            for bone in r["bones"][n].keys() & i["bones"][m].keys():
                p, q = r["bones"][n][bone]
                p0, q0 = r0["bones"][n][bone]
                t, u = i["bones"][m][bone]
                t0, u0 = i0["bones"][m][bone]
                moved(f"{n}.{bone}", fr, p, p0, t, t0)
                turned(f"{n}.{bone}", fr, q, q0, u, u0)
    return differences


def _collect_scene_snapshot(
    target_obs: list[bpy.types.Object],
    actions_pool: list[bpy.types.Action],
    sample_frames: Sequence[int] | None = None,
    filter_helpers_for_ref: bool = False,
    compare_motion: bool = False,
    clip_frames: dict | None = None,
    static_frame: Sequence[float] | None = None,
) -> dict:
    """Build a structured delivery snapshot for either a reference `.blend` or an imported export."""
    sc = bpy.context.scene
    saved_frame, saved_subframe = sc.frame_current, sc.frame_subframe

    obs = [o for o in target_obs if not _is_helper_ob(o)] if filter_helpers_for_ref else list(target_obs)
    leaked_helpers = [o.name for o in obs if _is_helper_ob(o)]
    arm_obs = [
        o for o in obs
        if o.type == "ARMATURE" and not (filter_helpers_for_ref and _is_helper_ob(o))
    ]
    # Exclude glTF importer auto-generated `pose_bone.custom_shape` widget meshes (e.g. `Icosphere`).
    bone_shape_ptrs = {
        pb.custom_shape.as_pointer()
        for arm in arm_obs
        if arm.pose is not None
        for pb in arm.pose.bones
        if pb.custom_shape is not None
    }
    mesh_obs = [o for o in obs if o.type == "MESH" and not _is_helper_ob(o) and o.as_pointer() not in bone_shape_ptrs]
    collider_obs = [o for o in mesh_obs if _is_collider_ob(o)]
    render_meshes = [o for o in mesh_obs if not _is_collider_ob(o)]
    lod_obs = [o for o in render_meshes if bool(o.get("generated_lod")) or _LOD_RE.search(o.name)]
    primary_render = [
        o for o in render_meshes
        if not (bool(o.get("generated_lod")) or _LOD1_PLUS_RE.search(o.name))
    ] or render_meshes

    # Temporarily ensure primary_render & lod_obs are unhidden so depsgraph evaluates transforms/morphs cleanly.
    prev_hide = [(o, o.hide_viewport, o.hide_get()) for o in obs]
    try:
        for o in render_meshes + arm_obs:
            o.hide_viewport = False
            o.hide_set(False)
        bpy.context.view_layer.update()

        if static_frame is not None:
            sc.frame_set(int(static_frame[0]), subframe=float(static_frame[1]))
        comparison_frame = [sc.frame_current, sc.frame_subframe]
        dims, ground_z = _eval_meshes_world_bounds(primary_render)
        pivots = {o.name: bx.r(tuple(o.matrix_world.translation), 4) for o in render_meshes}
        neg_scales = [o.name for o in obs if o.matrix_world.determinant() < 0.0]

        armature_info: dict[str, dict] = {}
        max_deform_bones = 0
        for arm in arm_obs:
            bones = arm.data.bones
            deform_cnt = sum(1 for b in bones if b.use_deform)
            ctrl_bones = [b.name for b in bones if b.name.startswith(("ORG-", "MCH-"))]
            leaf_bones = [b.name for b in bones if b.name.endswith("_end")]
            arm_scale = bx.r(tuple(arm.matrix_world.to_scale()), 4)
            max_deform_bones = max(max_deform_bones, deform_cnt)
            armature_info[arm.name] = {
                "deform_bones": deform_cnt,
                "deform_names": sorted(b.name for b in bones if b.use_deform),
                "nondeform_names": sorted(b.name for b in bones if not b.use_deform),
                "total_bones": len(bones),
                "ctrl_bones": ctrl_bones,
                "leaf_bones": leaf_bones,
                "world_scale": arm_scale,
            }

        morph_map: dict[str, list[str]] = {}
        morph_peak_deltas: dict[str, dict[str, float]] = {}
        uv_counts: dict[str, int] = {}
        color_attrs: dict[str, list[str]] = {}
        custom_normals: dict[str, bool] = {}
        used_mats: set[bpy.types.Material] = set()

        for ob in render_meshes:
            me = ob.data
            uv_counts[ob.name] = len(me.uv_layers)
            c_names = [a.name for a in getattr(me, "color_attributes", ())]
            if c_names:
                color_attrs[ob.name] = c_names
            custom_normals[ob.name] = bool(me.has_custom_normals)
            for s in ob.material_slots:
                if s.material is not None:
                    used_mats.add(s.material)
            for m in me.materials:
                if m is not None:
                    used_mats.add(m)
            if me.shape_keys is not None and len(me.shape_keys.key_blocks) > 1:
                ref_kb = me.shape_keys.reference_key or me.shape_keys.key_blocks[0]
                k_names = [kb.name for kb in me.shape_keys.key_blocks if kb != ref_kb]
                morph_map[ob.name] = k_names
                b_co = np.empty(len(me.vertices) * 3, dtype=np.float32)
                ref_kb.data.foreach_get("co", b_co)
                b_arr = b_co.reshape(-1, 3)
                peaks: dict[str, float] = {}
                for kn in k_names:
                    kb = me.shape_keys.key_blocks[kn]
                    k_co = np.empty(len(me.vertices) * 3, dtype=np.float32)
                    kb.data.foreach_get("co", k_co)
                    max_d = float(np.linalg.norm(k_co.reshape(-1, 3) - b_arr, axis=1).max()) if len(b_arr) else 0.0
                    peaks[kn] = round(max_d, 6)
                morph_peak_deltas[ob.name] = peaks

        mat_summary: dict[str, dict] = {}
        all_textures: set[str] = set()
        nearest_textures: set[str] = set()
        missing_textures: list[str] = []
        pbr_sockets: set[str] = set()
        for mat in sorted(used_mats, key=lambda m: m.name):
            tinfo = _trace_pbr_textures(mat)
            mat_summary[mat.name] = tinfo
            all_textures.update(tinfo["textures"])
            pbr_sockets.update(tinfo["sockets"])
            missing_textures.extend(tinfo["missing_files"])
            for tname, interp in tinfo["interpolations"].items():
                if interp == "Closest":
                    nearest_textures.add(tname)

        # Clips & sampled timeline poses/morphs/bounds
        clip_names = sorted(a.name for a in actions_pool)
        f_start = int(sc.frame_start)
        f_end = int(sc.frame_end)
        if actions_pool:
            ranges = [a.frame_range for a in actions_pool if a.frame_range[1] > a.frame_range[0]]
            if ranges:
                f_start = int(round(min(r[0] for r in ranges)))
                f_end = int(round(max(r[1] for r in ranges)))
        f_mid = (f_start + f_end) // 2
        frames_to_sample = list(sample_frames) if sample_frames else sorted({f_start, f_mid, f_end})

        def sample(sample_at):
            sampled_frames: dict[str, dict] = {}
            for fr in sample_at:
                sc.frame_set(int(fr))
                bpy.context.view_layer.update()
                bounds = {} if compare_motion else None
                f_dims, f_gz = _eval_meshes_world_bounds(primary_render, bounds)
                f_morphs: dict[str, dict[str, float]] = {}
                for ob in render_meshes:
                    if ob.data.shape_keys is not None and len(ob.data.shape_keys.key_blocks) > 1:
                        ref_kb = ob.data.shape_keys.reference_key or ob.data.shape_keys.key_blocks[0]
                        f_morphs[ob.name] = {
                            kb.name: round(float(kb.value), 4)
                            for kb in ob.data.shape_keys.key_blocks
                            if kb != ref_kb
                        }
                f_poses: dict[str, list[float]] = {}
                for arm in arm_obs:
                    if arm.pose and arm.pose.bones:
                        pb = arm.pose.bones[0]
                        head_w = arm.matrix_world @ pb.head
                        f_poses[f"{arm.name}.{pb.name}"] = bx.r(tuple(head_w), 4)
                sampled_frames[str(fr)] = {
                    "dimensions": f_dims,
                    "ground_z": f_gz,
                    "morph_weights": f_morphs,
                    "root_bone_heads": f_poses,
                }
                if compare_motion:
                    sampled_frames[str(fr)].update(
                        bounds=bounds,
                        rotations={o.name: list(o.matrix_world.to_quaternion()) for o in render_meshes},
                        bones={arm.name: {b.name: [list(arm.matrix_world @ b.head),
                                                   list((arm.matrix_world @ b.matrix).to_quaternion())]
                                          for b in arm.pose.bones if b.bone.use_deform} for arm in arm_obs},
                    )
            return sampled_frames

        sampled_frames = sample(frames_to_sample)
        actors = list(dict.fromkeys([*obs, *(o.data.shape_keys for o in render_meshes if o.data.shape_keys)]))
        sampled_clips = {clip: _sample_clip(clip, actors, actions_pool, sample, times)
                         for clip, times in (clip_frames or {}).items()}

        return {
            "all_objects": sorted(o.name for o in obs if o.as_pointer() not in bone_shape_ptrs),
            "render_meshes": sorted(o.name for o in render_meshes),
            "primary_meshes": sorted(o.name for o in primary_render),
            "lods": sorted(o.name for o in lod_obs),
            "colliders": sorted(o.name for o in collider_obs),
            "leaked_helpers": sorted(leaked_helpers),
            "negative_scale_objects": sorted(neg_scales),
            "dimensions": dims,
            "ground_z": ground_z,
            "pivots": pivots,
            "armatures": armature_info,
            "deform_bones": max_deform_bones,
            "clips": clip_names,
            "morphs": morph_map,
            "morph_peak_deltas": morph_peak_deltas,
            "uv_counts": uv_counts,
            "color_attributes": color_attrs,
            "custom_normals": custom_normals,
            "materials": mat_summary,
            "textures": sorted(all_textures),
            "nearest_textures": sorted(nearest_textures),
            "pbr_sockets": sorted(pbr_sockets),
            "missing_textures": sorted(set(missing_textures)),
            "sampled_frames": sampled_frames,
            "sampled_clips": sampled_clips,
            "comparison_frame": comparison_frame,
        }
    finally:
        sc.frame_set(saved_frame, subframe=saved_subframe)
        for o, hv, hg in prev_hide:
            if o.name in bpy.data.objects:
                o.hide_viewport = hv
                o.hide_set(hg)
        bpy.context.view_layer.update()


def _snapshot_reference_blend_subprocess(ref_path: str, sample_frames: Sequence[int] | None, clip_frames=None) -> dict:
    """Extract reference `.blend` snapshot safely in a separate background Blender process (for live MCP)."""
    script_self = os.path.abspath(__file__)
    expr = (
        f"import sys, json; sys.path.insert(0, {os.path.dirname(script_self)!r}); "
        f"import bpy, verify_export as ve; "
        f"snap = ve._collect_scene_snapshot(list(bpy.context.scene.objects), list(bpy.data.actions), "
        f"sample_frames={list(sample_frames) if sample_frames else None!r}, filter_helpers_for_ref=True, compare_motion=True, clip_frames={clip_frames!r}); "
        f"print('@@REF@@' + json.dumps(snap))"
    )
    proc = subprocess.run(
        [bpy.app.binary_path, "-b", "--factory-startup", ref_path, "--python-expr", expr],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    for line in proc.stdout.splitlines():
        if line.startswith("@@REF@@"):
            return json.loads(line[7:])
    raise RuntimeError(f"failed to extract reference snapshot from {ref_path}")


def _parse_count_or_names(spec) -> tuple[int | None, list[str] | None]:
    if spec is None:
        return None, None
    if isinstance(spec, int) and not isinstance(spec, bool):
        return int(spec), None
    if isinstance(spec, str):
        s = spec.strip()
        return (int(s), None) if s.isdigit() else (None, [s] if s else [])
    items = [str(x) for x in spec]
    if len(items) == 1 and items[0].isdigit():
        return int(items[0]), None
    return None, items


def _clip_matches(expected: str, actual_clips: list[str]) -> bool:
    exp_low = expected.lower()
    for ac in actual_clips:
        ac_low = ac.lower()
        if ac_low == exp_low:
            return True
        # Handle FBX `<Rig>|<Clip>` and glTF `<Object>Action` naming conventions.
        if "|" in ac_low and ac_low.split("|")[-1] == exp_low:
            return True
        if ac_low.endswith(f"_{exp_low}") or ac_low == f"{exp_low}action":
            return True
    return False


def _strip_dup_suffix(name: str) -> str:
    return _STRIP_NUMERIC_SUFFIX_RE.sub("", name)


def run(
    file: str,
    reference_blend: str | None = None,
    expect_objects: Sequence[str] | None = None,
    expect_lods: Sequence[str] | int | None = None,
    expect_colliders: Sequence[str] | int | None = None,
    expect_bones: int | None = None,
    expect_clips: Sequence[str] | None = None,
    expect_morphs: Sequence[str] | None = None,
    expect_uvs: int | None = None,
    expect_nearest: bool = False,
    expect_colors: Sequence[str] | None = None,
    expect_custom_normals: bool = False,
    dim_tol: float = 0.025,
    frames: Sequence[int] | None = None,
    objects=None,
) -> dict:
    if not file:
        raise ValueError("--file is required (path to an exported asset)")
    abs_file = os.path.abspath(bpy.path.abspath(file))
    if not os.path.isfile(abs_file):
        raise FileNotFoundError(f"exported file not found: {abs_file}")
    ext = os.path.splitext(abs_file)[1].lower()
    if ext not in (".glb", ".gltf", ".fbx", ".obj", ".usd", ".usda", ".usdc", ".usdz"):
        raise ValueError(f"unsupported export format {ext!r}; expected .glb, .gltf, .fbx, .obj, or .usd*")

    if expect_objects is None and objects is not None:
        expect_objects = objects

    clip_frames = {c: list(frames) if frames else None for c in expect_clips or []} if reference_blend else {}
    ref_snap: dict | None = None
    if reference_blend:
        abs_ref = os.path.abspath(bpy.path.abspath(reference_blend))
        if not os.path.isfile(abs_ref):
            raise FileNotFoundError(f"reference .blend not found: {abs_ref}")
        if bpy.app.background:
            bpy.ops.wm.open_mainfile(filepath=abs_ref, load_ui=False)
            ref_snap = _collect_scene_snapshot(
                list(bpy.context.scene.objects),
                list(bpy.data.actions),
                sample_frames=frames,
                filter_helpers_for_ref=True, compare_motion=True, clip_frames=clip_frames,
            )
        else:
            ref_snap = _snapshot_reference_blend_subprocess(abs_ref, frames, clip_frames)
        clip_frames = {name: [int(f) for f in seq] for name, seq in ref_snap["sampled_clips"].items()}

    gltf_header = _read_gltf_json_header(abs_file) if ext in (".glb", ".gltf") else None

    # Clean-session import: factory reset in headless mode, isolated temp collection in live MCP!
    live_pre_objs: set[int] = set()
    live_pre_meshes: set[int] = set()
    live_pre_mats: set[int] = set()
    live_pre_arms: set[int] = set()
    live_pre_acts: set[int] = set()
    live_pre_imgs: set[int] = set()
    temp_col: bpy.types.Collection | None = None
    prev_active_layer_col = None

    if bpy.app.background:
        bpy.ops.wm.read_factory_settings(use_empty=True)
    else:
        bx.object_mode()
        live_pre_objs = {o.as_pointer() for o in bpy.data.objects}
        live_pre_meshes = {m.as_pointer() for m in bpy.data.meshes}
        live_pre_mats = {m.as_pointer() for m in bpy.data.materials}
        live_pre_arms = {a.as_pointer() for a in bpy.data.armatures}
        live_pre_acts = {a.as_pointer() for a in bpy.data.actions}
        live_pre_imgs = {i.as_pointer() for i in bpy.data.images}
        temp_col = bpy.data.collections.new("__VERIFY_EXPORT_TMP__")
        bpy.context.scene.collection.children.link(temp_col)
        prev_active_layer_col = bpy.context.view_layer.active_layer_collection
        for lc in bpy.context.view_layer.layer_collection.children:
            if lc.collection == temp_col:
                bpy.context.view_layer.active_layer_collection = lc
                break

    try:
        if ext in (".glb", ".gltf"):
            imp_res = bpy.ops.import_scene.gltf(filepath=abs_file)
        elif ext == ".fbx":
            imp_res = _import_fbx(abs_file)
        elif ext == ".obj":
            imp_res = bpy.ops.wm.obj_import(filepath=abs_file)
        else:
            imp_res = bpy.ops.wm.usd_import(filepath=abs_file)

        if imp_res != {"FINISHED"}:
            return {"ok": False, "pass": False, "file": abs_file, "error": f"importer returned {imp_res}"}

        if bpy.app.background:
            imp_obs = list(bpy.context.scene.objects)
            imp_acts = list(bpy.data.actions)
        else:
            imp_obs = [o for o in bpy.data.objects if o.as_pointer() not in live_pre_objs]
            imp_acts = [a for a in bpy.data.actions if a.as_pointer() not in live_pre_acts]

        sample_at = [int(f) for f in ref_snap["sampled_frames"]] if ref_snap is not None else frames
        snap = _collect_scene_snapshot(imp_obs, imp_acts, sample_frames=sample_at,
                                       compare_motion=ref_snap is not None, clip_frames=clip_frames,
                                       static_frame=ref_snap["comparison_frame"] if ref_snap else None)
    finally:
        if not bpy.app.background:
            if prev_active_layer_col is not None:
                bpy.context.view_layer.active_layer_collection = prev_active_layer_col
            for o in [x for x in list(bpy.data.objects) if x.as_pointer() not in live_pre_objs]:
                bpy.data.objects.remove(o, do_unlink=True)
            if temp_col is not None:
                bpy.data.collections.remove(temp_col)
            for a in [x for x in list(bpy.data.actions) if x.as_pointer() not in live_pre_acts]:
                bpy.data.actions.remove(a)
            for m in [x for x in list(bpy.data.meshes) if x.as_pointer() not in live_pre_meshes]:
                bpy.data.meshes.remove(m)
            for arm in [x for x in list(bpy.data.armatures) if x.as_pointer() not in live_pre_arms]:
                bpy.data.armatures.remove(arm)
            for mat in [x for x in list(bpy.data.materials) if x.as_pointer() not in live_pre_mats]:
                bpy.data.materials.remove(mat)
            for img in [x for x in list(bpy.data.images) if x.as_pointer() not in live_pre_imgs]:
                bpy.data.images.remove(img)

    errors: list[str] = []
    warnings: list[str] = []
    checks: dict[str, object] = {}

    if not snap["all_objects"]:
        errors.append("imported scene contains 0 objects")

    # 1. Leaked authoring helpers & rig hygiene
    if snap["leaked_helpers"]:
        errors.append(f"leaked non-deliverable authoring helper object(s) in export: {snap['leaked_helpers']}")
    if snap["negative_scale_objects"]:
        errors.append(f"negative world scale on imported object(s): {snap['negative_scale_objects']}")
    for arm_name, ainfo in snap["armatures"].items():
        if ainfo["ctrl_bones"]:
            errors.append(f"{arm_name}: leaked Rigify control bones ({len(ainfo['ctrl_bones'])} ORG-/MCH- bones)")
        if ainfo["leaf_bones"]:
            errors.append(f"{arm_name}: leaked FBX _end leaf bones ({len(ainfo['leaf_bones'])}; set add_leaf_bones=False)")
        if any(abs(abs(s) - 1.0) > 1e-2 for s in ainfo["world_scale"]):
            errors.append(f"{arm_name}: non-unit armature world scale {ainfo['world_scale']} (100x/0.01x scale mismatch)")

    if snap["missing_textures"]:
        errors.append(f"missing external texture file(s) after import: {snap['missing_textures']}")

    # Base-name normalized sets for live-session `.001` immunity
    norm_all = {_strip_dup_suffix(n) for n in snap["all_objects"]}
    norm_lods = {_strip_dup_suffix(n) for n in snap["lods"]}
    norm_cols = {_strip_dup_suffix(n) for n in snap["colliders"]}

    # 2. Expected Objects / LODs / Colliders
    if expect_objects is not None:
        missing_obs = [n for n in expect_objects if n not in snap["all_objects"] and n not in norm_all]
        checks["expect_objects"] = {"expected": list(expect_objects), "missing": missing_obs, "pass": not missing_obs}
        if missing_obs:
            errors.append(f"missing expected object(s): {missing_obs}")

    lod_cnt_exp, lod_names_exp = _parse_count_or_names(expect_lods)
    if lod_cnt_exp is not None:
        ok_lod = len(snap["lods"]) == lod_cnt_exp
        checks["expect_lods"] = {"expected_count": lod_cnt_exp, "actual": snap["lods"], "pass": ok_lod}
        if not ok_lod:
            errors.append(f"expected {lod_cnt_exp} LOD object(s), found {len(snap['lods'])}: {snap['lods']}")
    elif lod_names_exp is not None:
        miss_lods = [n for n in lod_names_exp if n not in snap["lods"] and n not in norm_lods]
        checks["expect_lods"] = {"expected": lod_names_exp, "actual": snap["lods"], "missing": miss_lods, "pass": not miss_lods}
        if miss_lods:
            errors.append(f"missing expected LOD(s): {miss_lods}")

    col_cnt_exp, col_names_exp = _parse_count_or_names(expect_colliders)
    if col_cnt_exp is not None:
        ok_col = len(snap["colliders"]) == col_cnt_exp
        checks["expect_colliders"] = {"expected_count": col_cnt_exp, "actual": snap["colliders"], "pass": ok_col}
        if not ok_col:
            errors.append(f"expected {col_cnt_exp} collider(s), found {len(snap['colliders'])}: {snap['colliders']}")
    elif col_names_exp is not None:
        miss_cols = [n for n in col_names_exp if n not in snap["colliders"] and n not in norm_cols]
        checks["expect_colliders"] = {"expected": col_names_exp, "actual": snap["colliders"], "missing": miss_cols, "pass": not miss_cols}
        if miss_cols:
            errors.append(f"missing expected collider(s): {miss_cols}")

    # glTF joints retain names/hierarchy, but not Blender's use_deform flag. Count known
    # reference helper joints separately rather than rejecting a valid non-deforming root.
    rigs = _typed_names(ref_snap["armatures"], snap["armatures"]) if ref_snap else {}
    deform_sets = {n: set(info["deform_names"]) for n, info in snap["armatures"].items()}
    if ext in (".glb", ".gltf") and ref_snap:
        for source, imported in rigs.items():
            deform_sets[imported].difference_update(ref_snap["armatures"][source]["nondeform_names"])
    delivered_deform = max((len(bones) for bones in deform_sets.values()), default=0)
    if expect_bones is not None:
        ok_b = delivered_deform == int(expect_bones)
        checks["expect_bones"] = {"expected": int(expect_bones), "actual": delivered_deform, "pass": ok_b}
        if not ok_b:
            errors.append(f"expected {expect_bones} deform bone(s), found {delivered_deform}")

    if expect_clips is not None:
        miss_clips = [c for c in expect_clips if not _clip_matches(c, snap["clips"])]
        checks["expect_clips"] = {"expected": list(expect_clips), "actual": snap["clips"], "missing": miss_clips, "pass": not miss_clips}
        if miss_clips:
            errors.append(f"missing expected animation clip(s) {miss_clips} (imported: {snap['clips']})")

    # 4. Morph Targets (names + non-zero geometric deformation)
    all_morph_names = sorted({m for ms in snap["morphs"].values() for m in ms})
    if expect_morphs is not None:
        miss_m = [m for m in expect_morphs if m not in all_morph_names]
        zero_m = [
            m for m in expect_morphs
            if m in all_morph_names
            and max((peaks.get(m, 0.0) for peaks in snap["morph_peak_deltas"].values()), default=0.0) <= 1e-5
        ]
        checks["expect_morphs"] = {
            "expected": list(expect_morphs),
            "actual": all_morph_names,
            "missing": miss_m,
            "zero_delta": zero_m,
            "pass": not miss_m and not zero_m,
        }
        if miss_m:
            errors.append(f"missing expected morph target(s): {miss_m} (imported: {all_morph_names})")
        if zero_m:
            errors.append(f"morph target(s) {zero_m} have 0.0 geometric vertex delta after import")

    # 5. UVs, Color Attributes, Custom Normals & NEAREST Sampler
    if expect_uvs is not None:
        under_uv = {k: v for k, v in snap["uv_counts"].items() if v < int(expect_uvs)}
        checks["expect_uvs"] = {"expected_min": int(expect_uvs), "actual": snap["uv_counts"], "pass": not under_uv}
        if under_uv:
            errors.append(f"render mesh(es) have fewer than {expect_uvs} UV map(s): {under_uv}")

    if expect_colors is not None:
        present_colors = {c for cs in snap["color_attributes"].values() for c in cs}
        present_low = {c.lower() for c in present_colors}
        gltf_has_color0 = False
        if ext in (".glb", ".gltf") and gltf_header is not None:
            gltf_has_color0 = any(
                "COLOR_0" in (prim.get("attributes") or {})
                for m_entry in (gltf_header.get("meshes") or [])
                for prim in (m_entry.get("primitives") or [])
            )
        miss_c: list[str] = []
        mapped_color0: list[str] = []
        for c in expect_colors:
            if c in present_colors or c.lower() in present_low:
                continue
            # Standard glTF 2.0 vertex color `COLOR_0` carries no layer name and re-imports as `"Color"`.
            if ext in (".glb", ".gltf") and not c.startswith("_") and ("color" in present_low or gltf_has_color0):
                mapped_color0.append(c)
                continue
            miss_c.append(c)
        checks["expect_colors"] = {
            "expected": list(expect_colors),
            "actual": sorted(present_colors),
            "mapped_to_gltf_COLOR_0": mapped_color0,
            "pass": not miss_c,
        }
        if miss_c:
            errors.append(f"missing expected color attribute(s): {miss_c} (found: {sorted(present_colors)})")

    if expect_custom_normals:
        no_cn = [k for k, v in snap["custom_normals"].items() if not v]
        checks["expect_custom_normals"] = {"missing_on": no_cn, "pass": not no_cn}
        if no_cn:
            errors.append(f"custom split normals missing after import on: {no_cn}")

    gltf_samplers: list[dict] = []
    if gltf_header is not None:
        gltf_samplers = gltf_header.get("samplers") or []
    if expect_nearest:
        has_blender_nearest = bool(snap["nearest_textures"])
        has_gltf_nearest = (
            any(s.get("magFilter") == 9728 for s in gltf_samplers) if gltf_samplers else True
        )
        ok_near = has_blender_nearest and has_gltf_nearest
        checks["expect_nearest"] = {
            "nearest_textures": snap["nearest_textures"],
            "gltf_samplers": gltf_samplers,
            "pass": ok_near,
        }
        if not ok_near:
            errors.append(
                f"expected 'Closest' (NEAREST / 9728) texture filtering, got nearest_textures={snap['nearest_textures']}, "
                f"gltf_samplers={gltf_samplers}"
            )

    # 6. Reference `.blend` Round-Trip Parity Comparison
    if ref_snap is not None:
        ref_checks: dict[str, object] = {}
        mapped = _typed_names(ref_snap["render_meshes"], snap["render_meshes"])
        miss_ref_meshes = [n for n in ref_snap["render_meshes"] if n not in mapped]
        if miss_ref_meshes:
            errors.append(f"delivered render meshes missing vs reference .blend: {miss_ref_meshes}")
        ref_checks["missing_render_meshes"] = miss_ref_meshes

        ref_dims = ref_snap["dimensions"]
        imp_dims = snap["dimensions"]
        max_span = max(max(ref_dims, default=1.0), 1.0)
        dim_err = max(abs(a - b) for a, b in zip(imp_dims, ref_dims))
        tol_abs = max(float(dim_tol) * max_span, 0.005)
        ref_checks["dimension_delta_m"] = round(dim_err, 5)
        if dim_err > tol_abs:
            errors.append(
                f"world dimension mismatch vs reference .blend: imported {imp_dims} vs ref {ref_dims} "
                f"(delta {dim_err:.4f} m > tol {tol_abs:.4f} m)"
            )

        if ref_snap["ground_z"] is not None and snap["ground_z"] is not None:
            gz_err = abs(snap["ground_z"] - ref_snap["ground_z"])
            ref_checks["ground_z_delta_m"] = round(gz_err, 5)
            if gz_err > tol_abs:
                errors.append(f"ground_z mismatch vs reference: imported {snap['ground_z']} vs ref {ref_snap['ground_z']}")

        piv_errs: dict[str, float] = {}
        for oname, rpiv in ref_snap["pivots"].items():
            ipiv = snap["pivots"].get(mapped.get(oname))
            if ipiv is not None:
                pe = math.sqrt(sum((a - b) ** 2 for a, b in zip(ipiv, rpiv)))
                if pe > tol_abs:
                    piv_errs[oname] = round(pe, 5)
        ref_checks["pivot_mismatches"] = piv_errs
        if piv_errs:
            errors.append(f"object pivot origin drift vs reference .blend: {piv_errs}")

        for name, info in ref_snap["armatures"].items():
            imported = rigs.get(name)
            if imported is None:
                errors.append(f"armature missing vs reference: {name!r}")
            elif deform_sets[imported] != set(info["deform_names"]):
                missing = sorted(set(info["deform_names"]) - deform_sets[imported])
                extra = sorted(deform_sets[imported] - set(info["deform_names"]))
                errors.append(f"{name}: deform bones differ vs reference: missing={missing}, extra={extra}")

        missing_morphs = {}
        for name, imported in mapped.items():
            missing = sorted(set(ref_snap["morphs"].get(name, ())) - set(snap["morphs"].get(imported, ())))
            if missing:
                missing_morphs[name] = missing
        ref_checks["missing_mesh_morphs"] = missing_morphs
        if missing_morphs:
            errors.append(f"morph target(s) dropped on reference mesh(es): {missing_morphs}")

        ref_sequences = ref_snap["sampled_clips"] or {"<timeline>": ref_snap["sampled_frames"]}
        imp_sequences = snap["sampled_clips"] or {"<timeline>": snap["sampled_frames"]}
        mismatches = {clip: diff for clip, seq in ref_sequences.items()
                      if (diff := _motion_differences(seq, imp_sequences.get(clip, {}), mapped, rigs, tol_abs))}
        ref_checks["motion_mismatches"] = mismatches
        if mismatches:
            errors.append(f"sampled motion differs vs reference: {mismatches}")

        if ref_snap["nearest_textures"] and not snap["nearest_textures"]:
            if ext in (".glb", ".gltf"):
                errors.append(f"'Closest' (NEAREST) texture filter lost on export for: {ref_snap['nearest_textures']}")
            else:
                warnings.append(
                    f"{ext.upper()} does not preserve 'Closest' (NEAREST) sampler state for {ref_snap['nearest_textures']}; "
                    "set Point/Nearest filter in engine or deliver GLB"
                )

        checks["reference_comparison"] = ref_checks

    gltf_summary = None
    if gltf_header is not None:
        gltf_summary = {
            "extensions_used": gltf_header.get("extensionsUsed", []),
            "materials": [
                {
                    "name": m.get("name"),
                    "alphaMode": m.get("alphaMode", "OPAQUE"),
                    "doubleSided": m.get("doubleSided", False),
                    "unlit": "KHR_materials_unlit" in (m.get("extensions") or {}),
                }
                for m in (gltf_header.get("materials") or [])
            ],
            "samplers": gltf_samplers,
        }

    return {
        "ok": True,
        "pass": not errors,
        "file": abs_file,
        "format": ext.lstrip("."),
        "errors": errors,
        "warnings": warnings,
        "inventory": snap,
        "gltf_header": gltf_summary,
        "checks": checks,
    }


if __name__ == "__main__":
    p = bx.add_common(bx.parser(__doc__), save=False)
    p.add_argument("--file", required=True, help="exported GLB/glTF, FBX, OBJ or USD-family file to verify")
    p.add_argument("--reference-blend", default=None, help="optional source .blend to verify round-trip parity against")
    p.add_argument("--expect-objects", nargs="*", default=None, help="expected deliverable object names")
    p.add_argument("--expect-lods", nargs="*", default=None, help="expected LOD count (e.g. 3) or LOD object names")
    p.add_argument("--expect-colliders", nargs="*", default=None, help="expected collider count or collider names")
    p.add_argument("--expect-bones", type=int, default=None, help="expected deform bone count")
    p.add_argument("--expect-clips", nargs="*", default=None, help="expected animation clip names")
    p.add_argument("--expect-morphs", nargs="*", default=None, help="expected shape-key / morph target names")
    p.add_argument("--expect-uvs", type=int, default=None, help="minimum UV layer count expected on render meshes")
    p.add_argument("--expect-nearest", action="store_true", help="require 'Closest' (NEAREST / glTF 9728) texture filter")
    p.add_argument("--expect-colors", nargs="*", default=None, help="expected vertex color / color attribute names")
    p.add_argument("--expect-custom-normals", action="store_true", help="require custom split normals on render meshes")
    p.add_argument("--dim-tol", type=float, default=0.025, help="relative dimension/pivot tolerance vs --reference-blend")
    p.add_argument("--frames", nargs="*", type=int, default=None, help="explicit timeline frames to sample")
    bx.cli(run, p)
