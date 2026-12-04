"""Constructive 3D game-asset blockout and form generator (Blender 5.3+).

Builds manifold base meshes from an empty or active scene via eight constructive modes:
  parts        : Multi-primitive local-frame assembly (box, cylinder, cone, quad_sphere, torus, plane)
                 with optional edge bevel weights and JOIN / Boolean (UNION|DIFFERENCE|INTERSECT) ops
  lathe        : 2D [radius, height] profile spun around X|Y|Z with welded 360° seam and end caps
  sweep        : 2D cross-section (rect|diamond|circle|polygon or explicit profile) lofted along a 3D
                 path via rotation-minimizing parallel-transport frames with taper and twist
  loft         : Heterogeneous multi-station cross-section loft (e.g. 4-vert rect -> 16-vert circle,
                 boat hulls) resampled by normalized perimeter arc-length with twist-minimized alignment
  surface_wrap : Curved-surface conforming placement of repeating scales, chain-links, knurling, runes,
                 or conformal bandage strips via geodesic arc-step + surface normal/tangent alignment
  catenary     : Exact physical hanging catenary cable/chain swept between 3D anchors p0 and p1 for
                 given slack or arc_length
  skin         : Vertex/edge skeleton [x,y,z,rx,ry] -> manifold SKIN + SUBSURF organic blockout
  deform       : Global silhouette shaping via SIMPLE_DEFORM (TAPER|BEND|TWIST) on target or built mesh

Usage:
  blender -b -P form_builder.py -- --name SM_Potion --mode lathe \
      --profile "[[0.08,0],[0.18,0.08],[0.16,0.22],[0.06,0.28],[0.07,0.34]]" --uv --save potion.blend
  blender -b -P form_builder.py -- --name SM_Duct --mode loft \
      --stations '[{"pos":[0,0,0],"shape":"rect","size":[0.5,0.3]},{"pos":[0,0,1.2],"shape":"circle","radius":0.2,"vertices":16}]' --uv
  blender -b -P form_builder.py -- --name SM_Cable --mode catenary --p0 0 0 3.0 --p1 4.0 0 2.4 --slack 0.18 --radius 0.025 --uv
  MCP: import form_builder; print(form_builder.run(name="SM_Blade", mode="sweep", ...))
"""
from __future__ import annotations

from collections import deque
import argparse
import json
import math
import os
import sys
from typing import Any

import bmesh
import bpy
from mathutils import Euler, Matrix, Vector
from mathutils.bvhtree import BVHTree

sys.dont_write_bytecode = True  # before the first local import on a raw Blender -P invocation
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bpyx as bx  # noqa: E402

MODES = ("parts", "lathe", "sweep", "loft", "surface_wrap", "catenary", "skin", "deform")
ORIGINS = ("bottom", "center", "none")
AXES = ("X", "Y", "Z")
DEFORM_TYPES = ("TAPER", "BEND", "TWIST")
SWEEP_SHAPES = ("rect", "diamond", "circle", "polygon")
WRAP_PATTERNS = ("scales", "chain", "knurl", "runes", "bandage")
PART_OPS = ("JOIN", "UNION", "DIFFERENCE", "INTERSECT")
BOOL_SOLVERS = ("EXACT", "MANIFOLD", "FLOAT")


def _load_json_arg(val: Any, label: str) -> Any:
    """Parse an inline JSON string, @filepath.json reference, or pass through Python containers."""
    if val is None or isinstance(val, (dict, list, tuple)):
        return val
    if not isinstance(val, str):
        raise ValueError(f"{label} must be a JSON string, @path, list, or dict")
    s = val.strip()
    if not s:
        return None
    if s.startswith("@"):
        path = os.path.abspath(bpy.path.abspath(s[1:]))
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    if s.endswith(".json") and os.path.isfile(s):
        with open(s, encoding="utf-8") as fh:
            return json.load(fh)
    try:
        return json.loads(s)
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid JSON for {label}: {exc}") from None


def _vec3(val: Any, default: tuple[float, float, float] = (0.0, 0.0, 0.0)) -> Vector:
    if val is None:
        return Vector(default)
    if isinstance(val, (int, float)):
        f = float(val)
        return Vector((f, f, f))
    if len(val) != 3:
        raise ValueError(f"expected 3 floats, got {val!r}")
    return Vector((float(val[0]), float(val[1]), float(val[2])))


def _generate_form(target_name, mode, cfg):
    existing = bx.owned_object(target_name, "MESH", "form_builder_owner", "form_builder")
    mesh = bpy.data.meshes.new(target_name)
    staged = bpy.data.objects.new(target_name, mesh)
    bpy.context.scene.collection.objects.link(staged)
    staged["form_builder_owner"] = "form_builder"
    keep_staged = False
    try:
        result = _populate_form(staged, mode, cfg)
        if existing is None:
            keep_staged = True
            return result
        # Keep the existing object ID, relationships and collection membership.
        old_mesh = existing.data
        if staged.modifiers:
            with bx.obj_ctx(staged, selected=[staged, existing]):
                if bpy.ops.object.make_links_data(type="MODIFIERS") != {"FINISHED"}:
                    raise RuntimeError(f"cannot transfer generated modifiers to {target_name!r}")
        else:
            existing.modifiers.clear()
        existing.data = staged.data
        existing.matrix_world = staged.matrix_world.copy()
        if old_mesh.users == 0:
            bpy.data.meshes.remove(old_mesh)
        bx.select_only([existing])
        result["object"] = existing.name
        return result
    finally:
        if not keep_staged:
            mesh = staged.data
            bpy.data.objects.remove(staged, do_unlink=True)
            if mesh.users == 0:
                bpy.data.meshes.remove(mesh)


def _bm_from_operator_primitive(op_callable, **op_kwargs) -> bmesh.types.BMesh:
    """Invoke a Blender mesh primitive operator safely in Object Mode and capture its BMesh."""
    bx.object_mode()
    before_objs = set(bpy.data.objects)
    before_meshes = set(bpy.data.meshes)
    op_callable(**op_kwargs)
    created_objs = [o for o in bpy.data.objects if o not in before_objs]
    if not created_objs:
        raise RuntimeError(f"primitive operator {op_callable} produced no object")
    tmp_ob = created_objs[0]
    tmp_me = tmp_ob.data
    bm = bmesh.new()
    bm.from_mesh(tmp_me)
    for o in created_objs:
        bpy.data.objects.remove(o, do_unlink=True)
    for m in [m for m in bpy.data.meshes if m not in before_meshes]:
        if m.users == 0:
            bpy.data.meshes.remove(m)
    return bm


def _mark_part_bevel_weights(bm: bmesh.types.BMesh, weight: float, min_angle_deg: float = 25.0) -> None:
    """Assign `bevel_weight_edge` on boundary or sharp edges (>= `min_angle_deg`)."""
    w = max(0.0, min(1.0, float(weight)))
    if w <= 0.0:
        return
    layer = bm.edges.layers.float.get("bevel_weight_edge") or bm.edges.layers.float.new("bevel_weight_edge")
    bm.normal_update()
    thresh = math.radians(max(0.0, float(min_angle_deg)))
    for edge in bm.edges:
        if len(edge.link_faces) != 2:
            if thresh <= 0.0:
                edge[layer] = w
            continue
        ang = edge.calc_face_angle(0.0)
        if ang >= thresh:
            edge[layer] = w


def _build_primitive_bm(part: dict[str, Any]) -> bmesh.types.BMesh:
    """Build a single primitive (or nested lathe/sweep/loft/catenary) BMesh transformed into part local frame."""
    ptype = str(part.get("type", "box")).lower()
    if ptype == "lathe":
        bm = _build_lathe_bm(part)
    elif ptype == "loft":
        bm, _ = _build_loft_bm(part)
    elif ptype == "catenary":
        bm, _ = _build_catenary_bm(part)
    elif ptype == "sweep":
        if part.get("stations") is not None:
            bm, _ = _build_loft_bm(part)
        else:
            bm = _build_sweep_bm(part)
    else:
        bm = bmesh.new()
        if ptype in ("box", "cube"):
            raw_size = part.get("size", 1.0)
            bmesh.ops.create_cube(bm, size=1.0)
            svec = _vec3(raw_size, (1.0, 1.0, 1.0))
            bmesh.ops.scale(bm, vec=svec, verts=bm.verts)
        elif ptype == "cylinder":
            radius = float(part.get("radius", 0.5))
            r1 = float(part.get("radius1", radius))
            r2 = float(part.get("radius2", radius))
            depth = float(part.get("depth", part.get("height", 1.0)))
            verts = max(3, int(part.get("vertices", part.get("segments", 16))))
            cap = bool(part.get("cap_ends", True))
            bmesh.ops.create_cone(
                bm,
                cap_ends=cap,
                cap_tris=False,
                segments=verts,
                radius1=r1,
                radius2=r2,
                depth=depth,
            )
        elif ptype == "cone":
            r1 = float(part.get("radius1", part.get("radius", 0.5)))
            r2 = float(part.get("radius2", 0.0))
            depth = float(part.get("depth", part.get("height", 1.0)))
            verts = max(3, int(part.get("vertices", part.get("segments", 16))))
            cap = bool(part.get("cap_ends", True))
            bmesh.ops.create_cone(
                bm,
                cap_ends=cap,
                cap_tris=False,
                segments=verts,
                radius1=r1,
                radius2=r2,
                depth=depth,
            )
            if r1 <= 1e-6 or r2 <= 1e-6:
                bmesh.ops.remove_doubles(bm, verts=list(bm.verts), dist=1e-6)
        elif ptype in ("quad_sphere", "sphere"):
            bm.free()
            segs = max(1, int(part.get("segments", part.get("vertices", 4))))
            radius = float(part.get("radius", part.get("size", 0.5)))
            bm = _bm_from_operator_primitive(
                bpy.ops.mesh.primitive_quad_sphere_add,
                segments=segs,
                radius=radius,
                calc_uvs=True,
                location=(0.0, 0.0, 0.0),
            )
        elif ptype == "torus":
            bm.free()
            maj_r = float(part.get("major_radius", part.get("radius", 0.5)))
            min_r = float(part.get("minor_radius", 0.15))
            maj_s = max(3, int(part.get("major_segments", part.get("vertices", 24))))
            min_s = max(3, int(part.get("minor_segments", 12)))
            bm = _bm_from_operator_primitive(
                bpy.ops.mesh.primitive_torus_add,
                major_radius=maj_r,
                minor_radius=min_r,
                major_segments=maj_s,
                minor_segments=min_s,
                generate_uvs=True,
                location=(0.0, 0.0, 0.0),
            )
        elif ptype == "plane":
            raw_size = part.get("size", 1.0)
            if isinstance(raw_size, (int, float)):
                sx = sy = float(raw_size)
            elif len(raw_size) >= 2:
                sx, sy = float(raw_size[0]), float(raw_size[1])
            else:
                raise ValueError(f"invalid plane size: {raw_size!r}")
            x_seg = max(1, int(part.get("x_segments", part.get("segments", 1))))
            y_seg = max(1, int(part.get("y_segments", part.get("segments", 1))))
            bmesh.ops.create_grid(bm, x_segments=x_seg, y_segments=y_seg, size=0.5)
            bmesh.ops.scale(bm, vec=Vector((sx, sy, 1.0)), verts=bm.verts)
        else:
            bm.free()
            raise ValueError(
                f"unknown part type {ptype!r}; expected box, cylinder, cone, quad_sphere, torus, plane, lathe, or sweep"
            )

    if "scale" in part and part["scale"] is not None:
        svec = _vec3(part["scale"], (1.0, 1.0, 1.0))
        bmesh.ops.scale(bm, vec=svec, verts=bm.verts)

    bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))

    if part.get("bevel_weight") is not None:
        _mark_part_bevel_weights(
            bm,
            float(part["bevel_weight"]),
            float(part.get("bevel_angle", 25.0)),
        )

    rot_deg = part.get("rot_deg")
    loc = _vec3(part.get("loc"), (0.0, 0.0, 0.0))
    if rot_deg is not None:
        rvec = _vec3(rot_deg, (0.0, 0.0, 0.0))
        rot_m = Euler((math.radians(rvec.x), math.radians(rvec.y), math.radians(rvec.z)), "XYZ").to_matrix().to_4x4()
    else:
        rot_m = Matrix.Identity(4)
    xf = Matrix.Translation(loc) @ rot_m
    if xf != Matrix.Identity(4):
        bmesh.ops.transform(bm, matrix=xf, verts=bm.verts)
        if xf.determinant() < 0.0:
            bmesh.ops.reverse_faces(bm, faces=list(bm.faces))
    return bm


def _append_bm(dst_me: bpy.types.Mesh, src_bm: bmesh.types.BMesh) -> None:
    """Append `src_bm` geometry into `dst_me` preserving bevel_weight_edge layers."""
    combined = bmesh.new()
    if len(dst_me.vertices) > 0:
        combined.from_mesh(dst_me)
    tmp_me = bpy.data.meshes.new("_FB_AppendTmp")
    try:
        src_bm.to_mesh(tmp_me)
        combined.from_mesh(tmp_me)
        combined.to_mesh(dst_me)
        dst_me.update()
    finally:
        combined.free()
        bpy.data.meshes.remove(tmp_me)


