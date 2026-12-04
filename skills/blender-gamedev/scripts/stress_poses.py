"""Create a per-armature QA_Stress_<rig> layered action with extreme poses for skinning review (Blender 5.3+).

Works on Rigify control rigs (switches IK_FK limb properties to FK), clean humanoid game skeletons,
and non-humanoid creature rigs (`--profile auto|humanoid|creature`: quadrupeds, dragons, golems,
arachnids, multi-tentacle monsters, undead, and Rigify animal rigs). Asset faces -Y, Z up.
Guarantees strict non-destructive provenance and multi-rig/multi-scene coordination:
- Allocates a collision-free owned stress Action (tagged `qa_stress_owner="stress_poses"` and
  referenced by direct ID pointer `arm["qa_stress_gen_action_id"]`), never adopting or deleting
  an unowned artist Action that happens to share the `QA_Stress_<rig>` name.
- Tracks the prior Action by direct Blender ID pointer (`arm["qa_stress_prev_action_id"]`) so
  mid-session Action renames still restore cleanly.
- Coordinates temporary `use_fake_user` persistence at Action scope (`prev_act["qa_stress_holders"]`
  and `prev_act["qa_stress_orig_fake_user"]`), restoring original `use_fake_user` only when the
  last holder across ALL scenes clears.
- Coordinates each scene's timeline separately via `scene["qa_stress_scene_state"]` and
  `scene["qa_stress_scene_holders"]`, restoring original frame_start/frame_end/frame_current only
  when the last active session on that scene clears.
- Calling --clear when no stress session is active on the armature is a safe no-op leaving artist
  poses untouched.

Frames (`1..50`):
  Humanoid: 1 rest | 10 arms raised | 20 elbows 130 deg + arms forward |
            25 forearm/wrist +-90 deg Y-twist | 30 hip+knee 120 deg (L) | 40 crouch | 50 spine+head twist.
  Creature: 1 rest | 10 wing spread / forelimb lift / tentacle flare | 20 jaw roar + wing downstroke + limb fold |
            25 limb/wing/tail/tentacle axial Y-twist | 30 asymmetric stride / tetrapod gait + S-tail |
            40 deep crouch / pounce / slam | 50 spine + neck + head + tail twist & spiral tentacles.

Usage:
  blender -b f.blend -P stress_poses.py -- --armature RIG [--profile auto|humanoid|creature] [--save out.blend]
  blender -b f.blend -P stress_poses.py -- --armature RIG --clear [--save out.blend]
  MCP: import stress_poses; stress_poses.run(armature="RIG", profile="creature")
"""
from __future__ import annotations

import json
import math
import os
import re
import sys

import bpy
from mathutils import Matrix, Vector

sys.dont_write_bytecode = True  # before the first local import on a raw Blender -P invocation
sys.path.insert(0, os.path.dirname(__file__))
import _bpyx as bx  # noqa: E402

OWNER_ID = "stress_poses"
STATE_KEY = "qa_stress_state"
PREV_ACTION_ID_KEY = "qa_stress_prev_action_id"
GEN_ACTION_ID_KEY = "qa_stress_gen_action_id"
ACTION_HOLDERS_KEY = "qa_stress_holders"
ACTION_ORIG_FAKE_KEY = "qa_stress_orig_fake_user"
SCENE_STATE_KEY = "qa_stress_scene_state"
SCENE_HOLDERS_KEY = "qa_stress_scene_holders"
FOLLOW_REGISTRY_KEY = "game_follow_constraints"

ROLES = {
    "upper_arm": r"^(upper_arm_fk|upper_arm|upperarm|arm|leftarm|rightarm|(left|right)upperarm|mixamorig:(left|right)arm)",
    "forearm": r"^(forearm_fk|forearm|lowerarm|(left|right)lowerarm|(left|right)forearm|mixamorig:(left|right)forearm)",
    "hand": r"^(hand_fk|hand|wrist|(left|right)hand|mixamorig:(left|right)hand)",
    "thigh": r"^(thigh_fk|thigh|upperleg|upleg|(left|right)upperleg|(left|right)upleg|mixamorig:(left|right)upleg)",
    "shin": r"^(shin_fk|shin|calf|lowerleg|leg|(left|right)lowerleg|(left|right)leg|mixamorig:(left|right)leg)",
    "spine": r"^(torso|spine_fk\.001|spine\.002|spine_02|spine2|uppertorso|mixamorig:spine1)$",
    "head": r"^(head|spine\.006|mixamorig:head)$",
}

POSES = {
    1: [],
    10: [("upper_arm", "L", (0, 1, 0), -70), ("upper_arm", "R", (0, 1, 0), 70)],
    20: [
        ("upper_arm", "L", (0, 0, 1), -60), ("upper_arm", "R", (0, 0, 1), 60),
        ("forearm", "L", (0, 0, 1), -130), ("forearm", "R", (0, 0, 1), 130),
    ],
    25: [("forearm_twist", "L", "LOCAL_Y", 90), ("forearm_twist", "R", "LOCAL_Y", -90)],
    30: [("thigh", "L", (1, 0, 0), -90), ("shin", "L", (1, 0, 0), 120)],
    40: [
        ("thigh", "L", (1, 0, 0), -100), ("thigh", "R", (1, 0, 0), -100),
        ("shin", "L", (1, 0, 0), 130), ("shin", "R", (1, 0, 0), 130),
    ],
    50: [("spine", None, (0, 0, 1), 45), ("head", None, (0, 0, 1), 70)],
}

