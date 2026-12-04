"""Rigify pipeline: add/fit metarig, generate control rig, extract a clean game DEF skeleton (Blender 5.3+).

Steps (combine freely):
  --add TYPE      add metarig (basic_human | human | quadruped | basic_quadruped | horse | wolf | cat | bird | shark,
                  plus Rigify module paths basic.quadruped, basic.human, animals.wolf, animals.cat, animals.horse,
                  animals.bird, animals.shark)
  --fit MESH      fit metarig scale, bilateral humanoid/quadruped landmarks, and grounded pivot to MESH
  --no-face       remove facial bones from a 'human', 'wolf', or 'cat' metarig (prefer shape keys or lightweight jaw rigs)
  --generate      generate the Rigify control rig from --metarig (or the metarig just added)
  --game-skeleton build or safely regenerate GAME_<rig>: clean root + deform-only LBS hierarchy
                  (bbone_segments=1, contiguous use_connect=True, configurable --inherit-scale)
                  across humanoid and non-humanoid multi-limb/tail/wing/jaw DEF- hierarchies,
                  constrained via verified GAME_FOLLOW COPY_TRANSFORMS to the control rig.
                  Requires explicit ownership metadata on existing GAME_<rig> objects (never
                  auto-adopts hand-authored rigs), isolates shared armature data via copy(),
                  preflights bone-name and bidirectional DEF- <-> stripped mesh vertex-group
                  collisions before mutating any object, isolates shared mesh data when another
                  object uses a different rig, and preserves custom artist bones, unowned
                  constraints, skinned meshes, bone-parented child world transforms, and animation data.
                  Switching --keep-prefix on an existing rig renames generated bones in place, so
                  pose-bone constraints, Action/NLA/driver paths, constraint subtargets on other
                  objects, and bone-parented children follow the new names. The switch is refused
                  before any change while another object plays the same Action slot (Blender would
                  rewrite that object's channels too).

Usage:
  blender -b f.blend -P rigify_build.py -- --add basic_human --fit Body --generate --game-skeleton [--save out.blend]
  MCP: import rigify_build as rb; rb.run(add="basic_human", fit="Body", generate=True, game_skel=True)
"""
from __future__ import annotations

import json
import os
import re
import sys

import addon_utils
import bpy
from bpy_extras import anim_utils
from mathutils import Matrix, Vector

sys.dont_write_bytecode = True  # before the first local import on a raw Blender -P invocation
sys.path.insert(0, os.path.dirname(__file__))
import _bpyx as bx  # noqa: E402

ADD_OPS = {
    "basic_human": "armature_basic_human_metarig_add",
    "human": "armature_human_metarig_add",
    "quadruped": "armature_basic_quadruped_metarig_add",
    "basic_quadruped": "armature_basic_quadruped_metarig_add",
    "horse": "armature_horse_metarig_add",
    "wolf": "armature_wolf_metarig_add",
    "cat": "armature_cat_metarig_add",
    "bird": "armature_bird_metarig_add",
    "shark": "armature_shark_metarig_add",
}

ADD_ALIASES = {
    "basic.basic_human": "basic_human",
    "basic.human": "human",
    "basic.quadruped": "quadruped",
    "basic.basic_quadruped": "basic_quadruped",
    "animals.horse": "horse",
    "animals.wolf": "wolf",
    "animals.cat": "cat",
    "animals.bird": "bird",
    "animals.shark": "shark",
}


def _resolve_add_type(add: str) -> str:
    key = add.strip().lower()
    if key in ADD_OPS:
        return key
    if key in ADD_ALIASES:
        return ADD_ALIASES[key]
    valid = list(ADD_OPS) + list(ADD_ALIASES)
    raise ValueError(f"--add={add!r} invalid (valid: {valid})")

OWNER_ID = "rigify_build"
FOLLOW_CONSTRAINT_NAME = "GAME_FOLLOW"
FOLLOW_REGISTRY_KEY = "game_follow_constraints"
BONES_REGISTRY_KEY = "game_skeleton_bones"


def _ensure_rigify() -> None:
    if "rigify" not in bpy.context.preferences.addons:
        mod = addon_utils.enable("rigify", default_set=True, persistent=False)
        if mod is None and "rigify" not in bpy.context.preferences.addons:
            raise RuntimeError("Rigify add-on could not be enabled in this Blender installation")


def _bounds(ob) -> tuple[Vector, Vector]:
    bpy.context.view_layer.update()
    pts = [ob.matrix_world @ Vector(c) for c in ob.bound_box]
    lo = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
    hi = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
    return lo, hi


