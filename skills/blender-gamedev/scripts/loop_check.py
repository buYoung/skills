"""Validate and fix cyclic loop continuity on Blender 5.x Layered Actions (pose pop & velocity hitch).

Compares evaluated poses at first vs last frame across rotation, translation, and scale (detecting
seam pops) and BOTH angular and translational velocity across the 4-step seam window (detecting
kinks/dips). Requires `not pops and not hitches` for `loops: True` unless `--allow-hitches` is passed.
Temporarily isolates `animation_data.use_nla = False` during evaluation/repair so unmuted NLA strips
never contaminate active clip checks, auto-resolves `<object>|<action>` when `--action` is passed,
and refuses Actions with zero matching pose-bone channels on the target armature.
--fix preserves antipodal 360-degree quaternion hemisphere signs (`q_f1.dot(q_f0) < 0 -> -q_f0`) and
2*pi Euler spin multiples while matching boundary tangent slopes, and solves `--root-motion` closing
keys in world space (even when the armature object is rotated).

Usage:
  blender -b f.blend -P loop_check.py -- --object GAME_RIG [--action Walk] [--frames 1 25]
      [--tol-deg 0.5] [--tol-m 0.001] [--tol-scale 0.001] [--root-motion root]
      [--constant-speed] [--min-cruise-ratio 0.5] [--allow-hitches] [--fix] [--save out.blend]
  MCP: import loop_check; loop_check.run(object="GAME_RIG", action="Walk", constant_speed=True, fix=True)
"""
from __future__ import annotations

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


POSE_BONE_PATH_RE = re.compile(r'^pose\.bones\["((?:[^"\\]|\\.)*)"\]')


def _unescape_bone_name(raw: str) -> str:
    return raw.replace('\\"', '"').replace("\\\\", "\\")


def _strip_xy(mat: Matrix) -> Matrix:
    travel = mat.translation.copy()
    travel.z = 0.0
    return Matrix.Translation(-travel) @ mat


def _eval_poses(ob, frame: int, root: str | None = None, strip_travel: bool = True, raw_root=None) -> dict[str, Matrix]:
    bpy.context.scene.frame_set(frame)
    obj_mat = ob.matrix_world.copy()
    obj_root = root in ("<object>", ob.name)
    if raw_root is not None and obj_root:
        raw_root[frame] = {"<object>": obj_mat.copy()}
    if strip_travel and obj_root:
        obj_mat = _strip_xy(obj_mat)
    if ob.type != "ARMATURE":
        return {"<object>": obj_mat}

    pose: dict[str, Matrix] = {"<object>": obj_mat}
    for pb in ob.pose.bones:
        pose[pb.name] = pb.matrix.copy()

    if raw_root is not None and root and not obj_root and root in pose:
        raw_root[frame] = {root: pose[root].copy()}
    if strip_travel and root and not obj_root and root in pose:
        # Compute horizontal XY travel in world space so rotated armatures strip true ground XY.
        mw_3 = ob.matrix_world.to_3x3()
        w_rel = mw_3 @ pose[root].translation
        w_travel = Vector((w_rel.x, w_rel.y, 0.0))
        a_delta = mw_3.inverted_safe() @ (-w_travel)
        offset = Matrix.Translation(a_delta)
        moved = {root, *(c.name for c in ob.pose.bones[root].children_recursive)}
        for k in moved:
            if k in pose:
                pose[k] = offset @ pose[k]
    return pose


def _pose_diff(a: Matrix, b: Matrix, mw_3: Matrix | None = None) -> tuple[float, float, float]:
    rot = math.degrees(a.to_quaternion().rotation_difference(b.to_quaternion()).angle)
    d_loc = b.translation - a.translation
    loc = (mw_3 @ d_loc).length if mw_3 is not None else d_loc.length
    sa, sb = a.to_scale(), b.to_scale()
    scale_diff = max(abs(sa[0] - sb[0]), abs(sa[1] - sb[1]), abs(sa[2] - sb[2]))
    return min(rot, 360.0 - rot), loc, scale_diff


def _ang_vel(a: Matrix, b: Matrix) -> Vector:
    q = a.to_quaternion().rotation_difference(b.to_quaternion())
    if q.w < 0.0:
        q.negate()
    return Vector(q.to_exponential_map()) * (180.0 / math.pi)


def _lin_vel(a: Matrix, b: Matrix, mw_3: Matrix | None = None) -> Vector:
    d = b.translation - a.translation
    return (mw_3 @ d) if mw_3 is not None else d


def _median(vals: list[float]) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    mid = len(s) // 2
    if len(s) % 2 == 1:
        return float(s[mid])
    return 0.5 * float(s[mid - 1] + s[mid])


def _same_travel_dir(v_outer_a: Vector, v_in_a: Vector, v_in_b: Vector, v_outer_b: Vector, tol: float) -> bool:
    """True when outer boundary steps travel in the same direction (including [v, 0, 0, v] stalls, excluding holds/turnarounds)."""
    la, lb = v_outer_a.length, v_outer_b.length
    if la <= tol or lb <= tol:
        return False
    if v_outer_a.dot(v_outer_b) <= 0.5 * la * lb:
        return False
    # Inner boundary steps may drop all the way to 0.0 (stall!), so require >= -eps rather than > 0.0.
    if v_outer_a.dot(v_in_a) < -1e-7 * la or v_outer_b.dot(v_in_b) < -1e-7 * lb:
        return False
    return True


