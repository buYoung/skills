"""Facial & corrective JCM shape-key toolkit: ARKit-52 & Viseme-15 creation, L/R split, in-place KDTree mirror, gimbal-free JCM pose drivers, morph sync, read-only report.

Read-only reporting (--report, or calling with no mutation flags) inspects shape keys directly
without creating Basis or leaving Edit Mode.

Usage:
  blender -b head.blend -P shapekeys.py -- --mesh Head --create arkit|visemes|both
  blender -b head.blend -P shapekeys.py -- --mesh Head --split eyeBlink [--falloff 0.02] [--style arkit|dot] [--remove-source]
  blender -b head.blend -P shapekeys.py -- --mesh Head --mirror browDownLeft [--mirror-tol 0.001]
  blender -b head.blend -P shapekeys.py -- --mesh Head --report
  blender -b head.blend -P shapekeys.py -- --mesh Head --drivers FaceCtrl
  blender -b char.blend -P shapekeys.py -- --mesh Body --jcm JCM_Elbow_L --jcm-armature GAME_RIG --jcm-bone forearm.L [--jcm-axis X] [--jcm-angle-deg 100] [--sync-to Garment]
  MCP: import shapekeys; print(shapekeys.run(mesh="Head", create="arkit"))
"""
from __future__ import annotations

import math
import os
import re
import sys

import bpy
import numpy as np
from mathutils.kdtree import KDTree

sys.dont_write_bytecode = True  # before the first local import on a raw Blender -P invocation
sys.path.insert(0, os.path.dirname(__file__))
import _bpyx as bx  # noqa: E402

ARKIT_52 = (
    "browDownLeft", "browDownRight", "browInnerUp", "browOuterUpLeft", "browOuterUpRight",
    "cheekPuff", "cheekSquintLeft", "cheekSquintRight",
    "eyeBlinkLeft", "eyeBlinkRight", "eyeLookDownLeft", "eyeLookDownRight", "eyeLookInLeft",
    "eyeLookInRight", "eyeLookOutLeft", "eyeLookOutRight", "eyeLookUpLeft", "eyeLookUpRight",
    "eyeSquintLeft", "eyeSquintRight", "eyeWideLeft", "eyeWideRight",
    "jawForward", "jawLeft", "jawOpen", "jawRight",
    "mouthClose", "mouthDimpleLeft", "mouthDimpleRight", "mouthFrownLeft", "mouthFrownRight",
    "mouthFunnel", "mouthLeft", "mouthLowerDownLeft", "mouthLowerDownRight", "mouthPressLeft",
    "mouthPressRight", "mouthPucker", "mouthRight", "mouthRollLower", "mouthRollUpper",
    "mouthShrugLower", "mouthShrugUpper", "mouthSmileLeft", "mouthSmileRight", "mouthStretchLeft",
    "mouthStretchRight", "mouthUpperUpLeft", "mouthUpperUpRight", "noseSneerLeft", "noseSneerRight",
    "tongueOut",
)

VISEMES_15 = (
    "viseme_sil", "viseme_PP", "viseme_FF", "viseme_TH", "viseme_DD",
    "viseme_kk", "viseme_CH", "viseme_SS", "viseme_nn", "viseme_RR",
    "viseme_aa", "viseme_E", "viseme_I", "viseme_O", "viseme_U",
)

_SUFFIX_SWAPS = (
    ("Left", "Right"), ("Right", "Left"),
    (".left", ".right"), (".right", ".left"),
    ("_left", "_right"), ("_right", "_left"),
    (".L", ".R"), (".R", ".L"),
    ("_L", "_R"), ("_R", "_L"),
)

_PREFIX_SWAPS = (
    ("Left_", "Right_"), ("Right_", "Left_"),
    ("left_", "right_"), ("right_", "left_"),
    ("L_", "R_"), ("R_", "L_"),
    ("L.", "R."), ("R.", "L."),
)

