"""Extract game-ready clothing shells from a character body with deform-only weight transfer, masking, static drape, and poke-through check.

Extracts faces from a body vertex group (--group) or world-Z band (--zmin/--zmax), offsets
outward along normals, transfers and normalizes ONLY deform-bone skin weights from the body's
Armature (utility masks like Torso/Hidden_* never steal bone weight or influence slots), adds
an optional hidden-body Mask modifier (--hide-body), optionally settles and bakes static drape
folds (--drape N; immediately applied to static geometry, not runtime cloth physics), optionally
copies body shape keys (--morphs), and measures pose poke-through (--check).
Preflights output object and body-mask ownership so pre-existing artist meshes, the body mesh
itself, and unowned `Hidden_<name>` vertex groups or Mask modifiers are never overwritten.

Usage:
  blender -b char.blend -P garment.py -- --body Body (--group Torso | --zmin 0.9 --zmax 1.5)
      [--name Shirt] [--offset 0.008] [--thickness 0.003] [--rim-only | --full-shell] [--subdiv 0]
      [--max-influences 4] [--hide-body] [--drape 0] [--morphs] [--no-sync-morphs] [--bake-morphs] [--frames 1 60] [--save out.blend]
  blender -b char.blend -P garment.py -- --body Body --bake-morphs [--name Shirt] [--frames 1 60] [--save out.blend]
  blender -b char.blend -P garment.py -- --check Shirt --body Body [--rest]
  MCP: import garment; print(garment.run(body="Body", zmin=0.9, zmax=1.5, name="Shirt", hide_body=True, morphs=True))
"""
from __future__ import annotations

import json
import os
import sys

import bmesh
import bpy
import numpy as np
from mathutils import Vector
from mathutils.bvhtree import BVHTree

sys.dont_write_bytecode = True  # before the first local import on a raw Blender -P invocation
sys.path.insert(0, os.path.dirname(__file__))
import _bpyx as bx  # noqa: E402


def _load_owned_masks(body: bpy.types.Object) -> dict[str, dict[str, str]]:
    raw = body.get("garment_body_masks")
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            pass
    return {}


def _save_owned_masks(body: bpy.types.Object, masks: dict[str, dict[str, str]]) -> None:
    body["garment_body_masks"] = json.dumps(masks, sort_keys=True)


def _preflight_output(name: str, body: bpy.types.Object, hide_body: bool = False) -> None:
    """Verify output object and optional body mask names will not overwrite unowned artist data."""
    if not name:
        raise ValueError("--name must be non-empty")
    if name == body.name:
        raise ValueError(f"garment output name {name!r} collides with source body {body.name!r}")
    existing = bpy.data.objects.get(name)
    if existing is not None:
        is_owned = (
            existing.type == "MESH"
            and existing.get("garment_owner") == "garment"
            and existing.get("garment_source") == body.name
        )
        if not is_owned:
            raise ValueError(
                f"refusing to overwrite existing object {name!r} not owned by garment.py for body {body.name!r}"
            )
    if hide_body:
        gname = f"Hidden_{name}"
        owned = _load_owned_masks(body).get(name)
        owned_rec = owned if isinstance(owned, dict) else {}
        if gname in body.vertex_groups and owned_rec.get("group") != gname:
            raise ValueError(
                f"refusing to overwrite existing vertex group {gname!r} on {body.name!r} not owned by garment.py"
            )
        existing_mod = body.modifiers.get(gname)
        if existing_mod is not None and not (
            owned_rec.get("modifier") == gname and existing_mod.type == "MASK"
        ):
            raise ValueError(
                f"refusing to overwrite existing modifier {gname!r} on {body.name!r} not owned by garment.py"
            )


def _region_verts(body: bpy.types.Object, group: str | None, zmin: float | None, zmax: float | None) -> set[int]:
    me = body.data
    if group:
        if group not in body.vertex_groups:
            raise KeyError(f"vertex group {group!r} not found on {body.name}")
        gi = body.vertex_groups[group].index
        return {v.index for v in me.vertices if any(g.group == gi and g.weight > 0.5 for g in v.groups)}
    if zmin is None or zmax is None:
        raise ValueError("specify --group or both --zmin and --zmax")
    mw = body.matrix_world
    return {v.index for v in me.vertices if zmin <= (mw @ v.co).z <= zmax}