def _pct(vals: list[float], q: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = max(0.0, min(float(len(s) - 1), q * (len(s) - 1)))
    lo_i = int(idx)
    hi_i = min(len(s) - 1, lo_i + 1)
    frac = idx - lo_i
    return s[lo_i] * (1.0 - frac) + s[hi_i] * frac


def _slice_mesh_at_z(edges: list[tuple[Vector, Vector]], z_val: float) -> list[Vector]:
    """Exact cross-section points where mesh edges cross horizontal plane `z = z_val`."""
    out: list[Vector] = []
    for a, b in edges:
        za, zb = a.z, b.z
        if (za <= z_val <= zb) or (zb <= z_val <= za):
            dz = zb - za
            if abs(dz) <= 1e-7:
                out.append(0.5 * (a + b))
            else:
                t = (z_val - za) / dz
                out.append(a + (b - a) * t)
    return out


def _fit_humanoid_landmarks(meta, mesh, height: float) -> list[str]:
    """Align humanoid edit-bone pivots to bilateral mesh torso, leg, neck/head, and A/T-pose arm loops."""
    req = ("spine", "upper_arm.L", "forearm.L", "hand.L", "thigh.L", "shin.L", "foot.L")
    if any(b not in meta.data.bones for b in req) or height <= 1e-4:
        return []

    depsgraph = bpy.context.evaluated_depsgraph_get()
    eval_ob = mesh.evaluated_get(depsgraph)
    eval_me = eval_ob.to_mesh()
    try:
        to_meta = meta.matrix_world.inverted_safe() @ eval_ob.matrix_world
        raw_pts = [to_meta @ v.co for v in eval_me.vertices]
        raw_edges = [tuple(e.vertices) for e in eval_me.edges]
    finally:
        eval_ob.to_mesh_clear()

    if len(raw_pts) < 16 or not raw_edges:
        return []

    min_z = min(p.z for p in raw_pts)
    pts_n = [Vector((p.x, p.y, p.z - min_z)) for p in raw_pts]
    edges_n = [(pts_n[a], pts_n[b]) for a, b in raw_edges]
    import numpy as np
    z = np.array([(a.z, b.z) for a, b in edges_n])
    lo_z, hi_z = z.min(axis=1), z.max(axis=1)

    def section(plane):
        crossing = np.flatnonzero((lo_z <= plane) & (plane <= hi_z))
        return _slice_mesh_at_z((edges_n[i] for i in crossing.tolist()), plane)

    # Sample edges + vertices so low-poly blockouts and Skin-modifier meshes have dense spatial coverage.
    dense_pts: list[Vector] = list(pts_n)
    for a, b in edges_n:
        if (b - a).length > 0.04 * height:
            for k in (0.25, 0.5, 0.75):
                dense_pts.append(a + (b - a) * k)

    # 1. Estimate torso half-width and Y center via exact horizontal cross-sections at waist/ribcage.
    waist: list[Vector] = []
    for u in (0.53, 0.57, 0.61, 0.65):
        waist.extend(section(u * height))
    if len(waist) < 4:
        return []
    pos_wx = sorted(p.x for p in waist if p.x >= 0.0)
    torso_cut = pos_wx[-1] if pos_wx else 0.12 * height
    for idx in range(len(pos_wx) - 1):
        if pos_wx[idx] > 0.03 * height and (pos_wx[idx + 1] - pos_wx[idx]) > 0.03 * height:
            torso_cut = pos_wx[idx]
            break
    torso_pts = [p for p in waist if abs(p.x) <= torso_cut + 1e-5]
    torso_pos = [p.x for p in torso_pts if p.x >= 0.0]
    torso_half_x = max(_pct(torso_pos, 0.92), 0.04 * height) if torso_pos else 0.10 * height
    torso_y = _pct([p.y for p in torso_pts], 0.5) if torso_pts else 0.0

    # 2. Detect leg separation (crotch height + leg column X/Y) via horizontal cross-sections.
    gapped_bands: list[tuple[float, float, list[Vector]]] = []
    for bi in range(18):
        zc = (0.10 + (bi + 0.5) * (0.45 / 18.0)) * height
        band = section(zc)
        has_l = any(p.x > 0.02 * height for p in band)
        has_r = any(p.x < -0.02 * height for p in band)
        if has_l and has_r and min(abs(p.x) for p in band) > 0.008 * height:
            gapped_bands.append((zc, zc, band))

    has_legs = len(gapped_bands) >= 3
    crotch_z = min(max(gapped_bands[-1][1] + 0.012 * height, 0.36 * height), 0.58 * height) if has_legs else None

    # 3. Detect neck waist and head base via horizontal cross-sections along upper centerline.
    neck_z = head_z = None
    neck_bands: list[tuple[float, float]] = []
    for bi in range(14):
        zc = (0.73 + bi * (0.20 / 14.0)) * height
        sec = section(zc)
        band_x = [abs(p.x) for p in sec if abs(p.x) <= torso_half_x * 1.15]
        if len(band_x) >= 3:
            neck_bands.append((zc, _pct(band_x, 0.92)))
    if len(neck_bands) >= 4:
        z_min_w, min_w = min(neck_bands, key=lambda item: item[1])
        if min_w < 0.78 * torso_half_x:
            neck_z = min(max(z_min_w - 0.02 * height, 0.73 * height), 0.87 * height)
            head_z = min(max(z_min_w + 0.025 * height, neck_z + 0.03 * height), 0.93 * height)

    # 4. Detect bilateral arm span & centerline angle (handles T-pose, 30-45 deg A-pose, heroic/chibi spans).
    arm_pts = [p for p in dense_pts if p.x > torso_half_x * 1.06 and 0.36 * height <= p.z <= 0.93 * height]
    arm_tip_x = _pct([p.x for p in arm_pts], 0.98) if len(arm_pts) >= 6 else 0.0
    has_arms = len(arm_pts) >= 6 and arm_tip_x > torso_half_x * 1.35

    fitted: list[str] = []
    if not (has_legs or has_arms or neck_z is not None):
        return fitted

    bx.select_only([meta])
    bpy.ops.object.mode_set(mode="EDIT")
    try:
        eb = meta.data.edit_bones

        # Rigify chain modules can meet at a joint even when Blender use_connect is off.
        spine_joints = [(b.name, b.parent.name) for b in eb if b.name.startswith("spine.")
                        and b.parent and b.parent.name.startswith("spine")
                        and (b.head - b.parent.tail).length < 1e-5]

        # Fit spine/pelvis/neck/head vertical landmarks.
        spine_chain = [eb.get(n) for n in ("spine", "spine.001", "spine.002", "spine.003") if eb.get(n) is not None]
        if spine_chain and (crotch_z is not None or neck_z is not None):
            old_z0 = spine_chain[0].head.z
            old_z1 = spine_chain[-1].tail.z
            new_z0 = (crotch_z + 0.02 * height) if crotch_z is not None else old_z0
            new_z1 = neck_z if neck_z is not None else old_z1
            if new_z1 - new_z0 > 0.12 * height and abs(old_z1 - old_z0) > 1e-5:
                def map_sz(z: float) -> float:
                    return new_z0 + (z - old_z0) * ((new_z1 - new_z0) / (old_z1 - old_z0))

                dy_torso = torso_y - spine_chain[1].head.y if len(spine_chain) > 1 else 0.0
                for idx, sb in enumerate(spine_chain):
                    if idx == 0:
                        sb.head.z = map_sz(sb.head.z)
                        sb.head.y += dy_torso
                    else:
                        sb.head = spine_chain[idx - 1].tail.copy()
                    sb.tail.z = map_sz(sb.tail.z)
                    sb.tail.y += dy_torso
                for pn in ("pelvis.L", "pelvis.R"):
                    pb = eb.get(pn)
                    if pb is not None:
                        sign = 1.0 if pn.endswith(".L") else -1.0
                        pb.head = spine_chain[0].head.copy()
                        pb.tail.x = sign * max(torso_half_x * 0.72, abs(pb.tail.x))
                        pb.tail.z = spine_chain[0].tail.z
                fitted.append("torso")

        if neck_z is not None and head_z is not None:
            s3, s4, s5, s6 = eb.get("spine.003"), eb.get("spine.004"), eb.get("spine.005"), eb.get("spine.006")
            if s4 is not None and s5 is not None and s6 is not None:
                n_start = s3.tail.copy() if s3 is not None else Vector((0.0, torso_y, neck_z))
                mid_nz = 0.5 * (n_start.z + head_z)
                s4.head = n_start
                s4.tail = Vector((0.0, s4.tail.y, mid_nz))
                s5.head = s4.tail.copy()
                s5.tail = Vector((0.0, s5.tail.y, head_z))
                s6.head = s5.tail.copy()
                s6.tail = Vector((0.0, s6.tail.y, max(height * 0.99, head_z + 0.06 * height)))
                fitted.append("neck_head")

        # Fit legs to detected inguinal crease, knee centroid (preserving -Y IK pre-bend), and malleoli.
        if has_legs and crotch_z is not None:
            leg_pts = [p for _, _, band in gapped_bands for p in band if p.x > 0.015 * height]
            leg_x = min(max(_pct([p.x for p in leg_pts], 0.5), 0.035 * height), 0.22 * height)
            hip_z = min(crotch_z + 0.035 * height, (eb["spine"].tail.z if "spine" in eb else 0.56 * height))
            ankle_z = eb["foot.L"].head.z
            ank_pts = [p for p in section(ankle_z) if p.x > 0.01 * height]
            ank_x = _pct([p.x for p in ank_pts], 0.5) if len(ank_pts) >= 2 else leg_x
            ank_y = _pct([p.y for p in ank_pts], 0.55) if len(ank_pts) >= 2 else eb["foot.L"].head.y
            hip_pts = [p for p in section(hip_z) if p.x > 0.015 * height]
            hip_y = _pct([p.y for p in hip_pts], 0.5) if len(hip_pts) >= 2 else torso_y
            knee_z = 0.49 * hip_z + 0.51 * ankle_z
            knee_pts = [p for p in section(knee_z) if p.x > 0.01 * height]
            knee_x = _pct([p.x for p in knee_pts], 0.5) if len(knee_pts) >= 2 else 0.5 * (leg_x + ank_x)
            knee_y_raw = _pct([p.y for p in knee_pts], 0.45) if len(knee_pts) >= 2 else 0.5 * (hip_y + ank_y)
            knee_y = min(knee_y_raw, 0.5 * (hip_y + ank_y) - 0.016 * height)

            eb["thigh.L"].head = Vector((leg_x, hip_y, hip_z))
            eb["thigh.L"].tail = Vector((knee_x, knee_y, knee_z))
            eb["shin.L"].head = eb["thigh.L"].tail.copy()
            eb["shin.L"].tail = Vector((ank_x, ank_y, ankle_z))
            old_foot_head = eb["foot.L"].head.copy()
            foot_delta = eb["shin.L"].tail - old_foot_head
            eb["foot.L"].head = eb["shin.L"].tail.copy()
            eb["foot.L"].tail += foot_delta
            foot_low = [p for p in pts_n if p.z <= max(ankle_z, 0.07 * height) and p.x > 0.01 * height]
            if len(foot_low) >= 4:
                front_y = _pct([p.y for p in foot_low], 0.05)
                back_y = _pct([p.y for p in foot_low], 0.95)
                toe_z = eb["foot.L"].tail.z
                ball_y = ank_y + 0.65 * (front_y - ank_y)
                if ball_y < ank_y - 0.02 * height:
                    eb["foot.L"].tail = Vector((ank_x, ball_y, toe_z))
                    if "toe.L" in eb:
                        eb["toe.L"].head = eb["foot.L"].tail.copy()
                        eb["toe.L"].tail = Vector((ank_x, min(front_y, ball_y - 0.02 * height), toe_z))
                if "heel.02.L" in eb:
                    hw = max(0.025 * height, 0.35 * torso_half_x)
                    eb["heel.02.L"].head = Vector((ank_x - 0.5 * hw, max(back_y * 0.8, ank_y), 0.0))
                    eb["heel.02.L"].tail = Vector((ank_x + 0.5 * hw, max(back_y * 0.8, ank_y), 0.0))
            elif "toe.L" in eb:
                eb["toe.L"].head = eb["foot.L"].tail.copy()
                eb["toe.L"].tail += foot_delta
            fitted.append("legs")

        # Fit clavicle, shoulder, elbow (+Y IK pre-bend), forearm, and wrist along actual mesh arm centerline.
        if has_arms:
            sh_x = max(0.05 * height, torso_half_x * 0.95)
            span = max(arm_tip_x - sh_x, 0.08 * height)
            sh_slice = [p for p in arm_pts if sh_x <= p.x <= sh_x + 0.18 * span] or arm_pts
            sh_y = _pct([p.y for p in sh_slice], 0.5)
            sh_z = _pct([p.z for p in sh_slice], 0.58)

            wr_x = sh_x + 0.85 * span
            wr_slice = [p for p in arm_pts if abs(p.x - wr_x) <= 0.10 * span] or arm_pts
            wr_y = _pct([p.y for p in wr_slice], 0.5)
            wr_z = _pct([p.z for p in wr_slice], 0.5)

            el_x = 0.5 * (sh_x + wr_x)
            el_slice = [p for p in arm_pts if abs(p.x - el_x) <= 0.10 * span] or arm_pts
            el_y_raw = _pct([p.y for p in el_slice], 0.55)
            el_z = _pct([p.z for p in el_slice], 0.5)
            el_y = max(el_y_raw, 0.5 * (sh_y + wr_y) + 0.018 * height)

            old_hand_h = eb["hand.L"].head.copy()
            old_hand_t = eb["hand.L"].tail.copy()
            arm_dir = (Vector((wr_x, wr_y, wr_z)) - Vector((el_x, el_y, el_z)))
            arm_dir = arm_dir.normalized() if arm_dir.length > 1e-5 else Vector((1.0, 0.0, 0.0))
            hand_len = max(0.13 * span, 0.03 * height)
            hd_tail = Vector((wr_x, wr_y, wr_z)) + arm_dir * hand_len

            if "shoulder.L" in eb:
                eb["shoulder.L"].head = Vector((max(0.01 * height, sh_x * 0.12), sh_y - 0.04 * height, sh_z + 0.01 * height))
                eb["shoulder.L"].tail = Vector((sh_x * 0.86, sh_y, sh_z + 0.01 * height))
            eb["upper_arm.L"].head = Vector((sh_x, sh_y, sh_z))
            eb["upper_arm.L"].tail = Vector((el_x, el_y, el_z))
            eb["forearm.L"].head = eb["upper_arm.L"].tail.copy()
            eb["forearm.L"].tail = Vector((wr_x, wr_y, wr_z))
            eb["hand.L"].head = eb["forearm.L"].tail.copy()
            eb["hand.L"].tail = hd_tail

            # Rigidly carry finger descendants if present (e.g. 'human' metarig).
            finger_bones = list(eb["hand.L"].children_recursive)
            if finger_bones and (old_hand_t - old_hand_h).length > 1e-5:
                old_v = old_hand_t - old_hand_h
                new_v = hd_tail - eb["hand.L"].head
                q_h = old_v.normalized().rotation_difference(new_v.normalized())
                s_h = new_v.length / old_v.length
                for fb in finger_bones:
                    fb.head = eb["hand.L"].head + (q_h @ (fb.head - old_hand_h)) * s_h
                    fb.tail = eb["hand.L"].head + (q_h @ (fb.tail - old_hand_h)) * s_h
            fitted.append("arms")

        for child, parent in spine_joints:
            eb[child].head = eb[parent].tail.copy()

        # Mirror .L -> .R edit bones cleanly so bilateral positions and rolls match to precision.
        for b_l in list(eb):
            if not b_l.name.endswith(".L"):
                continue
            r_name = b_l.name[:-2] + ".R"
            b_r = eb.get(r_name)
            if b_r is None:
                continue
            b_r.head = Vector((-b_l.head.x, b_l.head.y, b_l.head.z))
            b_r.tail = Vector((-b_l.tail.x, b_l.tail.y, b_l.tail.z))
            b_r.roll = -b_l.roll
    finally:
        bpy.ops.object.mode_set(mode="OBJECT")

    return fitted


def _fit_quadruped_landmarks(meta, mesh, height: float) -> list[str]:
    """Align quadruped edit-bone fore/hind limb columns and Y body span while preserving IK pre-bend."""
    req = ("front_thigh.L", "front_shin.L", "front_foot.L", "thigh.L", "shin.L", "foot.L")
    if any(b not in meta.data.bones for b in req) or height <= 1e-4:
        return []

    depsgraph = bpy.context.evaluated_depsgraph_get()
    eval_ob = mesh.evaluated_get(depsgraph)
    eval_me = eval_ob.to_mesh()
    try:
        to_meta = meta.matrix_world.inverted_safe() @ eval_ob.matrix_world
        raw_pts = [to_meta @ v.co for v in eval_me.vertices]
    finally:
        eval_ob.to_mesh_clear()

    if len(raw_pts) < 16:
        return []

    min_z = min(p.z for p in raw_pts)
    pts_n = [Vector((p.x, p.y, p.z - min_z)) for p in raw_pts]
    low_pts = [p for p in pts_n if p.z <= 0.12 * height and p.x > 0.015 * height]
    if len(low_pts) < 6:
        return []

    ys = sorted(p.y for p in low_pts)
    mid_y = 0.5 * (ys[0] + ys[-1])
    front_paws = [p for p in low_pts if p.y < mid_y]
    hind_paws = [p for p in low_pts if p.y >= mid_y]
    if len(front_paws) < 2 or len(hind_paws) < 2:
        return []

    fx = min(max(_pct([p.x for p in front_paws], 0.5), 0.04 * height), 0.30 * height)
    fy = _pct([p.y for p in front_paws], 0.5)
    hx = min(max(_pct([p.x for p in hind_paws], 0.5), 0.04 * height), 0.30 * height)
    hy = _pct([p.y for p in hind_paws], 0.5)
    if (hy - fy) < 0.18 * height:
        return []

    fitted: list[str] = []
    bx.select_only([meta])
    bpy.ops.object.mode_set(mode="EDIT")
    try:
        eb = meta.data.edit_bones
        cur_fy = eb["front_foot.L"].tail.y
        cur_hy = eb["foot.L"].tail.y
        if abs(cur_hy - cur_fy) > 1e-4:
            y_scale = min(max((hy - fy) / (cur_hy - cur_fy), 0.55), 1.75)
            y_center_old = 0.5 * (cur_fy + cur_hy)
            y_center_new = 0.5 * (fy + hy)
            for b in eb:
                b.head.y = y_center_new + (b.head.y - y_center_old) * y_scale
                b.tail.y = y_center_new + (b.tail.y - y_center_old) * y_scale
            fitted.append("quadruped_length")

        cur_fx = eb["front_foot.L"].head.x
        if abs(cur_fx) > 1e-4:
            dx_f = fx - cur_fx
            for bname in ("shoulder.L", "front_thigh.L", "front_shin.L", "front_foot.L", "front_toe.L"):
                b = eb.get(bname)
                if b is None:
                    continue
                if bname == "shoulder.L":
                    b.tail.x = max(0.02 * height, b.tail.x + dx_f)
                else:
                    b.head.x = max(0.02 * height, b.head.x + dx_f)
                    b.tail.x = max(0.02 * height, b.tail.x + dx_f)
                if bname in ("front_foot.L", "front_toe.L"):
                    for ch in b.children_recursive:
                        ch.head.x += dx_f
                        ch.tail.x += dx_f
            fitted.append("forelegs")

        cur_hx = eb["foot.L"].head.x
        if abs(cur_hx) > 1e-4:
            dx_h = hx - cur_hx
            for bname in ("pelvis.L", "thigh.L", "shin.L", "foot.L", "toe.L"):
                b = eb.get(bname)
                if b is None:
                    continue
                if bname == "pelvis.L":
                    b.tail.x = max(0.02 * height, b.tail.x + dx_h)
                else:
                    b.head.x = max(0.02 * height, b.head.x + dx_h)
                    b.tail.x = max(0.02 * height, b.tail.x + dx_h)
                if bname in ("foot.L", "toe.L"):
                    for ch in b.children_recursive:
                        ch.head.x += dx_h
                        ch.tail.x += dx_h
            fitted.append("hindlegs")

        for b_l in list(eb):
            if not b_l.name.endswith(".L"):
                continue
            b_r = eb.get(b_l.name[:-2] + ".R")
            if b_r is None:
                continue
            b_r.head = Vector((-b_l.head.x, b_l.head.y, b_l.head.z))
            b_r.tail = Vector((-b_l.tail.x, b_l.tail.y, b_l.tail.z))
            b_r.roll = -b_l.roll
    finally:
        bpy.ops.object.mode_set(mode="OBJECT")
    return fitted


def _fit_metarig(meta, mesh) -> tuple[float, dict[str, object]]:
    lo, hi = _bounds(mesh)
    ml, mh = _bounds(meta)
    height = max(hi.z - lo.z, 1e-6)
    meta_h = max(mh.z - ml.z, 1e-6)
    meta_ly = max(mh.y - ml.y, 1e-6)
    mesh_ly = max(hi.y - lo.y, 1e-6)
    has_limbs = any(k in meta.data.bones for k in ("thigh.L", "front_thigh.L"))
    if (not has_limbs) and meta_ly > 1.8 * meta_h and mesh_ly > 1.2 * height:
        scale = mesh_ly / meta_ly
    else:
        scale = height / meta_h
    meta.location = Vector((0.0, 0.0, 0.0))
    meta.rotation_euler = (0.0, 0.0, 0.0)
    meta.scale = (scale, scale, scale)
    bx.select_only([meta])
    bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)

    # Ensure metarig edit bones sit with local X-center = 0 and local base Z = 0 before world placement.
    ml, mh = _bounds(meta)
    local_mid_x = 0.5 * (ml.x + mh.x)
    if abs(local_mid_x) > 1e-5 or abs(ml.z) > 1e-5:
        bx.select_only([meta])
        bpy.ops.object.mode_set(mode="EDIT")
        try:
            shift = Vector((-local_mid_x, 0.0, -ml.z))
            for b in meta.data.edit_bones:
                b.head += shift
                b.tail += shift
        finally:
            bpy.ops.object.mode_set(mode="OBJECT")

    mid_x = 0.5 * (lo.x + hi.x)
    mid_y = 0.5 * (lo.y + hi.y)
    width = max(hi.x - lo.x, 1.0)
    mesh_loc = mesh.matrix_world.translation
    grounded_at_origin = (
        abs(mid_x) <= 0.02 * width
        and abs(lo.z) <= 0.02 * height
        and (
            abs(mid_y) <= 0.02 * max(height, mesh_ly)
            or (abs(mesh_loc.x) <= 1e-2 and abs(mesh_loc.y) <= 1e-2 and lo.y <= 0.0 <= hi.y)
        )
    )
    meta.location = Vector((0.0, 0.0, 0.0)) if grounded_at_origin else Vector((mid_x, mid_y, lo.z))
    bpy.context.view_layer.update()

    landmarks = _fit_humanoid_landmarks(meta, mesh, height)
    if not landmarks:
        landmarks = _fit_quadruped_landmarks(meta, mesh, height)
    bpy.context.view_layer.update()
    return round(scale, 4), {
        "grounded_at_origin": grounded_at_origin,
        "pivot": bx.r(meta.location),
        "landmarks_fitted": landmarks,
    }