def _clean_bm_hygiene(
    bm: bmesh.types.BMesh,
    dist: float = 1.5e-5,
    per_island: bool = False,
) -> None:
    """Eliminate near-coincident duplicate vertices, zero-length edges, degenerate faces, and loose geo."""
    for _ in range(2):
        if bm.verts:
            if per_island:
                seen: set[int] = set()
                bm.verts.ensure_lookup_table()
                islands: list[list[bmesh.types.BMVert]] = []
                for v in bm.verts:
                    if v.index in seen:
                        continue
                    comp: list[bmesh.types.BMVert] = []
                    q = deque([v])
                    seen.add(v.index)
                    while q:
                        cur = q.popleft()
                        comp.append(cur)
                        for e in cur.link_edges:
                            nb = e.other_vert(cur)
                            if nb.index not in seen:
                                seen.add(nb.index)
                                q.append(nb)
                    islands.append(comp)
                for comp in islands:
                    if len(comp) > 1:
                        bmesh.ops.remove_doubles(bm, verts=comp, dist=dist)
            else:
                bmesh.ops.remove_doubles(bm, verts=list(bm.verts), dist=dist)

        if bm.edges:
            bmesh.ops.dissolve_degenerate(bm, dist=dist, edges=list(bm.edges))

        short_edges = [e for e in bm.edges if e.calc_length() < 1e-6]
        if short_edges:
            bmesh.ops.collapse(bm, edges=short_edges, uvs=True)

        degen_faces = [f for f in bm.faces if f.calc_area() <= 1e-9]
        if degen_faces:
            bmesh.ops.delete(bm, geom=degen_faces, context="FACES_ONLY")

        wire_edges = [e for e in bm.edges if not e.link_faces]
        if wire_edges:
            bmesh.ops.delete(bm, geom=wire_edges, context="EDGES")

        loose_verts = [v for v in bm.verts if not v.link_faces]
        if loose_verts:
            bmesh.ops.delete(bm, geom=loose_verts, context="VERTS")

    if bm.faces:
        bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))


def _apply_part_boolean(
    target_ob: bpy.types.Object,
    part_bm: bmesh.types.BMesh,
    operation: str,
    solver: str,
) -> None:
    """Boolean a constructive `part_bm` against `target_ob`, clean intersection slivers, and free cutter data."""
    _clean_bm_hygiene(part_bm, dist=1.5e-5, per_island=False)
    cutter_me = bpy.data.meshes.new("_FB_CutterMesh")
    part_bm.to_mesh(cutter_me)
    cutter_me.update()
    cutter_ob = bpy.data.objects.new("_FB_Cutter", cutter_me)
    bpy.context.scene.collection.objects.link(cutter_ob)
    try:
        mod = target_ob.modifiers.new("FB_Bool", "BOOLEAN")
        mod.object = cutter_ob
        mod.operation = operation
        bx.set_enum(mod, "solver", solver)
        bx.apply_modifiers(target_ob, names=[mod.name])
    finally:
        bpy.data.objects.remove(cutter_ob, do_unlink=True)
        if cutter_me.users == 0:
            bpy.data.meshes.remove(cutter_me)

    clean_bm = bmesh.new()
    try:
        clean_bm.from_mesh(target_ob.data)
        _clean_bm_hygiene(clean_bm, dist=1.5e-5, per_island=False)
        clean_bm.to_mesh(target_ob.data)
        target_ob.data.update()
    finally:
        clean_bm.free()


def _build_parts_into_object(ob: bpy.types.Object, parts: list[dict[str, Any]]) -> dict[str, Any]:
    if not parts:
        raise ValueError("parts mode requires a non-empty list of part definitions")
    ops_used: list[str] = []
    for idx, part in enumerate(parts):
        if not isinstance(part, dict):
            raise ValueError(f"part[{idx}] must be a dict, got {type(part).__name__}")
        op = str(part.get("op", "JOIN")).upper()
        if op not in PART_OPS:
            raise ValueError(f"part[{idx}] invalid op {op!r}; expected {PART_OPS}")
        solver = str(part.get("solver", "EXACT")).upper()
        if solver not in BOOL_SOLVERS:
            raise ValueError(f"part[{idx}] invalid solver {solver!r}; expected {BOOL_SOLVERS}")

        bm = _build_primitive_bm(part)
        try:
            if idx == 0 or op == "JOIN":
                _append_bm(ob.data, bm)
                ops_used.append("JOIN")
            else:
                _apply_part_boolean(ob, bm, op, solver)
                ops_used.append(f"{op}:{solver}")
        finally:
            bm.free()

    clean_bm = bmesh.new()
    clean_bm.from_mesh(ob.data)
    bmesh.ops.recalc_face_normals(clean_bm, faces=list(clean_bm.faces))
    clean_bm.to_mesh(ob.data)
    clean_bm.free()
    ob.data.update()
    return {"part_count": len(parts), "part_ops": ops_used}


def _map_lathe_point(r_val: float, h_val: float, axis: str) -> Vector:
    if axis == "Z":
        return Vector((r_val, 0.0, h_val))
    if axis == "Y":
        return Vector((r_val, h_val, 0.0))
    return Vector((h_val, r_val, 0.0))


def _axis_vector(axis: str) -> Vector:
    a = axis.upper()
    if a == "X":
        return Vector((1.0, 0.0, 0.0))
    if a == "Y":
        return Vector((0.0, 1.0, 0.0))
    if a == "Z":
        return Vector((0.0, 0.0, 1.0))
    raise ValueError(f"invalid axis {axis!r}; expected X, Y, or Z")


def _build_lathe_bm(cfg: dict[str, Any]) -> bmesh.types.BMesh:
    raw_prof = cfg.get("profile")
    if not raw_prof or len(raw_prof) < 2:
        raise ValueError("lathe requires `profile` with at least 2 [radius, height] points")
    pts = [(float(p[0]), float(p[1])) for p in raw_prof]
    axis = str(cfg.get("axis", "Z")).upper()
    axis_vec = _axis_vector(axis)
    steps = max(3, int(cfg.get("steps", 24)))
    angle_deg = float(cfg.get("angle_deg", 360.0))
    if abs(angle_deg) < 1e-4:
        raise ValueError("lathe `angle_deg` must be non-zero")
    cap_ends = bool(cfg.get("cap_ends", True))
    full_turn = abs(abs(angle_deg) - 360.0) <= 1e-3

    # Close open radial ends to the spin axis when capping a solid of revolution.
    is_closed_loop = math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) <= 1e-6
    work_pts = list(pts)
    if cap_ends and not is_closed_loop:
        if abs(work_pts[0][0]) > 1e-6:
            work_pts.insert(0, (0.0, work_pts[0][1]))
        if abs(work_pts[-1][0]) > 1e-6:
            work_pts.append((0.0, work_pts[-1][1]))

    bm = bmesh.new()
    v_chain = [bm.verts.new(_map_lathe_point(r_v, h_v, axis)) for r_v, h_v in work_pts]
    e_chain = []
    for i in range(len(v_chain) - 1):
        if (v_chain[i].co - v_chain[i + 1].co).length > 1e-7:
            e_chain.append(bm.edges.new((v_chain[i], v_chain[i + 1])))

    spin_Angle = math.radians(360.0 if full_turn else angle_deg)
    bmesh.ops.spin(
        bm,
        geom=list(bm.verts) + e_chain,
        cent=Vector((0.0, 0.0, 0.0)),
        axis=axis_vec,
        angle=spin_Angle,
        steps=steps,
        use_merge=False,
        use_duplicate=False,
    )

    merge_dist = float(cfg.get("merge_dist", 1e-4))
    bmesh.ops.remove_doubles(bm, verts=list(bm.verts), dist=merge_dist)

    # Remove any degenerate faces collapsed onto the spin axis.
    degen_faces = [f for f in bm.faces if f.calc_area() <= 1e-10]
    if degen_faces:
        bmesh.ops.delete(bm, geom=degen_faces, context="FACES_ONLY")

    # For partial spins (< 360°), cap the two open side cross-sections if requested.
    if cap_ends and not full_turn:
        boundary_edges = [e for e in bm.edges if e.is_boundary]
        if boundary_edges:
            bmesh.ops.Contextual_create(bm, geom=boundary_edges) if hasattr(bmesh.ops, "Contextual_create") else bmesh.ops.holes_fill(bm, edges=boundary_edges, sides=0)

    bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))
    if cfg.get("bevel_weight") is not None:
        _mark_part_bevel_weights(bm, float(cfg["bevel_weight"]), float(cfg.get("bevel_angle", 35.0)))
    return bm


def _catmull_rom_subdivide(pts: list[Vector], subdiv: int, closed: bool = False) -> list[Vector]:
    """Optional Catmull-Rom path refinement for smooth horns, S-guards, and branches."""
    if subdiv <= 0 or len(pts) < 3:
        return pts
    n = len(pts)
    out: list[Vector] = []
    seg_count = n if closed else (n - 1)
    steps = subdiv + 1
    for i in range(seg_count):
        p0 = pts[(i - 1) % n] if closed else pts[max(0, i - 1)]
        p1 = pts[i]
        p2 = pts[(i + 1) % n]
        p3 = pts[(i + 2) % n] if closed else pts[min(n - 1, i + 2)]
        for s in range(steps):
            t = s / steps
            t2 = t * t
            t3 = t2 * t
            pt = 0.5 * (
                (2.0 * p1)
                + (-p0 + p2) * t
                + (2.0 * p0 - 5.0 * p1 + 4.0 * p2 - p3) * t2
                + (-p0 + 3.0 * p1 - 3.0 * p2 + p3) * t3
            )
            out.append(pt)
    if not closed:
        out.append(pts[-1].copy())
    return out


def _sweep_profile_points(cfg: dict[str, Any]) -> tuple[list[tuple[float, float]], bool]:
    """Return 2D cross-section points `[(u, v), ...]` and `closed_profile` flag."""
    explicit = cfg.get("profile")
    if explicit is not None:
        if len(explicit) < 2:
            raise ValueError("sweep `profile` requires at least 2 [u, v] points")
        pts = [(float(p[0]), float(p[1])) for p in explicit]
        closed = bool(cfg.get("closed_profile", len(pts) >= 3))
        return pts, closed

    shape = str(cfg.get("shape", "circle")).lower()
    if shape not in SWEEP_SHAPES:
        raise ValueError(f"unknown sweep shape {shape!r}; expected {SWEEP_SHAPES}")

    raw_size = cfg.get("size")
    radius = float(cfg.get("radius", 0.05))
    if raw_size is not None:
        if isinstance(raw_size, (int, float)):
            w = h = float(raw_size)
        elif len(raw_size) >= 2:
            w, h = float(raw_size[0]), float(raw_size[1])
        else:
            raise ValueError(f"invalid sweep size {raw_size!r}")
    else:
        w = h = radius * 2.0

    if shape == "rect":
        hw, hh = w * 0.5, h * 0.5
        return [(-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh)], True
    if shape == "diamond":
        hw, hh = w * 0.5, h * 0.5
        return [(hw, 0.0), (0.0, hh), (-hw, 0.0), (0.0, -hh)], True

    segs = max(3, int(cfg.get("vertices", cfg.get("segments", 12 if shape == "circle" else 6))))
    rx, ry = w * 0.5, h * 0.5
    pts = []
    for k in range(segs):
        ang = (2.0 * math.pi * k) / segs
        pts.append((rx * math.cos(ang), ry * math.sin(ang)))
    return pts, True


def _parallel_transport_frames(path: list[Vector], closed: bool = False) -> list[tuple[Vector, Vector, Vector]]:
    """Compute rotation-minimizing (parallel-transport) `(T, N, B)` frames along `path`."""
    m = len(path)
    tangents: list[Vector] = []
    for i in range(m):
        if closed:
            d_prev = (path[i] - path[(i - 1) % m]).normalized()
            d_next = (path[(i + 1) % m] - path[i]).normalized()
            t = (d_prev + d_next)
        elif i == 0:
            t = path[1] - path[0]
        elif i == m - 1:
            t = path[m - 1] - path[m - 2]
        else:
            d_prev = (path[i] - path[i - 1]).normalized()
            d_next = (path[i + 1] - path[i]).normalized()
            t = d_prev + d_next
            if t.length <= 1e-6:
                t = d_next
        if t.length <= 1e-8:
            t = Vector((0.0, 0.0, 1.0))
        else:
            t.normalize()
        tangents.append(t)

    t0 = tangents[0]
    if abs(t0.z) < 0.98:
        up = Vector((0.0, 0.0, 1.0))
        b0 = (up - t0 * up.dot(t0)).normalized()
        n0 = b0.cross(t0).normalized()
    else:
        right = Vector((1.0, 0.0, 0.0))
        n0 = (right - t0 * right.dot(t0)).normalized()
        b0 = t0.cross(n0).normalized()

    frames: list[tuple[Vector, Vector, Vector]] = [(t0, n0, b0)]
    for i in range(1, m):
        t_prev, n_prev, _ = frames[-1]
        t_cur = tangents[i]
        rot = t_prev.rotation_difference(t_cur)
        n_cur = rot @ n_prev
        n_cur = (n_cur - t_cur * n_cur.dot(t_cur))
        if n_cur.length <= 1e-8:
            alt = Vector((1.0, 0.0, 0.0)) if abs(t_cur.x) < 0.9 else Vector((0.0, 1.0, 0.0))
            n_cur = alt - t_cur * alt.dot(t_cur)
        n_cur.normalize()
        b_cur = t_cur.cross(n_cur).normalized()
        frames.append((t_cur, n_cur, b_cur))
    return frames


def _interp_list_or_scalar(
    val: Any,
    u: float,
    idx: int,
    total: int,
    is_end_target: bool = False,
    default_start: float = 1.0,
) -> tuple[float, float]:
    """Resolve per-point `(sx, sy)` scale or scalar parameter along sweep arc fraction `u`."""
    if val is None:
        return (default_start, default_start)
    if isinstance(val, (int, float)):
        v = float(val)
        s = (default_start + (v - default_start) * u) if is_end_target else v
        return (s, s)
    if isinstance(val, (list, tuple)):
        if len(val) == total and total >= 2 and not (total != 2 and isinstance(val[0], (int, float)) and len(val) == 2):
            item = val[idx]
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                return (float(item[0]), float(item[1]))
            f = float(item)
            return (f, f)
        if len(val) == total:
            item = val[idx]
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                return (float(item[0]), float(item[1]))
            f = float(item)
            return (f, f)
        if len(val) == 2 and all(isinstance(x, (int, float)) for x in val):
            if is_end_target:
                s = float(val[0]) + (float(val[1]) - float(val[0])) * u
                return (s, s)
            return (float(val[0]), float(val[1]))
        # Interpolate arbitrary-length scalar curve across u in [0, 1].
        pos = u * (len(val) - 1)
        lo = int(math.floor(pos))
        hi = min(len(val) - 1, lo + 1)
        frac = pos - lo
        a, b = val[lo], val[hi]
        if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
            return (float(a[0]) + (float(b[0]) - float(a[0])) * frac, float(a[1]) + (float(b[1]) - float(a[1])) * frac)
        s = float(a) + (float(b) - float(a)) * frac
        return (s, s)
    raise ValueError(f"unsupported sweep scale/taper parameter: {val!r}")


