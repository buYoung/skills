"""Retarget an animated skeleton onto another rig into a Blender 5.x Layered Action (constraint-free).

Applies each mapped source bone's world-space rotation delta from rest onto the target bone's
rest orientation (independent of bone roll, local axes, or object transform), distributes
longitudinal limb twist across intermediate `.001`/twist bones (50% split by default), supports
T-pose -> A-pose rest calibration (`--auto-align-rest` or `--ref-frame N`), and transfers hips
translation scaled by translation-invariant deform-skeleton hip height. Writes quaternion
keyframes directly into a Blender 5.x ActionSlot and channelbag via bpy_extras.anim_utils.

Safety guarantees:
- Preflights target Action and ActionSlot ownership (`generated_by`, `generated_target`,
  `generated_slot_handle`) and per-slot external users (`bpy.data.user_map`): updates ONLY the
  owned target slot's channelbag in place (preserving any artist custom slots in the same Action),
  and refuses before mutation if an unowned Action, shared target slot, or untagged non-target slot
  would be affected.
- Mutes ONLY verified owned follow constraints registered in `target["game_follow_constraints"]`
  (matching exact bone, constraint name, target, and subtarget), never touching artist `Copy_*`
  constraints.

Usage:
  blender -b f.blend -P retarget.py -- --source Mocap --target GAME_RIG [--map auto|map.json]
      [--action SrcClip] [--frames 1 120] [--ref-frame N] [--auto-align-rest]
      [--twist-split 0.5] [--in-place] [--name Walk] [--save out.blend]
  blender -b f.blend -P retarget.py -- --source Mocap --target GAME_RIG --show-map
  MCP: import retarget; retarget.run(source="Mocap", target="GAME_RIG", name="Walk")
"""
from __future__ import annotations

import json
import math
import os
import re
import sys

import bpy
from bpy_extras import anim_utils
from mathutils import Matrix, Quaternion, Vector

sys.dont_write_bytecode = True  # before the first local import on a raw Blender -P invocation
sys.path.insert(0, os.path.dirname(__file__))
import _bpyx as bx  # noqa: E402

GENERATOR_ID = "retarget"
SLOT_HANDLE_KEY = "generated_slot_handle"
SLOT_IDENT_KEY = "generated_slot_identifier"
MUTED_FOLLOW_KEY = "bake_action_muted_follow"
FOLLOW_REGISTRY_KEY = "game_follow_constraints"

CANON = {
    "hips": "hips", "pelvis": "hips", "root": None, "neck": "neck", "head": "head",
    "shoulder": "shoulder", "clavicle": "shoulder", "collar": "shoulder",
    "upperarm": "upperarm", "arm": "upperarm", "uparm": "upperarm",
    "forearm": "forearm", "lowerarm": "forearm", "elbow": "forearm",
    "hand": "hand", "wrist": "hand",
    "thigh": "thigh", "upleg": "thigh", "upperleg": "thigh", "hip": "thigh",
    "shin": "shin", "leg": "shin", "calf": "shin", "lowerleg": "shin", "knee": "shin",
    "foot": "foot", "ankle": "foot", "toe": "toe", "toebase": "toe", "toes": "toe", "ball": "toe",
}
SPINE_RE = re.compile(r"^(spine\d*|chest|upperchest|torso|abdomen|back)$")
TWIST_RE = re.compile(r"(\.00\d$|twist)", re.I)
LIMB_TWIST_PARTS = {"upperarm", "forearm", "thigh", "shin"}
ALIGN_LIMB_PARTS = {"shoulder", "upperarm", "forearm", "hand", "thigh", "shin"}


def _split_name(name: str) -> tuple[str, str]:
    n = re.sub(r"^(mixamorig\d*:|def[-_]|org[-_]|cc_base_|bip0?1[ _]?|b_|bn_)", "", name.lower())
    side = ""
    for pat, s in (
        (r"(^left|left$|^l[_.]|[_.]l$|\.l\.|_l_)", "L"),
        (r"(^right|right$|^r[_.]|[_.]r$|\.r\.|_r_)", "R"),
    ):
        if re.search(pat, n):
            side = s
            n = re.sub(pat, "", n)
            break
    n = n.replace("left", "").replace("right", "")
    core = re.sub(r"[^a-z0-9]", "", n)
    core = re.sub(r"0+(\d)", r"\1", core)
    return core, side