CREATURE_FRAMES = (1, 10, 20, 25, 30, 40, 50)
PROFILES = ("auto", "humanoid", "creature")


def _clean_stem(name: str) -> str:
    return re.sub(r"^(def-|org-|mch-)", "", name, flags=re.I)


def _detect_profile(arm, requested: str) -> str:
    if requested in ("humanoid", "creature"):
        return requested
    if arm.get("creature_archetype"):
        return "creature"
    creature_pat = re.compile(
        r"^(wing|w_feather|tail|tentacle|tendril|front_thigh|front_shin|front_foot|front_paw|"
        r"hock|metatarsus|hind_paw|coxa|femur_|tibia_|tarsus_|abdomen|cephalothorax|dome|eye_main|fang|pedipalp)",
        re.I,
    )
    for pb in arm.pose.bones:
        if pb.name.lower().startswith(("mch-", "org-")):
            continue
        if creature_pat.match(_clean_stem(pb.name)):
            return "creature"
    has_humanoid = any(_find_bone(arm, r, s) is not None for r, s in (("upper_arm", "L"), ("thigh", "L")))
    return "humanoid" if has_humanoid else "creature"


def _classify_creature_bones(arm) -> dict[str, list]:
    """Group non-mechanism pose bones on `arm` into functional creature deformation channels."""
    groups: dict[str, list] = {
        "jaw": [],
        "neck_head": [],
        "spine": [],
        "wings": [],
        "tail": [],
        "forelimbs": [],
        "hindlimbs": [],
        "multilegs": [],
        "tentacles": [],
    }
    has_spine_004 = any(_clean_stem(pb.name).lower() == "spine.004" for pb in arm.pose.bones)
    has_arms = any(
        re.match(r"^(upper_arm|forearm|front_thigh)", _clean_stem(pb.name), re.I)
        for pb in arm.pose.bones
    )

    for pb in arm.pose.bones:
        low_raw = pb.name.lower()
        if low_raw.startswith(("mch-", "org-")) or low_raw == "root":
            continue
        # On Rigify control rigs, prefer FK/control bones over constrained DEF- bones;
        # on clean GAME_RIG skeletons (no FK controls), use deform bones directly.
        if low_raw.startswith("def-") and any(
            not o.name.lower().startswith(("def-", "mch-", "org-")) and o.name.lower() != "root"
            for o in arm.pose.bones
        ):
            continue
        b = arm.data.bones.get(pb.name)
        if b is not None and not b.use_deform and not any(
            k in low_raw for k in ("_fk", "jaw", "torso", "head", "neck", "tail", "wing", "tentacle")
        ):
            continue

        stem = _clean_stem(pb.name)
        s_low = stem.lower()

        if re.match(r"^(jaw|mandible|chin$|fang|chelicera|pedipalp|beak.*b$|maw)", s_low):
            groups["jaw"].append(pb)
        elif re.match(r"^(tentacle|tendril)", s_low):
            groups["tentacles"].append(pb)
        elif re.match(r"^(coxa|femur_|tibia_|tarsus_|leg_\d)", s_low):
            groups["multilegs"].append(pb)
        elif re.match(r"^(wing|w_feather)", s_low):
            groups["wings"].append(pb)
        elif re.match(r"^tail", s_low):
            groups["tail"].append(pb)
        elif (
            re.match(r"^spine(\.00[123])?$", s_low)
            and b is not None
            and (b.tail_local.y - b.head_local.y) > max(abs(b.tail_local.z - b.head_local.z), 1e-4)
            and b.head_local.y > 0.02
        ):
            # Rigify wolf/bird/quadruped/shark rear tail chain (`spine -> spine.001..003` extending +Y).
            groups["tail"].append(pb)
        elif re.match(r"^(neck|head|cranium|visor|eye_main|ear\b)", s_low) or (
            re.match(r"^spine\.0(0[5-9]|1\d)$", s_low)
        ):
            groups["neck_head"].append(pb)
        elif re.match(r"^(front_thigh|front_shin|front_foot|front_paw|upper_arm|forearm|hand|shoulder)", s_low):
            groups["forelimbs"].append(pb)
        elif re.match(r"^(thigh|shin|hock|metatarsus|hind_paw|foot)", s_low):
            groups["hindlimbs"].append(pb)
        elif re.match(r"^(torso|spine|chest|pelvis|abdomen|cephalothorax|dome|core|cloak)", s_low):
            groups["spine"].append(pb)

    for k in groups:
        groups[k].sort(key=lambda p: (len(p.parent_recursive), p.name))
    return groups


def _leg_number(name: str) -> int:
    m = re.search(r"_(\d+)", _clean_stem(name))
    return int(m.group(1)) if m else 1