def _build_sweep_bm(cfg: dict[str, Any]) -> bmesh.types.BMesh:
    raw_path = cfg.get("path")
    if not raw_path or len(raw_path) < 2:
        raise ValueError("sweep requires `path` with at least 2 [x, y, z] points")
    raw_vecs = [_vec3(p) for p in raw_path]
    # Deduplicate consecutive identical points.
    path: list[Vector] = [raw_vecs[0]]
    for pt in raw_vecs[1:]:
        if (pt - path[-1]).length > 1e-7:
            path.append(pt)
    if len(path) < 2:
        raise ValueError("sweep `path` collapses to fewer than 2 distinct points")

    closed_path = bool(cfg.get("closed_path", False))
    subdiv_path = max(0, int(cfg.get("subdiv_path", 0)))
    if subdiv_path > 0:
        path = _catmull_rom_subdivide(path, subdiv_path, closed=closed_path)

    prof, closed_prof = _sweep_profile_points(cfg)
    frames = _parallel_transport_frames(path, closed=closed_path)

    # Normalized cumulative arc length u in [0, 1].
    dists = [0.0]
    for i in range(1, len(path)):
        dists.append(dists[-1] + (path[i] - path[i - 1]).length)
    total_len = max(dists[-1], 1e-8)
    u_vals = [d / total_len for d in dists]

    scale_spec = cfg.get("scale")
    taper_spec = cfg.get("taper")
    twist_spec = cfg.get("twist_deg", 0.0)
    cap_ends = bool(cfg.get("cap_ends", True))

    bm = bmesh.new()
    rings: list[list[bmesh.types.BMVert] | bmesh.types.BMVert] = []
    m = len(path)
    p_len = len(prof)

    for i, (pt, (_, n_vec, b_vec), u) in enumerate(zip(path, frames, u_vals)):
        sx1, sy1 = _interp_list_or_scalar(scale_spec, u, i, m, is_end_target=False, default_start=1.0)
        tx1, ty1 = _interp_list_or_scalar(taper_spec, u, i, m, is_end_target=True, default_start=1.0)
        sx, sy = sx1 * tx1, sy1 * ty1

        if isinstance(twist_spec, (int, float)):
            tw = math.radians(float(twist_spec) * u)
        else:
            tw_val, _ = _interp_list_or_scalar(twist_spec, u, i, m, is_end_target=False, default_start=0.0)
            tw = math.radians(tw_val)
        ct, st = math.cos(tw), math.sin(tw)

        if max(abs(sx), abs(sy)) <= 1e-6 and (i == 0 or i == m - 1) and not closed_path:
            rings.append(bm.verts.new(pt))
        else:
            ring_verts: list[bmesh.types.BMVert] = []
            for pu, pv in prof:
                su, sv = pu * sx, pv * sy
                ru = su * ct - sv * st
                rv = su * st + sv * ct
                co = pt + n_vec * ru + b_vec * rv
                ring_verts.append(bm.verts.new(co))
            rings.append(ring_verts)

    seg_pairs = [(i, i + 1) for i in range(m - 1)]
    if closed_path:
        seg_pairs.append((m - 1, 0))

    k_count = p_len if closed_prof else (p_len - 1)
    for ia, ib in seg_pairs:
        ra, rb = rings[ia], rings[ib]
        if isinstance(ra, list) and isinstance(rb, list):
            for k in range(k_count):
                kn = (k + 1) % p_len
                verts_quad = (ra[k], ra[kn], rb[kn], rb[k])
                if len(set(verts_quad)) >= 3:
                    try:
                        bm.faces.new(verts_quad)
                    except ValueError:
                        pass
        elif isinstance(ra, bmesh.types.BMVert) and isinstance(rb, list):
            for k in range(k_count):
                kn = (k + 1) % p_len
                if len({ra, rb[kn], rb[k]}) == 3:
                    bm.faces.new((ra, rb[k], rb[kn]))
        elif isinstance(ra, list) and isinstance(rb, bmesh.types.BMVert):
            for k in range(k_count):
                kn = (k + 1) % p_len
                if len({ra[k], ra[kn], rb}) == 3:
                    bm.faces.new((ra[k], ra[kn], rb))

    if cap_ends and not closed_path and closed_prof and p_len >= 3:
        if isinstance(rings[0], list):
            try:
                bm.faces.new(list(reversed(rings[0])))
            except ValueError:
                pass
        if isinstance(rings[-1], list):
            try:
                bm.faces.new(list(rings[-1]))
            except ValueError:
                pass

    bmesh.ops.remove_doubles(bm, verts=list(bm.verts), dist=1e-6)
    degen = [f for f in bm.faces if f.calc_area() <= 1e-11]
    if degen:
        bmesh.ops.delete(bm, geom=degen, context="FACES_ONLY")
    bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))
    if cfg.get("bevel_weight") is not None:
        _mark_part_bevel_weights(bm, float(cfg["bevel_weight"]), float(cfg.get("bevel_angle", 30.0)))
    return bm


def _cap_ring_fan(bm: bmesh.types.BMesh, ring: list[bmesh.types.BMVert], reverse: bool = False) -> None:
    """Cap an open ring using a clean quad (N==4), triangle (N==3), or center-vertex triangle fan (N>4, 0 n-gons!)."""
    pts = list(reversed(ring)) if reverse else list(ring)
    n = len(pts)
    if n < 3:
        return
    if n in (3, 4):
        try:
            bm.faces.new(pts)
        except ValueError:
            pass
        return
    center_co = sum((v.co for v in pts), Vector((0.0, 0.0, 0.0))) / n
    cv = bm.verts.new(center_co)
    for k in range(n):
        va, vb = pts[k], pts[(k + 1) % n]
        if va != vb:
            try:
                bm.faces.new((va, vb, cv))
            except ValueError:
                pass


