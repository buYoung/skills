"""Validate and optionally fix modular architectural and 2.5D tile kit pieces.

Checks applied transforms, evaluated XY/Z grid snapping (including world-corner checks for
bottom-center/center tiles), pivot convention, outer-face XYZ seam alignment, pairwise
touching mating-boundary parity (flagging 2-vert vs 3-vert T-junction splits while separating
seams covered by `kit_seam_occluder` or overlapping pillar/trim volumes), texel density
consistency across the kit, and prefix naming. --fix bakes the exact affine world transform
(including shear and posed bone parents) into basis geometry and all authored shape keys while
transforming shared multi-user Mesh datablocks ONCE per linked group (preserving GPU instancing!),
preserving evaluated world bounds on live self-origin Mirror modifiers via dedicated mirror-plane
Empties, relocating origins to --pivot without moving world geometry, preserving child world
transforms, and refusing un-preservable origin-dependent stacks, animated/driven transforms, or
unsupported parent hierarchies upfront with `ok: False` before mutating data.

Modes:
  arch     architectural kit (walls/floors/trims): allows thin sub-grid thickness on one axis
  tile25d  2.5D / isometric tile kit: requires BOTH X and Y footprint axes to be positive integer
           multiples of --grid (>= 1x1 cell)

Pivot conventions:
  corner        bounding-box min (x, y, z) - standard architectural wall/floor kit convention
  bottom-center bottom-face center (mid_x, mid_y, min_z) - common 2.5D tile/prop convention
  center        bounding-box center

Usage:
  blender -b kit.blend -P kit_check.py -- [--objects SM_Wall_4m SM_Floor_4m] [--grid 0.5]
      [--pivot corner|bottom-center|center] [--mode arch|tile25d] [--texture 2048]
      [--tol 0.001] [--prefix SM_] [--no-check-mating-seams] [--fix] [--save out.blend]
  MCP: import kit_check; print(kit_check.run(objects=["SM_Wall_4m"], grid=0.5, fix=True))
"""
from __future__ import annotations

from collections import defaultdict
import math
import os
import sys

import bmesh
import bpy
import numpy as np
from bpy_extras import anim_utils
from mathutils import Matrix, Vector
from mathutils.bvhtree import BVHTree

sys.dont_write_bytecode = True  # before the first local import on a raw Blender -P invocation
sys.path.insert(0, os.path.dirname(__file__))
import _bpyx as bx  # noqa: E402

OCCLUDER_NAME_TOKENS = (
    "pillar",
    "column",
    "pilaster",
    "trim",
    "molding",
    "cover",
    "seam_cap",
    "post",
)

ORIGIN_DEPENDENT_UNSUPPORTED = {
    "SIMPLE_DEFORM",
    "ARRAY",
    "CURVE",
    "LATTICE",
    "HOOK",
    "WARP",
    "WAVE",
}


def _on_grid(val: float, grid: float, tol: float) -> bool:
    return abs(val / grid - round(val / grid)) * grid <= tol


def _pivot_target(lo, hi, pivot: str) -> Vector:
    v_lo, v_hi = Vector(lo), Vector(hi)
    if pivot == "corner":
        return v_lo
    mid = (v_lo + v_hi) * 0.5
    return Vector((mid.x, mid.y, v_lo.z)) if pivot == "bottom-center" else mid


def _texel_density(ob: bpy.types.Object, me: bpy.types.Mesh, texture: int) -> float | None:
    if not me.uv_layers or not me.polygons:
        return None
    me.calc_loop_triangles()
    uv_layer = me.uv_layers.active
    if uv_layer is None:
        return None
    uv_data = uv_layer.uv
    mw = ob.matrix_world
    a3 = a2 = 0.0
    for tri in me.loop_triangles:
        p = [mw @ me.vertices[vi].co for vi in tri.vertices]
        q = [Vector((*uv_data[li].vector, 0.0)) for li in tri.loops]
        a3 += (p[1] - p[0]).cross(p[2] - p[0]).length * 0.5
        a2 += (q[1] - q[0]).cross(q[2] - q[0]).length * 0.5
    return math.sqrt(a2 / a3) * texture if a3 > 0.0 and a2 > 0.0 else None


def _transform_shape_keys(me: bpy.types.Mesh, xform: Matrix) -> None:
    if me.shape_keys is None:
        return
    m3 = np.array(xform.to_3x3(), dtype=np.float32)
    t = np.array(xform.translation, dtype=np.float32)
    for kb in me.shape_keys.key_blocks:
        buf = np.empty(len(kb.data) * 3, dtype=np.float32)
        kb.data.foreach_get("co", buf)
        pts = buf.reshape(-1, 3) @ m3.T + t
        kb.data.foreach_set("co", pts.ravel())


SUPPORTED_PARENT_TYPES = {"OBJECT", "BONE", "ARMATURE"}

_TRANSFORM_DATA_PATHS = {
    "location",
    "rotation_euler",
    "rotation_quaternion",
    "rotation_axis_angle",
    "scale",
    "delta_location",
    "delta_rotation_euler",
    "delta_rotation_quaternion",
    "delta_scale",
}