_MID_SIDE_RE = re.compile(r"(^|[._]|(?<=[a-z0-9]))(Left|Right)(?=$|[._]|[A-Z0-9])")


def _ensure_keys(ob: bpy.types.Object):
    if ob.data.shape_keys is None:
        ob.shape_key_add(name="Basis", from_mix=False)
    return ob.data.shape_keys.key_blocks


def _coords(kb) -> np.ndarray:
    buf = np.empty(len(kb.data) * 3, dtype=np.float32)
    kb.points.foreach_get("co", buf)
    return buf.reshape(-1, 3)


def _require_key(kbs, name: str):
    kb = kbs.get(name) if kbs else None
    if kb is None:
        have = [k.name for k in kbs] if kbs else []
        raise KeyError(f"shape key {name!r} not found; available: {have}")
    return kb


def _mirror_target_name(name: str) -> str:
    """Flip side suffix/prefix tokens safely without accidental mid-word substring corruption."""
    for a, b in _SUFFIX_SWAPS:
        if name.endswith(a) and len(name) > len(a):
            return name[: -len(a)] + b
    for a, b in _PREFIX_SWAPS:
        if name.startswith(a) and len(name) > len(a):
            return b + name[len(a):]
    m = _MID_SIDE_RE.search(name)
    if m:
        flipped = "Right" if m.group(2) == "Left" else "Left"
        return name[: m.start(2)] + flipped + name[m.end(2):]
    raise ValueError(f"shape key {name!r} has no Left/Right or .L/.R / _L/_R side token")


def _mirror_key_in_place(ob: bpy.types.Object, kbs, src_name: str, tol: float | None = None) -> dict[str, object]:
    """Mirror `src_name` onto its opposite key IN PLACE (preserving key index & drivers) via Basis KDTree."""
    src = _require_key(kbs, src_name)
    target_name = _mirror_target_name(src_name)
    rel_kb = src.relative_key if src.relative_key is not None else kbs[0]
    basis = _coords(rel_kb)
    src_delta = _coords(src) - basis

    n_verts = len(basis)
    if tol is None:
        span = float(np.linalg.norm(basis.max(axis=0) - basis.min(axis=0))) if n_verts else 0.0
        eff_tol = max(span * 0.002, 1e-4)
    else:
        eff_tol = max(float(tol), 1e-7)

    kd = KDTree(n_verts)
    for idx, pt in enumerate(basis):
        kd.insert((float(pt[0]), float(pt[1]), float(pt[2])), idx)
    kd.balance()

    # Initialize strictly from Basis so failed mirror lookups NEVER leak +X Left deltas onto Right.
    dst_co = basis.copy()
    matched = 0
    unmatched_verts = 0
    for i in range(n_verts):
        bx_i, by_i, bz_i = float(basis[i, 0]), float(basis[i, 1]), float(basis[i, 2])
        _, j, dist = kd.find((-bx_i, by_i, bz_i))
        if j is not None and dist <= eff_tol:
            dst_co[i, 0] = bx_i - src_delta[j, 0]
            dst_co[i, 1] = by_i + src_delta[j, 1]
            dst_co[i, 2] = bz_i + src_delta[j, 2]
            matched += 1
        else:
            unmatched_verts += 1

    sculpted_indices = np.flatnonzero(np.linalg.norm(src_delta, axis=1) > 1e-6)
    unmatched_sculpted = 0
    for j in sculpted_indices:
        bx_j, by_j, bz_j = float(basis[j, 0]), float(basis[j, 1]), float(basis[j, 2])
        _, i_dst, dist = kd.find((-bx_j, by_j, bz_j))
        if i_dst is None or dist > eff_tol:
            unmatched_sculpted += 1

    dst_kb = kbs.get(target_name)
    updated_in_place = dst_kb is not None
    if dst_kb is None:
        dst_kb = ob.shape_key_add(name=target_name, from_mix=False)
        dst_kb.value = 0.0
    if rel_kb is not None and dst_kb != rel_kb:
        dst_kb.relative_key = rel_kb
    dst_kb.data.foreach_set("co", dst_co.ravel())
    ob.data.update()

    info: dict[str, object] = {
        "from": src_name,
        "to": target_name,
        "index": list(kbs).index(dst_kb),
        "in_place": updated_in_place,
        "tolerance_m": round(eff_tol, 6),
        "matched_verts": matched,
        "unmatched_verts": unmatched_verts,
        "unmatched_sculpted_verts": unmatched_sculpted,
    }
    if unmatched_verts > 0:
        info["warning"] = (
            f"{unmatched_verts} asymmetric vertex/vertices ({unmatched_sculpted} sculpted) had no X-mirror "
            f"within {round(eff_tol, 5)} m and were kept at {rel_kb.name!r} Basis"
        )
    return info


