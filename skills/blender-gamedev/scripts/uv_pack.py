"""Unwrap, rectify quad strips, and pack UVs with mip-safe pixel margins and optional lightmap UV.

Methods:
  smart       : angle-based Smart UV Project (default unless --seams-from-sharp is given)
  seams       : conformal/angle-based unwrap along marked seams (auto-selected with --seams-from-sharp)
  min_stretch : SLIM minimum-stretch unwrap along marked seams
  keep        : skip unwrapping and only rectify / repack existing UVs

Key Craft Options:
  --seams-from-sharp DEG : marks seams on open boundaries, explicit sharp edges (not edge.smooth /
                           use_edge_sharp), dihedral angles > DEG, and longitudinal back-cuts on
                           closed cylindrical tubes so tubes unroll into strips instead of rings.
  --rectify              : pure-bmesh active-quad follow straightening for quad-grid/cylindrical/belt
                           UV islands, aligning world +Z to +V with zero self-overlap.
  --rotate-method        : CARDINAL (default 90-deg steps, stopping diagonal staircase aliasing),
                           AXIS_ALIGNED, ANY, or NONE.
  --pack                 : shared (default), separate, by-material, or none.
  --offset-mirrored      : shifts stacked/overlapping duplicate UV islands by +1.0 U for clean baking.
  --lightmap             : creates/packs UVMap_Lightmap (UV2); preserves UV0 untouched unless --method
                           or --pack (or --seams-from-sharp / --rectify / --offset-mirrored) is explicitly set.
  --lightmap-only        : forces 100% UV0 preservation while unwrapping and packing UVMap_Lightmap.

Usage:
  blender -b f.blend -P uv_pack.py -- [--objects A B] [--method smart|seams|min_stretch|keep]
      [--angle 66] [--seams-from-sharp 60] [--rectify] [--res 2048] [--margin-px 8]
      [--pack shared|separate|by-material|none] [--rotate-method CARDINAL|AXIS_ALIGNED|ANY|NONE]
      [--offset-mirrored] [--lightmap] [--lightmap-only] [--shape AABB|CONVEX|CONCAVE] [--save out.blend]
  MCP: import uv_pack; print(uv_pack.run(objects=["SM_Crate"], seams_from_sharp=60, rectify=True))
"""
from __future__ import annotations

import math
import os
import sys
from collections import deque

import bmesh
import bpy
import numpy as np
from mathutils import Vector

sys.dont_write_bytecode = True  # before the first local import on a raw Blender -P invocation
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bpyx as bx  # noqa: E402

LIGHTMAP_UV_NAME = "UVMap_Lightmap"
PACK_MODES = ("shared", "separate", "by-material", "none")
ROTATE_METHODS = ("CARDINAL", "AXIS_ALIGNED", "ANY", "NONE")
UNWRAP_METHODS = ("smart", "seams", "min_stretch", "keep")


def _cut_closed_cylinder_tubes(bm: bmesh.types.BMesh) -> int:
    """Add one hidden longitudinal seam on closed tubular patches (Euler V - E + F <= 0 with >=2 seam loops)."""
    visited_faces: set[int] = set()
    extra_cuts = 0
    bm.faces.ensure_lookup_table()
    bm.edges.ensure_lookup_table()
    bm.verts.ensure_lookup_table()

    for seed in bm.faces:
        if seed.index in visited_faces:
            continue
        patch_faces: list[bmesh.types.BMFace] = []
        q = deque([seed])
        visited_faces.add(seed.index)
        while q:
            cur = q.popleft()
            patch_faces.append(cur)
            for e in cur.edges:
                if e.seam or len(e.link_faces) != 2:
                    continue
                nbr = e.link_faces[0] if e.link_faces[1] == cur else e.link_faces[1]
                if nbr.index not in visited_faces:
                    visited_faces.add(nbr.index)
                    q.append(nbr)

        if len(patch_faces) < 3:
            continue
        f_set = {f.index for f in patch_faces}
        patch_verts = {v for f in patch_faces for v in f.verts}
        patch_edges = {e for f in patch_faces for e in f.edges}

        # Identify boundary edges of this patch (seam edges or mesh boundaries).
        bnd_edges = [
            e for e in patch_edges
            if e.seam or sum(1 for lf in e.link_faces if lf.index in f_set) < 2
        ]
        if not bnd_edges:
            continue

        chi = len(patch_verts) - len(patch_edges) + len(patch_faces)
        if chi > 0:
            continue

        # Partition boundary vertices into connected boundary components along bnd_edges.
        bnd_adj: dict[int, list[int]] = {}
        for e in bnd_edges:
            a, b = e.verts[0].index, e.verts[1].index
            bnd_adj.setdefault(a, []).append(b)
            bnd_adj.setdefault(b, []).append(a)

        bnd_comps: list[set[int]] = []
        seen_bv: set[int] = set()
        for bv in bnd_adj:
            if bv in seen_bv:
                continue
            comp: set[int] = set()
            bq = deque([bv])
            seen_bv.add(bv)
            while bq:
                u = bq.popleft()
                comp.add(u)
                for w in bnd_adj.get(u, ()):
                    if w not in seen_bv:
                        seen_bv.add(w)
                        bq.append(w)
            bnd_comps.append(comp)

        if len(bnd_comps) < 2:
            continue

        # Shortest interior edge path from boundary component 0 to any other boundary component,
        # preferring the back (+Y) side so the seam stays hidden from front (+Y/-Y) cameras.
        start_verts = sorted(bnd_comps[0], key=lambda vi: -bm.verts[vi].co.y)
        target_verts = set().union(*bnd_comps[1:])
        interior_adj: dict[int, list[bmesh.types.BMEdge]] = {}
        for e in patch_edges:
            if e not in bnd_edges:
                a, b = e.verts[0].index, e.verts[1].index
                interior_adj.setdefault(a, []).append(e)
                interior_adj.setdefault(b, []).append(e)

        # Start from the most +Y vertex on boundary loop 0 so the cut runs straight along the back.
        best_path: list[bmesh.types.BMEdge] | None = None
        for sv in start_verts[:4]:
            prev_edge: dict[int, tuple[int, bmesh.types.BMEdge]] = {}
            bfs = deque([sv])
            seen_v = {sv}
            hit_target: int | None = None
            while bfs:
                u = bfs.popleft()
                if u in target_verts:
                    hit_target = u
                    break
                for e in interior_adj.get(u, ()):
                    w = e.other_vert(bm.verts[u]).index
                    if w not in seen_v:
                        seen_v.add(w)
                        prev_edge[w] = (u, e)
                        bfs.append(w)
            if hit_target is not None:
                path: list[bmesh.types.BMEdge] = []
                cur_v = hit_target
                while cur_v != sv:
                    pu, pe = prev_edge[cur_v]
                    path.append(pe)
                    cur_v = pu
                if best_path is None or len(path) < len(best_path):
                    best_path = path
                if len(path) == 1:
                    break

        if best_path:
            for e in best_path:
                if not e.seam:
                    e.seam = True
                    extra_cuts += 1

    return extra_cuts