def _skeleton_bones(arm) -> list:
    deform = [b for b in arm.data.bones if b.use_deform]
    if deform:
        return deform
    filtered = [
        b for b in arm.data.bones
        if not b.name.lower().startswith(("mch-", "org-", "wgt-", "vis_"))
    ]
    return filtered or list(arm.data.bones)


def _extract_parts(arm) -> tuple[dict[tuple[str, str], str], list[str]]:
    out: dict[tuple[str, str], str] = {}
    spine = []
    cand_bones = _skeleton_bones(arm)
    # Prefer primary segment bones before .001/twist subdivisions for canonical limb roots.
    ordered_cands = sorted(cand_bones, key=lambda b: (bool(TWIST_RE.search(b.name)), len(b.parent_recursive)))
    for b in ordered_cands:
        core, side = _split_name(b.name)
        if SPINE_RE.match(core) and not side:
            spine.append(b)
            continue
        if TWIST_RE.search(b.name):
            continue
        part = CANON.get(core) or CANON.get(re.sub(r"\d+$", "", core))
        if part == "hips" and side:
            continue
        if part and (part, side) not in out:
            out[(part, side)] = b.name
    spine.sort(key=lambda b: len(b.parent_recursive))
    spine_names = [b.name for b in spine]
    if ("hips", "") not in out and len(spine_names) >= 2:
        out[("hips", "")] = spine_names.pop(0)
    if ("head", "") not in out and len(spine_names) >= 5:
        head_b = spine_names.pop(-1)
        out[("head", "")] = head_b
        if ("neck", "") not in out and len(spine_names) >= 4:
            out[("neck", "")] = spine_names.pop(-1)
            # On Rigify 7-bone human spines (spine..spine.006), spine.004 is lower neck (super_head), not chest.
            if (
                len(spine_names) >= 4
                and _split_name(head_b)[0] == "spine6"
                and _split_name(spine_names[-1])[0] == "spine4"
            ):
                out[("neck_lower", "")] = spine_names.pop(-1)
    return out, spine_names


def _auto_map_details(src, tgt) -> tuple[dict[str, str], str | None, dict[str, float]]:
    sp, ss = _extract_parts(src)
    tp, ts = _extract_parts(tgt)
    mapping = {tb: sp[k] for k, tb in tp.items() if k in sp}
    partial_weights: dict[str, float] = {}
    if ("neck_lower", "") in tp and ("neck_lower", "") not in sp and ("neck", "") in sp:
        nl = tp[("neck_lower", "")]
        mapping[nl] = sp[("neck", "")]
        partial_weights[nl] = 0.5
    for i, tb in enumerate(ts):
        if ss:
            mapping[tb] = ss[round(i * (len(ss) - 1) / max(1, len(ts) - 1))]
    src_norm = {_split_name(b.name): b.name for b in _skeleton_bones(src)}
    for b in _skeleton_bones(tgt):
        key = _split_name(b.name)
        if b.name not in mapping and key in src_norm:
            mapping[b.name] = src_norm[key]
    return mapping, tp.get(("hips", "")), partial_weights


def auto_map(src, tgt) -> tuple[dict[str, str], str | None]:
    mapping, hips, _ = _auto_map_details(src, tgt)
    return mapping, hips


def _quat(mat: Matrix) -> Quaternion:
    return mat.to_3x3().normalized().to_quaternion()


def _decompose_y_twist(q: Quaternion) -> tuple[Quaternion, Quaternion]:
    """Decompose local bone rotation `q` into `q_swing @ q_twist_y` around longitudinal local +Y."""
    qn = q.normalized()
    if qn.w < 0.0:
        qn.negate()
    qt = Quaternion((qn.w, 0.0, qn.y, 0.0))
    if qt.magnitude <= 1e-8:
        qt = Quaternion((1.0, 0.0, 0.0, 0.0))
    else:
        qt.normalize()
        if qt.w < 0.0:
            qt.negate()
    qs = (qn @ qt.inverted()).normalized()
    return qs, qt


