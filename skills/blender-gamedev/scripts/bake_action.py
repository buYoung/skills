"""Bake control-rig animations onto an export skeleton with Blender 5.x Layered Actions, root motion & NLA.

Performs visual-keyframe baking (one 5.x slotted action per clip, always including the exact final
frame even when --step > 1; bone scale omitted by default unless --scale is passed), optional
root-motion extraction (xy or xyz + horizontal yaw from hips onto root, counter-transforming all
root children cleanly), F-curve cleanup, NLA isolation (use_nla=False during sampling), strictly
verified owned follow-constraint muting (never altering artist Copy_* or unrelated constraints),
and verified owned NLA clip tracks (CLIP_<name>) with explicit 5.x action slots. Preflights ALL
target Action names (including shared self-bakes!) AND target NLA track ownership before mutating
any scene, Action, constraint, or track.

NLA track mute state:
  Generated CLIP_* tracks default to UNMUTED (mute_tracks=False) so both glTF (NLA_TRACKS) and
  FBX (bake_anim_use_nla_strips=True, bake_anim_use_all_actions=False) export every baked take
  (Blender's FBX exporter skips muted NLA tracks). Pass --mute-tracks only if you need muted
  tracks for manual playback isolation before export.

Usage:
  blender -b f.blend -P bake_action.py -- --list
  blender -b f.blend -P bake_action.py -- --source RIG_Body --target GAME_RIG_Body
      [--actions Walk Run] [--root-motion xy|xyz] [--no-root-yaw] [--hips spine]
      [--preserve-constraints | --clear-constraints] [--bake-morphs] [--morph-meshes Body Garment]
      [--step 1] [--no-clean] [--scale] [--mute-tracks] [--save out.blend]
  blender -b f.blend -P bake_action.py -- --target GAME_RIG_Body --follow
  MCP: import bake_action; bake_action.run(source="RIG_Body", target="GAME_RIG_Body", root_motion="xy", bake_morphs=True)
"""
from __future__ import annotations

import json
import math
import os
import sys

import bpy
from bpy_extras import anim_utils
from mathutils import Euler, Matrix, Quaternion, Vector

sys.dont_write_bytecode = True  # before the first local import on a raw Blender -P invocation
sys.path.insert(0, os.path.dirname(__file__))
import _bpyx as bx  # noqa: E402

GENERATOR_ID = "bake_action"
MUTED_FOLLOW_KEY = "bake_action_muted_follow"
FOLLOW_REGISTRY_KEY = "game_follow_constraints"
OWNED_TRACKS_KEY = "bake_action_owned_tracks"
OWNED_KEY_TRACKS_KEY = "bake_action_owned_key_tracks"
MUTED_MORPH_DRIVERS_KEY = "bake_action_muted_morph_drivers"


def list_actions() -> list[dict]:
    out = []
    for act in bpy.data.actions:
        cbs = [cb for layer in act.layers for strip in layer.strips for cb in strip.channelbags]
        out.append({
            "name": act.name,
            "range": [round(act.frame_range[0], 2), round(act.frame_range[1], 2)],
            "slots": [f"{s.target_id_type}:{s.name_display}" for s in act.slots],
            "fcurves": sum(len(cb.fcurves) for cb in cbs),
            "users": act.users,
            "fake_user": act.use_fake_user,
            "cyclic": act.use_cyclic,
        })
    return out


def _assign_action(ob, act, slot=None):
    ob.animation_data_create()
    ob.animation_data.action = act
    if slot is not None:
        ob.animation_data.action_slot = slot
    elif ob.animation_data.action_slot is None:
        slot = next(iter(ob.animation_data.action_suitable_slots), None) or act.slots.new(
            id_type="OBJECT", name=ob.name
        )
        ob.animation_data.action_slot = slot
    return ob.animation_data.action_slot


def _object_slots(act) -> list:
    """Slots of `act` an object can play (an unbound slot included)."""
    return [s for s in act.slots if s.target_id_type in ("OBJECT", "UNSPECIFIED")]


def _slot_frame_range(act, slot) -> tuple[float, float]:
    """Key/sample range of one slot (the Action's manual range when set), as an NLA strip playing that slot uses.

    Action.frame_range spans every slot, so another slot's keys (e.g. an artist's longer take) must not
    decide a clip's sampled frames, reported range or strip start.
    """
    if act.use_frame_range or slot is None:
        return float(act.frame_range[0]), float(act.frame_range[1])
    ranges = [
        fc.range()
        for layer in act.layers
        for kstrip in layer.strips
        if hasattr(kstrip, "channelbag")
        for bag in (kstrip.channelbag(slot),)
        if bag is not None
        for fc in bag.fcurves
        if len(fc.keyframe_points) or len(fc.sampled_points)
    ]
    if not ranges:
        return float(act.frame_range[0]), float(act.frame_range[1])
    return float(min(r[0] for r in ranges)), float(max(r[1] for r in ranges))


def _load_follow_records(tgt) -> list[dict[str, str]]:
    """Load strictly verified owned follow constraint records from `tgt['game_follow_constraints']`."""
    if FOLLOW_REGISTRY_KEY not in tgt:
        return []
    raw = json.loads(tgt[FOLLOW_REGISTRY_KEY])
    if isinstance(raw, list):
        return [r for r in raw if isinstance(r, dict)]
    return []


def _match_follow_record(
    pb_name: str,
    con,
    records: list[dict[str, str]],
    source_name: str | None = None,
) -> dict[str, str] | None:
    if con.type != "COPY_TRANSFORMS" or con.target is None:
        return None
    if source_name is not None and con.target.name != source_name:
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


def _mute_owned_follow(tgt, source_name: str) -> list[dict[str, str]]:
    """Mute ONLY currently active verified owned follow constraints targeting `source_name`."""
    records = _load_follow_records(tgt)
    if not records:
        return []
    muted: list[dict[str, str]] = []
    for pb in tgt.pose.bones:
        for con in pb.constraints:
            if not con.mute:
                rec = _match_follow_record(pb.name, con, records, source_name=source_name)
                if rec is not None:
                    con.mute = True
                    muted.append(dict(rec))
    if muted:
        prev = json.loads(tgt.get(MUTED_FOLLOW_KEY, "[]"))
        merged: dict[tuple[str, str, str, str], dict[str, str]] = {}
        for item in prev:
            if isinstance(item, dict):
                k = (item.get("bone", ""), item.get("name", ""), item.get("target", ""), item.get("subtarget", ""))
                merged[k] = item
        for item in muted:
            k = (item["bone"], item["name"], item["target"], item["subtarget"])
            merged[k] = item
        tgt[MUTED_FOLLOW_KEY] = json.dumps([merged[k] for k in sorted(merged)])
    return muted