def _extract_shell(body: bpy.types.Object, verts: set[int], name: str, offset: float) -> bpy.types.Object:
    """Copy faces inside `verts` into world space and push outward along vertex normals."""
    bm = bmesh.new()
    try:
        bm.from_mesh(body.data)
        bm.transform(body.matrix_world)
        bm.normal_update()
        drop = [f for f in bm.faces if not all(v.index in verts for v in f.verts)]
        if drop:
            bmesh.ops.delete(bm, geom=drop, context="FACES")
        if len(bm.faces) == 0:
            raise ValueError("selected region contains no complete faces")
        for v in bm.verts:
            v.co += v.normal * offset
        me = bpy.data.meshes.new(name)
        bm.to_mesh(me)
        me.update()
    finally:
        bm.free()

    ob = bpy.data.objects.get(name)
    if ob is None:
        ob = bpy.data.objects.new(name, me)
        bpy.context.scene.collection.objects.link(ob)
    else:
        old_me = ob.data if ob.type == "MESH" else None
        ob.modifiers.clear()
        # Detach from outgoing (possibly multi-user) mesh before clearing vertex groups.
        ob.data = me
        ob.vertex_groups.clear()
        if old_me is not None and old_me.users == 0:
            bpy.data.meshes.remove(old_me)
    ob.parent = None
    ob.matrix_parent_inverse.identity()
    ob.matrix_world.identity()
    ob["garment_owner"] = "garment"
    ob["garment_source"] = body.name
    return ob


def _transfer_deform_weights(
    garment: bpy.types.Object,
    body: bpy.types.Object,
    arm: bpy.types.Object,
    max_inf: int,
    clean_eps: float = 0.001,
) -> dict[str, object]:
    """Transfer, clean, limit, and normalize ONLY deform-bone vertex groups from `arm`."""
    deform_names = {b.name for b in arm.data.bones if b.use_deform}
    body_deform_groups = [vg.name for vg in body.vertex_groups if vg.name in deform_names]
    if not body_deform_groups:
        return {
            "deform_groups": 0,
            "max_influences_actual": 0,
            "deform_weight_sum_range": [0.0, 0.0],
            "unweighted_verts": len(garment.data.vertices),
        }

    # Mirror all body vertex group names before Data Transfer so Blender maps indices 1:1 cleanly.
    for vg in body.vertex_groups:
        if vg.name not in garment.vertex_groups:
            garment.vertex_groups.new(name=vg.name)

    # Temporarily disable body Mask modifiers (e.g. Hidden_<garment>) so Data Transfer sees full body faces.
    mask_state = [(m, m.show_viewport) for m in body.modifiers if m.type == "MASK" and m.show_viewport]
    try:
        for m, _ in mask_state:
            m.show_viewport = False
        dt = garment.modifiers.new("Weights", "DATA_TRANSFER")
        dt.object = body
        dt.use_object_transform = True
        dt.use_vert_data = True
        dt.data_types_verts = {"VGROUP_WEIGHTS"}
        dt.vert_mapping = "POLYINTERP_NEAREST"
        dt.layers_vgroup_select_src = "ALL"
        dt.layers_vgroup_select_dst = "NAME"

        bx.select_only([garment])
        with bx.obj_ctx(garment):
            bpy.ops.object.modifier_move_to_index(modifier=dt.name, index=0)
            bpy.ops.object.modifier_apply(modifier=dt.name)
    finally:
        for m, prev in mask_state:
            m.show_viewport = prev

    # Remove non-deform mask groups (e.g. Torso, Hidden_*) via Blender API so dvert indices stay valid.
    for vg in list(garment.vertex_groups):
        if vg.name not in deform_names:
            garment.vertex_groups.remove(vg)

    # Exact deform-only clean -> top-K limit -> normalize per vertex.
    gid_to_vg = {vg.index: vg for vg in garment.vertex_groups if vg.name in deform_names}
    me = garment.data
    limit = max(1, int(max_inf))
    max_actual = 0
    unweighted = 0
    min_sum = float("inf")
    max_sum = 0.0

    for v in me.vertices:
        pairs = [(g.group, g.weight) for g in v.groups if g.group in gid_to_vg and g.weight >= clean_eps]
        all_gids = [g.group for g in v.groups if g.group in gid_to_vg]
        if not pairs:
            for gid in all_gids:
                gid_to_vg[gid].remove([v.index])
            unweighted += 1
            continue
        pairs.sort(key=lambda item: item[1], reverse=True)
        keep = pairs[:limit]
        keep_ids = {gid for gid, _ in keep}
        for gid in all_gids:
            if gid not in keep_ids:
                gid_to_vg[gid].remove([v.index])
        total = sum(w for _, w in keep)
        if total > 0.0:
            inv = 1.0 / total
            for gid, w in keep:
                gid_to_vg[gid].add([v.index], w * inv, "REPLACE")
        # Measure resulting deform weights directly from the mesh vertex.
        final_ws = [g.weight for g in v.groups if g.group in gid_to_vg and g.weight > 1e-6]
        max_actual = max(max_actual, len(final_ws))
        wsum = sum(final_ws)
        min_sum = min(min_sum, wsum)
        max_sum = max(max_sum, wsum)

    if min_sum == float("inf"):
        min_sum = 0.0

    return {
        "deform_groups": len(garment.vertex_groups),
        "max_influences_actual": max_actual,
        "deform_weight_sum_range": [round(min_sum, 4), round(max_sum, 4)],
        "unweighted_verts": unweighted,
    }


