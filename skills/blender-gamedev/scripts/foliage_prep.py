"""Prepare game foliage leaf cards with outward canopy-dome custom normals and VC_Wind vertex colors (Blender 5.3+).

Operations:
  1. Smooths leaf-card faces and writes FACE_CORNER custom normals either from a `--canopy` guide mesh
     (via applied DATA_TRANSFER CUSTOM_NORMAL) or analytically from an auto-fitted canopy ellipsoid
     shifted downward by `dome_bias * height`, verifying `mesh.has_custom_normals == True`.
  2. Encodes `VC_Wind` (`BYTE_COLOR` on `CORNER` domain):
       R = normalized horizontal/radial distance from trunk pivot (0..1 primary canopy sway)
       G = deterministic per-connected-card-island phase offset (0..1 desynchronization)
       B = card-tip flutter (0..1 along active UV `V`, or normalized distance from island root vertex)

Usage:
  blender -b tree.blend -P foliage_prep.py -- --objects SM_Canopy --dome-bias 0.35 --save tree_prep.blend
  blender -b tree.blend -P foliage_prep.py -- --objects SM_Canopy --canopy Guide_Dome --blend 0.85 --save tree_prep.blend
  MCP: import foliage_prep; print(foliage_prep.run(objects=["SM_Canopy"], dome_bias=0.35))
"""
from __future__ import annotations

from collections import deque
import math
import os
import sys
from typing import Any

import bpy
import numpy as np
from mathutils import Vector

sys.dont_write_bytecode = True  # before the first local import on a raw Blender -P invocation
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bpyx as bx  # noqa: E402


def _prepare_smooth_faces(me: bpy.types.Mesh) -> None:
    """Ensure all polygons are smooth-shaded and sharp edge splits do not block custom normals."""
    sharp_face = me.attributes.get("sharp_face")
    if sharp_face is not None:
        me.attributes.remove(sharp_face)
    me.polygons.foreach_set("use_smooth", np.ones(len(me.polygons), dtype=np.bool_))
    sharp_edge = me.attributes.get("sharp_edge")
    if sharp_edge is not None:
        me.attributes.remove(sharp_edge)
    me.update()


def _connected_islands(me: bpy.types.Mesh, world_coords: list[Vector]) -> list[list[int]]:
    """Return deterministically ordered connected vertex islands on `me`."""
    n_verts = len(me.vertices)
    if n_verts == 0:
        return []
    adj: list[list[int]] = [[] for _ in range(n_verts)]
    endpoints = np.empty(len(me.edges) * 2, dtype=np.int32)
    me.edges.foreach_get("vertices", endpoints)
    it = iter(endpoints.tolist())
    for u, v in zip(it, it):
        adj[u].append(v)
        adj[v].append(u)

    visited = [False] * n_verts
    islands: list[tuple[tuple[float, float, float, int], list[int]]] = []
    for start in range(n_verts):
        if visited[start]:
            continue
        comp: list[int] = []
        q = deque([start])
        visited[start] = True
        while q:
            cur = q.popleft()
            comp.append(cur)
            for nb in adj[cur]:
                if not visited[nb]:
                    visited[nb] = True
                    q.append(nb)
        inv = 1.0 / len(comp)
        cx = sum(world_coords[i].x for i in comp) * inv
        cy = sum(world_coords[i].y for i in comp) * inv
        cz = sum(world_coords[i].z for i in comp) * inv
        key = (round(cz, 4), round(cx, 4), round(cy, 4), min(comp))
        islands.append((key, comp))

    islands.sort(key=lambda item: item[0])
    return [comp for _, comp in islands]