def _unmute_owned_follow(tgt, source_name: str | None = None) -> list[dict[str, str]]:
    """Re-enable ONLY verified muted follow constraints recorded by bake_action/retarget."""
    records = _load_follow_records(tgt)
    restored: list[dict[str, str]] = []
    if MUTED_FOLLOW_KEY in tgt:
        recorded = json.loads(tgt[MUTED_FOLLOW_KEY])
        remaining: list[dict[str, str]] = []
        for item in recorded:
            if not isinstance(item, dict):
                continue
            bname = item.get("bone", "")
            cname = item.get("name", "")
            pb = tgt.pose.bones.get(bname)
            con = pb.constraints.get(cname) if pb is not None else None
            if con is None:
                continue
            if source_name is not None and (con.target is None or con.target.name != source_name):
                remaining.append(item)
                continue
            if records and _match_follow_record(bname, con, records, source_name=source_name) is None:
                remaining.append(item)
                continue
            con.mute = False
            restored.append(item)
        if remaining:
            tgt[MUTED_FOLLOW_KEY] = json.dumps(remaining)
        else:
            del tgt[MUTED_FOLLOW_KEY]
        return restored

    for pb in tgt.pose.bones:
        for con in pb.constraints:
            if con.mute:
                rec = _match_follow_record(pb.name, con, records, source_name=source_name)
                if rec is not None:
                    con.mute = False
                    restored.append(dict(rec))
    return restored


def _external_action_users(act, allowed_obj) -> list[str]:
    users = bpy.data.user_map(subset=[act]).get(act, set())
    return sorted(getattr(u, "name", str(u)) for u in users if u != allowed_obj)


# Strip timing/blending fields recorded at bake time; any later change is an artist edit.
STRIP_PLACEMENT_PROPS = (
    "frame_start", "frame_end", "action_frame_start", "action_frame_end", "scale", "repeat",
    "use_reverse", "blend_type", "extrapolation", "blend_in", "blend_out", "use_auto_blend",
    "influence", "use_animated_influence", "mute", "use_sync_length",
)


def _strip_placement(st) -> dict[str, object]:
    return {prop: getattr(st, prop) for prop in STRIP_PLACEMENT_PROPS}


def _strip_time_untouched(tgt, tr, st) -> bool:
    """bake_action never animates strip time or influence; any such keys, curves or drivers are artist edits."""
    if st.use_animated_time or st.use_animated_time_cyclic or st.use_animated_influence or len(st.fcurves):
        return False
    return not bx.animated_paths(tgt, f'animation_data.nla_tracks["{bpy.utils.escape_identifier(tr.name)}"]')


def _placement_matches(st, meta: dict) -> bool:
    """Compare the unrounded strip placement against the bake-time record."""
    placement = meta.get("placement")
    if not isinstance(placement, dict):
        # Records written before placement snapshots: the strip must still be exactly as bake_action created
        # it, i.e. at the registered start, spanning the generated Action's own frame range (an independent
        # record of the baked clip, so a trim of both the strip and its action range is caught; the range of
        # the slot the strip plays, not of other slots in that Action), with the
        # default timing and blending of a new strip.
        if "frame_start" not in meta:
            return True
        act_start, act_end = _slot_frame_range(st.action, st.action_slot)
        return (
            abs(st.frame_start - float(meta["frame_start"])) <= 1e-6
            and abs(st.action_frame_start - act_start) <= 1e-6
            and abs(st.action_frame_end - act_end) <= 1e-6
            and abs(st.frame_end - (st.frame_start + act_end - act_start)) <= 1e-6
            and abs(st.scale - 1.0) <= 1e-6
            and abs(st.repeat - 1.0) <= 1e-6
            and not st.use_reverse
            and st.blend_type == "REPLACE"
            and st.extrapolation == "HOLD"
            and abs(st.blend_in) <= 1e-6
            and abs(st.blend_out) <= 1e-6
            and not st.use_auto_blend
            and not st.mute
            and st.use_sync_length
        )
    for prop in STRIP_PLACEMENT_PROPS:
        if prop not in placement:
            return False
        cur, rec = getattr(st, prop), placement[prop]
        if isinstance(cur, float) and not isinstance(cur, bool):
            if not isinstance(rec, (int, float)) or abs(cur - float(rec)) > 1e-6:
                return False
        elif cur != rec:
            return False
    return True


def _generated_slot(act, tgt, meta):
    """The slot bake_action keys in its own Action: the recorded handle, else (older records) the only slot.

    Other slots in the same Action (e.g. an artist's alternate take) are never bake_action's. A record
    written before slot handles identifies the slot only while the Action has exactly one slot an object
    can play and it still carries the target's name; slot names can be changed, so with several slots any
    one of them may be the artist's and None is returned.
    """
    if act is None:
        return None
    handle = meta.get("slot_handle") if isinstance(meta, dict) else None
    if isinstance(handle, int) and not isinstance(handle, bool):
        return next((s for s in act.slots if s.handle == handle), None)
    slots = _object_slots(act)
    return slots[0] if len(slots) == 1 and slots[0].identifier == f"OB{tgt.name}" else None


def _legacy_slot_ambiguity(act, meta) -> int:
    """Number of object slots in an Action whose bake record has no slot handle (0 if not ambiguous)."""
    if act is None or (isinstance(meta, dict) and "slot_handle" in meta):
        return 0
    count = len(_object_slots(act))
    return count if count > 1 else 0


def _is_owned_nla_track(
    tr,
    tgt,
    owned_tracks: dict,
    expected_clip: str,
    expected_action_name: str,
) -> bool:
    """Return True ONLY if `tr` holds exclusively the single registered strip created by bake_action for this clip."""
    meta = owned_tracks.get(tr.name)
    if not isinstance(meta, dict):
        return False
    if meta.get("clip") != expected_clip or meta.get("action") != expected_action_name:
        return False
    if len(tr.strips) != 1:
        return False
    st = tr.strips[0]
    if st.action is None:
        return False
    expected_strip = meta.get("strip")
    if not expected_strip or st.name != expected_strip:
        return False
    if not _placement_matches(st, meta) or not _strip_time_untouched(tgt, tr, st):
        return False
    if st.action.name != expected_action_name:
        return False
    if (
        st.action.get("generated_by") != GENERATOR_ID
        or st.action.get("generated_target") != tgt.name
        or st.action.get("generated_clip") != expected_clip
    ):
        return False
    # The strip must still play the generated slot; a strip rebound to another slot is an artist edit.
    gen = _generated_slot(st.action, tgt, meta)
    if gen is None or st.action_slot_handle != gen.handle:
        return False
    return True