def _mark_seams_from_sharp(ob: bpy.types.Object, angle_deg: float) -> int:
    """Mark UV seams on explicit sharp edges (`not edge.smooth`), angles > `angle_deg`, open boundaries, and closed tubes."""
    bm = bmesh.new()
    bm.from_mesh(ob.data)
    thresh = math.radians(angle_deg)
    marked = 0
    for edge in bm.edges:
        if len(edge.link_faces) == 2 and (not edge.smooth or edge.calc_face_angle(0.0) > thresh):
            if not edge.seam:
                marked += 1
            edge.seam = True
        elif len(edge.link_faces) == 1:
            if not edge.seam:
                marked += 1
            edge.seam = True
    marked += _cut_closed_cylinder_tubes(bm)
    bm.to_mesh(ob.data)
    bm.free()
    return marked


def _collect_uv_islands(bm: bmesh.types.BMesh, uv_layer) -> list[list[bmesh.types.BMFace]]:
    """Group faces connected across shared non-seam UV edge coordinates into UV islands."""
    visited: set[int] = set()
    islands: list[list[bmesh.types.BMFace]] = []
    bm.faces.ensure_lookup_table()
    for face in bm.faces:
        if face.index in visited:
            continue
        stack = [face]
        island: list[bmesh.types.BMFace] = []
        visited.add(face.index)
        while stack:
            cur = stack.pop()
            island.append(cur)
            for loop in cur.loops:
                if loop.edge.seam:
                    continue
                radial = loop.link_loop_radial_next
                nbr = radial.face
                if nbr.index in visited or radial == loop:
                    continue
                a1, a2 = loop[uv_layer].uv, loop.link_loop_next[uv_layer].uv
                b1, b2 = radial.link_loop_next[uv_layer].uv, radial[uv_layer].uv
                if (a1 - b1).length < 1e-5 and (a2 - b2).length < 1e-5:
                    visited.add(nbr.index)
                    stack.append(nbr)
        islands.append(island)
    return islands


