"""Articulated full-body human base mesh generator with 5-finger hands, joint deformation loops & head stitching (Blender 5.3+).

Constructs a symmetric quad body cage with a capped 24-vertex neck ring. Subdivision
and the chosen head-stitch operation change the final topology. The base includes:
  - Clavicle & sternal jugular notch, sex-dimorphic pectoral/ribcage & V-taper latissimus torso
  - 3 concentric axilla/shoulder deformation loops angled into a configurable A-pose (`--apose-deg 38`)
  - Upper arm, three shaped 12-vertex elbow rings (+Y IK pre-bend), and 5 parallel forearm twist rings
  - Carpal wrist transition into an articulated 5-finger hand (`45°` opposable thumb +thenar web,
    interdigital webs and extra rings at the modeled finger bends)
  - Pelvis with `38°` inguinal crease, gluteal fold, and separated inner-thigh crotch saddle
  - Thigh, three shaped 12-vertex knee rings (-Y IK pre-bend), gastrocnemius calf & malleoli ankle
  - Grounded plantigrade foot (`min_z = 0.0`) with calcaneus heel, medial arch, and 3 ball-bend loops

Integrates directly with `head_builder.py` (`--stitch-head <HeadObj>` welds matching neck rings
1:1 with shape-key transfer, or attempts to lock matched modular boundaries via `part_split.py`), `rigify_build.py`,
`bind_mesh.py`, and `garment.py` (pre-populates `Torso`, `Arms`, `Hands`, `Legs`, `Feet`, `NeckSeam`
utility vertex groups).

Usage:
  blender -b -P body_builder.py -- [--preset athletic_male|athletic_female|stylized_hero|heavy|slender]
      [--name Body] [--height 1.75] [--apose-deg 38] [--stitch-head Head] [--stitch-mode auto|weld|lock]
      [--fit-metarig META_Body] [--subdiv 1] [--uv | --no-uv] [--skin-shader | --no-skin-shader]
      [--save body.blend]
  MCP: import body_builder; print(body_builder.run(preset="athletic_female", height=1.70, subdiv=1))
"""
from __future__ import annotations

from collections import defaultdict
import json
import math
import os
import sys
from typing import Any

import bmesh
import bpy
import numpy as np
from mathutils import Matrix, Quaternion, Vector
from mathutils.geometry import tessellate_polygon

sys.dont_write_bytecode = True  # before the first local import on a raw Blender -P invocation
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bpyx as bx  # noqa: E402

OWNER_ID = "body_builder"

PRESETS: dict[str, dict[str, Any]] = {
    "athletic_male": {
        "shoulder_width": 1.07,
        "chest_width": 1.08,
        "chest_depth": 1.04,
        "bust_prominence": 0.12,
        "waist_width": 0.86,
        "waist_depth": 0.89,
        "hip_width": 0.89,
        "glute_prominence": 0.96,
        "limb_thickness": 1.06,
        "muscle_tone": 1.05,
        "neck_width": 1.08,
        "hand_scale": 1.02,
        "foot_scale": 1.03,
        "skin_base": (0.80, 0.60, 0.50),
    },
    "athletic_female": {
        "shoulder_width": 0.92,
        "chest_width": 0.90,
        "chest_depth": 0.94,
        "bust_prominence": 0.88,
        "waist_width": 0.74,
        "waist_depth": 0.78,
        "hip_width": 1.05,
        "glute_prominence": 1.12,
        "limb_thickness": 0.90,
        "muscle_tone": 0.72,
        "neck_width": 0.86,
        "hand_scale": 0.92,
        "foot_scale": 0.92,
        "skin_base": (0.85, 0.66, 0.57),
    },
    "stylized_hero": {
        "shoulder_width": 1.18,
        "chest_width": 1.15,
        "chest_depth": 1.12,
        "bust_prominence": 0.18,
        "waist_width": 0.78,
        "waist_depth": 0.82,
        "hip_width": 0.92,
        "glute_prominence": 1.00,
        "limb_thickness": 1.14,
        "muscle_tone": 1.22,
        "neck_width": 1.12,
        "hand_scale": 1.08,
        "foot_scale": 1.06,
        "skin_base": (0.82, 0.62, 0.52),
    },
    "heavy": {
        "shoulder_width": 1.10,
        "chest_width": 1.22,
        "chest_depth": 1.28,
        "bust_prominence": 0.35,
        "waist_width": 1.28,
        "waist_depth": 1.36,
        "hip_width": 1.20,
        "glute_prominence": 1.22,
        "limb_thickness": 1.26,
        "muscle_tone": 0.65,
        "neck_width": 1.20,
        "hand_scale": 1.06,
        "foot_scale": 1.05,
        "skin_base": (0.79, 0.59, 0.49),
    },
    "slender": {
        "shoulder_width": 0.88,
        "chest_width": 0.84,
        "chest_depth": 0.84,
        "bust_prominence": 0.32,
        "waist_width": 0.70,
        "waist_depth": 0.74,
        "hip_width": 0.88,
        "glute_prominence": 0.86,
        "limb_thickness": 0.80,
        "muscle_tone": 0.55,
        "neck_width": 0.80,
        "hand_scale": 0.90,
        "foot_scale": 0.90,
        "skin_base": (0.87, 0.69, 0.60),
    },
}


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(v)))


def _lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def _vlerp(a: Vector, b: Vector, t: float) -> Vector:
    return a + (b - a) * t


def _smoothstep(e0: float, e1: float, x: float) -> float:
    if abs(e1 - e0) < 1e-9:
        return 1.0 if x >= e1 else 0.0
    t = _clamp((x - e0) / (e1 - e0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _ensure_owned_mesh(name: str) -> bpy.types.Object:
    existing = bpy.data.objects.get(name)
    if existing is not None:
        if existing.type != "MESH":
            raise ValueError(f"existing object {name!r} has type {existing.type}, expected MESH")
        if existing.get("body_builder_owner") != OWNER_ID:
            raise ValueError(f"refusing to overwrite unowned object {name!r}")
        for md in list(existing.modifiers):
            existing.modifiers.remove(md)
        old_me = existing.data
        if existing.animation_data is not None:
            existing.animation_data_clear()
        me = bpy.data.meshes.new(name)
        existing.data = me
        existing.vertex_groups.clear()
        existing.parent = None
        existing.matrix_parent_inverse.identity()
        existing.matrix_world = Matrix.Identity(4)
        if old_me is not None and old_me.users == 0:
            bpy.data.meshes.remove(old_me)
        if existing.name not in bpy.context.scene.objects:
            bpy.context.scene.collection.objects.link(existing)
        existing["body_builder_owner"] = OWNER_ID
        return existing

    me = bpy.data.meshes.new(name)
    ob = bpy.data.objects.new(name, me)
    bpy.context.scene.collection.objects.link(ob)
    ob.matrix_world = Matrix.Identity(4)
    ob["body_builder_owner"] = OWNER_ID
    return ob


def _ensure_skin_material(name: str, use_sss: bool, rgb: tuple[float, float, float]) -> bpy.types.Material:
    mat_name = f"M_{name}_Skin"
    mat = bpy.data.materials.get(mat_name)
    if mat is not None and mat.get("body_builder_owner") != OWNER_ID:
        mat_name = f"M_{name}_Skin_BB"
        mat = bpy.data.materials.get(mat_name)
    if mat is None:
        mat = bpy.data.materials.new(mat_name)
        mat["body_builder_owner"] = OWNER_ID
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    out.location = (300, 0)
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.location = (0, 0)
    lin = bx.srgb_to_linear(rgb)
    bsdf.inputs["Base Color"].default_value = lin
    bsdf.inputs["Roughness"].default_value = 0.46
    if use_sss:
        if "Subsurface Weight" in bsdf.inputs:
            bsdf.inputs["Subsurface Weight"].default_value = 0.15
        if "Subsurface Scale" in bsdf.inputs:
            bsdf.inputs["Subsurface Scale"].default_value = 0.0035
        if "Subsurface Radius" in bsdf.inputs:
            bsdf.inputs["Subsurface Radius"].default_value = (1.0, 0.35, 0.20)
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])
    return mat


def _set_vw(dlayer, v: bmesh.types.BMVert, gid: int, w: float) -> None:
    if w > 1e-5:
        v[dlayer][gid] = max(float(v[dlayer].get(gid, 0.0)), _clamp(w, 0.0, 1.0))


def _bridge_ring(
    bm: bmesh.types.BMesh,
    r0: list[bmesh.types.BMVert],
    r1: list[bmesh.types.BMVert],
    flip: bool = False,
) -> list[bmesh.types.BMFace]:
    """Connect two closed equal-length vertex rings with pure quads."""
    n = len(r0)
    assert len(r1) == n, f"ring size mismatch: {len(r0)} vs {len(r1)}"
    faces: list[bmesh.types.BMFace] = []
    for k in range(n):
        kn = (k + 1) % n
        verts = (r0[k], r1[k], r1[kn], r0[kn]) if flip else (r0[k], r0[kn], r1[kn], r1[k])
        f = bm.faces.new(verts)
        f.smooth = True
        faces.append(f)
    return faces


def _cap_even_loop_quads(bm: bmesh.types.BMesh, ring: list[bmesh.types.BMVert], flip: bool = False) -> None:
    """Close any 2N-vertex loop with N-1 pure quads (zero triangles, zero n-gons)."""
    m = len(ring)
    assert m >= 4 and m % 2 == 0, f"even ring >=4 required, got {m}"
    half = m // 2
    for k in range(half - 1):
        a, b = ring[k], ring[k + 1]
        c, d = ring[m - 2 - k], ring[m - 1 - k]
        verts = (a, d, c, b) if flip else (a, b, c, d)
        f = bm.faces.new(verts)
        f.smooth = True


def _add_3_to_1_quad_reducer(
    bm: bmesh.types.BMesh,
    b0: bmesh.types.BMVert,
    b3: bmesh.types.BMVert,
    a0: bmesh.types.BMVert,
    a1: bmesh.types.BMVert,
    a2: bmesh.types.BMVert,
    a3: bmesh.types.BMVert,
    dlayer,
    gids: list[int],
    flip: bool = False,
) -> None:
    """Connect 1 proximal edge (b0->b3) to 3 distal edges (a0->a1->a2->a3) using 4 pure quads + 2 interior verts."""
    p_co = 0.42 * b0.co + 0.12 * b3.co + 0.32 * a1.co + 0.14 * a0.co
    q_co = 0.12 * b0.co + 0.42 * b3.co + 0.32 * a2.co + 0.14 * a3.co
    vp = bm.verts.new(p_co)
    vq = bm.verts.new(q_co)
    for gid in gids:
        _set_vw(dlayer, vp, gid, 1.0)
        _set_vw(dlayer, vq, gid, 1.0)
    quads = (
        (b0, vp, a1, a0),
        (vp, vq, a2, a1),
        (vq, b3, a3, a2),
        (b0, b3, vq, vp),
    )
    for qv in quads:
        f = bm.faces.new(tuple(reversed(qv)) if flip else qv)
        f.smooth = True


def _measure_head_neck_profile(head_name: str) -> dict[str, float]:
    """Measure an existing head object's actual bottom neck-rim radii and vertical span before building Body."""
    if head_name not in bpy.data.objects:
        raise KeyError(f"--stitch-head object {head_name!r} not found")
    head_ob = bpy.data.objects[head_name]
    if head_ob.type != "MESH":
        raise TypeError(f"--stitch-head {head_name!r} has type {head_ob.type}, expected MESH")
    mw = head_ob.matrix_world
    pts = [mw @ v.co for v in head_ob.data.vertices]
    if not pts:
        raise ValueError(f"--stitch-head {head_name!r} has 0 vertices")
    h_min_z = min(pt.z for pt in pts)
    h_max_z = max(pt.z for pt in pts)
    rim = [pt for pt in pts if pt.z <= h_min_z + 0.0022]
    if not rim:
        rim = pts
    rx = max(max(abs(pt.x) for pt in rim), 0.042)
    y_lo = min(pt.y for pt in rim)
    y_hi = max(pt.y for pt in rim)
    y_mid = 0.5 * (y_lo + y_hi)
    ry_f = max(y_mid - y_lo, 0.040)
    ry_b = max(y_hi - y_mid, 0.040)
    return {
        "rx": rx,
        "ry_f": ry_f,
        "ry_b": ry_b,
        "span_z": max(h_max_z - h_min_z, 0.18),
    }


def _build_body_params(
    preset_name: str,
    height: float,
    apose_deg: float,
    subdiv: int = 1,
    head_profile: dict[str, float] | None = None,
) -> dict[str, Any]:
    if preset_name not in PRESETS:
        raise ValueError(f"unknown preset {preset_name!r}; valid: {list(PRESETS)}")
    if float(height) < 0.5 or float(height) > 4.0:
        raise ValueError(f"height must be in 0.5..4.0 m, got {height}")
    apose = _clamp(apose_deg, 0.0, 65.0)
    p = dict(PRESETS[preset_name])
    h = float(height)
    s = h / 1.75
    for_head_stitch = head_profile is not None
    cap_comp = 1.125 if subdiv == 1 else (1.150 if subdiv >= 2 else 1.0)
    p["height"] = h
    p["scale"] = s
    p["apose_deg"] = apose
    p["for_head_stitch"] = for_head_stitch
    p["cap_comp"] = cap_comp
    if head_profile is not None:
        p["neck_top_z"] = 0.832 * h
        p["head_neck_rx"] = head_profile["rx"]
        p["head_neck_ry_f"] = head_profile["ry_f"]
        p["head_neck_ry_b"] = head_profile["ry_b"]
    else:
        p["neck_top_z"] = 0.865 * h
        p["head_neck_rx"] = (0.048 * p["neck_width"] + 0.009) * s
        p["head_neck_ry_f"] = (0.046 * p["neck_width"] + 0.007) * s
        p["head_neck_ry_b"] = (0.047 * p["neck_width"] + 0.008) * s
    p["neck_base_z"] = 0.822 * h
    p["shoulder_z"] = 0.810 * h
    p["axilla_z"] = 0.752 * h
    p["crotch_z"] = 0.474 * h
    p["hip_joint_z"] = 0.516 * h
    p["knee_z"] = 0.278 * h
    p["ankle_z"] = 0.062 * h
    return p