def _action_transform_paths(act, slot=None) -> set[str]:
    if act is None:
        return set()
    bags = []
    if slot is not None:
        cb = anim_utils.action_get_channelbag_for_slot(act, slot)
        if cb is not None:
            bags.append(cb)
    else:
        for layer in getattr(act, "layers", ()):
            for strip in getattr(layer, "strips", ()):
                for cb in getattr(strip, "channelbags", ()):
                    bags.append(cb)
    return {
        fc.data_path
        for cb in bags
        for fc in getattr(cb, "fcurves", ())
        if fc.data_path in _TRANSFORM_DATA_PATHS
    }


def _animated_transform_reasons(ob: bpy.types.Object) -> list[str]:
    ad = ob.animation_data
    if ad is None:
        return []
    reasons: list[str] = []
    driven = sorted({d.data_path for d in ad.drivers if d.data_path in _TRANSFORM_DATA_PATHS})
    if driven:
        reasons.append(f"driven transform channel(s) {driven}")
    act_paths = sorted(_action_transform_paths(ad.action, getattr(ad, "action_slot", None)))
    if act_paths:
        reasons.append(f"animated transform channel(s) {act_paths} in action {ad.action.name!r}")
    for tr in ad.nla_tracks:
        for st in tr.strips:
            nla_paths = sorted(_action_transform_paths(st.action, getattr(st, "action_slot", None)))
            if nla_paths:
                reasons.append(
                    f"animated transform channel(s) {nla_paths} in NLA track {tr.name!r} strip {st.name!r}"
                )
    return reasons


def _effective_parent_matrix(ob: bpy.types.Object) -> Matrix:
    """Recover the exact effective world parent transform (works for OBJECT, BONE, ARMATURE, and shear)."""
    if ob.parent_type not in SUPPORTED_PARENT_TYPES:
        raise ValueError(
            f"cannot --fix {ob.name!r}: unsupported parent_type {ob.parent_type!r} "
            f"(supported: {sorted(SUPPORTED_PARENT_TYPES)})"
        )
    m_local = ob.matrix_local.copy()
    if abs(m_local.determinant()) < 1e-12:
        raise ValueError(f"cannot --fix {ob.name!r}: local transform is singular (zero scale)")
    m_parent_eff = ob.matrix_world @ m_local.inverted()
    if abs(m_parent_eff.determinant()) < 1e-10:
        raise ValueError(f"cannot --fix {ob.name!r}: effective parent transform of {ob.parent.name!r} is singular")
    return m_parent_eff


def _has_shear(m3: Matrix, eps: float = 1e-4) -> bool:
    cols = [Vector((m3[0][c], m3[1][c], m3[2][c])) for c in range(3)]
    for c in cols:
        if c.length < 1e-8:
            return True
    u = [c.normalized() for c in cols]
    return (
        abs(u[0].dot(u[1])) > eps
        or abs(u[0].dot(u[2])) > eps
        or abs(u[1].dot(u[2])) > eps
    )


def _preflight_origin_modifiers(ob: bpy.types.Object) -> None:
    """Validate live modifiers that depend on object local origin/axes before `--fix`."""
    m3 = ob.matrix_world.to_3x3()
    sheared = _has_shear(m3)
    _, rot, scl = ob.matrix_world.decompose()
    has_rot_or_scale = rot.angle > 1e-4 or any(abs(s - 1.0) > 1e-4 for s in scl) or sheared

    for md in ob.modifiers:
        if not (getattr(md, "show_viewport", True) or getattr(md, "show_render", True)):
            continue
        mtype = md.type
        if mtype == "MIRROR":
            m_obj = getattr(md, "mirror_object", None)
            if m_obj == ob:
                raise ValueError(
                    f"cannot --fix {ob.name!r}: Mirror modifier {md.name!r} self-references {ob.name!r}"
                )
            if m_obj is None and sheared:
                raise ValueError(
                    f"cannot --fix {ob.name!r}: sheared transform cannot be preserved across self-origin "
                    f"Mirror modifier {md.name!r}; apply Mirror or clear shear first"
                )
        elif mtype == "ARRAY":
            if getattr(md, "use_object_offset", False):
                raise ValueError(
                    f"cannot --fix {ob.name!r}: Array modifier {md.name!r} uses use_object_offset "
                    "which shifts evaluated bounds when object origin/axes change; apply Array first"
                )
            if has_rot_or_scale and getattr(md, "use_constant_offset", False):
                raise ValueError(
                    f"cannot --fix {ob.name!r}: Array modifier {md.name!r} uses local constant_offset "
                    "with unapplied rotation/scale; apply Array or scale/rotation first"
                )
        elif mtype == "SIMPLE_DEFORM":
            if getattr(md, "origin", None) is None or has_rot_or_scale:
                raise ValueError(
                    f"cannot --fix {ob.name!r}: SimpleDeform modifier {md.name!r} (origin={getattr(md, 'origin', None)}) "
                    "alters evaluated bounds when origin/transform is baked; apply modifier first"
                )
        elif mtype == "DISPLACE":
            if getattr(md, "texture", None) is not None and getattr(md, "texture_coords", "LOCAL") == "LOCAL":
                raise ValueError(
                    f"cannot --fix {ob.name!r}: Displace modifier {md.name!r} uses LOCAL texture_coords "
                    "which shifts procedural displacement when origin moves"
                )
        elif mtype in ORIGIN_DEPENDENT_UNSUPPORTED:
            raise ValueError(
                f"cannot --fix {ob.name!r}: live {mtype} modifier {md.name!r} depends on local object origin/axes"
            )