def _detect_twist_chains(tgt, bmap: dict[str, str]) -> dict[str, tuple[str, str | None, bool]]:
    """Map `seg_bone -> (twist_child, mapped_distal_child, carry_distal_twist)` for unmapped `.001`/twist bones."""
    chains: dict[str, tuple[str, str | None, bool]] = {}
    for seg_name in bmap:
        seg_b = tgt.data.bones.get(seg_name)
        if seg_b is None:
            continue
        core, _ = _split_name(seg_name)
        part = CANON.get(core) or CANON.get(re.sub(r"\d+$", "", core))
        if part not in LIMB_TWIST_PARTS:
            continue
        seg_vec = seg_b.tail_local - seg_b.head_local
        if seg_vec.length <= 1e-6:
            continue
        seg_dir = seg_vec.normalized()
        tw_cand = None
        for ch in seg_b.children:
            if ch.name in bmap or not ch.use_deform:
                continue
            ch_vec = ch.tail_local - ch.head_local
            if ch_vec.length <= 1e-6:
                continue
            if TWIST_RE.search(ch.name) and seg_dir.dot(ch_vec.normalized()) > 0.85:
                tw_cand = ch
                break
        if tw_cand is None:
            continue
        distal = next((c.name for c in tw_cand.children if c.name in bmap), None)
        carry_distal = part in ("forearm", "shin") and distal is not None
        chains[seg_name] = (tw_cand.name, distal, carry_distal)
    return chains


def _resolve_path(path: str) -> str:
    if path.startswith("//") and not bpy.data.filepath:
        return os.path.abspath(path[2:])
    return os.path.abspath(bpy.path.abspath(path))


def _rest_hips_height(arm, hips_bone: str) -> float:
    """Rest-pose hip elevation above the rig's lowest deform/skeleton bone point (ignores pole/widget bones)."""
    lin = arm.matrix_world.to_3x3()
    hips_z = (lin @ arm.data.bones[hips_bone].head_local).z
    skel = [b for b in _skeleton_bones(arm) if b.name.lower() != "root"] or list(arm.data.bones)
    ref_z = min((lin @ pt).z for b in skel for pt in (b.head_local, b.tail_local))
    height = hips_z - ref_z
    if abs(height) > 1e-6:
        return height
    return abs(hips_z)


def _auto_align_source_rest(
    src,
    tgt,
    bmap: dict[str, str],
    s_rest_w: dict[str, Quaternion],
) -> dict[str, float]:
    """Calibrate `s_rest_w` for T-pose <-> A-pose differences by aligning rest limb shaft directions."""
    sp, _ = _extract_parts(src)
    tp, _ = _extract_parts(tgt)
    src_lin = src.matrix_world.to_3x3()
    tgt_lin = tgt.matrix_world.to_3x3()

    # Align overall horizontal facing first if left-right shoulder vector differs in world yaw.
    q_yaw = Quaternion((1.0, 0.0, 0.0, 0.0))
    if ("upperarm", "L") in sp and ("upperarm", "R") in sp and ("upperarm", "L") in tp and ("upperarm", "R") in tp:
        vs_lr = src_lin @ (
            src.data.bones[sp[("upperarm", "L")]].head_local - src.data.bones[sp[("upperarm", "R")]].head_local
        )
        vt_lr = tgt_lin @ (
            tgt.data.bones[tp[("upperarm", "L")]].head_local - tgt.data.bones[tp[("upperarm", "R")]].head_local
        )
        vs_xy = Vector((vs_lr.x, vs_lr.y, 0.0))
        vt_xy = Vector((vt_lr.x, vt_lr.y, 0.0))
        if vs_xy.length > 1e-5 and vt_xy.length > 1e-5:
            q_yaw = vs_xy.normalized().rotation_difference(vt_xy.normalized())

    part_by_tgt = {bname: part for (part, _), bname in tp.items()}
    aligned_deg: dict[str, float] = {}
    updated: set[str] = set()
    for tb, sb in bmap.items():
        if sb in updated:
            continue
        part = part_by_tgt.get(tb)
        if part is None:
            core, _ = _split_name(tb)
            part = CANON.get(core) or CANON.get(re.sub(r"\d+$", "", core))
        if part in ALIGN_LIMB_PARTS:
            vs = src_lin @ (src.data.bones[sb].tail_local - src.data.bones[sb].head_local)
            vt = tgt_lin @ (tgt.data.bones[tb].tail_local - tgt.data.bones[tb].head_local)
            if vs.length > 1e-5 and vt.length > 1e-5:
                vs_y = (q_yaw @ vs).normalized()
                vt_n = vt.normalized()
                ang = math.degrees(vs_y.angle(vt_n))
                if ang <= 80.0:
                    q_swing = vs_y.rotation_difference(vt_n)
                    q_total = (q_swing @ q_yaw).normalized()
                    s_rest_w[sb] = (q_total @ s_rest_w[sb]).normalized()
                    if ang > 0.5:
                        aligned_deg[tb] = round(ang, 2)
                    updated.add(sb)
                    continue
        if abs(q_yaw.angle) > 1e-4:
            s_rest_w[sb] = (q_yaw @ s_rest_w[sb]).normalized()
            updated.add(sb)
    return aligned_deg


