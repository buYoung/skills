"""Separate modular character equipment slots, weapon/prop sub-parts, and breakable monster parts with seam-ring locking, attachment sockets, and exploded previews (Blender 5.3+).

Modes:
  character    Split a rigged/static character or armor mesh into RPG equipment slots
               (SK_<Char>_Head, Torso, Arms, Hands, Legs, Feet, Hair, Pauldron_L/R, Cape),
               preserve Armature parenting + <=4 normalized deform weights, extrude optional
               inward anti-gap lip collars (--lip 0.0025), and run Seam-Ring Locking automatically.
  lock_seams   Match boundary seam-ring vertices across adjacent slot meshes within --seam-tol,
               snap world coordinates to their shared average, lock identical welded outward
               CUSTOM_NORMAL split normals, and synchronize normalized 4-bone VertexGroup weights
               for 0.0000 m seam gap under posed limb deformation.
  weapon       Separate/organize melee or ranged weapon parts (SM_<Weapon>_Blade, Guard, Grip,
               Pommel, Gem / Receiver, Barrel, Scope, Magazine, Stock), set clean pivots
               (--pivot socket|world|bottom|centroid), and create SOCKET_* Empties (--sockets).
  prop         Separate/organize multi-part props by material, loose islands, or axis stations.
  dismember    Bisect breakable monster/prop horns, wings, limbs, or tails along (--plane-co,
               --plane-no) and cap + UV-unwrap both interior cross-sections (--cap-material)
               into closed watertight 2-manifolds.
  fracture     Deterministic seeded 3D Voronoi half-space bisection (--seed, --shards,
               --inner-material) with watertight cap fills, non-overlapping [0, 1] inner UVs,
               intact mesh placed in collection Intact, and centroid-pivoted shards in Fractured.
  by_material  Separate mesh faces by material slot into clean named SM_/SK_ objects.
  by_loose     Separate disconnected mesh islands into clean named SM_/SK_ objects.
  exploded     Build non-destructive color-coded exploded preview duplicates in PREVIEW_Exploded.

Usage:
  blender -b char.blend -P part_split.py -- --mode character --objects SK_Hero
      --slots head,torso,arms,hands,legs,feet --lip 0.0025 --exploded 0.35 --save out.blend
  blender -b slots.blend -P part_split.py -- --mode lock_seams
      --objects SK_Hero_Head SK_Hero_Torso SK_Hero_Hands SK_Hero_Legs SK_Hero_Feet --seam-tol 0.005
  blender -b sword.blend -P part_split.py -- --mode weapon --objects SM_Sword
      --pivot socket --sockets --exploded 0.4 --guide-lines --save sword_parts.blend
  blender -b scene.blend -P part_split.py -- --attach SM_Sword_Grip --to GAME_RIG_Hero
      --socket SOCKET_Hand_R --bone hand.R --save equipped.blend
  blender -b monster.blend -P part_split.py -- --mode dismember --objects SK_Drake
      --plane-co 0 -0.6 1.4 --plane-no 0 -1 0.3 --cap-material M_Gore_Cap --save severed.blend
  blender -b crate.blend -P part_split.py -- --mode fracture --objects SM_Crate
      --shards 10 --seed 42 --inner-material M_Wood_Inner --save crate_fractured.blend
  MCP: import part_split; part_split.run(mode="character", objects=["SK_Hero"], slots="head,torso,hands,legs,feet")
"""
from __future__ import annotations

from collections import Counter, defaultdict, deque
from collections.abc import Iterable, Sequence
from contextlib import contextmanager, ExitStack
import math
import os
import random
import re
import sys

import bmesh
import bpy
import numpy as np
from mathutils import Matrix, Vector
from mathutils.bvhtree import BVHTree
from mathutils.kdtree import KDTree

sys.dont_write_bytecode = True  # before the first local import on a raw Blender -P invocation
sys.path.insert(0, os.path.dirname(__file__))
import _bpyx as bx  # noqa: E402

MODES = (
    "character",
    "lock_seams",
    "weapon",
    "prop",
    "dismember",
    "fracture",
    "by_material",
    "by_loose",
    "exploded",
)

PIVOT_MODES = ("socket", "world", "bottom", "centroid")
SPLIT_BY_MODES = ("auto", "planes", "groups", "materials")
WEAPON_TYPES = ("auto", "melee", "ranged")
ATTACH_METHODS = ("constraint", "parent")

SLOT_DISPLAY = {
    "head": "Head",
    "hair": "Hair",
    "helmet": "Helmet",
    "torso": "Torso",
    "chest": "Torso",
    "arms": "Arms",
    "arm_l": "Arm_L",
    "arm_r": "Arm_R",
    "arms_l": "Arms_L",
    "arms_r": "Arms_R",
    "hands": "Hands",
    "hand_l": "Hand_L",
    "hand_r": "Hand_R",
    "hands_l": "Hands_L",
    "hands_r": "Hands_R",
    "legs": "Legs",
    "leg_l": "Leg_L",
    "leg_r": "Leg_R",
    "legs_l": "Legs_L",
    "legs_r": "Legs_R",
    "feet": "Feet",
    "foot_l": "Foot_L",
    "foot_r": "Foot_R",
    "feet_l": "Feet_L",
    "feet_r": "Feet_R",
    "pauldron_l": "Pauldron_L",
    "pauldron_r": "Pauldron_R",
    "pauldrons": "Pauldrons",
    "cape": "Cape",
    "belt": "Belt",
}

WEAPON_ROLE_ALIASES = {
    "blade": "Blade",
    "edge": "Blade",
    "guard": "Guard",
    "crossguard": "Guard",
    "hilt": "Guard",
    "tsuba": "Guard",
    "grip": "Grip",
    "handle": "Grip",
    "pommel": "Pommel",
    "gem": "Gem",
    "jewel": "Gem",
    "crystal": "Gem",
    "receiver": "Receiver",
    "body": "Receiver",
    "frame": "Receiver",
    "barrel": "Barrel",
    "muzzle": "Barrel",
    "scope": "Scope",
    "optic": "Scope",
    "sight": "Scope",
    "magazine": "Magazine",
    "mag": "Magazine",
    "clip": "Magazine",
    "stock": "Stock",
    "buttstock": "Stock",
}

PREVIEW_PALETTE_SRGB = (
    (0.88, 0.42, 0.28),  # coral / head / blade
    (0.24, 0.52, 0.86),  # cobalt / torso / guard
    (0.22, 0.72, 0.62),  # teal / arms / grip
    (0.92, 0.70, 0.22),  # amber / hands / pommel
    (0.36, 0.74, 0.36),  # emerald / legs / gem
    (0.66, 0.40, 0.84),  # violet / feet / scope
    (0.86, 0.36, 0.58),  # rose / hair / barrel
    (0.42, 0.68, 0.88),  # sky / cape / magazine
)


def _parse_name_list(raw: str | Sequence[str] | None) -> list[str]:
    if raw is None:
        return []
    items = [raw] if isinstance(raw, str) else list(raw)
    out: list[str] = []
    for item in items:
        for tok in str(item).replace(",", " ").split():
            clean = tok.strip()
            if clean:
                out.append(clean)
    return out


def _parse_vec3(raw: Sequence[float] | str | None, label: str) -> Vector | None:
    if raw is None:
        return None
    if isinstance(raw, str):
        tokens = [t for t in raw.replace(",", " ").split() if t]
    else:
        tokens = []
        for item in raw:
            if isinstance(item, str):
                tokens.extend(t for t in item.replace(",", " ").split() if t)
            else:
                tokens.append(item)
    if len(tokens) != 3:
        raise ValueError(f"{label} expects 3 numeric values (X Y Z), got {raw!r}")
    vals = [float(x) for x in tokens]
    if not all(math.isfinite(v) for v in vals):
        raise ValueError(f"{label} values must be finite numbers, got {raw!r}")
    return Vector(vals)


def _strip_known_prefix(name: str) -> str:
    base = re.sub(r"\.\d{3,}$", "", name.strip())
    for pfx in ("SM_", "SK_", "M_", "Mat_", "MAT_", "PREVIEW_"):
        if base.startswith(pfx) and len(base) > len(pfx):
            base = base[len(pfx):]
            break
    cleaned = re.sub(r"[^A-Za-z0-9_]+", "_", base).strip("_")
    return cleaned or "Asset"


def _format_slot_suffix(slot_key: str) -> str:
    low = slot_key.strip().lower()
    if low in SLOT_DISPLAY:
        return SLOT_DISPLAY[low]
    cleaned = re.sub(r"[^A-Za-z0-9_]+", "_", slot_key.strip()).strip("_")
    if not cleaned:
        return "Part"
    return "_".join(tok[:1].upper() + tok[1:] for tok in cleaned.split("_") if tok)


def _find_armature(ob: bpy.types.Object) -> bpy.types.Object | None:
    for md in ob.modifiers:
        if md.type == "ARMATURE" and md.object is not None and md.object.type == "ARMATURE":
            return md.object
    if ob.parent is not None and ob.parent.type == "ARMATURE":
        return ob.parent
    return None


def _make_pbr_material(
    name: str,
    srgb: tuple[float, float, float] = (0.62, 0.64, 0.67),
    roughness: float = 0.55,
    metallic: float = 0.0,
) -> bpy.types.Material:
    mat = bpy.data.materials.get(name)
    if mat is not None:
        return mat  # A named cap, interior or fallback may already be authored and shared.
    mat = bpy.data.materials.new(name)
    bsdf = bx.node(mat.node_tree, "BSDF_PRINCIPLED") if mat.node_tree else None
    if bsdf is not None:
        bsdf.inputs["Base Color"].default_value = bx.srgb_to_linear(srgb)
        bsdf.inputs["Roughness"].default_value = float(roughness)
        bsdf.inputs["Metallic"].default_value = float(metallic)
    return mat


def _resolved_ob_materials(ob: bpy.types.Object) -> list[bpy.types.Material | None]:
    me = ob.data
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


def _compact_materials(ob: bpy.types.Object, source_mats: Sequence[bpy.types.Material | None] | None = None,
                       *, fallback_name: str | None = None) -> int:
    """Keep only referenced material slots on `ob` and ensure zero empty slots."""
    me = ob.data
    if not me.polygons:
        return 0
    mats = list(source_mats) if source_mats is not None else _resolved_ob_materials(ob)
    mat_idx = [0] * len(me.polygons)
    me.polygons.foreach_get("material_index", mat_idx)
    used_old = sorted(set(mat_idx))

    fallback: bpy.types.Material | None = None
    new_mats: list[bpy.types.Material] = []
    remap: dict[int, int] = {}
    for old_i in used_old:
        mat = mats[old_i] if 0 <= old_i < len(mats) else None
        if mat is None:
            if fallback is None:
                fallback = _make_pbr_material(fallback_name or f"M_{_strip_known_prefix(ob.name)}")
            mat = fallback
        if mat in new_mats:
            remap[old_i] = new_mats.index(mat)
        else:
            remap[old_i] = len(new_mats)
            new_mats.append(mat)

    for slot in ob.material_slots:
        slot.link = "DATA"
    me.materials.clear()
    for mat in new_mats:
        me.materials.append(mat)
    remapped = [remap[i] for i in mat_idx]
    me.polygons.foreach_set("material_index", remapped)
    me.update()
    return len(new_mats)


def _ensure_uvs(ob: bpy.types.Object) -> None:
    """Guarantee at least one valid [0, 1] UV map if the source mesh lacked UVs."""
    me = ob.data
    if me.uv_layers and len(me.polygons) > 0:
        return
    if len(me.polygons) == 0:
        return
    me.uv_layers.new(name="UVMap")
    bx.object_mode()
    bx.select_only([ob])
    with bx.obj_ctx(ob):
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.mesh.select_all(action="SELECT")
        bpy.ops.uv.smart_project(angle_limit=math.radians(66.0), island_margin=0.02)
        bpy.ops.object.mode_set(mode="OBJECT")
    me.update()


def _copy_armature_binding(
    dst_ob: bpy.types.Object,
    src_ob: bpy.types.Object,
    arm: bpy.types.Object | None,
    modifier: bpy.types.Modifier | None = None,
) -> None:
    if arm is None:
        return
    dst_ob.parent = arm
    dst_ob.parent_type = "OBJECT"
    dst_ob.matrix_parent_inverse = arm.matrix_world.inverted()
    am = modifier or next((m for m in dst_ob.modifiers if m.type == "ARMATURE"), None)
    if am is None:
        am = dst_ob.modifiers.new("Armature", "ARMATURE")
    am.object = arm
    am.use_vertex_groups = True
    am.use_bone_envelopes = False
    src_am = next((m for m in src_ob.modifiers if m.type == "ARMATURE" and m.object == arm), None)
    if src_am is not None:
        am.use_deform_preserve_volume = src_am.use_deform_preserve_volume


def _clamp_and_normalize_deform_weights(
    ob: bpy.types.Object,
    arm: bpy.types.Object | None,
    max_influences: int = 4,
    clean_eps: float = 1e-4,
) -> dict[str, int]:
    """Clamp deform-bone influences to `<= max_influences`, normalize to 1.0, and heal unweighted verts."""
    me = ob.data
    if arm is None or len(me.vertices) == 0:
        return {"unweighted_verts": 0, "verts_over_limit": 0}

    deform_bones = [b for b in arm.data.bones if b.use_deform]
    deform_names = {b.name for b in deform_bones}
    if not deform_names:
        return {"unweighted_verts": 0, "verts_over_limit": 0}

    gid_to_vg = {vg.index: vg for vg in ob.vertex_groups if vg.name in deform_names}
    limit = max(1, int(max_influences))

    weighted_indices: list[int] = []
    unweighted_indices: list[int] = []
    kept_weights: dict[int, list[tuple[int, float]]] = {}

    for v in me.vertices:
        pairs = [(g.group, float(g.weight)) for g in v.groups if g.group in gid_to_vg and g.weight >= clean_eps]
        all_gids = [g.group for g in v.groups if g.group in gid_to_vg]
        if not pairs:
            for gid in all_gids:
                gid_to_vg[gid].remove([v.index])
            unweighted_indices.append(v.index)
            continue
        pairs.sort(key=lambda item: (-item[1], gid_to_vg[item[0]].name))
        keep = pairs[:limit]
        keep_ids = {gid for gid, _ in keep}
        for gid in all_gids:
            if gid not in keep_ids:
                gid_to_vg[gid].remove([v.index])
        total = sum(w for _, w in keep)
        normed = [(gid, w / total) for gid, w in keep] if total > 0.0 else []
        for gid, nw in normed:
            gid_to_vg[gid].add([v.index], nw, "REPLACE")
        kept_weights[v.index] = normed
        weighted_indices.append(v.index)

    # Heal any newly created cap/cut vertices that lacked weights from nearest weighted vertex (or nearest bone).
    if unweighted_indices:
        if weighted_indices:
            kd = KDTree(len(weighted_indices))
            for k_idx, vi in enumerate(weighted_indices):
                kd.insert(me.vertices[vi].co, k_idx)
            kd.balance()
            for vi in unweighted_indices:
                _, nearest_k, _ = kd.find(me.vertices[vi].co)
                src_vi = weighted_indices[nearest_k]
                for gid, nw in kept_weights[src_vi]:
                    gid_to_vg[gid].add([vi], nw, "REPLACE")
        else:
            mw = ob.matrix_world
            arm_mw = arm.matrix_world
            bone_centers = [
                (b.name, arm_mw @ ((b.head_local + b.tail_local) * 0.5))
                for b in deform_bones
            ]
            for vi in unweighted_indices:
                vw = mw @ me.vertices[vi].co
                best_bname = min(bone_centers, key=lambda item: (vw - item[1]).length)[0]
                vg = ob.vertex_groups.get(best_bname) or ob.vertex_groups.new(name=best_bname)
                gid_to_vg[vg.index] = vg
                vg.add([vi], 1.0, "REPLACE")

    # Drop completely empty deform vertex groups only if unused? Keep existing groups for slot compatibility;
    # recount final stats to guarantee 0 unweighted and 0 over-limit.
    gid_set = {vg.index for vg in ob.vertex_groups if vg.name in deform_names}
    unweighted_final = 0
    over_final = 0
    for v in me.vertices:
        ws = [g for g in v.groups if g.group in gid_set and g.weight > 1e-4]
        unweighted_final += int(not ws)
        over_final += int(len(ws) > limit)
    return {"unweighted_verts": unweighted_final, "verts_over_limit": over_final}


def _discard_unlinked_mesh(mesh):
    if mesh.users == 0:
        bpy.data.meshes.remove(mesh)


def _link_to_same_collections(dst_ob: bpy.types.Object, ref_ob: bpy.types.Object | None = None) -> None:
    cols = list(ref_ob.users_collection) if ref_ob is not None and ref_ob.users_collection else [bpy.context.scene.collection]
    for col in cols:
        if dst_ob.name not in col.objects:
            col.objects.link(dst_ob)


def _create_or_replace_mesh_obj(
    name: str,
    me: bpy.types.Mesh,
    ref_ob: bpy.types.Object | None = None,
) -> bpy.types.Object:
    existing = bpy.data.objects.get(name)
    if existing is not None and existing != ref_ob:
        bx.owned_object(name, "MESH", "part_split_owner", "part_split")
    if existing is not None and existing != ref_ob and existing.type == "MESH":
        old_me = existing.data
        existing.modifiers.clear()
        existing.constraints.clear()
        existing.data = me
        existing.vertex_groups.clear()
        if old_me is not None and old_me.users == 0:
            bpy.data.meshes.remove(old_me)
        ob = existing
    else:
        if existing is not None and existing != ref_ob:
            name = f"{name}_Part"
        ob = bpy.data.objects.new(name, me)
    ob["part_split_owner"] = "part_split"
    _link_to_same_collections(ob, ref_ob)
    ob.parent = None
    ob.matrix_parent_inverse.identity()
    ob.matrix_world.identity()
    ob.hide_set(False)
    ob.hide_render = False
    return ob


def _world_bounds_from_bm(bm: bmesh.types.BMesh) -> tuple[Vector, Vector]:
    if not bm.verts:
        z = Vector((0.0, 0.0, 0.0))
        return z, z.copy()
    xs = [v.co.x for v in bm.verts]
    ys = [v.co.y for v in bm.verts]
    zs = [v.co.z for v in bm.verts]
    return Vector((min(xs), min(ys), min(zs))), Vector((max(xs), max(ys), max(zs)))


def _detect_humanoid_planes(
    lo: Vector,
    hi: Vector,
    arm: bpy.types.Object | None,
    neck_z: float | None,
    waist_z: float | None,
    ankle_z: float | None,
    arm_x: float | None,
    wrist_x: float | None,
) -> dict[str, float]:
    """Resolve character cut planes from explicit overrides, armature landmarks, or metric bounds."""
    z0, z1 = lo.z, hi.z
    height = max(z1 - z0, 1e-3)
    half_x = max(abs(lo.x), abs(hi.x), 1e-3)

    bone_map: dict[str, tuple[Vector, Vector]] = {}
    if arm is not None and arm.type == "ARMATURE":
        amw = arm.matrix_world
        for b in arm.data.bones:
            bone_map[b.name.lower()] = (amw @ b.head_local, amw @ b.tail_local)

    def _find_bone(*candidates: str) -> tuple[Vector, Vector] | None:
        for cand in candidates:
            if cand in bone_map:
                return bone_map[cand]
        return None

    if neck_z is None:
        nb = _find_bone("spine.004", "def-spine.004", "neck", "neck_01", "spine.005")
        hb = _find_bone("spine.006", "def-spine.006", "head")
        if nb is not None:
            est = 0.5 * (nb[0].z + nb[1].z)
        elif hb is not None:
            est = hb[0].z - 0.02 * height
        else:
            est = z0 + 0.835 * height
        neck_z = min(max(est, z0 + 0.65 * height), z0 + 0.92 * height)

    if waist_z is None:
        wb = _find_bone("spine.001", "def-spine.001", "spine_01", "waist")
        pb = _find_bone("hips", "pelvis", "spine", "def-spine")
        if wb is not None:
            est = wb[0].z
        elif pb is not None:
            est = pb[1].z
        else:
            est = z0 + 0.54 * height
        waist_z = min(max(est, z0 + 0.40 * height), neck_z - 0.12 * height)

    if ankle_z is None:
        fb = _find_bone("foot.l", "def-foot.l", "foot_l", "ankle.l", "foot.r")
        if fb is not None:
            est = max(fb[0].z + 0.025 * height, z0 + 0.075 * height)
        else:
            est = z0 + 0.085 * height
        ankle_z = min(max(est, z0 + 0.04 * height), waist_z - 0.15 * height)

    if arm_x is None:
        ab = _find_bone("upper_arm.l", "def-upper_arm.l", "upperarm_l", "arm.l", "upper_arm.r")
        if ab is not None:
            est = abs(ab[0].x) + 0.015 * height
        else:
            est = max(0.11 * height, 0.28 * half_x)
        arm_x = min(max(est, 0.06 * height), half_x * 0.62)

    if wrist_x is None:
        hb = _find_bone("hand.l", "def-hand.l", "hand_l", "wrist.l", "hand.r")
        if hb is not None and abs(hb[0].x) > arm_x + 0.04 * height:
            est = abs(hb[0].x) - 0.012 * height
        else:
            est = max(arm_x + 0.08 * height, 0.72 * half_x)
        wrist_x = min(max(est, arm_x + 0.04 * height), half_x * 0.92)

    return {
        "neck_z": float(neck_z),
        "waist_z": float(waist_z),
        "ankle_z": float(ankle_z),
        "arm_x": float(arm_x),
        "wrist_x": float(wrist_x),
    }