def _preflight_bake(acts, tgt, same: bool) -> tuple[dict[str, bpy.types.Action | None], str | None]:
    """Preflight ALL Action users (including self-bake!) and exact NLA strip ownership before mutation."""
    plan: dict[str, bpy.types.Action | None] = {}
    if same:
        for act in acts:
            ext = _external_action_users(act, tgt)
            if ext:
                return {}, (
                    f"self-bake action {act.name!r} is shared with external user(s) {ext}; "
                    "duplicate or isolate the action before self-baking"
                )
        return plan, None

    owned_tracks = json.loads(tgt.get(OWNED_TRACKS_KEY, "{}"))
    existing_tracks = [*tgt.animation_data.nla_tracks] if tgt.animation_data else []

    for act in acts:
        out_name = f"{tgt.name}|{act.name}"
        existing = bpy.data.actions.get(out_name)
        if existing is not None:
            if existing == act:
                return {}, f"target action {out_name!r} collides with source action"
            ext = _external_action_users(existing, tgt)
            is_owned = (
                existing.get("generated_by") == GENERATOR_ID
                and existing.get("generated_target") == tgt.name
            )
            if not is_owned or ext:
                return {}, (
                    f"action name collision: {out_name!r} already exists and is not exclusively owned by "
                    f"{GENERATOR_ID}/{tgt.name!r} (external users: {ext}); rename the clip or colliding action"
                )
            slots = _legacy_slot_ambiguity(existing, owned_tracks.get(f"CLIP_{act.name}"))
            if slots:
                return {}, (
                    f"cannot tell which of the {slots} slots in {out_name!r} bake_action generated: its record "
                    f"predates slot handles and slot names can be changed; move the other slots' animation to "
                    f"its own Action (or remove CLIP_{act.name} and {out_name!r} to bake afresh), then rerun"
                )
            plan[out_name] = existing
        else:
            plan[out_name] = None

        track_name = f"CLIP_{act.name}"
        for tr in existing_tracks:
            if tr.name == track_name and not _is_owned_nla_track(tr, tgt, owned_tracks, act.name, out_name):
                strip_info = [(s.name, s.action.name if s.action else None) for s in tr.strips]
                return {}, (
                    f"NLA track collision: {track_name!r} on {tgt.name!r} does not match the single registered "
                    f"bake_action strip for {act.name!r} (found strips: {strip_info}); rename or remove the track before baking"
                )
    return plan, None


def _sample_frames(f0: int, f1: int, step: int) -> list[int]:
    step_i = max(1, int(step))
    frames = [*range(f0, f1 + 1, step_i)]
    if not frames or frames[-1] != f1:
        frames.append(f1)
    return frames


def _rot_prop(pb) -> str:
    if pb.rotation_mode == "QUATERNION":
        return "rotation_quaternion"
    if pb.rotation_mode == "AXIS_ANGLE":
        return "rotation_axis_angle"
    return "rotation_euler"


def _insert_continuous_loc_rot(
    pb,
    frame: int,
    prev_quats: dict[str, Quaternion],
    prev_eulers: dict[str, Euler],
    include_rot: bool = True,
) -> None:
    pb.keyframe_insert("location", frame=frame)
    if not include_rot:
        return
    rprop = _rot_prop(pb)
    if rprop == "rotation_quaternion":
        q = pb.rotation_quaternion.copy()
        pq = prev_quats.get(pb.name)
        if pq is not None and q.dot(pq) < 0.0:
            pb.rotation_quaternion.negate()
        prev_quats[pb.name] = pb.rotation_quaternion.copy()
    elif rprop == "rotation_euler":
        pe = prev_eulers.get(pb.name)
        if pe is not None:
            e = pb.rotation_euler.copy()
            e.make_compatible(pe)
            pb.rotation_euler = e
        prev_eulers[pb.name] = pb.rotation_euler.copy()
    pb.keyframe_insert(rprop, frame=frame)


def _extract_root_motion(
    tgt,
    act,
    frames,
    hips: str | None,
    axes: str,
    extract_yaw: bool = True,
) -> str:
    root = next((b for b in tgt.pose.bones if b.parent is None), None)
    hp = tgt.pose.bones.get(hips) if hips else None
    if hp is None and root is not None:
        hp = next((b for b in root.children), None)
    if root is None or hp is None or root == hp or root not in hp.parent_recursive:
        return "skipped (requires a root bone with a hips descendant)"

    direct_children = list(root.children)
    _assign_action(tgt, act)
    sc = bpy.context.scene
    samples = []
    for f in frames:
        sc.frame_set(f)
        samples.append((
            f,
            root.matrix.copy(),
            hp.matrix.copy(),
            [(ch, ch.matrix.copy()) for ch in direct_children],
        ))

    # Temporarily mute active constraints on root & direct children while solving local counter-transforms
    # so live constraints on self-baked rigs never distort solved basis keys, then restore exact mute state.
    affected_pbs = [root, *direct_children]
    saved_con_mutes = [(con, con.mute) for pb in affected_pbs for con in pb.constraints]

    _, m_root_0, m_hp_0, _ = samples[0]
    root_pos_0 = m_root_0.translation.copy()
    root_rs_0 = m_root_0.to_3x3().to_4x4()
    r_hp_0_inv = m_hp_0.to_3x3().normalized().inverted()

    prev_yaw = 0.0
    prev_quats: dict[str, Quaternion] = {}
    prev_eulers: dict[str, Euler] = {}

    try:
        for con, _ in saved_con_mutes:
            con.mute = True
        for f, _, m_hips, ch_mats in samples:
            sc.frame_set(f)
            d = m_hips.translation - m_hp_0.translation
            delta = Vector((d.x, d.y, d.z if axes == "xyz" else 0.0))

            yaw = 0.0
            if extract_yaw:
                qd = (m_hips.to_3x3().normalized() @ r_hp_0_inv).to_quaternion()
                if qd.w < 0.0:
                    qd.negate()
                raw_yaw = 2.0 * math.atan2(qd.z, qd.w)
                while raw_yaw - prev_yaw > math.pi:
                    raw_yaw -= 2.0 * math.pi
                while raw_yaw - prev_yaw < -math.pi:
                    raw_yaw += 2.0 * math.pi
                yaw = raw_yaw
                prev_yaw = yaw

            rot_z = Matrix.Rotation(yaw, 4, "Z") if extract_yaw else Matrix.Identity(4)
            root.matrix = Matrix.Translation(root_pos_0 + delta) @ rot_z @ root_rs_0
            bpy.context.view_layer.update()

            for ch, m_ch in ch_mats:
                ch.matrix = m_ch
            bpy.context.view_layer.update()

            _insert_continuous_loc_rot(root, f, prev_quats, prev_eulers, include_rot=extract_yaw)
            for ch, _ in ch_mats:
                _insert_continuous_loc_rot(ch, f, prev_quats, prev_eulers, include_rot=True)
    finally:
        for con, prev_m in saved_con_mutes:
            con.mute = prev_m

    yaw_label = "+yaw" if extract_yaw else ""
    return f"{root.name} carries {axes}{yaw_label} motion from {hp.name} ({len(direct_children)} child bone(s) counter-transformed)"


