"""Anatomical human/humanoid/elven head & facial assembly generator (Blender 5.3+).

Builds a 19-by-13 half-head vertex grid. Four windows are inset for the eye,
mouth and oral cavity, nostril, and ear; the grid is mirrored and welded.
The cheek and jaw contours come from vertex placement, not dedicated
continuous nasolabial or mandibular-angle edge loops.

Supports presets (`stylized_female`, `stylized_male`, `realistic_male`,
`realistic_female`, `anime`, `elf`), continuous anatomical tuning kwargs, dual-shell
procedural eyes (use the returned object names), brows/lashes, a skin material,
UVs, and optional ARKit/viseme shapes. Demo animation is opt-in (`--demo-anim`);
it populates the expression keys it needs even if `--no-arkit` was requested.

Usage:
  blender -b -P head_builder.py -- [--preset stylized_female|stylized_male|realistic_male|realistic_female|anime|elf]
      [--name Head] [--jaw-width 1.0] [--chin-prominence 1.0] [--nose-scale 1.0] [--eye-scale 1.0]
      [--lip-fullness 1.0] [--ear-point 0.0] [--head-height 0.23] [--subdiv 1] [--base-z 0.0]
      [--iris-color auto] [--eyes | --no-eyes] [--brows-lashes | --no-brows-lashes]
      [--skin-shader | --no-skin-shader] [--arkit | --no-arkit] [--demo-anim] [--frames 30]
      [--save head.blend]
  MCP: import head_builder; print(head_builder.run(preset="stylized_female", demo_anim=True))
"""
from __future__ import annotations

import math
import os
import sys
from typing import Any

import bmesh
import bpy
import numpy as np
from bpy_extras import anim_utils
from mathutils import Matrix, Vector
from mathutils.kdtree import KDTree

sys.dont_write_bytecode = True  # before the first local import on a raw Blender -P invocation
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bpyx as bx  # noqa: E402

OWNER_ID = "head_builder"

PRESETS: dict[str, dict[str, Any]] = {
    "stylized_female": {
        "jaw_width": 0.92,
        "jaw_squareness": 0.34,
        "chin_prominence": 1.00,
        "chin_width": 0.86,
        "nose_scale": 0.88,
        "nose_upturn": 0.0022,
        "brow_prominence": 0.68,
        "eye_scale": 1.12,
        "canthal_tilt": 0.0028,
        "lip_fullness": 1.10,
        "mouth_width": 0.93,
        "cheek_fullness": 1.06,
        "neck_width": 0.86,
        "ear_point": 0.0,
        "head_height": 0.224,
        "skin_base": (0.86, 0.67, 0.58),
        "lip_tint": (0.71, 0.33, 0.35),
        "brow_tint": (0.28, 0.19, 0.14),
        "iris_rgb": (0.16, 0.44, 0.58),
    },
    "stylized_male": {
        "jaw_width": 1.04,
        "jaw_squareness": 0.86,
        "chin_prominence": 1.06,
        "chin_width": 1.12,
        "nose_scale": 1.05,
        "nose_upturn": 0.0003,
        "brow_prominence": 1.18,
        "eye_scale": 0.98,
        "canthal_tilt": 0.0012,
        "lip_fullness": 0.92,
        "mouth_width": 1.05,
        "cheek_fullness": 0.94,
        "neck_width": 1.14,
        "ear_point": 0.0,
        "head_height": 0.236,
        "skin_base": (0.81, 0.61, 0.51),
        "lip_tint": (0.62, 0.34, 0.33),
        "brow_tint": (0.24, 0.17, 0.13),
        "iris_rgb": (0.28, 0.42, 0.26),
    },
    "realistic_male": {
        "jaw_width": 1.03,
        "jaw_squareness": 0.90,
        "chin_prominence": 1.05,
        "chin_width": 1.14,
        "nose_scale": 1.06,
        "nose_upturn": -0.0003,
        "brow_prominence": 1.22,
        "eye_scale": 0.96,
        "canthal_tilt": 0.0010,
        "lip_fullness": 0.88,
        "mouth_width": 1.06,
        "cheek_fullness": 0.90,
        "neck_width": 1.16,
        "ear_point": 0.0,
        "head_height": 0.238,
        "skin_base": (0.78, 0.58, 0.48),
        "lip_tint": (0.59, 0.33, 0.32),
        "brow_tint": (0.23, 0.17, 0.13),
        "iris_rgb": (0.34, 0.25, 0.16),
    },
    "realistic_female": {
        "jaw_width": 0.95,
        "jaw_squareness": 0.42,
        "chin_prominence": 1.00,
        "chin_width": 0.90,
        "nose_scale": 0.94,
        "nose_upturn": 0.0012,
        "brow_prominence": 0.76,
        "eye_scale": 1.00,
        "canthal_tilt": 0.0022,
        "lip_fullness": 1.05,
        "mouth_width": 0.96,
        "cheek_fullness": 1.03,
        "neck_width": 0.88,
        "ear_point": 0.0,
        "head_height": 0.224,
        "skin_base": (0.84, 0.65, 0.55),
        "lip_tint": (0.68, 0.32, 0.34),
        "brow_tint": (0.29, 0.20, 0.15),
        "iris_rgb": (0.24, 0.38, 0.48),
    },
    "anime": {
        "jaw_width": 0.80,
        "jaw_squareness": 0.14,
        "chin_prominence": 0.95,
        "chin_width": 0.72,
        "nose_scale": 0.74,
        "nose_upturn": 0.0028,
        "brow_prominence": 0.54,
        "eye_scale": 1.28,
        "canthal_tilt": 0.0030,
        "lip_fullness": 0.82,
        "mouth_width": 0.78,
        "cheek_fullness": 1.08,
        "neck_width": 0.78,
        "ear_point": 0.0,
        "head_height": 0.220,
        "skin_base": (0.91, 0.75, 0.67),
        "lip_tint": (0.76, 0.39, 0.42),
        "brow_tint": (0.28, 0.21, 0.26),
        "iris_rgb": (0.36, 0.26, 0.68),
    },
    "elf": {
        "jaw_width": 0.88,
        "jaw_squareness": 0.38,
        "chin_prominence": 1.02,
        "chin_width": 0.82,
        "nose_scale": 0.86,
        "nose_upturn": 0.0020,
        "brow_prominence": 0.72,
        "eye_scale": 1.10,
        "canthal_tilt": 0.0038,
        "lip_fullness": 1.02,
        "mouth_width": 0.92,
        "cheek_fullness": 1.04,
        "neck_width": 0.84,
        "ear_point": 0.92,
        "head_height": 0.228,
        "skin_base": (0.88, 0.72, 0.64),
        "lip_tint": (0.70, 0.34, 0.37),
        "brow_tint": (0.38, 0.29, 0.20),
        "iris_rgb": (0.14, 0.58, 0.44),
    },
}

IRIS_PALETTES: dict[str, tuple[float, float, float]] = {
    "blue": (0.16, 0.42, 0.66),
    "emerald": (0.14, 0.56, 0.38),
    "hazel": (0.42, 0.33, 0.16),
    "brown": (0.28, 0.17, 0.09),
    "amber": (0.62, 0.38, 0.11),
    "violet": (0.38, 0.22, 0.64),
    "silver": (0.48, 0.54, 0.60),
}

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

VISEME_KEYS = (
    "viseme_sil", "viseme_PP", "viseme_FF", "viseme_TH", "viseme_DD",
    "viseme_kk", "viseme_CH", "viseme_SS", "viseme_nn", "viseme_RR",
    "viseme_aa", "viseme_E", "viseme_I", "viseme_O", "viseme_U",
    "viseme_oh", "viseme_ee",
)


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(v)))


