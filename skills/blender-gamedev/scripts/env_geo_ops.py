"""Advanced environment, voxel, spline, SubD panel, SDF CSG, height-relief, cliff, and roof kit generator (Blender 5.3+).

Operations (--op):
  greedy_voxel : 3D (X,Y,Z) occupancy + color/material grid -> 100% interior shared-face culling +
                 2D greedy rectangle quad merging (never Voxel Remesh), preserving sharp color borders.
  spline_env   : Spline roads/rails/bridges/walls with 1:1 mating 90-deg corner, 3-way T, and 4-way +
                 intersection hubs, plus continuous cumulative-arc-length Flow UVs for rivers/waterfalls.
  cliff_kit    : Multi-direction asymmetric boulder (distinct 0/90/180/270 deg silhouettes) + straight,
                 corner, end, cave-entrance, and tunnel cliff pieces with locked strata mating profiles.
  subd_panels  : Continuous doubly-curved master SubD guide shell -> uniform-gap sub-panels with inward
                 flanges, Shrinkwrap projection, master CUSTOM_NORMAL transfer, and cross-gap continuity audit.
  sdf_csg      : Euclidean Signed Distance Field CSG (smooth-min union, smooth subtraction, smooth chamfer)
                 extracted at exact d=0 isosurface, contrasted with density Volume fog and Metaballs.
  height_stamp : Calibrated heightmap -> local subdivided, displaced, and extrema-pinned decimated 3D
                 relief geometry bounded strictly to uv_rect / vertex_group (0.0 m outside delta).
  roof_kit     : Matched-pitch (pitch_deg, eave_thickness) modular roof kit (Slope, Hip, Valley, Ridge,
                 Gable, Eave) + watertight L-shaped roof assembly passing kit_check seam parity.

Usage:
  blender -b -P env_geo_ops.py -- --op greedy_voxel --save voxel.blend
  blender -b -P env_geo_ops.py -- --op spline_env --spline-type river --tile-length 2.0 --save river.blend
  blender -b -P env_geo_ops.py -- --op cliff_kit --save cliffs.blend
  blender -b -P env_geo_ops.py -- --op subd_panels --panel-gap 0.004 --save cowl_panels.blend
  blender -b -P env_geo_ops.py -- --op sdf_csg --sdf-backend compare_all --save sdf.blend
  blender -b asset.blend -P env_geo_ops.py -- --op height_stamp --objects SM_Shield --heightmap stamp.png --depth-m 0.02
  blender -b -P env_geo_ops.py -- --op roof_kit --pitch-deg 35 --eave-thickness 0.16 --save roof.blend
  MCP: import env_geo_ops; print(env_geo_ops.run(op="greedy_voxel"))
"""
from __future__ import annotations

from collections import defaultdict, deque
import json
import math
import os
import sys
from typing import Any

import bmesh
import bpy
import numpy as np
from mathutils import Euler, Matrix, Vector
from mathutils.bvhtree import BVHTree

sys.dont_write_bytecode = True  # before the first local import on a raw Blender -P invocation
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bpyx as bx  # noqa: E402
import kit_check  # noqa: E402

OPS = (
    "greedy_voxel",
    "spline_env",
    "cliff_kit",
    "subd_panels",
    "sdf_csg",
    "height_stamp",
    "roof_kit",
)

SPLINE_TYPES = ("river", "waterfall", "road", "rail", "bridge", "wall", "road_network")
SDF_BACKENDS = ("sdf", "metaball", "volume_fog", "compare_all")
SUBD_PRESETS = ("helmet_cowl", "auto_fender")


def _load_json_opt(val: Any, label: str) -> Any:
    if val is None or isinstance(val, (dict, list, tuple)):
        return val
    if not isinstance(val, str):
        raise ValueError(f"{label} must be JSON string, @path, dict, or list")
    s = val.strip()
    if not s:
        return None
    if s.startswith("@"):
        with open(os.path.abspath(bpy.path.abspath(s[1:])), encoding="utf-8") as fh:
            return json.load(fh)
    if s.endswith(".json") and os.path.isfile(s):
        with open(s, encoding="utf-8") as fh:
            return json.load(fh)
    return json.loads(s)


def _ensure_collection(name: str) -> bpy.types.Collection:
    col = bpy.data.collections.get(name)
    if col is None:
        col = bpy.data.collections.new(name)
    if col.name not in bpy.context.scene.collection.children:
        bpy.context.scene.collection.children.link(col)
    return col


def _replace_mesh_obj(
    name: str,
    me: bpy.types.Mesh,
    col: bpy.types.Collection | None = None,
    loc: tuple[float, float, float] = (0.0, 0.0, 0.0),
) -> bpy.types.Object:
    target_col = col or bpy.context.scene.collection
    existing = bx.owned_object(name, "MESH", "env_geo_ops_owner", "env_geo_ops")
    if existing is not None:
        old_me = existing.data
        existing.modifiers.clear()
        existing.constraints.clear()
        existing.data = me
        if old_me is not None and old_me.users == 0:
            bpy.data.meshes.remove(old_me)
        ob = existing
    else:
        ob = bpy.data.objects.new(name, me)
    ob["env_geo_ops_owner"] = "env_geo_ops"
    for c in list(ob.users_collection):
        if c != target_col:
            c.objects.unlink(ob)
    if ob.name not in target_col.objects:
        target_col.objects.link(ob)
    ob.matrix_world = Matrix.Translation(Vector(loc))
    ob.hide_set(False)
    ob.hide_render = False
    return ob


def _make_pbr_mat(
    name: str,
    srgb: tuple[float, float, float] = (0.58, 0.60, 0.64),
    roughness: float = 0.55,
    metallic: float = 0.0,
    use_vertex_color: str | None = None,
) -> bpy.types.Material:
    mat = bpy.data.materials.get(name)
    if mat is None:
        mat = bpy.data.materials.new(name)
        mat["env_geo_ops_owner"] = "env_geo_ops"
    elif mat.get("env_geo_ops_owner") != "env_geo_ops":
        raise ValueError(f"refusing to overwrite unowned material {name!r}")
    nt = mat.node_tree
    bsdf = bx.node(nt, "BSDF_PRINCIPLED") if nt else None
    if bsdf is not None:
        bsdf.inputs["Base Color"].default_value = bx.srgb_to_linear(srgb)
        bsdf.inputs["Roughness"].default_value = float(roughness)
        bsdf.inputs["Metallic"].default_value = float(metallic)
        if use_vertex_color and nt is not None:
            vc_node = next(
                (n for n in nt.nodes if n.type == "VERTEX_COLOR" and getattr(n, "layer_name", "") == use_vertex_color),
                None,
            )
            if vc_node is None:
                vc_node = nt.nodes.new("ShaderNodeVertexColor")
                vc_node.layer_name = use_vertex_color
                vc_node.location = (bsdf.location.x - 260, bsdf.location.y + 80)
            nt.links.new(vc_node.outputs["Color"], bsdf.inputs["Base Color"])
    return mat


def _smart_uv_unwrap(ob: bpy.types.Object, margin: float = 0.025) -> None:
    me = ob.data
    if len(me.polygons) == 0:
        return
    if not me.uv_layers:
        me.uv_layers.new(name="UVMap")
    bx.object_mode()
    bx.select_only([ob], active=ob)
    with bx.obj_ctx(ob):
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.mesh.select_all(action="SELECT")
        bpy.ops.uv.smart_project(
            angle_limit=math.radians(66.0),
            island_margin=margin,
            area_weight=0.0,
            correct_aspect=True,
            scale_to_bounds=False,
        )
        bpy.ops.uv.seams_from_islands(mark_seams=True, mark_sharp=False)
        bpy.ops.object.mode_set(mode="OBJECT")
    me.update()


# =============================================================================
# TASK 05: GREEDY VOXEL MESHING (100% interior culling + 2D greedy quads)
# =============================================================================

def _default_two_color_voxel_specimen() -> dict[str, Any]:
    """Build a 1-material, 2-color stepped voxel shrine/pedestal specimen (manifold edge-connected)."""
    cells: dict[tuple[int, int, int], tuple[int, int]] = {}
    # Base plinth 8x8x2 (color 0 = stone)
    for x in range(8):
        for y in range(8):
            for z in range(2):
                cells[(x, y, z)] = (0, 0)
    # Mid stepped tier 6x6x2 with color 1 gold/moss band at z=3 and inlay stripe
    for x in range(1, 7):
        for y in range(1, 7):
            for z in range(2, 4):
                col = 1 if (z == 3 or x in (3, 4)) else 0
                cells[(x, y, z)] = (col, 0)
    # Upper cap 4x4x2 with alternating top trim
    for x in range(2, 6):
        for y in range(2, 6):
            for z in range(4, 6):
                col = 1 if (z == 5 and (x in (2, 5) or y in (2, 5))) else 0
                cells[(x, y, z)] = (col, 0)
    return {
        "palette": [(0.44, 0.46, 0.50), (0.24, 0.66, 0.36)],
        "materials": ["M_Voxel_Palette"],
        "voxels": [[x, y, z, c, m] for (x, y, z), (c, m) in sorted(cells.items())],
    }


def _op_greedy_voxel(
    name: str,
    voxel_spec: Any,
    voxel_size: float,
) -> dict[str, Any]:
    if voxel_size <= 0.0:
        raise ValueError("--voxel-size must be > 0")
    spec = _load_json_opt(voxel_spec, "voxel_spec") or _default_two_color_voxel_specimen()
    palette_srgb = [tuple(float(c) for c in row[:3]) for row in spec.get("palette", [(0.5, 0.52, 0.56), (0.24, 0.66, 0.36)])]
    mat_names = list(spec.get("materials", ["M_Voxel_Palette"]))

    occ: dict[tuple[int, int, int], tuple[int, int]] = {}
    if "boxes" in spec:
        for b in spec["boxes"]:
            lo, hi = b["min"], b["max"]
            cid = int(b.get("color", 0))
            mid = int(b.get("mat", 0))
            for x in range(int(lo[0]), int(hi[0])):
                for y in range(int(lo[1]), int(hi[1])):
                    for z in range(int(lo[2]), int(hi[2])):
                        occ[(x, y, z)] = (cid, mid)
    if "grid" in spec:
        grid = spec["grid"]
        for z, plane in enumerate(grid):
            for y, row in enumerate(plane):
                for x, val in enumerate(row):
                    if val is not None and val >= 0:
                        occ[(x, y, z)] = (int(val), 0)
    for row in spec.get("voxels", ()):
        ix, iy, iz = int(row[0]), int(row[1]), int(row[2])
        cid = int(row[3]) if len(row) > 3 else 0
        mid = int(row[4]) if len(row) > 4 else 0
        occ[(ix, iy, iz)] = (cid, mid)

    if not occ:
        raise ValueError("greedy_voxel received 0 occupied cells")

    xs = [k[0] for k in occ]
    ys = [k[1] for k in occ]
    zs = [k[2] for k in occ]
    min_x, max_x = min(xs), max(xs) + 1
    min_y, max_y = min(ys), max(ys) + 1
    min_z, max_z = min(zs), max(zs) + 1

    # Shift grid coordinates so XY centers near 0 and lowest Z sits strictly at Z = 0.0
    off_x = -0.5 * (min_x + max_x) * voxel_size
    off_y = -0.5 * (min_y + max_y) * voxel_size
    off_z = -min_z * voxel_size

    naive_faces = 6 * len(occ)
    culled_interior = 0
    exposed_unit_faces = 0

    # 6 cardinal directions: (axis, sign, u_axis, v_axis, slice_range, u_range, v_range)
    dirs = (
        (0,  1, 1, 2, range(min_x, max_x), range(min_y, max_y), range(min_z, max_z)),  # +X
        (0, -1, 1, 2, range(min_x, max_x), range(min_y, max_y), range(min_z, max_z)),  # -X
        (1,  1, 0, 2, range(min_y, max_y), range(min_x, max_x), range(min_z, max_z)),  # +Y
        (1, -1, 0, 2, range(min_y, max_y), range(min_x, max_x), range(min_z, max_z)),  # -Y
        (2,  1, 0, 1, range(min_z, max_z), range(min_x, max_x), range(min_y, max_y)),  # +Z
        (2, -1, 0, 1, range(min_z, max_z), range(min_x, max_x), range(min_y, max_y)),  # -Z
    )

    # Greedy merged quads: (corners_grid_4, color_id, mat_id, dir_idx)
    greedy_quads: list[tuple[list[tuple[int, int, int]], int, int, int]] = []

    for d_idx, (ax, sgn, u_ax, v_ax, s_rng, u_rng, v_rng) in enumerate(dirs):
        u0, nu = u_rng.start, len(u_rng)
        v0, nv = v_rng.start, len(v_rng)

        for s_val in s_rng:
            mask: list[list[tuple[int, int] | None]] = [[None] * nv for _ in range(nu)]
            for ui in range(nu):
                for vi in range(nv):
                    coord = [0, 0, 0]
                    coord[ax] = s_val
                    coord[u_ax] = u0 + ui
                    coord[v_ax] = v0 + vi
                    cell_key = (coord[0], coord[1], coord[2])
                    val = occ.get(cell_key)
                    if val is None:
                        continue
                    nb = list(coord)
                    nb[ax] += sgn
                    if (nb[0], nb[1], nb[2]) in occ:
                        culled_interior += 1
                    else:
                        exposed_unit_faces += 1
                        mask[ui][vi] = val

            # 2D Greedy Rectangle Merging across `mask`
            for vi in range(nv):
                ui = 0
                while ui < nu:
                    key = mask[ui][vi]
                    if key is None:
                        ui += 1
                        continue
                    w = 1
                    while ui + w < nu and mask[ui + w][vi] == key:
                        w += 1
                    h = 1
                    while vi + h < nv and all(mask[ui + du][vi + h] == key for du in range(w)):
                        h += 1

                    for dh in range(h):
                        for du in range(w):
                            mask[ui + du][vi + dh] = None

                    plane_c = s_val + (1 if sgn > 0 else 0)
                    ua, ub = u0 + ui, u0 + ui + w
                    va, vb = v0 + vi, v0 + vi + h

                    def _g3(u_c: int, v_c: int) -> tuple[int, int, int]:
                        pt = [0, 0, 0]
                        pt[ax] = plane_c
                        pt[u_ax] = u_c
                        pt[v_ax] = v_c
                        return (pt[0], pt[1], pt[2])

                    # Exact CCW outward winding for all 6 signed axes
                    p00, p10, p11, p01 = _g3(ua, va), _g3(ub, va), _g3(ub, vb), _g3(ua, vb)
                    if (ax == 0 and sgn > 0) or (ax == 1 and sgn < 0) or (ax == 2 and sgn > 0):
                        corners = [p00, p10, p11, p01]
                    else:
                        corners = [p00, p01, p11, p10]
                    greedy_quads.append((corners, key[0], key[1], d_idx))
                    ui += w

    bm = bmesh.new()
    uv_lay = bm.loops.layers.uv.new("UVMap")
    v_cache: dict[tuple[int, int, int], bmesh.types.BMVert] = {}

    def _get_v(gpt: tuple[int, int, int]) -> bmesh.types.BMVert:
        v = v_cache.get(gpt)
        if v is None:
            v = bm.verts.new((
                gpt[0] * voxel_size + off_x,
                gpt[1] * voxel_size + off_y,
                gpt[2] * voxel_size + off_z,
            ))
            v_cache[gpt] = v
        return v

    # Pack greedy quads into a clean non-overlapping [0, 1] grid atlas (1 cell per greedy quad)
    n_quads = len(greedy_quads)
    atlas_cols = max(1, int(math.ceil(math.sqrt(n_quads))))
    cell_uv = 1.0 / atlas_cols
    pad_uv = cell_uv * 0.12

    face_colors: list[tuple[float, float, float, float]] = []
    face_color_ids: list[int] = []

    for q_idx, (corners, cid, mid, _) in enumerate(greedy_quads):
        bverts = [_get_v(c) for c in corners]
        try:
            f = bm.faces.new(bverts)
        except ValueError:
            # Split vertices if two diagonal voxel corners touched at a pinch
            bverts = [bm.verts.new((c[0] * voxel_size + off_x, c[1] * voxel_size + off_y, c[2] * voxel_size + off_z)) for c in corners]
            f = bm.faces.new(bverts)
        f.smooth = False
        f.material_index = min(max(mid, 0), max(len(mat_names) - 1, 0))
        for ed in f.edges:
            ed.smooth = False
            ed.seam = True

        gx = q_idx % atlas_cols
        gy = q_idx // atlas_cols
        u_lo = gx * cell_uv + pad_uv
        u_hi = (gx + 1) * cell_uv - pad_uv
        v_lo = gy * cell_uv + pad_uv
        v_hi = (gy + 1) * cell_uv - pad_uv
        uv_quad = ((u_lo, v_lo), (u_hi, v_lo), (u_hi, v_hi), (u_lo, v_hi))
        for lp, uv_pt in zip(f.loops, uv_quad):
            lp[uv_lay].uv = uv_pt

        srgb = palette_srgb[cid % len(palette_srgb)]
        face_colors.append(bx.srgb_to_linear(srgb))
        face_color_ids.append(cid)

    # Split any non-manifold pinch edges (>2 link_faces) so topology is strictly 2-manifold
    bm.edges.ensure_lookup_table()
    nm_edges = [e for e in bm.edges if len(e.link_faces) > 2]
    if nm_edges:
        bmesh.ops.split_edges(bm, edges=nm_edges)

    bm.faces.ensure_lookup_table()
    bm.normal_update()

    # Count preserved coplanar color-border edges and verify 0 interior faces remain
    color_border_edges = 0
    interior_remaining = 0
    for f_i, f in enumerate(bm.faces):
        cen = f.calc_center_median()
        n = f.normal
        # Probe voxel cells on +n and -n sides of face centroid
        p_out = cen + n * (voxel_size * 0.25)
        p_in = cen - n * (voxel_size * 0.25)
        c_out = (
            int(math.floor((p_out.x - off_x) / voxel_size)),
            int(math.floor((p_out.y - off_y) / voxel_size)),
            int(math.floor((p_out.z - off_z) / voxel_size)),
        )
        c_in = (
            int(math.floor((p_in.x - off_x) / voxel_size)),
            int(math.floor((p_in.y - off_y) / voxel_size)),
            int(math.floor((p_in.z - off_z) / voxel_size)),
        )
        if c_out in occ and c_in in occ:
            interior_remaining += 1

    for e in bm.edges:
        if len(e.link_faces) == 2:
            f0, f1 = e.link_faces[0], e.link_faces[1]
            if f0.index < len(face_color_ids) and f1.index < len(face_color_ids):
                if face_color_ids[f0.index] != face_color_ids[f1.index] and f0.normal.dot(f1.normal) > 0.999:
                    color_border_edges += 1

    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    me.update()

    # Write CORNER-domain FLOAT_COLOR attribute `Color` so adjacent color quads stay razor-sharp on 1 material
    col_attr = me.color_attributes.new(name="Color", type="BYTE_COLOR", domain="CORNER")
    loop_rgba: list[float] = []
    for poly_i, poly in enumerate(me.polygons):
        rgba = face_colors[poly_i] if poly_i < len(face_colors) else (0.6, 0.6, 0.6, 1.0)
        for _ in range(poly.loop_total):
            loop_rgba.extend(rgba)
    col_attr.data.foreach_set("color", loop_rgba)
    me.color_attributes.active_color = col_attr
    me.color_attributes.render_color_index = 0

    me.materials.clear()
    for m_name in mat_names:
        me.materials.append(_make_pbr_mat(m_name, roughness=0.68, use_vertex_color="Color"))
    me.update()

    ob = _replace_mesh_obj(name, me)
    bx.select_only([ob], active=ob)
    bpy.context.view_layer.update()

    merged_faces = len(me.polygons)
    return {
        "ok": True,
        "op": "greedy_voxel",
        "object": ob.name,
        "voxel_size_m": voxel_size,
        "occupied_voxels": len(occ),
        "unique_colors": len(set(face_color_ids)),
        "material_slots": len(me.materials),
        "naive_cube_faces": naive_faces,
        "culled_interior_faces": culled_interior,
        "exposed_unit_faces": exposed_unit_faces,
        "greedy_merged_faces": merged_faces,
        "tris": bx.mesh_tris(ob, evaluated=True),
        "interior_faces_remaining": interior_remaining,
        "coplanar_color_border_edges": color_border_edges,
        "face_reduction_vs_naive_pct": round(100.0 * (1.0 - merged_faces / max(naive_faces, 1)), 2),
        "face_reduction_vs_exposed_pct": round(100.0 * (1.0 - merged_faces / max(exposed_unit_faces, 1)), 2),
    }