def _transfer_canopy_mesh_normals(
    ob: bpy.types.Object,
    canopy_ob: bpy.types.Object,
    blend: float,
) -> None:
    """Transfer FACE_CORNER CUSTOM_NORMAL from `canopy_ob` onto `ob` via DATA_TRANSFER."""
    me = ob.data
    _prepare_smooth_faces(me)

    # Create a temporary smooth-shaded copy if the guide canopy has any flat polygons.
    temp_guide_ob = None
    temp_guide_me = None
    src_ob = canopy_ob
    if any(not p.use_smooth for p in canopy_ob.data.polygons):
        temp_guide_me = canopy_ob.data.copy()
        _prepare_smooth_faces(temp_guide_me)
        temp_guide_ob = bpy.data.objects.new("_FP_CanopySmoothTmp", temp_guide_me)
        temp_guide_ob.matrix_world = canopy_ob.matrix_world.copy()
        bpy.context.scene.collection.objects.link(temp_guide_ob)
        bpy.context.view_layer.update()
        src_ob = temp_guide_ob

    try:
        dt = ob.modifiers.new("FP_CanopyNormals", "DATA_TRANSFER")
        dt.object = src_ob
        dt.use_loop_data = True
        dt.data_types_loops = {"CUSTOM_NORMAL"}
        dt.loop_mapping = "POLYINTERP_NEAREST"
        dt.mix_mode = "REPLACE"
        dt.mix_factor = max(0.0, min(1.0, float(blend)))
        bx.apply_modifiers(ob, names=[dt.name])
    finally:
        if temp_guide_ob is not None:
            bpy.data.objects.remove(temp_guide_ob, do_unlink=True)
        if temp_guide_me is not None and temp_guide_me.users == 0:
            bpy.data.meshes.remove(temp_guide_me)

    if not me.has_custom_normals and len(me.loops) > 0:
        loop_nors = [tuple(cn.vector) for cn in me.corner_normals]
        me.normals_split_custom_set(loop_nors)
    me.update()


def _apply_analytical_dome_normals(
    ob: bpy.types.Object,
    world_coords: list[Vector],
    dome_center: Vector,
    radii: tuple[float, float, float],
    blend: float,
) -> None:
    """Compute smooth outward ellipsoidal dome normals and write FACE_CORNER custom normals."""
    me = ob.data
    _prepare_smooth_faces(me)
    if len(me.loops) == 0:
        return

    rx, ry, rz = radii
    inv_rx2 = 1.0 / max(rx * rx, 1e-6)
    inv_ry2 = 1.0 / max(ry * ry, 1e-6)
    inv_rz2 = 1.0 / max(rz * rz, 1e-6)

    # Blender maps local normals by inverse transpose; pull a world normal back by M^T.
    world_to_local_n = ob.matrix_world.to_3x3().transposed()
    t_blend = max(0.0, min(1.0, float(blend)))

    vert_dome_local: list[Vector] = []
    for wco in world_coords:
        d = wco - dome_center
        grad = Vector((d.x * inv_rx2, d.y * inv_ry2, d.z * inv_rz2))
        if grad.length <= 1e-8:
            grad = Vector((0.0, 0.0, 1.0))
        else:
            grad.normalize()
        ln = world_to_local_n @ grad
        if ln.length <= 1e-8:
            ln = Vector((0.0, 0.0, 1.0))
        else:
            ln.normalize()
        vert_dome_local.append(ln)

    if t_blend >= 0.9999:
        me.normals_split_custom_set_from_vertices([tuple(v) for v in vert_dome_local])
    else:
        orig_corners = [Vector(cn.vector) for cn in me.corner_normals]
        blended_loops: list[tuple[float, float, float]] = []
        for loop_idx, loop in enumerate(me.loops):
            dn = vert_dome_local[loop.vertex_index]
            on = orig_corners[loop_idx]
            mixed = on.lerp(dn, t_blend)
            if mixed.length <= 1e-8:
                mixed = dn
            else:
                mixed.normalize()
            blended_loops.append((mixed.x, mixed.y, mixed.z))
        me.normals_split_custom_set(blended_loops)
    me.update()