def map_quad_strip_to_trim(
    ob: bpy.types.Object,
    face_indices: list[int],
    v0_px: float,
    v1_px: float,
    res: int = 2048,
    target_td: float = 512.0,
    gutter_px: float = 4.0,
    u_offset: float = 0.0,
    uv_name: str | None = None,
) -> dict[str, object]:
    """Map an ordered horizontal quad strip into a trim-sheet [v0_px, v1_px] band with world-metric U arc length."""
    if res <= 0:
        raise ValueError(f"res must be positive, got {res}")
    if v1_px <= v0_px:
        raise ValueError(f"v1_px ({v1_px}) must exceed v0_px ({v0_px})")
    if gutter_px < 0 or (v1_px - v0_px) <= 2.0 * gutter_px:
        raise ValueError(f"gutter_px ({gutter_px}) leaves zero vertical span inside [{v0_px}, {v1_px}]")

    bm = bmesh.new()
    bm.from_mesh(ob.data)
    try:
        uv_layer = (
            bm.loops.layers.uv.get(uv_name) or bm.loops.layers.uv.new(uv_name)
            if uv_name
            else bm.loops.layers.uv.verify()
        )
        bm.faces.ensure_lookup_table()
        mw = ob.matrix_world
        up_z = Vector((0.0, 0.0, 1.0))
        v_lo = (v0_px + gutter_px) / res
        v_hi = (v1_px - gutter_px) / res
        px_to_u = target_td / res

        u_cursor = float(u_offset)
        world_len_total = 0.0
        world_h_samples: list[float] = []
        prev_right_verts: tuple[int, int] | None = None
        mapped = 0

        for idx_pos, fi in enumerate(face_indices):
            if fi < 0 or fi >= len(bm.faces):
                continue
            f = bm.faces[fi]
            raw_loops = list(f.loops)
            if len(raw_loops) != 4:
                continue

            best_k = 0
            if prev_right_verts is not None:
                bot_l_vi, top_l_vi = prev_right_verts
                matched_k = next(
                    (
                        k for k in range(4)
                        if raw_loops[k].vert.index == bot_l_vi and raw_loops[(k + 3) % 4].vert.index == top_l_vi
                    ),
                    None,
                )
                if matched_k is not None:
                    best_k = matched_k
                else:
                    best_score = -1e9
                    for k in range(4):
                        up_v = (mw @ raw_loops[(k + 3) % 4].vert.co) - (mw @ raw_loops[k].vert.co)
                        sc = up_v.normalized().dot(up_z) if up_v.length > 1e-8 else 0.0
                        if sc > best_score:
                            best_score = sc
                            best_k = k
            elif idx_pos + 1 < len(face_indices) and 0 <= face_indices[idx_pos + 1] < len(bm.faces):
                next_f = bm.faces[face_indices[idx_pos + 1]]
                shared = set(f.edges) & set(next_f.edges)
                matched_k = (
                    next((k for k in range(4) if raw_loops[(k + 1) % 4].edge in shared), None)
                    if len(shared) == 1
                    else None
                )
                if matched_k is not None:
                    best_k = matched_k
                else:
                    best_score = -1e9
                    for k in range(4):
                        up_v = (mw @ raw_loops[(k + 3) % 4].vert.co) - (mw @ raw_loops[k].vert.co)
                        sc = up_v.normalized().dot(up_z) if up_v.length > 1e-8 else 0.0
                        if sc > best_score:
                            best_score = sc
                            best_k = k
            else:
                best_score = -1e9
                for k in range(4):
                    up_v = (mw @ raw_loops[(k + 3) % 4].vert.co) - (mw @ raw_loops[k].vert.co)
                    sc = up_v.normalized().dot(up_z) if up_v.length > 1e-8 else 0.0
                    if sc > best_score:
                        best_score = sc
                        best_k = k

            loops = [raw_loops[(best_k + m) % 4] for m in range(4)]
            w0, w1, w2, w3 = (mw @ lp.vert.co for lp in loops)
            w_mean = ((w1 - w0).length + (w2 - w3).length) * 0.5
            h_mean = ((w3 - w0).length + (w2 - w1).length) * 0.5
            du = max(w_mean * px_to_u, 1e-5)

            loops[0][uv_layer].uv = (u_cursor, v_lo)
            loops[1][uv_layer].uv = (u_cursor + du, v_lo)
            loops[2][uv_layer].uv = (u_cursor + du, v_hi)
            loops[3][uv_layer].uv = (u_cursor, v_hi)

            u_cursor += du
            world_len_total += w_mean
            world_h_samples.append(h_mean)
            prev_right_verts = (loops[1].vert.index, loops[2].vert.index)
            mapped += 1

        bm.to_mesh(ob.data)
        ob.data.update()
    finally:
        bm.free()

    u_span = u_cursor - float(u_offset)
    realized_td_u = (u_span * res) / max(world_len_total, 1e-8) if mapped else 0.0
    mean_h_m = sum(world_h_samples) / max(len(world_h_samples), 1) if world_h_samples else 0.0
    return {
        "faces_mapped": mapped,
        "world_length_m": round(world_len_total, 5),
        "world_height_mean_m": round(mean_h_m, 5),
        "u_start": round(float(u_offset), 5),
        "u_end": round(u_cursor, 5),
        "u_span": round(u_span, 5),
        "v_lo": round(v_lo, 5),
        "v_hi": round(v_hi, 5),
        "v_gutter_px": round(float(gutter_px), 2),
        "realized_td_u": round(realized_td_u, 2),
    }