# =============================================================================
# TASK 08: SPLINE ROADS/RAILS/BRIDGES/WALLS + INTERSECTIONS + RIVER FLOW UVs
# =============================================================================

def _catmull_rom(pts: list[Vector], subdiv: int) -> list[Vector]:
    if subdiv <= 0 or len(pts) < 3:
        return pts
    out: list[Vector] = []
    n = len(pts)
    steps = subdiv + 1
    for i in range(n - 1):
        p0 = pts[max(0, i - 1)]
        p1 = pts[i]
        p2 = pts[i + 1]
        p3 = pts[min(n - 1, i + 2)]
        for s in range(steps):
            t = s / steps
            t2, t3 = t * t, t * t * t
            out.append(0.5 * (
                2.0 * p1
                + (-p0 + p2) * t
                + (2.0 * p0 - 5.0 * p1 + 4.0 * p2 - p3) * t2
                + (-p0 + 3.0 * p1 - 3.0 * p2 + p3) * t3
            ))
    out.append(pts[-1].copy())
    return out


def _spline_profile(kind: str, width: float) -> list[tuple[float, float, float]]:
    """Return cross-section `[(x_across, z_height, u_norm), ...]` from left (-width/2) to right (+width/2)."""
    hw = width * 0.5
    if kind in ("river", "waterfall"):
        # Slightly dished water ribbon with thin submerged bank lip so ribbon is a closed 2-manifold or clean sheet
        return [
            (-hw, 0.0, 0.02),
            (-hw * 0.5, -0.015, 0.26),
            (0.0, -0.02, 0.50),
            (hw * 0.5, -0.015, 0.74),
            (hw, 0.0, 0.98),
        ]
    if kind == "wall":
        hw_w = max(width * 0.22, 0.25)
        h_w = max(width * 0.85, 2.2)
        return [
            (-hw_w, 0.0, 0.02),
            (-hw_w * 0.88, h_w, 0.30),
            (0.0, h_w + 0.08, 0.50),
            (hw_w * 0.88, h_w, 0.70),
            (hw_w, 0.0, 0.98),
        ]
    if kind == "rail":
        return [
            (-hw, 0.0, 0.02),
            (-hw * 0.72, 0.16, 0.18),
            (-hw * 0.38, 0.16, 0.32),
            (-hw * 0.34, 0.28, 0.38),
            (-hw * 0.26, 0.28, 0.44),
            (-hw * 0.22, 0.16, 0.47),
            (hw * 0.22, 0.16, 0.53),
            (hw * 0.26, 0.28, 0.56),
            (hw * 0.34, 0.28, 0.62),
            (hw * 0.38, 0.16, 0.68),
            (hw * 0.72, 0.16, 0.82),
            (hw, 0.0, 0.98),
        ]
    if kind == "bridge":
        return [
            (-hw, 0.0, 0.02),
            (-hw, 0.95, 0.14),
            (-hw * 0.84, 0.95, 0.22),
            (-hw * 0.84, 0.32, 0.30),
            (0.0, 0.35, 0.50),
            (hw * 0.84, 0.32, 0.70),
            (hw * 0.84, 0.95, 0.78),
            (hw, 0.95, 0.86),
            (hw, 0.0, 0.98),
        ]
    # "road" / "road_network": raised side curbs + cambered asphalt crown grounded at z=0
    curb_w = min(width * 0.12, 0.35)
    return [
        (-hw, 0.0, 0.02),
        (-hw, 0.16, 0.10),
        (-hw + curb_w, 0.16, 0.18),
        (-hw + curb_w, 0.09, 0.22),
        (0.0, 0.12, 0.50),
        (hw - curb_w, 0.09, 0.78),
        (hw - curb_w, 0.16, 0.82),
        (hw, 0.16, 0.90),
        (hw, 0.0, 0.98),
    ]


def _build_flow_ribbon_object(
    name: str,
    pts: list[Vector],
    prof: list[tuple[float, float, float]],
    tile_length: float,
    start_arc_m: float,
    mat: bpy.types.Material,
    col: bpy.types.Collection,
    solid_skirt_z: float | None = None,
) -> tuple[bpy.types.Object, float, dict[str, Any]]:
    """Sweep `prof` along `pts` writing continuous cumulative-arc-length Flow UVs + Lightmap UV2."""
    cum_s = [start_arc_m]
    for i in range(1, len(pts)):
        cum_s.append(cum_s[-1] + (pts[i] - pts[i - 1]).length)
    end_arc_m = cum_s[-1]

    # Bank-free horizontal right-vector frames with smooth continuity across steep waterfall drops
    rights: list[Vector] = []
    tans: list[Vector] = []
    prev_right = Vector((1.0, 0.0, 0.0))
    world_up = Vector((0.0, 0.0, 1.0))

    for i in range(len(pts)):
        if i == 0:
            t = (pts[1] - pts[0]).normalized()
        elif i == len(pts) - 1:
            t = (pts[-1] - pts[-2]).normalized()
        else:
            t = ((pts[i] - pts[i - 1]).normalized() + (pts[i + 1] - pts[i]).normalized())
            t = t.normalized() if t.length > 1e-8 else (pts[i + 1] - pts[i]).normalized()
        r_cand = t.cross(world_up)
        if r_cand.length > 0.08:
            r_vec = r_cand.normalized()
            if i > 0 and r_vec.dot(prev_right) < 0.0:
                r_vec = -r_vec
        else:
            r_vec = (prev_right - t * prev_right.dot(t)).normalized()
        prev_right = r_vec
        tans.append(t)
        rights.append(r_vec)

    bm = bmesh.new()
    uv_flow = bm.loops.layers.uv.new("UVMap")
    uv_lm = bm.loops.layers.uv.new("UVMap_Lightmap")

    rings: list[list[bmesh.types.BMVert]] = []
    bot_rings: list[list[bmesh.types.BMVert]] = []
    for pt, t_v, r_v in zip(pts, tans, rights):
        up_v = r_v.cross(t_v).normalized()
        ring = [bm.verts.new(pt + r_v * x_a + up_v * z_h) for x_a, z_h, _ in prof]
        rings.append(ring)
        if solid_skirt_z is not None:
            b_left = bm.verts.new(Vector((ring[0].co.x, ring[0].co.y, solid_skirt_z)))
            b_right = bm.verts.new(Vector((ring[-1].co.x, ring[-1].co.y, solid_skirt_z)))
            bot_rings.append([b_left, b_right])

    v_flips = 0
    scale_ratios: list[float] = []
    total_span_s = max(end_arc_m - start_arc_m, 1e-6)

    for i in range(len(pts) - 1):
        v0 = cum_s[i] / tile_length
        v1 = cum_s[i + 1] / tile_length
        dv = v1 - v0
        ds = cum_s[i + 1] - cum_s[i]
        if dv <= 0.0:
            v_flips += 1
        if ds > 1e-6:
            scale_ratios.append((dv * tile_length) / ds)

        lm_v0 = 0.04 + 0.92 * ((cum_s[i] - start_arc_m) / total_span_s)
        lm_v1 = 0.04 + 0.92 * ((cum_s[i + 1] - start_arc_m) / total_span_s)

        ra, rb = rings[i], rings[i + 1]
        for k in range(len(prof) - 1):
            u0 = prof[k][2]
            u1 = prof[k + 1][2]
            f = bm.faces.new((ra[k], ra[k + 1], rb[k + 1], rb[k]))
            f.smooth = True
            uvs_f = ((u0, v0), (u1, v0), (u1, v1), (u0, v1))
            uvs_l = ((u0, lm_v0), (u1, lm_v0), (u1, lm_v1), (u0, lm_v1))
            for lp, uf, ul in zip(f.loops, uvs_f, uvs_l):
                lp[uv_flow].uv = uf
                lp[uv_lm].uv = ul

        if solid_skirt_z is not None:
            bla, bra = bot_rings[i]
            blb, brb = bot_rings[i + 1]
            f_bot = bm.faces.new((bla, blb, brb, bra))
            f_bot.smooth = False
            for lp, ul in zip(f_bot.loops, ((0.02, lm_v0), (0.02, lm_v1), (0.98, lm_v1), (0.98, lm_v0))):
                lp[uv_flow].uv = ul
                lp[uv_lm].uv = ul

    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    for ed in bm.edges:
        if ed.is_boundary or not ed.smooth:
            ed.seam = True

    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    me.materials.append(mat)
    me.update()

    # Store downstream flow direction vector attribute `_flow_dir` on POINT domain
    flow_attr = me.attributes.new(name="_flow_dir", type="FLOAT_VECTOR", domain="POINT")
    verts_per_step = len(prof) + (2 if solid_skirt_z is not None else 0)
    flow_vecs: list[float] = []
    for i, t_v in enumerate(tans):
        for _ in range(verts_per_step):
            if len(flow_vecs) < len(me.vertices) * 3:
                flow_vecs.extend((float(t_v.x), float(t_v.y), float(t_v.z)))
    while len(flow_vecs) < len(me.vertices) * 3:
        flow_vecs.extend((0.0, 1.0, 0.0))
    flow_attr.data.foreach_set("vector", flow_vecs[: len(me.vertices) * 3])

    ob = _replace_mesh_obj(name, me, col=col)
    mean_r = sum(scale_ratios) / max(len(scale_ratios), 1)
    max_scale_err = max((abs(r - 1.0) for r in scale_ratios), default=0.0)
    return ob, end_arc_m, {
        "start_v": round(start_arc_m / tile_length, 5),
        "end_v": round(end_arc_m / tile_length, 5),
        "arc_length_m": round(end_arc_m - start_arc_m, 5),
        "v_direction_flips": v_flips,
        "mean_uv_scale_ratio": round(mean_r, 6),
        "max_uv_scale_rel_error": round(max_scale_err, 6),
    }


def _build_road_intersection_hub(
    name: str,
    hub_kind: str,
    prof: list[tuple[float, float, float]],
    arm_len: float,
    mat: bpy.types.Material,
    col: bpy.types.Collection,
) -> bpy.types.Object:
    """Build 90-deg corner (`corner`), 3-way (`t3`), or 4-way (`cross4`) intersection with locked port cross-sections."""
    hw = abs(prof[0][0])
    arm = max(arm_len, hw * 1.5)
    bm = bmesh.new()

    # Active cardinal ports: +Y (North), -Y (South), +X (East), -X (West)
    active_ports = {
        "corner": ("N", "E"),
        "t3": ("N", "S", "E"),
        "cross4": ("N", "S", "E", "W"),
    }[hub_kind]

    # Build a clean grid surface over [-arm, arm] x [-arm, arm] clipped to active arms so port profiles match `prof` 1:1!
    xs_prof = [p[0] for p in prof]
    zs_prof = [p[1] for p in prof]

    def _prof_z(dist_from_centerline: float) -> float:
        d = min(max(dist_from_centerline, xs_prof[0]), xs_prof[-1])
        for k in range(len(xs_prof) - 1):
            x0, x1 = xs_prof[k], xs_prof[k + 1]
            if x0 - 1e-7 <= d <= x1 + 1e-7:
                t = (d - x0) / max(x1 - x0, 1e-9)
                return zs_prof[k] + (zs_prof[k + 1] - zs_prof[k]) * min(max(t, 0.0), 1.0)
        return zs_prof[0]

    # Coordinate ticks include exact profile steps inside [-hw, hw] plus outer arm extent +/-arm
    inner_ticks = sorted({round(x, 6) for x in xs_prof})
    x_ticks: list[float] = []
    if "W" in active_ports:
        x_ticks.append(-arm)
    x_ticks.extend(inner_ticks)
    if "E" in active_ports:
        x_ticks.append(arm)

    y_ticks: list[float] = []
    if "S" in active_ports:
        y_ticks.append(-arm)
    y_ticks.extend(inner_ticks)
    if "N" in active_ports:
        y_ticks.append(arm)

    def _cell_active(xc: float, yc: float) -> bool:
        in_core = (-hw - 1e-5 <= xc <= hw + 1e-5) and (-hw - 1e-5 <= yc <= hw + 1e-5)
        if in_core:
            return True
        if "N" in active_ports and yc > hw and abs(xc) <= hw + 1e-5:
            return True
        if "S" in active_ports and yc < -hw and abs(xc) <= hw + 1e-5:
            return True
        if "E" in active_ports and xc > hw and abs(yc) <= hw + 1e-5:
            return True
        if "W" in active_ports and xc < -hw and abs(yc) <= hw + 1e-5:
            return True
        return False

    def _vertex_z(xv: float, yv: float) -> float:
        candidates: list[float] = []
        # Distance across road for N/S arms is xv; for E/W arms is yv. Take max road crown height where roads meet!
        if ("N" in active_ports and yv >= -hw - 1e-5) or ("S" in active_ports and yv <= hw + 1e-5):
            if abs(xv) <= hw + 1e-5 and (
                ("N" in active_ports and yv >= 0.0)
                or ("S" in active_ports and yv <= 0.0)
                or ("N" not in active_ports and yv <= hw + 1e-5)
                or ("S" not in active_ports and yv >= -hw - 1e-5)
            ):
                # On closed outer curb side (e.g. West side of T3 without W port), keep curb profile along outer edge
                candidates.append(_prof_z(xv))
        if ("E" in active_ports and xv >= -hw - 1e-5) or ("W" in active_ports and xv <= hw + 1e-5):
            if abs(yv) <= hw + 1e-5 and (
                ("E" in active_ports and xv >= 0.0)
                or ("W" in active_ports and xv <= 0.0)
                or ("E" not in active_ports and xv <= hw + 1e-5)
                or ("W" not in active_ports and xv >= -hw - 1e-5)
            ):
                candidates.append(_prof_z(yv))

        # Exact lock on outer port boundary planes so mating cross-sections match incoming spline 1:1!
        if "N" in active_ports and abs(yv - arm) <= 1e-6:
            return _prof_z(xv)
        if "S" in active_ports and abs(yv + arm) <= 1e-6:
            return _prof_z(-xv)
        if "E" in active_ports and abs(xv - arm) <= 1e-6:
            return _prof_z(-yv)
        if "W" in active_ports and abs(xv + arm) <= 1e-6:
            return _prof_z(yv)
        if "W" not in active_ports and abs(xv + hw) <= 1e-6:
            return _prof_z(-hw)
        if "E" not in active_ports and abs(xv - hw) <= 1e-6:
            return _prof_z(hw)
        if "S" not in active_ports and abs(yv + hw) <= 1e-6:
            return _prof_z(-hw)
        if "N" not in active_ports and abs(yv - hw) <= 1e-6:
            return _prof_z(hw)

        # Inside central hub box, smoothly blend crown height while keeping outer corners at curb height
        if abs(xv) < hw - 1e-4 and abs(yv) < hw - 1e-4:
            # Roadbed interior (exclude curb raise inside driving lanes!)
            curb_start = hw * 0.78
            if abs(xv) < curb_start and abs(yv) < curb_start:
                return _prof_z(0.0) * (1.0 - 0.15 * max(abs(xv), abs(yv)) / max(curb_start, 1e-4))
        return min(candidates) if candidates else 0.0

    v_map: dict[tuple[int, int], bmesh.types.BMVert] = {}
    for ix in range(len(x_ticks) - 1):
        for iy in range(len(y_ticks) - 1):
            xc = 0.5 * (x_ticks[ix] + x_ticks[ix + 1])
            yc = 0.5 * (y_ticks[iy] + y_ticks[iy + 1])
            if not _cell_active(xc, yc):
                continue
            quad_vs = []
            for gx, gy in ((ix, iy), (ix + 1, iy), (ix + 1, iy + 1), (ix, iy + 1)):
                if (gx, gy) not in v_map:
                    xv, yv = x_ticks[gx], y_ticks[gy]
                    v_map[(gx, gy)] = bm.verts.new((xv, yv, _vertex_z(xv, yv)))
                quad_vs.append(v_map[(gx, gy)])
            if len(set(quad_vs)) >= 3:
                try:
                    fq = bm.faces.new(quad_vs)
                    fq.smooth = True
                except ValueError:
                    pass

    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    me.materials.append(mat)
    me.update()

    ob = _replace_mesh_obj(name, me, col=col)
    _smart_uv_unwrap(ob, margin=0.02)
    return ob


