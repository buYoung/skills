"""Generate watertight game collision proxies (box, sphere, capsule, single convex, or concave-to-multi-convex UCX_*).

Implements recursive concavity-notch plane decomposition for concave assets (L-shapes, U-arches,
doorways, chairs, hollow open-top crates): measures volumetric and surface-notch concavity against
each piece's 3D convex hull, evaluates interior reflex-edge supporting planes and curved-notch
dihedral bisector planes, bisects + caps into watertight sub-volumes, and extracts strictly convex
watertight hulls (`<= max_verts`, zero concave protrusions) with clean `(1, 1, 1)` transforms.

Usage:
  blender -b asset.blend -P make_colliders.py -- [--objects SM_Arch]
      [--mode auto|decompose|convex|box|sphere|capsule] [--max-hulls 8]
      [--concavity-tol 0.02] [--max-verts 255] [--planar-deg 4.0]
      [--scheme prefix|suffix] [--collection COL_Collision] [--merge-sources] [--save out.blend]
  MCP: import make_colliders; print(make_colliders.run(objects=["SM_Arch"], mode="decompose"))
"""
from __future__ import annotations

import math
import os
import re
import sys
from collections import defaultdict

import bmesh
import bpy
import numpy as np
from mathutils import Matrix, Vector
from mathutils.bvhtree import BVHTree

sys.dont_write_bytecode = True  # before the first local import on a raw Blender -P invocation
sys.path.insert(0, os.path.dirname(__file__))
import _bpyx as bx  # noqa: E402

MODES = ("auto", "decompose", "convex", "box", "sphere", "capsule")
SCHEMES = ("prefix", "suffix")
PREFIX_BY_KIND = {"convex": "UCX", "decompose": "UCX", "box": "UBX", "sphere": "USP", "capsule": "UCP"}
_COLLIDER_NAME_RE = re.compile(r"^(?:UCX|UBX|USP|UCP)_|_COL(?:_\d+)?$", re.IGNORECASE)
_HELPER_NAME_RE = re.compile(r"^(?:PREVIEW_|WGT[-_]|RIG[_-])|_(?:high|cage|guide)(?:\.\d+)?$", re.IGNORECASE)
_LOD_SUFFIX_RE = re.compile(r"_LOD\d+$")


def _is_collider_or_helper(ob: bpy.types.Object) -> bool:
    if bool(ob.get("generated_collider")) or bool(ob.get("generated_lod")):
        return True
    if _COLLIDER_NAME_RE.search(ob.name) or _HELPER_NAME_RE.search(ob.name):
        return True
    if re.search(r"_LOD[1-9]\d*$", ob.name):
        return True
    return False


def _clean_base_name(name: str) -> str:
    return _LOD_SUFFIX_RE.sub("", name)


def _ensure_collection(name: str) -> bpy.types.Collection:
    col = bpy.data.collections.get(name) or bpy.data.collections.new(name)
    if col.name not in bpy.context.scene.collection.children:
        bpy.context.scene.collection.children.link(col)
    return col


def _bmesh_signed_volume(bm: bmesh.types.BMesh) -> float:
    if len(bm.faces) < 4 or len(bm.verts) < 4:
        return 0.0
    bm_t = bm.copy()
    try:
        bmesh.ops.triangulate(bm_t, faces=bm_t.faces[:])
        bm_t.verts.ensure_lookup_table()
        if not bm_t.verts:
            return 0.0
        origin = bm_t.verts[0].co.copy()
        vol = 0.0
        for f in bm_t.faces:
            a, b, c = (v.co - origin for v in f.verts)
            vol += a.dot(b.cross(c)) / 6.0
        return abs(vol)
    finally:
        bm_t.free()


def _bmesh_bounds(bm: bmesh.types.BMesh) -> tuple[Vector, Vector, float]:
    if not bm.verts:
        z = Vector((0.0, 0.0, 0.0))
        return z, z, 0.0
    xs = [v.co.x for v in bm.verts]
    ys = [v.co.y for v in bm.verts]
    zs = [v.co.z for v in bm.verts]
    lo = Vector((min(xs), min(ys), min(zs)))
    hi = Vector((max(xs), max(ys), max(zs)))
    return lo, hi, (hi - lo).length


def _convex_hull_bmesh(coords: list[Vector]) -> bmesh.types.BMesh:
    """Build a clean outward-wound watertight convex hull BMesh from 3D `coords`."""
    bm = bmesh.new()
    if len(coords) < 4:
        return bm
    for c in coords:
        bm.verts.new(c)
    bmesh.ops.remove_doubles(bm, verts=bm.verts[:], dist=1e-6)
    if len(bm.verts) < 4:
        return bm
    res = bmesh.ops.convex_hull(bm, input=bm.verts[:], use_existing_faces=False)
    drop_verts = [
        ele for ele in (set(res.get("geom_interior", ())) | set(res.get("geom_unused", ())))
        if isinstance(ele, bmesh.types.BMVert) and ele.is_valid
    ]
    if drop_verts:
        bmesh.ops.delete(bm, geom=drop_verts, context="VERTS")
    loose_edges = [e for e in bm.edges if not e.link_faces]
    if loose_edges:
        bmesh.ops.delete(bm, geom=loose_edges, context="EDGES")
    loose_verts = [v for v in bm.verts if not v.link_faces]
    if loose_verts:
        bmesh.ops.delete(bm, geom=loose_verts, context="VERTS")
    if bm.faces:
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    bm.verts.ensure_lookup_table()
    bm.edges.ensure_lookup_table()
    bm.faces.ensure_lookup_table()
    return bm