def _fit(meta, mesh) -> float:
    return _fit_metarig(meta, mesh)[0]


def _remove_face(meta) -> int:
    bx.select_only([meta])
    bpy.ops.object.mode_set(mode="EDIT")
    removed = 0
    try:
        eb = meta.data.edit_bones
        face = eb.get("face")
        if face is not None:
            for bone in [face] + list(face.children_recursive):
                eb.remove(bone)
                removed += 1
    finally:
        bpy.ops.object.mode_set(mode="OBJECT")
    return removed


def _generate(meta):
    _ensure_rigify()
    meta_loc = meta.location.copy()
    bx.select_only([meta])
    res = bpy.ops.pose.rigify_generate()
    if res != {"FINISHED"}:
        raise RuntimeError("rigify_generate failed (verify metarig bone rig_types)")
    rig = meta.data.rigify_target_rig
    if rig is None:
        raise RuntimeError("rigify_generate succeeded but rigify_target_rig is None")
    if meta_loc.length > 1e-6:
        rig.location = meta_loc
        bpy.context.view_layer.update()
    return rig


def _is_owned_game_skeleton(ob, rig) -> bool:
    """Require explicit verified ownership metadata; never auto-adopt untagged rigs."""
    return (
        ob.type == "ARMATURE"
        and ob.get("game_skeleton_generated") is True
        and ob.get("game_skeleton_owner") == OWNER_ID
        and ob.get("game_skeleton_source") == rig.name
    )