def _apply_creature_pose_frame(arm, frame: int, groups: dict[str, list]) -> None:
    """Pose all recognized non-humanoid & monster limb/wing/tail/jaw/tentacle chains for `frame`."""
    if frame == 1:
        return

    # 1. Jaw / fangs / pedipalps
    for pb in groups["jaw"]:
        st = _clean_stem(pb.name).lower()
        sd = _side(pb.name)
        sgn = -1.0 if sd == "L" else (1.0 if sd == "R" else 0.0)
        if frame == 10:
            if "fang" in st or "chelicera" in st or "pedipalp" in st:
                _rotate_world_axis(arm, pb, (0, 0, 1), -25.0 * sgn if sgn else 15.0)
            else:
                _rotate_world_axis(arm, pb, (1, 0, 0), -18.0)
        elif frame == 20:
            if "fang" in st or "chelicera" in st or "pedipalp" in st:
                _rotate_world_axis(arm, pb, (0, 0, 1), 35.0 * sgn if sgn else -25.0)
                _rotate_world_axis(arm, pb, (1, 0, 0), -25.0)
            else:
                _rotate_world_axis(arm, pb, (1, 0, 0), -42.0)
        elif frame == 50:
            _rotate_world_axis(arm, pb, (1, 0, 0), -24.0)

    # 2. Wings (bat-wing 4-digit dragons + Rigify bird wings)
    for pb in groups["wings"]:
        st = _clean_stem(pb.name).lower()
        sd = _side(pb.name)
        sgn = 1.0 if sd == "L" else -1.0
        is_arm = "arm" in st and "forearm" not in st or re.match(r"^wing\.(l|r)$", st)
        is_fore = "forearm" in st or "wing.001" in st
        is_digit = "digit" in st or "wing.002" in st or "feather" in st
        if frame == 10:
            if is_arm:
                _rotate_world_axis(arm, pb, (0, 1, 0), -48.0 * sgn)
                _rotate_world_axis(arm, pb, (0, 0, 1), 18.0 * sgn)
            elif is_fore:
                _rotate_world_axis(arm, pb, (0, 1, 0), -22.0 * sgn)
            elif is_digit:
                _rotate_world_axis(arm, pb, (0, 0, 1), 14.0 * sgn)
        elif frame == 20:
            if is_arm:
                _rotate_world_axis(arm, pb, (0, 1, 0), 46.0 * sgn)
                _rotate_world_axis(arm, pb, (0, 0, 1), -28.0 * sgn)
            elif is_fore:
                _rotate_world_axis(arm, pb, (0, 0, 1), -42.0 * sgn)
            elif is_digit:
                _rotate_world_axis(arm, pb, (0, 1, 0), 22.0 * sgn)
        elif frame == 25 and is_fore:
            _rotate_local_y(pb, 65.0 * sgn)
        elif frame == 40:
            if is_arm:
                _rotate_world_axis(arm, pb, (0, 0, 1), 40.0 * sgn)
            elif is_fore:
                _rotate_world_axis(arm, pb, (0, 0, 1), -65.0 * sgn)

    # 3. Forelimbs & Hindlimbs (quadrupeds, dragons, golems, undead)
    for pb in groups["forelimbs"]:
        st = _clean_stem(pb.name).lower()
        if st.endswith(".001"):
            if frame == 25 and ("forearm" in st or "shin" in st):
                _rotate_local_y(pb, 45.0 * (1.0 if _side(pb.name) == "L" else -1.0))
            continue
        sd = _side(pb.name)
        sgn = 1.0 if sd == "L" else -1.0
        is_quad_fore = st.startswith("front_")
        if frame == 10:
            if "upper_arm" in st:
                _rotate_world_axis(arm, pb, (0, 1, 0), -65.0 * sgn)
            elif "front_thigh" in st:
                _rotate_world_axis(arm, pb, (1, 0, 0), 42.0)
            elif "front_shin" in st:
                _rotate_world_axis(arm, pb, (1, 0, 0), -55.0)
        elif frame == 20:
            if "upper_arm" in st:
                _rotate_world_axis(arm, pb, (1, 0, 0), 55.0)
            elif "forearm" in st:
                _rotate_world_axis(arm, pb, (1, 0, 0), 85.0)
            elif "front_thigh" in st:
                _rotate_world_axis(arm, pb, (1, 0, 0), -45.0)
            elif "front_shin" in st:
                _rotate_world_axis(arm, pb, (1, 0, 0), 70.0)
        elif frame == 25 and ("forearm" in st or "hand" in st or "front_shin" in st):
            _rotate_local_y(pb, 65.0 * sgn)
        elif frame == 30:
            stride = 1.0 if sd == "L" else -1.0
            if "front_thigh" in st or "upper_arm" in st:
                _rotate_world_axis(arm, pb, (1, 0, 0), 38.0 * stride)
            elif is_quad_fore and "front_shin" in st:
                _rotate_world_axis(arm, pb, (1, 0, 0), -45.0 if sd == "L" else 20.0)
        elif frame == 40:
            if "front_thigh" in st or "upper_arm" in st:
                _rotate_world_axis(arm, pb, (1, 0, 0), 45.0 if is_quad_fore else 55.0)
            elif "front_shin" in st or "forearm" in st:
                _rotate_world_axis(arm, pb, (1, 0, 0), -70.0 if is_quad_fore else 80.0)

    for pb in groups["hindlimbs"]:
        st = _clean_stem(pb.name).lower()
        if st.endswith(".001"):
            continue
        sd = _side(pb.name)
        if frame == 30:
            if sd == "L":
                if "thigh" in st:
                    _rotate_world_axis(arm, pb, (1, 0, 0), 48.0)
                elif "shin" in st:
                    _rotate_world_axis(arm, pb, (1, 0, 0), -65.0)
                elif "hock" in st or "metatarsus" in st:
                    _rotate_world_axis(arm, pb, (1, 0, 0), 45.0)
            else:
                if "thigh" in st:
                    _rotate_world_axis(arm, pb, (1, 0, 0), -35.0)
                elif "shin" in st:
                    _rotate_world_axis(arm, pb, (1, 0, 0), 25.0)
        elif frame == 40:
            if "thigh" in st:
                _rotate_world_axis(arm, pb, (1, 0, 0), 55.0)
            elif "shin" in st:
                _rotate_world_axis(arm, pb, (1, 0, 0), -80.0)
            elif "hock" in st or "metatarsus" in st:
                _rotate_world_axis(arm, pb, (1, 0, 0), 55.0)

    # 4. Arachnid / multi-leg chains (8 radial 4-joint legs)
    for pb in groups["multilegs"]:
        st = _clean_stem(pb.name).lower()
        sd = _side(pb.name)
        sgn = 1.0 if sd == "L" else -1.0
        leg_i = _leg_number(pb.name)
        in_group_a = (sd == "L" and leg_i in (1, 3)) or (sd == "R" and leg_i in (2, 4))
        if frame == 10:
            if "femur" in st:
                _rotate_world_axis(arm, pb, (0, 1, 0), (-32.0 if in_group_a else -12.0) * sgn)
            elif "tibia" in st:
                _rotate_world_axis(arm, pb, (0, 1, 0), 28.0 * sgn)
        elif frame == 20:
            if "coxa" in st:
                _rotate_world_axis(arm, pb, (0, 0, 1), 22.0 * sgn)
            elif "femur" in st:
                _rotate_world_axis(arm, pb, (0, 1, 0), -38.0 * sgn)
            elif "tibia" in st:
                _rotate_world_axis(arm, pb, (0, 1, 0), 52.0 * sgn)
        elif frame == 25 and "tibia" in st:
            _rotate_local_y(pb, 45.0 * sgn)
        elif frame == 30:
            yaw = 26.0 if in_group_a else -26.0
            if "coxa" in st:
                _rotate_world_axis(arm, pb, (0, 0, 1), yaw * sgn)
            elif "femur" in st and in_group_a:
                _rotate_world_axis(arm, pb, (0, 1, 0), -28.0 * sgn)
        elif frame == 40:
            if "femur" in st:
                _rotate_world_axis(arm, pb, (0, 1, 0), -42.0 * sgn)
            elif "tibia" in st:
                _rotate_world_axis(arm, pb, (0, 1, 0), 58.0 * sgn)
            elif "tarsus" in st:
                _rotate_world_axis(arm, pb, (0, 1, 0), -25.0 * sgn)

    # 5. Swept multi-bone Tentacles
    for idx, pb in enumerate(groups["tentacles"]):
        sd = _side(pb.name)
        sgn = 1.0 if sd == "L" else (-1.0 if sd == "R" else 1.0)
        depth = sum(1 for p in pb.parent_recursive if p in groups["tentacles"])
        if frame == 10:
            _rotate_world_axis(arm, pb, (1, 0, 0), 16.0)
            _rotate_world_axis(arm, pb, (0, 1, 0), -14.0 * sgn)
        elif frame == 20:
            _rotate_world_axis(arm, pb, (1, 0, 0), -22.0)
            _rotate_world_axis(arm, pb, (0, 1, 0), 18.0 * sgn)
        elif frame == 25:
            _rotate_local_y(pb, 32.0 * sgn)
        elif frame == 30:
            wave = 24.0 * math.sin(depth * 0.9 + (0.0 if sgn > 0 else 1.2))
            _rotate_world_axis(arm, pb, (0, 0, 1), wave)
        elif frame == 40:
            _rotate_world_axis(arm, pb, (1, 0, 0), -26.0)
        elif frame == 50:
            _rotate_world_axis(arm, pb, (0, 0, 1), 22.0 * sgn)
            _rotate_world_axis(arm, pb, (1, 0, 0), 15.0 * math.cos(depth * 0.8 + idx * 0.3))

    # 6. Tail chain
    n_tail = max(len(groups["tail"]), 1)
    for idx, pb in enumerate(groups["tail"]):
        u = (idx + 1) / n_tail
        if frame == 10:
            _rotate_world_axis(arm, pb, (1, 0, 0), 14.0)
        elif frame == 20:
            _rotate_world_axis(arm, pb, (1, 0, 0), -16.0)
        elif frame == 25:
            _rotate_local_y(pb, 28.0)
        elif frame == 30:
            _rotate_world_axis(arm, pb, (0, 0, 1), 24.0 * math.sin(u * math.pi))
        elif frame == 40:
            _rotate_world_axis(arm, pb, (1, 0, 0), 18.0)
        elif frame == 50:
            _rotate_world_axis(arm, pb, (0, 0, 1), -26.0)
            _rotate_world_axis(arm, pb, (1, 0, 0), 10.0)

    # 7. Spine / Core / Abdomen & Neck / Head
    for idx, pb in enumerate(groups["spine"][:4]):
        st = _clean_stem(pb.name).lower()
        if "cloak" in st:
            if frame in (20, 40, 50):
                _rotate_world_axis(arm, pb, (1, 0, 0), 22.0)
            continue
        if frame == 20:
            _rotate_world_axis(arm, pb, (1, 0, 0), -10.0)
        elif frame == 40:
            _rotate_world_axis(arm, pb, (1, 0, 0), 14.0)
        elif frame == 50:
            _rotate_world_axis(arm, pb, (0, 0, 1), 18.0)

    for pb in groups["neck_head"][:4]:
        if frame == 10:
            _rotate_world_axis(arm, pb, (1, 0, 0), -14.0)
        elif frame == 20:
            _rotate_world_axis(arm, pb, (1, 0, 0), -18.0)
        elif frame == 50:
            _rotate_world_axis(arm, pb, (0, 0, 1), 28.0)