def _bisect_faces_in_place(
    bm: bmesh.types.BMesh,
    target_faces: Sequence[bmesh.types.BMFace],
    plane_co: Vector,
    plane_no: Vector,
    seam_edges: set[bmesh.types.BMEdge],
    snap_eps: float = 4e-4,
) -> None:
    """Bisect `target_faces` in-place without deleting either half so adjacent slots share identical cut rings."""
    valid_faces = [f for f in target_faces if f.is_valid]
    if not valid_faces:
        return
    p_no = plane_no.normalized()
    verts = {v for f in valid_faces for v in f.verts}
    edges = {e for f in valid_faces for e in f.edges}
    for v in verts:
        d = (v.co - plane_co).dot(p_no)
        if abs(d) <= snap_eps:
            v.co -= p_no * d
    geom = list(verts) + list(edges) + valid_faces
    ret = bmesh.ops.bisect_plane(
        bm,
        geom=geom,
        dist=1e-5,
        plane_co=plane_co,
        plane_no=p_no,
        clear_inner=False,
        clear_outer=False,
    )
    for ele in ret.get("geom_cut", ()):
        if isinstance(ele, bmesh.types.BMEdge) and ele.is_valid:
            seam_edges.add(ele)


def _flood_faces(
    seed_faces: Iterable[bmesh.types.BMFace],
    allowed_faces: set[bmesh.types.BMFace],
    barrier_edges: set[bmesh.types.BMEdge],
) -> set[bmesh.types.BMFace]:
    visited: set[bmesh.types.BMFace] = set()
    q: deque[bmesh.types.BMFace] = deque()
    for f in seed_faces:
        if f in allowed_faces and f not in visited:
            visited.add(f)
            q.append(f)
    while q:
        cur = q.popleft()
        for e in cur.edges:
            if e in barrier_edges:
                continue
            for nf in e.link_faces:
                if nf in allowed_faces and nf not in visited:
                    visited.add(nf)
                    q.append(nf)
    return visited


def _extract_submesh_from_faces(
    src_bm: bmesh.types.BMesh,
    faces: Sequence[bmesh.types.BMFace],
    seam_vert_set: set[bmesh.types.BMVert],
    mesh_name: str,
    lip: float = 0.0,
) -> bpy.types.Mesh:
    """Build a standalone Mesh from `faces`, tag `part_seam_ring`, and optionally extrude V-tuck anti-gap lips."""
    sub = bmesh.new()
    try:
        src_dlayer = src_bm.verts.layers.deform.active
        dst_dlayer = sub.verts.layers.deform.verify() if src_dlayer is not None else None

        src_uv_names = [lay.name for lay in src_bm.loops.layers.uv.values()]
        dst_uv_layers = [sub.loops.layers.uv.new(uv_n) for uv_n in src_uv_names]
        src_uv_layers = [src_bm.loops.layers.uv[uv_n] for uv_n in src_uv_names]

        vmap: dict[bmesh.types.BMVert, bmesh.types.BMVert] = {}
        seam_sub_verts: set[bmesh.types.BMVert] = set()

        for f in faces:
            for sv in f.verts:
                if sv not in vmap:
                    dv = sub.verts.new(sv.co)
                    if src_dlayer is not None and dst_dlayer is not None:
                        for gid, w in sv[src_dlayer].items():
                            dv[dst_dlayer][gid] = w
                    vmap[sv] = dv
                    if sv in seam_vert_set:
                        seam_sub_verts.add(dv)

        edge_props: list[tuple[bmesh.types.BMVert, bmesh.types.BMVert, bool, bool]] = []
        seen_src_edges: set[bmesh.types.BMEdge] = set()

        for f in faces:
            dverts = [vmap[sv] for sv in f.verts]
            try:
                df = sub.faces.new(dverts)
            except ValueError:
                df = sub.faces.get(dverts)
                if df is None:
                    continue
            df.material_index = f.material_index
            df.smooth = f.smooth
            for sloop, dloop in zip(f.loops, df.loops):
                for s_uv, d_uv in zip(src_uv_layers, dst_uv_layers):
                    dloop[d_uv].uv = sloop[s_uv].uv.copy()
            for e in f.edges:
                if e not in seen_src_edges:
                    seen_src_edges.add(e)
                    edge_props.append((vmap[e.verts[0]], vmap[e.verts[1]], e.seam, e.smooth))

        sub.verts.ensure_lookup_table()
        sub.edges.ensure_lookup_table()
        sub.faces.ensure_lookup_table()

        for va, vb, is_seam, is_smooth in edge_props:
            de = sub.edges.get((va, vb))
            if de is not None:
                de.seam = is_seam
                de.smooth = is_smooth

        sub.normal_update()

        sub.verts.index_update()
        sub.faces.index_update()
        seam_indices: set[int] = {v.index for v in seam_sub_verts}
        lip_parent_map: dict[int, int] = {}
        lip_face_indices: set[int] = set()

        if lip > 1e-6 and seam_sub_verts:
            lip_edges = [
                e for e in sub.edges
                if e.is_boundary and e.verts[0] in seam_sub_verts and e.verts[1] in seam_sub_verts
            ]
            if lip_edges:
                # Precompute outward surface normal and inward-into-slot tangent at each seam vertex
                # BEFORE extruding the lip so the sharp fold never distorts outer normals.
                v_out_normal: dict[bmesh.types.BMVert, Vector] = defaultdict(lambda: Vector((0.0, 0.0, 0.0)))
                v_in_tangent: dict[bmesh.types.BMVert, Vector] = defaultdict(lambda: Vector((0.0, 0.0, 0.0)))
                edge_adj_info: dict[tuple[int, int], tuple[tuple[int, int], int, dict[str, Vector]]] = {}

                for e in lip_edges:
                    adj_f = e.link_faces[0]
                    fn = adj_f.normal.copy()
                    # Directed half-edge of adj_f along `e`
                    lp_match = next(lp for lp in adj_f.loops if lp.edge == e)
                    va, vb = lp_match.vert, lp_match.link_loop_next.vert
                    edge_dir = (vb.co - va.co).normalized()
                    # For CCW face winding, fn.cross(edge_dir) points INTO `adj_f` away from boundary edge `e`.
                    into_face = fn.cross(edge_dir)
                    if (adj_f.calc_center_median() - ((va.co + vb.co) * 0.5)).dot(into_face) < 0.0:
                        into_face = -into_face
                    into_face_n = into_face.normalized() if into_face.length > 1e-8 else Vector((0.0, 0.0, 0.0))
                    for vv in (va, vb):
                        v_out_normal[vv] += fn
                        v_in_tangent[vv] += into_face_n

                    uv_centers: dict[str, Vector] = {}
                    for d_uv in dst_uv_layers:
                        c_uv = sum((Vector(lp[d_uv].uv) for lp in adj_f.loops), Vector((0.0, 0.0))) / len(adj_f.loops)
                        uv_centers[d_uv.name] = c_uv
                    key = (min(va.index, vb.index), max(va.index, vb.index))
                    edge_adj_info[key] = ((va.index, vb.index), adj_f.material_index, uv_centers)

                ext = bmesh.ops.extrude_edge_only(sub, edges=lip_edges)
                ext_verts = [el for el in ext["geom"] if isinstance(el, bmesh.types.BMVert)]
                ext_faces = [el for el in ext["geom"] if isinstance(el, bmesh.types.BMFace)]

                sub.verts.index_update()
                sub.faces.index_update()

                # Pair each extruded lip vertex back to its source outer seam vertex across the new quad's side edge.
                ext_vert_set = set(ext_verts)
                parent_of_lip: dict[bmesh.types.BMVert, bmesh.types.BMVert] = {}
                for lv in ext_verts:
                    for le in lv.link_edges:
                        other = le.other_vert(lv)
                        if other not in ext_vert_set and other in seam_sub_verts:
                            parent_of_lip[lv] = other
                            break

                for lv, pv in parent_of_lip.items():
                    n_out = v_out_normal[pv].normalized() if v_out_normal[pv].length > 1e-8 else pv.normal.normalized()
                    t_in = v_in_tangent[pv].normalized() if v_in_tangent[pv].length > 1e-8 else Vector((0.0, 0.0, 0.0))
                    # V-tuck: 80% radially inward under skin + 60% axially back into owning slot's interior.
                    lv.co = pv.co - n_out * (lip * 0.8) + t_in * (lip * 0.6)
                    if dst_dlayer is not None:
                        lv[dst_dlayer].clear()
                        for gid, w in pv[dst_dlayer].items():
                            lv[dst_dlayer][gid] = w
                    lip_parent_map[lv.index] = pv.index

                for lf in ext_faces:
                    # Find fold edge shared with outer skin
                    fold_edge = next(
                        (fe for fe in lf.edges if fe.verts[0] in seam_sub_verts and fe.verts[1] in seam_sub_verts),
                        None,
                    )
                    if fold_edge is not None:
                        fold_edge.smooth = False
                        fold_edge.seam = True
                        key = (min(fold_edge.verts[0].index, fold_edge.verts[1].index),
                               max(fold_edge.verts[0].index, fold_edge.verts[1].index))
                        info = edge_adj_info.get(key)
                        if info is not None:
                            (va_i, vb_i), mat_idx, uv_centers = info
                            lf.material_index = mat_idx
                            lf.smooth = False
                            # Ensure consistent manifold half-edge direction (opposite to skin face's va_i -> vb_i).
                            lp_fold = next(lp for lp in lf.loops if lp.edge == fold_edge)
                            if lp_fold.vert.index == va_i and lp_fold.link_loop_next.vert.index == vb_i:
                                lf.normal_flip()
                            # Unfold lip UVs slightly toward adjacent skin face's UV interior so UV area > 0 & OOB == 0.
                            for d_uv in dst_uv_layers:
                                c_uv = uv_centers[d_uv.name]
                                outer_uv_by_v: dict[int, Vector] = {}
                                for lp in lf.loops:
                                    if lp.vert in seam_sub_verts:
                                        outer_uv_by_v[lp.vert.index] = Vector(lp[d_uv].uv)
                                for lp in lf.loops:
                                    if lp.vert in ext_vert_set:
                                        pv = parent_of_lip.get(lp.vert)
                                        base_uv = outer_uv_by_v.get(pv.index) if pv is not None else Vector(lp[d_uv].uv)
                                        if base_uv is not None:
                                            stepped = base_uv + (c_uv - base_uv) * 0.06
                                            lp[d_uv].uv = (
                                                min(max(stepped.x, 1e-4), 1.0 - 1e-4),
                                                min(max(stepped.y, 1e-4), 1.0 - 1e-4),
                                            )
                    lip_face_indices.add(lf.index)

                sub.normal_update()

        me = bpy.data.meshes.new(mesh_name)
        sub.to_mesh(me)
        me.update()

        if seam_indices:
            attr_s = me.attributes.new(name="part_seam_ring", type="BOOLEAN", domain="POINT")
            attr_s.data.foreach_set("value", [i in seam_indices for i in range(len(me.vertices))])
        if lip_parent_map:
            attr_p = me.attributes.new(name="part_lip_parent", type="INT", domain="POINT")
            attr_p.data.foreach_set("value", [lip_parent_map.get(i, -1) for i in range(len(me.vertices))])
        if lip_face_indices:
            attr_f = me.attributes.new(name="part_lip_face", type="BOOLEAN", domain="FACE")
            attr_f.data.foreach_set("value", [i in lip_face_indices for i in range(len(me.polygons))])
        return me
    finally:
        sub.free()


def _read_bool_attr(me: bpy.types.Mesh, name: str, domain: str, count: int) -> list[bool] | None:
    attr = me.attributes.get(name)
    if attr is None or attr.domain != domain or attr.data_type != "BOOLEAN" or len(attr.data) != count:
        return None
    buf = [False] * count
    attr.data.foreach_get("value", buf)
    return [bool(v) for v in buf]


def _read_int_attr(me: bpy.types.Mesh, name: str, domain: str, count: int) -> list[int] | None:
    attr = me.attributes.get(name)
    if attr is None or attr.domain != domain or attr.data_type != "INT" or len(attr.data) != count:
        return None
    buf = [0] * count
    attr.data.foreach_get("value", buf)
    return [int(v) for v in buf]


def _lock_seams(
    obs: list[bpy.types.Object],
    seam_tol: float = 0.005,
    max_influences: int = 4,
) -> dict[str, object]:
    """Snap boundary seam-ring coordinates, weld outward CUSTOM_NORMALs, and lock 4-bone weights."""
    if len(obs) < 2:
        raise ValueError("lock_seams requires at least 2 mesh objects")

    arms: list[bpy.types.Object] = []
    seen_arms: set[int] = set()
    for ob in obs:
        arm = _find_armature(ob)
        if arm is not None and arm.as_pointer() not in seen_arms:
            seen_arms.add(arm.as_pointer())
            arms.append(arm)

    saved_poses = [(a.data, a.data.pose_position) for a in arms]
    clusters: list[list[tuple[int, int]]] = []

    try:
        for arm_data, _ in saved_poses:
            arm_data.pose_position = "REST"
        bpy.context.view_layer.update()

        # Make shared meshes single-user before writing per-slot seam vertices/normals/weights.
        for ob in obs:
            if ob.data.users > 1:
                ob.data = ob.data.copy()

        cand_per_ob: list[list[int]] = []
        lip_children_per_ob: list[dict[int, list[int]]] = []
        lip_faces_per_ob: list[list[bool]] = []

        for ob in obs:
            me = ob.data
            n_v = len(me.vertices)
            n_f = len(me.polygons)
            seam_flags = _read_bool_attr(me, "part_seam_ring", "POINT", n_v)
            lip_parents = _read_int_attr(me, "part_lip_parent", "POINT", n_v)
            lip_faces = _read_bool_attr(me, "part_lip_face", "FACE", n_f) or ([False] * n_f)
            lip_faces_per_ob.append(lip_faces)

            child_map: dict[int, list[int]] = defaultdict(list)
            lip_tip_set: set[int] = set()
            if lip_parents is not None:
                for vi, pv in enumerate(lip_parents):
                    if pv >= 0:
                        child_map[pv].append(vi)
                        lip_tip_set.add(vi)
            lip_children_per_ob.append(child_map)

            bm = bmesh.new()
            try:
                bm.from_mesh(me)
                boundary_vs = {v.index for v in bm.verts if v.is_boundary and v.index not in lip_tip_set}
            finally:
                bm.free()

            tagged_vs = {i for i, flg in enumerate(seam_flags) if flg} if seam_flags is not None else set()
            cands = sorted(tagged_vs | boundary_vs)
            cand_per_ob.append(cands)

        # Mutual nearest-neighbor matching across distinct objects within `seam_tol`.
        world_pts: list[dict[int, Vector]] = []
        kd_list: list[tuple[KDTree | None, list[int]]] = []
        for oi, ob in enumerate(obs):
            mw = ob.matrix_world
            cands = cand_per_ob[oi]
            pts = {vi: mw @ ob.data.vertices[vi].co for vi in cands}
            world_pts.append(pts)
            if cands:
                kd = KDTree(len(cands))
                for idx_c, vi in enumerate(cands):
                    kd.insert(pts[vi], idx_c)
                kd.balance()
                kd_list.append((kd, cands))
            else:
                kd_list.append((None, []))

        pair_edges: list[tuple[float, tuple[int, int], tuple[int, int]]] = []
        for i in range(len(obs)):
            kdi, cands_i = kd_list[i]
            if kdi is None:
                continue
            for j in range(i + 1, len(obs)):
                kdj, cands_j = kd_list[j]
                if kdj is None:
                    continue
                fwd: dict[int, tuple[int, float]] = {}
                for vi in cands_i:
                    _, idx_j, dist = kdj.find(world_pts[i][vi])
                    if dist <= seam_tol:
                        fwd[vi] = (cands_j[idx_j], float(dist))
                for vi, (vj, dist) in fwd.items():
                    _, idx_i, back_dist = kdi.find(world_pts[j][vj])
                    if back_dist <= seam_tol and cands_i[idx_i] == vi:
                        pair_edges.append((dist, (i, vi), (j, vj)))

        pair_edges.sort(key=lambda item: item[0])

        # Union-find keeping at most 1 vertex per object in each seam cluster.
        parent_uf: dict[tuple[int, int], tuple[int, int]] = {}
        comp_members: dict[tuple[int, int], set[tuple[int, int]]] = {}
        comp_objs: dict[tuple[int, int], set[int]] = {}

        def _find(node: tuple[int, int]) -> tuple[int, int]:
            if node not in parent_uf:
                parent_uf[node] = node
                comp_members[node] = {node}
                comp_objs[node] = {node[0]}
                return node
            while parent_uf[node] != node:
                parent_uf[node] = parent_uf[parent_uf[node]]
                node = parent_uf[node]
            return node

        max_gap_before = 0.0
        for dist, a, b in pair_edges:
            ra, rb = _find(a), _find(b)
            if ra == rb:
                max_gap_before = max(max_gap_before, dist)
                continue
            if comp_objs[ra] & comp_objs[rb]:
                continue
            parent_uf[rb] = ra
            comp_members[ra] |= comp_members[rb]
            comp_objs[ra] |= comp_objs[rb]
            max_gap_before = max(max_gap_before, dist)

        roots = sorted({ _find(n) for n in parent_uf })
        clusters = [sorted(comp_members[r]) for r in roots if len(comp_members[r]) >= 2]

        if not clusters:
            return {
                "ok": True,
                "mode": "lock_seams",
                "objects": [o.name for o in obs],
                "seam_pairs_locked": 0,
                "max_seam_gap_before_m": 0.0,
                "max_seam_gap_after_m": 0.0,
                "max_posed_seam_gap_m": 0.0,
                "max_normal_angle_deg": 0.0,
                "max_weight_diff": 0.0,
                "custom_normals_locked": False,
                "warning": f"no matching boundary seam vertices found within seam_tol={seam_tol} m",
            }

        node_to_cid: dict[tuple[int, int], int] = {}
        touched_objs: set[int] = set()
        for cid, members in enumerate(clusters):
            for oi, vi in members:
                node_to_cid[(oi, vi)] = cid
                touched_objs.add(oi)

        # 1. Snap coordinates to shared world average (and carry attached lip children along).
        mw_inv_list = [ob.matrix_world.inverted() for ob in obs]
        for members in clusters:
            p_shared = sum((obs[oi].matrix_world @ obs[oi].data.vertices[vi].co for oi, vi in members), Vector((0.0, 0.0, 0.0))) / len(members)
            for oi, vi in members:
                me = obs[oi].data
                new_local = mw_inv_list[oi] @ p_shared
                delta = new_local - me.vertices[vi].co
                me.vertices[vi].co = new_local
                children = lip_children_per_ob[oi].get(vi, ())
                for child_vi in children:
                    me.vertices[child_vi].co += delta
                if me.shape_keys is not None and delta.length_squared > 0.0:
                    # The evaluated mesh reads the Key datablock. Move every relative shape with Basis.
                    for key in me.shape_keys.key_blocks:
                        key.data[vi].co += delta
                        for child_vi in children:
                            key.data[child_vi].co += delta

        for oi in touched_objs:
            obs[oi].data.update()

        # 2. Compute welded outward skin normal per cluster and lock per-corner CUSTOM_NORMALs.
        vert_adj_polys: list[dict[int, list[int]]] = []
        for oi in range(len(obs)):
            me = obs[oi].data
            lip_f = lip_faces_per_ob[oi]
            adj: dict[int, list[int]] = defaultdict(list)
            for poly in me.polygons:
                if lip_f[poly.index]:
                    continue
                for vi in poly.vertices:
                    if (oi, vi) in node_to_cid:
                        adj[vi].append(poly.index)
                        if not poly.use_smooth:
                            poly.use_smooth = True
            me.update()
            vert_adj_polys.append(adj)

        cluster_normals: list[Vector] = []
        m3_normal_to_world = [ob.matrix_world.to_3x3().inverted_safe().transposed() for ob in obs]
        for members in clusters:
            acc = Vector((0.0, 0.0, 0.0))
            for oi, vi in members:
                me = obs[oi].data
                n_mat = m3_normal_to_world[oi]
                for pi in vert_adj_polys[oi].get(vi, ()):
                    poly = me.polygons[pi]
                    wn = (n_mat @ poly.normal)
                    if wn.length > 1e-8:
                        acc += wn.normalized() * max(poly.area, 1e-8)
            if acc.length <= 1e-8:
                oi0, vi0 = members[0]
                acc = (m3_normal_to_world[oi0] @ obs[oi0].data.vertices[vi0].normal)
            cluster_normals.append(acc.normalized() if acc.length > 1e-8 else Vector((0.0, 1.0, 0.0)))

        for oi in touched_objs:
            ob = obs[oi]
            me = ob.data
            lip_f = lip_faces_per_ob[oi]
            m3_world_to_local = ob.matrix_world.to_3x3().transposed()
            loop_normals = [Vector(c.vector) for c in me.corner_normals]
            for poly in me.polygons:
                if lip_f[poly.index]:
                    continue
                for li in poly.loop_indices:
                    vi = me.loops[li].vertex_index
                    cid = node_to_cid.get((oi, vi))
                    if cid is not None:
                        ln = m3_world_to_local @ cluster_normals[cid]
                        if ln.length > 1e-8:
                            loop_normals[li] = ln.normalized()
            me.normals_split_custom_set(loop_normals)
            me.update()

        # 3. Synchronize normalized <=4 deform VertexGroup weights identically across seam clusters.
        primary_arm = arms[0] if arms else None
        if primary_arm is not None:
            deform_names = {b.name for b in primary_arm.data.bones if b.use_deform}
        else:
            deform_names = {
                vg.name for ob in obs for vg in ob.vertex_groups
                if not vg.name.startswith(("Hidden_", "part_"))
            }

        limit = max(1, int(max_influences))
        if deform_names:
            ob_vg_by_idx = [{vg.index: vg.name for vg in ob.vertex_groups if vg.name in deform_names} for ob in obs]
            cluster_weights: list[list[tuple[str, float]]] = []
            needed_group_names: set[str] = set()

            for members in clusters:
                sums: dict[str, float] = defaultdict(float)
                n_weighted = 0
                for oi, vi in members:
                    v = obs[oi].data.vertices[vi]
                    idx_map = ob_vg_by_idx[oi]
                    member_w = [(idx_map[g.group], float(g.weight)) for g in v.groups if g.group in idx_map and g.weight > 1e-5]
                    if member_w:
                        n_weighted += 1
                        for bname, w in member_w:
                            sums[bname] += w
                if n_weighted > 0:
                    averaged = [(bname, total_w / n_weighted) for bname, total_w in sums.items() if (total_w / n_weighted) >= 1e-4]
                    averaged.sort(key=lambda item: (-item[1], item[0]))
                    keep = averaged[:limit]
                    w_tot = sum(w for _, w in keep)
                    normed = [(bname, w / w_tot) for bname, w in keep] if w_tot > 0.0 else []
                else:
                    normed = []
                cluster_weights.append(normed)
                for bname, _ in normed:
                    needed_group_names.add(bname)

            for oi in touched_objs:
                ob = obs[oi]
                for bname in sorted(needed_group_names):
                    if bname not in ob.vertex_groups:
                        ob.vertex_groups.new(name=bname)

            ob_deform_vgs = [{vg.name: vg for vg in ob.vertex_groups if vg.name in deform_names} for ob in obs]
            for cid, members in enumerate(clusters):
                target_w = cluster_weights[cid]
                if not target_w:
                    continue
                target_names = {bname for bname, _ in target_w}
                for oi, vi in members:
                    vg_map = ob_deform_vgs[oi]
                    targets_v = [vi] + lip_children_per_ob[oi].get(vi, [])
                    for bname, vg in vg_map.items():
                        if bname not in target_names:
                            vg.remove(targets_v)
                    for bname, nw in target_w:
                        vg_map[bname].add(targets_v, nw, "REPLACE")

            if primary_arm is not None:
                for oi in touched_objs:
                    _clamp_and_normalize_deform_weights(obs[oi], primary_arm, max_influences=limit)

        # Measure post-lock rest gap, normal continuity, and weight parity.
        max_gap_after = 0.0
        max_norm_angle = 0.0
        max_weight_diff = 0.0

        ob_outer_loop_n: list[dict[int, Vector]] = []
        for oi in range(len(obs)):
            me = obs[oi].data
            lip_f = lip_faces_per_ob[oi]
            n_mat = m3_normal_to_world[oi]
            cn = me.corner_normals
            v_ln: dict[int, Vector] = {}
            for poly in me.polygons:
                if lip_f[poly.index]:
                    continue
                for li in poly.loop_indices:
                    vi = me.loops[li].vertex_index
                    if (oi, vi) in node_to_cid and vi not in v_ln:
                        wn = n_mat @ Vector(cn[li].vector)
                        if wn.length > 1e-8:
                            v_ln[vi] = wn.normalized()
            ob_outer_loop_n.append(v_ln)

        ob_vg_lookup = [{vg.index: vg.name for vg in ob.vertex_groups if vg.name in deform_names} for ob in obs]
        for members in clusters:
            pts_c = [obs[oi].matrix_world @ obs[oi].data.vertices[vi].co for oi, vi in members]
            norms_c = [ob_outer_loop_n[oi].get(vi) for oi, vi in members if vi in ob_outer_loop_n[oi]]
            weights_c = []
            for oi, vi in members:
                v = obs[oi].data.vertices[vi]
                imap = ob_vg_lookup[oi]
                weights_c.append({imap[g.group]: float(g.weight) for g in v.groups if g.group in imap and g.weight > 1e-6})

            for idx_a in range(len(members)):
                for idx_b in range(idx_a + 1, len(members)):
                    max_gap_after = max(max_gap_after, (pts_c[idx_a] - pts_c[idx_b]).length)
                    if idx_a < len(norms_c) and idx_b < len(norms_c):
                        dot_n = min(max(norms_c[idx_a].dot(norms_c[idx_b]), -1.0), 1.0)
                        max_norm_angle = max(max_norm_angle, math.degrees(math.acos(dot_n)))
                    wa, wb = weights_c[idx_a], weights_c[idx_b]
                    for bk in set(wa) | set(wb):
                        max_weight_diff = max(max_weight_diff, abs(wa.get(bk, 0.0) - wb.get(bk, 0.0)))

        custom_locked = all(obs[oi].data.has_custom_normals for oi in touched_objs)
    finally:
        for arm_data, prev_pos in saved_poses:
            arm_data.pose_position = prev_pos
        bpy.context.view_layer.update()

    # Evaluate true posed world-space seam gap under the active pose / depsgraph!
    max_posed_gap = 0.0
    if clusters:
        depsgraph = bpy.context.evaluated_depsgraph_get()
        eval_meshes: list[tuple[bpy.types.Object, bpy.types.Mesh]] = []
        try:
            for ob in obs:
                eob = ob.evaluated_get(depsgraph)
                eme = eob.to_mesh()
                eval_meshes.append((eob, eme))
            for members in clusters:
                p_list: list[Vector] = []
                for oi, vi in members:
                    eob, eme = eval_meshes[oi]
                    if eme is not None and vi < len(eme.vertices):
                        p_list.append(eob.matrix_world @ eme.vertices[vi].co)
                for ia in range(len(p_list)):
                    for ib in range(ia + 1, len(p_list)):
                        max_posed_gap = max(max_posed_gap, (p_list[ia] - p_list[ib]).length)
        finally:
            for eob, _ in eval_meshes:
                eob.to_mesh_clear()

    return {
        "ok": True,
        "mode": "lock_seams",
        "objects": [o.name for o in obs],
        "seam_pairs_locked": len(clusters),
        "max_seam_gap_before_m": bx.r(max_gap_before, 6),
        "max_seam_gap_after_m": bx.r(max_gap_after, 6),
        "max_posed_seam_gap_m": bx.r(max_posed_gap, 6),
        "max_normal_angle_deg": bx.r(max_norm_angle, 4),
        "max_weight_diff": bx.r(max_weight_diff, 6),
        "custom_normals_locked": bool(custom_locked),
    }


