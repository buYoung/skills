"""Procedural fantasy creature & monster generator with non-humanoid DEF- rigs & loops (Blender 5.3+).

Builds game-ready fantasy monsters grounded at Z = 0.0 facing -Y across 6 distinct archetypes:
  quadruped    : Dire Wolf / Hellhound / Griffon (digitigrade 3-link hind legs, scapula forelegs,
                 deep ribcage + tucked waist, fanged lupine snout, glowing eyes, dorsal mane, 4-beat gait)
  dragon       : Elder Dragon / Wyvern (horned reptilian skull + hinged jaw + SOCKET_Breath, S-neck,
                 ventral scales, 4-finger bat-wing rig + Thin Wall patagium membranes, whip spade tail)
  golem        : Stone Golem / Magma Golem (hulking 2.6 m top-heavy chiseled stone chunks + rune inlays
                 floating around levitating crystal Mana_Core, 100% single-bone rigid island skinning)
  arachnid     : Widow Spider / Crystal Crawler (armored cephalothorax + 8 glossy eyes + venomous fangs
                 + pedipalps + segmented abdomen + 8 radial 4-joint legs + alternating tetrapod scuttle)
  tentacle_orb : Beholder / Abyss Slime (translucent refractive/SSS outer dome + floating Mana_Core +
                 giant central dual-shell eye + fanged maw + 8 radial 5-bone sine-wave tentacles)
  undead       : Skeleton Knight / Lich Lord (sculpted cranium + soul-fire orbits + hinged jaw, open
                 intercostal ribcage + vertebrae + condyle limb shafts bound 100% rigidly per bone,
                 Thin Wall tattered cloak with VC_Wind, and socketed glowing Rune Greatsword / Scythe)

Usage:
  blender -b -P creature_builder.py -- --archetype dragon --variant elder_dragon --name SK_ElderDragon \
      --rig --animate --frames 24 --sockets --uv --save dragon.blend
  MCP: import creature_builder; creature_builder.run(archetype="golem", variant="magma_golem")
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import os
import random
import sys
from typing import Any

import bmesh
import bpy
from mathutils import Euler, Matrix, Quaternion, Vector

sys.dont_write_bytecode = True  # before the first local import on a raw Blender -P invocation
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bpyx as bx  # noqa: E402

ARCHETYPES: dict[str, tuple[str, ...]] = {
    "quadruped": ("dire_wolf", "hellhound", "griffon"),
    "dragon": ("elder_dragon", "wyvern"),
    "golem": ("stone_golem", "magma_golem"),
    "arachnid": ("widow_spider", "crystal_crawler"),
    "tentacle_orb": ("beholder", "abyss_slime"),
    "undead": ("skeleton_knight", "lich_lord"),
}

DEFAULT_NAMES: dict[str, str] = {
    "dire_wolf": "SK_DireWolf",
    "hellhound": "SK_Hellhound",
    "griffon": "SK_Griffon",
    "elder_dragon": "SK_ElderDragon",
    "wyvern": "SK_Wyvern",
    "stone_golem": "SK_StoneGolem",
    "magma_golem": "SK_MagmaGolem",
    "widow_spider": "SK_WidowSpider",
    "crystal_crawler": "SK_CrystalCrawler",
    "beholder": "SK_Beholder",
    "abyss_slime": "SK_AbyssSlime",
    "skeleton_knight": "SK_SkeletonKnight",
    "lich_lord": "SK_LichLord",
}


@dataclass
class BoneSpec:
    name: str
    head: Vector
    tail: Vector
    parent: str | None = "root"
    connect: bool = False
    deform: bool = True
    roll: float | None = None


@dataclass
class PartSpec:
    group: str
    bm: bmesh.types.BMesh
    mat_kind: str  # "body" | "membrane" | "jelly" | "cornea"
    color_a: tuple[float, float, float]
    color_b: tuple[float, float, float] | None = None
    roughness: float = 0.55
    metallic: float = 0.0
    emission_a: float = 0.0
    emission_b: float | None = None
    wind: bool = False
    rigid_bone: str | None = None
    allowed_bones: tuple[str, ...] | None = None


@dataclass
class SocketSpec:
    name: str
    bone: str
    location: Vector
    euler: tuple[float, float, float] = (0.0, 0.0, 0.0)


# ---------------------------------------------------------------------------
# Constructive BMesh Geometry & Deterministic Non-Overlapping UV Primitives
# ---------------------------------------------------------------------------


def _ensure_uv_and_param(bm: bmesh.types.BMesh):
    uv_layer = bm.loops.layers.uv.get("UVMap") or bm.loops.layers.uv.new("UVMap")
    t_layer = bm.verts.layers.float.get("part_t") or bm.verts.layers.float.new("part_t")
    return uv_layer, t_layer


def _finalize_bm(bm: bmesh.types.BMesh, ensure_outward: bool = True) -> bmesh.types.BMesh:
    bm.verts.index_update()
    bm.edges.index_update()
    bm.faces.index_update()
    bm.verts.ensure_lookup_table()
    bm.edges.ensure_lookup_table()
    bm.faces.ensure_lookup_table()
    for f in bm.faces:
        f.smooth = True
    for e in bm.edges:
        e.smooth = True
    if ensure_outward and bm.faces:
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
        bm.normal_update()
        # Verify positive signed volume on closed shells.
        if all(len(e.link_faces) == 2 for e in bm.edges):
            ref = bm.verts[0].co
            vol = 0.0
            for f in bm.faces:
                vs = f.verts
                for i in range(1, len(vs) - 1):
                    a = vs[0].co - ref
                    b = vs[i].co - ref
                    c = vs[i + 1].co - ref
                    vol += a.dot(b.cross(c))
            if vol < 0.0:
                bmesh.ops.reverse_faces(bm, faces=bm.faces[:])
                bm.normal_update()
    return bm


def _parallel_frames(pts: list[Vector], up_hint: Vector | None = None) -> list[tuple[Vector, Vector, Vector]]:
    """Compute twist-free parallel-transport (right, normal, tangent) frames along `pts`."""
    n = len(pts)
    tangents: list[Vector] = []
    for i in range(n):
        if i == 0:
            d = pts[1] - pts[0]
        elif i == n - 1:
            d = pts[-1] - pts[-2]
        else:
            d = pts[i + 1] - pts[i - 1]
        tangents.append(d.normalized() if d.length > 1e-7 else Vector((0.0, -1.0, 0.0)))

    hint = (up_hint.normalized() if up_hint and up_hint.length > 1e-6 else Vector((0.0, 0.0, 1.0)))
    t0 = tangents[0]
    if abs(t0.dot(hint)) > 0.94:
        hint = Vector((0.0, 1.0, 0.0)) if abs(t0.y) < 0.8 else Vector((1.0, 0.0, 0.0))
    right = t0.cross(hint).normalized()
    up = right.cross(t0).normalized()
    frames = [(right, up, t0)]

    for i in range(1, n):
        t_prev = tangents[i - 1]
        t_cur = tangents[i]
        q = t_prev.rotation_difference(t_cur)
        right = (q @ right)
        right = (right - t_cur * right.dot(t_cur))
        right = right.normalized() if right.length > 1e-6 else frames[-1][0]
        up = right.cross(t_cur).normalized()
        frames.append((right, up, t_cur))
    return frames


def make_loft_tube(
    stations: list[tuple[Vector | tuple[float, float, float], float, float]],
    sides: int = 12,
    ridge: float = 0.0,
    flatten_bottom: float = 0.0,
    ventral_blend: float = 0.0,
    up_hint: Vector | None = None,
    cap_start: bool = True,
    cap_end: bool = True,
    diamond: bool = False,
) -> bmesh.types.BMesh:
    """Loft a smooth closed quad-ring anatomical/blade tube along 3D stations `(pos, rx, rz)`."""
    bm = bmesh.new()
    uv_layer, t_layer = _ensure_uv_and_param(bm)
    pts = [p if isinstance(p, Vector) else Vector(p) for p, _, _ in stations]
    rxs = [max(float(rx), 1e-4) for _, rx, _ in stations]
    rzs = [max(float(rz), 1e-4) for _, _, rz in stations]
    frames = _parallel_frames(pts, up_hint=up_hint)
    n_rings = len(pts)
    sides = max(4, int(sides))

    v_min = 0.08 if cap_start else 0.02
    v_max = 0.92 if cap_end else 0.98
    rings: list[list[bmesh.types.BMVert]] = []

    for ri, (pt, rx, rz, (right, up, _)) in enumerate(zip(pts, rxs, rzs, frames)):
        u_t = ri / max(n_rings - 1, 1)
        ring: list[bmesh.types.BMVert] = []
        for si in range(sides):
            ang = 2.0 * math.pi * si / sides
            ca, sa = math.cos(ang), math.sin(ang)
            if diamond:
                denom = abs(ca) + abs(sa) + 1e-6
                lx = rx * (ca / denom) * 1.15
                lz = rz * (sa / denom) * 1.15
            else:
                lx = rx * ca
                lz = rz * sa
                if ridge > 0.0 and sa > 0.0:
                    lz += rz * ridge * (sa ** 3)
                if flatten_bottom > 0.0 and sa < 0.0:
                    lz *= (1.0 - flatten_bottom * abs(sa))
            v = bm.verts.new(pt + right * lx + up * lz)
            if ventral_blend > 0.0:
                vent = max(0.0, -sa) ** 1.3
                v[t_layer] = (1.0 - ventral_blend) * u_t + ventral_blend * vent
            else:
                v[t_layer] = u_t
            ring.append(v)
        rings.append(ring)

    # Quad rings with clean cylindrical UVs (no wrapped seam sharing: u0..u1 per column!)
    for ri in range(n_rings - 1):
        va = v_min + (v_max - v_min) * (ri / max(n_rings - 1, 1))
        vb = v_min + (v_max - v_min) * ((ri + 1) / max(n_rings - 1, 1))
        r0, r1 = rings[ri], rings[ri + 1]
        for si in range(sides):
            sj = (si + 1) % sides
            ua = 0.02 + 0.96 * (si / sides)
            ub = 0.02 + 0.96 * ((si + 1) / sides)
            f = bm.faces.new((r0[si], r0[sj], r1[sj], r1[si]))
            f.loops[0][uv_layer].uv = (ua, va)
            f.loops[1][uv_layer].uv = (ub, va)
            f.loops[2][uv_layer].uv = (ub, vb)
            f.loops[3][uv_layer].uv = (ua, vb)

    if cap_start:
        t0 = frames[0][2]
        cap0_co = pts[0] - t0 * (0.28 * min(rxs[0], rzs[0]))
        v_cap0 = bm.verts.new(cap0_co)
        v_cap0[t_layer] = 0.0
        r0 = rings[0]
        for si in range(sides):
            sj = (si + 1) % sides
            ua = 0.02 + 0.96 * (si / sides)
            ub = 0.02 + 0.96 * ((si + 1) / sides)
            f = bm.faces.new((v_cap0, r0[sj], r0[si]))
            f.loops[0][uv_layer].uv = (0.5 * (ua + ub), 0.015)
            f.loops[1][uv_layer].uv = (ub, v_min)
            f.loops[2][uv_layer].uv = (ua, v_min)

    if cap_end:
        tn = frames[-1][2]
        cap1_co = pts[-1] + tn * (0.35 * min(rxs[-1], rzs[-1]))
        v_cap1 = bm.verts.new(cap1_co)
        v_cap1[t_layer] = 1.0
        rn = rings[-1]
        for si in range(sides):
            sj = (si + 1) % sides
            ua = 0.02 + 0.96 * (si / sides)
            ub = 0.02 + 0.96 * ((si + 1) / sides)
            f = bm.faces.new((rn[si], rn[sj], v_cap1))
            f.loops[0][uv_layer].uv = (ua, v_max)
            f.loops[1][uv_layer].uv = (ub, v_max)
            f.loops[2][uv_layer].uv = (0.5 * (ua + ub), 0.985)

    return _finalize_bm(bm, ensure_outward=True)


def _layout_faces_grid_uv(bm: bmesh.types.BMesh) -> None:
    """Assign guaranteed non-overlapping, positive-area planar UVs per face inside [0.02, 0.98]^2."""
    uv_layer, _ = _ensure_uv_and_param(bm)
    bm.faces.ensure_lookup_table()
    faces = list(bm.faces)
    if not faces:
        return
    cols = max(1, math.ceil(math.sqrt(len(faces))))
    rows = max(1, math.ceil(len(faces) / cols))
    cell_u = 0.96 / cols
    cell_v = 0.96 / rows
    pad_u = cell_u * 0.10
    pad_v = cell_v * 0.10

    for idx, f in enumerate(faces):
        cc = idx % cols
        rr = idx // cols
        u0 = 0.02 + cc * cell_u + pad_u
        v0 = 0.02 + rr * cell_v + pad_v
        uw = max(cell_u - 2.0 * pad_u, 1e-4)
        vw = max(cell_v - 2.0 * pad_v, 1e-4)

        nrm = f.normal
        if nrm.length < 1e-7:
            nrm = Vector((0.0, 0.0, 1.0))
        ref = Vector((1.0, 0.0, 0.0)) if abs(nrm.x) < 0.8 else Vector((0.0, 1.0, 0.0))
        ax_u = nrm.cross(ref).normalized()
        ax_v = nrm.cross(ax_u).normalized()
        pts2 = [(lp.vert.co.dot(ax_u), lp.vert.co.dot(ax_v)) for lp in f.loops]
        xs = [p[0] for p in pts2]
        ys = [p[1] for p in pts2]
        dx = max(max(xs) - min(xs), 1e-6)
        dy = max(max(ys) - min(ys), 1e-6)
        x_lo, y_lo = min(xs), min(ys)
        for lp, (px, py) in zip(f.loops, pts2):
            lp[uv_layer].uv = (u0 + uw * ((px - x_lo) / dx), v0 + vw * ((py - y_lo) / dy))


def make_beveled_chunk(
    center: Vector | tuple[float, float, float],
    radii: tuple[float, float, float],
    euler_deg: tuple[float, float, float] = (0.0, 0.0, 0.0),
    taper_top: float = 0.88,
    taper_bottom: float = 0.92,
    bevel_frac: float = 0.15,
    seed: int = 1,
) -> bmesh.types.BMesh:
    """Create a chiseled dark-fantasy beveled stone/armor monolith chunk (pure quads/tris, 0 n-gons)."""
    bm = bmesh.new()
    _, t_layer = _ensure_uv_and_param(bm)
    bmesh.ops.create_cube(bm, size=2.0)
    rng = random.Random(seed)
    rx, ry, rz = radii

    ctr = center if isinstance(center, Vector) else Vector(center)
    is_centerline = abs(ctr.x) <= 1e-5 and abs(euler_deg[1]) <= 1e-5 and abs(euler_deg[2]) <= 1e-5
    for v in bm.verts:
        # Deterministic angular rock-chisel perturbation; keep centerline slabs X-symmetric!
        key_pt = (round(abs(v.co.x), 3), round(v.co.y, 3), round(v.co.z, 3)) if is_centerline else (
            round(v.co.x, 3), round(v.co.y, 3), round(v.co.z, 3)
        )
        vrng = random.Random(hash((seed, key_pt))) if seed != 0 else None
        jx = 1.0 + (vrng.uniform(-0.10, 0.10) if vrng else 0.0)
        jy = 1.0 + (vrng.uniform(-0.10, 0.10) if vrng else 0.0)
        jz = 1.0 + (vrng.uniform(-0.07, 0.07) if vrng else 0.0)
        tap = taper_top if v.co.z > 0 else taper_bottom
        v.co.x *= rx * tap * jx
        v.co.y *= ry * tap * jy
        v.co.z *= rz * jz

    min_r = min(rx, ry, rz)
    if bevel_frac > 0.0:
        bmesh.ops.bevel(
            bm,
            geom=bm.edges[:],
            offset=min_r * bevel_frac,
            offset_type="OFFSET",
            segments=1,
            profile=0.5,
            affect="EDGES",
        )
    ngons = [f for f in bm.faces if len(f.verts) > 4]
    if ngons:
        bmesh.ops.triangulate(bm, faces=ngons)

    rot = Euler([math.radians(a) for a in euler_deg], "XYZ").to_matrix().to_4x4()
    bmesh.ops.transform(bm, matrix=Matrix.Translation(ctr) @ rot, verts=bm.verts)

    zs = [v.co.z for v in bm.verts]
    zlo, zhi = min(zs), max(zs)
    for v in bm.verts:
        v[t_layer] = (v.co.z - zlo) / max(zhi - zlo, 1e-5)

    _finalize_bm(bm, ensure_outward=True)
    _layout_faces_grid_uv(bm)
    return bm


def make_octa_crystal(
    center: Vector | tuple[float, float, float],
    rx: float,
    ry: float,
    rz: float,
    euler_deg: tuple[float, float, float] = (0.0, 0.0, 0.0),
    sides: int = 6,
) -> bmesh.types.BMesh:
    """Create a sharp double-terminated hexagonal/octagonal mana crystal or rune shard."""
    stations = [
        (Vector((0.0, 0.0, -rz * 0.92)), rx * 0.16, ry * 0.16),
        (Vector((0.0, 0.0, -rz * 0.35)), rx, ry),
        (Vector((0.0, 0.0, rz * 0.35)), rx * 0.92, ry * 0.92),
        (Vector((0.0, 0.0, rz * 0.95)), rx * 0.14, ry * 0.14),
    ]
    bm = make_loft_tube(stations, sides=sides, up_hint=Vector((0.0, 1.0, 0.0)))
    rot = Euler([math.radians(a) for a in euler_deg], "XYZ").to_matrix().to_4x4()
    ctr = center if isinstance(center, Vector) else Vector(center)
    bmesh.ops.transform(bm, matrix=Matrix.Translation(ctr) @ rot, verts=bm.verts)
    return _finalize_bm(bm, ensure_outward=True)


def make_multi_wing_web(
    rib_paths: list[list[Vector]],
    sub_cols: int = 4,
    scallop: float = 0.11,
    camber_z: float = 0.03,
) -> bmesh.types.BMesh:
    """Build one continuous welded bat-wing patagium sheet spanning all wing digits (`0` duplicate verts!)."""
    bm = bmesh.new()
    uv_layer, t_layer = _ensure_uv_and_param(bm)
    rows = min(len(p) for p in rib_paths)
    n_panels = len(rib_paths) - 1
    total_cols = n_panels * sub_cols
    grid: list[list[bmesh.types.BMVert]] = []

    for r in range(rows):
        v_frac = r / max(rows - 1, 1)
        row_vs: list[bmesh.types.BMVert] = []
        for pi in range(n_panels):
            pa, pb = rib_paths[pi][r], rib_paths[pi + 1][r]
            c_end = sub_cols + 1 if pi == n_panels - 1 else sub_cols
            for c in range(c_end):
                u_local = c / sub_cols
                arch = math.sin(math.pi * u_local)
                pt = pa.lerp(pb, u_local) + Vector((
                    0.0,
                    -scallop * arch * (v_frac ** 1.4),
                    camber_z * arch * math.sin(math.pi * v_frac),
                ))
                v = bm.verts.new(pt)
                v[t_layer] = v_frac
                row_vs.append(v)
        grid.append(row_vs)

    for r in range(rows - 1):
        va = 0.03 + 0.94 * (r / max(rows - 1, 1))
        vb = 0.03 + 0.94 * ((r + 1) / max(rows - 1, 1))
        for col in range(total_cols):
            ua = 0.03 + 0.94 * (col / total_cols)
            ub = 0.03 + 0.94 * ((col + 1) / total_cols)
            f = bm.faces.new((grid[r][col], grid[r][col + 1], grid[r + 1][col + 1], grid[r + 1][col]))
            f.loops[0][uv_layer].uv = (ua, va)
            f.loops[1][uv_layer].uv = (ub, va)
            f.loops[2][uv_layer].uv = (ub, vb)
            f.loops[3][uv_layer].uv = (ua, vb)

    return _finalize_bm(bm, ensure_outward=False)


def make_tattered_cloak(
    top_y: float,
    top_z: float,
    bot_y: float,
    bot_z: float,
    top_half_x: float,
    bot_half_x: float,
    cols: int = 14,
    rows: int = 9,
) -> bmesh.types.BMesh:
    """Create a draped billowing necromancer shroud with jagged tattered bottom hem & VC_Wind."""
    bm = bmesh.new()
    uv_layer, t_layer = _ensure_uv_and_param(bm)
    grid: list[list[bmesh.types.BMVert]] = []

    for r in range(rows):
        vf = r / max(rows - 1, 1)
        hx = top_half_x + (bot_half_x - top_half_x) * (vf ** 0.85)
        base_y = top_y + (bot_y - top_y) * (vf ** 1.15)
        base_z = top_z + (bot_z - top_z) * vf
        row_vs: list[bmesh.types.BMVert] = []
        for c in range(cols + 1):
            uf = c / cols
            sx = (uf * 2.0) - 1.0  # -1 .. +1 symmetric!
            # Wrap forward around shoulders at top, flare into fluted folds toward bottom
            wrap_y = -0.10 * (1.0 - vf * 0.55) * (sx ** 2)
            pleat_y = 0.028 * vf * math.cos(sx * math.pi * 3.0)
            # Symmetric jagged sawtooth tatters at hem
            tatter_z = -0.11 * (vf ** 2.2) * (0.5 + 0.5 * math.cos(sx * math.pi * 5.0))
            pt = Vector((sx * hx, base_y + wrap_y + pleat_y, max(0.05, base_z + tatter_z)))
            v = bm.verts.new(pt)
            v[t_layer] = vf
            row_vs.append(v)
        grid.append(row_vs)

    for r in range(rows - 1):
        va = 0.03 + 0.94 * (r / max(rows - 1, 1))
        vb = 0.03 + 0.94 * ((r + 1) / max(rows - 1, 1))
        for c in range(cols):
            ua = 0.03 + 0.94 * (c / cols)
            ub = 0.03 + 0.94 * ((c + 1) / cols)
            f = bm.faces.new((grid[r][c], grid[r + 1][c], grid[r + 1][c + 1], grid[r][c + 1]))
            f.loops[0][uv_layer].uv = (ua, va)
            f.loops[1][uv_layer].uv = (ua, vb)
            f.loops[2][uv_layer].uv = (ub, vb)
            f.loops[3][uv_layer].uv = (ub, va)

    return _finalize_bm(bm, ensure_outward=False)


def mirror_bm_x(src: bmesh.types.BMesh) -> bmesh.types.BMesh:
    """Return an X-mirrored copy of `src` with reversed face winding so outward normals stay clean."""
    bm = src.copy()
    bmesh.ops.scale(bm, vec=(-1.0, 1.0, 1.0), verts=bm.verts)
    bmesh.ops.reverse_faces(bm, faces=bm.faces[:])
    bm.normal_update()
    return bm


def make_eye_orb(center: Vector, radius: float, forward: Vector = Vector((0.0, -1.0, 0.0))) -> bmesh.types.BMesh:
    fwd = forward.normalized()
    stations = [
        (center - fwd * (radius * 0.72), radius * 0.45, radius * 0.45),
        (center - fwd * (radius * 0.25), radius * 0.92, radius * 0.92),
        (center + fwd * (radius * 0.25), radius * 0.95, radius * 0.95),
        (center + fwd * (radius * 0.78), radius * 0.48, radius * 0.48),
    ]
    return make_loft_tube(stations, sides=10, up_hint=Vector((0.0, 0.0, 1.0)))


# ---------------------------------------------------------------------------
# Shader & Material Builders (Vertex-Color Driven, <= 3 Draw-Call Slots)
# ---------------------------------------------------------------------------


def _build_body_material(mat_name: str, bump_scale: float = 18.0) -> bpy.types.Material:
    mat = bpy.data.materials.get(mat_name) or bpy.data.materials.new(mat_name)
    nt = mat.node_tree
    nt.nodes.clear()

    out = nt.nodes.new("ShaderNodeOutputMaterial")
    out.location = (620, 0)
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.location = (260, 0)
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

    vcol = nt.nodes.new("ShaderNodeVertexColor")
    vcol.layer_name = "Col"
    vcol.location = (-520, 260)

    fx_attr = nt.nodes.new("ShaderNodeAttribute")
    fx_attr.attribute_name = "MatFX"
    fx_attr.location = (-520, -40)

    sep = nt.nodes.new("ShaderNodeSeparateColor")
    sep.location = (-280, -40)
    nt.links.new(fx_attr.outputs["Color"], sep.inputs["Color"])

    # Subtle 3D procedural micro-surface variation & tactile bump (scales/stone/chitin/bone)
    coord = nt.nodes.new("ShaderNodeTexCoord")
    coord.location = (-760, -340)
    noise = nt.nodes.new("ShaderNodeTexNoise")
    noise.location = (-520, -340)
    noise.inputs["Scale"].default_value = bump_scale
    noise.inputs["Detail"].default_value = 4.0
    noise.inputs["Roughness"].default_value = 0.65
    nt.links.new(coord.outputs["Object"], noise.inputs["Vector"])

    mix_col = nt.nodes.new("ShaderNodeMix")
    mix_col.data_type = "RGBA"
    mix_col.blend_type = "MULTIPLY"
    mix_col.inputs["Factor"].default_value = 0.16
    mix_col.location = (-60, 240)
    nt.links.new(vcol.outputs["Color"], mix_col.inputs[6])
    nt.links.new(noise.outputs["Color"], mix_col.inputs[7])
    nt.links.new(mix_col.outputs[2], bsdf.inputs["Base Color"])

    bump = nt.nodes.new("ShaderNodeBump")
    bump.location = (-20, -320)
    bump.inputs["Strength"].default_value = 0.18
    bump.inputs["Distance"].default_value = 0.008
    nt.links.new(noise.outputs["Fac"], bump.inputs["Height"])
    nt.links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])

    nt.links.new(sep.outputs["Red"], bsdf.inputs["Roughness"])
    nt.links.new(sep.outputs["Green"], bsdf.inputs["Metallic"])

    em_mul = nt.nodes.new("ShaderNodeMath")
    em_mul.operation = "MULTIPLY"
    em_mul.inputs[1].default_value = 7.5
    em_mul.location = (-40, -120)
    nt.links.new(sep.outputs["Blue"], em_mul.inputs[0])
    nt.links.new(vcol.outputs["Color"], bsdf.inputs["Emission Color"])
    nt.links.new(em_mul.outputs["Value"], bsdf.inputs["Emission Strength"])

    mat.use_backface_culling = True
    mat.surface_render_method = "DITHERED"
    mat.diffuse_color = (0.35, 0.32, 0.38, 1.0)
    return mat


def _build_membrane_material(mat_name: str, tint_srgb: tuple[float, float, float]) -> bpy.types.Material:
    """Build double-sided Thin Wall patagium / tattered cloak shader (`use_backface_culling = False`)."""
    mat = bpy.data.materials.get(mat_name) or bpy.data.materials.new(mat_name)
    nt = mat.node_tree
    nt.nodes.clear()

    out = nt.nodes.new("ShaderNodeOutputMaterial")
    out.location = (480, 0)
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.location = (140, 0)
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

    vcol = nt.nodes.new("ShaderNodeVertexColor")
    vcol.layer_name = "Col"
    vcol.location = (-360, 180)
    fx_attr = nt.nodes.new("ShaderNodeAttribute")
    fx_attr.attribute_name = "MatFX"
    fx_attr.location = (-360, -80)
    sep = nt.nodes.new("ShaderNodeSeparateColor")
    sep.location = (-140, -80)
    nt.links.new(fx_attr.outputs["Color"], sep.inputs["Color"])

    nt.links.new(vcol.outputs["Color"], bsdf.inputs["Base Color"])
    nt.links.new(sep.outputs["Red"], bsdf.inputs["Roughness"])
    nt.links.new(vcol.outputs["Color"], bsdf.inputs["Emission Color"])
    em_mul = nt.nodes.new("ShaderNodeMath")
    em_mul.operation = "MULTIPLY"
    em_mul.inputs[1].default_value = 3.5
    em_mul.location = (-10, -120)
    nt.links.new(sep.outputs["Blue"], em_mul.inputs[0])
    nt.links.new(em_mul.outputs["Value"], bsdf.inputs["Emission Strength"])

    if "Thin Wall" in bsdf.inputs:
        bsdf.inputs["Thin Wall"].default_value = True
    bsdf.inputs["Subsurface Weight"].default_value = 0.42
    bsdf.inputs["Subsurface Scale"].default_value = 0.02

    mat.use_backface_culling = False
    mat.surface_render_method = "DITHERED"
    mat.diffuse_color = bx.srgb_to_linear(tint_srgb)
    return mat


def _build_jelly_material(mat_name: str, tint_srgb: tuple[float, float, float]) -> bpy.types.Material:
    """Translucent refractive + SSS outer dome material for Beholder / Abyss Slime."""
    mat = bpy.data.materials.get(mat_name) or bpy.data.materials.new(mat_name)
    nt = mat.node_tree
    nt.nodes.clear()

    out = nt.nodes.new("ShaderNodeOutputMaterial")
    out.location = (460, 0)
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.location = (120, 0)
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

    vcol = nt.nodes.new("ShaderNodeVertexColor")
    vcol.layer_name = "Col"
    vcol.location = (-240, 120)
    nt.links.new(vcol.outputs["Color"], bsdf.inputs["Base Color"])
    nt.links.new(vcol.outputs["Color"], bsdf.inputs["Emission Color"])

    bsdf.inputs["Roughness"].default_value = 0.08
    bsdf.inputs["IOR"].default_value = 1.38
    bsdf.inputs["Transmission Weight"].default_value = 0.72
    bsdf.inputs["Subsurface Weight"].default_value = 0.30
    bsdf.inputs["Subsurface Scale"].default_value = 0.03
    bsdf.inputs["Alpha"].default_value = 0.46
    bsdf.inputs["Emission Strength"].default_value = 0.35

    mat.use_backface_culling = False
    mat.surface_render_method = "BLENDED"
    rgba = bx.srgb_to_linear(tint_srgb)
    mat.diffuse_color = (rgba[0], rgba[1], rgba[2], 0.46)
    return mat


def _build_cornea_material(mat_name: str) -> bpy.types.Material:
    """Outer glossy refractive cornea dome (`IOR = 1.376`) for dual-shell monster eyes."""
    mat = bpy.data.materials.get(mat_name) or bpy.data.materials.new(mat_name)
    nt = mat.node_tree
    nt.nodes.clear()

    out = nt.nodes.new("ShaderNodeOutputMaterial")
    out.location = (380, 0)
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.location = (60, 0)
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

    bsdf.inputs["Base Color"].default_value = (1.0, 1.0, 1.0, 1.0)
    bsdf.inputs["Roughness"].default_value = 0.015
    bsdf.inputs["IOR"].default_value = 1.376
    bsdf.inputs["Transmission Weight"].default_value = 0.95
    bsdf.inputs["Alpha"].default_value = 0.10
    bsdf.inputs["Coat Weight"].default_value = 1.0
    bsdf.inputs["Coat Roughness"].default_value = 0.01

    mat.use_backface_culling = True
    mat.surface_render_method = "BLENDED"
    mat.diffuse_color = (0.95, 0.98, 1.0, 0.10)
    return mat


# ---------------------------------------------------------------------------
# Archetype 1: QUADRUPED (Dire Wolf / Hellhound / Griffon)
# ---------------------------------------------------------------------------


def _build_quadruped_recipe(variant: str) -> tuple[list[BoneSpec], list[PartSpec], list[SocketSpec]]:
    if variant == "hellhound":
        fur_hi = (0.18, 0.13, 0.14)
        fur_lo = (0.34, 0.16, 0.11)
        mane_col = (1.0, 0.34, 0.05)
        eye_col = (1.0, 0.45, 0.04)
        claw_col = (1.0, 0.36, 0.08)
        mane_em = 0.85
        claw_em = 0.55
    elif variant == "griffon":
        fur_hi = (0.62, 0.42, 0.18)
        fur_lo = (0.88, 0.78, 0.58)
        mane_col = (0.95, 0.82, 0.45)
        eye_col = (1.0, 0.72, 0.08)
        claw_col = (0.15, 0.13, 0.10)
        mane_em = 0.10
        claw_em = 0.0
    else:  # dire_wolf
        fur_hi = (0.22, 0.26, 0.34)
        fur_lo = (0.66, 0.71, 0.78)
        mane_col = (0.12, 0.15, 0.21)
        eye_col = (0.22, 0.88, 1.0)
        claw_col = (0.12, 0.13, 0.16)
        mane_em = 0.0
        claw_em = 0.0

    bones: list[BoneSpec] = [
        BoneSpec("spine", Vector((0, 0.48, 0.74)), Vector((0, 0.16, 0.76)), "root", False),
        BoneSpec("spine.001", Vector((0, 0.16, 0.76)), Vector((0, -0.14, 0.80)), "spine", True),
        BoneSpec("chest", Vector((0, -0.14, 0.80)), Vector((0, -0.44, 0.84)), "spine.001", True),
        BoneSpec("neck", Vector((0, -0.44, 0.84)), Vector((0, -0.66, 1.03)), "chest", True),
        BoneSpec("head", Vector((0, -0.66, 1.03)), Vector((0, -0.98, 1.01)), "neck", True),
        BoneSpec("jaw", Vector((0, -0.71, 0.96)), Vector((0, -0.96, 0.88)), "head", False),
        BoneSpec("tail.001", Vector((0, 0.50, 0.75)), Vector((0, 0.74, 0.71)), "spine", False),
        BoneSpec("tail.002", Vector((0, 0.74, 0.71)), Vector((0, 0.98, 0.64)), "tail.001", True),
        BoneSpec("tail.003", Vector((0, 0.98, 0.64)), Vector((0, 1.20, 0.60)), "tail.002", True),
        BoneSpec("tail.004", Vector((0, 1.20, 0.60)), Vector((0, 1.38, 0.64)), "tail.003", True),
    ]
    l_bones = [
        BoneSpec("ear.L", Vector((0.085, -0.66, 1.11)), Vector((0.145, -0.56, 1.31)), "head", False),
        BoneSpec("shoulder.L", Vector((0.07, -0.32, 0.83)), Vector((0.16, -0.34, 0.70)), "chest", False),
        BoneSpec("front_thigh.L", Vector((0.16, -0.34, 0.70)), Vector((0.165, -0.25, 0.42)), "shoulder.L", True),
        BoneSpec("front_shin.L", Vector((0.165, -0.25, 0.42)), Vector((0.16, -0.33, 0.12)), "front_thigh.L", True),
        BoneSpec("front_paw.L", Vector((0.16, -0.33, 0.12)), Vector((0.16, -0.47, 0.025)), "front_shin.L", True),
        BoneSpec("thigh.L", Vector((0.145, 0.44, 0.74)), Vector((0.165, 0.30, 0.47)), "spine", False),
        BoneSpec("shin.L", Vector((0.165, 0.30, 0.47)), Vector((0.16, 0.54, 0.28)), "thigh.L", True),
        BoneSpec("hock.L", Vector((0.16, 0.54, 0.28)), Vector((0.155, 0.44, 0.09)), "shin.L", True),
        BoneSpec("hind_paw.L", Vector((0.155, 0.44, 0.09)), Vector((0.155, 0.30, 0.025)), "hock.L", True),
    ]
    bones.extend(l_bones)

    parts: list[PartSpec] = []
    torso_bones = ("spine", "spine.001", "chest", "neck", "head")

    torso_stations = [
        ((0, 0.58, 0.74), 0.11, 0.12),
        ((0, 0.44, 0.74), 0.165, 0.175),
        ((0, 0.20, 0.76), 0.140, 0.150),
        ((0, -0.05, 0.79), 0.195, 0.24),
        ((0, -0.28, 0.81), 0.235, 0.285),
        ((0, -0.46, 0.86), 0.205, 0.245),
        ((0, -0.60, 0.98), 0.165, 0.185),
        ((0, -0.72, 1.06), 0.155, 0.155),
        ((0, -0.86, 1.04), 0.098, 0.092),
        ((0, -1.01, 1.01), 0.068, 0.062),
        ((0, -1.08, 1.00), 0.042, 0.042),
    ]
    if variant == "griffon":
        torso_stations[-1] = ((0, -1.11, 0.94), 0.018, 0.045)
    parts.append(PartSpec(
        "Body",
        make_loft_tube(torso_stations, sides=14, ridge=0.22, ventral_blend=0.75),
        "body", fur_hi, fur_lo, roughness=0.62, allowed_bones=torso_bones,
    ))

    # Snarling open lower mandible + glowing/crimson maw + 4 large ivory canine fangs
    jaw_bm = make_loft_tube([
        ((0, -0.68, 0.96), 0.092, 0.050),
        ((0, -0.84, 0.91), 0.072, 0.038),
        ((0, -0.99, 0.87), 0.046, 0.028),
    ], sides=10, flatten_bottom=0.25)
    parts.append(PartSpec("Head", jaw_bm, "body", fur_hi, fur_lo, roughness=0.58, rigid_bone="jaw"))

    for side_sgn in (1.0, -1.0):
        # Fierce angled brow ridge + swept-back lupine cheek ruff!
        brow = make_beveled_chunk(
            (side_sgn * 0.085, -0.77, 1.10), (0.048, 0.065, 0.022),
            euler_deg=(10, side_sgn * 22, side_sgn * -12), seed=0,
        )
        ruff = make_loft_tube([
            ((side_sgn * 0.125, -0.66, 1.01), 0.042, 0.052),
            ((side_sgn * 0.175, -0.54, 0.99), 0.026, 0.032),
            ((side_sgn * 0.195, -0.43, 0.98), 0.005, 0.006),
        ], sides=6, diamond=True)
        parts.append(PartSpec("Head", brow, "body", fur_hi, roughness=0.55, rigid_bone="head"))
        parts.append(PartSpec("Head", ruff, "body", fur_hi, mane_col, roughness=0.60, emission_b=mane_em * 0.4, rigid_bone="head"))

        u_fang = make_loft_tube([
            ((side_sgn * 0.052, -0.94, 1.00), 0.017, 0.017),
            ((side_sgn * 0.054, -0.96, 0.94), 0.011, 0.011),
            ((side_sgn * 0.050, -0.97, 0.89), 0.002, 0.002),
        ], sides=6)
        l_fang = make_loft_tube([
            ((side_sgn * 0.040, -0.94, 0.88), 0.015, 0.015),
            ((side_sgn * 0.042, -0.95, 0.93), 0.009, 0.009),
            ((side_sgn * 0.040, -0.95, 0.96), 0.002, 0.002),
        ], sides=6)
        parts.append(PartSpec("Head", u_fang, "body", (0.96, 0.93, 0.86), roughness=0.22, rigid_bone="head"))
        parts.append(PartSpec("Head", l_fang, "body", (0.96, 0.93, 0.86), roughness=0.22, rigid_bone="jaw"))

        eye_bm = make_eye_orb(Vector((side_sgn * 0.102, -0.78, 1.068)), 0.033, Vector((0.38 * side_sgn, -0.92, 0.06)))
        parts.append(PartSpec("Head", eye_bm, "body", eye_col, roughness=0.06, emission_a=1.0, rigid_bone="head"))

        ear_name = "ear.L" if side_sgn > 0 else "ear.R"
        ear_bm = make_loft_tube([
            ((side_sgn * 0.080, -0.66, 1.11), 0.048, 0.034),
            ((side_sgn * 0.125, -0.59, 1.23), 0.034, 0.022),
            ((side_sgn * 0.155, -0.54, 1.33), 0.006, 0.006),
        ], sides=8, diamond=True)
        parts.append(PartSpec("Head", ear_bm, "body", fur_hi, mane_col, roughness=0.58, emission_b=mane_em * 0.35, rigid_bone=ear_name))

    # Layered dorsal mane & bilateral shoulder hackle spikes (swept backward at 45 deg, not vertical cone!)
    spike_specs = [
        (0.0, -0.55, 1.06, 0.14, "neck"),
        (0.0, -0.42, 1.02, 0.18, "chest"),
        (0.09, -0.36, 0.99, 0.15, "chest"),
        (-0.09, -0.36, 0.99, 0.15, "chest"),
        (0.0, -0.26, 1.00, 0.19, "chest"),
        (0.0, -0.10, 0.96, 0.16, "spine.001"),
        (0.0, 0.08, 0.90, 0.13, "spine.001"),
        (0.0, 0.26, 0.87, 0.11, "spine"),
    ]
    for sx, sy, sz, slen, sbone in spike_specs:
        sp_bm = make_loft_tube([
            ((sx * 0.85, sy, sz - 0.04), 0.042, 0.045),
            ((sx * 1.10, sy + slen * 0.65, sz + slen * 0.42), 0.025, 0.028),
            ((sx * 1.25, sy + slen * 1.25, sz + slen * 0.72), 0.004, 0.004),
        ], sides=6, diamond=True)
        parts.append(PartSpec(
            "Mane", sp_bm, "body", fur_hi, mane_col,
            roughness=0.45, emission_a=0.0, emission_b=mane_em, rigid_bone=sbone,
        ))

    # Sleek tapered wolf tail with fur-tuft ridge
    tail_bm = make_loft_tube([
        ((0, 0.48, 0.75), 0.068, 0.068),
        ((0, 0.74, 0.71), 0.082, 0.088),
        ((0, 1.00, 0.64), 0.078, 0.085),
        ((0, 1.22, 0.60), 0.052, 0.056),
        ((0, 1.40, 0.64), 0.010, 0.012),
    ], sides=10, ridge=0.28)
    parts.append(PartSpec(
        "Tail", tail_bm, "body", fur_hi, mane_col,
        roughness=0.68, emission_b=mane_em * 0.45,
        allowed_bones=("spine", "tail.001", "tail.002", "tail.003", "tail.004"),
    ))

    # 5. Forelegs & 3-Link Digitigrade Hind Legs (built on +X then mirrored cleanly to -X)
    fore_l = make_loft_tube([
        ((0.13, -0.32, 0.82), 0.095, 0.115),
        ((0.16, -0.34, 0.68), 0.088, 0.105),
        ((0.165, -0.25, 0.42), 0.062, 0.072),
        ((0.16, -0.33, 0.12), 0.046, 0.050),
        ((0.16, -0.40, 0.045), 0.062, 0.042),
        ((0.16, -0.49, 0.032), 0.055, 0.032),
    ], sides=10, flatten_bottom=0.45, up_hint=Vector((0, -1, 0)))
    fore_r = mirror_bm_x(fore_l)
    parts.append(PartSpec(
        "Body", fore_l, "body", fur_hi, fur_lo, roughness=0.68,
        allowed_bones=("chest", "shoulder.L", "front_thigh.L", "front_shin.L", "front_paw.L"),
    ))
    parts.append(PartSpec(
        "Body", fore_r, "body", fur_hi, fur_lo, roughness=0.68,
        allowed_bones=("chest", "shoulder.R", "front_thigh.R", "front_shin.R", "front_paw.R"),
    ))

    hind_l = make_loft_tube([
        ((0.12, 0.44, 0.76), 0.105, 0.135),
        ((0.165, 0.30, 0.47), 0.082, 0.095),  # stifle (forward knee)
        ((0.16, 0.54, 0.28), 0.052, 0.062),   # elevated hock!
        ((0.155, 0.44, 0.09), 0.044, 0.046),
        ((0.155, 0.36, 0.042), 0.060, 0.040),
        ((0.155, 0.28, 0.030), 0.052, 0.030),
    ], sides=10, flatten_bottom=0.45, up_hint=Vector((0, -1, 0)))
    hind_r = mirror_bm_x(hind_l)
    parts.append(PartSpec(
        "Body", hind_l, "body", fur_hi, fur_lo, roughness=0.68,
        allowed_bones=("spine", "thigh.L", "shin.L", "hock.L", "hind_paw.L"),
    ))
    parts.append(PartSpec(
        "Body", hind_r, "body", fur_hi, fur_lo, roughness=0.68,
        allowed_bones=("spine", "thigh.R", "shin.R", "hock.R", "hind_paw.R"),
    ))

    # Grounded razor claws on all 4 paws (resting right at Z = 0.000)
    for paw_y, paw_x, bone_stem in ((-0.48, 0.16, "front_paw"), (0.29, 0.155, "hind_paw")):
        for side_sgn, sfx in ((1.0, "L"), (-1.0, "R")):
            for dx in (-0.028, 0.0, 0.028):
                cx = side_sgn * paw_x + dx
                claw_bm = make_loft_tube([
                    ((cx, paw_y + 0.02, 0.032), 0.013, 0.015),
                    ((cx, paw_y - 0.035, 0.018), 0.009, 0.011),
                    ((cx, paw_y - 0.075, 0.003), 0.002, 0.002),
                ], sides=6, diamond=True)
                parts.append(PartSpec(
                    "Body", claw_bm, "body", claw_col, roughness=0.30,
                    emission_a=claw_em, rigid_bone=f"{bone_stem}.{sfx}",
                ))

    sockets = [
        SocketSpec("SOCKET_Breath", "jaw", Vector((0, -0.96, 0.95))),
        SocketSpec("SOCKET_Head", "head", Vector((0, -0.72, 1.15))),
        SocketSpec("SOCKET_TailTip", "tail.004", Vector((0, 1.40, 0.60))),
    ]
    return bones, parts, sockets


# ---------------------------------------------------------------------------
# Archetype 2: DRAGON (Elder Dragon / Wyvern)
# ---------------------------------------------------------------------------


def _build_dragon_recipe(variant: str) -> tuple[list[BoneSpec], list[PartSpec], list[SocketSpec]]:
    is_wyvern = variant == "wyvern"
    if is_wyvern:
        scale_col = (0.09, 0.24, 0.18)
        belly_col = (0.48, 0.58, 0.34)
        horn_col = (0.12, 0.10, 0.09)
        glow_col = (0.32, 1.0, 0.22)
        mem_col = (0.18, 0.42, 0.24)
    else:  # elder_dragon
        scale_col = (0.26, 0.05, 0.05)
        belly_col = (0.72, 0.48, 0.18)
        horn_col = (0.14, 0.11, 0.10)
        glow_col = (1.0, 0.36, 0.04)
        mem_col = (0.48, 0.10, 0.06)

    bones: list[BoneSpec] = [
        BoneSpec("spine", Vector((0, 0.46, 0.88)), Vector((0, 0.10, 0.96)), "root", False),
        BoneSpec("spine.001", Vector((0, 0.10, 0.96)), Vector((0, -0.22, 1.08)), "spine", True),
        BoneSpec("chest", Vector((0, -0.22, 1.08)), Vector((0, -0.54, 1.24)), "spine.001", True),
        BoneSpec("neck.001", Vector((0, -0.54, 1.24)), Vector((0, -0.74, 1.52)), "chest", True),
        BoneSpec("neck.002", Vector((0, -0.74, 1.52)), Vector((0, -0.84, 1.82)), "neck.001", True),
        BoneSpec("neck.003", Vector((0, -0.84, 1.82)), Vector((0, -0.98, 1.98)), "neck.002", True),
        BoneSpec("head", Vector((0, -0.98, 1.98)), Vector((0, -1.36, 1.92)), "neck.003", True),
        BoneSpec("jaw", Vector((0, -1.03, 1.89)), Vector((0, -1.34, 1.79)), "head", False),
        BoneSpec("tail.001", Vector((0, 0.48, 0.87)), Vector((0, 0.88, 0.72)), "spine", False),
        BoneSpec("tail.002", Vector((0, 0.88, 0.72)), Vector((0, 1.30, 0.54)), "tail.001", True),
        BoneSpec("tail.003", Vector((0, 1.30, 0.54)), Vector((0, 1.72, 0.42)), "tail.002", True),
        BoneSpec("tail.004", Vector((0, 1.72, 0.42)), Vector((0, 2.12, 0.46)), "tail.003", True),
        BoneSpec("tail.005", Vector((0, 2.12, 0.46)), Vector((0, 2.48, 0.58)), "tail.004", True),
    ]

    # 4-Finger Bat-Wing Skeleton + Hind Legs (+ Forelegs on Elder Dragon)
    w_sh = Vector((0.16, -0.36, 1.24))
    w_el = Vector((0.62, -0.14, 1.58))
    w_wr = Vector((1.08, -0.44, 1.92))
    d_tips = [
        Vector((1.88, -0.62, 2.08)),  # digit 1 (leading outer)
        Vector((1.82, -0.05, 1.66)),  # digit 2
        Vector((1.48, 0.34, 1.24)),   # digit 3
        Vector((1.04, 0.48, 0.94)),   # digit 4 (trailing inner)
    ]
    l_bones = [
        BoneSpec("wing_shoulder.L", w_sh, Vector((0.26, -0.30, 1.30)), "chest", False),
        BoneSpec("wing_arm.L", Vector((0.26, -0.30, 1.30)), w_el, "wing_shoulder.L", True),
        BoneSpec("wing_forearm.L", w_el, w_wr, "wing_arm.L", True),
        BoneSpec("wing_digit_1.L", w_wr, d_tips[0], "wing_forearm.L", False),
        BoneSpec("wing_digit_2.L", w_wr, d_tips[1], "wing_forearm.L", False),
        BoneSpec("wing_digit_3.L", w_wr, d_tips[2], "wing_forearm.L", False),
        BoneSpec("wing_digit_4.L", w_wr, d_tips[3], "wing_forearm.L", False),
        BoneSpec("thigh.L", Vector((0.20, 0.36, 0.86)), Vector((0.27, 0.16, 0.54)), "spine", False),
        BoneSpec("shin.L", Vector((0.27, 0.16, 0.54)), Vector((0.26, 0.46, 0.30)), "thigh.L", True),
        BoneSpec("hock.L", Vector((0.26, 0.46, 0.30)), Vector((0.25, 0.32, 0.09)), "shin.L", True),
        BoneSpec("hind_paw.L", Vector((0.25, 0.32, 0.09)), Vector((0.25, 0.12, 0.025)), "hock.L", True),
    ]
    if not is_wyvern:
        l_bones.extend([
            BoneSpec("front_thigh.L", Vector((0.20, -0.44, 1.06)), Vector((0.24, -0.30, 0.62)), "chest", False),
            BoneSpec("front_shin.L", Vector((0.24, -0.30, 0.62)), Vector((0.23, -0.42, 0.14)), "front_thigh.L", True),
            BoneSpec("front_paw.L", Vector((0.23, -0.42, 0.14)), Vector((0.23, -0.62, 0.025)), "front_shin.L", True),
        ])
    bones.extend(l_bones)

    parts: list[PartSpec] = []
    core_chain = (
        "spine", "spine.001", "chest", "neck.001", "neck.002", "neck.003",
        "head", "tail.001", "tail.002", "tail.003", "tail.004", "tail.005",
    )

    # 1. Continuous sculpted dragon body + S-curved neck + reptilian skull + whip tail
    body_stations = [
        ((0, 2.52, 0.60), 0.012, 0.015),
        ((0, 2.12, 0.46), 0.045, 0.050),
        ((0, 1.72, 0.42), 0.075, 0.082),
        ((0, 1.30, 0.54), 0.115, 0.125),
        ((0, 0.88, 0.72), 0.165, 0.175),
        ((0, 0.46, 0.88), 0.23, 0.25),
        ((0, 0.10, 0.96), 0.25, 0.28),
        ((0, -0.26, 1.09), 0.31, 0.34),   # massive dragon chest
        ((0, -0.54, 1.24), 0.24, 0.27),
        ((0, -0.74, 1.52), 0.155, 0.175),
        ((0, -0.84, 1.82), 0.135, 0.150),
        ((0, -0.98, 1.98), 0.155, 0.145),  # horned skull vault
        ((0, -1.20, 1.96), 0.105, 0.095),
        ((0, -1.40, 1.92), 0.065, 0.062),  # snout tip
    ]
    parts.append(PartSpec(
        "Body", make_loft_tube(body_stations, sides=14, ridge=0.28, ventral_blend=0.82),
        "body", scale_col, belly_col, roughness=0.42, allowed_bones=core_chain,
    ))

    # Arrowhead Spade Tail Tip
    spade_bm = make_loft_tube([
        ((0, 2.28, 0.51), 0.04, 0.03),
        ((0, 2.46, 0.57), 0.17, 0.025),
        ((0, 2.68, 0.65), 0.01, 0.012),
    ], sides=6, diamond=True)
    parts.append(PartSpec("Tail", spade_bm, "body", horn_col, glow_col, roughness=0.35, emission_b=0.35, rigid_bone="tail.005"))

    # Overlapping armored ventral chest/neck scutes (seated right along ventral keel -> 0 enclosed!)
    for idx, (vy, vz, vw, bname) in enumerate([
        (-0.80, 1.65, 0.12, "neck.002"),
        (-0.68, 1.37, 0.15, "neck.001"),
        (-0.52, 1.07, 0.21, "chest"),
        (-0.32, 0.85, 0.25, "chest"),
        (-0.08, 0.74, 0.23, "spine.001"),
        (0.18, 0.69, 0.20, "spine"),
    ]):
        plate = make_beveled_chunk((0, vy, vz), (vw, 0.08, 0.055), euler_deg=(28, 0, 0), bevel_frac=0.2, seed=idx + 10)
        parts.append(PartSpec("Body", plate, "body", belly_col, roughness=0.38, metallic=0.18, rigid_bone=bname))

    # Dorsal spinal ridge horns from neck to tail
    for sy, sz, sh, sb in [
        (-0.86, 1.92, 0.16, "neck.003"),
        (-0.75, 1.64, 0.19, "neck.002"),
        (-0.56, 1.38, 0.22, "neck.001"),
        (-0.26, 1.38, 0.24, "chest"),
        (0.06, 1.20, 0.20, "spine.001"),
        (0.44, 1.08, 0.17, "spine"),
        (0.88, 0.86, 0.14, "tail.001"),
        (1.32, 0.64, 0.12, "tail.002"),
    ]:
        sp = make_loft_tube([
            ((0, sy, sz - 0.04), 0.036, 0.040),
            ((0, sy + 0.08, sz + sh * 0.6), 0.020, 0.024),
            ((0, sy + 0.16, sz + sh), 0.003, 0.003),
        ], sides=6, diamond=True)
        parts.append(PartSpec("Body", sp, "body", horn_col, roughness=0.35, rigid_bone=sb))

    # Roaring hinged lower jaw + glowing molten breath tongue/throat (protruding into open mouth -> 0 enclosed!)
    jaw_bm = make_loft_tube([
        ((0, -1.00, 1.88), 0.118, 0.060),
        ((0, -1.20, 1.80), 0.088, 0.045),
        ((0, -1.36, 1.75), 0.050, 0.030),
    ], sides=10, flatten_bottom=0.25)
    parts.append(PartSpec("Head", jaw_bm, "body", scale_col, belly_col, roughness=0.45, rigid_bone="jaw"))

    throat_core = make_loft_tube([
        ((0, -1.08, 1.85), 0.075, 0.058),
        ((0, -1.22, 1.82), 0.062, 0.048),
        ((0, -1.35, 1.77), 0.032, 0.026),
    ], sides=8)
    parts.append(PartSpec("Head", throat_core, "body", glow_col, roughness=0.14, emission_a=1.0, rigid_bone="jaw"))

    # Nasal horn on snout tip!
    nasal_horn = make_loft_tube([
        ((0, -1.35, 1.95), 0.026, 0.028),
        ((0, -1.39, 2.04), 0.014, 0.015),
        ((0, -1.40, 2.11), 0.003, 0.003),
    ], sides=6, diamond=True)
    parts.append(PartSpec("Horns", nasal_horn, "body", horn_col, glow_col, roughness=0.30, emission_b=0.25, rigid_bone="head"))

    for side_sgn in (1.0, -1.0):
        # Swept twin dragon crown horns + fierce brow ridge + jaw spikes
        horn = make_loft_tube([
            ((side_sgn * 0.10, -0.98, 2.04), 0.056, 0.056),
            ((side_sgn * 0.19, -0.78, 2.20), 0.040, 0.040),
            ((side_sgn * 0.27, -0.54, 2.36), 0.024, 0.024),
            ((side_sgn * 0.31, -0.34, 2.50), 0.004, 0.004),
        ], sides=8)
        cheek_horn = make_loft_tube([
            ((side_sgn * 0.12, -1.02, 1.93), 0.030, 0.030),
            ((side_sgn * 0.22, -0.92, 1.90), 0.015, 0.015),
            ((side_sgn * 0.28, -0.84, 1.89), 0.003, 0.003),
        ], sides=6, diamond=True)
        parts.append(PartSpec("Horns", horn, "body", horn_col, glow_col, roughness=0.30, emission_b=0.25, rigid_bone="head"))
        parts.append(PartSpec("Horns", cheek_horn, "body", horn_col, roughness=0.32, rigid_bone="head"))

        eye = make_eye_orb(Vector((side_sgn * 0.112, -1.12, 1.99)), 0.030, Vector((0.4 * side_sgn, -0.9, 0.05)))
        parts.append(PartSpec("Head", eye, "body", glow_col, roughness=0.06, emission_a=1.0, rigid_bone="head"))

        for fy, lfz in ((-1.16, 1.82), (-1.24, 1.80), (-1.31, 1.77)):
            uf = make_loft_tube([
                ((side_sgn * 0.052, fy, 1.93), 0.014, 0.014),
                ((side_sgn * 0.052, fy - 0.01, 1.85), 0.002, 0.002),
            ], sides=5)
            lf = make_loft_tube([
                ((side_sgn * 0.038, fy, lfz), 0.012, 0.012),
                ((side_sgn * 0.038, fy - 0.01, lfz + 0.06), 0.002, 0.002),
            ], sides=5)
            parts.append(PartSpec("Head", uf, "body", (0.96, 0.93, 0.85), roughness=0.20, rigid_bone="head"))
            parts.append(PartSpec("Head", lf, "body", (0.96, 0.93, 0.85), roughness=0.20, rigid_bone="jaw"))

    # 2. 4-Finger Bat-Wings + Thin-Wall Patagium Membranes (built on +X then mirrored cleanly to -X)
    wing_bones_l = (
        "wing_shoulder.L", "wing_arm.L", "wing_forearm.L",
        "wing_digit_1.L", "wing_digit_2.L", "wing_digit_3.L", "wing_digit_4.L",
    )
    wing_bones_r = tuple(b[:-2] + ".R" for b in wing_bones_l)

    arm_bm_l = make_loft_tube([
        (w_sh, 0.085, 0.095),
        (w_el, 0.065, 0.072),
        (w_wr, 0.052, 0.058),
    ], sides=10)
    parts.append(PartSpec("Wings", arm_bm_l, "body", scale_col, horn_col, roughness=0.45, allowed_bones=wing_bones_l[:3]))
    parts.append(PartSpec("Wings", mirror_bm_x(arm_bm_l), "body", scale_col, horn_col, roughness=0.45, allowed_bones=wing_bones_r[:3]))

    # Thumb claw at wing wrist
    thumb_l = make_loft_tube([
        (w_wr, 0.028, 0.028),
        (w_wr + Vector((0.06, -0.14, 0.10)), 0.016, 0.016),
        (w_wr + Vector((0.08, -0.24, 0.16)), 0.003, 0.003),
    ], sides=6, diamond=True)
    parts.append(PartSpec("Wings", thumb_l, "body", horn_col, roughness=0.30, rigid_bone="wing_forearm.L"))
    parts.append(PartSpec("Wings", mirror_bm_x(thumb_l), "body", horn_col, roughness=0.30, rigid_bone="wing_forearm.R"))

    digit_paths_l: list[list[Vector]] = []
    web_paths_l: list[list[Vector]] = []
    for di, tip in enumerate(d_tips, start=1):
        p_list = []
        w_list = []
        for k in range(6):
            u = k / 5.0
            arc = Vector((0.0, -0.05 * math.sin(math.pi * u), 0.07 * math.sin(math.pi * u)))
            p_list.append(w_wr.lerp(tip, u) + arc)
            uw = 0.09 + 0.91 * u  # fanned apart inside wrist hub so web rows never collapse to zero length!
            arc_w = Vector((0.0, -0.05 * math.sin(math.pi * uw), 0.07 * math.sin(math.pi * uw)))
            w_list.append(w_wr.lerp(tip, uw) + arc_w)
        digit_paths_l.append(p_list)
        web_paths_l.append(w_list)
        dig_bm_l = make_loft_tube(
            [(pt, 0.026 * (1.0 - 0.78 * (idx / 5.0)), 0.026 * (1.0 - 0.78 * (idx / 5.0))) for idx, pt in enumerate(p_list)],
            sides=7,
        )
        parts.append(PartSpec("Wings", dig_bm_l, "body", horn_col, roughness=0.38, rigid_bone=f"wing_digit_{di}.L"))
        parts.append(PartSpec("Wings", mirror_bm_x(dig_bm_l), "body", horn_col, roughness=0.38, rigid_bone=f"wing_digit_{di}.R"))

    # Continuous welded bat-wing patagium membrane spanning all 4 digits + flank (`0` duplicate verts!)
    flank_path_l = [
        (w_wr + Vector((-0.08, 0.06, -0.04))).lerp(Vector((0.24, 0.22, 1.00)), k / 5.0) for k in range(6)
    ]
    wb_all_l = (
        "chest", "spine.001", "wing_arm.L", "wing_forearm.L",
        "wing_digit_1.L", "wing_digit_2.L", "wing_digit_3.L", "wing_digit_4.L",
    )
    wb_all_r = tuple((b[:-2] + ".R") if b.endswith(".L") else b for b in wb_all_l)
    web_l = make_multi_wing_web([*web_paths_l, flank_path_l], sub_cols=4, scallop=0.11, camber_z=0.03)
    web_r = mirror_bm_x(web_l)
    parts.append(PartSpec(
        "Wings", web_l, "membrane", mem_col, glow_col,
        roughness=0.55, emission_b=0.18, allowed_bones=wb_all_l,
    ))
    parts.append(PartSpec(
        "Wings", web_r, "membrane", mem_col, glow_col,
        roughness=0.55, emission_b=0.18, allowed_bones=wb_all_r,
    ))

    # 3. Muscular Digitigrade Hind Legs (+ Forelegs on Elder Dragon) + Talons on Z = 0.0
    hind_l = make_loft_tube([
        ((0.18, 0.36, 0.88), 0.14, 0.16),
        ((0.27, 0.16, 0.54), 0.105, 0.12),
        ((0.26, 0.46, 0.30), 0.072, 0.082),
        ((0.25, 0.32, 0.09), 0.062, 0.062),
        ((0.25, 0.14, 0.035), 0.082, 0.042),
    ], sides=10, flatten_bottom=0.45, up_hint=Vector((0, -1, 0)))
    parts.append(PartSpec(
        "Body", hind_l, "body", scale_col, belly_col, roughness=0.48,
        allowed_bones=("spine", "thigh.L", "shin.L", "hock.L", "hind_paw.L"),
    ))
    parts.append(PartSpec(
        "Body", mirror_bm_x(hind_l), "body", scale_col, belly_col, roughness=0.48,
        allowed_bones=("spine", "thigh.R", "shin.R", "hock.R", "hind_paw.R"),
    ))

    paw_specs = [(0.13, 0.25, "hind_paw")]
    if not is_wyvern:
        fore_l = make_loft_tube([
            ((0.18, -0.44, 1.08), 0.115, 0.13),
            ((0.24, -0.30, 0.62), 0.085, 0.095),
            ((0.23, -0.42, 0.14), 0.065, 0.068),
            ((0.23, -0.60, 0.035), 0.078, 0.040),
        ], sides=10, flatten_bottom=0.45, up_hint=Vector((0, -1, 0)))
        parts.append(PartSpec(
            "Body", fore_l, "body", scale_col, belly_col, roughness=0.48,
            allowed_bones=("chest", "front_thigh.L", "front_shin.L", "front_paw.L"),
        ))
        parts.append(PartSpec(
            "Body", mirror_bm_x(fore_l), "body", scale_col, belly_col, roughness=0.48,
            allowed_bones=("chest", "front_thigh.R", "front_shin.R", "front_paw.R"),
        ))
        paw_specs.append((-0.61, 0.23, "front_paw"))

    for py, px, pstem in paw_specs:
        for side_sgn, sfx in ((1.0, "L"), (-1.0, "R")):
            for dx in (-0.042, 0.0, 0.042):
                cx = side_sgn * px + dx
                talon = make_loft_tube([
                    ((cx, py + 0.03, 0.038), 0.018, 0.020),
                    ((cx, py - 0.05, 0.020), 0.012, 0.014),
                    ((cx, py - 0.11, 0.003), 0.003, 0.003),
                ], sides=6, diamond=True)
                parts.append(PartSpec("Body", talon, "body", horn_col, roughness=0.28, rigid_bone=f"{pstem}.{sfx}"))

    sockets = [
        SocketSpec("SOCKET_Breath", "jaw", Vector((0, -1.26, 1.86))),
        SocketSpec("SOCKET_Head", "head", Vector((0, -1.04, 2.08))),
        SocketSpec("SOCKET_TailTip", "tail.005", Vector((0, 2.66, 0.64))),
    ]
    return bones, parts, sockets


# ---------------------------------------------------------------------------
# Archetype 3: GOLEM (2.6 m Stone Golem / Magma Golem — 100% Rigid Skinning!)
# ---------------------------------------------------------------------------


def _build_golem_recipe(variant: str) -> tuple[list[BoneSpec], list[PartSpec], list[SocketSpec]]:
    if variant == "magma_golem":
        rock_hi = (0.11, 0.08, 0.08)
        rock_lo = (0.05, 0.04, 0.04)
        accent_col = (0.28, 0.10, 0.06)
        rune_col = (1.0, 0.34, 0.03)
    else:  # stone_golem
        rock_hi = (0.28, 0.31, 0.36)
        rock_lo = (0.16, 0.18, 0.22)
        accent_col = (0.25, 0.33, 0.24)
        rune_col = (0.14, 0.88, 1.0)

    # Hulking 2.6 m top-heavy proportions
    bones: list[BoneSpec] = [
        BoneSpec("pelvis", Vector((0, 0.0, 1.02)), Vector((0, 0.0, 1.24)), "root", False),
        BoneSpec("spine", Vector((0, 0.0, 1.24)), Vector((0, 0.0, 1.48)), "pelvis", True),
        BoneSpec("chest", Vector((0, 0.0, 1.48)), Vector((0, 0.0, 2.05)), "spine", True),
        BoneSpec("core", Vector((0, -0.02, 1.60)), Vector((0, -0.02, 1.86)), "chest", False),
        BoneSpec("head", Vector((0, -0.14, 2.02)), Vector((0, -0.16, 2.38)), "chest", False),
    ]
    l_bones = [
        BoneSpec("shoulder.L", Vector((0.36, 0.0, 1.98)), Vector((0.72, 0.0, 2.06)), "chest", False),
        BoneSpec("upper_arm.L", Vector((0.72, 0.0, 1.94)), Vector((0.86, 0.04, 1.42)), "shoulder.L", False),
        BoneSpec("forearm.L", Vector((0.86, 0.04, 1.42)), Vector((0.92, -0.14, 0.80)), "upper_arm.L", True),
        BoneSpec("hand.L", Vector((0.92, -0.14, 0.80)), Vector((0.94, -0.22, 0.52)), "forearm.L", True),
        BoneSpec("thigh.L", Vector((0.28, 0.0, 1.02)), Vector((0.32, -0.03, 0.56)), "pelvis", False),
        BoneSpec("shin.L", Vector((0.32, -0.03, 0.56)), Vector((0.34, 0.0, 0.14)), "thigh.L", True),
        BoneSpec("foot.L", Vector((0.34, 0.0, 0.14)), Vector((0.34, -0.18, 0.03)), "shin.L", True),
    ]
    bones.extend(l_bones)

    parts: list[PartSpec] = []

    # 1. Levitating glowing crystal Mana_Core + surrounding Chest_Arch monolith slabs (open rib cavity!)
    core_bm = make_octa_crystal((0, -0.03, 1.72), 0.17, 0.17, 0.25, sides=6)
    parts.append(PartSpec(
        "Mana_Core", core_bm, "body", rune_col, (1.0, 1.0, 1.0),
        roughness=0.08, emission_a=1.0, emission_b=1.0, rigid_bone="core",
    ))
    # Energy conduits from Mana_Core touching Chest_Arch & Spine (preserves floating-rock look with 0 QA floating errors!)
    for ang_deg in (35, 145, 215, 325):
        rad = math.radians(ang_deg)
        tendon = make_octa_crystal(
            (0.20 * math.cos(rad), -0.02, 1.72 + 0.18 * math.sin(rad)),
            0.045, 0.045, 0.18, euler_deg=(0, 90 - ang_deg, 0), sides=5,
        )
        parts.append(PartSpec("Mana_Core", tendon, "body", rune_col, roughness=0.12, emission_a=0.95, rigid_bone="core"))

    # Massive horseshoe Chest_Arch (upper collar arch + heavy back carapace + L/R rib pillars framing Mana_Core)
    chest_back = make_beveled_chunk((0, 0.20, 1.76), (0.48, 0.20, 0.34), taper_top=1.08, seed=21)
    chest_top = make_beveled_chunk((0, -0.02, 2.04), (0.50, 0.28, 0.14), taper_top=0.92, seed=22)
    parts.append(PartSpec("Chest_Arch", chest_back, "body", rock_lo, rock_hi, roughness=0.82, rigid_bone="chest"))
    parts.append(PartSpec("Chest_Arch", chest_top, "body", rock_hi, accent_col, roughness=0.80, rigid_bone="chest"))

    for side_sgn in (1.0, -1.0):
        rib_pillar = make_beveled_chunk(
            (side_sgn * 0.34, -0.10, 1.72), (0.16, 0.22, 0.30),
            euler_deg=(0, side_sgn * -8, 0), seed=23,
        )
        # Glowing rune inlay strip carved along front chest pillar
        rune_inlay = make_octa_crystal(
            (side_sgn * 0.35, -0.31, 1.73), 0.032, 0.022, 0.22, euler_deg=(4, side_sgn * -8, 0), sides=4,
        )
        # Towering dorsal crystal/stone shoulder spires reaching 2.60 m!
        back_spire = make_octa_crystal(
            (side_sgn * 0.28, 0.22, 2.34), 0.095, 0.095, 0.28, euler_deg=(-16, side_sgn * 14, 0), sides=5,
        )
        parts.append(PartSpec("Chest_Arch", rib_pillar, "body", rock_hi, rock_lo, roughness=0.82, rigid_bone="chest"))
        parts.append(PartSpec("Chest_Arch", rune_inlay, "body", rune_col, roughness=0.10, emission_a=1.0, rigid_bone="chest"))
        parts.append(PartSpec("Chest_Arch", back_spire, "body", rock_hi, rune_col, roughness=0.35, emission_b=0.75, rigid_bone="chest"))

    # 2. Visor_Head (armored monolith helm with blazing T-slit rune visor embedded into front face)
    head_rock = make_beveled_chunk((0, -0.16, 2.24), (0.22, 0.22, 0.19), taper_top=0.82, seed=31)
    visor_bar = make_beveled_chunk((0, -0.34, 2.25), (0.15, 0.045, 0.032), bevel_frac=0.1, seed=0)
    neck_node = make_octa_crystal((0, -0.10, 2.06), 0.09, 0.09, 0.11, sides=6)
    parts.append(PartSpec("Visor_Head", head_rock, "body", rock_hi, accent_col, roughness=0.78, rigid_bone="head"))
    parts.append(PartSpec("Visor_Head", visor_bar, "body", rune_col, roughness=0.08, emission_a=1.0, rigid_bone="head"))
    parts.append(PartSpec("Visor_Head", neck_node, "body", rune_col, roughness=0.12, emission_a=0.9, rigid_bone="head"))

    # 3. Waist keystone & Pelvis (rune inlay embedded cleanly into front pelvis slab!)
    spine_node = make_octa_crystal((0, 0.02, 1.38), 0.15, 0.15, 0.20, sides=6)
    pelvis_rock = make_beveled_chunk((0, 0.02, 1.12), (0.34, 0.24, 0.16), taper_bottom=0.84, seed=41)
    pelvis_rune = make_octa_crystal((0, -0.18, 1.12), 0.055, 0.045, 0.11, sides=4)
    parts.append(PartSpec("Pelvis", spine_node, "body", rune_col, roughness=0.12, emission_a=0.9, rigid_bone="spine"))
    parts.append(PartSpec("Pelvis", pelvis_rock, "body", rock_lo, rock_hi, roughness=0.84, rigid_bone="pelvis"))
    parts.append(PartSpec("Pelvis", pelvis_rune, "body", rune_col, roughness=0.10, emission_a=1.0, rigid_bone="pelvis"))

    # 4. Bilateral Pauldrons, UpperArms, Oversized Crusher Gauntlets, Thighs, and Pillar Greaves (100% rigid!)
    for side_sgn, sfx in ((1.0, "L"), (-1.0, "R")):
        sh_node = make_octa_crystal((side_sgn * 0.48, 0.0, 2.00), 0.12, 0.11, 0.11, sides=6)
        pauldron_main = make_beveled_chunk(
            (side_sgn * 0.70, 0.0, 2.12), (0.28, 0.30, 0.22),
            euler_deg=(0, side_sgn * -16, 0), taper_top=0.78, seed=51,
        )
        pauldron_crag = make_beveled_chunk(
            (side_sgn * 0.74, 0.06, 2.30), (0.16, 0.18, 0.14),
            euler_deg=(-10, side_sgn * 14, 0), taper_top=0.55, seed=52,
        )
        pauldron_rune = make_octa_crystal(
            (side_sgn * 0.84, -0.12, 2.12), 0.055, 0.055, 0.15, euler_deg=(0, side_sgn * -18, 0), sides=4,
        )
        parts.append(PartSpec(f"Pauldron_{sfx}", sh_node, "body", rune_col, roughness=0.12, emission_a=0.9, rigid_bone=f"shoulder.{sfx}"))
        parts.append(PartSpec(f"Pauldron_{sfx}", pauldron_main, "body", rock_hi, accent_col, roughness=0.78, rigid_bone=f"shoulder.{sfx}"))
        parts.append(PartSpec(f"Pauldron_{sfx}", pauldron_crag, "body", rock_lo, rock_hi, roughness=0.82, rigid_bone=f"shoulder.{sfx}"))
        parts.append(PartSpec(f"Pauldron_{sfx}", pauldron_rune, "body", rune_col, roughness=0.10, emission_a=1.0, rigid_bone=f"shoulder.{sfx}"))

        el_top_node = make_octa_crystal((side_sgn * 0.75, 0.01, 1.90), 0.10, 0.10, 0.11, sides=6)
        uarm = make_beveled_chunk(
            (side_sgn * 0.80, 0.02, 1.66), (0.16, 0.17, 0.22),
            euler_deg=(4, side_sgn * -8, 0), seed=55,
        )
        el_node = make_octa_crystal((side_sgn * 0.86, 0.04, 1.41), 0.10, 0.10, 0.11, sides=6)
        parts.append(PartSpec(f"Gauntlet_{sfx}", el_top_node, "body", rune_col, roughness=0.12, emission_a=0.85, rigid_bone=f"upper_arm.{sfx}"))
        parts.append(PartSpec(f"Gauntlet_{sfx}", uarm, "body", rock_lo, rock_hi, roughness=0.84, rigid_bone=f"upper_arm.{sfx}"))
        parts.append(PartSpec(f"Gauntlet_{sfx}", el_node, "body", rune_col, roughness=0.12, emission_a=0.95, rigid_bone=f"forearm.{sfx}"))

        gauntlet = make_beveled_chunk(
            (side_sgn * 0.92, -0.06, 1.06), (0.25, 0.27, 0.32),
            euler_deg=(12, side_sgn * -6, 0), taper_top=0.84, taper_bottom=1.08, seed=61,
        )
        g_rune = make_octa_crystal(
            (side_sgn * 1.11, -0.08, 1.08), 0.055, 0.065, 0.22, euler_deg=(12, 0, 0), sides=4,
        )
        fist = make_beveled_chunk(
            (side_sgn * 0.94, -0.18, 0.68), (0.21, 0.20, 0.13),
            euler_deg=(15, 0, 0), seed=63,
        )
        parts.append(PartSpec(f"Gauntlet_{sfx}", gauntlet, "body", rock_hi, rock_lo, roughness=0.80, rigid_bone=f"forearm.{sfx}"))
        parts.append(PartSpec(f"Gauntlet_{sfx}", g_rune, "body", rune_col, roughness=0.08, emission_a=1.0, rigid_bone=f"forearm.{sfx}"))
        parts.append(PartSpec(f"Gauntlet_{sfx}", fist, "body", rock_lo, rock_hi, roughness=0.82, rigid_bone=f"hand.{sfx}"))
        # 3 Articulated Stone Crusher Knuckle Fingers!
        for fi, fy_off in enumerate((-0.30, -0.18, -0.06)):
            finger = make_beveled_chunk(
                (side_sgn * 1.02, fy_off, 0.52), (0.065, 0.052, 0.095),
                euler_deg=(0, side_sgn * 18, 0), seed=64 + fi,
            )
            parts.append(PartSpec(f"Gauntlet_{sfx}", finger, "body", rock_hi, roughness=0.82, rigid_bone=f"hand.{sfx}"))

        hip_node = make_octa_crystal((side_sgn * 0.28, 0.0, 1.00), 0.10, 0.10, 0.10, sides=6)
        thigh = make_beveled_chunk((side_sgn * 0.31, -0.01, 0.78), (0.17, 0.19, 0.21), seed=71)
        knee_node = make_octa_crystal((side_sgn * 0.33, -0.03, 0.55), 0.10, 0.10, 0.10, sides=6)
        greave = make_beveled_chunk(
            (side_sgn * 0.34, -0.02, 0.30), (0.20, 0.22, 0.22),
            taper_top=0.85, taper_bottom=1.10, seed=73,
        )
        greave_rune = make_octa_crystal((side_sgn * 0.34, -0.21, 0.32), 0.050, 0.045, 0.14, sides=4)
        foot_slab = make_beveled_chunk(
            (side_sgn * 0.34, -0.10, 0.065), (0.22, 0.27, 0.065),
            taper_top=0.88, taper_bottom=1.02, bevel_frac=0.10, seed=0,
        )
        parts.append(PartSpec(f"Thigh_{sfx}", hip_node, "body", rune_col, roughness=0.12, emission_a=0.9, rigid_bone=f"thigh.{sfx}"))
        parts.append(PartSpec(f"Thigh_{sfx}", thigh, "body", rock_lo, rock_hi, roughness=0.84, rigid_bone=f"thigh.{sfx}"))
        parts.append(PartSpec(f"Greave_{sfx}", knee_node, "body", rune_col, roughness=0.12, emission_a=0.9, rigid_bone=f"shin.{sfx}"))
        parts.append(PartSpec(f"Greave_{sfx}", greave, "body", rock_hi, rock_lo, roughness=0.80, rigid_bone=f"shin.{sfx}"))
        parts.append(PartSpec(f"Greave_{sfx}", greave_rune, "body", rune_col, roughness=0.08, emission_a=1.0, rigid_bone=f"shin.{sfx}"))
        parts.append(PartSpec(f"Greave_{sfx}", foot_slab, "body", rock_lo, roughness=0.86, rigid_bone=f"foot.{sfx}"))

    sockets = [
        SocketSpec("SOCKET_Core", "core", Vector((0, -0.03, 1.72))),
        SocketSpec("SOCKET_Head", "head", Vector((0, -0.16, 2.44))),
        SocketSpec("SOCKET_Hand_R", "hand.R", Vector((-0.94, -0.22, 0.56))),
        SocketSpec("SOCKET_Hand_L", "hand.L", Vector((0.94, -0.22, 0.56))),
    ]
    return bones, parts, sockets


# ---------------------------------------------------------------------------
# Archetype 4: ARACHNID (Widow Spider / Crystal Crawler — 8 Radial 4-Joint Legs)
# ---------------------------------------------------------------------------


def _build_arachnid_recipe(variant: str) -> tuple[list[BoneSpec], list[PartSpec], list[SocketSpec]]:
    is_crystal = variant == "crystal_crawler"
    if is_crystal:
        chitin_hi = (0.08, 0.14, 0.28)
        chitin_lo = (0.04, 0.07, 0.15)
        mark_col = (0.18, 0.92, 1.0)
        eye_col = (0.25, 0.95, 1.0)
    else:  # widow_spider
        chitin_hi = (0.10, 0.09, 0.14)
        chitin_lo = (0.04, 0.035, 0.06)
        mark_col = (0.98, 0.08, 0.10)
        eye_col = (0.25, 1.0, 0.35)

    bones: list[BoneSpec] = [
        BoneSpec("cephalothorax", Vector((0, 0.06, 0.42)), Vector((0, -0.44, 0.44)), "root", False),
        BoneSpec("abdomen", Vector((0, 0.08, 0.44)), Vector((0, 0.68, 0.62)), "cephalothorax", False),
        BoneSpec("abdomen_tip", Vector((0, 0.68, 0.62)), Vector((0, 1.08, 0.54)), "abdomen", True),
    ]
    l_bones: list[BoneSpec] = [
        BoneSpec("fang.L", Vector((0.075, -0.44, 0.40)), Vector((0.045, -0.58, 0.24)), "cephalothorax", False),
        BoneSpec("pedipalp.L", Vector((0.12, -0.40, 0.41)), Vector((0.20, -0.68, 0.28)), "cephalothorax", False),
    ]

    # 4 Bilateral Leg Pairs -> 8 Radial 4-Joint Legs (`coxa -> femur -> tibia -> tarsus`)
    leg_angles_deg = (-52.0, -18.0, 18.0, 54.0)  # yaw outward from +X axis (front pair swept forward, rear swept back)
    leg_reach = (1.18, 1.12, 1.12, 1.24)
    leg_knee_z = (0.96, 0.92, 0.90, 0.95)

    parts: list[PartSpec] = []

    # 1. Armored Cephalothorax + 8 Glossy Eyes + Chelicerae Fangs + Pedipalps
    ceph_bm = make_loft_tube([
        ((0, 0.12, 0.42), 0.11, 0.10),
        ((0, -0.06, 0.45), 0.25, 0.18),
        ((0, -0.26, 0.46), 0.23, 0.17),
        ((0, -0.44, 0.42), 0.14, 0.12),
        ((0, -0.50, 0.39), 0.07, 0.07),
    ], sides=14, ridge=0.20, flatten_bottom=0.25)
    parts.append(PartSpec("Body", ceph_bm, "body", chitin_hi, chitin_lo, roughness=0.22, metallic=0.12, rigid_bone="cephalothorax"))

    # Bulbous Elevated Segmented Abdomen + Spinnerets + Widow Hourglass / Crystal Cluster
    abd_bm = make_loft_tube([
        ((0, 0.06, 0.43), 0.085, 0.085),  # narrow pedicel waist
        ((0, 0.24, 0.50), 0.26, 0.24),
        ((0, 0.52, 0.60), 0.40, 0.36),
        ((0, 0.80, 0.62), 0.36, 0.33),
        ((0, 1.02, 0.56), 0.20, 0.18),
        ((0, 1.14, 0.51), 0.06, 0.06),
    ], sides=16, ridge=0.15)
    parts.append(PartSpec(
        "Abdomen", abd_bm, "body", chitin_lo, chitin_hi, roughness=0.24, metallic=0.10,
        allowed_bones=("cephalothorax", "abdomen", "abdomen_tip"),
    ))

    # Dorsal crimson markings or glowing crystal spires on abdomen (seated through dorsal tergites -> 0 enclosed!)
    for idx, (ay, az, sc) in enumerate([(0.42, 0.92, 1.05), (0.64, 0.98, 1.22), (0.86, 0.90, 0.95)]):
        crest = make_octa_crystal(
            (0, ay, az), 0.10 * sc, 0.12 * sc, (0.20 if is_crystal else 0.09) * sc,
            euler_deg=(-22, 0, 0), sides=5,
        )
        parts.append(PartSpec(
            "Abdomen", crest, "body", mark_col, roughness=0.12,
            emission_a=0.95 if is_crystal else 0.70,
            rigid_bone="abdomen" if idx < 2 else "abdomen_tip",
        ))

    for side_sgn, sfx in ((1.0, "L"), (-1.0, "R")):
        # Spinnerets
        spin = make_loft_tube([
            ((side_sgn * 0.055, 1.08, 0.52), 0.032, 0.032),
            ((side_sgn * 0.075, 1.24, 0.48), 0.006, 0.006),
        ], sides=6)
        parts.append(PartSpec("Abdomen", spin, "body", chitin_hi, mark_col, roughness=0.25, rigid_bone="abdomen_tip"))

        # 4 glossy eyes per side = 8 eyes protruding cleanly through the anterior carapace!
        for ex, ey, ez, er in (
            (0.042, -0.50, 0.455, 0.028),
            (0.100, -0.475, 0.475, 0.024),
            (0.150, -0.425, 0.495, 0.022),
            (0.072, -0.465, 0.525, 0.021),
        ):
            ebm = make_eye_orb(Vector((side_sgn * ex, ey, ez)), er, Vector((0.3 * side_sgn, -0.95, 0.1)))
            parts.append(PartSpec("Body", ebm, "body", eye_col, roughness=0.05, emission_a=1.0, rigid_bone="cephalothorax"))

        # Articulated venomous Chelicerae Fangs + Pedipalps
        fang_bm = make_loft_tube([
            ((side_sgn * 0.075, -0.43, 0.41), 0.052, 0.055),
            ((side_sgn * 0.072, -0.53, 0.34), 0.034, 0.036),
            ((side_sgn * 0.032, -0.58, 0.22), 0.004, 0.004),
        ], sides=8)
        parts.append(PartSpec(
            "Fangs", fang_bm, "body", chitin_hi, mark_col,
            roughness=0.16, emission_b=0.85, rigid_bone=f"fang.{sfx}",
        ))

        palp_bm = make_loft_tube([
            ((side_sgn * 0.12, -0.39, 0.41), 0.032, 0.032),
            ((side_sgn * 0.20, -0.56, 0.48), 0.026, 0.026),
            ((side_sgn * 0.19, -0.70, 0.26), 0.010, 0.010),
        ], sides=7)
        parts.append(PartSpec("Fangs", palp_bm, "body", chitin_hi, mark_col, roughness=0.25, rigid_bone=f"pedipalp.{sfx}"))

    # 2. 8 Radial 4-Joint Tapered Chitin Legs (M-arched femur high above carapace, tarsus grounded at Z = 0.0!)
    for idx, (yaw_deg, reach, kz) in enumerate(zip(leg_angles_deg, leg_reach, leg_knee_z), start=1):
        yaw = math.radians(yaw_deg)
        dir_xy = Vector((math.cos(yaw), math.sin(yaw), 0.0))
        base_y = -0.28 + (idx - 1) * 0.11

        p_root = Vector((0.18, base_y, 0.40))
        p_coxa = p_root + dir_xy * 0.13 + Vector((0, 0, 0.03))
        p_femur = p_root + dir_xy * (reach * 0.46) + Vector((0, 0, kz - 0.40))  # raised high M-arch!
        p_tibia = p_root + dir_xy * (reach * 0.84) + Vector((0, 0, 0.02 - 0.04))  # 0.38 m above ground
        p_tibia.z = 0.38
        p_tarsus = p_root + dir_xy * reach
        p_tarsus.z = 0.004

        l_bones.extend([
            BoneSpec(f"coxa_{idx}.L", p_root, p_coxa, "cephalothorax", False),
            BoneSpec(f"femur_{idx}.L", p_coxa, p_femur, f"coxa_{idx}.L", True),
            BoneSpec(f"tibia_{idx}.L", p_femur, p_tibia, f"femur_{idx}.L", True),
            BoneSpec(f"tarsus_{idx}.L", p_tibia, p_tarsus, f"tibia_{idx}.L", True),
        ])

        # Build each chitin podomere overlapping its neighbor socket with spiked joint knuckles
        segs = [
            (p_root, p_coxa, 0.052, 0.046, f"coxa_{idx}"),
            (p_coxa, p_femur, 0.048, 0.040, f"femur_{idx}"),
            (p_femur, p_tibia, 0.040, 0.026, f"tibia_{idx}"),
            (p_tibia, p_tarsus, 0.026, 0.005, f"tarsus_{idx}"),
        ]
        for pa, pb, ra, rb, bstem in segs:
            d = (pb - pa).normalized()
            seg_l = make_loft_tube([
                (pa - d * 0.02, ra * 0.85, ra * 0.95),
                (pa.lerp(pb, 0.35), ra * 1.05, ra * 1.15),
                (pb + d * (0.015 if "tarsus" not in bstem else 0.0), rb, rb),
            ], sides=8, ridge=0.22)
            # Ensure tarsus tip touches Z = 0.000 cleanly
            if "tarsus" in bstem:
                min_vz = min(v.co.z for v in seg_l.verts)
                for v in seg_l.verts:
                    if v.co.z <= min_vz + 0.01:
                        v.co.z = max(0.0, v.co.z - min_vz)
            seg_r = mirror_bm_x(seg_l)
            em_tip = 0.45 if (is_crystal and "tarsus" in bstem) else 0.0
            parts.append(PartSpec(
                "Body", seg_l, "body", chitin_hi, mark_col if "tarsus" in bstem else chitin_lo,
                roughness=0.22, metallic=0.14, emission_b=em_tip, rigid_bone=f"{bstem}.L",
            ))
            parts.append(PartSpec(
                "Body", seg_r, "body", chitin_hi, mark_col if "tarsus" in bstem else chitin_lo,
                roughness=0.22, metallic=0.14, emission_b=em_tip, rigid_bone=f"{bstem}.R",
            ))

    bones.extend(l_bones)
    sockets = [
        SocketSpec("SOCKET_Breath", "cephalothorax", Vector((0, -0.54, 0.34))),
        SocketSpec("SOCKET_Head", "cephalothorax", Vector((0, -0.24, 0.64))),
        SocketSpec("SOCKET_TailTip", "abdomen_tip", Vector((0, 1.20, 0.50))),
    ]
    return bones, parts, sockets


# ---------------------------------------------------------------------------
# Archetype 5: TENTACLE_ORB (Abyssal Beholder / Abyss Slime)
# ---------------------------------------------------------------------------


def _build_tentacle_orb_recipe(variant: str) -> tuple[list[BoneSpec], list[PartSpec], list[SocketSpec]]:
    is_slime = variant == "abyss_slime"
    if is_slime:
        jelly_col = (0.10, 0.78, 0.72)
        flesh_col = (0.06, 0.42, 0.48)
        tip_col = (0.35, 1.0, 0.82)
        core_col = (0.45, 0.95, 1.0)
        iris_col = (1.0, 0.78, 0.14)
    else:  # beholder
        jelly_col = (0.36, 0.08, 0.28)
        flesh_col = (0.22, 0.05, 0.18)
        tip_col = (0.88, 0.18, 0.46)
        core_col = (0.82, 0.22, 1.0)
        iris_col = (1.0, 0.42, 0.05)

    bones: list[BoneSpec] = [
        BoneSpec("dome", Vector((0, 0.0, 0.92)), Vector((0, 0.0, 1.62)), "root", False),
        BoneSpec("core", Vector((0, 0.06, 1.22)), Vector((0, 0.06, 1.50)), "dome", False),
        BoneSpec("eye_main", Vector((0, -0.22, 1.18)), Vector((0, -0.56, 1.18)), "dome", False),
        BoneSpec("jaw", Vector((0, -0.18, 0.88)), Vector((0, -0.48, 0.78)), "dome", False),
    ]
    l_bones: list[BoneSpec] = []
    parts: list[PartSpec] = []

    # 1. Translucent Refractive/SSS Outer Bell/Orb Dome
    dome_bm = make_loft_tube([
        ((0, 0.0, 0.62), 0.34, 0.34),
        ((0, 0.0, 0.82), 0.56, 0.54),
        ((0, 0.0, 1.16), 0.66, 0.64),
        ((0, 0.0, 1.50), 0.56, 0.54),
        ((0, 0.0, 1.74), 0.32, 0.31),
        ((0, 0.0, 1.86), 0.08, 0.08),
    ], sides=18, up_hint=Vector((0, -1, 0)))
    parts.append(PartSpec("Outer_Dome", dome_bm, "jelly", jelly_col, tip_col, roughness=0.08, rigid_bone="dome"))

    # 2. Floating Inner Crystal Mana_Core + Neural Filaments connecting to Dome & Central Eye
    core_bm = make_octa_crystal((0, 0.08, 1.36), 0.16, 0.16, 0.24, sides=6)
    parts.append(PartSpec("Mana_Core", core_bm, "body", core_col, (1.0, 1.0, 1.0), roughness=0.06, emission_a=1.0, rigid_bone="core"))

    # Internal optic nerve stalk connecting Dome <-> Core <-> Central Eye (eliminates enclosed/floating QA warnings!)
    optic_stalk = make_loft_tube([
        ((0, 0.56, 1.32), 0.055, 0.055),
        ((0, 0.10, 1.34), 0.085, 0.085),
        ((0, -0.34, 1.18), 0.14, 0.14),
    ], sides=10)
    parts.append(PartSpec("Central_Eye", optic_stalk, "body", flesh_col, core_col, roughness=0.35, emission_b=0.45, rigid_bone="dome"))

    # 3. Giant Central Dual-Shell Eye (spiked ocular brow + blazing golden iris + jet-black slit pupil + glossy Cornea!)
    eye_rim = make_loft_tube([
        ((0, -0.34, 1.20), 0.33, 0.30),
        ((0, -0.53, 1.20), 0.29, 0.26),
        ((0, -0.61, 1.20), 0.24, 0.22),
    ], sides=16, ridge=0.22, up_hint=Vector((0, 0, 1)))
    iris_bm = make_eye_orb(Vector((0, -0.54, 1.20)), 0.215, Vector((0, -1, 0)))
    pupil_slit = make_loft_tube([
        ((0, -0.74, 1.06), 0.012, 0.025),
        ((0, -0.765, 1.20), 0.034, 0.045),
        ((0, -0.74, 1.34), 0.012, 0.025),
    ], sides=8, diamond=True, up_hint=Vector((0, -1, 0)))
    cornea_bm = make_eye_orb(Vector((0, -0.56, 1.20)), 0.235, Vector((0, -1, 0)))

    parts.append(PartSpec("Central_Eye", eye_rim, "body", flesh_col, tip_col, roughness=0.38, rigid_bone="dome"))
    parts.append(PartSpec("Central_Eye", iris_bm, "body", iris_col, core_col, roughness=0.08, emission_a=1.0, emission_b=0.85, rigid_bone="eye_main"))
    parts.append(PartSpec("Central_Eye", pupil_slit, "body", (0.01, 0.01, 0.015), roughness=0.05, rigid_bone="eye_main"))
    parts.append(PartSpec("Central_Eye", cornea_bm, "cornea", (1.0, 1.0, 1.0), roughness=0.015, rigid_bone="eye_main"))

    # 4. Wide Gaping Fanged Abyssal Maw (upper + lower dental arches!)
    upper_lip = make_loft_tube([
        ((0, -0.26, 0.96), 0.30, 0.08),
        ((0, -0.52, 0.94), 0.25, 0.065),
    ], sides=12)
    jaw_bm = make_loft_tube([
        ((0, -0.22, 0.84), 0.30, 0.10),
        ((0, -0.46, 0.75), 0.25, 0.085),
        ((0, -0.58, 0.72), 0.15, 0.055),
    ], sides=12)
    parts.append(PartSpec("Body", upper_lip, "body", flesh_col, tip_col, roughness=0.36, rigid_bone="dome"))
    parts.append(PartSpec("Body", jaw_bm, "body", flesh_col, tip_col, roughness=0.36, rigid_bone="jaw"))
    for sx in (-0.18, -0.11, -0.04, 0.04, 0.11, 0.18):
        l_fang = make_loft_tube([
            ((sx, -0.51 + abs(sx) * 0.22, 0.75), 0.022, 0.022),
            ((sx * 0.92, -0.53 + abs(sx) * 0.22, 0.86), 0.003, 0.003),
        ], sides=6)
        u_fang = make_loft_tube([
            ((sx * 0.95, -0.50 + abs(sx) * 0.22, 0.94), 0.020, 0.020),
            ((sx * 0.90, -0.52 + abs(sx) * 0.22, 0.84), 0.003, 0.003),
        ], sides=6)
        parts.append(PartSpec("Body", l_fang, "body", (0.97, 0.94, 0.86), roughness=0.18, rigid_bone="jaw"))
        parts.append(PartSpec("Body", u_fang, "body", (0.97, 0.94, 0.86), roughness=0.18, rigid_bone="dome"))

    # 5. 8 Radial Multi-Bone Swept Tentacles (4 bilateral .L/.R pairs x 5 bones = 40 tentacle bones!)
    # Pairs 1 & 2: Lower coiled support/striking tentacles grounded smoothly at Z = 0.0!
    # Pairs 3 & 4: Upper crown eye-stalk / whip tentacles flaring dramatically above & beside the orb!
    tentacle_configs = [
        # (idx, is_upper, yaw_deg)
        (1, False, -48.0),
        (2, False, 42.0),
        (3, True, -36.0),
        (4, True, 38.0),
    ]
    seg_letters = ("a", "b", "c", "d", "e")

    for tidx, is_upper, yaw_deg in tentacle_configs:
        yaw = math.radians(yaw_deg)
        dxy = Vector((math.cos(yaw), math.sin(yaw), 0.0))
        if is_upper:
            pts = [
                Vector((0.36 * dxy.x, 0.36 * dxy.y, 1.54)),
                Vector((0.62 * dxy.x, 0.62 * dxy.y, 1.80)),
                Vector((0.88 * dxy.x, 0.88 * dxy.y - 0.06, 1.98)),
                Vector((1.06 * dxy.x, 1.06 * dxy.y - 0.18, 2.02)),
                Vector((1.14 * dxy.x, 1.14 * dxy.y - 0.34, 1.90)),
                Vector((1.10 * dxy.x, 1.10 * dxy.y - 0.48, 1.76)),
            ]
            radii = (0.082, 0.068, 0.054, 0.044, 0.038, 0.052)
        else:
            pts = [
                Vector((0.28 * dxy.x, 0.28 * dxy.y, 0.72)),
                Vector((0.52 * dxy.x, 0.52 * dxy.y, 0.44)),
                Vector((0.76 * dxy.x, 0.76 * dxy.y, 0.16)),
                Vector((0.98 * dxy.x, 0.98 * dxy.y, 0.042)),
                Vector((1.16 * dxy.x, 1.16 * dxy.y - 0.08, 0.045)),
                Vector((1.28 * dxy.x, 1.28 * dxy.y - 0.18, 0.14)),
            ]
            radii = (0.095, 0.082, 0.068, 0.052, 0.036, 0.012)

        chain_l: list[str] = ["dome"]
        for si, let in enumerate(seg_letters):
            bname = f"tentacle_{tidx}{let}.L"
            par = "dome" if si == 0 else f"tentacle_{tidx}{seg_letters[si - 1]}.L"
            l_bones.append(BoneSpec(bname, pts[si], pts[si + 1], par, si > 0))
            chain_l.append(bname)
        chain_r = tuple((b[:-2] + ".R") if b.endswith(".L") else b for b in chain_l)

        # Dense smooth stations along the 6 control points
        dense: list[tuple[Vector, float, float]] = []
        for si in range(len(pts) - 1):
            steps = 3 if si < len(pts) - 2 else 4
            for sub in range(steps if si < len(pts) - 2 else steps + 1):
                u = sub / steps
                p = pts[si].lerp(pts[si + 1], u)
                r = radii[si] + (radii[si + 1] - radii[si]) * u
                # Ensure lower tentacle belly rests cleanly at Z = 0.000
                if not is_upper and si in (2, 3):
                    p = Vector((p.x, p.y, max(r, p.z)))
                dense.append((p, r, r))

        t_bm_l = make_loft_tube(dense, sides=10, flatten_bottom=0.25 if not is_upper else 0.0)
        if not is_upper:
            # Snap lowest grazing coil vertices cleanly onto Z = 0.0
            min_vz = min(v.co.z for v in t_bm_l.verts)
            for v in t_bm_l.verts:
                if v.co.z <= min_vz + 0.012:
                    v.co.z = max(0.0, v.co.z - min_vz)
        t_bm_r = mirror_bm_x(t_bm_l)

        parts.append(PartSpec(
            "Tentacles", t_bm_l, "body", flesh_col, tip_col,
            roughness=0.24, emission_b=0.65 if is_upper else 0.25, allowed_bones=tuple(chain_l),
        ))
        parts.append(PartSpec(
            "Tentacles", t_bm_r, "body", flesh_col, tip_col,
            roughness=0.24, emission_b=0.65 if is_upper else 0.25, allowed_bones=chain_r,
        ))

        if is_upper:
            stalk_eye_l = make_eye_orb(pts[-1], 0.068, Vector((0, -1, 0)))
            stalk_pupil_l = make_eye_orb(pts[-1] + Vector((0, -0.052, 0)), 0.026, Vector((0, -1, 0)))
            parts.append(PartSpec("Tentacles", stalk_eye_l, "body", iris_col, roughness=0.06, emission_a=1.0, rigid_bone=f"tentacle_{tidx}e.L"))
            parts.append(PartSpec("Tentacles", stalk_pupil_l, "body", (0.01, 0.01, 0.02), roughness=0.05, rigid_bone=f"tentacle_{tidx}e.L"))
            parts.append(PartSpec("Tentacles", mirror_bm_x(stalk_eye_l), "body", iris_col, roughness=0.06, emission_a=1.0, rigid_bone=f"tentacle_{tidx}e.R"))
            parts.append(PartSpec("Tentacles", mirror_bm_x(stalk_pupil_l), "body", (0.01, 0.01, 0.02), roughness=0.05, rigid_bone=f"tentacle_{tidx}e.R"))

    bones.extend(l_bones)
    sockets = [
        SocketSpec("SOCKET_Core", "core", Vector((0, 0.08, 1.36))),
        SocketSpec("SOCKET_Breath", "jaw", Vector((0, -0.54, 0.84))),
        SocketSpec("SOCKET_Head", "dome", Vector((0, 0.0, 1.88))),
    ]
    return bones, parts, sockets


# ---------------------------------------------------------------------------
# Archetype 6: UNDEAD (Skeleton Knight / Lich Lord — 100% Rigid Bones + Cloak + Weapon)
# ---------------------------------------------------------------------------


def _make_bone_shaft(p0: Vector, p1: Vector, r_shaft: float) -> bmesh.types.BMesh:
    """Anatomical bone shaft with flared proximal/distal condyle heads (slightly overlapping joint center)."""
    d = (p1 - p0).normalized()
    return make_loft_tube([
        (p0 - d * 0.015, r_shaft * 1.65, r_shaft * 1.55),
        (p0.lerp(p1, 0.14), r_shaft * 1.25, r_shaft * 1.20),
        (p0.lerp(p1, 0.50), r_shaft * 0.88, r_shaft * 0.92),
        (p0.lerp(p1, 0.86), r_shaft * 1.25, r_shaft * 1.20),
        (p1 + d * 0.015, r_shaft * 1.68, r_shaft * 1.58),
    ], sides=8)


def _build_undead_recipe(variant: str) -> tuple[list[BoneSpec], list[PartSpec], list[SocketSpec]]:
    is_lich = variant == "lich_lord"
    if is_lich:
        bone_hi = (0.68, 0.64, 0.54)
        bone_lo = (0.36, 0.32, 0.28)
        armor_col = (0.14, 0.10, 0.20)
        cloak_col = (0.16, 0.06, 0.24)
        soul_col = (0.28, 1.0, 0.58)
    else:  # skeleton_knight
        bone_hi = (0.82, 0.77, 0.66)
        bone_lo = (0.48, 0.43, 0.35)
        armor_col = (0.16, 0.17, 0.21)
        cloak_col = (0.34, 0.06, 0.08)
        soul_col = (0.16, 0.84, 1.0)

    bones: list[BoneSpec] = [
        BoneSpec("pelvis", Vector((0, 0.0, 0.96)), Vector((0, 0.0, 1.10)), "root", False),
        BoneSpec("spine", Vector((0, 0.0, 1.10)), Vector((0, 0.0, 1.28)), "pelvis", True),
        BoneSpec("chest", Vector((0, 0.0, 1.28)), Vector((0, 0.0, 1.56)), "spine", True),
        BoneSpec("neck", Vector((0, 0.0, 1.56)), Vector((0, -0.02, 1.68)), "chest", True),
        BoneSpec("head", Vector((0, -0.02, 1.68)), Vector((0, -0.04, 1.92)), "neck", True),
        BoneSpec("jaw", Vector((0, -0.05, 1.71)), Vector((0, -0.15, 1.65)), "head", False),
        BoneSpec("cloak.001", Vector((0, 0.12, 1.52)), Vector((0, 0.18, 1.12)), "chest", False),
        BoneSpec("cloak.002", Vector((0, 0.18, 1.12)), Vector((0, 0.24, 0.66)), "cloak.001", True),
        BoneSpec("cloak.003", Vector((0, 0.24, 0.66)), Vector((0, 0.30, 0.18)), "cloak.002", True),
        # Weapon bone under right hand (`hand.R`)
        BoneSpec("weapon", Vector((-0.48, -0.20, 0.98)), Vector((-0.52, -0.68, 1.48)), "hand.R", False),
    ]
    l_bones = [
        BoneSpec("shoulder.L", Vector((0.06, 0.0, 1.52)), Vector((0.23, 0.0, 1.52)), "chest", False),
        BoneSpec("upper_arm.L", Vector((0.23, 0.0, 1.52)), Vector((0.38, 0.04, 1.20)), "shoulder.L", True),
        BoneSpec("forearm.L", Vector((0.38, 0.04, 1.20)), Vector((0.46, -0.14, 0.98)), "upper_arm.L", True),
        BoneSpec("hand.L", Vector((0.46, -0.14, 0.98)), Vector((0.50, -0.22, 0.90)), "forearm.L", True),
        BoneSpec("thigh.L", Vector((0.14, 0.0, 0.96)), Vector((0.16, -0.03, 0.52)), "pelvis", False),
        BoneSpec("shin.L", Vector((0.16, -0.03, 0.52)), Vector((0.17, 0.02, 0.09)), "thigh.L", True),
        BoneSpec("foot.L", Vector((0.17, 0.02, 0.09)), Vector((0.17, -0.16, 0.022)), "shin.L", True),
    ]
    bones.extend(l_bones)

    parts: list[PartSpec] = []

    # 1. Sculpted Grimacing Death Skull + Nasal Cavity + Skeletal Teeth + Soul-Fire Orbits + Crown (100% Rigid!)
    cranium = make_loft_tube([
        ((0, 0.02, 1.70), 0.068, 0.072),
        ((0, -0.02, 1.77), 0.106, 0.116),
        ((0, -0.03, 1.85), 0.118, 0.128),
        ((0, -0.01, 1.92), 0.092, 0.096),
        ((0, 0.0, 1.96), 0.035, 0.035),
    ], sides=14)
    maxilla = make_beveled_chunk((0, -0.105, 1.735), (0.066, 0.058, 0.040), taper_bottom=0.80, seed=81)
    nasal_cav = make_octa_crystal((0, -0.158, 1.755), 0.020, 0.018, 0.028, sides=4)
    jaw_bm = make_loft_tube([
        ((0, -0.03, 1.69), 0.066, 0.028),
        ((0, -0.10, 1.635), 0.054, 0.025),
        ((0, -0.155, 1.625), 0.038, 0.024),
    ], sides=10)
    parts.append(PartSpec("Skull", cranium, "body", bone_hi, bone_lo, roughness=0.58, rigid_bone="head"))
    parts.append(PartSpec("Skull", maxilla, "body", bone_hi, bone_lo, roughness=0.58, rigid_bone="head"))
    parts.append(PartSpec("Skull", nasal_cav, "body", (0.02, 0.02, 0.03), roughness=0.92, rigid_bone="head"))
    parts.append(PartSpec("Skull", jaw_bm, "body", bone_lo, bone_hi, roughness=0.60, rigid_bone="jaw"))

    # Exposed upper & lower skeletal teeth!
    for tx in (-0.038, -0.019, 0.0, 0.019, 0.038):
        ty = -0.152 + abs(tx) * 0.35
        ut = make_beveled_chunk((tx, ty, 1.695), (0.007, 0.009, 0.016), bevel_frac=0.15, seed=0)
        lt = make_beveled_chunk((tx * 0.92, ty + 0.004, 1.652), (0.0065, 0.008, 0.015), bevel_frac=0.15, seed=0)
        parts.append(PartSpec("Skull", ut, "body", (0.94, 0.91, 0.82), roughness=0.35, rigid_bone="head"))
        parts.append(PartSpec("Skull", lt, "body", (0.92, 0.88, 0.79), roughness=0.35, rigid_bone="jaw"))

    # Spiked Necromancer / Knight Crown + Blazing Soul-Fire Orbits
    crown_ring = make_loft_tube([
        ((0, -0.03, 1.88), 0.122, 0.130),
        ((0, -0.03, 1.94), 0.128, 0.134),
    ], sides=12, cap_start=True, cap_end=True)
    parts.append(PartSpec("Skull", crown_ring, "body", armor_col, roughness=0.28, metallic=0.85, rigid_bone="head"))
    for ang_d in (-130, -90, -50, 0, 50, 90, 130):
        ar = math.radians(ang_d)
        cx = 0.122 * math.sin(ar)
        cy = -0.03 - 0.126 * math.cos(ar)
        sh = 0.19 if (is_lich and abs(ang_d) in (50, 90)) else 0.12
        sp = make_octa_crystal((cx, cy, 1.925 + sh * 0.35), 0.022, 0.022, sh * 0.65, sides=4)
        parts.append(PartSpec(
            "Skull", sp, "body", armor_col, soul_col if is_lich else armor_col,
            roughness=0.24, metallic=0.82, emission_b=0.45 if is_lich else 0.0, rigid_bone="head",
        ))

    for side_sgn in (1.0, -1.0):
        # Angled menacing brow + zygomatic cheekbone + recessed dark orbit + blazing soul-fire eye
        brow = make_beveled_chunk(
            (side_sgn * 0.052, -0.145, 1.825), (0.040, 0.026, 0.014),
            euler_deg=(0, side_sgn * 18, 0), seed=0,
        )
        zygoma = make_beveled_chunk(
            (side_sgn * 0.088, -0.115, 1.765), (0.026, 0.038, 0.020),
            euler_deg=(0, side_sgn * -15, 0), seed=0,
        )
        orbit = make_beveled_chunk(
            (side_sgn * 0.048, -0.138, 1.795), (0.032, 0.024, 0.026),
            euler_deg=(0, side_sgn * 14, 0), seed=0,
        )
        soul_eye = make_eye_orb(Vector((side_sgn * 0.048, -0.152, 1.795)), 0.020, Vector((0, -1, 0)))
        parts.append(PartSpec("Skull", brow, "body", bone_hi, roughness=0.55, rigid_bone="head"))
        parts.append(PartSpec("Skull", zygoma, "body", bone_hi, bone_lo, roughness=0.58, rigid_bone="head"))
        parts.append(PartSpec("Skull", orbit, "body", (0.02, 0.02, 0.03), roughness=0.92, rigid_bone="head"))
        parts.append(PartSpec("Skull", soul_eye, "body", soul_col, roughness=0.06, emission_a=1.0, rigid_bone="head"))

    # 2. Articulated Vertebral Column + Open Intercostal Ribcage + Soul-Heart + Iliac Pelvis (100% Rigid!)
    neck_bm = _make_bone_shaft(Vector((0, 0.0, 1.55)), Vector((0, -0.02, 1.69)), 0.032)
    spine_bm = _make_bone_shaft(Vector((0, 0.02, 1.09)), Vector((0, 0.02, 1.30)), 0.042)
    thorax_spine = _make_bone_shaft(Vector((0, 0.03, 1.28)), Vector((0, 0.02, 1.56)), 0.044)
    sternum = make_beveled_chunk((0, -0.13, 1.43), (0.038, 0.022, 0.11), seed=83)
    soul_heart = make_octa_crystal((0, -0.03, 1.42), 0.055, 0.055, 0.09, sides=6)
    pelvis_center = make_beveled_chunk((0, 0.01, 1.02), (0.14, 0.09, 0.065), seed=85)

    parts.append(PartSpec("Body", neck_bm, "body", bone_lo, bone_hi, roughness=0.60, rigid_bone="neck"))
    parts.append(PartSpec("Body", spine_bm, "body", bone_lo, bone_hi, roughness=0.60, rigid_bone="spine"))
    parts.append(PartSpec("Body", thorax_spine, "body", bone_lo, bone_hi, roughness=0.60, rigid_bone="chest"))
    parts.append(PartSpec("Body", sternum, "body", bone_hi, bone_lo, roughness=0.58, rigid_bone="chest"))
    parts.append(PartSpec("Body", soul_heart, "body", soul_col, roughness=0.10, emission_a=1.0, rigid_bone="chest"))
    parts.append(PartSpec("Body", pelvis_center, "body", bone_hi, bone_lo, roughness=0.60, rigid_bone="pelvis"))

    for side_sgn in (1.0, -1.0):
        # 5 Curved Anatomical Ribs with real open intercostal gaps!
        for ri, rz in enumerate((1.51, 1.46, 1.41, 1.36, 1.31)):
            rw = 0.145 - abs(ri - 1.5) * 0.014
            rib = make_loft_tube([
                ((0.0, 0.03, rz), 0.016, 0.014),
                ((side_sgn * rw, 0.0, rz - 0.01), 0.015, 0.014),
                ((side_sgn * (rw * 0.85), -0.10, rz - 0.02), 0.014, 0.013),
                ((0.0, -0.13, rz - 0.015) if ri < 4 else (side_sgn * 0.06, -0.11, rz - 0.02), 0.013, 0.012),
            ], sides=6)
            parts.append(PartSpec("Body", rib, "body", bone_hi, bone_lo, roughness=0.58, rigid_bone="chest"))

        ilium = make_loft_tube([
            ((0.02 * side_sgn, 0.02, 1.02), 0.038, 0.045),
            ((side_sgn * 0.14, 0.0, 1.08), 0.055, 0.068),
            ((side_sgn * 0.16, -0.05, 0.98), 0.042, 0.048),
            ((0.04 * side_sgn, -0.06, 0.96), 0.026, 0.030),
        ], sides=8)
        parts.append(PartSpec("Body", ilium, "body", bone_hi, bone_lo, roughness=0.58, rigid_bone="pelvis"))

    # 3. Articulated Limb Bone Shafts + Armored Pauldrons (100% Rigid per bone!)
    for side_sgn, sfx in ((1.0, "L"), (-1.0, "R")):
        clav = _make_bone_shaft(Vector((side_sgn * 0.04, -0.02, 1.53)), Vector((side_sgn * 0.24, 0.0, 1.52)), 0.022)
        pauldron = make_beveled_chunk(
            (side_sgn * 0.24, 0.01, 1.57), (0.11, 0.12, 0.075),
            euler_deg=(0, side_sgn * -22, 0), taper_top=0.82, seed=91,
        )
        p_spike = make_octa_crystal(
            (side_sgn * 0.29, 0.02, 1.66), 0.026, 0.026, 0.08, euler_deg=(0, side_sgn * 25, 0), sides=4,
        )
        hum = _make_bone_shaft(Vector((side_sgn * 0.23, 0.0, 1.52)), Vector((side_sgn * 0.38, 0.04, 1.20)), 0.026)
        fore = _make_bone_shaft(Vector((side_sgn * 0.38, 0.04, 1.20)), Vector((side_sgn * 0.46, -0.14, 0.98)), 0.023)
        hand_bm = make_beveled_chunk((side_sgn * 0.48, -0.19, 0.94), (0.042, 0.052, 0.040), seed=93)

        fem = _make_bone_shaft(Vector((side_sgn * 0.14, 0.0, 0.96)), Vector((side_sgn * 0.16, -0.03, 0.52)), 0.032)
        shin = _make_bone_shaft(Vector((side_sgn * 0.16, -0.03, 0.52)), Vector((side_sgn * 0.17, 0.02, 0.09)), 0.028)
        boot = make_beveled_chunk(
            (side_sgn * 0.17, -0.06, 0.048), (0.058, 0.115, 0.048),
            taper_top=0.84, taper_bottom=1.02, bevel_frac=0.12, seed=0,
        )

        parts.append(PartSpec("Body", clav, "body", bone_hi, bone_lo, roughness=0.58, rigid_bone=f"shoulder.{sfx}"))
        parts.append(PartSpec("Body", pauldron, "body", armor_col, roughness=0.30, metallic=0.85, rigid_bone=f"shoulder.{sfx}"))
        parts.append(PartSpec("Body", p_spike, "body", armor_col, soul_col, roughness=0.25, metallic=0.80, emission_b=0.4, rigid_bone=f"shoulder.{sfx}"))
        parts.append(PartSpec("Body", hum, "body", bone_hi, bone_lo, roughness=0.58, rigid_bone=f"upper_arm.{sfx}"))
        parts.append(PartSpec("Body", fore, "body", bone_hi, bone_lo, roughness=0.58, rigid_bone=f"forearm.{sfx}"))
        parts.append(PartSpec("Body", hand_bm, "body", armor_col, bone_hi, roughness=0.38, metallic=0.65, rigid_bone=f"hand.{sfx}"))
        parts.append(PartSpec("Body", fem, "body", bone_hi, bone_lo, roughness=0.58, rigid_bone=f"thigh.{sfx}"))
        parts.append(PartSpec("Body", shin, "body", bone_hi, bone_lo, roughness=0.58, rigid_bone=f"shin.{sfx}"))
        parts.append(PartSpec("Body", boot, "body", armor_col, roughness=0.34, metallic=0.80, rigid_bone=f"foot.{sfx}"))

    # 4. Tattered Floating Necromancer Cloak (`Thin Wall` double-sided + `VC_Wind` vertex colors!)
    cloak_bm = make_tattered_cloak(
        top_y=0.08, top_z=1.56, bot_y=0.30, bot_z=0.14,
        top_half_x=0.25, bot_half_x=0.46, cols=14, rows=9,
    )
    parts.append(PartSpec(
        "Cloak", cloak_bm, "membrane", cloak_col, soul_col,
        roughness=0.72, emission_b=0.16, wind=True,
        allowed_bones=("chest", "cloak.001", "cloak.002", "cloak.003"),
    ))

    # 5. Socketed Glowing Weapon in Right Hand (`weapon` bone -> Rune Greatsword or Curved Necrotic Scythe!)
    grip_center = Vector((-0.48, -0.20, 0.94))
    w_dir = Vector((-0.06, -0.58, 0.81)).normalized()
    w_right = Vector((1.0, 0.0, 0.0))
    w_fwd = w_dir.cross(w_right).normalized()

    if is_lich:
        # Towering Curved Necrotic Rune Scythe
        shaft = make_loft_tube([
            (grip_center - w_dir * 0.72, 0.022, 0.022),
            (grip_center, 0.024, 0.024),
            (grip_center + w_dir * 0.55 + w_fwd * 0.04, 0.026, 0.026),
            (grip_center + w_dir * 1.05, 0.032, 0.032),
        ], sides=8)
        collar = make_octa_crystal(grip_center + w_dir * 1.05, 0.075, 0.075, 0.095, sides=6)
        head_top = grip_center + w_dir * 1.06
        scythe_blade = make_loft_tube([
            (head_top, 0.018, 0.085),
            (head_top + w_fwd * 0.28 + w_dir * 0.08, 0.015, 0.115),
            (head_top + w_fwd * 0.58 - w_dir * 0.06, 0.012, 0.088),
            (head_top + w_fwd * 0.82 - w_dir * 0.28, 0.008, 0.045),
            (head_top + w_fwd * 0.95 - w_dir * 0.48, 0.002, 0.004),
        ], sides=6, diamond=True, up_hint=w_dir)
        parts.append(PartSpec("Weapon", shaft, "body", armor_col, roughness=0.35, metallic=0.75, rigid_bone="weapon"))
        parts.append(PartSpec("Weapon", collar, "body", soul_col, roughness=0.10, emission_a=1.0, rigid_bone="weapon"))
        parts.append(PartSpec(
            "Weapon", scythe_blade, "body", (0.72, 0.78, 0.84), soul_col,
            roughness=0.18, metallic=0.92, emission_b=0.95, rigid_bone="weapon",
        ))
    else:
        # Massive Beveled Soul-Rune Greatsword
        pommel = make_octa_crystal(grip_center - w_dir * 0.22, 0.045, 0.045, 0.055, sides=6)
        hilt = make_loft_tube([
            (grip_center - w_dir * 0.18, 0.022, 0.022),
            (grip_center + w_dir * 0.14, 0.024, 0.024),
        ], sides=8)
        guard = make_loft_tube([
            (grip_center + w_dir * 0.16 - w_fwd * 0.24, 0.016, 0.022),
            (grip_center + w_dir * 0.15, 0.038, 0.048),
            (grip_center + w_dir * 0.16 + w_fwd * 0.24, 0.016, 0.022),
        ], sides=6, diamond=True)
        blade = make_loft_tube([
            (grip_center + w_dir * 0.17, 0.018, 0.085),
            (grip_center + w_dir * 0.62, 0.016, 0.076),
            (grip_center + w_dir * 1.05, 0.013, 0.062),
            (grip_center + w_dir * 1.28, 0.002, 0.004),
        ], sides=6, diamond=True, up_hint=w_fwd)
        rune_core = make_loft_tube([
            (grip_center + w_dir * 0.22, 0.021, 0.020),
            (grip_center + w_dir * 0.92, 0.016, 0.014),
        ], sides=4, diamond=True, up_hint=w_fwd)
        parts.append(PartSpec("Weapon", pommel, "body", soul_col, roughness=0.10, emission_a=1.0, rigid_bone="weapon"))
        parts.append(PartSpec("Weapon", hilt, "body", armor_col, roughness=0.45, metallic=0.65, rigid_bone="weapon"))
        parts.append(PartSpec("Weapon", guard, "body", armor_col, roughness=0.25, metallic=0.90, rigid_bone="weapon"))
        parts.append(PartSpec("Weapon", blade, "body", (0.76, 0.80, 0.86), soul_col, roughness=0.18, metallic=0.95, emission_b=0.35, rigid_bone="weapon"))
        parts.append(PartSpec("Weapon", rune_core, "body", soul_col, roughness=0.08, emission_a=1.0, rigid_bone="weapon"))

    sockets = [
        SocketSpec("SOCKET_Hand_R", "hand.R", grip_center),
        SocketSpec("SOCKET_Hand_L", "hand.L", Vector((0.48, -0.20, 0.94))),
        SocketSpec("SOCKET_Head", "head", Vector((0, -0.03, 1.98))),
        SocketSpec("SOCKET_Core", "chest", Vector((0, -0.03, 1.42))),
    ]
    return bones, parts, sockets


# ---------------------------------------------------------------------------
# Armature Construction, Exact Grounding, UV Atlas Packing & 4-Bone Skinning
# ---------------------------------------------------------------------------


def _build_armature(
    arm_name: str,
    archetype: str,
    bone_specs: list[BoneSpec],
    scale: float,
    z_shift: float,
) -> bpy.types.Object:
    existing = bpy.data.objects.get(arm_name)
    if existing is not None and existing.type == "ARMATURE":
        old_data = existing.data
        arm_data = bpy.data.armatures.new(arm_name)
        existing.data = arm_data
        existing.matrix_world = Matrix.Identity(4)
        if old_data.users == 0:
            bpy.data.armatures.remove(old_data)
        arm_ob = existing
    else:
        arm_data = bpy.data.armatures.new(arm_name)
        arm_ob = bpy.data.objects.new(arm_name, arm_data)
        bpy.context.scene.collection.objects.link(arm_ob)

    arm_ob["creature_builder_source"] = arm_name
    arm_ob["creature_archetype"] = archetype
    bx.select_only([arm_ob], active=arm_ob)
    bpy.ops.object.mode_set(mode="EDIT")
    try:
        eb = arm_data.edit_bones
        root = eb.new("root")
        root.head = Vector((0.0, 0.0, 0.0))
        root.tail = Vector((0.0, 0.18 * scale, 0.0))
        root.use_deform = False
        root.bbone_segments = 1

        # Add explicit specs, then mirror any `.L` spec into `.R` with exact mirrored roll!
        l_specs: list[BoneSpec] = []
        for sp in bone_specs:
            e = eb.new(sp.name)
            e.head = sp.head * scale + Vector((0.0, 0.0, z_shift))
            e.tail = sp.tail * scale + Vector((0.0, 0.0, z_shift))
            if (e.tail - e.head).length < 1e-4:
                e.tail = e.head + Vector((0.0, -0.05 * scale, 0.0))
            e.use_deform = sp.deform
            e.bbone_segments = 1
            if sp.roll is not None:
                e.roll = sp.roll
            if sp.name.endswith(".L"):
                l_specs.append(sp)

        # Align deterministic bone rolls on non-R bones before mirroring .L -> .R
        bpy.ops.armature.select_all(action="SELECT")
        bpy.ops.armature.calculate_roll(type="GLOBAL_POS_Z")

        for sp in l_specs:
            r_name = sp.name[:-2] + ".R"
            if r_name in eb:
                continue
            el = eb[sp.name]
            er = eb.new(r_name)
            er.head = Vector((-el.head.x, el.head.y, el.head.z))
            er.tail = Vector((-el.tail.x, el.tail.y, el.tail.z))
            er.roll = -el.roll
            er.use_deform = el.use_deform
            er.bbone_segments = 1

        # Wire parents and contiguous connections
        all_specs = list(bone_specs) + [
            BoneSpec(
                sp.name[:-2] + ".R",
                Vector((-sp.head.x, sp.head.y, sp.head.z)),
                Vector((-sp.tail.x, sp.tail.y, sp.tail.z)),
                (sp.parent[:-2] + ".R") if (sp.parent and sp.parent.endswith(".L")) else sp.parent,
                sp.connect,
                sp.deform,
            )
            for sp in l_specs
        ]
        for sp in all_specs:
            e = eb.get(sp.name)
            par = eb.get(sp.parent) if sp.parent else root
            if e is None or par is None:
                continue
            e.parent = par
            if sp.connect and par != root and (e.head - par.tail).length <= 1e-4:
                e.head = par.tail.copy()
                e.use_connect = True
            else:
                e.use_connect = False
    finally:
        bpy.ops.object.mode_set(mode="OBJECT")

    return arm_ob


def _dist_point_segment(pt: Vector, a: Vector, b: Vector) -> float:
    ab = b - a
    ln2 = ab.length_squared
    if ln2 <= 1e-10:
        return (pt - a).length
    t = max(0.0, min(1.0, (pt - a).dot(ab) / ln2))
    return (pt - (a + ab * t)).length


def _mirror_bname(bname: str) -> str:
    if bname.endswith(".L"):
        return bname[:-2] + ".R"
    if bname.endswith(".R"):
        return bname[:-2] + ".L"
    return bname


def _compute_part_weights(
    verts_co: list[Vector],
    part: PartSpec,
    bone_segs: dict[str, tuple[Vector, Vector]],
    limit: int = 4,
) -> list[list[tuple[str, float]]]:
    """Compute clean normalized <=4 deform weights with exact L/R symmetry and rigid-island support."""
    if part.rigid_bone and part.rigid_bone in bone_segs:
        return [[(part.rigid_bone, 1.0)] for _ in verts_co]

    pool = [b for b in (part.allowed_bones or tuple(bone_segs.keys())) if b in bone_segs]
    if not pool:
        pool = list(bone_segs.keys())

    # If the pool contains both .L and .R partners, evaluate canonically on +X and mirror on -X
    has_lr = any(b.endswith(".L") and _mirror_bname(b) in bone_segs for b in pool)
    out: list[list[tuple[str, float]]] = []

    for co in verts_co:
        flip_x = has_lr and co.x < -1e-5
        on_mid = has_lr and abs(co.x) <= 1e-5
        q_pt = Vector((-co.x, co.y, co.z)) if flip_x else co

        scored: list[tuple[float, str]] = []
        for bname in pool:
            if has_lr and not on_mid and bname.endswith(".R") and _mirror_bname(bname) in pool:
                continue
            a, b = bone_segs[bname]
            d = _dist_point_segment(q_pt, a, b)
            scored.append((d, bname))
        scored.sort(key=lambda item: item[0])

        d0 = max(scored[0][0], 1e-4)
        sigma = max(d0 * 1.15, 0.065)
        raw: dict[str, float] = {}
        for d, bname in scored[:limit]:
            if d > d0 * 2.8 + 0.14 and raw:
                continue
            w = math.exp(-((d / sigma) ** 2)) / ((d + 0.018) ** 2)
            target_b = _mirror_bname(bname) if flip_x else bname
            if on_mid and (bname.endswith(".L") or bname.endswith(".R")):
                ml = _mirror_bname(bname)
                raw[bname] = raw.get(bname, 0.0) + 0.5 * w
                raw[ml] = raw.get(ml, 0.0) + 0.5 * w
            else:
                raw[target_b] = raw.get(target_b, 0.0) + w

        top = sorted(raw.items(), key=lambda kv: -kv[1])[:limit]
        tot = sum(w for _, w in top) or 1.0
        normed = [(bn, w / tot) for bn, w in top if (w / tot) >= 0.015]
        tot2 = sum(w for _, w in normed) or 1.0
        out.append([(bn, w / tot2) for bn, w in normed])
    return out


def _assemble_mesh_object(
    obj_name: str,
    parts: list[PartSpec],
    mats_by_kind: dict[str, bpy.types.Material],
    scale: float,
    z_shift: float,
    pack_uv: bool,
    arm_ob: bpy.types.Object | None,
    bone_segs: dict[str, tuple[Vector, Vector]],
) -> bpy.types.Object:
    """Merge `parts` into one manifold mesh object with packed UVs, Col/MatFX/VC_Wind, and <=4 weights."""
    existing = bpy.data.objects.get(obj_name)
    if existing is not None and existing.type == "MESH":
        for m in list(existing.modifiers):
            existing.modifiers.remove(m)
        old_me = existing.data
        me = bpy.data.meshes.new(obj_name)
        existing.data = me
        existing.vertex_groups.clear()
        existing.matrix_world = Matrix.Identity(4)
        if old_me.users == 0:
            bpy.data.meshes.remove(old_me)
        ob = existing
    else:
        me = bpy.data.meshes.new(obj_name)
        ob = bpy.data.objects.new(obj_name, me)
        bpy.context.scene.collection.objects.link(ob)

    ob["creature_builder_source"] = obj_name
    # Assign ONLY materials actually used by `parts` (0 unused material slots!)
    used_kinds: list[str] = []
    for p in parts:
        if p.mat_kind not in used_kinds:
            used_kinds.append(p.mat_kind)
    for k in used_kinds:
        me.materials.append(mats_by_kind[k])
    kind_to_slot = {k: idx for idx, k in enumerate(used_kinds)}

    merged = bmesh.new()
    m_uv = merged.loops.layers.uv.new("UVMap")

    n_parts = max(len(parts), 1)
    p_cols = max(1, math.ceil(math.sqrt(n_parts)))
    p_rows = max(1, math.ceil(n_parts / p_cols))
    cell_u = 0.96 / p_cols
    cell_v = 0.96 / p_rows
    pad_u = cell_u * 0.06
    pad_v = cell_v * 0.06

    vert_colors_lin: list[tuple[float, float, float, float]] = []
    vert_fx: list[tuple[float, float, float, float]] = []
    vert_wind: list[tuple[float, float, float, float]] = []
    has_any_wind = any(p.wind for p in parts)
    all_weights: list[list[tuple[str, float]]] = []

    xform = Matrix.Translation((0.0, 0.0, z_shift)) @ Matrix.Scale(scale, 4)

    for pi, p in enumerate(parts):
        src = p.bm
        src.verts.ensure_lookup_table()
        src.faces.ensure_lookup_table()
        src_uv = src.loops.layers.uv.get("UVMap")
        src_t = src.verts.layers.float.get("part_t")

        col_a = bx.srgb_to_linear(p.color_a)
        col_b = bx.srgb_to_linear(p.color_b) if p.color_b is not None else col_a
        em_a = float(p.emission_a)
        em_b = float(p.emission_b) if p.emission_b is not None else em_a

        v_map: dict[bmesh.types.BMVert, bmesh.types.BMVert] = {}
        part_world_cos: list[Vector] = []
        for sv in src.verts:
            w_co = xform @ sv.co
            nv = merged.verts.new(w_co)
            v_map[sv] = nv
            part_world_cos.append(w_co)

            t = float(sv[src_t]) if src_t is not None else 0.0
            c_rgba = (
                col_a[0] + (col_b[0] - col_a[0]) * t,
                col_a[1] + (col_b[1] - col_a[1]) * t,
                col_a[2] + (col_b[2] - col_a[2]) * t,
                1.0,
            )
            em_val = max(0.0, min(1.0, em_a + (em_b - em_a) * t))
            vert_colors_lin.append(c_rgba)
            vert_fx.append((float(p.roughness), float(p.metallic), em_val, 1.0))
            w_val = max(0.0, min(1.0, t)) if p.wind else 0.0
            vert_wind.append((w_val, w_val, w_val, 1.0))

        if arm_ob is not None and bone_segs:
            all_weights.extend(_compute_part_weights(part_world_cos, p, bone_segs, limit=4))

        cc = pi % p_cols
        rr = pi // p_cols
        u_base = 0.02 + cc * cell_u + pad_u
        v_base = 0.02 + rr * cell_v + pad_v
        u_span = max(cell_u - 2.0 * pad_u, 1e-4)
        v_span = max(cell_v - 2.0 * pad_v, 1e-4)
        slot_idx = kind_to_slot[p.mat_kind]

        for sf in src.faces:
            nf = merged.faces.new([v_map[sv] for sv in sf.verts])
            nf.smooth = True
            nf.material_index = slot_idx
            for slp, nlp in zip(sf.loops, nf.loops):
                if pack_uv and src_uv is not None:
                    raw_uv = slp[src_uv].uv
                    nlp[m_uv].uv = (u_base + u_span * raw_uv.x, v_base + v_span * raw_uv.y)
                else:
                    nlp[m_uv].uv = (0.5, 0.5)

    for e in merged.edges:
        e.smooth = True
    merged.to_mesh(me)
    merged.free()
    if not pack_uv:
        while me.uv_layers:
            me.uv_layers.remove(me.uv_layers[0])
    me.update()

    # Write Col, MatFX, and optional VC_Wind attributes
    col_attr = me.color_attributes.new(name="Col", type="FLOAT_COLOR", domain="POINT")
    col_attr.data.foreach_set("color", [x for rgba in vert_colors_lin for x in rgba])
    me.color_attributes.active_color = col_attr

    fx_attr = me.attributes.new(name="MatFX", type="FLOAT_COLOR", domain="POINT")
    fx_attr.data.foreach_set("color", [x for rgba in vert_fx for x in rgba])

    if has_any_wind:
        w_attr = me.color_attributes.new(name="VC_Wind", type="BYTE_COLOR", domain="POINT")
        w_attr.data.foreach_set("color", [x for rgba in vert_wind for x in rgba])

    # Bind to GAME_RIG with normalized <=4 deform weights
    if arm_ob is not None and all_weights:
        vg_cache: dict[str, bpy.types.VertexGroup] = {}
        for vi, vw_list in enumerate(all_weights):
            for bname, w in vw_list:
                vg = vg_cache.get(bname)
                if vg is None:
                    vg = ob.vertex_groups.new(name=bname)
                    vg_cache[bname] = vg
                vg.add([vi], float(w), "REPLACE")
        ob.parent = arm_ob
        ob.matrix_parent_inverse = arm_ob.matrix_world.inverted()
        mod = ob.modifiers.new(name="Armature", type="ARMATURE")
        mod.object = arm_ob

    return ob


# ---------------------------------------------------------------------------
# Seamless 24-Frame Cyclic Loops (`loop_check.py`: loops=True, 0 pops, 0 hitches)
# ---------------------------------------------------------------------------


def _rot_pb_world(arm_ob, pb, axis: tuple[float, float, float], deg: float) -> None:
    """Compose a deterministic rest-space world-axis rotation directly onto `pb.rotation_quaternion`
    without reading stale depsgraph `pb.matrix` (so f=1 and f=N are bit-for-bit identical!).
    """
    if abs(deg) <= 1e-7:
        return
    bone = arm_ob.data.bones[pb.name]
    w_axis = Vector(axis).normalized()
    arm_axis = (arm_ob.matrix_world.to_3x3().inverted() @ w_axis).normalized()
    local_axis = (bone.matrix_local.to_3x3().inverted() @ arm_axis).normalized()
    q_delta = Quaternion(local_axis, math.radians(deg))
    pb.rotation_quaternion = (q_delta @ pb.rotation_quaternion).normalized()


def _translate_pb_world(arm_ob, pb, delta_w: tuple[float, float, float]) -> None:
    """Apply a deterministic rest-space world translation directly onto `pb.location`."""
    v = Vector(delta_w)
    if v.length <= 1e-7:
        return
    bone = arm_ob.data.bones[pb.name]
    d_arm = arm_ob.matrix_world.to_3x3().inverted() @ v
    pb.location = pb.location + (bone.matrix_local.to_3x3().inverted() @ d_arm)


def _pose_archetype_at_phase(arm_ob, archetype: str, phi: float) -> None:
    """Apply smooth C-infinity periodic monster animation pose at phase `phi in [0, 2*pi]`."""
    pbs = arm_ob.pose.bones
    s1 = math.sin(phi)
    c1 = math.cos(phi)
    s2 = math.sin(2.0 * phi)

    def rot(bname: str, axis: tuple[float, float, float], deg: float) -> None:
        pb = pbs.get(bname)
        if pb is not None:
            _rot_pb_world(arm_ob, pb, axis, deg)

    def trans(bname: str, dx: float, dy: float, dz: float) -> None:
        pb = pbs.get(bname)
        if pb is not None:
            _translate_pb_world(arm_ob, pb, (dx, dy, dz))

    if archetype == "quadruped":
        # 4-beat gallop/prowl phase offsets: FL=0.0, HR=0.25, FR=0.50, HL=0.75
        trans("spine", 0.0, 0.0, 0.032 * math.sin(phi + 0.4) + 0.006 * s2)
        rot("spine", (1, 0, 0), 6.0 * s1)
        rot("spine.001", (1, 0, 0), -5.0 * s1)
        rot("chest", (1, 0, 0), -6.0 * c1)
        rot("neck", (1, 0, 0), 7.0 * c1)
        rot("head", (1, 0, 0), -5.0 * c1)
        rot("head", (0, 0, 1), 4.0 * s1)
        rot("jaw", (1, 0, 0), -11.0 * (0.5 + 0.5 * s1))
        rot("ear.L", (1, 0, 0), 8.0 * c1)
        rot("ear.R", (1, 0, 0), -8.0 * c1)
        for ti, tb in enumerate(("tail.001", "tail.002", "tail.003", "tail.004")):
            rot(tb, (0, 0, 1), 12.0 * math.sin(phi - ti * 0.65))
            rot(tb, (1, 0, 0), 5.0 * math.cos(phi - ti * 0.5))

        for sfx, ph_f, ph_h in (("L", 0.0, 0.75 * 2 * math.pi), ("R", math.pi, 0.25 * 2 * math.pi)):
            sf, cf = math.sin(phi + ph_f), math.cos(phi + ph_f)
            rot(f"front_thigh.{sfx}", (1, 0, 0), 22.0 * sf)
            rot(f"front_shin.{sfx}", (1, 0, 0), -18.0 * (0.4 + 0.6 * cf))
            rot(f"front_paw.{sfx}", (1, 0, 0), -8.0 * sf)

            sh, ch = math.sin(phi + ph_h), math.cos(phi + ph_h)
            rot(f"thigh.{sfx}", (1, 0, 0), 20.0 * sh)
            rot(f"shin.{sfx}", (1, 0, 0), -20.0 * ch)
            rot(f"hock.{sfx}", (1, 0, 0), 14.0 * ch)
            rot(f"hind_paw.{sfx}", (1, 0, 0), -8.0 * sh)

    elif archetype == "dragon":
        # Powerful figure-8 wing-flap + body counter-bob + jaw-roar + whip-tail wave
        trans("spine", 0.0, 0.0, -0.055 * c1)
        rot("spine", (1, 0, 0), 5.0 * s1)
        rot("chest", (1, 0, 0), -6.0 * s1)
        for ni, nb in enumerate(("neck.001", "neck.002", "neck.003")):
            rot(nb, (1, 0, 0), 6.5 * math.sin(phi - ni * 0.45))
            rot(nb, (0, 0, 1), 4.0 * math.cos(phi - ni * 0.4))
        rot("head", (1, 0, 0), -8.0 * s1)
        rot("jaw", (1, 0, 0), -18.0 * (0.5 + 0.5 * math.sin(phi - 0.5)))

        for sfx, sgn in (("L", 1.0), ("R", -1.0)):
            # Upstroke/downstroke flap + figure-8 sweep + wrist fold lag
            rot(f"wing_arm.{sfx}", (0, 1, 0), -28.0 * sgn * s1)
            rot(f"wing_arm.{sfx}", (0, 0, 1), 10.0 * sgn * c1)
            rot(f"wing_forearm.{sfx}", (0, 1, 0), -18.0 * sgn * math.sin(phi - 0.65))
            for di in range(1, 5):
                rot(f"wing_digit_{di}.{sfx}", (0, 1, 0), -(6.0 + di * 2.0) * sgn * math.sin(phi - 0.95))
            rot(f"thigh.{sfx}", (1, 0, 0), 8.0 * c1)
            rot(f"shin.{sfx}", (1, 0, 0), -10.0 * c1)
            if f"front_thigh.{sfx}" in pbs:
                rot(f"front_thigh.{sfx}", (1, 0, 0), -8.0 * c1)

        for ti in range(1, 6):
            rot(f"tail.00{ti}", (0, 0, 1), (8.0 + ti * 2.2) * math.sin(phi - ti * 0.6))
            rot(f"tail.00{ti}", (1, 0, 0), 5.5 * math.cos(phi - ti * 0.55))

    elif archetype == "golem":
        # Heavy seismic stomp/march + levitating Mana_Core spin/pulse (pure C-infinity harmonics, zero rock stretching!)
        trans("pelvis", 0.03 * s1, 0.0, 0.015 * s2)
        rot("pelvis", (0, 0, 1), 7.0 * s1)
        rot("spine", (1, 0, 0), 5.0 * (0.5 + 0.5 * c1))
        rot("chest", (0, 0, 1), -10.0 * s1)
        rot("chest", (0, 1, 0), 4.5 * s1)
        rot("head", (0, 0, 1), 8.0 * s1)
        trans("core", 0.0, 0.0, 0.035 * s1)
        rot("core", (0, 0, 1), 22.0 * s1)

        for sfx, sgn, ph in (("L", 1.0, 0.0), ("R", -1.0, math.pi)):
            sp, cp = math.sin(phi + ph), math.cos(phi + ph)
            rot(f"shoulder.{sfx}", (0, 1, 0), -5.0 * sgn * sp)
            rot(f"upper_arm.{sfx}", (1, 0, 0), 20.0 * sp)
            rot(f"forearm.{sfx}", (1, 0, 0), 16.0 + 14.0 * cp)
            rot(f"thigh.{sfx}", (1, 0, 0), -18.0 * sp)
            rot(f"shin.{sfx}", (1, 0, 0), 14.0 * (0.5 - 0.5 * sp))
            rot(f"foot.{sfx}", (1, 0, 0), 8.0 * sp)

    elif archetype == "arachnid":
        # Alternating tetrapod scuttling gait: Group A (L1,R2,L3,R4) vs Group B (R1,L2,R3,L4)
        trans("cephalothorax", 0.0, 0.0, 0.018 * s2)
        rot("cephalothorax", (0, 1, 0), 3.5 * s1)
        rot("abdomen", (1, 0, 0), 6.5 * s1)
        rot("abdomen", (0, 0, 1), 5.0 * c1)
        rot("abdomen_tip", (1, 0, 0), 5.0 * c1)

        for sfx, sgn in (("L", 1.0), ("R", -1.0)):
            rot(f"fang.{sfx}", (0, 0, 1), 12.0 * sgn * (0.5 + 0.5 * s1))
            rot(f"pedipalp.{sfx}", (1, 0, 0), 14.0 * math.sin(phi + (0.0 if sfx == "L" else math.pi)))
            for idx in range(1, 5):
                in_a = (sfx == "L" and idx in (1, 3)) or (sfx == "R" and idx in (2, 4))
                l_ph = phi if in_a else (phi + math.pi)
                sl, cl = math.sin(l_ph), math.cos(l_ph)
                rot(f"coxa_{idx}.{sfx}", (0, 0, 1), 14.0 * sgn * sl)
                rot(f"femur_{idx}.{sfx}", (0, 1, 0), -12.0 * sgn * (0.5 + 0.5 * cl))
                rot(f"tibia_{idx}.{sfx}", (0, 1, 0), 14.0 * sgn * (0.5 + 0.5 * cl))
                rot(f"tarsus_{idx}.{sfx}", (0, 1, 0), -6.0 * sgn * cl)

    elif archetype == "tentacle_orb":
        # Hovering dome + pulsing core + scanning giant central eye + 8 traveling sine-wave tentacles!
        trans("dome", 0.0, 0.0, 0.035 * s1)
        rot("dome", (0, 1, 0), 4.0 * c1)
        trans("core", 0.0, 0.0, 0.028 * c1)
        rot("core", (0, 0, 1), 24.0 * s1)
        rot("eye_main", (0, 0, 1), 14.0 * s1)
        rot("eye_main", (1, 0, 0), 7.0 * s2)
        rot("jaw", (1, 0, 0), -12.0 * (0.5 + 0.5 * s1))

        seg_letters = ("a", "b", "c", "d", "e")
        for tidx in range(1, 5):
            is_upper = tidx >= 3
            for sfx, sgn in (("L", 1.0), ("R", -1.0)):
                chain_phase = tidx * 1.15 + (0.0 if sfx == "L" else 1.55)
                for si, let in enumerate(seg_letters):
                    amp = (5.0 + si * 3.2) if is_upper else (3.0 + si * 2.0)
                    w_ph = phi - si * 0.72 + chain_phase
                    rot(f"tentacle_{tidx}{let}.{sfx}", (0, 0, 1), amp * math.sin(w_ph))
                    if is_upper or si >= 3:
                        rot(f"tentacle_{tidx}{let}.{sfx}", (1, 0, 0), 0.7 * amp * math.cos(w_ph))

    elif archetype == "undead":
        # Combat-ready Lich / Skeleton Knight idle-channel + billowing cloak wave + weapon poise
        trans("pelvis", 0.0, 0.0, 0.018 * s1)
        rot("spine", (1, 0, 0), 4.0 * s1)
        rot("chest", (0, 0, 1), 7.0 * s1)
        rot("chest", (1, 0, 0), -4.5 * c1)
        rot("neck", (0, 0, 1), -4.0 * s1)
        rot("head", (0, 0, 1), 9.0 * c1)
        rot("head", (1, 0, 0), -5.0 * s1)
        rot("jaw", (1, 0, 0), -13.0 * (0.5 + 0.5 * math.sin(phi * 2.0 if False else phi - 0.6)))

        rot("upper_arm.R", (1, 0, 0), 12.0 * s1)
        rot("forearm.R", (1, 0, 0), 10.0 * c1)
        rot("hand.R", (0, 0, 1), 8.0 * s1)
        rot("weapon", (1, 0, 0), 7.0 * c1)

        rot("upper_arm.L", (1, 0, 0), -10.0 * s1)
        rot("forearm.L", (1, 0, 0), 14.0 * (0.5 + 0.5 * c1))

        for ci, cb in enumerate(("cloak.001", "cloak.002", "cloak.003")):
            rot(cb, (1, 0, 0), (7.0 + ci * 4.5) * (0.4 + 0.6 * math.sin(phi - ci * 0.75)))
            rot(cb, (0, 0, 1), (4.0 + ci * 3.0) * math.cos(phi - ci * 0.65))


def _paw_mesh_samples(meshes: list[bpy.types.Object]) -> list[tuple[bpy.types.Object, list[int]]]:
    """Cache sole/claw vertex indices on generated meshes, including separated parts."""
    samples = []
    for ob in meshes:
        groups = {vg.index for vg in ob.vertex_groups if vg.name.startswith(("front_paw.", "hind_paw."))}
        ids = [v.index for v in ob.data.vertices if any(g.group in groups and g.weight > 0.0 for g in v.groups)]
        if ids:
            samples.append((ob, ids))
    return samples


def _author_loop_action(arm_ob: bpy.types.Object, meshes: list[bpy.types.Object], archetype: str, frames: int) -> str:
    sc = bpy.context.scene
    f0, f1 = 1, max(int(frames), 6)
    period = float(f1 - f0)

    act_name = f"{arm_ob.name}|Anim_{archetype.title()}_Loop"
    old_act = bpy.data.actions.get(act_name)
    if old_act is not None:
        bpy.data.actions.remove(old_act)
    act = bpy.data.actions.new(act_name)
    act["creature_builder_source"] = arm_ob.name
    act.use_cyclic = True
    act.use_frame_range = True
    act.frame_start = float(f0)
    act.frame_end = float(f1)

    arm_ob.animation_data_create()
    slot = act.slots.new(id_type="OBJECT", name=arm_ob.name)
    arm_ob.animation_data.action = act
    arm_ob.animation_data.action_slot = slot

    bx.select_only([arm_ob], active=arm_ob)
    bpy.ops.object.mode_set(mode="POSE")
    try:
        for pb in arm_ob.pose.bones:
            pb.rotation_mode = "QUATERNION"

        paw_samples = _paw_mesh_samples(meshes) if archetype == "quadruped" else []
        depsgraph = bpy.context.evaluated_depsgraph_get()
        prev_quats: dict[str, Quaternion] = {}
        for fr in range(f0, f1 + 1):
            sc.frame_set(fr)
            for pb in arm_ob.pose.bones:
                pb.matrix_basis = Matrix()
            phi = 2.0 * math.pi * ((fr - f0) / period)
            _pose_archetype_at_phase(arm_ob, archetype, phi)
            bpy.context.view_layer.update()
            if paw_samples:
                support_z = min((posed.matrix_world @ posed.data.vertices[i].co).z
                                for mesh, indices in paw_samples for posed in (mesh.evaluated_get(depsgraph),)
                                for i in indices)
                _translate_pb_world(arm_ob, arm_ob.pose.bones["spine"], (0.0, 0.0, -support_z))
                bpy.context.view_layer.update()

            for pb in arm_ob.pose.bones:
                if pb.name == "root":
                    continue
                q = pb.rotation_quaternion.copy()
                if pb.name in prev_quats and q.dot(prev_quats[pb.name]) < 0.0:
                    q.negate()
                    pb.rotation_quaternion = q
                prev_quats[pb.name] = q.copy()
                pb.keyframe_insert("location", frame=fr)
                pb.keyframe_insert("rotation_quaternion", frame=fr)
    finally:
        bpy.ops.object.mode_set(mode="OBJECT")

    # Set LINEAR interpolation across dense per-frame baked keys so loop_check sees exact analytic C1 slopes
    from bpy_extras import anim_utils
    cb = anim_utils.action_get_channelbag_for_slot(act, slot)
    if cb is not None:
        for fc in cb.fcurves:
            for kp in fc.keyframe_points:
                kp.interpolation = "LINEAR"
            fc.update()

    sc.frame_start = f0
    sc.frame_end = f1
    sc.frame_set(f0)
    return act.name


# ---------------------------------------------------------------------------
# Public Entry Point (`run`) & CLI
# ---------------------------------------------------------------------------


def _clean_untouched_factory_cube() -> None:
    """In fresh headless `--factory-startup` runs (no `.blend` loaded), remove the default Cube so QA targets the monster."""
    if not bpy.app.background or bpy.data.filepath:
        return
    names = set(bpy.data.objects.keys())
    if names <= {"Cube", "Camera", "Light"} and "Cube" in bpy.data.objects:
        cube = bpy.data.objects["Cube"]
        if (cube.type == "MESH" and cube.data.name == "Cube" and cube.matrix_world.is_identity
                and cube.parent is None and not cube.modifiers and not cube.constraints
                and not cube.vertex_groups and not cube.keys() and cube.animation_data is None
                and cube.data.shape_keys is None and cube.data.users == 1 and len(cube.data.polygons) == 6
                and {tuple(v.co) for v in cube.data.vertices} == {
                    (x, y, z) for x in (-1, 1) for y in (-1, 1) for z in (-1, 1)
                }):
            me = cube.data
            bpy.data.objects.remove(cube, do_unlink=True)
            if me.users == 0:
                bpy.data.meshes.remove(me)


def _socket_name(base_name: str, name: str) -> str:
    if name in {"SOCKET_Breath", "SOCKET_Core", "SOCKET_Head", "SOCKET_Hand_R", "SOCKET_Hand_L", "SOCKET_TailTip"}:
        existing = bpy.data.objects.get(name)
        if existing is None or existing.get("creature_builder_source") == base_name:
            return name
    return f"{base_name}_{name}"


def _create_sockets(
    socket_specs: list[SocketSpec],
    base_name: str,
    arm_ob: bpy.types.Object | None,
    fallback_parent: bpy.types.Object,
    scale: float,
    z_shift: float,
) -> list[str]:
    created: list[str] = []
    for sp in socket_specs:
        sname = _socket_name(base_name, sp.name)
        existing = bpy.data.objects.get(sname)
        if existing is not None and existing.type == "EMPTY":
            emp = existing
        else:
            emp = bpy.data.objects.new(sname, None)
            bpy.context.scene.collection.objects.link(emp)
        emp["creature_builder_source"] = base_name
        emp.empty_display_type = "PLAIN_AXES"
        emp.empty_display_size = 0.14 * scale
        w_loc = sp.location * scale + Vector((0.0, 0.0, z_shift))
        w_mat = Matrix.Translation(w_loc) @ Euler(sp.euler, "XYZ").to_matrix().to_4x4()

        if arm_ob is not None and sp.bone in arm_ob.data.bones:
            emp.parent = arm_ob
            emp.parent_type = "BONE"
            emp.parent_bone = sp.bone
            bone = arm_ob.data.bones[sp.bone]
            bone_tail_mat = arm_ob.matrix_world @ Matrix.Translation(bone.tail_local - bone.head_local) @ bone.matrix_local
            emp.matrix_parent_inverse = bone_tail_mat.inverted_safe()
            emp.matrix_world = w_mat
        else:
            emp.parent = fallback_parent
            emp.matrix_parent_inverse = fallback_parent.matrix_world.inverted_safe()
            emp.matrix_world = w_mat
        created.append(emp.name)
    return created


def run(
    archetype: str = "dragon",
    name: str | None = None,
    variant: str | None = None,
    scale: float = 1.0,
    rig: bool = True,
    animate: bool = True,
    frames: int = 24,
    separate_parts: bool = False,
    sockets: bool = True,
    uv: bool = True,
) -> dict[str, Any]:
    bx.object_mode()
    arch = str(archetype).strip().lower()
    if arch not in ARCHETYPES:
        raise ValueError(f"unknown archetype {archetype!r}; choose from {list(ARCHETYPES)}")
    valid_variants = ARCHETYPES[arch]
    var = str(variant).strip().lower() if variant else valid_variants[0]
    if var not in valid_variants:
        raise ValueError(f"unknown variant {variant!r} for archetype {arch!r}; valid: {list(valid_variants)}")
    scale_f = float(scale)
    if scale_f <= 0.0:
        raise ValueError(f"--scale must be positive, got {scale}")
    frames_i = int(frames)
    if frames_i < 6:
        raise ValueError(f"--frames must be >= 6, got {frames}")

    base_name = str(name).strip() if name else DEFAULT_NAMES[var]

    builders = {
        "quadruped": _build_quadruped_recipe,
        "dragon": _build_dragon_recipe,
        "golem": _build_golem_recipe,
        "arachnid": _build_arachnid_recipe,
        "tentacle_orb": _build_tentacle_orb_recipe,
        "undead": _build_undead_recipe,
    }
    bone_specs, part_specs, socket_specs = builders[arch](var)

    try:
        mesh_names = [f"{base_name}_{g}" for g in {p.group for p in part_specs}] if separate_parts else [base_name]
        for target in mesh_names:
            bx.owned_object(target, "MESH", "creature_builder_source", target)
        arm_name = f"GAME_RIG_{base_name}"
        if rig:
            bx.owned_object(arm_name, "ARMATURE", "creature_builder_source", arm_name)
        if rig and animate:
            act = bpy.data.actions.get(f"{arm_name}|Anim_{arch.title()}_Loop")
            if act is not None and (act.get("creature_builder_source") != arm_name or
                                    any(holder.name != arm_name for holder in bpy.data.user_map(subset=[act]).get(act, set()))):
                raise ValueError(f"refusing to replace unowned or shared action {act.name!r}")
        if sockets:
            for sp in socket_specs:
                bx.owned_object(_socket_name(base_name, sp.name), "EMPTY", "creature_builder_source", base_name)
        _clean_untouched_factory_cube()
        # Exact rest-pose ground calculation (`min_z -> 0.0000`) across all generated vertices
        raw_min_z = min(v.co.z for p in part_specs for v in p.bm.verts) * scale_f
        z_shift = -raw_min_z

        # Build shared material palette for this monster
        mem_tint = (0.45, 0.12, 0.10) if arch == "dragon" else (0.20, 0.08, 0.24)
        jelly_tint = (0.10, 0.78, 0.72) if var == "abyss_slime" else (0.36, 0.08, 0.28)
        used_kinds = {p.mat_kind for p in part_specs}
        for kind in used_kinds | {"body"}:
            mat_name = f"M_{base_name}_{kind.title()}"
            mat = bpy.data.materials.get(mat_name)
            if mat is not None and mat.get("creature_builder_source") != base_name:
                raise ValueError(f"refusing to overwrite unowned material {mat_name!r}")
        mats_by_kind: dict[str, bpy.types.Material] = {
            "body": _build_body_material(f"M_{base_name}_Body"),
        }
        if "membrane" in used_kinds:
            mats_by_kind["membrane"] = _build_membrane_material(f"M_{base_name}_Membrane", mem_tint)
        if "jelly" in used_kinds:
            mats_by_kind["jelly"] = _build_jelly_material(f"M_{base_name}_Jelly", jelly_tint)
        if "cornea" in used_kinds:
            mats_by_kind["cornea"] = _build_cornea_material(f"M_{base_name}_Cornea")

        for mat in mats_by_kind.values():
            mat["creature_builder_source"] = base_name

        arm_ob: bpy.types.Object | None = None
        bone_segs: dict[str, tuple[Vector, Vector]] = {}
        if rig:
            arm_ob = _build_armature(f"GAME_RIG_{base_name}", arch, bone_specs, scale_f, z_shift)
            for b in arm_ob.data.bones:
                if b.use_deform:
                    bone_segs[b.name] = (arm_ob.matrix_world @ b.head_local, arm_ob.matrix_world @ b.tail_local)

        created_meshes: list[bpy.types.Object] = []
        if separate_parts:
            grouped: dict[str, list[PartSpec]] = {}
            for p in part_specs:
                grouped.setdefault(p.group, []).append(p)
            for gname, gparts in grouped.items():
                ob = _assemble_mesh_object(
                    f"{base_name}_{gname}", gparts, mats_by_kind, scale_f, z_shift, uv, arm_ob, bone_segs,
                )
                created_meshes.append(ob)
        else:
            ob = _assemble_mesh_object(
                base_name, part_specs, mats_by_kind, scale_f, z_shift, uv, arm_ob, bone_segs,
            )
            created_meshes.append(ob)
    finally:
        for p in part_specs:
            p.bm.free()

    bpy.context.view_layer.update()

    created_sockets: list[str] = []
    if sockets and socket_specs:
        created_sockets = _create_sockets(socket_specs, base_name, arm_ob, created_meshes[0], scale_f, z_shift)

    action_name: str | None = None
    if rig and animate and arm_ob is not None:
        action_name = _author_loop_action(arm_ob, created_meshes, arch, frames_i)

    bx.select_only(created_meshes, active=created_meshes[0])
    bpy.context.view_layer.update()

    total_tris = sum(bx.mesh_tris(o, evaluated=True) for o in created_meshes)
    total_verts = sum(len(o.data.vertices) for o in created_meshes)
    deform_bones = sum(b.use_deform for b in arm_ob.data.bones) if arm_ob is not None else 0

    all_corners = [o.matrix_world @ Vector(c) for o in created_meshes for c in o.bound_box]
    lo = Vector((min(p.x for p in all_corners), min(p.y for p in all_corners), min(p.z for p in all_corners)))
    hi = Vector((max(p.x for p in all_corners), max(p.y for p in all_corners), max(p.z for p in all_corners)))

    return {
        "ok": True,
        "archetype": arch,
        "variant": var,
        "name": base_name,
        "meshes": [o.name for o in created_meshes],
        "armature": arm_ob.name if arm_ob is not None else None,
        "deform_bones": deform_bones,
        "action": action_name,
        "frames": [1, frames_i] if action_name else None,
        "sockets": created_sockets,
        "materials": [m.name for m in mats_by_kind.values()],
        "total_tris": total_tris,
        "total_verts": total_verts,
        "dimensions": bx.r(hi - lo),
        "separate_parts": bool(separate_parts),
        "uv": bool(uv),
    }


if __name__ == "__main__":
    p = bx.parser(__doc__)
    p.add_argument("--archetype", choices=list(ARCHETYPES), default="dragon", help="fantasy monster family")
    p.add_argument("--name", default=None, help="asset name (default: SK_<Variant>)")
    p.add_argument("--variant", default=None, help="preset variant within archetype (e.g. dire_wolf, magma_golem, lich_lord)")
    p.add_argument("--scale", type=float, default=1.0, help="uniform metric scale multiplier")
    p.add_argument("--rig", dest="rig", action="store_true", default=True, help="build GAME_RIG_<Name> deform skeleton (default)")
    p.add_argument("--no-rig", dest="rig", action="store_false", help="generate static unrigged monster mesh")
    p.add_argument("--animate", dest="animate", action="store_true", default=True, help="author seamless cyclic loop Action (default)")
    p.add_argument("--no-animate", dest="animate", action="store_false", help="skip loop animation authoring")
    p.add_argument("--frames", type=int, default=24, help="loop frame count (default: 24 -> frames 1..24)")
    p.add_argument("--separate-parts", dest="separate_parts", action="store_true", default=False,
                   help="keep modular/breakable monster sub-parts as separate skinned objects")
    p.add_argument("--sockets", dest="sockets", action="store_true", default=True, help="create SOCKET_* attachment Empties (default)")
    p.add_argument("--no-sockets", dest="sockets", action="store_false", help="skip SOCKET_* creation")
    p.add_argument("--uv", dest="uv", action="store_true", default=True, help="pack non-overlapping UVMap (default)")
    p.add_argument("--no-uv", dest="uv", action="store_false", help="skip UVMap generation")
    p.add_argument("--save", default=None, help="save generated .blend file to this path")
    bx.cli(run, p)