def _hide_body(body: bpy.types.Object, verts: set[int], name: str, inset: int = 1) -> tuple[str, int]:
    """Create an inset vertex group and Mask modifier hiding body faces under the garment."""
    me = body.data
    keep = set(verts)
    for _ in range(inset):
        border = {v for e in me.edges for v in e.vertices if (e.vertices[0] in keep) != (e.vertices[1] in keep)}
        keep -= border
    gname = f"Hidden_{name}"
    vg = body.vertex_groups.get(gname) or body.vertex_groups.new(name=gname)
    if len(me.vertices):
        vg.remove(range(len(me.vertices)))
    if keep:
        vg.add(sorted(keep), 1.0, "REPLACE")
    md = body.modifiers.get(gname) or body.modifiers.new(gname, "MASK")
    md.vertex_group = gname
    md.invert_vertex_group = True
    masks = _load_owned_masks(body)
    masks[name] = {"group": gname, "modifier": md.name}
    _save_owned_masks(body, masks)
    return gname, len(keep)


def _bake_static_drape(garment: bpy.types.Object, body: bpy.types.Object, frames: int, pin_frac: float = 0.08) -> None:
    """Settle static folds for `frames` against the body and bake immediately into the mesh."""
    me = garment.data
    zs = np.array([(garment.matrix_world @ v.co).z for v in me.vertices], dtype=np.float32)
    z_span = float(zs.max() - zs.min())
    top_cut = float(zs.max()) - z_span * pin_frac
    pin = garment.vertex_groups.new(name="Pin")
    pin_name = pin.name
    pin.add([i for i, z in enumerate(zs) if z >= top_cut], 1.0, "REPLACE")

    cl = garment.modifiers.new("Drape", "CLOTH")
    s = cl.settings
    s.quality = 8
    s.mass = 0.15
    s.tension_stiffness = 15.0
    s.bending_stiffness = 0.5
    s.vertex_group_mass = pin.name
    cl.collision_settings.distance_min = 0.003
    cl.collision_settings.use_self_collision = False

    col_mod_name = None
    mask_state = [(m, m.show_viewport) for m in body.modifiers if m.type == "MASK" and m.show_viewport]
    for m, _ in mask_state:
        m.show_viewport = False
    if not any(m.type == "COLLISION" for m in body.modifiers):
        col_mod = body.modifiers.new("TempGarmentCollision", "COLLISION")
        col_mod_name = col_mod.name
    prev_thickness = body.collision.thickness_outer if body.collision is not None else None

    sc = bpy.context.scene
    f0 = sc.frame_current
    try:
        if prev_thickness is not None:
            body.collision.thickness_outer = 0.003
        cl.point_cache.frame_start = f0
        cl.point_cache.frame_end = f0 + frames
        for frame in range(f0, f0 + frames + 1):
            sc.frame_set(frame)
        bx.apply_modifiers(garment, [cl.name])
    finally:
        if prev_thickness is not None:
            body.collision.thickness_outer = prev_thickness
        sc.frame_set(f0)
        if col_mod_name and col_mod_name in body.modifiers:
            body.modifiers.remove(body.modifiers[col_mod_name])
        for m, prev in mask_state:
            m.show_viewport = prev
        if pin_name in garment.vertex_groups:
            garment.vertex_groups.remove(garment.vertex_groups[pin_name])