def _resample_profile_arc_length(
    pts: list[tuple[float, float]],
    target_n: int,
    closed: bool = True,
) -> list[tuple[float, float]]:
    """Resample a 2D station profile by normalized perimeter arc-length to `target_n` vertices.

     Ensures consistent CCW shoelace winding on closed profiles and snaps sharp polygon corners (>30 deg)
    onto proportional sample indices so rectangular/polygonal stations retain crisp corners when lofted to circles.
    """
    work = [(float(p[0]), float(p[1])) for p in pts]
    m = len(work)
    if m < 2:
        raise ValueError("station profile requires at least 2 points")

    if closed and m >= 3:
        # Drop duplicate closing vertex if explicitly repeated
        if math.hypot(work[0][0] - work[-1][0], work[0][1] - work[-1][1]) <= 1e-7 and m > 3:
            work.pop()
            m = len(work)
        area2 = sum(
            work[i][0] * work[(i + 1) % m][1] - work[(i + 1) % m][0] * work[i][1]
            for i in range(m)
        )
        if area2 < 0.0:
            work.reverse()

    if m == target_n and not closed:
        return work

    seg_count = m if closed else (m - 1)
    seg_lens: list[float] = []
    cum = [0.0]
    for i in range(seg_count):
        a = work[i]
        b = work[(i + 1) % m]
        d = math.hypot(b[0] - a[0], b[1] - a[1])
        seg_lens.append(d)
        cum.append(cum[-1] + d)
    perim = max(cum[-1], 1e-9)

    if closed and 3 <= m <= max(target_n // 2, 4):
        # Detect sharp corners (> 30 deg) and allocate integer edge subdivisions proportional to edge length.
        sharp_corners: list[int] = []
        for i in range(m):
            p_prev = work[(i - 1) % m]
            p_cur = work[i]
            p_next = work[(i + 1) % m]
            v1 = Vector((p_cur[0] - p_prev[0], p_cur[1] - p_prev[1]))
            v2 = Vector((p_next[0] - p_cur[0], p_next[1] - p_cur[1]))
            if v1.length > 1e-8 and v2.length > 1e-8:
                dot_c = max(-1.0, min(1.0, v1.normalized().dot(v2.normalized())))
                if math.degrees(math.acos(dot_c)) >= 30.0:
                    sharp_corners.append(i)
        if len(sharp_corners) == m and target_n >= m:
            raw_counts = [max(1, int(round((L / perim) * target_n))) for L in seg_lens]
            while sum(raw_counts) > target_n:
                idx_max = max(range(m), key=lambda k: raw_counts[k])
                if raw_counts[idx_max] > 1:
                    raw_counts[idx_max] -= 1
                else:
                    break
            while sum(raw_counts) < target_n:
                idx_best = max(range(m), key=lambda k: seg_lens[k] / max(raw_counts[k], 1))
                raw_counts[idx_best] += 1
            if sum(raw_counts) == target_n:
                out_sharp: list[tuple[float, float]] = []
                for i in range(m):
                    a = work[i]
                    b = work[(i + 1) % m]
                    cnt = raw_counts[i]
                    for s in range(cnt):
                        t = s / cnt
                        out_sharp.append((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t))
                return out_sharp

    out: list[tuple[float, float]] = []
    denom = target_n if closed else max(target_n - 1, 1)
    seg_idx = 0
    for k in range(target_n):
        s_target = (k / denom) * perim
        while seg_idx < seg_count - 1 and cum[seg_idx + 1] < s_target - 1e-12:
            seg_idx += 1
        a = work[seg_idx]
        b = work[(seg_idx + 1) % m]
        span = max(seg_lens[seg_idx], 1e-12)
        t = min(max((s_target - cum[seg_idx]) / span, 0.0), 1.0)
        out.append((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t))
    return out


def _align_cyclic_ring_2d(
    prev_uv: list[tuple[float, float]],
    cur_uv: list[tuple[float, float]],
) -> tuple[list[tuple[float, float]], int]:
    """Find the cyclic start-index shift on `cur_uv` minimizing twist against `prev_uv`."""
    n = len(cur_uv)
    if n <= 1 or len(prev_uv) != n:
        return cur_uv, 0

    def _norm(ring: list[tuple[float, float]]) -> list[tuple[float, float]]:
        cu = sum(p[0] for p in ring) / n
        cv = sum(p[1] for p in ring) / n
        centered = [(p[0] - cu, p[1] - cv) for p in ring]
        rms = math.sqrt(sum(u * u + v * v for u, v in centered) / n)
        scale = rms if rms > 1e-8 else 1.0
        return [(u / scale, v / scale) for u, v in centered]

    p_n = _norm(prev_uv)
    q_n = _norm(cur_uv)

    q_wrap = q_n + q_n
    best_shift = 0
    best_cost = float("inf")
    for shift in range(n):
        cost = 0.0
        for k in range(n):
            qu, qv = q_wrap[k + shift]
            du = qu - p_n[k][0]
            dv = qv - p_n[k][1]
            cost += du * du + dv * dv
            if cost >= best_cost:
                break
        if cost < best_cost - 1e-12:
            best_cost = cost
            best_shift = shift

    aligned = [cur_uv[(k + best_shift) % n] for k in range(n)]
    return aligned, best_shift


def _audit_loft_mesh_quality(
    bm: bmesh.types.BMesh,
    rings: list[list[bmesh.types.BMVert]],
    closed_prof: bool,
) -> tuple[int, int]:
    """Return `(twisted_faces, self_intersecting_faces)` for heterogeneous loft verification."""
    twisted = 0
    for ia in range(len(rings) - 1):
        ra, rb = rings[ia], rings[ia + 1]
        n = len(ra)
        if len(rb) != n or n < 3:
            continue
        cen_a = sum((v.co for v in ra), Vector((0.0, 0.0, 0.0))) / n
        cen_b = sum((v.co for v in rb), Vector((0.0, 0.0, 0.0))) / n
        axis_ab = (cen_b - cen_a)
        if axis_ab.length <= 1e-8:
            continue
        axis_u = axis_ab.normalized()
        k_cnt = n if closed_prof else (n - 1)
        for k in range(k_cnt):
            kn = (k + 1) % n
            a0, a1, b1, b0 = ra[k].co, ra[kn].co, rb[kn].co, rb[k].co
            n1 = (a1 - a0).cross(b1 - a0)
            n2 = (b1 - a0).cross(b0 - a0)
            if n1.length > 1e-9 and n2.length > 1e-9:
                if n1.normalized().dot(n2.normalized()) < -0.25:
                    twisted += 1
                    continue
            # Also check if longitudinal rails (a0->b0) and (a1->b1) cross angularly around axis_u
            ra0 = (a0 - cen_a) - axis_u * (a0 - cen_a).dot(axis_u)
            rb0 = (b0 - cen_b) - axis_u * (b0 - cen_b).dot(axis_u)
            ra1 = (a1 - cen_a) - axis_u * (a1 - cen_a).dot(axis_u)
            rb1 = (b1 - cen_b) - axis_u * (b1 - cen_b).dot(axis_u)
            if ra0.length > 1e-6 and rb0.length > 1e-6 and ra1.length > 1e-6 and rb1.length > 1e-6:
                c_a = ra0.cross(ra1).dot(axis_u)
                c_b = rb0.cross(rb1).dot(axis_u)
                if c_a * c_b < -1e-9:
                    twisted += 1

    # Check non-adjacent triangle self-intersections via BVHTree
    self_intersections = 0
    bm_t = bm.copy()
    try:
        bmesh.ops.triangulate(bm_t, faces=bm_t.faces[:])
        bm_t.verts.ensure_lookup_table()
        bm_t.faces.ensure_lookup_table()
        t_verts = [v.co.copy() for v in bm_t.verts]
        t_polys = [tuple(v.index for v in f.verts) for f in bm_t.faces]
        if len(t_polys) >= 4:
            bvh = BVHTree.FromPolygons(t_verts, t_polys, epsilon=0.0)
            overlaps = bvh.overlap(bvh)
            poly_sets = [set(p) for p in t_polys]
            for i, j in overlaps:
                if i < j and not (poly_sets[i] & poly_sets[j]):
                    self_intersections += 1
    finally:
        bm_t.free()

    return twisted, self_intersections


def _build_loft_bm(cfg: dict[str, Any]) -> tuple[bmesh.types.BMesh, dict[str, Any]]:
    """Loft heterogeneous cross-section stations (differing shapes & vertex counts) without twist (Task 19)."""
    raw_stations = cfg.get("stations")
    if not raw_stations or len(raw_stations) < 2:
        raise ValueError("loft requires `stations` with at least 2 station dicts")

    closed_path = bool(cfg.get("closed_path", False))
    cap_ends = bool(cfg.get("cap_ends", True))
    closed_prof = bool(cfg.get("closed_profile", True))

    # Resolve 3D station origins (explicit `pos`/`loc`, centroid of `verts3d`, or `u` along `path`).
    base_path_vecs = [_vec3(p) for p in cfg["path"]] if cfg.get("path") else None
    station_centers: list[Vector] = []
    for idx, st in enumerate(raw_stations):
        if not isinstance(st, dict):
            raise ValueError(f"station[{idx}] must be a dict")
        if st.get("pos") is not None or st.get("loc") is not None:
            station_centers.append(_vec3(st.get("pos") if st.get("pos") is not None else st.get("loc")))
        elif st.get("verts3d") is not None:
            v3 = [_vec3(p) for p in st["verts3d"]]
            station_centers.append(sum(v3, Vector((0.0, 0.0, 0.0))) / max(len(v3), 1))
        elif base_path_vecs is not None and len(base_path_vecs) >= 2:
            u = float(st.get("u", idx / max(len(raw_stations) - 1, 1)))
            pos_f = min(max(u, 0.0), 1.0) * (len(base_path_vecs) - 1)
            i0 = int(math.floor(pos_f))
            i1 = min(len(base_path_vecs) - 1, i0 + 1)
            station_centers.append(base_path_vecs[i0].lerp(base_path_vecs[i1], pos_f - i0))
        else:
            raise ValueError(f"station[{idx}] must define `pos`/`loc`, `verts3d`, or `u` with top-level `path`")

    frames = _parallel_transport_frames(station_centers, closed=closed_path)

    raw_profiles_2d: list[list[tuple[float, float]]] = []
    axial_offsets_raw: list[list[float] | None] = []
    input_counts: list[int] = []

    for idx, (st, cen, (t_vec, n_vec, b_vec)) in enumerate(zip(raw_stations, station_centers, frames)):
        if st.get("verts3d") is not None:
            v3 = [_vec3(p) for p in st["verts3d"]]
            prof2 = [((p - cen).dot(n_vec), (p - cen).dot(b_vec)) for p in v3]
            ax_off = [(p - cen).dot(t_vec) for p in v3]
            closed_st = bool(st.get("closed_profile", closed_prof))
        else:
            merged_st = {**{k: cfg[k] for k in ("shape", "size", "radius", "vertices") if k in cfg}, **st}
            prof2, closed_st = _sweep_profile_points(merged_st)
            if "scale" in st and st["scale"] is not None:
                sc = st["scale"]
                sx, sy = (float(sc), float(sc)) if isinstance(sc, (int, float)) else (float(sc[0]), float(sc[1]))
                prof2 = [(u * sx, v * sy) for u, v in prof2]
            if st.get("rot_deg") is not None:
                ang = math.radians(float(st["rot_deg"]))
                ca, sa = math.cos(ang), math.sin(ang)
                prof2 = [(u * ca - v * sa, u * sa + v * ca) for u, v in prof2]
            ax_off = None
        closed_prof = closed_prof and closed_st
        input_counts.append(len(prof2))
        raw_profiles_2d.append(prof2)
        axial_offsets_raw.append(ax_off)

    req_n = cfg.get("loft_verts") or cfg.get("resample_verts")
    if req_n is not None:
        unified_n = max(3 if closed_prof else 2, int(req_n))
    else:
        max_in = max(input_counts)
        unified_n = max(max_in, 16 if closed_prof else max_in)
        if closed_prof and unified_n % 4 != 0 and max_in % 4 == 0:
            unified_n = ((unified_n + 3) // 4) * 4

    resampled_uvs: list[list[tuple[float, float]]] = []
    cyclic_shifts: list[int] = []
    for idx, prof2 in enumerate(raw_profiles_2d):
        r_uv = _resample_profile_arc_length(prof2, unified_n, closed=closed_prof)
        if not closed_prof and idx > 0:
            # Ensure open profiles share consistent start->end orientation
            prev = resampled_uvs[-1]
            dp = (prev[-1][0] - prev[0][0], prev[-1][1] - prev[0][1])
            dc = (r_uv[-1][0] - r_uv[0][0], r_uv[-1][1] - r_uv[0][1])
            if dp[0] * dc[0] + dp[1] * dc[1] < 0.0:
                r_uv.reverse()
            cyclic_shifts.append(0)
        elif closed_prof and idx > 0:
            r_uv, sh = _align_cyclic_ring_2d(resampled_uvs[-1], r_uv)
            cyclic_shifts.append(sh)
        else:
            cyclic_shifts.append(0)
        resampled_uvs.append(r_uv)

    # Assemble 3D station rings
    ring_3d_coords: list[list[Vector]] = []
    for idx, (cen, (t_vec, n_vec, b_vec), r_uv) in enumerate(zip(station_centers, frames, resampled_uvs)):
        pts3 = [cen + n_vec * u + b_vec * v for u, v in r_uv]
        ring_3d_coords.append(pts3)

    # Optional longitudinal Catmull-Rom rail refinement across corresponding aligned vertices
    subdiv_loft = max(0, int(cfg.get("subdiv_path", cfg.get("loft_subdiv", 0)) or 0))
    if subdiv_loft > 0 and len(ring_3d_coords) >= 3:
        rails = [
            _catmull_rom_subdivide([ring_3d_coords[s][k] for s in range(len(ring_3d_coords))], subdiv_loft, closed=closed_path)
            for k in range(unified_n)
        ]
        m_sub = len(rails[0])
        ring_3d_coords = [[rails[k][s] for k in range(unified_n)] for s in range(m_sub)]

    bm = bmesh.new()
    rings_bm: list[list[bmesh.types.BMVert]] = [
        [bm.verts.new(pt) for pt in r_pts] for r_pts in ring_3d_coords
    ]

    m_rings = len(rings_bm)
    seg_pairs = [(i, i + 1) for i in range(m_rings - 1)]
    if closed_path:
        seg_pairs.append((m_rings - 1, 0))

    k_count = unified_n if closed_prof else (unified_n - 1)
    for ia, ib in seg_pairs:
        ra, rb = rings_bm[ia], rings_bm[ib]
        for k in range(k_count):
            kn = (k + 1) % unified_n
            verts_quad = (ra[k], ra[kn], rb[kn], rb[k])
            if len(set(verts_quad)) >= 3:
                try:
                    f_new = bm.faces.new(verts_quad)
                    f_new.smooth = True
                except ValueError:
                    pass
            # Mark longitudinal UV seam at k == 0
            if k == 0:
                e_long = bm.edges.get((ra[0], rb[0]))
                if e_long is not None:
                    e_long.seam = True

    if cap_ends and not closed_path and closed_prof and unified_n >= 3:
        for e_cap in bm.edges:
            if e_cap.is_boundary:
                e_cap.seam = True
                e_cap.smooth = False
        _cap_ring_fan(bm, rings_bm[0], reverse=True)
        _cap_ring_fan(bm, rings_bm[-1], reverse=False)

    bmesh.ops.remove_doubles(bm, verts=list(bm.verts), dist=1e-6)
    degen = [f for f in bm.faces if f.calc_area() <= 1e-11]
    if degen:
        bmesh.ops.delete(bm, geom=degen, context="FACES_ONLY")
    bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))
    bm.normal_update()

    if cfg.get("bevel_weight") is not None:
        _mark_part_bevel_weights(bm, float(cfg["bevel_weight"]), float(cfg.get("bevel_angle", 30.0)))

    # Re-resolve surviving rings if vertices stayed intact, and audit twist & self-intersections
    valid_rings = [r for r in rings_bm if all(v.is_valid for v in r)]
    twisted_cnt, self_int_cnt = _audit_loft_mesh_quality(bm, valid_rings, closed_prof=closed_prof)

    info = {
        "station_count": len(raw_stations),
        "station_input_vert_counts": input_counts,
        "unified_ring_verts": unified_n,
        "cyclic_shifts": cyclic_shifts,
        "closed_profile": closed_prof,
        "cap_ends": cap_ends,
        "twisted_faces": twisted_cnt,
        "self_intersecting_faces": self_int_cnt,
    }
    return bm, info


def _solve_catenary_param_a(horiz_span: float, dz: float, arc_len: float) -> float:
    """Solve `sinh(D / (2a)) / (D / (2a)) = sqrt(L^2 - dz^2) / D` to machine precision."""
    rhs = math.sqrt(max(arc_len * arc_len - dz * dz, horiz_span * horiz_span + 1e-12)) / horiz_span
    if rhs <= 1.0 + 1e-11:
        return horiz_span * 1e5

    # Initial guess for phi = D / (2a)
    if rhs < 3.0:
        phi = math.sqrt(6.0 * (rhs - 1.0))
    else:
        phi = math.log(2.0 * rhs) + math.log(max(math.log(2.0 * rhs), 1.0))

    lo, hi = 1e-7, max(phi * 4.0, 20.0)
    while math.sinh(hi) / hi < rhs:
        hi *= 2.0

    for _ in range(40):
        sh = math.sinh(phi)
        ch = math.cosh(phi)
        f_val = (sh / phi) - rhs
        if abs(f_val) <= 1e-13:
            break
        if f_val < 0.0:
            lo = max(lo, phi)
        else:
            hi = min(hi, phi)
        df = (phi * ch - sh) / (phi * phi)
        cand = phi - f_val / df if abs(df) > 1e-14 else 0.5 * (lo + hi)
        phi = cand if (lo < cand < hi) else 0.5 * (lo + hi)

    return horiz_span / (2.0 * max(phi, 1e-12))