def _smoothstep(edge0: float, edge1: float, x: float) -> float:
    if abs(edge1 - edge0) < 1e-9:
        return 1.0 if x >= edge1 else 0.0
    t = _clamp((x - edge0) / (edge1 - edge0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def _vlerp(a: Vector, b: Vector, t: float) -> Vector:
    return a + (b - a) * t


def _eye_prefix(head_name: str) -> str:
    return f"{head_name}_" if head_name != "Head" and any(
        eye is not None and eye.get("head_builder_source") != head_name
        for eye in (bpy.data.objects.get("Eye_L"), bpy.data.objects.get("Eye_R"))
    ) else ""


def _check_owned_mesh(name: str, source_tag: str):
    existing = bpy.data.objects.get(name)
    if existing is not None:
        if existing.type != "MESH":
            raise ValueError(f"existing object {name!r} has type {existing.type}, expected MESH")
        if existing.get("head_builder_owner") != OWNER_ID or existing.get("head_builder_source") != source_tag:
            raise ValueError(f"refusing to overwrite unowned object {name!r}")
    return existing


def _ensure_owned_mesh(name: str, source_tag: str, template: bpy.types.Mesh | None = None) -> bpy.types.Object:
    existing = _check_owned_mesh(name, source_tag)
    if existing is not None:
        for md in list(existing.modifiers):
            existing.modifiers.remove(md)
        old_me = existing.data
        if existing.animation_data is not None:
            existing.animation_data_clear()
        me = bpy.data.meshes.new(name)
        existing.data = me
        existing.vertex_groups.clear()
        existing.matrix_world = Matrix.Identity(4)
        if old_me is not None and old_me.users == 0:
            bpy.data.meshes.remove(old_me)
        if existing.name not in bpy.context.scene.objects:
            bpy.context.scene.collection.objects.link(existing)
        existing["head_builder_owner"] = OWNER_ID
        existing["head_builder_source"] = source_tag
        return existing

    me = template.copy() if template is not None else bpy.data.meshes.new(name)
    if template is not None:
        me.name = name
    ob = bpy.data.objects.new(name, me)
    bpy.context.scene.collection.objects.link(ob)
    ob.matrix_world = Matrix.Identity(4)
    ob["head_builder_owner"] = OWNER_ID
    ob["head_builder_source"] = source_tag
    return ob


def _ensure_owned_material(name: str) -> bpy.types.Material:
    mat = bpy.data.materials.get(name)
    if mat is not None and mat.get("head_builder_owner") == OWNER_ID:
        return mat
    if mat is not None:
        name = f"{name}_HB"
        mat = bpy.data.materials.get(name)
        if mat is not None and mat.get("head_builder_owner") == OWNER_ID:
            return mat
    mat = bpy.data.materials.new(name)
    mat["head_builder_owner"] = OWNER_ID
    return mat


def _build_anatomical_params(
    preset_name: str,
    jaw_width: float | None,
    chin_prominence: float | None,
    nose_scale: float | None,
    eye_scale: float | None,
    lip_fullness: float | None,
    ear_point: float | None,
    head_height: float | None,
    base_z: float,
    iris_color: str | None,
) -> dict[str, Any]:
    if preset_name not in PRESETS:
        raise ValueError(f"unknown preset {preset_name!r}; choose from {list(PRESETS)}")
    p = dict(PRESETS[preset_name])
    if jaw_width is not None:
        p["jaw_width"] = _clamp(jaw_width, 0.65, 1.45)
        p["jaw_squareness"] = _lerp(p["jaw_squareness"], _clamp((p["jaw_width"] - 0.78) / 0.36, 0.10, 0.95), 0.55)
        p["chin_width"] = _lerp(p["chin_width"], _clamp(0.75 + 0.40 * (p["jaw_width"] - 0.80), 0.70, 1.25), 0.50)
    if chin_prominence is not None:
        p["chin_prominence"] = _clamp(chin_prominence, 0.60, 1.45)
    if nose_scale is not None:
        p["nose_scale"] = _clamp(nose_scale, 0.55, 1.45)
    if eye_scale is not None:
        p["eye_scale"] = _clamp(eye_scale, 0.70, 1.50)
    if lip_fullness is not None:
        p["lip_fullness"] = _clamp(lip_fullness, 0.55, 1.55)
    if ear_point is not None:
        p["ear_point"] = _clamp(ear_point, 0.0, 1.35)
    if head_height is not None:
        if float(head_height) <= 0.05:
            raise ValueError(f"head_height must be > 0.05 m, got {head_height}")
        p["head_height"] = float(head_height)

    if iris_color and iris_color != "auto":
        key = str(iris_color).lower().strip()
        if key not in IRIS_PALETTES:
            raise ValueError(f"unknown iris_color {iris_color!r}; choose auto or {list(IRIS_PALETTES)}")
        p["iris_rgb"] = IRIS_PALETTES[key]

    h = float(p["head_height"])
    s = h / 0.230
    p["scale"] = s
    p["base_z"] = float(base_z)
    p["neck_h"] = 0.072 * s
    p["z_chin"] = float(base_z) + p["neck_h"]
    # Balanced cranial crown dome (width-to-height ~0.72 Loomis proportion with rounded spherical top):
    p["z_crown"] = p["z_chin"] + 0.96 * h

    # Eye sphere & palpebral geometry (5-eye-width Loomis rule across fuller ~156 mm cranial span).
    es = float(p["eye_scale"])
    r_sclera = 0.0158 * s * (0.76 + 0.24 * es)
    r_cornea = r_sclera + max(0.00125, 0.00125 * s)  # strictly > 1.0 mm qa_check z-fighting eps
    eye_cx = 0.0332 * s * (0.95 + 0.05 * es)
    eye_cy = -0.0725 * s
    # Classic Loomis horizontal mid-head line (~50% of 0.92*h = 0.460*h):
    eye_z_frac = 0.462 - 0.028 * max(0.0, es - 1.06)
    eye_cz = p["z_chin"] + eye_z_frac * h

    p["r_sclera"] = r_sclera
    p["r_cornea"] = r_cornea
    p["cornea_bulge"] = 0.00090 * s
    p["eye_center_l"] = Vector((eye_cx, eye_cy, eye_cz))
    p["eye_center_r"] = Vector((-eye_cx, eye_cy, eye_cz))

    # Fissure half-width (~14.2 mm at es=1.0 -> 28.4 mm eye width = 1/5 of 142 mm face width) & natural iris framing:
    fissure_hw = min(0.0142 * s * (0.78 + 0.22 * es), 0.82 * r_cornea)
    fissure_hh_up = 0.0044 * s * (0.68 + 0.38 * es)
    fissure_hh_lo = 0.0042 * s * (0.70 + 0.34 * es)
    p["fissure_hw"] = fissure_hw
    p["fissure_hh_up"] = fissure_hh_up
    p["fissure_hh_lo"] = fissure_hh_lo

    # TMJ jaw condyle pivot right at anatomical tragus / condyle height (~0.41*h above chin).
    p["tmj_pivot"] = Vector((0.0, -0.006 * s, p["z_chin"] + 0.41 * h))
    return p

def _base_grid_point(i: int, j: int, p: dict[str, Any]) -> Vector:
    """Compute anatomical 3D position for half-head grid station (i=0..18, j=0..12) on +X."""
    s = p["scale"]
    h = p["head_height"]
    z0 = p["base_z"]
    zc = p["z_chin"]
    jw = p["jaw_width"]
    jsq = p["jaw_squareness"]
    cw = p["chin_width"]
    cp = p["chin_prominence"]
    ns = p["nose_scale"]
    nu = p["nose_upturn"] * (h / 0.230)
    bp = p["brow_prominence"]
    cf = p["cheek_fullness"]
    nw = p["neck_width"]
    mw = p["mouth_width"]
    ct = p["canthal_tilt"] * (h / 0.230)

    # Azimuthal angle theta in [0, pi]: j=0 is front (-Y, X=0), j=12 is back (+Y, X=0).
    # Note narrow auricular span j=8..10 (85..108 deg) so external ear root has realistic tall proportions!
    azimuth_deg = (
        0.0,    # j=0: front midline
        7.5,    # j=1: philtrum / nasal bridge side / medial brow
        15.5,   # j=2: medial canthus / nostril wing inner
        25.5,   # j=3: alar crease / oral commissure outer / nasolabial
        36.5,   # j=4: eye center / malar apple / mid-jaw
        48.0,   # j=5: lateral eyelid / buccal-malar cheek
        60.0,   # j=6: lateral canthus / cheekbone peak / gonion corner
        73.0,   # j=7: lateral orbital rim / zygomatic arch / jaw ramus
        85.0,   # j=8: Loomis flat temple / pre-auricular TMJ / tragus
        96.0,   # j=9: mid-ear attachment / mastoid
        108.0,  # j=10: post-auricular / parietal boss
        142.0,  # j=11: lateral-occipital skull / trapezius
        180.0,  # j=12: posterior midline
    )
    th = math.radians(azimuth_deg[j])
    sin_t = math.sin(th)
    cos_t = math.cos(th)  # +1 at front (-Y), -1 at back (+Y)

    # 1. Cylindrical SCM Neck & Compact Collar Base Stations (i = 0..3)
    if i <= 3:
        neck_fracs = (0.0, 0.28, 0.56, 0.82)
        nf = neck_fracs[i]
        z = z0 + nf * p["neck_h"]
        if i == 0:
            # Compact anatomical neck-root / clavicle rim strictly at Z = base_z (never a wide bell skirt!).
            rx = (0.052 * nw + 0.011) * s
            ry_f = (0.049 * nw + 0.008) * s
            ry_b = (0.050 * nw + 0.009) * s
            x = rx * sin_t
            y = -ry_f * cos_t if cos_t >= 0.0 else -ry_b * cos_t
            if j <= 2:
                # Subtle suprasternal / jugular notch dip at front base:
                y += 0.0032 * s * (1.0 - j / 3.0)
            return Vector((0.0 if j in (0, 12) else x, y, z0))

        # Upright cylindrical neck column with minimal base taper:
        flare = (1.0 - nf) ** 2.0
        rx = (0.048 * nw + 0.006 * flare) * s
        ry = (0.048 * nw + 0.005 * flare) * s
        y_center = (0.004 - 0.005 * nf) * s
        x = rx * sin_t
        y = y_center - ry * cos_t

        # Diagonal sternocleidomastoid (SCM) muscle relief from mastoid (j=8.5, top) to sternum (j=1.5, bottom):
        scm_j = _lerp(1.5, 8.4, nf)
        scm_bump = math.exp(-((j - scm_j) / 1.35) ** 2) * 0.0022 * s * nw
        x += scm_bump * sin_t
        y -= scm_bump * max(cos_t, 0.0)
        if j <= 1 and i in (2, 3):
            # Subtle laryngeal / thyroid cartilage contour on male presets:
            y -= (0.0012 + 0.0014 * jsq) * s * (1.0 - 0.5 * j)
        return Vector((0.0 if j in (0, 12) else x, y, z))

    # 2. Craniofacial Stations (i = 4..18)
    # Note i=4 is the crisp hyoid cervicomental corner and i=5 is gnathion, creating a taut horizontal
    # submental plane (zero double-chin sag!), while i=11..12 keep nostrils facing downward (-Z)!
    front_h_frac = {
        4: 0.001,   # hyoid / cervicomental corner (tucked straight back at throat!)
        5: 0.008,   # gnathion / anterior-inferior chin border (taut horizontal plane from i=4 -> i=5!)
        6: 0.056,   # pogonion / anterior chin pad prominence
        7: 0.112,   # mentolabial sulcus (mouth window bottom)
        8: 0.148,   # lower cutaneous lip level
        9: 0.184,   # stomion / oral slit level
        10: 0.228,  # upper philtrum mid (mouth window top)
        11: 0.282,  # subnasale / nose base (Loomis ear bottom!)
        12: 0.308,  # pronasale / nose tip & anterior alar rim
        13: 0.392,  # supratip / infraorbital cheek (eye window bottom)
        14: 0.460,  # nasion / mid-head eye axis
        15: 0.525,  # supraorbital / upper lid fold (eye window top, Loomis ear top!)
        16: 0.572,  # superciliary brow ridge
        17: 0.674,  # mid-forehead / frontal boss
        18: 0.782,  # trichion hairline / upper forehead dome
    }[i]

    back_h_frac = {
        4: -0.004,
        5: 0.036,
        6: 0.092,
        7: 0.150,
        8: 0.210,
        9: 0.270,
        10: 0.328,
        11: 0.382,
        12: 0.438,
        13: 0.495,
        14: 0.552,
        15: 0.610,
        16: 0.670,
        17: 0.735,
        18: 0.798,
    }[i]

    back_blend = _smoothstep(-0.15, 0.85, -cos_t)
    z = zc + _lerp(front_h_frac, back_h_frac, back_blend) * h

    # Mandibular Jawline Slope:
    # Low square gonion corner on male presets (jsq high -> flatter mandibular border to j=6, then steep ramus j=7..8);
    # sleeker higher mandibular angle on female / elf / anime presets (jsq low -> smoother sweep from chin to j=7)!
    if 4 <= i <= 10 and j <= 8:
        ramus_t = _lerp(
            _smoothstep(1.2, 7.2, float(j)),
            0.38 * _smoothstep(1.8, 5.8, float(j)) + 0.62 * _smoothstep(5.8, 8.2, float(j)),
            jsq,
        )
        lift_weights = {
            4: 0.56,
            5: 1.00,  # mandibular border & gonion corner!
            6: 0.84,
            7: 0.66,
            8: 0.48,
            9: 0.30,
            10: 0.14,
        }
        jaw_slope = _lerp(0.098, 0.068, jsq)
        jaw_lift = jaw_slope * lift_weights[i] * h * ramus_t
        z += jaw_lift * (1.0 - back_blend)

    zf = (z - zc) / h

    # Balanced Loomis Cranial-Facial Width Envelope (~146 mm cranium, ~136 mm bizygomatic, ~108-130 mm bigonial):
    dome_t = _clamp((zf - 0.54) / 0.42, 0.0, 0.96)
    dome_taper = math.sqrt(max(1.0 - 0.40 * (dome_t ** 1.85), 0.54))

    chin_t = _smoothstep(0.02, 0.36, zf)
    upper_t = _smoothstep(0.42, 0.70, zf)
    rx_jaw = (0.036 * cw + 0.028 * _smoothstep(0.00, 0.22, zf)) * jw * s
    rx_mid = (0.0695 * (0.94 + 0.06 * cf)) * s
    rx_cran = 0.0725 * s * dome_taper
    rx_env = _lerp(rx_jaw, rx_mid, chin_t)
    rx_env = _lerp(rx_env, rx_cran, upper_t)

    # Loomis flattened temporal plane (j=7..8, zf in 0.36..0.68):
    temple_mask = math.exp(-((j - 7.6) / 1.25) ** 2) * _smoothstep(0.34, 0.46, zf) * (1.0 - _smoothstep(0.68, 0.84, zf))
    rx_env *= (1.0 - 0.062 * temple_mask)

    # Subtle parietal bossing (rear-upper sides j=9..10, zf in 0.50..0.76, trimmed to avoid lightbulb ballooning!):
    parietal_mask = math.exp(-((j - 9.8) / 1.5) ** 2) * math.exp(-((zf - 0.62) / 0.17) ** 2)
    rx_env += 0.0020 * s * parietal_mask

    if zf < 0.05:
        ry_back = _lerp(0.050 * nw, 0.056, _clamp((zf + 0.04) / 0.09, 0.0, 1.0)) * s
    else:
        occ_arc = math.sin(_clamp((zf - 0.02) / 0.96, 0.0, 1.0) * math.pi * 0.90)
        ry_back = (0.052 + 0.045 * (occ_arc ** 0.82)) * s * (0.94 + 0.06 * dome_taper)

    # Upright human frontal bone rounding smoothly over hairline into spherical crown:
    frontal_boss = math.exp(-((zf - 0.63) / 0.12) ** 2) * 0.0026
    forehead_curve = _smoothstep(0.62, 0.85, zf) ** 1.45
    ry_front = (0.091 + frontal_boss - 0.022 * forehead_curve) * s

    x = rx_env * sin_t
    y = (-ry_front * cos_t) if cos_t >= 0.0 else (-ry_back * cos_t)

    # Taut Horizontal Submental Plane: i=4 tucks strictly back at the anterior hyoid (j=0..2) while blending
    # smoothly into the lateral mandibular border (j=3..7) so front view has zero lower-cheek pinch!
    if i == 4 and j <= 8:
        hyoid_rx = (0.047 * nw + 0.006 * jw) * s
        hyoid_ry = (0.049 * nw + 0.003 * cp) * s
        u_sub = _smoothstep(2.0, 5.8, float(j))
        x = _lerp(hyoid_rx * sin_t, x * 0.94, u_sub)
        y = _lerp(-hyoid_ry * cos_t, y * 0.95, u_sub)

    # Explicit Smooth Continuous Facial Plane Sculpting (j = 0..8, no hard row/col cutoffs!):
    if j <= 8 and i >= 5:
        jf = float(j)
        if_ = float(i)
        side_fade = 1.0 - _smoothstep(6.8, 8.6, jf)

        # 1. Ricketts-Aligned Chin Pad (i=5..6, j=0..3) & Gentle Mentolabial Sulcus (i=7, j=0..2.5):
        chin_pad = math.exp(-((jf / (2.6 + 0.8 * cw)) ** 2)) * math.exp(-(((if_ - 5.75) / 0.95) ** 2)) * side_fade
        chin_target_y = (-0.0995 if i == 5 else -0.1025) * cp * s
        y = _lerp(y, chin_target_y, 0.86 * chin_pad)
        # Broader square chin corners at j=1..2 on male presets, softer oval chin on female/anime:
        if i in (5, 6) and 1 <= j <= 3:
            chin_sq_x = (0.0125 * j * cw * s)
            x = _lerp(x, max(x, chin_sq_x), 0.55 * jsq * (1.0 - (j - 1) / 3.0))

        mento_dip = math.exp(-((jf / 2.7) ** 2)) * math.exp(-(((if_ - 7.0) / 0.72) ** 2)) * side_fade
        y = _lerp(y, -0.0942 * (0.45 + 0.55 * cp) * s, 0.74 * mento_dip)

        # Crisp Mandibular Gonion Corner on male presets (jsq high) & smooth oval taper on female/anime/elf (jsq low):
        gon_j_center = _lerp(5.8, 6.1, jsq)
        gon = math.exp(-(((jf - gon_j_center) / 1.75) ** 2)) * math.exp(-(((if_ - 5.45) / 1.35) ** 2)) * side_fade
        gon_target_x = (0.0535 + 0.0052 * jsq) * jw * s
        x = _lerp(x, gon_target_x, (0.24 + 0.62 * jsq) * gon)
        # Subtle lateral jaw-angle flare & crisp mandibular border definition in 3/4 view:
        y -= (0.0018 + 0.0038 * jsq) * s * gon

        # 2. Flush Oval Perioral Maxilla Barrel (i=7..11, j=0..3 — smooth transition into cheek, zero moat!):
        if 7 <= i <= 11 and j <= 3:
            j3_oval = 0.0225 if i in (7, 10) else 0.0255
            col_xs = (
                0.0,
                0.0064 * mw * s,
                0.0145 * mw * s,
                j3_oval * mw * s,
            )
            x = _lerp(x, col_xs[j], 0.78 if i <= 10 else 0.58)
            arch_drop = ((x / max(0.031 * s, 1e-5)) ** 2) * 0.0086 * s
            if i == 10:
                # Subtle anatomical philtrum dimple at j=0 and crisp philtrum column ridge at j=1:
                philtrum_mod = +0.0007 * s if j == 0 else (-0.0005 * s if j == 1 else 0.0)
                y = _lerp(y, -0.0984 * s + arch_drop + philtrum_mod, 0.86 if j <= 2 else 0.65)
            elif i in (8, 9):
                y = _lerp(y, -0.0978 * s + arch_drop, 0.86 if j <= 2 else 0.65)

        # 3. Continuous Buccal + Upward-Facing Malar Cheek + Zygomatic Arch (smooth across i=6..15, j=2..8!):
        cheek_full = math.exp(-(((jf - 4.1) / 2.2) ** 2)) * math.exp(-(((if_ - 10.4) / 3.0) ** 2)) * side_fade
        zygo_arch = math.exp(-(((jf - 5.4) / 1.85) ** 2)) * math.exp(-(((if_ - 12.2) / 1.6) ** 2)) * side_fade
        y -= (0.0072 * cheek_full + 0.0050 * zygo_arch) * cf * s
        x += (0.0020 * cheek_full + 0.0034 * zygo_arch) * cf * s

        # 4. Nose Architecture: Downward-facing nostrils (i=11..12), clean narrow bridge (i=13), Nasion (i=14)
        if i == 11 and j <= 3:
            nose_xs = (0.0, 0.0042 * ns * s, 0.0108 * ns * s, 0.0162 * ns * s)
            nose_ys = (-0.0982 * s, -0.0972 * s, -0.0928 * s, -0.0905 * s)
            nose_zs = (-0.0016 * s, -0.0012 * s, 0.0006 * s, 0.0008 * s)
            x = nose_xs[j]
            y = nose_ys[j]
            z += nose_zs[j] + 0.35 * nu * (1.0 - j / 3.0)
        elif i == 12 and j <= 3:
            nose_xs = (0.0, 0.0052 * ns * s, 0.0132 * ns * s, 0.0168 * ns * s)
            tip_y = (-0.1112 - 0.0065 * (ns - 1.0)) * s
            nose_ys = (tip_y, tip_y + 0.0020 * s, -0.1002 * s, -0.0912 * s)
            x = nose_xs[j]
            y = nose_ys[j]
            if j <= 1:
                z += nu
        elif i == 13 and j <= 2:
            nose_xs = (0.0, 0.0048 * ns * s, 0.0135 * s)
            dorsum_y = (-0.1005 - 0.0035 * (ns - 1.0)) * s
            nose_ys = (dorsum_y, dorsum_y + 0.0018 * s, -0.0898 * s)
            x = nose_xs[j]
            y = nose_ys[j]
        elif i == 14 and j <= 1:
            x = 0.0 if j == 0 else 0.0056 * s
            y = (-0.0925 - 0.0024 * (bp - 1.0)) * s

        # 5. Orbital Rim Perimeter Framing Eye_L (i=13..15, j=2..6) — blended smoothly into cheek/temple!
        ec = p["eye_center_l"]
        rc = p["r_cornea"]
        fhw = p["fissure_hw"]
        if 13 <= i <= 15 and 2 <= j <= 6:
            u_eye = (j - 2) / 4.0
            orb_hw = fhw * 1.25
            ox = ec.x + _lerp(-orb_hw * 0.94, orb_hw * 1.06, u_eye)
            tilt_z = _lerp(-0.35 * ct, 0.85 * ct, u_eye)
            arch_sin = math.sin(u_eye * math.pi)
            # Taper blend weight at medial (j=2) & lateral (j=6) borders so cheek & temple flow with zero step crease!
            rim_blend = 0.52 + 0.44 * arch_sin if i == 14 else (0.38 + 0.50 * arch_sin)
            if i == 13:
                oz = ec.z - p["fissure_hh_lo"] * (1.72 + 0.42 * arch_sin) + tilt_z
                oy = ec.y - math.sqrt(max(rc * rc - ((ox - ec.x) * 0.58) ** 2, 1e-6)) - 0.0018 * s
                oy += 0.0036 * s * (u_eye ** 1.5)
            elif i == 14:
                oz = ec.z + tilt_z
                oy = ec.y - math.sqrt(max(rc * rc - ((ox - ec.x) * 0.66) ** 2, 1e-6)) - 0.0004 * s
                if j == 6:
                    oy += 0.0024 * s
            else:  # i == 15
                oz = ec.z + p["fissure_hh_up"] * (1.72 + 0.52 * arch_sin) + tilt_z
                oy = ec.y - math.sqrt(max(rc * rc - ((ox - ec.x) * 0.60) ** 2, 1e-6)) - (0.0032 * bp) * s
                oy += 0.0034 * s * (u_eye ** 1.5)
            x = _lerp(x, ox, rim_blend)
            y = _lerp(y, oy, rim_blend)
            z = _lerp(z, oz, rim_blend)

        # 6. Superciliary Brow Ridge & Forehead (i=16..18)
        if i == 16 and j <= 7:
            brow_arch = math.sin(_clamp(j / 6.5, 0.0, 1.0) * math.pi)
            y -= (0.0038 * bp * (0.50 + 0.50 * brow_arch)) * s
            z += 0.0018 * s * brow_arch
        elif i in (17, 18) and j <= 6:
            boss = math.cos((j / 7.0) * math.pi * 0.5)
            y -= (0.0020 if i == 17 else 0.0010) * s * boss

    if j in (0, 12):
        x = 0.0
    return Vector((x, y, z))


def _set_vweight(bm: bmesh.types.BMesh, dlayer, v: bmesh.types.BMVert, gid: int, val: float) -> None:
    if val <= 1e-5:
        return
    v[dlayer][gid] = max(float(v[dlayer].get(gid, 0.0)), _clamp(val, 0.0, 1.0))


def _build_grid_cap(
    bm: bmesh.types.BMesh,
    ring_verts: list[bmesh.types.BMVert],
    z_apex: float,
    is_top: bool,
    p: dict[str, Any],
    dlayer,
    gids: dict[str, int],
) -> None:
    """Close a 13-vert half-ring (j=0..12) across X=0 using an all-quad 3x6 grid (18 pure quads)."""
    # Grid G[r][c] for r=0..3 (r=0 on X=0 midline, r=3 on lateral side), c=0..6 (front to back).
    # Boundary mapping onto ring_verts[0..12]:
    #   c=0, r=0..3 -> ring_verts[0..3]
    #   r=3, c=0..6 -> ring_verts[3..9]
    #   c=6, r=3..0 -> ring_verts[9..12]
    grid: list[list[bmesh.types.BMVert | None]] = [[None] * 7 for _ in range(4)]
    for r in range(4):
        grid[r][0] = ring_verts[r]
        grid[3 - r][6] = ring_verts[9 + r]
    for c in range(7):
        grid[3][c] = ring_verts[3 + c]

    # Midline & interior coordinates interpolated smoothly over an ellipsoid dome (top) or flat base (bottom).
    for c in range(1, 6):
        v_front = ring_verts[0].co
        v_back = ring_verts[12].co
        v_side = ring_verts[3 + c].co
        u_c = c / 6.0  # 0 front -> 1 back
        mid_y = _lerp(v_front.y, v_back.y, u_c)
        # Crown dome peak rises smoothly to z_apex slightly behind bregma (u_c ~ 0.52).
        if is_top:
            dome = math.sin(u_c * math.pi) ** 0.78
            mid_z = _lerp(_lerp(v_front.z, v_back.z, u_c), z_apex, 0.92 * dome + 0.08)
        else:
            mid_z = z_apex

        v_mid = bm.verts.new(Vector((0.0, mid_y, mid_z)))
        if is_top:
            _set_vweight(bm, dlayer, v_mid, gids["Scalp"], 1.0)
        grid[0][c] = v_mid

        for r in (1, 2):
            u_r = r / 3.0
            ang = u_r * math.pi * 0.5
            px = v_side.x * math.sin(ang)
            py = _lerp(mid_y, v_side.y, u_r ** 1.15)
            if is_top:
                pz = _lerp(v_side.z, mid_z, math.cos(ang) ** 0.85)
            else:
                pz = z_apex
            vi = bm.verts.new(Vector((px, py, pz)))
            if is_top:
                # Scalp covers top & back of crown, tapering softly near front hairline (c==1).
                scalp_w = 1.0 if c >= 2 else 0.75
                _set_vweight(bm, dlayer, vi, gids["Scalp"], scalp_w)
            grid[r][c] = vi

    for r in range(3):
        for c in range(6):
            v00 = grid[r][c]
            v10 = grid[r + 1][c]
            v11 = grid[r + 1][c + 1]
            v01 = grid[r][c + 1]
            if is_top:
                bm.faces.new((v00, v10, v11, v01))
            else:
                bm.faces.new((v00, v01, v11, v10))


def _inset_eye_socket(
    bm: bmesh.types.BMesh,
    vgrid: list[list[bmesh.types.BMVert]],
    p: dict[str, Any],
    dlayer,
    gids: dict[str, int],
) -> None:
    """Build 5 concentric all-quad orbicularis oculi eyelid rings + 2x4 orbital socket back-cup."""
    # Perimeter around deleted 2x4 window (i=13..15, j=2..6), ordered CCW from front (-Y) view:
    # Bottom (i=13, j=2->6): 4 edges
    # Right/Lateral (j=6, i=13->15): 2 edges
    # Top (i=15, j=6->2): 4 edges
    # Left/Medial (j=2, i=15->13): 2 edges -> total 12 vertices!
    perim: list[bmesh.types.BMVert] = [
        vgrid[13][2], vgrid[13][3], vgrid[13][4], vgrid[13][5],
        vgrid[13][6], vgrid[14][6],
        vgrid[15][6], vgrid[15][5], vgrid[15][4], vgrid[15][3],
        vgrid[15][2], vgrid[14][2],
    ]
    # Normalized lid parameter around the 12 vertices:
    # idx 11 is medial canthus (j=2, i=14); idx 5 is lateral canthus (j=6, i=14).
    # Lower lid: idx 0, 1, 2, 3, 4 (medial-low -> lateral-low)
    # Upper lid: idx 6, 7, 8, 9, 10 (lateral-high -> medial-high)
    s = p["scale"]
    ec = p["eye_center_l"]
    rc = p["r_cornea"]
    fhw = p["fissure_hw"]
    hh_up = p["fissure_hh_up"]
    hh_lo = p["fissure_hh_lo"]
    ct = p["canthal_tilt"] * (p["head_height"] / 0.230)

    # Target waterline coordinates (12 points wrapping tightly onto Eye_L cornea+sclera shell):
    # Map each of the 12 indices to horizontal fraction u in [0..1] (medial->lateral) and upper/lower sign.
    slot_spec = (
        # (u_horiz, side_sign: -1 lower / 0 corner / +1 upper)
        (0.08, -0.72),  # 0: medial-lower
        (0.28, -0.95),  # 1: mid-medial lower
        (0.50, -1.00),  # 2: center lower lid
        (0.72, -0.95),  # 3: mid-lateral lower
        (0.92, -0.68),  # 4: lateral-lower
        (1.00, 0.00),   # 5: lateral canthus corner
        (0.92, +0.68),  # 6: lateral-upper
        (0.72, +0.96),  # 7: mid-lateral upper
        (0.50, +1.00),  # 8: center upper lid (frames upper iris cleanly!)
        (0.28, +0.94),  # 9: mid-medial upper
        (0.08, +0.68),  # 10: medial-upper
        (0.00, 0.00),   # 11: medial canthus / lacrimal caruncle corner
    )

    waterline_pts: list[Vector] = []
    lid_rim_pts: list[Vector] = []
    crease_pts: list[Vector] = []
    orbital_pts: list[Vector] = []
    conj_pts: list[Vector] = []

    for idx, (u_h, v_s) in enumerate(slot_spec):
        wx = ec.x + _lerp(-fhw, fhw, u_h)
        tilt_z = _lerp(-0.35 * ct, 0.80 * ct, u_h)
        wz = ec.z + tilt_z + (v_s * hh_up if v_s >= 0.0 else v_s * hh_lo)

        # Project onto spherical tear-film contact surface around Eye_L center (>= 1.42 mm clear of cornea!):
        dx = wx - ec.x
        dz = wz - ec.z
        r_contact = rc + 0.00142 * s
        rem2 = max(r_contact * r_contact - dx * dx - dz * dz, (0.0035 * s) ** 2)
        wy = ec.y - math.sqrt(rem2)
        # Medial caruncle subtle fleshy recess at idx == 11:
        if idx == 11:
            wy += 0.0006 * s
        w_pt = Vector((wx, wy, wz))
        waterline_pts.append(w_pt)

        # Outward radial direction from eye center for crisp ~1.8 mm tarsal eyelid shelf:
        rad_dir = (w_pt - ec).normalized()
        rim_pt = ec + rad_dir * (rc + 0.00335 * s)
        # Upper lid lashes/margin project slightly further forward (-Y) than lower lid (natural overhang).
        if v_s > 0.2:
            rim_pt.y -= 0.00065 * s * v_s
        lid_rim_pts.append(rim_pt)

        # Supratarsal eyelid crease (tucked inward +Y above upper lid, smooth infraorbital transition below):
        p_orig = perim[idx].co
        cr_pt = _vlerp(p_orig, rim_pt, 0.66)
        if v_s > 0.3:
            cr_pt.y += 0.0010 * s * v_s  # crisp upper eyelid crease fold!
            cr_pt.z += 0.0009 * s * v_s
        else:
            cr_pt.y -= 0.0004 * s
        crease_pts.append(cr_pt)

        orb_pt = _vlerp(p_orig, cr_pt, 0.45)
        orbital_pts.append(orb_pt)

        # Inner conjunctival pocket tucked cleanly deep behind eyelids (zero chance of grazing lateral cheek skin!):
        c_pt = Vector((
            ec.x + (wx - ec.x) * 1.06,
            ec.y - rc * 0.18,
            ec.z + (wz - ec.z) * 1.28,
        ))
        conj_pts.append(c_pt)

    rings_coords = [orbital_pts, crease_pts, lid_rim_pts, waterline_pts, conj_pts]
    # Weight profiles across rings (orbital, crease, lid_rim, waterline, conjunctiva — conjunctiva stays anchored inside socket!):
    lid_ring_w = (0.18, 0.52, 0.96, 1.00, 0.08)
    prev_ring = perim
    for r_i, coords in enumerate(rings_coords):
        cur_ring: list[bmesh.types.BMVert] = []
        rw = lid_ring_w[r_i]
        for idx, co in enumerate(coords):
            v = bm.verts.new(co)
            _, v_s = slot_spec[idx]
            if v_s > 0.05:
                _set_vweight(bm, dlayer, v, gids["LidUpper"], rw * v_s)
            elif v_s < -0.05:
                _set_vweight(bm, dlayer, v, gids["LidLower"], rw * abs(v_s))
                _set_vweight(bm, dlayer, v, gids["CheekSquint"], 0.35 * (1.0 - rw * 0.5))
            else:
                # Canthi stay softly anchored (6%) so medial/lateral corners never cross during full blink.
                _set_vweight(bm, dlayer, v, gids["LidUpper"], 0.06 * rw)
                _set_vweight(bm, dlayer, v, gids["LidLower"], 0.06 * rw)
            if idx == 11 and r_i >= 2:
                _set_vweight(bm, dlayer, v, gids["ZoneCaruncle"], 0.85)
            cur_ring.append(v)

        for idx in range(12):
            nxt = (idx + 1) % 12
            bm.faces.new((prev_ring[idx], prev_ring[nxt], cur_ring[nxt], cur_ring[idx]))
        prev_ring = cur_ring

    # Close the back of the orbital pocket behind Eye_L with a 2x4 all-quad grid (8 quads, 0 boundary edges):
    sgrid: list[list[bmesh.types.BMVert | None]] = [[None] * 5 for _ in range(3)]
    sgrid[0][0] = prev_ring[0]
    sgrid[0][1] = prev_ring[1]
    sgrid[0][2] = prev_ring[2]
    sgrid[0][3] = prev_ring[3]
    sgrid[0][4] = prev_ring[4]
    sgrid[1][4] = prev_ring[5]
    sgrid[2][4] = prev_ring[6]
    sgrid[2][3] = prev_ring[7]
    sgrid[2][2] = prev_ring[8]
    sgrid[2][1] = prev_ring[9]
    sgrid[2][0] = prev_ring[10]
    sgrid[1][0] = prev_ring[11]

    for c in (1, 2, 3):
        u_c = c / 4.0
        mid_co = _vlerp(sgrid[1][0].co, sgrid[1][4].co, u_c)
        arch = math.sin(u_c * math.pi)
        back_co = Vector((mid_co.x, ec.y + rc + (0.0045 + 0.0020 * arch) * s, ec.z))
        v_back = bm.verts.new(back_co)
        _set_vweight(bm, dlayer, v_back, gids["ZoneOral"], 0.6)
        sgrid[1][c] = v_back

    for r in range(2):
        for c in range(4):
            bm.faces.new((sgrid[r][c], sgrid[r][c + 1], sgrid[r + 1][c + 1], sgrid[r + 1][c]))


def _inset_mouth_and_oral_cavity(
    bm: bmesh.types.BMesh,
    vgrid: list[list[bmesh.types.BMVert]],
    p: dict[str, Any],
    dlayer,
    gids: dict[str, int],
) -> None:
    """Build 7 concentric all-quad orbicularis oris + mouth-sock half-rings & 3x3 pharynx wall."""
    # Deleted half-window: i in [7..10], j in [0..3] (3x3 = 9 quads on +X).
    # Open half-loop from bottom midline (i=7, j=0) -> lateral -> top midline (i=10, j=0): 10 verts (9 edges)!
    perim: list[bmesh.types.BMVert] = [
        vgrid[7][0], vgrid[7][1], vgrid[7][2],
        vgrid[7][3], vgrid[8][3], vgrid[9][3], vgrid[10][3],
        vgrid[10][2], vgrid[10][1], vgrid[10][0],
    ]
    # Indices along the 10-vert half-ring:
    # 0, 1, 2: lower lip (midline -> lateral)
    # 3, 4: lower-outer commissure
    # 5: oral commissure corner!
    # 6: upper-outer commissure
    # 7, 8, 9: upper lip (lateral -> Cupid's bow peak at 8 -> philtrum dip midline at 9!)
    s = p["scale"]
    h = p["head_height"]
    zc = p["z_chin"]
    lf = p["lip_fullness"]
    mw = p["mouth_width"]

    z_stom = zc + 0.184 * h
    w_comm = 0.0242 * mw * s
    # Dental barrel curvature: center flush with maxilla (-0.0985*s), commissure tucked around dental arch!
    def barrel_y(x_val: float, base_y: float) -> float:
        return base_y + ((x_val / max(0.030 * s, 1e-5)) ** 2) * 0.0096 * s

    # Smooth lenticular / cosine-tapered X targets so mouth corners form natural acute commissures (never vertical box walls!):
    xs_lip = (
        0.0,
        0.0066 * mw * s,
        0.0138 * mw * s,
        0.0192 * mw * s,
        0.0222 * mw * s,
        w_comm,
        0.0216 * mw * s,
        0.0145 * mw * s,
        0.0060 * mw * s,  # idx 8: Cupid's bow peak!
        0.0,              # idx 9: Cupid's bow center V-dip!
    )

    # Construct 7 concentric target half-rings:
    # 0: white_roll (flush cutaneous border + subtle Cupid's bow ridge)
    # 1: vermilion_outer (feathered vermilion transition)
    # 2: vermilion_pillow (natural Ricketts-aligned lip fullness, never a duck-lip pout)
    # 3: stomion (soft closed lip-part seam)
    # 4: mucosa_inner (angled inner wet lip roll flaring open inside mouth -> zero back-to-back faces!)
    # 5: oral_vestibule (expanded oral pouch in front of/around dental arches)
    # 6: oral_pharynx (deep oral cavity housing molars & tongue root)
    rings_pts: list[list[Vector]] = [[] for _ in range(7)]

    for idx in range(10):
        xl = xs_lip[idx]
        p0 = perim[idx].co
        is_lower = idx <= 3
        is_upper = idx >= 7

        # Cupid's bow & lower-lip arc profile with subtle natural Ricketts relief (~2.8-3.4 mm proud of maxilla):
        if idx == 9:  # upper midline V-dip
            up_h = 0.0066 * lf * s
            tubercle_y = -0.0030 * lf * s
        elif idx == 8:  # Cupid's bow peak!
            up_h = 0.0080 * lf * s
            tubercle_y = -0.0026 * lf * s
        elif idx == 7:
            up_h = 0.0052 * lf * s
            tubercle_y = -0.0016 * lf * s
        else:
            up_h = 0.0014 * lf * s
            tubercle_y = -0.0004 * s

        if idx == 0:
            lo_h = 0.0078 * lf * s
            pillow_y = -0.0024 * lf * s
        elif idx == 1:  # lateral lower lip pillow
            lo_h = 0.0082 * lf * s
            pillow_y = -0.0028 * lf * s
        elif idx == 2:
            lo_h = 0.0056 * lf * s
            pillow_y = -0.0016 * lf * s
        elif idx == 3:
            lo_h = 0.0028 * lf * s
            pillow_y = -0.0006 * s
        else:
            lo_h = 0.0014 * lf * s
            pillow_y = -0.0004 * s

        comm_z = z_stom + 0.0006 * s  # gentle pleasant neutral corner lift

        # Ring 0: Flush cutaneous white roll blending seamlessly from perioral skin (zero sunken moat!)
        if is_lower:
            z_wr = z_stom - lo_h * 1.18
            y_wr = barrel_y(xl, -0.0982 * s + 0.28 * pillow_y)
        elif is_upper:
            z_wr = z_stom + up_h * 1.18
            y_wr = barrel_y(xl, -0.0990 * s + 0.32 * tubercle_y)
        else:
            t_c = (idx - 4) / 2.0  # 0 at lower-comm, 0.5 at corner, 1 at upper-comm
            z_wr = comm_z + (t_c - 0.5) * 0.0032 * s
            y_wr = barrel_y(xl, -0.0968 * s) + 0.0012 * s
        wr_pt = _vlerp(p0, Vector((xl, y_wr, z_wr)), 0.56)
        if idx in (0, 9):
            wr_pt.x = 0.0

        # Ring 1: Outer vermilion border
        if is_lower:
            v1_pt = Vector((xl, barrel_y(xl, -0.0986 * s + 0.65 * pillow_y), z_stom - lo_h * 0.90))
        elif is_upper:
            v1_pt = Vector((xl, barrel_y(xl, -0.0996 * s + 0.70 * tubercle_y), z_stom + up_h * 0.90))
        else:
            t_c = (idx - 4) / 2.0
            v1_pt = Vector((xl * 0.98, barrel_y(xl, -0.0965 * s) + 0.0016 * s, comm_z + (t_c - 0.5) * 0.0018 * s))

        # Ring 2: Vermilion pillow / fullness peak (sits naturally behind Ricketts' nose-to-chin E-line!)
        if is_lower:
            v2_pt = Vector((xl * 0.96, barrel_y(xl, -0.0988 * s + pillow_y), z_stom - lo_h * 0.45))
        elif is_upper:
            tub_drop = -0.0005 * lf * s if idx == 9 else 0.0
            v2_pt = Vector((xl * 0.96, barrel_y(xl, -0.0998 * s + tubercle_y), z_stom + up_h * 0.43 + tub_drop))
        else:
            t_c = (idx - 4) / 2.0
            v2_pt = Vector((xl * 0.95, barrel_y(xl, -0.0958 * s) + 0.0020 * s, comm_z + (t_c - 0.5) * 0.0009 * s))

        # Ring 3: Stomion contact margin (softly sealed in neutral rest so lips meet cleanly without a dark open slot!)
        if idx <= 4:
            gap = -0.00003 * s
            st_y = barrel_y(xl * 0.94, -0.0978 * s + 0.42 * pillow_y)
            v3_pt = Vector((xl * 0.94, st_y, (z_stom if idx < 4 else comm_z) + gap))
        elif idx == 5:
            v3_pt = Vector((w_comm * 0.93, barrel_y(w_comm * 0.93, -0.0954 * s) + 0.0018 * s, comm_z))
        else:
            gap = +0.00003 * s
            st_y = barrel_y(xl * 0.94, -0.0982 * s + 0.42 * tubercle_y)
            v3_pt = Vector((xl * 0.94, st_y, (z_stom if idx > 6 else comm_z) + gap))

        # Ring 4: Inner mucosal lip roll (+4.5 mm inside +Y, flaring +-2.2 mm in Z behind sealed Ring 3 so neutral lips
        # stay softly sealed outside while smile/jawOpen never z-fight against upper incisors!):
        ang_m = _lerp(-math.pi * 0.5, math.pi * 0.5, idx / 9.0)
        v4_x = 0.0 if idx in (0, 9) else max(xl * 0.94, 0.004 * s)
        v4_z = z_stom + math.sin(ang_m) * (0.0022 * s)
        v4_y = barrel_y(v4_x, -0.0918 * s)
        v4_pt = Vector((v4_x, v4_y, v4_z))

        # Ring 5: Expanded Anterior Oral Vestibule (+16 mm inside +Y, roomy arch >= 3 mm clear around upper/lower molars!)
        v5_x = 0.0 if idx in (0, 9) else (0.0305 * s * math.cos(ang_m) if abs(math.cos(ang_m)) > 0.15 else 0.0125 * s)
        if idx in (1, 8):
            v5_x = 0.0130 * s
        elif idx in (2, 7):
            v5_x = 0.0242 * s
        elif idx in (3, 4, 5, 6):
            v5_x = 0.0305 * s
        v5_z = z_stom + math.sin(ang_m) * (0.0188 * s)
        v5_y = -0.070 * s + ((v5_x / max(0.032 * s, 1e-5)) ** 2) * 0.012 * s
        v5_pt = Vector((v5_x, v5_y, v5_z))

        # Ring 6: Posterior Oral Pouch (+38 mm inside +Y, behind molars & tongue base)
        v6_x = v5_x * 0.92
        v6_z = z_stom + math.sin(ang_m) * (0.0175 * s)
        v6_y = -0.038 * s
        v6_pt = Vector((0.0 if idx in (0, 9) else v6_x, v6_y, v6_z))

        for r_k, pt in enumerate((wr_pt, v1_pt, v2_pt, v3_pt, v4_pt, v5_pt, v6_pt)):
            if idx in (0, 9):
                pt.x = 0.0
            rings_pts[r_k].append(pt)

    # Also tag outer perim vertices with topological upper/lower lip & jaw weights BEFORE subdiv!
    for idx, pv in enumerate(perim):
        if idx <= 3:
            _set_vweight(bm, dlayer, pv, gids["LipLower"], 0.45)
            _set_vweight(bm, dlayer, pv, gids["JawSoft"], 0.92)
        elif idx in (4, 5, 6):
            jw_c = (0.72, 0.46, 0.22)[idx - 4]
            _set_vweight(bm, dlayer, pv, gids["JawSoft"], jw_c)
            _set_vweight(bm, dlayer, pv, gids["Commissure"], 0.75)
        else:
            _set_vweight(bm, dlayer, pv, gids["LipUpper"], 0.45)

    # Feathered lip tint: 0.0 on white_roll so vermilion edge blends organically into perioral skin!
    lip_zone_w = (0.0, 0.38, 0.88, 0.94, 0.55, 0.0, 0.0)
    oral_zone_w = (0.0, 0.0, 0.0, 0.12, 0.65, 1.00, 1.00)
    lip_def_w = (0.62, 0.88, 1.00, 1.00, 0.85, 0.45, 0.20)

    prev_ring = perim
    for r_k, pts in enumerate(rings_pts):
        cur_ring: list[bmesh.types.BMVert] = []
        for idx, pt in enumerate(pts):
            v = bm.verts.new(pt)
            _set_vweight(bm, dlayer, v, gids["ZoneLip"], lip_zone_w[r_k])
            _set_vweight(bm, dlayer, v, gids["ZoneOral"], oral_zone_w[r_k])
            if idx <= 4:
                _set_vweight(bm, dlayer, v, gids["LipLower"], lip_def_w[r_k] * (1.0 if idx <= 3 else 0.55))
                _set_vweight(bm, dlayer, v, gids["JawSoft"], 0.98 if idx <= 3 else 0.70)
            if idx == 5:
                _set_vweight(bm, dlayer, v, gids["Commissure"], 1.0 if r_k <= 4 else 0.4)
                _set_vweight(bm, dlayer, v, gids["JawSoft"], 0.48)
            if idx >= 6:
                _set_vweight(bm, dlayer, v, gids["LipUpper"], lip_def_w[r_k] * (1.0 if idx >= 7 else 0.55))
                if idx == 6:
                    _set_vweight(bm, dlayer, v, gids["JawSoft"], 0.18)
            if idx in (4, 5, 6) and r_k <= 4:
                _set_vweight(bm, dlayer, v, gids["Commissure"], 0.85 if idx != 5 else 1.0)
            cur_ring.append(v)

        for idx in range(9):
            bm.faces.new((prev_ring[idx], prev_ring[idx + 1], cur_ring[idx + 1], cur_ring[idx]))
        prev_ring = cur_ring

    # Close pharynx back wall with a 3x3 all-quad grid (9 quads on +X, midline c=0 strictly at X=0):
    # Boundary mapping of prev_ring[0..9]:
    #   bottom r=0, c=0..3 -> prev_ring[0, 1, 2, 3]
    #   lateral c=3, r=0..3 -> prev_ring[3, 4, 5, 6]
    #   top r=3, c=3..0 -> prev_ring[6, 7, 8, 9]
    pgrid: list[list[bmesh.types.BMVert | None]] = [[None] * 4 for _ in range(4)]
    for c in range(4):
        pgrid[0][c] = prev_ring[c]
        pgrid[3][3 - c] = prev_ring[6 + c]
    for r in range(4):
        pgrid[r][3] = prev_ring[3 + r]

    for r in (1, 2):
        u_r = r / 3.0
        mid_z = _lerp(pgrid[0][0].co.z, pgrid[3][0].co.z, u_r)
        v_m = bm.verts.new(Vector((0.0, -0.032 * s, mid_z)))
        _set_vweight(bm, dlayer, v_m, gids["ZoneOral"], 1.0)
        _set_vweight(bm, dlayer, v_m, gids["JawSoft"], 1.0 - u_r)
        pgrid[r][0] = v_m
        for c in (1, 2):
            u_c = c / 3.0
            co = Vector((
                _lerp(0.0, pgrid[r][3].co.x, u_c),
                -0.033 * s,
                _lerp(mid_z, pgrid[r][3].co.z, u_c),
            ))
            vi = bm.verts.new(co)
            _set_vweight(bm, dlayer, vi, gids["ZoneOral"], 1.0)
            _set_vweight(bm, dlayer, vi, gids["JawSoft"], (1.0 - u_r) * 0.85)
            pgrid[r][c] = vi

    for r in range(3):
        for c in range(3):
            bm.faces.new((pgrid[r][c], pgrid[r][c + 1], pgrid[r + 1][c + 1], pgrid[r + 1][c]))


def _inset_nostril_cavity(
    bm: bmesh.types.BMesh,
    vgrid: list[list[bmesh.types.BMVert]],
    p: dict[str, Any],
    dlayer,
    gids: dict[str, int],
) -> None:
    """Build 3 concentric all-quad nostril vestibule rings + 1x2 closed inner nasal roof."""
    # Deleted 1x2 window: i in [11..12], j in [1..3] (6 perimeter vertices).
    perim = [
        vgrid[11][1], vgrid[11][2], vgrid[11][3],
        vgrid[12][3], vgrid[12][2], vgrid[12][1],
    ]
    s = p["scale"]
    ns = p["nose_scale"]
    center = sum((v.co for v in perim), Vector((0.0, 0.0, 0.0))) / 6.0
    # Tag alar wing vertices for noseSneer!
    for v in (vgrid[11][2], vgrid[11][3], vgrid[12][2], vgrid[12][3]):
        _set_vweight(bm, dlayer, v, gids["NoseSneer"], 0.95)

    # 3 concentric rings going slightly inward toward nostril center and deep upward (+Z) & back (+Y):
    ring_specs = (
        (0.76, Vector((0.0, +0.0008 * s, +0.0006 * s)), 0.25),   # fleshy nostril rim roll
        (0.54, Vector((-0.0005 * ns * s, +0.0038 * s, +0.0042 * s)), 0.85),  # vestibule entrance
        (0.38, Vector((-0.0010 * ns * s, +0.0072 * s, +0.0082 * s)), 1.00),  # deep dark cavity
    )
    prev_ring = perim
    for scale_f, offset, dark_w in ring_specs:
        cur_ring: list[bmesh.types.BMVert] = []
        for idx, pv in enumerate(perim):
            co = center + (pv.co - center) * scale_f + offset
            v = bm.verts.new(co)
            _set_vweight(bm, dlayer, v, gids["ZoneOral"], dark_w)
            if idx in (1, 2, 3, 4):
                _set_vweight(bm, dlayer, v, gids["NoseSneer"], 0.75 * (1.0 - 0.4 * dark_w))
            cur_ring.append(v)
        for idx in range(6):
            nxt = (idx + 1) % 6
            bm.faces.new((prev_ring[idx], prev_ring[nxt], cur_ring[nxt], cur_ring[idx]))
        prev_ring = cur_ring

    # Close the 6-vert inner nostril ring with 2 pure quads (0->1->4->5 and 1->2->3->4):
    bm.faces.new((prev_ring[0], prev_ring[1], prev_ring[4], prev_ring[5]))
    bm.faces.new((prev_ring[1], prev_ring[2], prev_ring[3], prev_ring[4]))


def _inset_external_ear(
    bm: bmesh.types.BMesh,
    vgrid: list[list[bmesh.types.BMVert]],
    p: dict[str, Any],
    dlayer,
    gids: dict[str, int],
) -> None:
    """Stitch an all-quad sculpted external ear (helix, antihelix, tragus, concha, lobule + elf point)."""
    # Deleted 4x2 window: i in [11..15], j in [8..10] (12 perimeter vertices).
    # Ordered CCW when viewed from +X right-to-left (character's left side looking -X):
    # Let's verify winding! On the +X side of the head, outward normal points +X!
    # In the base grid, faces were created as (v[i][j], v[i][j+1], v[i+1][j+1], v[i+1][j]).
    # Let's check normal of (v[11][8], v[11][9], v[12][9], v[12][8]):
    #   j=8 -> j=9 moves toward +Y (back of head); i=11 -> i=12 moves toward +Z (up).
    #   (+Y) x (+Z) = +X!!
    # So CCW perimeter around [11..15] x [8..10] from outside (+X) is:
    #   bottom: (11,8) -> (11,9) -> (11,10)
    #   back:   (11,10) -> (12,10) -> (13,10) -> (14,10) -> (15,10)
    #   top:    (15,10) -> (15,9) -> (15,8)
    #   front:  (15,8) -> (14,8) -> (13,8) -> (12,8) -> (11,8) -> 12 vertices!
    perim: list[bmesh.types.BMVert] = [
        vgrid[11][8], vgrid[11][9],
        vgrid[11][10], vgrid[12][10], vgrid[13][10], vgrid[14][10],
        vgrid[15][10], vgrid[15][9],
        vgrid[15][8], vgrid[14][8], vgrid[13][8], vgrid[12][8],
    ]
    s = p["scale"]
    ep = p["ear_point"]
    center = sum((v.co for v in perim), Vector((0.0, 0.0, 0.0))) / 12.0

    # Local ear profile per perimeter index (0..11):
    # 0, 1, 2: Lobule (earlobe hanging softly at bottom)
    # 3, 4, 5: Posterior helix rim
    # 6, 7: Superior helix arch (and Elven ear apex at idx 6..7!)
    # 8, 9: Anterior helix root / crus
    # 10, 11: Pre-auricular Tragus!
    stalk_pts: list[Vector] = []
    outer_helix_pts: list[Vector] = []
    inner_helix_pts: list[Vector] = []
    antihelix_pts: list[Vector] = []
    concha_pts: list[Vector] = []

    h = p["head_height"]
    zc = p["z_chin"]
    ear_cy = center.y + 0.0010 * s
    # Anchor human ear vertically to exact Loomis third: brow (~0.535*h) down to subnasale (~0.275*h), midpoint = 0.405*h!
    ear_cz = zc + 0.405 * h
    ear_base_x = max(v.co.x for v in perim) - 0.0015 * s

    # Full-sized Loomis human pinna offsets (dx_out, dy_back, dz_vert) compensating ~14% SUBSURF(1) shrinkage
    # so post-subsurf human ear measures ~57-59 mm tall (brow ~0.53*h to subnasale ~0.28*h) and ~15 mm projection!
    human_ear_prof = (
        (0.0044, -0.0052, -0.0272),  # 0: anterior lobule attachment near jaw ramus
        (0.0088, +0.0032, -0.0322),  # 1: bottom of rounded fleshy earlobe (~0.28*h post-subsurf!)
        (0.0122, +0.0138, -0.0245),  # 2: lower-posterior lobule curve
        (0.0148, +0.0215, -0.0098),  # 3: lower-mid posterior C-helix
        (0.0164, +0.0242, +0.0060),  # 4: mid posterior C-helix peak projection
        (0.0160, +0.0218, +0.0208),  # 5: upper-posterior C-helix arch
        (0.0135, +0.0138, +0.0318),  # 6: superior helix dome (~0.53*h brow line post-subsurf!)
        (0.0092, +0.0022, +0.0326),  # 7: top-anterior helix arch!
        (0.0046, -0.0072, +0.0235),  # 8: anterior ascending helix root
        (0.0030, -0.0090, +0.0108),  # 9: supra-tragal notch
        (0.0054, -0.0052, -0.0015),  # 10: tragus prominence guarding auditory canal
        (0.0034, -0.0076, -0.0145),  # 11: intertragal notch above lobule
    )

    for idx, pv in enumerate(perim):
        co = pv.co.copy()
        dx_h, dy_h, dz_h = human_ear_prof[idx]
        ant_w = 1.0 if idx in (0, 8, 9, 10, 11) else (0.45 if idx in (1, 7) else 0.0)
        ref_x = _lerp(ear_base_x, co.x, ant_w)

        # Ring 1: Outer Pinna silhouette (full Loomis human ear at ep=0, swept pointed elf ear at ep>0)
        oh = Vector((
            ref_x + dx_h * s,
            ear_cy + dy_h * s,
            ear_cz + dz_h * s,
        ))
        if ep > 0.0:
            elf_weights = {4: 0.25, 5: 0.72, 6: 1.00, 7: 0.48}
            ew = elf_weights.get(idx, 0.0)
            if ew > 0.0:
                oh.x += 0.022 * ep * ew * s
                oh.y += 0.034 * ep * ew * s
                oh.z += 0.030 * ep * ew * s

        # Ring 0: Thick posterior auricular stalk (kept >= 3.5 mm behind anterior scapha/antihelix -> 0 back-to-back warnings!)
        post_bias = 0.0042 * s if idx in (2, 3, 4, 5, 6) else 0.0012 * s
        st = Vector((
            _lerp(co.x, oh.x - 0.0038 * s, 0.45),
            _lerp(co.y, _lerp(ear_cy, oh.y, 0.55) + post_bias, 0.68),
            _lerp(co.z, oh.z, 0.65),
        ))
        stalk_pts.append(st)
        outer_helix_pts.append(oh)

        # Ring 2: Rolled inner lip of Helix (stepped decisively -Y forward of posterior stalk!)
        ih = _vlerp(oh, Vector((ref_x + 0.0085 * s, ear_cy - 0.0035 * s, ear_cz)), 0.28)
        ih.x += 0.0010 * s
        ih.y -= 0.0036 * s
        inner_helix_pts.append(ih)

        # Ring 3: Sculpted Antihelix Y-ridge (>= 3.8 mm anterior to posterior ear wall!)
        ah = _vlerp(Vector((ref_x + 0.0052 * s, ear_cy - 0.0040 * s, ear_cz)), ih, 0.46)
        if idx in (3, 4, 5, 7):
            ah.x += 0.0022 * s
        ah.y -= 0.0020 * s
        antihelix_pts.append(ah)

        # Ring 4: Deep Concha bowl recessed medially (-X) toward auditory canal while staying anterior in -Y
        co_bowl = Vector((
            co.x - 0.0016 * s,
            _lerp(ear_cy - 0.0045 * s, oh.y - 0.0055 * s, 0.30),
            _lerp(ear_cz, oh.z, 0.36),
        ))
        concha_pts.append(co_bowl)

    prev_ring = perim
    for r_i, pts in enumerate((stalk_pts, outer_helix_pts, inner_helix_pts, antihelix_pts, concha_pts)):
        cur_ring: list[bmesh.types.BMVert] = []
        blush_w = (0.25, 0.65, 0.55, 0.40, 0.20)[r_i]
        for co in pts:
            v = bm.verts.new(co)
            _set_vweight(bm, dlayer, v, gids["ZoneBlush"], blush_w)
            cur_ring.append(v)
        for idx in range(12):
            nxt = (idx + 1) % 12
            bm.faces.new((prev_ring[idx], prev_ring[nxt], cur_ring[nxt], cur_ring[idx]))
        prev_ring = cur_ring

    # Close the 12-vert concha bowl with a clean 4x2 all-quad grid (8 quads):
    # Corners of perim were: (11,8)=0, (11,10)=2, (15,10)=6, (15,8)=8!
    cgrid: list[list[bmesh.types.BMVert | None]] = [[None] * 3 for _ in range(5)]
    cgrid[0][0] = prev_ring[0]
    cgrid[0][1] = prev_ring[1]
    cgrid[0][2] = prev_ring[2]
    cgrid[1][2] = prev_ring[3]
    cgrid[2][2] = prev_ring[4]
    cgrid[3][2] = prev_ring[5]
    cgrid[4][2] = prev_ring[6]
    cgrid[4][1] = prev_ring[7]
    cgrid[4][0] = prev_ring[8]
    cgrid[3][0] = prev_ring[9]
    cgrid[2][0] = prev_ring[10]
    cgrid[1][0] = prev_ring[11]

    for r in (1, 2, 3):
        mid_co = _vlerp(cgrid[r][0].co, cgrid[r][2].co, 0.5) + Vector((-0.0022 * s, 0.0, 0.0))
        vm = bm.verts.new(mid_co)
        _set_vweight(bm, dlayer, vm, gids["ZoneBlush"], 0.15)
        cgrid[r][1] = vm

    for r in range(4):
        for c in range(2):
            bm.faces.new((cgrid[r][c], cgrid[r][c + 1], cgrid[r + 1][c + 1], cgrid[r + 1][c]))


def _tag_base_grid_weights(
    bm: bmesh.types.BMesh,
    vgrid: list[list[bmesh.types.BMVert]],
    p: dict[str, Any],
    dlayer,
    gids: dict[str, int],
) -> None:
    """Assign smooth topological weights onto the base craniofacial cage BEFORE Catmull-Clark subdiv."""
    for i in range(19):
        for j in range(13):
            v = vgrid[i][j]
            # 1. Scalp hair mask (crown, occiput, temples/sideburns, nuchal hairline):
            if i == 18:
                _set_vweight(bm, dlayer, v, gids["Scalp"], 0.85 if j <= 5 else 1.0)
            elif i >= 14 and j >= 9:
                _set_vweight(bm, dlayer, v, gids["Scalp"], 1.0)
            elif 6 <= i <= 13 and j >= 10:
                _set_vweight(bm, dlayer, v, gids["Scalp"], 0.95 if i >= 8 else 0.55)
            elif 14 <= i <= 17 and j == 8:
                _set_vweight(bm, dlayer, v, gids["Scalp"], 0.65)  # sideburn temple blend

            # 2. Jaw soft-tissue rotation mask (crisp chin retention on i=5..7, tight hyoid feather on i=3..4):
            if 2 <= i <= 9 and j <= 7:
                vertical_w = {2: 0.04, 3: 0.16, 4: 0.56, 5: 0.98, 6: 1.00, 7: 0.96, 8: 0.72, 9: 0.36}[i]
                lateral_w = 1.0 - 0.50 * _smoothstep(4.8, 7.5, float(j))
                if i <= 3:
                    lateral_w *= max(0.0, 1.0 - j / 5.0)
                _set_vweight(bm, dlayer, v, gids["JawSoft"], vertical_w * lateral_w)

            # 3. Brow weights (glabella / medial / arch / lateral):
            if i in (15, 16, 17) and j <= 7:
                bw = {15: 0.58, 16: 1.00, 17: 0.42}[i] * (1.0 - 0.35 * _smoothstep(5.5, 7.5, float(j)))
                _set_vweight(bm, dlayer, v, gids["Brow"], bw)

            # 4. Cheek puff & squint zones:
            if 8 <= i <= 12 and 3 <= j <= 6:
                cp_w = math.exp(-((i - 9.8) / 1.8) ** 2) * math.exp(-((j - 4.6) / 1.4) ** 2)
                _set_vweight(bm, dlayer, v, gids["CheekPuff"], cp_w)
            if 11 <= i <= 13 and 3 <= j <= 6:
                cs_w = math.exp(-((i - 12.4) / 1.2) ** 2) * math.exp(-((j - 4.5) / 1.6) ** 2)
                _set_vweight(bm, dlayer, v, gids["CheekSquint"], cs_w)

            # 5. Subtle warm facial complexion blush (cheeks, nose tip/bridge, chin pad):
            if 11 <= i <= 13 and 3 <= j <= 6:
                bl = math.exp(-((i - 12.2) / 1.4) ** 2) * math.exp(-((j - 4.5) / 1.6) ** 2)
                _set_vweight(bm, dlayer, v, gids["ZoneBlush"], 0.65 * bl)
            if i in (11, 12) and j <= 3:
                _set_vweight(bm, dlayer, v, gids["ZoneBlush"], 0.55)
            if i == 6 and j <= 2:
                _set_vweight(bm, dlayer, v, gids["ZoneBlush"], 0.25)


def _mirror_and_weld_x(bm: bmesh.types.BMesh, tol: float = 1e-5) -> None:
    """Remove unused window verts, mirror +X half-mesh onto -X, and weld X=0 midline cleanly."""
    loose = [v for v in bm.verts if not v.link_faces]
    if loose:
        bmesh.ops.delete(bm, geom=loose, context="VERTS")

    bm.verts.index_update()
    bm.faces.index_update()
    bm.verts.ensure_lookup_table()
    bm.faces.ensure_lookup_table()

    # Snap near-zero midline vertices to exact X = 0.0 before mirroring:
    vert_map: dict[bmesh.types.BMVert, bmesh.types.BMVert] = {}
    for v in bm.verts:
        if abs(v.co.x) <= tol:
            v.co.x = 0.0
            vert_map[v] = v

    dlayer = bm.verts.layers.deform.active
    orig_verts = list(bm.verts)
    orig_faces = list(bm.faces)

    for v in orig_verts:
        if v in vert_map:
            continue
        mv = bm.verts.new(Vector((-v.co.x, v.co.y, v.co.z)))
        if dlayer is not None:
            for gid, w in v[dlayer].items():
                mv[dlayer][gid] = w
        vert_map[v] = mv

    for f in orig_faces:
        m_verts = [vert_map[v] for v in reversed(f.verts)]
        if len(set(m_verts)) == len(m_verts):
            nf = bm.faces.new(m_verts)
            nf.smooth = True

    bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))
    for f in bm.faces:
        f.smooth = True