def _preflight_fix(ob: bpy.types.Object) -> None:
    """Validate that `ob` can be safely fixed before mutating any mesh or object in the kit."""
    if len(ob.data.vertices) == 0:
        return
    if any(not c.mute for c in ob.constraints):
        raise ValueError(f"cannot --fix {ob.name!r}: active object constraints control its world transform")
    anim_reasons = _animated_transform_reasons(ob)
    if anim_reasons:
        raise ValueError(f"cannot --fix {ob.name!r}: {'; '.join(anim_reasons)}")
    if abs(ob.matrix_world.determinant()) < 1e-12:
        raise ValueError(f"cannot --fix {ob.name!r}: object has a singular (zero-scale) world transform")
    if ob.parent is not None:
        _effective_parent_matrix(ob)
    _preflight_origin_modifiers(ob)


def _bind_self_mirror_empties(ob: bpy.types.Object, mw_before: Matrix) -> list[str]:
    """Attach dedicated mirror-plane Empties for self-origin Mirror modifiers so evaluated world bounds stay identical."""
    created_helpers: list[str] = []
    loc_b, rot_b, scl_b = mw_before.decompose()
    cols = list(ob.users_collection) if ob.users_collection else [bpy.context.scene.collection]

    for md in ob.modifiers:
        if md.type != "MIRROR":
            continue
        if not (md.show_viewport or md.show_render):
            continue
        if md.mirror_object is not None:
            continue
        helper_name = f"EMPTY_Mirror_{ob.name}_{md.name}"
        empty = bpy.data.objects.get(helper_name)
        if empty is None or empty.type != "EMPTY":
            if empty is not None:
                helper_name = f"{helper_name}_Origin"
            empty = bpy.data.objects.new(helper_name, None)
            empty.empty_display_type = "PLAIN_AXES"
            empty.empty_display_size = 0.1
            empty.hide_render = True
            empty["kit_mirror_helper"] = ob.name
        for col in cols:
            if empty.name not in col.objects:
                col.objects.link(empty)
        empty.matrix_world = Matrix.LocRotScale(loc_b, rot_b, Vector((1.0, 1.0, 1.0)))
        for ax in range(3):
            if scl_b[ax] < 0.0 and md.use_bisect_axis[ax]:
                md.use_bisect_flip_axis[ax] = not md.use_bisect_flip_axis[ax]
        md.mirror_object = empty
        created_helpers.append(empty.name)
    return created_helpers


def _ancestor_depth(ob: bpy.types.Object) -> int:
    d = 0
    cur = ob.parent
    seen: set[int] = set()
    while cur is not None and cur.as_pointer() not in seen:
        seen.add(cur.as_pointer())
        d += 1
        cur = cur.parent
    return d