def _torso_point(i: int, j: int, p: dict[str, Any]) -> Vector:
    """Compute +X half-torso station (i=0..14 from pelvic base to neck top, j=0..12 front-to-back)."""
    h = p["height"]
    s = p["scale"]
    sw = p["shoulder_width"]
    cw = p["chest_width"]
    cd = p["chest_depth"]
    bust = p["bust_prominence"]
    ww = p["waist_width"]
    wd = p["waist_depth"]
    hw = p["hip_width"]
    glute = p["glute_prominence"]
    nw = p["neck_width"]
    tone = p["muscle_tone"]

    # Balanced anatomical torso azimuth (j=5..8 centered on lateral 90-deg shoulder; 4 even posterior columns j=9..12)
    # smoothly transitioning across i=11..14 into head_builder.py's exact 13 neck-seam azimuths!
    torso_azimuth_deg = (
        0.0, 11.0, 23.0, 38.0, 52.0, 66.0, 82.0, 98.0, 114.0, 131.0, 148.0, 164.0, 180.0
    )
    head_azimuth_deg = (
        0.0, 7.5, 15.5, 25.5, 36.5, 48.0, 60.0, 73.0, 85.0, 96.0, 108.0, 142.0, 180.0
    )
    pelvis_floor_deg = (
        0.0, 4.5, 9.5, 28.0, 48.0, 68.0, 90.0, 112.0, 132.0, 152.0, 170.5, 175.5, 180.0
    )
    if i == 0:
        az_deg = pelvis_floor_deg[j]
    elif i == 1:
        az_deg = _lerp(pelvis_floor_deg[j], torso_azimuth_deg[j], 0.68)
    elif i >= 11:
        neck_blend = _smoothstep(10.8, 13.8, float(i))
        az_deg = _lerp(torso_azimuth_deg[j], head_azimuth_deg[j], neck_blend)
    else:
        az_deg = torso_azimuth_deg[j]

    th = math.radians(az_deg)
    sin_t = math.sin(th)
    cos_t = math.cos(th)  # +1 front (-Y), -1 back (+Y)

    nt_zf = p["neck_top_z"] / h
    n_mid_zf = _lerp(0.822, nt_zf, 0.44 if not p["for_head_stitch"] else 0.56)
    z_table = (
        0.474,     # 0: pelvic floor / sub-trochanteric socket base
        0.498,     # 1: greater trochanter peak / gluteal fold
        0.534,     # 2: gluteus medius / mid pelvis
        0.575,     # 3: iliac crest
        0.618,     # 4: natural waist / navel
        0.658,     # 5: subcostal 10th rib
        0.694,     # 6: xiphoid / inframammary fold
        0.726,     # 7: mid-pectoral / bust apex
        0.752,     # 8: axilla floor (arm window bottom: i=8..11, j=5..8)
        0.773,     # 9: lower shoulder / axillary fold
        0.793,     # 10: glenohumeral shoulder center
        0.810,     # 11: acromion / deltoid top (arm window top)
        0.822,     # 12: diagonal clavicle & mid-trapezius slope
        n_mid_zf,  # 13: lower SCM neck / upper trapezius collar
        nt_zf,     # 14: neck top ring (matches head_builder base_z!)
    )
    z = z_table[i] * h

    # Upright cylindrical SCM Neck / Stitch Collar stations (i = 13..14):
    if i >= 13:
        cap_comp = p["cap_comp"]
        base_rx = p["head_neck_rx"]
        base_ry_f = p["head_neck_ry_f"]
        base_ry_b = p["head_neck_ry_b"]
        if i == 14:
            rx = base_rx * cap_comp
            ry_f = base_ry_f * cap_comp
            ry_b = base_ry_b * cap_comp
        else:
            trap_lat = math.exp(-((az_deg - 92.0) / 40.0) ** 2)
            if p["for_head_stitch"]:
                # Smooth trapezius-to-neck-root collar directly beneath head_builder's 72 mm SCM neck:
                rx = _lerp(base_rx * 1.08, 0.094 * sw * s, 0.46 * trap_lat)
                ry_f = _lerp(base_ry_f * 1.08, 0.068 * cd * s, 0.30)
                ry_b = _lerp(base_ry_b * 1.10, 0.076 * cd * s, 0.35)
                z -= 0.004 * h * trap_lat
            else:
                # Standalone upright lower-mid SCM neck column:
                rx = base_rx * 1.07 + (0.010 * sw * s * trap_lat)
                ry_f = base_ry_f * 1.06
                ry_b = base_ry_b * 1.09 + (0.005 * cd * s * _smoothstep(110.0, 175.0, az_deg))
                z -= 0.003 * h * trap_lat
            if j <= 2:
                z -= 0.004 * h * (1.0 - j / 3.0)
        x = rx * sin_t
        y = (-ry_f * cos_t) if cos_t >= 0.0 else (-ry_b * cos_t)
        if j <= 2 and i == 14:
            y += 0.0028 * s * (1.0 - j / 3.0)
        return Vector((0.0 if j in (0, 12) else x, y, z))

    # Diagonal Clavicle & Trapezius Base Slope (i == 12):
    if i == 12:
        lat_bell = math.exp(-((az_deg - 86.0) / 46.0) ** 2)
        rx = _lerp(0.068 * nw, 0.128 * sw, lat_bell) * s
        ry_f = _lerp(0.074, 0.084, 1.0 - 0.35 * lat_bell) * cd * s
        ry_b = _lerp(0.082, 0.092, 1.0 - 0.25 * lat_bell) * cd * s
        x = rx * sin_t
        y = (-ry_f * cos_t) if cos_t >= 0.0 else (-ry_b * cos_t)
        # Anatomical slope: lower at sternal jugular notch & lateral acromial approach, higher at C7 trapezius ridge!
        z += (-0.008 * (1.0 - j / 3.0) if j <= 2 else 0.0) * h
        z -= 0.006 * lat_bell * h
        z += (0.007 * _smoothstep(115.0, 175.0, az_deg)) * h
        if j <= 2:
            y += 0.005 * s * (1.0 - j / 2.5)
        elif 3 <= j <= 6:
            y -= 0.0035 * s * tone
        return Vector((0.0 if j in (0, 12) else x, y, z))

    # Main Torso & Pelvis Envelope (i = 0..11) — continuous waist -> iliac -> trochanter -> thigh silhouette!
    rx_by_i = (
        0.170 * hw,  # 0: sub-trochanteric lateral socket rim (NO inward doll-hip pinch!)
        0.173 * hw,  # 1: greater trochanter peak
        0.169 * hw,  # 2: gluteus medius / mid pelvis
        0.158 * hw,  # 3: iliac crest
        0.146 * ww,  # 4: natural waist (athletic taper, never wasp-pinched)
        0.152 * _lerp(ww, cw, 0.52),  # 5: subcostal 10th rib / external oblique
        0.162 * cw,  # 6: xiphoid / lower latissimus
        0.170 * cw,  # 7: mid-chest / latissimus flare
        0.171 * _lerp(cw, sw, 0.50),  # 8: axilla floor
        0.174 * sw,  # 9: lower shoulder
        0.176 * sw,  # 10: glenohumeral shoulder
        0.166 * sw,  # 11: acromion crest
    )[i] * s

    ry_front_by_i = (
        0.084 * wd,  # 0: pubic symphysis
        0.091 * wd,  # 1: flat lower hypogastric (taut, never pear-bellied!)
        0.095 * wd,  # 2: lower rectus abdominis
        0.097 * wd,  # 3: infra-umbilical
        0.098 * wd,  # 4: navel
        0.105 * _lerp(wd, cd, 0.55),  # 5: upper abs / costal arch
        0.114 * cd,  # 6: inframammary / lower pec
        0.121 * cd,  # 7: mid-pec / bust
        0.116 * cd,  # 8: upper chest
        0.109 * cd,  # 9: subclavicular
        0.100 * cd,  # 10: upper pectoral-clavicular
        0.089 * cd,  # 11: acromial front
    )[i] * s

    ry_back_by_i = (
        0.096 * glute,  # 0: lower infragluteal base
        0.130 * glute,  # 1: gluteal fold fullness
        0.136 * glute,  # 2: gluteus maximus peak
        0.114 * glute,  # 3: upper glute / sacrum
        0.094 * wd,     # 4: lumbar lordosis hollow!
        0.102 * _lerp(wd, cd, 0.50),  # 5: lower thoracic back
        0.112 * cd,     # 6: mid-back / latissimus
        0.120 * cd,     # 7: scapular lower angle
        0.121 * cd,     # 8: scapular body
        0.116 * cd,     # 9: scapular spine
        0.108 * cd,     # 10: supraspinatus
        0.096 * cd,     # 11: acromial rear
    )[i] * s

    # Anatomical ribcage/pelvis superellipse blend:
    x = rx_by_i * (sin_t ** 0.92 if sin_t > 0.0 else 0.0)
    y_c = 0.005 * s if 4 <= i <= 6 else 0.0
    y = y_c + ((-ry_front_by_i * (cos_t ** 0.92)) if cos_t >= 0.0 else (ry_back_by_i * ((-cos_t) ** 0.92)))

    # Crisp inverted-V perineal rail at i=0 (j=1,2 front & j=10,11 back) so inner thighs meet with natural adductor fullness!
    if i == 0:
        if j in (1, 11):
            x = 0.0035 * s
            z += 0.004 * h
        elif j in (2, 10):
            x = 0.0075 * s
            z += 0.002 * h
    elif i == 1 and j in (1, 11):
        x = min(x, 0.016 * s)

    # Trapezius / acromion slope on i=11: higher toward medial collar/rear trapezius, crisp acromion laterally!
    if i == 11:
        if j <= 4:
            z += 0.007 * h * (1.0 - j / 4.5)
        elif j >= 9:
            z += 0.010 * h * ((j - 8.5) / 3.5)

    # 1. Sternum & Linea Alba furrow (j=0) + Pectoralis / Bust volume (i=6..8, j=1..4):
    if j == 0 and 4 <= i <= 9:
        y += 0.0045 * s * tone
    if i in (6, 7, 8) and 1 <= j <= 4:
        pec_u = math.sin(((j - 0.5) / 4.0) * math.pi)
        if bust > 0.45:
            row_w = 1.0 if i == 7 else (0.38 if i == 8 else 0.18)
            y -= (0.028 * bust * pec_u * row_w) * s
            if i == 7:
                z -= 0.005 * bust * pec_u * s
        else:
            row_w = 0.85 if i == 7 else (0.65 if i == 8 else 0.35)
            y -= (0.011 * tone * pec_u * row_w) * s

    # 2. Posterior spinous furrow (j=12, i=3..10) & Gluteal cleft (j=12, i=0..2):
    if j == 12:
        if i <= 2:
            y -= 0.018 * glute * s * (1.0 - 0.25 * i)
        elif i <= 10:
            y -= 0.005 * tone * s

    # 3. Gentle anatomical inguinal rise on i=0..1 (subtle ~18-deg rise toward lateral trochanter, zero socket pinch!):
    if i in (0, 1) and 3 <= j <= 9:
        lat_u = math.sin(((j - 2.0) / 8.0) * math.pi)
        z += (0.015 if i == 0 else 0.007) * h * lat_u

    if j in (0, 12):
        x = 0.0
    return Vector((x, y, z))