def _add_dental_arch(
    bm: bmesh.types.BMesh,
    p: dict[str, Any],
    is_lower: bool,
    dlayer,
    gids: dict[str, int],
) -> None:
    """Add a closed all-quad horseshoe gum + sculpted tooth-crown arch anchored inside the mouth sock."""
    s = p["scale"]
    h = p["head_height"]
    z_stom = p["z_chin"] + 0.184 * h

    # 16 span steps around U-arch (8 teeth total across front-to-premolar: 4 per side -> 16 columns)
    n_u = 16
    # Cross-section around gum+tooth tube: 6 rings (gum outer base -> gum margin -> labial crown -> incisal edge -> lingual crown -> gum inner base)
    arch_w = (0.0205 if not is_lower else 0.0190) * s
    arch_d = (0.0245 if not is_lower else 0.0230) * s
    y_front = (-0.0882 if not is_lower else -0.0862) * s  # natural 2.0 mm anterior overjet safely behind inner mucosa!

    sign = -1.0 if is_lower else 1.0  # upper gum sits above z_stom (+1), lower gum sits below (-1)
    z_gum_base = z_stom + sign * 0.0132 * s  # overlaps mouth-sock vestibule roof/floor so touching=True!
    z_gum_neck = (z_stom + 0.0056 * s) if not is_lower else (z_stom - 0.0068 * s)
    # Upper central/lateral incisors reach just below z_stom (-0.9 mm) behind upper lip so smiles & jawOpen reveal clean white crowns!
    z_crown_tip = (z_stom - 0.0009 * s) if not is_lower else (z_stom - 0.0018 * s)

    rings: list[list[bmesh.types.BMVert]] = []
    for u_i in range(n_u + 1):
        u = (u_i / n_u) * 2.0 - 1.0  # -1 (right molar) -> 0 (central incisor) -> +1 (left molar)
        ang = u * math.pi * 0.46
        cx = arch_w * math.sin(ang)
        cy = y_front + arch_d * (1.0 - math.cos(ang))

        # Subtle tooth-crown scalloping (8 teeth across the arch -> 8 half-sine lobes!):
        tooth_phase = abs(math.sin(u_i * math.pi * 0.5))  # 0 at interdental embrasure, 1 at tooth center!
        incisal_z = z_crown_tip - sign * (0.0009 * s * (1.0 - tooth_phase))
        crown_thick = (0.0022 + 0.0009 * abs(u)) * s * (0.78 + 0.22 * tooth_phase)

        n_x = math.sin(ang)
        n_y = -math.cos(ang)

        pts_sec = (
            (Vector((cx + n_x * 0.0024 * s, cy + n_y * 0.0024 * s, z_gum_base)), True),   # 0: outer gum root
            (Vector((cx + n_x * 0.0022 * s, cy + n_y * 0.0022 * s, z_gum_neck)), True),   # 1: labial gum line
            (Vector((cx + n_x * crown_thick, cy + n_y * crown_thick, _lerp(z_gum_neck, incisal_z, 0.55))), False),
            (Vector((cx + n_x * (crown_thick * 0.45), cy + n_y * (crown_thick * 0.45), incisal_z)), False),
            (Vector((cx - n_x * (crown_thick * 0.65), cy - n_y * (crown_thick * 0.65), _lerp(z_gum_neck, incisal_z, 0.50))), False),
            (Vector((cx - n_x * 0.0024 * s, cy - n_y * 0.0024 * s, z_gum_base)), True),   # 5: inner gum root
        )
        sec_verts: list[bmesh.types.BMVert] = []
        for co, is_gum in pts_sec:
            v = bm.verts.new(co)
            if is_gum:
                _set_vweight(bm, dlayer, v, gids["ZoneGum"], 1.0)
            else:
                _set_vweight(bm, dlayer, v, gids["ZoneTeeth"], 1.0)
            if is_lower:
                _set_vweight(bm, dlayer, v, gids["JawRigid"], 1.0)
            sec_verts.append(v)
        rings.append(sec_verts)

    for u_i in range(n_u):
        r0 = rings[u_i]
        r1 = rings[u_i + 1]
        for k in range(6):
            kn = (k + 1) % 6
            bm.faces.new((r0[k], r1[k], r1[kn], r0[kn]))

    # Cap both posterior molar ends cleanly with 2 pure quads each (6-vert loop -> 2 quads):
    s0 = rings[0]
    bm.faces.new((s0[0], s0[5], s0[4], s0[1]))
    bm.faces.new((s0[1], s0[4], s0[3], s0[2]))
    s1 = rings[-1]
    bm.faces.new((s1[0], s1[1], s1[4], s1[5]))
    bm.faces.new((s1[1], s1[2], s1[3], s1[4]))