def _load_follow_records(ob) -> list[dict[str, str]]:
    if FOLLOW_REGISTRY_KEY not in ob:
        return []
    raw = json.loads(ob[FOLLOW_REGISTRY_KEY])
    if isinstance(raw, list):
        return [r for r in raw if isinstance(r, dict)]
    return []


def _matches_follow_record(pb_name: str, con, records: list[dict[str, str]]) -> bool:
    if con.type != "COPY_TRANSFORMS" or con.target is None:
        return False
    for rec in records:
        if (
            rec.get("bone") == pb_name
            and rec.get("name") == con.name
            and rec.get("target") == con.target.name
            and rec.get("subtarget") == con.subtarget
        ):
            return True
    return False


def _prev_subtarget_map(existing_gs, rig) -> dict[str, str]:
    """Map source control-rig deform bone names to their previously generated GAME_<rig> bone names."""
    mapping: dict[str, str] = {}
    if existing_gs is None:
        return mapping
    for rec in _load_follow_records(existing_gs):
        if rec.get("target") == rig.name and rec.get("subtarget") and rec.get("bone"):
            mapping[rec["subtarget"]] = rec["bone"]
    return mapping


def _plan_mesh_rebinds(
    rig,
    existing_gs,
    def_names: set[str],
    new_sub_to_bone: dict[str, str],
    prev_sub_to_bone: dict[str, str],
    strip: bool,
) -> dict[bpy.types.Object, dict[str, object]]:
    """Preflight ALL bound meshes (bidirectional DEF- <-> stripped + multi-rig safety) before mutation."""
    new_deform_names = set(new_sub_to_bone.values())
    prev_deform_gs = {b.name for b in existing_gs.data.bones if b.use_deform} if existing_gs is not None else set()
    plans: dict[bpy.types.Object, dict[str, object]] = {}

    for ob in bpy.data.objects:
        if ob.type != "MESH":
            continue
        targets_rig = any(m.type == "ARMATURE" and m.object == rig for m in ob.modifiers)
        targets_gs = existing_gs is not None and any(m.type == "ARMATURE" and m.object == existing_gs for m in ob.modifiers)
        if not (targets_rig or targets_gs):
            continue

        existing_vgs = {vg.name for vg in ob.vertex_groups}
        raw_remap: dict[str, str] = {}
        if targets_rig:
            for src_name, dst_name in new_sub_to_bone.items():
                if src_name != dst_name and src_name in existing_vgs:
                    raw_remap[src_name] = dst_name
        if targets_gs:
            for src_name, old_gs_name in prev_sub_to_bone.items():
                dst_name = new_sub_to_bone.get(src_name)
                if dst_name is not None and old_gs_name != dst_name and old_gs_name in existing_vgs:
                    raw_remap[old_gs_name] = dst_name
            if strip:
                for src_name, dst_name in new_sub_to_bone.items():
                    if src_name != dst_name and src_name in existing_vgs and src_name not in raw_remap:
                        raw_remap[src_name] = dst_name

        # Check stray DEF- groups on meshes bound to rig/gs if strip=True.
        if strip:
            for vg_name in sorted(existing_vgs):
                if vg_name.startswith("DEF-") and vg_name not in raw_remap:
                    stripped = vg_name[4:]
                    if stripped in existing_vgs and stripped not in raw_remap:
                        raise ValueError(
                            f"mesh {ob.name!r}: cannot strip {vg_name!r} -> {stripped!r} because vertex group "
                            f"{stripped!r} already exists (utility mask or colliding group); rename it or pass --keep-prefix"
                        )

        # Verify remap target uniqueness and check against existing unremapped vertex groups (BOTH directions!).
        vacated = set(raw_remap.keys())
        targets_list = list(raw_remap.values())
        if len(set(targets_list)) != len(targets_list):
            dups = sorted({t for t in targets_list if targets_list.count(t) > 1})
            raise ValueError(
                f"mesh {ob.name!r}: multiple vertex groups remap to the same target name(s) {dups}"
            )
        for old_vg, new_vg in sorted(raw_remap.items()):
            if new_vg in (existing_vgs - vacated):
                raise ValueError(
                    f"mesh {ob.name!r}: cannot remap vertex group {old_vg!r} -> {new_vg!r} because vertex group "
                    f"{new_vg!r} already exists (utility mask or colliding group); rename it before regenerating"
                )

        # Refuse if `ob` ALSO has an Armature modifier targeting a DIFFERENT rig whose deform bones would break.
        if raw_remap:
            for mod in ob.modifiers:
                if mod.type == "ARMATURE" and mod.object not in (None, rig, existing_gs):
                    other_def = {b.name for b in mod.object.data.bones if b.use_deform}
                    broken = sorted(vacated & other_def)
                    if broken:
                        raise ValueError(
                            f"mesh {ob.name!r}: remapping vertex group(s) {broken} would break another "
                            f"Armature modifier targeting {mod.object.name!r}"
                        )

        # Check unrelated existing non-deform groups that would collide with newly bound deform bones.
        if targets_rig:
            unbound_existing = existing_vgs - def_names - vacated
            newly_bound_collisions = sorted(unbound_existing & new_deform_names)
            if newly_bound_collisions:
                raise ValueError(
                    f"mesh {ob.name!r}: existing non-deform vertex group(s) {newly_bound_collisions} collide with "
                    f"generated game bone(s) of GAME_{rig.name}; rename the group(s) or pass --keep-prefix"
                )
        elif targets_gs and existing_gs is not None:
            added_deform = new_deform_names - prev_deform_gs - set(raw_remap.values())
            unbound_existing = existing_vgs - prev_deform_gs - vacated
            newly_bound_collisions = sorted(unbound_existing & added_deform)
            if newly_bound_collisions:
                raise ValueError(
                    f"mesh {ob.name!r}: existing non-deform vertex group(s) {newly_bound_collisions} collide with "
                    f"newly added game bone(s) of GAME_{rig.name}; rename the group(s) or pass --keep-prefix"
                )

        plans[ob] = {
            "targets_rig": targets_rig,
            "targets_gs": targets_gs,
            "remap": raw_remap,
        }

    return plans