def _attach_leg_and_foot(
    bm: bmesh.types.BMesh,
    socket_ring: list[bmesh.types.BMVert],
    p: dict[str, Any],
    dlayer,
    gids: dict[str, int],
) -> dict[str, list[float]]:
    """Extrude 12-vert leg smoothly from hip socket down through adductor thigh, 3-loop knee, calf, ankle & Z=0 foot."""
    h = p["height"]
    s = p["scale"]
    lt = p["limb_thickness"]
    tone = p["muscle_tone"]
    fs = p["foot_scale"]

    ank_x = 0.082 * s * _lerp(1.0, p["hip_width"], 0.35)
    hip_z = p["hip_joint_z"]
    knee_z = p["knee_z"]
    ank_z = p["ankle_z"]
    knee_y = -0.018 * h  # forward (-Y) IK pre-bend for deterministic Rigify pole!
    ank_y = 0.008 * h

    # Canonical 12-angle cross-section: k=0 front (-Y), k=3 lateral (+X), k=6 back (+Y), k=9 medial (-X).
    def sort_ring_12(verts: list[bmesh.types.BMVert]) -> list[bmesh.types.BMVert]:
        c = sum((v.co for v in verts), Vector()) / float(len(verts))
        return sorted(verts, key=lambda v: math.atan2(v.co.x - c.x, -(v.co.y - c.y)) % (2.0 * math.pi))

    ring_prev = sort_ring_12(socket_ring)
    i_front = min(range(12), key=lambda idx: ring_prev[idx].co.y)
    ring_prev = ring_prev[i_front:] + ring_prev[:i_front]

    # Read exact lateral & medial bounds of the hip socket so outer thigh flows monotonically from greater trochanter
    # with ZERO lateral ballooning, while upper-medial adductors fill the inner thigh organically!
    sock_lat_x = max(v.co.x for v in ring_prev)
    sock_front_y = min(v.co.y for v in ring_prev)
    sock_back_y = max(v.co.y for v in ring_prev)
    sock_cy = 0.5 * (sock_front_y + sock_back_y)
    sock_ry = 0.5 * (sock_back_y - sock_front_y)

    knee_cx = _lerp(0.5 * (sock_lat_x + 0.015 * s), ank_x, 0.42)
    knee_rx = 0.053 * lt * s
    knee_lat_x = knee_cx + knee_rx
    knee_med_x = knee_cx - knee_rx
    leg_x = 0.5 * (sock_lat_x * 0.96 + 0.015 * s)

    # Upper/mid/lower thigh bounds (x_med, x_lat) guaranteeing smooth outer trochanter->knee silhouette & adductor fullness:
    th0_lat = _lerp(sock_lat_x, knee_lat_x, 0.11)
    th0_med = 0.0055 * s
    th1_lat = _lerp(sock_lat_x, knee_lat_x, 0.36) + 0.0025 * tone * lt * s
    th1_med = _lerp(0.0085 * s, knee_med_x, 0.24)
    th2_lat = _lerp(sock_lat_x, knee_lat_x, 0.70)
    th2_med = _lerp(0.0110 * s, knee_med_x, 0.65)

    # Leg stations: (u_hip_to_ank, z, cx, cy, rx, ry_f, ry_b, group_name)
    leg_specs = (
        (0.08, _lerp(hip_z, knee_z, 0.26), 0.5 * (th0_lat + th0_med), _lerp(sock_cy, knee_y, 0.16), 0.5 * (th0_lat - th0_med), _lerp(sock_ry * 0.96, 0.080 * lt * s, 0.45), _lerp(sock_ry * 1.02, 0.090 * lt * s, 0.45), "Legs"),
        (0.22, _lerp(hip_z, knee_z, 0.50), 0.5 * (th1_lat + th1_med), _lerp(sock_cy, knee_y, 0.42), 0.5 * (th1_lat - th1_med), 0.076 * lt * s, 0.082 * lt * s, "Legs"),
        (0.36, _lerp(hip_z, knee_z, 0.74), 0.5 * (th2_lat + th2_med), _lerp(sock_cy, knee_y, 0.72), 0.5 * (th2_lat - th2_med), 0.066 * lt * s, 0.068 * lt * s, "Legs"),
        # Three equal-count knee rings; spacing changes, connectivity does not:
        (0.46, knee_z + 0.022 * h, _lerp(knee_cx, ank_x, 0.00), knee_y + 0.002 * h, 0.055 * lt * s, 0.057 * s, 0.055 * lt * s, "Legs"),
        (0.50, knee_z,             _lerp(knee_cx, ank_x, 0.06), knee_y,             0.053 * lt * s, 0.058 * s, 0.052 * lt * s, "Legs"),
        (0.54, knee_z - 0.022 * h, _lerp(knee_cx, ank_x, 0.12), knee_y + 0.003 * h, 0.051 * lt * s, 0.054 * s, 0.053 * lt * s, "Legs"),
        # Calf (gastrocnemius bulge at upper-mid shin tapering to crisp Achilles):
        (0.66, _lerp(knee_z, ank_z, 0.34), _lerp(knee_cx, ank_x, 0.36), _lerp(knee_y, ank_y, 0.38), 0.056 * lt * s, 0.053 * lt * s, 0.067 * lt * (0.9 + 0.1 * tone) * s, "Legs"),
        (0.78, _lerp(knee_z, ank_z, 0.58), _lerp(knee_cx, ank_x, 0.64), _lerp(knee_y, ank_y, 0.65), 0.048 * lt * s, 0.046 * lt * s, 0.055 * lt * s, "Legs"),
        (0.90, _lerp(knee_z, ank_z, 0.82), _lerp(knee_cx, ank_x, 0.88), _lerp(knee_y, ank_y, 0.88), 0.039 * lt * s, 0.041 * s, 0.043 * s, "Legs"),
        # Ankle malleoli (2 loops: supra-malleolar & malleolar):
        (0.97, ank_z + 0.016 * h, ank_x, ank_y, 0.038 * fs * s, 0.042 * fs * s, 0.044 * fs * s, "Legs"),
        (1.00, ank_z,             ank_x, ank_y, 0.041 * fs * s, 0.045 * fs * s, 0.047 * fs * s, "Feet"),
    )

    for idx_s, (_, sz, cx, cy, rx, ry_f, ry_b, gname) in enumerate(leg_specs):
        cur_ring: list[bmesh.types.BMVert] = []
        for k in range(12):
            ang = k * (2.0 * math.pi / 12.0)
            st = math.sin(ang)   # +1 lateral (+X), -1 medial (-X)
            ct = -math.cos(ang)  # -1 front (-Y), +1 back (+Y)
            px = cx + rx * st
            py = cy + (ry_f * ct if ct < 0.0 else ry_b * ct)
            pz = sz
            # Narrow the posterior spacing and shape the patella without terminating edge strips.
            if idx_s == 3 and ct > 0.2:
                pz -= 0.007 * h * ct
            elif idx_s == 5 and ct > 0.2:
                pz += 0.007 * h * ct
            elif idx_s == 4 and ct < -0.4:
                py -= 0.004 * s * (-ct)
            # Anatomical malleoli: medial malleolus slightly higher (+4 mm) than lateral malleolus (-3 mm)!
            if idx_s == 10 and abs(st) > 0.8:
                pz += (-0.003 * s if st > 0.0 else 0.004 * s)
            v = bm.verts.new(Vector((px, py, pz)))
            _set_vw(dlayer, v, gids[gname], 1.0)
            cur_ring.append(v)
        _bridge_ring(bm, ring_prev, cur_ring, flip=True)
        ring_prev = cur_ring

    # Grounded Plantigrade Foot (turns smoothly from ankle ring down/forward along -Y with Z=0 sole!):
    # Keep 12-vertex cross-section ordered around foot shaft (-Y forward):
    # Note at ankle: k=0 is front (-Y/dorsum), k=3 is lateral (+X), k=6 is back (+Y/heel-sole), k=9 is medial (-X)!
    # As the tube bends 90 deg forward (-Y), k=10,11,0,1,2 form the 5-vert DORSUM (+Z), k=3 is LATERAL (+X),
    # k=4,5,6,7,8 form the 5-vert PLANTAR SOLE (Z = 0.0!), and k=9 is MEDIAL (-X)!
    foot_len = 0.148 * h * fs
    heel_back_y = ank_y + 0.044 * h * fs
    ball_y = ank_y - 0.56 * foot_len
    toe_tip_y = ank_y - 0.88 * foot_len

    # Foot stations: (y_dorsum_c, y_sole_c, z_dorsum, z_arch_medial, half_w, hallux_bias)
    foot_stations = (
        # 0: Sub-talar / calcaneus heel transition (grounds heel cleanly on Z = 0.0!)
        (_lerp(ank_y - 0.032 * h * fs, ball_y, 0.12), heel_back_y * 0.82, 0.044 * h * fs, 0.0, 0.038 * fs * s, 0.0),
        # 1: Midfoot navicular instep (medial longitudinal arch subtly lifted 3.5 mm, lateral border on Z = 0.0!)
        (_lerp(ank_y - 0.032 * h * fs, ball_y, 0.52), _lerp(heel_back_y * 0.45, ball_y, 0.46), 0.034 * h * fs, 0.0035 * s, 0.043 * fs * s, 0.002 * s),
        # 2, 3, 4: 3-loop Metatarsophalangeal Ball-of-Foot Bend Zone!
        (ball_y + 0.014 * h * fs, ball_y + 0.014 * h * fs, 0.025 * h * fs, 0.001 * s, 0.048 * fs * s, 0.004 * s),
        (ball_y,                  ball_y,                  0.022 * h * fs, 0.0,       0.050 * fs * s, 0.005 * s),
        (ball_y - 0.014 * h * fs, ball_y - 0.014 * h * fs, 0.019 * h * fs, 0.0,       0.049 * fs * s, 0.005 * s),
        # 5: Mid-toe box
        (_lerp(ball_y, toe_tip_y, 0.62), _lerp(ball_y, toe_tip_y, 0.62), 0.015 * h * fs, 0.0, 0.044 * fs * s, 0.006 * s),
        # 6: Rounded distal toe tip rim
        (toe_tip_y, toe_tip_y + 0.003 * s, 0.010 * h * fs, 0.0, 0.034 * fs * s, 0.006 * s),
    )

    # Pre-defined cross-section profile around k=0..11 (u_x in [-1..+1], is_sole, arch_factor):
    # k=0: dorsum center (u_x=0, top)
    # k=1: dorsum-lat1 (+0.48, top)
    # k=2: dorsum-lat2 (+0.86, upper-lat)
    # k=3: lateral border (+1.00, mid-low)
    # k=4: sole-lat2 (+0.82, sole Z=0)
    # k=5: sole-lat1 (+0.42, sole Z=0)
    # k=6: sole-center (0.00, sole Z=0)
    # k=7: sole-med1 (-0.42, sole Z=0 / arch)
    # k=8: sole-med2 (-0.82, sole Z=0 / arch)
    # k=9: medial border (-1.00, mid-low)
    # k=10: dorsum-med2 (-0.86, upper-med)
    # k=11: dorsum-med1 (-0.48, top)
    sec_12 = (
        (0.00,  1.00, False, 0.0),   # 0
        (0.48,  0.94, False, 0.0),   # 1
        (0.86,  0.72, False, 0.0),   # 2
        (1.00,  0.34, False, 0.0),   # 3
        (0.82,  0.00, True,  0.0),   # 4
        (0.42,  0.00, True,  0.15),  # 5
        (0.00,  0.00, True,  0.45),  # 6
        (-0.42, 0.00, True,  0.80),  # 7
        (-0.82, 0.00, True,  1.00),  # 8
        (-1.00, 0.36, False, 0.60),  # 9
        (-0.86, 0.76, False, 0.20),  # 10
        (-0.48, 0.96, False, 0.0),   # 11
    )

    for st_i, (yd, ys, zd, z_arch, hw, h_bias) in enumerate(foot_stations):
        f_ring: list[bmesh.types.BMVert] = []
        for k, (ux, uz_f, is_sole, arch_w) in enumerate(sec_12):
            # Subtle natural big-toe (medial -X on +X left foot) forward lead on distal toe box:
            med_lead = (-0.005 * s * (1.0 - (ux + 1.0) * 0.5)) if st_i >= 4 else 0.0
            px = ank_x - h_bias + ux * hw
            if st_i == 0 and k in (5, 6, 7):
                # Posterior calcaneus heel curve at station 0:
                py = heel_back_y
            else:
                py = _lerp(yd, ys, 1.0 - uz_f) + med_lead
            pz = (z_arch * arch_w) if is_sole else max(zd * uz_f, 0.0035 * s)
            v = bm.verts.new(Vector((px, py, pz)))
            _set_vw(dlayer, v, gids["Feet"], 1.0)
            f_ring.append(v)
        _bridge_ring(bm, ring_prev, f_ring, flip=True)
        ring_prev = f_ring

    # Cap 12-vert distal toe box cleanly with 5 pure quads (re-centered at dorsum/sole split k=3..9):
    cap_order = ring_prev[3:] + ring_prev[:3]
    _cap_even_loop_quads(bm, cap_order, flip=True)

    return {
        "hip_l": [round(leg_x, 5), 0.0, round(hip_z, 5)],
        "knee_l": [round(_lerp(leg_x, ank_x, 0.50), 5), round(knee_y, 5), round(knee_z, 5)],
        "ankle_l": [round(ank_x, 5), round(ank_y, 5), round(ank_z, 5)],
        "ball_l": [round(ank_x, 5), round(ball_y, 5), round(0.012 * h * fs, 5)],
        "toe_l": [round(ank_x, 5), round(toe_tip_y, 5), round(0.006 * h * fs, 5)],
    }


def _build_finger_tube(
    bm: bmesh.types.BMesh,
    base_ring_8: list[bmesh.types.BMVert],
    axis_dir: Vector,
    up_dir: Vector,
    side_dir: Vector,
    length: float,
    r_width: float,
    r_thick: float,
    dlayer,
    gid_hand: int,
) -> list[list[float]]:
    """Extrude an 8-vert finger with 3 knuckle loops at MCP, PIP, DIP and a 3-quad rounded fingertip cap."""
    # base_ring_8 ordered around (side_dir, up_dir) so _bridge_ring(prev, cur, flip=False) has outward normals!
    # Check base winding against axis_dir so normals are guaranteed outward regardless of side/thumb angle:
    c0 = sum((v.co for v in base_ring_8), Vector()) / 8.0
    area_vec = Vector((0.0, 0.0, 0.0))
    for k in range(8):
        area_vec += (base_ring_8[k].co - c0).cross(base_ring_8[(k + 1) % 8].co - c0)
    need_flip = area_vec.dot(axis_dir) < 0.0

    # Align index 0 to dorsal-left (-side_dir, +up_dir) for consistent dorsal knuckle & palmar pad shaping:
    # 8 slots around cross-section:
    #   0: dorsal-left (-0.75 side, +0.92 up)
    #   1: dorsal-mid  ( 0.00 side, +1.00 up)
    #   2: dorsal-right(+0.75 side, +0.92 up)
    #   3: mid-right   (+1.00 side, +0.05 up)
    #   4: palmar-right(+0.78 side, -0.92 up)
    #   5: palmar-mid  ( 0.00 side, -1.00 up)
    #   6: palmar-left (-0.78 side, -0.92 up)
    #   7: mid-left    (-1.00 side, +0.05 up)
    best_i0 = max(
        range(8),
        key=lambda idx: (base_ring_8[idx].co - c0).normalized().dot((-0.65 * side_dir + 0.75 * up_dir).normalized()),
    )
    ring_prev = base_ring_8[best_i0:] + base_ring_8[:best_i0]
    if need_flip:
        ring_prev = [ring_prev[0]] + list(reversed(ring_prev[1:]))

    sec_8 = (
        (-0.74,  0.90),
        ( 0.00,  1.00),
        ( 0.74,  0.90),
        ( 1.00,  0.04),
        ( 0.76, -0.92),
        ( 0.00, -1.00),
        (-0.76, -0.92),
        (-1.00,  0.04),
    )

    # 3 joints along finger: MCP at u=0.06 (3 base loops: 0.04, 0.09, 0.14),
    # PIP at u=0.46 (3 loops: 0.41, 0.46, 0.51), DIP at u=0.76 (3 loops: 0.72, 0.76, 0.80), tip at 0.94, 1.00!
    u_stations = (
        (0.05, 1.00, True),   # MCP loop 2 (base_ring_8 is MCP loop 1)
        (0.11, 0.98, False),  # MCP loop 3
        (0.26, 0.94, False),  # proximal phalanx shaft
        (0.41, 0.91, False),  # PIP loop 1
        (0.46, 0.93, True),   # PIP loop 2 (knuckle peak!)
        (0.51, 0.89, False),  # PIP loop 3
        (0.62, 0.86, False),  # middle phalanx shaft
        (0.72, 0.83, False),  # DIP loop 1
        (0.76, 0.84, True),   # DIP loop 2 (distal knuckle!)
        (0.81, 0.80, False),  # DIP loop 3
        (0.92, 0.73, False),  # nailbed / distal pad
        (1.00, 0.52, False),  # rounded fingertip rim
    )

    # Slight natural relaxed 6-deg curl across phalanges for clean IK/fist flexion:
    cur_pos = c0.copy()
    cur_ax = axis_dir.normalized()
    cur_up = up_dir.normalized()
    prev_u = 0.0
    knuckle_pts: list[list[float]] = [[round(c0.x, 5), round(c0.y, 5), round(c0.z, 5)]]

    for u, taper, is_knuckle in u_stations:
        du = u - prev_u
        if u in (0.46, 0.76):
            q_curl = Quaternion(side_dir, math.radians(4.0))
            cur_ax = (q_curl @ cur_ax).normalized()
            cur_up = (q_curl @ cur_up).normalized()
        cur_pos = cur_pos + cur_ax * (du * length)
        prev_u = u
        if u in (0.46, 0.76, 1.00):
            # Bias knuckle bone landmark slightly dorsal (+15% r_thick) per game rigging craft!
            kp = cur_pos + (cur_up * (0.15 * r_thick) if u < 0.99 else Vector())
            knuckle_pts.append([round(kp.x, 5), round(kp.y, 5), round(kp.z, 5)])

        rw = r_width * taper * (1.04 if is_knuckle else 1.0)
        rt = r_thick * taper
        ring_cur: list[bmesh.types.BMVert] = []
        for si, (us, uu) in enumerate(sec_8):
            dorsal_boost = (0.08 * rt) if (is_knuckle and uu > 0.5) else 0.0
            palmar_pad = (0.06 * rt) if (not is_knuckle and uu < -0.5 and 0.15 < u < 0.95) else 0.0
            nail_flat = (-0.06 * rt) if (u >= 0.85 and uu > 0.6) else 0.0
            pt = (
                cur_pos
                + side_dir * (us * rw)
                + cur_up * (uu * rt + dorsal_boost - palmar_pad + nail_flat)
            )
            v = bm.verts.new(pt)
            _set_vw(dlayer, v, gid_hand, 1.0)
            ring_cur.append(v)
        _bridge_ring(bm, ring_prev, ring_cur, flip=False)
        ring_prev = ring_cur

    # Cap 8-vert fingertip with 3 pure quads:
    _cap_even_loop_quads(bm, ring_prev, flip=False)
    return knuckle_pts