def _load_follow_records(tgt) -> list[dict[str, str]]:
    """Load strictly verified owned follow constraint records from `tgt['game_follow_constraints']`."""
    if FOLLOW_REGISTRY_KEY not in tgt:
        return []
    raw = json.loads(tgt[FOLLOW_REGISTRY_KEY])
    if isinstance(raw, list):
        return [r for r in raw if isinstance(r, dict)]
    return []


def _matches_follow_record(pb_name: str, con, records: list[dict[str, str]]) -> dict[str, str] | None:
    if con.type != "COPY_TRANSFORMS" or con.target is None:
        return None
    for rec in records:
        if (
            rec.get("bone") == pb_name
            and rec.get("name") == con.name
            and rec.get("target") == con.target.name
            and rec.get("subtarget") == con.subtarget
        ):
            return rec
    return None


def _slot_uses(holder):
    adt = getattr(holder, "animation_data", None)
    if adt is None:
        return
    if adt.action is not None:
        yield adt.action, adt.action_slot_handle
    tweak = getattr(adt, "action_tweak_storage", None)
    if tweak is not None:
        yield tweak, getattr(adt, "action_slot_handle_tweak_storage", None)
    for tr in adt.nla_tracks:
        for st in tr.strips:
            if st.action is not None:
                yield st.action, st.action_slot_handle


def _external_slot_users(act, slot_handle: int | None, allowed_obj) -> list[str]:
    users = bpy.data.user_map(subset=[act]).get(act, set())
    ext: list[str] = []
    for u in users:
        if u == allowed_obj:
            continue
        if slot_handle is None:
            ext.append(getattr(u, "name", str(u)))
            continue
        uses = list(_slot_uses(u))
        if not uses or any(a == act and (h in (None, 0, slot_handle)) for a, h in uses):
            ext.append(getattr(u, "name", str(u)))
    return sorted(set(ext))


def _resolve_owned_target_slot(act, tgt):
    """Resolve the ActionSlot owned by `retarget` for `tgt`, refusing if untagged sibling slots could be affected."""
    for layer in act.layers:
        for kstrip in layer.strips:
            if not hasattr(kstrip, "channelbag"):
                return None, f"action {act.name!r} contains non-keyframe strip; cannot safely isolate target slot"

    raw_handle = act.get(SLOT_HANDLE_KEY)
    if raw_handle is not None:
        if not isinstance(raw_handle, int) or isinstance(raw_handle, bool):
            return None, f"action {act.name!r} has invalid {SLOT_HANDLE_KEY!r} metadata"
        owned = next((s for s in act.slots if s.handle == raw_handle), None)
        if owned is not None:
            if owned.target_id_type != "OBJECT":
                return None, f"action {act.name!r} owned slot {owned.identifier!r} is not an OBJECT slot"
            # Refuse if tgt was manually rebound on this Action to an untagged custom slot.
            adt = getattr(tgt, "animation_data", None)
            if (
                adt is not None
                and adt.action == act
                and adt.action_slot is not None
                and adt.action_slot.handle != owned.handle
            ):
                return None, (
                    f"{tgt.name!r} is bound to untagged custom slot {adt.action_slot.identifier!r} on {act.name!r} "
                    f"(owned slot is {owned.identifier!r}); rebind to {owned.identifier!r} or pass a distinct --name"
                )
            return owned, None
        colliding = next((s for s in act.slots if s.identifier == f"OB{tgt.name}"), None)
        if colliding is not None:
            return None, (
                f"action {act.name!r} has untagged slot {colliding.identifier!r} colliding with {tgt.name!r}; "
                "pass a distinct --name"
            )
        return None, None

    if len(act.slots) == 0:
        return None, None
    if len(act.slots) == 1 and act.slots[0].identifier == f"OB{tgt.name}":
        return act.slots[0], None
    return None, (
        f"action {act.name!r} contains untagged non-target slot(s) {[s.identifier for s in act.slots]} "
        "without slot-handle provenance; pass a distinct --name"
    )