def _apply_vg_remap(ob, remap: dict[str, str]) -> None:
    """Safely rename vertex groups using a two-phase temp pass so swap cycles never collide."""
    if not remap:
        return
    temp_map: list[tuple[bpy.types.VertexGroup, str]] = []
    idx = 0
    for old_name, new_name in remap.items():
        vg = ob.vertex_groups.get(old_name)
        if vg is None or old_name == new_name:
            continue
        tmp_name = f"__rigify_remap_{idx}__"
        while tmp_name in ob.vertex_groups:
            idx += 1
            tmp_name = f"__rigify_remap_{idx}__"
        vg.name = tmp_name
        temp_map.append((vg, new_name))
        idx += 1
    for vg, new_name in temp_map:
        vg.name = new_name


def _isolate_rebind_meshes(mesh_plans: dict[bpy.types.Object, dict[str, object]]) -> None:
    """Copy mesh data for planned meshes whose other users would not receive the identical group remap."""
    for ob, plan in mesh_plans.items():
        remap = plan["remap"]
        if not remap or ob.data.users <= 1:
            continue
        mesh_data = ob.data
        mesh_users = [u for u in bpy.data.objects if u.type == "MESH" and u.data == mesh_data]
        all_identical = (
            len(mesh_users) == mesh_data.users
            and all(u in mesh_plans and mesh_plans[u]["remap"] == remap for u in mesh_users)
        )
        if not all_identical:
            ob.data = mesh_data.copy()