def _reset_unkeyed_pose_bones(arm_ob, act, slot) -> None:
    """Reset pose-bone basis channels not keyed in `(act, slot)` so prior clip poses never leak across multi-clip bakes."""
    keyed_paths: set[str] = set()
    if act is not None and slot is not None:
        bag = anim_utils.action_get_channelbag_for_slot(act, slot)
        if bag is not None:
            keyed_paths = {fc.data_path for fc in bag.fcurves}
    for pb in arm_ob.pose.bones:
        esc = bpy.utils.escape_identifier(pb.name)
        prefix = f'pose.bones["{esc}"].'
        if f"{prefix}location" not in keyed_paths:
            pb.location = (0.0, 0.0, 0.0)
        if f"{prefix}rotation_quaternion" not in keyed_paths:
            pb.rotation_quaternion = (1.0, 0.0, 0.0, 0.0)
        if f"{prefix}rotation_euler" not in keyed_paths:
            pb.rotation_euler = (0.0, 0.0, 0.0)
        if f"{prefix}rotation_axis_angle" not in keyed_paths:
            pb.rotation_axis_angle = (0.0, 0.0, 1.0, 0.0)
        if f"{prefix}scale" not in keyed_paths:
            pb.scale = (1.0, 1.0, 1.0)


def _parse_key_block_path(data_path: str) -> str | None:
    prefix = 'key_blocks["'
    suffix = '"].value'
    if data_path.startswith(prefix) and data_path.endswith(suffix):
        raw = data_path[len(prefix) : -len(suffix)]
        return raw.replace('\\"', '"').replace("\\\\", "\\")
    return None


def _ensure_unique_shape_key_name(ob: bpy.types.Object) -> bpy.types.Key | None:
    sk = ob.data.shape_keys if (ob.type == "MESH" and ob.data is not None) else None
    if sk is None:
        return None
    desired = f"{ob.name}_Keys"
    other_uses = [
        o for o in bpy.data.objects
        if o is not ob and o.type == "MESH" and o.data is not None and o.data.shape_keys == sk
    ]
    if not other_uses and (sk.name == "Key" or sk.name.startswith("Key.")):
        sk.name = desired
    return sk


def _discover_morph_meshes(
    src: bpy.types.Object | None = None,
    tgt: bpy.types.Object | None = None,
    morph_meshes=None,
) -> list[bpy.types.Object]:
    """Discover character/garment/head meshes with shape keys associated with `src`/`tgt` or sharing morph names."""
    if morph_meshes:
        names = [morph_meshes] if isinstance(morph_meshes, str) else list(morph_meshes)
        return [
            bpy.data.objects[n]
            for n in names
            if n in bpy.data.objects
            and bpy.data.objects[n].type == "MESH"
            and bpy.data.objects[n].data.shape_keys is not None
            and len(bpy.data.objects[n].data.shape_keys.key_blocks) >= 2
        ]

    rigs = {r for r in (src, tgt) if r is not None}
    scene_meshes = [
        o for o in bpy.context.scene.objects
        if o is not None
        and o.type == "MESH"
        and o.data is not None
        and o.data.shape_keys is not None
        and len(o.data.shape_keys.key_blocks) >= 2
    ]
    if not rigs:
        return scene_meshes

    primary: list[bpy.types.Object] = []
    for ob in scene_meshes:
        arm_mods = {m.object for m in ob.modifiers if m.type == "ARMATURE" and m.object is not None}
        if (arm_mods & rigs) or (ob.parent in rigs):
            primary.append(ob)

    if not primary:
        return scene_meshes

    primary_names = {o.name for o in primary}
    shared_morphs = {
        kb.name
        for o in primary
        for kb in o.data.shape_keys.key_blocks[1:]
    }
    out = list(primary)
    for ob in scene_meshes:
        if ob in out:
            continue
        if ob.get("garment_source") in primary_names:
            out.append(ob)
            continue
        ob_morphs = {kb.name for kb in ob.data.shape_keys.key_blocks[1:]}
        if ob_morphs & shared_morphs:
            out.append(ob)
    return out


def _active_morph_names_on_mesh(ob: bpy.types.Object, clip_act: bpy.types.Action | None = None) -> set[str]:
    """Return morph names on `ob` that have F-Curves or drivers in `clip_act` or `ob.data.shape_keys.animation_data`."""
    sk = ob.data.shape_keys
    if sk is None:
        return set()
    active: set[str] = set()
    adt = sk.animation_data
    if clip_act is not None:
        for s in clip_act.slots:
            if s.target_id_type == "KEY" and (s.name_display == sk.name or s.identifier == f"KE{sk.name}"):
                bag = anim_utils.action_get_channelbag_for_slot(clip_act, s)
                if bag is not None:
                    for fc in bag.fcurves:
                        kn = _parse_key_block_path(fc.data_path)
                        if kn:
                            active.add(kn)
    if adt is not None:
        for fc in adt.drivers:
            if not fc.mute:
                kn = _parse_key_block_path(fc.data_path)
                if kn:
                    active.add(kn)
        if adt.action is not None:
            slot = adt.action_slot or next((s for s in adt.action.slots if s.target_id_type == "KEY"), None)
            bag = anim_utils.action_get_channelbag_for_slot(adt.action, slot) if slot is not None else None
            if bag is not None:
                for fc in bag.fcurves:
                    kn = _parse_key_block_path(fc.data_path)
                    if kn:
                        active.add(kn)
        for tr in adt.nla_tracks:
            for st in tr.strips:
                if st.action is not None and st.action_slot is not None:
                    bag = anim_utils.action_get_channelbag_for_slot(st.action, st.action_slot)
                    if bag is not None:
                        for fc in bag.fcurves:
                            kn = _parse_key_block_path(fc.data_path)
                            if kn:
                                active.add(kn)
    return active