def _fix_pieces(obs: list[bpy.types.Object], pivot: str) -> list[str]:
    """Fix all target pieces, transforming shared multi-user Mesh datablocks ONCE per linked group."""
    non_empty = [ob for ob in obs if len(ob.data.vertices) > 0]
    if not non_empty:
        return []

    mw_before_map: dict[bpy.types.Object, Matrix] = {ob: ob.matrix_world.copy() for ob in non_empty}
    depsgraph = bpy.context.evaluated_depsgraph_get()

    # Only instances needing the same mesh-space change may keep sharing geometry.
    # Evaluate every instance first: two Solidify modifiers of the same type can have different bounds.
    groups = defaultdict(list)
    for ob in non_empty:
        m3 = mw_before_map[ob].to_3x3()
        eval_ob = ob.evaluated_get(depsgraph)
        eval_me = eval_ob.to_mesh()
        try:
            me = eval_me if eval_me is not None and len(eval_me.vertices) else ob.data
            co = np.empty(len(me.vertices) * 3, dtype=np.float32)
            me.vertices.foreach_get("co", co)
            pts = co.reshape(-1, 3) @ np.asarray(m3, dtype=np.float32).T
            pivot_rel = _pivot_target(pts.min(axis=0), pts.max(axis=0), pivot)
        finally:
            eval_ob.to_mesh_clear()
        key = (ob.data.as_pointer(), tuple(v for row in m3 for v in row), tuple(pivot_rel))
        groups[key].append(ob)

    obj_plan: dict[bpy.types.Object, tuple[Vector, Matrix]] = {}
    for (_, _, pivot_coords), grp_obs in groups.items():
        ref_ob = grp_obs[0]
        orig_me = ref_ob.data
        ref_m3 = mw_before_map[ref_ob].to_3x3()
        p0 = Vector(pivot_coords)
        mesh_xform = Matrix.Translation(-p0) @ ref_m3.to_4x4()

        if orig_me.users > len(grp_obs):
            # Shared with untargeted objects outside `grp_obs`: allocate ONE shared copy for the entire linked group.
            target_me = orig_me.copy()
            for ob in grp_obs:
                ob.data = target_me
        else:
            target_me = orig_me

        # Bind dedicated mirror-plane Empties for any self-origin Mirror modifiers BEFORE shifting local mesh/origin.
        for ob in grp_obs:
            _bind_self_mirror_empties(ob, mw_before_map[ob])

        target_me.transform(mesh_xform)
        _transform_shape_keys(target_me, mesh_xform)
        if mesh_xform.determinant() < 0:
            target_me.flip_normals()
        target_me.update()

        for ob in grp_obs:
            t_after = Vector(mw_before_map[ob].translation) + p0
            full_xform = Matrix.Translation(-t_after) @ mw_before_map[ob]
            obj_plan[ob] = (t_after, full_xform)

    helper_names: list[str] = [
        o.name for o in bpy.data.objects if o.type == "EMPTY" and o.get("kit_mirror_helper") in {x.name for x in non_empty}
    ]

    # Update object transforms in top-down hierarchy order so parent fixes never disturb child fixes.
    for ob in sorted(non_empty, key=_ancestor_depth):
        t_after, full_xform = obj_plan[ob]
        bpy.context.view_layer.update()
        m_parent_eff = _effective_parent_matrix(ob) if ob.parent is not None else None
        children = [
            (c, c.matrix_world.copy(), c.matrix_parent_inverse.copy())
            for c in bpy.data.objects
            if c.parent == ob
        ]

        ob.delta_location = (0.0, 0.0, 0.0)
        ob.delta_rotation_euler = (0.0, 0.0, 0.0)
        ob.delta_rotation_quaternion = (1.0, 0.0, 0.0, 0.0)
        ob.delta_scale = (1.0, 1.0, 1.0)

        if m_parent_eff is not None:
            ob.matrix_parent_inverse = m_parent_eff.inverted()
            ob.matrix_basis = Matrix.Translation(t_after)
        else:
            ob.matrix_world = Matrix.Translation(t_after)

        bpy.context.view_layer.update()
        for child, child_mw, child_pi in children:
            if child.parent_type == "OBJECT":
                child.matrix_parent_inverse = full_xform @ child_pi
            else:
                child.matrix_world = child_mw
        if children:
            bpy.context.view_layer.update()

    return sorted(set(helper_names))


def _is_seam_occluder(ob: bpy.types.Object) -> bool:
    if bool(ob.get("kit_seam_occluder")):
        return True
    low = ob.name.lower()
    return any(tok in low for tok in OCCLUDER_NAME_TOKENS)


def _point_seg_dist(pt: Vector, a: Vector, b: Vector) -> tuple[float, float, float]:
    """Return `(perp_dist, proj_dist_along_ab, seg_len)` from `pt` to segment `a -> b`."""
    ab = b - a
    seg_len = ab.length
    if seg_len <= 1e-9:
        return (pt - a).length, 0.0, 0.0
    u = ab / seg_len
    proj = (pt - a).dot(u)
    clamped = min(max(proj, 0.0), seg_len)
    closest = a + u * clamped
    return (pt - closest).length, proj, seg_len


def _extract_world_geom_cache(ob: bpy.types.Object, depsgraph) -> dict | None:
    """Extract deduplicated world-space vertices, edges, AABB, and BVHTree for mating-seam checks."""
    eval_ob = ob.evaluated_get(depsgraph)
    me = eval_ob.to_mesh()
    try:
        if me is None or len(me.vertices) == 0 or len(me.polygons) == 0:
            return None
        mw = ob.matrix_world.copy()
        bm = bmesh.new()
        try:
            bm.from_mesh(me)
            bm.transform(mw)
            if mw.determinant() < 0.0:
                bmesh.ops.reverse_faces(bm, faces=bm.faces[:])
            bm.verts.ensure_lookup_table()
            bm.edges.ensure_lookup_table()
            bm.faces.ensure_lookup_table()

            # Deduplicate coincident split vertices within 1e-5 m so UV/normal splits do not inflate counts.
            uniq_verts: list[Vector] = []
            vert_remap: list[int] = []
            grid_cell = 2e-5
            buckets: dict[tuple[int, int, int], list[int]] = defaultdict(list)
            for v in bm.verts:
                co = v.co.copy()
                gx, gy, gz = int(round(co.x / grid_cell)), int(round(co.y / grid_cell)), int(round(co.z / grid_cell))
                found = -1
                for dx in (-1, 0, 1):
                    for dy in (-1, 0, 1):
                        for dz in (-1, 0, 1):
                            for cand in buckets.get((gx + dx, gy + dy, gz + dz), ()):
                                if (uniq_verts[cand] - co).length <= 1e-5:
                                    found = cand
                                    break
                            if found >= 0:
                                break
                        if found >= 0:
                            break
                    if found >= 0:
                        break
                if found < 0:
                    found = len(uniq_verts)
                    uniq_verts.append(co)
                    buckets[(gx, gy, gz)].append(found)
                vert_remap.append(found)

            uniq_edges: set[tuple[int, int]] = set()
            for ed in bm.edges:
                ia, ib = vert_remap[ed.verts[0].index], vert_remap[ed.verts[1].index]
                if ia != ib:
                    uniq_edges.add((min(ia, ib), max(ia, ib)))

            # Deduplicated coordinates and boundary edges above are independent copies.
            bmesh.ops.triangulate(bm, faces=bm.faces[:])
            tri_verts = [v.co.copy() for v in bm.verts]
            tri_polys = [tuple(v.index for v in f.verts) for f in bm.faces]
            bvh = BVHTree.FromPolygons(tri_verts, tri_polys, epsilon=0.0) if tri_polys else None

            xs = [p.x for p in uniq_verts]
            ys = [p.y for p in uniq_verts]
            zs = [p.z for p in uniq_verts]
            lo = Vector((min(xs), min(ys), min(zs)))
            hi = Vector((max(xs), max(ys), max(zs)))
            return {
                "ob": ob,
                "name": ob.name,
                "lo": lo,
                "hi": hi,
                "verts": uniq_verts,
                "edges": sorted(uniq_edges),
                "bvh": bvh,
                "is_occluder": _is_seam_occluder(ob),
            }
        finally:
            bm.free()
    finally:
        eval_ob.to_mesh_clear()