def _slot_uses(holder):
    """Yield (Action, slot handle) for every way `holder` plays an Action slot.

    Covers the active Action, the tweak-mode stored Action, every NLA strip, and object and pose-bone
    Action Constraints (a bone rename also rewrites the slots the renamed armature's own Action
    Constraints use).
    """
    constraint_sets = [getattr(holder, "constraints", ())]
    pose = getattr(holder, "pose", None)
    if pose is not None:
        constraint_sets += [pb.constraints for pb in pose.bones]
    for constraints in constraint_sets:
        for con in constraints:
            if con.type == "ACTION" and con.action is not None:
                yield con.action, con.action_slot_handle

    adt = getattr(holder, "animation_data", None)
    if adt is None:
        return

    def strips(items):
        for st in items:
            yield st
            yield from strips(st.strips)

    if adt.action is not None:
        yield adt.action, adt.action_slot_handle
    tweak = getattr(adt, "action_tweak_storage", None)
    if tweak is not None:
        yield tweak, adt.action_slot_handle_tweak_storage
    for tr in adt.nla_tracks:
        for st in strips(tr.strips):
            if st.action is not None:
                yield st.action, st.action_slot_handle


def _shared_rename_slots(ob, old_names) -> list[str]:
    """Describe Action slots `ob` plays whose bone channels a rename would rewrite for other users too.

    Renaming a bone rewrites `pose.bones["old"]` paths in the channelbag of each slot the armature
    uses; every other ID playing the same Action slot would lose those channels.
    """
    if not old_names:
        return []
    prefixes = tuple(f'pose.bones["{bpy.utils.escape_identifier(n)}"]' for n in old_names)
    found: list[str] = []
    seen: set[tuple[int, int]] = set()
    for action, handle in _slot_uses(ob):
        if (action.as_pointer(), handle) in seen:
            continue
        seen.add((action.as_pointer(), handle))
        slot = next((s for s in action.slots if s.handle == handle), None)
        bag = anim_utils.action_get_channelbag_for_slot(action, slot) if slot is not None else None
        if bag is None or not any(fc.data_path.startswith(prefixes) for fc in bag.fcurves):
            continue
        others = sorted(
            getattr(u, "name", str(u))
            for u in bpy.data.user_map(subset=[action]).get(action, set())
            if u != ob and any(a == action and h == handle for a, h in _slot_uses(u))
        )
        if others:
            found.append(f"{action.name!r} slot {slot.identifier!r} (also played by {others})")
    return found