def _sample_and_sync_morphs(
    meshes: list[bpy.types.Object],
    frames: list[int],
    src_act: bpy.types.Action | None = None,
) -> tuple[dict[str, dict[str, list[tuple[int, float]]]], list[str]]:
    """Evaluate live/driven shape-key weights across `frames` and synchronize leader -> follower morphs."""
    if not meshes or not frames:
        return {}, []

    saved_sk_state: list[tuple[bpy.types.AnimData, object, object, bool]] = []
    active_by_mesh: dict[str, set[str]] = {}
    for ob in meshes:
        _ensure_unique_shape_key_name(ob)
        active_by_mesh[ob.name] = _active_morph_names_on_mesh(ob, src_act)
        sk = ob.data.shape_keys
        if sk is not None and sk.animation_data is not None:
            adt = sk.animation_data
            saved_sk_state.append((adt, adt.action, adt.action_slot, bool(adt.use_nla)))
            adt.use_nla = False
            if src_act is not None:
                match_slot = next(
                    (
                        s for s in src_act.slots
                        if s.target_id_type == "KEY" and (s.name_display == sk.name or s.identifier == f"KE{sk.name}")
                    ),
                    None,
                )
                if match_slot is not None:
                    adt.action = src_act
                    adt.action_slot = match_slot

    raw_samples: dict[str, dict[str, list[tuple[int, float]]]] = {
        ob.name: {kb.name: [] for kb in ob.data.shape_keys.key_blocks[1:]}
        for ob in meshes
    }
    sc = bpy.context.scene
    try:
        for fr in frames:
            sc.frame_set(fr)
            bpy.context.view_layer.update()
            deps = bpy.context.evaluated_depsgraph_get()
            for ob in meshes:
                ev = ob.evaluated_get(deps)
                ev_sk = ev.data.shape_keys if ev.data is not None else None
                if ev_sk is None:
                    continue
                for kb in ev_sk.key_blocks[1:]:
                    raw_samples[ob.name][kb.name].append((fr, float(kb.value)))
    finally:
        for adt, p_act, p_slot, p_nla in saved_sk_state:
            adt.action = p_act
            if p_act is not None and p_slot is not None:
                adt.action_slot = p_slot
            adt.use_nla = p_nla

    # Group shared morph names and propagate animated/driven leader series onto passive follower meshes.
    all_morph_names: list[str] = []
    seen_m: set[str] = set()
    for ob in meshes:
        for kb in ob.data.shape_keys.key_blocks[1:]:
            if kb.name not in seen_m:
                seen_m.add(kb.name)
                all_morph_names.append(kb.name)

    mesh_by_name = {ob.name: ob for ob in meshes}
    baked_series: dict[str, dict[str, list[tuple[int, float]]]] = {ob.name: {} for ob in meshes}
    synced_names: list[str] = []

    for mname in all_morph_names:
        holders = [ob for ob in meshes if mname in raw_samples[ob.name]]
        leaders = [
            ob for ob in holders
            if mname in active_by_mesh[ob.name]
        ]
        if not leaders:
            leaders = [ob for ob in holders if any(abs(val) > 1e-6 for _, val in raw_samples[ob.name][mname])]
        if not leaders:
            continue
        # Prefer base body/head (non-garment) leader when choosing fallback synchronization source.
        primary_leaders = [ob for ob in leaders if not ob.get("garment_owner")] or leaders
        default_leader = primary_leaders[0]
        synced_names.append(mname)

        for ob in holders:
            if ob in leaders:
                baked_series[ob.name][mname] = list(raw_samples[ob.name][mname])
            else:
                src_body_name = ob.get("garment_source")
                leader = (
                    mesh_by_name[src_body_name]
                    if (isinstance(src_body_name, str) and src_body_name in mesh_by_name and mesh_by_name[src_body_name] in leaders)
                    else default_leader
                )
                baked_series[ob.name][mname] = list(raw_samples[leader.name][mname])

    return baked_series, synced_names