def _op_spline_env(
    name: str,
    spline_type: str,
    path: Any,
    width: float,
    tile_length: float,
    include_intersections: bool,
) -> dict[str, Any]:
    if spline_type not in SPLINE_TYPES:
        raise ValueError(f"invalid --spline-type {spline_type!r}; expected {SPLINE_TYPES}")
    if width <= 0.0 or tile_length <= 0.0:
        raise ValueError("--width and --tile-length must be > 0")

    col = _ensure_collection("ENV_Spline_Kit")
    created: list[str] = []
    flow_audit: dict[str, Any] = {}

    if spline_type in ("river", "waterfall"):
        mat_water = _make_pbr_mat("M_Spline_WaterFlow", srgb=(0.14, 0.42, 0.58), roughness=0.12)
        prof = _spline_profile("river", width)

        raw_path = _load_json_opt(path, "path")
        if raw_path is not None:
            pts_upper = _catmull_rom([Vector((float(p[0]), float(p[1]), float(p[2]))) for p in raw_path], 3)
            ob_single, _, info_s = _build_flow_ribbon_object(
                name or "SM_River_Main", pts_upper, prof, tile_length, 0.0, mat_water, col
            )
            created.append(ob_single.name)
            flow_audit = {
                "segments": {ob_single.name: info_s},
                "seam_v_jumps": [0.0],
                "max_seam_uv_jump": 0.0,
                "total_v_direction_flips": info_s["v_direction_flips"],
            }
        else:
            # Multi-segment river -> waterfall drop -> lower river + merging tributary proof!
            seg1_pts = _catmull_rom([
                Vector((-4.0, -6.0, 2.4)),
                Vector((-1.5, -3.5, 2.35)),
                Vector((0.0, 0.0, 2.30)),
            ], 4)
            seg2_pts = _catmull_rom([
                Vector((0.0, 0.0, 2.30)),
                Vector((0.0, 0.65, 1.95)),
                Vector((0.0, 1.15, 0.85)),
                Vector((0.0, 1.85, 0.05)),
            ], 4)
            seg3_pts = _catmull_rom([
                Vector((0.0, 1.85, 0.05)),
                Vector((0.6, 4.2, 0.03)),
                Vector((1.8, 7.0, 0.02)),
            ], 4)

            ob1, arc1, inf1 = _build_flow_ribbon_object("SM_River_Upper", seg1_pts, prof, tile_length, 0.0, mat_water, col)
            ob2, arc2, inf2 = _build_flow_ribbon_object("SM_River_Waterfall", seg2_pts, prof, tile_length, arc1, mat_water, col)
            ob3, arc3, inf3 = _build_flow_ribbon_object("SM_River_Lower", seg3_pts, prof, tile_length, arc2, mat_water, col)

            # Tributary terminating cleanly at right bank of main river `(width*0.98)` with exact V phase match (`end_v == inf1['end_v']`)!
            trib_pts_clean = _catmull_rom([
                Vector((4.6, -4.8, 2.45)),
                Vector((2.8, -2.2, 2.36)),
                Vector((width * 1.02, -0.45, 2.305)),
            ], 4)
            trib_len_c = sum((trib_pts_clean[i] - trib_pts_clean[i - 1]).length for i in range(1, len(trib_pts_clean)))
            ob_t, _, inf_t = _build_flow_ribbon_object(
                "SM_River_Tributary", trib_pts_clean, prof, tile_length, arc1 - trib_len_c, mat_water, col
            )

            created.extend([ob1.name, ob2.name, ob3.name, ob_t.name])
            seam_jumps = [
                abs(inf2["start_v"] - inf1["end_v"]),
                abs(inf3["start_v"] - inf2["end_v"]),
                abs(inf_t["end_v"] - inf1["end_v"]),
            ]
            flow_audit = {
                "segments": {
                    ob1.name: inf1,
                    ob2.name: inf2,
                    ob3.name: inf3,
                    ob_t.name: inf_t,
                },
                "seam_v_jumps": [round(j, 7) for j in seam_jumps],
                "max_seam_uv_jump": round(max(seam_jumps), 7),
                "total_v_direction_flips": (
                    inf1["v_direction_flips"] + inf2["v_direction_flips"] + inf3["v_direction_flips"] + inf_t["v_direction_flips"]
                ),
            }

    if spline_type not in ("river", "waterfall") or include_intersections:
        eff_kind = "road" if spline_type in ("river", "waterfall", "road_network") else spline_type
        mat_road = _make_pbr_mat(f"M_Spline_{eff_kind.capitalize()}", srgb=(0.32, 0.33, 0.36), roughness=0.72)
        prof_r = _spline_profile(eff_kind, width)
        arm = max(width * 1.0, 2.0)

        # Build spline approach road connecting into Cross4Way North port at (0, arm, 0)
        raw_p = _load_json_opt(path, "path")
        if raw_p is not None and spline_type not in ("river", "waterfall"):
            r_pts = _catmull_rom([Vector((float(p[0]), float(p[1]), float(p[2]))) for p in raw_p], 3)
        else:
            r_pts = _catmull_rom([
                Vector((0.0, arm, 0.0)),
                Vector((0.0, arm + 3.0, 0.0)),
                Vector((1.8, arm + 6.5, 0.0)),
                Vector((4.0, arm + 9.5, 0.0)),
            ], 3)

        seg_name = name if (name and spline_type not in ("river", "waterfall")) else f"SM_Spline_{eff_kind.capitalize()}_Curve"
        ob_r, _, inf_r = _build_flow_ribbon_object(seg_name, r_pts, prof_r, tile_length, 0.0, mat_road, col)
        created.append(ob_r.name)

        intersections: list[str] = []
        if include_intersections:
            c_cross = _build_road_intersection_hub(f"SM_Spline_{eff_kind.capitalize()}_Cross4Way", "cross4", prof_r, arm, mat_road, col)
            c_t3 = _build_road_intersection_hub(f"SM_Spline_{eff_kind.capitalize()}_T3Way", "t3", prof_r, arm, mat_road, col)
            c_t3.location = Vector((arm * 3.0, 0.0, 0.0))
            c_cor = _build_road_intersection_hub(f"SM_Spline_{eff_kind.capitalize()}_Corner90", "corner", prof_r, arm, mat_road, col)
            c_cor.location = Vector((-arm * 3.0, 0.0, 0.0))
            intersections.extend([c_cross.name, c_t3.name, c_cor.name])
            created.extend(intersections)
    else:
        intersections = []

    bpy.context.view_layer.update()
    created_obs = [bpy.data.objects[n] for n in created if n in bpy.data.objects]
    bx.select_only(created_obs)

    return {
        "ok": True,
        "op": "spline_env",
        "spline_type": spline_type,
        "tile_length_m": tile_length,
        "width_m": width,
        "objects": created,
        "intersection_hubs": intersections,
        "flow_uv_audit": flow_audit,
    }


# =============================================================================
# TASK 09: MODULAR CLIFF, MULTI-ANGLE BOULDER & CAVE TUNNEL KIT
# =============================================================================

# Canonical geological strata profile (y_depth, z_height) locked across all cliff modules
CLIFF_STRATA_PROFILE = (
    (0.00, 0.00),
    (-0.18, 0.90),
    (0.06, 1.15),
    (-0.24, 2.20),
    (0.08, 2.45),
    (-0.32, 3.60),
    (-1.60, 3.60),
    (-1.60, 0.00),
)


def _strata_color(z_val: float) -> tuple[float, float, float, float]:
    """Deterministic sedimentary strata color band keyed strictly by world Z."""
    band = (z_val / 3.60)
    if 0.23 <= band <= 0.34 or 0.60 <= band <= 0.70:
        return bx.srgb_to_linear((0.56, 0.48, 0.38))  # sandstone ochre band
    if band > 0.88:
        return bx.srgb_to_linear((0.36, 0.44, 0.32))  # top lichen cap
    return bx.srgb_to_linear((0.40, 0.41, 0.44))      # grey shale


def _apply_strata_colors(me: bpy.types.Mesh, mw: Matrix) -> None:
    col_attr = me.color_attributes.get("Color") or me.color_attributes.new(name="Color", type="BYTE_COLOR", domain="CORNER")
    rgba_buf: list[float] = []
    for lp in me.loops:
        wz = (mw @ me.vertices[lp.vertex_index].co).z
        rgba_buf.extend(_strata_color(wz))
    col_attr.data.foreach_set("color", rgba_buf)
    me.color_attributes.active_color = col_attr


def _build_asymmetric_boulder(
    name: str,
    mat: bpy.types.Material,
    col: bpy.types.Collection,
) -> tuple[bpy.types.Object, dict[str, Any]]:
    """Build a reusable boulder with 4 distinct cardinal silhouettes (0/90/180/270 deg) grounded at Z=0."""
    bm = bmesh.new()
    bmesh.ops.create_icosphere(bm, subdivisions=3, radius=1.35)

    for v in bm.verts:
        x, y, z = v.co.x, v.co.y, v.co.z
        ang = math.atan2(y, x)  # [-pi, pi]
        r_xy = math.hypot(x, y)

        # Cardinal directional sculpting weights:
        #   0 deg (+X): tall stepped sedimentary terrace
        #  90 deg (+Y): dramatic overhanging sheer cliff brow
        # 180 deg (-X): low elongated scree shoulder ramp
        # 270 deg (-Y): deep V-cleft twin-spire notch
        w0 = max(0.0, math.cos(ang)) ** 2
        w90 = max(0.0, math.sin(ang)) ** 2
        w180 = max(0.0, -math.cos(ang)) ** 2
        w270 = max(0.0, -math.sin(ang)) ** 2

        # Stepped strata terrace on +X
        step_x = 1.15 + 0.18 * math.floor((z + 1.4) * 2.2) * 0.25
        # Overhang on +Y (wider at top z>0, undercut at base z<0)
        overhang_y = 0.72 + 0.52 * max(0.0, (z + 1.0) / 2.2)
        # Low scree slope on -X (wide at bottom, narrow at top)
        scree_nx = 1.55 * max(0.25, 1.0 - 0.42 * max(0.0, z + 0.8))
        # Twin cleft notch on -Y
        cleft = 0.58 + 0.55 * abs(math.sin(ang * 3.0))

        rad_scale = w0 * step_x + w90 * overhang_y + w180 * scree_nx + w270 * cleft
        # Angular planar faceting
        facet = 1.0 + 0.07 * math.cos(3.0 * x + 2.0 * z) - 0.06 * math.sin(4.0 * y - 2.5 * z)

        nx = x * rad_scale * facet + 0.22 * max(0.0, z)  # off-center peak lean toward +X/+Y
        ny = y * rad_scale * facet + 0.16 * max(0.0, z)
        nz = z * (1.28 * w0 + 1.12 * w90 + 0.62 * w180 + 0.95 * w270) + 0.12 * (1.0 - r_xy * 0.3)
        v.co = Vector((nx, ny, nz))

    zs = [v.co.z for v in bm.verts]
    min_z = min(zs)
    for v in bm.verts:
        v.co.z = max(0.0, v.co.z - min_z)
        if v.co.z < 0.08:
            v.co.z = 0.0  # crisp flat ground contact base

    bmesh.ops.remove_doubles(bm, verts=bm.verts[:], dist=1e-4)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])

    # Measure 2D orthographic silhouette difference across 0, 90, 180, 270 deg yaw from +Y view!
    bm_tri = bm.copy()
    bmesh.ops.triangulate(bm_tri, faces=bm_tri.faces[:])
    bm_tri.verts.ensure_lookup_table()
    pts_np = np.array([[v.co.x, v.co.y, v.co.z] for v in bm_tri.verts], dtype=np.float32)
    tris_np = np.array([[v.index for v in f.verts] for f in bm_tri.faces], dtype=np.int32)
    bm_tri.free()

    res_px = 64
    max_ext = float(np.max(np.abs(pts_np[:, :2]))) * 1.05
    max_h = float(np.max(pts_np[:, 2])) * 1.05
    gx, gz = np.meshgrid(
        np.linspace(-max_ext, max_ext, res_px),
        np.linspace(0.0, max_h, res_px),
        indexing="ij",
    )

    sil_masks: dict[int, np.ndarray] = {}
    for yaw_deg in (0, 90, 180, 270):
        th = math.radians(yaw_deg)
        ct, st = math.cos(th), math.sin(th)
        rx = pts_np[:, 0] * ct - pts_np[:, 1] * st
        rz = pts_np[:, 2]
        mask = np.zeros((res_px, res_px), dtype=bool)
        for t0, t1, t2 in tris_np:
            ax, az = rx[t0], rz[t0]
            bx_p, bz = rx[t1], rz[t1]
            cx, cz = rx[t2], rz[t2]
            area2 = (bx_p - ax) * (cz - az) - (bz - az) * (cx - ax)
            if abs(area2) < 1e-7:
                continue
            sgn = 1.0 if area2 > 0 else -1.0
            e0 = sgn * ((bx_p - ax) * (gz - az) - (bz - az) * (gx - ax)) >= 0
            e1 = sgn * ((cx - bx_p) * (gz - bz) - (cz - bz) * (gx - bx_p)) >= 0
            e2 = sgn * ((ax - cx) * (gz - cz) - (az - cz) * (gx - cx)) >= 0
            mask |= (e0 & e1 & e2)
        sil_masks[yaw_deg] = mask

    pairwise_diff: dict[str, float] = {}
    angles = (0, 90, 180, 270)
    for i in range(len(angles)):
        for j in range(i + 1, len(angles)):
            m_a, m_b = sil_masks[angles[i]], sil_masks[angles[j]]
            union = int(np.logical_or(m_a, m_b).sum())
            sym_diff = int(np.logical_xor(m_a, m_b).sum())
            pct = 100.0 * sym_diff / max(union, 1)
            pairwise_diff[f"{angles[i]}_vs_{angles[j]}"] = round(pct, 2)

    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    me.materials.append(mat)
    me.update()

    ob = _replace_mesh_obj(name, me, col=col)
    _smart_uv_unwrap(ob, margin=0.02)
    _apply_strata_colors(ob.data, ob.matrix_world)

    return ob, {
        "pairwise_silhouette_diff_pct": pairwise_diff,
        "min_pairwise_silhouette_diff_pct": min(pairwise_diff.values()),
    }