def game_skeleton(
    rig,
    strip: bool = True,
    inherit_scale: str = "ALIGNED",
) -> tuple[bpy.types.Object, int, list[str]]:
    """Build or in-place regenerate GAME_<rig> with strict ownership & collision preflight."""
    if rig.type != "ARMATURE":
        raise ValueError(f"{rig.name!r} is not an ARMATURE")
    valid_inh = ("FULL", "FIX_SHEAR", "ALIGNED", "AVERAGE", "NONE", "NONE_LEGACY")
    if inherit_scale not in valid_inh:
        raise ValueError(f"inherit_scale={inherit_scale!r} invalid (valid: {list(valid_inh)})")
    defs = [b for b in rig.data.bones if b.use_deform]
    if not defs:
        raise ValueError(f"{rig.name!r} has no deform bones")

    rename = (lambda n: n[4:] if strip and n.startswith("DEF-") else n)
    mapped_list = [rename(b.name) for b in defs]
    if len(set(mapped_list)) != len(mapped_list):
        dups = sorted({n for n in mapped_list if mapped_list.count(n) > 1})
        raise ValueError(f"deform bone names collide after stripping DEF- prefix: {dups}; pass --keep-prefix")

    def_names = {b.name for b in defs}
    new_sub_to_bone = {b.name: rename(b.name) for b in defs}
    has_deform_root = "root" in mapped_list
    new_bone_names = set(mapped_list) | (set() if has_deform_root else {"root"})

    name = f"GAME_{rig.name}"
    existing = bpy.data.objects.get(name)
    prev_generated_bones: set[str] = set()
    prev_sub_to_bone: dict[str, str] = {}
    if existing is not None:
        if existing == rig:
            raise ValueError(f"cannot generate game skeleton onto source rig {rig.name!r}")
        if not _is_owned_game_skeleton(existing, rig):
            raise ValueError(
                f"object {name!r} already exists and lacks verified rigify_build ownership for {rig.name!r}; "
                "rename or remove it before regenerating"
            )
        prev_generated_bones = set(json.loads(existing.get(BONES_REGISTRY_KEY, "[]")))
        prev_sub_to_bone = _prev_subtarget_map(existing, rig)
        artist_bones = {b.name for b in existing.data.bones} - prev_generated_bones
        bone_collisions = sorted(new_bone_names & artist_bones)
        if bone_collisions:
            raise ValueError(
                f"cannot regenerate {name!r}: incoming generated bone(s) {bone_collisions} collide with "
                "unowned artist bone(s) on the game skeleton"
            )

    # Preflight ALL bound meshes (bidirectional DEF- <-> stripped + multi-rig safety) BEFORE any mutation.
    mesh_plans = _plan_mesh_rebinds(
        rig, existing, def_names, new_sub_to_bone, prev_sub_to_bone, strip=strip
    )

    bone_remap = {
        old_b: new_sub_to_bone[sub]
        for sub, old_b in prev_sub_to_bone.items()
        if sub in new_sub_to_bone and old_b != new_sub_to_bone[sub]
    }
    if existing is not None:
        shared_slots = _shared_rename_slots(existing, set(bone_remap))
        if shared_slots:
            raise ValueError(
                f"cannot rename bones {sorted(bone_remap)} on {name!r}: Blender would also rewrite the bone "
                f"channels other objects play from {shared_slots}; give {name!r} its own Action or slot (or "
                "unassign it from the other objects), then rerun"
            )

    def _candidate_def(par_name: str) -> str | None:
        if par_name in def_names:
            return par_name
        stem = par_name[4:] if par_name.startswith(("ORG-", "MCH-")) else par_name
        for cand_stem in (
            stem,
            re.sub(r"_(master|fk)(\.\d+)?$", r"\2", stem),
        ):
            cand = f"DEF-{cand_stem}"
            if cand in def_names:
                return cand
        return None

    raw_parent_map: dict[str, str | None] = {}
    for b in defs:
        par = b.parent
        chosen = None
        while par is not None:
            cand = _candidate_def(par.name)
            if cand is not None and cand != b.name:
                chosen = cand
                break
            par = par.parent
        raw_parent_map[b.name] = chosen

    def deform_parent(bone):
        cur = raw_parent_map.get(bone.name)
        seen = {bone.name}
        while cur is not None and cur in seen:
            par_bone = rig.data.bones.get(cur)
            cur = raw_parent_map.get(par_bone.name) if par_bone else None
        # Verify full ancestor chain has no cycle back to `bone.name`.
        walk = cur
        chain_seen = {bone.name}
        while walk is not None:
            if walk in chain_seen:
                return None
            chain_seen.add(walk)
            walk = raw_parent_map.get(walk)
        return cur

    bx.object_mode()
    prev_sel = [o for o in bpy.context.view_layer.objects if o.select_get()]
    prev_active = bpy.context.view_layer.objects.active

    if existing is not None:
        gs = existing
        bpy.context.view_layer.update()
        children_mw = [(ch, ch.matrix_world.copy()) for ch in bpy.data.objects if ch.parent == gs]
        if gs.data.users > 1:
            # Copy existing armature data (NEVER replace with an empty Armature) so artist bones survive!
            gs.data = gs.data.copy()
            gs.data.name = name
        arm = gs.data
        if gs not in set(bpy.context.view_layer.objects):
            (rig.users_collection or (bpy.context.scene.collection,))[0].objects.link(gs)
    else:
        children_mw = []
        arm = bpy.data.armatures.new(name)
        gs = bpy.data.objects.new(name, arm)
        for col in rig.users_collection or (bpy.context.scene.collection,):
            col.objects.link(gs)

    gs["game_skeleton_generated"] = True
    gs["game_skeleton_owner"] = OWNER_ID
    gs["game_skeleton_source"] = rig.name
    gs.matrix_world = rig.matrix_world.copy()

    # Blender renames vertex groups on every mesh bound to a renamed armature (names live on mesh data),
    # so isolate linked twins first. Renaming generated bones in place (instead of delete + recreate)
    # keeps their pose channels, artist constraints, Action/NLA/driver paths, constraint subtargets on
    # other objects, and bone-parented children attached to the renamed bone.
    _isolate_rebind_meshes(mesh_plans)
    for old_b, new_b in bone_remap.items():
        bone = arm.bones.get(old_b)
        if bone is not None and arm.bones.get(new_b) is None:
            bone.name = new_b

    prev_hv, prev_hvl = gs.hide_viewport, gs.hide_get()
    gs.hide_viewport = False
    gs.hide_set(False)
    try:
        bx.select_only([gs])
        bpy.ops.object.mode_set(mode="EDIT")
        try:
            eb = arm.edit_bones
            artist_parents: dict[str, str | None] = {}
            for b in list(eb):
                if b.name in prev_generated_bones or b.name in new_bone_names:
                    continue
                artist_parents[b.name] = b.parent.name if b.parent else None

            for old_name in sorted(prev_generated_bones - new_bone_names):
                if old_name in eb:
                    eb.remove(eb[old_name])

            root = None
            if not has_deform_root:
                root = eb.get("root") or eb.new("root")
                root.parent = None
                root.head = (0.0, 0.0, 0.0)
                root.tail = (0.0, 0.1 * max(rig.dimensions.z, 0.1), 0.0)
                root.use_deform = False
                root.bbone_segments = 1
                root.inherit_scale = inherit_scale

            for b in defs:
                tname = rename(b.name)
                e = eb.get(tname) or eb.new(tname)
                e.parent = None
                e.use_connect = False
                e.head = b.head_local
                e.tail = b.tail_local
                e.matrix = b.matrix_local
                e.use_deform = True
                e.bbone_segments = 1
                e.inherit_scale = inherit_scale

            for b in defs:
                e = eb[rename(b.name)]
                par = deform_parent(b)
                if par is not None:
                    e.parent = eb[rename(par)]
                    par_tail = rig.data.bones[par].tail_local
                    contiguous = (
                        e.parent != root
                        and (b.head_local - par_tail).length <= 1e-4
                        and (b.use_connect or (b.parent is not None and b.parent.name != par))
                    )
                    if contiguous:
                        e.head = e.parent.tail.copy()
                        e.use_connect = True
                    else:
                        e.use_connect = False
                elif root is not None:
                    e.parent = root
                    e.use_connect = False
                else:
                    e.use_connect = False

            for aname, par_name in artist_parents.items():
                mapped_par = bone_remap.get(par_name, par_name) if par_name else None
                if aname in eb and mapped_par and mapped_par in eb:
                    eb[aname].parent = eb[mapped_par]
        finally:
            bpy.ops.object.mode_set(mode="OBJECT")
    finally:
        gs.hide_viewport = prev_hv
        gs.hide_set(prev_hvl)

    old_records = [
        {**rec, "bone": bone_remap.get(rec.get("bone"), rec.get("bone"))} for rec in _load_follow_records(gs)
    ]
    for pb in gs.pose.bones:
        for con in [c for c in pb.constraints if _matches_follow_record(pb.name, c, old_records)]:
            pb.constraints.remove(con)

    registered: list[dict[str, str]] = []
    for b in defs:
        tname = rename(b.name)
        con = gs.pose.bones[tname].constraints.new("COPY_TRANSFORMS", name=FOLLOW_CONSTRAINT_NAME)
        con.target = rig
        con.subtarget = b.name
        if hasattr(con, "remove_target_shear"):
            con.remove_target_shear = True
        registered.append({"bone": tname, "name": con.name, "target": rig.name, "subtarget": b.name})

    if not has_deform_root and "root" in rig.pose.bones:
        rc = gs.pose.bones["root"].constraints.new("COPY_TRANSFORMS", name=FOLLOW_CONSTRAINT_NAME)
        rc.target = rig
        rc.subtarget = "root"
        if hasattr(rc, "remove_target_shear"):
            rc.remove_target_shear = True
        registered.append({"bone": "root", "name": rc.name, "target": rig.name, "subtarget": "root"})

    gs[FOLLOW_REGISTRY_KEY] = json.dumps(registered)
    gs[BONES_REGISTRY_KEY] = json.dumps(sorted(new_bone_names))

    if children_mw:
        # Remap bone-parent names if prefix mode switched, then always restore child world transforms
        # (bone length changes shift bone-parent frames even when gs.matrix_world did not change).
        if bone_remap:
            for ch, _ in children_mw:
                if ch.parent_type in ("BONE", "BONE_RELATIVE") and ch.parent_bone in bone_remap:
                    ch.parent_bone = bone_remap[ch.parent_bone]
        bpy.context.view_layer.update()
        for ch, mw in children_mw:
            ch.matrix_world = mw

    moved: list[str] = []
    renamed_mesh_ptrs: set[int] = set()
    for ob, plan in mesh_plans.items():
        remap: dict[str, str] = plan["remap"]
        if remap:
            mesh_ptr = ob.data.as_pointer()
            if mesh_ptr not in renamed_mesh_ptrs:
                # Groups already renamed by the bone rename above are skipped by name.
                _apply_vg_remap(ob, remap)
                renamed_mesh_ptrs.add(mesh_ptr)

        if plan["targets_rig"]:
            for mod in ob.modifiers:
                if mod.type == "ARMATURE" and mod.object == rig:
                    mod.object = gs
            if ob.parent == rig:
                mw = ob.matrix_world.copy()
                ob.parent = gs
                ob.matrix_world = mw
            moved.append(ob.name)

    vl = set(bpy.context.view_layer.objects)
    bx.select_only([o for o in prev_sel if o in vl], active=prev_active if prev_active in vl else gs)
    return gs, len(defs), moved


