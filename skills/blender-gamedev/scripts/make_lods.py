"""Generate an LOD chain (<base>_LOD1..N) via Collapse Decimate while preserving UVs, evaluated world pivots, and rigs.

Default ratios halve triangle count per level: [0.5, 0.25, 0.125]. Optional --cleanup merges
doubles, dissolves degenerate faces, and removes loose vertices on each LOD working copy without
mutating LOD0 (use --cleanup-source only when pre-bake LOD0 cleanup is explicitly desired).
Verified toon_setup NPR outline hulls/modifiers are stripped before decimation so distant LODs do
not pay 2x triangles/draw calls or fail QA (--keep-outline-lod1 optionally preserves/rebuilds a
verified outline on LOD1 while stripping LOD2+). Optional --transfer-normals projects LOD0 custom
corner normals onto LOD1+ via Data Transfer so baked MikkTSpace normal maps and FWN shading hold.
Preflights source/target identities so source LODs and unrelated objects or children are never
overwritten or deleted, preserves skin weights across repeated rebuilds, and matches evaluated
world pivots even on parented or constrained sources.
The requested ratios describe the full chain. On success, obsolete generated levels of this
source are removed; unrelated meshes and levels with child objects are never deleted.
Only modifiers BEFORE the first Armature modifier are baked into the LOD rest mesh; the Armature
modifier(s) and every modifier after them are recreated live on the LOD in the same order, so
deformation order (e.g. Armature -> Mirror / Subdivision / Corrective Smooth) matches the source.
Tail modifiers bound to the source's vertex indices, bind data, caches or simulations (Surface/Mesh/
Laplacian Deform, Hook, Mesh Cache, Multires, Cloth, Soft Body, Corrective Smooth with BIND, ...)
cannot be carried onto a decimated mesh and are refused before any change. Keyed or driven live
modifiers are refused too, because a copy keeps only the current frame's values.

Usage:
  blender -b asset.blend -P make_lods.py -- --objects SM_Crate [--ratios 0.5 0.25 0.125]
      [--symmetry] [--cleanup] [--cleanup-source] [--transfer-normals] [--keep-outline-lod1]
      [--keep-morphs [all|Open jawOpen ...]] [--lod-morph-map '{"LOD1":["Open"],"LOD2":[]}']
      [--rename] [--no-preserve-uv] [--hide-render] [--collection LODs] [--save out.blend]
  MCP: import make_lods; print(make_lods.run(objects=["SM_Crate"], ratios=[0.5, 0.25]))
"""
from __future__ import annotations

import json
import os
import re
import sys
from collections import defaultdict

import bmesh
import bpy
import numpy as np
from bpy_extras import anim_utils
from mathutils import Vector
from mathutils.bvhtree import BVHTree
from mathutils.kdtree import KDTree

sys.dont_write_bytecode = True  # before the first local import on a raw Blender -P invocation
sys.path.insert(0, os.path.dirname(__file__))
import _bpyx as bx  # noqa: E402

_HIGHER_LOD_RE = re.compile(r"_LOD([1-9]\d*)$")


def cleanup_mesh(me: bpy.types.Mesh, dist: float = 1e-4) -> int:
    """Merge by distance, dissolve degenerate geometry, and delete loose vertices on `me`."""
    bm = bmesh.new()
    try:
        bm.from_mesh(me)
        n0 = len(bm.verts)
        bmesh.ops.remove_doubles(bm, verts=bm.verts[:], dist=dist)
        bmesh.ops.dissolve_degenerate(bm, edges=bm.edges[:], dist=dist)
        loose = [v for v in bm.verts if not v.link_faces]
        if loose:
            bmesh.ops.delete(bm, geom=loose, context="VERTS")
        bm.to_mesh(me)
        me.update()
        return n0 - len(me.vertices)
    finally:
        bm.free()


def cleanup(ob: bpy.types.Object, dist: float = 1e-4) -> int:
    """Clean an object's mesh in place (refuses meshes with shape keys)."""
    if ob.data.shape_keys is not None and len(ob.data.shape_keys.key_blocks) > 0:
        raise ValueError(f"{ob.name!r}: cannot run in-place --cleanup-source on a mesh with shape keys")
    return cleanup_mesh(ob.data, dist=dist)


def _is_tagged_outline_material(mat: bpy.types.Material | None) -> bool:
    return mat is not None and mat.get("npr_outline_hull") is True


def _is_verified_outline_solidify(ob: bpy.types.Object, md) -> bool:
    if md.type != "SOLIDIFY" or not md.use_flip_normals:
        return False
    off = int(getattr(md, "material_offset", 0))
    if off == 0:
        return False
    if ob.get("npr_outline_owner") == "toon_setup" and md.name == ob.get("npr_outline_modifier", "NPR_Outline"):
        return True
    n_slots = max(len(ob.material_slots), len(ob.data.materials))
    if n_slots <= 0:
        return False
    target_idx = min(max(off, 0), n_slots - 1)
    mat = (
        ob.material_slots[target_idx].material
        if target_idx < len(ob.material_slots) and ob.material_slots[target_idx].material is not None
        else (ob.data.materials[target_idx] if target_idx < len(ob.data.materials) else None)
    )
    return _is_tagged_outline_material(mat)


def _strip_bmesh_outline(
    me: bpy.types.Mesh,
    drop_unused_outline_slots: bool = True,
) -> tuple[int, bpy.types.Material | None, float]:
    """Strip verified NPR_OutlineFace polygons from `me`, returning (removed_faces, mat, thickness)."""
    attr = me.attributes.get("NPR_OutlineFace")
    if attr is None or attr.domain != "FACE" or len(attr.data) != len(me.polygons):
        if drop_unused_outline_slots:
            _prune_unused_outline_slots(me)
        return 0, None, 0.0

    flags = [False] * len(me.polygons)
    if attr.data_type == "BOOLEAN":
        attr.data.foreach_get("value", flags)
        flags = [bool(v) for v in flags]
    elif attr.data_type in ("INT", "INT8", "FLOAT"):
        raw = [0] * len(me.polygons)
        attr.data.foreach_get("value", raw)
        flags = [bool(v) for v in raw]
    else:
        return 0, None, 0.0

    if not any(flags):
        me.attributes.remove(attr)
        if drop_unused_outline_slots:
            _prune_unused_outline_slots(me)
        return 0, None, 0.0

    outline_mat: bpy.types.Material | None = None
    bm = bmesh.new()
    try:
        bm.from_mesh(me)
        bm.faces.ensure_lookup_table()
        bm.verts.ensure_lookup_table()
        hull_faces = []
        base_verts_set = set()
        hull_verts_set = set()
        for f in bm.faces:
            if f.index < len(flags) and flags[f.index]:
                mi = f.material_index
                mat = me.materials[mi] if 0 <= mi < len(me.materials) else None
                if _is_tagged_outline_material(mat):
                    hull_faces.append(f)
                    if outline_mat is None:
                        outline_mat = mat
                    hull_verts_set.update(f.verts)
                    continue
            base_verts_set.update(f.verts)

        if not hull_faces:
            return 0, None, 0.0

        est_thickness = 0.004
        if base_verts_set and hull_verts_set:
            kd = KDTree(len(base_verts_set))
            for i, v in enumerate(base_verts_set):
                kd.insert(v.co, i)
            kd.balance()
            dists = [kd.find(v.co)[2] for v in list(hull_verts_set)[:256]]
            if dists:
                est_thickness = max(float(np.median(dists)), 1e-4)

        removed = len(hull_faces)
        bmesh.ops.delete(bm, geom=hull_faces, context="FACES")
        loose = [v for v in bm.verts if not v.link_faces]
        if loose:
            bmesh.ops.delete(bm, geom=loose, context="VERTS")
        bm.to_mesh(me)
        me.update()
    finally:
        bm.free()

    attr2 = me.attributes.get("NPR_OutlineFace")
    if attr2 is not None:
        me.attributes.remove(attr2)
    if drop_unused_outline_slots:
        _prune_unused_outline_slots(me)
    return removed, outline_mat, est_thickness