def _rectify_quad_strips(ob: bpy.types.Object) -> int:
    """Straighten regular quad-grid/cylindrical/belt UV islands in pure bmesh with world +Z -> +V alignment."""
    if not ob.data.uv_layers:
        return 0
    bm = bmesh.new()
    bm.from_mesh(ob.data)
    rectified = 0
    try:
        uv_layer = bm.loops.layers.uv.active
        if uv_layer is None:
            return 0
        bm.verts.ensure_lookup_table()
        bm.faces.ensure_lookup_table()
        mw = ob.matrix_world
        world_co = [mw @ v.co for v in bm.verts]
        up_z = Vector((0.0, 0.0, 1.0))

        # Local quad corner offsets for m = 0, 1, 2, 3: (0,0), (1,0), (1,1), (0,1).
        corner_dc = (0, 1, 1, 0)
        corner_dr = (0, 0, 1, 1)
        side_step = ((0, -1), (1, 0), (0, 1), (-1, 0))

        for island in _collect_uv_islands(bm, uv_layer):
            if not island or any(len(f.loops) != 4 for f in island):
                continue

            # Skip already perfectly axis-aligned single quads ONLY if no rectification needed? Even 1 skewed
            # trapezoid quad benefits from rectangular rectification!
            f_set = {f.index for f in island}
            seed = max(island, key=lambda f: f.calc_area())
            s_loops = list(seed.loops)

            # Pick cyclic shift `k` on seed so side 3->0 / 0->3 (+V direction: corner 0 -> corner 3) aligns best with +Z,
            # breaking ties with existing UV +V direction.
            best_k = 0
            best_score = -1e9
            for k in range(4):
                v0 = world_co[s_loops[k].vert.index]
                v3 = world_co[s_loops[(k + 3) % 4].vert.index]
                vec_up = v3 - v0
                z_align = (vec_up.normalized().dot(up_z)) if vec_up.length > 1e-8 else 0.0
                uv0 = s_loops[k][uv_layer].uv
                uv3 = s_loops[(k + 3) % 4][uv_layer].uv
                uv_du = uv3 - uv0
                uv_align = (uv_du.y / max(uv_du.length, 1e-8)) * 0.25
                score = z_align + uv_align
                if score > best_score:
                    best_score = score
                    best_k = k

            face_orient: dict[int, tuple[int, int, int]] = {seed.index: (0, 0, best_k)}
            cell_owner: dict[tuple[int, int], int] = {(0, 0): seed.index}
            q = deque([seed])
            consistent = True

            while q and consistent:
                cur = q.popleft()
                c, r, sk = face_orient[cur.index]
                c_loops = list(cur.loops)
                for s in range(4):
                    lp = c_loops[(sk + s) % 4]
                    if lp.edge.seam:
                        continue
                    radial = lp.link_loop_radial_next
                    nbr = radial.face
                    if radial == lp or nbr.index not in f_set:
                        continue
                    a1, a2 = lp[uv_layer].uv, lp.link_loop_next[uv_layer].uv
                    b1, b2 = radial.link_loop_next[uv_layer].uv, radial[uv_layer].uv
                    if (a1 - b1).length >= 1e-5 or (a2 - b2).length >= 1e-5:
                        continue
                    dc, dr = side_step[s]
                    nc, nr = c + dc, r + dr
                    ns = (s + 2) % 4
                    n_loops = list(nbr.loops)
                    r_idx = n_loops.index(radial)
                    n_sk = (r_idx - ns) % 4

                    if nbr.index in face_orient:
                        if face_orient[nbr.index] != (nc, nr, n_sk):
                            consistent = False
                            break
                    else:
                        if (nc, nr) in cell_owner and cell_owner[(nc, nr)] != nbr.index:
                            consistent = False
                            break
                        face_orient[nbr.index] = (nc, nr, n_sk)
                        cell_owner[(nc, nr)] = nbr.index
                        q.append(nbr)

            if not consistent or len(face_orient) != len(island):
                continue

            # Ensure previously UV-welded corners at shared vertices never tear apart (e.g. 3-quad cube corners).
            vert_uv_grid: dict[tuple[int, int, int], tuple[int, int]] = {}
            for f in island:
                c, r, sk = face_orient[f.index]
                f_loops = list(f.loops)
                for m in range(4):
                    lp = f_loops[(sk + m) % 4]
                    uv = lp[uv_layer].uv
                    ukey = (lp.vert.index, int(round(uv.x * 1e4)), int(round(uv.y * 1e4)))
                    gpos = (c + corner_dc[m], r + corner_dr[m])
                    prev_g = vert_uv_grid.get(ukey)
                    if prev_g is not None and prev_g != gpos:
                        consistent = False
                        break
                    vert_uv_grid[ukey] = gpos
                if not consistent:
                    break
            if not consistent:
                continue

            # Measure average world-space widths per column `c` and heights per row `r`.
            col_samples: dict[int, list[float]] = {}
            row_samples: dict[int, list[float]] = {}
            orig_uv_area = 0.0
            orig_center = Vector((0.0, 0.0))
            n_loop_total = 0

            for f in island:
                pts = [lp[uv_layer].uv for lp in f.loops]
                orig_uv_area += abs(
                    sum(pts[i].x * pts[i - 1].y - pts[i - 1].x * pts[i].y for i in range(4))
                ) * 0.5
                for pt in pts:
                    orig_center += pt
                    n_loop_total += 1

                c, r, sk = face_orient[f.index]
                f_loops = list(f.loops)
                p = [world_co[f_loops[(sk + m) % 4].vert.index] for m in range(4)]
                col_samples.setdefault(c, []).append(((p[1] - p[0]).length + (p[2] - p[3]).length) * 0.5)
                row_samples.setdefault(r, []).append(((p[2] - p[1]).length + (p[3] - p[0]).length) * 0.5)

            min_c, max_c = min(col_samples), max(col_samples)
            min_r, max_r = min(row_samples), max(row_samples)
            u_pos: dict[int, float] = {min_c: 0.0}
            for c in range(min_c, max_c + 1):
                vals = col_samples.get(c, [1e-3])
                w = max(sum(vals) / len(vals), 1e-6)
                u_pos[c + 1] = u_pos[c] + w
            v_pos: dict[int, float] = {min_r: 0.0}
            for r in range(min_r, max_r + 1):
                vals = row_samples.get(r, [1e-3])
                h = max(sum(vals) / len(vals), 1e-6)
                v_pos[r + 1] = v_pos[r] + h

            new_area = 0.0
            for f in island:
                c, r, _ = face_orient[f.index]
                new_area += (u_pos[c + 1] - u_pos[c]) * (v_pos[r + 1] - v_pos[r])
            scale = math.sqrt(orig_uv_area / max(new_area, 1e-12)) if orig_uv_area > 1e-12 else 1.0
            orig_center /= max(n_loop_total, 1)

            new_center = Vector((0.0, 0.0))
            for f in island:
                c, r, sk = face_orient[f.index]
                f_loops = list(f.loops)
                for m in range(4):
                    lp = f_loops[(sk + m) % 4]
                    uv_pt = Vector((u_pos[c + corner_dc[m]] * scale, v_pos[r + corner_dr[m]] * scale))
                    lp[uv_layer].uv = uv_pt
                    new_center += uv_pt
            new_center /= max(n_loop_total, 1)
            shift = orig_center - new_center
            for f in island:
                for lp in f.loops:
                    lp[uv_layer].uv = lp[uv_layer].uv + shift

            rectified += 1

        if rectified > 0:
            bm.to_mesh(ob.data)
            ob.data.update()
    finally:
        bm.free()
    return rectified