def run(
    add: str | None = None,
    metarig: str | None = None,
    fit: str | None = None,
    no_face: bool = False,
    generate: bool = False,
    game_skel: bool = False,
    game_skeleton: bool | None = None,  # noqa: F811
    rig: str | None = None,
    strip_prefix: bool = True,
    keep_prefix: bool | None = None,
    inherit_scale: str = "ALIGNED",
    no_ik_stretch: bool = False,
) -> dict:
    if game_skeleton is not None:
        game_skel = bool(game_skeleton)
    if keep_prefix is not None:
        strip_prefix = not bool(keep_prefix)
    build_game_skeleton = globals()["game_skeleton"]

    bx.object_mode()
    if metarig and metarig not in bpy.data.objects:
        raise KeyError(f"metarig {metarig!r} not found")
    if fit and fit not in bpy.data.objects:
        raise KeyError(f"fit mesh {fit!r} not found")
    if generate and not (metarig or add):
        raise ValueError("--generate requires --metarig or --add")
    if game_skel and not (rig or generate):
        raise ValueError("--game-skeleton requires --rig or --generate")
    if rig and not generate:
        if rig not in bpy.data.objects:
            raise KeyError(f"rig {rig!r} not found")
        if bpy.data.objects[rig].type != "ARMATURE":
            raise ValueError(f"{rig!r} is not an ARMATURE")

    if add:
        add_key = _resolve_add_type(add)
    else:
        add_key = None

    if add_key or generate:
        _ensure_rigify()

    out: dict[str, object] = {"ok": True}
    meta = bpy.data.objects[metarig] if metarig else None

    if add_key:
        getattr(bpy.ops.object, ADD_OPS[add_key])()
        meta = bpy.context.view_layer.objects.active
        meta.name = f"META_{fit}" if fit else "metarig"
        out["metarig"] = meta.name
        out["metarig_type"] = add_key

    if fit and meta is not None:
        fit_scale, fit_info = _fit_metarig(meta, bpy.data.objects[fit])
        out["fit_scale"] = fit_scale
        out["fit_info"] = fit_info

    if no_face and meta is not None:
        out["face_bones_removed"] = _remove_face(meta)

    if generate:
        gen = _generate(meta)
        gen.name = f"RIG_{fit}" if fit else gen.name
        meta.hide_set(True)
        out["rig"] = gen.name
        out["bones"] = len(gen.data.bones)
        out["deform_bones"] = sum(b.use_deform for b in gen.data.bones)
        rig = gen.name

    if no_ik_stretch and rig and rig in bpy.data.objects:
        ctrl = bpy.data.objects[rig]
        for pb in ctrl.pose.bones:
            if "IK_Stretch" in pb.keys():
                pb["IK_Stretch"] = 0.0

    if game_skel:
        try:
            gs, def_count, moved = build_game_skeleton(
                bpy.data.objects[rig], strip=strip_prefix, inherit_scale=inherit_scale
            )
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        out["game_skeleton"] = {
            "name": gs.name,
            "bones": len(gs.data.bones),
            "deform_bones": def_count,
            "connected_bones": sum(b.use_connect for b in gs.data.bones),
            "inherit_scale": inherit_scale,
            "retargeted_meshes": moved,
        }

    return out


if __name__ == "__main__":
    p = bx.parser(__doc__)
    p.add_argument("--add", choices=list(ADD_OPS) + list(ADD_ALIASES), default=None)
    p.add_argument("--metarig", default=None)
    p.add_argument("--fit", default=None, help="mesh to fit the metarig to")
    p.add_argument("--no-face", action="store_true")
    p.add_argument("--generate", action="store_true")
    p.add_argument("--game-skeleton", dest="game_skel", action="store_true")
    p.add_argument("--rig", default=None, help="existing control rig for --game-skeleton")
    p.add_argument("--keep-prefix", dest="strip_prefix", action="store_false")
    p.add_argument(
        "--inherit-scale",
        default="ALIGNED",
        choices=["FULL", "FIX_SHEAR", "ALIGNED", "AVERAGE", "NONE", "NONE_LEGACY"],
        help="scale inheritance mode on GAME_<rig> bones (default: ALIGNED to block IK_Stretch shear bleed)",
    )
    p.add_argument("--no-ik-stretch", action="store_true", help="zero IK_Stretch on Rigify control limb bones")
    p.add_argument("--save", default=None)
    bx.cli(run, p)