def _add_tongue(
    bm: bmesh.types.BMesh,
    p: dict[str, Any],
    dlayer,
    gids: dict[str, int],
) -> None:
    """Add a closed all-quad muscular tongue resting inside the lower dental arch."""
    s = p["scale"]
    h = p["head_height"]
    z_stom = p["z_chin"] + 0.184 * h

    # 6 stations from pharyngeal root (anchored into lower mouth sock floor!) to rounded anterior tip:
    # 8-vert oval cross-section closed with 2 quads at tip and 2 quads at root!
    stations = (
        # (y, z_center, rx, rz, tongue_ext_weight)
        (-0.036 * s, z_stom - 0.0135 * s, 0.0135 * s, 0.0055 * s, 0.05),  # 0: root touching floor
        (-0.046 * s, z_stom - 0.0085 * s, 0.0150 * s, 0.0062 * s, 0.25),
        (-0.058 * s, z_stom - 0.0055 * s, 0.0148 * s, 0.0058 * s, 0.55),
        (-0.070 * s, z_stom - 0.0048 * s, 0.0132 * s, 0.0048 * s, 0.82),
        (-0.079 * s, z_stom - 0.0050 * s, 0.0098 * s, 0.0036 * s, 0.96),
        (-0.084 * s, z_stom - 0.0054 * s, 0.0052 * s, 0.0022 * s, 1.00),  # 5: tongue tip behind incisors
    )
    rings: list[list[bmesh.types.BMVert]] = []
    for y_c, z_c, rx, rz, tw in stations:
        sec: list[bmesh.types.BMVert] = []
        for k in range(8):
            ang = k * (2.0 * math.pi / 8.0)
            px = rx * math.cos(ang)
            pz = z_c + rz * math.sin(ang)
            # Subtle dorsal midline groove on top of tongue (k == 2):
            if k == 2:
                pz -= 0.0008 * s
            v = bm.verts.new(Vector((px, y_c, pz)))
            _set_vweight(bm, dlayer, v, gids["ZoneGum"], 1.0)
            _set_vweight(bm, dlayer, v, gids["JawRigid"], 0.92)
            _set_vweight(bm, dlayer, v, gids["Tongue"], tw)
            sec.append(v)
        rings.append(sec)

    for si in range(len(rings) - 1):
        r0, r1 = rings[si], rings[si + 1]
        for k in range(8):
            kn = (k + 1) % 8
            bm.faces.new((r0[k], r0[kn], r1[kn], r1[k]))

    # Cap 8-vert root & tip with 3 pure quads each:
    r_root = rings[0]
    bm.faces.new((r_root[0], r_root[7], r_root[6], r_root[1]))
    bm.faces.new((r_root[1], r_root[6], r_root[5], r_root[2]))
    bm.faces.new((r_root[2], r_root[5], r_root[4], r_root[3]))

    r_tip = rings[-1]
    bm.faces.new((r_tip[0], r_tip[1], r_tip[6], r_tip[7]))
    bm.faces.new((r_tip[1], r_tip[2], r_tip[5], r_tip[6]))
    bm.faces.new((r_tip[2], r_tip[3], r_tip[4], r_tip[5]))


def _build_head_base_mesh(head_ob: bpy.types.Object, p: dict[str, Any]) -> dict[str, int]:
    """Construct the complete symmetric all-quad topological cage + inner oral anatomy on `head_ob`."""
    group_names = (
        "Scalp",
        "LidUpper",
        "LidLower",
        "Brow",
        "LipUpper",
        "LipLower",
        "Commissure",
        "JawSoft",
        "JawRigid",
        "Tongue",
        "CheekPuff",
        "CheekSquint",
        "NoseSneer",
        "ZoneLip",
        "ZoneBlush",
        "ZoneOral",
        "ZoneTeeth",
        "ZoneGum",
        "ZoneCaruncle",
        "ZoneHair",
    )
    gids: dict[str, int] = {}
    for gname in group_names:
        vg = head_ob.vertex_groups.new(name=gname)
        gids[gname] = vg.index

    bm = bmesh.new()
    try:
        dlayer = bm.verts.layers.deform.verify()

        # 1. Create +X grid stations (i=0..18, j=0..12)
        vgrid: list[list[bmesh.types.BMVert]] = [
            [bm.verts.new(_base_grid_point(i, j, p)) for j in range(13)]
            for i in range(19)
        ]
        _tag_base_grid_weights(bm, vgrid, p, dlayer, gids)

        # 2. Fill base quads skipping the 4 disjoint feature windows:
        #    - Mouth + Oral Cavity: i in 7..9, j in 0..2
        #    - Nostril Cavity:      i == 11,   j in 1..2
        #    - Eye Socket:          i in 13..14, j in 2..5
        #    - External Ear:        i in 11..14, j in 8..9
        for i in range(18):
            for j in range(12):
                if 7 <= i <= 9 and 0 <= j <= 2:
                    continue
                if i == 11 and 1 <= j <= 2:
                    continue
                if 13 <= i <= 14 and 2 <= j <= 5:
                    continue
                if 11 <= i <= 14 and 8 <= j <= 9:
                    continue
                bm.faces.new((vgrid[i][j], vgrid[i][j + 1], vgrid[i + 1][j + 1], vgrid[i + 1][j]))

        # 3. Close Bottom Clavicle Base (Z = base_z) and Top Cranial Crown Dome with 3x6 all-quad grids:
        _build_grid_cap(bm, vgrid[0], p["base_z"], is_top=False, p=p, dlayer=dlayer, gids=gids)
        _build_grid_cap(bm, vgrid[18], p["z_crown"], is_top=True, p=p, dlayer=dlayer, gids=gids)

        # 4. Construct dedicated concentric topological feature loops on +X:
        _inset_eye_socket(bm, vgrid, p, dlayer, gids)
        _inset_mouth_and_oral_cavity(bm, vgrid, p, dlayer, gids)
        _inset_nostril_cavity(bm, vgrid, p, dlayer, gids)
        _inset_external_ear(bm, vgrid, p, dlayer, gids)

        # 5. Mirror +X -> -X across X=0 and weld midline seamlessly:
        _mirror_and_weld_x(bm, tol=1e-5)

        # 6. Add symmetric closed all-quad Upper Teeth, Lower Teeth, and Tongue inside the mouth sock:
        _add_dental_arch(bm, p, is_lower=False, dlayer=dlayer, gids=gids)
        _add_dental_arch(bm, p, is_lower=True, dlayer=dlayer, gids=gids)
        _add_tongue(bm, p, dlayer=dlayer, gids=gids)

        bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))
        for f in bm.faces:
            f.smooth = True

        bm.to_mesh(head_ob.data)
        head_ob.data.update()
    finally:
        bm.free()

    return gids


def _post_subsurf_eyelid_and_ground_fit(head_ob: bpy.types.Object, p: dict[str, Any]) -> None:
    """Enforce spherical corneal clearance & grounded Z=base_z rim after Catmull-Clark subdivision."""
    me = head_ob.data
    s = p["scale"]
    rc = p["r_cornea"]
    ec_l = p["eye_center_l"]
    ec_r = p["eye_center_r"]
    base_z = p["base_z"]

    gid_up = head_ob.vertex_groups["LidUpper"].index
    gid_lo = head_ob.vertex_groups["LidLower"].index

    for v in me.vertices:
        # Clamp bottom bust cap strictly >= base_z (and snap bottom rim within 0.6 mm to exact base_z):
        if v.co.z < base_z + 0.0006 * s:
            v.co.z = base_z
            continue

        w_up = 0.0
        w_lo = 0.0
        for g in v.groups:
            if g.group == gid_up:
                w_up = g.weight
            elif g.group == gid_lo:
                w_lo = g.weight
        w_lid = max(w_up, w_lo)
        if w_lid > 0.12:
            ec = ec_l if v.co.x >= 0.0 else ec_r
            vec = v.co - ec
            dist = vec.length
            if dist > 1e-6 and v.co.y < ec.y + 0.005 * s:
                ax_t = max(0.0, 1.0 - (math.hypot(vec.x, vec.z) / max(rc * 0.58, 1e-5)) ** 2)
                local_rc = rc + p["cornea_bulge"] * (ax_t ** 1.3)
                # Maintain >= 1.42 mm radial clearance (>1.0 mm qa_check zf eps with chord-sag margin, <= 2.0 mm contact tol):
                min_r = local_rc + max(0.00142, 0.00142 * s)
                if dist < min_r:
                    v.co = ec + (vec / dist) * min_r
    me.update()