def _add_jcm_pose_driver(
    ob: bpy.types.Object,
    kbs,
    key_name: str,
    arm_name: str,
    bone_name: str,
    axis: str = "X",
    angle_deg: float = 90.0,
) -> dict[str, object]:
    """Attach an autoexec-safe C++ SWING_TWIST_Y pose driver mapping [0, angle_deg] -> [0, 1] on `key_name`."""
    if arm_name not in bpy.data.objects or bpy.data.objects[arm_name].type != "ARMATURE":
        raise KeyError(f"armature {arm_name!r} not found")
    arm = bpy.data.objects[arm_name]
    if bone_name not in arm.pose.bones:
        raise KeyError(f"pose bone {bone_name!r} not found on {arm.name!r}")
    ax = axis.upper().strip()
    if ax not in ("X", "Y", "Z", "-X", "-Y", "-Z"):
        raise ValueError(f"jcm_axis must be X, Y, Z, -X, -Y, or -Z; got {axis!r}")
    if abs(float(angle_deg)) < 1e-3:
        raise ValueError("jcm_angle_deg must be non-zero")

    kb = kbs.get(key_name)
    if kb is None:
        kb = ob.shape_key_add(name=key_name, from_mix=False)
        kb.value = 0.0
    kb.slider_min = 0.0
    kb.slider_max = 1.0

    kb.driver_remove("value")
    fc = kb.driver_add("value")
    for mod in list(fc.modifiers):
        fc.modifiers.remove(mod)

    drv = fc.driver
    drv.type = "SUM"
    var = drv.variables.new()
    var.name = "swing"
    var.type = "TRANSFORMS"
    tgt = var.targets[0]
    tgt.id = arm
    tgt.bone_target = bone_name
    base_ax = ax[-1]
    tgt.transform_type = f"ROT_{base_ax}"
    tgt.transform_space = "LOCAL_SPACE"
    tgt.rotation_mode = "SWING_TWIST_Y"

    sign = -1.0 if ax.startswith("-") else 1.0
    rad_end = sign * math.radians(abs(float(angle_deg)))
    fc.keyframe_points.clear()
    pts = sorted([(0.0, 0.0), (rad_end, 1.0)], key=lambda item: item[0])
    for xv, yv in pts:
        kp = fc.keyframe_points.insert(xv, yv)
        kp.interpolation = "LINEAR"
    fc.extrapolation = "CONSTANT"
    fc.update()

    return {
        "key": kb.name,
        "armature": arm.name,
        "bone": bone_name,
        "axis": ax,
        "angle_deg": float(angle_deg),
        "rotation_mode": "SWING_TWIST_Y",
    }