def _write_morph_series_to_action(
    act: bpy.types.Action,
    clip_name: str,
    meshes: list[bpy.types.Object],
    baked_series: dict[str, dict[str, list[tuple[int, float]]]],
    create_nla_tracks: bool = True,
    mute_tracks: bool = False,
    mute_source_rig_drivers: bpy.types.Object | None = None,
) -> dict[str, object]:
    """Write synchronized KEY ActionSlot F-Curves into `act` and bind Action + CLIP_* NLA strips."""
    lin_enum = bpy.types.Keyframe.bl_rna.properties["interpolation"].enum_items["LINEAR"].value
    written_meshes: dict[str, list[str]] = {}
    key_slots: dict[str, str] = {}
    muted_drivers = 0

    for ob in meshes:
        series_map = baked_series.get(ob.name) or {}
        if not series_map:
            continue
        sk = _ensure_unique_shape_key_name(ob)
        if sk is None:
            continue

        key_slot = next(
            (
                s for s in act.slots
                if s.target_id_type == "KEY" and (s.name_display == sk.name or s.identifier == f"KE{sk.name}")
            ),
            None,
        )
        if key_slot is None:
            key_slot = act.slots.new(id_type="KEY", name=sk.name)

        cb_k = anim_utils.action_ensure_channelbag_for_slot(act, key_slot)
        for mname, pts in series_map.items():
            if not pts or mname not in sk.key_blocks:
                continue
            dpath = f'key_blocks["{bpy.utils.escape_identifier(mname)}"].value'
            fc = cb_k.fcurves.ensure(dpath, index=0, group_name="Morphs")
            fc.keyframe_points.clear()
            fc.keyframe_points.add(len(pts))
            fc.keyframe_points.foreach_set("co", [v for pt in pts for v in pt])
            fc.keyframe_points.foreach_set("interpolation", [lin_enum] * len(pts))
            fc.update()

        sk.animation_data_create()
        sk.animation_data.action = act
        sk.animation_data.action_slot = key_slot

        if mute_source_rig_drivers is not None and sk.animation_data.drivers:
            recorded = json.loads(ob.get(MUTED_MORPH_DRIVERS_KEY, "[]"))
            rec_set = set(recorded) if isinstance(recorded, list) else set()
            for fc_d in sk.animation_data.drivers:
                if fc_d.mute:
                    continue
                targets_src = any(
                    t.id == mute_source_rig_drivers
                    for var in fc_d.driver.variables
                    for t in var.targets
                )
                if targets_src:
                    fc_d.mute = True
                    rec_set.add(fc_d.data_path)
                    muted_drivers += 1
            if rec_set:
                ob[MUTED_MORPH_DRIVERS_KEY] = json.dumps(sorted(rec_set))

        if create_nla_tracks:
            tname = f"CLIP_{clip_name}"
            owned_kt = json.loads(ob.get(OWNED_KEY_TRACKS_KEY, "{}"))
            tracks = sk.animation_data.nla_tracks
            # Reuse the strip in place. Its timing, sibling strips and NLA edits belong to the artist.
            tr = next((t for t in tracks if (meta := owned_kt.get(t.name, {})).get("clip") == clip_name
                       and meta.get("slot_handle") == key_slot.handle
                       and any(s.action == act and s.action_slot == key_slot for s in t.strips)), None)
            if tr is None:
                start = int(round(_slot_frame_range(act, key_slot)[0]))
                tr = tracks.new()
                tr.name = tname
                st = tr.strips.new(clip_name, start, act)
                st.name = clip_name
                st.action_slot = key_slot
                tr.mute = bool(mute_tracks)
                owned_kt[tr.name] = {"clip": clip_name, "action": act.name, "slot_handle": int(key_slot.handle),
                                     "mute": tr.mute}
            elif tr.mute == owned_kt[tr.name].get("mute", tr.mute):
                tr.mute = bool(mute_tracks)
                owned_kt[tr.name]["mute"] = tr.mute
            ob[OWNED_KEY_TRACKS_KEY] = json.dumps(owned_kt, sort_keys=True)

        written_meshes[ob.name] = sorted(series_map)
        key_slots[ob.name] = key_slot.identifier

    return {
        "meshes": written_meshes,
        "key_slots": key_slots,
        "muted_source_drivers": muted_drivers,
    }


def _unmute_owned_morph_drivers(meshes: list[bpy.types.Object]) -> int:
    restored = 0
    for ob in meshes:
        if MUTED_MORPH_DRIVERS_KEY not in ob:
            continue
        sk = ob.data.shape_keys if (ob.type == "MESH" and ob.data is not None) else None
        paths = set(json.loads(ob[MUTED_MORPH_DRIVERS_KEY]))
        if sk is not None and sk.animation_data is not None:
            for fc_d in sk.animation_data.drivers:
                if fc_d.data_path in paths and fc_d.mute:
                    fc_d.mute = False
                    restored += 1
        del ob[MUTED_MORPH_DRIVERS_KEY]
    return restored


def sync_morph_clips(
    meshes=None,
    armature: str | None = None,
    actions=None,
    frames=None,
    step: int = 1,
    create_nla_tracks: bool = True,
    mute_tracks: bool = False,
) -> dict[str, object]:
    """Synchronize and bake shared/driven morph F-Curves across character/garment/head meshes."""
    bx.object_mode()
    arm = bpy.data.objects[armature] if (armature and armature in bpy.data.objects) else None
    obs = _discover_morph_meshes(src=arm, tgt=arm, morph_meshes=meshes)
    if not obs:
        return {"ok": True, "synced_clips": [], "meshes": []}

    clip_acts: list[bpy.types.Action] = []
    if actions:
        act_names = [actions] if isinstance(actions, str) else list(actions)
        clip_acts = [bpy.data.actions[a] for a in act_names]
    else:
        seen_acts: set[str] = set()
        if arm is not None and arm.animation_data is not None and arm.animation_data.action is not None:
            a = arm.animation_data.action
            seen_acts.add(a.name)
            clip_acts.append(a)
        for ob in obs:
            adt = ob.data.shape_keys.animation_data if ob.data.shape_keys else None
            if adt is not None and adt.action is not None and adt.action.name not in seen_acts:
                seen_acts.add(adt.action.name)
                clip_acts.append(adt.action)

    sc = bpy.context.scene
    if not clip_acts:
        f0, f1 = (int(frames[0]), int(frames[1])) if frames else (int(sc.frame_start), int(sc.frame_end))
        sample_fr = _sample_frames(f0, f1, step)
        series, synced_names = _sample_and_sync_morphs(obs, sample_fr, src_act=None)
        if not synced_names:
            return {"ok": True, "synced_clips": [], "meshes": [o.name for o in obs]}
        act_name = f"{arm.name}|MorphSync" if arm is not None else f"{obs[0].name}|MorphSync"
        act = bpy.data.actions.get(act_name) or bpy.data.actions.new(act_name)
        act.use_fake_user = True
        w_info = _write_morph_series_to_action(
            act, "MorphSync", obs, series, create_nla_tracks=create_nla_tracks, mute_tracks=mute_tracks
        )
        return {
            "ok": True,
            "synced_clips": [{"action": act.name, "frames": [f0, f1], "morphs": synced_names, **w_info}],
            "meshes": [o.name for o in obs],
        }

    synced_clips: list[dict[str, object]] = []
    for act in clip_acts:
        if frames:
            f0, f1 = int(frames[0]), int(frames[1])
        else:
            f0, f1 = int(round(act.frame_range[0])), int(round(act.frame_range[1]))
        sample_fr = _sample_frames(f0, f1, step)
        series, synced_names = _sample_and_sync_morphs(obs, sample_fr, src_act=act)
        if not synced_names:
            continue
        clip_short = act.name.split("|", 1)[-1]
        w_info = _write_morph_series_to_action(
            act, clip_short, obs, series, create_nla_tracks=create_nla_tracks, mute_tracks=mute_tracks
        )
        synced_clips.append({"action": act.name, "frames": [f0, f1], "morphs": synced_names, **w_info})

    sc.frame_set(int(sc.frame_start))
    bpy.context.view_layer.update()
    return {
        "ok": True,
        "synced_clips": synced_clips,
        "meshes": [o.name for o in obs],
    }