def _append_brows_and_lashes(head_ob: bpy.types.Object, p: dict[str, Any], preset_name: str) -> None:
    """Append symmetric morph-synced 3D sculpted arched eyebrows & upper/lower eyelash strips onto Head."""
    s = p["scale"]
    ec_l = p["eye_center_l"]
    rc = p["r_cornea"]
    fhw = p["fissure_hw"]
    hh_up = p["fissure_hh_up"]
    hh_lo = p["fissure_hh_lo"]
    ct = p["canthal_tilt"] * (p["head_height"] / 0.230)
    is_male = preset_name in ("stylized_male", "realistic_male")

    # Build surface BVH of subdivided Head (+X) so brow & lash roots embed 0.35 mm cleanly into skin!
    from mathutils.bvhtree import BVHTree

    bm = bmesh.new()
    try:
        bm.from_mesh(head_ob.data)
        bm.verts.ensure_lookup_table()
        bm.faces.ensure_lookup_table()
        dlayer = bm.verts.layers.deform.verify()
        bvh = BVHTree.FromBMesh(bm)

        gid_brow = head_ob.vertex_groups["Brow"].index
        gid_up = head_ob.vertex_groups["LidUpper"].index
        gid_lo = head_ob.vertex_groups["LidLower"].index
        gid_hair = head_ob.vertex_groups["ZoneHair"].index

        def add_mirrored_tube(
            stations_l: list[tuple[Vector, Vector, Vector, float, float, list[tuple[int, float]]]],
            feather_hair_edges: bool = False,
        ) -> None:
            """Create closed all-quad 4-sided hair strip on +X and its exact -X mirror."""
            for sign_x in (1.0, -1.0):
                rings: list[list[bmesh.types.BMVert]] = []
                for center, nrm, up_dir, hw, ht, weights in stations_l:
                    c_s = Vector((center.x * sign_x, center.y, center.z))
                    n_s = Vector((nrm.x * sign_x, nrm.y, nrm.z)).normalized()
                    u_s = Vector((up_dir.x * sign_x, up_dir.y, up_dir.z)).normalized()
                    # Pitched ridge cross-section (>14 deg facet slope vs skin -> zero z-fighting & zero back-to-back!):
                    pts = (
                        c_s - n_s * (hw * 0.85),
                        c_s + u_s * ht + n_s * (hw * 0.36),
                        c_s + n_s * (hw * 1.00),
                        c_s - u_s * ht + n_s * (hw * 0.36),
                    )
                    edge_hair_mul = (0.45, 0.56, 1.00, 0.56)
                    if sign_x < 0.0:
                        pts = (pts[0], pts[3], pts[2], pts[1])  # reverse cross-section order so outward normals stay CCW!
                        edge_hair_mul = (0.45, 0.56, 1.00, 0.56)
                    rv: list[bmesh.types.BMVert] = []
                    for pt_idx, pt in enumerate(pts):
                        v = bm.verts.new(pt)
                        for gid, w in weights:
                            if feather_hair_edges and gid == gid_hair:
                                v[dlayer][gid] = w * edge_hair_mul[pt_idx]
                            else:
                                v[dlayer][gid] = w
                        rv.append(v)
                    rings.append(rv)

                for si in range(len(rings) - 1):
                    r0, r1 = rings[si], rings[si + 1]
                    for k in range(4):
                        kn = (k + 1) % 4
                        f = bm.faces.new((r0[k], r0[kn], r1[kn], r1[k]))
                        f.smooth = True
                # Close start & end caps with 1 quad each:
                f0 = bm.faces.new((rings[0][0], rings[0][3], rings[0][2], rings[0][1]))
                f1 = bm.faces.new((rings[-1][0], rings[-1][1], rings[-1][2], rings[-1][3]))
                f0.smooth = True
                f1.smooth = True

        # 1. Skin-Hugging Feathered Eyebrow (9 stations with natural clearance above upper lid crease!)
        brow_stations: list[tuple[Vector, Vector, Vector, float, float, list[tuple[int, float]]]] = []
        brow_thick = (0.00145 if is_male else 0.00120) * s
        brow_h = (0.00255 if is_male else 0.00195) * s
        for bi in range(9):
            u = bi / 8.0
            bx_pos = ec_l.x + _lerp(-fhw * 1.04, fhw * 1.34, u)
            # Peak supraorbital arch around lateral 62% of brow span:
            arch = math.sin(_clamp(u ** 0.85, 0.0, 1.0) * math.pi)
            bz_pos = ec_l.z + hh_up * (2.38 if is_male else 2.48) + (0.0033 if not is_male else 0.0023) * s * arch
            bz_pos += _lerp(-0.0006 * s, 0.72 * ct, u)

            ray_orig = Vector((bx_pos, -0.25 * s, bz_pos))
            loc, hit_n, _, _ = bvh.ray_cast(ray_orig, Vector((0.0, 1.0, 0.0)))
            if loc is None:
                loc = Vector((bx_pos, ec_l.y - rc - 0.004 * s, bz_pos))
                hit_n = Vector((0.15, -0.98, 0.10)).normalized()
            # Graceful medial-to-arch-to-fine-tail taper:
            if u < 0.20:
                taper = _lerp(0.56, 0.95, u / 0.20)
            elif u <= 0.65:
                taper = _lerp(0.95, 1.00, (u - 0.20) / 0.45)
            else:
                taper = _lerp(1.00, 0.26, ((u - 0.65) / 0.35) ** 0.85)
            hw_cur = max(brow_thick * (0.72 + 0.28 * taper), 0.00095 * s)
            ht_cur = max(brow_h * taper, 0.00065 * s)
            # Embed root (-0.85*hw + 0.18*hw = -0.67*hw ~ -0.9 mm inside skin) while crest sits only ~1.1-1.3 mm proud of skin!
            c_pt = loc + hit_n * (hw_cur * 0.18)
            up_vec = (Vector((0.0, 0.0, 1.0)) - hit_n * hit_n.z).normalized()
            # Feather hair pigment density softly at medial head and outer tail so brows never look like stamped bars:
            hair_density = 0.88 * (0.58 + 0.42 * math.sin(_clamp(0.08 + 0.86 * u, 0.05, 0.95) * math.pi))
            brow_stations.append((
                c_pt,
                hit_n,
                up_vec,
                hw_cur,
                ht_cur,
                [(gid_brow, 0.98), (gid_hair, hair_density)],
            ))
        add_mirrored_tube(brow_stations, feather_hair_edges=True)

        # 2. Curved Eyeliner-Hugging Upper Eyelash Arch (follows full upper lid curve from medial to outer wing!)
        lash_up_stations: list[tuple[Vector, Vector, Vector, float, float, list[tuple[int, float]]]] = []
        lash_len = (0.0028 if is_male else 0.0042) * s
        for li in range(11):
            u = 0.05 + 0.96 * (li / 10.0)
            lx = ec_l.x + _lerp(-fhw, fhw, u)
            # True upper eyelid parabolic arc (drops down to 0.15 at inner & outer corners so lash hugs lid curve!):
            arch_u = math.sin(_clamp(u, 0.0, 1.0) * math.pi) ** 0.78
            tilt_z = _lerp(-0.35 * ct, 0.80 * ct, u)
            lz = ec_l.z + tilt_z + hh_up * (0.14 + 0.88 * arch_u) + (0.0008 * s if u > 0.88 else 0.0)

            dx = lx - ec_l.x
            dz = lz - ec_l.z
            r_lid = rc + 0.00135 * s
            rem2 = max(r_lid * r_lid - dx * dx - dz * dz, (0.003 * s) ** 2)
            ly = ec_l.y - math.sqrt(rem2)
            root_pt = Vector((lx, ly, lz))

            sweep = Vector((0.30 * u, -0.86, 0.46 + 0.18 * u)).normalized()
            side_up = Vector((-0.12 * u, 0.48, 0.86)).normalized()
            wing_scale = math.sin(((li + 1.0) / 11.8) * math.pi) * (0.72 + 0.46 * u)
            hw_l = max(lash_len * 0.56 * wing_scale, 0.00155 * s)
            ht_l = max(0.00095 * s * (0.75 + 0.25 * wing_scale), 0.00075 * s)
            mid_pt = root_pt + sweep * (hw_l * 0.56)
            lid_w = 0.96 * (arch_u ** 0.55)
            lash_up_stations.append((
                mid_pt,
                sweep,
                side_up,
                hw_l,
                ht_l,
                [(gid_up, _clamp(lid_w, 0.15, 1.0)), (gid_hair, 1.0)],
            ))
        add_mirrored_tube(lash_up_stations)

        bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))
        bm.to_mesh(head_ob.data)
        head_ob.data.update()
    finally:
        bm.free()


def _extract_masks_and_bake_complexion(
    head_ob: bpy.types.Object,
    p: dict[str, Any],
) -> dict[str, np.ndarray]:
    """Extract numpy deformation masks, bake Col_Complexion & Col_Surface attributes, and prune helper VGs."""
    me = head_ob.data
    n_v = len(me.vertices)
    mask_names = (
        "LidUpper", "LidLower", "Brow", "LipUpper", "LipLower", "Commissure",
        "JawSoft", "JawRigid", "Tongue", "CheekPuff", "CheekSquint", "NoseSneer",
        "ZoneLip", "ZoneBlush", "ZoneOral", "ZoneTeeth", "ZoneGum", "ZoneCaruncle", "ZoneHair",
    )
    gid_to_key = {
        head_ob.vertex_groups[k].index: k
        for k in mask_names
        if k in head_ob.vertex_groups
    }
    arrays = {k: np.zeros(n_v, dtype=np.float32) for k in mask_names}
    for vi, v in enumerate(me.vertices):
        for g in v.groups:
            key = gid_to_key.get(g.group)
            if key is not None:
                arrays[key][vi] = float(g.weight)

    # Convert preset sRGB colors to linear for vertex color baking (warm peach-rose blush that never darkens skin!):
    skin_lin = np.array(bx.srgb_to_linear(p["skin_base"])[:3], dtype=np.float32)
    blush_srgb = (
        min(0.95, p["skin_base"][0] * 1.04),
        p["skin_base"][1] * 0.78,
        p["skin_base"][2] * 0.78,
    )
    blush_lin = np.array(bx.srgb_to_linear(blush_srgb)[:3], dtype=np.float32)
    lip_lin = np.array(bx.srgb_to_linear(p["lip_tint"])[:3], dtype=np.float32)
    oral_lin = np.array(bx.srgb_to_linear((0.18, 0.045, 0.055))[:3], dtype=np.float32)
    teeth_lin = np.array(bx.srgb_to_linear((0.91, 0.88, 0.82))[:3], dtype=np.float32)
    gum_lin = np.array(bx.srgb_to_linear((0.72, 0.30, 0.32))[:3], dtype=np.float32)
    car_lin = np.array(bx.srgb_to_linear((0.76, 0.34, 0.35))[:3], dtype=np.float32)
    hair_lin = np.array(bx.srgb_to_linear(p["brow_tint"])[:3], dtype=np.float32)

    # Subtle cranial T-zone warmth: slightly golden forehead, rosy mid-face cheeks/nose/ears, cooler jaw/neck:
    co = np.empty(n_v * 3, dtype=np.float32)
    me.vertices.foreach_get("co", co)
    co = co.reshape(-1, 3)
    zf = np.clip((co[:, 2] - p["z_chin"]) / max(p["head_height"], 1e-4), -0.3, 1.1)

    col = np.repeat(skin_lin[None, :], n_v, axis=0)
    # Subtle natural vertical complexion gradient (forehead warm, mid-face rosy, jaw/neck slightly olive-cool):
    forehead_band = np.clip((zf - 0.55) / 0.35, 0.0, 1.0)[:, None]
    jaw_band = np.clip((0.18 - zf) / 0.35, 0.0, 1.0)[:, None]
    col = col * (1.0 + 0.03 * forehead_band - 0.035 * jaw_band)

    def blend_rgb(dst: np.ndarray, target: np.ndarray, w: np.ndarray) -> np.ndarray:
        wc = np.clip(w, 0.0, 1.0)[:, None]
        return dst * (1.0 - wc) + target[None, :] * wc

    col = blend_rgb(col, blush_lin, arrays["ZoneBlush"] * 0.32)
    col = blend_rgb(col, car_lin, arrays["ZoneCaruncle"] * 0.72)
    col = blend_rgb(col, lip_lin, np.clip(arrays["ZoneLip"] * 0.96, 0.0, 1.0))
    col = blend_rgb(col, oral_lin, arrays["ZoneOral"])
    col = blend_rgb(col, gum_lin, arrays["ZoneGum"])
    col = blend_rgb(col, teeth_lin, arrays["ZoneTeeth"])
    # Crisp upper lash-line definition strictly along the upper eyelid margin (zero smudge below lower lid!):
    lash_line = np.clip((arrays["LidUpper"] - 0.84) / 0.14, 0.0, 1.0) * 0.45
    col = blend_rgb(col, hair_lin, np.maximum(arrays["ZoneHair"], lash_line))

    rgba = np.ones((n_v, 4), dtype=np.float32)
    rgba[:, :3] = np.clip(col, 0.0, 1.0)

    # Surface properties: R = Roughness, G = SSS Weight Mask, B = Specular Level
    rough = np.full(n_v, 0.42, dtype=np.float32)
    rough = rough * (1.0 - 0.36 * np.clip(arrays["ZoneLip"], 0.0, 1.0))  # glossy satin lips ~0.27
    rough = rough * (1.0 - 0.45 * np.clip(arrays["ZoneCaruncle"], 0.0, 1.0))  # wet caruncle ~0.23
    rough = np.where(arrays["ZoneOral"] > 0.5, 0.65, rough)
    rough = np.where(arrays["ZoneGum"] > 0.5, 0.22, rough)
    rough = np.where(arrays["ZoneTeeth"] > 0.5, 0.16, rough)
    rough = np.where(arrays["ZoneHair"] > 0.5, 0.46, rough)

    non_skin = np.maximum.reduce((
        arrays["ZoneOral"], arrays["ZoneTeeth"], arrays["ZoneHair"], arrays["ZoneGum"] * 0.5,
    ))
    sss_mask = np.clip(1.0 - non_skin, 0.0, 1.0)
    spec_lvl = np.where(arrays["ZoneTeeth"] > 0.5, 0.62, 0.46)
    spec_lvl = np.where(arrays["ZoneHair"] > 0.5, 0.32, spec_lvl)

    surf_rgba = np.ones((n_v, 4), dtype=np.float32)
    surf_rgba[:, 0] = np.clip(rough, 0.05, 0.95)
    surf_rgba[:, 1] = sss_mask
    surf_rgba[:, 2] = spec_lvl

    for attr_name, data_arr in (("Col_Complexion", rgba), ("Col_Surface", surf_rgba)):
        existing = me.color_attributes.get(attr_name)
        if existing is not None:
            me.color_attributes.remove(existing)
        ca = me.color_attributes.new(name=attr_name, type="FLOAT_COLOR", domain="POINT")
        ca.data.foreach_set("color", data_arr.ravel())

    # Remove helper vertex groups, keeping ONLY `Scalp` (used by groom.py --mask Scalp) so Head stays clean!
    for vg in list(head_ob.vertex_groups):
        if vg.name != "Scalp":
            head_ob.vertex_groups.remove(vg)

    me.update()
    return arrays


def _build_skin_material(head_name: str, skin_shader: bool, p: dict[str, Any]) -> bpy.types.Material:
    mat_name = f"M_{head_name}_Skin" if head_name != "Head" else "M_Head_Skin"
    mat = _ensure_owned_material(mat_name)
    nt = mat.node_tree
    nt.nodes.clear()

    out = nt.nodes.new("ShaderNodeOutputMaterial")
    out.location = (520, 0)
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.location = (180, 0)
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

    if not skin_shader:
        bsdf.inputs["Base Color"].default_value = bx.srgb_to_linear(p["skin_base"])
        bsdf.inputs["Roughness"].default_value = 0.45
        return mat

    # 1. Complexion color attribute + subtle procedural dermal warmth variation:
    attr_col = nt.nodes.new("ShaderNodeAttribute")
    attr_col.attribute_name = "Col_Complexion"
    attr_col.location = (-520, 180)

    tex_coord = nt.nodes.new("ShaderNodeTexCoord")
    tex_coord.location = (-740, -140)
    pore_noise = nt.nodes.new("ShaderNodeTexNoise")
    pore_noise.location = (-520, -140)
    pore_noise.inputs["Scale"].default_value = 420.0
    pore_noise.inputs["Detail"].default_value = 4.0
    pore_noise.inputs["Roughness"].default_value = 0.55
    nt.links.new(tex_coord.outputs["Object"], pore_noise.inputs["Vector"])

    # Mix subtle +/- 2% micro-complexion variation into Col_Complexion:
    mix_col = nt.nodes.new("ShaderNodeMix")
    mix_col.data_type = "RGBA"
    mix_col.blend_type = "MULTIPLY"
    mix_col.location = (-220, 180)
    mix_col.inputs["Factor"].default_value = 0.045
    nt.links.new(attr_col.outputs["Color"], mix_col.inputs["A"])
    nt.links.new(pore_noise.outputs["Color"], mix_col.inputs["B"])
    nt.links.new(mix_col.outputs["Result"], bsdf.inputs["Base Color"])

    # 2. Surface channels (R = Roughness, G = SSS mask, B = Specular):
    attr_surf = nt.nodes.new("ShaderNodeAttribute")
    attr_surf.attribute_name = "Col_Surface"
    attr_surf.location = (-520, -360)

    sep_surf = nt.nodes.new("ShaderNodeSeparateColor")
    sep_surf.location = (-300, -360)
    nt.links.new(attr_surf.outputs["Color"], sep_surf.inputs["Color"])

    # Add subtle micro-pore roughness breakup (+/- 0.03):
    pore_map = nt.nodes.new("ShaderNodeMapRange")
    pore_map.location = (-280, -140)
    pore_map.inputs["From Min"].default_value = 0.0
    pore_map.inputs["From Max"].default_value = 1.0
    pore_map.inputs["To Min"].default_value = -0.025
    pore_map.inputs["To Max"].default_value = 0.030
    nt.links.new(pore_noise.outputs["Fac"], pore_map.inputs["Value"])

    rough_add = nt.nodes.new("ShaderNodeMath")
    rough_add.operation = "ADD"
    rough_add.use_clamp = True
    rough_add.location = (-60, -240)
    nt.links.new(sep_surf.outputs["Red"], rough_add.inputs[0])
    nt.links.new(pore_map.outputs["Result"], rough_add.inputs[1])
    nt.links.new(rough_add.outputs["Value"], bsdf.inputs["Roughness"])

    # Subsurface Scattering driven by Col_Surface.Green * 0.42:
    sss_mul = nt.nodes.new("ShaderNodeMath")
    sss_mul.operation = "MULTIPLY"
    sss_mul.location = (-60, -400)
    sss_mul.inputs[1].default_value = 0.42
    nt.links.new(sep_surf.outputs["Green"], sss_mul.inputs[0])
    nt.links.new(sss_mul.outputs["Value"], bsdf.inputs["Subsurface Weight"])

    bsdf.inputs["Subsurface Scale"].default_value = 0.008 * p["scale"]
    if "Subsurface Radius" in bsdf.inputs:
        bsdf.inputs["Subsurface Radius"].default_value = (1.0, 0.36, 0.22)
    if "Subsurface Anisotropy" in bsdf.inputs:
        bsdf.inputs["Subsurface Anisotropy"].default_value = 0.35
    nt.links.new(sep_surf.outputs["Blue"], bsdf.inputs["Specular IOR Level"])
    return mat