def run(
    mesh: str | None = None,
    create: str | None = None,
    split: str | None = None,
    mirror: str | None = None,
    mirror_tol: float | None = None,
    remove_source: bool = False,
    report: bool = False,
    drivers: str | None = None,
    jcm: str | None = None,
    jcm_armature: str | None = None,
    jcm_bone: str | None = None,
    jcm_axis: str = "X",
    jcm_angle_deg: float = 90.0,
    sync_to=None,
    falloff: float = 0.02,
    style: str = "arkit",
) -> dict:
    if not mesh or mesh not in bpy.data.objects:
        raise KeyError(f"mesh object {mesh!r} not found")
    ob = bpy.data.objects[mesh]
    if ob.type != "MESH":
        raise TypeError(f"{mesh!r} is {ob.type}, expected MESH")
    if style not in ("arkit", "dot"):
        raise ValueError(f"style must be 'arkit' or 'dot', got {style!r}")

    mutating = any((create, split, mirror, drivers, jcm, sync_to))
    if mutating:
        bx.object_mode()
    kbs = _ensure_keys(ob) if mutating else (ob.data.shape_keys.key_blocks if ob.data.shape_keys else None)
    out: dict[str, object] = {"ok": True, "mesh": ob.name}

    if create:
        if create == "arkit":
            names = ARKIT_52
        elif create == "visemes":
            names = VISEMES_15
        elif create == "both":
            names = ARKIT_52 + VISEMES_15
        else:
            raise ValueError(f"invalid --create {create!r}; choose arkit, visemes, or both")
        made = [n for n in names if n not in kbs]
        for n in made:
            kb = ob.shape_key_add(name=n, from_mix=False)
            kb.value = 0.0
        out["created"] = len(made)
        out["preset"] = create

    if split:
        src = _require_key(kbs, split)
        rel_kb = src.relative_key if src.relative_key is not None else kbs[0]
        basis = _coords(rel_kb)
        delta = _coords(src) - basis
        x = basis[:, 0]
        w_left = np.clip(0.5 + x / (2.0 * max(float(falloff), 1e-6)), 0.0, 1.0)  # character left = +X
        pair = (f"{split}Left", f"{split}Right") if style == "arkit" else (f"{split}.L", f"{split}.R")
        for nm, weight in zip(pair, (w_left, 1.0 - w_left)):
            kb = kbs.get(nm)
            if kb is None:
                kb = ob.shape_key_add(name=nm, from_mix=False)
                kb.value = 0.0
            if rel_kb is not None and kb != rel_kb:
                kb.relative_key = rel_kb
            kb.points.foreach_set("co", (basis + delta * weight[:, None]).ravel())
        # Zero (or optionally remove) the symmetric source key so it never double-deforms with Left/Right.
        src.value = 0.0
        if remove_source and src != kbs[0]:
            ob.shape_key_remove(src)
            out["source_removed"] = split
        ob.data.update()
        out["split"] = list(pair)

    if mirror:
        m_info = _mirror_key_in_place(ob, kbs, mirror, tol=mirror_tol)
        out["mirrored"] = m_info
        if "warning" in m_info:
            out["warning"] = m_info["warning"]

    if drivers:
        ctrl = bpy.data.objects.get(drivers) or bpy.data.objects.new(drivers, None)
        if ctrl.name not in bpy.context.scene.objects:
            bpy.context.scene.collection.objects.link(ctrl)
        count = 0
        for kb in list(kbs)[1:]:
            if kb.name not in ctrl:
                ctrl[kb.name] = 0.0
            ctrl.id_properties_ui(kb.name).update(min=0.0, max=1.0, soft_min=0.0, soft_max=1.0)
            kb.driver_remove("value")
            fcurve = kb.driver_add("value")
            drv = fcurve.driver
            drv.type = "AVERAGE"
            var = drv.variables.new()
            var.name = "val"
            var.type = "SINGLE_PROP"
            var.targets[0].id = ctrl
            var.targets[0].data_path = f'["{bpy.utils.escape_identifier(kb.name)}"]'
            count += 1
        out["drivers"] = {"controller": ctrl.name, "count": count}

    if jcm:
        if not jcm_armature or not jcm_bone:
            raise ValueError("--jcm requires both --jcm-armature and --jcm-bone")
        out["jcm_driver"] = _add_jcm_pose_driver(
            ob,
            kbs,
            key_name=jcm,
            arm_name=jcm_armature,
            bone_name=jcm_bone,
            axis=jcm_axis,
            angle_deg=float(jcm_angle_deg),
        )

    if sync_to:
        import garment as _garment_mod

        names = [sync_to] if isinstance(sync_to, str) else list(sync_to)
        followers = [bpy.data.objects[n] for n in names]
        out["morph_sync"] = _garment_mod.sync_morph_clips(ob, followers)

    if report or not mutating:
        if kbs is None or len(kbs) == 0:
            out["has_shape_keys"] = False
            out["keys"] = 0
            out["sculpted_count"] = 0
            out["unsculpted"] = []
            out["max_offset"] = {}
            out["arkit_missing"] = list(ARKIT_52)
            out["visemes_missing"] = list(VISEMES_15)
        else:
            basis_cache: dict[str, np.ndarray] = {kbs[0].name: _coords(kbs[0])}
            offsets: dict[str, float] = {}
            for kb in list(kbs)[1:]:
                rel = kb.relative_key if kb.relative_key is not None else kbs[0]
                if rel.name not in basis_cache:
                    basis_cache[rel.name] = _coords(rel)
                disp = np.linalg.norm(_coords(kb) - basis_cache[rel.name], axis=1)
                offsets[kb.name] = round(float(disp.max()), 5) if len(disp) else 0.0
            sculpted = {k: v for k, v in offsets.items() if v >= 1e-6}
            out["has_shape_keys"] = True
            out["keys"] = len(kbs) - 1
            out["sculpted_count"] = len(sculpted)
            out["unsculpted"] = [k for k, v in offsets.items() if v < 1e-6]
            out["max_offset"] = sculpted
            out["arkit_missing"] = [n for n in ARKIT_52 if n not in kbs]
            out["visemes_missing"] = [n for n in VISEMES_15 if n not in kbs]

    return out