def _split_character(
    src_ob: bpy.types.Object,
    slot_names: list[str],
    split_by: str,
    neck_z: float | None,
    waist_z: float | None,
    ankle_z: float | None,
    arm_x: float | None,
    wrist_x: float | None,
    lip: float,
    seam_tol: float,
    max_influences: int,
    asset_name: str,
    prefix: str,
    keep_source: bool,
) -> dict[str, object]:
    if not slot_names:
        raise ValueError("--slots must specify at least one slot name")

    arm = _find_armature(src_ob)
    prev_pose = arm.data.pose_position if arm is not None else None
    source_mats = _resolved_ob_materials(src_ob)
    src_vg_names = [vg.name for vg in src_ob.vertex_groups]
    deform_names = {b.name for b in arm.data.bones if b.use_deform} if arm is not None else set()

    try:
        if arm is not None:
            arm.data.pose_position = "REST"
            bpy.context.view_layer.update()

        bm = bmesh.new()
        try:
            bm.from_mesh(src_ob.data)
            mw = src_ob.matrix_world.copy()
            bm.transform(mw)
            if mw.determinant() < 0.0:
                bmesh.ops.reverse_faces(bm, faces=bm.faces[:])
            bm.normal_update()
            if len(bm.faces) == 0:
                raise ValueError(f"{src_ob.name!r} contains no faces to split")

            lo, hi = _world_bounds_from_bm(bm)
            height = max(hi.z - lo.z, 1e-3)
            planes = _detect_humanoid_planes(lo, hi, arm, neck_z, waist_z, ankle_z, arm_x, wrist_x)

            slot_keys = [s.strip().lower() for s in slot_names]
            slot_face_map: dict[str, list[bmesh.types.BMFace]] = {k: [] for k in slot_keys}
            seam_edges: set[bmesh.types.BMEdge] = set()

            if split_by == "materials":
                mat_name_by_idx = {
                    i: _strip_known_prefix(m.name).lower()
                    for i, m in enumerate(source_mats)
                    if m is not None
                }
                for f in bm.faces:
                    mlow = mat_name_by_idx.get(f.material_index, "")
                    matched = next((sk for sk in slot_keys if sk == mlow or sk in mlow or mlow in sk), slot_keys[0])
                    slot_face_map[matched].append(f)

            elif split_by == "groups":
                dlayer = bm.verts.layers.deform.active
                if dlayer is None:
                    raise ValueError(f"{src_ob.name!r} has no vertex groups for --split-by groups")
                vg_idx_by_slot: dict[str, int] = {}
                low_vgs = {vg.name.lower(): vg.index for vg in src_ob.vertex_groups}
                for sk in slot_keys:
                    if sk in low_vgs:
                        vg_idx_by_slot[sk] = low_vgs[sk]
                if not vg_idx_by_slot:
                    raise ValueError(f"none of requested --slots {slot_keys} match vertex groups on {src_ob.name!r}")
                for f in bm.faces:
                    best_sk = slot_keys[0]
                    best_score = -1.0
                    for sk, gi in vg_idx_by_slot.items():
                        sc = sum(float(v[dlayer].get(gi, 0.0)) for v in f.verts)
                        if sc > best_score:
                            best_score = sc
                            best_sk = sk
                    slot_face_map[best_sk].append(f)

            else:
                # "auto" / "planes": extract accessory slots by material/non-deform vgroup first if present,
                # then partition anatomical humanoid slots via clean in-place bisect + flood-fill.
                unassigned: set[bmesh.types.BMFace] = set(bm.faces)
                accessory_keys = {"hair", "helmet", "cape", "belt", "pauldron_l", "pauldron_r", "pauldrons"}
                dlayer = bm.verts.layers.deform.active

                if split_by == "auto":
                    mat_low = {
                        i: _strip_known_prefix(m.name).lower()
                        for i, m in enumerate(source_mats)
                        if m is not None
                    }
                    non_deform_vgs = {
                        vg.name.lower(): vg.index
                        for vg in src_ob.vertex_groups
                        if vg.name not in deform_names
                    }
                    for sk in slot_keys:
                        if sk not in accessory_keys and sk in ("head", "torso", "arms", "hands", "legs", "feet",
                                                               "arm_l", "arm_r", "arms_l", "arms_r",
                                                               "hand_l", "hand_r", "hands_l", "hands_r",
                                                               "leg_l", "leg_r", "legs_l", "legs_r",
                                                               "foot_l", "foot_r", "feet_l", "feet_r"):
                            continue
                        hit_faces: list[bmesh.types.BMFace] = []
                        if sk in non_deform_vgs and dlayer is not None:
                            gi = non_deform_vgs[sk]
                            hit_faces = [f for f in unassigned if sum(1 for v in f.verts if v[dlayer].get(gi, 0.0) >= 0.5) >= len(f.verts) / 2]
                        elif any(sk == ml or sk in ml for ml in mat_low.values()):
                            match_idxs = {i for i, ml in mat_low.items() if sk == ml or sk in ml}
                            hit_faces = [f for f in unassigned if f.material_index in match_idxs]
                        if hit_faces:
                            slot_face_map[sk].extend(hit_faces)
                            unassigned.difference_update(hit_faces)

                nz = planes["neck_z"]
                wz = planes["waist_z"]
                az = planes["ankle_z"]
                ax = planes["arm_x"]
                wx = planes["wrist_x"]

                want_hands_comb = "hands" in slot_face_map
                want_hand_l = "hand_l" in slot_face_map or "hands_l" in slot_face_map
                want_hand_r = "hand_r" in slot_face_map or "hands_r" in slot_face_map
                want_any_hands = want_hands_comb or want_hand_l or want_hand_r

                want_arms_comb = "arms" in slot_face_map
                want_arm_l = "arm_l" in slot_face_map or "arms_l" in slot_face_map
                want_arm_r = "arm_r" in slot_face_map or "arms_r" in slot_face_map
                want_any_arms = want_arms_comb or want_arm_l or want_arm_r

                want_head = "head" in slot_face_map
                want_hair_plane = "hair" in slot_face_map and len(slot_face_map["hair"]) == 0
                want_torso = "torso" in slot_face_map or "chest" in slot_face_map
                torso_key = "torso" if "torso" in slot_face_map else ("chest" if "chest" in slot_face_map else slot_keys[0])

                want_legs_comb = "legs" in slot_face_map
                want_leg_l = "leg_l" in slot_face_map or "legs_l" in slot_face_map
                want_leg_r = "leg_r" in slot_face_map or "legs_r" in slot_face_map
                want_any_legs = want_legs_comb or want_leg_l or want_leg_r

                want_feet_comb = "feet" in slot_face_map
                want_foot_l = "foot_l" in slot_face_map or "feet_l" in slot_face_map
                want_foot_r = "foot_r" in slot_face_map or "feet_r" in slot_face_map
                want_any_feet = want_feet_comb or want_foot_l or want_foot_r

                # 1. Wrist cuts (X = +wx, X = -wx) on upper-limb region
                if want_any_hands:
                    upper_lat_l = [f for f in unassigned if f.calc_center_median().x > 0.0 and f.calc_center_median().z > az + 0.15 * height]
                    _bisect_faces_in_place(bm, upper_lat_l, Vector((wx, 0.0, 0.0)), Vector((1.0, 0.0, 0.0)), seam_edges)
                    unassigned = {f for f in bm.faces if f.is_valid and not any(f in lst for lst in slot_face_map.values())}

                    upper_lat_r = [f for f in unassigned if f.calc_center_median().x < 0.0 and f.calc_center_median().z > az + 0.15 * height]
                    _bisect_faces_in_place(bm, upper_lat_r, Vector((-wx, 0.0, 0.0)), Vector((-1.0, 0.0, 0.0)), seam_edges)
                    unassigned = {f for f in bm.faces if f.is_valid and not any(f in lst for lst in slot_face_map.values())}

                    seeds_hl = [f for f in unassigned if f.calc_center_median().x >= wx and f.calc_center_median().z > az + 0.15 * height]
                    seeds_hr = [f for f in unassigned if f.calc_center_median().x <= -wx and f.calc_center_median().z > az + 0.15 * height]
                    hl_faces = _flood_faces(seeds_hl, unassigned, seam_edges)
                    hr_faces = _flood_faces(seeds_hr, unassigned, seam_edges)
                    if want_hands_comb:
                        slot_face_map["hands"].extend(hl_faces | hr_faces)
                    else:
                        lk = "hand_l" if "hand_l" in slot_face_map else "hands_l"
                        rk = "hand_r" if "hand_r" in slot_face_map else "hands_r"
                        if lk in slot_face_map:
                            slot_face_map[lk].extend(hl_faces)
                        if rk in slot_face_map:
                            slot_face_map[rk].extend(hr_faces)
                    unassigned.difference_update(hl_faces | hr_faces)

                # 2. Shoulder / Arm cuts (X = +ax, X = -ax) restricted to shoulder height so legs are untouched
                if want_any_arms:
                    sh_l = [f for f in unassigned if f.calc_center_median().x > 0.0 and f.calc_center_median().z >= wz + 0.04 * height]
                    _bisect_faces_in_place(bm, sh_l, Vector((ax, 0.0, 0.0)), Vector((1.0, 0.0, 0.0)), seam_edges)
                    unassigned = {f for f in bm.faces if f.is_valid and not any(f in lst for lst in slot_face_map.values())}

                    sh_r = [f for f in unassigned if f.calc_center_median().x < 0.0 and f.calc_center_median().z >= wz + 0.04 * height]
                    _bisect_faces_in_place(bm, sh_r, Vector((-ax, 0.0, 0.0)), Vector((-1.0, 0.0, 0.0)), seam_edges)
                    unassigned = {f for f in bm.faces if f.is_valid and not any(f in lst for lst in slot_face_map.values())}

                    seeds_al = [f for f in unassigned if f.calc_center_median().x >= ax and f.calc_center_median().z >= wz + 0.04 * height]
                    seeds_ar = [f for f in unassigned if f.calc_center_median().x <= -ax and f.calc_center_median().z >= wz + 0.04 * height]
                    al_faces = _flood_faces(seeds_al, unassigned, seam_edges)
                    ar_faces = _flood_faces(seeds_ar, unassigned, seam_edges)
                    if want_arms_comb:
                        slot_face_map["arms"].extend(al_faces | ar_faces)
                    else:
                        lk = "arm_l" if "arm_l" in slot_face_map else "arms_l"
                        rk = "arm_r" if "arm_r" in slot_face_map else "arms_r"
                        if lk in slot_face_map:
                            slot_face_map[lk].extend(al_faces)
                        if rk in slot_face_map:
                            slot_face_map[rk].extend(ar_faces)
                    unassigned.difference_update(al_faces | ar_faces)

                # Optional geometric fallback for pauldron_l / pauldron_r if requested without vgroups/materials
                for pk, sign in (("pauldron_l", 1.0), ("pauldron_r", -1.0)):
                    if pk in slot_face_map and len(slot_face_map[pk]) == 0:
                        p_cand = [f for f in unassigned if sign * f.calc_center_median().x >= ax * 0.75 and f.calc_center_median().z >= nz - 0.10 * height]
                        if p_cand:
                            _bisect_faces_in_place(bm, p_cand, Vector((0.0, 0.0, nz - 0.08 * height)), Vector((0.0, 0.0, 1.0)), seam_edges)
                            unassigned = {f for f in bm.faces if f.is_valid and not any(f in lst for lst in slot_face_map.values())}
                            p_hits = [f for f in unassigned if sign * f.calc_center_median().x >= ax * 0.75 and f.calc_center_median().z >= nz - 0.08 * height]
                            slot_face_map[pk].extend(p_hits)
                            unassigned.difference_update(p_hits)

                # 3. Neck cut (Z = nz) restricted to central neck column so T-pose shoulders stay untouched
                if want_head or want_hair_plane:
                    neck_cand = [f for f in unassigned if abs(f.calc_center_median().x) <= ax * 1.25 and f.calc_center_median().z >= wz]
                    _bisect_faces_in_place(bm, neck_cand, Vector((0.0, 0.0, nz)), Vector((0.0, 0.0, 1.0)), seam_edges)
                    unassigned = {f for f in bm.faces if f.is_valid and not any(f in lst for lst in slot_face_map.values())}

                    head_seeds = [f for f in unassigned if f.calc_center_median().z >= nz and abs(f.calc_center_median().x) <= ax * 1.1]
                    head_region = _flood_faces(head_seeds, unassigned, seam_edges)
                    # Include detached head sub-meshes (eyes, teeth, brows) inside cranial region
                    for f in list(unassigned):
                        c = f.calc_center_median()
                        if c.z >= nz and abs(c.x) <= ax * 1.1:
                            head_region.add(f)
                    unassigned.difference_update(head_region)

                    if want_hair_plane and want_head:
                        hair_z = nz + 0.58 * max(hi.z - nz, 0.05)
                        _bisect_faces_in_place(bm, list(head_region), Vector((0.0, 0.0, hair_z)), Vector((0.0, 0.0, 1.0)), seam_edges)
                        # Re-collect valid faces above nz that were in head_region (none are in slot_face_map yet)
                        all_claimed = {f for lst in slot_face_map.values() for f in lst if f.is_valid}
                        unassigned = {f for f in unassigned if f.is_valid}
                        new_head_pool = [f for f in bm.faces if f.is_valid and f not in all_claimed and f not in unassigned]
                        for f in new_head_pool:
                            if f.calc_center_median().z >= hair_z:
                                slot_face_map["hair"].append(f)
                            else:
                                slot_face_map["head"].append(f)
                    elif want_hair_plane:
                        slot_face_map["hair"].extend(head_region)
                    else:
                        slot_face_map["head"].extend(head_region)

                # 4. Waist cut (Z = wz) on central trunk so any low-hanging sleeves stay attached to Torso
                if want_torso and (want_any_legs or want_any_feet):
                    trunk_cand = [f for f in unassigned if abs(f.calc_center_median().x) <= ax * 1.35]
                    _bisect_faces_in_place(bm, trunk_cand, Vector((0.0, 0.0, wz)), Vector((0.0, 0.0, 1.0)), seam_edges)
                    all_claimed = {f for lst in slot_face_map.values() for f in lst if f.is_valid}
                    unassigned = {f for f in bm.faces if f.is_valid and f not in all_claimed}

                    torso_seeds = [f for f in unassigned if f.calc_center_median().z >= wz and abs(f.calc_center_median().x) <= ax * 1.2]
                    torso_faces = _flood_faces(torso_seeds, unassigned, seam_edges)
                    for f in list(unassigned):
                        if f.calc_center_median().z >= wz + 0.08 * height:
                            torso_faces.add(f)
                    slot_face_map[torso_key].extend(torso_faces)
                    unassigned.difference_update(torso_faces)
                elif want_torso and not (want_any_legs or want_any_feet):
                    slot_face_map[torso_key].extend(unassigned)
                    unassigned.clear()

                # 5. Ankle cut (Z = az) on lower body into Legs + Feet
                if unassigned:
                    if want_any_legs and want_any_feet:
                        _bisect_faces_in_place(bm, list(unassigned), Vector((0.0, 0.0, az)), Vector((0.0, 0.0, 1.0)), seam_edges)
                        all_claimed = {f for lst in slot_face_map.values() for f in lst if f.is_valid}
                        unassigned = {f for f in bm.faces if f.is_valid and f not in all_claimed}
                        for f in list(unassigned):
                            c = f.calc_center_median()
                            if c.z < az:
                                if want_feet_comb:
                                    slot_face_map["feet"].append(f)
                                else:
                                    fk = ("foot_l" if "foot_l" in slot_face_map else "feet_l") if c.x >= 0.0 else ("foot_r" if "foot_r" in slot_face_map else "feet_r")
                                    slot_face_map.get(fk, slot_face_map[slot_keys[-1]]).append(f)
                            else:
                                if want_legs_comb:
                                    slot_face_map["legs"].append(f)
                                else:
                                    lk = ("leg_l" if "leg_l" in slot_face_map else "legs_l") if c.x >= 0.0 else ("leg_r" if "leg_r" in slot_face_map else "legs_r")
                                    slot_face_map.get(lk, slot_face_map[slot_keys[-1]]).append(f)
                        unassigned.clear()
                    elif want_any_legs:
                        if want_legs_comb:
                            slot_face_map["legs"].extend(unassigned)
                        else:
                            for f in unassigned:
                                lk = ("leg_l" if "leg_l" in slot_face_map else "legs_l") if f.calc_center_median().x >= 0.0 else ("leg_r" if "leg_r" in slot_face_map else "legs_r")
                                slot_face_map[lk].append(f)
                        unassigned.clear()
                    elif want_any_feet:
                        slot_face_map["feet"].extend(unassigned)
                        unassigned.clear()
                    else:
                        slot_face_map[slot_keys[0]].extend(unassigned)
                        unassigned.clear()

            # Triangulate any >4-vertex polygons created by bisecting quads diagonally, keeping slot membership!
            face_to_slot: dict[bmesh.types.BMFace, str] = {}
            for sk, flist in slot_face_map.items():
                for f in flist:
                    if f.is_valid:
                        face_to_slot[f] = sk

            for sk in slot_keys:
                ngons = [f for f, owner in list(face_to_slot.items()) if owner == sk and f.is_valid and len(f.verts) > 4]
                if ngons:
                    ret_tri = bmesh.ops.triangulate(bm, faces=ngons)
                    for nf in ret_tri.get("faces", ()):
                        if nf.is_valid:
                            face_to_slot[nf] = sk

            slot_face_map = {sk: [] for sk in slot_keys}
            for f in bm.faces:
                owner = face_to_slot.get(f, slot_keys[0])
                slot_face_map[owner].append(f)

            empty_slots = [sk for sk, flist in slot_face_map.items() if len(flist) == 0]
            if empty_slots:
                raise ValueError(
                    f"slot(s) {empty_slots} received 0 faces on {src_ob.name!r} "
                    f"(bounds z=[{lo.z:.3f}, {hi.z:.3f}], x=[{lo.x:.3f}, {hi.x:.3f}], planes={planes})"
                )

            # Identify exact inter-slot boundary seam vertices across the partitioned BMesh.
            true_seam_verts: set[bmesh.types.BMVert] = set()
            for e in bm.edges:
                owners = {face_to_slot[f] for f in e.link_faces if f in face_to_slot}
                if len(owners) >= 2:
                    true_seam_verts.add(e.verts[0])
                    true_seam_verts.add(e.verts[1])

            destinations = [f"{prefix}{asset_name}_{_format_slot_suffix(sk)}" for sk in slot_keys]
            if len(set(destinations)) != len(destinations) or src_ob.name in destinations:
                raise ValueError("source and character slot output names must be distinct")
            for dst in destinations:
                bx.owned_object(dst, "MESH", "part_split_owner", "part_split")
            created_objs: list[bpy.types.Object] = []
            slot_summary: dict[str, dict[str, object]] = {}

            for sk in slot_keys:
                disp = _format_slot_suffix(sk)
                part_name = f"{prefix}{asset_name}_{disp}"
                me_part = _extract_submesh_from_faces(
                    bm,
                    slot_face_map[sk],
                    true_seam_verts,
                    part_name,
                    lip=max(float(lip), 0.0),
                )
                part_ob = _create_or_replace_mesh_obj(part_name, me_part, ref_ob=src_ob)
                for vg_name in src_vg_names:
                    if vg_name not in part_ob.vertex_groups:
                        part_ob.vertex_groups.new(name=vg_name)
                _copy_armature_binding(part_ob, src_ob, arm)
                _compact_materials(part_ob, source_mats)
                _ensure_uvs(part_ob)
                _clamp_and_normalize_deform_weights(part_ob, arm, max_influences=max_influences)
                created_objs.append(part_ob)
                slot_summary[part_ob.name] = {
                    "slot": sk,
                    "verts": len(part_ob.data.vertices),
                    "faces": len(part_ob.data.polygons),
                    "tris": bx.mesh_tris(part_ob, evaluated=False),
                }
        finally:
            bm.free()

        if keep_source:
            src_ob.hide_set(True)
            src_ob.hide_render = True
        elif src_ob not in created_objs:
            old_me = src_ob.data
            bpy.data.objects.remove(src_ob, do_unlink=True)
            if old_me is not None and old_me.users == 0:
                bpy.data.meshes.remove(old_me)

        seam_res = (
            _lock_seams(created_objs, seam_tol=max(seam_tol, 1e-4), max_influences=max_influences)
            if len(created_objs) >= 2
            else {"seam_pairs_locked": 0, "max_posed_seam_gap_m": 0.0, "custom_normals_locked": False}
        )
        return {
            "ok": True,
            "mode": "character",
            "armature": arm.name if arm is not None else None,
            "parts": [o.name for o in created_objs],
            "part_objects": created_objs,
            "planes": {k: bx.r(v, 4) for k, v in planes.items()},
            "lip_m": bx.r(max(float(lip), 0.0), 5),
            "slots": slot_summary,
            "seam_locking": {
                k: v for k, v in seam_res.items()
                if k not in ("ok", "mode", "objects")
            },
        }
    finally:
        if arm is not None and prev_pose is not None:
            arm.data.pose_position = prev_pose
            bpy.context.view_layer.update()
            # Re-measure posed seam gap if an active pose was restored!