def _copy_shape_key_drivers(src_ob: bpy.types.Object, dst_ob: bpy.types.Object) -> int:
    """Mirror live shape-key drivers (pose JCMs & controller props) from `src_ob` onto matching keys on `dst_ob`."""
    src_sk = src_ob.data.shape_keys if src_ob.data else None
    dst_sk = dst_ob.data.shape_keys if dst_ob.data else None
    if src_sk is None or dst_sk is None or src_sk.animation_data is None:
        return 0
    copied = 0
    for src_fc in src_sk.animation_data.drivers:
        dpath = src_fc.data_path
        if not (dpath.startswith('key_blocks["') and dpath.endswith('"].value')):
            continue
        kname = dpath[len('key_blocks["') : -len('"].value')].replace('\\"', '"').replace("\\\\", "\\")
        if kname not in dst_sk.key_blocks:
            continue
        dst_kb = dst_sk.key_blocks[kname]
        dst_kb.driver_remove("value")
        dst_fc = dst_kb.driver_add("value")
        dst_fc.mute = src_fc.mute
        s_drv = src_fc.driver
        d_drv = dst_fc.driver
        d_drv.type = s_drv.type
        d_drv.expression = s_drv.expression
        d_drv.use_self = s_drv.use_self
        for s_var in s_drv.variables:
            d_var = d_drv.variables.new()
            d_var.name = s_var.name
            d_var.type = s_var.type
            for idx, s_tgt in enumerate(s_var.targets):
                if idx >= len(d_var.targets):
                    break
                d_tgt = d_var.targets[idx]
                try:
                    if d_var.type == "SINGLE_PROP":
                        d_tgt.id_type = s_tgt.id_type
                except Exception:
                    pass
                d_tgt.id = s_tgt.id
                d_tgt.bone_target = s_tgt.bone_target
                d_tgt.data_path = s_tgt.data_path
                d_tgt.transform_type = s_tgt.transform_type
                d_tgt.transform_space = s_tgt.transform_space
                d_tgt.rotation_mode = s_tgt.rotation_mode
        if len(src_fc.keyframe_points) > 0:
            for mod in list(dst_fc.modifiers):
                dst_fc.modifiers.remove(mod)
            dst_fc.keyframe_points.clear()
            for kp in src_fc.keyframe_points:
                nkp = dst_fc.keyframe_points.insert(kp.co.x, kp.co.y)
                nkp.interpolation = kp.interpolation
            dst_fc.extrapolation = src_fc.extrapolation
            dst_fc.update()
        copied += 1
    return copied


def sync_morph_clips(
    body: bpy.types.Object | str,
    garments: list[bpy.types.Object | str] | None = None,
    frames=None,
    step: int = 1,
) -> dict[str, object]:
    """Synchronize and bake shared/driven morph clips across `body` and follower `garments`."""
    import bake_action

    bod = bpy.data.objects[body] if isinstance(body, str) else body
    if garments:
        g_obs = [bpy.data.objects[g] if isinstance(g, str) else g for g in garments]
    else:
        g_obs = [
            o for o in bpy.context.scene.objects
            if o is not None
            and o.type == "MESH"
            and o is not bod
            and o.data is not None
            and o.data.shape_keys is not None
            and (
                o.get("garment_source") == bod.name
                or bool({kb.name for kb in o.data.shape_keys.key_blocks[1:]} & {
                    kb.name for kb in (bod.data.shape_keys.key_blocks[1:] if bod.data.shape_keys else ())
                })
            )
        ]
    for g_ob in g_obs:
        _copy_shape_key_drivers(bod, g_ob)

    arm = next(
        (m.object for m in bod.modifiers if m.type == "ARMATURE" and m.object and m.object.type == "ARMATURE"),
        None,
    )
    mesh_names = [bod.name, *(g.name for g in g_obs)]
    has_nla = bool(
        (arm is not None and arm.animation_data is not None and len(arm.animation_data.nla_tracks) > 0)
        or (bod.data.shape_keys and bod.data.shape_keys.animation_data and len(bod.data.shape_keys.animation_data.nla_tracks) > 0)
    )
    return bake_action.sync_morph_clips(
        meshes=mesh_names,
        armature=arm.name if arm is not None else None,
        frames=frames,
        step=step,
        create_nla_tracks=has_nla,
    )