def _side(name: str) -> str | None:
    low = name.lower()
    if re.search(r"(\.l$|_l$|\.l\.|left)", low):
        return "L"
    if re.search(r"(\.r$|_r$|\.r\.|right)", low):
        return "R"
    return None


def _find_bone(arm, role: str, side: str | None = None):
    pat = re.compile(ROLES[role], re.I)
    cands = []
    for pb in arm.pose.bones:
        if pb.name.lower().startswith(("mch-", "org-")):
            continue
        base = re.sub(r"^(def-|org-|mch-)", "", pb.name, flags=re.I)
        if role not in ("spine", "head"):
            base = re.sub(r"[._]?(l|r)(\.\d+)?$", "", base, flags=re.I)
        if pat.match(base) and (side is None or _side(pb.name) == side):
            cands.append(pb)
    cands.sort(key=lambda p: (0 if "_fk" in p.name.lower() else 1, p.name.lower().startswith("def-"), len(p.name)))
    return cands[0] if cands else None


def _rotate_world_axis(arm, pb, axis, deg: float) -> None:
    """Rotate `pb` around a world-space axis through its head (ignores bone roll)."""
    bpy.context.view_layer.update()
    arm_axis = (arm.matrix_world.to_3x3().inverted() @ Vector(axis)).normalized()
    head = pb.head.copy()
    rot = Matrix.Rotation(math.radians(deg), 4, arm_axis)
    pb.matrix = Matrix.Translation(head) @ rot @ Matrix.Translation(-head) @ pb.matrix
    bpy.context.view_layer.update()