def _mesh_islands(bm: bmesh.types.BMesh) -> list[list[bmesh.types.BMFace]]:
    visited: set[bmesh.types.BMFace] = set()
    islands: list[list[bmesh.types.BMFace]] = []
    for f in bm.faces:
        if f in visited:
            continue
        comp: list[bmesh.types.BMFace] = []
        q: deque[bmesh.types.BMFace] = deque([f])
        visited.add(f)
        while q:
            cur = q.popleft()
            comp.append(cur)
            for v in cur.verts:
                for nf in v.link_faces:
                    if nf not in visited:
                        visited.add(nf)
                        q.append(nf)
        islands.append(comp)
    return islands


def _classify_weapon_islands(
    islands: list[list[bmesh.types.BMFace]],
    weapon_type: str,
    explicit_parts: list[str],
) -> dict[str, list[bmesh.types.BMFace]]:
    """Assign disconnected islands of a single weapon mesh into canonical melee/ranged roles."""
    all_verts = [v.co for isl in islands for f in isl for v in f.verts]
    lo = Vector((min(p.x for p in all_verts), min(p.y for p in all_verts), min(p.z for p in all_verts)))
    hi = Vector((max(p.x for p in all_verts), max(p.y for p in all_verts), max(p.z for p in all_verts)))
    spans = hi - lo
    # Principal axis: longest extent (usually Z=2 for vertical swords, Y=1 for horizontal rifles)
    ax_idx = int(np.argmax([spans.x, spans.y, spans.z]))
    s_min, s_max = lo[ax_idx], hi[ax_idx]
    total_len = max(s_max - s_min, 1e-4)

    infos = []
    for isl in islands:
        pts = [v.co for f in isl for v in f.verts]
        ilo = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
        ihi = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
        cen = (ilo + ihi) * 0.5
        isp = ihi - ilo
        transverse = max(isp[(ax_idx + 1) % 3], isp[(ax_idx + 2) % 3])
        area = sum(f.calc_area() for f in isl)
        infos.append({
            "faces": isl,
            "lo": ilo,
            "hi": ihi,
            "cen": cen,
            "s_lo": (ilo[ax_idx] - s_min) / total_len,
            "s_hi": (ihi[ax_idx] - s_min) / total_len,
            "s_cen": (cen[ax_idx] - s_min) / total_len,
            "s_len": isp[ax_idx] / total_len,
            "trans": transverse,
            "area": area,
        })

    infos.sort(key=lambda d: d["s_cen"])
    if explicit_parts:
        grouped: dict[str, list[bmesh.types.BMFace]] = {_format_slot_suffix(p): [] for p in explicit_parts}
        p_keys = list(grouped.keys())
        for idx, info in enumerate(infos):
            target_k = p_keys[min(idx, len(p_keys) - 1)]
            grouped[target_k].extend(info["faces"])
        return {k: v for k, v in grouped.items() if v}

    is_ranged = weapon_type == "ranged"
    grouped = defaultdict(list)

    if is_ranged:
        # Ranged weapon heuristic along barrel axis
        barrel_cand = max(infos, key=lambda d: d["s_hi"])
        for info in infos:
            if info is barrel_cand and len(infos) >= 2:
                grouped["Barrel"].extend(info["faces"])
            elif info["cen"].z > lo.z + 0.72 * max(spans.z, 1e-4) and info["s_len"] < 0.55:
                grouped["Scope"].extend(info["faces"])
            elif info["s_cen"] < 0.22 and len(infos) >= 4:
                grouped["Stock"].extend(info["faces"])
            elif info["lo"].z < lo.z + 0.25 * max(spans.z, 1e-4) and info["s_cen"] > 0.35:
                grouped["Magazine"].extend(info["faces"])
            elif info["lo"].z < lo.z + 0.25 * max(spans.z, 1e-4) and info["s_cen"] <= 0.35:
                grouped["Grip"].extend(info["faces"])
            else:
                grouped["Receiver"].extend(info["faces"])
        return dict(grouped)

    # Melee sword / polearm heuristic along hilt -> blade axis
    total_area = max(sum(d["area"] for d in infos), 1e-8)
    blade_cand = max(infos, key=lambda d: (d["s_hi"] * 0.7 + d["s_len"] * 0.3))
    remaining = [d for d in infos if d is not blade_cand]
    grouped["Blade"].extend(blade_cand["faces"])

    if not remaining:
        return dict(grouped)

    # Guard = widest transverse island in lower/mid hilt zone
    hilt_cands = [d for d in remaining if d["s_cen"] <= 0.58] or remaining
    guard_cand = max(hilt_cands, key=lambda d: d["trans"]) if len(remaining) >= 2 else None
    if guard_cand is not None:
        grouped["Guard"].extend(guard_cand["faces"])
        remaining = [d for d in remaining if d is not guard_cand]

    if remaining:
        pommel_cand = min(remaining, key=lambda d: d["s_lo"])
        if len(remaining) >= 2 and pommel_cand["s_cen"] < (guard_cand["s_cen"] if guard_cand else 0.35):
            grouped["Pommel"].extend(pommel_cand["faces"])
            remaining = [d for d in remaining if d is not pommel_cand]

    for d in remaining:
        if d["area"] < 0.035 * total_area and len(infos) >= 5:
            grouped["Gem"].extend(d["faces"])
        else:
            grouped["Grip"].extend(d["faces"])

    return dict(grouped)


def _bisect_solid_weapon(
    bm: bmesh.types.BMesh,
    weapon_type: str,
    explicit_parts: list[str],
) -> dict[str, list[bmesh.types.BMFace]]:
    """Bisect a single welded 1-material weapon mesh along its principal axis into clean sub-parts."""
    lo, hi = _world_bounds_from_bm(bm)
    spans = hi - lo
    ax_idx = int(np.argmax([spans.x, spans.y, spans.z]))
    axis_no = Vector((1.0 if ax_idx == 0 else 0.0, 1.0 if ax_idx == 1 else 0.0, 1.0 if ax_idx == 2 else 0.0))
    s_min, s_max = lo[ax_idx], hi[ax_idx]
    length = max(s_max - s_min, 1e-4)

    roles = (
        [_format_slot_suffix(p) for p in explicit_parts]
        if explicit_parts
        else (["Stock", "Receiver", "Barrel"] if weapon_type == "ranged" else ["Pommel", "Grip", "Guard", "Blade"])
    )
    if len(roles) == 1:
        return {roles[0]: list(bm.faces)}

    if not explicit_parts and weapon_type != "ranged" and len(roles) == 4:
        # Detect crossguard width peak in [0.15, 0.45] of length when present, else clean sword stations.
        bins = 40
        widths = [0.0] * bins
        t1, t2 = (ax_idx + 1) % 3, (ax_idx + 2) % 3
        bin_pts: list[list[Vector]] = [[] for _ in range(bins)]
        for v in bm.verts:
            u = min(max(int(((v.co[ax_idx] - s_min) / length) * bins), 0), bins - 1)
            bin_pts[u].append(v.co)
        for bi, pts in enumerate(bin_pts):
            if pts:
                w1 = max(p[t1] for p in pts) - min(p[t1] for p in pts)
                w2 = max(p[t2] for p in pts) - min(p[t2] for p in pts)
                widths[bi] = max(w1, w2)
        guard_window = range(int(bins * 0.16), int(bins * 0.46))
        peak_b = max(guard_window, key=lambda b: widths[b])
        med_w = float(np.median([w for w in widths if w > 0] or [1.0]))
        if widths[peak_b] > med_w * 1.25:
            g_center = (peak_b + 0.5) / bins
            cuts_norm = [max(0.08, g_center * 0.36), max(0.14, g_center - 0.045), min(0.55, g_center + 0.045)]
        else:
            cuts_norm = [0.09, 0.27, 0.34]
    else:
        cuts_norm = [(i + 1) / len(roles) for i in range(len(roles) - 1)]

    seam_Dummy: set[bmesh.types.BMEdge] = set()
    cut_coords = [s_min + f * length for f in cuts_norm]
    for s_val in cut_coords:
        p_co = Vector((0.0, 0.0, 0.0))
        p_co[ax_idx] = s_val
        _bisect_faces_in_place(bm, bm.faces[:], p_co, axis_no, seam_Dummy)

    ngons = [f for f in bm.faces if len(f.verts) > 4]
    if ngons:
        bmesh.ops.triangulate(bm, faces=ngons)

    out: dict[str, list[bmesh.types.BMFace]] = {r: [] for r in roles}
    for f in bm.faces:
        s_val = f.calc_center_median()[ax_idx]
        idx_r = sum(1 for c in cut_coords if s_val >= c)
        out[roles[min(idx_r, len(roles) - 1)]].append(f)
    return {k: v for k, v in out.items() if v}


def _world_bbox_of_obj(ob: bpy.types.Object) -> tuple[Vector, Vector]:
    mw = ob.matrix_world
    if ob.type == "MESH" and len(ob.data.vertices) > 0:
        pts = [mw @ v.co for v in ob.data.vertices]
    else:
        pts = [mw @ Vector(c) for c in ob.bound_box]
    if not pts:
        z = Vector((0.0, 0.0, 0.0))
        return z, z.copy()
    return (
        Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts))),
        Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts))),
    )


def _bake_rot_scale_and_set_origin(ob: bpy.types.Object, target_origin_world: Vector) -> None:
    """Apply world rotation/scale cleanly into `ob.data` (including shape keys) and move origin to `target_origin_world`."""
    if ob.type != "MESH" or len(ob.data.vertices) == 0:
        return
    if ob.data.users > 1:
        ob.data = ob.data.copy()
    mw = ob.matrix_world.copy()
    children = [(c, c.matrix_world.copy()) for c in ob.children]
    mesh_xform = Matrix.Translation(-target_origin_world) @ mw
    bx.transform_mesh_data(ob.data, mesh_xform)
    if mesh_xform.determinant() < 0.0:
        ob.data.flip_normals()
    ob.data.update()

    if ob.parent is not None:
        eff_parent = ob.parent.matrix_world
        ob.matrix_parent_inverse = eff_parent.inverted()
        ob.matrix_basis = Matrix.Translation(target_origin_world)
    else:
        ob.matrix_world = Matrix.Translation(target_origin_world)

    bpy.context.view_layer.update()
    for ch, ch_mw in children:
        ch.matrix_parent_inverse = ob.matrix_world.inverted()
        ch.matrix_world = ch_mw


def _role_of_part(name: str) -> str:
    low = _strip_known_prefix(name).lower()
    tokens = [t for t in low.split("_") if t]
    for tok in reversed(tokens):
        if tok in WEAPON_ROLE_ALIASES:
            return WEAPON_ROLE_ALIASES[tok]
    for k, canonical in WEAPON_ROLE_ALIASES.items():
        if k in low:
            return canonical
    return tokens[-1].capitalize() if tokens else "Part"


def _compute_part_socket_pivots(parts: list[bpy.types.Object]) -> dict[str, Vector]:
    """Compute logical mating-junction world coordinates for weapon/prop parts."""
    bboxes = {ob.name: _world_bbox_of_obj(ob) for ob in parts}
    all_lo = Vector((
        min(b[0].x for b in bboxes.values()),
        min(b[0].y for b in bboxes.values()),
        min(b[0].z for b in bboxes.values()),
    ))
    all_hi = Vector((
        max(b[1].x for b in bboxes.values()),
        max(b[1].y for b in bboxes.values()),
        max(b[1].z for b in bboxes.values()),
    ))
    spans = all_hi - all_lo
    ax_idx = int(np.argmax([spans.x, spans.y, spans.z]))

    pivots: dict[str, Vector] = {}
    for ob in parts:
        lo, hi = bboxes[ob.name]
        mid = (lo + hi) * 0.5
        role = _role_of_part(ob.name)
        p = mid.copy()
        if role in ("Blade", "Barrel"):
            p[ax_idx] = lo[ax_idx]  # base tang / breech where blade/barrel seats into guard/receiver
        elif role == "Guard":
            p[ax_idx] = lo[ax_idx]  # bottom of guard seating onto grip
        elif role in ("Pommel", "Stock"):
            p[ax_idx] = hi[ax_idx]  # top/front neck seating onto grip/receiver
        elif role == "Scope":
            p.z = lo.z  # rail mount base
        elif role == "Magazine":
            p.z = hi.z  # magwell feed top
        pivots[ob.name] = p
    return pivots


def _create_socket_empty(
    name: str,
    world_loc: Vector,
    parent_ob: bpy.types.Object | None,
    display_size: float,
    bone_name: str | None = None,
) -> bpy.types.Object:
    existing = bpy.data.objects.get(name)
    if existing is not None and existing.type == "EMPTY":
        emp = existing
    else:
        if existing is not None:
            name = f"{name}_Socket"
        emp = bpy.data.objects.new(name, None)
    _link_to_same_collections(emp, parent_ob)
    emp.empty_display_type = "PLAIN_AXES"
    emp.empty_display_size = max(float(display_size), 0.015)
    emp.parent = None
    emp.matrix_parent_inverse.identity()
    emp.matrix_world = Matrix.Translation(world_loc)
    emp.scale = (1.0, 1.0, 1.0)
    if parent_ob is not None:
        if bone_name and parent_ob.type == "ARMATURE" and bone_name in parent_ob.pose.bones:
            pb = parent_ob.pose.bones[bone_name]
            bone_tail_mat = parent_ob.matrix_world @ Matrix.Translation(pb.bone.tail_local - pb.bone.head_local) @ pb.bone.matrix_local
            emp.parent = parent_ob
            emp.parent_type = "BONE"
            emp.parent_bone = bone_name
            emp.matrix_parent_inverse = bone_tail_mat.inverted()
            emp.matrix_world = Matrix.Translation(world_loc)
        else:
            emp.parent = parent_ob
            emp.parent_type = "OBJECT"
            emp.matrix_parent_inverse = parent_ob.matrix_world.inverted()
            emp.matrix_world = Matrix.Translation(world_loc)
    emp["socket_generated"] = True
    return emp