def _offset_mirrored_islands(ob: bpy.types.Object) -> int:
    """Shift stacked/mirrored duplicate UV islands in [0, 1] by +1.0 U so baking never ray-fights."""
    if not ob.data.uv_layers:
        return 0
    bm = bmesh.new()
    bm.from_mesh(ob.data)
    shifted = 0
    try:
        uv_layer = bm.loops.layers.uv.active
        if uv_layer is None:
            return 0
        islands = _collect_uv_islands(bm, uv_layer)
        bboxes: list[tuple[float, float, float, float, list[bmesh.types.BMFace]]] = []
        for isl in islands:
            us = [lp[uv_layer].uv.x for f in isl for lp in f.loops]
            vs = [lp[uv_layer].uv.y for f in isl for lp in f.loops]
            if not us:
                continue
            u0, u1, v0, v1 = min(us), max(us), min(vs), max(vs)
            # Only consider islands currently inside [0, 1].
            if u0 < -1e-3 or u1 > 1.001 or v0 < -1e-3 or v1 > 1.001:
                continue
            bboxes.append((u0, u1, v0, v1, isl))

        kept: list[tuple[float, float, float, float]] = []
        for u0, u1, v0, v1, isl in bboxes:
            area_a = max((u1 - u0) * (v1 - v0), 1e-12)
            is_dup = False
            for ku0, ku1, kv0, kv1 in kept:
                ix = max(0.0, min(u1, ku1) - max(u0, ku0))
                iy = max(0.0, min(v1, kv1) - max(v0, kv0))
                inter = ix * iy
                union = area_a + max((ku1 - ku0) * (kv1 - kv0), 1e-12) - inter
                if union > 1e-12 and (inter / union) > 0.85:
                    is_dup = True
                    break
            if is_dup:
                for f in isl:
                    for lp in f.loops:
                        lp[uv_layer].uv.x += 1.0
                shifted += 1
            else:
                kept.append((u0, u1, v0, v1))

        if shifted > 0:
            bm.to_mesh(ob.data)
            ob.data.update()
    finally:
        bm.free()
    return shifted


def _collapsed_uv_ratio(ob: bpy.types.Object) -> float:
    """Return fraction of polygons with near-zero UV area (indicates unseamed closed shell)."""
    if not ob.data.polygons or not ob.data.uv_layers.active:
        return 0.0
    uv_data = ob.data.uv_layers.active.data
    collapsed = 0
    for poly in ob.data.polygons:
        pts = [uv_data[i].uv for i in poly.loop_indices]
        area2 = sum(pts[i].x * pts[i - 1].y - pts[i - 1].x * pts[i].y for i in range(len(pts)))
        if abs(area2) < 1e-10:
            collapsed += 1
    return collapsed / max(len(ob.data.polygons), 1)