def _attach_arm_and_hand(
    bm: bmesh.types.BMesh,
    arm_socket_12: list[bmesh.types.BMVert],
    p: dict[str, Any],
    dlayer,
    gids: dict[str, int],
) -> dict[str, Any]:
    """Extrude 12-vert shoulder/arm at `--apose-deg` through 3-loop elbow, 5 forearm twist rings, and 5-finger hand."""
    h = p["height"]
    s = p["scale"]
    lt = p["limb_thickness"]
    tone = p["muscle_tone"]
    hs = p["hand_scale"]
    apose_rad = math.radians(p["apose_deg"])

    # Arm local coordinate frame in A-pose (+X_arm down shaft toward wrist, +Z_arm dorsal/up, -Y_arm anterior/front):
    arm_dir = Vector((math.cos(apose_rad), 0.0, -math.sin(apose_rad))).normalized()
    up_arm = Vector((math.sin(apose_rad), 0.0, math.cos(apose_rad))).normalized()
    front_arm = Vector((0.0, -1.0, 0.0))  # anterior (-Y); note arm_dir x up_arm = (0, -1, 0)? Wait:
    # Check right-handedness: (cos,0,-sin) x (-Y=(0,-1,0)) = (-sin, 0, -cos) = -up_arm;
    # so (-Y) x (+up_arm) = (-cos, 0, +sin) = -arm_dir; (+up_arm) x (-Y) = +arm_dir!
    # Thus around +arm_dir, angle k from front_arm (-Y) -> up_arm -> back_arm (+Y) -> down_arm (-up_arm):
    # (front_arm).cross(up_arm) = (0,-1,0) x (sin,0,cos) = (-cos, 0, -sin)? Wait:
    # (-1)*cos - 0 = -cos in X; 0*sin - 0 = 0 in Y; 0 - (-1)*sin = +sin in Z -> (-cos, 0, +sin) = -arm_dir!
    # Therefore CCW around +arm_dir (so _bridge_ring(prev, cur, flip=False) has OUTWARD normals!) goes:
    # k=0: front (-Y) -> k=3: down (-up_arm / axilla!) -> k=6: back (+Y) -> k=9: up (+up_arm / deltoid!)!

    c_sock = sum((v.co for v in arm_socket_12), Vector()) / 12.0

    def sort_arm_ring_12(verts: list[bmesh.types.BMVert]) -> list[bmesh.types.BMVert]:
        c = sum((v.co for v in verts), Vector()) / float(len(verts))
        def ang_fn(v: bmesh.types.BMVert) -> float:
            rel = v.co - c
            u_f = rel.dot(front_arm)
            u_d = rel.dot(-up_arm)
            return math.atan2(u_d, u_f) % (2.0 * math.pi)
        ordered = sorted(verts, key=ang_fn)
        # Verify outward normal sign against +arm_dir:
        area_v = Vector((0.0, 0.0, 0.0))
        for k in range(12):
            area_v += (ordered[k].co - c).cross(ordered[(k + 1) % 12].co - c)
        if area_v.dot(arm_dir) < 0.0:
            ordered = [ordered[0]] + list(reversed(ordered[1:]))
        return ordered

    ring_prev = sort_arm_ring_12(arm_socket_12)
    sock_ring_co = [v.co.copy() for v in ring_prev]
    sock_r_fb = max(0.5 * (max(v.co.y for v in ring_prev) - min(v.co.y for v in ring_prev)), 0.045 * s)
    sock_r_ud = max(0.5 * (max((v.co - c_sock).dot(up_arm) for v in ring_prev) - min((v.co - c_sock).dot(up_arm) for v in ring_prev)), 0.044 * s)

    sh_pos = c_sock + arm_dir * (0.011 * h) - up_arm * (0.002 * h)
    upper_len = 0.168 * h
    fore_len = 0.146 * h
    elb_bend = Vector((0.0, 0.020 * h, 0.0))  # +Y posterior IK pre-bend at elbow!
    elb_pos = sh_pos + arm_dir * upper_len + elb_bend
    wrist_pos = elb_pos + arm_dir * fore_len - elb_bend * 0.85

    # Arm stations: 3 Axilla/Deltoid loops (smoothly blended from socket, zero stuck-on shoulder balls!) +
    # Upper Arm + 3 shaped elbow rings + 5 Forearm Twist loops + 2 Wrist loops!
    arm_stations = (
        (sh_pos,                          _lerp(sock_r_fb, 0.050 * lt * s, 0.45), _lerp(sock_r_ud, 0.052 * lt * s, 0.45), "axilla_1"),
        (sh_pos + arm_dir * (0.022 * h), _lerp(sock_r_fb, 0.049 * lt * s, 0.80), _lerp(sock_r_ud, 0.051 * lt * s, 0.80), "axilla_2"),
        (sh_pos + arm_dir * (0.048 * h), 0.049 * lt * (0.95 + 0.08 * tone) * s, 0.050 * lt * s, "deltoid"),
        # Upper Arm (biceps / triceps):
        (_vlerp(sh_pos, elb_pos, 0.52), 0.046 * lt * (0.94 + 0.10 * tone) * s, 0.047 * lt * s, "bicep"),
        (_vlerp(sh_pos, elb_pos, 0.78), 0.041 * lt * s, 0.042 * lt * s, "dist_hum"),
        # Three 12-vertex elbow rings; shape the inner crease and outer elbow:
        (elb_pos - arm_dir * (0.018 * h), 0.039 * lt * s, 0.040 * lt * s, "elbow_pre"),
        (elb_pos,                         0.038 * lt * s, 0.039 * lt * s, "elbow_mid"),
        (elb_pos + arm_dir * (0.018 * h), 0.040 * lt * s, 0.041 * lt * s, "elbow_post"),
        # 5 Parallel Forearm Twist Rings (proximal brachioradialis fullness -> slender distal wrist!):
        (_vlerp(elb_pos, wrist_pos, 0.24), 0.043 * lt * (0.95 + 0.08 * tone) * s, 0.041 * lt * s, "fore_1"),
        (_vlerp(elb_pos, wrist_pos, 0.42), 0.039 * lt * s, 0.037 * lt * s, "fore_2"),
        (_vlerp(elb_pos, wrist_pos, 0.60), 0.034 * lt * s, 0.032 * lt * s, "fore_3"),
        (_vlerp(elb_pos, wrist_pos, 0.78), 0.030 * lt * s, 0.027 * lt * s, "fore_4"),
        (_vlerp(elb_pos, wrist_pos, 0.91), 0.028 * hs * s, 0.022 * hs * s, "fore_5"),
        # 2 Carpal Wrist Crease Loops (pronated natural game rest: dorsal faces +up_arm, radial faces -Y!):
        (wrist_pos,                        0.029 * hs * s, 0.020 * hs * s, "wrist_1"),
        (wrist_pos + arm_dir * (0.010 * h), 0.031 * hs * s, 0.020 * hs * s, "wrist_2"),
    )

    for center, r_fb, r_ud, tag in arm_stations:
        cur_ring: list[bmesh.types.BMVert] = []
        gid_use = gids["Hands"] if tag == "wrist_2" else gids["Arms"]
        sock_w = 0.45 if tag == "axilla_1" else (0.15 if tag == "axilla_2" else 0.0)
        for k in range(12):
            ang = k * (2.0 * math.pi / 12.0)
            cf = math.cos(ang)  # +1 front (-Y / radial), -1 back (+Y / ulnar)
            sd = math.sin(ang)  # +1 down (-up_arm / palmar), -1 up (+up_arm / dorsal)
            pt_cyl = center + front_arm * (cf * r_fb) + (-up_arm) * (sd * r_ud)
            if sock_w > 0.0:
                pt_sock = sock_ring_co[k] + arm_dir * ((center - c_sock).dot(arm_dir))
                pt = _vlerp(pt_cyl, pt_sock, sock_w)
            else:
                pt = pt_cyl
            # Subtle lateral deltoid fullness (never rising above clavicle slope!):
            if tag == "deltoid" and sd < -0.25:
                pt += up_arm * (0.003 * tone * (-sd) * s)
            # Shift ring coordinates on the inner and outer bend; no pole reduction here:
            if tag == "elbow_pre" and cf > 0.25:
                pt += arm_dir * (0.005 * h * cf)
            elif tag == "elbow_post" and cf > 0.25:
                pt -= arm_dir * (0.005 * h * cf)
            elif tag == "elbow_mid" and cf < -0.5:
                pt -= front_arm * (0.005 * s * (-cf))
            v = bm.verts.new(pt)
            _set_vw(dlayer, v, gid_use, 1.0)
            cur_ring.append(v)
        _bridge_ring(bm, ring_prev, cur_ring, flip=False)
        ring_prev = cur_ring

    # ==========================================================================
    # ARTICULATED 5-FINGER HAND (12-vert Wrist -> 20-vert Carpal Grid -> 5 Octagonal Fingers!)
    # ==========================================================================
    # Hand coordinate axes:
    #   +arm_dir  : distal along middle metacarpal
    #   +front_arm: radial (-Y, toward Thumb / Index!)
    #   -front_arm: ulnar  (+Y, toward Pinky!)
    #   +up_arm   : dorsal (back of hand!)
    #   -up_arm   : palmar (palm!)
    palm_len = 0.052 * h * hs
    palm_hw = 0.041 * hs * s   # half-width from center to Index/Pinky outer border
    palm_ht = 0.0135 * hs * s  # half-thickness dorsal/palmar

    # Build a 3D Metacarpal Grid G[m][u][v] for m=0..3 (carpal base -> thumb start -> thumb end -> MCP arch),
    # u=0..7 (0=radial/Index border -> 7=ulnar/Pinky border), v=0..3 (0=palmar -> 3=dorsal):
    # Note the outer perimeter of m=0 has 2*(7+3) = 20 vertices:
    #   Radial   (u=0, v=0->3): 3 edges (palmar -> dorsal)
    #   Dorsal   (v=3, u=0->7): 7 edges (radial -> ulnar)
    #   Ulnar    (u=7, v=3->0): 3 edges (dorsal -> palmar)
    #   Palmar   (v=0, u=7->0): 7 edges (ulnar -> radial)
    # Check orientation around +arm_dir:
    #   Radial (+front_arm) -> Dorsal (+up_arm) -> Ulnar (-front_arm) -> Palmar (-up_arm):
    #   In our wrist ring: k=0 is Radial (+front_arm, 0), k=3 is Palmar (0, -up_arm), k=6 is Ulnar (-front_arm, 0), k=9 is Dorsal (0, +up_arm)!
    #   So going CCW in the SAME direction as `ring_prev` (k=0..11):
    #     k=0 -> k=1 (Radial, 1 edge) -> k=1..6 (Palmar, 5 edges: radial->ulnar) -> k=6..7 (Ulnar, 1 edge) -> k=7..12/0 (Dorsal, 5 edges: ulnar->radial)!
    #   Let's rotate `ring_prev` by -0.5 step (aligning wrist vertices cleanly to those 4 sides):
    wrist_12 = ring_prev  # k=0..11

    palm_origin = wrist_pos + arm_dir * (0.018 * h * hs)
    pgrid: list[list[list[bmesh.types.BMVert | None]]] = [
        [[None] * 4 for _ in range(8)] for _ in range(4)
    ]

    m_fracs = (0.0, 0.28, 0.64, 1.00)
    for m_i, mf in enumerate(m_fracs):
        # Natural transverse metacarpal arch (slight palmar concavity, broadening slightly toward MCP knuckles):
        w_scale = _lerp(0.84, 1.00, mf)
        t_scale = _lerp(1.05, 0.86, mf)
        for u_i in range(8):
            uf = (u_i / 7.0) * 2.0 - 1.0  # -1 radial (Index) .. +1 ulnar (Pinky)
            # Curved MCP knuckle distal cascade (Middle protrudes furthest, Pinky shortest):
            mcp_arc = (1.0 - 0.16 * ((uf + 0.15) ** 2)) if m_i >= 2 else 1.0
            dist_m = mf * palm_len * mcp_arc
            arch_drop = -0.0032 * hs * s * (uf * uf) * mf
            for v_i in range(4):
                # Only outer shell vertices exist on m=0..2; on m=3 ALL (u_i, v_i) exist so 4 fingers + 3 webs partition 7x3!
                is_shell = u_i in (0, 7) or v_i in (0, 3)
                if m_i < 3 and not is_shell:
                    continue
                vf = (v_i / 3.0) * 2.0 - 1.0  # -1 palmar .. +1 dorsal
                # Thenar eminence fullness on radial-palmar side (u_i <= 2, v_i <= 1, m_i in 1..2):
                thenar = (
                    0.0045 * hs * s
                    if (m_i in (1, 2) and u_i <= 2 and v_i <= 1)
                    else 0.0
                )
                pt = (
                    palm_origin
                    + arm_dir * dist_m
                    + (-front_arm) * (uf * palm_hw * w_scale)  # uf=-1 -> +front_arm (radial), uf=+1 -> -front_arm (ulnar)
                    + up_arm * (vf * palm_ht * t_scale + arch_drop)
                    + (front_arm * (0.6 * thenar) - up_arm * (0.8 * thenar))
                )
                gv = bm.verts.new(pt)
                _set_vw(dlayer, gv, gids["Hands"], 1.0)
                pgrid[m_i][u_i][v_i] = gv

    # Connect wrist_12 (12 edges) -> pgrid[0] shell (20 edges) using 4 symmetric 3->1 reducers + 8 direct quads!
    # Map wrist_12[0..11] around Radial -> Palmar -> Ulnar -> Dorsal:
    #   Radial (1 wrist edge: w[11]->w[0])  <-> 3 palm edges: p[0][0][3 -> 2 -> 1 -> 0]
    #   Palmar (5 wrist edges: w[0..5])     <-> 7 palm edges: p[0][0..7][0]  (2 direct + 3->1 center + 2 direct!)
    #   Ulnar  (1 wrist edge: w[5]->w[6])   <-> 3 palm edges: p[0][7][0 -> 1 -> 2 -> 3]
    #   Dorsal (5 wrist edges: w[6..11])    <-> 7 palm edges: p[0][7..0][3]  (2 direct + 3->1 center + 2 direct!)
    w = wrist_12
    p0 = pgrid[0]
    hand_gids = [gids["Hands"]]

    # 1. Radial 1 -> 3 reducer:
    _add_3_to_1_quad_reducer(bm, w[11], w[0], p0[0][3], p0[0][2], p0[0][1], p0[0][0], dlayer, hand_gids, flip=False)
    # 2. Palmar 5 -> 7 (2 direct quads + 1->3 reducer + 2 direct quads):
    for k_d, u_d in ((0, 0), (1, 1)):
        f = bm.faces.new((w[k_d], w[k_d + 1], p0[u_d + 1][0], p0[u_d][0]))
        f.smooth = True
    _add_3_to_1_quad_reducer(bm, w[2], w[3], p0[2][0], p0[3][0], p0[4][0], p0[5][0], dlayer, hand_gids, flip=False)
    for k_d, u_d in ((3, 5), (4, 6)):
        f = bm.faces.new((w[k_d], w[k_d + 1], p0[u_d + 1][0], p0[u_d][0]))
        f.smooth = True
    # 3. Ulnar 1 -> 3 reducer:
    _add_3_to_1_quad_reducer(bm, w[5], w[6], p0[7][0], p0[7][1], p0[7][2], p0[7][3], dlayer, hand_gids, flip=False)
    # 4. Dorsal 5 -> 7 (2 direct quads + 1->3 reducer + 2 direct quads, u goes 7 -> 0):
    for k_d, u_d in ((6, 7), (7, 6)):
        f = bm.faces.new((w[k_d], w[k_d + 1], p0[u_d - 1][3], p0[u_d][3]))
        f.smooth = True
    _add_3_to_1_quad_reducer(bm, w[8], w[9], p0[5][3], p0[4][3], p0[3][3], p0[2][3], dlayer, hand_gids, flip=False)
    for k_d, u_d in ((9, 2), (10, 1)):
        f = bm.faces.new((w[k_d], w[k_d + 1], p0[u_d - 1][3], p0[u_d][3]))
        f.smooth = True

    # Fill outer Metacarpal Palm Shell quads across m = 0..2, leaving the 1x3 Thumb Socket Window open at (u=0, m=1..2, v=0..3)!
    for m_i in range(3):
        # Palmar wall (v=0, u=0..6):
        for u_i in range(7):
            f = bm.faces.new((pgrid[m_i][u_i][0], pgrid[m_i][u_i + 1][0], pgrid[m_i + 1][u_i + 1][0], pgrid[m_i + 1][u_i][0]))
            f.smooth = True
        # Ulnar wall (u=7, v=0..2):
        for v_i in range(3):
            f = bm.faces.new((pgrid[m_i][7][v_i], pgrid[m_i][7][v_i + 1], pgrid[m_i + 1][7][v_i + 1], pgrid[m_i + 1][7][v_i]))
            f.smooth = True
        # Dorsal wall (v=3, u=7..1):
        for u_i in range(7, 0, -1):
            f = bm.faces.new((pgrid[m_i][u_i][3], pgrid[m_i][u_i - 1][3], pgrid[m_i + 1][u_i - 1][3], pgrid[m_i + 1][u_i][3]))
            f.smooth = True
        # Radial wall (u=0, v=3..1) — SKIP m_i == 1 to open the 8-vert Thumb Socket Window!
        if m_i != 1:
            for v_i in range(3, 0, -1):
                f = bm.faces.new((pgrid[m_i][0][v_i], pgrid[m_i][0][v_i - 1], pgrid[m_i + 1][0][v_i - 1], pgrid[m_i + 1][0][v_i]))
                f.smooth = True

    # Fill the 3 Interdigital Web Spacers on the distal MCP face (m=3, columns u_c = 1, 3, 5, each 3 pure quads):
    for web_u in (1, 3, 5):
        for v_i in range(3):
            # Pull interior web vertices slightly distally-sloped for natural interdigital skin fold:
            f = bm.faces.new((
                pgrid[3][web_u][v_i],
                pgrid[3][web_u + 1][v_i],
                pgrid[3][web_u + 1][v_i + 1],
                pgrid[3][web_u][v_i + 1],
            ))
            f.smooth = True

    # Extrude the 4 Fingers (Index u=0..1, Middle u=2..3, Ring u=4..5, Pinky u=6..7) with slight natural splay!
    finger_defs = (
        ("f_index",  0, 0.056 * h * hs, 0.0080 * hs * s, 0.0076 * hs * s, -4.5),
        ("f_middle", 2, 0.062 * h * hs, 0.0084 * hs * s, 0.0080 * hs * s,  0.0),
        ("f_ring",   4, 0.057 * h * hs, 0.0079 * hs * s, 0.0075 * hs * s, +4.0),
        ("f_pinky",  6, 0.046 * h * hs, 0.0070 * hs * s, 0.0066 * hs * s, +8.5),
    )
    finger_landmarks: dict[str, list[list[float]]] = {}
    ulnar_dir = -front_arm  # +Y (from Index toward Pinky)
    for fname, u0, flen, rw, rt, splay_deg in finger_defs:
        ring8 = [
            pgrid[3][u0][3],
            pgrid[3][u0 + 1][3],
            pgrid[3][u0 + 1][2],
            pgrid[3][u0 + 1][1],
            pgrid[3][u0 + 1][0],
            pgrid[3][u0][0],
            pgrid[3][u0][1],
            pgrid[3][u0][2],
        ]
        q_sp = Quaternion(up_arm, math.radians(-splay_deg))
        f_ax = (q_sp @ arm_dir).normalized()
        f_side = (q_sp @ ulnar_dir).normalized()
        finger_landmarks[f"{fname}_l"] = _build_finger_tube(
            bm, ring8, f_ax, up_arm, f_side, flen, rw, rt, dlayer, gids["Hands"]
        )

    # Extrude the 45-deg Opposable Thumb from the 8-vert radial-palmar Thumb Socket Window (u=0, m=1..2, v=0..3)!
    thumb_ring_8 = [
        pgrid[1][0][3],
        pgrid[2][0][3],
        pgrid[2][0][2],
        pgrid[2][0][1],
        pgrid[2][0][0],
        pgrid[1][0][0],
        pgrid[1][0][1],
        pgrid[1][0][2],
    ]
    # 45-deg abduction toward radial (+front_arm) + 28-deg palmar opposition (-up_arm):
    thumb_ax = (
        arm_dir * math.cos(math.radians(45.0))
        + front_arm * math.sin(math.radians(45.0))
        - up_arm * 0.36
    ).normalized()
    # Opposable thumb nail faces dorsoradially:
    thumb_up = (up_arm * 0.72 + front_arm * 0.55 - thumb_ax * 0.20)
    thumb_up = (thumb_up - thumb_ax * thumb_up.dot(thumb_ax)).normalized()
    thumb_side = thumb_up.cross(thumb_ax).normalized()
    finger_landmarks["thumb_l"] = _build_finger_tube(
        bm,
        thumb_ring_8,
        thumb_ax,
        thumb_up,
        thumb_side,
        0.048 * h * hs,
        0.0094 * hs * s,
        0.0086 * hs * s,
        dlayer,
        gids["Hands"],
    )

    return {
        "shoulder_l": [round(sh_pos.x, 5), round(sh_pos.y, 5), round(sh_pos.z, 5)],
        "elbow_l": [round(elb_pos.x, 5), round(elb_pos.y, 5), round(elb_pos.z, 5)],
        "wrist_l": [round(wrist_pos.x, 5), round(wrist_pos.y, 5), round(wrist_pos.z, 5)],
        **finger_landmarks,
    }