def _select_extremal_points(coords: list[Vector], target_count: int) -> list[Vector]:
    """Select up to `target_count` extremal support points preserving outer silhouette."""
    if len(coords) <= target_count:
        return coords
    pts = np.array([(p.x, p.y, p.z) for p in coords], dtype=np.float64)
    n = pts.shape[0]
    chosen: list[int] = []
    seen: set[int] = set()

    # Seed with the 6 axis-aligned extrema + 8 octant diagonal extrema.
    dirs = [
        (1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1),
        (1, 1, 1), (1, 1, -1), (1, -1, 1), (1, -1, -1),
        (-1, 1, 1), (-1, 1, -1), (-1, -1, 1), (-1, -1, -1),
    ]
    for dx, dy, dz in dirs:
        if len(chosen) >= target_count:
            break
        idx = int(np.argmax(pts[:, 0] * dx + pts[:, 1] * dy + pts[:, 2] * dz))
        if idx not in seen:
            seen.add(idx)
            chosen.append(idx)

    if not chosen:
        chosen.append(0)
        seen.add(0)

    # Farthest-point sampling from chosen hull seeds up to `target_count`.
    min_d2 = np.full(n, np.inf, dtype=np.float64)
    for idx in chosen:
        diff = pts - pts[idx]
        d2 = np.einsum("ij,ij->i", diff, diff)
        min_d2 = np.minimum(min_d2, d2)

    while len(chosen) < target_count:
        nxt = int(np.argmax(min_d2))
        if nxt in seen or min_d2[nxt] <= 1e-14:
            break
        seen.add(nxt)
        chosen.append(nxt)
        diff = pts - pts[nxt]
        d2 = np.einsum("ij,ij->i", diff, diff)
        min_d2 = np.minimum(min_d2, d2)

    return [Vector(pts[i]) for i in chosen]


def _finalize_strict_convex_hull(
    coords: list[Vector],
    max_verts: int,
    planar_deg: float,
    initial=None,
) -> bmesh.types.BMesh:
    """Extract a guaranteed-convex watertight hull (`<= max_verts`) via dissolve + convex_hull projection."""
    bm = initial if initial is not None else _convex_hull_bmesh(coords)
    try:
        if len(bm.verts) < 4 or len(bm.faces) < 4:
            return bm
        # Step 1: Prune redundant vertices on nearly coplanar facets, then re-wrap with exact convex_hull
        # so no non-planar dissolved n-gon can ever create a >1e-4 reflex crease!
        if planar_deg > 0.0 and len(bm.verts) > 8:
            bm_work = bm.copy()
            try:
                bmesh.ops.dissolve_limit(
                    bm_work,
                    angle_limit=math.radians(planar_deg),
                    verts=bm_work.verts[:],
                    edges=bm_work.edges[:],
                )
                surviving = [v.co.copy() for v in bm_work.verts if v.link_faces]
            finally:
                bm_work.free()
            if len(surviving) >= 4:
                bm_re = _convex_hull_bmesh(surviving)
                if len(bm_re.verts) >= 4 and len(bm_re.faces) >= 4:
                    bm.free()
                    bm = bm_re
                else:
                    bm_re.free()

        # Step 2: Enforce hard engine vertex cap (`max_verts`) via extremal support-point subset + convex_hull.
        if len(bm.verts) > max_verts:
            hull_pts = [v.co.copy() for v in bm.verts]
            capped_pts = _select_extremal_points(hull_pts, max_verts)
            bm_cap = _convex_hull_bmesh(capped_pts)
            if len(bm_cap.verts) >= 4 and len(bm_cap.faces) >= 4:
                bm.free()
                bm = bm_cap
            else:
                bm_cap.free()

        # Merge strictly coplanar triangles (`<= 0.05 deg`) for clean flat quads/polygons without warping planes.
        bmesh.ops.dissolve_limit(
            bm,
            angle_limit=math.radians(0.05),
            verts=bm.verts[:],
            edges=bm.edges[:],
        )
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
        bm.verts.ensure_lookup_table()
        bm.faces.ensure_lookup_table()
        return bm
    except Exception:
        bm.free()
        raise


def _separate_bmesh_islands(bm: bmesh.types.BMesh) -> list[bmesh.types.BMesh]:
    """Split `bm` into one independent `BMesh` per connected vertex/edge component."""
    bm.verts.ensure_lookup_table()
    bm.edges.ensure_lookup_table()
    bm.faces.ensure_lookup_table()
    n = len(bm.verts)
    if n == 0 or not bm.faces:
        return []
    parent = list(range(n))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for e in bm.edges:
        ra, rb = find(e.verts[0].index), find(e.verts[1].index)
        if ra != rb:
            parent[ra] = rb

    faces_by_root: dict[int, list[bmesh.types.BMFace]] = defaultdict(list)
    for f in bm.faces:
        faces_by_root[find(f.verts[0].index)].append(f)

    if len(faces_by_root) <= 1:
        cp = bm.copy()
        cp.verts.ensure_lookup_table()
        cp.edges.ensure_lookup_table()
        cp.faces.ensure_lookup_table()
        return [cp]

    out: list[bmesh.types.BMesh] = []
    for root_faces in faces_by_root.values():
        sub = bmesh.new()
        vmap: dict[int, bmesh.types.BMVert] = {}
        for f in root_faces:
            f_verts = []
            for v in f.verts:
                nv = vmap.get(v.index)
                if nv is None:
                    nv = sub.verts.new(v.co)
                    vmap[v.index] = nv
                f_verts.append(nv)
            try:
                nf = sub.faces.new(f_verts)
                nf.normal_update()
            except ValueError:
                pass
        if len(sub.faces) >= 1 and len(sub.verts) >= 3:
            sub.verts.ensure_lookup_table()
            sub.edges.ensure_lookup_table()
            sub.faces.ensure_lookup_table()
            out.append(sub)
        else:
            sub.free()
    return out