def _prune_unused_outline_slots(me: bpy.types.Mesh) -> None:
    """Remove unreferenced toon_setup outline materials from `me.materials` and compact indices."""
    if not me.materials:
        return
    used: set[int] = set()
    if me.polygons:
        mat_idx = [0] * len(me.polygons)
        me.polygons.foreach_get("material_index", mat_idx)
        used = set(mat_idx)
    remove_indices = [
        i for i, mat in enumerate(me.materials)
        if i not in used and _is_tagged_outline_material(mat)
    ]
    if not remove_indices:
        return
    remap: dict[int, int] = {}
    new_i = 0
    remove_set = set(remove_indices)
    for old_i in range(len(me.materials)):
        if old_i not in remove_set:
            remap[old_i] = new_i
            new_i += 1
    if me.polygons:
        mat_idx = [remap.get(mi, 0) for mi in mat_idx]
        me.polygons.foreach_set("material_index", mat_idx)
    for idx in reversed(remove_indices):
        me.materials.pop(index=idx)
    me.update()


def _rebuild_bmesh_outline(lod: bpy.types.Object, outline_mat: bpy.types.Material, thickness: float) -> None:
    """Rebuild a welded inverted bmesh outline hull on LOD1 with full NPR_OutlineFace provenance."""
    me = lod.data
    n_base_verts = len(me.vertices)
    n_base_faces = len(me.polygons)
    if n_base_verts == 0 or n_base_faces == 0:
        return

    out_slot = next((i for i, m in enumerate(me.materials) if m == outline_mat), None)
    if out_slot is None:
        me.materials.append(outline_mat)
        out_slot = len(me.materials) - 1

    co = np.empty(n_base_verts * 3, dtype=np.float32)
    me.vertices.foreach_get("co", co)
    vn = np.empty(n_base_verts * 3, dtype=np.float32)
    me.vertex_normals.foreach_get("vector", vn)
    _, inv = np.unique(np.round(co.reshape(-1, 3), 5), axis=0, return_inverse=True)
    inv = inv.ravel()
    welded = np.zeros((int(inv.max()) + 1, 3), dtype=np.float64)
    np.add.at(welded, inv, vn.reshape(-1, 3))
    norms = np.linalg.norm(welded, axis=1, keepdims=True)
    welded /= np.maximum(norms, 1e-9)
    disp = (welded[inv] * float(thickness)).astype(np.float32)

    bm = bmesh.new()
    try:
        bm.from_mesh(me)
        bm.verts.ensure_lookup_table()
        bm.faces.ensure_lookup_table()
        orig_faces = bm.faces[:]
        dup = bmesh.ops.duplicate(bm, geom=orig_faces)
        dup_verts = [ele for ele in dup["geom"] if isinstance(ele, bmesh.types.BMVert)]
        dup_faces = [ele for ele in dup["geom"] if isinstance(ele, bmesh.types.BMFace)]
        vert_map = dup.get("vert_map", {})
        orig_kd = KDTree(n_base_verts)
        for i in range(n_base_verts):
            orig_kd.insert(co.reshape(-1, 3)[i], i)
        orig_kd.balance()
        for dv in dup_verts:
            src_v = vert_map.get(dv)
            oi = src_v.index if isinstance(src_v, bmesh.types.BMVert) else orig_kd.find(dv.co)[1]
            dv.co.x += float(disp[oi, 0])
            dv.co.y += float(disp[oi, 1])
            dv.co.z += float(disp[oi, 2])
        bmesh.ops.reverse_faces(bm, faces=dup_faces)
        for df in dup_faces:
            df.material_index = out_slot
            df.smooth = True
        bm.to_mesh(me)
        me.update()
    finally:
        bm.free()

    flags = [False] * n_base_faces + [True] * n_base_faces
    attr = me.attributes.get("NPR_OutlineFace")
    if attr is not None:
        me.attributes.remove(attr)
    attr = me.attributes.new("NPR_OutlineFace", "BOOLEAN", "FACE")
    attr.data.foreach_set("value", flags)
    me["npr_outline_owner"] = "toon_setup"
    me["npr_outline_created_attrs"] = ["NPR_OutlineFace"]
    lod["npr_outline_owner"] = "toon_setup"
    lod["npr_outline_applied"] = True


def _base_name(ob_name: str) -> str:
    if _HIGHER_LOD_RE.search(ob_name):
        raise ValueError(
            f"{ob_name!r} is already an LOD (>0); pass the base or _LOD0 source object instead"
        )
    return ob_name[:-5] if ob_name.endswith("_LOD0") else ob_name


def _target_collection(name: str | None, src: bpy.types.Object) -> list[bpy.types.Collection]:
    if not name:
        return list(src.users_collection) or [bpy.context.scene.collection]
    col = bpy.data.collections.get(name) or bpy.data.collections.new(name)
    if col.name not in bpy.context.scene.collection.children:
        bpy.context.scene.collection.children.link(col)
    return [col]


_ARMATURE_MOD_PROPS = (
    "object",
    "vertex_group",
    "invert_vertex_group",
    "use_vertex_groups",
    "use_bone_envelopes",
    "use_deform_preserve_volume",
    "use_multi_modifier",
    "show_viewport",
    "show_render",
)


# Modifier types that depend on the source's own vertex indices, bind data, caches or simulation state.
_TOPOLOGY_BOUND_TYPES = {
    "SURFACE_DEFORM", "MESH_DEFORM", "LAPLACIANDEFORM", "HOOK", "MESH_CACHE", "MESH_SEQUENCE_CACHE",
    "MULTIRES", "CLOTH", "SOFT_BODY", "COLLISION", "DYNAMIC_PAINT", "FLUID", "PARTICLE_SYSTEM", "EXPLODE",
}


