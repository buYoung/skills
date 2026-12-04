"""Static BVH game-asset QA gate: z-fighting, floating parts, normals, topology, UVs, weights, materials, scale, naming.

Pass all objects that belong to ONE asset so island connectivity is checked across the whole asset.
Evaluates one consistent deliverable mesh (with modifiers) for geometry, UVs, deform weights,
and resolved materials by default; pass --no-modifiers / --base-mesh to inspect un-evaluated base
meshes instead. Exempts inward outline hulls ONLY when explicit generated provenance is verified
(tagged material + backface culling ON + generated NPR_OutlineFace or live flipped-normal Solidify).
Returns `ok` (execution status) separately from `pass` (asset QA acceptance verdict).

Usage:
  blender -b asset.blend -P qa_check.py -- [--objects A B]
      [--profile game|strict|mobile|lowpoly|cards|collider] [--allow-floating]
      [--eps 0.001] [--tol 0.002] [--max-hull-verts 255] [--no-modifiers] [--max-tris 300000] [--tri-limit N] [--prefix SM_] [--no-uv]
  MCP: import qa_check; print(qa_check.run(objects=["SM_Chair"], profile="game"))
"""
from __future__ import annotations

import math
import os
import re
import sys
from collections import Counter, defaultdict

import bmesh
import bpy
import numpy as np
from mathutils import Matrix, Vector
from mathutils.bvhtree import BVHTree
from mathutils.geometry import tessellate_polygon
from mathutils.kdtree import KDTree

sys.dont_write_bytecode = True  # before the first local import on a raw Blender -P invocation
sys.path.insert(0, os.path.dirname(__file__))
import _bpyx as bx  # noqa: E402

# Severity per check per game profile: "e" error, "w" warning, None skip.
PROFILES = {
    "game":     dict(zf="e", fl="e",  inv="e", inc="e", nm="w", bd=None, dg="e", dup="w", ng="w",  sc="e", uv="e",  oob=None, ov="w",  wt="e",  mt="e",  cv=None, hv=None),
    "strict":   dict(zf="e", fl="e",  inv="e", inc="e", nm="e", bd=None, dg="e", dup="e", ng="e",  sc="e", uv="e",  oob="e",  ov="e",  wt="e",  mt="e",  cv=None, hv=None),
    "mobile":   dict(zf="e", fl="e",  inv="e", inc="e", nm="w", bd=None, dg="e", dup="w", ng="e",  sc="e", uv="e",  oob="w",  ov="w",  wt="e",  mt="e",  cv=None, hv=None),
    "lowpoly":  dict(zf="e", fl="e",  inv="e", inc="e", nm="w", bd=None, dg="e", dup="w", ng="e",  sc="e", uv="e",  oob=None, ov="w",  wt="e",  mt="e",  cv=None, hv=None),
    "cards":    dict(zf="e", fl=None, inv="e", inc="e", nm="w", bd=None, dg="e", dup="w", ng="w",  sc="e", uv="e",  oob=None, ov=None, wt="e",  mt="e",  cv=None, hv=None),
    "collider": dict(zf="w", fl=None, inv="e", inc="e", nm="e", bd="e",  dg="e", dup="w", ng=None, sc="e", uv=None, oob=None, ov=None, wt=None, mt=None, cv="e",  hv="e"),
}

# Whole-asset triangle caps for constrained target tiers (aligned with asset-budgets.md).
DEFAULT_TRI_LIMITS = {"mobile": 20000, "lowpoly": 4000}

DEFAULT_NAME_RE = re.compile(
    r"^(Cube|Sphere|Plane|Cylinder|Cone|Torus|Icosphere|Suzanne|Mesh|Grid|Circle)(\.\d{3})?$"
)

# Blender 5.3 Principled BSDF non-color data sockets that require Non-Color images.
DATA_INPUTS = {
    "Roughness", "Metallic", "Normal", "Alpha", "IOR", "Diffuse Roughness",
    "Specular IOR Level", "Anisotropic", "Anisotropic Rotation", "Tangent",
    "Transmission Weight", "Coat Weight", "Coat Roughness", "Coat IOR", "Coat Normal",
    "Sheen Weight", "Sheen Roughness", "Subsurface Weight", "Subsurface Scale",
    "Subsurface IOR", "Subsurface Anisotropy", "Thin Film Thickness", "Thin Film IOR",
}
DATA_NODES = {"NORMAL_MAP", "BUMP", "DISPLACEMENT", "VECTOR_DISPLACEMENT"}


def _is_tagged_outline_material(mat: bpy.types.Material | None) -> bool:
    """Require explicit generated tag (never exempt a material by name alone)."""
    return mat is not None and mat.get("npr_outline_hull") is True


def _live_solidify_targets_slots(
    ob: bpy.types.Object,
    slot_indices: set[int],
    n_slots: int,
    no_modifiers: bool,
) -> bool:
    """Return True if an active flipped-normal Solidify modifier can generate faces in `slot_indices`."""
    if no_modifiers or not slot_indices:
        return False
    for md in ob.modifiers:
        if md.type != "SOLIDIFY" or not md.show_viewport or not md.use_flip_normals:
            continue
        off = int(getattr(md, "material_offset", 0))
        if off == 0:
            continue
        # Solidify offsets each base polygon's material index by `off`, clamped to [0, n_slots - 1].
        reachable = {min(max(base_i + off, 0), max(n_slots - 1, 0)) for base_i in range(max(n_slots, 1))}
        if slot_indices <= reachable:
            return True
    return False


def _outline_face_flags(me: bpy.types.Mesh) -> list[bool] | None:
    """Read FACE-domain NPR_OutlineFace provenance attribute if present."""
    attr = me.attributes.get("NPR_OutlineFace")
    if attr is None or attr.domain != "FACE" or len(attr.data) != len(me.polygons):
        return None
    if attr.data_type == "BOOLEAN":
        buf = [False] * len(me.polygons)
        attr.data.foreach_get("value", buf)
        return [bool(v) for v in buf]
    if attr.data_type in ("INT", "INT8", "FLOAT"):
        buf = [0] * len(me.polygons)
        attr.data.foreach_get("value", buf)
        return [bool(v) for v in buf]
    return None


def _resolved_materials(ob: bpy.types.Object, me: bpy.types.Mesh) -> list[bpy.types.Material | None]:
    """Resolve effective material per polygon material_index (object overrides + mesh/GN materials)."""
    n = max(len(me.materials), len(ob.material_slots))
    out: list[bpy.types.Material | None] = []
    for i in range(n):
        mat = None
        if i < len(ob.material_slots) and ob.material_slots[i].link == "OBJECT":
            mat = ob.material_slots[i].material
        elif i < len(me.materials) and me.materials[i] is not None:
            mat = me.materials[i]
        elif i < len(ob.material_slots):
            mat = ob.material_slots[i].material
        out.append(mat)
    return out


def _match_socket(sockets, identifier: str, name: str):
    return (
        next((s for s in sockets if s.identifier == identifier), None)
        or next((s for s in sockets if s.name == name), None)
    )