def _build_sockets(
    mode: str,
    parts: list[bpy.types.Object],
    requested_sockets: list[str] | None,
    weapon_type: str = "auto",
) -> dict[str, list[float]]:
    """Create standardized `SOCKET_*` Empty hierarchy on weapon, character, or prop assemblies."""
    if not parts:
        return {}
    bboxes = {ob.name: _world_bbox_of_obj(ob) for ob in parts}
    all_lo = Vector((min(b[0].x for b in bboxes.values()), min(b[0].y for b in bboxes.values()), min(b[0].z for b in bboxes.values())))
    all_hi = Vector((max(b[1].x for b in bboxes.values()), max(b[1].y for b in bboxes.values()), max(b[1].z for b in bboxes.values())))
    spans = all_hi - all_lo
    max_span = max(spans.x, spans.y, spans.z, 0.1)
    disp_sz = min(max(max_span * 0.06, 0.02), 0.12)
    ax_idx = int(np.argmax([spans.x, spans.y, spans.z]))

    req_set = {s for s in requested_sockets} if requested_sockets else None
    created: dict[str, list[float]] = {}

    if mode == "character":
        arm = _find_armature(parts[0])
        mid = (all_lo + all_hi) * 0.5
        specs: list[tuple[str, Vector, bpy.types.Object | None, str | None]] = []
        if arm is not None:
            amw = arm.matrix_world
            bmap = {b.name.lower(): b for b in arm.data.bones}
            def _bpos(cands: tuple[str, ...], fallback: Vector) -> tuple[Vector, str | None]:
                for c in cands:
                    if c in bmap:
                        b = bmap[c]
                        return amw @ ((b.head_local + b.tail_local) * 0.5), b.name
                return fallback, None

            loc_hr, bn_hr = _bpos(("hand.r", "def-hand.r", "hand_r"), Vector((all_lo.x * 0.85, mid.y, all_lo.z + 0.52 * spans.z)))
            loc_hl, bn_hl = _bpos(("hand.l", "def-hand.l", "hand_l"), Vector((all_hi.x * 0.85, mid.y, all_lo.z + 0.52 * spans.z)))
            loc_bk, bn_bk = _bpos(("spine.003", "def-spine.003", "chest", "spine.002"), Vector((mid.x, all_hi.y, all_lo.z + 0.72 * spans.z)))
            loc_bk = Vector((loc_bk.x, all_hi.y + 0.02, loc_bk.z))
            loc_hd, bn_hd = _bpos(("spine.006", "def-spine.006", "head"), Vector((mid.x, mid.y, all_hi.z)))
            loc_hd = Vector((loc_hd.x, loc_hd.y, all_hi.z))
            specs = [
                ("SOCKET_Hand_R", loc_hr, arm, bn_hr),
                ("SOCKET_Hand_L", loc_hl, arm, bn_hl),
                ("SOCKET_Back", loc_bk, arm, bn_bk),
                ("SOCKET_Head", loc_hd, arm, bn_hd),
            ]
        else:
            root_ob = parts[0]
            specs = [
                ("SOCKET_Hand_R", Vector((all_lo.x * 0.85, mid.y, all_lo.z + 0.52 * spans.z)), root_ob, None),
                ("SOCKET_Hand_L", Vector((all_hi.x * 0.85, mid.y, all_lo.z + 0.52 * spans.z)), root_ob, None),
                ("SOCKET_Back", Vector((mid.x, all_hi.y + 0.02, all_lo.z + 0.72 * spans.z)), root_ob, None),
                ("SOCKET_Head", Vector((mid.x, mid.y, all_hi.z)), root_ob, None),
            ]
        for sname, sloc, spar, sbone in specs:
            if req_set is None or sname in req_set:
                _create_socket_empty(sname, sloc, spar, disp_sz, bone_name=sbone)
                created[sname] = bx.r(tuple(sloc), 4)
        if req_set:
            for extra in sorted(req_set - set(created)):
                _create_socket_empty(extra, mid, arm or parts[0], disp_sz)
                created[extra] = bx.r(tuple(mid), 4)
        return created

    by_role: dict[str, bpy.types.Object] = {}
    for ob in parts:
        by_role.setdefault(_role_of_part(ob.name), ob)

    is_ranged = weapon_type == "ranged" or any(r in by_role for r in ("Receiver", "Barrel", "Scope", "Magazine"))
    root_part = by_role.get("Grip") or by_role.get("Receiver") or parts[0]
    r_lo, r_hi = bboxes[root_part.name]
    r_mid = (r_lo + r_hi) * 0.5

    if is_ranged and mode == "weapon":
        rec = by_role.get("Receiver", root_part)
        rec_lo, rec_hi = bboxes[rec.name]
        rec_mid = (rec_lo + rec_hi) * 0.5
        bar = by_role.get("Barrel", rec)
        bar_lo, bar_hi = bboxes[bar.name]
        muzzle = (bar_lo + bar_hi) * 0.5
        muzzle[ax_idx] = bar_hi[ax_idx]
        fore = (rec_lo + rec_hi) * 0.5
        fore[ax_idx] = rec_lo[ax_idx] + 0.75 * (rec_hi[ax_idx] - rec_lo[ax_idx])
        specs_w = [
            ("SOCKET_Hand_R", r_mid, root_part),
            ("SOCKET_Hand_L", fore, rec),
            ("SOCKET_Muzzle", muzzle, bar),
            ("SOCKET_VFX", muzzle, bar),
            ("SOCKET_Back", Vector((rec_hi.x, rec_mid.y, rec_mid.z)), rec),
        ]
        if "Scope" in by_role:
            sc_lo, sc_hi = bboxes[by_role["Scope"].name]
            specs_w.append(("SOCKET_Scope", Vector(((sc_lo.x + sc_hi.x) * 0.5, (sc_lo.y + sc_hi.y) * 0.5, sc_lo.z)), rec))
        if "Magazine" in by_role:
            mg_lo, mg_hi = bboxes[by_role["Magazine"].name]
            specs_w.append(("SOCKET_Magazine", Vector(((mg_lo.x + mg_hi.x) * 0.5, (mg_lo.y + mg_hi.y) * 0.5, mg_hi.z)), rec))
    elif mode == "weapon":
        guard_ob = by_role.get("Guard", root_part)
        blade_ob = by_role.get("Blade", parts[-1])
        pommel_ob = by_role.get("Pommel", root_part)
        g_lo, g_hi = bboxes[guard_ob.name]
        b_lo, b_hi = bboxes[blade_ob.name]
        p_lo, p_hi = bboxes[pommel_ob.name]

        hand_l = r_mid.copy()
        hand_l[ax_idx] = r_lo[ax_idx] + 0.28 * (r_hi[ax_idx] - r_lo[ax_idx])
        s_guard = (g_lo + g_hi) * 0.5
        s_guard[ax_idx] = g_lo[ax_idx]
        s_blade = (b_lo + b_hi) * 0.5
        s_blade[ax_idx] = b_lo[ax_idx]
        s_pommel = (p_lo + p_hi) * 0.5
        s_pommel[ax_idx] = p_hi[ax_idx]
        s_vfx = (b_lo + b_hi) * 0.5
        s_vfx[ax_idx] = b_lo[ax_idx] + 0.85 * (b_hi[ax_idx] - b_lo[ax_idx])
        s_back = (g_lo + g_hi) * 0.5

        specs_w = [
            ("SOCKET_Hand_R", r_mid, root_part),
            ("SOCKET_Hand_L", hand_l, root_part),
            ("SOCKET_Guard", s_guard, root_part),
            ("SOCKET_Blade", s_blade, guard_ob),
            ("SOCKET_Pommel", s_pommel, root_part),
            ("SOCKET_VFX", s_vfx, blade_ob),
            ("SOCKET_Back", s_back, guard_ob),
        ]
    else:
        mid = (all_lo + all_hi) * 0.5
        specs_w = [
            ("SOCKET_Hand_R", r_mid, root_part),
            ("SOCKET_VFX", Vector((mid.x, mid.y, all_hi.z)), parts[-1]),
        ]

    for sname, sloc, spar in specs_w:
        if req_set is None or sname in req_set:
            _create_socket_empty(sname, sloc, spar, disp_sz)
            created[sname] = bx.r(tuple(sloc), 4)
    if req_set:
        mid = (all_lo + all_hi) * 0.5
        for extra in sorted(req_set - set(created)):
            _create_socket_empty(extra, mid, root_part, disp_sz)
            created[extra] = bx.r(tuple(mid), 4)
    return created


def _attach_item(
    item_name: str,
    target_name: str | None,
    socket_name: str | None,
    bone_name: str | None,
    method: str = "constraint",
) -> dict[str, object]:
    """Attach `item_name` to `target_name` via `SOCKET_*` Empty and/or Armature pose bone."""
    item_ob = bpy.data.objects.get(item_name)
    if item_ob is None:
        raise KeyError(f"--attach object {item_name!r} not found")

    target_ob = bpy.data.objects.get(target_name) if target_name else None
    if target_name and target_ob is None:
        raise KeyError(f"--to target object {target_name!r} not found")

    sock_ob = bpy.data.objects.get(socket_name) if socket_name else None
    arm_ob: bpy.types.Object | None = None
    if target_ob is not None:
        arm_ob = target_ob if target_ob.type == "ARMATURE" else _find_armature(target_ob)

    # Determine destination world transform where `item_ob` (or its own child socket) snaps.
    dest_mw: Matrix
    constraint_target: bpy.types.Object
    subtarget = ""

    item_children_set = set(item_ob.children_recursive)
    sock_belongs_to_item = sock_ob is not None and sock_ob in item_children_set

    if bone_name:
        if arm_ob is None:
            raise ValueError(f"--bone {bone_name!r} requires --to to specify an ARMATURE or rigged MESH")
        if bone_name not in arm_ob.pose.bones:
            raise KeyError(f"bone {bone_name!r} not found on armature {arm_ob.name!r}")
        pb = arm_ob.pose.bones[bone_name]
        bone_mw = arm_ob.matrix_world @ pb.matrix
        if sock_ob is not None and not sock_belongs_to_item:
            dest_mw = sock_ob.matrix_world.copy()
        else:
            dest_mw = bone_mw.copy()
        constraint_target = arm_ob
        subtarget = bone_name
    elif sock_ob is not None and not sock_belongs_to_item:
        dest_mw = sock_ob.matrix_world.copy()
        constraint_target = sock_ob
    elif target_ob is not None:
        if socket_name and target_ob.type == "ARMATURE" and socket_name in target_ob.pose.bones:
            pb = target_ob.pose.bones[socket_name]
            dest_mw = target_ob.matrix_world @ pb.matrix
            constraint_target = target_ob
            subtarget = socket_name
        else:
            dest_mw = target_ob.matrix_world.copy()
            constraint_target = target_ob
    else:
        raise ValueError("--attach requires --to <target> and/or an existing target --socket <SOCKET_Name>")

    # Preserve `item_ob` clean unit scale while aligning its grip/socket (or origin) to `dest_mw`.
    loc_d, rot_d, _ = dest_mw.decompose()
    _, _, sca_i = item_ob.matrix_world.decompose()
    clean_dest = Matrix.LocRotScale(loc_d, rot_d, sca_i)

    if sock_belongs_to_item and sock_ob is not None:
        rel_sock = item_ob.matrix_world.inverted() @ sock_ob.matrix_world
        desired_item_mw = clean_dest @ rel_sock.inverted()
    else:
        desired_item_mw = clean_dest

    cname = f"ATTACH_{socket_name or bone_name or constraint_target.name}"
    if method == "parent":
        for con in [c for c in item_ob.constraints if c.name.startswith("ATTACH_")]:
            item_ob.constraints.remove(con)
        item_ob.parent = constraint_target
        if subtarget:
            pb = constraint_target.pose.bones[subtarget]
            b_tail_mat = (
                constraint_target.matrix_world
                @ Matrix.Translation(pb.bone.tail_local - pb.bone.head_local)
                @ pb.bone.matrix_local
            )
            item_ob.parent_type = "BONE"
            item_ob.parent_bone = subtarget
            item_ob.matrix_parent_inverse = b_tail_mat.inverted()
        else:
            item_ob.parent_type = "OBJECT"
            item_ob.matrix_parent_inverse = constraint_target.matrix_world.inverted()
        item_ob.matrix_world = desired_item_mw
    else:
        item_ob.parent = None
        item_ob.matrix_parent_inverse.identity()
        for con in [c for c in item_ob.constraints if c.name == cname]:
            item_ob.constraints.remove(con)
        item_ob.matrix_world = desired_item_mw
        bpy.context.view_layer.update()
        con = item_ob.constraints.new("CHILD_OF", name=cname)
        con.target = constraint_target
        if subtarget:
            con.subtarget = subtarget
            target_eval_mw = constraint_target.matrix_world @ constraint_target.pose.bones[subtarget].matrix
        else:
            target_eval_mw = constraint_target.matrix_world
        con.inverse_matrix = target_eval_mw.inverted()
        bpy.context.view_layer.update()

    return {
        "item": item_ob.name,
        "target": constraint_target.name,
        "subtarget": subtarget or None,
        "socket": sock_ob.name if sock_ob is not None else socket_name,
        "method": method,
        "world_location": bx.r(tuple(item_ob.matrix_world.translation), 4),
    }


def _place_cap_uvs_non_overlapping(
    bm: bmesh.types.BMesh,
    cap_faces: list[bmesh.types.BMFace],
    plane_no: Vector,
) -> None:
    """Planar-project `cap_faces` into a clean unoccupied sub-tile of [0, 1] across all UV layers."""
    if not cap_faces:
        return
    p_no = plane_no.normalized()
    ref = Vector((1.0, 0.0, 0.0)) if abs(p_no.x) < 0.9 else Vector((0.0, 1.0, 0.0))
    u_ax = p_no.cross(ref).normalized()
    v_ax = p_no.cross(u_ax).normalized()

    cap_verts = list({v for f in cap_faces for v in f.verts})
    us = [v.co.dot(u_ax) for v in cap_verts]
    vs = [v.co.dot(v_ax) for v in cap_verts]
    u0, u1 = min(us), max(us)
    v0, v1 = min(vs), max(vs)
    span = max(u1 - u0, v1 - v0, 1e-5)

    cap_set = set(cap_faces)
    uv_layers = list(bm.loops.layers.uv.values())
    if not uv_layers:
        uv_layers = [bm.loops.layers.uv.new("UVMap")]

    grid_n = 28
    for uv_lay in uv_layers:
        occ = np.zeros((grid_n, grid_n), dtype=np.int32)
        for f in bm.faces:
            if f in cap_set:
                continue
            pts = [lp[uv_lay].uv for lp in f.loops]
            if any(p.x < -0.5 or p.y < -0.5 for p in pts) or len(pts) < 3:
                continue
            xs = [p.x for p in pts]
            ys = [p.y for p in pts]
            x0 = max(0, int(math.floor(min(xs) * grid_n)) - 1)
            x1 = min(grid_n, int(math.ceil(max(xs) * grid_n)) + 1)
            y0 = max(0, int(math.floor(min(ys) * grid_n)) - 1)
            y1 = min(grid_n, int(math.ceil(max(ys) * grid_n)) + 1)
            if x0 >= x1 or y0 >= y1:
                continue
            # Test cell [gx/grid_n, (gx+1)/grid_n] expanded by half-cell safety margin against each fan triangle.
            cx, cy = np.meshgrid(
                (np.arange(x0, x1) + 0.5) / grid_n,
                (np.arange(y0, y1) + 0.5) / grid_n,
                indexing="ij",
            )
            half_h = 0.72 / grid_n
            hit = np.zeros(cx.shape, dtype=bool)
            for ti in range(1, len(pts) - 1):
                a, b, c = pts[0], pts[ti], pts[ti + 1]
                area2 = (b.x - a.x) * (c.y - a.y) - (b.y - a.y) * (c.x - a.x)
                sgn = 1.0 if area2 >= 0.0 else -1.0
                inside = np.ones(cx.shape, dtype=bool)
                for p0, p1 in ((a, b), (b, c), (c, a)):
                    edx = p1.x - p0.x
                    edy = p1.y - p0.y
                    elen = math.hypot(edx, edy)
                    if elen <= 1e-12:
                        continue
                    edge_val = sgn * (edx * (cy - p0.y) - edy * (cx - p0.x)) / elen
                    inside &= edge_val >= -half_h
                hit |= inside
            occ[x0:x1, y0:y1] += hit.astype(np.int32)

        empty = (occ[:-1, :-1] | occ[1:, :-1] | occ[:-1, 1:] | occ[1:, 1:]) == 0
        # Scan high V first, then low U (the original tie order).
        if empty.any():
            rev_y, cx_i = divmod(int(empty[:, ::-1].T.argmax()), grid_n - 1)
            cy_i = grid_n - 2 - rev_y
            pad = 0.004
            box_u0 = cx_i / grid_n + pad
            box_v0 = cy_i / grid_n + pad
            box_sz = (2.0 / grid_n) - 2.0 * pad
        else:
            rev_y, cx_i = divmod(int(occ[:, ::-1].T.argmin()), grid_n)
            cy_i = grid_n - 1 - rev_y
            pad = 0.003
            box_u0 = cx_i / grid_n + pad
            box_v0 = cy_i / grid_n + pad
            box_sz = max((1.0 / grid_n) - 2.0 * pad, 0.015)

        for f in cap_faces:
            for lp in f.loops:
                pu = (lp.vert.co.dot(u_ax) - u0) / span
                pv = (lp.vert.co.dot(v_ax) - v0) / span
                lp[uv_lay].uv = (
                    min(max(box_u0 + pu * box_sz, 1e-4), 1.0 - 1e-4),
                    min(max(box_v0 + pv * box_sz, 1e-4), 1.0 - 1e-4),
                )


def _publish_cut_pair(names, meshes, source, arm):
    """Install two prepared meshes, keeping old IDs, bindings and stacks until both installs succeed."""
    def restore(ob, mesh, overrides, parent, parent_type, parent_bone, inverse, basis, hidden, no_render):
        ob.data = mesh
        for slot, (link, mat) in zip(ob.material_slots, overrides):
            slot.link = link
            if link == "OBJECT":
                slot.material = mat
        ob.parent, ob.parent_type, ob.parent_bone = parent, parent_type, parent_bone
        ob.matrix_parent_inverse, ob.matrix_basis = inverse, basis
        ob.hide_set(hidden)
        ob.hide_render = no_render

    outputs, retired = [], []
    with ExitStack() as undo:
        for name, mesh in zip(names, meshes):
            ob = bx.owned_object(name, "MESH", "part_split_owner", "part_split")
            if ob is None:
                ob = bpy.data.objects.new(name, mesh)
                undo.callback(bpy.data.objects.remove, ob, do_unlink=True)
                ob["part_split_owner"] = "part_split"
            else:
                old = ob.data
                retired.append((ob, old, list(ob.modifiers), list(ob.constraints)))
                undo.callback(restore, ob, old, [(s.link, s.material) for s in ob.material_slots],
                              ob.parent, ob.parent_type, ob.parent_bone, ob.matrix_parent_inverse.copy(),
                              ob.matrix_basis.copy(), ob.hide_get(), ob.hide_render)
                ob.data = mesh
            for col in source.users_collection or [bpy.context.scene.collection]:
                if ob.name not in col.objects:
                    col.objects.link(ob)
                    undo.callback(col.objects.unlink, ob)
            for slot in ob.material_slots:
                slot.link = "DATA"
            ob.parent = None
            ob.parent_type = "OBJECT"
            ob.matrix_parent_inverse = ob.matrix_basis = Matrix.Identity(4)
            if arm:
                binding = ob.modifiers.new("Armature", "ARMATURE")
                undo.callback(ob.modifiers.remove, binding)
                _copy_armature_binding(ob, source, arm, modifier=binding)
            ob.hide_set(False)
            ob.hide_render = False
            outputs.append(ob)
        undo.pop_all()

    for ob, _, mods, constraints in retired:
        for mod in mods:
            ob.modifiers.remove(mod)
        for constraint in constraints:
            ob.constraints.remove(constraint)
        if arm:
            ob.modifiers[-1].name = "Armature"
    for old in {mesh for _, mesh, _, _ in retired}:
        _discard_unlinked_mesh(old)
    return outputs