def transfer_morphs(garment: bpy.types.Object, body: bpy.types.Object, sync_anim: bool = True) -> list[str]:
    """Mirror body shape keys onto garment via rest-pose Surface Deform (isolating active anim/drivers during bind)."""
    keys = body.data.shape_keys
    if keys is None or len(keys.key_blocks) < 2:
        return []
    arm = next((m.object for m in body.modifiers if m.type == "ARMATURE" and m.object), None)
    prev_pos = arm.data.pose_position if arm else None
    mask_state = [(m, m.show_viewport) for m in body.modifiers if m.type == "MASK" and m.show_viewport]
    adt = keys.animation_data
    prev_act = adt.action if adt is not None else None
    prev_slot = adt.action_slot if adt is not None else None
    prev_nla = bool(adt.use_nla) if adt is not None else False
    drv_mutes = [(fc, fc.mute) for fc in adt.drivers] if adt is not None else []
    vals = {kb.name: kb.value for kb in keys.key_blocks}
    sd = garment.modifiers.new("FollowBody", "SURFACE_DEFORM")
    sd.target = body
    done: list[str] = []
    try:
        for m, _ in mask_state:
            m.show_viewport = False
        if adt is not None:
            adt.action = None
            adt.use_nla = False
            for fc, _ in drv_mutes:
                fc.mute = True
        if arm is not None:
            arm.data.pose_position = "REST"
        for kb in keys.key_blocks:
            kb.value = 0.0
        bpy.context.view_layer.update()
        bx.select_only([garment])
        with bx.obj_ctx(garment):
            bpy.ops.object.modifier_move_to_index(modifier=sd.name, index=0)
            bpy.context.view_layer.update()
            bpy.ops.object.surfacedeform_bind(modifier=sd.name)
            if not sd.is_bound:
                raise RuntimeError(f"Surface Deform failed to bind {garment.name} to {body.name}")
            if garment.data.shape_keys is None:
                garment.shape_key_add(name="Basis", from_mix=False)
            for kb in keys.key_blocks[1:]:
                kb.value = 1.0
                bpy.context.view_layer.update()
                bpy.ops.object.modifier_apply_as_shapekey(modifier=sd.name, keep_modifier=True)
                gk = garment.data.shape_keys.key_blocks[-1]
                gk.name = kb.name
                gk.value = vals[kb.name]
                kb.value = 0.0
                done.append(kb.name)
    finally:
        if sd.name in garment.modifiers:
            garment.modifiers.remove(garment.modifiers[sd.name])
        for m, prev in mask_state:
            m.show_viewport = prev
        for kb in keys.key_blocks:
            kb.value = vals[kb.name]
        if adt is not None:
            adt.action = prev_act
            if prev_act is not None and prev_slot is not None:
                adt.action_slot = prev_slot
            adt.use_nla = prev_nla
            for fc, pm in drv_mutes:
                fc.mute = pm
        if arm is not None and prev_pos is not None:
            arm.data.pose_position = prev_pos
        bpy.context.view_layer.update()

    if done and sync_anim:
        _copy_shape_key_drivers(body, garment)
        if adt is not None and (prev_act is not None or len(adt.nla_tracks) > 0):
            sync_morph_clips(body, [garment])
    return done


def _apply_thickness_clean(
    garment: bpy.types.Object,
    thickness: float,
    offset: float,
    rim_only: bool = True,
) -> None:
    """Apply rim-only turn-under (or full shell) Solidify into mesh geometry and unfold zero-area rim UVs."""
    so = garment.modifiers.new("Thickness", "SOLIDIFY")
    if rim_only and offset > 0.0:
        # Turn cuff/collar/hem rim inward toward skin without exceeding 85% of the ease offset.
        so.thickness = min(float(thickness), max(float(offset) * 0.85, 0.0005))
        so.offset = -1.0
    else:
        so.thickness = float(thickness)
        so.offset = 1.0
    so.use_rim = True
    so.use_rim_only = bool(rim_only)
    so.use_even_offset = True
    so.use_quality_normals = True
    bx.apply_modifiers(garment, [so.name])

    # Solidify duplicates boundary loop UVs onto rim quads (zero UV area); nudge inner rim loop UVs slightly.
    me = garment.data
    if not me.uv_layers:
        return
    bm = bmesh.new()
    try:
        bm.from_mesh(me)
        uv_layer = bm.loops.layers.uv.active
        if uv_layer is None:
            return
        for f in bm.faces:
            if len(f.loops) != 4:
                continue
            pts = [lp[uv_layer].uv for lp in f.loops]
            area2 = sum(
                pts[i].x * pts[(i + 1) % 4].y - pts[(i + 1) % 4].x * pts[i].y
                for i in range(4)
            )
            if abs(area2) >= 1e-10:
                continue
            # Identify the shared UV edge direction and nudge the duplicate pair orthogonally inside [0.001, 0.999].
            d01 = pts[1] - pts[0]
            d12 = pts[2] - pts[1]
            if d01.length >= d12.length and d01.length > 1e-7:
                perp = Vector((-d01.y, d01.x)).normalized() * 0.002
                target_loops = (f.loops[2], f.loops[3])
            elif d12.length > 1e-7:
                perp = Vector((-d12.y, d12.x)).normalized() * 0.002
                target_loops = (f.loops[3], f.loops[0])
            else:
                continue
            mid = (pts[0] + pts[1] + pts[2] + pts[3]) * 0.25
            if (mid + perp).x < 0.001 or (mid + perp).x > 0.999 or (mid + perp).y < 0.001 or (mid + perp).y > 0.999:
                perp = -perp
            for lp in target_loops:
                uv = lp[uv_layer].uv + perp
                lp[uv_layer].uv = (min(max(uv.x, 0.001), 0.999), min(max(uv.y, 0.001), 0.999))
        bm.to_mesh(me)
        me.update()
    finally:
        bm.free()