def _build_neck_cap(
    bm: bmesh.types.BMesh,
    ring_13: list[bmesh.types.BMVert],
    z_top: float,
    dlayer,
    gid_torso: int,
    gid_cap: int,
) -> None:
    """Close the +X 13-vert neck top half-ring with an all-quad 3x6 grid (matches head_builder's cap layout)."""
    grid: list[list[bmesh.types.BMVert | None]] = [[None] * 7 for _ in range(4)]
    for r in range(4):
        grid[r][0] = ring_13[r]
        grid[3 - r][6] = ring_13[9 + r]
    for c in range(7):
        grid[3][c] = ring_13[3 + c]

    for c in range(1, 6):
        vf = ring_13[0].co
        vb = ring_13[12].co
        vs = ring_13[3 + c].co
        uc = c / 6.0
        mid_y = _lerp(vf.y, vb.y, uc)
        vmid = bm.verts.new(Vector((0.0, mid_y, z_top)))
        _set_vw(dlayer, vmid, gid_torso, 1.0)
        _set_vw(dlayer, vmid, gid_cap, 1.0)
        grid[0][c] = vmid
        for r in (1, 2):
            ur = r / 3.0
            ang = ur * math.pi * 0.5
            vi = bm.verts.new(Vector((vs.x * math.sin(ang), _lerp(mid_y, vs.y, ur ** 1.15), z_top)))
            _set_vw(dlayer, vi, gid_torso, 1.0)
            _set_vw(dlayer, vi, gid_cap, 1.0)
            grid[r][c] = vi

    for r in range(3):
        for c in range(6):
            f = bm.faces.new((grid[r][c], grid[r + 1][c], grid[r + 1][c + 1], grid[r][c + 1]))
            f.smooth = True


def _mirror_and_weld_x(bm: bmesh.types.BMesh, tol: float = 1e-5) -> None:
    bm.verts.ensure_lookup_table()
    bm.faces.ensure_lookup_table()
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
        mverts = [vert_map[v] for v in reversed(f.verts)]
        if len(set(mverts)) == len(mverts):
            nf = bm.faces.new(mverts)
            nf.smooth = True

    bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))
    for f in bm.faces:
        f.smooth = True


def _build_full_body_cage(
    body_ob: bpy.types.Object,
    p: dict[str, Any],
    cap_neck: bool = True,
) -> dict[str, Any]:
    """Build the symmetric all-quad articulated human body cage on `body_ob`."""
    gnames = ("Torso", "Chest", "Abdomen", "Pelvis", "Arms", "Hands", "Legs", "Feet", "NeckSeam", "NeckCap")
    gids = {gn: body_ob.vertex_groups.new(name=gn).index for gn in gnames}

    bm = bmesh.new()
    landmarks: dict[str, Any] = {}
    try:
        dlayer = bm.verts.layers.deform.verify()

        # 1. Build +X Half-Torso Grid (i=0..14, j=0..12)
        vgrid: list[list[bmesh.types.BMVert]] = [
            [bm.verts.new(_torso_point(i, j, p)) for j in range(13)]
            for i in range(15)
        ]
        for i in range(15):
            for j in range(13):
                v = vgrid[i][j]
                _set_vw(dlayer, v, gids["Torso"], 1.0)
                if i <= 3:
                    _set_vw(dlayer, v, gids["Pelvis"], 1.0)
                elif i <= 6:
                    _set_vw(dlayer, v, gids["Abdomen"], 1.0)
                else:
                    _set_vw(dlayer, v, gids["Chest"], 1.0)
                if i == 14:
                    _set_vw(dlayer, v, gids["NeckSeam"], 1.0)

        # Fill torso quads skipping the 3x3 Arm Socket Window (i in 8..10, j in 5..7 -> perimeter i=8..11, j=5..8):
        for i in range(14):
            for j in range(12):
                if 8 <= i <= 10 and 5 <= j <= 7:
                    continue
                f = bm.faces.new((vgrid[i][j], vgrid[i][j + 1], vgrid[i + 1][j + 1], vgrid[i + 1][j]))
                f.smooth = True

        # 2. Build the 2x4 Perineal / Crotch Saddle across i=0 (connecting front j=0..2 to back j=12..10),
        #    leaving a 12-vertex Leg Socket on +X (8 lateral edges j=2..10 + 4 medial crotch edges)!
        crotch_grid: list[list[bmesh.types.BMVert]] = [[None] * 3 for _ in range(5)]  # type: ignore[list-item]
        for col_c in range(3):
            crotch_grid[0][col_c] = vgrid[0][col_c]
            crotch_grid[4][col_c] = vgrid[0][12 - col_c]
        for s_i in (1, 2, 3):
            uf = s_i / 4.0
            arch_z = 0.0030 * p["height"] * math.sin(uf * math.pi)
            for col_c in range(3):
                p_f = vgrid[0][col_c].co
                p_b = vgrid[0][12 - col_c].co
                cx = 0.0 if col_c == 0 else _lerp(p_f.x, p_b.x, uf) * 0.92
                cy = _lerp(p_f.y, p_b.y, uf)
                cz = _lerp(p_f.z, p_b.z, uf) + arch_z - (0.0020 * p["height"] * col_c * 0.5)
                cv = bm.verts.new(Vector((cx, cy, cz)))
                _set_vw(dlayer, cv, gids["Torso"], 1.0)
                _set_vw(dlayer, cv, gids["Pelvis"], 1.0)
                crotch_grid[s_i][col_c] = cv

        for s_i in range(4):
            for col_c in range(2):
                # Viewed from -Z (below), X goes right (+col_c) and s_i goes +Y (front->back), so outward (-Z) is:
                f = bm.faces.new((
                    crotch_grid[s_i][col_c],
                    crotch_grid[s_i + 1][col_c],
                    crotch_grid[s_i + 1][col_c + 1],
                    crotch_grid[s_i][col_c + 1],
                ))
                f.smooth = True

        leg_socket_12 = [
            vgrid[0][2], vgrid[0][3], vgrid[0][4], vgrid[0][5],
            vgrid[0][6], vgrid[0][7], vgrid[0][8], vgrid[0][9],
            vgrid[0][10],
            crotch_grid[3][2], crotch_grid[2][2], crotch_grid[1][2],
        ]
        landmarks.update(_attach_leg_and_foot(bm, leg_socket_12, p, dlayer, gids))

        # 3. Collect 12-vertex Arm Socket Window (i=8..11, j=5..8) and attach Arm + 5-Finger Hand!
        arm_socket_12 = [
            vgrid[8][5], vgrid[8][6], vgrid[8][7],
            vgrid[8][8], vgrid[9][8], vgrid[10][8],
            vgrid[11][8], vgrid[11][7], vgrid[11][6],
            vgrid[11][5], vgrid[10][5], vgrid[9][5],
        ]
        landmarks.update(_attach_arm_and_hand(bm, arm_socket_12, p, dlayer, gids))

        # 4. Cap Neck Top (if standalone without --stitch-head weld):
        if cap_neck:
            _build_neck_cap(bm, vgrid[14], p["neck_top_z"], dlayer, gids["Torso"], gids["NeckCap"])

        # Remove unused interior window grid vertices (e.g. inside the 3x3 Arm Socket Window) before mirroring!
        loose_pre = [v for v in bm.verts if not v.link_faces]
        if loose_pre:
            bmesh.ops.delete(bm, geom=loose_pre, context="VERTS")

        # 5. Mirror +X -> -X across X = 0 and weld seamlessly:
        _mirror_and_weld_x(bm, tol=1e-5)

        bm.to_mesh(body_ob.data)
        body_ob.data.update()
    finally:
        bm.free()

    landmarks["neck_top_z"] = round(p["neck_top_z"], 5)
    return landmarks


def _enforce_ground_contact(body_ob: bpy.types.Object, h: float) -> None:
    """Keep sole plantar contact strictly flush on Z = 0.0 after optional Catmull-Clark subdivision."""
    me = body_ob.data
    if len(me.vertices) == 0:
        return
    min_z = min(v.co.z for v in me.vertices)
    if abs(min_z) > 1e-7:
        for v in me.vertices:
            v.co.z -= min_z
    snap_eps = 0.0018 * (h / 1.75)
    for v in me.vertices:
        if v.co.z < snap_eps:
            v.co.z = 0.0
    me.update()


