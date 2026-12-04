"""Validate an armature and its skinned meshes for game export; optional safe deform-weight cleanup (Blender 5.3+).

Skeleton checks: applied transforms, single hierarchy root at origin, zero-length bones,
L/R mirror pairs and mirrored roll, active constraints on deform bones (need baking),
deform bone count, optional generic humanoid biped coverage (--profile humanoid).
Skin checks: unweighted vertices, >N deform influences, non-normalized weights, weights on
root/non-deform bones, non-bone vertex groups, sampled L/R weight asymmetry.
--fix operates strictly on deform-bone vertex groups (prune, cap to --limit, normalize),
NEVER deletes non-bone utility vertex groups (such as Hidden_* Mask, region, scalp, or outline
groups), and preflights ALL target meshes with the shared utility-group conflict detector before
mutating weights (refusing upfront when an active deform bone collides with Cloth/SoftBody/GN
Named Attribute/modifier/shape-key vertex-group consumers). Before writing weights, a requested mesh
whose data is also skinned by an unrequested object on another armature, or on this armature at a
placement no requested object has, gets its own copy (reported as `isolated_mesh_from`), so that
object's weights and pose stay unchanged.

Usage:
  blender -b f.blend -P rig_check.py -- --armature GAME_RIG [--meshes Body]
      [--profile game|humanoid] [--fix] [--limit 4] [--clean 0.01] [--save out.blend]
  MCP: import rig_check; rig_check.run(armature="GAME_RIG", profile="humanoid", limit=4)
"""
from __future__ import annotations

import os
import re
import sys

import bpy
from mathutils import Vector
from mathutils.kdtree import KDTree

sys.dont_write_bytecode = True  # before the first local import on a raw Blender -P invocation
sys.path.insert(0, os.path.dirname(__file__))
import _bpyx as bx  # noqa: E402

HUMANOID_SLOTS: dict[str, str] = {
    "Hips": r"hips|pelvis$|^spine$|root_?hips",
    "Spine": r"spine(\.001|_01|1)?$|^spine$",
    "Head": r"head$|^spine\.006$",
    "LeftUpperLeg": r"(thigh|upleg|upperleg|upper_leg)[._]?l|left.?(up|upper).?leg",
    "LeftLowerLeg": r"(shin|calf|^leg|lowerleg|lower_leg)[._]?l|left.?(lower)?leg$",
    "LeftFoot": r"foot[._]?l|left.?foot",
    "RightUpperLeg": r"(thigh|upleg|upperleg|upper_leg)[._]?r|right.?(up|upper).?leg",
    "RightLowerLeg": r"(shin|calf|lowerleg|lower_leg)[._]?r|right.?(lower)?leg$",
    "RightFoot": r"foot[._]?r|right.?foot",
    "LeftUpperArm": r"(upper_?arm|upperarm|^arm)[._]?l|left.?arm",
    "LeftLowerArm": r"(forearm|lowerarm|lower_arm)[._]?l|left.?fore.?arm",
    "LeftHand": r"hand[._]?l|left.?hand",
    "RightUpperArm": r"(upper_?arm|upperarm|^arm)[._]?r|right.?arm",
    "RightLowerArm": r"(forearm|lowerarm|lower_arm)[._]?r|right.?fore.?arm",
    "RightHand": r"hand[._]?r|right.?hand",
}


def _mirror_name(name: str) -> str | None:
    for left, right in (
        (".L", ".R"), ("_L", "_R"), (".l", ".r"), ("_l", "_r"), ("Left", "Right"), ("left", "right"),
    ):
        if left in name:
            return name.replace(left, right)
        if right in name:
            return name.replace(right, left)
    return None


def _referenced_vertex_groups(ob) -> set[str]:
    """Collect ALL utility vertex-group names referenced on `ob` via shared bind_mesh detector."""
    from bind_mesh import _referenced_utility_groups
    return _referenced_utility_groups(ob)