def penetration(
    garment: bpy.types.Object,
    body: bpy.types.Object,
    tol: float = 0.0005,
    reach: float = 0.1,
    rest: bool = False,
) -> dict:
    """Measure evaluated body vertices poking into or through the garment shell."""
    arm = next(
        (m.object for m in body.modifiers if m.type == "ARMATURE" and m.object and m.object.type == "ARMATURE"),
        None,
    )
    prev_pos = arm.data.pose_position if (rest and arm is not None) else None
    g_mask_name = f"Hidden_{garment.name}"
    mask_state = [
        (m, m.show_viewport)
        for m in body.modifiers
        if m.type == "MASK" and m.show_viewport and (m.name == g_mask_name or m.vertex_group == g_mask_name)
    ]
    bme = None
    be = None
    try:
        if arm is not None and rest:
            arm.data.pose_position = "REST"
        for m, _ in mask_state:
            m.show_viewport = False
        if rest or mask_state:
            bpy.context.view_layer.update()

        depsgraph = bpy.context.evaluated_depsgraph_get()
        ge, be = garment.evaluated_get(depsgraph), body.evaluated_get(depsgraph)
        bme = be.to_mesh()
        body_tree = BVHTree.FromObject(body, depsgraph)
        garment_tree = BVHTree.FromObject(garment, depsgraph)

        gmw = garment.matrix_world
        ginv = gmw.inverted()
        ginv_3 = ginv.to_3x3()
        gmw_nrm = gmw.to_3x3().inverted().transposed()
        bmw = body.matrix_world
        bmw_nrm = bmw.to_3x3().inverted().transposed()

        n_poke = covered = 0
        worst = 0.0
        max_inward_cap = min(float(reach), 0.035)

        for v in bme.vertices:
            n_b = v.normal.copy()
            if n_b.length < 1e-8:
                continue
            n_b.normalize()
            p_w = bmw @ v.co
            n_w = bmw_nrm @ n_b
            if n_w.length < 1e-8:
                continue
            n_w.normalize()

            # Bound inward raycast to <45% of local body limb thickness so thin wrists/ankles/collars
            # never hit the opposite side's garment wall through the body interior.
            inward_reach_w = max_inward_cap
            b_loc, b_hn, _, _ = body_tree.ray_cast(v.co - n_b * 1e-4, -n_b, float(reach) * 2.5)
            if b_loc is not None and b_hn.dot(n_b) < 0.0:
                chord_w = (bmw @ b_loc - p_w).length
                inward_reach_w = min(inward_reach_w, max(chord_w * 0.45, float(tol) * 2.0))

            p_g = ginv @ p_w
            dir_out_g = ginv_3 @ n_w
            scale_g = dir_out_g.length
            if scale_g < 1e-8:
                continue
            dir_out_g.normalize()
            dir_in_g = -dir_out_g

            loc_o, hn_o, _, _ = garment_tree.ray_cast(p_g, dir_out_g, float(reach) * scale_g)
            loc_i, hn_i, _, _ = garment_tree.ray_cast(p_g, dir_in_g, inward_reach_w * scale_g)
            hit_o, hit_i = loc_o is not None, loc_i is not None

            d_o = (gmw @ loc_o - p_w).length if hit_o else None
            hn_o_w = (gmw_nrm @ hn_o).normalized() if (hit_o and hn_o.length > 1e-8) else None

            d_i = (gmw @ loc_i - p_w).length if hit_i else None
            hn_i_w = (gmw_nrm @ hn_i).normalized() if (hit_i and hn_i.length > 1e-8) else None

            # Distinguish real poke-through from opposite-facing walls using hit-face normal alignment.
            ray_in_w = -n_w
            poked_outside = (
                d_i is not None
                and hn_i_w is not None
                and hn_i_w.dot(ray_in_w) < -0.1  # hit outer-facing garment wall behind skin vertex
                and (d_o is None or d_i < d_o)
            )
            poked_inside_shell = (
                d_i is not None
                and d_o is not None
                and hn_i_w is not None
                and hn_o_w is not None
                and hn_i_w.dot(ray_in_w) > 0.1   # hit inner solidify wall from inside the shell
                and hn_o_w.dot(n_w) > 0.1        # enclosed by outer solidify wall ahead of skin vertex
            )

            if d_o is None and not poked_outside:
                continue
            covered += 1
            if poked_outside or poked_inside_shell:
                n_poke += 1
                worst = max(worst, float(d_i))
            elif d_o is not None and d_o < tol:
                n_poke += 1
                worst = max(worst, float(tol - d_o))

        return {"covered_verts": covered, "poke_verts": n_poke, "poke_max_m": round(worst, 5)}
    finally:
        if bme is not None and be is not None:
            be.to_mesh_clear()
        for m, prev in mask_state:
            m.show_viewport = prev
        if arm is not None and prev_pos is not None:
            arm.data.pose_position = prev_pos
        if (rest and arm is not None) or mask_state:
            bpy.context.view_layer.update()