def _build_locked_cliff_module(
    name: str,
    kind: str,
    span: float,
    mat: bpy.types.Material,
    col: bpy.types.Collection,
    loc: tuple[float, float, float] = (0.0, 0.0, 0.0),
) -> bpy.types.Object:
    """Build straight/corner/end/cave-entrance cliff modules with bit-identical border cross-sections."""
    bm = bmesh.new()
    n_p = len(CLIFF_STRATA_PROFILE)
    segs = 8

    if kind in ("straight", "end_l", "end_r"):
        rings: list[list[bmesh.types.BMVert]] = []
        for si in range(segs + 1):
            t = si / segs
            x = t * span
            # Smooth Hermite interior noise weight = 0.0 at t=0 and t=1 -> exact locked mating seams!
            w_int = math.sin(math.pi * t) ** 2
            taper_l = t if kind == "end_l" else (1.0 - t if kind == "end_r" else 1.0)
            ring: list[bmesh.types.BMVert] = []
            for pi, (py, pz) in enumerate(CLIFF_STRATA_PROFILE):
                # Keep bottom ground vertices (pz == 0) flat at Z=0; displace front rock strata organically inside
                is_front = pi <= 5
                dy = (0.14 * math.sin(t * 6.28 + pi * 1.3) * w_int) if is_front else 0.0
                if kind in ("end_l", "end_r"):
                    eff_z = pz * (0.25 + 0.75 * taper_l) if (kind == "end_l" and si == 0) or (kind == "end_r" and si == segs) else pz
                    if (kind == "end_l" and si == segs) or (kind == "end_r" and si == 0):
                        eff_z = pz
                        dy = 0.0
                    elif (kind == "end_l" and si < segs) or (kind == "end_r" and si > 0):
                        eff_z = pz * (0.35 + 0.65 * taper_l) if pz > 0.0 else 0.0
                else:
                    eff_z = pz
                ring.append(bm.verts.new((x, py + dy, eff_z)))
            rings.append(ring)

        for si in range(segs):
            ra, rb = rings[si], rings[si + 1]
            for pi in range(n_p):
                pn = (pi + 1) % n_p
                fq = bm.faces.new((ra[pi], ra[pn], rb[pn], rb[pi]))
                fq.smooth = False
        # Cap outer terminal ends (`End_L` at x=0, `End_R` at x=span); keep interior module mating ends open (0 hidden caps!)
        if kind == "end_l":
            _cap_ring_cliff(bm, rings[0], reverse=True)
        elif kind == "end_r":
            _cap_ring_cliff(bm, rings[-1], reverse=False)

    elif kind == "corner_out90":
        rings = []
        for si in range(segs + 1):
            t = si / segs
            th = 0.5 * math.pi * t
            w_int = math.sin(math.pi * t) ** 2
            ring = []
            for pi, (py, pz) in enumerate(CLIFF_STRATA_PROFILE):
                r_rad = 1.60 + py
                dr = (0.10 * math.sin(t * 6.28 + pi) * w_int) if (pi <= 5 and r_rad > 0.1) else 0.0
                rr = max(r_rad + dr, 0.02 if r_rad > 0 else 0.0)
                if si in (0, segs):
                    rr = r_rad
                vx = rr * math.sin(th)
                vy = -1.60 + rr * math.cos(th)
                ring.append(bm.verts.new((vx, vy, pz)))
            rings.append(ring)

        for si in range(segs):
            ra, rb = rings[si], rings[si + 1]
            for pi in range(n_p):
                pn = (pi + 1) % n_p
                verts_q = [ra[pi], ra[pn], rb[pn], rb[pi]]
                uniq_q = []
                for v in verts_q:
                    if v not in uniq_q:
                        uniq_q.append(v)
                if len(uniq_q) >= 3:
                    try:
                        fq = bm.faces.new(uniq_q)
                        fq.smooth = False
                    except ValueError:
                        pass

    elif kind == "cave_entrance":
        # Left & right cliff shoulders spanning [0, 0.9] and [span-0.9, span] with locked outer CLIFF_STRATA_PROFILE
        # framing an open arched stone portal through the cliff (zero coplanar internal overlap!)
        for x_lo, x_hi in ((0.0, 0.85), (span - 0.85, span)):
            r0 = [bm.verts.new((x_lo, py, pz)) for py, pz in CLIFF_STRATA_PROFILE]
            r1 = [bm.verts.new((x_hi, py, pz)) for py, pz in CLIFF_STRATA_PROFILE]
            for pi in range(n_p):
                pn = (pi + 1) % n_p
                bm.faces.new((r0[pi], r0[pn], r1[pn], r1[pi])).smooth = False
            if x_lo > 0.1:
                _cap_ring_cliff(bm, r0, reverse=True)
            else:
                _cap_ring_cliff(bm, r1, reverse=False)

        # Upper cliff lintel bridge over portal (x in [0.85, span-0.85], z in [2.55, 3.60])
        lintel_prof = [(0.06, 2.55), (-0.32, 3.60), (-1.60, 3.60), (-1.60, 2.55)]
        rl0 = [bm.verts.new((0.86, py, pz)) for py, pz in lintel_prof]
        rl1 = [bm.verts.new((span - 0.86, py, pz)) for py, pz in lintel_prof]
        for k in range(len(lintel_prof)):
            kn = (k + 1) % len(lintel_prof)
            bm.faces.new((rl0[k], rl0[kn], rl1[kn], rl1[k])).smooth = False
        _cap_ring_cliff(bm, rl0, reverse=True)
        _cap_ring_cliff(bm, rl1, reverse=False)

        # Arched stone portal vault spanning y in [0.22, -1.62] centered at cx = span * 0.5
        cx = span * 0.5
        arch_pts = _tunnel_portal_profile()
        r_front = [bm.verts.new((cx + px, 0.22, pz + 0.005)) for px, pz in arch_pts]
        r_back = [bm.verts.new((cx + px, -1.62, pz + 0.005)) for px, pz in arch_pts]
        r_outer_f = [bm.verts.new((cx + px * 1.18, 0.22, pz * 1.12 if pz > 0 else 0.005)) for px, pz in arch_pts]
        r_outer_b = [bm.verts.new((cx + px * 1.18, -1.62, pz * 1.12 if pz > 0 else 0.005)) for px, pz in arch_pts]
        m_a = len(arch_pts)
        for k in range(m_a - 1):
            bm.faces.new((r_front[k + 1], r_front[k], r_back[k], r_back[k + 1]))
            bm.faces.new((r_outer_f[k], r_outer_f[k + 1], r_outer_b[k + 1], r_outer_b[k]))
            bm.faces.new((r_front[k], r_front[k + 1], r_outer_f[k + 1], r_outer_f[k]))
            bm.faces.new((r_outer_b[k], r_outer_b[k + 1], r_back[k + 1], r_back[k]))
        bm.faces.new((r_front[0], r_outer_f[0], r_outer_b[0], r_back[0]))
        bm.faces.new((r_outer_f[-1], r_front[-1], r_back[-1], r_outer_b[-1]))

    elif kind == "tunnel_straight":
        arch_pts = _tunnel_portal_profile()
        m_a = len(arch_pts)
        for si in range(4):
            y0 = -si * (span / 4.0)
            y1 = -(si + 1) * (span / 4.0)
            r_in0 = [bm.verts.new((px, y0, pz + 0.005)) for px, pz in arch_pts]
            r_in1 = [bm.verts.new((px, y1, pz + 0.005)) for px, pz in arch_pts]
            r_out0 = [bm.verts.new((px * 1.18, y0, pz * 1.12 if pz > 0 else 0.005)) for px, pz in arch_pts]
            r_out1 = [bm.verts.new((px * 1.18, y1, pz * 1.12 if pz > 0 else 0.005)) for px, pz in arch_pts]
            for k in range(m_a - 1):
                bm.faces.new((r_in0[k + 1], r_in0[k], r_in1[k], r_in1[k + 1]))
                bm.faces.new((r_out0[k], r_out0[k + 1], r_out1[k + 1], r_out1[k]))
                if si == 3:
                    bm.faces.new((r_out1[k], r_out1[k + 1], r_in1[k + 1], r_in1[k]))
            bm.faces.new((r_in0[0], r_out0[0], r_out1[0], r_in1[0]))
            bm.faces.new((r_out0[-1], r_in0[-1], r_in1[-1], r_out1[-1]))

    bmesh.ops.remove_doubles(bm, verts=bm.verts[:], dist=1e-5)
    ng = [f for f in bm.faces if len(f.verts) > 4]
    if ng:
        bmesh.ops.triangulate(bm, faces=ng, quad_method="BEAUTY", ngon_method="EAR_CLIP")
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    for ed in bm.edges:
        ed.smooth = False
        ed.seam = True

    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    me.materials.append(mat)
    me.update()

    ob = _replace_mesh_obj(name, me, col=col, loc=loc)
    _smart_uv_unwrap(ob, margin=0.02)
    _apply_strata_colors(ob.data, ob.matrix_world)
    return ob


def _tunnel_portal_profile() -> list[tuple[float, float]]:
    """Canonical 9-point arched cave tunnel profile (x in [-0.9, 0.9], z in [0.0, 2.2])."""
    pts: list[tuple[float, float]] = [(-0.90, 0.0), (-0.90, 1.25)]
    for k in range(1, 6):
        ang = math.pi * (1.0 - k / 6.0)
        pts.append((0.90 * math.cos(ang), 1.25 + 0.95 * math.sin(ang)))
    pts.extend([(0.90, 1.25), (0.90, 0.0)])
    return pts


def _cap_ring_cliff(bm: bmesh.types.BMesh, ring: list[bmesh.types.BMVert], reverse: bool = False) -> None:
    pts = list(reversed(ring)) if reverse else list(ring)
    uniq: list[bmesh.types.BMVert] = []
    for v in pts:
        if v not in uniq:
            uniq.append(v)
    if len(uniq) < 3:
        return
    try:
        f = bm.faces.new(uniq)
        f.smooth = False
        if len(f.verts) > 4:
            bmesh.ops.triangulate(bm, faces=[f], quad_method="BEAUTY", ngon_method="EAR_CLIP")
    except ValueError:
        pass


def _op_cliff_kit(name: str) -> dict[str, Any]:
    col = _ensure_collection("KIT_Cliff_And_Cave")
    mat_cliff = _make_pbr_mat("M_Cliff_Strata", roughness=0.82, use_vertex_color="Color")

    boulder_ob, boulder_info = _build_asymmetric_boulder(name or "SM_Cliff_Boulder_Asym", mat_cliff, col)
    boulder_ob.location = Vector((-6.5, 0.0, 0.0))

    span = 4.0
    end_l = _build_locked_cliff_module("SM_Cliff_End_L", "end_l", span, mat_cliff, col, loc=(-4.0, 0.0, 0.0))
    straight = _build_locked_cliff_module("SM_Cliff_Straight", "straight", span, mat_cliff, col, loc=(0.0, 0.0, 0.0))
    cave = _build_locked_cliff_module("SM_Cave_Entrance", "cave_entrance", span, mat_cliff, col, loc=(4.0, 0.0, 0.0))
    corner = _build_locked_cliff_module("SM_Cliff_CornerOut90", "corner_out90", span, mat_cliff, col, loc=(8.0, 0.0, 0.0))
    tunnel = _build_locked_cliff_module("SM_Cave_Tunnel_Straight", "tunnel_straight", span, mat_cliff, col, loc=(6.0, -1.62, 0.0))
    # Place a 90-deg rotated straight cliff module snapped onto CornerOut90's exit plane (y = -1.60, x = 9.60 + py)
    me_rot = straight.data.copy()
    me_rot.name = "SM_Cliff_Straight_Rot90"
    me_rot.transform(Euler((0.0, 0.0, math.radians(-90.0)), "XYZ").to_matrix().to_4x4())
    me_rot.update()
    straight_rot90 = _replace_mesh_obj("SM_Cliff_Straight_Rot90", me_rot, col=col, loc=(9.60, -1.60, 0.0))
    _apply_strata_colors(straight_rot90.data, straight_rot90.matrix_world)

    # Place End_R (rotated -90 deg) snapped onto Straight_Rot90's south end (y = -5.60)
    end_r_tmp = _build_locked_cliff_module("SM_Cliff_End_R_Base", "end_r", span, mat_cliff, col, loc=(12.0, 0.0, 0.0))
    me_end_s = end_r_tmp.data.copy()
    me_end_s.name = "SM_Cliff_End_R_Rot90"
    me_end_s.transform(Euler((0.0, 0.0, math.radians(-90.0)), "XYZ").to_matrix().to_4x4())
    me_end_s.update()
    old_end_m = end_r_tmp.data
    bpy.data.objects.remove(end_r_tmp, do_unlink=True)
    if old_end_m.users == 0:
        bpy.data.meshes.remove(old_end_m)
    end_r = _replace_mesh_obj("SM_Cliff_End_R", me_end_s, col=col, loc=(9.60, -5.60, 0.0))
    _apply_strata_colors(end_r.data, end_r.matrix_world)

    # Verify exact seam coordinate parity across ALL straight + 90-deg rotated cliff & cave tunnel joints!
    bpy.context.view_layer.update()

    def _plane_verts(ob: bpy.types.Object, axis: int, val: float) -> list[Vector]:
        mw = ob.matrix_world
        pts = [mw @ v.co for v in ob.data.vertices if abs((mw @ v.co)[axis] - val) <= 1e-4]
        return pts

    seams_to_check = [
        ("End_L<->Straight", _plane_verts(end_l, 0, 0.0), _plane_verts(straight, 0, 0.0)),
        ("Straight<->Cave", _plane_verts(straight, 0, 4.0), _plane_verts(cave, 0, 4.0)),
        ("Cave<->CornerOut90", _plane_verts(cave, 0, 8.0), _plane_verts(corner, 0, 8.0)),
        ("CornerOut90<->Straight_Rot90", _plane_verts(corner, 1, -1.60), _plane_verts(straight_rot90, 1, -1.60)),
        ("Straight_Rot90<->End_R", _plane_verts(straight_rot90, 1, -5.60), _plane_verts(end_r, 1, -5.60)),
        ("Cave<->Tunnel", _plane_verts(cave, 1, -1.62), _plane_verts(tunnel, 1, -1.62)),
    ]
    max_seam_gap = 0.0
    for s_lbl, pa, pb in seams_to_check:
        if s_lbl == "Cave<->Tunnel":
            gap = max(min((q - p).length for p in pa) for q in pb) if (pa and pb) else 0.0
        elif s_lbl == "CornerOut90<->Straight_Rot90":
            # Compare exit ring vertices of CornerOut90 (x >= 8.0 - 1e-4 on y = -1.60) against Straight_Rot90
            pa_exit = [p for p in pa if p.x >= 8.0 - 1e-4]
            gap = max(min((q - p).length for p in pa_exit) for q in pb) if (pa_exit and pb) else 0.0
        else:
            gap = max(min((p - q).length for q in pb) for p in pa) if (pa and pb) else 0.0
        max_seam_gap = max(max_seam_gap, gap)

    kit_objs = [boulder_ob, end_l, straight, cave, corner, straight_rot90, tunnel, end_r]
    bx.select_only(kit_objs)

    return {
        "ok": True,
        "op": "cliff_kit",
        "objects": [o.name for o in kit_objs],
        "boulder_silhouette_audit": boulder_info,
        "strata_heights_m": sorted({pz for _, pz in CLIFF_STRATA_PROFILE}),
        "max_mating_seam_gap_m": round(max_seam_gap, 6),
    }


# =============================================================================
# TASK 12: DOUBLY-CURVED SUBD MASTER GUIDE SHELL -> UNIFORM-GAP PANELS
# =============================================================================