def _encode_vc_wind(
    ob: bpy.types.Object,
    world_coords: list[Vector],
    pivot: Vector,
    max_radial: float,
    max_dist_3d: float,
    wind_attr: str,
) -> dict[str, Any]:
    """Populate `BYTE_COLOR` `CORNER` wind attribute (`R`=radial sway, `G`=island phase, `B`=flutter)."""
    me = ob.data
    n_loops = len(me.loops)
    if n_loops == 0:
        return {"attribute": wind_attr, "islands": 0, "flutter_source": "none"}

    existing = me.color_attributes.get(wind_attr)
    if existing is not None and (existing.domain != "CORNER" or existing.data_type != "BYTE_COLOR"):
        me.color_attributes.remove(existing)
        existing = None
    ca = existing or me.color_attributes.new(name=wind_attr, type="BYTE_COLOR", domain="CORNER")

    islands = _connected_islands(me, world_coords)
    n_verts = len(me.vertices)
    vert_phase = [0.0] * n_verts
    vert_root_dist = [0.0] * n_verts

    for idx, comp in enumerate(islands):
        phase = ((idx * 0.61803398875) + 0.137) % 1.0 if len(islands) > 1 else 0.37
        root_v = min(
            comp,
            key=lambda vi: (
                math.hypot(world_coords[vi].x - pivot.x, world_coords[vi].y - pivot.y),
                abs(world_coords[vi].z - pivot.z),
                vi,
            ),
        )
        root_co = world_coords[root_v]
        dists = [(world_coords[vi] - root_co).length for vi in comp]
        span = max(dists, default=0.0)
        inv_span = (1.0 / span) if span > 1e-6 else 0.0
        for vi, d_val in zip(comp, dists):
            vert_phase[vi] = phase
            vert_root_dist[vi] = min(1.0, d_val * inv_span) if inv_span > 0.0 else 0.0

    # R channel: horizontal radial distance from trunk pivot (fallback to 3D distance on vertical 1D strips).
    use_horiz = max_radial > 1e-5
    denom_r = max_radial if use_horiz else max(max_dist_3d, 1e-5)
    vert_r = []
    for wco in world_coords:
        if use_horiz:
            d_r = math.hypot(wco.x - pivot.x, wco.y - pivot.y)
        else:
            d_r = (wco - pivot).length
        vert_r.append(max(0.0, min(1.0, d_r / denom_r)))

    uv_layer = me.uv_layers.active
    use_uv_flutter = False
    uv_v_vals = None
    if uv_layer is not None and len(uv_layer.data) == n_loops:
        coords = np.empty((n_loops, 2), dtype=np.float32)
        uv_layer.data.foreach_get("uv", coords.ravel())
        raw_v = coords[:, 1].astype(np.float64)
        v_min, v_max = min(raw_v), max(raw_v)
        if (v_max - v_min) > 1e-5:
            use_uv_flutter = True
            if v_min >= -1e-4 and v_max <= 1.0001:
                uv_v_vals = np.fmax(0.0, np.fmin(1.0, raw_v))
            else:
                inv_v = 1.0 / (v_max - v_min)
                uv_v_vals = np.fmax(0.0, np.fmin(1.0, (raw_v - v_min) * inv_v))
    indices = np.empty(n_loops, dtype=np.int32)
    me.loops.foreach_get("vertex_index", indices)
    rgba = np.ones((n_loops, 4), dtype=np.float32)
    rgba[:, 0] = np.asarray(vert_r)[indices]
    rgba[:, 1] = np.asarray(vert_phase)[indices]
    rgba[:, 2] = uv_v_vals if use_uv_flutter else np.asarray(vert_root_dist)[indices]
    ca.data.foreach_set("color", rgba.ravel())
    me.update()
    return {
        "attribute": wind_attr,
        "domain": ca.domain,
        "data_type": ca.data_type,
        "islands": len(islands),
        "flutter_source": "uv_v" if use_uv_flutter else "root_distance",
    }