def _check_constant_speed_stalls(
    ob,
    f0: int,
    f1: int,
    tol_m: float,
    root: str | None,
    min_cruise_ratio: float = 0.5,
) -> tuple[list[dict[str, object]], dict[str, object]]:
    """Compare boundary speed min(|v_start|, |v_end|) against interior median speed v_cruise on locomotion carriers."""
    n_steps = f1 - f0
    if n_steps < 3:
        return [], {}

    mw_3 = ob.matrix_world.to_3x3() if ob.type == "ARMATURE" else None
    root_key = "<object>" if (root and root in ("<object>", ob.name)) else root
    frames_pose = [_eval_poses(ob, fr, root, strip_travel=False) for fr in range(f0, f1 + 1)]

    candidates: list[str] = []
    if root_key and root_key in frames_pose[0]:
        candidates.append(root_key)
    if ob.type == "ARMATURE":
        for pb_name in frames_pose[0]:
            if pb_name == "<object>" or pb_name in candidates:
                continue
            low = pb_name.lower()
            if any(tok in low for tok in ("root", "hips", "pelvis", "spine")):
                candidates.append(pb_name)
    if "<object>" not in candidates:
        candidates.append("<object>")

    trim = max(1, min(4, n_steps // 5)) if n_steps >= 5 else 1
    stalls: list[dict[str, object]] = []
    best_summary: dict[str, object] = {}
    best_cruise = -1.0

    for key in candidates:
        use_mw = None if key == "<object>" else mw_3
        step_vecs = [
            _lin_vel(frames_pose[i][key], frames_pose[i + 1][key], use_mw)
            for i in range(n_steps)
        ]
        speeds = [v.length for v in step_vecs]
        interior = speeds[trim : n_steps - trim] if (n_steps - 2 * trim) >= 1 else speeds
        v_cruise = _median(interior)
        v_start = speeds[0]
        v_end = speeds[-1]
        v_bound = min(v_start, v_end)
        ratio = (v_bound / v_cruise) if v_cruise > 1e-9 else 1.0

        if v_cruise > best_cruise and (key == root_key or best_cruise <= tol_m):
            best_cruise = v_cruise
            best_summary = {
                "carrier": key,
                "v_start_m_per_frame": round(v_start, 5),
                "v_end_m_per_frame": round(v_end, 5),
                "v_cruise_median_m_per_frame": round(v_cruise, 5),
                "boundary_cruise_ratio": round(ratio, 4),
                "min_cruise_ratio": round(float(min_cruise_ratio), 4),
            }

        is_primary = False
        if root_key and key == root_key:
            is_primary = True
        elif root_key and root_key in frames_pose[0] and key != root_key:
            root_vecs = [
                _lin_vel(frames_pose[i][root_key], frames_pose[i + 1][root_key], None if root_key == "<object>" else mw_3)
                for i in range(n_steps)
            ]
            if _median([v.length for v in root_vecs]) > tol_m:
                continue
            is_primary = True
        else:
            is_primary = True

        if is_primary and v_cruise > tol_m and v_bound < float(min_cruise_ratio) * v_cruise:
            stalls.append({
                "bone": key,
                "deg_per_frame_in": 0.0,
                "deg_per_frame_out": 0.0,
                "m_per_frame_in": round(v_end, 5),
                "m_per_frame_out": round(v_start, 5),
                "cruise_m_per_frame": round(v_cruise, 5),
                "cruise_ratio": round(ratio, 4),
                "channel": "loc",
                "kind": "stall",
            })
            if not root_key:
                break

    return stalls, best_summary


def _check_seam(
    ob,
    f0: int,
    f1: int,
    tol_deg: float,
    tol_m: float,
    tol_scale: float,
    root: str | None,
    constant_speed: bool = False,
    min_cruise_ratio: float = 0.5,
):
    raw = {} if root else None
    p0, p1 = _eval_poses(ob, f0, root, raw_root=raw), _eval_poses(ob, f1, root, raw_root=raw)
    mw_3 = ob.matrix_world.to_3x3() if ob.type == "ARMATURE" else None
    root_key = "<object>" if (root and root in ("<object>", ob.name)) else root
    check_vel = (f1 - f0) >= 4
    if check_vel:
        n0, n1 = _eval_poses(ob, f0 + 1, root, raw_root=raw), _eval_poses(ob, f1 - 1, root, raw_root=raw)
        m0, m1 = _eval_poses(ob, f0 + 2, root, raw_root=raw), _eval_poses(ob, f1 - 2, root, raw_root=raw)
        if root_key:
            rp0, rp1 = raw[f0], raw[f1]
            rn0, rn1 = raw[f0 + 1], raw[f1 - 1]
            rm0, rm1 = raw[f0 + 2], raw[f1 - 2]

    pops = []
    hitches = []
    for key in p0:
        use_mw = None if key == "<object>" else mw_3
        rot, loc, sc_diff = _pose_diff(p0[key], p1[key], use_mw)
        if rot > tol_deg or loc > tol_m or sc_diff > tol_scale:
            pops.append({
                "bone": key,
                "rot_deg": round(rot, 3),
                "loc_m": round(loc, 5),
                "scale_diff": round(sc_diff, 5),
            })
        if not check_vel:
            continue

        v1 = _ang_vel(m1[key], n1[key])
        v2 = _ang_vel(n1[key], p1[key])
        v3 = _ang_vel(p0[key], n0[key])
        v4 = _ang_vel(n0[key], m0[key])
        a_before, a_seam, a_after = v2 - v1, v3 - v2, v4 - v3
        jerk = (a_seam - (a_before + a_after) / 2.0).length
        ang_kink = jerk > tol_deg and jerk > max(a_before.length, a_after.length)
        same_dir = _same_travel_dir(v1, v2, v3, v4, tol_deg)
        lo_v, hi_v = min(v2.length, v3.length), min(v1.length, v4.length)
        ang_dip = same_dir and (hi_v - lo_v) > tol_deg and lo_v < 0.5 * hi_v

        if root_key and key == root_key:
            lv1 = _lin_vel(rm1[key], rn1[key], use_mw)
            lv2 = _lin_vel(rn1[key], rp1[key], use_mw)
            lv3 = _lin_vel(rp0[key], rn0[key], use_mw)
            lv4 = _lin_vel(rn0[key], rm0[key], use_mw)
        else:
            lv1 = _lin_vel(m1[key], n1[key], use_mw)
            lv2 = _lin_vel(n1[key], p1[key], use_mw)
            lv3 = _lin_vel(p0[key], n0[key], use_mw)
            lv4 = _lin_vel(n0[key], m0[key], use_mw)
        la_before, la_seam, la_after = lv2 - lv1, lv3 - lv2, lv4 - lv3
        lin_jerk = (la_seam - (la_before + la_after) / 2.0).length
        lin_kink = lin_jerk > tol_m and lin_jerk > max(la_before.length, la_after.length)
        lin_same = _same_travel_dir(lv1, lv2, lv3, lv4, tol_m)
        lin_lo, lin_hi = min(lv2.length, lv3.length), min(lv1.length, lv4.length)
        lin_dip = lin_same and (lin_hi - lin_lo) > tol_m and lin_lo < 0.5 * lin_hi

        if ang_kink or ang_dip or lin_kink or lin_dip:
            if (lin_dip and lin_lo <= tol_m) or (ang_dip and lo_v <= tol_deg):
                kind = "stall"
            elif ang_kink or lin_kink:
                kind = "kink"
            else:
                kind = "dip"
            channel = "both" if ((ang_kink or ang_dip) and (lin_kink or lin_dip)) else ("rot" if (ang_kink or ang_dip) else "loc")
            hitches.append({
                "bone": key,
                "deg_per_frame_in": round(v2.length, 3),
                "deg_per_frame_out": round(v3.length, 3),
                "m_per_frame_in": round(lv2.length, 5),
                "m_per_frame_out": round(lv3.length, 5),
                "channel": channel,
                "kind": kind,
            })

    cruise_summary: dict[str, object] = {}
    if constant_speed:
        stalls, cruise_summary = _check_constant_speed_stalls(
            ob, f0, f1, tol_m, root, min_cruise_ratio=min_cruise_ratio
        )
        by_bone = {h["bone"]: idx for idx, h in enumerate(hitches)}
        for st_item in stalls:
            bname = st_item["bone"]
            if bname in by_bone:
                existing = hitches[by_bone[bname]]
                existing["kind"] = "stall"
                existing["cruise_m_per_frame"] = st_item["cruise_m_per_frame"]
                existing["cruise_ratio"] = st_item["cruise_ratio"]
            else:
                hitches.append(st_item)

    pops.sort(key=lambda x: -x["rot_deg"] - 100.0 * x["loc_m"] - 100.0 * x["scale_diff"])
    hitches.sort(
        key=lambda x: -(
            abs(x["deg_per_frame_in"] - x["deg_per_frame_out"])
            + 100.0 * abs(x["m_per_frame_in"] - x["m_per_frame_out"])
            + 100.0 * float(x.get("cruise_m_per_frame", 0.0))
            + 0.1 * (x["deg_per_frame_in"] + 100.0 * x["m_per_frame_in"])
        )
    )
    return pops, hitches, cruise_summary


def _snapshot_root_motion_target(
    ob,
    f0: int,
    f1: int,
    root_motion: str,
    obj_root: bool,
) -> tuple[str | None, Vector | None, Vector | None, str | None]:
    """Snapshot desired world/armature closing target (keeping closing XY, matching opening Z) BEFORE any writes."""
    sc = bpy.context.scene
    if obj_root:
        sc.frame_set(f0)
        w0 = ob.matrix_world.translation.copy()
        loc0 = ob.location.copy()
        sc.frame_set(f1)
        w1 = ob.matrix_world.translation.copy()
        if abs(ob.matrix_basis.determinant()) <= 1e-8:
            return None, None, None, f"object {ob.name!r} has singular matrix_basis at frame {f1}"
        m_par = ob.matrix_world @ ob.matrix_basis.inverted()
        if abs(m_par.to_3x3().determinant()) <= 1e-8:
            return None, None, None, f"object {ob.name!r} has non-invertible parent transform at frame {f1}"
        desired_w = Vector((w1.x, w1.y, w0.z))
        return "location", loc0, desired_w, None

    if ob.type == "ARMATURE" and root_motion in ob.pose.bones:
        pb = ob.pose.bones[root_motion]
        sc.frame_set(f0)
        w0 = ob.matrix_world @ pb.matrix.translation
        loc0 = pb.location.copy()
        sc.frame_set(f1)
        w1 = ob.matrix_world @ pb.matrix.translation
        if abs(pb.matrix_basis.determinant()) <= 1e-8:
            return None, None, None, f"pose bone {root_motion!r} has singular matrix_basis at frame {f1}"
        m_bone_par = pb.matrix @ pb.matrix_basis.inverted()
        if abs(m_bone_par.to_3x3().determinant()) <= 1e-8:
            return None, None, None, f"pose bone {root_motion!r} has non-invertible parent matrix at frame {f1}"
        if abs(ob.matrix_world.to_3x3().determinant()) <= 1e-8:
            return None, None, None, f"armature {ob.name!r} has singular world transform at frame {f1}"
        desired_w = Vector((w1.x, w1.y, w0.z))
        esc_rm = bpy.utils.escape_identifier(root_motion)
        return f'pose.bones["{esc_rm}"].location', loc0, desired_w, None

    return None, None, None, None


def _solve_root_motion_local_at_f1(
    ob,
    f1: int,
    root_motion: str,
    obj_root: bool,
    desired_target: Vector,
) -> tuple[Vector | None, str | None]:
    """Solve exact keyed local location at f1 to hit `desired_target`, accounting for parent & delta transforms."""
    sc = bpy.context.scene
    sc.frame_set(f1)
    bpy.context.view_layer.update()
    if obj_root:
        if abs(ob.matrix_basis.determinant()) <= 1e-8:
            return None, f"object {ob.name!r} has singular matrix_basis at frame {f1}"
        # matrix_basis holds location + delta_location (and delta rotation/scale), so
        # matrix_world @ matrix_basis^-1 = parent world @ matrix_parent_inverse: the map of keyed location.
        m_par = ob.matrix_world @ ob.matrix_basis.inverted()
        a_mat = m_par.to_3x3()
        if abs(a_mat.determinant()) <= 1e-8:
            return None, f"object {ob.name!r} has non-invertible parent transform at frame {f1}"
        desired_local = ob.location + a_mat.inverted() @ (desired_target - ob.matrix_world.translation)
        return desired_local, None

    if ob.type == "ARMATURE" and root_motion in ob.pose.bones:
        pb = ob.pose.bones[root_motion]
        if abs(pb.matrix_basis.determinant()) <= 1e-8:
            return None, f"pose bone {root_motion!r} has singular matrix_basis at frame {f1}"
        if abs(ob.matrix_world.to_3x3().determinant()) <= 1e-8:
            return None, f"armature {ob.name!r} has singular world transform at frame {f1}"
        desired_a = ob.matrix_world.inverted() @ desired_target
        m_bone_par = pb.matrix @ pb.matrix_basis.inverted()
        a_mat = m_bone_par.to_3x3()
        if abs(a_mat.determinant()) <= 1e-8:
            return None, f"pose bone {root_motion!r} has non-invertible parent matrix at frame {f1}"
        desired_local = pb.location + a_mat.inverted() @ (desired_a - pb.matrix.translation)
        return desired_local, None

    return None, None


def _root_position(ob, f0: int, f1: int, root_motion: str, obj_root: bool) -> Vector:
    """Re-evaluate the closing frame and return the root position in world validation space."""
    sc = bpy.context.scene
    sc.frame_set(f0)
    sc.frame_set(f1)
    if obj_root:
        return ob.matrix_world.translation.copy()
    return (ob.matrix_world @ ob.pose.bones[root_motion].matrix.translation).copy()


def _write_root_key(cb, path: str, idx: int, f0: int, f1: int, start_val: float, value: float, group: str, written: set):
    """Insert/replace the closing key of one root-motion channel and note the channel as written."""
    fc = cb.fcurves.find(path, index=idx)
    written.add(idx)
    if fc is None:
        fc = cb.fcurves.ensure(path, index=idx, group_name=group)
        fc.keyframe_points.insert(f0, start_val, options={"FAST"})
    fc.keyframe_points.insert(f1, value, options={"FAST"})
    fc.update()


# Keyframe fields, restored in this order (handle types before handles keeps explicit handles; the
# editor selection flags last, because new keys come in selected).
_KEY_FIELDS = (
    "co", "handle_left_type", "handle_right_type", "handle_left", "handle_right",
    "interpolation", "easing", "back", "amplitude", "period", "type",
    "select_control_point", "select_left_handle", "select_right_handle",
)


def _key_state(kp) -> tuple:
    vals = (getattr(kp, field) for field in _KEY_FIELDS)
    return tuple(v if isinstance(v, (str, int, float)) else tuple(v) for v in vals)


def _snapshot_channelbag(cb) -> dict:
    """Record every curve's keys and the existing groups before --fix writes anything."""
    return {
        "groups": {g.name for g in cb.groups},
        "curves": {
            (fc.data_path, fc.array_index): [_key_state(kp) for kp in fc.keyframe_points] for fc in cb.fcurves
        },
    }


def _restore_channelbag(cb, snap: dict) -> None:
    """Undo a whole --fix: restore each recorded curve's keys and remove the curves and groups it created."""
    for fc in list(cb.fcurves):
        keys = snap["curves"].get((fc.data_path, fc.array_index))
        if keys is None:
            cb.fcurves.remove(fc)
            continue
        if [_key_state(kp) for kp in fc.keyframe_points] == keys:
            continue
        points = fc.keyframe_points
        points.clear()
        points.add(len(keys))
        for kp, state in zip(points, keys):
            for field, val in zip(_KEY_FIELDS, state):
                setattr(kp, field, val)
        fc.update()
    for grp in [g for g in cb.groups if g.name not in snap["groups"] and not g.channels]:
        cb.groups.remove(grp)


def _slot_uses(holder):
    adt = getattr(holder, "animation_data", None)
    if adt is None:
        return
    if adt.action is not None:
        yield adt.action, adt.action_slot_handle
    for tr in adt.nla_tracks:
        for st in tr.strips:
            if st.action is not None:
                yield st.action, st.action_slot_handle


def _resolve_action_and_slot(ob, action_arg: str | None, fix: bool):
    """Resolve Action (preferring `<ob.name>|<action>`), pick slot, and refuse zero-matching-channel Actions."""
    ad = ob.animation_data
    if action_arg:
        prefixed = f"{ob.name}|{action_arg}"
        if not action_arg.startswith(f"{ob.name}|") and prefixed in bpy.data.actions:
            act = bpy.data.actions[prefixed]
        elif action_arg in bpy.data.actions:
            act = bpy.data.actions[action_arg]
        else:
            raise KeyError(f"Action {action_arg!r} (or {prefixed!r}) not found")
    else:
        if ad is None or ad.action is None:
            raise ValueError(f"{ob.name!r} has no action")
        act = ad.action

    slot = next((s for s in act.slots if s.identifier == f"OB{ob.name}"), None)
    if slot is None and ad is not None and ad.action == act and ad.action_slot is not None:
        slot = ad.action_slot
    if slot is None:
        slot = next((s for s in act.slots if s.target_id_type in ("OBJECT", "UNSPECIFIED")), None)

    cb = anim_utils.action_get_channelbag_for_slot(act, slot) if slot is not None else None
    if ob.type == "ARMATURE":
        if cb is None or len(cb.fcurves) == 0:
            return None, None, f"action {act.name!r} has zero F-Curve channels for {ob.name!r}"
        keyed_bones: set[str] = set()
        has_obj_curves = False
        for fc in cb.fcurves:
            m = POSE_BONE_PATH_RE.match(fc.data_path)
            if m:
                keyed_bones.add(_unescape_bone_name(m.group(1)))
            else:
                has_obj_curves = True
        pose_names = {pb.name for pb in ob.pose.bones}
        deform_names = {b.name for b in ob.data.bones if b.use_deform}
        matched = keyed_bones & pose_names
        unmatched = keyed_bones - pose_names
        if not matched and (keyed_bones or not has_obj_curves):
            return (
                None,
                None,
                f"action {act.name!r} has zero matching pose-bone channels on {ob.name!r} "
                f"(keyed bones: {sorted(keyed_bones)[:8]})",
            )
        if unmatched and not (matched & deform_names):
            return (
                None,
                None,
                f"action {act.name!r} targets non-matching rig bones {sorted(unmatched)[:8]} "
                f"and has zero deform-bone channels on {ob.name!r}",
            )

    if fix and slot is not None:
        others = sorted(
            getattr(u, "name", str(u))
            for u in bpy.data.user_map(subset=[act]).get(act, set())
            if u != ob and any(a == act and h == slot.handle for a, h in _slot_uses(u))
        )
        if others:
            return (
                None,
                None,
                f"cannot --fix action {act.name!r} slot {slot.name_display!r}: shared with other object(s) {others}",
            )

    return act, slot, None


def _slot_frame_range(act, slot) -> tuple[int, int]:
    if act.use_frame_range or slot is None:
        return int(round(act.frame_range[0])), int(round(act.frame_range[1]))
    cb = anim_utils.action_get_channelbag_for_slot(act, slot)
    if cb is None or not cb.fcurves:
        return int(round(act.frame_range[0])), int(round(act.frame_range[1]))
    ranges = [fc.range() for fc in cb.fcurves if len(fc.keyframe_points) or len(fc.sampled_points)]
    if not ranges:
        return int(round(act.frame_range[0])), int(round(act.frame_range[1]))
    return int(round(min(r[0] for r in ranges))), int(round(max(r[1] for r in ranges)))


def _find_key_idx(fc, frame: float, tol: float = 1e-3) -> int | None:
    for idx, kp in enumerate(fc.keyframe_points):
        if abs(kp.co.x - frame) <= tol:
            return idx
    return None


def _curve_owner_key(data_path: str) -> str:
    m = POSE_BONE_PATH_RE.match(data_path)
    return _unescape_bone_name(m.group(1)) if m else "<object>"


def _repair_curve_endpoint_and_tangents(
    fc,
    f0: int,
    f1: int,
    target_val: float,
    hemi_sign: float,
    smooth_seam: bool,
) -> bool:
    """Repair closing key at `f1` (preserving hemisphere/spin target) and C1 boundary velocity/tangents."""
    cur_end = float(fc.evaluate(f1))
    delta_end = target_val - cur_end
    span_frames = int(min(8, max(4, (f1 - f0) // 3))) if (f1 - f0) >= 6 else 0

    idx0 = _find_key_idx(fc, f0)
    idx1 = _find_key_idx(fc, f1)
    is_sparse_bezier = False
    if idx0 is not None and idx1 is not None and (idx1 - idx0) >= 2:
        kp0 = fc.keyframe_points[idx0]
        kp1 = fc.keyframe_points[idx1]
        dt_out = float(fc.keyframe_points[idx0 + 1].co.x - kp0.co.x)
        dt_in = float(kp1.co.x - fc.keyframe_points[idx1 - 1].co.x)
        is_sparse_bezier = (
            dt_out > 2.0 and dt_in > 2.0 and kp0.interpolation == "BEZIER" and kp1.interpolation == "BEZIER"
        )

    # For dense/baked curves (or mixed post-clean curves) with an endpoint pop or seam velocity hitch,
    # apply a C1 cubic Hermite tail blend over [f1 - S, f1] matching both value (target_val) and f0 outgoing slope.
    # If BOTH f0 and f1 stalled on a monotonic travel curve (e.g. [v, 0, 0, v]), restore interior cruise slope at both ends.
    if not is_sparse_bezier and span_frames >= 4 and (abs(delta_end) > 1e-6 or smooth_seam):
        val_f0 = float(fc.evaluate(f0))
        s_out = float(fc.evaluate(f0 + 1) - val_f0)
        s_in = float(cur_end - fc.evaluate(f1 - 1))
        trim_s = max(2, min(4, (f1 - f0) // 5))
        int_span = (f1 - trim_s) - (f0 + trim_s)
        s_cruise = (
            float(fc.evaluate(f1 - trim_s) - fc.evaluate(f0 + trim_s)) / float(int_span)
            if int_span >= 2
            else 0.0
        )
        both_stalled = (
            smooth_seam
            and abs(s_cruise) > 1e-5
            and abs(target_val - val_f0) > 0.5 * abs(s_cruise) * float(f1 - f0)
            and abs(s_out) < 0.5 * abs(s_cruise)
            and abs(s_in) < 0.5 * abs(s_cruise)
        )
        if both_stalled:
            head_samples: list[tuple[int, float]] = []
            for fr in range(f0, f0 + span_frames):
                u = float(fr - f0) / float(span_frames)
                u2, u3 = u * u, u * u * u
                dh = float(span_frames) * (s_cruise - s_out) * (u - 2.0 * u2 + u3)
                head_samples.append((fr, val_f0 if fr == f0 else (float(fc.evaluate(fr)) + dh)))
            want_s_in = hemi_sign * s_cruise
        else:
            head_samples = []
            want_s_in = hemi_sign * s_out
        delta_slope = want_s_in - s_in
        if both_stalled or abs(delta_end) > 1e-6 or abs(delta_slope) > 1e-5:
            t_start = float(f1 - span_frames)
            samples: list[tuple[int, float]] = []
            for fr in range(f1 - span_frames + 1, f1 + 1):
                u = float(fr - t_start) / float(span_frames)
                u2 = u * u
                u3 = u2 * u
                dh = delta_end * (3.0 * u2 - 2.0 * u3) + float(span_frames) * delta_slope * (u3 - u2)
                y_val = target_val if fr == f1 else (float(fc.evaluate(fr)) + dh)
                samples.append((fr, y_val))
            if _find_key_idx(fc, f0) is None:
                fc.keyframe_points.insert(f0, val_f0, options={"FAST"})
            for fr, y_val in head_samples + samples:
                kp = fc.keyframe_points.insert(fr, y_val, options={"FAST"})
                kp.interpolation = "LINEAR"
            fc.update()
            return True
        return False

    changed = False
    if abs(delta_end) > 1e-6:
        val_f0 = float(fc.evaluate(f0))
        if _find_key_idx(fc, f0) is None:
            fc.keyframe_points.insert(f0, val_f0, options={"FAST"})
        fc.keyframe_points.insert(f1, target_val, options={"FAST"})
        fc.update()
        changed = True

    if (f1 - f0) < 4:
        return changed

    idx0 = _find_key_idx(fc, f0)
    idx1 = _find_key_idx(fc, f1)
    if idx0 is None or idx1 is None or (idx1 - idx0) < 2:
        return changed

    kp0 = fc.keyframe_points[idx0]
    kp1 = fc.keyframe_points[idx1]
    kp_next = fc.keyframe_points[idx0 + 1]
    kp_prev = fc.keyframe_points[idx1 - 1]
    dt_out = float(kp_next.co.x - kp0.co.x)
    dt_in = float(kp1.co.x - kp_prev.co.x)
    if dt_out <= 1e-5 or dt_in <= 1e-5:
        return changed

    if kp0.interpolation == "BEZIER" and kp1.interpolation == "BEZIER":
        s_out = float(kp_next.co.y - kp0.co.y) / dt_out
        s_in = hemi_sign * (float(kp1.co.y - kp_prev.co.y) / dt_in)
        s0 = (dt_in * s_out + dt_out * s_in) / (dt_in + dt_out)
        s1 = hemi_sign * s0
        want_r0 = (kp0.co.x + dt_out / 3.0, kp0.co.y + s0 * (dt_out / 3.0))
        want_l1 = (kp1.co.x - dt_in / 3.0, kp1.co.y - s1 * (dt_in / 3.0))
        cur_slope0 = (kp0.handle_right.y - kp0.co.y) / max(kp0.handle_right.x - kp0.co.x, 1e-5)
        cur_slope1 = (kp1.co.y - kp1.handle_left.y) / max(kp1.co.x - kp1.handle_left.x, 1e-5)
        if abs(cur_slope0 - s0) > 1e-4 or abs(cur_slope1 - s1) > 1e-4:
            kp0.handle_left_type = "FREE"
            kp0.handle_right_type = "FREE"
            kp0.handle_right = want_r0
            kp0.handle_left = (kp0.co.x - dt_in / 3.0, kp0.co.y - s0 * (dt_in / 3.0))
            kp1.handle_left_type = "FREE"
            kp1.handle_right_type = "FREE"
            kp1.handle_left = want_l1
            kp1.handle_right = (kp1.co.x + dt_out / 3.0, kp1.co.y + s1 * (dt_out / 3.0))
            fc.update()
            changed = True

    return changed


def _renormalize_quat_keys(q_curves: dict[int, object], frames_to_norm: list[int]) -> None:
    if len(q_curves) < 4:
        return
    for fr in frames_to_norm:
        idxs = {i: _find_key_idx(q_curves[i], fr) for i in range(4)}
        if any(v is None for v in idxs.values()):
            continue
        q = Quaternion([q_curves[i].keyframe_points[idxs[i]].co.y for i in range(4)])
        if q.magnitude <= 1e-8:
            continue
        q.normalize()
        for i in range(4):
            q_curves[i].keyframe_points[idxs[i]].co.y = float(q[i])
    for fc in q_curves.values():
        fc.update()


def run(
    object: str | None = None,  # noqa: A002
    action: str | None = None,
    frames=None,
    tol_deg: float = 0.5,
    tol_m: float = 0.001,
    tol_scale: float = 0.001,
    root_motion: str | None = None,
    constant_speed: bool = False,
    min_cruise_ratio: float = 0.5,
    allow_hitches: bool = False,
    fix: bool = False,
) -> dict:
    if fix:
        bx.object_mode()
    if not object:
        raise ValueError("--object is required")
    ob = bpy.data.objects[object]
    if root_motion and root_motion not in ("<object>", ob.name):
        if ob.type != "ARMATURE":
            return {
                "ok": False,
                "error": f"--root-motion {root_motion!r} requires an ARMATURE (or '<object>' / {ob.name!r})",
            }
        if ob.pose is None or root_motion not in ob.pose.bones:
            return {
                "ok": False,
                "error": f"--root-motion bone {root_motion!r} not found on armature {ob.name!r}",
            }

    act, resolved_slot, resolve_err = _resolve_action_and_slot(ob, action, fix=fix)
    if resolve_err is not None:
        return {"ok": False, "error": resolve_err}

    scene = bpy.context.scene
    prev_frame, prev_subframe = scene.frame_current, scene.frame_subframe
    had_ad = ob.animation_data is not None
    ad = ob.animation_data_create()
    prev_use_nla, prev_action, prev_slot = ad.use_nla, ad.action, ad.action_slot
    f0 = prev_frame
    try:
        if action:
            ad.action = act
        if resolved_slot is not None:
            ad.action_slot = resolved_slot
        elif ad.action_slot is None:
            ad.action_slot = next(iter(ad.action_suitable_slots), None)
        if frames:
            f0, f1 = int(frames[0]), int(frames[1])
        else:
            f0, f1 = _slot_frame_range(act, ad.action_slot)
        ad.use_nla = False
        pops, hitches, cruise_summary = _check_seam(
            ob,
            f0,
            f1,
            tol_deg,
            tol_m,
            tol_scale,
            root_motion,
            constant_speed=bool(constant_speed),
            min_cruise_ratio=float(min_cruise_ratio),
        )
        loops_ok = (not pops) and (bool(allow_hitches) or not hitches)
        res: dict[str, object] = {
            "ok": True,
            "object": ob.name,
            "action": act.name,
            "slot": ad.action_slot.name_display if ad.action_slot else None,
            "frames": [f0, f1],
            "cyclic": act.use_cyclic,
            "constant_speed": bool(constant_speed),
            "loops": loops_ok,
            "pops": pops[:10],
            "hitches": hitches[:10],
        }
        if cruise_summary:
            res["cruise_check"] = cruise_summary

        if fix and (pops or (hitches and not allow_hitches)):
            if ad.action_slot is None:
                raise ValueError(f"action {act.name!r} has no bound slot on {ob.name!r} for --fix")
            cb = anim_utils.action_get_channelbag_for_slot(act, ad.action_slot)
            if cb is None:
                raise ValueError(f"action {act.name!r} slot {ad.action_slot.name_display!r} has no channelbag")

            obj_root = root_motion in ("<object>", ob.name)
            rm_path, rm_loc0, rm_desired_target = None, None, None
            if root_motion:
                rm_path, rm_loc0, rm_desired_target, pre_rm_err = _snapshot_root_motion_target(
                    ob, f0, f1, root_motion, obj_root
                )
                if pre_rm_err is not None:
                    return {"ok": False, "error": pre_rm_err}

            snap = _snapshot_channelbag(cb)
            hitch_owners = {h["bone"] for h in hitches}
            fixed_curves = 0

            # Group rotation_quaternion curves by data_path so antipodal 360-deg turns preserve hemisphere sign.
            quat_groups: dict[str, dict[int, object]] = {}
            scalar_curves: list = []
            rm_curves: list = []
            for fc in list(cb.fcurves):
                if rm_path is not None and fc.data_path == rm_path and fc.array_index in (0, 1, 2):
                    rm_curves.append(fc)
                    continue
                if fc.data_path.endswith("rotation_quaternion") and fc.array_index in (0, 1, 2, 3):
                    quat_groups.setdefault(fc.data_path, {})[fc.array_index] = fc
                else:
                    scalar_curves.append(fc)

            # 1a. Repair quaternion curves with hemisphere sign awareness (q_f1.dot(q_f0) < 0 -> -q_f0).
            for q_path, q_map in quat_groups.items():
                q_f0 = Quaternion([
                    float(q_map[i].evaluate(f0)) if i in q_map else (1.0 if i == 0 else 0.0) for i in range(4)
                ])
                q_f1 = Quaternion([
                    float(q_map[i].evaluate(f1)) if i in q_map else (1.0 if i == 0 else 0.0) for i in range(4)
                ])
                hemi_sign = -1.0 if q_f1.dot(q_f0) < 0.0 else 1.0
                target_q = q_f0 * hemi_sign
                owner = _curve_owner_key(q_path)
                any_q_changed = False
                for i, fc in q_map.items():
                    if _repair_curve_endpoint_and_tangents(
                        fc, f0, f1, float(target_q[i]), hemi_sign, smooth_seam=(owner in hitch_owners)
                    ):
                        fixed_curves += 1
                        any_q_changed = True
                if any_q_changed:
                    span_q = int(min(8, max(4, (f1 - f0) // 3))) if (f1 - f0) >= 6 else 1
                    _renormalize_quat_keys(q_map, [f0 + 1, *range(max(f0 + 1, f1 - span_q + 1), f1 + 1)])

            # 1b. Repair Euler (preserving 2*pi spin multiples) and other non-root-motion curves.
            for fc in scalar_curves:
                v0 = float(fc.evaluate(f0))
                v1 = float(fc.evaluate(f1))
                if fc.data_path.endswith("rotation_euler"):
                    turns = round((v1 - v0) / (2.0 * math.pi))
                    target_val = v0 + turns * (2.0 * math.pi)
                else:
                    target_val = v0
                owner = _curve_owner_key(fc.data_path)
                if _repair_curve_endpoint_and_tangents(
                    fc, f0, f1, target_val, 1.0, smooth_seam=(owner in hitch_owners)
                ):
                    fixed_curves += 1

            # 2. Solve root-motion local location AFTER parent/non-root fixes to hit the pre-snapshotted world target.
            if rm_path is not None and rm_desired_target is not None and rm_loc0 is not None:
                group_name = "" if obj_root else str(root_motion)
                written: set[int] = set()
                miss = None
                for _ in range(4):
                    rm_desired_local, rm_err = _solve_root_motion_local_at_f1(
                        ob, f1, root_motion, obj_root, rm_desired_target
                    )
                    if rm_err is not None:
                        _restore_channelbag(cb, snap)
                        return {"ok": False, "error": rm_err}
                    if rm_desired_local is None:
                        break
                    for idx in range(3):
                        target_val = float(rm_desired_local[idx])
                        fc = cb.fcurves.find(rm_path, index=idx)
                        cur_end = float(fc.evaluate(f1)) if fc is not None else float(rm_loc0[idx])
                        if abs(cur_end - target_val) > 1e-6:
                            _write_root_key(cb, rm_path, idx, f0, f1, float(rm_loc0[idx]), target_val, group_name, written)
                    actual = _root_position(ob, f0, f1, root_motion, obj_root)
                    miss = (actual - rm_desired_target).length
                    if miss <= tol_m:
                        break
                if miss is not None and miss > tol_m:
                    # Parent-curve fixes from step 1 may be what moved the root, so undo the whole repair.
                    _restore_channelbag(cb, snap)
                    fixed_curves = 0
                    res["root_motion_fix"] = (
                        f"reverted: closing root position still missed the target by {miss:.5f} m after refinement; "
                        "every key --fix wrote (parent curves included) was restored"
                    )
                else:
                    fixed_curves += len(written)
                    # Match boundary slopes on root-motion travel curves without altering f0/f1 travel values.
                    rm_owner = "<object>" if obj_root else str(root_motion)
                    if rm_owner in hitch_owners:
                        for idx in range(3):
                            fc = cb.fcurves.find(rm_path, index=idx)
                            if fc is not None and _repair_curve_endpoint_and_tangents(
                                fc, f0, f1, float(fc.evaluate(f1)), 1.0, smooth_seam=True
                            ):
                                if idx not in written:
                                    fixed_curves += 1

            pops2, hitches2, cruise_summary2 = _check_seam(
                ob,
                f0,
                f1,
                tol_deg,
                tol_m,
                tol_scale,
                root_motion,
                constant_speed=bool(constant_speed),
                min_cruise_ratio=float(min_cruise_ratio),
            )
            res.update(
                fixed_curves=fixed_curves,
                loops=(not pops2) and (bool(allow_hitches) or not hitches2),
                pops=pops2[:10],
                hitches=hitches2[:10],
            )
            if cruise_summary2:
                res["cruise_check"] = cruise_summary2

        if res["hitches"]:
            res["note"] = "velocity changes across the seam; match tangents (cyclic/free) or adjust frame 2 / N-1"
    finally:
        ad.use_nla = prev_use_nla
        if fix:
            scene.frame_set(f0)
        else:
            if not had_ad:
                ob.animation_data_clear()
            else:
                ad.action = prev_action
                if prev_action is not None:
                    ad.action_slot = prev_slot
            scene.frame_set(prev_frame, subframe=prev_subframe)

    return res


if __name__ == "__main__":
    p = bx.parser(__doc__)
    p.add_argument("--object", required=True)
    p.add_argument("--action", default=None)
    p.add_argument("--frames", type=int, nargs=2, default=None)
    p.add_argument("--tol-deg", type=float, default=0.5)
    p.add_argument("--tol-m", type=float, default=0.001)
    p.add_argument("--tol-scale", type=float, default=0.001)
    p.add_argument("--root-motion", default=None, help="bone (or <object> / armature name) whose horizontal X/Y travel is ignored")
    p.add_argument("--constant-speed", action="store_true", help="flag boundary speed drops vs interior median cruise speed on locomotion clips")
    p.add_argument("--min-cruise-ratio", type=float, default=0.5, help="minimum boundary/cruise speed ratio for --constant-speed (default: 0.5)")
    p.add_argument("--allow-hitches", action="store_true", help="allow velocity hitches to pass loops=True when endpoints match")
    p.add_argument("--fix", action="store_true")
    p.add_argument("--save", default=None)
    bx.cli(run, p)