def _deform_tail(src: bpy.types.Object) -> list:
    """Modifiers from the first bound Armature modifier to the end of the stack (kept live on LODs)."""
    mods = list(src.modifiers)
    first = next((i for i, m in enumerate(mods) if m.type == "ARMATURE" and m.object is not None), None)
    return [] if first is None else mods[first:]


def _bake_rest_mesh(
    src: bpy.types.Object,
    mesh_name: str,
) -> tuple[bpy.types.Mesh, list[tuple[str, str, dict[str, object] | None, bool]], list[str]]:
    """Evaluate pre-Armature non-outline modifiers into a fresh Mesh; return live tail & pre-Armature outline names."""
    tail = _deform_tail(src)
    tail_set = {m.name for m in tail}
    pre_outline_mods = [
        m for m in src.modifiers
        if m.name not in tail_set and _is_verified_outline_solidify(src, m)
    ]
    mute_mods = tail + pre_outline_mods
    mute_state = [(m, m.show_viewport) for m in mute_mods]
    # Temporarily mute all non-Basis shape keys so rest-mesh evaluation always captures clean Basis
    # geometry even if the timeline is parked on an open/posed frame.
    sk_mute_state: list[tuple[object, bool]] = []
    if src.data.shape_keys is not None and len(src.data.shape_keys.key_blocks) > 1:
        ref_kb = src.data.shape_keys.reference_key or src.data.shape_keys.key_blocks[0]
        for kb in src.data.shape_keys.key_blocks:
            if kb != ref_kb:
                sk_mute_state.append((kb, kb.mute))
                kb.mute = True
    tail_specs = [
        (
            m.name,
            m.type,
            {p: getattr(m, p) for p in _ARMATURE_MOD_PROPS} if m.type == "ARMATURE" else None,
            _is_verified_outline_solidify(src, m),
        )
        for m in tail
    ]
    try:
        for m, _ in mute_state:
            m.show_viewport = False
        bpy.context.view_layer.update()
        depsgraph = bpy.context.evaluated_depsgraph_get()
        eval_src = src.evaluated_get(depsgraph)
        me = bpy.data.meshes.new_from_object(eval_src, preserve_all_data_layers=True, depsgraph=depsgraph)
        me.name = mesh_name
        return me, tail_specs, [m.name for m in pre_outline_mods]
    finally:
        for m, prev in mute_state:
            m.show_viewport = prev
        for kb, prev_m in sk_mute_state:
            kb.mute = prev_m
        if mute_state or sk_mute_state:
            bpy.context.view_layer.update()


def _copy_fcurve_into_bag(dst_bag, src_fc) -> None:
    existing = next(
        (f for f in dst_bag.fcurves if f.data_path == src_fc.data_path and f.array_index == src_fc.array_index),
        None,
    )
    if existing is not None:
        dst_bag.fcurves.remove(existing)
    nf = dst_bag.fcurves.new(src_fc.data_path, index=src_fc.array_index)
    nf.extrapolation = src_fc.extrapolation
    n_kp = len(src_fc.keyframe_points)
    if n_kp:
        nf.keyframe_points.add(n_kp)
        for src_kp, dst_kp in zip(src_fc.keyframe_points, nf.keyframe_points):
            dst_kp.co = src_kp.co.copy()
            dst_kp.interpolation = src_kp.interpolation
            dst_kp.easing = src_kp.easing
            dst_kp.handle_left_type = src_kp.handle_left_type
            dst_kp.handle_right_type = src_kp.handle_right_type
            dst_kp.handle_left = src_kp.handle_left.copy()
            dst_kp.handle_right = src_kp.handle_right.copy()
            dst_kp.back = src_kp.back
            dst_kp.period = src_kp.period
            dst_kp.amplitude = src_kp.amplitude
    nf.update()


def _ensure_dedicated_slot_copy(
    act: bpy.types.Action,
    src_slot,
    id_type: str,
    slot_name: str,
    fcurve_filter=None,
):
    """Ensure `act` has a dedicated Blender 5.x `ActionSlot` for `slot_name` mirroring `src_slot` F-Curves."""
    if act is None or src_slot is None:
        return None
    src_bag = anim_utils.action_get_channelbag_for_slot(act, src_slot)
    # Reuse existing owned slot on regeneration so repeated make_lods runs never accumulate duplicate slots.
    prefixed_ident = f"{id_type[:2]}{slot_name}"
    dst_slot = next(
        (s for s in act.slots if s.target_id_type == id_type and (s.identifier == prefixed_ident or s.name_display == slot_name)),
        None,
    )
    if dst_slot is None or dst_slot == src_slot:
        dst_slot = act.slots.new(id_type=id_type, name=slot_name)
    dst_bag = anim_utils.action_ensure_channelbag_for_slot(act, dst_slot)
    for fc in list(dst_bag.fcurves):
        dst_bag.fcurves.remove(fc)
    if src_bag is not None:
        for fc in src_bag.fcurves:
            if fcurve_filter is not None and not fcurve_filter(fc.data_path):
                continue
            _copy_fcurve_into_bag(dst_bag, fc)
    return dst_slot


def _sync_animation_data(
    dst_id,
    src_id,
    id_type: str,
    slot_name: str,
    fcurve_filter=None,
) -> str | None:
    """Copy direct Action + dedicated Blender 5.x ActionSlot, NLA strips, and drivers onto `dst_id`."""
    src_adt = getattr(src_id, "animation_data", None)
    if src_adt is None:
        if getattr(dst_id, "animation_data", None) is not None:
            dst_id.animation_data_clear()
        return None

    dst_adt = dst_id.animation_data or dst_id.animation_data_create()
    # Clear stale NLA tracks & drivers on rebuild
    for tr in list(dst_adt.nla_tracks):
        dst_adt.nla_tracks.remove(tr)
    for drv in list(dst_adt.drivers):
        dst_adt.drivers.remove(drv)

    act_name: str | None = None
    if src_adt.action is not None:
        dst_adt.action = src_adt.action
        act_name = src_adt.action.name
        if src_adt.action_slot is not None:
            dst_adt.action_slot = _ensure_dedicated_slot_copy(
                src_adt.action, src_adt.action_slot, id_type, slot_name, fcurve_filter=fcurve_filter
            )

    for src_tr in src_adt.nla_tracks:
        dst_tr = dst_adt.nla_tracks.new()
        dst_tr.name = src_tr.name
        dst_tr.mute = src_tr.mute
        for src_st in src_tr.strips:
            if src_st.type != "CLIP" or src_st.action is None:
                continue
            dst_st = dst_tr.strips.new(src_st.name, int(round(src_st.frame_start)), src_st.action)
            dst_st.frame_start = src_st.frame_start
            dst_st.frame_end = src_st.frame_end
            dst_st.blend_type = src_st.blend_type
            dst_st.extrapolation = src_st.extrapolation
            dst_st.influence = src_st.influence
            dst_st.scale = src_st.scale
            dst_st.repeat = src_st.repeat
            dst_st.use_reverse = src_st.use_reverse
            if src_st.action_slot is not None:
                dst_st.action_slot = _ensure_dedicated_slot_copy(
                    src_st.action, src_st.action_slot, id_type, slot_name, fcurve_filter=fcurve_filter
                )

    for src_fc in src_adt.drivers:
        if fcurve_filter is not None and not fcurve_filter(src_fc.data_path):
            continue
        try:
            dst_fc = dst_id.driver_add(src_fc.data_path, src_fc.array_index)
            if isinstance(dst_fc, list):
                continue
            dst_drv = dst_fc.driver
            src_drv = src_fc.driver
            dst_drv.type = src_drv.type
            dst_drv.expression = src_drv.expression
            for sv in src_drv.variables:
                dv = dst_drv.variables.new()
                dv.name = sv.name
                dv.type = sv.type
                for st, dt in zip(sv.targets, dv.targets):
                    dt.id = st.id
                    dt.bone_target = st.bone_target
                    dt.data_path = st.data_path
                    dt.transform_type = st.transform_type
                    dt.transform_space = st.transform_space
                    dt.rotation_mode = st.rotation_mode
        except Exception:
            pass

    return act_name