def run(
    source: str | None = None,
    target: str | None = None,
    actions=None,
    root_motion: str | None = None,
    root_yaw: bool = True,
    no_root_yaw: bool | None = None,
    hips: str | None = None,
    preserve_constraints: bool = True,
    bake_morphs: bool = False,
    morph_meshes=None,
    step: int = 1,
    clean: bool = True,
    no_clean: bool | None = None,
    scale: bool = False,
    do_scale: bool | None = None,
    mute_tracks: bool = False,
    follow: bool = False,
    list: bool = False,  # noqa: A002
) -> dict:
    if no_root_yaw is not None:
        root_yaw = not bool(no_root_yaw)
    if no_clean is not None:
        clean = not bool(no_clean)
    if do_scale is not None:
        scale = bool(do_scale)

    bx.object_mode()
    if list:
        return {"ok": True, "actions": list_actions()}
    if not target:
        raise ValueError("--target is required")
    tgt = bpy.data.objects[target]
    if tgt.type != "ARMATURE":
        raise ValueError(f"{target!r} is not an ARMATURE")

    if follow:
        restored = _unmute_owned_follow(tgt, source_name=source)
        src_obj = bpy.data.objects.get(source) if source else None
        restored_drv = _unmute_owned_morph_drivers(_discover_morph_meshes(src=src_obj, tgt=tgt, morph_meshes=morph_meshes))
        if tgt.animation_data:
            tgt.animation_data.action = None
        return {
            "ok": True,
            "target": tgt.name,
            "following": True,
            "unmuted_constraints": len(restored),
            "unmuted_morph_drivers": restored_drv,
        }

    if not source and bake_morphs:
        return sync_morph_clips(
            meshes=morph_meshes,
            armature=tgt.name,
            actions=actions,
            step=step,
            create_nla_tracks=True,
            mute_tracks=mute_tracks,
        )

    if not source:
        raise ValueError("--source is required (pass --source X --target X for self-bake)")
    src = bpy.data.objects[source]
    if src.type != "ARMATURE":
        raise ValueError(f"{source!r} is not an ARMATURE")
    same = src == tgt

    if actions:
        act_names = [actions] if isinstance(actions, str) else [*actions]
        acts = [bpy.data.actions[a] for a in act_names]
    else:
        acts = [
            a for a in bpy.data.actions
            if any(s.target_id_type == "OBJECT" for s in a.slots)
            and not a.name.startswith(("QA_", f"{tgt.name}|"))
            and (src.animation_data and (a == src.animation_data.action or a.use_fake_user or a.users))
        ]
    if not acts:
        if bake_morphs:
            return sync_morph_clips(
                meshes=morph_meshes,
                armature=tgt.name,
                actions=None,
                step=step,
                create_nla_tracks=not same,
                mute_tracks=mute_tracks,
            )
        raise ValueError("no actions to bake (assign/fake-user them, or pass --actions)")

    # Preflight ALL Actions (including shared self-bakes) AND NLA tracks BEFORE mutating anything.
    action_plan, preflight_err = _preflight_bake(acts, tgt, same)
    if preflight_err is not None:
        return {"ok": False, "error": preflight_err}

    # Never clear constraints inside the per-clip loop: self-baking preserves source rig constraints by default
    # (--preserve-constraints), and even explicit --clear-constraints must wait until all clips finish sampling!
    opts = anim_utils.BakeOptions(
        only_selected=False,
        do_pose=True,
        do_object=False,
        do_visual_keying=True,
        do_constraint_clear=False,
        do_parents_clear=False,
        do_clean=clean,
        do_location=True,
        do_rotation=True,
        do_scale=bool(scale),
        do_bbone=False,
        do_custom_props=False,
    )

    src.animation_data_create()
    tgt.animation_data_create()
    prev_act = src.animation_data.action
    prev_slot = src.animation_data.action_slot
    prev_src_use_nla = bool(src.animation_data.use_nla)
    prev_tgt_use_nla = bool(tgt.animation_data.use_nla)
    owned_records = json.loads(tgt.get(OWNED_TRACKS_KEY, "{}")) if not same else {}
    baked: list[dict[str, object]] = []
    baked_slots: dict[str, object] = {}
    muted_follow_keys: set[tuple[str, str, str, str]] = set()
    morph_targets = _discover_morph_meshes(src=src, tgt=tgt, morph_meshes=morph_meshes) if bake_morphs else []
    morph_series_by_clip: dict[str, tuple[dict[str, dict[str, list[tuple[int, float]]]], list[str]]] = {}

    try:
        src.animation_data.use_nla = False
        tgt.animation_data.use_nla = False
        if morph_targets and not same:
            _unmute_owned_morph_drivers(morph_targets)

        for act in acts:
            src_slot = _assign_action(src, act)
            _reset_unkeyed_pose_bones(src, act, src_slot)
            f0, f1 = (int(round(v)) for v in _slot_frame_range(act, src_slot))
            frames = _sample_frames(f0, f1, step)
            if not same:
                _unmute_owned_follow(tgt, source_name=src.name)

            if morph_targets:
                morph_series_by_clip[act.name] = _sample_and_sync_morphs(morph_targets, frames, src_act=act)

            out_name = act.name if same else f"{tgt.name}|{act.name}"
            gen_slot = None
            if same:
                new_act = act
            else:
                existing = action_plan.get(out_name)
                if existing is not None:
                    new_act = existing
                    # Clear only the generated slot's keys; other slots in this Action keep their channels.
                    gen_slot = _generated_slot(new_act, tgt, owned_records.get(f"CLIP_{act.name}"))
                    if gen_slot is None:
                        gen_slot = new_act.slots.new(id_type="OBJECT", name=tgt.name)
                    for layer in new_act.layers:
                        for kstrip in layer.strips:
                            bag = kstrip.channelbag(gen_slot)
                            if bag is not None:
                                kstrip.channelbags.remove(bag)
                else:
                    new_act = bpy.data.actions.new(out_name)
                new_act["generated_by"] = GENERATOR_ID
                new_act["generated_target"] = tgt.name
                new_act["generated_clip"] = act.name

            new_act.use_fake_user = True
            if not same:
                _assign_action(tgt, new_act, gen_slot)

            anim_utils.bake_action(tgt, action=new_act, frames=frames, bake_options=opts)
            slot = _assign_action(tgt, new_act)
            baked_slots[act.name] = slot

            rec: dict[str, object] = {
                "clip": act.name,
                "action": new_act.name,
                "slot": slot.name_display,
                "requested_frames": [f0, f1],
                "sampled_frames": len(frames),
            }
            if root_motion:
                if not same:
                    for item in _mute_owned_follow(tgt, src.name):
                        muted_follow_keys.add((item["bone"], item["name"], item["target"], item["subtarget"]))
                rec["root_motion"] = _extract_root_motion(
                    tgt, new_act, frames, hips, root_motion, extract_yaw=bool(root_yaw)
                )

            written = _slot_frame_range(new_act, slot)
            written_start = round(written[0], 4)
            written_end = round(written[1], 4)
            rec["frames"] = [
                int(written_start) if written_start.is_integer() else written_start,
                int(written_end) if written_end.is_integer() else written_end,
            ]
            if morph_targets and act.name in morph_series_by_clip:
                m_series, m_names = morph_series_by_clip[act.name]
                if m_names:
                    m_info = _write_morph_series_to_action(
                        new_act,
                        act.name,
                        morph_targets,
                        m_series,
                        create_nla_tracks=not same,
                        mute_tracks=mute_tracks,
                        mute_source_rig_drivers=src if not same else None,
                    )
                    rec["morphs_baked"] = m_names
                    rec["morph_meshes"] = m_info["meshes"]
                    rec["morph_key_slots"] = m_info["key_slots"]
            new_act.use_cyclic = act.use_cyclic
            baked.append(rec)
    finally:
        if src.animation_data is not None:
            src.animation_data.use_nla = prev_src_use_nla
            if not same:
                src.animation_data.action = prev_act
                if prev_act is not None and prev_slot is not None:
                    src.animation_data.action_slot = prev_slot
        if tgt.animation_data is not None:
            tgt.animation_data.use_nla = prev_tgt_use_nla

    if not same:
        for item in _mute_owned_follow(tgt, src.name):
            muted_follow_keys.add((item["bone"], item["name"], item["target"], item["subtarget"]))
        ad = tgt.animation_data
        owned_tracks = json.loads(tgt.get(OWNED_TRACKS_KEY, "{}"))
        baked_by_track = {f"CLIP_{rec['clip']}": (str(rec["clip"]), str(rec["action"])) for rec in baked}
        for tr in [
            t for t in ad.nla_tracks
            if t.name in baked_by_track
            and _is_owned_nla_track(t, tgt, owned_tracks, baked_by_track[t.name][0], baked_by_track[t.name][1])
        ]:
            ad.nla_tracks.remove(tr)
        for rec in baked:
            act = bpy.data.actions[str(rec["action"])]
            tname = f"CLIP_{rec['clip']}"
            tr = ad.nla_tracks.new()
            tr.name = tname
            # Start where the baked slot's keys start (the Action's full range also spans other slots).
            start = int(round(_slot_frame_range(act, baked_slots[str(rec["clip"])])[0]))
            st = tr.strips.new(str(rec["clip"]), start, act)
            st.name = str(rec["clip"])
            # Play exactly the slot that was baked (never another, e.g. artist, slot of the same Action).
            st.action_slot = baked_slots[str(rec["clip"])]
            tr.mute = bool(mute_tracks)
            owned_tracks[tname] = {
                "clip": str(rec["clip"]),
                "action": act.name,
                "strip": st.name,
                "slot_handle": st.action_slot_handle,
                "frame_start": st.frame_start,
                "placement": _strip_placement(st),
            }
        tgt[OWNED_TRACKS_KEY] = json.dumps(owned_tracks)
        _assign_action(tgt, bpy.data.actions[str(baked[0]["action"])], baked_slots[str(baked[0]["clip"])])
        if morph_targets:
            first_act = bpy.data.actions[str(baked[0]["action"])]
            for m_ob in morph_targets:
                sk = m_ob.data.shape_keys
                if sk is None or sk.animation_data is None:
                    continue
                kslot = next(
                    (
                        s for s in first_act.slots
                        if s.target_id_type == "KEY" and (s.name_display == sk.name or s.identifier == f"KE{sk.name}")
                    ),
                    None,
                )
                if kslot is not None:
                    sk.animation_data.action = first_act
                    sk.animation_data.action_slot = kslot
    elif same and not preserve_constraints:
        for pb in tgt.pose.bones:
            for con in list(pb.constraints):
                pb.constraints.remove(con)

    src_constraints_remaining = sum(len(pb.constraints) for pb in src.pose.bones)
    return {
        "ok": True,
        "source": src.name,
        "target": tgt.name,
        "baked": baked,
        "scale_baked": bool(scale),
        "constraints_preserved": bool(preserve_constraints) if same else True,
        "source_constraints_count": src_constraints_remaining,
        "target_constraints_muted": bool(muted_follow_keys),
        "muted_follow_constraints": len(muted_follow_keys),
        "nla_tracks_muted": bool(mute_tracks) if not same else None,
        "morphs_synced": bool(morph_targets),
    }