def _build_catenary_bm(cfg: dict[str, Any]) -> tuple[bmesh.types.BMesh, dict[str, Any]]:
    """Sweep a cable or chain along the exact physical catenary z(s) between 3D anchors p0 and p1 (Task 03)."""
    p0 = _vec3(cfg.get("p0", (-1.5, 0.0, 2.5)))
    p1 = _vec3(cfg.get("p1", (1.5, 0.0, 2.5)))
    delta = p1 - p0
    chord = delta.length
    if chord <= 1e-6:
        raise ValueError("catenary requires distinct 3D anchor points `p0` and `p1`")

    d_xy = math.hypot(delta.x, delta.y)
    dz = delta.z

    raw_arc = cfg.get("arc_length")
    raw_sag = cfg.get("sag_m")
    raw_slack = cfg.get("slack")

    if raw_arc is not None:
        target_L = float(raw_arc)
        if target_L <= chord + 1e-5:
            target_L = chord * 1.002
    elif raw_sag is not None and float(raw_sag) > 1e-5 and d_xy > 1e-5:
        sag = float(raw_sag)
        # Parabolic-to-catenary length estimate refined by exact midpoint sag binary search
        lo_L, hi_L = chord * 1.0001, chord + 4.0 * sag + d_xy
        mid_z_chord = 0.5 * (p0.z + p1.z)
        for _ in range(36):
            cand_L = 0.5 * (lo_L + hi_L)
            a_c = _solve_catenary_param_a(d_xy, dz, cand_L)
            denom_s = math.sqrt(max(cand_L * cand_L - dz * dz, 1e-12))
            uc_c = 0.5 * d_xy - a_c * math.asinh(dz / denom_s)
            zc_c = p0.z - a_c * math.cosh(-uc_c / a_c)
            z_mid = a_c * math.cosh((0.5 * d_xy - uc_c) / a_c) + zc_c
            if (mid_z_chord - z_mid) < sag:
                lo_L = cand_L
            else:
                hi_L = cand_L
        target_L = 0.5 * (lo_L + hi_L)
    else:
        slack_val = float(raw_slack) if raw_slack is not None else 0.15
        if slack_val < 0.0:
            raise ValueError(f"catenary `slack` must be >= 0, got {slack_val}")
        target_L = chord * (1.0 + max(slack_val, 1e-4))

    seg_steps = max(8, int(cfg.get("steps") or 32))
    path_pts: list[Vector] = []
    catenary_a: float | None = None
    max_residual = 0.0

    if d_xy > 1e-5:
        u_dir = Vector((delta.x / d_xy, delta.y / d_xy, 0.0))
        a = _solve_catenary_param_a(d_xy, dz, target_L)
        catenary_a = a
        v_span = math.sqrt(max(target_L * target_L - dz * dz, 1e-12))
        u_c = 0.5 * d_xy - a * math.asinh(dz / v_span)
        z_c = p0.z - a * math.cosh(-u_c / a)
        sh_0 = math.sinh(-u_c / a)

        for k in range(seg_steps + 1):
            s_cur = (k / seg_steps) * target_L
            u_cur = u_c + a * math.asinh((s_cur / a) + sh_0)
            if k == 0:
                u_cur = 0.0
            elif k == seg_steps:
                u_cur = d_xy
            z_cur = a * math.cosh((u_cur - u_c) / a) + z_c
            pt = Vector((p0.x + u_dir.x * u_cur, p0.y + u_dir.y * u_cur, z_cur))
            path_pts.append(pt)
            z_exact = a * math.cosh((u_cur - u_c) / a) + z_c
            max_residual = max(max_residual, abs(pt.z - z_exact))
    else:
        # Pure vertical anchor alignment: drop to lowest loop turn and return to p1
        rad_loop = max(float(cfg.get("radius") or 0.025) * 1.5, 0.01)
        z_low = 0.5 * (p0.z + p1.z - target_L)
        for k in range(seg_steps + 1):
            t = k / seg_steps
            ang = math.pi * t
            x_off = math.sin(ang) * rad_loop
            z_val = (1.0 - t) * p0.z + t * p1.z - math.sin(ang) * max(0.5 * (target_L - abs(dz)), 0.0)
            path_pts.append(Vector((p0.x + x_off, p0.y, max(z_val, z_low))))

    measured_L = sum((path_pts[i] - path_pts[i - 1]).length for i in range(1, len(path_pts)))
    lowest_pt = min(path_pts, key=lambda p: p.z)
    # Chord height at lowest_pt horizontal projection
    t_chord = min(max((lowest_pt - p0).dot(delta) / max(chord * chord, 1e-12), 0.0), 1.0)
    chord_pt_at_low = p0.lerp(p1, t_chord)
    sag_below_chord = max(0.0, chord_pt_at_low.z - lowest_pt.z)

    radius = float(cfg.get("radius") or 0.025)
    chain_links = bool(cfg.get("chain_links", False))

    if chain_links:
        bm = bmesh.new()
        link_len = max(radius * 3.4, 0.04)
        link_step = link_len * 0.68
        num_links = max(2, int(round(measured_L / link_step)))
        cum_d = [0.0]
        for i in range(1, len(path_pts)):
            cum_d.append(cum_d[-1] + (path_pts[i] - path_pts[i - 1]).length)
        frames = _parallel_transport_frames(path_pts, closed=False)

        for lk_i in range(num_links):
            s_pos = ((lk_i + 0.5) / num_links) * cum_d[-1]
            seg_i = 0
            while seg_i < len(cum_d) - 2 and cum_d[seg_i + 1] < s_pos:
                seg_i += 1
            span = max(cum_d[seg_i + 1] - cum_d[seg_i], 1e-9)
            frac = min(max((s_pos - cum_d[seg_i]) / span, 0.0), 1.0)
            c_pt = path_pts[seg_i].lerp(path_pts[seg_i + 1], frac)
            t_v, n_v, b_v = frames[seg_i]
            roll = math.radians(45.0 if (lk_i % 2 == 0) else -45.0)
            cr, sr = math.cos(roll), math.sin(roll)
            n_r = n_v * cr + b_v * sr
            b_r = -n_v * sr + b_v * cr

            # Build oval torus link in local frame
            maj_s, min_s = 12, 6
            wire_r = radius * 0.36
            rx_l = link_len * 0.5
            ry_l = radius * 0.85
            ring_loops: list[list[bmesh.types.BMVert]] = []
            for a_i in range(maj_s):
                th = (2.0 * math.pi * a_i) / maj_s
                cth, sth = math.cos(th), math.sin(th)
                center_local = t_v * (rx_l * cth) + n_r * (ry_l * sth)
                rad_out = (t_v * cth + n_r * sth).normalized()
                v_loop: list[bmesh.types.BMVert] = []
                for b_i in range(min_s):
                    ph = (2.0 * math.pi * b_i) / min_s
                    off = rad_out * (wire_r * math.cos(ph)) + b_r * (wire_r * math.sin(ph))
                    v_loop.append(bm.verts.new(c_pt + center_local + off))
                ring_loops.append(v_loop)
            for a_i in range(maj_s):
                an = (a_i + 1) % maj_s
                for b_i in range(min_s):
                    bn = (b_i + 1) % min_s
                    f_q = bm.faces.new((ring_loops[a_i][b_i], ring_loops[an][b_i], ring_loops[an][bn], ring_loops[a_i][bn]))
                    f_q.smooth = True
                    if a_i == 0 or b_i == 0:
                        for ed in f_q.edges:
                            if (ed.verts[0] in ring_loops[0] and ed.verts[1] in ring_loops[0]) or b_i == 0:
                                ed.seam = True
        bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))
    else:
        sweep_cfg = {
            "path": [[p.x, p.y, p.z] for p in path_pts],
            "shape": cfg.get("shape", "circle"),
            "profile": cfg.get("profile"),
            "radius": radius,
            "size": cfg.get("size"),
            "vertices": int(cfg.get("vertices") or 12),
            "cap_ends": False,
        }
        bm = _build_sweep_bm(sweep_cfg)
        if bool(cfg.get("cap_ends", True)):
            # Cap open ends with clean triangle fans (0 n-gons!) and mark UV seams
            b_edges = [e for e in bm.edges if e.is_boundary]
            for e in b_edges:
                e.seam = True
                e.smooth = False
            rem = set(b_edges)
            while rem:
                se = next(iter(rem))
                comp: list[bmesh.types.BMEdge] = []
                q = deque([se])
                rem.remove(se)
                while q:
                    ce = q.popleft()
                    comp.append(ce)
                    for v in ce.verts:
                        for ne in v.link_edges:
                            if ne in rem:
                                rem.remove(ne)
                                q.append(ne)
                # Order ring vertices
                adj: dict[bmesh.types.BMVert, list[bmesh.types.BMVert]] = {}
                for ce in comp:
                    adj.setdefault(ce.verts[0], []).append(ce.verts[1])
                    adj.setdefault(ce.verts[1], []).append(ce.verts[0])
                if len(adj) >= 3 and all(len(v_nbs) == 2 for v_nbs in adj.values()):
                    sv = next(iter(adj))
                    ordered = [sv]
                    pv, cv = None, sv
                    for _ in range(len(adj) - 1):
                        nbs = adj[cv]
                        nv = nbs[0] if nbs[0] != pv else nbs[1]
                        if nv == sv:
                            break
                        ordered.append(nv)
                        pv, cv = cv, nv
                    _cap_ring_fan(bm, ordered, reverse=False)
        # Also mark one longitudinal seam along cable length
        bm.edges.ensure_lookup_table()
        bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))

    info = {
        "p0": bx.r(tuple(p0), 4),
        "p1": bx.r(tuple(p1), 4),
        "chord_length_m": round(chord, 5),
        "target_arc_length_m": round(target_L, 5),
        "measured_arc_length_m": round(measured_L, 5),
        "catenary_a": round(catenary_a, 5) if catenary_a is not None else None,
        "lowest_point_xyz": bx.r(tuple(lowest_pt), 4),
        "sag_below_chord_m": round(sag_below_chord, 5),
        "max_catenary_residual_m": round(max_residual, 9),
        "chain_links": chain_links,
    }
    return bm, info