def _has_unapplied_rot_or_scale(ob, tol: float = 1e-4) -> bool:
    for mat in (ob.matrix_local, ob.matrix_basis):
        m3 = mat.to_3x3()
        for r in range(3):
            for c in range(3):
                want = 1.0 if r == c else 0.0
                if abs(m3[r][c] - want) > tol:
                    return True
    return False


def run(
    armature: str | None = None,
    meshes=None,
    profile: str = "game",
    fix: bool = False,
    limit: int = 4,
    clean: float = 0.01,
) -> dict:
    bx.object_mode()
    if not armature:
        raise ValueError("--armature is required")
    arm = bpy.data.objects[armature]
    if arm.type != "ARMATURE":
        raise ValueError(f"{armature!r} is not an ARMATURE")

    bpy.context.view_layer.update()
    bones = arm.data.bones
    errors: list[str] = []
    warnings: list[str] = []

    if _has_unapplied_rot_or_scale(arm):
        errors.append(
            f"armature object transform not applied (scale={bx.r(arm.matrix_local.to_scale())}, "
            f"quat={bx.r(arm.matrix_local.to_quaternion())})"
        )

    roots = [b for b in bones if b.parent is None]
    deform = [b for b in bones if b.use_deform]
    active_roots = [b for b in roots if b.use_deform or b.children]
    if len(active_roots) > 1:
        warnings.append(f"{len(active_roots)} root bones {[b.name for b in active_roots][:5]} - prefer one hierarchy root")
    if roots and (arm.matrix_world @ roots[0].head_local).length > 1e-3:
        warnings.append(f"root bone {roots[0].name!r} not at world origin")

    zero = [b.name for b in bones if b.length < 1e-5]
    if zero:
        errors.append(f"zero-length bones: {zero[:10]}")

    unpaired: list[str] = []
    roll_bad: list[str] = []
    for b in bones:
        mir = _mirror_name(b.name)
        if mir and mir != b.name:
            if mir not in bones:
                unpaired.append(b.name)
            elif b.name < mir:
                za, zb = b.z_axis, bones[mir].z_axis
                if abs(za.x + zb.x) > 0.05 or abs(za.y - zb.y) > 0.05 or abs(za.z - zb.z) > 0.05:
                    roll_bad.append(b.name)
    if unpaired:
        warnings.append(f"L/R bones without mirror partner: {unpaired[:10]}")
    if roll_bad:
        warnings.append(f"asymmetric bone roll vs mirror: {roll_bad[:10]} (recalc roll / symmetrize)")

    constrained = [
        pb.name for pb in arm.pose.bones
        if arm.data.bones[pb.name].use_deform and any(not c.mute and c.enabled for c in pb.constraints)
    ]
    if constrained:
        warnings.append(f"{len(constrained)} deform bones have active constraints - bake animation before export")

    if len(deform) > 256:
        warnings.append(f"{len(deform)} deform bones exceeds typical real-time skeleton budget (<=256)")

    prof_info: dict[str, object] = {}
    if profile == "humanoid":
        def_names_list = [b.name for b in deform]
        mapped: dict[str, str | None] = {}
        for slot_name, pattern in HUMANOID_SLOTS.items():
            mapped[slot_name] = next(
                (n for n in def_names_list if re.search(pattern, n, re.I) and n not in mapped.values()),
                None,
            )
        missing_slots = [k for k, v in mapped.items() if v is None]
        prof_info["humanoid_map"] = mapped
        if missing_slots:
            warnings.append(f"missing core humanoid slots: {missing_slots}")

    mesh_names = [meshes] if isinstance(meshes, str) else meshes
    obs = bx.objects(mesh_names) if mesh_names else [
        o for o in bpy.data.objects
        if o.type == "MESH" and any(m.type == "ARMATURE" and m.object == arm for m in o.modifiers)
    ]

    deform_names = {b.name for b in deform}
    root_names = {b.name for b in roots}
    skin: dict[str, dict[str, object]] = {}

    # Shared non-mutating conflict preflight across ALL target meshes BEFORE any --fix weight cleanup.
    from bind_mesh import cleanup, find_deform_utility_conflicts
    conflict_errors: list[str] = []
    mesh_conflicts: dict[str, list[str]] = {}
    for ob in obs:
        if not any(m.type == "ARMATURE" and m.object == arm for m in ob.modifiers):
            msg = f"{ob.name}: no Armature modifier bound to {arm.name!r}"
            conflict_errors.append(msg)
            errors.append(msg)
        conflicts, has_amb = find_deform_utility_conflicts(ob, arm)
        if conflicts:
            mesh_conflicts[ob.name] = conflicts
            amb_note = " (or ambiguous dynamic GeometryNodes Named Attribute reader)" if has_amb else ""
            msg = (
                f"{ob.name}: active deform bone(s) {conflicts} collide with utility vertex group consumer(s) "
                f"(modifier, Cloth/SoftBody settings, GeometryNodes attribute/Named Attribute{amb_note}, or shape key)"
            )
            conflict_errors.append(msg)
            errors.append(msg)

    applied_fix = False
    isolated: dict[str, list[str]] = {}
    if fix and not conflict_errors:
        from bind_mesh import apply_mesh_isolation, plan_mesh_isolation
        # Weights live on the mesh data: an unrequested object sharing it but skinned to another armature, or
        # to this one at another placement, gets split off first (as bind_mesh does). Normalizing does not
        # depend on placement, so requested users of one mesh keep sharing it.
        iso_plan = plan_mesh_isolation(obs, arm, by_transform=False)
        apply_mesh_isolation(obs, iso_plan)
        isolated = {name: entry["from"] for name, entry in iso_plan.items()}
        for ob in obs:
            # Operate strictly on deform-bone groups; NEVER delete non-bone utility vertex groups.
            cleanup(ob, limit=limit, clean=clean, armature=arm)
        applied_fix = True

    for ob in obs:
        if _has_unapplied_rot_or_scale(ob):
            errors.append(
                f"{ob.name}: mesh transform not applied (scale={bx.r(ob.scale)}, "
                f"local_scale={bx.r(ob.matrix_local.to_scale())}, quat={bx.r(ob.matrix_local.to_quaternion())})"
            )
        elif (ob.matrix_world.translation - arm.matrix_world.translation).length > 1e-4:
            warnings.append(
                f"{ob.name}: mesh origin differs from armature origin (local_loc={bx.r(ob.matrix_local.translation)})"
            )

        gi = {g.index: g.name for g in ob.vertex_groups}
        verts = ob.data.vertices
        unw = over = unnorm = on_root = on_nondeform = 0
        deform_ids = {i for i,n in gi.items() if n in deform_names}
        root_ids = {i for i,n in gi.items() if n in root_names and n not in deform_names}
        other_ids = {i for i,n in gi.items() if n in bones and n not in deform_names}
        for v in verts:
            dws = []
            has_root = has_other = False
            for g in v.groups:
                weight = g.weight
                if weight > 1e-4:
                    idx = g.group
                    if idx in deform_ids:
                        dws.append(weight)
                    else:
                        has_root |= idx in root_ids
                        has_other |= idx in other_ids
            unw += not dws
            over += len(dws) > limit
            unnorm += bool(dws) and abs(sum(dws) - 1.0) > 0.01
            on_root += has_root
            on_nondeform += has_other

        refs = _referenced_vertex_groups(ob)
        non_bone_all = [g.name for g in ob.vertex_groups if g.name not in bones]
        utility_groups = [n for n in non_bone_all if n in refs]
        unmatched_non_bone = [n for n in non_bone_all if n not in refs]
        empty_deform = [n for n in deform_names if n not in ob.vertex_groups]

        asym = 0
        if len(verts) > 0:
            kd = KDTree(len(verts))
            for v in verts:
                kd.insert(v.co, v.index)
            kd.balance()
            step = max(1, len(verts) // 2000)
            seen_pairs: set[tuple[int, int]] = set()
            for i in range(0, len(verts), step):
                v = verts[i]
                wa = {
                    gi.get(g.group): g.weight
                    for g in v.groups
                    if gi.get(g.group) in deform_names and g.weight > 1e-4
                }
                if abs(v.co.x) <= 1e-4:
                    if (i, i) in seen_pairs:
                        continue
                    seen_pairs.add((i, i))
                    for n, w in wa.items():
                        m = _mirror_name(n) if n else None
                        if m and m != n and abs(w - wa.get(m, 0.0)) > 0.1:
                            asym += 1
                            break
                    continue

                mir_co = Vector((-v.co.x, v.co.y, v.co.z))
                _, j, dist = kd.find(mir_co)
                if j is None or dist > 1e-3:
                    continue
                pair = (min(i, j), max(i, j))
                if pair in seen_pairs:
                    continue
                seen_pairs.add(pair)
                wb = {
                    gi.get(g.group): g.weight
                    for g in verts[j].groups
                    if gi.get(g.group) in deform_names and g.weight > 1e-4
                }
                union_bones = {n for n in wa if n} | {(_mirror_name(k) or k) for k in wb if k}
                for n in union_bones:
                    m = _mirror_name(n) or n
                    if abs(wa.get(n, 0.0) - wb.get(m, 0.0)) > 0.1:
                        asym += 1
                        break

        skin[ob.name] = {
            "verts": len(verts),
            "unweighted": unw,
            f"over_{limit}": over,
            "not_normalized": unnorm,
            "weights_on_root": on_root,
            "weights_on_nondeform": on_nondeform,
            "utility_groups_preserved": utility_groups[:10],
            "groups_without_bone": unmatched_non_bone[:10],
            "asymmetric_verts_sampled": asym,
            "deform_bones_without_group": len(empty_deform),
        }
        if unw:
            errors.append(f"{ob.name}: {unw} unweighted vertices")
        if over:
            errors.append(f"{ob.name}: {over} vertices exceed {limit} deform influences")
        if unnorm:
            warnings.append(f"{ob.name}: {unnorm} vertices have non-normalized deform weights")
        if on_nondeform:
            warnings.append(f"{ob.name}: {on_nondeform} vertices weighted to non-deform bones")
        if unmatched_non_bone:
            warnings.append(
                f"{ob.name}: non-bone vertex groups preserved (not deleted by --fix): {unmatched_non_bone[:5]}"
            )
        if asym:
            warnings.append(f"{ob.name}: ~{asym} sampled vertices have asymmetric L/R weights")

    res: dict[str, object] = {
        "ok": not (fix and conflict_errors),
        "pass": not errors,
        "armature": arm.name,
        "bones": len(bones),
        "deform_bones": len(deform),
        "errors": errors,
        "warnings": warnings,
        "profile": prof_info,
        "skin": skin,
        "fixed": applied_fix,
    }
    if isolated:
        res["isolated_mesh_from"] = isolated
    if mesh_conflicts:
        res["utility_conflicts"] = mesh_conflicts
    if conflict_errors:
        if fix:
            res["error"] = "; ".join(conflict_errors)
    return res


if __name__ == "__main__":
    p = bx.parser(__doc__)
    p.add_argument("--armature", required=True)
    p.add_argument("--meshes", nargs="*", default=None)
    p.add_argument("--profile", default="game", choices=["game", "humanoid"])
    p.add_argument("--fix", action="store_true")
    p.add_argument("--limit", type=int, default=4)
    p.add_argument("--clean", type=float, default=0.01)
    p.add_argument("--save", default=None)
    bx.cli(run, p)