def _compare_mating_seams(
    obs: list[bpy.types.Object],
    depsgraph,
    tol: float,
    pieces: dict[str, dict],
) -> dict[str, object]:
    """Compare touching mating boundaries pairwise across placed kit pieces (Task 21)."""
    seam_tol = max(float(tol) * 2.0, 0.002)
    target_ptrs = {ob.as_pointer() for ob in obs}

    # Include visible scene seam occluders (pillars/trims/kit_seam_occluder) even if not passed in --objects.
    extra_occluders = [
        o for o in bpy.context.scene.objects
        if o is not None
        and o.type == "MESH"
        and o.visible_get()
        and o.as_pointer() not in target_ptrs
        and not o.get("part_split_preview")
        and _is_seam_occluder(o)
    ]

    caches: dict[str, dict] = {}
    for ob in list(obs) + extra_occluders:
        c = _extract_world_geom_cache(ob, depsgraph)
        if c is not None:
            caches[ob.name] = c

    structural = [caches[ob.name] for ob in obs if ob.name in caches and not caches[ob.name]["is_occluder"]]
    occluders = [c for c in caches.values() if c["is_occluder"]]

    matched_seams: list[dict] = []
    mismatched_seams: list[dict] = []
    occluded_seams: list[dict] = []
    checked_pairs = 0

    occ_pad = max(seam_tol * 4.0, 0.025)

    def _covering_occluders(pts: list[Vector]) -> list[str]:
        if not pts or not occluders:
            return []
        cov_sets: list[set[str]] = []
        for pt in pts:
            pt_cov: set[str] = set()
            for oc in occluders:
                olo, ohi = oc["lo"], oc["hi"]
                if (
                    olo.x - occ_pad <= pt.x <= ohi.x + occ_pad
                    and olo.y - occ_pad <= pt.y <= ohi.y + occ_pad
                    and olo.z - occ_pad <= pt.z <= ohi.z + occ_pad
                ):
                    if oc["bvh"] is not None:
                        loc, _, _, dist = oc["bvh"].find_nearest(pt)
                        max_reach = max((ohi - olo).length * 0.5, occ_pad)
                        if loc is not None and dist <= max_reach:
                            pt_cov.add(oc["name"])
                    else:
                        pt_cov.add(oc["name"])
            cov_sets.append(pt_cov)
        # Check which occluders cover the seam (either a single occluder or union of occluders covering all points)
        if all(bool(s) for s in cov_sets):
            return sorted(set().union(*cov_sets))
        return []

    for i in range(len(structural)):
        ca = structural[i]
        lo_a, hi_a = ca["lo"], ca["hi"]
        for j in range(i + 1, len(structural)):
            cb = structural[j]
            lo_b, hi_b = cb["lo"], cb["hi"]

            if (
                hi_a.x + seam_tol < lo_b.x or hi_b.x + seam_tol < lo_a.x
                or hi_a.y + seam_tol < lo_b.y or hi_b.y + seam_tol < lo_a.y
                or hi_a.z + seam_tol < lo_b.z or hi_b.z + seam_tol < lo_a.z
            ):
                continue

            bvh_a, bvh_b = ca["bvh"], cb["bvh"]
            if bvh_a is None or bvh_b is None:
                continue

            c_idx_a: set[int] = set()
            for vi, p in enumerate(ca["verts"]):
                loc, _, _, dist = bvh_b.find_nearest(p)
                if loc is not None and dist <= seam_tol:
                    c_idx_a.add(vi)

            c_idx_b: set[int] = set()
            for vj, q in enumerate(cb["verts"]):
                loc, _, _, dist = bvh_a.find_nearest(q)
                if loc is not None and dist <= seam_tol:
                    c_idx_b.add(vj)

            # Also catch vertices lying inside an unsplit opposing edge when a T-junction vertex sits on an edge!
            edges_a_all = [(ca["verts"][u], ca["verts"][v], u, v) for u, v in ca["edges"]]
            edges_b_all = [(cb["verts"][u], cb["verts"][v], u, v) for u, v in cb["edges"]]

            if len(c_idx_a) < 2 and len(c_idx_b) < 2:
                continue

            pts_contact = [ca["verts"][vi] for vi in sorted(c_idx_a)] + [cb["verts"][vj] for vj in sorted(c_idx_b)]
            span_lo = Vector((min(p.x for p in pts_contact), min(p.y for p in pts_contact), min(p.z for p in pts_contact)))
            span_hi = Vector((max(p.x for p in pts_contact), max(p.y for p in pts_contact), max(p.z for p in pts_contact)))
            if (span_hi - span_lo).length <= seam_tol * 3.0:
                continue  # Ignore 0D point-corner kisses between diagonal tiles

            checked_pairs += 1
            c_verts_a = [ca["verts"][vi] for vi in sorted(c_idx_a)]
            c_verts_b = [cb["verts"][vj] for vj in sorted(c_idx_b)]
            c_edges_a = [(pa, pb) for pa, pb, u, v in edges_a_all if u in c_idx_a and v in c_idx_a]
            c_edges_b = [(qa, qb) for qa, qb, u, v in edges_b_all if u in c_idx_b and v in c_idx_b]

            # 1. Vertex-to-vertex coordinate parity
            unmatched_pts_a: list[Vector] = []
            unmatched_pts_b: list[Vector] = []
            matched_deltas: list[float] = []

            for p in c_verts_a:
                dists = [(p - q).length for q in c_verts_b]
                best = min(dists) if dists else float("inf")
                if best <= seam_tol:
                    matched_deltas.append(best)
                else:
                    unmatched_pts_a.append(p)

            for q in c_verts_b:
                dists = [(q - p).length for p in c_verts_a]
                best = min(dists) if dists else float("inf")
                if best <= seam_tol:
                    matched_deltas.append(best)
                else:
                    unmatched_pts_b.append(q)

            # 2. Explicit T-junction split detection (e.g. 2-vert edge on A vs 3-vert subdivided edge on B)
            t_junction_pts: list[Vector] = []
            t_junction_details: list[str] = []

            for pa, pb in c_edges_a:
                interior_splits = []
                for q in c_verts_b:
                    perp, proj, slen = _point_seg_dist(q, pa, pb)
                    if slen > seam_tol * 2.5 and perp <= seam_tol and seam_tol < proj < (slen - seam_tol):
                        if not any((q - p_exist).length <= seam_tol for p_exist in c_verts_a):
                            interior_splits.append(q)
                if interior_splits:
                    t_junction_pts.extend(interior_splits)
                    t_junction_details.append(
                        f"{ca['name']} 2-vert edge split into {2 + len(interior_splits)}-vert by {cb['name']}"
                    )

            for qa, qb in c_edges_b:
                interior_splits = []
                for p in c_verts_a:
                    perp, proj, slen = _point_seg_dist(p, qa, qb)
                    if slen > seam_tol * 2.5 and perp <= seam_tol and seam_tol < proj < (slen - seam_tol):
                        if not any((p - q_exist).length <= seam_tol for q_exist in c_verts_b):
                            interior_splits.append(p)
                if interior_splits:
                    t_junction_pts.extend(interior_splits)
                    t_junction_details.append(
                        f"{cb['name']} 2-vert edge split into {2 + len(interior_splits)}-vert by {ca['name']}"
                    )

            # Deduplicate T-junction world coordinates
            dedup_tj: list[Vector] = []
            for tp in t_junction_pts:
                if not any((tp - ex).length <= seam_tol for ex in dedup_tj):
                    dedup_tj.append(tp)

            has_mismatch = bool(dedup_tj or unmatched_pts_a or unmatched_pts_b or len(c_verts_a) != len(c_verts_b))
            check_pts = (dedup_tj + unmatched_pts_a + unmatched_pts_b) if has_mismatch else pts_contact
            covered_by = _covering_occluders(check_pts)

            seam_record = {
                "pair": [ca["name"], cb["name"]],
                "verts_a": len(c_verts_a),
                "verts_b": len(c_verts_b),
                "edges_a": len(c_edges_a),
                "edges_b": len(c_edges_b),
                "unmatched_a": len(unmatched_pts_a),
                "unmatched_b": len(unmatched_pts_b),
                "t_junction_count": len(dedup_tj),
                "t_junction_points": [bx.r(tuple(tp), 4) for tp in dedup_tj[:8]],
                "t_junction_details": t_junction_details[:6],
                "max_coord_delta_m": round(max(matched_deltas), 5) if matched_deltas else 0.0,
            }

            if covered_by:
                seam_record["covered_by"] = covered_by
                seam_record["underlying_parity"] = not has_mismatch
                occluded_seams.append(seam_record)
            elif has_mismatch:
                mismatched_seams.append(seam_record)
                tj_note = (
                    f", {len(dedup_tj)} T-junction split(s) ({'; '.join(t_junction_details[:2])})"
                    if dedup_tj
                    else ""
                )
                msg_a = (
                    f"mating seam mismatch with {cb['name']}: {len(c_verts_a)} vs {len(c_verts_b)} boundary verts "
                    f"(unmatched {len(unmatched_pts_a)}/{len(unmatched_pts_b)}{tj_note})"
                )
                msg_b = (
                    f"mating seam mismatch with {ca['name']}: {len(c_verts_b)} vs {len(c_verts_a)} boundary verts "
                    f"(unmatched {len(unmatched_pts_b)}/{len(unmatched_pts_a)}{tj_note})"
                )
                if ca["name"] in pieces:
                    pieces[ca["name"]]["errors"].append(msg_a)
                if cb["name"] in pieces:
                    pieces[cb["name"]]["errors"].append(msg_b)
            else:
                matched_seams.append(seam_record)

    return {
        "checked_pairs": checked_pairs,
        "matched_count": len(matched_seams),
        "mismatched_count": len(mismatched_seams),
        "occluded_count": len(occluded_seams),
        "matched_seams": matched_seams,
        "mismatched_seams": mismatched_seams,
        "occluded_seams": occluded_seams,
    }