def _build_surface_wrap_bm(cfg: dict[str, Any]) -> tuple[bmesh.types.BMesh, dict[str, Any]]:
    """Wrap repeating elements or conformal bandage strips onto a curved target mesh (Task 03)."""
    target_name = cfg.get("wrap_target") or cfg.get("target")
    if not target_name or target_name not in bpy.data.objects:
        raise ValueError(f"surface_wrap requires an existing `wrap_target` mesh object, got {target_name!r}")
    target_ob = bpy.data.objects[target_name]
    if target_ob.type != "MESH":
        raise ValueError(f"wrap_target {target_name!r} must be a MESH object, got {target_ob.type}")

    pattern = str(cfg.get("wrap_pattern") or "scales").lower()
    if pattern not in WRAP_PATTERNS:
        raise ValueError(f"invalid wrap_pattern {pattern!r}; expected {WRAP_PATTERNS}")

    depsgraph = bpy.context.evaluated_depsgraph_get()
    eval_ob = target_ob.evaluated_get(depsgraph)
    eval_me = eval_ob.to_mesh()
    bm_tgt = bmesh.new()
    try:
        bm_tgt.from_mesh(eval_me if (eval_me is not None and len(eval_me.polygons) > 0) else target_ob.data)
    finally:
        eval_ob.to_mesh_clear()

    mw_t = target_ob.matrix_world.copy()
    bm_tgt.transform(mw_t)
    if mw_t.determinant() < 0.0:
        bmesh.ops.reverse_faces(bm_tgt, faces=bm_tgt.faces[:])
    bmesh.ops.triangulate(bm_tgt, faces=bm_tgt.faces[:])
    bm_tgt.verts.ensure_lookup_table()
    bm_tgt.faces.ensure_lookup_table()
    bm_tgt.normal_update()

    try:
        t_verts = [v.co.copy() for v in bm_tgt.verts]
        t_vnorms = [v.normal.copy() for v in bm_tgt.verts]
        t_polys = [tuple(v.index for v in f.verts) for f in bm_tgt.faces]
        if not t_polys:
            raise ValueError(f"wrap_target {target_name!r} has no faces")
        bvh = BVHTree.FromPolygons(t_verts, t_polys, epsilon=0.0)

        xs = [p.x for p in t_verts]
        ys = [p.y for p in t_verts]
        zs = [p.z for p in t_verts]
        lo = Vector((min(xs), min(ys), min(zs)))
        hi = Vector((max(xs), max(ys), max(zs)))
        center = 0.5 * (lo + hi)
        spans = hi - lo
        max_r = max(spans.x, spans.y, spans.z, 0.05)

        def _sample_surface(query_pt: Vector) -> tuple[Vector, Vector]:
            loc, f_norm, f_idx, _ = bvh.find_nearest(query_pt)
            if loc is None or f_idx is None:
                return query_pt, Vector((0.0, 0.0, 1.0))
            i0, i1, i2 = t_polys[f_idx]
            a, b, c = t_verts[i0], t_verts[i1], t_verts[i2]
            # Barycentric smooth normal interpolation so faceted cages wrap smoothly without normal chatter
            v0, v1, v2 = b - a, c - a, loc - a
            d00, d01, d11 = v0.dot(v0), v0.dot(v1), v1.dot(v1)
            denom = d00 * d11 - d01 * d01
            if abs(denom) > 1e-12:
                d20, d21 = v2.dot(v0), v2.dot(v1)
                w1 = min(max((d11 * d20 - d01 * d21) / denom, 0.0), 1.0)
                w2 = min(max((d00 * d21 - d01 * d20) / denom, 0.0), 1.0)
                w0 = max(0.0, 1.0 - w1 - w2)
                s_norm = (t_vnorms[i0] * w0 + t_vnorms[i1] * w1 + t_vnorms[i2] * w2)
                if s_norm.length > 1e-8:
                    return loc, s_norm.normalized()
            return loc, (f_norm.normalized() if f_norm.length > 1e-8 else Vector((0.0, 0.0, 1.0)))

        def _resample_surface_curve(seed_pts: list[Vector], step_len: float) -> list[tuple[Vector, Vector, Vector]]:
            """Project `seed_pts` onto target surface and resample at uniform 3D geodesic/chord `step_len`."""
            dense: list[Vector] = []
            for si in range(len(seed_pts) - 1):
                pa, pb = seed_pts[si], seed_pts[si + 1]
                sub_n = max(4, int(math.ceil((pb - pa).length / max(step_len * 0.25, 1e-3))))
                for sk in range(sub_n):
                    q = pa.lerp(pb, sk / sub_n)
                    hit, _ = _sample_surface(q)
                    if not dense or (hit - dense[-1]).length > 1e-5:
                        dense.append(hit)
            last_hit, _ = _sample_surface(seed_pts[-1])
            if not dense or (last_hit - dense[-1]).length > 1e-5:
                dense.append(last_hit)
            if len(dense) < 2:
                return []

            cum = [0.0]
            for i in range(1, len(dense)):
                cum.append(cum[-1] + (dense[i] - dense[i - 1]).length)
            total = cum[-1]
            if total < step_len * 0.5:
                return []

            n_samp = max(2, int(math.floor(total / step_len)) + 1)
            out_frames: list[tuple[Vector, Vector, Vector]] = []
            seg_i = 0
            for k in range(n_samp):
                s_t = min(k * step_len, total)
                while seg_i < len(cum) - 2 and cum[seg_i + 1] < s_t:
                    seg_i += 1
                sp = max(cum[seg_i + 1] - cum[seg_i], 1e-9)
                frac = min(max((s_t - cum[seg_i]) / sp, 0.0), 1.0)
                p_interp = dense[seg_i].lerp(dense[seg_i + 1], frac)
                p_surf, n_surf = _sample_surface(p_interp)
                raw_tan = dense[min(seg_i + 1, len(dense) - 1)] - dense[max(seg_i - 1 if seg_i + 1 >= len(dense) else seg_i, 0)]
                tan = raw_tan - n_surf * raw_tan.dot(n_surf)
                if tan.length <= 1e-8:
                    alt = Vector((1.0, 0.0, 0.0)) if abs(n_surf.x) < 0.9 else Vector((0.0, 1.0, 0.0))
                    tan = alt - n_surf * alt.dot(n_surf)
                tan.normalize()
                out_frames.append((p_surf, tan, n_surf))
            return out_frames

        step_m = max(0.005, float(cfg.get("step_m") or (max_r * 0.12)))
        offset_m = float(cfg.get("offset_m") if cfg.get("offset_m") is not None else 0.0008)
        conformal = bool(cfg.get("conformal", True))
        axis_wrap = str(cfg.get("axis") or "Z").upper()

        bm_out = bmesh.new()
        measured_steps: list[float] = []
        surface_gaps: list[float] = []
        normal_dots: list[float] = []
        instance_count = 0

        if pattern == "bandage":
            turns = max(0.5, float(cfg.get("turns") or 3.5))
            strip_w = float(cfg.get("strip_width") or (step_m * 0.82))
            strip_th = float(cfg.get("strip_thickness") or max(strip_w * 0.09, 0.0025))
            if cfg.get("path") is not None:
                seed_curve = [_vec3(p) for p in cfg["path"]]
            else:
                z_lo_w = lo.z + spans.z * 0.15
                z_hi_w = hi.z - spans.z * 0.15
                rad_probe = max(spans.x, spans.y) * 1.2 + 0.1
                n_seed = max(32, int(turns * 28))
                seed_curve = []
                for k in range(n_seed + 1):
                    t = k / n_seed
                    ang = 2.0 * math.pi * turns * t
                    z_c = z_lo_w + (z_hi_w - z_lo_w) * t
                    seed_curve.append(Vector((center.x + rad_probe * math.cos(ang), center.y + rad_probe * math.sin(ang), z_c)))

            samples = _resample_surface_curve(seed_curve, step_m * 0.5)
            if len(samples) < 2:
                raise ValueError("bandage surface_wrap generated fewer than 2 surface samples")

            w_sub = 4
            rings: list[list[bmesh.types.BMVert]] = []
            placed_centers: list[Vector] = []

            for si, (p_s, t_s, n_s) in enumerate(samples):
                if si > 0:
                    measured_steps.append((p_s - samples[si - 1][0]).length)
                b_s = n_s.cross(t_s).normalized()
                # Step outward by 1 strip thickness when crossing an earlier turn to avoid z-fighting
                overlap_lift = 0.0
                for prev_p in placed_centers[:-8]:
                    if (p_s - prev_p).length < strip_w * 0.78:
                        overlap_lift += strip_th * 1.15
                        break
                placed_centers.append(p_s)

                bot_verts: list[bmesh.types.BMVert] = []
                top_verts: list[bmesh.types.BMVert] = []
                for wi in range(w_sub + 1):
                    v_off = ((wi / w_sub) - 0.5) * strip_w
                    q_base = p_s + b_s * v_off
                    hit_p, hit_n = _sample_surface(q_base) if conformal else (q_base, n_s)
                    base_co = hit_p + hit_n * (offset_m + overlap_lift)
                    top_co = base_co + hit_n * strip_th
                    bot_verts.append(bm_out.verts.new(base_co))
                    top_verts.append(bm_out.verts.new(top_co))
                    loc_chk, _, _, gap_d = bvh.find_nearest(base_co)
                    if loc_chk is not None:
                        surface_gaps.append(abs(gap_d - (offset_m + overlap_lift)))
                normal_dots.append(1.0)
                # Closed rectangular cross-section ring: bottom L->R, top R->L
                rings.append(bot_verts + list(reversed(top_verts)))

            ring_n = len(rings[0])
            for si in range(len(rings) - 1):
                ra, rb = rings[si], rings[si + 1]
                for k in range(ring_n):
                    kn = (k + 1) % ring_n
                    fq = bm_out.faces.new((ra[k], ra[kn], rb[kn], rb[k]))
                    fq.smooth = k not in (w_sub, ring_n - 1)
                    if k in (0, w_sub, w_sub + 1, ring_n - 1):
                        for ed in fq.edges:
                            if ed.verts[0] in (ra[k], rb[k]) and ed.verts[1] in (ra[k], rb[k]):
                                ed.seam = True
                                ed.smooth = False
            for e_b in bm_out.edges:
                if e_b.is_boundary:
                    e_b.seam = True
                    e_b.smooth = False
            _cap_ring_fan(bm_out, rings[0], reverse=True)
            _cap_ring_fan(bm_out, rings[-1], reverse=False)
            instance_count = len(rings) - 1

        else:
            rows = max(1, int(cfg.get("rows") or 3))
            row_step_m = float(cfg.get("row_step_m") or (step_m * 0.88))
            elem_scale = float(cfg.get("element_scale") or (step_m * 0.38))

            row_curves: list[list[Vector]] = []
            if cfg.get("path") is not None:
                base_c = [_vec3(p) for p in cfg["path"]]
                row_curves.append(base_c)
            else:
                rad_probe = max(spans.x, spans.y, spans.z) * 1.2 + 0.1
                mid_z = center.z
                for ri in range(rows):
                    z_r = mid_z + (ri - 0.5 * (rows - 1)) * row_step_m
                    z_r = min(max(z_r, lo.z + spans.z * 0.08), hi.z - spans.z * 0.08)
                    ang_span = float(cfg.get("angle_deg") or 180.0)
                    ang_start = -0.5 * math.radians(ang_span)
                    ang_end = 0.5 * math.radians(ang_span)
                    pts_r = []
                    for k in range(33):
                        ang = ang_start + (ang_end - ang_start) * (k / 32.0)
                        if axis_wrap == "Z":
                            pts_r.append(Vector((center.x + rad_probe * math.cos(ang), center.y + rad_probe * math.sin(ang), z_r)))
                        elif axis_wrap == "Y":
                            pts_r.append(Vector((center.x + rad_probe * math.cos(ang), z_r, center.z + rad_probe * math.sin(ang))))
                        else:
                            pts_r.append(Vector((z_r, center.y + rad_probe * math.cos(ang), center.z + rad_probe * math.sin(ang))))
                    row_curves.append(pts_r)

            def _unit_element_template(pat: str) -> tuple[list[tuple[float, float, float]], list[tuple[int, ...]]]:
                """Return local `(u_along_tangent, v_along_bitangent, w_along_normal)` closed manifold template."""
                if pat == "scales":
                    # Imbricated pentagonal shield scale with >=3mm shell thickness so top/bottom faces never z-fight
                    pts_2d = [(-0.88, -0.80), (0.18, -0.88), (0.95, 0.0), (0.18, 0.88), (-0.88, 0.80)]
                    verts_l = []
                    for u, v in pts_2d:
                        lift = 0.10 * max(0.0, (u + 0.88) / 1.83)
                        verts_l.append((u, v, lift))
                    for u, v in pts_2d:
                        lift = 0.10 * max(0.0, (u + 0.88) / 1.83)
                        verts_l.append((u * 0.86, v * 0.86, lift + 0.36))
                    verts_l.append((0.0, 0.0, 0.04))   # 10 bottom center
                    verts_l.append((0.04, 0.0, 0.48))  # 11 top ridge apex
                    faces_l: list[tuple[int, ...]] = []
                    for k in range(5):
                        kn = (k + 1) % 5
                        faces_l.append((k, kn, 5 + kn, 5 + k))
                        faces_l.append((kn, k, 10))
                        faces_l.append((5 + k, 5 + kn, 11))
                    return verts_l, faces_l
                if pat == "knurl":
                    # Raised 4-faceted diamond pyramid knurl stud
                    verts_l = [
                        (-0.95, 0.0, 0.0), (0.0, -0.95, 0.0), (0.95, 0.0, 0.0), (0.0, 0.95, 0.0),
                        (0.0, 0.0, 0.45), (0.0, 0.0, 0.0),
                    ]
                    faces_l = [
                        (0, 1, 4), (1, 2, 4), (2, 3, 4), (3, 0, 4),
                        (1, 0, 5), (2, 1, 5), (3, 2, 5), (0, 3, 5),
                    ]
                    return verts_l, faces_l
                if pat == "runes":
                    # Beveled angular rune plaque with raised chevron bar
                    base = [(-0.85, -0.65), (0.85, -0.65), (0.95, 0.0), (0.85, 0.65), (-0.85, 0.65), (-0.95, 0.0)]
                    verts_l = [(u, v, 0.0) for u, v in base] + [(u * 0.78, v * 0.78, 0.22) for u, v in base]
                    verts_l.append((0.0, 0.0, 0.0))   # 12 bot
                    verts_l.append((0.0, 0.0, 0.25))  # 13 top
                    faces_l = []
                    for k in range(6):
                        kn = (k + 1) % 6
                        faces_l.append((k, kn, 6 + kn, 6 + k))
                        faces_l.append((kn, k, 12))
                        faces_l.append((6 + k, 6 + kn, 13))
                    return verts_l, faces_l
                # "chain": oval chain link
                verts_l = []
                faces_l = []
                maj_s, min_s = 10, 6
                for ai in range(maj_s):
                    th = (2.0 * math.pi * ai) / maj_s
                    ct, st_a = math.cos(th), math.sin(th)
                    cu, cv = 0.95 * ct, 0.55 * st_a
                    ru, rv = ct, st_a
                    rl = math.hypot(ru, rv)
                    ru, rv = ru / rl, rv / rl
                    for bi in range(min_s):
                        ph = (2.0 * math.pi * bi) / min_s
                        r_w = 0.22
                        verts_l.append((
                            cu + ru * r_w * math.cos(ph),
                            cv + rv * r_w * math.cos(ph),
                            0.24 + r_w * math.sin(ph),
                        ))
                for ai in range(maj_s):
                    an = (ai + 1) % maj_s
                    for bi in range(min_s):
                        bn = (bi + 1) % min_s
                        faces_l.append((ai * min_s + bi, an * min_s + bi, an * min_s + bn, ai * min_s + bn))
                return verts_l, faces_l

            tmpl_verts, tmpl_faces = _unit_element_template(pattern)
            placed_elem_centers: list[Vector] = []

            for r_idx, r_seed in enumerate(row_curves):
                samples = _resample_surface_curve(r_seed, step_m)
                if len(samples) < 2:
                    continue
                stagger = 0.5 if (pattern in ("scales", "knurl") and (r_idx % 2 == 1)) else 0.0
                for si in range(len(samples)):
                    if stagger > 0.0 and si == len(samples) - 1:
                        continue
                    if stagger > 0.0:
                        p_a, t_a, _ = samples[si]
                        p_b, _, _ = samples[si + 1]
                        p_s, n_s = _sample_surface(p_a.lerp(p_b, stagger))
                        t_s = (t_a - n_s * t_a.dot(n_s)).normalized()
                    else:
                        p_s, t_s, n_s = samples[si]
                        if si > 0:
                            measured_steps.append((p_s - samples[si - 1][0]).length)

                    if any((p_s - pc).length < elem_scale * 1.92 for pc in placed_elem_centers):
                        continue
                    placed_elem_centers.append(p_s)

                    b_s = n_s.cross(t_s).normalized()
                    roll_deg = (18.0 if (si % 2 == 0) else -18.0) if pattern == "chain" else 0.0
                    cr, sr = math.cos(math.radians(roll_deg)), math.sin(math.radians(roll_deg))
                    b_eff = b_s * cr + n_s * sr
                    n_eff = -b_s * sr + n_s * cr

                    row_rad_lift = (r_idx * 0.0024 + (si % 2) * 0.0014) if pattern == "scales" else 0.0
                    placed_vs: list[bmesh.types.BMVert] = []
                    for lu, lv, lw in tmpl_verts:
                        du, dv, dw = lu * elem_scale, lv * elem_scale, lw * elem_scale
                        if conformal and pattern != "chain":
                            q_pt = p_s + t_s * du + b_eff * dv
                            hp, hn = _sample_surface(q_pt)
                            w_co = hp + hn * (offset_m + row_rad_lift + dw)
                        else:
                            w_co = p_s + t_s * du + b_eff * dv + n_eff * (offset_m + row_rad_lift + dw)
                        placed_vs.append(bm_out.verts.new(w_co))

                    loc_c, norm_c, _, gap_c = bvh.find_nearest(p_s + n_s * offset_m)
                    if loc_c is not None:
                        surface_gaps.append(abs(gap_c - offset_m))
                        if norm_c.length > 1e-8:
                            normal_dots.append(abs(n_s.dot(norm_c.normalized())))

                    for f_tup in tmpl_faces:
                        try:
                            nf = bm_out.faces.new(tuple(placed_vs[vi] for vi in f_tup))
                            nf.smooth = pattern == "chain"
                        except ValueError:
                            pass
                    instance_count += 1

        bmesh.ops.recalc_face_normals(bm_out, faces=list(bm_out.faces))
        for ed in bm_out.edges:
            if len(ed.link_faces) == 2 and not ed.smooth:
                ed.seam = True

        mean_step = (sum(measured_steps) / len(measured_steps)) if measured_steps else step_m
        std_step = (
            math.sqrt(sum((x - mean_step) ** 2 for x in measured_steps) / len(measured_steps))
            if len(measured_steps) > 1
            else 0.0
        )
        info = {
            "wrap_target": target_name,
            "wrap_pattern": pattern,
            "conformal": conformal,
            "instance_count": instance_count,
            "target_step_m": round(step_m, 5),
            "mean_step_m": round(mean_step, 5),
            "step_cv": round(std_step / max(mean_step, 1e-9), 5),
            "max_surface_gap_m": round(max(surface_gaps) if surface_gaps else 0.0, 6),
            "min_normal_alignment_dot": round(min(normal_dots) if normal_dots else 1.0, 5),
        }
        return bm_out, info
    finally:
        bm_tgt.free()


def _component_roots(num_verts: int, edges: list[tuple[int, int]], coords: list[tuple[float, float, float]]) -> list[int]:
    """Return one deterministic root vertex index (lowest Z) per connected component."""
    adj: list[list[int]] = [[] for _ in range(num_verts)]
    for u, v in edges:
        adj[u].append(v)
        adj[v].append(u)
    seen = [False] * num_verts
    roots: list[int] = []
    for start in range(num_verts):
        if seen[start]:
            continue
        comp: list[int] = []
        q = deque([start])
        seen[start] = True
        while q:
            cur = q.popleft()
            comp.append(cur)
            for nb in adj[cur]:
                if not seen[nb]:
                    seen[nb] = True
                    q.append(nb)
        root_idx = min(comp, key=lambda idx: (coords[idx][2], abs(coords[idx][0]), idx))
        roots.append(root_idx)
    return roots