if __name__ == "__main__":
    p = bx.parser(__doc__)
    p.add_argument("--mesh", required=True, help="target character head/face mesh name")
    p.add_argument("--create", choices=("arkit", "visemes", "both"), default=None)
    p.add_argument("--split", default=None, help="symmetric shape key to split L/R")
    p.add_argument("--remove-source", action="store_true", help="remove the symmetric source key after --split")
    p.add_argument("--mirror", default=None, help="sided shape key (Left/Right or .L/.R) to mirror in place")
    p.add_argument("--mirror-tol", type=float, default=None, help="symmetric KDTree lookup tolerance in meters")
    p.add_argument("--report", action="store_true", help="read-only report of sculpted vs unsculpted keys (preserves Edit Mode)")
    p.add_argument("--drivers", default=None, help="controller object name for 0..1 custom-property drivers")
    p.add_argument("--jcm", default=None, help="corrective shape key name to drive via gimbal-free SWING_TWIST_Y pose angle")
    p.add_argument("--jcm-armature", default=None, help="armature object name for --jcm")
    p.add_argument("--jcm-bone", default=None, help="pose bone name for --jcm")
    p.add_argument("--jcm-axis", default="X", help="local swing axis (X, Y, Z, -X, -Y, -Z) for --jcm (default: X)")
    p.add_argument("--jcm-angle-deg", type=float, default=90.0, help="pose angle in degrees reaching JCM weight 1.0 (default: 90)")
    p.add_argument("--sync-to", nargs="*", default=None, help="follower mesh names (e.g. Garment Brows) to synchronize drivers/morph clips onto")
    p.add_argument("--falloff", type=float, default=0.02, help="L/R blend width across X=0 (meters)")
    p.add_argument("--style", choices=("arkit", "dot"), default="arkit", help="split naming suffix convention")
    p.add_argument("--save", default=None, help="save modified .blend to this path")
    bx.cli(run, p)