def _split_dismember(
    src_ob: bpy.types.Object,
    plane_co: Vector | None,
    plane_no: Vector,
    cap_cut: bool,
    cap_material: str | None,
    part_name: str,
    kerf: float,
    region_radius: float | None,
    max_influences: int,
    asset_name: str,
    prefix: str,
    keep_source: bool,
) -> dict[str, object]:
    if plane_no.length < 1e-8:
        raise ValueError("--plane-no must be a non-zero vector")
    p_no = plane_no.normalized()
    suffix = _format_slot_suffix(part_name)
    names = (f"{prefix}{asset_name}_Stump", f"{prefix}{asset_name}_{suffix}")
    if names[0] == names[1] or src_ob.name in names:
        raise ValueError("the split source and both output names must be distinct")
    for dst in names:
        existing = bx.owned_object(dst, "MESH", "part_split_owner", "part_split")
        if existing is not None and not existing.is_editable:
            raise ValueError(f"split output {dst!r} is not editable")

    arm = _find_armature(src_ob)
    prev_pose = arm.data.pose_position if arm is not None else None
    source_mats = _resolved_ob_materials(src_ob) or [None]  # Reserve the exterior slot even on a bare mesh.
    src_vg_names = [vg.name for vg in src_ob.vertex_groups]
    active = bpy.context.view_layer.objects.active
    selected = list(bpy.context.selected_objects)
    previous_mode = active.mode if active else "OBJECT"

    try:
        bx.object_mode()
        if arm is not None:
            arm.data.pose_position = "REST"
            bpy.context.view_layer.update()

        bm_base = bmesh.new()
        try:
            bm_base.from_mesh(src_ob.data)
            mw = src_ob.matrix_world.copy()
            bm_base.transform(mw)
            if mw.determinant() < 0.0:
                bmesh.ops.reverse_faces(bm_base, faces=bm_base.faces[:])
            bm_base.normal_update()
            lo, hi = _world_bounds_from_bm(bm_base)
            p_co = plane_co if plane_co is not None else (lo + hi) * 0.5
        finally:
            bm_base.free()

        half_kerf = max(float(kerf), 0.0) * 0.5

        @contextmanager
        def cut_half(keep_outer: bool, suffix: str):
            bm = bmesh.new()
            try:
                bm.from_mesh(src_ob.data)
                mw = src_ob.matrix_world.copy()
                bm.transform(mw)
                if mw.determinant() < 0.0:
                    bmesh.ops.reverse_faces(bm, faces=bm.faces[:])
                bm.normal_update()
                shift_co = p_co + (p_no * half_kerf if keep_outer else -p_no * half_kerf)

                if region_radius is not None and region_radius > 0.0:
                    near_faces = [f for f in bm.faces if (f.calc_center_median() - p_co).length <= region_radius]
                    target_set = _flood_faces(near_faces, set(bm.faces), set())
                    untouched = set(bm.faces) - target_set
                    if keep_outer:
                        if untouched:
                            bmesh.ops.delete(bm, geom=list(untouched), context="FACES")
                        geom = bm.verts[:] + bm.edges[:] + bm.faces[:]
                        ret = bmesh.ops.bisect_plane(
                            bm, geom=geom, dist=1e-5, plane_co=shift_co, plane_no=p_no,
                            clear_inner=True, clear_outer=False,
                        )
                    else:
                        t_verts = {v for f in target_set for v in f.verts}
                        t_edges = {e for f in target_set for e in f.edges}
                        ret = bmesh.ops.bisect_plane(
                            bm, geom=list(t_verts) + list(t_edges) + list(target_set),
                            dist=1e-5, plane_co=shift_co, plane_no=p_no,
                            clear_inner=False, clear_outer=True,
                        )
                else:
                    for v in bm.verts:
                        d = (v.co - shift_co).dot(p_no)
                        if abs(d) <= 2e-4:
                            v.co -= p_no * d
                    geom = bm.verts[:] + bm.edges[:] + bm.faces[:]
                    ret = bmesh.ops.bisect_plane(
                        bm,
                        geom=geom,
                        dist=1e-5,
                        plane_co=shift_co,
                        plane_no=p_no,
                        clear_inner=keep_outer,
                        clear_outer=not keep_outer,
                    )

                if len(bm.faces) == 0:
                    raise ValueError(
                        f"dismember plane co={tuple(p_co)} no={tuple(p_no)} left 0 faces on {suffix!r} side "
                        f"(bounds lo={tuple(lo)}, hi={tuple(hi)})"
                    )

                cut_edges = [
                    e for e in ret.get("geom_cut", ())
                    if isinstance(e, bmesh.types.BMEdge) and e.is_valid and e.is_boundary
                ]
                ngons = [f for f in bm.faces if len(f.verts) > 4]
                if ngons:
                    bmesh.ops.triangulate(bm, faces=ngons)

                cap_faces: list[bmesh.types.BMFace] = []
                if cap_cut and cut_edges:
                    for e in cut_edges:
                        e.smooth = False
                        e.seam = True
                    cap_slot_idx = len(source_mats)
                    fill_res = bmesh.ops.triangle_fill(bm, use_beauty=True, use_dissolve=False, edges=cut_edges)
                    cap_faces = [el for el in fill_res.get("geom", ()) if isinstance(el, bmesh.types.BMFace) and el.is_valid]
                    if not cap_faces or any(e.is_valid and e.is_boundary for e in cut_edges):
                        raise ValueError(f"{suffix!r}: the cut rim could not be capped; use an open cut for a sheet")
                    expected_out = -p_no if keep_outer else p_no
                    for cf in cap_faces:
                        cf.smooth = False
                        cf.material_index = cap_slot_idx
                        cf.normal_update()
                        if cf.normal.dot(expected_out) < 0.0:
                            cf.normal_flip()
                    if bm.loops.layers.uv.values():
                        _place_cap_uvs_non_overlapping(bm, cap_faces, expected_out)
                    # With no source UVs, unwrap the whole independent output, including its cap.

                loose_vs = [v for v in bm.verts if not v.link_faces]
                if loose_vs:
                    bmesh.ops.delete(bm, geom=loose_vs, context="VERTS")
                bm.normal_update()

                boundary_after = sum(1 for e in bm.edges if e.is_boundary)
                nonmanifold_after = sum(1 for e in bm.edges if len(e.link_faces) > 2)

                yield bm, {
                    "verts": len(bm.verts), "faces": len(bm.faces), "cap_faces": len(cap_faces),
                    "boundary_edges": boundary_after, "nonmanifold_edges": nonmanifold_after,
                    "watertight_manifold": boundary_after == 0 and nonmanifold_after == 0,
                }
            finally:
                bm.free()

        with ExitStack() as stage:
            stump, stump_info = stage.enter_context(cut_half(False, "Stump"))
            severed, severed_info = stage.enter_context(cut_half(True, suffix))
            # Both cuts and caps are now valid. Finish material, UV and skin work on disposable
            # mesh IDs before replacing either existing output. Leave only committed meshes in Main.
            mat_name = cap_material or f"M_{asset_name}_Cap"
            fallbacks = [f"M_{_strip_known_prefix(n)}" for n in names]

            def discard_unused_material(n):
                material = bpy.data.materials.get(n)
                if material is not None and material.users == 0:
                    bpy.data.materials.remove(material)

            for n in {*fallbacks, *([mat_name] if cap_cut else [])}:
                if n not in bpy.data.materials:
                    stage.callback(discard_unused_material, n)
            has_caps = stump_info["cap_faces"] or severed_info["cap_faces"]
            cap_mat_obj = (_make_pbr_material(mat_name, srgb=(0.56, 0.16, 0.14), roughness=0.72, metallic=0.0)
                           if has_caps else None)
            mats = [*source_mats, *([cap_mat_obj] if cap_mat_obj else [])]
            meshes = []
            for n, bm, fallback in zip(names, (stump, severed), fallbacks):
                mesh = bpy.data.meshes.new(n)
                stage.callback(_discard_unlinked_mesh, mesh)
                bm.to_mesh(mesh)
                mesh.update()
                tmp = bpy.data.objects.new("__SplitStage", mesh)
                stage.callback(bpy.data.objects.remove, tmp, do_unlink=True)
                for vg_name in src_vg_names:
                    if vg_name not in tmp.vertex_groups:
                        tmp.vertex_groups.new(name=vg_name)
                _compact_materials(tmp, mats, fallback_name=fallback)
                if not mesh.uv_layers:
                    bpy.context.scene.collection.objects.link(tmp)  # smart_project needs Edit Mode
                    try:
                        _ensure_uvs(tmp)
                    finally:
                        bx.object_mode()
                        bx.select_only(selected, active=active)
                        bpy.context.view_layer.objects.active = active
                _clamp_and_normalize_deform_weights(tmp, arm, max_influences)
                meshes.append(mesh)

            stump_ob, severed_ob = _publish_cut_pair(names, meshes, src_ob, arm)

        if keep_source:
            src_ob.hide_set(True)
            src_ob.hide_render = True
        elif src_ob not in (stump_ob, severed_ob):
            old_me = src_ob.data
            bpy.data.objects.remove(src_ob, do_unlink=True)
            if old_me is not None and old_me.users == 0:
                bpy.data.meshes.remove(old_me)

        return {
            "ok": True,
            "mode": "dismember",
            "stump": stump_ob.name,
            "severed": severed_ob.name,
            "parts": [stump_ob.name, severed_ob.name],
            "part_objects": [stump_ob, severed_ob],
            "cap_cut": bool(cap_cut),
            "cap_material": cap_mat_obj.name if cap_mat_obj is not None else None,
            "kerf_m": bx.r(max(float(kerf), 0.0), 5),
            "plane_co": bx.r(tuple(p_co), 4),
            "plane_no": bx.r(tuple(p_no), 4),
            "details": {
                stump_ob.name: stump_info,
                severed_ob.name: severed_info,
            },
        }
    except Exception:
        bx.select_only(selected, active=active)
        bpy.context.view_layer.objects.active = active
        if active is not None and previous_mode != "OBJECT" and active.mode != previous_mode:
            bpy.ops.object.mode_set(mode=previous_mode)
        raise
    finally:
        if arm is not None and prev_pose is not None:
            arm.data.pose_position = prev_pose
            bpy.context.view_layer.update()


def _ensure_scene_collection(name: str) -> bpy.types.Collection:
    col = bpy.data.collections.get(name)
    if col is None:
        col = bpy.data.collections.new(name)
    if col.name not in bpy.context.scene.collection.children:
        bpy.context.scene.collection.children.link(col)
    return col


def _move_exclusively_to_collection(ob: bpy.types.Object, target_col: bpy.types.Collection) -> None:
    for c in list(ob.users_collection):
        if c != target_col:
            c.objects.unlink(ob)
    if ob.name not in target_col.objects:
        target_col.objects.link(ob)


def _bm_signed_volume_and_centroid(bm: bmesh.types.BMesh) -> tuple[float, Vector]:
    """Compute exact divergence-theorem volume and volumetric centroid of a closed BMesh."""
    if not bm.verts or not bm.faces:
        return 0.0, Vector((0.0, 0.0, 0.0))
    bm_t = bm.copy()
    try:
        bmesh.ops.triangulate(bm_t, faces=bm_t.faces[:])
        bm_t.verts.ensure_lookup_table()
        bm_t.faces.ensure_lookup_table()
        ref = bm_t.verts[0].co.copy()
        vol6 = 0.0
        weighted = Vector((0.0, 0.0, 0.0))
        for f in bm_t.faces:
            a = f.verts[0].co - ref
            b = f.verts[1].co - ref
            c = f.verts[2].co - ref
            det = a.dot(b.cross(c))
            vol6 += det
            weighted += (a + b + c) * det
        if abs(vol6) > 1e-11:
            centroid = ref + weighted / (4.0 * vol6)
            return abs(vol6) / 6.0, centroid
        mean_pt = sum((v.co for v in bm.verts), Vector((0.0, 0.0, 0.0))) / len(bm.verts)
        return 0.0, mean_pt
    finally:
        bm_t.free()


def _point_inside_closed_bvh(pt: Vector, bvh: BVHTree) -> bool:
    ray_dir = Vector((0.317, 0.523, 0.791)).normalized()
    cur = pt.copy()
    hits = 0
    for _ in range(32):
        loc, _, _, _ = bvh.ray_cast(cur, ray_dir)
        if loc is None:
            break
        hits += 1
        cur = loc + ray_dir * 2e-5
    return (hits % 2) == 1


def _sample_voronoi_sites(
    bm_world: bmesh.types.BMesh,
    shards: int,
    seed: int,
) -> list[Vector]:
    """Generate `shards` deterministic, well-spaced 3D Voronoi sites inside `bm_world`."""
    rng = random.Random(int(seed))
    lo, hi = _world_bounds_from_bm(bm_world)
    span = hi - lo
    pad = Vector((max(span.x * 0.04, 1e-4), max(span.y * 0.04, 1e-4), max(span.z * 0.04, 1e-4)))
    inner_lo = lo + pad
    inner_hi = hi - pad
    for ax in range(3):
        if inner_lo[ax] >= inner_hi[ax]:
            mid = 0.5 * (lo[ax] + hi[ax])
            inner_lo[ax] = mid - 1e-4
            inner_hi[ax] = mid + 1e-4

    is_closed = all(not e.is_boundary for e in bm_world.edges) and len(bm_world.faces) >= 4
    bm_tri = bm_world.copy()
    try:
        bmesh.ops.triangulate(bm_tri, faces=bm_tri.faces[:])
        bm_tri.verts.ensure_lookup_table()
        t_verts = [v.co.copy() for v in bm_tri.verts]
        t_polys = [tuple(v.index for v in f.verts) for f in bm_tri.faces]
        bvh = BVHTree.FromPolygons(t_verts, t_polys, epsilon=0.0) if t_polys else None
    finally:
        bm_tri.free()

    target_pool = max(shards * 28, 220)
    candidates: list[Vector] = []
    max_attempts = target_pool * 14
    for _ in range(max_attempts):
        if len(candidates) >= target_pool:
            break
        pt = Vector((
            rng.uniform(inner_lo.x, inner_hi.x),
            rng.uniform(inner_lo.y, inner_hi.y),
            rng.uniform(inner_lo.z, inner_hi.z),
        ))
        if bvh is not None and is_closed:
            if not _point_inside_closed_bvh(pt, bvh):
                continue
        candidates.append(pt)

    # Deterministic fallback onto jittered interior face-pair midpoints for thin/concave shells.
    faces_list = list(bm_world.faces)
    while len(candidates) < max(shards * 4, shards):
        fa = faces_list[rng.randrange(len(faces_list))]
        fb = faces_list[rng.randrange(len(faces_list))]
        t_lerp = rng.uniform(0.2, 0.8)
        pt = fa.calc_center_median().lerp(fb.calc_center_median(), t_lerp)
        candidates.append(pt)

    # Farthest-point initialization + 2 deterministic discrete Lloyd iterations for uniform shard sizing.
    sites: list[Vector] = [candidates[rng.randrange(len(candidates))].copy()]
    while len(sites) < shards:
        best_pt = max(
            candidates,
            key=lambda c: min((c - s).length_squared for s in sites),
        )
        if any((best_pt - s).length < 1e-5 for s in sites):
            jitter = Vector((rng.uniform(-1e-3, 1e-3), rng.uniform(-1e-3, 1e-3), rng.uniform(-1e-3, 1e-3)))
            best_pt = best_pt + jitter
        sites.append(best_pt.copy())

    for _ in range(2):
        clusters: list[list[Vector]] = [[] for _ in range(shards)]
        for c in candidates:
            nearest_i = min(range(shards), key=lambda idx: (c - sites[idx]).length_squared)
            clusters[nearest_i].append(c)
        for idx in range(shards):
            if clusters[idx]:
                mean_c = sum(clusters[idx], Vector((0.0, 0.0, 0.0))) / len(clusters[idx])
                if bvh is None or not is_closed or _point_inside_closed_bvh(mean_c, bvh):
                    sites[idx] = mean_c
    return sites


def _cap_planar_loop_2d(
    bm: bmesh.types.BMesh,
    comp_edges: list[bmesh.types.BMEdge],
    n_ij: Vector,
    inner_slot_idx: int,
    p_id: int,
    vor_plane_layer,
    uv_layers: list,
) -> list[bmesh.types.BMFace]:
    """Triangulate planar cut cycle(s) in exact 2D plane coordinates so concave caps never fold or overlap in UV."""
    p_no = n_ij.normalized()
    ref = Vector((1.0, 0.0, 0.0)) if abs(p_no.x) < 0.9 else Vector((0.0, 1.0, 0.0))
    u_ax = p_no.cross(ref).normalized()
    v_ax = p_no.cross(u_ax).normalized()

    adj: dict[bmesh.types.BMVert, list[bmesh.types.BMVert]] = defaultdict(list)
    for e in comp_edges:
        va, vb = e.verts[0], e.verts[1]
        adj[va].append(vb)
        adj[vb].append(va)

    # If all vertices have degree 2, extract exact simple cycle and ear-clip in 2D (u_ax, v_ax).
    if len(adj) >= 3 and all(len(nbs) == 2 for nbs in adj.values()):
        start_v = next(iter(adj))
        ring: list[bmesh.types.BMVert] = [start_v]
        prev_v = None
        cur_v = start_v
        for _ in range(len(adj) - 1):
            nbs = adj[cur_v]
            nxt_v = nbs[0] if nbs[0] != prev_v else nbs[1]
            if nxt_v == start_v:
                break
            ring.append(nxt_v)
            prev_v, cur_v = cur_v, nxt_v

        if len(ring) >= 3:
            pts2 = [(v.co.dot(u_ax), v.co.dot(v_ax)) for v in ring]
            signed_a2 = sum(
                pts2[i][0] * pts2[(i + 1) % len(pts2)][1] - pts2[(i + 1) % len(pts2)][0] * pts2[i][1]
                for i in range(len(pts2))
            )
            if signed_a2 < 0.0:
                ring.reverse()
                pts2.reverse()

            def _cross2(a, b, c) -> float:
                return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

            def _pt_in_tri2(p, a, b, c) -> bool:
                return _cross2(a, b, p) >= -1e-11 and _cross2(b, c, p) >= -1e-11 and _cross2(c, a, p) >= -1e-11

            idxs = list(range(len(ring)))
            out_faces: list[bmesh.types.BMFace] = []
            guard = 0
            while len(idxs) > 3 and guard < len(ring) * len(ring) + 8:
                guard += 1
                clipped = False
                m_len = len(idxs)
                # Pick valid ear with largest minimum angle / area to avoid needle slivers
                best_ear = None
                for pos in range(m_len):
                    ia, ib, ic = idxs[(pos - 1) % m_len], idxs[pos], idxs[(pos + 1) % m_len]
                    pa, pb, pc = pts2[ia], pts2[ib], pts2[ic]
                    cr = _cross2(pa, pb, pc)
                    if cr <= 1e-11:
                        continue
                    if any(
                        idxs[k] not in (ia, ib, ic) and _pt_in_tri2(pts2[idxs[k]], pa, pb, pc)
                        for k in range(m_len)
                    ):
                        continue
                    perim = math.hypot(pb[0] - pa[0], pb[1] - pa[1]) + math.hypot(pc[0] - pb[0], pc[1] - pb[1]) + math.hypot(pa[0] - pc[0], pa[1] - pc[1])
                    qual = cr / max(perim * perim, 1e-12)
                    if best_ear is None or qual > best_ear[0]:
                        best_ear = (qual, pos, ia, ib, ic)
                if best_ear is None:
                    break
                _, pos, ia, ib, ic = best_ear
                try:
                    nf = bm.faces.new((ring[ia], ring[ib], ring[ic]))
                    out_faces.append(nf)
                except ValueError:
                    pass
                idxs.pop(pos)
                clipped = True
                if not clipped:
                    break
            if len(idxs) == 3:
                ia, ib, ic = idxs[0], idxs[1], idxs[2]
                if _cross2(pts2[ia], pts2[ib], pts2[ic]) > 1e-12:
                    try:
                        out_faces.append(bm.faces.new((ring[ia], ring[ib], ring[ic])))
                    except ValueError:
                        pass
            if out_faces and not any(e.is_boundary for e in comp_edges if e.is_valid):
                for cf in out_faces:
                    cf.material_index = inner_slot_idx
                    cf.smooth = False
                    cf[vor_plane_layer] = p_id
                    cf.normal_update()
                    if cf.normal.dot(p_no) < 0.0:
                        cf.normal_flip()
                    for lp in cf.loops:
                        for uv_l in uv_layers:
                            lp[uv_l].uv = (-1.0, -1.0)
                return out_faces

    # Fallback for figure-8 pinch loops
    tf_res = bmesh.ops.triangle_fill(bm, use_beauty=True, use_dissolve=False, edges=comp_edges)
    fb_faces = [el for el in tf_res.get("geom", ()) if isinstance(el, bmesh.types.BMFace) and el.is_valid]
    for cf in fb_faces:
        cf.material_index = inner_slot_idx
        cf.smooth = False
        cf[vor_plane_layer] = p_id
        cf.normal_update()
        if cf.normal.dot(p_no) < 0.0:
            cf.normal_flip()
        for lp in cf.loops:
            for uv_l in uv_layers:
                lp[uv_l].uv = (-1.0, -1.0)
    return fb_faces