def _trace_forward(
    nt,
    out_sock,
    sinks: set[tuple[str, str]],
    visited: set[tuple[tuple[int, ...], int, int, str]],
    group_stack: tuple[tuple[object, object], ...],
    active_trees: frozenset[int],
) -> None:
    """Trace downstream links per socket across ShaderNodeGroup boundaries (never all group outputs)."""
    call_path = tuple(grp_node.as_pointer() for _, grp_node in group_stack)
    key = (call_path, nt.as_pointer(), out_sock.node.as_pointer(), out_sock.identifier)
    if key in visited:
        return
    visited.add(key)

    for lk in out_sock.links:
        if getattr(lk, "is_muted", False) or not getattr(lk, "is_valid", True):
            continue
        node = lk.to_node
        in_sock = lk.to_socket
        if getattr(node, "mute", False):
            for il in getattr(node, "internal_links", ()):
                if il.from_socket == in_sock and il.to_socket is not None and il.to_socket.is_linked:
                    _trace_forward(nt, il.to_socket, sinks, visited, group_stack, active_trees)
            continue

        if node.type == "BSDF_PRINCIPLED":
            sinks.add(("BSDF_PRINCIPLED", in_sock.name))
            continue
        if node.type in DATA_NODES:
            sinks.add((node.type, in_sock.name))
            continue
        if node.type == "EMISSION":
            sinks.add(("EMISSION", in_sock.name))
            continue
        if node.type == "GROUP":
            inner_nt = getattr(node, "node_tree", None)
            if inner_nt is None:
                continue
            if inner_nt.name.startswith("glTF Material Output"):
                if in_sock.name == "Occlusion":
                    sinks.add(("GLTF_OUTPUT", "Occlusion"))
                continue
            inner_ptr = inner_nt.as_pointer()
            if inner_ptr in active_trees:
                continue
            next_stack = group_stack + ((nt, node),)
            next_active = active_trees | {inner_ptr}
            for gi in inner_nt.nodes:
                if gi.type == "GROUP_INPUT":
                    inner_out = _match_socket(gi.outputs, in_sock.identifier, in_sock.name)
                    if inner_out is not None and inner_out.is_linked:
                        _trace_forward(inner_nt, inner_out, sinks, visited, next_stack, next_active)
            continue
        if node.type == "GROUP_OUTPUT":
            if not group_stack:
                continue
            out_nodes = [n for n in nt.nodes if n.type == "GROUP_OUTPUT"]
            active_outs = [n for n in out_nodes if getattr(n, "is_active_output", False)] or out_nodes
            if node not in active_outs:
                continue
            outer_nt, outer_group = group_stack[-1]
            outer_out = _match_socket(outer_group.outputs, in_sock.identifier, in_sock.name)
            if outer_out is not None and outer_out.is_linked:
                next_active = active_trees - {nt.as_pointer()}
                _trace_forward(outer_nt, outer_out, sinks, visited, group_stack[:-1], next_active)
            continue

        for output in node.outputs:
            if output.is_linked:
                _trace_forward(nt, output, sinks, visited, group_stack, active_trees)


def _iter_image_nodes(nt, group_stack: tuple[tuple[object, object], ...], active_trees: frozenset[int]):
    """Yield (nt, tex_node, group_stack, active_trees) for top-level and nested ShaderNodeGroup image nodes."""
    if nt is None:
        return
    for node in nt.nodes:
        if getattr(node, "mute", False):
            continue
        if node.type == "TEX_IMAGE":
            yield nt, node, group_stack, active_trees
        elif node.type == "GROUP":
            inner_nt = getattr(node, "node_tree", None)
            if inner_nt is not None and inner_nt.as_pointer() not in active_trees:
                yield from _iter_image_nodes(
                    inner_nt,
                    group_stack + ((nt, node),),
                    active_trees | {inner_nt.as_pointer()},
                )


def _material_issues(
    ob_name: str,
    me: bpy.types.Mesh,
    mats: list[bpy.types.Material | None],
    checked_mats: set[str] | None = None,
) -> list[tuple[bool, str]]:
    issues: list[tuple[bool, str]] = []
    if not me.polygons:
        return issues

    mat_idx = [0] * len(me.polygons)
    me.polygons.foreach_get("material_index", mat_idx)
    used = set(mat_idx)
    bad = sorted(i for i in used if i >= len(mats) or mats[i] is None)
    if bad or not mats:
        issues.append((True, f"{ob_name}: faces reference empty/missing material slot(s) {bad or [0]}"))
    unused = [mats[i].name if mats[i] is not None else str(i) for i in range(len(mats)) if i not in used]
    if unused:
        issues.append((False, f"{ob_name}: unused material slot(s) {unused} (extra draw calls)"))

    for i in sorted(used):
        mat = mats[i] if i < len(mats) else None
        if mat is None or not mat.node_tree:
            continue
        if checked_mats is not None:
            if mat.name in checked_mats:
                continue
            checked_mats.add(mat.name)

        seen_missing_nodes: set[tuple[int, int]] = set()
        img_reach: dict[bpy.types.Image, set[tuple[str, str]]] = defaultdict(set)
        root_nt = mat.node_tree
        for cur_nt, node, g_stack, act_trees in _iter_image_nodes(root_nt, (), frozenset({root_nt.as_pointer()})):
            node_id = (cur_nt.as_pointer(), node.as_pointer())
            img = node.image
            if img is None:
                if node_id not in seen_missing_nodes and (
                    node.outputs["Color"].is_linked or node.outputs["Alpha"].is_linked
                ):
                    seen_missing_nodes.add(node_id)
                    issues.append((False, f"{mat.name}: image node {node.name!r} has no image assigned"))
                continue
            if node_id not in seen_missing_nodes:
                seen_missing_nodes.add(node_id)
                if img.source == "FILE" and not img.packed_file and not os.path.exists(bpy.path.abspath(img.filepath)):
                    issues.append((True, f"{mat.name}: missing texture file {img.filepath!r}"))
            if node.outputs["Color"].is_linked:
                visited: set[tuple[tuple[int, ...], int, int, str]] = set()
                _trace_forward(cur_nt, node.outputs["Color"], img_reach[img], visited, g_stack, act_trees)

        for img, reach in sorted(img_reach.items(), key=lambda kv: kv[0].name):
            data_use = sorted(
                {s for t, s in reach if t == "BSDF_PRINCIPLED" and s in DATA_INPUTS}
                | {s for t, s in reach if t == "GLTF_OUTPUT" and s == "Occlusion"}
                | {t.lower() for t, _ in reach if t in DATA_NODES}
            )
            if data_use and not img.colorspace_settings.is_data:
                issues.append((
                    True,
                    f"{mat.name}: {img.name} drives {data_use} but colorspace is "
                    f"{img.colorspace_settings.name!r} (must be Non-Color)",
                ))
            color_only = (
                ("BSDF_PRINCIPLED", "Base Color") in reach
                or ("BSDF_PRINCIPLED", "Emission Color") in reach
                or ("EMISSION", "Color") in reach
            )
            if img.colorspace_settings.is_data and not data_use and color_only:
                issues.append((False, f"{mat.name}: {img.name} is Non-Color but drives Base Color"))
    return issues


def _bmesh_from_mesh_world(me: bpy.types.Mesh, matrix_world) -> bmesh.types.BMesh:
    bm = bmesh.new()
    bm.from_mesh(me)
    bm.transform(matrix_world)
    if matrix_world.determinant() < 0:
        bmesh.ops.reverse_faces(bm, faces=bm.faces[:])
    bm.verts.ensure_lookup_table()
    bm.faces.ensure_lookup_table()
    return bm