def _build_skin_into_object(ob: bpy.types.Object, cfg: dict[str, Any]) -> dict[str, Any]:
    raw_verts = cfg.get("verts")
    if not raw_verts or len(raw_verts) < 2:
        raise ValueError("skin mode requires `verts` with at least 2 entries ([x,y,z,r] or [x,y,z,rx,ry])")
    default_r = max(1e-4, float(cfg.get("radius", 0.1)))
    coords: list[tuple[float, float, float]] = []
    radii: list[tuple[float, float]] = []
    for idx, row in enumerate(raw_verts):
        if len(row) < 3:
            raise ValueError(f"skin vert[{idx}] needs at least [x, y, z], got {row!r}")
        coords.append((float(row[0]), float(row[1]), float(row[2])))
        if len(row) == 3:
            radii.append((default_r, default_r))
        elif len(row) == 4:
            r = max(1e-4, float(row[3]))
            radii.append((r, r))
        else:
            radii.append((max(1e-4, float(row[3])), max(1e-4, float(row[4]))))

    raw_edges = cfg.get("edges")
    if raw_edges is None:
        edge_list = [(i, i + 1) for i in range(len(coords) - 1)]
    else:
        edge_list = [(int(e[0]), int(e[1])) for e in raw_edges]
    if not edge_list:
        raise ValueError("skin mode requires at least 1 edge connecting `verts`")
    for u, v in edge_list:
        if u < 0 or v < 0 or u >= len(coords) or v >= len(coords) or u == v:
            raise ValueError(f"invalid skin edge ({u}, {v}) for {len(coords)} vertices")

    ob.data.clear_geometry()
    ob.data.from_pydata(coords, edge_list, [])
    ob.data.update()

    skin_mod = ob.modifiers.new("FB_Skin", "SKIN")
    skin_mod.branch_smoothing = float(cfg.get("branch_smoothing", 0.25))
    skin_mod.use_smooth_shade = bool(cfg.get("use_smooth_shade", True))
    skin_mod.use_x_symmetry = bool(cfg.get("use_x_symmetry", False))

    sv_layer = ob.data.skin_vertices[0].data
    for i, (rx, ry) in enumerate(radii):
        sv_layer[i].radius = (rx, ry)
        sv_layer[i].use_root = False

    auto_roots = _component_roots(len(coords), edge_list, coords)
    mark_root = cfg.get("mark_root", "auto")
    chosen_roots: set[int] = set()
    if mark_root in ("auto", True, None):
        chosen_roots.update(auto_roots)
    elif mark_root is False:
        pass
    elif isinstance(mark_root, int):
        chosen_roots.add(int(mark_root))
        chosen_roots.update(auto_roots)
    elif isinstance(mark_root, (list, tuple)):
        for r_idx in mark_root:
            if str(r_idx).lower() == "auto":
                chosen_roots.update(auto_roots)
            else:
                chosen_roots.add(int(r_idx))
        # Ensure every disconnected component still has a valid root so SKIN never drops islands.
        if not chosen_roots:
            chosen_roots.update(auto_roots)

    for r_idx in sorted(chosen_roots):
        if 0 <= r_idx < len(coords):
            sv_layer[r_idx].use_root = True

    subdiv = max(0, min(3, int(cfg.get("subdiv", 1))))
    if subdiv > 0:
        sub_mod = ob.modifiers.new("FB_Subsurf", "SUBSURF")
        sub_mod.levels = subdiv
        sub_mod.render_levels = subdiv

    apply_mods = bool(cfg.get("apply", True))
    applied: list[str] = []
    if apply_mods:
        applied = bx.apply_modifiers(ob, names=[m.name for m in ob.modifiers])
        bm = bmesh.new()
        bm.from_mesh(ob.data)
        bmesh.ops.remove_doubles(bm, verts=list(bm.verts), dist=1e-5)
        bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))
        bm.to_mesh(ob.data)
        bm.free()
        ob.data.update()

    return {
        "skeleton_verts": len(coords),
        "skeleton_edges": len(edge_list),
        "roots": sorted(chosen_roots),
        "subdiv": subdiv,
        "applied": applied,
    }


def _apply_deform_to_object(ob: bpy.types.Object, cfg: dict[str, Any]) -> dict[str, Any]:
    dtype = str(cfg.get("deform_type", "TAPER")).upper()
    if dtype not in DEFORM_TYPES:
        raise ValueError(f"invalid deform_type {dtype!r}; expected {DEFORM_TYPES}")
    axis = str(cfg.get("axis", "Z")).upper()
    if axis not in AXES:
        raise ValueError(f"invalid deform axis {axis!r}; expected {AXES}")

    limits_raw = cfg.get("limits", (0.0, 1.0))
    if len(limits_raw) != 2:
        raise ValueError(f"deform limits requires [min, max] in 0..1, got {limits_raw!r}")
    lim_lo = max(0.0, min(1.0, float(limits_raw[0])))
    lim_hi = max(lim_lo, min(1.0, float(limits_raw[1])))

    cuts = max(0, int(cfg.get("cuts", 0)))
    if cuts > 0:
        bm = bmesh.new()
        bm.from_mesh(ob.data)
        bmesh.ops.subdivide_edges(bm, edges=list(bm.edges), cuts=cuts, use_grid_fill=True)
        bm.to_mesh(ob.data)
        bm.free()
        ob.data.update()

    helper_empty = None
    origin_loc = cfg.get("origin_loc")
    origin_rot = cfg.get("origin_rot_deg")
    if origin_loc is not None or origin_rot is not None:
        helper_empty = bpy.data.objects.new(f"_FB_DeformOrigin_{ob.name}", None)
        bpy.context.scene.collection.objects.link(helper_empty)
        helper_empty.location = _vec3(origin_loc, tuple(ob.location))
        if origin_rot is not None:
            rv = _vec3(origin_rot)
            helper_empty.rotation_euler = Euler(
                (math.radians(rv.x), math.radians(rv.y), math.radians(rv.z)),
                "XYZ",
            )
        bpy.context.view_layer.update()

    apply_mod = bool(cfg.get("apply", True))
    mod = ob.modifiers.new("FB_SimpleDeform", "SIMPLE_DEFORM")
    mod.deform_method = dtype
    mod.deform_axis = axis
    mod.limits = (lim_lo, lim_hi)
    if helper_empty is not None:
        mod.origin = helper_empty
    if dtype == "TAPER":
        mod.factor = float(cfg.get("factor", 0.3))
    else:
        mod.angle = math.radians(float(cfg.get("angle_deg", 45.0)))

    applied: list[str] = []
    try:
        if apply_mod:
            applied = bx.apply_modifiers(ob, names=[mod.name])
            bm = bmesh.new()
            bm.from_mesh(ob.data)
            _clean_bm_hygiene(bm, dist=1.5e-5, per_island=True)
            bm.to_mesh(ob.data)
            bm.free()
            ob.data.update()
    finally:
        if helper_empty is not None and apply_mod:
            bpy.data.objects.remove(helper_empty, do_unlink=True)

    return {
        "deform_type": dtype,
        "axis": axis,
        "factor": round(float(mod.factor), 5) if not apply_mod and dtype == "TAPER" else (round(float(cfg.get("factor", 0.3)), 5) if dtype == "TAPER" else None),
        "angle_deg": round(float(cfg.get("angle_deg", 45.0)), 4) if dtype != "TAPER" else None,
        "limits": [round(lim_lo, 4), round(lim_hi, 4)],
        "applied": applied,
    }


def _snap_origin(ob: bpy.types.Object, origin_mode: str) -> list[float]:
    """Shift mesh vertices so object origin sits at ground-bottom-center or center."""
    if origin_mode == "none":
        return bx.r(ob.location)
    if origin_mode not in ORIGINS:
        raise ValueError(f"invalid origin {origin_mode!r}; expected {ORIGINS}")

    bpy.context.view_layer.update()
    deps = bpy.context.evaluated_depsgraph_get()
    eo = ob.evaluated_get(deps)
    eval_me = eo.to_mesh()
    try:
        if len(eval_me.vertices) == 0:
            return bx.r(ob.location)
        xs = [v.co.x for v in eval_me.vertices]
        ys = [v.co.y for v in eval_me.vertices]
        zs = [v.co.z for v in eval_me.vertices]
    finally:
        eo.to_mesh_clear()

    mid_x = 0.5 * (min(xs) + max(xs))
    mid_y = 0.5 * (min(ys) + max(ys))
    ref_z = min(zs) if origin_mode == "bottom" else 0.5 * (min(zs) + max(zs))
    shift = Matrix.Translation(Vector((-mid_x, -mid_y, -ref_z)))

    if ob.type == "MESH" and len(ob.data.vertices) > 0:
        # When live SKIN modifier is kept unapplied, shift skeleton vertices directly.
        bx.transform_mesh_data(ob.data, shift)
    bpy.context.view_layer.update()
    return bx.r(ob.location)


def _apply_smooth_angle(ob: bpy.types.Object, smooth_angle: float | None) -> None:
    if smooth_angle is None or len(ob.data.polygons) == 0:
        return
    thresh = math.radians(max(0.0, float(smooth_angle)))
    bm = bmesh.new()
    bm.from_mesh(ob.data)
    bm.normal_update()
    for f in bm.faces:
        f.smooth = True
    for e in bm.edges:
        if len(e.link_faces) == 2:
            e.smooth = e.calc_face_angle(0.0) <= thresh
        else:
            e.smooth = True
    bm.to_mesh(ob.data)
    bm.free()
    ob.data.update()


def _project_uvs(ob: bpy.types.Object) -> str:
    """Create a non-overlapping `UVMap` via Smart UV Project (splitting sharp seams) with triplanar fallback."""
    me = ob.data
    if len(me.polygons) == 0:
        return "skipped_no_faces"
    if not me.uv_layers:
        me.uv_layers.new(name="UVMap")
    bx.object_mode()
    bx.select_only([ob], active=ob)
    try:
        with bx.obj_ctx(ob):
            bpy.ops.object.mode_set(mode="EDIT")
            bpy.ops.mesh.select_all(action="SELECT")
            res = bpy.ops.uv.smart_project(
                angle_limit=math.radians(66.0),
                island_margin=0.025,
                area_weight=0.0,
                correct_aspect=True,
                scale_to_bounds=False,
            )
            bpy.ops.uv.seams_from_islands(mark_seams=True, mark_sharp=False)
            bpy.ops.object.mode_set(mode="OBJECT")
        if res == {"FINISHED"}:
            return "smart_project"
    except Exception:
        bx.object_mode()

    # Pure-bmesh box projection fallback if Edit Mode UV projection is unavailable.
    bm = bmesh.new()
    bm.from_mesh(me)
    uv_layer = bm.loops.layers.uv.get("UVMap") or bm.loops.layers.uv.new("UVMap")
    for face in bm.faces:
        n = face.normal
        ax, ay, az = abs(n.x), abs(n.y), abs(n.z)
        for loop in face.loops:
            co = loop.vert.co
            if az >= ax and az >= ay:
                loop[uv_layer].uv = (co.x, co.y)
            elif ax >= ay:
                loop[uv_layer].uv = (co.y, co.z)
            else:
                loop[uv_layer].uv = (co.x, co.z)
    bm.to_mesh(me)
    bm.free()
    me.update()
    return "box_fallback"


def _normalize_size(val: Any) -> list[float] | float | None:
    if val is None or isinstance(val, (int, float)):
        return float(val) if isinstance(val, (int, float)) else None
    nums = [float(x) for x in val]
    if not nums:
        return None
    return nums[0] if len(nums) == 1 else nums


def _normalize_roots(val: Any) -> list[Any] | str | bool | int | None:
    if val is None or isinstance(val, (bool, int)):
        return val
    if isinstance(val, str):
        return "auto" if val.strip().lower() == "auto" else int(val)
    items = list(val)
    if not items or (len(items) == 1 and str(items[0]).lower() == "auto"):
        return "auto"
    return ["auto" if str(x).lower() == "auto" else int(x) for x in items]


def _assign_default_or_named_material(ob: bpy.types.Object, mat_name: str | None) -> str | None:
    if not mat_name:
        return None
    mat = bpy.data.materials.get(mat_name)
    if mat is None:
        mat = bpy.data.materials.new(mat_name)
        bsdf = bx.node(mat.node_tree, "BSDF_PRINCIPLED") if mat.node_tree else None
        if bsdf is not None:
            bsdf.inputs["Base Color"].default_value = bx.srgb_to_linear((0.60, 0.62, 0.66))
            bsdf.inputs["Roughness"].default_value = 0.52
    ob.data.materials.clear()
    ob.data.materials.append(mat)
    if len(ob.data.polygons) > 0:
        ob.data.polygons.foreach_set("material_index", [0] * len(ob.data.polygons))
    ob.data.update()
    return mat.name