def _split_voronoi_fracture(
    src_ob: bpy.types.Object,
    shards: int,
    seed: int,
    inner_material: str | None,
    fracture_gap: float,
    intact_collection: str,
    fractured_collection: str,
    asset_name: str,
    prefix: str,
    keep_source: bool,
) -> dict[str, object]:
    """Deterministic seeded 3D Voronoi pre-fracture using pure BMesh half-space bisection (Task 01)."""
    if shards < 2:
        raise ValueError(f"--shards must be >= 2, got {shards}")

    shard_prefix = f"{prefix}{asset_name}_Shard_"
    intact_name = f"{prefix}{asset_name}_Intact"
    for dst in [intact_name, *(f"{shard_prefix}{i:02d}" for i in range(shards))]:
        if dst == src_ob.name:
            raise ValueError("the fracture source cannot also be an output")
        bx.owned_object(dst, "MESH", "part_split_fracture", shard_prefix)
        bx.owned_object(dst, "MESH", "part_split_owner", "part_split")
    # Do not unwrap or compact the source (or its linked users) to prepare fracture outputs.
    mat_name = inner_material or f"M_{asset_name}_Inner"

    # Build world-space master BMesh snapshot of the intact mesh.
    depsgraph = bpy.context.evaluated_depsgraph_get()
    eval_ob = src_ob.evaluated_get(depsgraph)
    source_mats = [m.original if m else None for m in _resolved_ob_materials(eval_ob)] or [None]
    inner_slot_idx = len(source_mats)
    eval_me = eval_ob.to_mesh(preserve_all_data_layers=True, depsgraph=depsgraph)
    bm_master = bmesh.new()
    try:
        src_me_read = eval_me if (eval_me is not None and len(eval_me.polygons) > 0) else src_ob.data
        bm_master.from_mesh(src_me_read)
    finally:
        eval_ob.to_mesh_clear()

    mw_src = src_ob.matrix_world.copy()
    bm_master.transform(mw_src)
    if mw_src.determinant() < 0.0:
        bmesh.ops.reverse_faces(bm_master, faces=bm_master.faces[:])
    ng_master = [f for f in bm_master.faces if len(f.verts) > 4]
    if ng_master:
        bmesh.ops.triangulate(bm_master, faces=ng_master, quad_method="BEAUTY", ngon_method="EAR_CLIP")
    bmesh.ops.recalc_face_normals(bm_master, faces=bm_master.faces[:])
    bm_master.normal_update()

    stage = ExitStack()
    try:
        if not bm_master.faces:
            raise ValueError(f"{src_ob.name!r} has no faces to fracture")
        intact_vol, intact_centroid = _bm_signed_volume_and_centroid(bm_master)
        intact_lo, intact_hi = _world_bounds_from_bm(bm_master)
        sites = _sample_voronoi_sites(bm_master, shards=int(shards), seed=int(seed))
        half_gap = max(float(fracture_gap), 0.0) * 0.5

        me_intact = bpy.data.meshes.new(intact_name)
        stage.callback(_discard_unlinked_mesh, me_intact)
        bm_intact_copy = bm_master.copy()
        try:
            bm_intact_copy.transform(Matrix.Translation(-intact_centroid))
            bm_intact_copy.to_mesh(me_intact)
            me_intact.update()
        finally:
            bm_intact_copy.free()

        if not me_intact.uv_layers:
            active, selected = bpy.context.view_layer.objects.active, list(bpy.context.selected_objects)
            tmp = bpy.data.objects.new("__FractureUV", me_intact)
            bpy.context.scene.collection.objects.link(tmp)
            try:
                _ensure_uvs(tmp)
            finally:
                if tmp.mode == "EDIT":
                    bpy.ops.object.mode_set(mode="OBJECT")
                bpy.data.objects.remove(tmp, do_unlink=True)
                bx.select_only(selected, active=active)
                bpy.context.view_layer.objects.active = active
            bm_master.clear()
            bm_master.from_mesh(me_intact)
            bm_master.transform(Matrix.Translation(intact_centroid))
            bm_master.normal_update()

        shard_meshes = []
        shard_details: dict[str, dict[str, object]] = {}

        for idx_i, s_i in enumerate(sites):
            bm = bm_master.copy()
            try:
                uv_layers = list(bm.loops.layers.uv.values())
                vor_plane_layer = bm.faces.layers.int.new("_vor_plane")
                for f_init in bm.faces:
                    f_init[vor_plane_layer] = -1
                plane_normals: dict[int, Vector] = {}

                neighbors = sorted(
                    ((j, sites[j]) for j in range(len(sites)) if j != idx_i),
                    key=lambda item: (item[1] - s_i).length_squared,
                )

                for p_id, (_, s_j) in enumerate(neighbors):
                    delta = s_j - s_i
                    if delta.length <= 1e-8:
                        continue
                    n_ij = delta.normalized()
                    m_ij = 0.5 * (s_i + s_j) - n_ij * half_gap
                    plane_normals[p_id] = n_ij

                    if not bm.verts or not bm.faces:
                        break
                    dists = [(v.co - m_ij).dot(n_ij) for v in bm.verts]
                    if max(dists) <= 1.2e-4:
                        continue  # Entire current cell already inside half-space
                    if min(dists) >= -1.2e-4:
                        bm.clear()
                        break

                    geom = bm.verts[:] + bm.edges[:] + bm.faces[:]
                    bmesh.ops.bisect_plane(
                        bm,
                        geom=geom,
                        dist=1e-4,
                        plane_co=m_ij,
                        plane_no=n_ij,
                        clear_inner=False,
                        clear_outer=True,
                    )
                    if not bm.faces:
                        break

                    bmesh.ops.remove_doubles(bm, verts=bm.verts[:], dist=2e-5)
                    if bm.edges:
                        bmesh.ops.dissolve_degenerate(bm, dist=2e-5, edges=bm.edges[:])
                    if not bm.faces:
                        break

                    b_edges = [e for e in bm.edges if e.is_boundary]
                    if b_edges:
                        for e in b_edges:
                            e.smooth = False
                            e.seam = True
                        rem_set = set(b_edges)
                        while rem_set:
                            start_e = next(iter(rem_set))
                            comp_edges = []
                            q_e = deque([start_e])
                            rem_set.remove(start_e)
                            while q_e:
                                ce = q_e.popleft()
                                comp_edges.append(ce)
                                for cv in ce.verts:
                                    for ne in cv.link_edges:
                                        if ne in rem_set:
                                            rem_set.remove(ne)
                                            q_e.append(ne)
                            _cap_planar_loop_2d(
                                bm, comp_edges, n_ij, inner_slot_idx, p_id, vor_plane_layer, uv_layers
                            )

                    ng = [f for f in bm.faces if len(f.verts) > 4]
                    if ng:
                        bmesh.ops.triangulate(bm, faces=ng, quad_method="BEAUTY", ngon_method="EAR_CLIP")

                if not bm.faces:
                    continue

                # Dissolve any sub-0.1mm degenerate sliver triangles while keeping closed manifold topology.
                if bm.edges:
                    bmesh.ops.dissolve_degenerate(bm, dist=8e-5, edges=bm.edges[:])
                wire_es = [e for e in bm.edges if not e.link_faces]
                if wire_es:
                    bmesh.ops.delete(bm, geom=wire_es, context="EDGES")
                loose_vs = [v for v in bm.verts if not v.link_faces]
                if loose_vs:
                    bmesh.ops.delete(bm, geom=loose_vs, context="VERTS")
                if len(bm.faces) < 4:
                    continue

                if bm.edges:
                    bmesh.ops.dissolve_degenerate(bm, dist=2.5e-4, edges=bm.edges[:])
                wire_es2 = [e for e in bm.edges if not e.link_faces]
                if wire_es2:
                    bmesh.ops.delete(bm, geom=wire_es2, context="EDGES")
                loose_vs2 = [v for v in bm.verts if not v.link_faces]
                if loose_vs2:
                    bmesh.ops.delete(bm, geom=loose_vs2, context="VERTS")
                ng_final = [f for f in bm.faces if len(f.verts) > 4]
                if ng_final:
                    bmesh.ops.triangulate(bm, faces=ng_final, quad_method="BEAUTY", ngon_method="EAR_CLIP")

                bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
                bm.normal_update()

                # Mark sharp inner-to-outer and inner-to-inner fracture edges with UV seams and pack exact planar inner UVs.
                for e in bm.edges:
                    if len(e.link_faces) == 2:
                        f0, f1 = e.link_faces[0], e.link_faces[1]
                        if f0[vor_plane_layer] != f1[vor_plane_layer] or f0.material_index != f1.material_index:
                            e.smooth = False
                            e.seam = True

                plane_groups: dict[int, list[bmesh.types.BMFace]] = defaultdict(list)
                for f in bm.faces:
                    pid = f[vor_plane_layer]
                    if pid >= 0:
                        plane_groups[pid].append(f)

                for pid, g_faces in sorted(plane_groups.items()):
                    p_norm = plane_normals.get(pid, g_faces[0].normal)
                    # Check if post-bisect dissolve_degenerate flipped any micro-triangle on this plane; if so, re-triangulate cleanly.
                    u_test = p_norm.cross(Vector((1.0, 0.0, 0.0)) if abs(p_norm.x) < 0.9 else Vector((0.0, 1.0, 0.0))).normalized()
                    v_test = p_norm.cross(u_test).normalized()
                    has_fold = False
                    for gf in g_faces:
                        pts2 = [(v.co.dot(u_test), v.co.dot(v_test)) for v in gf.verts]
                        if len(pts2) >= 3:
                            a2 = (pts2[1][0] - pts2[0][0]) * (pts2[2][1] - pts2[0][1]) - (pts2[1][1] - pts2[0][1]) * (pts2[2][0] - pts2[0][0])
                            if a2 <= 1e-11:
                                has_fold = True
                                break
                    if has_fold and len(g_faces) >= 2:
                        try:
                            d_res = bmesh.ops.dissolve_faces(bm, faces=g_faces, use_verts=False)
                            d_faces = [f for f in d_res.get("region", ()) if f.is_valid]
                            if d_faces:
                                t_res = bmesh.ops.triangulate(bm, faces=d_faces, quad_method="BEAUTY", ngon_method="EAR_CLIP")
                                g_faces = [
                                    f for f in (list(d_faces) + list(t_res.get("faces", ())))
                                    if isinstance(f, bmesh.types.BMFace) and f.is_valid
                                ]
                                for rf in g_faces:
                                    rf.material_index = inner_slot_idx
                                    rf.smooth = False
                                    rf[vor_plane_layer] = pid
                        except Exception:
                            g_faces = [f for f in bm.faces if f.is_valid and f[vor_plane_layer] == pid]
                    _place_cap_uvs_non_overlapping(bm, g_faces, p_norm)

                bm.faces.layers.int.remove(vor_plane_layer)

                vol_s, cen_s = _bm_signed_volume_and_centroid(bm)
                s_lo, s_hi = _world_bounds_from_bm(bm)
                bm.transform(Matrix.Translation(-cen_s))
                bm.normal_update()

                boundary_after = sum(1 for e in bm.edges if e.is_boundary)
                nonmanifold_after = sum(1 for e in bm.edges if len(e.link_faces) > 2)
                inner_face_cnt = sum(1 for f in bm.faces if f.material_index == inner_slot_idx)

                s_name = f"{shard_prefix}{len(shard_meshes):02d}"
                me_shard = bpy.data.meshes.new(s_name)
                stage.callback(_discard_unlinked_mesh, me_shard)
                bm.to_mesh(me_shard)
                me_shard.update()
            finally:
                bm.free()

            shard_meshes.append((s_name, me_shard, cen_s))
            shard_details[s_name] = {
                "verts": len(me_shard.vertices),
                "faces": len(me_shard.polygons),
                "inner_faces": inner_face_cnt,
                "volume_m3": round(float(vol_s), 6),
                "pivot_world": bx.r(tuple(cen_s), 5),
                "world_bounds": [bx.r(tuple(s_lo), 4), bx.r(tuple(s_hi), 4)],
                "boundary_edges": boundary_after,
                "nonmanifold_edges": nonmanifold_after,
                "watertight_manifold": boundary_after == 0 and nonmanifold_after == 0,
            }

        if not shard_meshes:
            raise ValueError("fracture produced no surviving cells; check the mesh and fracture gap")
        inner_mat_obj = _make_pbr_material(mat_name, srgb=(0.54, 0.44, 0.34), roughness=0.78, metallic=0.0)
        mats_with_inner = [*source_mats, inner_mat_obj]
        intact_col = _ensure_scene_collection(intact_collection)
        frac_col = _ensure_scene_collection(fractured_collection)
        previous = {o for o in frac_col.objects if o != src_ob and o.name != intact_name
                    and o.get("part_split_fracture") == shard_prefix}
        intact_ob = _create_or_replace_mesh_obj(intact_name, me_intact)
        intact_ob["part_split_fracture"] = shard_prefix
        _move_exclusively_to_collection(intact_ob, intact_col)
        intact_ob.matrix_world = Matrix.Translation(intact_centroid)
        _compact_materials(intact_ob, source_mats)
        intact_ob.hide_set(True)
        intact_ob.hide_render = True
        shard_objs = []
        for s_name, me_shard, cen_s in shard_meshes:
            ob_shard = _create_or_replace_mesh_obj(s_name, me_shard)
            ob_shard["part_split_fracture"] = shard_prefix
            _move_exclusively_to_collection(ob_shard, frac_col)
            ob_shard.matrix_world = Matrix.Translation(cen_s)
            _compact_materials(ob_shard, mats_with_inner)
            _ensure_uvs(ob_shard)
            shard_objs.append(ob_shard)

        for stale in previous.difference(shard_objs):
            old_me = stale.data
            bpy.data.objects.remove(stale, do_unlink=True)
            if old_me.users == 0:
                bpy.data.meshes.remove(old_me)

        if keep_source:
            src_ob.hide_set(True)
            src_ob.hide_render = True
        elif src_ob != intact_ob and src_ob not in shard_objs:
            old_me = src_ob.data
            bpy.data.objects.remove(src_ob, do_unlink=True)
            if old_me is not None and old_me.users == 0:
                bpy.data.meshes.remove(old_me)

        bpy.context.view_layer.update()
        total_shard_vol = sum(float(d["volume_m3"]) for d in shard_details.values())
        frac_lo = Vector((
            min(d["world_bounds"][0][0] for d in shard_details.values()),
            min(d["world_bounds"][0][1] for d in shard_details.values()),
            min(d["world_bounds"][0][2] for d in shard_details.values()),
        )) if shard_details else intact_lo
        frac_hi = Vector((
            max(d["world_bounds"][1][0] for d in shard_details.values()),
            max(d["world_bounds"][1][1] for d in shard_details.values()),
            max(d["world_bounds"][1][2] for d in shard_details.values()),
        )) if shard_details else intact_hi

        return {
            "ok": True,
            "mode": "fracture",
            "seed": int(seed),
            "requested_shards": int(shards),
            "shard_count": len(shard_objs),
            "intact_collection": intact_col.name,
            "fractured_collection": frac_col.name,
            "intact_object": intact_ob.name,
            "inner_material": inner_mat_obj.name,
            "intact_volume_m3": round(float(intact_vol), 6),
            "sum_shard_volume_m3": round(float(total_shard_vol), 6),
            "volume_ratio": round(float(total_shard_vol / intact_vol), 5) if intact_vol > 1e-9 else 1.0,
            "intact_world_bounds": [bx.r(tuple(intact_lo), 4), bx.r(tuple(intact_hi), 4)],
            "fractured_world_bounds": [bx.r(tuple(frac_lo), 4), bx.r(tuple(frac_hi), 4)],
            "parts": [o.name for o in shard_objs],
            "part_objects": shard_objs,
            "shards": shard_details,
        }
    finally:
        stage.close()
        bm_master.free()


def _split_weapon_or_prop(
    obs: list[bpy.types.Object],
    mode: str,
    weapon_type: str,
    explicit_parts: list[str],
    pivot_mode: str,
    asset_name: str,
    prefix: str,
    max_influences: int,
    keep_source: bool,
) -> list[bpy.types.Object]:
    """Separate or organize weapon/prop/by_material/by_loose parts and set clean pivots."""
    result_objs: list[bpy.types.Object] = []

    if len(obs) > 1 and mode in ("weapon", "prop"):
        # Multi-object input: organize/rename cleanly in place without destructive re-splitting.
        for idx, ob in enumerate(obs):
            if ob.data.users > 1:
                ob.data = ob.data.copy()
            raw_role = (
                _format_slot_suffix(explicit_parts[idx])
                if idx < len(explicit_parts)
                else (_role_of_part(ob.name) if mode == "weapon" else _strip_known_prefix(ob.name))
            )
            desired = ob.name if ob.name.startswith(f"{prefix}{asset_name}_") else f"{prefix}{asset_name}_{raw_role}"
            if ob.name != desired and desired in bpy.data.objects:
                desired = f"{desired}_{idx + 1:02d}"
            ob.name = desired
            ob.data.name = desired
            _compact_materials(ob)
            _ensure_uvs(ob)
            arm = _find_armature(ob)
            _clamp_and_normalize_deform_weights(ob, arm, max_influences=max_influences)
            result_objs.append(ob)
    else:
        planned = []
        names = set()
        source_names = {ob.name for ob in obs}

        def prepare_source(src_ob, stage):
            arm = _find_armature(src_ob)
            source_mats = _resolved_ob_materials(src_ob)
            src_vg_names = [vg.name for vg in src_ob.vertex_groups]

            bm = bmesh.new()
            try:
                bm.from_mesh(src_ob.data)
                mw = src_ob.matrix_world.copy()
                bm.transform(mw)
                if mw.determinant() < 0.0:
                    bmesh.ops.reverse_faces(bm, faces=bm.faces[:])
                bm.normal_update()
                if len(bm.faces) == 0:
                    raise ValueError(f"{src_ob.name!r} has no faces")

                mat_indices = {f.material_index for f in bm.faces}
                islands = _mesh_islands(bm)
                face_groups: dict[str, list[bmesh.types.BMFace]] = {}

                if mode == "by_material" or (mode in ("weapon", "prop") and len(mat_indices) > 1):
                    for mi in sorted(mat_indices):
                        mat = source_mats[mi] if 0 <= mi < len(source_mats) else None
                        raw_m = _strip_known_prefix(mat.name) if mat is not None else f"Slot{mi + 1:02d}"
                        role = WEAPON_ROLE_ALIASES.get(raw_m.lower(), _format_slot_suffix(raw_m)) if mode == "weapon" else _format_slot_suffix(raw_m)
                        key = role if role not in face_groups else f"{role}_{mi + 1:02d}"
                        face_groups[key] = [f for f in bm.faces if f.material_index == mi]
                elif mode == "by_loose":
                    islands.sort(key=lambda isl: sum((v.co.z for f in isl for v in f.verts), 0.0) / max(sum(len(f.verts) for f in isl), 1))
                    for idx_i, isl in enumerate(islands):
                        pname = _format_slot_suffix(explicit_parts[idx_i]) if idx_i < len(explicit_parts) else f"Part{idx_i + 1:02d}"
                        face_groups[pname] = isl
                elif mode == "weapon":
                    if len(islands) > 1:
                        face_groups = _classify_weapon_islands(islands, weapon_type, explicit_parts)
                    else:
                        face_groups = _bisect_solid_weapon(bm, weapon_type, explicit_parts)
                else:  # mode == "prop"
                    if len(islands) > 1:
                        islands.sort(key=lambda isl: sum((v.co.z for f in isl for v in f.verts), 0.0) / max(sum(len(f.verts) for f in isl), 1))
                        for idx_i, isl in enumerate(islands):
                            pname = _format_slot_suffix(explicit_parts[idx_i]) if idx_i < len(explicit_parts) else f"Part{idx_i + 1:02d}"
                            face_groups[pname] = isl
                    elif explicit_parts and len(explicit_parts) > 1:
                        face_groups = _bisect_solid_weapon(bm, "auto", explicit_parts)
                    else:
                        pname = _format_slot_suffix(explicit_parts[0]) if explicit_parts else "Base"
                        face_groups[pname] = list(bm.faces)

                for role_name, flist in face_groups.items():
                    if not flist:
                        continue
                    part_name = f"{prefix}{asset_name}_{role_name}"
                    if part_name in names:
                        part_name = f"{part_name}_{len(planned) + 1:02d}"
                    if part_name in names or part_name in source_names:
                        raise ValueError(f"ambiguous split destination {part_name!r}")
                    bx.owned_object(part_name, "MESH", "part_split_owner", "part_split")
                    names.add(part_name)
                    me_part = _extract_submesh_from_faces(bm, flist, set(), part_name, lip=0.0)
                    stage.callback(_discard_unlinked_mesh, me_part)
                    planned.append((part_name, me_part, src_ob, src_vg_names, arm, source_mats))
            finally:
                bm.free()

        with ExitStack() as stage:
            for src_ob in obs:
                prepare_source(src_ob, stage)
            for part_name, me_part, src_ob, src_vg_names, arm, source_mats in planned:
                part_ob = _create_or_replace_mesh_obj(part_name, me_part, ref_ob=src_ob)
                for vg_name in src_vg_names:
                    if vg_name not in part_ob.vertex_groups:
                        part_ob.vertex_groups.new(name=vg_name)
                _copy_armature_binding(part_ob, src_ob, arm)
                _compact_materials(part_ob, source_mats)
                _ensure_uvs(part_ob)
                _clamp_and_normalize_deform_weights(part_ob, arm, max_influences=max_influences)
                result_objs.append(part_ob)
        for src_ob in obs:
            if keep_source:
                src_ob.hide_set(True)
                src_ob.hide_render = True
            else:
                old_me = src_ob.data
                bpy.data.objects.remove(src_ob, do_unlink=True)
                _discard_unlinked_mesh(old_me)

    # Set clean pivots without shifting world-space geometry!
    bpy.context.view_layer.update()
    socket_pivots = _compute_part_socket_pivots(result_objs) if pivot_mode == "socket" else {}
    for ob in result_objs:
        if _find_armature(ob) is not None and pivot_mode == "world":
            continue
        lo, hi = _world_bbox_of_obj(ob)
        mid = (lo + hi) * 0.5
        if pivot_mode == "world":
            p_target = Vector((0.0, 0.0, 0.0))
        elif pivot_mode == "bottom":
            p_target = Vector((mid.x, mid.y, lo.z))
        elif pivot_mode == "centroid":
            p_target = mid
        else:  # "socket"
            p_target = socket_pivots.get(ob.name, mid)
        _bake_rot_scale_and_set_origin(ob, p_target)

    return result_objs


def _build_guide_cylinder(
    name: str,
    p_start: Vector,
    p_end: Vector,
    radius: float,
    mat: bpy.types.Material,
    col: bpy.types.Collection,
) -> bpy.types.Object | None:
    vec = p_end - p_start
    length = vec.length
    if length < 1e-4:
        return None
    bm = bmesh.new()
    try:
        bmesh.ops.create_cone(
            bm,
            cap_ends=True,
            cap_tris=True,
            segments=8,
            radius1=radius,
            radius2=radius,
            depth=length,
        )
        me = bpy.data.meshes.new(name)
        bm.to_mesh(me)
        me.materials.append(mat)
        me.update()
    finally:
        bm.free()

    ob = bpy.data.objects.new(name, me)
    col.objects.link(ob)
    mid = (p_start + p_end) * 0.5
    quat = vec.normalized().to_track_quat("Z", "Y")
    ob.matrix_world = Matrix.LocRotScale(mid, quat, Vector((1.0, 1.0, 1.0)))
    ob.color = (0.32, 0.35, 0.40, 1.0)
    ob["part_split_preview"] = True
    return ob