if __name__ == "__main__":
    p = bx.parser(__doc__)
    p.add_argument("--list", action="store_true")
    p.add_argument("--source", default=None)
    p.add_argument("--target", default=None)
    p.add_argument("--actions", nargs="*", default=None)
    p.add_argument("--root-motion", choices=["xy", "xyz"], default=None)
    p.add_argument("--no-root-yaw", dest="root_yaw", action="store_false", help="keep horizontal yaw on hips instead of extracting onto root")
    p.add_argument("--hips", default=None)
    con_grp = p.add_mutually_exclusive_group()
    con_grp.add_argument(
        "--preserve-constraints",
        dest="preserve_constraints",
        action="store_true",
        default=True,
        help="preserve live constraints on self-bake (src == tgt) across multi-clip bakes (default)",
    )
    con_grp.add_argument(
        "--clear-constraints",
        dest="preserve_constraints",
        action="store_false",
        help="explicitly clear pose-bone constraints after all self-bake clips complete",
    )
    p.add_argument("--bake-morphs", action="store_true", help="evaluate and bake synchronized Body/Garment/JCM shape-key clips into KEY ActionSlots")
    p.add_argument("--morph-meshes", nargs="*", default=None, help="explicit mesh names for --bake-morphs (default: auto-discover rigged/garment meshes)")
    p.add_argument("--step", type=int, default=1)
    p.add_argument("--no-clean", dest="clean", action="store_false")
    p.add_argument("--scale", action="store_true", help="bake bone scale channels (disabled by default to avoid IK_Stretch scale keys)")
    p.add_argument("--mute-tracks", action="store_true", help="mute generated CLIP_* NLA tracks (note: FBX skips muted NLA tracks)")
    p.add_argument("--follow", action="store_true")
    p.add_argument("--save", default=None)
    bx.cli(run, p)