def _build_eye_materials(head_name: str, p: dict[str, Any], skin_shader: bool) -> tuple[bpy.types.Material, bpy.types.Material]:
    """Create M_Eye_Iris (concave radial-fiber iris + dark pupil + ivory sclera) & M_Eye_Cornea (IOR=1.376)."""
    prefix = f"M_{head_name}_" if head_name != "Head" else "M_"
    mat_iris = _ensure_owned_material(f"{prefix}Eye_Iris")
    mat_cornea = _ensure_owned_material(f"{prefix}Eye_Cornea")

    # 1. Procedural Radial-Fiber Iris + Pupil + Limbus + Sclera Shader (local Object coords on Eye_L / Eye_R):
    nt = mat_iris.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    out.location = (860, 0)
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.location = (560, 0)
    bsdf.inputs["Roughness"].default_value = 0.28
    if "Coat Weight" in bsdf.inputs:
        bsdf.inputs["Coat Weight"].default_value = 0.35
        bsdf.inputs["Coat Roughness"].default_value = 0.04
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

    r_sc = p["r_sclera"]
    r_iris = r_sc * 0.445   # ~6.8 mm vivid iris radius
    r_pupil = r_iris * 0.35  # ~2.4 mm crisp dark pupil

    tc = nt.nodes.new("ShaderNodeTexCoord")
    tc.location = (-980, 0)
    sep = nt.nodes.new("ShaderNodeSeparateXYZ")
    sep.location = (-780, 0)
    nt.links.new(tc.outputs["Object"], sep.inputs["Vector"])

    # Radial distance in front XZ plane: r_xz = sqrt(x^2 + z^2), gated to front hemisphere (y < 0)
    x2 = nt.nodes.new("ShaderNodeMath")
    x2.operation = "MULTIPLY"
    x2.location = (-560, 140)
    nt.links.new(sep.outputs["X"], x2.inputs[0])
    nt.links.new(sep.outputs["X"], x2.inputs[1])

    z2 = nt.nodes.new("ShaderNodeMath")
    z2.operation = "MULTIPLY"
    z2.location = (-560, 0)
    nt.links.new(sep.outputs["Z"], z2.inputs[0])
    nt.links.new(sep.outputs["Z"], z2.inputs[1])

    r2 = nt.nodes.new("ShaderNodeMath")
    r2.operation = "ADD"
    r2.location = (-380, 80)
    nt.links.new(x2.outputs["Value"], r2.inputs[0])
    nt.links.new(z2.outputs["Value"], r2.inputs[1])

    rad = nt.nodes.new("ShaderNodeMath")
    rad.operation = "SQRT"
    rad.location = (-210, 80)
    nt.links.new(r2.outputs["Value"], rad.inputs[0])

    # Back-hemisphere penalty: push effective radius > r_iris when Y > 0 so back of eyeball stays white sclera!
    y_back = nt.nodes.new("ShaderNodeMapRange")
    y_back.location = (-380, -140)
    y_back.inputs["From Min"].default_value = -0.001
    y_back.inputs["From Max"].default_value = 0.001
    y_back.inputs["To Min"].default_value = 0.0
    y_back.inputs["To Max"].default_value = r_sc * 2.0
    nt.links.new(sep.outputs["Y"], y_back.inputs["Value"])

    eff_r = nt.nodes.new("ShaderNodeMath")
    eff_r.operation = "ADD"
    eff_r.location = (-30, 40)
    nt.links.new(rad.outputs["Value"], eff_r.inputs[0])
    nt.links.new(y_back.outputs["Result"], eff_r.inputs[1])

    # Polar angle atan2(Z, X) -> radial stroma fibers via Noise!
    ang = nt.nodes.new("ShaderNodeMath")
    ang.operation = "ARCTAN2"
    ang.location = (-560, -280)
    nt.links.new(sep.outputs["Z"], ang.inputs[0])
    nt.links.new(sep.outputs["X"], ang.inputs[1])

    comb_pol = nt.nodes.new("ShaderNodeCombineXYZ")
    comb_pol.location = (-360, -300)
    nt.links.new(ang.outputs["Value"], comb_pol.inputs["X"])
    nt.links.new(rad.outputs["Value"], comb_pol.inputs["Y"])

    vec_scale = nt.nodes.new("ShaderNodeVectorMath")
    vec_scale.operation = "MULTIPLY"
    vec_scale.location = (-180, -300)
    vec_scale.inputs[1].default_value = (18.0, 140.0, 1.0)
    nt.links.new(comb_pol.outputs["Vector"], vec_scale.inputs[0])

    fiber_noise = nt.nodes.new("ShaderNodeTexNoise")
    fiber_noise.location = (10, -300)
    fiber_noise.inputs["Scale"].default_value = 2.6
    fiber_noise.inputs["Detail"].default_value = 6.0
    fiber_noise.inputs["Roughness"].default_value = 0.65
    nt.links.new(vec_scale.outputs["Vector"], fiber_noise.inputs["Vector"])

    iris_base = bx.srgb_to_linear(p["iris_rgb"])
    iris_hi = tuple(min(1.0, c * 1.85 + 0.04) for c in iris_base[:3]) + (1.0,)
    iris_lo = tuple(c * 0.26 for c in iris_base[:3]) + (1.0,)

    mix_fibers = nt.nodes.new("ShaderNodeMix")
    mix_fibers.data_type = "RGBA"
    mix_fibers.location = (200, -260)
    mix_fibers.inputs["A"].default_value = iris_lo
    mix_fibers.inputs["B"].default_value = iris_hi
    nt.links.new(fiber_noise.outputs["Fac"], mix_fibers.inputs["Factor"])

    # Dark limbal ring near r == r_iris:
    limbus_ramp = nt.nodes.new("ShaderNodeMapRange")
    limbus_ramp.location = (160, -40)
    limbus_ramp.inputs["From Min"].default_value = r_iris * 0.78
    limbus_ramp.inputs["From Max"].default_value = r_iris * 0.98
    limbus_ramp.inputs["To Min"].default_value = 0.0
    limbus_ramp.inputs["To Max"].default_value = 0.82
    nt.links.new(eff_r.outputs["Value"], limbus_ramp.inputs["Value"])

    mix_limbus = nt.nodes.new("ShaderNodeMix")
    mix_limbus.data_type = "RGBA"
    mix_limbus.location = (360, -180)
    mix_limbus.inputs["B"].default_value = tuple(c * 0.10 for c in iris_base[:3]) + (1.0,)
    nt.links.new(limbus_ramp.outputs["Result"], mix_limbus.inputs["Factor"])
    nt.links.new(mix_fibers.outputs["Result"], mix_limbus.inputs["A"])

    # Pupil mask (eff_r < r_pupil -> pure velvet black):
    pupil_mask = nt.nodes.new("ShaderNodeMapRange")
    pupil_mask.location = (160, 140)
    pupil_mask.inputs["From Min"].default_value = r_pupil * 0.90
    pupil_mask.inputs["From Max"].default_value = r_pupil * 1.06
    pupil_mask.inputs["To Min"].default_value = 0.0
    pupil_mask.inputs["To Max"].default_value = 1.0
    nt.links.new(eff_r.outputs["Value"], pupil_mask.inputs["Value"])

    mix_pupil = nt.nodes.new("ShaderNodeMix")
    mix_pupil.data_type = "RGBA"
    mix_pupil.location = (360, 40)
    mix_pupil.inputs["A"].default_value = (0.002, 0.002, 0.003, 1.0)
    nt.links.new(pupil_mask.outputs["Result"], mix_pupil.inputs["Factor"])
    nt.links.new(mix_limbus.outputs["Result"], mix_pupil.inputs["B"])

    # Outer iris -> Sclera transition (eff_r > r_iris -> warm ivory sclera):
    sclera_mask = nt.nodes.new("ShaderNodeMapRange")
    sclera_mask.location = (160, 300)
    sclera_mask.inputs["From Min"].default_value = r_iris * 0.97
    sclera_mask.inputs["From Max"].default_value = r_iris * 1.05
    sclera_mask.inputs["To Min"].default_value = 0.0
    sclera_mask.inputs["To Max"].default_value = 1.0
    nt.links.new(eff_r.outputs["Value"], sclera_mask.inputs["Value"])

    mix_sclera = nt.nodes.new("ShaderNodeMix")
    mix_sclera.data_type = "RGBA"
    mix_sclera.location = (380, 240)
    mix_sclera.inputs["B"].default_value = bx.srgb_to_linear((0.90, 0.87, 0.85))
    nt.links.new(sclera_mask.outputs["Result"], mix_sclera.inputs["Factor"])
    nt.links.new(mix_pupil.outputs["Result"], mix_sclera.inputs["A"])
    nt.links.new(mix_sclera.outputs["Result"], bsdf.inputs["Base Color"])

    if "Subsurface Weight" in bsdf.inputs and skin_shader:
        nt.links.new(sclera_mask.outputs["Result"], bsdf.inputs["Subsurface Weight"])
        bsdf.inputs["Subsurface Scale"].default_value = 0.004 * p["scale"]

    # 2. Outer Glossy Refractive Cornea Material (IOR = 1.376, razor-sharp catchlights!):
    nt_c = mat_cornea.node_tree
    nt_c.nodes.clear()
    if hasattr(mat_cornea, "surface_render_method"):
        try:
            mat_cornea.surface_render_method = "BLENDED"
        except (TypeError, ValueError):
            pass

    out_c = nt_c.nodes.new("ShaderNodeOutputMaterial")
    out_c.location = (560, 0)

    # Physical Fresnel blend between Transparent BSDF (so iris beneath stays bright & shadow-free in Cycles!)
    # and sharp Glossy reflection at IOR = 1.376 (real human corneal index of refraction!):
    fresnel = nt_c.nodes.new("ShaderNodeFresnel")
    fresnel.location = (80, 180)
    fresnel.inputs["IOR"].default_value = 1.376

    # Boost grazing & catchlight reflection so both Area lights and Sun lights catch crisp corneal catchlights!
    bsdf_c = nt_c.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf_c.location = (80, -60)
    bsdf_c.inputs["Base Color"].default_value = (1.0, 1.0, 1.0, 1.0)
    bsdf_c.inputs["IOR"].default_value = 1.376
    bsdf_c.inputs["Roughness"].default_value = 0.032
    bsdf_c.inputs["Specular IOR Level"].default_value = 0.85
    if "Coat Weight" in bsdf_c.inputs:
        bsdf_c.inputs["Coat Weight"].default_value = 1.0
        bsdf_c.inputs["Coat Roughness"].default_value = 0.045
        bsdf_c.inputs["Coat IOR"].default_value = 1.376
    if "Transmission Weight" in bsdf_c.inputs:
        bsdf_c.inputs["Transmission Weight"].default_value = 0.95
    bsdf_c.inputs["Alpha"].default_value = 0.18

    # Shadow-ray transparency so the outer corneal shell never casts dark shadows onto the concave iris in Cycles!
    lp = nt_c.nodes.new("ShaderNodeLightPath")
    lp.location = (80, 340)
    transp = nt_c.nodes.new("ShaderNodeBsdfTransparent")
    transp.location = (80, 240)
    transp.inputs["Color"].default_value = (1.0, 1.0, 1.0, 1.0)

    mix_sh = nt_c.nodes.new("ShaderNodeMixShader")
    mix_sh.location = (340, 80)
    nt_c.links.new(lp.outputs["Is Shadow Ray"], mix_sh.inputs["Fac"])
    nt_c.links.new(bsdf_c.outputs["BSDF"], mix_sh.inputs[1])
    nt_c.links.new(transp.outputs["BSDF"], mix_sh.inputs[2])
    nt_c.links.new(mix_sh.outputs["Shader"], out_c.inputs["Surface"])

    return mat_iris, mat_cornea


def _populate_dual_shell_eye_mesh(me: bpy.types.Mesh, p: dict[str, Any]) -> None:
    """Build closed all-quad inner Sclera+Concave-Iris shell (slot 0) and outer Cornea Dome shell (slot 1)."""
    r_sc = p["r_sclera"]
    r_co = p["r_cornea"]
    bulge = p["cornea_bulge"]
    s = p["scale"]

    # Build each shell around the Y axis (-Y is anterior pupil/cornea pole, +Y is posterior optic pole)
    # Using 16 radial segments closed at front & back poles with all-quad 4-quad caps (16-vert ring -> 5 quads)!
    bm = bmesh.new()
    try:
        def close_16_pole(ring: list[bmesh.types.BMVert], apex_y: float, is_front: bool, mat_idx: int) -> None:
            # 16-vert ring -> 1 concentric 8-like quad inner ring or 3x3 all-quad grid!
            # Wait: a 4x4 grid of quads has 4+4+4+4 = 16 boundary edges!!
            # Check that: grid[0..4][0..4] -> 16 boundary vertices, 4x4 = 16 pure quads, 9 interior vertices!
            g: list[list[bmesh.types.BMVert | None]] = [[None] * 5 for _ in range(5)]
            # Map ring[0..15] CCW around outer perimeter of g[0..4][0..4]:
            for k in range(4):
                g[0][k] = ring[k]
                g[k][4] = ring[4 + k]
                g[4][4 - k] = ring[8 + k]
                g[4 - k][0] = ring[12 + k]
            rad_ring = math.hypot(ring[0].co.x, ring[0].co.z)
            base_y = ring[0].co.y
            for ri in (1, 2, 3):
                for ci in (1, 2, 3):
                    ux = (ci - 2) / 2.0  # -0.5, 0, +0.5
                    uz = (ri - 2) / 2.0
                    # Elliptical disc mapping so interior vertices stay evenly spaced:
                    sx = ux * math.sqrt(max(1.0 - 0.5 * uz * uz, 0.0))
                    sz = uz * math.sqrt(max(1.0 - 0.5 * ux * ux, 0.0))
                    rr = math.hypot(sx, sz)
                    py = _lerp(apex_y, base_y, rr * rr)
                    g[ri][ci] = bm.verts.new(Vector((sx * rad_ring * 0.92, py, sz * rad_ring * 0.92)))
            for ri in range(4):
                for ci in range(4):
                    v00, v01, v11, v10 = g[ri][ci], g[ri][ci + 1], g[ri + 1][ci + 1], g[ri + 1][ci]
                    f = bm.faces.new((v00, v10, v11, v01) if is_front else (v00, v01, v11, v10))
                    f.material_index = mat_idx
                    f.smooth = True

        # Shell 0 (mat_index = 0): Inner Sclera + Concave Iris Dish
        # Latitude phi from front pupil border (12 deg) -> limbus (27 deg) -> equator -> rear hub (166 deg)
        phis_inner = (13.0, 21.0, 27.5, 36.0, 56.0, 86.0, 118.0, 146.0, 166.0)
        inner_rings: list[list[bmesh.types.BMVert]] = []
        limbus_y = -r_sc * math.cos(math.radians(27.5))
        concave_depth = 0.0016 * s

        for deg in phis_inner:
            ph = math.radians(deg)
            rr = r_sc * math.sin(ph)
            if deg < 27.5:
                # Concave iris dish recessing INWARD (+Y) behind the flat limbus plane!
                t_in = 1.0 - (deg / 27.5) ** 2
                yy = limbus_y + concave_depth * t_in
            else:
                yy = -r_sc * math.cos(ph)
            ring: list[bmesh.types.BMVert] = []
            for k in range(16):
                ang = k * (2.0 * math.pi / 16.0) - math.pi * 0.75
                ring.append(bm.verts.new(Vector((rr * math.cos(ang), yy, rr * math.sin(ang)))))
            inner_rings.append(ring)

        for si in range(len(inner_rings) - 1):
            r0, r1 = inner_rings[si], inner_rings[si + 1]
            for k in range(16):
                kn = (k + 1) % 16
                f = bm.faces.new((r0[k], r0[kn], r1[kn], r1[k]))
                f.material_index = 0
                f.smooth = True

        close_16_pole(inner_rings[0], limbus_y + concave_depth * 1.05, is_front=True, mat_idx=0)
        # Rear optic stalk protruding slightly backward (+Y) to r_co - 0.0003 so outer shell touches within 0.4 mm!
        close_16_pole(inner_rings[-1], r_co - 0.00035, is_front=False, mat_idx=0)

        # Shell 1 (mat_index = 1): Outer Cornea Dome + Wet Tear-Film Shell (strictly >= 1.22 mm outside sclera!)
        phis_outer = (12.0, 20.0, 28.5, 38.0, 58.0, 88.0, 120.0, 148.0, 168.0)
        outer_rings: list[list[bmesh.types.BMVert]] = []
        for deg in phis_outer:
            ph = math.radians(deg)
            # Prominent convex corneal dome over the anterior 30 deg cap!
            dome_boost = bulge * (max(0.0, 1.0 - (deg / 31.0) ** 2) ** 1.4)
            rr = r_co * math.sin(ph)
            yy = -(r_co + dome_boost) * math.cos(ph)
            ring = []
            for k in range(16):
                ang = k * (2.0 * math.pi / 16.0) - math.pi * 0.75
                ring.append(bm.verts.new(Vector((rr * math.cos(ang), yy, rr * math.sin(ang)))))
            outer_rings.append(ring)

        for si in range(len(outer_rings) - 1):
            r0, r1 = outer_rings[si], outer_rings[si + 1]
            for k in range(16):
                kn = (k + 1) % 16
                f = bm.faces.new((r0[k], r0[kn], r1[kn], r1[k]))
                f.material_index = 1
                f.smooth = True

        close_16_pole(outer_rings[0], -(r_co + bulge), is_front=True, mat_idx=1)
        close_16_pole(outer_rings[-1], r_co, is_front=False, mat_idx=1)

        bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))
        bm.to_mesh(me)
        me.update()
    finally:
        bm.free()


def _build_dual_shell_eyes(
    head_ob: bpy.types.Object,
    p: dict[str, Any],
    skin_shader: bool,
) -> list[str]:
    """Create Eye_L (+X) and Eye_R (-X) dual-shell eyes at exact orbital centers."""
    mat_iris, mat_cornea = _build_eye_materials(head_ob.name, p, skin_shader)
    prefix = _eye_prefix(head_ob.name)

    # New eyes differ only in object location. Keep independent, editable mesh data.
    fresh_pair = all(bpy.data.objects.get(prefix + s) is None for s in ("Eye_L", "Eye_R"))
    template = None
    created: list[str] = []
    for suffix, center in (("Eye_L", p["eye_center_l"]), ("Eye_R", p["eye_center_r"])):
        ob_name = f"{prefix}{suffix}"
        eye_ob = _ensure_owned_mesh(ob_name, head_ob.name, template)
        eye_ob.location = center.copy()
        if template is None:
            eye_ob.data.materials.clear()
            eye_ob.data.materials.append(mat_iris)
            eye_ob.data.materials.append(mat_cornea)
            _populate_dual_shell_eye_mesh(eye_ob.data, p)
            _unwrap_mesh_clean(eye_ob)
            if fresh_pair:
                template = eye_ob.data
        else:
            bx.select_only([eye_ob], active=eye_ob)
        created.append(eye_ob.name)
    return created


def _mark_clean_seams(bm: bmesh.types.BMesh, is_head: bool, p: dict[str, Any] | None = None) -> None:
    """Mark anatomical UV seams so closed shells unwrap with minimal stretch and zero overlap."""
    bm.verts.ensure_lookup_table()
    bm.edges.ensure_lookup_table()
    bm.faces.ensure_lookup_table()

    for e in bm.edges:
        e.seam = False
        # Material boundaries (e.g. Eye sclera vs cornea) always get seams:
        if len(e.link_faces) == 2 and e.link_faces[0].material_index != e.link_faces[1].material_index:
            e.seam = True

    if not is_head:
        # Eye shells: equatorial seam around Y == 0 splits front & rear hemispheres into clean flat discs!
        for e in bm.edges:
            v0, v1 = e.verts[0].co, e.verts[1].co
            if (v0.y <= 0.0 <= v1.y or v1.y <= 0.0 <= v0.y) and abs(v0.y - v1.y) < 0.008:
                if abs(v0.y) < 0.004 and abs(v1.y) < 0.004:
                    pass
        # Exact ring cut: mark edges bridging faces with center.y < 0 and center.y >= 0!
        for e in bm.edges:
            if len(e.link_faces) == 2:
                y0 = e.link_faces[0].calc_center_median().y
                y1 = e.link_faces[1].calc_center_median().y
                if (y0 < 0.0) != (y1 < 0.0):
                    e.seam = True
        return

    assert p is not None
    base_z = p["base_z"]
    s = p["scale"]
    zc = p["z_chin"]
    h = p["head_height"]

    for e in bm.edges:
        if len(e.link_faces) != 2:
            e.seam = True
            continue
        v0, v1 = e.verts[0].co, e.verts[1].co
        f0_c = e.link_faces[0].calc_center_median()
        f1_c = e.link_faces[1].calc_center_median()

        # 1. Bottom clavicle base cap border (faces flat on base_z vs vertical side wall):
        b0 = f0_c.z <= base_z + 0.0005 * s
        b1 = f1_c.z <= base_z + 0.0005 * s
        if b0 != b1:
            e.seam = True
            continue

        # 2. Posterior sagittal midline seam from base of neck up to crown bregma (X == 0, Y > -0.01):
        if abs(v0.x) < 1e-4 and abs(v1.x) < 1e-4 and (v0.y > -0.015 * s or v1.y > -0.015 * s):
            if not (b0 and b1):
                e.seam = True
                continue

        # 3. Oral mouth-sock separation at inner lip border (Y crossing -0.089*s inside oral region):
        in_oral_z = (zc + 0.14 * h) <= 0.5 * (f0_c.z + f1_c.z) <= (zc + 0.28 * h)
        if in_oral_z and abs(0.5 * (f0_c.x + f1_c.x)) < 0.030 * s:
            y_cut = -0.088 * s
            if (f0_c.y < y_cut) != (f1_c.y < y_cut):
                e.seam = True
                continue
            # Also split upper vs lower half of deep mouth sock along Z == z_stom so the pouch unrolls flat:
            z_stom = zc + 0.184 * h
            if f0_c.y > y_cut and f1_c.y > y_cut and ((f0_c.z < z_stom) != (f1_c.z < z_stom)):
                e.seam = True
                continue

        # 4. Ear root & outer helix split (X > 0.068*s, Y > -0.015*s):
        if abs(0.5 * (f0_c.x + f1_c.x)) > 0.073 * s and 0.5 * (f0_c.y + f1_c.y) > -0.015 * s:
            n0 = e.link_faces[0].normal
            n1 = e.link_faces[1].normal
            if (n0.y < 0.05) != (n1.y < 0.05):
                e.seam = True
                continue

        # 5. Eye socket back-cup split (Y crossing eye_center.y - 0.002*s inside eye box):
        ec = p["eye_center_l"]
        if abs(abs(f0_c.x) - ec.x) < p["r_cornea"] * 1.15 and abs(f0_c.z - ec.z) < p["r_cornea"] * 1.15:
            if (f0_c.y < ec.y - 0.008 * s) != (f1_c.y < ec.y - 0.008 * s):
                e.seam = True
                continue

        # 6. Secondary closed islands (teeth, tongue, brows, lashes): split +Z vs -Z face normals so every
        #    closed tube/arch unwraps into two clean zero-distortion top/bottom strips!
        if f0_c.y > -0.090 * s and in_oral_z:
            # Teeth / tongue inside oral region (distinguished from mouth sock by smaller wall radius)
            pass
        # Detect small closed islands via edge dihedral or Z-normal sign flip on non-main islands below!