def _build_exploded_preview(
    parts: list[bpy.types.Object],
    factor: float,
    collection_name: str = "PREVIEW_Exploded",
    offset_override: Vector | None = None,
    guide_lines: bool = False,
) -> dict[str, object]:
    """Build non-destructive color-coded exploded-view duplicates in `collection_name`."""
    if not parts:
        return {"collection": collection_name, "exploded_objects": [], "guide_objects": []}

    col = bpy.data.collections.get(collection_name)
    if col is None:
        col = bpy.data.collections.new(collection_name)
    if col.name not in bpy.context.scene.collection.children:
        bpy.context.scene.collection.children.link(col)

    # Remove stale preview objects owned by part_split in this collection so re-runs are idempotent.
    for old_ob in list(col.objects):
        if old_ob.get("part_split_preview") is True:
            old_me = old_ob.data if old_ob.type == "MESH" else None
            bpy.data.objects.remove(old_ob, do_unlink=True)
            if old_me is not None and old_me.users == 0:
                bpy.data.meshes.remove(old_me)

    bpy.context.view_layer.update()
    depsgraph = bpy.context.evaluated_depsgraph_get()

    eval_bounds: list[tuple[Vector, Vector]] = []
    part_meshes: list[bpy.types.Mesh] = []
    for ob in parts:
        eob = ob.evaluated_get(depsgraph)
        eme = eob.to_mesh()
        try:
            me_dup = bpy.data.meshes.new(f"PREVIEW_{ob.name}")
            if eme is not None and len(eme.vertices) > 0:
                bm = bmesh.new()
                try:
                    bm.from_mesh(eme)
                    bm.transform(eob.matrix_world)
                    if eob.matrix_world.determinant() < 0.0:
                        bmesh.ops.reverse_faces(bm, faces=bm.faces[:])
                    bm.normal_update()
                    lo, hi = _world_bounds_from_bm(bm)
                    bm.to_mesh(me_dup)
                    me_dup.update()
                finally:
                    bm.free()
            else:
                lo, hi = _world_bbox_of_obj(ob)
            eval_bounds.append((lo, hi))
            part_meshes.append(me_dup)
        finally:
            eob.to_mesh_clear()

    all_lo = Vector((min(b[0].x for b in eval_bounds), min(b[0].y for b in eval_bounds), min(b[0].z for b in eval_bounds)))
    all_hi = Vector((max(b[1].x for b in eval_bounds), max(b[1].y for b in eval_bounds), max(b[1].z for b in eval_bounds)))
    spans = all_hi - all_lo
    max_span = max(spans.x, spans.y, spans.z, 0.1)
    assembly_center = (all_lo + all_hi) * 0.5

    # Place exploded presentation cleanly beside the real asset by default so viewport & renders never z-fight.
    if offset_override is not None:
        base_offset = offset_override
    else:
        shift_x = max(spans.x * 2.1 + factor * max_span * 1.1, max_span * 0.85)
        base_offset = Vector((shift_x, 0.0, 0.0))

    exploded_center = assembly_center + base_offset
    exploded_names: list[str] = []
    guide_names: list[str] = []

    guide_mat = _make_pbr_material("M_Preview_Guide", srgb=(0.28, 0.31, 0.36), roughness=0.35, metallic=0.7) if guide_lines else None
    guide_rad = max(max_span * 0.0035, 0.0015)

    part_volumes = [
        max((hi.x - lo.x) * (hi.y - lo.y) * (hi.z - lo.z), 1e-9)
        for lo, hi in eval_bounds
    ]
    part_centers = [(lo + hi) * 0.5 for lo, hi in eval_bounds]

    for idx, (ob, (lo, hi), me_dup) in enumerate(zip(parts, eval_bounds, part_meshes)):
        part_center = part_centers[idx]
        rel = part_center - assembly_center

        # Pop small inset/socketed ornaments (e.g. Gem inside Guard) forward along -Y so they never hide inside!
        inset_pop = Vector((0.0, 0.0, 0.0))
        host_idx: int | None = None
        for jdx, other_c in enumerate(part_centers):
            if jdx != idx and (part_center - other_c).length < 0.06 * max_span and part_volumes[idx] < part_volumes[jdx] * 0.35:
                inset_pop = Vector((0.0, -float(factor) * max_span * 0.32, 0.0))
                host_idx = jdx
                break

        srgb = PREVIEW_PALETTE_SRGB[idx % len(PREVIEW_PALETTE_SRGB)]
        pmat = _make_pbr_material(f"M_Preview_{_strip_known_prefix(ob.name)}", srgb=srgb, roughness=0.45, metallic=0.08)

        # Preserve dedicated dismember interior cap materials (e.g. M_Gore_Cap / M_*_Cap) for clear visual contrast!
        orig_mats = _resolved_ob_materials(ob)
        cap_mat_indices = {
            mi: m for mi, m in enumerate(orig_mats)
            if m is not None and any(tok in m.name.lower() for tok in ("cap", "gore", "core", "inner"))
        }

        bm_exp = bmesh.new()
        guide_segments: list[tuple[Vector, Vector]] = []
        try:
            bm_exp.from_mesh(me_dup)
            islands = _mesh_islands(bm_exp)
            isl_centers = []
            for isl in islands:
                pts = [v.co for f in isl for v in f.verts]
                ilo = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
                ihi = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
                isl_centers.append((isl, ilo, ihi, (ilo + ihi) * 0.5))

            has_pos_x = any(c.x > assembly_center.x + 0.03 * max_span for _, _, _, c in isl_centers)
            has_neg_x = any(c.x < assembly_center.x - 0.03 * max_span for _, _, _, c in isl_centers)
            is_bilateral_multi = len(isl_centers) >= 2 and has_pos_x and has_neg_x

            if is_bilateral_multi:
                # Separate Left & Right islands outward along their own radial vectors (e.g. Arms, Hands, Feet).
                disp = Vector((0.0, 0.0, 0.0))
                moved_verts: set[bmesh.types.BMVert] = set()
                for isl, ilo, ihi, icen in isl_centers:
                    irel = icen - assembly_center
                    idisp = irel * (float(factor) * 1.55) + inset_pop
                    iverts = {v for f in isl for v in f.verts if v not in moved_verts}
                    for v in iverts:
                        v.co += idisp - part_center
                    moved_verts.update(iverts)
                    if idisp.length > 1e-4:
                        guide_segments.append((icen + base_offset, icen + base_offset + idisp))
            else:
                if rel.length > 1e-4:
                    disp = rel * (float(factor) * 1.55) + rel.normalized() * (float(factor) * max_span * 0.10) + inset_pop
                else:
                    disp = inset_pop.copy()
                for v in bm_exp.verts:
                    v.co -= part_center
                if disp.length > 1e-4:
                    if host_idx is not None:
                        h_cen = part_centers[host_idx]
                        h_rel = h_cen - assembly_center
                        h_disp = (
                            h_rel * (float(factor) * 1.55) + h_rel.normalized() * (float(factor) * max_span * 0.10)
                            if h_rel.length > 1e-4 else Vector((0.0, 0.0, 0.0))
                        )
                        guide_segments.append((h_cen + base_offset + h_disp, part_center + base_offset + disp))
                    else:
                        # Connect unexploded proximal mating point to exploded proximal mating point for clean gap lines
                        dir_n = disp.normalized()
                        corners = [Vector((x, y, z)) for x in (lo.x, hi.x) for y in (lo.y, hi.y) for z in (lo.z, hi.z)]
                        min_proj = min((c - part_center).dot(dir_n) for c in corners)
                        inner_pt = part_center + dir_n * min_proj
                        guide_segments.append((inner_pt + base_offset, inner_pt + base_offset + disp))

            bm_exp.to_mesh(me_dup)
            me_dup.update()
        finally:
            bm_exp.free()

        me_dup.materials.clear()
        me_dup.materials.append(pmat)
        if cap_mat_indices and len(me_dup.polygons) == len(ob.data.polygons):
            src_m_idx = [0] * len(ob.data.polygons)
            ob.data.polygons.foreach_get("material_index", src_m_idx)
            cap_slot_remap: dict[int, int] = {}
            for old_mi, cmat in cap_mat_indices.items():
                cap_slot_remap[old_mi] = len(me_dup.materials)
                me_dup.materials.append(cmat)
            me_dup.polygons.foreach_set("material_index", [cap_slot_remap.get(mi, 0) for mi in src_m_idx])
        elif len(me_dup.polygons) > 0:
            me_dup.polygons.foreach_set("material_index", [0] * len(me_dup.polygons))

        dup_name = f"PREVIEW_{ob.name}"
        dup_ob = bpy.data.objects.new(dup_name, me_dup)
        col.objects.link(dup_ob)
        dup_ob.matrix_world = Matrix.Translation(part_center + base_offset + disp)
        dup_ob.color = (*srgb, 1.0)
        dup_ob["part_split_preview"] = True
        dup_ob["part_split_source"] = ob.name
        exploded_names.append(dup_ob.name)

        if guide_lines and guide_mat is not None:
            for g_i, (g_start, g_end) in enumerate(guide_segments):
                suffix = f"_{g_i + 1}" if len(guide_segments) > 1 else ""
                g_ob = _build_guide_cylinder(
                    f"PREVIEW_Guide_{_strip_known_prefix(ob.name)}{suffix}",
                    g_start,
                    g_end,
                    guide_rad,
                    guide_mat,
                    col,
                )
                if g_ob is not None:
                    guide_names.append(g_ob.name)

    return {
        "collection": col.name,
        "factor": bx.r(float(factor), 4),
        "assembly_center": bx.r(tuple(assembly_center), 4),
        "exploded_center": bx.r(tuple(exploded_center), 4),
        "exploded_offset": bx.r(tuple(base_offset), 4),
        "exploded_objects": exploded_names,
        "guide_objects": guide_names,
    }


def run(
    objects: Sequence[str] | None = None,
    mode: str = "prop",
    asset_name: str | None = None,
    prefix: str | None = None,
    slots: str | Sequence[str] = "head,torso,hands,legs,feet",
    split_by: str = "auto",
    neck_z: float | None = None,
    waist_z: float | None = None,
    ankle_z: float | None = None,
    arm_x: float | None = None,
    wrist_x: float | None = None,
    lip: float = 0.0,
    seam_tol: float = 0.005,
    max_influences: int = 4,
    parts: str | Sequence[str] | None = None,
    weapon_type: str = "auto",
    pivot: str | None = None,
    sockets: bool | str | Sequence[str] | None = None,
    attach: str | None = None,
    to: str | None = None,
    socket: str | None = None,
    bone: str | None = None,
    attach_method: str = "constraint",
    plane_co: Sequence[float] | str | None = None,
    plane_no: Sequence[float] | str = (0.0, 0.0, 1.0),
    cap_cut: bool = True,
    cap_material: str | None = None,
    part_name: str = "Severed",
    kerf: float = 0.0012,
    region_radius: float | None = None,
    seed: int = 42,
    shards: int = 8,
    inner_material: str | None = None,
    fracture_gap: float = 0.0012,
    intact_collection: str = "Intact",
    fractured_collection: str = "Fractured",
    exploded: float | None = None,
    exploded_collection: str = "PREVIEW_Exploded",
    exploded_offset: Sequence[float] | str | None = None,
    guide_lines: bool = False,
    keep_source: bool = False,
) -> dict[str, object]:
    """Execute modular character, weapon, prop, or monster part separation, seam locking, sockets, and exploded views."""

    if mode not in MODES:
        raise ValueError(f"invalid mode {mode!r} (valid: {MODES})")
    if split_by not in SPLIT_BY_MODES:
        raise ValueError(f"invalid split_by {split_by!r} (valid: {SPLIT_BY_MODES})")
    if weapon_type not in WEAPON_TYPES:
        raise ValueError(f"invalid weapon_type {weapon_type!r} (valid: {WEAPON_TYPES})")
    if pivot is not None and pivot not in PIVOT_MODES:
        raise ValueError(f"invalid pivot {pivot!r} (valid: {PIVOT_MODES})")
    if attach_method not in ATTACH_METHODS:
        raise ValueError(f"invalid attach_method {attach_method!r} (valid: {ATTACH_METHODS})")

    if mode != "dismember":  # The two-sided cut owns its failure/context boundary.
        bx.object_mode()

    # Standalone attachment shortcut when --attach is called without target split objects
    if attach and objects is None and mode == "prop" and exploded is None:
        att_info = _attach_item(attach, to, socket, bone, method=attach_method)
        return {"ok": True, "mode": "attach", "attached": att_info}

    obs = [o for o in bx.objects(objects, types=("MESH",)) if not o.get("part_split_preview")]
    if not obs:
        raise ValueError("no target mesh objects found")

    eff_asset = _strip_known_prefix(asset_name) if asset_name else _strip_known_prefix(obs[0].name)
    has_rig = any(_find_armature(o) is not None for o in obs)
    eff_prefix = prefix if prefix is not None else ("SK_" if (mode == "character" or has_rig) else "SM_")

    want_sockets = False
    socket_filter: list[str] | None = None
    if sockets is True:
        want_sockets = True
    elif isinstance(sockets, str):
        want_sockets = True
        socket_filter = _parse_name_list(sockets) or None
    elif isinstance(sockets, Sequence):
        want_sockets = True
        socket_filter = _parse_name_list(sockets) or None

    exp_off_vec = _parse_vec3(exploded_offset, "--exploded-offset")
    part_objs: list[bpy.types.Object] = []
    res: dict[str, object]

    if mode == "lock_seams":
        res = _lock_seams(obs, seam_tol=float(seam_tol), max_influences=int(max_influences))
        part_objs = obs

    elif mode == "character":
        if len(obs) != 1:
            raise ValueError(f"--mode character expects 1 source character/armor mesh, got {[o.name for o in obs]}")
        slot_list = _parse_name_list(slots)
        char_res = _split_character(
            obs[0],
            slot_names=slot_list,
            split_by=split_by,
            neck_z=neck_z,
            waist_z=waist_z,
            ankle_z=ankle_z,
            arm_x=arm_x,
            wrist_x=wrist_x,
            lip=float(lip),
            seam_tol=float(seam_tol),
            max_influences=int(max_influences),
            asset_name=eff_asset,
            prefix=eff_prefix,
            keep_source=bool(keep_source),
        )
        part_objs = char_res.pop("part_objects")
        # Refresh posed seam gap after restoring any live pose on the armature!
        if len(part_objs) >= 2:
            posed_check = _lock_seams(part_objs, seam_tol=max(float(seam_tol), 1e-4), max_influences=int(max_influences))
            char_res["seam_locking"]["max_posed_seam_gap_m"] = posed_check["max_posed_seam_gap_m"]
        res = char_res

    elif mode == "dismember":
        if len(obs) != 1:
            raise ValueError(f"--mode dismember expects 1 source mesh, got {[o.name for o in obs]}")
        p_co_vec = _parse_vec3(plane_co, "--plane-co")
        p_no_vec = _parse_vec3(plane_no, "--plane-no")
        assert p_no_vec is not None
        dis_res = _split_dismember(
            obs[0],
            plane_co=p_co_vec,
            plane_no=p_no_vec,
            cap_cut=bool(cap_cut),
            cap_material=cap_material,
            part_name=part_name,
            kerf=float(kerf),
            region_radius=region_radius,
            max_influences=int(max_influences),
            asset_name=eff_asset,
            prefix=eff_prefix,
            keep_source=bool(keep_source),
        )
        part_objs = dis_res.pop("part_objects")
        res = dis_res

    elif mode == "fracture":
        if len(obs) != 1:
            raise ValueError(f"--mode fracture expects 1 source mesh, got {[o.name for o in obs]}")
        frac_res = _split_voronoi_fracture(
            obs[0],
            shards=int(shards),
            seed=int(seed),
            inner_material=inner_material or cap_material,
            fracture_gap=float(fracture_gap),
            intact_collection=str(intact_collection),
            fractured_collection=str(fractured_collection),
            asset_name=eff_asset,
            prefix=eff_prefix,
            keep_source=bool(keep_source),
        )
        part_objs = frac_res.pop("part_objects")
        res = frac_res

    elif mode == "exploded":
        part_objs = obs
        eff_exp = float(exploded) if (exploded is not None and exploded > 0.0) else 0.35
        exploded = eff_exp
        res = {
            "ok": True,
            "mode": "exploded",
            "parts": [o.name for o in part_objs],
        }

    else:
        eff_pivot = pivot if pivot is not None else ("socket" if mode == "weapon" else "world")
        explicit_parts = _parse_name_list(parts)
        part_objs = _split_weapon_or_prop(
            obs,
            mode=mode,
            weapon_type=weapon_type,
            explicit_parts=explicit_parts,
            pivot_mode=eff_pivot,
            asset_name=eff_asset,
            prefix=eff_prefix,
            max_influences=int(max_influences),
            keep_source=bool(keep_source),
        )
        res = {
            "ok": True,
            "mode": mode,
            "pivot": eff_pivot,
            "parts": [o.name for o in part_objs],
            "origins": {o.name: bx.r(tuple(o.matrix_world.translation), 4) for o in part_objs},
        }

    if want_sockets and part_objs:
        res["sockets"] = _build_sockets(mode, part_objs, socket_filter, weapon_type=weapon_type)

    if attach:
        res["attached"] = _attach_item(attach, to, socket, bone, method=attach_method)

    if exploded is not None and float(exploded) > 0.0 and part_objs:
        res["exploded"] = _build_exploded_preview(
            part_objs,
            factor=float(exploded),
            collection_name=exploded_collection,
            offset_override=exp_off_vec,
            guide_lines=bool(guide_lines),
        )

    # Keep only the real deliverable export parts selected so downstream tools (e.g. qa_check.py)
    # inspect deliverable parts rather than PREVIEW_Exploded helpers when --objects is omitted.
    if part_objs:
        bx.select_only(part_objs)

    return res


if __name__ == "__main__":
    p = bx.add_common(bx.parser(__doc__))
    p.add_argument("--mode", default="prop", choices=MODES, help="separation or locking mode")
    p.add_argument("--asset-name", default=None, help="base asset name override for SM_/SK_ naming")
    p.add_argument("--prefix", default=None, help="object prefix override (default: SK_ if rigged/character else SM_)")
    p.add_argument("--slots", nargs="+", default="head,torso,hands,legs,feet",
                   help="character equipment slots (comma- or space-separated)")
    p.add_argument("--split-by", default="auto", choices=SPLIT_BY_MODES,
                   help="character slot partitioning method (auto|planes|groups|materials)")
    p.add_argument("--neck-z", type=float, default=None, help="character neck Z cut plane in meters")
    p.add_argument("--waist-z", type=float, default=None, help="character waist Z cut plane in meters")
    p.add_argument("--ankle-z", type=float, default=None, help="character ankle Z cut plane in meters")
    p.add_argument("--arm-x", "--shoulder-x", dest="arm_x", type=float, default=None,
                   help="character shoulder/arm |X| cut plane in meters")
    p.add_argument("--wrist-x", type=float, default=None, help="character wrist |X| cut plane in meters")
    p.add_argument("--lip", type=float, default=0.0,
                   help="inward anti-gap lip collar width in meters (e.g. 0.0025 for 2.5 mm)")
    p.add_argument("--seam-tol", type=float, default=0.005,
                   help="seam-ring vertex matching tolerance in meters (default: 0.005)")
    p.add_argument("--max-influences", type=int, default=4,
                   help="max deform bone influences per vertex (default: 4)")
    p.add_argument("--parts", nargs="+", default=None,
                   help="explicit sub-part role names for weapon/prop/by_loose")
    p.add_argument("--weapon-type", default="auto", choices=WEAPON_TYPES,
                   help="weapon classification profile (auto|melee|ranged)")
    p.add_argument("--pivot", default=None, choices=PIVOT_MODES,
                   help="part pivot convention (socket|world|bottom|centroid)")
    p.add_argument("--sockets", nargs="*", default=None,
                   help="create standardized SOCKET_* Empty hierarchy (optionally filter socket names)")
    p.add_argument("--attach", default=None, help="item object name to attach to a target socket or bone")
    p.add_argument("--to", default=None, help="target character/rig/weapon object name for --attach")
    p.add_argument("--socket", default=None, help="target SOCKET_* Empty or bone name for --attach")
    p.add_argument("--bone", default=None, help="optional Armature pose bone subtarget for --attach")
    p.add_argument("--attach-method", default="constraint", choices=ATTACH_METHODS,
                   help="attachment mechanism: CHILD_OF constraint (default) or bone/object parent")
    p.add_argument("--plane-co", nargs="+", default=None,
                   help="dismember bisect plane point [X Y Z] in world meters")
    p.add_argument("--plane-no", nargs="+", default=(0.0, 0.0, 1.0),
                   help="dismember bisect plane normal [X Y Z] pointing toward severed part")
    cap_grp = p.add_mutually_exclusive_group()
    cap_grp.add_argument("--cap-cut", dest="cap_cut", action="store_true", default=True,
                         help="fill + UV-unwrap interior cross-section caps on dismember cuts (default)")
    cap_grp.add_argument("--no-cap-cut", dest="cap_cut", action="store_false",
                         help="leave dismember bisect cross-sections uncapped")
    p.add_argument("--cap-material", default=None,
                   help="material name assigned to capped dismember cross-sections")
    p.add_argument("--part-name", default="Severed",
                   help="suffix for the severed piece in --mode dismember (default: Severed)")
    p.add_argument("--kerf", type=float, default=0.0012,
                   help="fracture clearance in meters between stump and severed caps (default: 0.0012)")
    p.add_argument("--region-radius", type=float, default=None,
                   help="restrict dismember cut to connected limb island within radius of --plane-co")
    p.add_argument("--seed", type=int, default=42,
                   help="deterministic RNG seed for --mode fracture (default: 42)")
    p.add_argument("--shards", type=int, default=8,
                   help="target 3D Voronoi shard count for --mode fracture (default: 8)")
    p.add_argument("--inner-material", default=None,
                   help="interior fracture cap material name for --mode fracture")
    p.add_argument("--fracture-gap", type=float, default=0.0012,
                   help="kerf clearance in meters between Voronoi shards (default: 0.0012)")
    p.add_argument("--intact-collection", default="Intact",
                   help="collection name for intact clone in --mode fracture (default: Intact)")
    p.add_argument("--fractured-collection", default="Fractured",
                   help="collection name for fractured shards in --mode fracture (default: Fractured)")
    p.add_argument("--exploded", type=float, default=None,
                   help="build color-coded exploded preview duplicates with separation factor (e.g. 0.35)")
    p.add_argument("--exploded-collection", default="PREVIEW_Exploded",
                   help="collection name for exploded preview duplicates (default: PREVIEW_Exploded)")
    p.add_argument("--exploded-offset", nargs="+", default=None,
                   help="world [X Y Z] offset for exploded assembly center (default: auto side-by-side +X)")
    p.add_argument("--guide-lines", action="store_true",
                   help="add thin connector guide cylinders in PREVIEW_Exploded")
    p.add_argument("--keep-source", action="store_true",
                   help="keep original unsplit mesh hidden instead of deleting it")
    bx.cli(run, p)