def _rotate_local_y(pb, deg: float) -> None:
    """Twist `pb` around its longitudinal local Y shaft axis (tests pronation/supination candy-wrap)."""
    bpy.context.view_layer.update()
    pb.matrix = pb.matrix @ Matrix.Rotation(math.radians(deg), 4, "Y")
    bpy.context.view_layer.update()


def _find_forearm_twist_child(fa_pb):
    if fa_pb is None:
        return None
    for ch in fa_pb.children:
        low = ch.name.lower()
        if low.startswith(("mch-", "org-")):
            continue
        if re.search(r"(\.001$|twist)", low):
            return ch
    return None


def _apply_forearm_twist_pose(arm, side: str, deg: float) -> str | None:
    """Apply +-90 deg forearm/wrist longitudinal Y-twist across control, twist-bone, or 1-bone rigs."""
    fa = _find_bone(arm, "forearm", side)
    hd = _find_bone(arm, "hand", side)
    if fa is not None and "_fk" in fa.name.lower():
        target = hd if hd is not None else fa
        _rotate_local_y(target, deg)
        return target.name
    tw = _find_forearm_twist_child(fa)
    if tw is not None and hd is not None:
        _rotate_local_y(tw, 0.5 * deg)
        _rotate_local_y(hd, 0.5 * deg)
        return f"{tw.name}+{hd.name}"
    if tw is not None:
        _rotate_local_y(tw, deg)
        return tw.name
    if hd is not None:
        _rotate_local_y(hd, deg)
        return hd.name
    if fa is not None:
        _rotate_local_y(fa, deg)
        return fa.name
    return None


def _is_external_follow_constraint(arm, pb_name: str, con, follow_records: list[dict[str, str]]) -> bool:
    """Match verified GAME_FOLLOW records and external COPY_TRANSFORMS/ROTATION constraints overriding pose bones.

    Internal Rigify constraints targeting `arm` itself (`con.target == arm`) are kept active so FK controls
    on a Rigify control rig continue driving its DEF- bones.
    """
    if getattr(con, "target", None) == arm:
        return False
    for rec in follow_records:
        if (
            rec.get("bone") == pb_name
            and rec.get("name") == con.name
            and con.target is not None
            and rec.get("target") == con.target.name
            and rec.get("subtarget") == getattr(con, "subtarget", "")
        ):
            return True
    if con.name == "GAME_FOLLOW" and con.target is not None:
        return True
    if con.type in ("COPY_TRANSFORMS", "COPY_ROTATION") and con.target is not None:
        return True
    return False