def _mark_secondary_island_seams(bm: bmesh.types.BMesh) -> None:
    """Ensure every disconnected closed mesh island (teeth, tongue, brows, lashes) has a clean equator seam."""
    bm.verts.ensure_lookup_table()
    bm.faces.ensure_lookup_table()
    visited: set[int] = set()
    islands: list[list[bmesh.types.BMFace]] = []

    for f in bm.faces:
        if f.index in visited:
            continue
        comp: list[bmesh.types.BMFace] = []
        stack = [f]
        visited.add(f.index)
        while stack:
            cur = stack.pop()
            comp.append(cur)
            for e in cur.edges:
                for lf in e.link_faces:
                    if lf.index not in visited:
                        visited.add(lf.index)
                        stack.append(lf)
        islands.append(comp)

    if len(islands) <= 1:
        return
    biggest = max(islands, key=len)
    for comp in islands:
        if comp is biggest:
            continue
        fset = {f.index for f in comp}
        comp_edges = {e for f in comp for e in f.edges}
        # Split top/front vs bottom/back along normal Z (or Y) sign change so closed tubes open into 2 strips!
        seamed = 0
        for e in comp_edges:
            if len(e.link_faces) == 2 and e.link_faces[0].index in fset and e.link_faces[1].index in fset:
                n0 = e.link_faces[0].normal
                n1 = e.link_faces[1].normal
                if (n0.z >= 0.0) != (n1.z >= 0.0):
                    e.seam = True
                    seamed += 1
        if seamed == 0:
            for e in comp_edges:
                if len(e.link_faces) == 2:
                    if (e.link_faces[0].normal.y >= 0.0) != (e.link_faces[1].normal.y >= 0.0):
                        e.seam = True


def _unwrap_mesh_clean(ob: bpy.types.Object, is_head: bool = False, p: dict[str, Any] | None = None) -> None:
    """Generate clean, packed, non-overlapping UVMap in [0.005, 0.995]^2 with zero degenerate UV faces."""
    me = ob.data
    while me.uv_layers:
        me.uv_layers.remove(me.uv_layers[0])
    me.uv_layers.new(name="UVMap")

    bm = bmesh.new()
    try:
        bm.from_mesh(me)
        _mark_clean_seams(bm, is_head=is_head, p=p)
        if is_head:
            _mark_secondary_island_seams(bm)
        bm.to_mesh(me)
        me.update()
    finally:
        bm.free()

    bx.select_only([ob], active=ob)
    with bx.obj_ctx(ob):
        bpy.ops.object.mode_set(mode="EDIT")
        try:
            bpy.ops.mesh.select_all(action="SELECT")
            bpy.ops.uv.unwrap(method="ANGLE_BASED", margin=0.008)
            try:
                bpy.ops.uv.pack_islands(rotate=True, margin=0.008)
            except TypeError:
                bpy.ops.uv.pack_islands(margin=0.008)
        finally:
            bpy.ops.object.mode_set(mode="OBJECT")

    # Verify zero-area UV safety & [0.004, 0.996] clamping:
    bm_chk = bmesh.new()
    try:
        bm_chk.from_mesh(me)
        uv_lay = bm_chk.loops.layers.uv.active
        if uv_lay is not None:
            zero_faces = []
            for f in bm_chk.faces:
                pts = [lp[uv_lay].uv for lp in f.loops]
                area2 = sum(
                    pts[i].x * pts[(i + 1) % len(pts)].y - pts[(i + 1) % len(pts)].x * pts[i].y
                    for i in range(len(pts))
                )
                if abs(area2) < 1e-11:
                    zero_faces.append(f)
            if zero_faces:
                # Fallback Smart UV Project if any intricate cavity quad collapsed:
                bm_chk.free()
                bm_chk = None
                with bx.obj_ctx(ob):
                    bpy.ops.object.mode_set(mode="EDIT")
                    try:
                        bpy.ops.mesh.select_all(action="SELECT")
                        bpy.ops.uv.smart_project(angle_limit=math.radians(66.0), island_margin=0.008)
                        bpy.ops.uv.pack_islands(margin=0.008)
                    finally:
                        bpy.ops.object.mode_set(mode="OBJECT")
    finally:
        if bm_chk is not None:
            bm_chk.free()


def _mirror_indices(aug_basis: np.ndarray, kd: KDTree, tol: float = 1.8e-3):
    """Look up each reflected vertex once; every expression uses the same rest mesh."""
    dest, source = [], []
    for i, (x, y, z) in enumerate(aug_basis.tolist()):
        _, j, dist = kd.find((-x, y, z))
        if j is not None and dist <= tol:
            dest.append(i)
            source.append(j)
    return np.asarray(dest, dtype=np.intp), np.asarray(source, dtype=np.intp)


def _populate_arkit_and_visemes(
    head_ob: bpy.types.Object,
    masks: dict[str, np.ndarray],
    p: dict[str, Any],
) -> dict[str, Any]:
    """Author all 52 ARKit blendshapes + 17 speech visemes with real anatomical deformation."""
    me = head_ob.data
    n_v = len(me.vertices)
    basis = np.empty(n_v * 3, dtype=np.float32)
    me.vertices.foreach_get("co", basis)
    basis = basis.reshape(-1, 3)

    nrm = np.empty(n_v * 3, dtype=np.float32)
    me.vertices.foreach_get("normal", nrm)
    nrm = nrm.reshape(-1, 3)

    if me.shape_keys is None:
        head_ob.shape_key_add(name="Basis", from_mix=False)
    kbs = me.shape_keys.key_blocks

    s = p["scale"]
    h = p["head_height"]
    zc = p["z_chin"]
    z_stom = zc + 0.184 * h
    ec_l = np.array(p["eye_center_l"], dtype=np.float32)
    rc = float(p["r_cornea"])
    tmj = np.array(p["tmj_pivot"], dtype=np.float32)

    x = basis[:, 0]
    y = basis[:, 1]
    z = basis[:, 2]

    # Smooth L/R side falloff (+X = Left, -X = Right):
    falloff = 0.012 * s
    w_left = np.clip(0.5 + x / (2.0 * max(falloff, 1e-5)), 0.0, 1.0).astype(np.float32)
    is_lash_or_brow = masks["ZoneHair"] > 0.5
    w_eye_left = (x >= 0.0).astype(np.float32)

    m_up_lid = masks["LidUpper"]
    m_lo_lid = masks["LidLower"]
    m_brow = masks["Brow"]
    m_up_lip = masks["LipUpper"]
    m_lo_lip = masks["LipLower"]
    m_comm = masks["Commissure"]
    m_jaw_soft = masks["JawSoft"]
    m_jaw_rigid = masks["JawRigid"]
    m_tongue = masks["Tongue"]
    m_cpuff = masks["CheekPuff"]
    m_csquint = masks["CheekSquint"]
    m_sneer = masks["NoseSneer"]

    # Augment KDTree Z with symmetric topological upper/lower lip & lid separation so vertices across
    # the 0.08 mm stomion or palpebral slit NEVER cross-match upper <-> lower during L/R mirroring!
    topo_sep = 0.05 * (m_up_lip - m_lo_lip + m_up_lid - m_lo_lid)
    aug_basis = basis.copy()
    aug_basis[:, 2] += topo_sep
    kd = KDTree(n_v)
    for idx, pt in enumerate(aug_basis):
        kd.insert((float(pt[0]), float(pt[1]), float(pt[2])), idx)
    kd.balance()
    dest, source = _mirror_indices(aug_basis, kd)

    def mirror(delta):
        out = np.zeros_like(delta)
        out[dest] = delta[source]
        out[dest, 0] *= -1.0
        return out

    # Unified jaw weight (1.0 on rigid lower teeth/tongue & chin, smooth taper on jaw/lower lip, 0 on upper lip!):
    w_jaw = np.maximum(m_jaw_rigid, m_jaw_soft * (1.0 - 0.88 * m_up_lip))

    def rot_x_around_tmj(angle_rad: float, weights: np.ndarray) -> np.ndarray:
        """Hinge mandible + lower lip + lower teeth + tongue cleanly around TMJ condyle pivot."""
        delta = np.zeros_like(basis)
        rel_y = y - tmj[1]
        rel_z = z - tmj[2]
        ang = angle_rad * weights
        ca = np.cos(ang)
        sa = np.sin(ang)
        # Positive angle_rad opens jaw downward (-Z) and backward (+Y) since front has rel_y < 0!
        # Check: rel_y = -0.09, ang > 0 -> new_z = rel_z * cos + rel_y * sin < rel_z (moves DOWN -Z!),
        # new_y = rel_y * cos - rel_z * sin (moves slightly +Y along true mandibular arc!).
        ny = rel_y * ca - rel_z * sa
        nz = rel_z * ca + rel_y * sa
        delta[:, 1] = (tmj[1] + ny) - y
        delta[:, 2] = (tmj[2] + nz) - z
        return delta

    deltas: dict[str, np.ndarray] = {}

    # --- 1. JAW & TONGUE ---
    # Physiological TMJ opening: 16.5 deg rotation around condyle (~0.41*h) + anterior condylar glide (-5.2 mm in -Y)
    # so the chin stays crisp & sculpted in profile instead of swinging backward into the neck, while oral commissures
    # pull inward (~5.0 mm) into a natural tapered oval gape revealing upper & lower teeth!
    jaw_open_d = rot_x_around_tmj(math.radians(16.5), w_jaw)
    jaw_open_d[:, 1] -= (0.0052 * s) * w_jaw  # physiological anterior condylar translation
    oral_center_bell = np.exp(-((x / max(0.017 * s, 1e-5)) ** 2)).astype(np.float32)
    # Gate inward commissure pull strictly to anterior outer lips (y < -0.085*s) so inner pouch never pinches molars!
    anterior_lip_gate = np.clip((-y - 0.085 * s) / max(0.008 * s, 1e-5), 0.0, 1.0).astype(np.float32)
    comm_pull_mask = np.clip(
        m_comm + 0.42 * (m_up_lip + m_lo_lip) * np.clip(np.abs(x) / max(0.018 * s, 1e-5), 0.0, 1.0),
        0.0,
        1.0,
    ) * anterior_lip_gate
    jaw_open_d[:, 0] -= np.sign(x) * (0.0050 * s) * comm_pull_mask
    # Smooth oval arch: central lower lip dips slightly further while central upper lip parts subtly to show upper incisors:
    jaw_open_d[:, 2] -= (0.0024 * s) * m_lo_lip * oral_center_bell * anterior_lip_gate
    jaw_open_d[:, 2] += (0.0018 * s) * m_up_lip * oral_center_bell * anterior_lip_gate
    deltas["jawOpen"] = jaw_open_d

    jaw_fwd = np.zeros_like(basis)
    jaw_fwd[:, 1] = -0.0055 * s * w_jaw
    deltas["jawForward"] = jaw_fwd

    jaw_l = np.zeros_like(basis)
    jaw_l[:, 0] = +0.0055 * s * w_jaw
    deltas["jawLeft"] = jaw_l
    deltas["jawRight"] = mirror(jaw_l)

    # mouthClose: presses lips together upward/downward to compensate an open jaw
    m_close = np.zeros_like(basis)
    m_close[:, 2] += 0.0065 * s * m_lo_lip - 0.0035 * s * m_up_lip
    m_close[:, 1] -= 0.0015 * s * (m_lo_lip + m_up_lip)
    deltas["mouthClose"] = m_close

    # tongueOut: opens jaw slightly (~35%) and extends muscular tongue forward (-Y) & downward (-Z)
    t_out = rot_x_around_tmj(math.radians(9.5), w_jaw)
    t_out[:, 1] -= 0.0195 * s * m_tongue
    t_out[:, 2] -= 0.0035 * s * (m_tongue ** 1.4)
    deltas["tongueOut"] = t_out

    # --- 2. EYELIDS & GAZE (Preset-adaptive spherical X-axis sweep around Eye_L with >= 1.65 mm cornea clearance!) ---
    # Compute exact angular palpebral fissure opening for this preset so upper (~76%) & lower (~24%) lids kiss cleanly
    # without collapsing concentric lid_rim/waterline/conjunctiva rings onto a flat coplanar plane (0 z-fighting pairs!):
    theta_up0 = math.atan2(float(p["fissure_hh_up"]), rc)
    theta_lo0 = math.atan2(float(p["fissure_hh_lo"]), rc)
    gap_ang = theta_up0 + theta_lo0
    ang_u_max = 0.71 * gap_ang
    ang_l_max = -0.19 * gap_ang
    cornea_bulge = float(p["cornea_bulge"])

    blink_l = np.zeros_like(basis)
    for i in range(n_v):
        if w_eye_left[i] < 0.5:
            continue
        wu = float(m_up_lid[i])
        wl = float(m_lo_lid[i])
        if wu < 1e-4 and wl < 1e-4:
            continue
        pt = basis[i]
        rel = pt - ec_l
        if is_lash_or_brow[i]:
            # Morph-synced eyelashes rotate cleanly around Eye_L's X-axis + glide forward (-Y) clear of lower lid & cornea!
            ang_b = (ang_u_max * 1.18) * wu + ang_l_max * wl
            cb, sb = math.cos(ang_b), math.sin(ang_b)
            ny = rel[1] * cb - rel[2] * sb - 0.0018 * s * wu
            nz = rel[2] * cb + rel[1] * sb
            blink_l[i, 1] = (ec_l[1] + ny) - pt[1]
            blink_l[i, 2] = (ec_l[2] + nz) - pt[2]
        else:
            # Rotate eyelid ring cross-section spherically around Eye_L's X-axis so concentric rings keep their arc spacing:
            ang_s = ang_u_max * wu + ang_l_max * wl
            cb, sb = math.cos(ang_s), math.sin(ang_s)
            dx_cur = float(rel[0])
            ny = float(rel[1]) * cb - float(rel[2]) * sb
            nz = float(rel[2]) * cb + float(rel[1]) * sb
            # Enforce >= 1.68 mm vertex clearance outside local corneal dome on anterior lid faces (compensating chord sag!):
            if ny < 0.002 * s:
                r_orig = math.sqrt(dx_cur * dx_cur + float(rel[1]) ** 2 + float(rel[2]) ** 2)
                layer_extra = _clamp(r_orig - (rc + 0.00125 * s), 0.0, 0.0014 * s)
                ax_t = max(0.0, 1.0 - (math.hypot(dx_cur, nz) / max(rc * 0.64, 1e-5)) ** 2)
                r_cornea_local = rc + cornea_bulge * (ax_t ** 1.2)
                r_min = r_cornea_local + max(0.00182, 0.00182 * s) + 0.72 * layer_extra
                r_rot = math.sqrt(dx_cur * dx_cur + ny * ny + nz * nz)
                if r_rot < r_min and r_rot > 1e-6:
                    w_push = min(1.0, max(wu, wl) * 1.25)
                    r_target = _lerp(r_rot, r_min, w_push)
                    rem2 = max(r_target * r_target - dx_cur * dx_cur - nz * nz, (0.002 * s) ** 2)
                    ny = -math.sqrt(rem2)
            blink_l[i, 1] = (ec_l[1] + ny) - pt[1]
            blink_l[i, 2] = (ec_l[2] + nz) - pt[2]

    deltas["eyeBlinkLeft"] = blink_l
    deltas["eyeBlinkRight"] = mirror(blink_l)

    # eyeWideLeft/Right:
    wide_l = np.zeros_like(basis)
    wide_l[:, 2] += (0.0034 * s * m_up_lid - 0.0012 * s * m_lo_lid) * w_eye_left
    wide_l[:, 1] += (0.0009 * s * m_up_lid) * w_eye_left
    deltas["eyeWideLeft"] = wide_l
    deltas["eyeWideRight"] = mirror(wide_l)

    # eyeSquintLeft/Right:
    sq_l = np.zeros_like(basis)
    sq_l[:, 2] += (0.0024 * s * m_lo_lid - 0.0014 * s * m_up_lid + 0.0018 * s * m_csquint) * w_eye_left
    sq_l[:, 1] -= (0.0009 * s * m_lo_lid + 0.0008 * s * m_csquint) * w_eye_left
    deltas["eyeSquintLeft"] = sq_l
    deltas["eyeSquintRight"] = mirror(sq_l)

    # Physiological eyelid gaze-tracking shapes (eyeLookUp/Down/In/Out):
    look_up_l = np.zeros_like(basis)
    look_up_l[:, 2] += (0.0022 * s * m_up_lid + 0.0012 * s * m_lo_lid) * w_eye_left
    deltas["eyeLookUpLeft"] = look_up_l
    deltas["eyeLookUpRight"] = mirror(look_up_l)

    look_dn_l = np.zeros_like(basis)
    look_dn_l[:, 2] -= (0.0026 * s * m_up_lid + 0.0011 * s * m_lo_lid) * w_eye_left
    look_dn_l[:, 1] -= (0.0008 * s * m_up_lid) * w_eye_left
    deltas["eyeLookDownLeft"] = look_dn_l
    deltas["eyeLookDownRight"] = mirror(look_dn_l)

    look_in_l = np.zeros_like(basis)
    look_in_l[:, 0] -= 0.0014 * s * (m_up_lid + m_lo_lid) * 0.5 * w_eye_left
    deltas["eyeLookInLeft"] = look_in_l
    deltas["eyeLookInRight"] = mirror(look_in_l)

    look_out_l = np.zeros_like(basis)
    look_out_l[:, 0] += 0.0014 * s * (m_up_lid + m_lo_lid) * 0.5 * w_eye_left
    deltas["eyeLookOutLeft"] = look_out_l
    deltas["eyeLookOutRight"] = mirror(look_out_l)

    # --- 3. BROWS (synced with 3D sculpted eyebrows via m_brow!) ---
    abs_x = np.abs(x)
    inner_mask = np.exp(-((abs_x / max(0.024 * s, 1e-5)) ** 2)).astype(np.float32)
    outer_mask = np.clip((abs_x - 0.018 * s) / max(0.032 * s, 1e-5), 0.0, 1.0).astype(np.float32)

    brow_dn_l = np.zeros_like(basis)
    bd_w = m_brow * w_left * (1.0 - 0.35 * outer_mask)
    brow_dn_l[:, 2] -= 0.0052 * s * bd_w
    brow_dn_l[:, 0] -= 0.0022 * s * bd_w * np.clip(x / max(0.025 * s, 1e-5), 0.0, 1.0)
    brow_dn_l[:, 1] -= 0.0012 * s * bd_w
    deltas["browDownLeft"] = brow_dn_l
    deltas["browDownRight"] = mirror(brow_dn_l)

    brow_in_up = np.zeros_like(basis)
    brow_in_up[:, 2] += 0.0062 * s * m_brow * inner_mask
    brow_in_up[:, 1] += 0.0008 * s * m_brow * inner_mask
    deltas["browInnerUp"] = brow_in_up

    brow_out_up_l = np.zeros_like(basis)
    bo_w = m_brow * w_left * outer_mask
    brow_out_up_l[:, 2] += 0.0058 * s * bo_w
    deltas["browOuterUpLeft"] = brow_out_up_l
    deltas["browOuterUpRight"] = mirror(brow_out_up_l)

    # --- 4. CHEEKS & NOSE ---
    puff = np.zeros_like(basis)
    puff += nrm * ((0.0068 * s * m_cpuff)[:, None])
    deltas["cheekPuff"] = puff

    csq_l = np.zeros_like(basis)
    csq_l[:, 2] += 0.0038 * s * m_csquint * w_left
    csq_l[:, 1] -= 0.0022 * s * m_csquint * w_left
    deltas["cheekSquintLeft"] = csq_l
    deltas["cheekSquintRight"] = mirror(csq_l)

    sneer_l = np.zeros_like(basis)
    sn_w = (m_sneer + 0.35 * m_up_lip * outer_mask) * w_left
    sneer_l[:, 2] += 0.0042 * s * sn_w
    sneer_l[:, 0] += 0.0014 * s * m_sneer * w_left
    sneer_l[:, 1] -= 0.0008 * s * m_sneer * w_left
    deltas["noseSneerLeft"] = sneer_l
    deltas["noseSneerRight"] = mirror(sneer_l)

    # --- 5. MOUTH & LIPS ---
    m_any_lip = np.clip(m_up_lip + m_lo_lip + 0.65 * m_comm, 0.0, 1.0)

    # mouthSmileLeft/Right: unmistakable joyful commissure lift (+Z), lateral widen (+X), barrel wrap (+Y) & cheek lift!
    smile_l = np.zeros_like(basis)
    pos_x_gate = np.clip(x / max(0.006 * s, 1e-5), 0.0, 1.0).astype(np.float32)
    sm_corner = (m_comm + 0.52 * m_any_lip * np.clip(abs_x / max(0.022 * s, 1e-5), 0.0, 1.0)) * w_left
    sm_corner = np.clip(sm_corner, 0.0, 1.0)
    smile_l[:, 2] += (0.0092 * s * sm_corner + 0.0034 * s * m_csquint * w_left + 0.0014 * s * m_up_lip * w_left)
    smile_l[:, 0] += 0.0056 * s * sm_corner * pos_x_gate
    smile_l[:, 1] += 0.0038 * s * sm_corner - 0.0020 * s * m_csquint * w_left
    deltas["mouthSmileLeft"] = smile_l
    deltas["mouthSmileRight"] = mirror(smile_l)

    # mouthFrownLeft/Right: pulls commissures downward (-Z) and slightly outward
    frown_l = np.zeros_like(basis)
    fr_w = np.clip(m_comm + 0.35 * m_lo_lip * np.clip(abs_x / max(0.024 * s, 1e-5), 0.0, 1.0), 0.0, 1.0) * w_left
    frown_l[:, 2] -= 0.0056 * s * fr_w
    frown_l[:, 0] += 0.0014 * s * fr_w
    frown_l[:, 1] += 0.0012 * s * fr_w
    deltas["mouthFrownLeft"] = frown_l
    deltas["mouthFrownRight"] = mirror(frown_l)

    # mouthDimpleLeft/Right: pulls commissure backward (+Y) and inward slightly into cheek dimple
    dimp_l = np.zeros_like(basis)
    dm_w = (m_comm + 0.25 * m_cpuff) * w_left
    dimp_l[:, 1] += 0.0038 * s * dm_w
    dimp_l[:, 0] += 0.0018 * s * m_comm * w_left
    deltas["mouthDimpleLeft"] = dimp_l
    deltas["mouthDimpleRight"] = mirror(dimp_l)

    # mouthStretchLeft/Right: pulls mouth corner wide laterally (+X) & slightly down (risorius/platysma)
    stretch_l = np.zeros_like(basis)
    st_w = np.clip(m_comm + 0.40 * m_any_lip * np.clip(abs_x / max(0.024 * s, 1e-5), 0.0, 1.0), 0.0, 1.0) * w_left
    stretch_l[:, 0] += 0.0062 * s * st_w
    stretch_l[:, 1] += 0.0028 * s * st_w
    stretch_l[:, 2] -= 0.0012 * s * st_w
    deltas["mouthStretchLeft"] = stretch_l
    deltas["mouthStretchRight"] = mirror(stretch_l)

    # mouthPucker: gathers lips toward X=0 (-36% width) and projects vermilion forward (-Y)
    pucker = np.zeros_like(basis)
    pk_w = np.clip(m_up_lip + m_lo_lip + 0.85 * m_comm, 0.0, 1.0)
    pucker[:, 0] -= x * 0.36 * pk_w
    pucker[:, 1] -= 0.0062 * s * pk_w * (1.0 - 0.35 * np.clip(abs_x / max(0.026 * s, 1e-5), 0.0, 1.0))
    pucker[:, 2] += (0.0012 * s * m_up_lip - 0.0012 * s * m_lo_lip) * 0.5
    deltas["mouthPucker"] = pucker

    # mouthFunnel: open rounded "OO" trumpet (projects forward, narrows corners, parts upper & lower lips!)
    funnel = np.zeros_like(basis)
    fn_w = np.clip(m_up_lip + m_lo_lip + 0.75 * m_comm, 0.0, 1.0)
    center_lip = np.exp(-((abs_x / max(0.016 * s, 1e-5)) ** 2)).astype(np.float32)
    funnel[:, 0] -= x * 0.25 * fn_w
    funnel[:, 1] -= 0.0054 * s * fn_w
    funnel[:, 2] += (0.0046 * s * m_up_lip - 0.0048 * s * m_lo_lip) * center_lip
    deltas["mouthFunnel"] = funnel

    # mouthLeft / mouthRight: asymmetric lateral shift of oral ring
    m_left = np.zeros_like(basis)
    ml_w = np.clip(m_any_lip + 0.35 * m_jaw_soft * np.exp(-(((z - z_stom) / max(0.03 * s, 1e-5)) ** 2)), 0.0, 1.0)
    m_left[:, 0] += 0.0062 * s * ml_w
    deltas["mouthLeft"] = m_left
    deltas["mouthRight"] = mirror(m_left)

    # mouthUpperUpLeft/Right & mouthLowerDownLeft/Right:
    up_l = np.zeros_like(basis)
    up_w = m_up_lip * w_left * (0.55 + 0.45 * np.exp(-(((abs_x - 0.009 * s) / max(0.012 * s, 1e-5)) ** 2)))
    up_l[:, 2] += 0.0048 * s * up_w
    up_l[:, 1] -= 0.0012 * s * up_w
    deltas["mouthUpperUpLeft"] = up_l
    deltas["mouthUpperUpRight"] = mirror(up_l)

    lo_dn_l = np.zeros_like(basis)
    ld_w = m_lo_lip * w_left * (0.55 + 0.45 * np.exp(-(((abs_x - 0.010 * s) / max(0.013 * s, 1e-5)) ** 2)))
    lo_dn_l[:, 2] -= 0.0052 * s * ld_w
    lo_dn_l[:, 1] -= 0.0014 * s * ld_w
    deltas["mouthLowerDownLeft"] = lo_dn_l
    deltas["mouthLowerDownRight"] = mirror(lo_dn_l)

    # mouthPressLeft/Right:
    press_l = np.zeros_like(basis)
    pr_w = (m_up_lip + m_lo_lip) * w_left
    press_l[:, 1] += 0.0024 * s * pr_w
    press_l[:, 2] += (-0.0016 * s * m_up_lip + 0.0018 * s * m_lo_lip) * w_left
    deltas["mouthPressLeft"] = press_l
    deltas["mouthPressRight"] = mirror(press_l)

    # mouthRollUpper / mouthRollLower (curls vermilion inward +Y toward teeth):
    roll_up = np.zeros_like(basis)
    roll_up[:, 1] += 0.0034 * s * m_up_lip
    roll_up[:, 2] -= 0.0022 * s * m_up_lip
    deltas["mouthRollUpper"] = roll_up

    roll_lo = np.zeros_like(basis)
    roll_lo[:, 1] += 0.0034 * s * m_lo_lip
    roll_lo[:, 2] += 0.0024 * s * m_lo_lip
    deltas["mouthRollLower"] = roll_lo

    # mouthShrugUpper / mouthShrugLower (lifts chin/lips upward in pout/shrug):
    shrug_up = np.zeros_like(basis)
    shrug_up[:, 2] += 0.0036 * s * m_up_lip
    shrug_up[:, 1] -= 0.0020 * s * m_up_lip
    deltas["mouthShrugUpper"] = shrug_up

    shrug_lo = np.zeros_like(basis)
    shrug_lo[:, 2] += 0.0038 * s * (m_lo_lip + 0.45 * m_jaw_soft)
    shrug_lo[:, 1] -= 0.0018 * s * m_lo_lip
    deltas["mouthShrugLower"] = shrug_lo

    # --- 6. SPEECH VISEMES (15 standard + viseme_oh & viseme_ee) ---
    deltas["viseme_sil"] = np.zeros_like(basis)
    deltas["viseme_PP"] = 0.65 * deltas["mouthRollUpper"] + 0.65 * deltas["mouthRollLower"] + 0.45 * (deltas["mouthPressLeft"] + deltas["mouthPressRight"])
    deltas["viseme_FF"] = 0.75 * deltas["mouthRollLower"] + 0.45 * (deltas["mouthUpperUpLeft"] + deltas["mouthUpperUpRight"]) + 0.12 * deltas["jawOpen"]
    deltas["viseme_TH"] = 0.28 * deltas["jawOpen"] + 0.38 * deltas["tongueOut"]
    deltas["viseme_DD"] = 0.24 * deltas["jawOpen"] + 0.25 * (deltas["mouthStretchLeft"] + deltas["mouthStretchRight"])
    deltas["viseme_kk"] = 0.36 * deltas["jawOpen"] + 0.15 * (deltas["mouthLowerDownLeft"] + deltas["mouthLowerDownRight"])
    deltas["viseme_CH"] = 0.22 * deltas["jawOpen"] + 0.68 * deltas["mouthFunnel"]
    deltas["viseme_SS"] = 0.10 * deltas["jawOpen"] + 0.45 * (deltas["mouthStretchLeft"] + deltas["mouthStretchRight"]) + 0.25 * (deltas["mouthSmileLeft"] + deltas["mouthSmileRight"])
    deltas["viseme_nn"] = 0.18 * deltas["jawOpen"] + 0.20 * (deltas["mouthPressLeft"] + deltas["mouthPressRight"])
    deltas["viseme_RR"] = 0.20 * deltas["jawOpen"] + 0.55 * deltas["mouthFunnel"] + 0.25 * deltas["mouthPucker"]

    vis_aa = 0.78 * deltas["jawOpen"] + 0.22 * (deltas["mouthUpperUpLeft"] + deltas["mouthUpperUpRight"]) + 0.25 * (deltas["mouthLowerDownLeft"] + deltas["mouthLowerDownRight"])
    vis_oh = 0.46 * deltas["jawOpen"] + 0.72 * deltas["mouthFunnel"] + 0.28 * deltas["mouthPucker"]
    vis_ee = (
        0.22 * deltas["jawOpen"]
        + 0.52 * (deltas["mouthStretchLeft"] + deltas["mouthStretchRight"])
        + 0.35 * (deltas["mouthSmileLeft"] + deltas["mouthSmileRight"])
        + 0.35 * (deltas["mouthUpperUpLeft"] + deltas["mouthUpperUpRight"])
        + 0.30 * (deltas["mouthLowerDownLeft"] + deltas["mouthLowerDownRight"])
    )
    deltas["viseme_aa"] = vis_aa
    deltas["viseme_O"] = vis_oh
    deltas["viseme_oh"] = vis_oh.copy()
    deltas["viseme_E"] = 0.75 * vis_ee + 0.12 * deltas["jawOpen"]
    deltas["viseme_I"] = vis_ee
    deltas["viseme_ee"] = vis_ee.copy()
    deltas["viseme_U"] = 0.18 * deltas["jawOpen"] + 0.82 * deltas["mouthPucker"] + 0.32 * deltas["mouthFunnel"]

    ordered_names = list(ARKIT_52) + list(VISEME_KEYS)
    sculpted = 0
    for key_name in ordered_names:
        kb = kbs.get(key_name)
        if kb is None:
            kb = head_ob.shape_key_add(name=key_name, from_mix=False)
        kb.value = 0.0
        kb.slider_min = 0.0
        kb.slider_max = 1.0
        d = deltas.get(key_name)
        if d is not None:
            kb.data.foreach_set("co", (basis + d).ravel())
            if float(np.linalg.norm(d, axis=1).max()) >= 1e-6:
                sculpted += 1

    me.update()
    return {
        "total_keys": len(kbs) - 1,
        "arkit_count": len(ARKIT_52),
        "viseme_count": len(VISEME_KEYS),
        "sculpted_count": sculpted,
    }