def _ensure_watertight_piece(bm: bmesh.types.BMesh, min_thickness: float = 0.02) -> None:
    """Close open boundary holes (`len(link_faces) == 1`) or thicken single-sided sheets into closed solids."""
    bmesh.ops.remove_doubles(bm, verts=bm.verts[:], dist=1e-5)
    bmesh.ops.dissolve_degenerate(bm, edges=bm.edges[:], dist=1e-6)
    # Remove exact duplicate internal partition faces sharing identical vertex sets.
    seen_fsets: dict[frozenset[int], bmesh.types.BMFace] = {}
    dup_faces: list[bmesh.types.BMFace] = []
    bm.verts.ensure_lookup_table()
    for f in bm.faces:
        key = frozenset(v.index for v in f.verts)
        if key in seen_fsets:
            dup_faces.append(f)
            dup_faces.append(seen_fsets[key])
        else:
            seen_fsets[key] = f
    if dup_faces:
        bmesh.ops.delete(bm, geom=list(set(dup_faces)), context="FACES")

    open_edges = [e for e in bm.edges if len(e.link_faces) == 1]
    if open_edges:
        bmesh.ops.holes_fill(bm, edges=open_edges, sides=0)
    still_open = any(len(e.link_faces) == 1 for e in bm.edges)
    if still_open or len(bm.faces) < 4:
        bmesh.ops.solidify(bm, geom=bm.faces[:], thickness=min_thickness)
        bmesh.ops.remove_doubles(bm, verts=bm.verts[:], dist=1e-5)
    if bm.faces:
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    bm.verts.ensure_lookup_table()
    bm.edges.ensure_lookup_table()
    bm.faces.ensure_lookup_table()