def _copy_object_constraints(lod: bpy.types.Object, src: bpy.types.Object) -> int:
    """Recreate all object-level constraints from `src` onto `lod` so live constraint motion matches."""
    for c in list(lod.constraints):
        lod.constraints.remove(c)
    copied = 0
    skip_props = {"rna_type", "name", "type", "is_valid", "error_location", "error_rotation", "targets"}
    for sc in src.constraints:
        dc = lod.constraints.new(type=sc.type)
        dc.name = sc.name
        for prop in sc.bl_rna.properties:
            pid = prop.identifier
            if pid in skip_props or prop.is_readonly:
                continue
            try:
                val = getattr(sc, pid)
                if hasattr(val, "copy") and callable(val.copy):
                    setattr(dc, pid, val.copy())
                else:
                    setattr(dc, pid, val)
            except Exception:
                pass
        if sc.type == "ARMATURE" and hasattr(sc, "targets"):
            for st in sc.targets:
                dt = dc.targets.new()
                dt.target = st.target
                dt.subtarget = st.subtarget
                dt.weight = st.weight
        copied += 1
    return copied


def _sync_parent_and_transform(
    lod: bpy.types.Object,
    src: bpy.types.Object,
    eval_world,
    sync_motion: bool = True,
) -> tuple[str | None, int]:
    """Mirror src's parent, pivot, basis transforms, live constraints, and object Slotted Actions."""
    if src.parent is not None:
        lod.parent = src.parent
        lod.parent_type = src.parent_type
        if src.parent_type == "BONE":
            lod.parent_bone = src.parent_bone
        lod.matrix_parent_inverse = src.matrix_parent_inverse.copy()
    else:
        lod.parent = None
        lod.matrix_parent_inverse.identity()

    lod.rotation_mode = src.rotation_mode
    lod.location = src.location.copy()
    lod.rotation_euler = src.rotation_euler.copy()
    lod.rotation_quaternion = src.rotation_quaternion.copy()
    lod.rotation_axis_angle = tuple(src.rotation_axis_angle)
    lod.scale = src.scale.copy()
    lod.delta_location = src.delta_location.copy()
    lod.delta_rotation_euler = src.delta_rotation_euler.copy()
    lod.delta_rotation_quaternion = src.delta_rotation_quaternion.copy()
    lod.delta_scale = src.delta_scale.copy()
    lod.matrix_basis = src.matrix_basis.copy()

    if not sync_motion:
        if any(not c.mute for c in src.constraints):
            bpy.context.view_layer.update()
            lod.matrix_world = eval_world.copy()
        return None, 0

    n_con = _copy_object_constraints(lod, src)
    act_name = _sync_animation_data(
        lod,
        src,
        id_type="OBJECT",
        slot_name=lod.name,
        fcurve_filter=lambda dp: not dp.startswith('modifiers["'),
    )
    return act_name, n_con


def _parse_lod_morph_map(raw) -> dict[str, list[str] | str]:
    if raw is None:
        return {}
    if isinstance(raw, dict):
        return {str(k): v for k, v in raw.items()}
    if not isinstance(raw, str):
        raise ValueError(f"--lod-morph-map must be a JSON object or 'LOD1:a,b;LOD2:a' string, got {type(raw).__name__}")
    text = raw.strip()
    if not text:
        return {}
    if text.startswith("{"):
        parsed = json.loads(text)
        if not isinstance(parsed, dict):
            raise ValueError("--lod-morph-map JSON must decode to a dict")
        return {str(k): v for k, v in parsed.items()}
    out: dict[str, list[str] | str] = {}
    for part in text.split(";"):
        part = part.strip()
        if not part:
            continue
        if ":" not in part:
            raise ValueError(f"invalid --lod-morph-map entry {part!r}; expected 'LOD1:MorphA,MorphB'")
        k, vals = part.split(":", 1)
        k = k.strip()
        vals = vals.strip()
        if vals.lower() in ("none", ""):
            out[k] = []
        elif vals.lower() in ("all", "*"):
            out[k] = "all"
        else:
            out[k] = [x.strip() for x in vals.split(",") if x.strip()]
    return out


def _resolve_morph_names_for_lod(
    src_morph_names: list[str],
    lod_idx: int,
    keep_morphs,
    morph_map: dict[str, list[str] | str],
) -> list[str]:
    if not src_morph_names:
        return []
    spec = morph_map.get(f"LOD{lod_idx}", morph_map.get(str(lod_idx), morph_map.get("*", None)))
    if spec is None:
        if keep_morphs is None or keep_morphs is False:
            return []
        if keep_morphs is True or keep_morphs == "all" or keep_morphs == []:
            spec = "all"
        elif isinstance(keep_morphs, str):
            spec = [] if keep_morphs.lower() == "none" else ("all" if keep_morphs.lower() in ("all", "*") else [keep_morphs])
        else:
            items = list(keep_morphs)
            if len(items) == 1 and str(items[0]).lower() in ("all", "*"):
                spec = "all"
            elif len(items) == 1 and str(items[0]).lower() == "none":
                spec = []
            else:
                spec = [str(x) for x in items]

    if spec == "all" or spec == "*":
        return list(src_morph_names)
    if isinstance(spec, str):
        return [] if spec.lower() in ("none", "") else [n for n in src_morph_names if n == spec]
    wanted = set(spec)
    return [n for n in src_morph_names if n in wanted]


def _mesh_vert_islands(me: bpy.types.Mesh) -> list[int]:
    n_v = len(me.vertices)
    if n_v == 0:
        return []
    parent = list(range(n_v))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for e in me.edges:
        ra, rb = find(e.vertices[0]), find(e.vertices[1])
        if ra != rb:
            parent[ra] = rb
    roots = [find(i) for i in range(n_v)]
    remap = {r: idx for idx, r in enumerate(dict.fromkeys(roots))}
    return [remap[r] for r in roots]