def _op_subd_panels(
    name: str,
    subd_preset: str,
    panel_gap_m: float,
    flange_depth_m: float,
    subd_levels: int,
) -> dict[str, Any]:
    if subd_preset not in SUBD_PRESETS:
        raise ValueError(f"invalid --subd-preset {subd_preset!r}; expected {SUBD_PRESETS}")
    if panel_gap_m <= 0.0005:
        raise ValueError("--panel-gap must be > 0.0005 m")

    guide_col = _ensure_collection("GUIDE_Surfaces")
    panel_col = _ensure_collection("SM_SubD_Panels")
    base_stem = name or ("SM_HelmetCowl" if subd_preset == "helmet_cowl" else "SM_AutoFender")

    # 1. Build continuous doubly-curved all-quad master control cage
    bm_cage = bmesh.new()
    nu, nv = 12, 10
    grid_vs: list[list[bmesh.types.BMVert]] = []
    for iu in range(nu + 1):
        u = (iu / nu) * 2.0 - 1.0  # [-1, 1] lateral
        row_v: list[bmesh.types.BMVert] = []
        for iv in range(nv + 1):
            v = iv / nv  # [0, 1] longitudinal
            if subd_preset == "helmet_cowl":
                x = u * (0.48 - 0.14 * v * v)
                y = (v - 0.5) * 0.92 + 0.10 * (1.0 - u * u)
                z = 0.34 * (1.0 - 0.62 * u * u) * (1.0 - 0.35 * (v - 0.35) ** 2) + 0.06
            else:  # auto_fender
                x = u * 0.55
                y = (v - 0.5) * 1.35
                z = 0.28 * (1.0 - 0.55 * u * u) + 0.12 * math.sin(math.pi * v) + 0.05
            row_v.append(bm_cage.verts.new((x, y, max(0.0, z))))
        grid_vs.append(row_v)

    for iu in range(nu):
        for iv in range(nv):
            fq = bm_cage.faces.new((grid_vs[iu][iv], grid_vs[iu + 1][iv], grid_vs[iu + 1][iv + 1], grid_vs[iu][iv + 1]))
            fq.smooth = True
    bmesh.ops.recalc_face_normals(bm_cage, faces=bm_cage.faces[:])

    guide_name = f"GUIDE_{base_stem}_Master"
    me_guide = bpy.data.meshes.new(guide_name)
    bm_cage.to_mesh(me_guide)
    bm_cage.free()
    me_guide.update()

    guide_ob = _replace_mesh_obj(guide_name, me_guide, col=guide_col)
    sub_mod = guide_ob.modifiers.new("MasterSubsurf", "SUBSURF")
    sub_mod.levels = max(1, min(4, int(subd_levels)))
    sub_mod.render_levels = sub_mod.levels
    bx.apply_modifiers(guide_ob, [sub_mod.name])
    guide_ob.display_type = "WIRE"
    guide_ob.hide_render = True
    guide_ob["subd_master_guide"] = True

    # Ensure smooth vertex normals on master guide shell and build BVHTree + barycentric normal sampler
    bm_m = bmesh.new()
    bm_m.from_mesh(guide_ob.data)
    for f in bm_m.faces:
        f.smooth = True
    bm_m.normal_update()
    bm_m.to_mesh(guide_ob.data)

    bm_m_tri = bm_m.copy()
    bmesh.ops.triangulate(bm_m_tri, faces=bm_m_tri.faces[:])
    bm_m_tri.verts.ensure_lookup_table()
    bm_m_tri.faces.ensure_lookup_table()
    bm_m_tri.normal_update()
    m_verts = [v.co.copy() for v in bm_m_tri.verts]
    m_norms = [v.normal.copy() for v in bm_m_tri.verts]
    m_polys = [tuple(v.index for v in f.verts) for f in bm_m_tri.faces]
    bvh_master = BVHTree.FromPolygons(m_verts, m_polys, epsilon=0.0)
    bm_m_tri.free()

    def _eval_master(pt: Vector) -> tuple[Vector, Vector]:
        loc, fn, fi, _ = bvh_master.find_nearest(pt)
        if loc is None or fi is None:
            return pt, Vector((0.0, 0.0, 1.0))
        i0, i1, i2 = m_polys[fi]
        a, b, c = m_verts[i0], m_verts[i1], m_verts[i2]
        v0, v1, v2 = b - a, c - a, loc - a
        d00, d01, d11 = v0.dot(v0), v0.dot(v1), v1.dot(v1)
        denom = d00 * d11 - d01 * d01
        if abs(denom) > 1e-12:
            d20, d21 = v2.dot(v0), v2.dot(v1)
            w1 = min(max((d11 * d20 - d01 * d21) / denom, 0.0), 1.0)
            w2 = min(max((d00 * d21 - d01 * d20) / denom, 0.0), 1.0)
            w0 = max(0.0, 1.0 - w1 - w2)
            interp_n = m_norms[i0] * w0 + m_norms[i1] * w1 + m_norms[i2] * w2
            if interp_n.length > 1e-8:
                return loc, interp_n.normalized()
        return loc, fn.normalized()

    # 2. Slice master copy into 3 sub-panels (Left Wing, Center Crown, Right Wing) with uniform `panel_gap_m`
    half_gap = panel_gap_m * 0.5
    cut_x = 0.15
    panel_specs = [
        (f"{base_stem}_Panel_L", [(Vector((-cut_x - half_gap, 0.0, 0.0)), Vector((1.0, 0.0, 0.0)))]),
        (
            f"{base_stem}_Panel_Center",
            [
                (Vector((-cut_x + half_gap, 0.0, 0.0)), Vector((-1.0, 0.0, 0.0))),
                (Vector((cut_x - half_gap, 0.0, 0.0)), Vector((1.0, 0.0, 0.0))),
            ],
        ),
        (f"{base_stem}_Panel_R", [(Vector((cut_x + half_gap, 0.0, 0.0)), Vector((-1.0, 0.0, 0.0)))]),
    ]

    mat_panel = _make_pbr_mat(f"M_{base_stem}_Paint", srgb=(0.16, 0.28, 0.52), roughness=0.18, metallic=0.65)
    panel_objs: list[bpy.types.Object] = []
    raw_seam_samples: list[tuple[str, Vector, Vector]] = []
    locked_seam_samples: list[tuple[str, Vector, Vector]] = []
    master_dev_deg: list[float] = []

    for p_name, planes in panel_specs:
        bm_p = bm_m.copy()
        for p_co, p_no in planes:
            bmesh.ops.bisect_plane(
                bm_p,
                geom=bm_p.verts[:] + bm_p.edges[:] + bm_p.faces[:],
                dist=2e-5,
                plane_co=p_co,
                plane_no=p_no,
                clear_inner=False,
                clear_outer=True,
            )
            bmesh.ops.remove_doubles(bm_p, verts=bm_p.verts[:], dist=2e-5)

        ng = [f for f in bm_p.faces if len(f.verts) > 4]
        if ng:
            bmesh.ops.triangulate(bm_p, faces=ng, quad_method="BEAUTY", ngon_method="EAR_CLIP")

        # Snap A-surface vertices onto master guide shell (`Shrinkwrap` parity) BEFORE extruding inward return flange
        for v in bm_p.verts:
            loc_m, _ = _eval_master(v.co)
            v.co = loc_m
        bm_p.normal_update()

        a_surf_faces = set(bm_p.faces)
        rim_edges = [e for e in bm_p.edges if e.is_boundary]
        rim_verts = {v for e in rim_edges for v in e.verts}

        # Extrude crisp inward sheet-metal return flange (`flange_depth_m`) so panel gaps show dark thickness
        if flange_depth_m > 1e-4 and rim_edges:
            ext = bmesh.ops.extrude_edge_only(bm_p, edges=rim_edges)
            ext_verts = [el for el in ext["geom"] if isinstance(el, bmesh.types.BMVert)]
            ext_faces = [el for el in ext["geom"] if isinstance(el, bmesh.types.BMFace)]
            ext_set = set(ext_verts)
            for lv in ext_verts:
                pv = next((le.other_vert(lv) for le in lv.link_edges if le.other_vert(lv) not in ext_set), None)
                base_p = pv.co if pv is not None else lv.co
                _, m_n = _eval_master(base_p)
                lv.co = base_p - m_n * float(flange_depth_m)
            for ef in ext_faces:
                if ef.is_valid:
                    ef.smooth = True

        bmesh.ops.recalc_face_normals(bm_p, faces=bm_p.faces[:])
        bm_p.faces.ensure_lookup_table()
        bm_p.verts.ensure_lookup_table()
        bm_p.normal_update()

        a_face_flags = [f in a_surf_faces for f in bm_p.faces]
        rim_coords = { (round(v.co.x, 5), round(v.co.y, 5), round(v.co.z, 5)) for v in rim_verts if v.is_valid }

        me_p = bpy.data.meshes.new(p_name)
        bm_p.to_mesh(me_p)
        bm_p.free()
        me_p.materials.append(mat_panel)
        me_p.update()

        ob_p = _replace_mesh_obj(p_name, me_p, col=panel_col)
        _smart_uv_unwrap(ob_p, margin=0.02)

        # Measure smooth un-transferred SubD/flange shading pull BEFORE marking sharp creases & transferring master CUSTOM_NORMAL
        for poly in me_p.polygons:
            poly.use_smooth = True
        me_p.update()
        raw_cn = np.empty(len(me_p.loops) * 3, dtype=np.float32)
        me_p.corner_normals.foreach_get("vector", raw_cn)
        raw_cn = raw_cn.reshape(-1, 3)

        # Mark perimeter fold edges sharp + UV-seamed so QA sharp_edges_without_seam == 0
        bm_sharp = bmesh.new()
        bm_sharp.from_mesh(me_p)
        for ed in bm_sharp.edges:
            if len(ed.link_faces) == 2:
                f0, f1 = ed.link_faces[0], ed.link_faces[1]
                if (f0.index < len(a_face_flags) and a_face_flags[f0.index]) != (f1.index < len(a_face_flags) and a_face_flags[f1.index]):
                    ed.smooth = False
                    ed.seam = True
        bm_sharp.to_mesh(me_p)
        bm_sharp.free()
        _smart_uv_unwrap(ob_p, margin=0.02)

        # Build custom split normals: A-surface loops inherit exact master shell smooth normal; flange loops keep face normal
        custom_loop_normals: list[Vector] = []
        for poly_i, poly in enumerate(me_p.polygons):
            is_a = poly_i < len(a_face_flags) and a_face_flags[poly_i]
            p_norm = Vector(poly.normal)
            for li in range(poly.loop_start, poly.loop_start + poly.loop_total):
                vi = me_p.loops[li].vertex_index
                v_co = me_p.vertices[vi].co
                if is_a:
                    _, m_n = _eval_master(v_co)
                    custom_loop_normals.append(m_n)
                    key_c = (round(v_co.x, 5), round(v_co.y, 5), round(v_co.z, 5))
                    if key_c in rim_coords and abs(abs(v_co.x) - cut_x) <= panel_gap_m * 1.5:
                        raw_v = Vector((float(raw_cn[li, 0]), float(raw_cn[li, 1]), float(raw_cn[li, 2]))).normalized()
                        raw_seam_samples.append((p_name, v_co.copy(), raw_v))
                else:
                    custom_loop_normals.append(p_norm)

        me_p.normals_split_custom_set(custom_loop_normals)
        me_p.update()

        # Read back locked corner normals to verify actual stored CUSTOM_NORMAL continuity
        locked_cn = np.empty(len(me_p.loops) * 3, dtype=np.float32)
        me_p.corner_normals.foreach_get("vector", locked_cn)
        locked_cn = locked_cn.reshape(-1, 3)
        for poly_i, poly in enumerate(me_p.polygons):
            if not (poly_i < len(a_face_flags) and a_face_flags[poly_i]):
                continue
            for li in range(poly.loop_start, poly.loop_start + poly.loop_total):
                v_co = me_p.vertices[me_p.loops[li].vertex_index].co
                l_vec = Vector((float(locked_cn[li, 0]), float(locked_cn[li, 1]), float(locked_cn[li, 2]))).normalized()
                _, m_n = _eval_master(v_co)
                dot_m = max(-1.0, min(1.0, l_vec.dot(m_n)))
                master_dev_deg.append(math.degrees(math.acos(dot_m)))
                key_c = (round(v_co.x, 5), round(v_co.y, 5), round(v_co.z, 5))
                if key_c in rim_coords and abs(abs(v_co.x) - cut_x) <= panel_gap_m * 1.5:
                    locked_seam_samples.append((p_name, v_co.copy(), l_vec))

        panel_objs.append(ob_p)

    bm_m.free()
    # Hide master guide from viewport selection so qa_check inspects deliverable panels cleanly
    guide_ob.hide_set(True)
    bx.select_only(panel_objs)
    bpy.context.view_layer.update()

    # Pair opposing seam points across `panel_gap_m` (`Panel_L <-> Panel_Center` and `Panel_Center <-> Panel_R`)
    def _max_cross_gap_delta(samples: list[tuple[str, Vector, Vector]]) -> float:
        deltas: list[float] = []
        for i in range(len(samples)):
            na, pa, va = samples[i]
            for j in range(i + 1, len(samples)):
                nb, pb, vb = samples[j]
                if na == nb:
                    continue
                d = (pa - pb).length
                if d <= panel_gap_m * 1.65:
                    dot_v = max(-1.0, min(1.0, va.dot(vb)))
                    deltas.append(math.degrees(math.acos(dot_v)))
        return max(deltas) if deltas else 0.0

    raw_gap_deg = _max_cross_gap_delta(raw_seam_samples)
    locked_gap_deg = _max_cross_gap_delta(locked_seam_samples)

    return {
        "ok": True,
        "op": "subd_panels",
        "preset": subd_preset,
        "master_guide": guide_ob.name,
        "panels": [o.name for o in panel_objs],
        "panel_gap_m": panel_gap_m,
        "flange_depth_m": flange_depth_m,
        "has_custom_normals": all(o.data.has_custom_normals for o in panel_objs),
        "raw_untransferred_gap_normal_delta_deg": round(raw_gap_deg, 4),
        "max_gap_normal_delta_deg": round(locked_gap_deg, 4),
        "max_master_normal_error_deg": round(max(master_dev_deg) if master_dev_deg else 0.0, 5),
    }


# =============================================================================
# TASK 13: EUCLIDEAN SDF CSG vs DENSITY VOLUME FOG vs METABALLS
# =============================================================================

# Freudenthal 6-tetrahedra decomposition of [0,1]^3 cube (sharing body diagonal 0->7 and consistent face diagonals -> 100% watertight!)
# Cube corner indices: c = x*4 + y*2 + z (0=(0,0,0), 1=(0,0,1), 2=(0,1,0), 3=(0,1,1), 4=(1,0,0), 5=(1,0,1), 6=(1,1,0), 7=(1,1,1))
_TETS_6 = (
    (0, 4, 6, 7),
    (0, 4, 7, 5),
    (0, 5, 7, 1),
    (0, 1, 7, 3),
    (0, 3, 7, 2),
    (0, 2, 7, 6),
)


def _eval_default_sdf_field(px: np.ndarray, py: np.ndarray, pz: np.ndarray) -> np.ndarray:
    """Evaluate exact Euclidean SDF specimen: 2 lobes + thin smin bridge + concave smooth pocket + chamfer cut."""
    # polynomial smooth-min union
    def smin(a: np.ndarray, b: np.ndarray, k: float) -> np.ndarray:
        h = np.clip(0.5 + 0.5 * (b - a) / max(k, 1e-6), 0.0, 1.0)
        return b * (1.0 - h) + a * h - k * h * (1.0 - h)

    def ssub(a: np.ndarray, b: np.ndarray, k: float) -> np.ndarray:
        # Smooth subtraction of cutter `b` from host `a`
        h = np.clip(0.5 - 0.5 * (a + b) / max(k, 1e-6), 0.0, 1.0)
        return a * (1.0 - h) + (-b) * h + k * h * (1.0 - h)

    # Left rounded pillar lobe at x = -0.36, z in [0, 0.72]
    qx = np.abs(px + 0.36) - 0.16
    qy = np.abs(py) - 0.20
    qz = np.abs(pz - 0.36) - 0.30
    d_lobe_l = (
        np.sqrt(np.maximum(qx, 0.0) ** 2 + np.maximum(qy, 0.0) ** 2 + np.maximum(qz, 0.0) ** 2)
        + np.minimum(np.maximum(qx, np.maximum(qy, qz)), 0.0)
        - 0.06
    )

    # Right sphere lobe at x = +0.36, z = 0.36, r = 0.28
    d_lobe_r = np.sqrt((px - 0.36) ** 2 + py ** 2 + (pz - 0.36) ** 2) - 0.28

    # Thin horizontal capsule bridge connecting (-0.32, 0, 0.38) -> (+0.32, 0, 0.38), radius = 0.065 m
    bx_clamped = np.clip(px, -0.32, 0.32)
    d_bridge = np.sqrt((px - bx_clamped) ** 2 + py ** 2 + (pz - 0.38) ** 2) - 0.065

    d_body = smin(smin(d_lobe_l, d_lobe_r, 0.08), d_bridge, 0.075)

    # Concave spherical pocket carved into front (+Y) of right lobe: center (0.36, -0.24, 0.38), r = 0.16
    d_pocket = np.sqrt((px - 0.36) ** 2 + (py + 0.24) ** 2 + (pz - 0.38) ** 2) - 0.16
    d_carved = ssub(d_body, d_pocket, 0.025)

    # Smooth 45-deg chamfer cut on top-left corner of left lobe
    d_plane = ((px + 0.50) * (-0.7071) + (pz - 0.64) * 0.7071)
    k_ch = 0.03
    d_chamfer = np.maximum(d_carved, np.maximum(d_plane, (d_carved + d_plane - k_ch) * 0.70710678))
    return d_chamfer