def _unwrap_body_uvs(body_ob: bpy.types.Object) -> None:
    """Mark normal-cone disk seams (<52 deg) and run intrinsic ANGLE_BASED unwrap + island packing for 0% UV overlap."""
    me = body_ob.data
    while me.uv_layers:
        me.uv_layers.remove(me.uv_layers[0])
    me.uv_layers.new(name="UVMap")
    me.uv_layers.active_index = 0

    from collections import deque

    bm = bmesh.new()
    try:
        bm.from_mesh(me)
        bm.faces.ensure_lookup_table()
        chart_id = [-1] * len(bm.faces)
        cos_thresh = 0.62
        cid = 0
        for seed_f in bm.faces:
            if chart_id[seed_f.index] >= 0:
                continue
            n_ref = seed_f.normal.copy()
            n_ref = n_ref.normalized() if n_ref.length > 1e-8 else Vector((0.0, -1.0, 0.0))
            q = deque([seed_f])
            chart_id[seed_f.index] = cid
            while q:
                cur = q.popleft()
                for e in cur.edges:
                    for nb in e.link_faces:
                        if chart_id[nb.index] < 0 and nb.normal.dot(n_ref) >= cos_thresh:
                            chart_id[nb.index] = cid
                            q.append(nb)
            cid += 1

        for e in bm.edges:
            if len(e.link_faces) == 2:
                e.seam = chart_id[e.link_faces[0].index] != chart_id[e.link_faces[1].index]
            else:
                e.seam = True
        bm.to_mesh(me)
        me.update()
    finally:
        bm.free()

    bx.select_only([body_ob], active=body_ob)
    with bx.obj_ctx(body_ob):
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

    # Surgical second-pass seam split on any curved finger-web faces whose UV triangles still overlap,
    # keeping >98% large contiguous anatomical islands while guaranteeing 0.0000% UV overlap in strict QA:
    def axes(tri):
        result = []
        for i, (x, y) in enumerate(tri):
            ex, ey = tri[(i + 1) % 3]
            nx, ny = y - ey, ex - x
            length = math.hypot(nx, ny)
            if length < 1e-11:
                return ()
            nx, ny = nx / length, ny / length
            projections = [nx * u + ny * v for u, v in tri]
            result.append((nx, ny, min(projections), max(projections)))
        return result

    def separated(normals, tri):
        (ax, ay), (bx_, by), (cx, cy) = tri
        for nx, ny, lo, hi in normals:
            a, b, c = nx * ax + ny * ay, nx * bx_ + ny * by, nx * cx + ny * cy
            if hi <= min(a, b, c) + 1e-7 or max(a, b, c) <= lo + 1e-7:
                return True
        return False

    for _pass in range(2):
        me.calc_loop_triangles()
        uv_lay_cur = me.uv_layers.active
        if uv_lay_cur is None:
            break
        uv_raw = np.empty(len(uv_lay_cur.data) * 2, dtype=np.float32)
        uv_lay_cur.data.foreach_get("uv", uv_raw)
        points = uv_raw.reshape(-1, 2).tolist()

        buckets: dict[tuple[int, int], list[int]] = {}
        tri_uvs: list[tuple[tuple[float, float], tuple[float, float], tuple[float, float]]] = []
        tri_poly: list[int] = []
        tri_axes = []
        bounds = []
        g_res = 64
        bad_polys: set[int] = set()
        for ti, lt in enumerate(me.loop_triangles):
            p_uv = tuple(points[i] for i in lt.loops)
            # Also catch flipped/zero-area UV triangles:
            area2 = (
                (p_uv[1][0] - p_uv[0][0]) * (p_uv[2][1] - p_uv[0][1])
                - (p_uv[2][0] - p_uv[0][0]) * (p_uv[1][1] - p_uv[0][1])
            )
            if area2 <= 1e-10:
                bad_polys.add(lt.polygon_index)
            tri_uvs.append(p_uv)
            tri_poly.append(lt.polygon_index)
            normals = axes(p_uv)
            tri_axes.append(normals)
            us, vs = zip(*p_uv)
            x0, x1, y0, y1 = min(us), max(us), min(vs), max(vs)
            bounds.append((x0, x1, y0, y1))
            candidates = set()
            for gx in range(max(0, int(x0 * g_res)), min(g_res - 1, int(x1 * g_res)) + 1):
                for gy in range(max(0, int(y0 * g_res)), min(g_res - 1, int(y1 * g_res)) + 1):
                    cell = buckets.setdefault((gx, gy), [])
                    candidates.update(cell)
                    cell.append(ti)
            for j in candidates:
                if tri_poly[j] == lt.polygon_index or not normals or not tri_axes[j]:
                    continue
                jx0, jx1, jy0, jy1 = bounds[j]
                if x1 < jx0 or jx1 < x0 or y1 < jy0 or jy1 < y0:
                    continue
                if not separated(normals, tri_uvs[j]) and not separated(tri_axes[j], p_uv):
                    bad_polys.update((lt.polygon_index, tri_poly[j]))

        if not bad_polys:
            break
        bm_fix = bmesh.new()
        try:
            bm_fix.from_mesh(me)
            bm_fix.faces.ensure_lookup_table()
            uv_bm = bm_fix.loops.layers.uv.verify()
            for pi in bad_polys:
                f_bad = bm_fix.faces[pi]
                for e in f_bad.edges:
                    e.seam = True
                # Planar-project individual colliding polygon cleanly onto its own local tangent frame:
                n_f = f_bad.normal.normalized() if f_bad.normal.length > 1e-8 else Vector((0.0, -1.0, 0.0))
                up_c = Vector((0.0, 0.0, 1.0)) if abs(n_f.z) < 0.9 else Vector((0.0, 1.0, 0.0))
                ua_f = up_c.cross(n_f).normalized()
                va_f = n_f.cross(ua_f).normalized()
                for lp in f_bad.loops:
                    lp[uv_bm].uv = (lp.vert.co.dot(ua_f), lp.vert.co.dot(va_f))
            bm_fix.to_mesh(me)
            me.update()
        finally:
            bm_fix.free()

        with bx.obj_ctx(body_ob):
            bpy.ops.object.mode_set(mode="EDIT")
            try:
                bpy.ops.mesh.select_all(action="SELECT")
                try:
                    bpy.ops.uv.pack_islands(rotate=True, margin=0.008)
                except TypeError:
                    bpy.ops.uv.pack_islands(margin=0.008)
            finally:
                bpy.ops.object.mode_set(mode="OBJECT")

    uv_layer = me.uv_layers.active
    if uv_layer is not None and len(uv_layer.data) > 0:
        coords = np.empty(len(uv_layer.data) * 2, dtype=np.float32)
        uv_layer.data.foreach_get("uv", coords)
        u_min, u_max = float(coords[0::2].min()), float(coords[0::2].max())
        v_min, v_max = float(coords[1::2].min()), float(coords[1::2].max())
        span = max(u_max - u_min, v_max - v_min, 1e-6)
        coords[0::2] = 0.004 + (coords[0::2] - u_min) * (0.992 / span)
        coords[1::2] = 0.004 + (coords[1::2] - v_min) * (0.892 / span)
        uv_layer.data.foreach_set("uv", coords)
        me.update()
        _resolve_exact_uv_overlaps(me)


def _clip_ccw_tri_intersection_area(
    t1: tuple[tuple[float, float], tuple[float, float], tuple[float, float]],
    t2: tuple[tuple[float, float], tuple[float, float], tuple[float, float]],
) -> float:
    """Exact 2D Sutherland-Hodgman intersection area matching `qa_check.py --profile strict`."""
    shared1: list[int] = []
    shared2: list[int] = []
    for i1, (x1, y1) in enumerate(t1):
        for i2, (x2, y2) in enumerate(t2):
            if i2 not in shared2 and abs(x1 - x2) <= 1e-7 and abs(y1 - y2) <= 1e-7:
                shared1.append(i1)
                shared2.append(i2)
                break
    if len(shared1) == 2:
        u0 = t1[shared1[0]]
        u1 = t1[shared1[1]]
        ex, ey = u1[0] - u0[0], u1[1] - u0[1]
        if ex * ex + ey * ey > 1e-16:
            w1 = t1[3 - shared1[0] - shared1[1]]
            w2 = t2[3 - shared2[0] - shared2[1]]
            s1 = ex * (w1[1] - u0[1]) - ey * (w1[0] - u0[0])
            s2 = ex * (w2[1] - u0[1]) - ey * (w2[0] - u0[0])
            if s1 * s2 <= 0.0:
                return 0.0

    poly: list[tuple[float, float]] = list(t1)
    eps_clip = -1e-13
    for k in range(3):
        ax, ay = t2[k]
        bx_p, by_p = t2[(k + 1) % 3]
        ex, ey = bx_p - ax, by_p - ay
        if not poly:
            return 0.0
        out: list[tuple[float, float]] = []
        px, py = poly[-1]
        d_prev = ex * (py - ay) - ey * (px - ax)
        for cx, cy in poly:
            d_cur = ex * (cy - ay) - ey * (cx - ax)
            if d_cur >= eps_clip:
                if d_prev < eps_clip:
                    denom = d_prev - d_cur
                    t = d_prev / denom if abs(denom) > 1e-20 else 0.0
                    out.append((px + t * (cx - px), py + t * (cy - py)))
                out.append((cx, cy))
            elif d_prev >= eps_clip:
                denom = d_prev - d_cur
                t = d_prev / denom if abs(denom) > 1e-20 else 0.0
                out.append((px + t * (cx - px), py + t * (cy - py)))
            px, py = cx, cy
            d_prev = d_cur
        poly = out

    if len(poly) < 3:
        return 0.0
    area2 = 0.0
    px, py = poly[-1]
    for cx, cy in poly:
        area2 += px * cy - cx * py
        px, py = cx, cy
    return 0.5 * abs(area2)


def _find_bad_uv_polys_exact(
    me: bpy.types.Mesh,
    uv2: np.ndarray,
    area_eps: float = 1e-11,
) -> tuple[set[int], list[tuple[int, int]], dict[int, float]]:
    """Detect zero-area/self-folded UV polygons and exact >1e-11 Sutherland-Hodgman overlapping polygon pairs."""
    tris_2d: list[tuple[int, tuple[tuple[float, float], tuple[float, float], tuple[float, float]], float, float, float, float]] = []
    spans: list[float] = []
    bad_self: set[int] = set()
    poly_areas: dict[int, float] = {}

    points = uv2.tolist()
    for poly in me.polygons:
        ls = poly.loop_start
        ltot = poly.loop_total
        pts = points[ls : ls + ltot]
        if any(px < 0.0005 or py < 0.0005 or px > 0.9995 or py > 0.9995 for px, py in pts):
            bad_self.add(poly.index)
        p_area2 = sum(
            pts[k][0] * pts[(k + 1) % ltot][1] - pts[(k + 1) % ltot][0] * pts[k][1]
            for k in range(ltot)
        )
        if abs(p_area2) <= 1e-11:
            bad_self.add(poly.index)
        poly_areas[poly.index] = 0.5 * abs(p_area2)

        if ltot == 3:
            tri_idx_list = [(0, 1, 2)]
        else:
            tri_idx_list = tessellate_polygon([[Vector((p[0], p[1], 0.0)) for p in pts]])
            if not tri_idx_list:
                tri_idx_list = [(0, k, k + 1) for k in range(1, ltot - 1)]

        signs: list[int] = []
        for i0, i1, i2 in tri_idx_list:
            a, b, c = pts[i0], pts[i1], pts[i2]
            t_area2 = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
            if abs(t_area2) <= 1e-11:
                bad_self.add(poly.index)
                continue
            signs.append(1 if t_area2 > 0.0 else -1)
            ccw = (a, b, c) if t_area2 > 0.0 else (a, c, b)
            x0, x1 = min(a[0], b[0], c[0]), max(a[0], b[0], c[0])
            y0, y1 = min(a[1], b[1], c[1]), max(a[1], b[1], c[1])
            spans.append(max(x1 - x0, y1 - y0))
            tris_2d.append((poly.index, ccw, x0, x1, y0, y1))
        if len(set(signs)) > 1:
            bad_self.add(poly.index)

    if len(tris_2d) < 2:
        return bad_self, [], poly_areas

    med_span = float(np.median(spans)) if spans else (1.0 / 64.0)
    cell = min(max(med_span * 2.0, 1.0 / 512.0), 1.0 / 8.0)
    inv_cell = 1.0 / cell

    buckets: dict[tuple[int, int], list[int]] = defaultdict(list)
    ov_poly_pairs: set[tuple[int, int]] = set()

    for ti, (f_idx, ccw_i, x0, x1, y0, y1) in enumerate(tris_2d):
        cx0 = int(math.floor(x0 * inv_cell))
        cx1 = int(math.floor(x1 * inv_cell))
        cy0 = int(math.floor(y0 * inv_cell))
        cy1 = int(math.floor(y1 * inv_cell))
        if (cx1 - cx0 + 1) * (cy1 - cy0 + 1) > 256:
            cx1 = min(cx1, cx0 + 15)
            cy1 = min(cy1, cy0 + 15)
        candidates: set[int] = set()
        for gx in range(cx0, cx1 + 1):
            for gy in range(cy0, cy1 + 1):
                bkt = buckets[(gx, gy)]
                if bkt:
                    candidates.update(bkt)
                bkt.append(ti)
        for tj in candidates:
            f_j, ccw_j, jx0, jx1, jy0, jy1 = tris_2d[tj]
            if f_j == f_idx:
                continue
            if x1 <= jx0 + 1e-11 or jx1 <= x0 + 1e-11 or y1 <= jy0 + 1e-11 or jy1 <= y0 + 1e-11:
                continue
            if _clip_ccw_tri_intersection_area(ccw_i, ccw_j) > area_eps:
                ov_poly_pairs.add((min(f_idx, f_j), max(f_idx, f_j)))

    return bad_self, sorted(ov_poly_pairs), poly_areas


def _resolve_exact_uv_overlaps(me: bpy.types.Mesh) -> int:
    """Surgically unfold & pack any overlapping or zero-area UV polygons into clean [0, 1] margin space.

    Operates purely on `me.uv_layers.active` via `foreach_get`/`foreach_set`, leaving vertex positions,
    `Col_Complexion` / `Col_Surface` color attributes, and all ARKit/viseme shape keys 100% untouched!
    """
    uv_layer = me.uv_layers.active
    if uv_layer is None or len(uv_layer.data) == 0 or len(me.polygons) == 0:
        return 0

    coords = np.empty(len(uv_layer.data) * 2, dtype=np.float32)
    uv_layer.data.foreach_get("uv", coords)
    uv2 = coords.reshape(-1, 2)

    accumulated_detach: set[int] = set()
    for attempt in range(3):
        bad_self, ov_pairs, poly_areas = _find_bad_uv_polys_exact(me, uv2, area_eps=1e-11)
        if not bad_self and not ov_pairs:
            break

        accumulated_detach.update(bad_self)
        for pa, pb in ov_pairs:
            if pa in accumulated_detach or pb in accumulated_detach:
                if attempt >= 1:
                    accumulated_detach.add(pa)
                    accumulated_detach.add(pb)
                continue
            # Detach smaller UV-area polygon first to keep large contiguous skin islands intact:
            pick = pa if poly_areas.get(pa, 0.0) <= poly_areas.get(pb, 0.0) else pb
            accumulated_detach.add(pick)

        # Ensure all non-detached loops fit strictly inside V in [0.004, 0.896], U in [0.004, 0.996]:
        kept_mask = np.ones(len(uv2), dtype=bool)
        for pi in accumulated_detach:
            p_ob = me.polygons[pi]
            kept_mask[p_ob.loop_start : p_ob.loop_start + p_ob.loop_total] = False
        if np.any(kept_mask):
            ku = uv2[kept_mask, 0]
            kv = uv2[kept_mask, 1]
            if float(ku.min()) < 0.002 or float(ku.max()) > 0.998:
                u0, u1 = float(ku.min()), float(ku.max())
                uv2[kept_mask, 0] = 0.004 + (ku - u0) * (0.992 / max(u1 - u0, 1e-6))
            if float(kv.min()) < 0.002 or float(kv.max()) > 0.898:
                v0, v1 = float(kv.min()), float(kv.max())
                uv2[kept_mask, 1] = 0.004 + (kv - v0) * (0.892 / max(v1 - v0, 1e-6))

        # Pack detached polygons into disjoint padded cells in U in [0.006, 0.994], V in [0.908, 0.994]:
        det_sorted = sorted(accumulated_detach)
        k_det = len(det_sorted)
        shelf_u0, shelf_w = 0.006, 0.988
        shelf_v0, shelf_h = 0.908, 0.086
        n_cols = max(16, int(math.ceil(math.sqrt(k_det * (shelf_w / shelf_h)))))
        n_rows = max(1, int(math.ceil(k_det / float(n_cols))))
        cw_cell = shelf_w / float(n_cols)
        ch_cell = shelf_h / float(n_rows)

        verts = me.vertices
        loops = me.loops
        for idx_d, pi in enumerate(det_sorted):
            col = idx_d % n_cols
            row = idx_d // n_cols
            bx0 = shelf_u0 + (col + 0.20) * cw_cell
            bx1 = shelf_u0 + (col + 0.80) * cw_cell
            by0 = shelf_v0 + (row + 0.20) * ch_cell
            by1 = shelf_v0 + (row + 0.80) * ch_cell

            poly = me.polygons[pi]
            ls = poly.loop_start
            ltot = poly.loop_total
            v_cos = [verts[loops[ls + k].vertex_index].co for k in range(ltot)]
            n_f = poly.normal.normalized() if poly.normal.length > 1e-8 else Vector((0.0, -1.0, 0.0))
            up_c = Vector((0.0, 0.0, 1.0)) if abs(n_f.z) < 0.9 else Vector((0.0, 1.0, 0.0))
            ua_f = up_c.cross(n_f).normalized()
            va_f = n_f.cross(ua_f).normalized()
            proj = [( float(co.dot(ua_f)), float(co.dot(va_f)) ) for co in v_cos]

            # Validate projected polygon convexity / single-sign winding; fallback to regular CCW n-gon if sliver:
            p_a2 = sum(
                proj[k][0] * proj[(k + 1) % ltot][1] - proj[(k + 1) % ltot][0] * proj[k][1]
                for k in range(ltot)
            )
            if p_a2 < 0.0:
                # Reflect U to ensure strictly positive CCW winding:
                proj = [(-px, py) for px, py in proj]
                p_a2 = -p_a2

            use_fallback = p_a2 <= 1e-10
            if not use_fallback and ltot >= 4:
                t_chk = tessellate_polygon([[Vector((p[0], p[1], 0.0)) for p in proj]])
                if not t_chk:
                    use_fallback = True
                else:
                    for i0, i1, i2 in t_chk:
                        a, b, c = proj[i0], proj[i1], proj[i2]
                        ta2 = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
                        if ta2 <= 1e-10:
                            use_fallback = True
                            break
            if use_fallback:
                proj = [
                    (math.cos(2.0 * math.pi * k / ltot), math.sin(2.0 * math.pi * k / ltot))
                    for k in range(ltot)
                ]

            pu0, pu1 = min(p[0] for p in proj), max(p[0] for p in proj)
            pv0, pv1 = min(p[1] for p in proj), max(p[1] for p in proj)
            pspan_u = max(pu1 - pu0, 1e-9)
            pspan_v = max(pv1 - pv0, 1e-9)
            for k in range(ltot):
                uv2[ls + k, 0] = np.float32(bx0 + ((proj[k][0] - pu0) / pspan_u) * (bx1 - bx0))
                uv2[ls + k, 1] = np.float32(by0 + ((proj[k][1] - pv0) / pspan_v) * (by1 - by0))

        uv_layer.data.foreach_set("uv", uv2.ravel())
        me.update()
        uv_layer.data.foreach_get("uv", coords)
        uv2 = coords.reshape(-1, 2)

    return len(accumulated_detach)