def _barycentric_weights_3d(p: Vector, a: Vector, b: Vector, c: Vector) -> tuple[float, float, float]:
    """Compute clamped normalized barycentric weights `(w_a, w_b, w_c)` of `p` on triangle `(a, b, c)`."""
    v0 = b - a
    v1 = c - a
    v2 = p - a
    d00 = v0.dot(v0)
    d01 = v0.dot(v1)
    d11 = v1.dot(v1)
    denom = d00 * d11 - d01 * d01
    if abs(denom) <= 1e-16:
        # Degenerate sliver fallback: project onto longest edge or nearest vertex.
        best_ab = v0.dot(v2) / max(d00, 1e-16) if d00 > 1e-16 else 0.0
        t = min(max(best_ab, 0.0), 1.0)
        return (1.0 - t, t, 0.0)
    d20 = v2.dot(v0)
    d21 = v2.dot(v1)
    v = (d11 * d20 - d01 * d21) / denom
    w = (d00 * d21 - d01 * d20) / denom
    u = 1.0 - v - w
    u = max(0.0, u)
    v = max(0.0, v)
    w = max(0.0, w)
    s = u + v + w
    if s <= 1e-12:
        return (1.0 / 3.0, 1.0 / 3.0, 1.0 / 3.0)
    return (u / s, v / s, w / s)


def _capture_source_morph_deltas(
    src: bpy.types.Object,
    basis_ref_me: bpy.types.Mesh,
    morph_names: list[str],
) -> dict[str, np.ndarray]:
    """Extract 3D vertex delta arrays `[N_basis, 3]` on `basis_ref_me` for every requested shape key."""
    sk = src.data.shape_keys
    if sk is None or not morph_names:
        return {}
    ref_kb = sk.reference_key or sk.key_blocks[0]
    n_ref = len(basis_ref_me.vertices)
    deltas: dict[str, np.ndarray] = {}

    if n_ref == len(src.data.vertices):
        basis_co = np.empty(n_ref * 3, dtype=np.float32)
        ref_kb.data.foreach_get("co", basis_co)
        basis_co = basis_co.reshape(-1, 3).astype(np.float64)
        for name in morph_names:
            kb = sk.key_blocks.get(name)
            if kb is None:
                continue
            k_co = np.empty(n_ref * 3, dtype=np.float32)
            kb.data.foreach_get("co", k_co)
            deltas[name] = k_co.reshape(-1, 3).astype(np.float64) - basis_co
        return deltas

    # Evaluated pre-Armature modifier fallback (e.g. live Mirror / Subsurf on shape-keyed mesh).
    ref_co = np.empty(n_ref * 3, dtype=np.float32)
    basis_ref_me.vertices.foreach_get("co", ref_co)
    ref_co_64 = ref_co.reshape(-1, 3).astype(np.float64)

    tail = _deform_tail(src)
    tail_set = {m.name for m in tail}
    pre_outline_mods = [m for m in src.modifiers if m.name not in tail_set and _is_verified_outline_solidify(src, m)]
    mute_mods = [(m, m.show_viewport) for m in (tail + pre_outline_mods)]
    saved_kbs = [(kb, kb.mute, kb.value, kb.slider_min, kb.slider_max) for kb in sk.key_blocks]
    try:
        for m, _ in mute_mods:
            m.show_viewport = False
        for kb, _, _, _, _ in saved_kbs:
            if kb != ref_kb:
                kb.mute = True
        for name in morph_names:
            kb = sk.key_blocks.get(name)
            if kb is None:
                continue
            kb.mute = False
            kb.slider_min = min(kb.slider_min, 0.0)
            kb.slider_max = max(kb.slider_max, 1.0)
            kb.value = 1.0
            bpy.context.view_layer.update()
            depsgraph = bpy.context.evaluated_depsgraph_get()
            eval_src = src.evaluated_get(depsgraph)
            tmp_me = bpy.data.meshes.new_from_object(eval_src, preserve_all_data_layers=False, depsgraph=depsgraph)
            try:
                _strip_bmesh_outline(tmp_me, drop_unused_outline_slots=False)
                if len(tmp_me.vertices) == n_ref:
                    k_co = np.empty(n_ref * 3, dtype=np.float32)
                    tmp_me.vertices.foreach_get("co", k_co)
                    deltas[name] = k_co.reshape(-1, 3).astype(np.float64) - ref_co_64
            finally:
                bpy.data.meshes.remove(tmp_me)
            kb.mute = True
    finally:
        for m, prev in mute_mods:
            m.show_viewport = prev
        for kb, pm, pv, psmin, psmax in saved_kbs:
            kb.slider_min = psmin
            kb.slider_max = psmax
            kb.value = pv
            kb.mute = pm
        bpy.context.view_layer.update()
    return deltas


def _morph_surface_index(basis_ref_me: bpy.types.Mesh):
    """Build the immutable source search trees once for the whole LOD chain."""
    basis_ref_me.calc_loop_triangles()
    ref_verts = [v.co.copy() for v in basis_ref_me.vertices]
    all_tris = [tuple(lt.vertices) for lt in basis_ref_me.loop_triangles]
    if not all_tris:
        return None

    global_bvh = BVHTree.FromPolygons(ref_verts, all_tris, epsilon=0.0)
    ref_isl = _mesh_vert_islands(basis_ref_me)
    n_ref_isl = (max(ref_isl) + 1) if ref_isl else 0

    # Build per-island BVHTrees so split touching parts (e.g. chest lid vs chest box touching in Basis)
    # interpolate strictly from their own topological island without cross-seam sticking!
    isl_bvhs: dict[int, tuple[BVHTree, list[tuple[int, int, int]]]] = {}
    if n_ref_isl > 1:
        tris_by_isl: dict[int, list[tuple[int, int, int]]] = defaultdict(list)
        for t in all_tris:
            tris_by_isl[ref_isl[t[0]]].append(t)
        for g_id, g_tris in tris_by_isl.items():
            if g_tris:
                isl_bvhs[g_id] = (BVHTree.FromPolygons(ref_verts, g_tris, epsilon=0.0), g_tris)
    return ref_verts, all_tris, global_bvh, isl_bvhs