def _preflight_target_action(act_name: str, tgt, act_src):
    """Verify whether `act_name` can be created or its owned target slot updated without affecting any other slot/user."""
    existing = bpy.data.actions.get(act_name)
    if existing is None:
        return None, None, None
    if existing == act_src:
        return None, None, f"target action {act_name!r} collides with active source action; pass a distinct --name"
    is_owned = (
        existing.get("generated_by") == GENERATOR_ID
        and existing.get("generated_target") == tgt.name
    )
    if not is_owned:
        ext_all = _external_slot_users(existing, None, tgt)
        return None, None, (
            f"action name collision: {act_name!r} already exists and is not exclusively owned by "
            f"{GENERATOR_ID}/{tgt.name!r} (external users: {ext_all}); pass a distinct --name"
        )
    owned_slot, slot_err = _resolve_owned_target_slot(existing, tgt)
    if slot_err is not None:
        return None, None, slot_err
    ext = _external_slot_users(existing, owned_slot.handle if owned_slot is not None else None, tgt)
    if ext:
        return None, None, (
            f"action slot collision: {act_name!r} target slot is shared with external user(s) {ext}; "
            "pass a distinct --name"
        )
    return existing, owned_slot, None


def run(
    source: str | None = None,
    target: str | None = None,
    map: str = "auto",  # noqa: A002
    action: str | None = None,
    frames=None,
    in_place: bool = False,
    name: str | None = None,
    show_map: bool = False,
    ref_frame: int | None = None,
    auto_align_rest: bool = False,
    twist_split: float = 0.5,
) -> dict:
    bx.object_mode()
    if not source or not target:
        raise ValueError("--source and --target are required")
    src, tgt = bpy.data.objects[source], bpy.data.objects[target]
    if src.type != "ARMATURE" or tgt.type != "ARMATURE":
        raise ValueError("--source and --target must both be ARMATURE objects")
    twist_split = max(0.0, min(1.0, float(twist_split)))

    partial_weights: dict[str, float] = {}
    if map == "auto":
        bmap, hips, partial_weights = _auto_map_details(src, tgt)
    else:
        with open(_resolve_path(map), encoding="utf-8") as fh:
            bmap = json.load(fh)
        auto_hips = auto_map(src, tgt)[1]
        hips = auto_hips if auto_hips in bmap else None

    bmap = {t: s for t, s in bmap.items() if t in tgt.data.bones and s in src.data.bones}
    twist_chains = _detect_twist_chains(tgt, bmap) if twist_split > 0.0 else {}
    twist_by_bone = {tw: (seg, distal, carry) for seg, (tw, distal, carry) in twist_chains.items()}
    key_parts = ("hips", "upperarm", "forearm", "thigh", "shin", "head")
    tparts = _extract_parts(tgt)[0]
    missing = sorted(
        f"{p}{'.' + sd if sd else ''}"
        for (p, sd), b in tparts.items()
        if p in key_parts and b not in bmap
    )

    if show_map:
        return {
            "ok": True,
            "map": bmap,
            "hips": hips,
            "twist_bones": sorted(twist_by_bone),
            "unmapped_key_parts": missing,
        }
    if not bmap:
        raise ValueError("no bones mapped; pass --map map.json {target_bone: source_bone}")

    # Determine source action & preflight target Action ownership BEFORE mutating anything.
    act_src = bpy.data.actions[action] if action else (src.animation_data.action if src.animation_data else None)
    if frames:
        f0, f1 = int(frames[0]), int(frames[1])
    elif act_src is not None:
        f0, f1 = int(round(act_src.frame_range[0])), int(round(act_src.frame_range[1]))
    else:
        raise ValueError("source has no active action; pass --action or --frames")

    if f1 < f0:
        raise ValueError(f"end frame {f1} precedes start frame {f0}")

    clip_name = name or (act_src.name if act_src else "Retarget")
    act_name = f"{tgt.name}|{clip_name}"
    reusable_act, owned_slot, collision_err = _preflight_target_action(act_name, tgt, act_src)
    if collision_err is not None:
        return {"ok": False, "error": collision_err}

    prev_src_act = src.animation_data.action if src.animation_data else None
    prev_src_slot = src.animation_data.action_slot if src.animation_data else None
    prev_src_nla = bool(src.animation_data.use_nla) if src.animation_data else True
    if action:
        src.animation_data_create()
        src.animation_data.use_nla = False
        src.animation_data.action = act_src
        if src.animation_data.action_slot is None:
            src.animation_data.action_slot = next(iter(src.animation_data.action_suitable_slots), None)
    elif src.animation_data and src.animation_data.action and src.animation_data.action_slot is None:
        src.animation_data.action_slot = next(iter(src.animation_data.action_suitable_slots), None)

    tw_rot = _quat(tgt.matrix_world)
    order = sorted(tgt.data.bones, key=lambda b: len(b.parent_recursive))
    rest_rel = {
        b.name: (b.parent.matrix_local.inverted() @ b.matrix_local if b.parent else b.matrix_local.copy())
        for b in order
    }
    t_rest_w = {b: _quat(tgt.matrix_world @ tgt.data.bones[b].matrix_local) for b in bmap}
    s_rest_w = {s: _quat(src.matrix_world @ src.data.bones[s].matrix_local) for s in set(bmap.values())}

    sc = bpy.context.scene
    aligned_angles: dict[str, float] = {}
    rest_mode = "rest"

    ratio = 1.0
    s_hips_rest = t_hips_rest = Vector()
    if hips:
        sh = _rest_hips_height(src, bmap[hips])
        th = _rest_hips_height(tgt, hips)
        ratio = (th / sh) if abs(sh) > 1e-6 else 1.0
        s_hips_rest = src.matrix_world @ src.data.bones[bmap[hips]].head_local
        t_hips_rest = tgt.matrix_world @ tgt.data.bones[hips].head_local

    keys: dict[str, list] = {b: [] for b in [*bmap, *twist_by_bone]}
    locs: list = []
    max_err = 0.0
    id_q = Quaternion((1.0, 0.0, 0.0, 0.0))

    try:
        if ref_frame is not None:
            sc.frame_set(int(ref_frame))
            s_rest_w = {s: _quat(src.matrix_world @ src.pose.bones[s].matrix) for s in set(bmap.values())}
            if hips:
                s_hips_rest = src.matrix_world @ src.pose.bones[bmap[hips]].head
            rest_mode = f"ref_frame:{int(ref_frame)}"
        elif auto_align_rest:
            aligned_angles = _auto_align_source_rest(src, tgt, bmap, s_rest_w)
            rest_mode = "auto_align_rest"

        hierarchy = [(bone.name, bone.parent.name if bone.parent else None) for bone in order]
        identity = Matrix.Identity(4)
        rest_inverse = {s: q.inverted() for s, q in s_rest_w.items()}
        tw_inverse = tw_rot.inverted()
        for f in range(f0, f1 + 1):
            sc.frame_set(f)
            pose: dict[str, Matrix] = {}
            pending_twist: dict[str, Quaternion] = {}
            seg_target_da: dict[str, Quaternion] = {}

            for name, parent in hierarchy:
                m_par = pose.get(parent, identity)
                base = m_par @ rest_rel[name]

                if name in twist_by_bone:
                    seg_name, distal_name, carry_distal = twist_by_bone[name]
                    lq_tw = pending_twist.get(name, id_q.copy())
                    pose_mid = base @ lq_tw.to_matrix().to_4x4()

                    # Check segment reconstruction accuracy before adding any distal wrist/ankle twist.
                    if seg_name in seg_target_da:
                        got_seg = tw_rot @ _quat(pose_mid)
                        s_seg = bmap[seg_name]
                        sw_seg = _quat(src.matrix_world @ src.pose.bones[s_seg].matrix)
                        ang_s = (got_seg @ t_rest_w[seg_name].inverted()).rotation_difference(
                            sw_seg @ rest_inverse[s_seg]
                        ).angle
                        max_err = max(max_err, math.degrees(min(ang_s, 2.0 * math.pi - ang_s)))

                    if carry_distal and distal_name is not None and distal_name in bmap:
                        s_d = bmap[distal_name]
                        sw_d = _quat(src.matrix_world @ src.pose.bones[s_d].matrix)
                        dw_d = sw_d @ rest_inverse[s_d] @ t_rest_w[distal_name]
                        da_d = tw_inverse @ dw_d
                        q_in_tw = _quat(pose_mid).inverted() @ (da_d @ _quat(rest_rel[distal_name]).inverted())
                        _, q_d_tw = _decompose_y_twist(q_in_tw)
                        lq_tw = (lq_tw @ id_q.slerp(q_d_tw, twist_split)).normalized()

                    prev_tw = keys[name][-1][1] if keys[name] else None
                    if prev_tw is not None and lq_tw.dot(prev_tw) < 0.0:
                        lq_tw.negate()
                    pose[name] = base @ lq_tw.to_matrix().to_4x4()
                    keys[name].append((f, lq_tw))
                    continue

                if name not in bmap:
                    pose[name] = base
                    continue

                s = bmap[name]
                sw = _quat(src.matrix_world @ src.pose.bones[s].matrix)
                dw = sw @ rest_inverse[s] @ t_rest_w[name]
                da = tw_inverse @ dw
                lq_full = (_quat(base).inverted() @ da).normalized()

                w_part = partial_weights.get(name, 1.0)
                if name in twist_chains:
                    tw_name, _, _ = twist_chains[name]
                    q_sw, q_tw = _decompose_y_twist(lq_full)
                    lq = (q_sw @ id_q.slerp(q_tw, 1.0 - twist_split)).normalized()
                    # Map remaining longitudinal twist into twist child's local frame (handles any roll delta).
                    q_tw_rem = id_q.slerp(q_tw, twist_split)
                    rel_q = _quat(rest_rel[tw_name])
                    pending_twist[tw_name] = (rel_q.inverted() @ q_tw_rem @ rel_q).normalized()
                    seg_target_da[name] = da
                elif w_part < 1.0:
                    if lq_full.w < 0.0:
                        lq_full.negate()
                    lq = id_q.slerp(lq_full, w_part).normalized()
                else:
                    lq = lq_full

                prev_q = keys[name][-1][1] if keys[name] else None
                if prev_q is not None and lq.dot(prev_q) < 0.0:
                    lq.negate()

                if name == hips and not in_place:
                    hs = src.matrix_world @ src.pose.bones[s].head
                    want_w = t_hips_rest + (hs - s_hips_rest) * ratio
                    want_a = tgt.matrix_world.inverted() @ want_w
                    loc = base.to_3x3().inverted() @ (want_a - base.translation)
                    locs.append((f, loc.copy()))
                    base = base @ Matrix.Translation(loc)

                pose[name] = base @ lq.to_matrix().to_4x4()
                keys[name].append((f, lq))

                if name not in twist_chains and w_part >= 1.0:
                    got = tw_rot @ _quat(pose[name])
                    ang = (got @ t_rest_w[name].inverted()).rotation_difference(sw @ rest_inverse[s]).angle
                    max_err = max(max_err, math.degrees(min(ang, 2.0 * math.pi - ang)))
    finally:
        if action and src.animation_data:
            src.animation_data.use_nla = prev_src_nla
            src.animation_data.action = prev_src_act
            if prev_src_act is not None:
                src.animation_data.action_slot = prev_src_slot

    if not any(keys.values()) and not locs:
        raise ValueError("no mapped pose samples to bake")
    if reusable_act is not None:
        # Update ONLY the owned target slot's channelbag in place; sibling artist slots stay untouched.
        act = reusable_act
        if owned_slot is not None:
            slot = owned_slot
            for layer in act.layers:
                for kstrip in layer.strips:
                    if hasattr(kstrip, "channelbag"):
                        bag = kstrip.channelbag(slot)
                        if bag is not None:
                            kstrip.channelbags.remove(bag)
        else:
            slot = act.slots.new(id_type="OBJECT", name=tgt.name)
    else:
        act = bpy.data.actions.new(act_name)
        slot = act.slots.new(id_type="OBJECT", name=tgt.name)

    act.use_fake_user = True
    act["generated_by"] = GENERATOR_ID
    act["generated_target"] = tgt.name
    act[SLOT_HANDLE_KEY] = int(slot.handle)
    act[SLOT_IDENT_KEY] = slot.identifier
    tgt.animation_data_create()
    tgt.animation_data.action = act
    tgt.animation_data.action_slot = slot
    cb = anim_utils.action_ensure_channelbag_for_slot(act, slot)

    lin_enum = bpy.types.Keyframe.bl_rna.properties["interpolation"].enum_items["LINEAR"].value

    def write_curve(path: str, idx: int, group: str, pts: list[tuple[int, float]]) -> None:
        fc = cb.fcurves.ensure(path, index=idx, group_name=group)
        fc.keyframe_points.add(len(pts))
        fc.keyframe_points.foreach_set("co", [v for pt in pts for v in pt])
        fc.keyframe_points.foreach_set("interpolation", [lin_enum] * len(pts))
        fc.update()

    for b, ks in keys.items():
        if not ks:
            continue
        tgt.pose.bones[b].rotation_mode = "QUATERNION"
        esc_b = bpy.utils.escape_identifier(b)
        for i in range(4):
            write_curve(f'pose.bones["{esc_b}"].rotation_quaternion', i, b, [(f, q[i]) for f, q in ks])
    if locs and hips:
        esc_hips = bpy.utils.escape_identifier(hips)
        for i in range(3):
            write_curve(f'pose.bones["{esc_hips}"].location', i, hips, [(f, v[i]) for f, v in locs])

    # Mute ONLY strictly verified owned follow constraints registered in game_follow_constraints.
    follow_records = _load_follow_records(tgt)
    muted_records: list[dict[str, str]] = []
    if follow_records:
        for pb in tgt.pose.bones:
            for con in pb.constraints:
                if not con.mute:
                    rec = _matches_follow_record(pb.name, con, follow_records)
                    if rec is not None:
                        con.mute = True
                        muted_records.append(dict(rec))
    if muted_records:
        prev_rec = json.loads(tgt.get(MUTED_FOLLOW_KEY, "[]"))
        merged: dict[tuple[str, str, str, str], dict[str, str]] = {}
        for item in prev_rec:
            if isinstance(item, dict):
                k = (item.get("bone", ""), item.get("name", ""), item.get("target", ""), item.get("subtarget", ""))
                merged[k] = item
        for item in muted_records:
            k = (item["bone"], item["name"], item["target"], item["subtarget"])
            merged[k] = item
        tgt[MUTED_FOLLOW_KEY] = json.dumps([merged[k] for k in sorted(merged)])

    sc.frame_set(f0)
    res: dict[str, object] = {
        "ok": True,
        "action": act.name,
        "slot": slot.name_display,
        "slot_handle": int(slot.handle),
        "frames": [f0, f1],
        "mapped": len(bmap),
        "twist_bones": sorted(twist_by_bone),
        "hips": hips,
        "hips_scale": round(ratio, 4),
        "rest_alignment": rest_mode,
        "unmapped_key_parts": missing,
        "max_error_deg": round(max_err, 3),
    }
    if aligned_angles:
        res["aligned_limb_deg"] = aligned_angles
    if muted_records:
        res["muted_constraints"] = len(muted_records)
    return res


if __name__ == "__main__":
    p = bx.parser(__doc__)
    p.add_argument("--source", required=True)
    p.add_argument("--target", required=True)
    p.add_argument("--map", default="auto", help="auto or JSON file {target_bone: source_bone}")
    p.add_argument("--action", default=None, help="source action name (default: source's active action)")
    p.add_argument("--frames", type=int, nargs=2, default=None)
    p.add_argument("--ref-frame", type=int, default=None, help="frame on source matching target rest pose (e.g. T/A calibration frame)")
    p.add_argument("--auto-align-rest", action="store_true", help="auto-calibrate T-pose <-> A-pose rest limb angles")
    p.add_argument("--twist-split", type=float, default=0.5, help="fraction of longitudinal limb twist distributed to .001/twist bones (default: 0.5)")
    p.add_argument("--in-place", action="store_true", help="omit hips translation")
    p.add_argument("--name", default=None)
    p.add_argument("--show-map", action="store_true")
    p.add_argument("--save", default=None)
    bx.cli(run, p)