def _measure_piece_concavity(bm: bmesh.types.BMesh, root_diag: float, hull_bm=None) -> tuple[float, float, float]:
    """Measure (concavity_metric, piece_vol, hull_vol) of `bm` against its 3D convex hull.

    Combines normalized volumetric excess `(vol_hull - vol_piece)**(1/3) / root_diag` with outward
    surface-notch ray depth from interior/concave faces of `bm` to the outer convex hull envelope.
    """
    if len(bm.verts) < 4 or len(bm.faces) < 4 or root_diag <= 1e-7:
        return 0.0, 0.0, 0.0

    owns_hull = hull_bm is None
    if owns_hull:
        hull_bm = _convex_hull_bmesh([v.co.copy() for v in bm.verts])
    try:
        if len(hull_bm.faces) < 4:
            return 0.0, 0.0, 0.0
        vol_h = _bmesh_signed_volume(hull_bm)
        is_manifold = all(len(e.link_faces) == 2 for e in bm.edges)
        vol_p = min(_bmesh_signed_volume(bm), vol_h) if is_manifold else vol_h
        vol_excess = max(0.0, vol_h - vol_p)
        if is_manifold and vol_h > 1e-12 and (vol_excess / vol_h) < 5e-3:
            return 0.0, vol_p, vol_h
        vol_metric = ((vol_excess ** (1.0 / 3.0)) / root_diag * 0.45) if is_manifold else 0.0

        # Build BVHTree on triangulated convex hull and triangulated piece to measure true open notch depth.
        hull_t = hull_bm.copy()
        piece_t = bm.copy()
        max_notch = 0.0
        try:
            bmesh.ops.triangulate(hull_t, faces=hull_t.faces[:])
            hull_t.verts.ensure_lookup_table()
            hull_t.faces.ensure_lookup_table()
            h_verts = [v.co.copy() for v in hull_t.verts]
            h_tris = [tuple(v.index for v in f.verts) for f in hull_t.faces]
            if not h_tris:
                return vol_metric, vol_p, vol_h
            hull_bvh = BVHTree.FromPolygons(h_verts, h_tris, epsilon=0.0)

            bmesh.ops.triangulate(piece_t, faces=piece_t.faces[:])
            piece_t.verts.ensure_lookup_table()
            piece_t.faces.ensure_lookup_table()
            p_verts = [v.co.copy() for v in piece_t.verts]
            p_tris = [tuple(v.index for v in f.verts) for f in piece_t.faces]
            piece_bvh = BVHTree.FromPolygons(p_verts, p_tris, epsilon=0.0) if p_tris else None

            faces_list = list(bm.faces)
            step = max(1, len(faces_list) // 160)
            ray_eps = max(root_diag * 1e-4, 1e-5)
            for f in faces_list[::step]:
                if f.calc_area() < 1e-10 or f.normal.length < 0.5:
                    continue
                cen = f.calc_center_median()
                nrm = f.normal
                _, _, _, d_near_h = hull_bvh.find_nearest(cen)
                if d_near_h is not None and d_near_h <= root_diag * 2e-3:
                    continue
                # Cast outward ray along +f.normal: open cavity/notch depth to outer convex hull!
                origin = cen + nrm * ray_eps
                h_loc, _, _, h_dist = hull_bvh.ray_cast(origin, nrm)
                if h_loc is None or h_dist is None:
                    if d_near_h is not None:
                        max_notch = max(max_notch, float(d_near_h))
                    continue
                if piece_bvh is not None:
                    p_loc, _, _, p_dist = piece_bvh.ray_cast(origin, nrm)
                    if p_loc is not None and p_dist is not None and p_dist < h_dist:
                        # Opposing wall of a doorway/arch/crate cavity: notch span is min(p_dist, d_near_h * 2).
                        notch_d = float(d_near_h) if d_near_h is not None else float(p_dist) * 0.5
                        max_notch = max(max_notch, notch_d)
                        continue
                max_notch = max(max_notch, float(h_dist))
        finally:
            hull_t.free()
            piece_t.free()

        surf_metric = max_notch / root_diag
        return max(surf_metric, vol_metric), vol_p, vol_h
    finally:
        if owns_hull:
            hull_bm.free()


def _reflex_edges_and_candidate_planes(
    bm: bmesh.types.BMesh,
    root_diag: float,
    max_candidates: int = 24,
) -> tuple[list[tuple[Vector, Vector, float]], float, list[tuple[Vector, Vector]]]:
    """Identify interior concave reflex edges and build deduplicated candidate splitting planes.

    Returns (reflex_edge_specs, total_reflex_length, candidate_planes[(plane_co, plane_no)]).
    """
    reflex_specs: list[tuple[Vector, Vector, float, Vector, Vector, Vector]] = []
    total_reflex_len = 0.0
    nudge = max(root_diag * 2e-5, 2e-5)

    for e in bm.edges:
        if len(e.link_faces) != 2:
            continue
        f0, f1 = e.link_faces[0], e.link_faces[1]
        if f0.calc_area() < 1e-10 or f1.calc_area() < 1e-10:
            continue
        n0, n1 = f0.normal, f1.normal
        if n0.length < 0.5 or n1.length < 0.5:
            continue
        c0, c1 = f0.calc_center_median(), f1.calc_center_median()
        # Reflex (concave) dihedral check: adjacent face center lies in front of (+n0) plane!
        if (c1 - c0).dot(n0) <= 1e-4 and (c0 - c1).dot(n1) <= 1e-4:
            continue
        angle = math.acos(max(-1.0, min(1.0, n0.dot(n1))))
        if angle < math.radians(4.0):
            continue
        elen = e.calc_length()
        if elen <= 1e-6:
            continue
        total_reflex_len += elen
        mid = (e.verts[0].co + e.verts[1].co) * 0.5
        edir = (e.verts[1].co - e.verts[0].co).normalized()
        weight = elen * math.sin(min(angle, math.pi * 0.5))
        reflex_specs.append((mid, edir, weight, n0.copy(), n1.copy(), elen))

    reflex_specs.sort(key=lambda item: item[2], reverse=True)
    raw_planes: list[tuple[float, Vector, Vector]] = []

    for mid, edir, weight, n0, n1, _ in reflex_specs[:64]:
        # Family A: Supporting face-extension planes nudged into the open notch (+n_f) so bisect never
        # lands degenerately on face vertices and cleanly amputates protruding arms/walls.
        raw_planes.append((weight * 1.3, mid + n0 * nudge, n0))
        raw_planes.append((weight * 1.3, mid + n1 * nudge, n1))
        # Family B: Radial dihedral bisector plane ONLY for shallow curved reflex arches (< 55 deg),
        # never diagonalizing 90-deg box/room/crate corners across open interior cavities.
        face_ang = math.acos(max(-1.0, min(1.0, n0.dot(n1))))
        if face_ang < math.radians(55.0):
            bis = n0 + n1
            if bis.length > 1e-4:
                wedge_no = edir.cross(bis)
                if wedge_no.length > 1e-4:
                    raw_planes.append((weight * 0.95, mid.copy(), wedge_no.normalized()))

    # Family C: Principal AABB mid-planes as fallback when curved smooth surfaces lack sharp reflex edges.
    lo, hi, _ = _bmesh_bounds(bm)
    cen = (lo + hi) * 0.5
    spans = hi - lo
    for ax_i, ax_vec in enumerate((Vector((1, 0, 0)), Vector((0, 1, 0)), Vector((0, 0, 1)))):
        raw_planes.append((float(spans[ax_i]) * 0.1, cen.copy(), ax_vec))

    raw_planes.sort(key=lambda item: item[0], reverse=True)
    dedup: list[tuple[Vector, Vector]] = []
    seen_keys: set[tuple[int, int, int, int]] = set()
    inv_d = 1.0 / max(root_diag, 1e-5)

    for _, co, no in raw_planes:
        nn = no.normalized()
        # Canonicalize sign so (co, +nn) and (co, -nn) deduplicate to the same geometric plane.
        canon = nn if (nn.x > 1e-4 or (abs(nn.x) <= 1e-4 and (nn.y > 1e-4 or (abs(nn.y) <= 1e-4 and nn.z >= 0)))) else -nn
        offset = co.dot(canon) * inv_d
        key = (int(round(canon.x * 25)), int(round(canon.y * 25)), int(round(canon.z * 25)), int(round(offset * 80)))
        if key in seen_keys:
            continue
        seen_keys.add(key)
        dedup.append((co, nn))
        if len(dedup) >= max_candidates:
            break

    edge_summary = [(m, n0 + n1, elen) for m, _, _, n0, n1, elen in reflex_specs]
    return edge_summary, total_reflex_len, dedup


def _cap_cut_loops_watertight(
    work: bmesh.types.BMesh,
    cut_edges: list[bmesh.types.BMEdge],
    cap_no: Vector,
) -> None:
    """Triangulate planar `cut_edges` in an isolated wire BMesh so `BLI_scanfill` honors inner holes."""
    if not cut_edges:
        return
    cap_bm = bmesh.new()
    try:
        work_to_cap: dict[int, bmesh.types.BMVert] = {}
        cap_to_work: dict[int, bmesh.types.BMVert] = {}
        for e in cut_edges:
            v0, v1 = e.verts[0], e.verts[1]
            cv0 = work_to_cap.get(v0.index)
            if cv0 is None:
                cv0 = cap_bm.verts.new(v0.co)
                work_to_cap[v0.index] = cv0
                cap_to_work[cv0.index] = v0
            cv1 = work_to_cap.get(v1.index)
            if cv1 is None:
                cv1 = cap_bm.verts.new(v1.co)
                work_to_cap[v1.index] = cv1
                cap_to_work[cv1.index] = v1
            try:
                cap_bm.edges.new((cv0, cv1))
            except ValueError:
                pass
        cap_bm.verts.ensure_lookup_table()
        cap_bm.edges.ensure_lookup_table()
        # Because every edge in `cap_bm` has 0 linked faces, BLI_scanfill triangulates disconnected
        # islands AND annular hole loops cleanly via even-odd boundary winding.
        bmesh.ops.triangle_fill(
            cap_bm,
            use_beauty=True,
            use_dissolve=False,
            edges=cap_bm.edges[:],
            normal=cap_no,
        )
        # Re-index cap_bm verts to map cleanly back onto `work` verts by exact coordinate/identity.
        inv_map = {cv: wv for wv, cv in ((cap_to_work_v, work_to_cap[w_idx]) for w_idx, cap_to_work_v in ((v.index, v) for v in [e.verts[0] for e in cut_edges] + [e.verts[1] for e in cut_edges]) if w_idx in work_to_cap)}
        for cf in cap_bm.faces:
            w_verts = [inv_map.get(cv) for cv in cf.verts]
            if any(wv is None for wv in w_verts):
                continue
            # Orient cap face outward (`cap_no`)
            if len(w_verts) >= 3:
                p0, p1, p2 = w_verts[0].co, w_verts[1].co, w_verts[2].co
                if (p1 - p0).cross(p2 - p0).dot(cap_no) < 0.0:
                    w_verts = list(reversed(w_verts))
            try:
                work.faces.new(w_verts)
            except ValueError:
                pass
    finally:
        cap_bm.free()


def _bisect_and_cap_piece(
    bm: bmesh.types.BMesh,
    plane_co: Vector,
    plane_no: Vector,
    keep_positive: bool,
) -> list[bmesh.types.BMesh]:
    """Slice `bm` with `(plane_co, plane_no)` keeping one half-space, cap cut loops with `BLI_scanfill`, and split islands."""
    work = bm.copy()
    try:
        geom_all = work.verts[:] + work.edges[:] + work.faces[:]
        res = bmesh.ops.bisect_plane(
            work,
            geom=geom_all,
            dist=1e-6,
            plane_co=plane_co,
            plane_no=plane_no,
            clear_outer=not keep_positive,
            clear_inner=keep_positive,
        )
        if not work.faces or len(work.verts) < 4:
            return []

        work.verts.ensure_lookup_table()
        work.edges.ensure_lookup_table()
        cut_edges = [
            ele for ele in res.get("geom_cut", ())
            if isinstance(ele, bmesh.types.BMEdge) and ele.is_valid and len(ele.link_faces) == 1
        ]
        if not cut_edges:
            cut_edges = [e for e in work.edges if len(e.link_faces) == 1]

        if cut_edges:
            cap_no = -plane_no if keep_positive else plane_no
            _cap_cut_loops_watertight(work, cut_edges, cap_no)

        loose_e = [e for e in work.edges if not e.link_faces]
        if loose_e:
            bmesh.ops.delete(work, geom=loose_e, context="EDGES")
        loose_v = [v for v in work.verts if not v.link_faces]
        if loose_v:
            bmesh.ops.delete(work, geom=loose_v, context="VERTS")

        if not work.faces or len(work.verts) < 4:
            return []

        islands = _separate_bmesh_islands(work)
        valid: list[bmesh.types.BMesh] = []
        for isl in islands:
            if len(isl.verts) >= 4 and len(isl.faces) >= 4:
                bmesh.ops.recalc_face_normals(isl, faces=isl.faces[:])
                valid.append(isl)
            else:
                isl.free()
        return valid
    finally:
        work.free()


def _split_piece_by_plane(bm: bmesh.types.BMesh, plane_co: Vector, plane_no: Vector) -> list[bmesh.types.BMesh]:
    pos = _bisect_and_cap_piece(bm, plane_co, plane_no, keep_positive=True)
    neg = _bisect_and_cap_piece(bm, plane_co, plane_no, keep_positive=False)
    if not pos or not neg:
        for p in pos + neg:
            p.free()
        return []
    return pos + neg


def _decompose_concave_bmesh(
    src_bm: bmesh.types.BMesh,
    max_hulls: int,
    concavity_tol: float,
) -> tuple[list[bmesh.types.BMesh], float, float]:
    """Best-first recursive concavity-notch plane decomposition into `<= max_hulls` sub-volumes."""
    _, _, root_diag = _bmesh_bounds(src_bm)
    if root_diag <= 1e-6:
        return [], 0.0, 0.0

    initial_islands = _separate_bmesh_islands(src_bm)
    for isl in initial_islands:
        _ensure_watertight_piece(isl, min_thickness=max(root_diag * 0.015, 0.01))

    # Measure initial root concavity against a single global convex hull.
    all_coords = [v.co.copy() for isl in initial_islands for v in isl.verts]
    global_hull = _convex_hull_bmesh(all_coords)
    try:
        global_hull_vol = _bmesh_signed_volume(global_hull)
    finally:
        global_hull.free()
    total_src_vol = sum(_bmesh_signed_volume(isl) for isl in initial_islands)
    concavity_before, _, _ = _measure_piece_concavity(src_bm, root_diag)
    if len(initial_islands) > 1:
        concavity_before = max(
            concavity_before,
            ((max(0.0, global_hull_vol - total_src_vol)) ** (1.0 / 3.0)) / root_diag * 0.5,
        )

    # If more initial disconnected islands exist than `max_hulls`, merge smallest neighbors into `max_hulls` groups.
    while len(initial_islands) > max_hulls:
        initial_islands.sort(key=lambda b: _bmesh_bounds(b)[2], reverse=True)
        keep = initial_islands[: max_hulls - 1]
        tail = initial_islands[max_hulls - 1 :]
        merged = bmesh.new()
        for t in tail:
            me_tmp = bpy.data.meshes.new("__tmp_merge")
            t.to_mesh(me_tmp)
            merged.from_mesh(me_tmp)
            bpy.data.meshes.remove(me_tmp)
            t.free()
        merged.verts.ensure_lookup_table()
        merged.faces.ensure_lookup_table()
        initial_islands = keep + [merged]

    # Each entry in `pieces`: dict(bm, concavity, vol_p, vol_h)
    pieces: list[dict] = []
    for isl in initial_islands:
        conc, vp, vh = _measure_piece_concavity(isl, root_diag)
        pieces.append({"bm": isl, "concavity": conc, "vol_p": vp, "vol_h": vh})

    min_piece_vol = max(global_hull_vol * 1e-5, 1e-9)
    unsplit_ids: set[int] = set()

    while len(pieces) < max_hulls:
        # Pick the splittable piece with highest concavity priority.
        splittable = [
            (idx, p)
            for idx, p in enumerate(pieces)
            if id(p["bm"]) not in unsplit_ids and p["concavity"] > concavity_tol
        ]
        if not splittable:
            break
        target_idx, target = max(
            splittable,
            key=lambda kv: kv[1]["concavity"] * max(kv[1]["vol_h"] ** (1.0 / 3.0), root_diag * 0.1),
        )
        t_bm: bmesh.types.BMesh = target["bm"]
        before_vh = target["vol_h"]
        reflex_edges, total_reflex_len, candidates = _reflex_edges_and_candidate_planes(t_bm, root_diag)

        best_score = -1e9
        best_children: list[dict] | None = None
        remaining_slots = max_hulls - len(pieces) + 1

        for p_co, p_no in candidates:
            sub_bms = _split_piece_by_plane(t_bm, p_co, p_no)
            if len(sub_bms) < 2:
                for sb in sub_bms:
                    sb.free()
                continue
            # Filter tiny sliver chips
            kept_subs: list[bmesh.types.BMesh] = []
            for sb in sub_bms:
                if _bmesh_signed_volume(sb) >= min_piece_vol or _bmesh_bounds(sb)[2] >= root_diag * 0.03:
                    kept_subs.append(sb)
                else:
                    sb.free()
            if len(kept_subs) < 2 or len(kept_subs) > remaining_slots:
                for sb in kept_subs:
                    sb.free()
                continue

            child_infos: list[dict] = []
            after_vh = 0.0
            any_convex_child = False
            for sb in kept_subs:
                c_val, c_vp, c_vh = _measure_piece_concavity(sb, root_diag)
                after_vh += c_vh
                if c_val <= concavity_tol:
                    any_convex_child = True
                child_infos.append({"bm": sb, "concavity": c_val, "vol_p": c_vp, "vol_h": c_vh})

            vol_gain = (before_vh - after_vh) / max(before_vh, 1e-9)
            resolved_len = sum(
                elen for emid, _, elen in reflex_edges if abs((emid - p_co).dot(p_no)) <= root_diag * 0.015
            )
            reflex_ratio = resolved_len / max(total_reflex_len, 1e-6)
            max_child_conc = max(ci["concavity"] for ci in child_infos)
            conc_drop = target["concavity"] - max_child_conc

            convex_child_count = sum(1 for ci in child_infos if ci["concavity"] <= concavity_tol)
            score = (
                4.5 * vol_gain
                + 1.8 * conc_drop
                + 1.4 * reflex_ratio
                + 1.1 * convex_child_count
                - 0.12 * max(0, len(child_infos) - 2)
            )
            if score > best_score and (vol_gain > 1e-4 or reflex_ratio > 0.05 or convex_child_count > 0):
                if best_children is not None:
                    for old_c in best_children:
                        old_c["bm"].free()
                best_score = score
                best_children = child_infos
            else:
                for ci in child_infos:
                    ci["bm"].free()

        if best_children is None:
            unsplit_ids.add(id(t_bm))
            continue

        t_bm.free()
        pieces.pop(target_idx)
        pieces.extend(best_children)

    concavity_after = max((p["concavity"] for p in pieces), default=0.0)
    # Deterministic spatial ordering (by Z, then X, then Y centroid) so UCX_<Asset>_00..NN indices stay stable.
    pieces.sort(key=lambda p: tuple(round(c, 4) for c in (_bmesh_bounds(p["bm"])[0] + _bmesh_bounds(p["bm"])[1]) * 0.5))
    return [p["bm"] for p in pieces], concavity_before, concavity_after


def _primitive_box_bmesh(lo: Vector, hi: Vector) -> bmesh.types.BMesh:
    bm = bmesh.new()
    span = hi - lo
    sx = max(span.x, 0.02)
    sy = max(span.y, 0.02)
    sz = max(span.z, 0.02)
    cen = (lo + hi) * 0.5
    bmesh.ops.create_cube(bm, size=1.0)
    bmesh.ops.scale(bm, vec=Vector((sx, sy, sz)), verts=bm.verts[:])
    bmesh.ops.translate(bm, vec=cen, verts=bm.verts[:])
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    return bm


def _primitive_sphere_bmesh(coords: list[Vector], max_verts: int) -> bmesh.types.BMesh:
    pts = np.array([(c.x, c.y, c.z) for c in coords], dtype=np.float64)
    lo = pts.min(axis=0)
    hi = pts.max(axis=0)
    cen = (lo + hi) * 0.5
    radius = max(float(np.linalg.norm(pts - cen, axis=1).max()), 0.02)
    subdiv = 1 if max_verts < 42 else 2  # subdiv=2 -> 42 vertices before any further hull reduction
    bm = bmesh.new()
    bmesh.ops.create_icosphere(bm, subdivisions=subdiv, radius=radius)
    bmesh.ops.translate(bm, vec=Vector(cen), verts=bm.verts[:])
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    return bm


def _primitive_capsule_bmesh(coords: list[Vector], max_verts: int) -> bmesh.types.BMesh:
    pts = np.array([(c.x, c.y, c.z) for c in coords], dtype=np.float64)
    lo = pts.min(axis=0)
    hi = pts.max(axis=0)
    cen = (lo + hi) * 0.5
    spans = hi - lo
    axis = int(np.argmax(spans))
    other = [i for i in range(3) if i != axis]
    radius = max(0.5 * float(max(spans[other[0]], spans[other[1]])), 0.02)
    half_h = max(0.5 * float(spans[axis]) - radius, 0.0)

    segs = 8 if max_verts < 48 else 12
    rings = 3
    cap_pts: list[Vector] = []
    for end_sign in (-1.0, 1.0):
        z_off = end_sign * half_h
        for r_i in range(rings + 1):
            phi = (math.pi * 0.5) * (r_i / rings)
            ring_r = radius * math.cos(phi)
            ring_z = z_off + end_sign * radius * math.sin(phi)
            n_ang = 1 if r_i == rings else segs
            for s_i in range(n_ang):
                theta = 2.0 * math.pi * s_i / segs
                local = [0.0, 0.0, 0.0]
                local[axis] = ring_z
                local[other[0]] = ring_r * math.cos(theta)
                local[other[1]] = ring_r * math.sin(theta)
                cap_pts.append(Vector(cen) + Vector(local))
    return _finalize_strict_convex_hull(cap_pts, max_verts=max_verts, planar_deg=0.0)


def _choose_auto_mode(bm: bmesh.types.BMesh, concavity_tol: float) -> str:
    lo, hi, diag = _bmesh_bounds(bm)
    conc, _, vol_h = _measure_piece_concavity(bm, diag)
    if conc > concavity_tol or len(_separate_bmesh_islands(bm)) > 1:
        for tmp in []:
            tmp.free()
        return "decompose"
    spans = sorted([max(hi.x - lo.x, 1e-5), max(hi.y - lo.y, 1e-5), max(hi.z - lo.z, 1e-5)])
    aabb_vol = spans[0] * spans[1] * spans[2]
    fill = vol_h / max(aabb_vol, 1e-9)
    if fill >= 0.88:
        return "box"
    # Near-isotropic sphere check
    if spans[2] / spans[0] <= 1.18 and abs(fill - (math.pi / 6.0)) <= 0.08:
        return "sphere"
    # Elongated cylinder/pole check
    if spans[2] / spans[1] >= 2.2 and spans[1] / spans[0] <= 1.2:
        return "capsule"
    return "convex"


def _collider_name(base: str, kind: str, idx: int, total: int, scheme: str) -> str:
    if scheme == "suffix":
        return f"{base}_COL" if total == 1 and idx == 0 else f"{base}_COL_{idx:02d}"
    prefix = PREFIX_BY_KIND.get(kind, "UCX")
    return f"{prefix}_{base}_{idx:02d}"


def _remove_proxy(ob):
    me = ob.data
    bpy.data.objects.remove(ob, do_unlink=True)
    if me is not None and me.users == 0:
        bpy.data.meshes.remove(me)


def _world_evaluated_bmesh(obs: list[bpy.types.Object], origin: Vector) -> bmesh.types.BMesh:
    """Combine evaluated deliverable geometry of `obs` in clean world-aligned coordinates relative to `origin`."""
    depsgraph = bpy.context.evaluated_depsgraph_get()
    combined = bmesh.new()
    shift = Matrix.Translation(-origin)
    for ob in obs:
        eval_ob = ob.evaluated_get(depsgraph)
        me = eval_ob.to_mesh()
        try:
            mw = eval_ob.matrix_world
            tmp = bmesh.new()
            try:
                tmp.from_mesh(me)
                # Strip any verified NPR outline faces so inverted shells never inflate collision hulls.
                attr = me.attributes.get("NPR_OutlineFace")
                if attr is not None and attr.domain == "FACE" and len(attr.data) == len(tmp.faces):
                    tmp.faces.ensure_lookup_table()
                    flags = [False] * len(tmp.faces)
                    if attr.data_type == "BOOLEAN":
                        attr.data.foreach_get("value", flags)
                    drop = [f for i, f in enumerate(tmp.faces) if flags[i]]
                    if drop:
                        bmesh.ops.delete(tmp, geom=drop, context="FACES")
                tmp.transform(shift @ mw)
                if mw.determinant() < 0:
                    bmesh.ops.reverse_faces(tmp, faces=tmp.faces[:])
                me_part = bpy.data.meshes.new("__tmp_col_src")
                tmp.to_mesh(me_part)
                combined.from_mesh(me_part)
                bpy.data.meshes.remove(me_part)
            finally:
                tmp.free()
        finally:
            eval_ob.to_mesh_clear()
    combined.verts.ensure_lookup_table()
    combined.edges.ensure_lookup_table()
    combined.faces.ensure_lookup_table()
    return combined


def run(
    objects=None,
    mode: str = "auto",
    max_hulls: int = 8,
    concavity_tol: float = 0.02,
    max_verts: int = 255,
    planar_deg: float = 4.0,
    scheme: str = "prefix",
    collection: str = "COL_Collision",
    merge_sources: bool = False,
) -> dict:
    bx.object_mode()
    bpy.context.view_layer.update()
    if mode not in MODES:
        raise ValueError(f"unknown --mode {mode!r}; choose from {MODES}")
    if scheme not in SCHEMES:
        raise ValueError(f"unknown --scheme {scheme!r}; choose from {SCHEMES}")
    max_hulls = int(max_hulls)
    max_verts = int(max_verts)
    concavity_tol = float(concavity_tol)
    planar_deg = float(planar_deg)
    if max_hulls < 1:
        raise ValueError(f"--max-hulls must be >= 1, got {max_hulls}")
    if max_verts < 4:
        raise ValueError(f"--max-verts must be >= 4, got {max_verts}")
    if concavity_tol < 0.0:
        raise ValueError(f"--concavity-tol must be >= 0.0, got {concavity_tol}")

    raw_obs = bx.objects(objects, types=("MESH",))
    if objects is not None:
        obs = raw_obs
    else:
        obs = [o for o in raw_obs if not _is_collider_or_helper(o)]
        if not obs:
            obs = [
                o for o in bpy.context.scene.objects
                if o is not None and o.type == "MESH" and o.visible_get() and not _is_collider_or_helper(o)
            ]
    if not obs:
        raise ValueError("no target render mesh objects found for collider generation")

    groups: list[tuple[str, Vector, list[bpy.types.Object]]] = []
    if merge_sources and len(obs) > 1:
        base = _clean_base_name(obs[0].name)
        origin = obs[0].matrix_world.translation.copy()
        groups.append((base, origin, obs))
    else:
        for ob in obs:
            groups.append((_clean_base_name(ob.name), ob.matrix_world.translation.copy(), [ob]))

    bases = {base for base, _, _ in groups}
    if len(bases) != len(groups):
        raise ValueError("input meshes resolve to duplicate collider names")
    previous = [o for o in bpy.data.objects if o.type == "MESH" and o.get("generated_collider")
                and o.get("collider_source") in bases]
    staged = {}
    meshes = []
    try:
        report = _stage_proxies(groups, mode, scheme, max_hulls, max_verts, concavity_tol, planar_deg, staged, meshes)
        col = _ensure_collection(collection)
        for proxy in staged.values():
            col.objects.link(proxy)
    except BaseException:
        for proxy in staged.values():
            bpy.data.objects.remove(proxy, do_unlink=True)
        for me in meshes:
            if me.users == 0:
                bpy.data.meshes.remove(me)
        raise

    for old in previous:
        _remove_proxy(old)
    for name, proxy in staged.items():
        proxy.name = name
        proxy.data.name = name
    bpy.context.view_layer.update()
    return {"ok": True, "collection": col.name, "created": list(staged), "assets": report}


def _stage_proxies(groups, mode, scheme, max_hulls, max_verts, concavity_tol, planar_deg, staged, meshes):
    report_per_asset: dict[str, dict] = {}
    for base, origin, grp_obs in groups:
        src_bm = _world_evaluated_bmesh(grp_obs, origin)
        try:
            if len(src_bm.verts) < 3:
                raise ValueError(f"{base!r}: source geometry has fewer than 3 vertices")
            lo, hi, diag = _bmesh_bounds(src_bm)
            coords = [v.co.copy() for v in src_bm.verts]
            chosen_mode = _choose_auto_mode(src_bm, concavity_tol) if mode == "auto" else mode

            hull_bms: list[bmesh.types.BMesh] = []
            initial = _convex_hull_bmesh(coords) if chosen_mode == "convex" else None
            try:
                conc_before, _, single_hull_vol = _measure_piece_concavity(src_bm, diag, initial)
            except BaseException:
                if initial is not None:
                    initial.free()
                raise
            conc_after = 0.0

            if chosen_mode == "box":
                hull_bms = [_primitive_box_bmesh(lo, hi)]
            elif chosen_mode == "sphere":
                hull_bms = [_primitive_sphere_bmesh(coords, max_verts=max_verts)]
            elif chosen_mode == "capsule":
                hull_bms = [_primitive_capsule_bmesh(coords, max_verts=max_verts)]
            elif chosen_mode == "convex":
                hull_bms = [_finalize_strict_convex_hull(coords, max_verts=max_verts, planar_deg=planar_deg, initial=initial)]
            elif chosen_mode == "decompose":
                sub_bms, conc_before, conc_after = _decompose_concave_bmesh(
                    src_bm, max_hulls=max_hulls, concavity_tol=concavity_tol
                )
                try:
                    for sb in sub_bms:
                        sub_coords = [v.co.copy() for v in sb.verts]
                        hb = _finalize_strict_convex_hull(sub_coords, max_verts=max_verts, planar_deg=planar_deg)
                        if len(hb.verts) >= 4 and len(hb.faces) >= 4:
                            hull_bms.append(hb)
                        else:
                            hb.free()
                finally:
                    for sb in sub_bms:
                        sb.free()
                if not hull_bms:
                    hull_bms = [_finalize_strict_convex_hull(coords, max_verts=max_verts, planar_deg=planar_deg)]

            created_hulls: list[dict] = []
            total_hull_vol = 0.0
            try:
                for idx, h_bm in enumerate(hull_bms):
                    cname = _collider_name(base, chosen_mode, idx, len(hull_bms), scheme)
                    existing = bpy.data.objects.get(cname)
                    if existing is not None and not (existing.type == "MESH" and existing.get("generated_collider")
                                                     and existing.get("collider_source") == base):
                        raise ValueError(f"refusing to overwrite unowned existing object {cname!r}")
                    if len(h_bm.verts) < 4 or len(h_bm.faces) < 4:
                        raise ValueError(f"{cname!r}: replacement hull is degenerate")

                    h_vol = _bmesh_signed_volume(h_bm)
                    total_hull_vol += h_vol
                    me = bpy.data.meshes.new("__collision_stage__")
                    meshes.append(me)
                    h_bm.to_mesh(me)
                    # Strip any accidental UV/color/material layers per collision-proxies.md rule 4.
                    while me.uv_layers:
                        me.uv_layers.remove(me.uv_layers[0])
                    me.materials.clear()
                    me.update()

                    col_ob = bpy.data.objects.new("__collision_stage__", me)
                    staged[cname] = col_ob
                    col_ob.location = origin.copy()
                    col_ob.rotation_euler = (0.0, 0.0, 0.0)
                    col_ob.scale = (1.0, 1.0, 1.0)
                    col_ob.display_type = "WIRE"
                    col_ob.hide_render = True
                    col_ob["generated_collider"] = True
                    col_ob["collider_source"] = base
                    col_ob["collider_mode"] = chosen_mode

                    me.calc_loop_triangles()
                    created_hulls.append({
                        "name": cname,
                        "verts": len(me.vertices),
                        "faces": len(me.polygons),
                        "tris": len(me.loop_triangles),
                        "volume": round(h_vol, 5),
                    })
            finally:
                for h_bm in hull_bms:
                    h_bm.free()

            report_per_asset[base] = {
                "mode": chosen_mode,
                "hull_count": len(created_hulls),
                "max_hull_verts": max((h["verts"] for h in created_hulls), default=0),
                "total_verts": sum(h["verts"] for h in created_hulls),
                "total_tris": sum(h["tris"] for h in created_hulls),
                "concavity_before": round(conc_before, 4),
                "concavity_after": round(conc_after, 4),
                "hull_volume_ratio": round(total_hull_vol / max(single_hull_vol, 1e-9), 4),
                "hulls": created_hulls,
            }
        finally:
            src_bm.free()

    return report_per_asset


if __name__ == "__main__":
    p = bx.add_common(bx.parser(__doc__))
    p.add_argument("--mode", default="auto", choices=MODES, help="collider generation strategy")
    p.add_argument("--max-hulls", type=int, default=8, help="maximum convex hulls per concave asset in decompose mode")
    p.add_argument("--concavity-tol", type=float, default=0.02, help="normalized concavity threshold to stop splitting")
    p.add_argument("--max-verts", type=int, default=255, help="vertex budget per convex hull (default 255; use the target cooker’s limit)")
    p.add_argument("--planar-deg", type=float, default=4.0, help="near-coplanar angle (deg) pruned before convex re-wrap")
    p.add_argument("--scheme", default="prefix", choices=SCHEMES, help="naming scheme: UCX_<Mesh>_00 or <Mesh>_COL_00")
    p.add_argument("--collection", default="COL_Collision", help="target collection for generated colliders")
    p.add_argument("--merge-sources", action="store_true", help="combine all passed --objects into one collider set")
    bx.cli(run, p)