def run(
    body: str | None = None,
    group: str | None = None,
    zmin: float | None = None,
    zmax: float | None = None,
    name: str = "Garment",
    offset: float = 0.008,
    thickness: float = 0.003,
    rim_only: bool = True,
    subdiv: int = 0,
    max_influences: int = 4,
    hide_body: bool = False,
    drape: int = 0,
    morphs: bool = False,
    sync_morphs: bool = True,
    bake_morphs: bool = False,
    frames=None,
    check: str | None = None,
    rest: bool = False,
) -> dict:
    bx.object_mode()
    if not body or body not in bpy.data.objects:
        raise KeyError(f"body object {body!r} not found")
    bod = bpy.data.objects[body]
    if check:
        if check not in bpy.data.objects:
            raise KeyError(f"garment object {check!r} not found")
        if bake_morphs:
            sync_info = sync_morph_clips(bod, [bpy.data.objects[check]], frames=frames)
            return {
                "ok": True,
                "garment": check,
                "morph_sync": sync_info,
                **penetration(bpy.data.objects[check], bod, rest=bool(rest)),
            }
        return {"ok": True, "garment": check, **penetration(bpy.data.objects[check], bod, rest=bool(rest))}
    if bake_morphs and group is None and (zmin is None or zmax is None):
        target_garments = [bpy.data.objects[name]] if name in bpy.data.objects and name != bod.name else None
        return sync_morph_clips(bod, target_garments, frames=frames)

    _preflight_output(name, bod, hide_body=bool(hide_body))

    arm = next(
        (m.object for m in bod.modifiers if m.type == "ARMATURE" and m.object and m.object.type == "ARMATURE"),
        None,
    )
    prev_pose_pos = arm.data.pose_position if arm is not None else None
    try:
        if arm is not None:
            arm.data.pose_position = "REST"
            bpy.context.view_layer.update()

        verts = _region_verts(bod, group, zmin, zmax)
        if not verts:
            raise ValueError("selected body region is empty")

        garment_ob = _extract_shell(bod, verts, name, float(offset))
        res: dict[str, object] = {
            "ok": True,
            "garment": garment_ob.name,
            "region_verts": len(verts),
            "offset_m": float(offset),
            "thickness_m": float(thickness),
            "rim_only": bool(rim_only),
        }

        # 1. Apply Subdiv BEFORE static drape so subdivided vertices participate in cloth folding.
        if subdiv:
            sd = garment_ob.modifiers.new("Subdiv", "SUBSURF")
            sd.levels = sd.render_levels = int(subdiv)
            bx.apply_modifiers(garment_ob, [sd.name])
            res["subdiv_applied"] = int(subdiv)

        # 2. Bake static drape folds into base mesh geometry.
        if drape:
            _bake_static_drape(garment_ob, bod, int(drape))
            res["static_drape_frames_baked"] = int(drape)

        # 3. Apply Thickness (rim-only cuff/hem or full shell) BEFORE morph transfer & skinning
        #    so transferred shape keys survive GLB/FBX export with zero live constructive modifiers.
        if thickness > 0:
            _apply_thickness_clean(garment_ob, float(thickness), float(offset), rim_only=bool(rim_only))

        # 4. Transfer body morphs onto finalized static garment topology ( postponing anim/driver sync until Armature is attached).
        if morphs:
            res["morphs"] = transfer_morphs(garment_ob, bod, sync_anim=False)

        # 5. Bind to Armature and transfer normalized deform-only weights.
        if arm is not None:
            am = garment_ob.modifiers.new("Armature", "ARMATURE")
            am.object = arm
            garment_ob.parent = arm
            garment_ob.matrix_parent_inverse = arm.matrix_world.inverted()
            res["armature"] = arm.name
            if bod.vertex_groups:
                wstats = _transfer_deform_weights(garment_ob, bod, arm, int(max_influences))
                res["vertex_groups"] = len(garment_ob.vertex_groups)
                res["max_influences"] = int(max_influences)
                res.update(wstats)

        # 6. Run rest-pose penetration check BEFORE enabling the body's Hidden_<name> Mask modifier.
        bpy.context.view_layer.update()
        res.update(penetration(garment_ob, bod, rest=True))
        if res["poke_verts"]:
            res["warning"] = "body pokes through garment: increase --offset, smooth body region, or enable --hide-body"

        # 7. Enable Hidden_<name> Mask modifier on body last.
        if hide_body:
            res["hidden_group"], res["hidden_verts"] = _hide_body(bod, verts, name)
            bpy.context.view_layer.update()
    finally:
        if arm is not None and prev_pose_pos is not None:
            arm.data.pose_position = prev_pose_pos
            bpy.context.view_layer.update()

    # 8. Synchronize live shape-key drivers & KEY ActionSlot clips AFTER restoring POSE mode so driven JCMs sample live poses!
    if (morphs and sync_morphs) or bake_morphs:
        if garment_ob.data.shape_keys is not None and len(garment_ob.data.shape_keys.key_blocks) >= 2:
            copied_drv = _copy_shape_key_drivers(bod, garment_ob)
            if copied_drv:
                res["morph_drivers_synced"] = copied_drv
            bod_sk = bod.data.shape_keys
            has_anim_or_drv = bool(
                bake_morphs
                or (
                    bod_sk is not None
                    and bod_sk.animation_data is not None
                    and (bod_sk.animation_data.action is not None or len(bod_sk.animation_data.nla_tracks) > 0)
                )
            )
            if has_anim_or_drv:
                res["morph_sync"] = sync_morph_clips(bod, [garment_ob], frames=frames)

    return res