def run(
    objects: list[str] | None = None,
    canopy: str | None = None,
    dome_bias: float = 0.35,
    blend: float = 1.0,
    wind: bool = True,
    wind_attr: str = "VC_Wind",
    trunk_origin: list[float] | tuple[float, float, float] | None = None,
) -> dict[str, Any]:
    """Transfer outward canopy-dome custom normals and encode VC_Wind on target foliage meshes."""
    bx.object_mode()

    canopy_ob = None
    if canopy is not None:
        if canopy not in bpy.data.objects:
            raise KeyError(f"canopy guide object not found: {canopy!r}")
        canopy_ob = bpy.data.objects[canopy]
        if canopy_ob.type != "MESH":
            raise ValueError(f"canopy guide object {canopy!r} must be MESH, got {canopy_ob.type}")

    obs = [o for o in bx.objects(objects, types=("MESH",)) if o != canopy_ob]
    if not obs:
        raise ValueError("no target foliage mesh objects found")
    if not wind_attr or not str(wind_attr).strip():
        raise ValueError("wind_attr must be a non-empty attribute name")

    bpy.context.view_layer.update()

    # Make shared mesh datablocks single-user when multiple target instances sit at distinct transforms.
    seen_meshes: set[int] = set()
    for ob in obs:
        ptr = ob.data.as_pointer()
        if ob.data.users > 1 and (ptr in seen_meshes or ob.data.users > len([x for x in obs if x.data == ob.data])):
            ob.data = ob.data.copy()
        seen_meshes.add(ob.data.as_pointer())

    per_obj_world: dict[str, list[Vector]] = {}
    all_pts: list[Vector] = []
    for ob in obs:
        mw = ob.matrix_world
        wpts = [mw @ v.co for v in ob.data.vertices]
        per_obj_world[ob.name] = wpts
        all_pts.extend(wpts)

    if not all_pts:
        raise ValueError("target foliage mesh objects contain 0 vertices")

    xs = [p.x for p in all_pts]
    ys = [p.y for p in all_pts]
    zs = [p.z for p in all_pts]
    min_v = Vector((min(xs), min(ys), min(zs)))
    max_v = Vector((max(xs), max(ys), max(zs)))
    bbox_center = 0.5 * (min_v + max_v)
    span_x = max_v.x - min_v.x
    span_y = max_v.y - min_v.y
    span_z = max_v.z - min_v.z
    max_span = max(span_x, span_y, span_z, 0.1)

    dome_center = Vector((bbox_center.x, bbox_center.y, bbox_center.z - float(dome_bias) * max(span_z, max_span * 0.5)))
    radii = (
        max(span_x * 0.5, max_span * 0.25, 1e-3),
        max(span_y * 0.5, max_span * 0.25, 1e-3),
        max(span_z * 0.5, max_span * 0.25, 1e-3),
    )

    if trunk_origin is not None:
        if len(trunk_origin) != 3:
            raise ValueError(f"trunk_origin requires 3 coordinates [X, Y, Z], got {trunk_origin!r}")
        pivot = Vector((float(trunk_origin[0]), float(trunk_origin[1]), float(trunk_origin[2])))
    else:
        pivot = Vector((bbox_center.x, bbox_center.y, min_v.z))

    max_radial = max((math.hypot(p.x - pivot.x, p.y - pivot.y) for p in all_pts), default=0.0)
    max_dist_3d = max(((p - pivot).length for p in all_pts), default=0.0)

    report_objs: dict[str, Any] = {}
    for ob in obs:
        wpts = per_obj_world[ob.name]
        if canopy_ob is not None:
            _transfer_canopy_mesh_normals(ob, canopy_ob, blend=blend)
            normal_source = f"canopy:{canopy_ob.name}"
        else:
            _apply_analytical_dome_normals(ob, wpts, dome_center, radii, blend=blend)
            normal_source = "analytical_dome"

        has_cn = bool(ob.data.has_custom_normals)
        if not has_cn and len(ob.data.loops) > 0:
            raise RuntimeError(f"failed to establish FACE_CORNER custom normals on {ob.name!r}")

        wind_info = None
        if wind:
            wind_info = _encode_vc_wind(ob, wpts, pivot, max_radial, max_dist_3d, wind_attr)

        report_objs[ob.name] = {
            "verts": len(ob.data.vertices),
            "faces": len(ob.data.polygons),
            "normal_source": normal_source,
            "has_custom_normals": has_cn,
            "normals_domain": ob.data.normals_domain,
            "wind": wind_info,
        }

    return {
        "ok": True,
        "dome_center": bx.r(dome_center),
        "trunk_origin": bx.r(pivot),
        "blend": round(max(0.0, min(1.0, float(blend))), 4),
        "objects": report_objs,
    }


if __name__ == "__main__":
    p = bx.add_common(bx.parser(__doc__))
    p.add_argument("--canopy", default=None, help="optional guide canopy mesh object for DATA_TRANSFER normals")
    p.add_argument("--dome-bias", type=float, default=0.35, help="downward Z shift of analytical dome center (fraction of height)")
    p.add_argument("--blend", type=float, default=1.0, help="0..1 mix factor toward dome/canopy normals (default: 1.0)")
    p.add_argument("--wind", dest="wind", action="store_true", default=True, help="encode VC_Wind BYTE_COLOR corner attribute (default)")
    p.add_argument("--no-wind", dest="wind", action="store_false", help="skip VC_Wind encoding")
    p.add_argument("--wind-attr", default="VC_Wind", help="vertex color attribute name for wind weights (default: VC_Wind)")
    p.add_argument("--trunk-origin", nargs=3, type=float, default=None, metavar=("X", "Y", "Z"), help="world-space trunk base pivot [X Y Z]")
    bx.cli(run, p)