def _uv_coverage(ob: bpy.types.Object, uv_name: str | None = None) -> float:
    """Total summed UV polygon area for the named or active UV map."""
    uv_layer = ob.data.uv_layers[uv_name] if uv_name else ob.data.uv_layers.active
    if len(ob.data.polygons) >= 128:
        mesh = ob.data
        if not mesh.polygons:
            return 0.0
        coords = np.empty((len(mesh.loops), 2), dtype=np.float32)
        uv_layer.uv.foreach_get("vector", coords.ravel())
        xy = coords.astype(np.float64)
        counts = np.empty(len(mesh.polygons), dtype=np.int32)
        mesh.polygons.foreach_get("loop_total", counts)
        ends = np.cumsum(counts)
        starts = ends - counts
        previous = np.arange(len(xy)) - 1
        previous[starts] = ends - 1
        terms = xy[:, 0] * xy[previous, 1] - xy[previous, 0] * xy[:, 1]
        total = float(np.abs(np.add.reduceat(terms, starts)).sum()) * 0.5
        # Preserve the scalar four-decimal result even next to a rounding boundary.
        err = np.finfo(np.float64).eps * (len(terms) + len(counts) + 4) * np.abs(terms).sum()
        if round(total - err, 4) == round(total + err, 4):
            return round(total, 4)
    uv_data = uv_layer.data
    total = 0.0
    for poly in ob.data.polygons:
        pts = [uv_data[i].uv for i in poly.loop_indices]
        total += abs(sum(pts[i].x * pts[i - 1].y - pts[i - 1].x * pts[i].y for i in range(len(pts)))) * 0.5
    return round(total, 4)


def _build_pack_groups(obs: list[bpy.types.Object], pack_mode: str) -> list[list[bpy.types.Object]]:
    if pack_mode == "none":
        return []
    if pack_mode == "shared":
        return [obs] if obs else []
    if pack_mode == "separate":
        return [[ob] for ob in obs]
    groups: dict[tuple[str, ...], list[bpy.types.Object]] = {}
    for ob in obs:
        sig = tuple(sorted({s.material.name for s in ob.material_slots if s.material}))
        groups.setdefault(sig, []).append(ob)
    return list(groups.values())


def _pack_object_group(
    group: list[bpy.types.Object],
    margin: float,
    shape: str,
    rotate_method: str,
) -> None:
    if not group:
        return
    bx.select_only(group)
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.uv.select_all(action="SELECT")
    bpy.ops.uv.average_islands_scale()
    if rotate_method == "NONE":
        bpy.ops.uv.pack_islands(
            rotate=False,
            scale=True,
            shape_method=shape,
            margin_method="FRACTION",
            margin=margin,
        )
    else:
        bpy.ops.uv.pack_islands(
            rotate=True,
            rotate_method=rotate_method,
            scale=True,
            shape_method=shape,
            margin_method="FRACTION",
            margin=margin,
        )
    bpy.ops.object.mode_set(mode="OBJECT")