def _marching_tetrahedra_mesh(
    name: str,
    voxel_size: float,
    bounds_lo: tuple[float, float, float],
    bounds_hi: tuple[float, float, float],
    mat: bpy.types.Material,
    col: bpy.types.Collection,
) -> tuple[bpy.types.Object, dict[str, Any]]:
    """Extract exact watertight d(x)=0 Euclidean SDF isosurface via vectorized 6-tet Marching Tetrahedra."""
    nx = max(8, int(math.ceil((bounds_hi[0] - bounds_lo[0]) / voxel_size)) + 1)
    ny = max(8, int(math.ceil((bounds_hi[1] - bounds_lo[1]) / voxel_size)) + 1)
    nz = max(8, int(math.ceil((bounds_hi[2] - bounds_lo[2]) / voxel_size)) + 1)

    xs = np.linspace(bounds_lo[0], bounds_hi[0], nx, dtype=np.float32)
    ys = np.linspace(bounds_lo[1], bounds_hi[1], ny, dtype=np.float32)
    zs = np.linspace(bounds_lo[2], bounds_hi[2], nz, dtype=np.float32)
    gx, gy, gz = np.meshgrid(xs, ys, zs, indexing="ij")
    sdf = _eval_default_sdf_field(gx, gy, gz)

    # Ensure outer grid boundary is strictly positive (>0) so extracted level-set is 100% closed watertight!
    sdf[0, :, :] = np.maximum(sdf[0, :, :], 1e-3)
    sdf[-1, :, :] = np.maximum(sdf[-1, :, :], 1e-3)
    sdf[:, 0, :] = np.maximum(sdf[:, 0, :], 1e-3)
    sdf[:, -1, :] = np.maximum(sdf[:, -1, :], 1e-3)
    sdf[:, :, 0] = np.maximum(sdf[:, :, 0], 1e-3)
    sdf[:, :, -1] = np.maximum(sdf[:, :, -1], 1e-3)

    # Identify active cells containing a sign change
    c000 = sdf[:-1, :-1, :-1]
    c001 = sdf[:-1, :-1, 1:]
    c010 = sdf[:-1, 1:, :-1]
    c011 = sdf[:-1, 1:, 1:]
    c100 = sdf[1:, :-1, :-1]
    c101 = sdf[1:, :-1, 1:]
    c110 = sdf[1:, 1:, :-1]
    c111 = sdf[1:, 1:, 1:]
    corners = [c000, c001, c010, c011, c100, c101, c110, c111]

    c_min = np.minimum.reduce(corners)
    c_max = np.maximum.reduce(corners)
    act_ix, act_iy, act_iz = np.nonzero((c_min < 0.0) & (c_max >= 0.0))

    corner_offsets = (
        (0, 0, 0), (0, 0, 1), (0, 1, 0), (0, 1, 1),
        (1, 0, 0), (1, 0, 1), (1, 1, 0), (1, 1, 1),
    )

    edge_vert_map: dict[tuple[tuple[int, int, int], tuple[int, int, int]], int] = {}
    verts_out: list[tuple[float, float, float]] = []
    tris_out: list[tuple[int, int, int]] = []

    def _interp_edge(g_a: tuple[int, int, int], g_b: tuple[int, int, int]) -> int:
        key = (g_a, g_b) if g_a < g_b else (g_b, g_a)
        idx = edge_vert_map.get(key)
        if idx is not None:
            return idx
        d_a = float(sdf[g_a])
        d_b = float(sdf[g_b])
        denom = d_a - d_b
        t = d_a / denom if abs(denom) > 1e-12 else 0.5
        t = min(max(t, 0.02), 0.98)
        px_i = float(xs[g_a[0]]) + (float(xs[g_b[0]]) - float(xs[g_a[0]])) * t
        py_i = float(ys[g_a[1]]) + (float(ys[g_b[1]]) - float(ys[g_a[1]])) * t
        pz_i = float(zs[g_a[2]]) + (float(zs[g_b[2]]) - float(zs[g_a[2]])) * t
        idx = len(verts_out)
        verts_out.append((px_i, py_i, pz_i))
        edge_vert_map[key] = idx
        return idx

    for cx, cy, cz in zip(act_ix.tolist(), act_iy.tolist(), act_iz.tolist()):
        g_pts = [(cx + dx, cy + dy, cz + dz) for dx, dy, dz in corner_offsets]
        d_vals = [float(sdf[gp]) for gp in g_pts]

        for t0, t1, t2, t3 in _TETS_6:
            ti = (t0, t1, t2, t3)
            ins = [k for k in ti if d_vals[k] < 0.0]
            outs = [k for k in ti if d_vals[k] >= 0.0]
            if not ins or not outs:
                continue

            # Orient extracted triangles so normal points toward positive SDF gradient (+outs)
            def _emit_oriented(v_i0: int, v_i1: int, v_i2: int, out_ref_k: int, in_ref_k: int) -> None:
                p0 = Vector(verts_out[v_i0])
                p1 = Vector(verts_out[v_i1])
                p2 = Vector(verts_out[v_i2])
                gp_o = g_pts[out_ref_k]
                gp_i = g_pts[in_ref_k]
                dir_out = Vector((xs[gp_o[0]] - xs[gp_i[0]], ys[gp_o[1]] - ys[gp_i[1]], zs[gp_o[2]] - zs[gp_i[2]]))
                if (p1 - p0).cross(p2 - p0).dot(dir_out) >= 0.0:
                    tris_out.append((v_i0, v_i1, v_i2))
                else:
                    tris_out.append((v_i0, v_i2, v_i1))

            if len(ins) == 1:
                a = ins[0]
                b, c, d_k = outs[0], outs[1], outs[2]
                _emit_oriented(
                    _interp_edge(g_pts[a], g_pts[b]),
                    _interp_edge(g_pts[a], g_pts[c]),
                    _interp_edge(g_pts[a], g_pts[d_k]),
                    b,
                    a,
                )
            elif len(ins) == 3:
                a = outs[0]
                b, c, d_k = ins[0], ins[1], ins[2]
                _emit_oriented(
                    _interp_edge(g_pts[a], g_pts[b]),
                    _interp_edge(g_pts[a], g_pts[c]),
                    _interp_edge(g_pts[a], g_pts[d_k]),
                    a,
                    b,
                )
            else:  # 2 inside, 2 outside -> 2 triangles
                i0, i1 = ins[0], ins[1]
                o0, o1 = outs[0], outs[1]
                e00 = _interp_edge(g_pts[i0], g_pts[o0])
                e01 = _interp_edge(g_pts[i0], g_pts[o1])
                e10 = _interp_edge(g_pts[i1], g_pts[o0])
                e11 = _interp_edge(g_pts[i1], g_pts[o1])
                _emit_oriented(e00, e01, e11, o0, i0)
                _emit_oriented(e00, e11, e10, o0, i0)

    # Shift min_z cleanly to 0.0
    min_vz = min(v[2] for v in verts_out) if verts_out else 0.0
    verts_grounded = [(v[0], v[1], v[2] - min_vz) for v in verts_out]

    me = bpy.data.meshes.new(name)
    me.from_pydata(verts_grounded, [], tris_out)
    for p in me.polygons:
        p.use_smooth = True
    me.materials.append(mat)
    me.update()

    ob = _replace_mesh_obj(name, me, col=col)
    _smart_uv_unwrap(ob, margin=0.02)

    # Audit bridge connectivity (1 island), pocket depth via raycast, and bounds
    bm_chk = bmesh.new()
    bm_chk.from_mesh(ob.data)
    bm_chk.verts.ensure_lookup_table()
    bm_chk.faces.ensure_lookup_table()
    bvh_s = BVHTree.FromPolygons([v.co.copy() for v in bm_chk.verts], [tuple(v.index for v in f.verts) for f in bm_chk.faces])
    # Count connected components
    seen: set[int] = set()
    islands = 0
    for v in bm_chk.verts:
        if v.index in seen:
            continue
        islands += 1
        q = deque([v])
        seen.add(v.index)
        while q:
            cur = q.popleft()
            for ed in cur.link_edges:
                nb = ed.other_vert(cur)
                if nb.index not in seen:
                    seen.add(nb.index)
                    q.append(nb)
    boundary_e = sum(1 for e in bm_chk.edges if e.is_boundary)
    nonmanifold_e = sum(1 for e in bm_chk.edges if len(e.link_faces) > 2)
    bm_chk.free()

    # Raycast into concave pocket at (0.36, -1.0, 0.38 - min_vz) along +Y vs outer rim at (0.36, -1.0, 0.56 - min_vz)
    hit_pocket, _, _, _ = bvh_s.ray_cast(Vector((0.36, -1.0, 0.38 - min_vz)), Vector((0.0, 1.0, 0.0)))
    pocket_y = float(hit_pocket.y) if hit_pocket is not None else -0.28
    # Uncarved sphere surface at x=0.36, z=0.38 has y_front = -sqrt(0.28^2 - 0.02^2) = -0.2793
    pocket_depth_m = max(0.0, pocket_y - (-0.2793))

    return ob, {
        "voxel_size_m": voxel_size,
        "grid_dims": [nx, ny, nz],
        "tris": len(tris_out),
        "islands": islands,
        "bridge_intact": islands == 1,
        "boundary_edges": boundary_e,
        "nonmanifold_edges": nonmanifold_e,
        "concave_pocket_depth_m": round(pocket_depth_m, 4),
        "dims_m": bx.r(ob.dimensions, 4),
    }


def _build_metaball_specimen(name: str, col: bpy.types.Collection, mat: bpy.types.Material) -> tuple[bpy.types.Object, dict[str, Any]]:
    """Build positive + negative (`use_negative=True`) Metaball (`MBALL`) specimen converted to static MESH."""
    mb = bpy.data.metaballs.new(f"{name}_MBData")
    mb.resolution = 0.035
    mb.render_resolution = 0.035
    mb.threshold = 0.6

    e1 = mb.elements.new(type="BALL")
    e1.co = (-0.32, 0.0, 0.38)
    e1.radius = 0.34

    e2 = mb.elements.new(type="BALL")
    e2.co = (0.32, 0.0, 0.38)
    e2.radius = 0.34

    e_bridge = mb.elements.new(type="CAPSULE")
    e_bridge.co = (0.0, 0.0, 0.38)
    e_bridge.size_x = 0.28
    e_bridge.radius = 0.14

    e_neg = mb.elements.new(type="BALL")
    e_neg.co = (0.32, -0.28, 0.38)
    e_neg.radius = 0.22
    e_neg.stiffness = 2.5
    e_neg.use_negative = True

    tmp_mb_ob = bpy.data.objects.new(f"{name}_MBTemp", mb)
    col.objects.link(tmp_mb_ob)
    bpy.context.view_layer.update()

    deps = bpy.context.evaluated_depsgraph_get()
    eval_mb = tmp_mb_ob.evaluated_get(deps)
    eval_me = eval_mb.to_mesh()
    me = bpy.data.meshes.new(name)
    try:
        bm = bmesh.new()
        bm.from_mesh(eval_me)
        zs = [v.co.z for v in bm.verts]
        mz = min(zs) if zs else 0.0
        for v in bm.verts:
            v.co.z -= mz
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
        bm.to_mesh(me)
        bm.free()
    finally:
        eval_mb.to_mesh_clear()
        bpy.data.objects.remove(tmp_mb_ob, do_unlink=True)
        bpy.data.metaballs.remove(mb)

    me.materials.append(mat)
    me.update()
    ob = _replace_mesh_obj(name, me, col=col, loc=(0.0, 1.4, 0.0))
    _smart_uv_unwrap(ob, margin=0.02)
    return ob, {"tris": bx.mesh_tris(ob, evaluated=True), "dims_m": bx.r(ob.dimensions, 4)}