def _neck_cap_faces(bm, ob, is_head, z_seam):
    """Use the same surface for measuring the ring, modular locking and welding."""
    if is_head:
        return [f for f in bm.faces if f.normal.z < -0.45 and all(v.co.z <= z_seam + 0.012 for v in f.verts)]
    dlay = bm.verts.layers.deform.active
    cap = ob.vertex_groups.get("NeckCap")
    return [
        f for f in bm.faces
        if (dlay is not None and cap is not None and any(v[dlay].get(cap.index, 0.0) > 0.05 for v in f.verts))
        or (f.normal.z > 0.90 and all(abs(v.co.z - z_seam) <= 0.0008 for v in f.verts))
    ]


def _stitch_head_assembly(
    body_ob: bpy.types.Object,
    head_name: str,
    stitch_mode: str = "auto",
) -> dict[str, Any]:
    """Align `head_name` (+ Eye_L/Eye_R) onto `body_ob` neck top and weld 1:1 (preserving ARKit) or lock_seams."""
    if head_name not in bpy.data.objects:
        raise KeyError(f"--stitch-head object {head_name!r} not found")
    head_ob = bpy.data.objects[head_name]
    if head_ob.type != "MESH":
        raise TypeError(f"--stitch-head {head_name!r} has type {head_ob.type}, expected MESH")

    # Opening a keyed cap is a topology edit. Leave linked copies of the supplied head untouched.
    if head_ob.data.users > 1:
        head_ob.data = head_ob.data.copy()

    # Bake Head world transform into mesh + shape keys so both sit cleanly at Identity world origin:
    if head_ob.matrix_world != Matrix.Identity(4):
        mw = head_ob.matrix_world.copy()
        head_ob.parent = None
        head_ob.matrix_parent_inverse.identity()
        head_ob.matrix_world = Matrix.Identity(4)
        bx.transform_mesh_data(head_ob.data, mw)

    # Locate body neck-seam ring centroid & Z:
    gid_ns = body_ob.vertex_groups["NeckSeam"].index if "NeckSeam" in body_ob.vertex_groups else None
    body_seam_verts = [
        v for v in body_ob.data.vertices
        if gid_ns is not None and any(g.group == gid_ns and g.weight > 0.4 for g in v.groups)
    ]
    if not body_seam_verts:
        max_bz = max(v.co.z for v in body_ob.data.vertices)
        body_seam_verts = [v for v in body_ob.data.vertices if v.co.z >= max_bz - 0.004]
    b_center = sum((v.co for v in body_seam_verts), Vector()) / float(len(body_seam_verts))
    b_top_z = max(v.co.z for v in body_seam_verts)

    # Locate head bottom base Z and align Head (+ sibling Eye_* meshes) onto Body's neck top:
    h_min_z = min(v.co.z for v in head_ob.data.vertices)
    h_base_verts = [v for v in head_ob.data.vertices if v.co.z <= h_min_z + 0.0018]
    h_center = (
        sum((v.co for v in h_base_verts), Vector()) / float(len(h_base_verts))
        if h_base_verts
        else Vector((0.0, b_center.y, h_min_z))
    )
    delta = Vector((0.0, b_center.y - h_center.y, b_top_z - h_min_z))
    if delta.length > 1e-6:
        tmat = Matrix.Translation(delta)
        bx.transform_mesh_data(head_ob.data, tmat)
        for eye_nm in ("Eye_L", "Eye_R", f"{head_ob.name}_Eye_L", f"{head_ob.name}_Eye_R"):
            eye_ob = bpy.data.objects.get(eye_nm)
            if eye_ob is not None and eye_ob.type == "MESH":
                if eye_ob.matrix_world != Matrix.Identity(4):
                    emw = eye_ob.matrix_world.copy()
                    eye_ob.parent = None
                    eye_ob.matrix_world = Matrix.Identity(4)
                    bx.transform_mesh_data(eye_ob.data, emw)
                bx.transform_mesh_data(eye_ob.data, tmat)

    # Open both flat neck caps (Body's NeckCap top faces & Head's flat Z=b_top_z bottom cap faces) to inspect boundary rings:
    def get_open_neck_boundary_count(ob: bpy.types.Object, is_head_bottom: bool) -> int:
        bm_tmp = bmesh.new()
        try:
            bm_tmp.from_mesh(ob.data)
            cap_faces = _neck_cap_faces(bm_tmp, ob, is_head_bottom, b_top_z)
            if cap_faces:
                bmesh.ops.delete(bm_tmp, geom=cap_faces, context="FACES")
                loose = [v for v in bm_tmp.verts if not v.link_faces]
                if loose:
                    bmesh.ops.delete(bm_tmp, geom=loose, context="VERTS")
            bnd_verts = [v for v in bm_tmp.verts if v.is_boundary]
            return len(bnd_verts)
        finally:
            bm_tmp.free()

    n_body_ring = get_open_neck_boundary_count(body_ob, is_head_bottom=False)
    n_head_ring = get_open_neck_boundary_count(head_ob, is_head_bottom=True)

    use_mode = stitch_mode
    if use_mode == "auto":
        use_mode = "weld" if (n_body_ring > 0 and n_body_ring == n_head_ring) else "lock"

    if use_mode == "weld":
        if n_body_ring == 0 or n_body_ring != n_head_ring:
            raise ValueError(
                f"--stitch-mode weld requires matching neck ring counts; Body has {n_body_ring}, "
                f"{head_ob.name!r} has {n_head_ring} (match --subdiv levels or use --stitch-mode lock)"
            )
        return _weld_head_into_body(body_ob, head_ob, b_top_z)

    # Modular lock mode: open both neck caps, snap head boundary ring onto body boundary ring, and run part_split lock_seams!
    _open_cap_and_snap_ring(body_ob, head_ob, b_top_z)
    import part_split

    lock_res = part_split.run(mode="lock_seams", objects=[body_ob.name, head_ob.name], seam_tol=0.025)
    return {
        "mode": "lock",
        "head": head_ob.name,
        "body_ring_verts": n_body_ring,
        "head_ring_verts": n_head_ring,
        "locked_pairs": lock_res["seam_pairs_locked"],
    }


def _walk_boundary_ring(ring_verts: list[bmesh.types.BMVert]) -> list[bmesh.types.BMVert]:
    rset = set(ring_verts)
    start = min(ring_verts, key=lambda v: (round(v.co.y, 5), abs(v.co.x)))
    b_nbs = [
        e.other_vert(start)
        for e in start.link_edges
        if e.is_boundary and e.other_vert(start) in rset
    ]
    if not b_nbs:
        return ring_verts
    nxt = max(b_nbs, key=lambda v: v.co.x)
    ordered = [start, nxt]
    seen = {start, nxt}
    cur = nxt
    while len(ordered) < len(ring_verts):
        cands = [
            e.other_vert(cur)
            for e in cur.link_edges
            if e.is_boundary and e.other_vert(cur) in rset and e.other_vert(cur) not in seen
        ]
        if not cands:
            break
        cur = cands[0]
        ordered.append(cur)
        seen.add(cur)
    return ordered


def _open_cap_and_snap_ring(body_ob: bpy.types.Object, head_ob: bpy.types.Object, z_seam: float) -> None:
    """Remove flat internal neck caps on Body and Head and snap Head's neck rim smoothly to Body's rim."""
    def open_rim(bm, ob, is_head):
        drop = _neck_cap_faces(bm, ob, is_head, z_seam)
        if drop:
            # FACES removes orphaned edges/verts of the deleted faces, not unrelated loose vertices.
            bmesh.ops.delete(bm, geom=drop, context="FACES")
        return bool(drop)

    for ob, is_head in ((body_ob, False), (head_ob, True)):
        if ob.data.shape_keys is None:
            bm = bmesh.new()
            try:
                bm.from_mesh(ob.data)
                if open_rim(bm, ob, is_head):
                    bm.to_mesh(ob.data)
                    ob.data.update()
            finally:
                bm.free()
        else:
            # Edit the Basis: Blender remaps every surviving key and mesh layer together.
            active_key = ob.active_shape_key_index
            with bx.obj_ctx(ob):
                ob.active_shape_key_index = 0
                try:
                    bpy.ops.object.mode_set(mode="EDIT")
                    bm = bmesh.from_edit_mesh(ob.data)
                    if open_rim(bm, ob, is_head):
                        bmesh.update_edit_mesh(ob.data, loop_triangles=True, destructive=True)
                finally:
                    if ob.mode == "EDIT":
                        bpy.ops.object.mode_set(mode="OBJECT")
                    ob.active_shape_key_index = active_key

    # Snap like-for-like closed rings by loop order, not independent nearest points:
    # after subdivision two neighboring head samples can otherwise collapse to one body sample.
    def rim_indices(ob):
        bm = bmesh.new()
        try:
            bm.from_mesh(ob.data)
            rim = [v for v in bm.verts if v.is_boundary]
            if not rim or any(abs(v.co.z - z_seam) > 0.025 or sum(e.is_boundary for e in v.link_edges) != 2 for v in rim):
                return []
            ordered = _walk_boundary_ring(rim)
            return [v.index for v in ordered] if len(ordered) == len(rim) else []
        finally:
            bm.free()

    br, hr = rim_indices(body_ob), rim_indices(head_ob)
    if not br or len(br) != len(hr):
        return  # The caller still performs mutual-nearest locking on compatible individual pairs.
    b_me, h_me = body_ob.data, head_ob.data
    start = h_me.vertices[hr[0]].co
    i0 = min(range(len(br)), key=lambda i: (b_me.vertices[br[i]].co - start).length_squared)
    rotations = [[br[(i0 + step * i) % len(br)] for i in range(len(hr))] for step in (1, -1)]
    best = min(rotations, key=lambda seq: sum(
        (b_me.vertices[b].co - h_me.vertices[h].co).length_squared for b, h in zip(seq, hr)
    ))
    if any((b_me.vertices[b].co - h_me.vertices[h].co).length > 0.025 for b, h in zip(best, hr)):
        return
    for b, h in zip(best, hr):
        target = b_me.vertices[b].co.copy()
        delta = target - h_me.vertices[h].co
        h_me.vertices[h].co = target
        if h_me.shape_keys is not None:
            for key in h_me.shape_keys.key_blocks:
                key.data[h].co += delta
    h_me.update()