def _transfer_morphs_to_lod(
    lod: bpy.types.Object,
    src: bpy.types.Object,
    surface_index,
    deltas: dict[str, np.ndarray],
    morph_names: list[str],
) -> list[str]:
    """Interpolate 3D shape-key deltas from `basis_ref_me` onto decimated `lod` via per-island BVHTrees."""
    if surface_index is None or not morph_names or not deltas or src.data.shape_keys is None:
        return []
    me_lod = lod.data
    n_lod = len(me_lod.vertices)
    if n_lod == 0:
        return []
    ref_verts, all_tris, global_bvh, isl_bvhs = surface_index

    lod_isl = _mesh_vert_islands(me_lod) if isl_bvhs else []
    lod_isl_to_ref: dict[int, int] = {}
    if isl_bvhs and lod_isl:
        lod_groups: dict[int, list[int]] = defaultdict(list)
        for vi, lg in enumerate(lod_isl):
            lod_groups[lg].append(vi)
        for lg, v_indices in lod_groups.items():
            step = max(1, len(v_indices) // 64)
            sample_pts = [me_lod.vertices[vi].co for vi in v_indices[::step]]
            best_g = -1
            best_med = float("inf")
            for rg, (rbvh, _) in isl_bvhs.items():
                ds = [rbvh.find_nearest(pt)[3] for pt in sample_pts]
                valid_ds = [float(d) for d in ds if d is not None]
                if valid_ds:
                    med = float(np.median(valid_ds))
                    if med < best_med:
                        best_med = med
                        best_g = rg
            if best_g >= 0:
                lod_isl_to_ref[lg] = best_g

    # Precompute barycentric source indices `(i0, i1, i2)` and weights `(w0, w1, w2)` once per LOD vertex.
    src_i0 = np.empty(n_lod, dtype=np.int64)
    src_i1 = np.empty(n_lod, dtype=np.int64)
    src_i2 = np.empty(n_lod, dtype=np.int64)
    w_arr = np.empty((n_lod, 3), dtype=np.float64)

    for vi, v in enumerate(me_lod.vertices):
        pt = v.co
        rg = lod_isl_to_ref.get(lod_isl[vi], -1) if lod_isl_to_ref else -1
        if rg in isl_bvhs:
            bvh_use, tris_use = isl_bvhs[rg]
        else:
            bvh_use, tris_use = global_bvh, all_tris
        loc, _, ti, _ = bvh_use.find_nearest(pt)
        if loc is None or ti is None:
            loc, _, ti, _ = global_bvh.find_nearest(pt)
            tris_use = all_tris
        if loc is None or ti is None:
            src_i0[vi] = src_i1[vi] = src_i2[vi] = 0
            w_arr[vi] = (1.0, 0.0, 0.0)
            continue
        i0, i1, i2 = tris_use[ti]
        src_i0[vi], src_i1[vi], src_i2[vi] = i0, i1, i2
        w_arr[vi] = _barycentric_weights_3d(loc, ref_verts[i0], ref_verts[i1], ref_verts[i2])

    lod_basis = np.empty(n_lod * 3, dtype=np.float32)
    me_lod.vertices.foreach_get("co", lod_basis)
    lod_basis_64 = lod_basis.reshape(-1, 3).astype(np.float64)

    src_sk = src.data.shape_keys
    ref_kb = src_sk.reference_key or src_sk.key_blocks[0]
    lod.shape_key_add(name=ref_kb.name, from_mix=False)

    created_names: list[str] = []
    for k_name in morph_names:
        if k_name not in deltas:
            continue
        src_kb = src_sk.key_blocks.get(k_name)
        if src_kb is None:
            continue
        d_field = deltas[k_name]
        interp_delta = (
            w_arr[:, 0:1] * d_field[src_i0]
            + w_arr[:, 1:2] * d_field[src_i1]
            + w_arr[:, 2:3] * d_field[src_i2]
        )
        new_co = (lod_basis_64 + interp_delta).astype(np.float32)
        kb_lod = lod.shape_key_add(name=k_name, from_mix=False)
        kb_lod.data.foreach_set("co", new_co.ravel())
        kb_lod.slider_min = src_kb.slider_min
        kb_lod.slider_max = src_kb.slider_max
        kb_lod.value = src_kb.value
        kb_lod.mute = src_kb.mute
        kb_lod.interpolation = src_kb.interpolation
        if src_kb.vertex_group and src_kb.vertex_group in lod.vertex_groups:
            kb_lod.vertex_group = src_kb.vertex_group
        created_names.append(k_name)

    me_lod.update()
    if created_names and me_lod.shape_keys is not None:
        kept_set = set(created_names)

        def _keep_sk_path(dp: str) -> bool:
            m = re.match(r'^key_blocks\["([^"]+)"\]', dp)
            return True if m is None else (m.group(1) in kept_set)

        _sync_animation_data(
            me_lod.shape_keys,
            src_sk,
            id_type="KEY",
            slot_name=me_lod.shape_keys.name,
            fcurve_filter=_keep_sk_path,
        )
    return created_names


def _preflight(obs: list[bpy.types.Object], ratios: list[float], rename: bool) -> list[tuple[bpy.types.Object, str, list[str]]]:
    """Validate all source/output names and ownership before any scene mutation."""
    src_names = {o.name for o in obs}
    planned_targets: set[str] = set()
    plan: list[tuple[bpy.types.Object, str, list[str]]] = []

    for src in obs:
        base = _base_name(src.name)
        for m in _deform_tail(src):
            bound = m.type in _TOPOLOGY_BOUND_TYPES or (
                m.type == "CORRECTIVE_SMOOTH" and getattr(m, "rest_source", "") == "BIND"
            )
            if bound:
                raise ValueError(
                    f"{src.name!r}: modifier {m.name!r} ({m.type}) follows the Armature modifier and depends on the "
                    "source's own vertices/bind data, so it cannot be carried onto a decimated LOD in the same order; "
                    "apply it, move it before the Armature modifier, or unbind it first"
                )
            # Copied modifiers keep only their current values; the source's keys and drivers stay on the source.
            animated = bx.animated_paths(src, f'modifiers["{bpy.utils.escape_identifier(m.name)}"]')
            if animated:
                raise ValueError(
                    f"{src.name!r}: live modifier {m.name!r} ({m.type}) is keyed or driven ({animated[:3]}); a LOD "
                    "copy would freeze it at the current frame; remove its keys and drivers, or apply it, first"
                )
        if rename and not src.name.endswith("_LOD0"):
            lod0_name = f"{base}_LOD0"
            existing0 = bpy.data.objects.get(lod0_name)
            if existing0 is not None and existing0 != src:
                raise ValueError(f"cannot rename {src.name!r} to {lod0_name!r}: object already exists")
        targets: list[str] = []
        for idx in range(1, len(ratios) + 1):
            name = f"{base}_LOD{idx}"
            if name in src_names:
                raise ValueError(f"planned LOD {name!r} collides with input source object")
            if name in planned_targets:
                raise ValueError(f"duplicate planned LOD name {name!r} across input objects")
            existing = bpy.data.objects.get(name)
            if existing is not None:
                is_owned = bool(existing.get("generated_lod")) and existing.get("lod_source") == base
                has_children = any(c.parent == existing for c in bpy.data.objects)
                if not is_owned:
                    raise ValueError(
                        f"refusing to overwrite existing object {name!r} not owned by make_lods.py for {base!r}"
                    )
                if has_children:
                    raise ValueError(
                        f"refusing to overwrite existing LOD {name!r} because child object(s) are parented to it"
                    )
            planned_targets.add(name)
            targets.append(name)
        plan.append((src, base, targets))
    return plan


def _transfer_custom_normals(lod: bpy.types.Object, norm_ref: bpy.types.Object) -> None:
    """Project evaluated LOD0 custom/split normals onto decimated `lod` via Data Transfer."""
    for poly in lod.data.polygons:
        poly.use_smooth = True
    dt = lod.modifiers.new("LOD_NormalTransfer", "DATA_TRANSFER")
    dt.object = norm_ref
    dt.use_loop_data = True
    dt.data_types_loops = {"CUSTOM_NORMAL"}
    dt.loop_mapping = "POLYINTERP_NEAREST"
    bx.apply_modifiers(lod, [dt.name])


def run(
    objects=None,
    ratios=None,
    symmetry=False,
    do_cleanup=False,
    cleanup: bool = False,
    cleanup_source: bool = False,
    transfer_normals: bool = False,
    keep_outline_lod1: bool = False,
    keep_morphs=None,
    lod_morph_map=None,
    rename=False,
    preserve_uv=True,
    hide_render: bool = False,
    collection=None,
):
    bx.object_mode()
    do_cleanup = bool(do_cleanup or cleanup)
    parsed_morph_map = _parse_lod_morph_map(lod_morph_map)
    bpy.context.view_layer.update()
    ratios = [0.5, 0.25, 0.125] if ratios is None else list(ratios)
    if not ratios or any(r <= 0.0 or r > 1.0 for r in ratios):
        raise ValueError(f"ratios must be in (0, 1], got {ratios}")

    obs = bx.objects(objects, types=("MESH",))
    if not obs:
        raise ValueError("no mesh objects found")

    plan = _preflight(obs, ratios, rename)
    bases = {base for _, base, _ in plan}
    obsolete = []
    for lod in bpy.data.objects:
        level, base = lod.get("lod_level"), lod.get("lod_source")
        if (lod.type == "MESH" and lod.get("generated_lod") and base in bases
                and isinstance(level, int) and level > len(ratios) and lod.name == f"{base}_LOD{level}"):
            if lod in obs or lod.children:
                raise ValueError(f"refusing to remove input or parent LOD {lod.name!r}")
            obsolete.append(lod)
    if cleanup_source:
        for src, _, _ in plan:
            if src.data.shape_keys is not None and len(src.data.shape_keys.key_blocks) > 0:
                raise ValueError(
                    f"{src.name!r}: cannot run --cleanup-source on a mesh with shape keys (use --cleanup instead)"
                )

    out: dict[str, dict] = {}
    for src, base, target_names in plan:
        rec: dict[str, object] = {}
        if cleanup_source:
            rec["cleanup_removed_verts"] = globals()["cleanup"](src)
        if rename and not src.name.endswith("_LOD0"):
            src.name = f"{base}_LOD0"

        depsgraph = bpy.context.evaluated_depsgraph_get()
        eval_world = src.evaluated_get(depsgraph).matrix_world.copy()
        cols = _target_collection(collection, src)
        rec["LOD0"] = bx.mesh_tris(src)

        norm_ref_ob: bpy.types.Object | None = None
        norm_ref_me: bpy.types.Mesh | None = None
        morph_ref_me: bpy.types.Mesh | None = None
        src_morph_names: list[str] = []
        if src.data.shape_keys is not None and len(src.data.shape_keys.key_blocks) > 1:
            ref_kb = src.data.shape_keys.reference_key or src.data.shape_keys.key_blocks[0]
            src_morph_names = [kb.name for kb in src.data.shape_keys.key_blocks if kb != ref_kb]

        per_lod_morphs = {
            idx: _resolve_morph_names_for_lod(src_morph_names, idx, keep_morphs, parsed_morph_map)
            for idx in range(1, len(ratios) + 1)
        }
        union_morphs = list(dict.fromkeys(m for ms in per_lod_morphs.values() for m in ms))
        morph_deltas: dict[str, np.ndarray] = {}

        surface_index = None
        if transfer_normals or union_morphs:
            ref_me, _, _ = _bake_rest_mesh(src, f"__LOD0_Ref_{base}")
            _strip_bmesh_outline(ref_me, drop_unused_outline_slots=True)
            if transfer_normals:
                norm_ref_me = ref_me
                norm_ref_ob = bpy.data.objects.new(f"__LOD0_NormRef_{base}", norm_ref_me)
                bpy.context.scene.collection.objects.link(norm_ref_ob)
                _sync_parent_and_transform(norm_ref_ob, src, eval_world, sync_motion=False)
                bpy.context.view_layer.update()
            if union_morphs:
                morph_ref_me = ref_me if norm_ref_me is None else ref_me.copy()
                morph_deltas = _capture_source_morph_deltas(src, morph_ref_me, union_morphs)

        kept_morph_report: dict[str, list[str]] = {}
        preserved_obj_action: str | None = None
        preserved_constraints = 0

        try:
            if morph_deltas:
                surface_index = _morph_surface_index(morph_ref_me)
            for idx, (name, ratio) in enumerate(zip(target_names, ratios), start=1):
                me, tail_specs, pre_outline_names = _bake_rest_mesh(src, name)
                keep_lod_outline = bool(keep_outline_lod1 and idx == 1)
                has_live_outline = bool(pre_outline_names) or any(is_out for _, _, _, is_out in tail_specs)
                stripped_faces, outline_mat, outline_thick = _strip_bmesh_outline(
                    me,
                    drop_unused_outline_slots=not (keep_lod_outline and has_live_outline),
                )
                if stripped_faces > 0 or has_live_outline:
                    rec["outline_stripped"] = True

                if do_cleanup and not cleanup_source:
                    removed_v = cleanup_mesh(me)
                    if idx == 1:
                        rec["cleanup_removed_verts"] = removed_v

                existing = bpy.data.objects.get(name)
                if existing is not None:
                    old_me = existing.data if existing.type == "MESH" else None
                    existing.modifiers.clear()
                    for k in ("npr_outline_owner", "npr_outline_applied", "npr_outline_modifier", "npr_outline_modifier_state"):
                        if k in existing:
                            del existing[k]
                    existing.data = me
                    for slot in existing.material_slots:
                        slot.link = "DATA"
                    if old_me is not None and old_me.users == 0:
                        bpy.data.meshes.remove(old_me)
                    lod = existing
                    for c in list(lod.users_collection):
                        if c not in cols:
                            c.objects.unlink(lod)
                    for c in cols:
                        if lod.name not in c.objects:
                            c.objects.link(lod)
                else:
                    lod = bpy.data.objects.new(name, me)
                    for c in cols:
                        c.objects.link(lod)

                existing_vgs = {vg.name for vg in lod.vertex_groups}
                for vg in src.vertex_groups:
                    if vg.name not in existing_vgs:
                        lod.vertex_groups.new(name=vg.name)

                lod["generated_lod"] = True
                lod["lod_source"] = base
                lod["lod_level"] = idx
                # Ensure LOD is temporarily unhidden in view layer while applying modifiers.
                lod.hide_viewport = False
                lod.hide_set(False)
                obj_act, n_con = _sync_parent_and_transform(lod, src, eval_world, sync_motion=True)
                if obj_act is not None:
                    preserved_obj_action = obj_act
                preserved_constraints = max(preserved_constraints, n_con)

                dec = lod.modifiers.new("Decimate", "DECIMATE")
                dec.decimate_type = "COLLAPSE"
                dec.ratio = float(ratio)
                dec.use_symmetry = bool(symmetry)
                dec.use_collapse_triangulate = True
                delimit_set = {"MATERIAL", "SHARP"}
                if preserve_uv and lod.data.uv_layers:
                    delimit_set.add("UV")
                dec.delimit = delimit_set

                bx.apply_modifiers(lod, [dec.name])

                if transfer_normals and norm_ref_ob is not None:
                    _transfer_custom_normals(lod, norm_ref_ob)

                lod_wanted_morphs = per_lod_morphs.get(idx, [])
                if keep_lod_outline:
                    if stripped_faces > 0 and outline_mat is not None:
                        _rebuild_bmesh_outline(lod, outline_mat, outline_thick)
                    elif pre_outline_names and not lod_wanted_morphs:
                        for m_name in pre_outline_names:
                            with bpy.context.temp_override(
                                object=src, active_object=src, selected_objects=[src, lod], selected_editable_objects=[src, lod]
                            ):
                                bpy.ops.object.modifier_copy_to_selected(modifier=m_name)
                        for k in ("npr_outline_owner", "npr_outline_modifier", "npr_outline_modifier_state"):
                            if k in src:
                                lod[k] = src[k]

                if lod_wanted_morphs and morph_ref_me is not None:
                    kept_morph_report[f"LOD{idx}"] = _transfer_morphs_to_lod(
                        lod, src, surface_index, morph_deltas, lod_wanted_morphs
                    )
                elif keep_morphs is not None or parsed_morph_map:
                    kept_morph_report[f"LOD{idx}"] = []

                kept_tail_non_arm = False
                for m_name, m_type, props, is_outline in tail_specs:
                    if is_outline and not keep_lod_outline:
                        continue
                    if m_type == "ARMATURE":
                        am = lod.modifiers.new(m_name, "ARMATURE")
                        for prop, val in props.items():
                            setattr(am, prop, val)
                        continue
                    with bpy.context.temp_override(
                        object=src, active_object=src, selected_objects=[src, lod], selected_editable_objects=[src, lod]
                    ):
                        res = bpy.ops.object.modifier_copy_to_selected(modifier=m_name)
                    if res != {"FINISHED"} or lod.modifiers[-1].type != m_type:
                        raise RuntimeError(f"failed to carry modifier {m_name!r} ({m_type}) onto {lod.name!r}")
                    kept_tail_non_arm = True
                    if is_outline and keep_lod_outline:
                        for k in ("npr_outline_owner", "npr_outline_modifier", "npr_outline_modifier_state"):
                            if k in src:
                                lod[k] = src[k]

                if not keep_lod_outline and has_live_outline:
                    _prune_unused_outline_slots(lod.data)

                live_eval = kept_tail_non_arm or bool(keep_lod_outline and pre_outline_names and not lod_wanted_morphs)
                rec[f"LOD{idx}"] = bx.mesh_tris(lod, evaluated=live_eval)
                # Keep LOD1+ hidden in 3D viewport eye (avoiding viewport z-fighting & implicit bx.objects(None)
                # double-counting), while keeping hide_render=False by default so glTF use_renderable=True and
                # batch_process.py --op convert deliver the full LOD0..LODN chain!
                lod.hide_set(True)
                lod.hide_render = bool(hide_render)
        finally:
            if norm_ref_ob is not None and norm_ref_ob.name in bpy.data.objects:
                bpy.data.objects.remove(norm_ref_ob, do_unlink=True)
            if norm_ref_me is not None and norm_ref_me.users == 0:
                bpy.data.meshes.remove(norm_ref_me)
            if morph_ref_me is not None and morph_ref_me != norm_ref_me and morph_ref_me.users == 0:
                bpy.data.meshes.remove(morph_ref_me)

        if kept_morph_report:
            rec["kept_morphs"] = kept_morph_report
        if preserved_obj_action is not None:
            rec["preserved_object_action"] = preserved_obj_action
        if preserved_constraints > 0:
            rec["preserved_constraints"] = preserved_constraints
        out[src.name] = rec

    for lod in obsolete:
        old_mesh = lod.data
        bpy.data.objects.remove(lod, do_unlink=True)
        if old_mesh.users == 0:
            bpy.data.meshes.remove(old_mesh)
    bpy.context.view_layer.update()
    screen_hint = {
        f"LOD{i}": round(min(0.65, max(0.02, float(r) * 0.7)), 3)
        for i, r in enumerate(ratios, start=1)
    }
    return {
        "ok": True,
        "lods": out,
        "screen_size_hint": screen_hint,
        "note": "Inspect each LOD silhouette via review_shots.py and verify UV/normal seams; extreme LODs may benefit from billboards.",
    }


if __name__ == "__main__":
    p = bx.add_common(bx.parser(__doc__))
    p.add_argument("--ratios", nargs="*", type=float, default=None, help="decimate ratios per LOD level")
    p.add_argument("--symmetry", action="store_true", help="keep X-axis symmetry during collapse")
    p.add_argument("--cleanup", dest="do_cleanup", action="store_true", help="clean working LOD copy before decimating (never mutates LOD0)")
    p.add_argument("--cleanup-source", action="store_true", help="also clean LOD0 in place before building LODs (refused if shape keys exist)")
    p.add_argument("--transfer-normals", action="store_true", help="transfer LOD0 custom corner normals onto LOD1+ via Data Transfer")
    p.add_argument("--keep-outline-lod1", action="store_true", help="preserve/rebuild verified toon_setup NPR outline on LOD1 (LOD2+ always stripped)")
    p.add_argument("--keep-morphs", nargs="*", default=None, help="retain shape keys on LODs ('all' or morph names; bare flag = 'all')")
    p.add_argument("--lod-morph-map", default=None, help="per-LOD morph retention JSON or 'LOD1:Open,Micro;LOD2:Open;LOD3:none'")
    p.add_argument("--rename", action="store_true", help="rename source object to <base>_LOD0")
    p.add_argument("--no-preserve-uv", dest="preserve_uv", action="store_false", help="allow collapse across UV boundaries")
    p.add_argument("--hide-render", action="store_true", help="set hide_render=True on LOD1+ (default False so glTF/batch export includes LODs)")
    p.add_argument("--collection", default=None, help="target collection for generated LOD objects")
    bx.cli(run, p)