def run(
    objects=None,
    grid: float = 0.5,
    pivot: str = "corner",
    mode: str = "arch",
    texture: int = 2048,
    tol: float = 0.001,
    prefix: str = "SM_",
    fix: bool = False,
    check_mating_seams: bool = True,
) -> dict[str, object]:
    bx.object_mode()
    bpy.context.view_layer.update()
    if grid <= 0:
        raise ValueError("--grid must be positive")
    if pivot not in ("corner", "bottom-center", "center"):
        raise ValueError("--pivot must be corner, bottom-center, or center")
    if mode not in ("arch", "tile25d"):
        raise ValueError("--mode must be arch or tile25d")

    obs = bx.objects(objects, types=("MESH",))
    if not obs:
        raise ValueError("no mesh objects to check")

    mirror_helpers: list[str] = []
    if fix:
        try:
            for ob in obs:
                _preflight_fix(ob)
        except ValueError as exc:
            return {
                "ok": False,
                "pass": False,
                "fixed": False,
                "mode": mode,
                "grid_m": grid,
                "pivot": pivot,
                "error": str(exc),
            }
        mirror_helpers = _fix_pieces(obs, pivot)
        bpy.context.view_layer.update()

    depsgraph = bpy.context.evaluated_depsgraph_get()
    pieces: dict[str, dict] = {}
    tds: dict[str, float] = {}

    for ob in obs:
        errs: list[str] = []
        warns: list[str] = []
        eval_ob = ob.evaluated_get(depsgraph)
        me = eval_ob.to_mesh()
        try:
            if me is None or len(me.vertices) == 0:
                errs.append("mesh has no vertices")
                pieces[ob.name] = {
                    "dims_m": [0.0, 0.0, 0.0],
                    "footprint_cells": [0.0, 0.0],
                    "tris": 0,
                    "texel_px_per_m": None,
                    "errors": errs,
                    "warnings": warns,
                }
                continue

            mw = ob.matrix_world
            loc, rot, scl = mw.decompose()
            if any(abs(s - 1.0) > 1e-4 for s in scl):
                errs.append(f"unapplied scale {bx.r(list(scl), 3)}")
            if rot.angle > 1e-4:
                errs.append(f"unapplied rotation {round(math.degrees(rot.angle), 2)} deg")

            co = np.empty(len(me.vertices) * 3, dtype=np.float32)
            me.vertices.foreach_get("co", co)
            co = co.reshape(-1, 3)
            lo, hi = co.min(axis=0), co.max(axis=0)
            dims = hi - lo

            m3 = np.array(mw.to_3x3(), dtype=np.float32)
            t_vec = np.array(mw.translation, dtype=np.float32)
            w_pts = co @ m3.T + t_vec
            w_lo, w_hi = w_pts.min(axis=0), w_pts.max(axis=0)
            w_dims = w_hi - w_lo
            cells = [round(float(w_dims[0]) / grid, 3), round(float(w_dims[1]) / grid, 3)]

            if mode == "tile25d":
                bad_tile = [
                    round(float(d), 4)
                    for d in w_dims[:2]
                    if float(d) < grid - tol or not _on_grid(float(d), grid, tol)
                ]
                if bad_tile:
                    errs.append(
                        f"2.5D tile footprint {bx.r(w_dims[:2].tolist(), 4)} m ({cells} cells) "
                        f"must be positive integer multiples of the {grid} m grid (>= 1x1 cell)"
                    )
                if abs(float(w_lo[2])) > max(tol, 1e-3):
                    warns.append(f"2.5D tile base z={round(float(w_lo[2]), 4)} m (expected z=0 ground plane)")
            else:
                bad_xy = [round(float(d), 4) for d in w_dims[:2] if d >= grid - tol and not _on_grid(float(d), grid, tol)]
                if bad_xy:
                    errs.append(f"footprint {bx.r(w_dims.tolist(), 4)} m is not a multiple of the {grid} m grid")
                if w_dims[2] > tol and not _on_grid(float(w_dims[2]), grid, tol):
                    warns.append(f"height {round(float(w_dims[2]), 4)} m is off-grid (fine for props, not modular walls)")

            tgt = _pivot_target(lo, hi, pivot)
            if tgt.length > tol:
                errs.append(f"pivot is not at {pivot}: offset {bx.r(list(tgt), 4)} m (use --fix)")

            # Check XY grid placement: for bottom-center / center pivots on grid-spanning tiles/modules,
            # odd cell counts (1x1, 3x1) legitimately sit at half-grid centers (k + 0.5)*grid while their
            # world bounding corners (w_lo, w_hi) sit strictly on grid lines!
            off_grid = False
            for ax in range(2):
                if pivot in ("bottom-center", "center") and float(w_dims[ax]) >= grid - tol:
                    if not (_on_grid(float(w_lo[ax]), grid, tol) and _on_grid(float(w_hi[ax]), grid, tol)):
                        off_grid = True
                else:
                    if not _on_grid(float(loc[ax]), grid, tol):
                        off_grid = True
            if off_grid:
                warns.append(
                    f"placed off-grid at {bx.r(list(loc), 4)} (bounds {bx.r(w_lo[:2].tolist(), 4)}..{bx.r(w_hi[:2].tolist(), 4)})"
                )

            bm = bmesh.new()
            try:
                bm.from_mesh(me)
                open_verts = {v for ed in bm.edges if ed.is_boundary for v in ed.verts}
                axes = [i for i in range(3) if dims[i] > tol]
                inner = [v for v in open_verts if not any(abs(v.co[i] - b[i]) <= tol for b in (lo, hi) for i in axes)]
                inner_set = set(inner)
                w_seam = [mw @ v.co for v in open_verts if v not in inner_set]
            finally:
                bm.free()

            if inner:
                errs.append(f"{len(inner)} open-edge vert(s) inside the piece (holes; seams must lie on outer faces)")

            # Audit XYZ seam coordinates (including Z!) along grid-spanning axes while exempting thin-wall profiles (< grid).
            grid_axes = [i for i in range(3) if float(w_dims[i]) >= grid - tol]
            if w_seam and grid_axes and not all(
                _on_grid(float(wc[i]), grid, tol)
                for wc in w_seam
                for i in grid_axes
            ):
                warns.append("seam vertices lie off-grid (XYZ): adjacent kit pieces will not weld cleanly")

            if prefix and not ob.name.startswith(prefix):
                warns.append(f"name lacks {prefix!r} prefix")

            me.calc_loop_triangles()
            tris_count = len(me.loop_triangles)
            td = _texel_density(ob, me, int(texture))
            if td is None:
                warns.append("no UVs")
            else:
                tds[ob.name] = td

            pieces[ob.name] = {
                "dims_m": bx.r(w_dims.tolist(), 4),
                "footprint_cells": cells,
                "tris": tris_count,
                "texel_px_per_m": round(td, 1) if td is not None else None,
                "errors": errs,
                "warnings": warns,
            }
        finally:
            eval_ob.to_mesh_clear()

    if len(tds) > 1:
        med = float(np.median(list(tds.values())))
        if med > 0:
            for name, td in tds.items():
                if abs(td - med) / med > 0.25:
                    pieces[name]["warnings"].append(
                        f"texel density {round(td)} px/m deviates >25% from kit median {round(med)} px/m"
                    )

    mating_seams = (
        _compare_mating_seams(obs, depsgraph, tol, pieces)
        if check_mating_seams and len(obs) >= 2
        else {
            "checked_pairs": 0,
            "matched_count": 0,
            "mismatched_count": 0,
            "occluded_count": 0,
            "matched_seams": [],
            "mismatched_seams": [],
            "occluded_seams": [],
        }
    )

    passed = not any(p["errors"] for p in pieces.values())
    res: dict[str, object] = {
        "ok": True,
        "pass": passed,
        "mode": mode,
        "grid_m": grid,
        "pivot": pivot,
        "fixed": bool(fix),
        "pieces": pieces,
        "mating_seams": mating_seams,
    }
    if mirror_helpers:
        res["mirror_helpers"] = mirror_helpers
    return res


if __name__ == "__main__":
    p = bx.add_common(bx.parser(__doc__))
    p.add_argument("--grid", type=float, default=0.5, help="modular grid step in meters")
    p.add_argument("--pivot", default="corner", choices=("corner", "bottom-center", "center"))
    p.add_argument("--mode", default="arch", choices=("arch", "tile25d"), help="validation ruleset")
    p.add_argument("--texture", type=int, default=2048, help="reference texture width in px for texel density")
    p.add_argument("--tol", type=float, default=0.001, help="grid/seam tolerance in meters")
    p.add_argument("--prefix", default="SM_", help="expected object name prefix (empty string to disable)")
    p.add_argument("--fix", action="store_true", help="apply rotation/scale (preserving linked Mesh instances) and move origin to --pivot")
    seam_grp = p.add_mutually_exclusive_group()
    seam_grp.add_argument(
        "--check-mating-seams",
        dest="check_mating_seams",
        action="store_true",
        default=True,
        help="audit pairwise touching boundary vertex/edge parity across placed kit pieces (default)",
    )
    seam_grp.add_argument(
        "--no-check-mating-seams",
        dest="check_mating_seams",
        action="store_false",
        help="skip pairwise mating-boundary comparison",
    )
    bx.cli(run, p)