def run(
    objects=None,
    method: str | None = None,
    angle: float = 66.0,
    seams_from_sharp: float | None = None,
    rectify: bool = False,
    res: int = 2048,
    margin_px: int = 8,
    pack: str | None = None,
    rotate_method: str = "CARDINAL",
    offset_mirrored: bool = False,
    lightmap: bool = False,
    lightmap_only: bool = False,
    shape: str = "AABB",
) -> dict:
    """Unwrap, optionally rectify quad strips, equalize island scale, and pack UVs for target mesh objects."""
    if lightmap_only:
        lightmap = True
    preserve_uv0 = bool(
        lightmap_only
        or (
            lightmap
            and method is None
            and pack is None
            and seams_from_sharp is None
            and not rectify
            and not offset_mirrored
        )
    )
    if preserve_uv0:
        eff_method = "keep"
        eff_pack = "none"
    else:
        eff_method = method if method is not None else ("seams" if seams_from_sharp is not None else "smart")
        eff_pack = pack if pack is not None else "shared"

    if eff_method not in UNWRAP_METHODS:
        raise ValueError(f"unknown method {eff_method!r}: expected one of {UNWRAP_METHODS}")
    if eff_pack not in PACK_MODES:
        raise ValueError(f"unknown --pack {eff_pack!r}: expected one of {PACK_MODES}")
    if rotate_method not in ROTATE_METHODS:
        raise ValueError(f"unknown --rotate-method {rotate_method!r}: expected one of {ROTATE_METHODS}")
    if res <= 0:
        raise ValueError("--res must be positive")
    if margin_px < 0:
        raise ValueError("--margin-px must be non-negative")

    bx.object_mode()
    obs = [o for o in bx.objects(objects, types=("MESH",)) if o.type == "MESH"]
    margin = margin_px / res
    report: dict[str, dict] = {}
    warnings: list[str] = []

    if not obs:
        warnings.append("no mesh objects matched")
        return {
            "ok": True,
            "method": eff_method,
            "pack": eff_pack,
            "rotate_method": rotate_method,
            "res": res,
            "margin_px": margin_px,
            "margin_fraction": round(margin, 5),
            "objects": report,
            "warnings": warnings,
        }

    # Deduplicate linked mesh datablocks so shared UVs are unwrapped/rectified/packed once per mesh.
    unique_obs: list[bpy.types.Object] = []
    seen_meshes: dict[int, bpy.types.Object] = {}
    for ob in obs:
        ptr = ob.data.as_pointer()
        if ptr not in seen_meshes:
            seen_meshes[ptr] = ob
            unique_obs.append(ob)

    if lightmap:
        for ob in unique_obs:
            layers = ob.data.uv_layers
            index = layers.find(LIGHTMAP_UV_NAME)
            if index not in (-1, 1) or (index == -1 and len(layers) >= 2):
                raise ValueError(f"{ob.name}: cannot place {LIGHTMAP_UV_NAME} in UV2 "
                                 "without replacing or reordering an existing UV map")

    saved_active: dict[int, str] = {}
    saved_render: dict[int, str | None] = {}
    saved_uv0_coords: dict[int, np.ndarray] = {}
    seams_by_mesh: dict[int, int] = {}
    for ob in unique_obs:
        ptr = ob.data.as_pointer()
        if seams_from_sharp is not None and not preserve_uv0:
            seams_by_mesh[ptr] = _mark_seams_from_sharp(ob, seams_from_sharp)
        if not ob.data.uv_layers:
            ob.data.uv_layers.new(name="UVMap")
        uvs = ob.data.uv_layers
        saved_active[ptr] = uvs.active.name if uvs.active else uvs[0].name
        saved_render[ptr] = next((u.name for u in uvs if u.active_render), None)
        if preserve_uv0 and len(uvs) > 0:
            buf = np.empty(len(ob.data.loops) * 2, dtype=np.float32)
            uvs[0].uv.foreach_get("vector", buf)
            saved_uv0_coords[ptr] = buf

    for ob in obs:
        ptr = ob.data.as_pointer()
        if ptr in seams_by_mesh:
            report.setdefault(ob.name, {})["seams_marked"] = seams_by_mesh[ptr]

    if eff_method in ("seams", "min_stretch") and not preserve_uv0:
        unseamed = [ob.name for ob in unique_obs if not any(e.use_seam for e in ob.data.edges)]
        if unseamed:
            warnings.append(
                f"no seams marked on {unseamed[:10]}: pass --seams-from-sharp, mark seams, or use --method smart"
            )

    if eff_method != "keep" and not preserve_uv0:
        bx.select_only(unique_obs)
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.mesh.select_all(action="SELECT")
        if eff_method == "smart":
            bpy.ops.uv.smart_project(
                angle_limit=math.radians(angle),
                island_margin=margin,
                area_weight=0.0,
                correct_aspect=True,
                scale_to_bounds=False,
            )
            bpy.ops.object.mode_set(mode="OBJECT")
        else:
            unwrap_mode = "MINIMUM_STRETCH" if eff_method == "min_stretch" else "ANGLE_BASED"
            bpy.ops.uv.unwrap(
                method=unwrap_mode,
                fill_holes=True,
                correct_aspect=True,
                margin_method="FRACTION",
                margin=margin,
            )
            bpy.ops.object.mode_set(mode="OBJECT")
            collapsed = [ob for ob in unique_obs if _collapsed_uv_ratio(ob) > 0.2]
            if collapsed:
                bx.select_only(collapsed)
                bpy.ops.object.mode_set(mode="EDIT")
                bpy.ops.mesh.select_all(action="SELECT")
                bpy.ops.uv.smart_project(
                    angle_limit=math.radians(angle),
                    island_margin=margin,
                    area_weight=0.0,
                    correct_aspect=True,
                    scale_to_bounds=False,
                )
                bpy.ops.object.mode_set(mode="OBJECT")
                collapsed_ptrs = {c.data.as_pointer() for c in collapsed}
                for ob in obs:
                    if ob.data.as_pointer() in collapsed_ptrs:
                        report.setdefault(ob.name, {})["fallback"] = "smart (unwrap collapsed; add seams)"

    if rectify and not preserve_uv0:
        rect_by_mesh = {ob.data.as_pointer(): _rectify_quad_strips(ob) for ob in unique_obs}
        for ob in obs:
            report.setdefault(ob.name, {})["rectified_islands"] = rect_by_mesh[ob.data.as_pointer()]

    # Snapshot pre-pack stacked islands when --offset-mirrored is requested so packing doesn't un-mirror them.
    pre_mirrored_shifted: dict[int, int] = {}
    if offset_mirrored and eff_method == "keep" and not preserve_uv0:
        for ob in unique_obs:
            pre_mirrored_shifted[ob.data.as_pointer()] = _offset_mirrored_islands(ob)

    for group in _build_pack_groups(unique_obs, eff_pack):
        if offset_mirrored and any(pre_mirrored_shifted.get(o.data.as_pointer(), 0) > 0 for o in group):
            # When stacked islands were already offset to [1, 2] U under --method keep, keep their [0, 1] layout
            # unless pack != 'shared'/explicit repack is needed without touching U >= 1.0 islands.
            continue
        _pack_object_group(group, margin, shape, rotate_method)

    if offset_mirrored and not preserve_uv0:
        off_by_mesh = {
            ob.data.as_pointer(): pre_mirrored_shifted.get(ob.data.as_pointer(), 0) + _offset_mirrored_islands(ob)
            for ob in unique_obs
        }
        for ob in obs:
            report.setdefault(ob.name, {})["mirrored_islands_offset"] = off_by_mesh[ob.data.as_pointer()]

    if lightmap:
        for ob in unique_obs:
            uvs = ob.data.uv_layers
            lm = uvs.get(LIGHTMAP_UV_NAME) or uvs.new(name=LIGHTMAP_UV_NAME)
            uvs.active = lm
            bx.select_only([ob])
            bpy.ops.object.mode_set(mode="EDIT")
            bpy.ops.mesh.select_all(action="SELECT")
            bpy.ops.uv.lightmap_pack(
                PREF_CONTEXT="ALL_FACES",
                PREF_PACK_IN_ONE=False,
                PREF_MARGIN_DIV=0.05,
            )
            bpy.ops.uv.select_all(action="SELECT")
            bpy.ops.uv.pack_islands(
                rotate=True,
                rotate_method="AXIS_ALIGNED",
                scale=True,
                shape_method="AABB",
                margin_method="FRACTION",
                margin=margin,
            )
            bpy.ops.object.mode_set(mode="OBJECT")

        for ob in unique_obs:
            ptr = ob.data.as_pointer()
            uvs = ob.data.uv_layers
            if preserve_uv0 and ptr in saved_uv0_coords and len(uvs) > 0 and uvs[0].name != LIGHTMAP_UV_NAME:
                uvs[0].uv.foreach_set("vector", saved_uv0_coords[ptr])
            act = saved_active.get(ptr)
            if act and act in uvs:
                uvs.active = uvs[act]
            ren = saved_render.get(ptr)
            if ren and ren in uvs:
                uvs[ren].active_render = True

    for ob in obs:
        uvs = ob.data.uv_layers
        uv_names = [u.name for u in uvs]
        active_name = uvs.active.name if uvs.active else uv_names[0]
        render_name = next((u.name for u in uvs if u.active_render), None)
        entry = report.setdefault(ob.name, {})
        entry["uv_maps"] = uv_names
        entry["active_uv"] = active_name
        entry["active_render_uv"] = render_name
        entry["active_uv_area"] = _uv_coverage(ob, active_name)
        entry["uv0_area"] = entry["active_uv_area"] if active_name == uv_names[0] else _uv_coverage(ob, uv_names[0])
        if lightmap and LIGHTMAP_UV_NAME in uv_names:
            entry["lightmap_uv"] = LIGHTMAP_UV_NAME
            entry["lightmap_uv_index"] = uv_names.index(LIGHTMAP_UV_NAME)
            entry["uv0_preserved"] = preserve_uv0

    out_res: dict[str, object] = {
        "ok": True,
        "method": eff_method,
        "pack": eff_pack,
        "rotate_method": rotate_method,
        "rectify": bool(rectify and not preserve_uv0),
        "res": res,
        "margin_px": margin_px,
        "margin_fraction": round(margin, 5),
        "objects": report,
        "warnings": warnings,
    }
    if lightmap:
        out_res["uv0_preserved"] = preserve_uv0
    return out_res