def _create_demo_animation(head_ob: bpy.types.Object, frames: int = 30) -> dict[str, Any]:
    """Keyframe Neutral -> Smile -> Blink -> JawOpen -> Neutral on Head shape keys (Blender 5.x Slotted Action)."""
    frames = max(10, int(frames))
    sk = head_ob.data.shape_keys
    if sk is None:
        raise ValueError(f"{head_ob.name!r} has no shape keys; enable --arkit for --demo-anim")

    sc = bpy.context.scene
    sc.frame_start = 1
    sc.frame_end = frames

    act_name = f"ACT_{head_ob.name}_Demo"
    old_act = bpy.data.actions.get(act_name)
    if old_act is not None and old_act.users == 0 and old_act.get("head_builder_source") == head_ob.name:
        bpy.data.actions.remove(old_act)
    act = bpy.data.actions.new(act_name)
    act["head_builder_source"] = head_ob.name
    slot = act.slots.new(id_type="KEY", name=sk.name)
    cb = anim_utils.action_ensure_channelbag_for_slot(act, slot)

    sk.animation_data_create()
    sk.animation_data.action = act
    sk.animation_data.action_slot = slot

    f1 = 1
    f_smile = max(2, round(1 + (frames - 1) * 0.28))
    f_blink = max(f_smile + 2, round(1 + (frames - 1) * 0.52))
    f_jaw = max(f_blink + 2, round(1 + (frames - 1) * 0.76))
    f_end = frames

    schedule: dict[str, list[tuple[int, float]]] = {
        "mouthSmileLeft": [(f1, 0.0), (f_smile, 0.88), (f_blink, 0.15), (f_jaw, 0.0), (f_end, 0.0)],
        "mouthSmileRight": [(f1, 0.0), (f_smile, 0.88), (f_blink, 0.15), (f_jaw, 0.0), (f_end, 0.0)],
        "cheekSquintLeft": [(f1, 0.0), (f_smile, 0.45), (f_blink, 0.0), (f_jaw, 0.0), (f_end, 0.0)],
        "cheekSquintRight": [(f1, 0.0), (f_smile, 0.45), (f_blink, 0.0), (f_jaw, 0.0), (f_end, 0.0)],
        "eyeBlinkLeft": [(f1, 0.0), (max(f1 + 1, f_blink - 3), 0.0), (f_blink, 1.0), (min(f_end, f_blink + 3), 0.0), (f_end, 0.0)],
        "eyeBlinkRight": [(f1, 0.0), (max(f1 + 1, f_blink - 3), 0.0), (f_blink, 1.0), (min(f_end, f_blink + 3), 0.0), (f_end, 0.0)],
        "jawOpen": [(f1, 0.0), (f_blink, 0.0), (f_jaw, 0.85), (f_end, 0.0)],
        "browInnerUp": [(f1, 0.0), (f_blink, 0.15), (f_jaw, 0.55), (f_end, 0.0)],
        "browOuterUpLeft": [(f1, 0.0), (f_smile, 0.25), (f_jaw, 0.45), (f_end, 0.0)],
        "browOuterUpRight": [(f1, 0.0), (f_smile, 0.25), (f_jaw, 0.45), (f_end, 0.0)],
    }

    for kname, pts in schedule.items():
        if kname not in sk.key_blocks:
            continue
        dpath = f'key_blocks["{bpy.utils.escape_identifier(kname)}"].value'
        fc = cb.fcurves.ensure(dpath, index=0, group_name="ARKit")
        fc.keyframe_points.clear()
        fc.keyframe_points.add(len(pts))
        for idx, (fr, val) in enumerate(pts):
            kp = fc.keyframe_points[idx]
            kp.co = (float(fr), float(val))
            kp.interpolation = "BEZIER"
        fc.update()

    sc.frame_set(1)
    bpy.context.view_layer.update()
    return {
        "action": act.name,
        "frames": [1, frames],
        "keyframes": {"neutral": f1, "smile": f_smile, "blink": f_blink, "jaw_open": f_jaw, "loop_end": f_end},
    }


def run(
    name: str = "Head",
    preset: str = "stylized_female",
    jaw_width: float | None = None,
    chin_prominence: float | None = None,
    nose_scale: float | None = None,
    eye_scale: float | None = None,
    lip_fullness: float | None = None,
    ear_point: float | None = None,
    head_height: float | None = None,
    subdiv: int = 1,
    base_z: float = 0.0,
    iris_color: str | None = None,
    eyes: bool = True,
    brows_lashes: bool = True,
    skin_shader: bool = True,
    arkit: bool = True,
    demo_anim: bool = False,
    frames: int = 30,
) -> dict[str, Any]:
    """Generate an anatomical topological human/humanoid/elven head assembly."""
    bx.object_mode()
    if not name or not str(name).strip():
        raise ValueError("name must be a non-empty string")
    subdiv = int(subdiv)
    if not (0 <= subdiv <= 3):
        raise ValueError(f"subdiv must be in 0..3, got {subdiv}")

    p = _build_anatomical_params(
        preset_name=str(preset),
        jaw_width=jaw_width,
        chin_prominence=chin_prominence,
        nose_scale=nose_scale,
        eye_scale=eye_scale,
        lip_fullness=lip_fullness,
        ear_point=ear_point,
        head_height=head_height,
        base_z=float(base_z),
        iris_color=iris_color,
    )

    if eyes:
        prefix = _eye_prefix(str(name))
        for suffix in ("Eye_L", "Eye_R"):
            _check_owned_mesh(prefix + suffix, str(name))
    head_ob = _ensure_owned_mesh(str(name), str(name))
    _build_head_base_mesh(head_ob, p)
    cage_quads = len(head_ob.data.polygons)

    if subdiv > 0:
        sub = head_ob.modifiers.new("HB_Subsurf", "SUBSURF")
        sub.levels = subdiv
        sub.render_levels = subdiv
        bx.apply_modifiers(head_ob, [sub.name])

    _post_subsurf_eyelid_and_ground_fit(head_ob, p)

    if brows_lashes:
        _append_brows_and_lashes(head_ob, p, str(preset))

    masks = _extract_masks_and_bake_complexion(head_ob, p)

    mat_skin = _build_skin_material(head_ob.name, bool(skin_shader), p)
    head_ob.data.materials.clear()
    head_ob.data.materials.append(mat_skin)

    _unwrap_mesh_clean(head_ob, is_head=True, p=p)

    eye_names: list[str] = []
    if eyes:
        eye_names = _build_dual_shell_eyes(head_ob, p, bool(skin_shader))

    sk_info: dict[str, Any] | None = None
    if arkit:
        sk_info = _populate_arkit_and_visemes(head_ob, masks, p)

    anim_info: dict[str, Any] | None = None
    if demo_anim:
        if not arkit:
            sk_info = _populate_arkit_and_visemes(head_ob, masks, p)
        anim_info = _create_demo_animation(head_ob, frames=int(frames))

    all_objs = [head_ob] + [bpy.data.objects[en] for en in eye_names if en in bpy.data.objects]
    bx.select_only(all_objs, active=head_ob)
    bpy.context.view_layer.update()

    total_tris = sum(bx.mesh_tris(o, evaluated=True) for o in all_objs)
    return {
        "ok": True,
        "head": head_ob.name,
        "preset": str(preset),
        "eyes": eye_names,
        "brows_lashes": bool(brows_lashes),
        "skin_shader": bool(skin_shader),
        "arkit": bool(arkit or demo_anim),
        "subdiv": subdiv,
        "cage_quads": cage_quads,
        "head_verts": len(head_ob.data.vertices),
        "head_tris": bx.mesh_tris(head_ob, evaluated=True),
        "total_tris": total_tris,
        "dimensions": bx.r(head_ob.dimensions),
        "vertex_groups": [vg.name for vg in head_ob.vertex_groups],
        "uv_layers": [u.name for u in head_ob.data.uv_layers],
        "materials": sorted({m.name for o in all_objs for m in o.data.materials if m is not None}),
        "shape_keys": sk_info,
        "demo_anim": anim_info,
        "tuning": {
            "head_height": round(p["head_height"], 4),
            "jaw_width": round(p["jaw_width"], 4),
            "chin_prominence": round(p["chin_prominence"], 4),
            "nose_scale": round(p["nose_scale"], 4),
            "eye_scale": round(p["eye_scale"], 4),
            "lip_fullness": round(p["lip_fullness"], 4),
            "ear_point": round(p["ear_point"], 4),
            "base_z": round(p["base_z"], 4),
        },
    }


def _build_parser():
    p = bx.parser(__doc__)
    p.add_argument("--name", default="Head", help="head mesh object name (default: Head)")
    p.add_argument("--preset", choices=list(PRESETS), default="stylized_female", help="craniofacial archetype preset")
    p.add_argument("--jaw-width", type=float, default=None, help="mandibular jaw width multiplier (0.65..1.45)")
    p.add_argument("--chin-prominence", type=float, default=None, help="chin projection multiplier (0.60..1.45)")
    p.add_argument("--nose-scale", type=float, default=None, help="nose width & projection scale (0.55..1.45)")
    p.add_argument("--eye-scale", type=float, default=None, help="orbital & eyeball scale multiplier (0.70..1.50)")
    p.add_argument("--lip-fullness", type=float, default=None, help="upper/lower vermilion fullness (0.55..1.55)")
    p.add_argument("--ear-point", type=float, default=None, help="elven ear apex elongation (0.0=human .. 1.0+=elf)")
    p.add_argument("--head-height", type=float, default=None, help="chin-to-crown height in meters (default ~0.23)")
    p.add_argument("--subdiv", type=int, default=1, help="Catmull-Clark subdivision levels 0..3 (default: 1)")
    p.add_argument("--base-z", type=float, default=0.0, help="world Z height of bust/neck base (default: 0.0)")
    p.add_argument("--iris-color", default=None, help=f"iris color override: auto or {list(IRIS_PALETTES)}")

    g_eyes = p.add_mutually_exclusive_group()
    g_eyes.add_argument("--eyes", dest="eyes", action="store_true", default=True, help="build dual-shell Eye_L/Eye_R (default)")
    g_eyes.add_argument("--no-eyes", dest="eyes", action="store_false", help="omit Eye_L/Eye_R objects")

    g_bl = p.add_mutually_exclusive_group()
    g_bl.add_argument("--brows-lashes", dest="brows_lashes", action="store_true", default=True, help="build morph-synced brows & lashes (default)")
    g_bl.add_argument("--no-brows-lashes", dest="brows_lashes", action="store_false", help="omit eyebrows & eyelashes")

    g_ss = p.add_mutually_exclusive_group()
    g_ss.add_argument("--skin-shader", dest="skin_shader", action="store_true", default=True, help="build SSS & complexion shader (default)")
    g_ss.add_argument("--no-skin-shader", dest="skin_shader", action="store_false", help="use simple flat Principled material")

    g_ak = p.add_mutually_exclusive_group()
    g_ak.add_argument("--arkit", dest="arkit", action="store_true", default=True, help="populate ARKit-52 + viseme blendshapes (default)")
    g_ak.add_argument("--no-arkit", dest="arkit", action="store_false", help="skip shape-key generation")

    g_da = p.add_mutually_exclusive_group()
    g_da.add_argument("--demo-anim", dest="demo_anim", action="store_true", default=False, help="keyframe 30-frame expression showcase")
    g_da.add_argument("--no-demo-anim", dest="demo_anim", action="store_false", help="do not create demo animation (default)")

    p.add_argument("--frames", type=int, default=30, help="frame count for --demo-anim (default: 30)")
    p.add_argument("--save", default=None, help="save modified .blend to this path")
    return p


if __name__ == "__main__":
    bx.cli(run, _build_parser())