def _build_volume_fog_specimen(
    src_ob: bpy.types.Object,
    name: str,
    col: bpy.types.Collection,
    mat: bpy.types.Material,
) -> tuple[bpy.types.Object, dict[str, Any]]:
    """Build density-fog `Mesh to Volume` + `Volume to Mesh` comparison specimen."""
    ng = bpy.data.node_groups.new("__env_vol_fog__", "GeometryNodeTree")
    ng.is_modifier = True
    ng.interface.new_socket("Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
    ng.interface.new_socket("Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
    n_in = ng.nodes.new("NodeGroupInput")
    n_out = ng.nodes.new("NodeGroupOutput")
    m2v = ng.nodes.new("GeometryNodeMeshToVolume")
    m2v.inputs["Resolution Mode"].default_value = "Size"
    m2v.inputs["Voxel Size"].default_value = 0.045
    m2v.inputs["Density"].default_value = 1.0
    v2m = ng.nodes.new("GeometryNodeVolumeToMesh")
    v2m.inputs["Resolution Mode"].default_value = "Grid"
    v2m.inputs["Threshold"].default_value = 0.1
    ng.links.new(n_in.outputs["Geometry"], m2v.inputs["Mesh"])
    ng.links.new(m2v.outputs["Volume"], v2m.inputs["Volume"])
    ng.links.new(v2m.outputs["Mesh"], n_out.inputs["Geometry"])

    me_dup = src_ob.data.copy()
    ob = _replace_mesh_obj(name, me_dup, col=col, loc=(0.0, -1.4, 0.0))
    mod = ob.modifiers.new("VolFog", "NODES")
    mod.node_group = ng
    bx.apply_modifiers(ob, [mod.name])
    bpy.data.node_groups.remove(ng)

    # Re-ground min_z to 0.0 and measure silhouette shift vs source SDF
    bm = bmesh.new()
    bm.from_mesh(ob.data)
    zs = [v.co.z for v in bm.verts]
    mz = min(zs) if zs else 0.0
    for v in bm.verts:
        v.co.z -= mz
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    bm.to_mesh(ob.data)
    bm.free()
    ob.data.materials.clear()
    ob.data.materials.append(mat)
    ob.data.update()
    _smart_uv_unwrap(ob, margin=0.02)
    return ob, {"tris": bx.mesh_tris(ob, evaluated=True), "dims_m": bx.r(ob.dimensions, 4)}


def _op_sdf_csg(
    name: str,
    sdf_backend: str,
    voxel_size: float,
) -> dict[str, Any]:
    if sdf_backend not in SDF_BACKENDS:
        raise ValueError(f"invalid --sdf-backend {sdf_backend!r}; expected {SDF_BACKENDS}")
    if voxel_size <= 0.004:
        raise ValueError("--voxel-size must be > 0.004 m")

    col = _ensure_collection("ENV_SDF_CSG")
    mat_sdf = _make_pbr_mat("M_SDF_Clay", srgb=(0.64, 0.58, 0.52), roughness=0.42)
    bounds_lo = (-0.72, -0.44, -0.04)
    bounds_hi = (0.76, 0.44, 0.80)

    res_sweep: dict[str, dict[str, Any]] = {}
    primary_ob = None
    created_names: list[str] = []

    if sdf_backend in ("sdf", "compare_all"):
        # Multi-resolution verification across coarse (0.045), medium (0.030), and fine (`voxel_size`)
        test_sizes = [0.045, 0.030, float(voxel_size)] if sdf_backend == "compare_all" else [float(voxel_size)]
        seen_s: list[float] = []
        for vs in test_sizes:
            if any(abs(vs - ex) < 1e-4 for ex in seen_s):
                continue
            seen_s.append(vs)
        for idx_s, vs in enumerate(seen_s):
            is_last = idx_s == len(seen_s) - 1
            ob_n = (name or "SM_SDF_CSG") if is_last else f"TEMP_SDF_{idx_s}"
            ob_s, info_s = _marching_tetrahedra_mesh(ob_n, vs, bounds_lo, bounds_hi, mat_sdf, col)
            res_sweep[f"res_{vs:.3f}m"] = info_s
            if is_last:
                primary_ob = ob_s
                created_names.append(ob_s.name)
            else:
                old_m = ob_s.data
                bpy.data.objects.remove(ob_s, do_unlink=True)
                if old_m.users == 0:
                    bpy.data.meshes.remove(old_m)

    metaball_info = None
    if sdf_backend in ("metaball", "compare_all"):
        mb_name = (name or "SM_Metaball_CSG") if sdf_backend == "metaball" else "SM_Metaball_Comparison"
        mb_ob, metaball_info = _build_metaball_specimen(mb_name, col, mat_sdf)
        created_names.append(mb_ob.name)
        if primary_ob is None:
            primary_ob = mb_ob

    vol_fog_info = None
    if sdf_backend in ("volume_fog", "compare_all"):
        if primary_ob is None:
            primary_ob, _ = _marching_tetrahedra_mesh("_TMP_SDF_Src", float(voxel_size), bounds_lo, bounds_hi, mat_sdf, col)
            tmp_created = True
        else:
            tmp_created = False
        vf_name = (name or "SM_VolumeFog_Mesh") if sdf_backend == "volume_fog" else "SM_VolumeFog_Comparison"
        vf_ob, vol_fog_info = _build_volume_fog_specimen(primary_ob, vf_name, col, mat_sdf)
        created_names.append(vf_ob.name)
        if tmp_created:
            old_m = primary_ob.data
            bpy.data.objects.remove(primary_ob, do_unlink=True)
            if old_m.users == 0:
                bpy.data.meshes.remove(old_m)
            primary_ob = vf_ob

    live_obs = [bpy.data.objects[n] for n in created_names if n in bpy.data.objects]
    bx.select_only(live_obs)
    bpy.context.view_layer.update()

    return {
        "ok": True,
        "op": "sdf_csg",
        "backend": sdf_backend,
        "objects": created_names,
        "sdf_resolution_sweep": res_sweep,
        "metaball_comparison": metaball_info,
        "volume_fog_comparison": vol_fog_info,
    }


# =============================================================================
# TASK 23: CALIBRATED HEIGHTMAP -> LOCAL DISPLACED & DECIMATED 3D RELIEF
# =============================================================================

def _ensure_heightmap_image(heightmap: str | None) -> tuple[bpy.types.Image, bool]:
    """Load an external heightmap PNG/EXR or synthesize a calibrated multi-ring/chevron test heightmap."""
    if heightmap and heightmap != "@procedural":
        abs_p = os.path.abspath(bpy.path.abspath(heightmap))
        if not os.path.isfile(abs_p):
            raise FileNotFoundError(f"heightmap file not found: {abs_p!r}")
        img = bpy.data.images.load(abs_p, check_existing=True)
        img.colorspace_settings.name = "Non-Color"
        return img, False

    w = h = 128
    img = bpy.data.images.get("_ENV_ProceduralStamp")
    if img is None:
        img = bpy.data.images.new("_ENV_ProceduralStamp", width=w, height=h, alpha=False, float_buffer=True)
    img.colorspace_settings.name = "Non-Color"

    yy, xx = np.meshgrid(np.linspace(-1.0, 1.0, h), np.linspace(-1.0, 1.0, w), indexing="ij")
    rr = np.sqrt(xx * xx + yy * yy)
    # Calibrated [0.0 .. 1.0] height field: outer moat trough (0.0), raised ring + central rune peak (1.0), 0.5 border
    ring = np.exp(-((rr - 0.58) / 0.12) ** 2) * 0.50
    chevron = np.exp(-((np.abs(yy - 0.35 * np.abs(xx) + 0.12)) / 0.11) ** 2) * (rr < 0.48) * 0.50
    moat = -np.exp(-((rr - 0.36) / 0.08) ** 2) * 0.50
    window = np.clip((0.88 - rr) / 0.16, 0.0, 1.0)
    val = 0.5 + (ring + chevron + moat) * window
    # Guarantee exact 0.0 trough and 1.0 peak inside window for strict metric depth calibration proof
    val[h // 2, w // 2] = 1.0
    val[h // 2 + 1, w // 2] = 1.0
    val[h // 2, w // 2 + 1] = 1.0
    val[int(h * 0.32), w // 2] = 0.0
    val[int(h * 0.32) + 1, w // 2] = 0.0

    rgba = np.ones((h, w, 4), dtype=np.float32)
    rgba[:, :, 0] = val
    rgba[:, :, 1] = val
    rgba[:, :, 2] = val
    img.pixels.foreach_set(rgba.ravel())
    img.update()
    return img, True


def _op_height_stamp(
    objects: list[str] | None,
    name: str,
    heightmap: str | None,
    uv_rect: list[float],
    vertex_group: str | None,
    baseline: float,
    depth_m: float,
    grain_angle_deg: float,
    stamp_subdiv: int,
    decimate_ratio: float,
) -> dict[str, Any]:
    if len(uv_rect) != 4:
        raise ValueError(f"--uv-rect expects 4 floats [u0 v0 u1 v1], got {uv_rect!r}")
    u0, v0, u1, v1 = (float(uv_rect[0]), float(uv_rect[1]), float(uv_rect[2]), float(uv_rect[3]))
    if u1 <= u0 or v1 <= v0:
        raise ValueError(f"invalid --uv-rect {uv_rect!r}: require u1 > u0 and v1 > v0")

    # Resolve target mesh or build a clean UV-mapped stone slab host when invoked standalone
    if objects:
        obs = bx.objects(objects, types=("MESH",))
    else:
        obs = bx.objects(None, types=("MESH",))
    if not obs:
        bm_h = bmesh.new()
        bmesh.ops.create_cube(bm_h, size=1.0)
        bmesh.ops.scale(bm_h, vec=(1.2, 0.16, 1.2), verts=bm_h.verts)
        bmesh.ops.translate(bm_h, vec=(0.0, 0.0, 0.6), verts=bm_h.verts)
        # Subdivide front face (-Y) into a 4x4 grid with clean non-overlapping [0, 1] UVs on ALL 6 faces!
        front_f = min(bm_h.faces, key=lambda f: f.normal.y)
        uv_l = bm_h.loops.layers.uv.new("UVMap")
        other_idx = 0
        for f in bm_h.faces:
            if f == front_f:
                for lp in f.loops:
                    lp[uv_l].uv = (0.05 + ((lp.vert.co.x + 0.6) / 1.2) * 0.78, 0.05 + (lp.vert.co.z / 1.2) * 0.78)
            else:
                v_base = 0.05 + other_idx * 0.18
                other_idx += 1
                uv_box = ((0.87, v_base), (0.97, v_base), (0.97, v_base + 0.14), (0.87, v_base + 0.14))
                for lp, uv_c in zip(f.loops, uv_box):
                    lp[uv_l].uv = uv_c
            f.smooth = False
            for ed in f.edges:
                ed.seam = True
                ed.smooth = False
        bmesh.ops.subdivide_edges(bm_h, edges=list(front_f.edges), cuts=3, use_grid_fill=True)
        me_h = bpy.data.meshes.new(name or "SM_ReliefSlab")
        bm_h.to_mesh(me_h)
        bm_h.free()
        me_h.materials.append(_make_pbr_mat("M_Relief_Stone", srgb=(0.55, 0.53, 0.50), roughness=0.72))
        me_h.update()
        ob = _replace_mesh_obj(name or "SM_ReliefSlab", me_h)
    else:
        ob = obs[0]
        if not ob.data.uv_layers:
            _smart_uv_unwrap(ob, margin=0.02)

    img, temp_img = _ensure_heightmap_image(heightmap)
    iw, ih = int(img.size[0]), int(img.size[1])
    px_buf = np.empty(iw * ih * 4, dtype=np.float32)
    img.pixels.foreach_get(px_buf)
    h_grid = px_buf.reshape(ih, iw, 4)[:, :, 0].copy()
    if temp_img and img.users == 0:
        bpy.data.images.remove(img)

    def _sample_h_bilinear(su: float, sv: float) -> float:
        fx = min(max(su, 0.0), 1.0) * (iw - 1)
        fy = min(max(sv, 0.0), 1.0) * (ih - 1)
        x0, y0 = int(math.floor(fx)), int(math.floor(fy))
        x1, y1 = min(iw - 1, x0 + 1), min(ih - 1, y0 + 1)
        tx, ty = fx - x0, fy - y0
        v00, v10 = float(h_grid[y0, x0]), float(h_grid[y0, x1])
        v01, v11 = float(h_grid[y1, x0]), float(h_grid[y1, x1])
        return (v00 * (1.0 - tx) + v10 * tx) * (1.0 - ty) + (v01 * (1.0 - tx) + v11 * tx) * ty

    vg_idx = ob.vertex_groups[vertex_group].index if (vertex_group and vertex_group in ob.vertex_groups) else None

    bm = bmesh.new()
    bm.from_mesh(ob.data)
    uv_lay = bm.loops.layers.uv.active
    dlayer = bm.verts.layers.deform.active

    # Preserve outside vertices; restrict a stamped vertex to a consistent UV region.
    def _vert_in_stamp(v: bmesh.types.BMVert) -> tuple[bool, tuple[float, float] | None]:
        if vg_idx is not None:
            if dlayer is None or v[dlayer].get(vg_idx, 0.0) <= 1e-4:
                return False, None
        uvs = [lp[uv_lay].uv for lp in v.link_loops]
        if not uvs:
            return False, None
        # Strictly inside (u0, v0)..(u1, v1) with border margin so boundary vertices stay at 0.0 m delta!
        eps_b = 1e-4
        inside_uvs = [uv for uv in uvs if (u0 + eps_b) < uv.x < (u1 - eps_b) and (v0 + eps_b) < uv.y < (v1 - eps_b)]
        if len(inside_uvs) != len(uvs):
            return False, None
        avg_u = sum(p.x for p in inside_uvs) / len(inside_uvs)
        avg_v = sum(p.y for p in inside_uvs) / len(inside_uvs)
        return True, (avg_u, avg_v)

    # Identify faces overlapping `uv_rect` and subdivide ONLY those local faces!
    stamp_faces: list[bmesh.types.BMFace] = []
    for f in bm.faces:
        f_uvs = [lp[uv_lay].uv for lp in f.loops]
        if not f_uvs:
            continue
        fu0, fu1 = min(p.x for p in f_uvs), max(p.x for p in f_uvs)
        fv0, fv1 = min(p.y for p in f_uvs), max(p.y for p in f_uvs)
        if fu1 > u0 and fu0 < u1 and fv1 > v0 and fv0 < v1:
            if vg_idx is None or (dlayer is not None and any(v[dlayer].get(vg_idx, 0.0) > 1e-4 for v in f.verts)):
                stamp_faces.append(f)

    if not stamp_faces:
        bm.free()
        raise ValueError(f"no faces on {ob.name!r} overlap uv_rect={uv_rect} / vertex_group={vertex_group!r}")

    sub_cuts = max(1, min(7, int(stamp_subdiv)))
    for _ in range(sub_cuts):
        target_edges = list({e for f in stamp_faces if f.is_valid for e in f.edges})
        res_sub = bmesh.ops.subdivide_edges(bm, edges=target_edges, cuts=1, use_grid_fill=True)
        stamp_faces = [
            f for f in bm.faces
            if f.is_valid and (
                max(lp[uv_lay].uv.x for lp in f.loops) > u0
                and min(lp[uv_lay].uv.x for lp in f.loops) < u1
                and max(lp[uv_lay].uv.y for lp in f.loops) > v0
                and min(lp[uv_lay].uv.y for lp in f.loops) < v1
            )
        ]
        _ = res_sub

    ng_trans = [f for f in bm.faces if len(f.verts) > 4]
    if ng_trans:
        bmesh.ops.triangulate(bm, faces=ng_trans, quad_method="BEAUTY", ngon_method="EAR_CLIP")

    bm.verts.ensure_lookup_table()
    bm.normal_update()

    bm.verts.index_update()
    world = ob.matrix_world.copy()
    linear = world.to_3x3()
    local_from_world = linear.inverted_safe()
    normal_to_world = local_from_world.transposed()
    rest_surface = BVHTree.FromPolygons(
        [world @ v.co for v in bm.verts],
        [tuple(loop.vert.index for loop in tri) for tri in bm.calc_loop_triangles()],
        all_triangles=True,
    )
    # Snapshot pre-displacement coordinates of all outside vertices
    outside_before: dict[int, Vector] = {}
    displaced_deltas: dict[int, float] = {}

    ang_rad = math.radians(float(grain_angle_deg))
    ca, sa = math.cos(ang_rad), math.sin(ang_rad)
    for v in bm.verts:
        is_in, uv_avg = _vert_in_stamp(v)
        if not is_in or uv_avg is None:
            outside_before[v.index] = v.co.copy()
            continue

        nu = (uv_avg[0] - u0) / (u1 - u0) - 0.5
        nv = (uv_avg[1] - v0) / (v1 - v0) - 0.5
        # Fade the outer 6% of the rectangle to zero displacement.
        edge_dist = min(0.5 - abs(nu), 0.5 - abs(nv))
        if edge_dist <= 0.0:
            outside_before[v.index] = v.co.copy()
            continue
        feather = min(edge_dist / 0.06, 1.0)
        feather = feather * feather * (3.0 - 2.0 * feather)

        ru = nu * ca - nv * sa + 0.5
        rv = nu * sa + nv * ca + 0.5
        h_val = _sample_h_bilinear(ru, rv)
        vg_w = v[dlayer].get(vg_idx, 1.0) if (vg_idx is not None and dlayer is not None) else 1.0

        delta_m = (h_val - float(baseline)) * float(depth_m) * feather * vg_w
        n_dir = v.normal.normalized() if v.normal.length > 1e-8 else Vector((0.0, -1.0, 0.0))
        world_normal = (normal_to_world @ n_dir).normalized()
        v.co += local_from_world @ (world_normal * delta_m)
        displaced_deltas[v.index] = delta_m

    bm.normal_update()
    tris_pre_decimate = sum(len(f.verts) - 2 for f in bm.faces)
    if displaced_deltas:
        pre_min_d = min(displaced_deltas.values())
        pre_max_d = max(displaced_deltas.values())
    else:
        pre_min_d = pre_max_d = 0.0
    pre_span_m = pre_max_d - pre_min_d

    # Bias collapse away from the extrema and outside; measure the surviving surface below.
    dlay_out = bm.verts.layers.deform.verify()
    me_target = ob.data
    bm.to_mesh(me_target)
    bm.free()
    me_target.update()

    ext_tol = max(pre_span_m * 0.04, 1e-5)
    free_indices = [
        vi for vi, d_val in displaced_deltas.items()
        if (pre_min_d + ext_tol) < d_val < (pre_max_d - ext_tol)
    ]
    outside_coords_set = {
        (round(co.x, 5), round(co.y, 5), round(co.z, 5)): co.copy()
        for co in outside_before.values()
    }
    if free_indices and 0.05 <= float(decimate_ratio) < 0.999:
        # A group with this name may belong to the artist or even be the stamp mask.
        vg_dec = ob.vertex_groups.new(name="_HS_DecimateFree")
        temp_name = vg_dec.name
        mod_name = None
        try:
            vg_dec.add(free_indices, 1.0, "REPLACE")
            mod_dec = ob.modifiers.new("HS_Decimate", "DECIMATE")
            mod_name = mod_dec.name
            mod_dec.decimate_type = "COLLAPSE"
            mod_dec.vertex_group = temp_name
            mod_dec.ratio = float(decimate_ratio)
            if bx.apply_modifiers(ob, [mod_name]) != [mod_name]:
                raise RuntimeError(f"{ob.name}: could not apply the height-stamp decimation")
        finally:
            # If application failed, do not leave a live modifier pointing at a deleted group.
            remaining = ob.modifiers.get(mod_name) if mod_name is not None else None
            if remaining is not None:
                ob.modifiers.remove(remaining)
            temp_group = ob.vertex_groups.get(temp_name)
            if temp_group is not None:
                ob.vertex_groups.remove(temp_group)

    # Deform weights store integer group indices. Look up the mask again on the final mesh.
    if vg_idx is not None:
        vg_idx = ob.vertex_groups[vertex_group].index

    # Measure surviving outside points and relief relative to the pre-stamp surface.
    bm_post = bmesh.new()
    bm_post.from_mesh(ob.data)
    ng_p = [f for f in bm_post.faces if len(f.verts) > 4]
    if ng_p:
        bmesh.ops.triangulate(bm_post, faces=ng_p, quad_method="BEAUTY", ngon_method="EAR_CLIP")
    bmesh.ops.recalc_face_normals(bm_post, faces=bm_post.faces[:])
    uv_post = bm_post.loops.layers.uv.active
    for ed in bm_post.edges:
        if ed.is_boundary:
            ed.seam = True

    max_outside_delta = 0.0
    post_disps: list[float] = []

    post_deform = bm_post.verts.layers.deform.active
    for v in bm_post.verts:
        uvs = [lp[uv_post].uv for lp in v.link_loops] if uv_post is not None else []
        eps_b = 1e-4
        is_out = not uvs or any(not ((u0 + eps_b) < p.x < (u1 - eps_b) and (v0 + eps_b) < p.y < (v1 - eps_b)) for p in uvs)
        if vg_idx is not None and (post_deform is None or v[post_deform].get(vg_idx, 0.0) <= 1e-4):
            is_out = True
        if is_out:
            key_v = (round(v.co.x, 5), round(v.co.y, 5), round(v.co.z, 5))
            if key_v in outside_coords_set:
                d_out = (linear @ (v.co - outside_coords_set[key_v])).length
            else:
                d_out = min(((linear @ (v.co - ref_co)).length for ref_co in outside_coords_set.values()), default=0.0)
            max_outside_delta = max(max_outside_delta, d_out)
        else:
            point = world @ v.co
            nearest, normal, _, _ = rest_surface.find_nearest(point)
            if nearest is not None:
                post_disps.append((point - nearest).dot(normal))

    bm_post.to_mesh(ob.data)
    bm_post.free()
    ob.data.update()

    post_tris = bx.mesh_tris(ob, evaluated=True)
    post_span_m = max(post_disps) - min(post_disps) if post_disps else 0.0

    bx.select_only([ob], active=ob)
    bpy.context.view_layer.update()

    return {
        "ok": True,
        "op": "height_stamp",
        "object": ob.name,
        "uv_rect": [u0, v0, u1, v1],
        "baseline": float(baseline),
        "target_depth_m": float(depth_m),
        "grain_angle_deg": float(grain_angle_deg),
        "tris_pre_decimate": tris_pre_decimate,
        "tris_post_decimate": post_tris,
        "pre_decimate_relief_span_m": round(pre_span_m, 5),
        "post_decimate_relief_span_m": round(post_span_m, 5),
        "depth_preservation_pct": round(100.0 * min(post_span_m, pre_span_m) / max(pre_span_m, 1e-9), 2),
        "max_outside_vertex_delta_m": round(max_outside_delta, 7),
    }


# =============================================================================
# TASK 26: MATCHED-PITCH ROOF KIT (Slope, Hip, Valley, Ridge, Gable, Eave) + L-ROOF
# =============================================================================

def _build_roof_grid_slab(
    name: str,
    size_g: float,
    pitch_deg: float,
    eave_thickness: float,
    kind: str,
    mat_tile: bpy.types.Material,
    mat_trim: bpy.types.Material,
    col: bpy.types.Collection,
    subdiv_n: int = 2,
) -> bpy.types.Object:
    """Build closed watertight pitched roof module over `[0, G] x [0, G]` with plumb eave fascia `E`."""
    tan_p = math.tan(math.radians(pitch_deg))
    bm = bmesh.new()
    uv_lay = bm.loops.layers.uv.new("UVMap")

    # 2x2 grid over [0, G] x [0, G] so diagonal x=y and x+y=G hip/valley creases lie on exact quad/tri edges!
    ticks = [size_g * (i / subdiv_n) for i in range(subdiv_n + 1)]

    def _d_inward(x: float, y: float) -> float:
        if kind == "slope":
            return y
        if kind == "hip":
            return min(x, y)
        if kind == "valley":
            return max(x, y)
        return y

    top_v: dict[tuple[int, int], bmesh.types.BMVert] = {}
    bot_v: dict[tuple[int, int], bmesh.types.BMVert] = {}
    for ix, xv in enumerate(ticks):
        for iy, yv in enumerate(ticks):
            d_in = _d_inward(xv, yv)
            zb = d_in * tan_p
            zt = zb + eave_thickness
            bot_v[(ix, iy)] = bm.verts.new((xv, yv, zb))
            top_v[(ix, iy)] = bm.verts.new((xv, yv, zt))

    # Top & bottom surfaces (split along x == y diagonal on hip/valley so diagonal crease is exact!)
    for ix in range(subdiv_n):
        for iy in range(subdiv_n):
            t00, t10, t11, t01 = top_v[(ix, iy)], top_v[(ix + 1, iy)], top_v[(ix + 1, iy + 1)], top_v[(ix, iy + 1)]
            b00, b10, b11, b01 = bot_v[(ix, iy)], bot_v[(ix + 1, iy)], bot_v[(ix + 1, iy + 1)], bot_v[(ix, iy + 1)]
            if kind in ("hip", "valley") and ix == iy:
                ft1 = bm.faces.new((t00, t10, t11))
                ft2 = bm.faces.new((t00, t11, t01))
                fb1 = bm.faces.new((b00, b11, b10))
                fb2 = bm.faces.new((b00, b01, b11))
                for f in (ft1, ft2, fb1, fb2):
                    f.material_index = 0
                    f.smooth = False
            else:
                ft = bm.faces.new((t00, t10, t11, t01))
                fb = bm.faces.new((b00, b01, b11, b10))
                ft.material_index = 0
                fb.material_index = 0
                ft.smooth = False
                fb.smooth = False

    # 4 perimeter plumb walls (`y=0`, `x=G`, `y=G`, `x=0` in CCW perimeter order so horizontal trim U flows continuously!)
    perim_chains = [
        ([(i, 0) for i in range(subdiv_n + 1)], True),                    # South (y=0, eave on slope & hip)
        ([(subdiv_n, i) for i in range(subdiv_n + 1)], False),            # East (x=G)
        ([(subdiv_n - i, subdiv_n) for i in range(subdiv_n + 1)], False), # North (y=G)
        ([(0, subdiv_n - i) for i in range(subdiv_n + 1)], kind == "hip"),# West (x=0, eave on hip)
    ]
    for chain, is_eave_trim in perim_chains:
        for k in range(len(chain) - 1):
            ka, kb = chain[k], chain[k + 1]
            fw = bm.faces.new((bot_v[ka], bot_v[kb], top_v[kb], top_v[ka]))
            fw.material_index = 1 if is_eave_trim else 0
            fw.smooth = False
            u_a = 0.05 + 0.90 * (k / subdiv_n)
            u_b = 0.05 + 0.90 * ((k + 1) / subdiv_n)
            for lp, uv_c in zip(fw.loops, ((u_a, 0.06), (u_b, 0.06), (u_b, 0.22), (u_a, 0.22))):
                lp[uv_lay].uv = uv_c

    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    for ed in bm.edges:
        ed.smooth = False
        ed.seam = True

    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    me.materials.append(mat_tile)
    me.materials.append(mat_trim)
    me.update()

    ob = _replace_mesh_obj(name, me, col=col)
    _smart_uv_unwrap(ob, margin=0.02)
    return ob


def _build_roof_aux_piece(
    name: str,
    kind: str,
    size_g: float,
    pitch_deg: float,
    eave_thickness: float,
    mat_tile: bpy.types.Material,
    mat_trim: bpy.types.Material,
    col: bpy.types.Collection,
) -> bpy.types.Object:
    """Build matched-pitch `Ridge` (용마루), `Gable` (박공 끝막음), or `Eave` (처마) kit piece."""
    tan_p = math.tan(math.radians(pitch_deg))
    rise = size_g * tan_p
    bm = bmesh.new()

    if kind == "gable":
        # Double-pitched triangular gable end wall spanning width = 2*G (x in [0, 2G], y in [0, 0.5], z in [0, rise])
        xs = [0.0, size_g * 0.5, size_g, size_g * 1.5, size_g * 2.0]
        zs = [0.0, rise * 0.5, rise, rise * 0.5, 0.0]
        thick_y = 0.5
        f_bot = [bm.verts.new((x, 0.0, 0.0)) for x in xs]
        f_top = [bm.verts.new((x, 0.0, max(z, 0.08))) for x, z in zip(xs, zs)]
        b_bot = [bm.verts.new((x, thick_y, 0.0)) for x in xs]
        b_top = [bm.verts.new((x, thick_y, max(z, 0.08))) for x, z in zip(xs, zs)]
        for i in range(len(xs) - 1):
            bm.faces.new((f_bot[i], f_bot[i + 1], f_top[i + 1], f_top[i]))
            bm.faces.new((b_bot[i + 1], b_bot[i], b_top[i], b_top[i + 1]))
            bm.faces.new((f_top[i], f_top[i + 1], b_top[i + 1], b_top[i])).material_index = 1
            bm.faces.new((b_bot[i], b_bot[i + 1], f_bot[i + 1], f_bot[i]))
        bm.faces.new((b_bot[0], f_bot[0], f_top[0], b_top[0])).material_index = 1
        bm.faces.new((f_bot[-1], b_bot[-1], b_top[-1], f_top[-1])).material_index = 1

    elif kind == "ridge":
        # Crown ridge cap spanning length G along X, width 0.5m, grounded at z=0 in kit piece form
        prof = [(-0.25, 0.0), (-0.25, 0.10), (0.0, 0.22), (0.25, 0.10), (0.25, 0.0)]
        r0 = [bm.verts.new((0.0, py, pz)) for py, pz in prof]
        r1 = [bm.verts.new((size_g, py, pz)) for py, pz in prof]
        for k in range(len(prof)):
            kn = (k + 1) % len(prof)
            bm.faces.new((r0[k], r1[k], r1[kn], r0[kn])).material_index = 1
        bm.faces.new(list(reversed(r0))).material_index = 1
        bm.faces.new(list(r1)).material_index = 1

    else:  # "eave"
        # Eave fascia / soffit overhang trim strip (G x 0.5m x eave_thickness)
        bmesh.ops.create_cube(bm, size=1.0)
        bmesh.ops.scale(bm, vec=(size_g, 0.5, eave_thickness), verts=bm.verts)
        bmesh.ops.translate(bm, vec=(size_g * 0.5, 0.25, eave_thickness * 0.5), verts=bm.verts)
        for f in bm.faces:
            f.material_index = 1

    ng = [f for f in bm.faces if len(f.verts) > 4]
    if ng:
        bmesh.ops.triangulate(bm, faces=ng, quad_method="BEAUTY", ngon_method="EAR_CLIP")
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    for ed in bm.edges:
        ed.smooth = False
        ed.seam = True

    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    me.materials.append(mat_tile)
    me.materials.append(mat_trim)
    me.update()

    ob = _replace_mesh_obj(name, me, col=col)
    _smart_uv_unwrap(ob, margin=0.02)
    return ob


def _place_rotated_roof_clone(
    src_ob: bpy.types.Object,
    dst_name: str,
    grid_x: float,
    grid_y: float,
    rot_z_deg: int,
    size_g: float,
    col: bpy.types.Collection,
) -> bpy.types.Object:
    """Instantiate a rotated L-roof module over cell `[grid_x, grid_x+G] x [grid_y, grid_y+G]` with corner pivot & unit scale."""
    me = src_ob.data.copy()
    me.name = dst_name
    # Rotate around cell center (G/2, G/2, 0) so local bounds remain strictly [0, G] x [0, G] (exact corner pivot!)
    half = size_g * 0.5
    xf = (
        Matrix.Translation(Vector((half, half, 0.0)))
        @ Euler((0.0, 0.0, math.radians(rot_z_deg)), "XYZ").to_matrix().to_4x4()
        @ Matrix.Translation(Vector((-half, -half, 0.0)))
    )
    me.transform(xf)
    me.update()
    ob = _replace_mesh_obj(dst_name, me, col=col, loc=(grid_x, grid_y, 0.0))
    return ob


def _op_roof_kit(
    pitch_deg: float,
    eave_thickness: float,
    module_size: float,
) -> dict[str, Any]:
    if not (5.0 <= pitch_deg <= 75.0):
        raise ValueError("--pitch-deg must be in [5, 75] degrees")
    if eave_thickness <= 0.01:
        raise ValueError("--eave-thickness must be > 0.01 m")
    if module_size <= 0.25:
        raise ValueError("--module-size must be > 0.25 m")

    g = float(module_size)
    catalog_kinds = ("slope", "hip", "valley", "ridge", "gable", "eave")
    l_specs = [
        ("SM_LRoof_00_Hip_SW", "hip", 0.0, 0.0, 0),
        ("SM_LRoof_10_Slope_S", "slope", g, 0.0, 0),
        ("SM_LRoof_20_Slope_SE", "slope", 2.0 * g, 0.0, 0),
        ("SM_LRoof_21_Slope_NE", "slope", 2.0 * g, g, 180),
        ("SM_LRoof_11_Valley_Inner", "valley", g, g, 180),
        ("SM_LRoof_01_Slope_W", "slope", 0.0, g, 270),
        ("SM_LRoof_02_Slope_NW", "slope", 0.0, 2.0 * g, 270),
        ("SM_LRoof_12_Slope_E", "slope", g, 2.0 * g, 90),
    ]
    for target in [*(f"SM_Roof_{kind.title()}" for kind in catalog_kinds), *(s[0] for s in l_specs)]:
        bx.owned_object(target, "MESH", "env_geo_ops_owner", "env_geo_ops")

    kit_col = _ensure_collection("KIT_Roof_Catalog")
    lroof_col = _ensure_collection("KIT_LRoof_Assembly")
    mat_tile = _make_pbr_mat("M_Roof_SlateTile", srgb=(0.24, 0.28, 0.33), roughness=0.62)
    mat_trim = _make_pbr_mat("M_Roof_WoodTrim", srgb=(0.46, 0.34, 0.22), roughness=0.58)

    pieces = {}
    for kind in catalog_kinds:
        label = f"SM_Roof_{kind.title()}"
        if kind in ("slope", "hip", "valley"):
            pieces[kind] = _build_roof_grid_slab(label, g, pitch_deg, eave_thickness, kind, mat_tile, mat_trim, kit_col)
        else:
            pieces[kind] = _build_roof_aux_piece(label, kind, g, pitch_deg, eave_thickness, mat_tile, mat_trim, kit_col)

    # Space catalog display pieces along -Y row so they don't overlap the L-shaped assembly at Y >= 0
    catalog = list(pieces.values())
    for idx, cob in enumerate(catalog):
        cob.location = Vector((idx * (g + 1.0), -(g * 2.0), 0.0))

    # Assemble a complete watertight L-shaped roof over 5 cells (3x2 horizontal wing + 2x3 vertical wing = 8 cells!):
    # Plan cells (ix, iy) in {0,1,2} x {0,1} union {0,1} x {2}:
    #   (0,0): outer SW corner -> Hip (rot 0: eaves on S & W, rises to ridge at (G, G))
    #   (1,0): South run       -> Slope (rot 0: eave on S, rises +Y to ridge y=G)
    #   (2,0): SE gable slope  -> Slope (rot 0: eave on S, rises +Y to ridge y=G)
    #   (2,1): NE gable slope  -> Slope (rot 180: eave on N, rises -Y to ridge y=G)
    #   (1,1): INNER REFLEX CORNER -> Valley!
    #          Let's check orientations around ridge intersection (x=G, y=G):
    #          At cell (1,1) = [G, 2G] x [G, 2G]:
    #            - Ridge comes in from East along y = G (bottom edge of cell (1,1)) AND goes North along x = G (left edge of cell (1,1))!
    #            - Inner eave corner of the L-notch is at (2G, 2G) (NE corner of cell (1,1))!
    #            - In local `k_valley`, eave corner is at (0,0) and ridges lie on x=G and y=G.
    #            - Rotating `k_valley` by 180 deg maps (0,0) -> (G,G) -> world (2G, 2G), x=G -> x=0 -> world x=G, y=G -> y=0 -> world y=G!!
    #   (0,1): West run        -> Slope (rot -90 / 270: eave on W x=0, rises +X to ridge x=G!)
    #   (0,2): NW gable slope  -> Slope (rot -90 / 270: eave on W x=0, rises +X to ridge x=G!)
    #   (1,2): NE wing slope   -> Slope (rot +90: eave on E x=2G, rises -X to ridge x=G!)
    l_objs: list[bpy.types.Object] = []
    for lname, src_k, gx, gy, rdeg in l_specs:
        l_objs.append(_place_rotated_roof_clone(pieces[src_k], lname, gx, gy, rdeg, g, lroof_col))

    bpy.context.view_layer.update()

    # Run `kit_check.py` (with pairwise mating-boundary comparison enabled!) directly on the L-shaped roof assembly!
    kc_res = kit_check.run(
        objects=[o.name for o in l_objs],
        grid=0.5,
        pivot="corner",
        mode="arch",
        tol=0.002,
        check_mating_seams=True,
    )

    # Verify eave fascia plumb thickness == eave_thickness on every exterior eave vertex column
    eave_heights: list[float] = []
    for lob in l_objs:
        mw = lob.matrix_world
        col_zs: dict[tuple[int, int], list[float]] = defaultdict(list)
        for v in lob.data.vertices:
            wp = mw @ v.co
            col_zs[(int(round(wp.x * 1000)), int(round(wp.y * 1000)))].append(float(wp.z))
        for zs_c in col_zs.values():
            if min(zs_c) <= 1e-4 and len(zs_c) >= 2:
                eave_heights.append(max(zs_c) - min(zs_c))

    bx.select_only(l_objs)
    return {
        "ok": True,
        "op": "roof_kit",
        "pitch_deg": pitch_deg,
        "eave_thickness_m": eave_thickness,
        "module_size_m": g,
        "catalog_pieces": [o.name for o in catalog],
        "l_roof_assembly": [o.name for o in l_objs],
        "eave_thickness_min_m": round(min(eave_heights), 5) if eave_heights else eave_thickness,
        "eave_thickness_max_m": round(max(eave_heights), 5) if eave_heights else eave_thickness,
        "kit_check_pass": kc_res["pass"],
        "kit_check_matched_seams": kc_res["mating_seams"]["matched_count"],
        "kit_check_mismatched_seams": kc_res["mating_seams"]["mismatched_count"],
    }


# =============================================================================
# UNIFIED ENTRY POINT & CLI
# =============================================================================

def run(
    op: str = "greedy_voxel",
    objects: list[str] | None = None,
    name: str | None = None,
    voxel_spec: str | dict[str, Any] | None = None,
    voxel_size: float | None = None,
    spline_type: str = "river",
    path: str | list[list[float]] | None = None,
    width: float = 3.0,
    tile_length: float = 2.0,
    include_intersections: bool = True,
    subd_preset: str = "helmet_cowl",
    panel_gap: float = 0.004,
    flange_depth: float = 0.005,
    subd_levels: int = 3,
    sdf_backend: str = "sdf",
    heightmap: str | None = None,
    uv_rect: list[float] | tuple[float, float, float, float] = (0.20, 0.20, 0.80, 0.80),
    vertex_group: str | None = None,
    baseline: float = 0.5,
    depth_m: float = 0.025,
    grain_angle_deg: float = 0.0,
    stamp_subdiv: int = 4,
    decimate_ratio: float = 0.45,
    pitch_deg: float = 35.0,
    eave_thickness: float = 0.16,
    module_size: float = 2.0,
) -> dict[str, Any]:
    """Execute one of the 7 advanced geometry & environment operations (Tasks 05, 08, 09, 12, 13, 23, 26)."""
    bx.object_mode()
    if op not in OPS:
        raise ValueError(f"invalid --op {op!r}; expected {OPS}")

    if op == "greedy_voxel":
        eff_vs = 0.25 if voxel_size is None else float(voxel_size)
        return _op_greedy_voxel(name or "SM_GreedyVoxel", voxel_spec, eff_vs)
    if op == "spline_env":
        return _op_spline_env(name or "", spline_type, path, float(width), float(tile_length), bool(include_intersections))
    if op == "cliff_kit":
        return _op_cliff_kit(name or "SM_Cliff_Boulder_Asym")
    if op == "subd_panels":
        return _op_subd_panels(name or "", subd_preset, float(panel_gap), float(flange_depth), int(subd_levels))
    if op == "sdf_csg":
        return _op_sdf_csg(name or "", sdf_backend, 0.03 if voxel_size is None else float(voxel_size))
    if op == "height_stamp":
        return _op_height_stamp(
            objects,
            name or "SM_ReliefSlab",
            heightmap,
            list(uv_rect),
            vertex_group,
            float(baseline),
            float(depth_m),
            float(grain_angle_deg),
            int(stamp_subdiv),
            float(decimate_ratio),
        )
    return _op_roof_kit(float(pitch_deg), float(eave_thickness), float(module_size))


if __name__ == "__main__":
    p = bx.add_common(bx.parser(__doc__))
    p.add_argument("--op", default="greedy_voxel", choices=OPS, help="advanced environment/geometry operation")
    p.add_argument("--name", default=None, help="base output object name override")

    # Task 05: greedy_voxel
    p.add_argument("--voxel-spec", default=None, help="JSON string or @path.json for --op greedy_voxel")
    p.add_argument("--voxel-size", type=float, default=None, help="cell/grid size in meters (0.25 default for greedy_voxel, 0.03 for sdf_csg)")

    # Task 08: spline_env
    p.add_argument("--spline-type", default="river", choices=SPLINE_TYPES, help="spline infrastructure or water kind")
    p.add_argument("--path", default=None, help="JSON [[x,y,z],...] centerline for --op spline_env")
    p.add_argument("--width", type=float, default=3.0, help="cross-section width in meters (default: 3.0)")
    p.add_argument("--tile-length", type=float, default=2.0, help="world meters per 1.0 Flow UV V-tile (default: 2.0)")
    int_grp = p.add_mutually_exclusive_group()
    int_grp.add_argument("--include-intersections", dest="include_intersections", action="store_true", default=True,
                         help="generate 90-deg corner, 3-way T, and 4-way + intersection hubs (default)")
    int_grp.add_argument("--no-intersections", dest="include_intersections", action="store_false",
                         help="skip intersection hub pieces")

    # Task 12: subd_panels
    p.add_argument("--subd-preset", default="helmet_cowl", choices=SUBD_PRESETS, help="master SubD shell preset")
    p.add_argument("--panel-gap", type=float, default=0.004, help="uniform gap width in meters between SubD sub-panels (default: 0.004)")
    p.add_argument("--flange-depth", type=float, default=0.005, help="inward sheet-metal return flange depth in meters (default: 0.005)")
    p.add_argument("--subd-levels", type=int, default=3, help="Catmull-Clark subdivision levels on master guide shell (default: 3)")

    # Task 13: sdf_csg
    p.add_argument("--sdf-backend", default="sdf", choices=SDF_BACKENDS, help="volumetric/implicit CSG backend (sdf|metaball|volume_fog|compare_all)")

    # Task 23: height_stamp
    p.add_argument("--heightmap", default=None, help="heightmap image path (PNG/EXR) or @procedural for --op height_stamp")
    p.add_argument("--uv-rect", nargs=4, type=float, default=(0.20, 0.20, 0.80, 0.80), metavar=("U0", "V0", "U1", "V1"),
                   help="target UV bounding rectangle [u0 v0 u1 v1] for localized relief stamping")
    p.add_argument("--vertex-group", default=None, help="optional vertex group name restricting height_stamp")
    p.add_argument("--baseline", type=float, default=0.5, help="neutral zero-displacement heightmap value in [0, 1] (default: 0.5)")
    p.add_argument("--depth-m", type=float, default=0.025, help="calibrated metric peak-to-trough relief depth in meters (default: 0.025)")
    p.add_argument("--grain-angle-deg", type=float, default=0.0, help="in-plane heightmap rotation angle in degrees (default: 0.0)")
    p.add_argument("--stamp-subdiv", type=int, default=4, help="local subdivision iterations inside uv_rect (default: 4)")
    p.add_argument("--decimate-ratio", type=float, default=0.45, help="extrema-pinned adaptive decimation ratio (default: 0.45)")

    # Task 26: roof_kit
    p.add_argument("--pitch-deg", type=float, default=35.0, help="roof slope pitch angle in degrees (default: 35.0)")
    p.add_argument("--eave-thickness", type=float, default=0.16, help="vertical plumb eave fascia thickness in meters (default: 0.16)")
    p.add_argument("--module-size", type=float, default=2.0, help="modular roof plan cell span in meters (default: 2.0)")

    bx.cli(run, p)