def _load_follow_records(arm) -> list[dict[str, str]]:
    if FOLLOW_REGISTRY_KEY not in arm:
        return []
    try:
        raw = json.loads(arm[FOLLOW_REGISTRY_KEY])
    except Exception:
        return []
    return [r for r in raw if isinstance(r, dict)] if isinstance(raw, list) else []


def _rot_prop(pb) -> str:
    if pb.rotation_mode == "QUATERNION":
        return "rotation_quaternion"
    if pb.rotation_mode == "AXIS_ANGLE":
        return "rotation_axis_angle"
    return "rotation_euler"


def _is_owned_stress_action(act, arm_name: str) -> bool:
    return (
        act is not None
        and act.get("qa_stress_owner") == OWNER_ID
        and act.get("qa_stress_armature") == arm_name
    )


def _allocate_stress_action_name(arm_name: str) -> str:
    base = f"QA_Stress_{arm_name}"
    if base not in bpy.data.actions:
        return base
    cand = f"{base}_Session"
    idx = 2
    while cand in bpy.data.actions:
        cand = f"{base}_Session_{idx}"
        idx += 1
    return cand


def _register_scene_session(sc, arm) -> None:
    existing = json.loads(sc[SCENE_STATE_KEY]) if SCENE_STATE_KEY in sc else None
    raw_holders = list(sc.get(SCENE_HOLDERS_KEY, ())) if SCENE_HOLDERS_KEY in sc else []
    active = [
        h for h in raw_holders
        if isinstance(h, bpy.types.Object) and STATE_KEY in h
    ]
    if existing is None or not active:
        scene_state = {
            "frame_start": int(sc.frame_start),
            "frame_end": int(sc.frame_end),
            "frame_current": int(sc.frame_current),
        }
        sc[SCENE_STATE_KEY] = json.dumps(scene_state)
        sc[SCENE_HOLDERS_KEY] = [arm]
    else:
        if arm not in active:
            active.append(arm)
        sc[SCENE_HOLDERS_KEY] = active


def _release_scene_session(sc, arm) -> bool:
    """Release `arm` from `sc` (and any other scene holding `arm`); restore timeline when a scene's last holder clears."""
    restored_current = False
    scenes_to_check = [sc] + [s for s in bpy.data.scenes if s != sc and SCENE_HOLDERS_KEY in s]
    for scene in scenes_to_check:
        if SCENE_STATE_KEY not in scene and SCENE_HOLDERS_KEY not in scene:
            continue
        raw_holders = list(scene.get(SCENE_HOLDERS_KEY, ())) if SCENE_HOLDERS_KEY in scene else []
        if scene != sc and arm not in raw_holders:
            continue
        remaining = [
            h for h in raw_holders
            if isinstance(h, bpy.types.Object) and h != arm and STATE_KEY in h
        ]
        if remaining:
            scene[SCENE_HOLDERS_KEY] = remaining
        else:
            if SCENE_STATE_KEY in scene:
                scene_state = json.loads(scene[SCENE_STATE_KEY])
                scene.frame_start = int(scene_state.get("frame_start", scene.frame_start))
                scene.frame_end = int(scene_state.get("frame_end", scene.frame_end))
                scene.frame_set(int(scene_state.get("frame_current", scene.frame_current)))
                del scene[SCENE_STATE_KEY]
            if SCENE_HOLDERS_KEY in scene:
                del scene[SCENE_HOLDERS_KEY]
            if scene == sc:
                restored_current = True
    return restored_current


def _acquire_action_hold(act, arm) -> None:
    """Coordinate temporary use_fake_user persistence at Action scope across ALL rigs and scenes."""
    raw_holders = list(act.get(ACTION_HOLDERS_KEY, ())) if ACTION_HOLDERS_KEY in act else []
    active = [
        h for h in raw_holders
        if isinstance(h, bpy.types.Object) and h != arm and STATE_KEY in h
    ]
    if not active:
        act[ACTION_ORIG_FAKE_KEY] = bool(act.use_fake_user)
        act[ACTION_HOLDERS_KEY] = [arm]
    else:
        active.append(arm)
        act[ACTION_HOLDERS_KEY] = active
    if not act.use_fake_user:
        act.use_fake_user = True


def _release_action_hold(act, arm, fallback_fake_user: bool) -> None:
    """Restore original use_fake_user and clean Action metadata ONLY when the last holder across ALL scenes clears."""
    raw_holders = list(act.get(ACTION_HOLDERS_KEY, ())) if ACTION_HOLDERS_KEY in act else []
    remaining = [
        h for h in raw_holders
        if isinstance(h, bpy.types.Object) and h != arm and STATE_KEY in h
    ]
    if remaining:
        act[ACTION_HOLDERS_KEY] = remaining
    else:
        orig_fake = bool(act.get(ACTION_ORIG_FAKE_KEY, fallback_fake_user))
        act.use_fake_user = orig_fake
        if ACTION_HOLDERS_KEY in act:
            del act[ACTION_HOLDERS_KEY]
        if ACTION_ORIG_FAKE_KEY in act:
            del act[ACTION_ORIG_FAKE_KEY]