def _islands(bm: bmesh.types.BMesh) -> list[int]:
    parent = list(range(len(bm.verts)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for edge in bm.edges:
        a, b = find(edge.verts[0].index), find(edge.verts[1].index)
        if a != b:
            parent[a] = b
    roots = [find(i) for i in range(len(bm.verts))]
    remap = {r: n for n, r in enumerate(dict.fromkeys(roots))}
    return [remap[r] for r in roots]


def _point_in_tri(p: Vector, a: Vector, b: Vector, c: Vector, n: Vector) -> bool:
    for u, v in ((a, b), (b, c), (c, a)):
        if (v - u).cross(p - u).dot(n) < -1e-9:
            return False
    return True


def _clip_ccw_tri_intersection_area(
    t1: tuple[tuple[float, float], tuple[float, float], tuple[float, float]],
    t2: tuple[tuple[float, float], tuple[float, float], tuple[float, float]],
) -> float:
    """Exact 2D intersection area of two CCW-wound UV triangles via Sutherland-Hodgman clipping.

    Triangles sharing only a 1D edge or 0D vertex on opposite sides return 0.0 without false positives.
    """
    # Fast shared-edge / shared-vertex topological separation check.
    shared1: list[int] = []
    shared2: list[int] = []
    for i1, (x1, y1) in enumerate(t1):
        for i2, (x2, y2) in enumerate(t2):
            if i2 not in shared2 and abs(x1 - x2) <= 1e-7 and abs(y1 - y2) <= 1e-7:
                shared1.append(i1)
                shared2.append(i2)
                break
    if len(shared1) == 2:
        u0 = t1[shared1[0]]
        u1 = t1[shared1[1]]
        ex, ey = u1[0] - u0[0], u1[1] - u0[1]
        if ex * ex + ey * ey > 1e-16:
            w1 = t1[3 - shared1[0] - shared1[1]]
            w2 = t2[3 - shared2[0] - shared2[1]]
            s1 = ex * (w1[1] - u0[1]) - ey * (w1[0] - u0[0])
            s2 = ex * (w2[1] - u0[1]) - ey * (w2[0] - u0[0])
            if s1 * s2 <= 0.0:
                return 0.0

    poly: list[tuple[float, float]] = list(t1)
    eps_clip = -1e-13
    for k in range(3):
        ax, ay = t2[k]
        bx_p, by_p = t2[(k + 1) % 3]
        ex, ey = bx_p - ax, by_p - ay
        if not poly:
            return 0.0
        out: list[tuple[float, float]] = []
        px, py = poly[-1]
        d_prev = ex * (py - ay) - ey * (px - ax)
        for cx, cy in poly:
            d_cur = ex * (cy - ay) - ey * (cx - ax)
            if d_cur >= eps_clip:
                if d_prev < eps_clip:
                    denom = d_prev - d_cur
                    t = d_prev / denom if abs(denom) > 1e-20 else 0.0
                    out.append((px + t * (cx - px), py + t * (cy - py)))
                out.append((cx, cy))
            elif d_prev >= eps_clip:
                denom = d_prev - d_cur
                t = d_prev / denom if abs(denom) > 1e-20 else 0.0
                out.append((px + t * (cx - px), py + t * (cy - py)))
            px, py = cx, cy
            d_prev = d_cur
        poly = out

    if len(poly) < 3:
        return 0.0
    area2 = 0.0
    px, py = poly[-1]
    for cx, cy in poly:
        area2 += px * cy - cx * py
        px, py = cx, cy
    return 0.5 * abs(area2)


def _uv_islands_collide(uv_layer, active_faces: list[bmesh.types.BMFace]) -> bool:
    """Return True if two distinct UV islands have overlapping 2D AABBs (or <=1 island exists)."""
    n_f = len(active_faces)
    if n_f <= 1:
        return False
    parent = list(range(n_f))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    corner_owner: dict[tuple[int, int, int], int] = {}
    f_bounds: list[tuple[float, float, float, float]] = []
    for fi, f in enumerate(active_faces):
        xs = [lp[uv_layer].uv.x for lp in f.loops]
        ys = [lp[uv_layer].uv.y for lp in f.loops]
        f_bounds.append((min(xs), max(xs), min(ys), max(ys)))
        for lp in f.loops:
            uv = lp[uv_layer].uv
            key = (lp.vert.index, int(round(uv.x * 1e5)), int(round(uv.y * 1e5)))
            prev = corner_owner.get(key)
            if prev is None:
                corner_owner[key] = fi
            else:
                ra, rb = find(prev), find(fi)
                if ra != rb:
                    parent[ra] = rb

    isl_bounds: dict[int, list[float]] = {}
    for fi, (x0, x1, y0, y1) in enumerate(f_bounds):
        r = find(fi)
        b = isl_bounds.get(r)
        if b is None:
            isl_bounds[r] = [x0, x1, y0, y1]
        else:
            if x0 < b[0]:
                b[0] = x0
            if x1 > b[1]:
                b[1] = x1
            if y0 < b[2]:
                b[2] = y0
            if y1 > b[3]:
                b[3] = y1

    boxes = list(isl_bounds.values())
    boxes.sort(key=lambda b: b[0])
    for i, a in enumerate(boxes):
        ax1 = a[1]
        for j in range(i + 1, len(boxes)):
            b = boxes[j]
            if b[0] >= ax1 - 1e-9:
                break
            if a[3] > b[2] + 1e-9 and b[3] > a[2] + 1e-9:
                return True
    return False


def _exact_uv_overlaps(
    uv_layer,
    active_faces: list[bmesh.types.BMFace],
    pos_area_eps: float = 1e-10,
) -> tuple[int, float, float]:
    """2D spatial-hash + Sutherland-Hodgman exact triangle-triangle UV overlap detector.

    Returns (overlap_tri_pairs, overlap_uv_area, total_uv_area). Any positive intersection area > 1e-10
    is caught regardless of raster grid resolution, while edge/vertex-touching neighbors return 0.
    """
    # Each entry: (face_index, ccw_tri, min_x, max_x, min_y, max_y)
    tris_2d: list[tuple[int, tuple[tuple[float, float], tuple[float, float], tuple[float, float]], float, float, float, float]] = []
    spans: list[float] = []
    total_area = 0.0

    for f in active_faces:
        pts = [(float(lp[uv_layer].uv.x), float(lp[uv_layer].uv.y)) for lp in f.loops]
        n_pts = len(pts)
        if n_pts < 3:
            continue
        if n_pts == 3:
            tri_idx_list = [(0, 1, 2)]
        else:
            tri_idx_list = tessellate_polygon([[Vector((p[0], p[1], 0.0)) for p in pts]])
            if not tri_idx_list:
                tri_idx_list = [(0, k, k + 1) for k in range(1, n_pts - 1)]
        for i0, i1, i2 in tri_idx_list:
            a, b, c = pts[i0], pts[i1], pts[i2]
            area2 = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
            if abs(area2) <= 1e-12:
                continue
            tri_area = 0.5 * abs(area2)
            total_area += tri_area
            ccw = (a, b, c) if area2 > 0.0 else (a, c, b)
            x0 = min(a[0], b[0], c[0])
            x1 = max(a[0], b[0], c[0])
            y0 = min(a[1], b[1], c[1])
            y1 = max(a[1], b[1], c[1])
            spans.append(max(x1 - x0, y1 - y0))
            tris_2d.append((f.index, ccw, x0, x1, y0, y1))

    if len(tris_2d) < 2:
        return 0, 0.0, total_area

    med_span = float(np.median(spans)) if spans else (1.0 / 64.0)
    cell = min(max(med_span * 2.0, 1.0 / 512.0), 1.0 / 8.0)
    inv_cell = 1.0 / cell

    buckets: dict[tuple[int, int], list[int]] = defaultdict(list)
    overlap_pairs = 0
    overlap_area = 0.0
    tested_pairs: set[tuple[int, int]] = set()
    max_pair_checks = 400000
    pair_checks = 0

    for ti, (f_idx, ccw_i, x0, x1, y0, y1) in enumerate(tris_2d):
        cx0 = int(math.floor(x0 * inv_cell))
        cx1 = int(math.floor(x1 * inv_cell))
        cy0 = int(math.floor(y0 * inv_cell))
        cy1 = int(math.floor(y1 * inv_cell))
        # Clamp extreme OOB triangles so degenerate huge spans don't explode cell counts.
        if (cx1 - cx0 + 1) * (cy1 - cy0 + 1) > 256:
            cx1 = min(cx1, cx0 + 15)
            cy1 = min(cy1, cy0 + 15)

        candidates: set[int] = set()
        for gx in range(cx0, cx1 + 1):
            for gy in range(cy0, cy1 + 1):
                bucket = buckets[(gx, gy)]
                if bucket:
                    candidates.update(bucket)
                bucket.append(ti)

        for tj in candidates:
            f_j, ccw_j, jx0, jx1, jy0, jy1 = tris_2d[tj]
            if f_j == f_idx:
                continue
            if x1 <= jx0 + 1e-11 or jx1 <= x0 + 1e-11 or y1 <= jy0 + 1e-11 or jy1 <= y0 + 1e-11:
                continue
            pk = (tj, ti)
            if pk in tested_pairs:
                continue
            tested_pairs.add(pk)
            pair_checks += 1
            inter = _clip_ccw_tri_intersection_area(ccw_i, ccw_j)
            if inter > pos_area_eps:
                overlap_pairs += 1
                overlap_area += inter
            if pair_checks >= max_pair_checks:
                return overlap_pairs, overlap_area, total_area

    return overlap_pairs, overlap_area, total_area


def _eval_uv_layer(
    bm: bmesh.types.BMesh,
    uv_layer,
    active_faces: list[bmesh.types.BMFace],
    run_exact: bool = False,
) -> dict[str, int | float]:
    grid = 256
    owner = np.full((grid, grid), -1, dtype=np.int64)
    overlap_mask = np.zeros((grid, grid), dtype=bool)
    oob = total = zero = 0
    step = max(1, len(active_faces) // 100000)

    for f in active_faces[::step]:
        pts = [loop[uv_layer].uv.copy() for loop in f.loops]
        for pt in pts:
            total += 1
            if pt.x < -1e-4 or pt.y < -1e-4 or pt.x > 1.0001 or pt.y > 1.0001:
                oob += 1
        area2 = sum(
            pts[i].x * pts[(i + 1) % len(pts)].y - pts[(i + 1) % len(pts)].x * pts[i].y
            for i in range(len(pts))
        )
        if abs(area2) < 1e-12:
            zero += 1
            continue
        xs, ys = [pt.x for pt in pts], [pt.y for pt in pts]
        x0, x1 = max(0, int(min(xs) * grid)), min(grid, int(max(xs) * grid) + 1)
        y0, y1 = max(0, int(min(ys) * grid)), min(grid, int(max(ys) * grid) + 1)
        if x0 >= x1 or y0 >= y1:
            continue
        cx, cy = np.meshgrid(
            (np.arange(x0, x1) + 0.5) / grid,
            (np.arange(y0, y1) + 0.5) / grid,
            indexing="ij",
        )
        inside = np.zeros(cx.shape, dtype=bool)
        for i in range(1, len(pts) - 1):
            tri = (pts[0], pts[i], pts[i + 1])
            edges = [
                (tri[(k + 1) % 3].x - tri[k].x) * (cy - tri[k].y)
                - (tri[(k + 1) % 3].y - tri[k].y) * (cx - tri[k].x)
                for k in range(3)
            ]
            inside |= ((edges[0] >= 0) & (edges[1] >= 0) & (edges[2] >= 0)) | (
                (edges[0] <= 0) & (edges[1] <= 0) & (edges[2] <= 0)
            )
        win = owner[x0:x1, y0:y1]
        ov = overlap_mask[x0:x1, y0:y1]
        ov |= inside & (win >= 0) & (win != f.index)
        win[inside & (win < 0)] = f.index

    used = int((owner >= 0).sum())
    overlap = int(overlap_mask.sum())
    raster_ov_pct = round(100.0 * overlap / max(used, 1), 2)
    res: dict[str, int | float] = {
        "oob_pct": round(100.0 * oob / max(total, 1), 2),
        "zero_area": zero,
        "overlap_pct": raster_ov_pct,
        "coverage_pct": round(100.0 * used / (grid * grid), 1),
    }

    if run_exact and len(active_faces) <= 100000:
        ov_pairs, ov_area, tot_area = _exact_uv_overlaps(uv_layer, active_faces, pos_area_eps=1e-10)
        res["overlap_pairs"] = ov_pairs
        res["overlap_area"] = round(ov_area, 10)
        if ov_pairs > 0:
            exact_pct = 100.0 * ov_area / max(tot_area, 1e-12)
            res["overlap_pct"] = max(raster_ov_pct, round(max(exact_pct, 1e-4), 6))
    return res


def _sharp_edges_without_uv_split(
    bm: bmesh.types.BMesh,
    uv_layer,
    skip_faces: list[bool] | None,
) -> int:
    """Count non-coplanar sharp edges (not edge.smooth) whose UVs remain welded without a UV seam."""
    unsplit = 0
    for e in bm.edges:
        if e.seam or e.smooth or len(e.link_faces) != 2:
            continue
        f0, f1 = e.link_faces[0], e.link_faces[1]
        if skip_faces is not None and (skip_faces[f0.index] or skip_faces[f1.index]):
            continue
        if e.calc_face_angle(0.0) <= 1e-3:
            continue
        l0 = next((lp for lp in e.link_loops if lp.face == f0), None)
        l1 = next((lp for lp in e.link_loops if lp.face == f1), None)
        if l0 is None or l1 is None:
            continue
        v0, v1 = e.verts[0], e.verts[1]
        uv0_a = l0[uv_layer].uv if l0.vert == v0 else l0.link_loop_next[uv_layer].uv
        uv0_b = l0.link_loop_next[uv_layer].uv if l0.vert == v0 else l0[uv_layer].uv
        uv1_a = l1[uv_layer].uv if l1.vert == v0 else l1.link_loop_next[uv_layer].uv
        uv1_b = l1.link_loop_next[uv_layer].uv if l1.vert == v0 else l1[uv_layer].uv
        if (uv0_a - uv1_a).length <= 1e-5 and (uv0_b - uv1_b).length <= 1e-5:
            unsplit += 1
    return unsplit


def _uv_stats(
    me: bpy.types.Mesh,
    skip_faces: list[bool] | None = None,
    check_sharp: bool = True,
    strict_uv0: bool = False,
) -> dict[str, int | float]:
    if not me.uv_layers:
        return {"uv_maps": 0}

    bm = bmesh.new()
    try:
        bm.from_mesh(me)
        bm.faces.ensure_lookup_table()
        uv_layer = bm.loops.layers.uv.active
        if uv_layer is None:
            return {"uv_maps": len(me.uv_layers)}

        active_faces = [
            f for f in bm.faces
            if not (skip_faces is not None and f.index < len(skip_faces) and skip_faces[f.index])
        ]
        if not active_faces:
            active_faces = list(bm.faces)

        exact_main = strict_uv0 or (
            len(active_faces) <= 50000 and _uv_islands_collide(uv_layer, active_faces)
        )
        main = _eval_uv_layer(bm, uv_layer, active_faces, run_exact=exact_main)
        out: dict[str, int | float] = {
            "uv_maps": len(me.uv_layers),
            "uv_oob_pct": main["oob_pct"],
            "uv_zero_area_faces": main["zero_area"],
            "uv_overlap_pct": main["overlap_pct"],
            "uv_coverage_pct": main["coverage_pct"],
        }
        if "overlap_pairs" in main:
            out["uv_overlap_pairs"] = main["overlap_pairs"]
            out["uv_overlap_area"] = main["overlap_area"]
        if check_sharp:
            out["sharp_edges_without_seam"] = _sharp_edges_without_uv_split(bm, uv_layer, skip_faces)

        if "UVMap_Lightmap" in bm.loops.layers.uv:
            lm_stats = _eval_uv_layer(
                bm,
                bm.loops.layers.uv["UVMap_Lightmap"],
                active_faces,
                run_exact=True,
            )
            out["lightmap_uv_oob_pct"] = lm_stats["oob_pct"]
            out["lightmap_uv_overlap_pct"] = lm_stats["overlap_pct"]
            out["lightmap_uv_zero_area_faces"] = lm_stats["zero_area"]
            if "overlap_pairs" in lm_stats:
                out["lightmap_uv_overlap_pairs"] = lm_stats["overlap_pairs"]
                out["lightmap_uv_overlap_area"] = lm_stats["overlap_area"]
        return out
    finally:
        bm.free()


def _world_rot_deg(mw: Matrix) -> float:
    """Extract world rotation angle in degrees without negative-scale reflection false positives."""
    m3 = mw.to_3x3()
    cols = [m3.col[0].copy(), m3.col[1].copy(), m3.col[2].copy()]
    lens = [c.length for c in cols]
    if any(ln <= 1e-9 for ln in lens):
        return 0.0
    for i in range(3):
        cols[i] /= lens[i]
    rot_m = Matrix((
        (cols[0].x, cols[1].x, cols[2].x),
        (cols[0].y, cols[1].y, cols[2].y),
        (cols[0].z, cols[1].z, cols[2].z),
    ))
    if rot_m.determinant() < 0.0:
        # Factor single-axis reflection out of column 0 so unrotated negative-X mirror stays 0 deg.
        rot_m.col[0] *= -1.0
    return math.degrees(rot_m.to_quaternion().angle)


def _collect_affecting_armatures(obs: list[bpy.types.Object]) -> list[bpy.types.Armature]:
    seen: set[int] = set()
    arms: list[bpy.types.Armature] = []
    for ob in obs:
        for md in ob.modifiers:
            if md.type == "ARMATURE" and md.object is not None and md.object.type == "ARMATURE":
                ad = md.object.data
                if ad.as_pointer() not in seen:
                    seen.add(ad.as_pointer())
                    arms.append(ad)
        p = ob.parent
        while p is not None:
            if p.type == "ARMATURE" and p.data is not None and p.data.as_pointer() not in seen:
                seen.add(p.data.as_pointer())
                arms.append(p.data)
            p = p.parent
    return arms


def _result(profile, evaluated, errors, warnings, per, total_tris, min_z, tol, zf, floating, contact, enclosed=()):
    ground = None if min_z == math.inf else round(min_z, 4)
    if ground is not None and profile not in ("cards", "collider") and abs(ground) > max(tol, 1e-3):
        warnings.append(f"asset lowest point z={ground} (not resting on ground plane z=0)")
    return {
        "ok": True,
        "pass": not errors,
        "complete": True,
        "profile": profile,
        "evaluated": evaluated,
        "total_tris": total_tris,
        "errors": errors,
        "warnings": warnings,
        "ground_z": ground,
        "zfighting": zf,
        "floating": floating,
        "back_to_back": contact,
        "enclosed": list(enclosed),
        "objects": per,
    }


def _connected_islands(verts, tris, info, candidates, anchor, tol):
    """Join real contacts, not just islands with any neighbour. Decals are not structural links."""
    parents = {g: g for g in candidates}
    def root(g):
        while parents[g] != g:
            parents[g] = parents[parents[g]]
            g = parents[g]
        return g

    trees = {}
    def tree(g):
        if g not in trees:
            idx = info[g]["verts"]
            local = {vi: i for i, vi in enumerate(idx)}
            faces = [tuple(local[v] for v in tris[ti]) for ti in info[g]["tris"]]
            trees[g] = BVHTree.FromPolygons([verts[i] for i in idx], faces, all_triangles=True)
        return trees[g]

    def near(g, other):
        idx = info[g]["verts"]
        target = tree(other)
        return any(target.find_nearest(verts[i], tol)[0] is not None for i in idx[::max(1, len(idx) // 400)])

    # Sweep along the axis with the greatest spread relative to box width.
    bounds = [(info[g]["lo"], info[g]["hi"]) for g in candidates]
    def spread(k):
        extent = max(hi[k] for _, hi in bounds) - min(lo[k] for lo, _ in bounds)
        width = sum(hi[k] - lo[k] for lo, hi in bounds) + len(bounds) * tol
        return extent / max(width, 1e-30)
    axis = max(range(3), key=spread) if len(bounds) > 1 and tol >= 0 else 0
    other_axes = tuple(k for k in range(3) if k != axis)
    ordered = sorted(candidates, key=lambda g: info[g]["lo"][axis])
    for i, a in enumerate(ordered):
        if not info[a]["tris"]:
            continue
        for j in range(i + 1, len(ordered)):
            b = ordered[j]
            if info[b]["lo"][axis] > info[a]["hi"][axis] + tol:
                break
            if root(a) == root(b) or not info[b]["tris"] or any(
                info[b]["lo"][k] > info[a]["hi"][k] + tol or info[a]["lo"][k] > info[b]["hi"][k] + tol
                for k in other_axes
            ):
                continue
            if near(a, b) or near(b, a) or tree(a).overlap(tree(b)):
                parents[root(b)] = root(a)
    return {g for g in candidates if root(g) == root(anchor)}


def _island_max_concavity(
    bm_verts: bmesh.types.BMVertSeq,
    idx_list: list[int],
    poly_faces: list[bmesh.types.BMFace],
    tri_planes: list[tuple[Vector, Vector]],
    inside_out: bool,
) -> float:
    """Return max signed protrusion max_{v, f} (v - face_center) . outward_normal across hull faces.

    A strictly convex polytope satisfies (v - face_center) . face_normal <= 1e-4 for every vertex `v`
    against every face of the same hull. Any concave notch or reflex crease yields protrusion >> 1e-4.
    """
    if len(idx_list) < 4:
        return 0.0
    v_arr = np.array([(bm_verts[i].co.x, bm_verts[i].co.y, bm_verts[i].co.z) for i in idx_list], dtype=np.float64)
    sign = -1.0 if inside_out else 1.0
    centers: list[tuple[float, float, float]] = []
    normals: list[tuple[float, float, float]] = []
    for f in poly_faces:
        if f.calc_area() < 1e-10 or f.normal.length < 0.5:
            continue
        fc = f.calc_center_median()
        fn = f.normal * sign
        centers.append((fc.x, fc.y, fc.z))
        normals.append((fn.x, fn.y, fn.z))
    for tc, tn in tri_planes:
        if tn.length < 0.5:
            continue
        fn = tn * sign
        centers.append((tc.x, tc.y, tc.z))
        normals.append((fn.x, fn.y, fn.z))
    if not centers:
        return 0.0
    c_arr = np.array(centers, dtype=np.float64)
    n_arr = np.array(normals, dtype=np.float64)
    offsets = np.sum(c_arr * n_arr, axis=1)
    dots = v_arr @ n_arr.T - offsets[None, :]
    return max(0.0, float(np.max(dots)))


def run(
    objects=None,
    profile="game",
    eps=0.001,
    tol=0.002,
    no_modifiers=False,
    base_mesh=False,
    max_tris=300000,
    tri_limit=None,
    max_hull_verts=255,
    prefix=None,
    uv=True,
    no_uv=False,
    allow_floating=False,
):
    bx.object_mode()
    no_modifiers = bool(no_modifiers or base_mesh)
    uv = bool(uv and not no_uv)
    max_hull_verts = int(max_hull_verts)
    if max_hull_verts < 4:
        raise ValueError(f"--max-hull-verts must be >= 4, got {max_hull_verts}")
    bpy.context.view_layer.update()
    if profile not in PROFILES:
        raise ValueError(f"unknown profile {profile!r}; choose from {list(PROFILES)}")
    sev = PROFILES[profile]
    eff_tri_limit = tri_limit if tri_limit is not None else DEFAULT_TRI_LIMITS.get(profile)

    obs = [o for o in bx.objects(objects, types=("MESH",)) if o.type == "MESH"]
    if not obs:
        raise ValueError("no mesh objects to check")

    errors: list[str] = []
    warnings: list[str] = []
    per: dict[str, dict] = {}
    checked_mats: set[str] = set()

    # Force armatures affecting target meshes to temporary REST pose during static QA evaluation.
    saved_arm_poses: list[tuple[bpy.types.Armature, str]] = []
    if not no_modifiers:
        for arm_data in _collect_affecting_armatures(obs):
            if arm_data.pose_position != "REST":
                saved_arm_poses.append((arm_data, arm_data.pose_position))
                arm_data.pose_position = "REST"
        if saved_arm_poses:
            bpy.context.view_layer.update()

    try:
        depsgraph = bpy.context.evaluated_depsgraph_get() if not no_modifiers else None

        def flag(key: str, msg: str) -> None:
            level = sev.get(key)
            if level == "e":
                errors.append(msg)
            elif level == "w":
                warnings.append(msg)

        verts: list[Vector] = []
        tris: list[tuple[int, int, int]] = []
        tri_meta: list[tuple[int, int, Vector]] = []
        island_info: dict[int, dict] = {}
        decal_candidates: set[int] = set()
        gid_base = 0
        min_z = math.inf
        decal_only_min_z = math.inf
        total_asset_tris = 0

        for oi, ob in enumerate(obs):
            eval_ob = ob.evaluated_get(depsgraph) if depsgraph is not None else ob
            me = (
                eval_ob.to_mesh(preserve_all_data_layers=True, depsgraph=depsgraph)
                if depsgraph is not None
                else ob.data
            )
            try:
                resolved_mats = _resolved_materials(eval_ob, me)
                outline_flags = _outline_face_flags(me)
                mw = eval_ob.matrix_world if depsgraph is not None else ob.matrix_world
                bm = _bmesh_from_mesh_world(me, mw)
                verified_outline_face: list[bool] | None = None
                try:
                    m: dict[str, object] = {}
                    isl = _islands(bm)
                    n_isl = max(isl) + 1 if isl else 0
                    base_v = len(verts)
                    verts.extend(v.co.copy() for v in bm.verts)

                    ecount = Counter(len(e.link_faces) for e in bm.edges)
                    m["verts"] = len(bm.verts)
                    m["faces"] = len(bm.faces)
                    m["tris"] = sum(len(f.verts) - 2 for f in bm.faces)
                    total_asset_tris += int(m["tris"])
                    m["ngons"] = sum(1 for f in bm.faces if len(f.verts) > 4)
                    m["boundary_edges"] = ecount.get(1, 0)
                    m["nonmanifold_edges"] = sum(c for k, c in ecount.items() if k > 2)
                    m["wire_edges"] = ecount.get(0, 0)
                    m["loose_verts"] = sum(1 for v in bm.verts if not v.link_edges)
                    m["degenerate_faces"] = sum(1 for f in bm.faces if f.calc_area() < 1e-10)
                    m["zero_length_edges"] = sum(1 for e in bm.edges if e.calc_length() < 1e-7)

                    directed = Counter((l.vert.index, l.link_loop_next.vert.index) for f in bm.faces for l in f.loops)
                    m["inconsistent_normals_edges"] = sum(1 for c in directed.values() if c > 1)

                    kd = KDTree(len(bm.verts))
                    for v in bm.verts:
                        kd.insert(v.co, v.index)
                    kd.balance()
                    m["duplicate_verts"] = sum(1 for v in bm.verts if len(kd.find_range(v.co, 1e-5)) > 1) // 2
                    m["islands"] = n_isl

                    vol: dict[int, float] = defaultdict(float)
                    closed: dict[int, bool] = defaultdict(lambda: True)
                    island_mat_indices: dict[int, set[int]] = defaultdict(set)
                    island_faces_map: dict[int, list[bmesh.types.BMFace]] = defaultdict(list)
                    island_tri_planes: dict[int, list[tuple[Vector, Vector]]] = defaultdict(list)
                    island_outline_tagged: dict[int, bool] = defaultdict(lambda: outline_flags is not None)
                    for edge in bm.edges:
                        if len(edge.link_faces) != 2:
                            closed[isl[edge.verts[0].index]] = False
                    for f in bm.faces:
                        g = isl[f.verts[0].index]
                        if profile == "collider":
                            island_faces_map[g].append(f)
                        island_mat_indices[g].add(f.material_index)
                        if outline_flags is not None and not outline_flags[f.index]:
                            island_outline_tagged[g] = False

                    bm_t = bm.copy()
                    tri_candidates: list[tuple[int, tuple[int, int, int], Vector]] = []
                    try:
                        bmesh.ops.triangulate(bm_t, faces=bm_t.faces[:])
                        bm_t.verts.ensure_lookup_table()
                        ref: dict[int, Vector] = {}
                        for v in bm.verts:
                            if isl[v.index] not in ref:
                                ref[isl[v.index]] = v.co.copy()
                        for f in bm_t.faces:
                            g = isl[f.verts[0].index]
                            origin = ref[g]
                            a, b, c = (v.co - origin for v in f.verts)
                            vol[g] += a.dot(b.cross(c)) / 6.0
                            if profile == "collider" and f.calc_area() >= 1e-10:
                                island_tri_planes[g].append((f.calc_center_median(), f.normal.copy()))
                            tri_candidates.append((
                                g,
                                tuple(base_v + v.index for v in f.verts),
                                f.normal.copy(),
                            ))
                    finally:
                        bm_t.free()

                    inside_out = 0
                    verified_outline_islands: set[int] = set()
                    for g in range(n_isl):
                        slot_set = island_mat_indices[g]
                        g_mats = [
                            resolved_mats[mi] if mi < len(resolved_mats) else None
                            for mi in slot_set
                        ]
                        has_mat_provenance = bool(g_mats) and all(_is_tagged_outline_material(mt) for mt in g_mats)
                        has_live_solidify = (
                            _live_solidify_targets_slots(ob, slot_set, len(resolved_mats), no_modifiers)
                            and (not closed[g] or vol[g] < -1e-9)
                        )
                        has_geom_provenance = island_outline_tagged[g] or has_live_solidify
                        if has_mat_provenance and has_geom_provenance:
                            unculled = [mt.name for mt in g_mats if mt is not None and not mt.use_backface_culling]
                            if not unculled:
                                verified_outline_islands.add(g)
                                continue
                            errors.append(
                                f"{ob.name}: outline hull material(s) {unculled} have backface culling OFF (must be ON)"
                            )
                        if closed[g] and vol[g] < -1e-9:
                            inside_out += 1

                    m["inside_out_islands"] = inside_out
                    if verified_outline_islands:
                        m["verified_outline_islands"] = len(verified_outline_islands)
                        verified_outline_face = [
                            isl[f.verts[0].index] in verified_outline_islands for f in bm.faces
                        ]
                    elif outline_flags is not None and any(outline_flags):
                        verified_outline_face = [
                            bool(
                                outline_flags[f.index]
                                and f.material_index < len(resolved_mats)
                                and _is_tagged_outline_material(resolved_mats[f.material_index])
                                and resolved_mats[f.material_index].use_backface_culling
                            )
                            for f in bm.faces
                        ]

                    has_decal_owner = ob.get("decal_owner") is not None and bool(ob.get("decal_owner"))
                    is_named_decal = (
                        ob.name.startswith("SM_Decal_")
                        and int(m["boundary_edges"]) > 0
                        and bool(me.has_custom_normals)
                    )
                    is_decal_cand = profile != "collider" and (has_decal_owner or is_named_decal)
                    if is_decal_cand:
                        decal_candidates.add(oi)
                        if has_decal_owner and not bool(me.has_custom_normals):
                            warnings.append(
                                f"{ob.name}: decal_owner set without custom normals (transfer host normals for flush shading)"
                            )

                    # Ground Z ignores verified outline hulls (and wall-mounted decals when host meshes exist).
                    if bm.verts:
                        non_outline_zs = [
                            v.co.z for i, v in enumerate(bm.verts)
                            if isl[i] not in verified_outline_islands
                        ]
                        zs = non_outline_zs if non_outline_zs else [v.co.z for v in bm.verts]
                        if is_decal_cand:
                            decal_only_min_z = min(decal_only_min_z, min(zs))
                        else:
                            min_z = min(min_z, min(zs))

                    for g, t_verts, t_norm in tri_candidates:
                        if g in verified_outline_islands:
                            continue
                        tris.append(t_verts)
                        tri_meta.append((oi, gid_base + g, t_norm))

                    groups: dict[int, list[int]] = defaultdict(list)
                    for idx_v, g in enumerate(isl):
                        if g not in verified_outline_islands:
                            groups[g].append(idx_v)
                    concave_islands = 0
                    max_concavity_m = 0.0
                    max_isl_verts = 0
                    for g, idx_list in groups.items():
                        pts = [bm.verts[i].co for i in idx_list]
                        lo = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
                        hi = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
                        island_info[gid_base + g] = {
                            "ob": ob.name,
                            "oi": oi,
                            "verts": [base_v + i for i in idx_list],
                            "center": (lo + hi) / 2.0,
                            "lo": lo, "hi": hi,
                            "size": (hi - lo).length,
                            "closed": closed[g],
                            "tris": [],
                        }
                        max_isl_verts = max(max_isl_verts, len(idx_list))
                        if profile == "collider":
                            if len(idx_list) > max_hull_verts:
                                flag(
                                    "hv",
                                    f"{ob.name}: convex hull island has {len(idx_list)} verts "
                                    f"(> max_hull_verts {max_hull_verts})",
                                )
                            elif max_hull_verts > 64 and len(idx_list) > 64:
                                warnings.append(
                                    f"{ob.name}: convex hull island has {len(idx_list)} verts "
                                    "(above a conservative 64-vertex budget; check the target cooker)"
                                )
                            protrusion = _island_max_concavity(
                                bm.verts,
                                idx_list,
                                island_faces_map[g],
                                island_tri_planes[g],
                                inside_out=bool(closed[g] and vol[g] < -1e-9),
                            )
                            max_concavity_m = max(max_concavity_m, protrusion)
                            if protrusion > 1e-4:
                                concave_islands += 1
                    if profile == "collider":
                        m["max_hull_verts"] = max_isl_verts
                        m["concave_islands"] = concave_islands
                        m["max_concavity_m"] = round(max_concavity_m, 6)
                        if concave_islands:
                            flag(
                                "cv",
                                f"{ob.name}: {concave_islands} non-convex collider hull(s) "
                                f"(max protrusion {max_concavity_m:.5f} m > 1e-4 m; decompose via make_colliders.py)",
                            )
                    gid_base += n_isl
                finally:
                    bm.free()

                # Naming
                if prefix and not ob.name.startswith(prefix):
                    warnings.append(f"{ob.name}: name lacks expected prefix {prefix!r}")
                elif DEFAULT_NAME_RE.match(ob.name):
                    warnings.append(f"{ob.name}: generic Blender primitive name (rename before export)")

                # Local & inherited world transforms
                scl = ob.scale
                _, _, w_sca = mw.decompose()
                w_rot = _world_rot_deg(mw)
                m["scale"] = bx.r(tuple(scl), 3)
                m["world_scale"] = bx.r(tuple(abs(x) for x in w_sca), 3)
                if any(abs(x - 1.0) > 1e-4 for x in scl):
                    flag("sc", f"{ob.name}: unapplied scale {m['scale']}")
                elif any(abs(abs(x) - 1.0) > 1e-4 for x in w_sca):
                    flag("sc", f"{ob.name}: inherited parent/world scale {m['world_scale']}")
                if scl.x * scl.y * scl.z < 0 or mw.determinant() < 0:
                    errors.append(f"{ob.name}: negative scale (flips face winding on export)")
                if w_rot > 0.05:
                    m["world_rot_deg"] = round(w_rot, 2)
                    if profile not in ("cards",):
                        warnings.append(
                            f"{ob.name}: unapplied/inherited world rotation ({m['world_rot_deg']} deg)"
                        )

                # Materials (checked on the same evaluated/base mesh as geometry)
                m["materials"] = len([mt for mt in resolved_mats if mt is not None])
                if sev.get("mt") is not None:
                    for is_err, msg in _material_issues(ob.name, me, resolved_mats, checked_mats):
                        if is_err:
                            flag("mt", msg)
                        else:
                            warnings.append(msg)

                # Deform weights (checked on evaluated mesh `me` by default, or base mesh under --base-mesh)
                arm_mod = next(
                    (md for md in ob.modifiers if md.type == "ARMATURE" and md.object and md.object.type == "ARMATURE"),
                    None,
                )
                if arm_mod is not None and sev.get("wt") is not None:
                    deform = {b.name for b in arm_mod.object.data.bones if b.use_deform}
                    vg_source = eval_ob.vertex_groups if depsgraph is not None else ob.vertex_groups
                    gidx = {g.index for g in vg_source if g.name in deform}
                    unweighted = over4 = 0
                    for v in me.vertices:
                        ws = [g for g in v.groups if g.group in gidx and g.weight > 1e-4]
                        unweighted += int(not ws)
                        over4 += int(len(ws) > 4)
                    m["unweighted_verts"] = unweighted
                    m["verts_over_4_influences"] = over4
                    if unweighted:
                        flag("wt", f"{ob.name}: {unweighted} verts with no deform weights")
                    if over4:
                        flag("wt", f"{ob.name}: {over4} verts with >4 bone influences")

                # UVs (checked on the same evaluated/base mesh as geometry, skipping verified outline shells)
                if uv and sev.get("uv") is not None:
                    check_sharp = profile not in ("cards", "collider")
                    m.update(
                        _uv_stats(
                            me,
                            skip_faces=verified_outline_face,
                            check_sharp=check_sharp,
                            strict_uv0=(profile == "strict"),
                        )
                    )
                    if m["uv_maps"] == 0:
                        flag("uv", f"{ob.name}: no UV map")
                    else:
                        if m.get("uv_zero_area_faces"):
                            flag("uv", f"{ob.name}: {m['uv_zero_area_faces']} zero-area UV faces")
                        if m.get("uv_oob_pct", 0) > 0:
                            flag("oob", f"{ob.name}: {m['uv_oob_pct']}% UVs outside [0, 1]")
                        if sev.get("ov") == "e":
                            if m.get("uv_overlap_pairs", 0) > 0 or m.get("uv_overlap_pct", 0) > 0:
                                flag(
                                    "ov",
                                    f"{ob.name}: {m.get('uv_overlap_pairs', 0)} overlapping UV triangle pair(s) "
                                    f"(~{m['uv_overlap_pct']}% overlap; strict profile requires 0 overlap)",
                                )
                        elif m.get("uv_overlap_pct", 0) > 5.0:
                            flag(
                                "ov",
                                f"{ob.name}: ~{m['uv_overlap_pct']}% UV overlap "
                                "(acceptable only for intentional mirrored/stacked UVs; breaks bakes)",
                            )
                        if m.get("sharp_edges_without_seam", 0) > 0:
                            warnings.append(
                                f"{ob.name}: {m['sharp_edges_without_seam']} sharp edge(s) lack UV seams "
                                "(causes normal-map seam artifacts if baked)"
                            )
                        if m.get("lightmap_uv_zero_area_faces", 0) > 0:
                            flag("uv", f"{ob.name}: UVMap_Lightmap has {m['lightmap_uv_zero_area_faces']} zero-area faces")
                        if m.get("lightmap_uv_oob_pct", 0) > 0:
                            flag("uv", f"{ob.name}: UVMap_Lightmap has {m['lightmap_uv_oob_pct']}% UVs outside [0, 1]")
                        if m.get("lightmap_uv_overlap_pairs", 0) > 0 or m.get("lightmap_uv_overlap_pct", 0) > 0:
                            flag(
                                "uv",
                                f"{ob.name}: UVMap_Lightmap has {m.get('lightmap_uv_overlap_pairs', 0)} overlapping "
                                f"UV triangle pair(s) (~{m['lightmap_uv_overlap_pct']}% UV overlap)",
                            )
            finally:
                if depsgraph is not None:
                    eval_ob.to_mesh_clear()

            if not m["faces"]:
                errors.append(f"{ob.name}: mesh has no faces")
            if m["inside_out_islands"]:
                flag("inv", f"{ob.name}: {m['inside_out_islands']} closed island(s) with inward-facing normals")
            if m["inconsistent_normals_edges"]:
                flag("inc", f"{ob.name}: {m['inconsistent_normals_edges']} edge(s) with inconsistent winding")
            if m["nonmanifold_edges"] or m["wire_edges"]:
                flag("nm", f"{ob.name}: non-manifold edges={m['nonmanifold_edges']} wire={m['wire_edges']}")
            if m["boundary_edges"]:
                flag("bd", f"{ob.name}: {m['boundary_edges']} open boundary edges")
            if m["degenerate_faces"] or m["zero_length_edges"]:
                flag("dg", f"{ob.name}: degenerate faces={m['degenerate_faces']} zero-len edges={m['zero_length_edges']}")
            if m["duplicate_verts"] or m["loose_verts"]:
                flag("dup", f"{ob.name}: duplicate verts={m['duplicate_verts']} loose verts={m['loose_verts']}")
            if m["ngons"]:
                flag("ng", f"{ob.name}: {m['ngons']} n-gon(s)")
            per[ob.name] = m

        if eff_tri_limit and total_asset_tris > eff_tri_limit:
            errors.append(f"asset total_tris {total_asset_tris} > {profile} limit {eff_tri_limit}")

        # Validate intentional floating mesh decals (0.3-2.5 mm host offset) before BVH z-fighting & floating gates.
        verified_decal_ois: set[int] = set()
        if decal_candidates:
            host_tri_indices = [ti for ti, (oi, _, _) in enumerate(tri_meta) if oi not in decal_candidates]
            if not host_tri_indices:
                # Decal inspected standalone without its host mesh: accept explicit decal provenance without ground_z error.
                for oi in sorted(decal_candidates):
                    verified_decal_ois.add(oi)
                    per[obs[oi].name]["verified_decal"] = True
            else:
                host_bvh = BVHTree.FromPolygons(verts, [tris[ti] for ti in host_tri_indices], epsilon=0.0)
                for oi in sorted(decal_candidates):
                    dec_tris = [ti for ti, (t_oi, _, _) in enumerate(tri_meta) if t_oi == oi]
                    dists: list[float] = []
                    aligned = 0
                    for ti in dec_tris:
                        a, b, c = (verts[i] for i in tris[ti])
                        cen = (a + b + c) / 3.0
                        loc, hn, _, dist = host_bvh.find_nearest(cen)
                        if loc is not None and dist is not None:
                            dists.append(float(dist))
                            if hn is not None and tri_meta[ti][2].dot(hn) >= 0.7:
                                aligned += 1
                    if dists:
                        med_d = float(np.median(dists))
                        min_d = float(min(dists))
                        per[obs[oi].name]["decal_offset_mm"] = round(med_d * 1000.0, 3)
                        if 0.00025 <= med_d <= 0.0026 and min_d >= 0.0002 and aligned >= max(1, len(dists) // 2):
                            verified_decal_ois.add(oi)
                            per[obs[oi].name]["verified_decal"] = True
                        elif med_d < 0.00025:
                            flag(
                                "zf",
                                f"{obs[oi].name}: mesh decal offset {med_d * 1000.0:.2f} mm < 0.30 mm "
                                "(coplanar z-fighting against host; target 0.3-2.5 mm)",
                            )

        if len(tris) > max_tris:
            warnings.append(f"{len(tris)} tris > max_tris {max_tris}: z-fighting and floating checks skipped")
            result = _result(profile, not no_modifiers, errors, warnings, per, total_asset_tris, min_z, tol, [], [], [])
            result.update({"pass": False, "complete": False, "skipped_checks": ["zfighting", "floating"]})
            return result

        if not tris:
            return _result(profile, not no_modifiers, errors, warnings, per, total_asset_tris, min_z, tol, [], [], [])

        bvh = BVHTree.FromPolygons(verts, tris, epsilon=0.0)
        tri_sets = [set(t) for t in tris]
        for ti, (_, g, _) in enumerate(tri_meta):
            island_info[g]["tris"].append(ti)

        # Z-fighting & back-to-back contact faces
        zf_pairs: set[tuple[int, int]] = set()
        contact_pairs: set[tuple[int, int]] = set()
        for ti, tri in enumerate(tris):
            oi_a = tri_meta[ti][0]
            a, b, c = (verts[i] for i in tri)
            n = tri_meta[ti][2]
            if n.length < 0.5:
                continue
            cen = (a + b + c) / 3.0
            for pt in (cen, cen.lerp(a, 0.6), cen.lerp(b, 0.6), cen.lerp(c, 0.6)):
                for _, _, tj, _ in bvh.find_nearest_range(pt, eps):
                    if tj is None or tj == ti or (tri_sets[ti] & tri_sets[tj]):
                        continue
                    oi_b = tri_meta[tj][0]
                    # Intentional 0.3-2.5 mm floating mesh decals do not z-fight against their host surface.
                    if (oi_a in verified_decal_ois) != (oi_b in verified_decal_ois):
                        continue
                    n2 = tri_meta[tj][2]
                    dot = n.dot(n2)
                    if abs(dot) < 0.999:
                        continue
                    # Layered decals separated by >= 0.25 mm depth step do not z-fight against each other.
                    a2, b2, c2 = (verts[i] for i in tris[tj])
                    plane_sep = abs(n2.dot(pt - a2))
                    if oi_a in verified_decal_ois and oi_b in verified_decal_ois and plane_sep >= 0.00025:
                        continue
                    # Abutting bisection cap planes between separate collider hulls are expected compound contacts.
                    if profile == "collider" and dot < 0 and tri_meta[ti][1] != tri_meta[tj][1]:
                        continue
                    proj = pt - n2 * n2.dot(pt - a2)
                    if _point_in_tri(proj, a2, b2, c2, n2):
                        (zf_pairs if dot > 0 else contact_pairs).add((min(ti, tj), max(ti, tj)))

        def _summarize(pairs):
            counts = Counter()
            for i, j in pairs:
                oa, ob_name = obs[tri_meta[i][0]].name, obs[tri_meta[j][0]].name
                counts[f"{oa}<->{ob_name}" if oa != ob_name else oa] += 1
            return [{"where": k, "tri_pairs": v} for k, v in counts.most_common(20)]

        zf = _summarize(zf_pairs)
        for item in zf:
            flag("zf", f"z-fighting: {item['where']} ({item['tri_pairs']} coplanar overlapping tri pairs)")
        contact = _summarize(contact_pairs)
        for item in contact:
            warnings.append(f"hidden back-to-back faces: {item['where']} ({item['tri_pairs']} pairs)")

        # Floating / detached islands (ray-parity counts hits ONLY against closed watertight shells)
        floating: list[dict] = []
        enclosed: list[dict] = []
        non_decal_islands = [g for g, inf in island_info.items() if inf["oi"] not in verified_decal_ois]
        if len(non_decal_islands) > 1 or (len(island_info) > 1 and len(verified_decal_ois) < len(obs)):
            tri_island = [meta[1] for meta in tri_meta]
            pool_for_biggest = non_decal_islands if non_decal_islands else list(island_info.keys())
            biggest = max(pool_for_biggest, key=lambda g: island_info[g]["size"])
            connected = _connected_islands(verts, tris, island_info, pool_for_biggest, biggest, tol)
            for g, info in island_info.items():
                if g in connected or info["oi"] in verified_decal_ois:
                    continue
                vs = info["verts"]

                ray_dir = Vector((0.137, 0.271, 0.953)).normalized()
                p_cur = info["center"].copy()
                hits = Counter()
                for _ in range(64):
                    loc, _, tj, _ = bvh.ray_cast(p_cur, ray_dir)
                    if loc is None:
                        break
                    hit_isl = tri_island[tj]
                    if hit_isl in connected and island_info[hit_isl]["closed"]:
                        hits[hit_isl] += 1
                    p_cur = loc + ray_dir * 1e-5
                rec = {"object": info["ob"], "island_verts": len(vs), "center": bx.r(tuple(info["center"]), 3)}
                (enclosed if any(n % 2 for n in hits.values()) else floating).append(rec)

        if not allow_floating:
            for item in floating:
                flag("fl", f"floating/detached part in {item['object']} ({item['island_verts']} verts at {item['center']})")
        if enclosed:
            warnings.append(
                f"{len(enclosed)} fully enclosed part(s) not touching outer shell: "
                f"{[e['object'] for e in enclosed][:5]}"
            )

        return _result(
            profile, not no_modifiers, errors, warnings, per, total_asset_tris, min_z, tol, zf, floating, contact, enclosed
        )
    finally:
        if saved_arm_poses:
            for arm_data, prev_pos in saved_arm_poses:
                arm_data.pose_position = prev_pos
            bpy.context.view_layer.update()


if __name__ == "__main__":
    p = bx.add_common(bx.parser(__doc__), save=False)
    p.add_argument("--profile", default="game", choices=list(PROFILES))
    p.add_argument("--eps", type=float, default=0.001, help="coplanar z-fighting distance (m)")
    p.add_argument("--tol", type=float, default=0.002, help="contact tolerance for detached islands (m)")
    p.add_argument("--no-modifiers", "--base-mesh", dest="no_modifiers", action="store_true",
                   help="inspect un-evaluated base mesh instead of evaluated deliverable geometry/UVs/weights/materials")
    p.add_argument("--max-tris", type=int, default=300000, help="skip BVH checks above this tri count")
    p.add_argument("--tri-limit", type=int, default=None, help="override whole-asset triangle error cap")
    p.add_argument("--max-hull-verts", type=int, default=255, help="per-hull vertex error cap in --profile collider (default 255; set a target-specific budget)")
    p.add_argument("--prefix", default=None, help="warn when object names do not start with this prefix")
    p.add_argument("--no-uv", dest="uv", action="store_false", help="skip UV checks")
    p.add_argument("--allow-floating", action="store_true", help="allow detached/floating islands (e.g. floaters, cards, multi-hull colliders)")
    bx.cli(run, p)