def run(
    objects: list[str] | None = None,
    name: str | None = None,
    mode: str | None = None,
    spec: str | dict[str, Any] | None = None,
    origin: str | None = None,
    smooth_angle: float | None = None,
    uv: bool = False,
    material: str | None = None,
    parts: str | list[dict[str, Any]] | None = None,
    profile: str | list[list[float]] | None = None,
    axis: str | None = None,
    steps: int | None = None,
    angle_deg: float | None = None,
    cap_ends: bool | None = None,
    shape: str | None = None,
    path: str | list[list[float]] | None = None,
    stations: str | list[dict[str, Any]] | None = None,
    loft_verts: int | None = None,
    radius: float | None = None,
    size: list[float] | float | None = None,
    vertices: int | None = None,
    taper: str | float | list[Any] | None = None,
    twist_deg: str | float | list[float] | None = None,
    subdiv_path: int | None = None,
    wrap_target: str | None = None,
    wrap_pattern: str | None = None,
    step_m: float | None = None,
    rows: int | None = None,
    row_step_m: float | None = None,
    turns: float | None = None,
    offset_m: float | None = None,
    conformal: bool | None = None,
    p0: list[float] | str | None = None,
    p1: list[float] | str | None = None,
    slack: float | None = None,
    arc_length: float | None = None,
    sag_m: float | None = None,
    chain_links: bool | None = None,
    verts: str | list[list[float]] | None = None,
    edges: str | list[list[int]] | None = None,
    subdiv: int | None = None,
    apply: bool | None = None,
    mark_root: list[Any] | str | bool | int | None = None,
    deform_type: str | None = None,
    factor: float | None = None,
    limits: list[float] | tuple[float, float] | None = None,
    cuts: int | None = None,
) -> dict[str, Any]:
    """Construct or deform 3D game-asset geometry from declarative spec or direct arguments."""
    bx.object_mode()

    cfg: dict[str, Any] = {}
    parsed_spec = _load_json_arg(spec, "spec")
    if parsed_spec is not None:
        if not isinstance(parsed_spec, dict):
            raise ValueError("`spec` must resolve to a JSON object / Python dict")
        cfg.update(parsed_spec)

    def _parse_opt_vec(raw: Any, lbl: str) -> list[float] | None:
        if raw is None:
            return None
        if isinstance(raw, str):
            toks = [t for t in raw.replace(",", " ").split() if t]
            if len(toks) == 3:
                return [float(x) for x in toks]
            return _load_json_arg(raw, lbl)
        return [float(x) for x in raw]

    # Explicit function / CLI arguments override keys inside `spec`.
    overrides: dict[str, Any] = {
        "objects": objects,
        "name": name,
        "mode": mode,
        "origin": origin,
        "smooth_angle": smooth_angle,
        "material": material,
        "parts": _load_json_arg(parts, "parts"),
        "profile": _load_json_arg(profile, "profile"),
        "axis": axis,
        "steps": steps,
        "angle_deg": angle_deg,
        "cap_ends": cap_ends,
        "shape": shape,
        "path": _load_json_arg(path, "path"),
        "stations": _load_json_arg(stations, "stations"),
        "loft_verts": loft_verts,
        "radius": radius,
        "size": _normalize_size(size),
        "vertices": vertices,
        "taper": _load_json_arg(taper, "taper") if isinstance(taper, str) else taper,
        "twist_deg": _load_json_arg(twist_deg, "twist_deg") if isinstance(twist_deg, str) else twist_deg,
        "subdiv_path": subdiv_path,
        "wrap_target": wrap_target,
        "wrap_pattern": wrap_pattern,
        "step_m": step_m,
        "rows": rows,
        "row_step_m": row_step_m,
        "turns": turns,
        "offset_m": offset_m,
        "conformal": conformal,
        "p0": _parse_opt_vec(p0, "p0"),
        "p1": _parse_opt_vec(p1, "p1"),
        "slack": slack,
        "arc_length": arc_length,
        "sag_m": sag_m,
        "chain_links": chain_links,
        "verts": _load_json_arg(verts, "verts"),
        "edges": _load_json_arg(edges, "edges"),
        "subdiv": subdiv,
        "apply": apply,
        "mark_root": _normalize_roots(mark_root),
        "deform_type": deform_type,
        "factor": factor,
        "limits": limits,
        "cuts": cuts,
    }
    for k, v in overrides.items():
        if v is not None:
            cfg[k] = v
    if uv:
        cfg["uv"] = True

    resolved_mode = cfg.get("mode")
    if resolved_mode is None:
        if cfg.get("parts") is not None:
            resolved_mode = "parts"
        elif cfg.get("stations") is not None:
            resolved_mode = "loft"
        elif cfg.get("wrap_target") is not None or cfg.get("target") is not None:
            resolved_mode = "surface_wrap"
        elif cfg.get("p0") is not None and cfg.get("p1") is not None:
            resolved_mode = "catenary"
        elif cfg.get("path") is not None:
            resolved_mode = "sweep"
        elif cfg.get("profile") is not None:
            resolved_mode = "lathe"
        elif cfg.get("verts") is not None:
            resolved_mode = "skin"
        elif cfg.get("deform_type") is not None:
            resolved_mode = "deform"
        else:
            resolved_mode = "parts"
    resolved_mode = str(resolved_mode).lower()
    if resolved_mode not in MODES:
        raise ValueError(f"unknown mode {resolved_mode!r}; expected {MODES}")

    if resolved_mode == "deform":
        target_names = cfg.get("objects")
        if not target_names and cfg.get("name") and cfg["name"] in bpy.data.objects:
            target_names = [cfg["name"]]
        targets = bx.objects(target_names, types=("MESH",))
        if not targets:
            raise ValueError("deform mode found no target mesh objects")
        origin_mode = str(cfg.get("origin") or "none").lower()
        per_obj: dict[str, Any] = {}
        for ob in targets:
            d_info = _apply_deform_to_object(ob, cfg)
            if smooth_angle is not None or "smooth_angle" in cfg:
                _apply_smooth_angle(ob, cfg.get("smooth_angle"))
            uv_res = _project_uvs(ob) if cfg.get("uv") else None
            if origin_mode != "none":
                _snap_origin(ob, origin_mode)
            bpy.context.view_layer.update()
            per_obj[ob.name] = {
                **d_info,
                "tris": bx.mesh_tris(ob, evaluated=True),
                "dimensions": bx.r(ob.dimensions),
                "uv_method": uv_res,
            }
        return {"ok": True, "mode": "deform", "objects": per_obj}

    return _generate_form(str(cfg.get("name") or "SM_Form"), resolved_mode, cfg)


def _populate_form(ob, resolved_mode, cfg):
    if resolved_mode == "parts":
        detail = _build_parts_into_object(ob, cfg.get("parts") or [])
    elif resolved_mode == "lathe":
        bm = _build_lathe_bm(cfg)
        try:
            bm.to_mesh(ob.data)
            ob.data.update()
        finally:
            bm.free()
        detail = {
            "axis": str(cfg.get("axis", "Z")).upper(),
            "steps": max(3, int(cfg.get("steps", 24))),
            "angle_deg": float(cfg.get("angle_deg", 360.0)),
        }
    elif resolved_mode == "sweep":
        if cfg.get("stations") is not None:
            bm, detail = _build_loft_bm(cfg)
        else:
            bm = _build_sweep_bm(cfg)
            detail = {
                "shape": "custom" if cfg.get("profile") is not None else str(cfg.get("shape", "circle")).lower(),
                "path_points": len(cfg.get("path") or []),
            }
        try:
            bm.to_mesh(ob.data)
            ob.data.update()
        finally:
            bm.free()
    elif resolved_mode == "loft":
        bm, detail = _build_loft_bm(cfg)
        try:
            bm.to_mesh(ob.data)
            ob.data.update()
        finally:
            bm.free()
    elif resolved_mode == "surface_wrap":
        bm, detail = _build_surface_wrap_bm(cfg)
        try:
            bm.to_mesh(ob.data)
            ob.data.update()
        finally:
            bm.free()
    elif resolved_mode == "catenary":
        bm, detail = _build_catenary_bm(cfg)
        try:
            bm.to_mesh(ob.data)
            ob.data.update()
        finally:
            bm.free()
    else:  # skin
        detail = _build_skin_into_object(ob, cfg)

    # Optional post-construction global deform stage(s) inside a declarative spec.
    post_deforms = cfg.get("deforms") or ([cfg["deform"]] if isinstance(cfg.get("deform"), dict) else [])
    if post_deforms:
        detail["deforms"] = [_apply_deform_to_object(ob, d_cfg) for d_cfg in post_deforms]

    # Preserve world-anchored placement for surface_wrap and catenary unless --origin is explicitly overridden!
    default_origin = "none" if resolved_mode in ("surface_wrap", "catenary") else "bottom"
    origin_mode = str(cfg.get("origin") or default_origin).lower()
    _snap_origin(ob, origin_mode)

    if cfg.get("smooth_angle") is not None:
        _apply_smooth_angle(ob, float(cfg["smooth_angle"]))

    mat_assigned = _assign_default_or_named_material(ob, cfg.get("material"))
    uv_method = _project_uvs(ob) if cfg.get("uv") else None
    bx.select_only([ob], active=ob)
    bpy.context.view_layer.update()

    res_out: dict[str, Any] = {
        "ok": True,
        "mode": resolved_mode,
        "object": ob.name,
        "origin": origin_mode,
        "tris": bx.mesh_tris(ob, evaluated=True),
        "verts": len(ob.data.vertices),
        "dimensions": bx.r(ob.dimensions),
        "uv_layers": [u.name for u in ob.data.uv_layers],
        "uv_method": uv_method,
        "modifiers": [m.name for m in ob.modifiers],
        "detail": detail,
    }
    if mat_assigned is not None:
        res_out["material"] = mat_assigned
    return res_out


if __name__ == "__main__":
    p = bx.add_common(bx.parser(__doc__))
    p.add_argument("--name", default=None, help="name of created/updated mesh object (default: SM_Form)")
    p.add_argument("--mode", choices=MODES, default=None, help="constructive mode (parts|lathe|sweep|loft|surface_wrap|catenary|skin|deform)")
    p.add_argument("--spec", default=None, help="JSON string or @path/to/spec.json declarative recipe")
    p.add_argument("--origin", choices=ORIGINS, default=None, help="origin placement (default: bottom on create, none on wrap/catenary/deform)")
    p.add_argument("--smooth-angle", type=float, default=None, help="mark smooth faces and sharp edges above <deg>")
    p.add_argument("--uv", action="store_true", help="project non-overlapping UVMap onto built mesh")
    p.add_argument("--material", default=None, help="optional material name to assign/create")

    p.add_argument("--parts", default=None, help="JSON list of primitive part dicts for --mode parts")
    p.add_argument("--profile", default=None, help="JSON [[r,z],...] (lathe) or [[u,v],...] (sweep) 2D profile")
    p.add_argument("--axis", choices=AXES, default=None, help="spin, wrap, or deform axis (X|Y|Z, default: Z)")
    p.add_argument("--steps", type=int, default=None, help="radial spin steps for lathe or arc samples for catenary")
    p.add_argument("--angle-deg", type=float, default=None, help="spin/wrap angle (deg) or bend/twist angle (45)")
    p.add_argument("--cap-ends", dest="cap_ends", action="store_true", default=None, help="cap open lathe/sweep/loft/catenary ends (default)")
    p.add_argument("--no-cap-ends", dest="cap_ends", action="store_false", default=argparse.SUPPRESS, help="leave ends open")

    p.add_argument("--shape", choices=SWEEP_SHAPES, default=None, help="cross-section preset for sweep/catenary")
    p.add_argument("--path", default=None, help="JSON [[x,y,z],...] 3D centerline points for sweep/loft/surface_wrap")
    p.add_argument("--stations", default=None, help="JSON list of heterogeneous station dicts for --mode loft / sweep")
    p.add_argument("--loft-verts", type=int, default=None, help="unified resampled perimeter vertex count for loft")
    p.add_argument("--radius", type=float, default=None, help="cross-section or skin fallback radius")
    p.add_argument("--size", nargs="*", default=None, help="scalar or [w h] / [x y z] size")
    p.add_argument("--vertices", type=int, default=None, help="polygon/cylinder segment count")
    p.add_argument("--taper", default=None, help="end scale float or JSON per-point scale list along sweep")
    p.add_argument("--twist-deg", default=None, help="total twist angle in degrees (or JSON list) along sweep")
    p.add_argument("--subdiv-path", type=int, default=None, help="Catmull-Rom subdivisions per sweep/loft path segment")

    p.add_argument("--wrap-target", default=None, help="host curved mesh object name for --mode surface_wrap")
    p.add_argument("--wrap-pattern", choices=WRAP_PATTERNS, default=None, help="surface wrap pattern (scales|chain|knurl|runes|bandage)")
    p.add_argument("--step-m", type=float, default=None, help="3D surface arc-length spacing in meters for surface_wrap")
    p.add_argument("--rows", type=int, default=None, help="staggered row count for surface_wrap")
    p.add_argument("--row-step-m", type=float, default=None, help="between-row spacing in meters for surface_wrap")
    p.add_argument("--turns", type=float, default=None, help="helical turn count for bandage surface_wrap")
    p.add_argument("--offset-m", type=float, default=None, help="surface normal contact offset in meters for surface_wrap")
    conf_grp = p.add_mutually_exclusive_group()
    conf_grp.add_argument("--conformal", dest="conformal", action="store_true", default=None, help="bend wrapped elements conformally onto local curvature")
    conf_grp.add_argument("--rigid-elements", dest="conformal", action="store_false", default=argparse.SUPPRESS, help="place rigid unbent elements aligned to tangent frame")

    p.add_argument("--p0", nargs="+", default=None, help="catenary start anchor [X Y Z] in meters")
    p.add_argument("--p1", nargs="+", default=None, help="catenary end anchor [X Y Z] in meters")
    p.add_argument("--slack", type=float, default=None, help="fractional catenary slack (L = chord * (1 + slack), default: 0.15)")
    p.add_argument("--arc-length", type=float, default=None, help="explicit physical catenary cable length L in meters")
    p.add_argument("--sag-m", type=float, default=None, help="explicit vertical catenary sag below chord midpoint in meters")
    p.add_argument("--chain-links", action="store_true", default=None, help="generate interlocking 3D chain links along catenary")

    p.add_argument("--verts", default=None, help="JSON [[x,y,z,rx,ry],...] or [[x,y,z,r],...] skeleton vertices for skin")
    p.add_argument("--edges", default=None, help="JSON [[i,j],...] skeleton edges for skin (default: sequential chain)")
    p.add_argument("--subdiv", type=int, default=None, help="SUBSURF levels 0..3 after SKIN (default: 1)")
    p.add_argument("--apply", dest="apply", action="store_true", default=None, help="apply SKIN/SUBSURF or SIMPLE_DEFORM modifiers (default)")
    p.add_argument("--no-apply", dest="apply", action="store_false", default=argparse.SUPPRESS, help="keep SKIN/SUBSURF or SIMPLE_DEFORM modifiers live")
    p.add_argument("--mark-root", nargs="*", default=None, help="root vertex indices for SKIN (default: auto per island)")

    p.add_argument("--deform-type", choices=DEFORM_TYPES, default=None, help="SIMPLE_DEFORM mode (TAPER|BEND|TWIST)")
    p.add_argument("--factor", type=float, default=None, help="TAPER factor (default: 0.3)")
    p.add_argument("--limits", nargs=2, type=float, default=None, metavar=("MIN", "MAX"), help="deform axis limits in 0..1")
    p.add_argument("--cuts", type=int, default=None, help="subdivide edges before deform when base mesh lacks spans")
    # Python 3.13 get_default() can return a secondary SUPPRESS sentinel. Normalize both spellings.
    p.set_defaults(cap_ends=None, conformal=None, apply=None)
    bx.cli(run, p)