def _capture_armature_state(arm) -> dict:
    ad = arm.animation_data
    prev_act = ad.action if ad is not None else None
    prev_slot_id = None
    if ad is not None and ad.action_slot is not None:
        prev_slot_id = ad.action_slot.identifier

    prev_had_fake = bool(prev_act.use_fake_user) if prev_act is not None else False
    if prev_act is not None:
        _acquire_action_hold(prev_act, arm)
        arm[PREV_ACTION_ID_KEY] = prev_act
    elif PREV_ACTION_ID_KEY in arm:
        del arm[PREV_ACTION_ID_KEY]

    follow_records = _load_follow_records(arm)
    constraint_mutes = [
        {"bone": pb.name, "name": con.name, "orig_mute": bool(con.mute)}
        for pb in arm.pose.bones
        for con in pb.constraints
        if _is_external_follow_constraint(arm, pb.name, con, follow_records)
    ]

    return {
        "had_anim_data": ad is not None,
        "prev_use_nla": bool(ad.use_nla) if ad is not None else True,
        "prev_action": prev_act.name if prev_act is not None else None,
        "prev_action_had_fake_user": prev_had_fake,
        "prev_slot_identifier": prev_slot_id,
        "constraint_mutes": constraint_mutes,
        "ik_fk": {pb.name: float(pb["IK_FK"]) for pb in arm.pose.bones if "IK_FK" in pb.keys()},
        "pose_basis": {pb.name: [list(row) for row in pb.matrix_basis] for pb in arm.pose.bones},
    }


def _dispose_owned_stress_action(arm, fallback_name: str | None = None) -> None:
    stress_act = arm.get(GEN_ACTION_ID_KEY) if GEN_ACTION_ID_KEY in arm else None
    if GEN_ACTION_ID_KEY in arm:
        del arm[GEN_ACTION_ID_KEY]
    if not isinstance(stress_act, bpy.types.Action):
        stress_act = bpy.data.actions.get(fallback_name) if fallback_name else None
    if stress_act is None or stress_act.get("qa_stress_owner") != OWNER_ID:
        return
    if arm.animation_data is not None and arm.animation_data.action == stress_act:
        arm.animation_data.action = None
    ext = bpy.data.user_map(subset=[stress_act]).get(stress_act, set())
    if not ext and stress_act.users == 0:
        bpy.data.actions.remove(stress_act)


def _restore_state(arm, state: dict) -> dict:
    sc = bpy.context.scene
    _dispose_owned_stress_action(arm, state.get("stress_action"))

    for rec in state.get("constraint_mutes", ()):
        if not isinstance(rec, dict):
            continue
        pb = arm.pose.bones.get(rec.get("bone", ""))
        con = pb.constraints.get(rec.get("name", "")) if pb is not None else None
        if con is not None:
            con.mute = bool(rec.get("orig_mute", False))

    for bname, val in state.get("ik_fk", {}).items():
        if bname in arm.pose.bones:
            arm.pose.bones[bname]["IK_FK"] = val

    pose_basis = state.get("pose_basis", {})
    for pb in arm.pose.bones:
        if pb.name in pose_basis:
            pb.matrix_basis = Matrix(pose_basis[pb.name])

    had_prev_ptr = PREV_ACTION_ID_KEY in arm
    prev_act = arm.get(PREV_ACTION_ID_KEY) if had_prev_ptr else None
    if had_prev_ptr:
        del arm[PREV_ACTION_ID_KEY]
    if STATE_KEY in arm:
        del arm[STATE_KEY]

    if not had_prev_ptr and not isinstance(prev_act, bpy.types.Action):
        prev_name = state.get("prev_action")
        prev_act = bpy.data.actions.get(prev_name) if prev_name else None

    restored_action = None
    if isinstance(prev_act, bpy.types.Action):
        arm.animation_data_create()
        arm.animation_data.action = prev_act
        slot_id = state.get("prev_slot_identifier")
        if slot_id:
            slot = next((s for s in prev_act.slots if s.identifier == slot_id), None)
            if slot is not None:
                arm.animation_data.action_slot = slot
        if arm.animation_data.action_slot is None:
            arm.animation_data.action_slot = next(iter(arm.animation_data.action_suitable_slots), None)
        arm.animation_data.use_nla = bool(state.get("prev_use_nla", True))
        _release_action_hold(prev_act, arm, bool(state.get("prev_action_had_fake_user", False)))
        restored_action = prev_act.name
    elif arm.animation_data is not None:
        arm.animation_data.action = None
        arm.animation_data.use_nla = bool(state.get("prev_use_nla", True))
        if not state.get("had_anim_data", True) and not arm.animation_data.nla_tracks and not arm.animation_data.drivers:
            arm.animation_data_clear()

    timeline_restored = _release_scene_session(sc, arm)
    bpy.context.view_layer.update()
    return {
        "restored_action": restored_action,
        "timeline_restored": timeline_restored,
        "frame_range": [int(sc.frame_start), int(sc.frame_end)],
        "frame_current": int(sc.frame_current),
    }