if __name__ == "__main__":
    p = bx.add_common(bx.parser(__doc__))
    p.add_argument("--method", default=None, choices=list(UNWRAP_METHODS),
                   help="unwrap method (default: keep when --lightmap without --pack, seams with --seams-from-sharp, else smart)")
    p.add_argument("--angle", type=float, default=66.0, help="projection angle threshold in degrees")
    p.add_argument("--seams-from-sharp", type=float, default=None,
                   help="mark seams on explicit sharp edges and dihedral angles > DEG")
    p.add_argument("--rectify", action="store_true",
                   help="straighten quad-grid/cylindrical/belt UV islands in bmesh (aligning +Z -> +V)")
    p.add_argument("--res", type=int, default=2048, help="target texture resolution for pixel margin")
    p.add_argument("--margin-px", type=int, default=8, help="mip-safe island padding in pixels")
    p.add_argument("--pack", default=None, choices=list(PACK_MODES),
                   help="atlas packing grouping across target objects (default: none when --lightmap-only/--lightmap, else shared)")
    p.add_argument("--rotate-method", default="CARDINAL", choices=list(ROTATE_METHODS),
                   help="island rotation mode during packing (CARDINAL default avoids diagonal staircase aliasing)")
    p.add_argument("--offset-mirrored", action="store_true",
                   help="offset stacked/mirrored duplicate UV islands in [0, 1] by +1.0 U")
    p.add_argument("--lightmap", action="store_true",
                   help="generate non-overlapping UVMap_Lightmap with exact pixel margin (preserves UV0 by default)")
    p.add_argument("--lightmap-only", action="store_true",
                   help="generate UVMap_Lightmap while guaranteeing zero modifications to UV0")
    p.add_argument("--shape", default="AABB", choices=["AABB", "CONVEX", "CONCAVE"],
                   help="pack shape (AABB fastest; CONCAVE tightest but slower)")
    bx.cli(run, p)