def _weld_head_into_body(body_ob: bpy.types.Object, head_ob: bpy.types.Object, z_seam: float) -> dict[str, Any]:
    """Topologically weld `head_ob` into `body_ob` across the matching neck boundary ring, preserving ARKit shape keys!"""
    # Snapshot Head shape-key deltas per vertex BEFORE removing Head's bottom neck cap:
    h_me = head_ob.data
    head_sk_deltas: dict[str, np.ndarray] = {}
    head_sk_order: list[str] = []
    if h_me.shape_keys is not None and len(h_me.shape_keys.key_blocks) >= 2:
        basis_arr = np.empty(len(h_me.vertices) * 3, dtype=np.float32)
        h_me.shape_keys.key_blocks[0].data.foreach_get("co", basis_arr)
        basis_arr = basis_arr.reshape(-1, 3)
        for kb in h_me.shape_keys.key_blocks[1:]:
            arr = np.empty(len(h_me.vertices) * 3, dtype=np.float32)
            kb.data.foreach_get("co", arr)
            head_sk_deltas[kb.name] = arr.reshape(-1, 3) - basis_arr
            head_sk_order.append(kb.name)

    # Ensure matching UV layer name & merge materials onto body_ob:
    if h_me.uv_layers and not body_ob.data.uv_layers:
        _unwrap_body_uvs(body_ob)
    mat_offset = len(body_ob.data.materials)
    for hm in h_me.materials:
        body_ob.data.materials.append(hm)

    # Copy missing vertex groups from head_ob onto body_ob:
    h_gid_to_b_gid: dict[int, int] = {}
    for hvg in head_ob.vertex_groups:
        bvg = body_ob.vertex_groups.get(hvg.name) or body_ob.vertex_groups.new(name=hvg.name)
        h_gid_to_b_gid[hvg.index] = bvg.index
    gid_head_tag = (body_ob.vertex_groups.get("Head") or body_ob.vertex_groups.new(name="Head")).index

    bm = bmesh.new()
    bm_h = bmesh.new()
    try:
        bm.from_mesh(body_ob.data)
        dlay_b = bm.verts.layers.deform.verify()
        uv_b = bm.loops.layers.uv.verify()
        b_drop = _neck_cap_faces(bm, body_ob, False, z_seam)
        if b_drop:
            bmesh.ops.delete(bm, geom=b_drop, context="FACES")
            b_loose = [v for v in bm.verts if not v.link_faces]
            if b_loose:
                bmesh.ops.delete(bm, geom=b_loose, context="VERTS")

        # 2. Load Head into bm_h, tag original vertex indices (for ARKit delta mapping!), and delete Head's flat bottom cap:
        bm_h.from_mesh(h_me)
        dlay_h = bm_h.verts.layers.deform.active
        uv_h = bm_h.loops.layers.uv.active
        orig_idx_layer = bm_h.verts.layers.int.new("orig_head_vi")
        for vi_h, vh in enumerate(bm_h.verts):
            vh[orig_idx_layer] = vi_h

        h_drop = _neck_cap_faces(bm_h, head_ob, True, z_seam)
        if h_drop:
            bmesh.ops.delete(bm_h, geom=h_drop, context="FACES")
            h_loose = [v for v in bm_h.verts if not v.link_faces]
            if h_loose:
                bmesh.ops.delete(bm_h, geom=h_loose, context="VERTS")

        # 3. Walk both open neck boundary rings in exact topological edge-loop order starting at front midline (-Y -> +X)!
        b_ring = [v for v in bm.verts if v.is_boundary]
        h_ring = [v for v in bm_h.verts if v.is_boundary]
        b_sorted = _walk_boundary_ring(b_ring)
        h_sorted = _walk_boundary_ring(h_ring)

        # Snap boundary ring seamlessly onto Head's neck base and relax 2 adjacent Body neck rings for G2 slope!
        h_to_b_vert: dict[bmesh.types.BMVert, bmesh.types.BMVert] = {}
        b_vert_to_head_orig: dict[bmesh.types.BMVert, int] = {}
        b_ring_set = set(b_sorted)
        seam_deltas: dict[bmesh.types.BMVert, Vector] = {}
        for vb, vh in zip(b_sorted, h_sorted):
            old_co = vb.co.copy()
            vb.co = vh.co.copy()
            if abs(vb.co.x) <= 1e-5:
                vb.co.x = 0.0
            seam_deltas[vb] = Vector((vb.co.x - old_co.x, vb.co.y - old_co.y, 0.0))
            if dlay_h is not None:
                for h_gid, wval in vh[dlay_h].items():
                    if h_gid in h_gid_to_b_gid:
                        _set_vw(dlay_b, vb, h_gid_to_b_gid[h_gid], float(wval))
            _set_vw(dlay_b, vb, gid_head_tag, 0.5)
            h_to_b_vert[vh] = vb
            b_vert_to_head_orig[vb] = int(vh[orig_idx_layer])

        # Smoothly propagate averaged 50% and 20% XY neck-seam deltas into the 2 body rings below the seam:
        ring1_acc: dict[bmesh.types.BMVert, list[Any]] = {}
        for vb, d_xy in seam_deltas.items():
            for e in vb.link_edges:
                nb = e.other_vert(vb)
                if nb not in b_ring_set:
                    acc = ring1_acc.setdefault(nb, [Vector((0.0, 0.0, 0.0)), 0])
                    acc[0] += d_xy
                    acc[1] += 1
        seen_relax = set(b_ring_set) | set(ring1_acc)
        ring2_acc: dict[bmesh.types.BMVert, list[Any]] = {}
        for v1, (d_sum, cnt) in ring1_acc.items():
            d_avg = d_sum / float(max(cnt, 1))
            v1.co += 0.50 * d_avg
            if abs(v1.co.x) <= 1e-5:
                v1.co.x = 0.0
            for e2 in v1.link_edges:
                v2 = e2.other_vert(v1)
                if v2 not in seen_relax:
                    acc2 = ring2_acc.setdefault(v2, [Vector((0.0, 0.0, 0.0)), 0])
                    acc2[0] += d_avg
                    acc2[1] += 1
        for v2, (d_sum2, cnt2) in ring2_acc.items():
            v2.co += 0.20 * (d_sum2 / float(max(cnt2, 1)))
            if abs(v2.co.x) <= 1e-5:
                v2.co.x = 0.0

        # Copy non-boundary Head vertices into bm:
        for vh in bm_h.verts:
            if vh in h_to_b_vert:
                continue
            nv = bm.verts.new(vh.co)
            if dlay_h is not None:
                for h_gid, wval in vh[dlay_h].items():
                    if h_gid in h_gid_to_b_gid:
                        _set_vw(dlay_b, nv, h_gid_to_b_gid[h_gid], float(wval))
            _set_vw(dlay_b, nv, gid_head_tag, 1.0)
            h_to_b_vert[vh] = nv
            b_vert_to_head_orig[nv] = int(vh[orig_idx_layer])

        # Copy all Head faces (including mouth sock, teeth, tongue, brows, lashes) with materials & UVs!
        # Pack Body UVs into [0.004, 0.494] U x [0.004, 0.896] V and Head UVs into [0.506, 0.996] U x [0.004, 0.896] V,
        # reserving V in [0.908, 0.994] for surgical post-weld exact UV foldover repair!
        for f_b in bm.faces:
            for lp in f_b.loops:
                uv = lp[uv_b].uv
                lp[uv_b].uv = (0.004 + uv.x * 0.490, 0.004 + min(max(uv.y, 0.0), 1.0) * 0.892)

        for fh in bm_h.faces:
            fverts = [h_to_b_vert[vh] for vh in fh.verts]
            nf = bm.faces.new(fverts)
            nf.smooth = fh.smooth
            nf.material_index = mat_offset + fh.material_index
            if uv_h is not None:
                for lp_dst, lp_src in zip(nf.loops, fh.loops):
                    su = lp_src[uv_h].uv
                    lp_dst[uv_b].uv = (
                        0.506 + min(max(su.x, 0.0), 1.0) * 0.490,
                        0.004 + min(max(su.y, 0.0), 1.0) * 0.892,
                    )

        bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))
        bm.verts.ensure_lookup_table()
        final_head_orig = [b_vert_to_head_orig.get(v, -1) for v in bm.verts]
        bm.to_mesh(body_ob.data)
        body_ob.data.update()
    finally:
        bm_h.free()
        bm.free()

    # Transfer Head color attributes (e.g. Col_Complexion / Col_Surface) if Head skin shader uses them?
    # Note: Head faces keep Head's material slot; create neutral white fallback color attributes for Body verts
    # and copy Head's vertex color values onto Head verts so Head's complexion shader renders identically!
    if h_me.color_attributes:
        n_total = len(body_ob.data.vertices)
        for h_ca in h_me.color_attributes:
            if h_ca.domain != "POINT" or h_ca.data_type != "FLOAT_COLOR":
                continue
            h_buf = np.empty(len(h_me.vertices) * 4, dtype=np.float32)
            h_ca.data.foreach_get("color", h_buf)
            h_cols = h_buf.reshape(-1, 4)
            b_ca = body_ob.data.color_attributes.get(h_ca.name) or body_ob.data.color_attributes.new(
                name=h_ca.name, type="FLOAT_COLOR", domain="POINT"
            )
            dst_cols = np.ones((n_total, 4), dtype=np.float32)
            for b_vi, h_vi in enumerate(final_head_orig):
                if h_vi >= 0:
                    dst_cols[b_vi] = h_cols[h_vi]
            b_ca.data.foreach_set("color", dst_cols.ravel())

    # Transfer all ARKit / Viseme shape keys onto welded Body!
    transferred_keys = 0
    if head_sk_order:
        body_ob.shape_key_add(name="Basis", from_mix=False)
        n_b = len(body_ob.data.vertices)
        basis_b = np.empty(n_b * 3, dtype=np.float32)
        body_ob.data.shape_keys.key_blocks[0].data.foreach_get("co", basis_b)
        basis_b = basis_b.reshape(-1, 3)

        for kname in head_sk_order:
            h_delta = head_sk_deltas[kname]
            d_full = np.zeros_like(basis_b)
            for b_vi, h_vi in enumerate(final_head_orig):
                if h_vi >= 0:
                    d_full[b_vi] = h_delta[h_vi]
            kb_new = body_ob.shape_key_add(name=kname, from_mix=False)
            kb_new.value = 0.0
            kb_new.data.foreach_set("co", (basis_b + d_full).ravel())
            transferred_keys += 1
        body_ob.data.update()

    # Remove consumed Head mesh object cleanly so scene has zero duplicate overlapping heads:
    old_h_me = head_ob.data
    removed_head_name = head_ob.name
    bpy.data.objects.remove(head_ob, do_unlink=True)
    if old_h_me is not None and old_h_me.users == 0:
        bpy.data.meshes.remove(old_h_me)

    return {
        "mode": "weld",
        "welded_head": removed_head_name,
        "welded_ring_verts": len(b_sorted),
        "transferred_shape_keys": transferred_keys,
    }


def align_metarig(metarig_name: str, body_name: str) -> dict[str, Any]:
    """Snap humanoid Rigify metarig limb, ankle/foot, and 5-finger knuckle pivots to `body_name`'s exact joint loops."""
    meta = bpy.data.objects[metarig_name]
    body_ob = bpy.data.objects[body_name]
    raw = body_ob.get("body_joint_landmarks")
    if not raw:
        raise ValueError(f"{body_name!r} has no 'body_joint_landmarks' metadata")
    lm = json.loads(raw)

    bx.select_only([meta], active=meta)
    bpy.ops.object.mode_set(mode="EDIT")
    aligned: list[str] = []
    try:
        eb = meta.data.edit_bones
        if all(k in lm for k in ("shoulder_l", "elbow_l", "wrist_l")) and "upper_arm.L" in eb and "forearm.L" in eb:
            sh = Vector(lm["shoulder_l"])
            el = Vector(lm["elbow_l"])
            wr = Vector(lm["wrist_l"])
            eb["upper_arm.L"].head = sh
            eb["upper_arm.L"].tail = el
            eb["forearm.L"].head = el.copy()
            eb["forearm.L"].tail = wr
            if "hand.L" in eb:
                mid_mcp = Vector(lm["f_middle_l"][0]) if "f_middle_l" in lm else (wr + (wr - el).normalized() * 0.08)
                eb["hand.L"].head = wr.copy()
                eb["hand.L"].tail = mid_mcp
            aligned.append("arms")

            # Align 5 articulated fingers + palm bones if present (`human` metarig):
            palm_map = (("palm.01.L", "f_index_l"), ("palm.02.L", "f_middle_l"), ("palm.03.L", "f_ring_l"), ("palm.04.L", "f_pinky_l"))
            for pbone, fkey in palm_map:
                if pbone in eb and fkey in lm:
                    mcp = Vector(lm[fkey][0])
                    eb[pbone].head = wr.lerp(mcp, 0.25)
                    eb[pbone].tail = mcp

            for fbase in ("f_index", "f_middle", "f_ring", "f_pinky", "thumb"):
                fkey = f"{fbase}_l"
                if fkey not in lm:
                    continue
                pts = [Vector(pt) for pt in lm[fkey]]  # [mcp, pip, dip, tip]
                b1, b2, b3 = eb.get(f"{fbase}.01.L"), eb.get(f"{fbase}.02.L"), eb.get(f"{fbase}.03.L")
                if b1 is not None and b2 is not None and b3 is not None and len(pts) >= 4:
                    b1.head = pts[0]
                    b1.tail = pts[1]
                    b2.head = pts[1].copy()
                    b2.tail = pts[2]
                    b3.head = pts[2].copy()
                    b3.tail = pts[3]
                    # Set dorsal Z-axis roll so Rigify finger curl (`X` hinge) bends palmarly!
                    up_ref = Vector((0.0, 0.0, 1.0)) if fbase != "thumb" else Vector((0.3, -0.7, 0.6)).normalized()
                    for fb in (b1, b2, b3):
                        fb.align_roll(up_ref)
                    aligned.append(fbase)

        if all(k in lm for k in ("hip_l", "knee_l", "ankle_l", "ball_l", "toe_l")) and "thigh.L" in eb:
            hp = Vector(lm["hip_l"])
            kn = Vector(lm["knee_l"])
            ak = Vector(lm["ankle_l"])
            bl = Vector(lm["ball_l"])
            to = Vector(lm["toe_l"])
            eb["thigh.L"].head = hp
            eb["thigh.L"].tail = kn
            eb["shin.L"].head = kn.copy()
            eb["shin.L"].tail = ak
            if "foot.L" in eb:
                eb["foot.L"].head = ak.copy()
                eb["foot.L"].tail = bl
            if "toe.L" in eb:
                eb["toe.L"].head = bl.copy()
                eb["toe.L"].tail = to
            aligned.append("legs_feet")

        # Mirror .L -> .R edit bones cleanly:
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

    return {"metarig": meta.name, "aligned": aligned}


def run(
    preset: str = "athletic_male",
    name: str = "Body",
    height: float = 1.75,
    apose_deg: float = 38.0,
    stitch_head: str | None = None,
    stitch_mode: str = "auto",
    fit_metarig: str | None = None,
    subdiv: int = 1,
    uv: bool = True,
    skin_shader: bool = True,
) -> dict[str, Any]:
    """Generate an articulated full-body human base mesh."""
    bx.object_mode()
    if not name or not str(name).strip():
        raise ValueError("--name must be non-empty")
    subdiv = int(subdiv)
    if not (0 <= subdiv <= 2):
        raise ValueError(f"--subdiv must be in 0..2, got {subdiv}")
    if stitch_mode not in ("auto", "weld", "lock"):
        raise ValueError(f"--stitch-mode must be auto, weld, or lock; got {stitch_mode!r}")

    head_prof = _measure_head_neck_profile(str(stitch_head)) if stitch_head else None
    p = _build_body_params(
        str(preset),
        float(height),
        float(apose_deg),
        subdiv=subdiv,
        head_profile=head_prof,
    )
    body_ob = _ensure_owned_mesh(str(name))

    landmarks = _build_full_body_cage(body_ob, p, cap_neck=True)
    cage_quads = len(body_ob.data.polygons)

    if subdiv > 0:
        sub = body_ob.modifiers.new("BB_Subsurf", "SUBSURF")
        sub.levels = subdiv
        sub.render_levels = subdiv
        bx.apply_modifiers(body_ob, [sub.name])

    _enforce_ground_contact(body_ob, p["height"])
    body_ob["body_joint_landmarks"] = json.dumps(landmarks, sort_keys=True)

    mat = _ensure_skin_material(body_ob.name, bool(skin_shader), p["skin_base"])
    body_ob.data.materials.clear()
    body_ob.data.materials.append(mat)

    if uv:
        _unwrap_body_uvs(body_ob)

    stitch_info: dict[str, Any] | None = None
    if stitch_head:
        stitch_info = _stitch_head_assembly(body_ob, str(stitch_head), stitch_mode=stitch_mode)
        _enforce_ground_contact(body_ob, p["height"])
        if uv and body_ob.data.uv_layers.active is not None:
            repaired = _resolve_exact_uv_overlaps(body_ob.data)
            if isinstance(stitch_info, dict):
                stitch_info["repaired_uv_polys"] = repaired

    meta_info: dict[str, Any] | None = None
    if fit_metarig:
        meta_info = align_metarig(str(fit_metarig), body_ob.name)

    bx.select_only([body_ob], active=body_ob)
    bpy.context.view_layer.update()

    min_z = min((body_ob.matrix_world @ v.co).z for v in body_ob.data.vertices)
    return {
        "ok": True,
        "body": body_ob.name,
        "preset": str(preset),
        "height_target_m": round(float(height), 4),
        "apose_deg": round(float(p["apose_deg"]), 2),
        "subdiv": subdiv,
        "cage_quads": cage_quads,
        "verts": len(body_ob.data.vertices),
        "tris": bx.mesh_tris(body_ob, evaluated=True),
        "dimensions": bx.r(body_ob.dimensions),
        "ground_z": round(min_z, 6),
        "uv_layers": [u.name for u in body_ob.data.uv_layers],
        "vertex_groups": [vg.name for vg in body_ob.vertex_groups],
        "stitch_head": stitch_info,
        "fit_metarig": meta_info,
        "joint_landmarks": landmarks,
    }


def _build_parser():
    p = bx.parser(__doc__)
    p.add_argument("--preset", choices=list(PRESETS), default="athletic_male", help="human physique preset")
    p.add_argument("--name", default="Body", help="output body mesh name (default: Body)")
    p.add_argument("--height", type=float, default=1.75, help="target full standing height in meters (default: 1.75)")
    p.add_argument("--apose-deg", type=float, default=38.0, help="shoulder A-pose downward angle in degrees (default: 38)")
    p.add_argument("--stitch-head", default=None, help="existing Head mesh (from head_builder.py) to stitch onto neck ring")
    p.add_argument("--stitch-mode", choices=("auto", "weld", "lock"), default="auto", help="1:1 topological weld or part_split lock_seams")
    p.add_argument("--fit-metarig", default=None, help="optional Rigify metarig to align 5-finger/limb pivots onto")
    p.add_argument("--subdiv", type=int, default=1, help="Catmull-Clark subdivision levels 0..2 (default: 1)")

    g_uv = p.add_mutually_exclusive_group()
    g_uv.add_argument("--uv", dest="uv", action="store_true", default=True, help="unwrap non-overlapping UVMap (default)")
    g_uv.add_argument("--no-uv", dest="uv", action="store_false", help="skip UV unwrapping")

    g_ss = p.add_mutually_exclusive_group()
    g_ss.add_argument("--skin-shader", dest="skin_shader", action="store_true", default=True, help="build Principled SSS skin shader (default)")
    g_ss.add_argument("--no-skin-shader", dest="skin_shader", action="store_false", help="build flat Principled material")

    p.add_argument("--save", default=None, help="save modified .blend to this path")
    return p


if __name__ == "__main__":
    bx.cli(run, _build_parser())