def run(
    armature: str | None = None,
    profile: str = "auto",
    clear: bool = False,
) -> dict:
    bx.object_mode()
    if not armature:
        raise ValueError("--armature is required")
    if profile not in PROFILES:
        raise ValueError(f"--profile={profile!r} invalid (choose from {list(PROFILES)})")
    arm = bpy.data.objects[armature]
    if arm.type != "ARMATURE":
        raise ValueError(f"{armature!r} is not an ARMATURE")

    existing_state = json.loads(arm[STATE_KEY]) if STATE_KEY in arm else None

    if clear:
        if existing_state is None:
            sc = bpy.context.scene
            return {
                "ok": True,
                "armature": arm.name,
                "cleared": False,
                "note": "no active stress pose session on this armature; pose and timeline left unchanged",
                "frame_range": [int(sc.frame_start), int(sc.frame_end)],
                "frame_current": int(sc.frame_current),
            }
        restored = _restore_state(arm, existing_state)
        return {
            "ok": True,
            "armature": arm.name,
            "cleared": True,
            **restored,
        }

    sc = bpy.context.scene
    _register_scene_session(sc, arm)
    state = existing_state if existing_state is not None else _capture_armature_state(arm)

    # Dispose ONLY of an Action previously generated by THIS armature's active stress session.
    if existing_state is not None:
        _dispose_owned_stress_action(arm, existing_state.get("stress_action"))

    muted_during_session = 0
    for rec in state.get("constraint_mutes", ()):
        if not isinstance(rec, dict):
            continue
        pb = arm.pose.bones.get(rec.get("bone", ""))
        con = pb.constraints.get(rec.get("name", "")) if pb is not None else None
        if con is not None:
            if not con.mute:
                muted_during_session += 1
            con.mute = True

    for pb in arm.pose.bones:
        if "IK_FK" in pb.keys():
            pb["IK_FK"] = 1.0

    arm.animation_data_create()
    arm.animation_data.use_nla = False
    act = bpy.data.actions.new(_allocate_stress_action_name(arm.name))
    act["qa_stress_owner"] = OWNER_ID
    act["qa_stress_armature"] = arm.name
    slot = act.slots.new(id_type="OBJECT", name=arm.name)
    arm.animation_data.action = act
    arm.animation_data.action_slot = slot
    arm[GEN_ACTION_ID_KEY] = act
    state["stress_action"] = act.name
    arm[STATE_KEY] = json.dumps(state)

    resolved_profile = _detect_profile(arm, profile)
    found: dict[str, object] = {}
    frames_used: list[int] = list(POSES) if resolved_profile == "humanoid" else list(CREATURE_FRAMES)
    bx.select_only([arm])
    bpy.ops.object.mode_set(mode="POSE")
    try:
        if resolved_profile == "humanoid":
            for frame, ops in POSES.items():
                sc.frame_set(frame)
                for pb in arm.pose.bones:
                    pb.matrix_basis = Matrix()
                for role, side, axis, deg in ops:
                    key = f"{role}.{side}" if side else role
                    if role == "forearm_twist":
                        found[key] = _apply_forearm_twist_pose(arm, side or "L", deg)
                        continue
                    pb = _find_bone(arm, role, side)
                    found[key] = pb.name if pb else None
                    if pb is not None:
                        _rotate_world_axis(arm, pb, axis, deg)
                for pb in arm.pose.bones:
                    for prop in ("location", _rot_prop(pb), "scale"):
                        pb.keyframe_insert(prop, frame=frame)
        else:
            c_groups = _classify_creature_bones(arm)
            for gname, pbs in c_groups.items():
                if pbs:
                    found[gname] = [pb.name for pb in pbs[:8]]
            for frame in CREATURE_FRAMES:
                sc.frame_set(frame)
                for pb in arm.pose.bones:
                    pb.matrix_basis = Matrix()
                _apply_creature_pose_frame(arm, frame, c_groups)
                for pb in arm.pose.bones:
                    for prop in ("location", _rot_prop(pb), "scale"):
                        pb.keyframe_insert(prop, frame=frame)
    finally:
        bpy.ops.object.mode_set(mode="OBJECT")

    missing = [k for k, v in found.items() if not v]
    if not found or len(missing) == len(found):
        _restore_state(arm, state)
        raise ValueError(
            f"no {resolved_profile} limb/spine/creature bones recognized; check bone naming or pass --profile creature"
        )

    sc.frame_start, sc.frame_end = 1, 50
    return {
        "ok": True,
        "armature": arm.name,
        "profile": resolved_profile,
        "action": act.name,
        "slot": slot.name_display,
        "frames": frames_used,
        "bones_used": found,
        "missing_roles": missing,
        "muted_constraints": muted_during_session,
    }


if __name__ == "__main__":
    p = bx.parser(__doc__)
    p.add_argument("--armature", required=True)
    p.add_argument("--profile", default="auto", choices=list(PROFILES))
    p.add_argument("--clear", action="store_true")
    p.add_argument("--save", default=None)
    bx.cli(run, p)