if __name__ == "__main__":
    p = bx.parser(__doc__)
    p.add_argument("--body", required=True, help="character body mesh name")
    p.add_argument("--group", default=None, help="body vertex group defining garment region")
    p.add_argument("--zmin", type=float, default=None, help="world-Z lower bound for garment region")
    p.add_argument("--zmax", type=float, default=None, help="world-Z upper bound for garment region")
    p.add_argument("--name", default="Garment", help="output garment mesh name")
    p.add_argument("--offset", type=float, default=0.008, help="ease gap from skin along normals (m)")
    p.add_argument("--thickness", type=float, default=0.003, help="solidify cloth thickness (m)")
    rim_grp = p.add_mutually_exclusive_group()
    rim_grp.add_argument("--rim-only", dest="rim_only", action="store_true", default=True,
                         help="generate cuff/collar/hem rim thickness only without hidden inner shell (default)")
    rim_grp.add_argument("--full-shell", "--no-rim-only", dest="rim_only", action="store_false",
                         help="generate full inner + outer Solidify shell (for open coats/capes with visible lining)")
    p.add_argument("--subdiv", type=int, default=0, help="subdivision levels applied before drape/solidify")
    p.add_argument("--max-influences", type=int, default=4, help="deform bone weight influence cap per vertex")
    p.add_argument("--hide-body", action="store_true", help="add inset Mask modifier hiding covered body faces")
    p.add_argument("--drape", type=int, default=0, help="frames to settle & bake static drape folds (0=off)")
    p.add_argument("--morphs", action="store_true", help="transfer body shape keys via Surface Deform")
    p.add_argument("--no-sync-morphs", dest="sync_morphs", action="store_false", default=True, help="skip automatic synchronization of body shape-key clips/drivers onto garment")
    p.add_argument("--bake-morphs", action="store_true", help="evaluate and bake synchronized Body/Garment/JCM shape-key F-Curves across timeline")
    p.add_argument("--frames", type=int, nargs=2, default=None, help="explicit [start, end] frame range for --bake-morphs")
    p.add_argument("--check", default=None, help="existing garment name to check poke-through against --body")
    p.add_argument("--rest", action="store_true", help="force REST pose during --check evaluation")
    p.add_argument("--save", default=None, help="save modified .blend to this path")
    bx.cli(run, p)
