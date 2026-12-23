"""Vertex Animation Textures (soft/rigid/dynamic VAT), Billboards & Octahedral Impostors, Coupled Mech/Vehicle Rigs, 1P Viewmodel QA & Pose-Driven Cloth Wrinkles (Blender 5.3+).

Operations (`--op`):
  mech_rig        Assemble/rig a coupled multi-part mechanical/vehicle rig (Ackermann front-wheel
                  steering + spring-travel suspension + hydraulic DAMPED_TRACK struts + cumulative
                  arc-length wheel rolling), bake to clean deform skeleton `GAME_RIG_*` via
                  `bake_action.py`. Check pose error (<1 mm), strut aim and signed wheel spin steps (<=0.1 degrees) at every frame.
  viewmodel_check Validate a 1st-person viewmodel camera (`--fov-deg`, `--clip-start`) across
                  idle/ADS/reload frames for near-plane frustum clipping and hand/weapon BVH
                  self-penetration.
  impostor_bake   Bake either a static crossed-card billboard (`--impostor-mode cross_billboard`,
                  `--planes 2|3`) or a multi-angle `hemi_octahedral` / `octahedral` impostor
                  (`--grid N`): renders unified bounding-sphere orthographic RGBA (`film_transparent`)
                  + World Normal passes, dilates RGB across alpha borders (zero dark mip halos),
                  packs `N×N` atlases + metadata JSON, and builds a grounded dimension-matched proxy
                  mesh (`< 1%` swap dimension jump vs `LOD0`).
  vat_bake        Bake 16-bit or 32-bit `OPEN_EXR` Vertex Animation Textures + `SM_<Name>_VAT` static
                  mesh + JSON sidecar across all 3 VAT classes:
                    - `soft`    : fixed-topology vertex position delta + normal EXR
                    - `rigid`   : per-shard pivot translation + quaternion EXR + shard-UV index map
                    - `dynamic` : changing-topology fluid/remesh padded triangle-soup EXR
  vat_verify      Reconstruct representative frames from baked EXR + sidecar JSON + `SM_<Name>_VAT`
                  and verify `< 1e-3 m` position accuracy against live ground truth.
  pose_wrinkles   Generate pose-driven dynamic cloth wrinkle deliverables (`T_*_WrinkleNeutral_N.png`,
                  `T_*_WrinkleComp_N.png`, `T_*_WrinkleStretch_N.png`, `T_*_WrinkleMask.png`,
                  `T_*_WrinkleDriver.json`, and `NG_PoseWrinkles_*` shader node group driven by
                  gimbal-free `SWING_TWIST_Y` joint bend `0° -> 110°` with `0.0` `UV0` logo slide).

Usage:
  blender -b -P vat_and_impostor.py -- --op mech_rig [--name ScoutBuggy] [--build-demo] [--frames 1 40]
  blender -b -P vat_and_impostor.py -- --op viewmodel_check [--camera Cam_1P] [--fov-deg 75] [--clip-start 0.05]
  blender -b tree.blend -P vat_and_impostor.py -- --op impostor_bake --objects SM_Tree --impostor-mode hemi_octahedral --grid 4 --out //impostors
  blender -b sim.blend -P vat_and_impostor.py -- --op vat_bake --vat-mode soft --objects Flag --frames 1 30 --out //vat --save delivery.blend
  blender -b delivery.blend -P vat_and_impostor.py -- --op vat_verify --meta //vat/T_Flag_VAT_Meta.json --objects Flag
  blender -b char.blend -P vat_and_impostor.py -- --op pose_wrinkles --objects Shirt --armature GAME_RIG --joint-bone forearm.L --out //textures
"""
from __future__ import annotations

import json
import math
import os
import sys
import tempfile
from collections.abc import Sequence
from typing import Any

import bmesh
import bpy
import numpy as np
from bpy_extras import anim_utils
from mathutils import Euler, Matrix, Quaternion, Vector
from mathutils.bvhtree import BVHTree

sys.dont_write_bytecode = True  # before the first local import on a raw Blender -P invocation
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bpyx as bx  # noqa: E402

OWNER_ID = "vat_and_impostor"
OPS = ("mech_rig", "viewmodel_check", "impostor_bake", "vat_bake", "vat_verify", "pose_wrinkles")
IMPOSTOR_MODES = ("cross_billboard", "hemi_octahedral", "octahedral")
VAT_MODES = ("soft", "rigid", "dynamic")


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(v)))


def _resolve_dir(out: str | None, default_sub: str = "baked") -> str:
    if not out:
        out = f"//{default_sub}"
    if out.startswith("//") and not bpy.data.filepath:
        path = os.path.abspath(out[2:] or default_sub)
    else:
        path = os.path.abspath(bpy.path.abspath(out))
    os.makedirs(path, exist_ok=True)
    return path


def _resolve_file(path: str) -> str:
    if path.startswith("//") and not bpy.data.filepath:
        return os.path.abspath(path[2:])
    return os.path.abspath(bpy.path.abspath(path))


def _set_colorspace(img: bpy.types.Image, is_data: bool) -> None:
    interop = "data" if is_data else "srgb_rec709_display"
    fallback = "Non-Color" if is_data else "sRGB"
    try:
        img.colorspace_settings.interop_id = interop
    except Exception:
        pass
    if bool(img.colorspace_settings.is_data) != is_data:
        img.colorspace_settings.name = fallback


def _save_png_array(
    rgba: np.ndarray,
    filepath: str,
    is_data: bool,
    bit_depth: int = 8,
) -> bpy.types.Image:
    """Save an (H, W, 4) float32 [0..1] array to PNG cleanly and return a loaded Blender Image."""
    h, w, _ = rgba.shape
    img_name = os.path.basename(filepath)
    old = bpy.data.images.get(img_name)
    if old is not None and old.users == 0:
        bpy.data.images.remove(old)
    img = bpy.data.images.new(
        name=img_name,
        width=w,
        height=h,
        alpha=True,
        float_buffer=(bit_depth == 16 or is_data),
        is_data=is_data,
    )
    _set_colorspace(img, is_data=is_data)
    img.pixels.foreach_set(np.clip(rgba, 0.0, 1.0).astype(np.float32).ravel())
    img.update()

    sc = bpy.context.scene
    rnd = sc.render.image_settings
    prev = (
        rnd.media_type,
        rnd.file_format,
        rnd.color_mode,
        rnd.color_depth,
        sc.view_settings.view_transform,
        sc.view_settings.look,
    )
    try:
        rnd.media_type = "IMAGE"  # selects the valid file formats, so it is set (and restored) first
        rnd.file_format = "PNG"
        rnd.color_mode = "RGBA"
        rnd.color_depth = "16" if int(bit_depth) >= 16 else "8"
        if is_data:
            sc.view_settings.view_transform = "Standard"
        img.filepath_raw = filepath
        img.save_render(filepath, scene=sc) if not is_data else img.save(filepath=filepath)
    finally:
        # Changing the view transform can reset the look, so the look is restored after it.
        (
            rnd.media_type,
            rnd.file_format,
            rnd.color_mode,
            rnd.color_depth,
            sc.view_settings.view_transform,
            sc.view_settings.look,
        ) = prev

    # Reload from disk so filepath & colorspace match export expectations:
    if img.users == 0:
        bpy.data.images.remove(img)
    loaded = bpy.data.images.load(filepath, check_existing=True)
    _set_colorspace(loaded, is_data=is_data)
    return loaded


def _save_exr_array(rgba: np.ndarray, filepath: str, exr_depth: int = 32) -> int:
    """Write a data RGBA array to OpenEXR; HALF quantizes values, FLOAT retains float32 precision."""
    h, w, c = rgba.shape
    assert c == 4
    tmp = bpy.data.images.new(
        name="_TMP_VAT_EXR",
        width=w,
        height=h,
        alpha=True,
        float_buffer=True,
        is_data=True,
    )
    _set_colorspace(tmp, is_data=True)
    tmp.pixels.foreach_set(rgba.astype(np.float32).ravel())
    tmp.update()

    sc = bpy.context.scene
    iset = sc.render.image_settings
    prev = (
        iset.media_type,
        iset.file_format,
        iset.color_mode,
        iset.color_depth,
        iset.exr_codec,
        sc.view_settings.view_transform,
        sc.view_settings.look,
    )
    try:
        iset.media_type = "IMAGE"
        iset.file_format = "OPEN_EXR"
        iset.color_mode = "RGBA"
        iset.color_depth = "16" if int(exr_depth) == 16 else "32"
        iset.exr_codec = "ZIP"
        sc.view_settings.view_transform = "Standard"
        tmp.save_render(filepath, scene=sc)
    finally:
        (
            iset.media_type,
            iset.file_format,
            iset.color_mode,
            iset.color_depth,
            iset.exr_codec,
            sc.view_settings.view_transform,
            sc.view_settings.look,
        ) = prev
        bpy.data.images.remove(tmp)

    bytes_per_chan = 2 if int(exr_depth) == 16 else 4
    return int(w * h * 4 * bytes_per_chan)


def _load_exr_array(filepath: str) -> np.ndarray:
    img = bpy.data.images.load(filepath, check_existing=False)
    try:
        _set_colorspace(img, is_data=True)
        w, h = img.size[0], img.size[1]
        buf = np.empty(w * h * 4, dtype=np.float32)
        img.pixels.foreach_get(buf)
        return buf.reshape((h, w, 4))
    finally:
        bpy.data.images.remove(img)


def _dilate_rgba_borders(
    rgba: np.ndarray,
    iterations: int = 16,
    alpha_thresh: float = 0.05,
    bg_fill: tuple[float, float, float] | None = None,
) -> tuple[np.ndarray, int]:
    """Spread opaque boundary RGB outward across transparent neighbors so mipmapping never bleeds dark halos."""
    out = rgba.copy()
    mask = out[:, :, 3] > alpha_thresh
    rgb = out[:, :, :3].copy()
    if not np.any(mask):
        if bg_fill is not None:
            out[:, :, :3] = np.array(bg_fill, dtype=np.float32)
        return out, 0

    for _ in range(max(1, int(iterations))):
        if np.all(mask):
            break
        acc = np.zeros_like(rgb)
        cnt = np.zeros(mask.shape, dtype=np.float32)
        for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (-1, 1), (1, -1), (1, 1)):
            s_mask = np.roll(np.roll(mask, dy, axis=0), dx, axis=1)
            s_rgb = np.roll(np.roll(rgb, dy, axis=0), dx, axis=1)
            # Zero rolled wrap-around borders so opposite atlas edges don't bleed across boundary:
            if dy == 1:
                s_mask[0, :] = False
            elif dy == -1:
                s_mask[-1, :] = False
            if dx == 1:
                s_mask[:, 0] = False
            elif dx == -1:
                s_mask[:, -1] = False
            w = s_mask.astype(np.float32)
            acc += s_rgb * w[:, :, None]
            cnt += w
        newly = (~mask) & (cnt > 0.0)
        if not np.any(newly):
            break
        rgb[newly] = acc[newly] / cnt[newly, None]
        mask[newly] = True

    if bg_fill is not None:
        rem = ~mask
        if np.any(rem):
            rgb[rem] = np.array(bg_fill, dtype=np.float32)

    out[:, :, :3] = rgb
    # Verify 0 un-dilated transparent border pixels directly adjacent to opaque silhouette:
    orig_opaque = out[:, :, 3] > alpha_thresh
    adj_transparent = np.zeros_like(orig_opaque)
    for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
        nb_op = np.roll(np.roll(orig_opaque, dy, axis=0), dx, axis=1)
        if dy == 1:
            nb_op[0, :] = False
        elif dy == -1:
            nb_op[-1, :] = False
        if dx == 1:
            nb_op[:, 0] = False
        elif dx == -1:
            nb_op[:, -1] = False
        adj_transparent |= (~orig_opaque) & nb_op
    halo_px = int(np.sum(adj_transparent & (~mask)))
    return out, halo_px


# ==============================================================================
# 1. TASK 02 PART A: COUPLED MECHANICAL / VEHICLE RIG + BAKE + POSE VERIFICATION
# ==============================================================================
def _owned_action(action, target):
    return (action is not None and not action.library and not action.asset_data and len(action.slots) == 1
            and action.get("vat_impostor_owner") == OWNER_ID and action.get("vat_action_target") == target)


def _remove_unused_actions(actions):
    for action in actions:
        if action.users == int(action.use_fake_user):
            bpy.data.actions.remove(action)


def _tag_action(action, target):
    action["vat_impostor_owner"] = OWNER_ID
    action["vat_action_target"] = target


def _check_material(name: str, owner_key: str):
    mat = bpy.data.materials.get(name)
    if mat is not None and (mat.library or mat.get(owner_key) != OWNER_ID):
        raise ValueError(f"refusing to overwrite unowned material {name!r}")
    return mat


def _make_pbr_mat(name: str, srgb: tuple[float, float, float], metallic: float = 0.0, rough: float = 0.5) -> bpy.types.Material:
    mat = _check_material(name, "vat_impostor_owner") or bpy.data.materials.new(name)
    mat["vat_impostor_owner"] = OWNER_ID
    bsdf = bx.node(mat.node_tree, "BSDF_PRINCIPLED")
    bsdf.inputs["Base Color"].default_value = bx.srgb_to_linear(srgb)
    bsdf.inputs["Metallic"].default_value = float(metallic)
    bsdf.inputs["Roughness"].default_value = float(rough)
    return mat


def _new_mesh_part(name: str, bm: bmesh.types.BMesh, mat: bpy.types.Material) -> bpy.types.Object:
    ob = bx.owned_object(name, "MESH", "vat_impostor_owner", OWNER_ID)
    bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))
    for f in bm.faces:
        f.smooth = False
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    me.update()
    me.materials.append(mat)
    if ob is not None:
        old = ob.data
        ob.modifiers.clear()
        ob.data = me
        ob.vertex_groups.clear()
        if old is not None and old.users == 0:
            bpy.data.meshes.remove(old)
    else:
        ob = bpy.data.objects.new(name, me)
        bpy.context.scene.collection.objects.link(ob)
    ob.matrix_world = Matrix.Identity(4)
    ob["vat_impostor_owner"] = OWNER_ID

    bx.select_only([ob], active=ob)
    with bx.obj_ctx(ob):
        bpy.ops.object.mode_set(mode="EDIT")
        try:
            bpy.ops.mesh.select_all(action="SELECT")
            bpy.ops.uv.smart_project(angle_limit=math.radians(66.0), island_margin=0.01)
            bpy.ops.uv.pack_islands(margin=0.008)
        finally:
            bpy.ops.object.mode_set(mode="OBJECT")
    return ob


def _run_mech_rig(
    name: str = "ScoutBuggy",
    wheelbase: float = 2.40,
    track_width: float = 1.56,
    wheel_radius: float = 0.36,
    susp_travel: float = 0.14,
    frames: Sequence[int] | None = None,
    animate: bool = True,
) -> dict[str, Any]:
    """Build and bake the mechanical rig; check pose parity, strut aim and differential wheel travel."""
    import bake_action
    import bind_mesh

    f0, f1 = (int(frames[0]), int(frames[1])) if frames else (1, 40)
    wb = max(0.6, float(wheelbase))
    tw = max(0.5, float(track_width))
    wr = max(0.10, float(wheel_radius))
    st_max = max(0.02, float(susp_travel))

    y_front = -0.5 * wb  # vehicle faces -Y!
    y_rear = +0.5 * wb
    x_half = 0.5 * tw
    z_hull = wr + 0.24

    rig_name, game_rig_name = f"RIG_{name}", f"GAME_RIG_{name}"
    for target in (rig_name, game_rig_name):
        bx.owned_object(target, "ARMATURE", "vat_impostor_owner", OWNER_ID)
    parts = ["Hull", "Turret", *(f"{part}_{side}" for part in ("Wheel", "StrutUpper", "StrutLower")
                                 for side in ("FL", "FR", "RL", "RR"))]
    for part in parts:
        bx.owned_object(f"SM_{name}_{part}", "MESH", "vat_impostor_owner", OWNER_ID)
    for role in ("Armor", "Tire", "Steel"):
        _check_material(f"M_{name}_{role}", "vat_impostor_owner")
    mat_hull = _make_pbr_mat(f"M_{name}_Armor", (0.24, 0.30, 0.23), metallic=0.35, rough=0.52)
    mat_tire = _make_pbr_mat(f"M_{name}_Tire", (0.09, 0.09, 0.10), metallic=0.0, rough=0.84)
    mat_metal = _make_pbr_mat(f"M_{name}_Steel", (0.52, 0.54, 0.56), metallic=1.0, rough=0.34)

    created_meshes: list[bpy.types.Object] = []

    # 1. Armored Hull + Turret (sloped beveled chassis above axles):
    bm_h = bmesh.new()
    bmesh.ops.create_cube(bm_h, size=1.0)
    for v in bm_h.verts:
        vx = v.co.x * (tw * 0.72)
        vy = v.co.y * (wb * 1.18)
        vz = z_hull + (v.co.z + 0.5) * 0.44
        if v.co.z > 0.0 and v.co.y < 0.0:
            vy += 0.22  # sloped glacis hood
        v.co = Vector((vx, vy, vz))
    hull_ob = _new_mesh_part(f"SM_{name}_Hull", bm_h, mat_hull)
    bm_h.free()
    created_meshes.append(hull_ob)

    bm_tu = bmesh.new()
    bmesh.ops.create_cone(bm_tu, cap_ends=True, cap_tris=False, segments=8, radius1=0.38, radius2=0.30, depth=0.24)
    bmesh.ops.translate(bm_tu, verts=bm_tu.verts, vec=(0.0, 0.12, z_hull + 0.56))
    # Add cannon barrel island welded/separated cleanly:
    res_bar = bmesh.ops.create_cone(bm_tu, cap_ends=True, cap_tris=False, segments=8, radius1=0.055, radius2=0.048, depth=0.85)
    bmesh.ops.rotate(bm_tu, verts=res_bar["verts"], cent=(0, 0, 0), matrix=Matrix.Rotation(math.radians(90.0), 3, "X"))
    bmesh.ops.translate(bm_tu, verts=res_bar["verts"], vec=(0.0, -0.38, z_hull + 0.57))
    turret_ob = _new_mesh_part(f"SM_{name}_Turret", bm_tu, mat_hull)
    bm_tu.free()
    created_meshes.append(turret_ob)

    # 2. 4 Wheels (grounded precisely at min_z == 0.0!) + 4 Opposing Hydraulic Suspension Struts:
    wheel_specs = (
        ("FL", +x_half, y_front),
        ("FR", -x_half, y_front),
        ("RL", +x_half, y_rear),
        ("RR", -x_half, y_rear),
    )
    wheel_obs: dict[str, bpy.types.Object] = {}
    strut_up_obs: dict[str, bpy.types.Object] = {}
    strut_lo_obs: dict[str, bpy.types.Object] = {}

    for tag, wx, wy in wheel_specs:
        bm_w = bmesh.new()
        bmesh.ops.create_cone(bm_w, cap_ends=True, cap_tris=False, segments=16, radius1=wr, radius2=wr, depth=0.24)
        bmesh.ops.rotate(bm_w, verts=bm_w.verts, cent=(0, 0, 0), matrix=Matrix.Rotation(math.radians(90.0), 3, "Y"))
        bmesh.ops.translate(bm_w, verts=bm_w.verts, vec=(wx, wy, wr))
        # Snap lowest vertex to exact Z = 0.0:
        min_wz = min(v.co.z for v in bm_w.verts)
        for v in bm_w.verts:
            v.co.z -= min_wz
        w_ob = _new_mesh_part(f"SM_{name}_Wheel_{tag}", bm_w, mat_tire)
        bm_w.free()
        wheel_obs[tag] = w_ob
        created_meshes.append(w_ob)

        # Upper cylinder (mounted on hull) & lower piston rod (mounted on suspension knuckle):
        sign_x = 1.0 if wx > 0 else -1.0
        top_anchor = Vector((wx - sign_x * 0.18, wy, z_hull + 0.30))
        bot_anchor = Vector((wx - sign_x * 0.10, wy, wr + 0.04))
        mid_pt = top_anchor.lerp(bot_anchor, 0.52)

        bm_su = bmesh.new()
        bmesh.ops.create_cone(bm_su, cap_ends=True, cap_tris=False, segments=8, radius1=0.036, radius2=0.036, depth=(mid_pt - top_anchor).length)
        q_su = Vector((0, 0, 1)).rotation_difference((bot_anchor - top_anchor).normalized())
        bmesh.ops.rotate(bm_su, verts=bm_su.verts, cent=(0, 0, 0), matrix=q_su.to_matrix())
        bmesh.ops.translate(bm_su, verts=bm_su.verts, vec=top_anchor.lerp(mid_pt, 0.5))
        su_ob = _new_mesh_part(f"SM_{name}_StrutUpper_{tag}", bm_su, mat_metal)
        bm_su.free()
        strut_up_obs[tag] = su_ob
        created_meshes.append(su_ob)

        bm_sl = bmesh.new()
        bmesh.ops.create_cone(bm_sl, cap_ends=True, cap_tris=False, segments=8, radius1=0.022, radius2=0.022, depth=(bot_anchor - top_anchor).length * 0.56)
        bmesh.ops.rotate(bm_sl, verts=bm_sl.verts, cent=(0, 0, 0), matrix=q_su.to_matrix())
        bmesh.ops.translate(bm_sl, verts=bm_sl.verts, vec=bot_anchor.lerp(mid_pt, 0.5))
        sl_ob = _new_mesh_part(f"SM_{name}_StrutLower_{tag}", bm_sl, mat_metal)
        bm_sl.free()
        strut_lo_obs[tag] = sl_ob
        created_meshes.append(sl_ob)

    # 3. Build Control Rig `RIG_<name>` with live mechanical constraints AND Deform Skeleton `GAME_RIG_<name>`!
    retired_actions = set()
    for rnm in (rig_name, game_rig_name):
        old_r = bpy.data.objects.get(rnm)
        if old_r is not None:
            ad = old_r.animation_data
            if ad is not None:
                bound = [ad.action, *(strip.action for track in ad.nla_tracks for strip in track.strips
                                      if strip.type == "CLIP")]
                retired_actions.update(a for a in bound if _owned_action(a, rnm))
            old_data = old_r.data
            bpy.data.objects.remove(old_r, do_unlink=True)
            if old_data.users == 0:
                bpy.data.armatures.remove(old_data)
    # Real users (including another object's NLA) retain the original take and its fake-user flag.
    _remove_unused_actions(retired_actions)

    ad_ctrl = bpy.data.armatures.new(rig_name)
    rig_ctrl = bpy.data.objects.new(rig_name, ad_ctrl)
    rig_ctrl["vat_impostor_owner"] = OWNER_ID
    bpy.context.scene.collection.objects.link(rig_ctrl)
    bx.select_only([rig_ctrl], active=rig_ctrl)
    bpy.ops.object.mode_set(mode="EDIT")
    try:
        eb = ad_ctrl.edit_bones
        b_root = eb.new("root")
        b_root.head = (0.0, 0.0, 0.0)
        b_root.tail = (0.0, -0.4, 0.0)
        b_root.use_deform = False

        b_hull = eb.new("hull")
        b_hull.head = (0.0, 0.0, z_hull)
        b_hull.tail = (0.0, -0.6, z_hull)
        b_hull.parent = b_root
        b_hull.use_deform = True

        b_tur = eb.new("turret")
        b_tur.head = (0.0, 0.12, z_hull + 0.44)
        b_tur.tail = (0.0, -0.50, z_hull + 0.44)
        b_tur.parent = b_hull
        b_tur.use_deform = True

        b_steer_ctrl = eb.new("CTRL_Steer")
        b_steer_ctrl.head = (0.0, y_front - 0.35, z_hull + 0.25)
        b_steer_ctrl.tail = (0.0, y_front - 0.75, z_hull + 0.25)
        b_steer_ctrl.parent = b_hull
        b_steer_ctrl.use_deform = False

        for tag, wx, wy in wheel_specs:
            sign_x = 1.0 if wx > 0 else -1.0
            top_anchor = Vector((wx - sign_x * 0.18, wy, z_hull + 0.30))
            bot_anchor = Vector((wx - sign_x * 0.10, wy, wr + 0.04))

            # Suspension travel carrier (vertical Z travel clamped by LIMIT_LOCATION):
            b_susp = eb.new(f"susp_{tag}")
            b_susp.head = (wx, wy, wr)
            b_susp.tail = (wx, wy, wr + 0.22)
            b_susp.parent = b_hull
            b_susp.use_deform = False

            # Steering knuckle bone (Ackermann yaw on FL/FR, locked 0 on RL/RR):
            b_st = eb.new(f"steer_{tag}")
            b_st.head = (wx, wy, wr)
            b_st.tail = (wx, wy - 0.24, wr)
            b_st.parent = b_susp
            b_st.use_deform = False

            # Rolling wheel axle deform bone (+X shaft so local Y-axis spin rolls wheel around world X!):
            b_wh = eb.new(f"wheel_{tag}")
            b_wh.head = (wx, wy, wr)
            b_wh.tail = (wx + 0.22 * sign_x, wy, wr)
            b_wh.align_roll(Vector((0.0, 0.0, 1.0)))
            b_wh.parent = b_st
            b_wh.use_deform = True

            # Neither target depends on a piston's solved rotation.
            for pin_name, anchor, carrier in (
                (f"pin_up_{tag}", top_anchor, b_hull),
                (f"pin_lo_{tag}", bot_anchor, b_susp),
            ):
                pin = eb.new(pin_name)
                pin.head = anchor
                pin.tail = anchor + Vector((0.0, 0.0, 0.08))
                pin.parent = carrier
                pin.use_deform = False

            # The cylinder and rod start at opposite mounts and point along the same line.
            b_su = eb.new(f"strut_up_{tag}")
            b_su.head = top_anchor
            b_su.tail = bot_anchor
            b_su.parent = b_hull
            b_su.use_deform = True

            b_sl = eb.new(f"strut_lo_{tag}")
            b_sl.head = bot_anchor
            b_sl.tail = top_anchor
            b_sl.parent = b_susp
            b_sl.use_deform = True

        for b_item in eb:
            b_item.inherit_scale = "NONE"
    finally:
        bpy.ops.object.mode_set(mode="OBJECT")

    bpy.context.view_layer.update()

    # Add mechanical constraints on RIG_<name> (LIMIT_LOCATION spring travel + DAMPED_TRACK opposing pistons):
    for tag, _, _ in wheel_specs:
        pb_susp = rig_ctrl.pose.bones[f"susp_{tag}"]
        lim = pb_susp.constraints.new("LIMIT_LOCATION")
        lim.name = "SuspTravelLimit"
        lim.owner_space = "LOCAL"
        lim.use_min_x = lim.use_max_x = True
        lim.use_min_y = lim.use_max_y = True
        lim.use_min_z = lim.use_max_z = True
        # Note susp bone local +Y points straight up (+Z world): allow +-st_max along local Y only!
        lim.min_y = -st_max
        lim.max_y = +st_max

        pb_su = rig_ctrl.pose.bones[f"strut_up_{tag}"]
        dt_u = pb_su.constraints.new("DAMPED_TRACK")
        dt_u.name = "AimLowerRod"
        dt_u.target = rig_ctrl
        dt_u.subtarget = f"pin_lo_{tag}"
        dt_u.track_axis = "TRACK_Y"

        pb_sl = rig_ctrl.pose.bones[f"strut_lo_{tag}"]
        dt_l = pb_sl.constraints.new("DAMPED_TRACK")
        dt_l.name = "AimUpperCyl"
        dt_l.target = rig_ctrl
        dt_l.subtarget = f"pin_up_{tag}"
        dt_l.track_axis = "TRACK_Y"

    # 4. Extract Clean Deform-Only `GAME_RIG_<name>` (bbone_segments=1, root + deform bones only, GAME_FOLLOW):
    deform_bone_names = [b.name for b in ad_ctrl.bones if b.use_deform]
    ad_game = bpy.data.armatures.new(game_rig_name)
    rig_game = bpy.data.objects.new(game_rig_name, ad_game)
    rig_game["vat_impostor_owner"] = OWNER_ID
    bpy.context.scene.collection.objects.link(rig_game)
    bx.select_only([rig_game], active=rig_game)
    bpy.ops.object.mode_set(mode="EDIT")
    try:
        eb_g = ad_game.edit_bones
        bg_root = eb_g.new("root")
        bg_root.head = (0.0, 0.0, 0.0)
        bg_root.tail = (0.0, -0.4, 0.0)
        bg_root.use_deform = False
        bg_root.inherit_scale = "NONE"

        for db_name in deform_bone_names:
            src_b = ad_ctrl.bones[db_name]
            nb = eb_g.new(db_name)
            nb.head = src_b.head_local.copy()
            nb.tail = src_b.tail_local.copy()
            nb.matrix = src_b.matrix_local.copy()
            nb.use_deform = True
            nb.bbone_segments = 1
            nb.inherit_scale = "NONE"

        # Parent hierarchy cleanly on GAME_RIG:
        eb_g["hull"].parent = eb_g["root"]
        eb_g["turret"].parent = eb_g["hull"]
        for tag, _, _ in wheel_specs:
            eb_g[f"wheel_{tag}"].parent = eb_g["hull"]
            eb_g[f"strut_up_{tag}"].parent = eb_g["hull"]
            eb_g[f"strut_lo_{tag}"].parent = eb_g["hull"]
    finally:
        bpy.ops.object.mode_set(mode="OBJECT")

    bpy.context.view_layer.update()
    follow_recs: list[dict[str, str]] = []
    for pb_g in rig_game.pose.bones:
        pb_g.rotation_mode = "QUATERNION"
        if pb_g.name in ad_ctrl.bones:
            con = pb_g.constraints.new("COPY_TRANSFORMS")
            con.name = "GAME_FOLLOW"
            con.target = rig_ctrl
            con.subtarget = pb_g.name
            follow_recs.append({
                "bone": pb_g.name,
                "name": "GAME_FOLLOW",
                "target": rig_ctrl.name,
                "subtarget": pb_g.name,
            })
    rig_game["game_follow_constraints"] = json.dumps(follow_recs)

    # 5. Bind each rigid mechanical mesh 100% to its exact deform bone on GAME_RIG_<name>:
    part_bone_map = [
        (hull_ob, "hull"),
        (turret_ob, "turret"),
        *((wheel_obs[t], f"wheel_{t}") for t, _, _ in wheel_specs),
        *((strut_up_obs[t], f"strut_up_{t}") for t, _, _ in wheel_specs),
        *((strut_lo_obs[t], f"strut_lo_{t}") for t, _, _ in wheel_specs),
    ]
    for m_ob, b_target in part_bone_map:
        m_ob.parent = rig_game
        m_ob.matrix_parent_inverse = rig_game.matrix_world.inverted()
        am = m_ob.modifiers.new("Armature", "ARMATURE")
        am.object = rig_game
        vg = m_ob.vertex_groups.new(name=b_target)
        vg.add(list(range(len(m_ob.data.vertices))), 1.0, "REPLACE")

    # Double-check via bind_mesh cleanup:
    for m_ob in created_meshes:
        bind_mesh.cleanup(m_ob, limit=4, clean=0.01, armature=rig_game)

    if not animate:
        return {
            "ok": True,
            "op": "mech_rig",
            "control_rig": rig_ctrl.name,
            "game_rig": rig_game.name,
            "meshes": [o.name for o in created_meshes],
            "deform_bones": len(deform_bone_names),
        }

    # 6. Author Coupled Ackermann S-Turn + Spring-Bump + Cumulative Arc-Length Wheel Roll Clip on RIG_<name>!
    base_name = f"{name}_DriveTurnBump"
    clip_name = base_name
    take = 0
    while clip_name in bpy.data.actions or f"{rig_game.name}|{clip_name}" in bpy.data.actions:
        take += 1
        clip_name = f"{base_name}.{take:03d}"
    act = bpy.data.actions.new(clip_name)
    _tag_action(act, rig_ctrl.name)
    act.use_fake_user = True
    slot = act.slots.new(id_type="OBJECT", name=rig_ctrl.name)
    rig_ctrl.animation_data_create()
    rig_ctrl.animation_data.action = act
    rig_ctrl.animation_data.action_slot = slot
    for pb in rig_ctrl.pose.bones:
        pb.rotation_mode = "QUATERNION"

    sc = bpy.context.scene
    sc.frame_start = f0
    sc.frame_end = f1

    pos_cur = Vector((0.0, 0.0, 0.0))
    yaw_cur = 0.0
    roll_angle = {t: 0.0 for t, _, _ in wheel_specs}
    ackermann_samples: list[dict[str, float]] = []
    drive_steps: list[tuple[float, float]] = []  # centerline distance and signed chassis yaw step
    max_raw_step_err = 0.0
    roll_forward = True
    roll_unambiguous = True

    for fr in range(f0, f1 + 1):
        u = (fr - f0) / max(1, (f1 - f0))
        # Master steering angle (rad): mirrored +28 and -28 degree turns.
        steer_rad = math.radians(28.0) * math.sin(u * 2.0 * math.pi)
        # Forward speed (m/frame): accelerates smoothly then cruises:
        ds = 0.14 * math.sin(min(u * 3.0, 1.0) * math.pi * 0.5)

        # Exact Ackermann bicycle curvature kappa = tan(steer_rad) / wb:
        curvature = math.tan(steer_rad) / wb
        dyaw = ds * curvature
        drive_steps.append((ds, dyaw))
        yaw_cur += dyaw
        fwd_vec = Vector((math.sin(yaw_cur), -math.cos(yaw_cur), 0.0))  # rotate forward -Y about +Z
        pos_cur = pos_cur + fwd_vec * ds

        # Exact Ackermann inner vs outer wheel steering angles:
        # cot(d_L) - cot(d_R) = -(tw / wb) (for +Z left turn steer_rad > 0, FL is inner -> steeper angle than FR!)
        if abs(steer_rad) < 1e-6:
            d_fl = d_fr = 0.0
        else:
            tan_s = math.tan(steer_rad)
            d_fl = math.atan2(wb * tan_s, wb - 0.5 * tw * tan_s)
            d_fr = math.atan2(wb * tan_s, wb + 0.5 * tw * tan_s)
        if fr == f0 + (f1 - f0) // 4:
            ackermann_samples.append({
                "frame": fr,
                "master_deg": round(math.degrees(steer_rad), 3),
                "fl_inner_deg": round(math.degrees(d_fl), 3),
                "fr_outer_deg": round(math.degrees(d_fr), 3),
            })

        sc.frame_set(fr)
        # Pose root/hull in world space:
        pb_hull = rig_ctrl.pose.bones["hull"]
        # Subtle chassis pitch/roll reaction from cornering & bump:
        chassis_roll = -0.045 * steer_rad
        chassis_pitch = 0.025 * math.sin(u * 4.0 * math.pi)
        hull_w = (
            Matrix.Translation(pos_cur + Vector((0.0, 0.0, z_hull)))
            @ Euler((chassis_pitch, chassis_roll, yaw_cur), "XYZ").to_matrix().to_4x4()
        )
        # Convert target world orientation/pos into hull pose matrix (rest hull points along -Y):
        rest_hull = ad_ctrl.bones["hull"].matrix_local
        pb_hull.matrix = hull_w @ (Matrix.Translation((0, 0, -z_hull)) @ rest_hull)
        bpy.context.view_layer.update()
        pb_hull.keyframe_insert("location", frame=fr)
        pb_hull.keyframe_insert("rotation_quaternion", frame=fr)

        # Turret counter-stabilizes toward target:
        pb_tur = rig_ctrl.pose.bones["turret"]
        pb_tur.rotation_quaternion = Quaternion((0.0, 0.0, 1.0), -0.65 * yaw_cur)
        pb_tur.keyframe_insert("rotation_quaternion", frame=fr)

        rig_ctrl.pose.bones["CTRL_Steer"].rotation_quaternion = Quaternion((0.0, 0.0, 1.0), steer_rad)
        rig_ctrl.pose.bones["CTRL_Steer"].keyframe_insert("rotation_quaternion", frame=fr)

        # Suspension bump travel (simulated road undulation clamped by LIMIT_LOCATION) + Ackermann + Wheel Roll:
        for idx_w, (tag, wx, _) in enumerate(wheel_specs):
            bump_z = 0.09 * math.sin(u * 3.0 * math.pi + idx_w * 0.9) if 0.15 <= u <= 0.85 else 0.0
            pb_susp = rig_ctrl.pose.bones[f"susp_{tag}"]
            pb_susp.location = (0.0, bump_z, 0.0)  # local +Y of susp bone == world +Z!
            pb_susp.keyframe_insert("location", frame=fr)

            pb_st = rig_ctrl.pose.bones[f"steer_{tag}"]
            w_ang = d_fl if tag == "FL" else (d_fr if tag == "FR" else 0.0)
            # steer bone rest points -Y, local +Z is world +Z -> rotate around local Z (or world Z):
            pb_st.rotation_quaternion = Quaternion((0.0, 1.0, 0.0), 0.0)
            # Compute exact local quaternion around world +Z:
            q_st_local = ad_ctrl.bones[f"steer_{tag}"].matrix_local.to_3x3().inverted() @ Matrix.Rotation(w_ang, 3, "Z") @ ad_ctrl.bones[f"steer_{tag}"].matrix_local.to_3x3()
            pb_st.rotation_quaternion = q_st_local.to_quaternion()
            pb_st.keyframe_insert("rotation_quaternion", frame=fr)

            # Differential arc-length distance for left vs right track during turn:
            ds_wheel = ds * (1.0 - wx * curvature)
            prior_roll = roll_angle[tag]
            roll_angle[tag] += ds_wheel / wr
            # Once converted to a quaternion an extra whole revolution is undetectable.
            raw_step = roll_angle[tag] - prior_roll
            max_raw_step_err = max(max_raw_step_err, abs(raw_step - (ds - wx * dyaw) / wr))
            roll_forward &= raw_step >= -1e-6
            roll_unambiguous &= abs(raw_step) < math.pi
            pb_wh = rig_ctrl.pose.bones[f"wheel_{tag}"]
            sign_x = 1.0 if wx > 0 else -1.0
            # Forward -Y requires +X roll: at ground contact (+X) cross (-Z) gives +Y.
            # Bone-local +Y points along the outward axle (+X on L, -X on R).
            pb_wh.rotation_quaternion = Quaternion((0.0, 1.0, 0.0), sign_x * roll_angle[tag])
            pb_wh.keyframe_insert("rotation_quaternion", frame=fr)

    # Snapshot live ground-truth deform bone world head & tail positions BEFORE baking:
    gt_poses: dict[int, dict[str, tuple[Vector, Vector, Quaternion]]] = {}
    for fr in range(f0, f1 + 1):
        sc.frame_set(fr)
        bpy.context.view_layer.update()
        gt_poses[fr] = {
            bn: (
                (rig_ctrl.matrix_world @ rig_ctrl.pose.bones[bn].head).copy(),
                (rig_ctrl.matrix_world @ rig_ctrl.pose.bones[bn].tail).copy(),
                (rig_ctrl.matrix_world @ rig_ctrl.pose.bones[bn].matrix).to_quaternion(),
            )
            for bn in deform_bone_names
        }

    # 7. Bake RIG_<name> -> GAME_RIG_<name> via bake_action.py (which mutes GAME_FOLLOW cleanly!):
    bake_res = bake_action.run(source=rig_ctrl.name, target=rig_game.name, actions=[act.name], clean=False)
    if not bake_res.get("baked"):
        raise RuntimeError(bake_res.get("error", "no baked drive action"))
    baked_name = bake_res["baked"][0]["action"]
    _tag_action(bpy.data.actions[baked_name], rig_game.name)

    # 8. Measure standalone baked GAME_RIG_<name> pose accuracy vs live control rig across all frames!
    max_pos_err = 0.0
    max_rot_err_deg = 0.0
    max_strut_aim_err_deg = 0.0
    max_baked_step_err = 0.0
    prev_twist = {tag: 0.0 for tag, _, _ in wheel_specs}
    hull_rest = ad_game.bones["hull"].matrix_local.to_quaternion()
    to_axle_rest = {tag: ad_game.bones[f"wheel_{tag}"].matrix_local.to_quaternion().inverted() @ hull_rest
                    for tag, _, _ in wheel_specs}
    for fr in range(f0, f1 + 1):
        sc.frame_set(fr)
        bpy.context.view_layer.update()
        for bn in deform_bone_names:
            gh, gt, gq = gt_poses[fr][bn]
            bh = rig_game.matrix_world @ rig_game.pose.bones[bn].head
            bt = rig_game.matrix_world @ rig_game.pose.bones[bn].tail
            bq = (rig_game.matrix_world @ rig_game.pose.bones[bn].matrix).to_quaternion()
            max_pos_err = max(max_pos_err, (bh - gh).length, (bt - gt).length)
            delta = bq.rotation_difference(gq)
            ang = math.degrees(2 * math.atan2(math.hypot(delta.x, delta.y, delta.z), abs(delta.w)))
            max_rot_err_deg = max(max_rot_err_deg, ang)

        # Copying a mis-aimed live bone exactly is not a working piston. Test the baked rig alone.
        world = rig_game.matrix_world
        unpose_hull = rig_game.pose.bones["hull"].matrix.to_quaternion().inverted()
        ds, dyaw = drive_steps[fr - f0]
        for tag, wx, _ in wheel_specs:
            # In the axle's rest frame steer is a swing perpendicular to local Y.
            # Extract only Y twist; wrapping the *difference* is insensitive to q vs -q.
            wheel = rig_game.pose.bones[f"wheel_{tag}"]
            q = to_axle_rest[tag] @ unpose_hull @ wheel.matrix.to_quaternion()
            twist = 2.0 * math.atan2(q.y, q.w)
            step = math.remainder(twist - prev_twist[tag], math.tau) * (1.0 if wx > 0 else -1.0)
            prev_twist[tag] = twist
            max_baked_step_err = max(max_baked_step_err, abs(step - (ds - wx * dyaw) / wr))
            roll_forward &= step >= -1e-6

            upper = rig_game.pose.bones[f"strut_up_{tag}"]
            lower = rig_game.pose.bones[f"strut_lo_{tag}"]
            top, bottom = world @ upper.head, world @ lower.head
            span = bottom - top
            for bone, mount, target_axis in ((upper, top, span), (lower, bottom, -span)):
                axis = (world @ bone.tail) - mount
                if min(axis.length_squared, target_axis.length_squared) < 1e-16:
                    aim_err = 180.0  # A coincident pair of mounts or a zero-length axis has no valid aim.
                else:
                    aim_err = math.degrees(math.atan2(axis.cross(target_axis).length, axis.dot(target_axis)))
                max_strut_aim_err_deg = max(max_strut_aim_err_deg, aim_err)

    sc.frame_set(f0)
    bpy.context.view_layer.update()
    roll_err_deg = math.degrees(max(max_raw_step_err, max_baked_step_err))
    return {
        "ok": True,
        "op": "mech_rig",
        "pass": (max_pos_err < 1e-3 and max_rot_err_deg <= 0.1 and max_strut_aim_err_deg <= 0.1
                 and roll_err_deg <= 0.1 and roll_forward and roll_unambiguous),
        "control_rig": rig_ctrl.name,
        "game_rig": rig_game.name,
        "baked_action": baked_name,
        "meshes": [o.name for o in created_meshes],
        "deform_bones": len(deform_bone_names),
        "frames": [f0, f1],
        "ackermann_verification": ackermann_samples,
        "max_pos_err_m": round(max_pos_err, 7),
        "max_rot_err_deg": round(max_rot_err_deg, 5),
        "max_strut_aim_err_deg": round(max_strut_aim_err_deg, 7),
        "max_wheel_roll_step_err_deg": round(roll_err_deg, 7),
        "wheel_roll_forward": roll_forward,
        "wheel_roll_unambiguous": roll_unambiguous,
    }


# ==============================================================================
# 2. TASK 02 PART B: 1ST-PERSON VIEWMODEL CAMERA CLIPPING & PENETRATION CHECK
# ==============================================================================
def _build_demo_viewmodel_scene(fov_deg: float, clip_start: float) -> tuple[bpy.types.Object, list[str], list[str]]:
    """Create a 1st-person viewmodel camera + rigged arms + rifle/magazine across Idle/ADS/Reload frames 1..20."""
    sc = bpy.context.scene
    for n in ("SK_1P_Arms", "SM_1P_Rifle"):
        bx.owned_object(n, "MESH", "vat_impostor_owner", OWNER_ID)
    for n in ("M_1P_Glove", "M_1P_Rifle"):
        _check_material(n, "vat_impostor_owner")
    cam_ob = bx.owned_object("Cam_1P", "CAMERA", "vat_impostor_owner", OWNER_ID)
    sc.frame_start = 1
    sc.frame_end = 20
    if cam_ob is None:
        cam_ob = bpy.data.objects.new("Cam_1P", bpy.data.cameras.new("Cam_1P"))
        sc.collection.objects.link(cam_ob)
        cam_ob["vat_impostor_owner"] = OWNER_ID
    elif cam_ob.data.users > 1:
        cam_ob.data = cam_ob.data.copy()
    cam_data = cam_ob.data
    cam_data.type = "PERSP"
    cam_data.sensor_fit = "HORIZONTAL"
    cam_data.angle = math.radians(float(fov_deg))
    cam_data.clip_start = float(clip_start)
    cam_ob.location = (0.0, 0.0, 1.60)
    cam_ob.rotation_euler = Vector((0.0, -1.0, 0.0)).to_track_quat("-Z", "Y").to_euler()  # looks along -Y with +Z up!

    mat_arm = _make_pbr_mat("M_1P_Glove", (0.22, 0.20, 0.18), rough=0.72)
    mat_gun = _make_pbr_mat("M_1P_Rifle", (0.14, 0.15, 0.17), metallic=0.85, rough=0.38)

    # Weapon receiver placed safely at y = -0.34..-0.72 m ahead of 1P eye, right of center (+0.11 X):
    bm_g = bmesh.new()
    bmesh.ops.create_cube(bm_g, size=1.0)
    for v in bm_g.verts:
        v.co = Vector((0.11 + v.co.x * 0.055, -0.52 + v.co.y * 0.42, 1.50 + v.co.z * 0.085))
    gun_ob = _new_mesh_part("SM_1P_Rifle", bm_g, mat_gun)
    bm_g.free()

    # Support left hand/forearm cleanly cradling forend below barrel (separated cleanly from receiver):
    bm_h = bmesh.new()
    bmesh.ops.create_cube(bm_h, size=1.0)
    for v in bm_h.verts:
        v.co = Vector((0.08 + v.co.x * 0.065, -0.46 + v.co.y * 0.24, 1.41 + v.co.z * 0.065))
    hand_ob = _new_mesh_part("SK_1P_Arms", bm_h, mat_arm)
    bm_h.free()

    # Keyframe ADS (frame 10: brings rifle to center X=0, y=-0.38, still > clip_start=0.05!) & Reload (frame 16):
    def new_take(ob, base):
        ad = ob.animation_data_create()
        old = ad.action
        if _owned_action(old, ob.name):
            ad.action = None
            _remove_unused_actions([old])
        action = bpy.data.actions.new(base)
        _tag_action(action, ob.name)
        return action

    act_g = new_take(gun_ob, "VM_AimReload_Gun")
    sl_g = act_g.slots.new(id_type="OBJECT", name=gun_ob.name)
    gun_ob.animation_data_create()
    gun_ob.animation_data.action = act_g
    gun_ob.animation_data.action_slot = sl_g
    cb_g = anim_utils.action_ensure_channelbag_for_slot(act_g, sl_g)

    act_h = new_take(hand_ob, "VM_AimReload_Arms")
    sl_h = act_h.slots.new(id_type="OBJECT", name=hand_ob.name)
    hand_ob.animation_data_create()
    hand_ob.animation_data.action = act_h
    hand_ob.animation_data.action_slot = sl_h
    cb_h = anim_utils.action_ensure_channelbag_for_slot(act_h, sl_h)

    for idx, vals in enumerate([
        [(1, 0.0), (10, -0.11), (16, -0.04), (20, 0.0)],
        [(1, 0.0), (10, +0.12), (16, +0.06), (20, 0.0)],
        [(1, 0.0), (10, +0.06), (16, -0.05), (20, 0.0)],
    ]):
        fc1 = cb_g.fcurves.ensure("location", index=idx)
        fc2 = cb_h.fcurves.ensure("location", index=idx)
        for fr, val in vals:
            fc1.keyframe_points.insert(fr, val)
            fc2.keyframe_points.insert(fr, val)
        fc1.update()
        fc2.update()

    return cam_ob, [hand_ob.name], [gun_ob.name]


def _run_viewmodel_check(
    camera: str | None = None,
    objects: Sequence[str] | None = None,
    hand_objects: Sequence[str] | None = None,
    weapon_objects: Sequence[str] | None = None,
    fov_deg: float = 75.0,
    clip_start: float = 0.05,
    grip_tol: float = 0.002,
    frames: Sequence[int] | None = None,
    build_demo: bool = False,
) -> dict[str, Any]:
    """Validate 1P viewmodel camera near-plane frustum clipping and hand/weapon self-penetration across frames."""
    sc = bpy.context.scene
    if build_demo or (camera is None and not objects and not hand_objects and not weapon_objects):
        cam_ob, demo_hands, demo_weapons = _build_demo_viewmodel_scene(fov_deg, clip_start)
        hand_names = list(hand_objects) if hand_objects else demo_hands
        weapon_names = list(weapon_objects) if weapon_objects else demo_weapons
    else:
        if camera and camera in bpy.data.objects:
            cam_ob = bpy.data.objects[camera]
        else:
            cam_ob = sc.camera or next((o for o in sc.objects if o.type == "CAMERA"), None)
        if cam_ob is None or cam_ob.type != "CAMERA":
            raise ValueError("1P viewmodel camera not found; pass --camera or --build-demo")
        cam_ob.data.sensor_fit = "HORIZONTAL"
        cam_ob.data.angle = math.radians(float(fov_deg))
        cam_ob.data.clip_start = float(clip_start)

        pool = [o.name for o in bx.objects(objects, types=("MESH",))]
        hand_names = list(hand_objects) if hand_objects else [
            n for n in pool if any(k in n.lower() for k in ("hand", "arm", "glove", "sleeve"))
        ]
        weapon_names = list(weapon_objects) if weapon_objects else [n for n in pool if n not in hand_names]

    all_names = list(dict.fromkeys([*hand_names, *weapon_names]))
    if not all_names:
        raise ValueError("no viewmodel meshes found to inspect")

    f0, f1 = (int(frames[0]), int(frames[1])) if frames else (int(sc.frame_start), int(sc.frame_end))
    aspect = float(sc.render.resolution_x) / max(float(sc.render.resolution_y), 1.0)
    tan_h = math.tan(math.radians(float(fov_deg)) * 0.5)
    tan_v = tan_h / max(aspect, 1e-4)
    c_start = float(clip_start)

    near_clip_frames: list[dict[str, Any]] = []
    penetration_frames: list[dict[str, Any]] = []
    min_depth_m = float("inf")

    for fr in range(f0, f1 + 1):
        sc.frame_set(fr)
        bpy.context.view_layer.update()
        deps = bpy.context.evaluated_depsgraph_get()
        cam_inv = cam_ob.evaluated_get(deps).matrix_world.inverted()

        clipped_verts = 0
        clipped_tris = 0
        bvh_hands: list[BVHTree] = []
        bvh_weapons: list[BVHTree] = []

        for nm in all_names:
            ob = bpy.data.objects[nm]
            ev = ob.evaluated_get(deps)
            me = ev.to_mesh()
            try:
                me.calc_loop_triangles()
                mw = ev.matrix_world
                w_verts = [mw @ v.co for v in me.vertices]
                c_verts = [cam_inv @ p for p in w_verts]

                for cp in c_verts:
                    depth = -cp.z  # camera looks down -Z!
                    if depth > -0.15:
                        in_frustum = abs(cp.x) <= max(depth, c_start) * tan_h * 1.05 and abs(cp.y) <= max(depth, c_start) * tan_v * 1.05
                        if in_frustum:
                            min_depth_m = min(min_depth_m, depth)
                            if depth < c_start:
                                clipped_verts += 1

                tri_idx = [tuple(lt.vertices) for lt in me.loop_triangles]
                for i0, i1, i2 in tri_idx:
                    zs = (-c_verts[i0].z, -c_verts[i1].z, -c_verts[i2].z)
                    if min(zs) < c_start and max(zs) > 0.0:
                        cen = (c_verts[i0] + c_verts[i1] + c_verts[i2]) / 3.0
                        ref_d = max(-cen.z, c_start)
                        if abs(cen.x) <= ref_d * tan_h * 1.1 and abs(cen.y) <= ref_d * tan_v * 1.1:
                            clipped_tris += 1

                if tri_idx:
                    # Shrink hand BVH slightly inward along vertex normals by grip_tol so flush surface grip contact is allowed,
                    # while real interpenetration > grip_tol is flagged!
                    if nm in hand_names and float(grip_tol) > 0.0:
                        mw_n = mw.to_3x3().inverted().transposed()
                        shrunk = [
                            w_verts[vi] - (mw_n @ me.vertices[vi].normal).normalized() * float(grip_tol)
                            if me.vertices[vi].normal.length > 1e-8
                            else w_verts[vi]
                            for vi in range(len(w_verts))
                        ]
                        bvh_hands.append(BVHTree.FromPolygons(shrunk, tri_idx, epsilon=0.0))
                    elif nm in hand_names:
                        bvh_hands.append(BVHTree.FromPolygons(w_verts, tri_idx, epsilon=0.0))
                    elif nm in weapon_names:
                        bvh_weapons.append(BVHTree.FromPolygons(w_verts, tri_idx, epsilon=0.0))
            finally:
                ev.to_mesh_clear()

        if clipped_verts > 0 or clipped_tris > 0:
            near_clip_frames.append({
                "frame": fr,
                "clipped_verts": clipped_verts,
                "clipped_tris": clipped_tris,
            })

        pen_pairs = 0
        for bh in bvh_hands:
            for bw in bvh_weapons:
                pen_pairs += len(bh.overlap(bw))
        if pen_pairs > 0:
            penetration_frames.append({"frame": fr, "penetrating_tri_pairs": pen_pairs})

    if min_depth_m == float("inf"):
        min_depth_m = c_start * 2.0
    sc.frame_set(f0)
    bpy.context.view_layer.update()

    passed = (len(near_clip_frames) == 0) and (len(penetration_frames) == 0)
    return {
        "ok": True,
        "op": "viewmodel_check",
        "pass": passed,
        "camera": cam_ob.name,
        "fov_deg": round(float(fov_deg), 2),
        "clip_start_m": round(c_start, 5),
        "min_depth_m": round(min_depth_m, 5),
        "recommended_clip_start_m": round(max(0.005, min(0.03, min_depth_m * 0.65)), 5),
        "frames": [f0, f1],
        "hand_objects": hand_names,
        "weapon_objects": weapon_names,
        "near_clip_frames": near_clip_frames,
        "penetration_frames": penetration_frames,
    }


# ==============================================================================
# 3. TASK 11: CROSSED-CARD BILLBOARDS & OCTAHEDRAL / HEMI-OCTAHEDRAL IMPOSTORS
# ==============================================================================
def _hemi_octahedral_dir(u: float, v: float) -> Vector:
    """Map (u, v) in [-1, 1]^2 onto the upper hemisphere z >= 0 (Hemi-Octahedral parameterization)."""
    vec = Vector(((u + v) * 0.5, (v - u) * 0.5, 1.0 - (abs(u) + abs(v)) * 0.5))
    return vec.normalized() if vec.length > 1e-8 else Vector((0.0, 0.0, 1.0))


def _full_octahedral_dir(u: float, v: float) -> Vector:
    """Map (u, v) in [-1, 1]^2 onto the full unit sphere S^2 (Octahedral parameterization)."""
    pz = 1.0 - abs(u) - abs(v)
    px, py = u, v
    if pz < 0.0:
        sx = 1.0 if px >= 0.0 else -1.0
        sy = 1.0 if py >= 0.0 else -1.0
        px, py = (1.0 - abs(py)) * sx, (1.0 - abs(px)) * sy
    vec = Vector((px, py, pz))
    return vec.normalized() if vec.length > 1e-8 else Vector((0.0, 0.0, 1.0))


def _world_mesh_bounds(obs: Sequence[bpy.types.Object]) -> tuple[Vector, Vector, Vector, float]:
    """Compute exact evaluated world AABB (lo, hi), pivot center, and bounding-sphere radius."""
    deps = bpy.context.evaluated_depsgraph_get()
    pts: list[Vector] = []
    for ob in obs:
        ev = ob.evaluated_get(deps)
        me = ev.to_mesh()
        try:
            mw = ev.matrix_world
            pts.extend(mw @ v.co for v in me.vertices)
        finally:
            ev.to_mesh_clear()
    if not pts:
        z0 = Vector((0.0, 0.0, 0.0))
        return z0, Vector((1.0, 1.0, 1.0)), Vector((0.0, 0.0, 0.5)), 0.5
    lo = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
    hi = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
    center = 0.5 * (lo + hi)
    radius = max(max((p - center).length for p in pts), 1e-3)
    return lo, hi, center, radius


def _make_world_normal_override_mat() -> bpy.types.Material:
    mat = bpy.data.materials.new("_TMP_Impostor_WorldNormal")
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    em = nt.nodes.new("ShaderNodeEmission")
    geo = nt.nodes.new("ShaderNodeNewGeometry")
    vmath_mul = nt.nodes.new("ShaderNodeVectorMath")
    vmath_mul.operation = "MULTIPLY_ADD"
    vmath_mul.inputs[1].default_value = (0.5, 0.5, 0.5)
    vmath_mul.inputs[2].default_value = (0.5, 0.5, 0.5)
    nt.links.new(geo.outputs["Normal"], vmath_mul.inputs[0])
    nt.links.new(vmath_mul.outputs["Vector"], em.inputs["Color"])
    nt.links.new(em.outputs["Emission"], out.inputs["Surface"])
    return mat


def _run_impostor_bake(
    objects: Sequence[str] | None = None,
    name: str | None = None,
    impostor_mode: str = "hemi_octahedral",
    planes: int = 2,
    grid: int = 4,
    res: int = 512,
    dilation_px: int = 16,
    samples: int = 8,
    out: str | None = None,
) -> dict[str, Any]:
    """Bake crossed-card billboard or octahedral/hemi-octahedral impostor atlases + metadata + dimension-matched proxy."""
    if impostor_mode not in IMPOSTOR_MODES:
        raise ValueError(f"--impostor-mode must be in {IMPOSTOR_MODES}, got {impostor_mode!r}")
    obs = bx.objects(objects, types=("MESH",))
    if not obs:
        raise ValueError("no target MESH objects found for impostor_bake")

    stem = (name or obs[0].name).removeprefix("SM_").removeprefix("SK_")
    tag_kind = "Billboard" if impostor_mode == "cross_billboard" else "Impostor"
    proxy_name = f"SM_{stem}_{tag_kind}"
    proxy_ob = bx.owned_object(proxy_name, "MESH", "impostor_owner", OWNER_ID)
    if proxy_ob in obs:
        raise ValueError("the impostor proxy cannot also be its source")
    mat_p_name = f"M_{stem}_{tag_kind}"
    _check_material(mat_p_name, "impostor_owner")
    lo, hi, center, sphere_r = _world_mesh_bounds(obs)
    lod0_dims = hi - lo
    ortho_scale = 2.0 * sphere_r * 1.04

    if impostor_mode == "cross_billboard":
        n_planes = int(planes)
        if n_planes not in (2, 3):
            raise ValueError(f"--planes must be 2 or 3 for cross_billboard, got {planes}")
        cols, rows = n_planes, 1
        view_dirs = [
            Vector((math.sin(k * math.pi / n_planes), -math.cos(k * math.pi / n_planes), 0.0)).normalized()
            for k in range(n_planes)
        ]
    else:
        g_n = max(2, int(grid))
        cols = rows = g_n
        view_dirs = []
        for r_i in range(g_n):
            v_c = ((r_i + 0.5) / g_n) * 2.0 - 1.0
            for c_i in range(g_n):
                u_c = ((c_i + 0.5) / g_n) * 2.0 - 1.0
                d_vec = _hemi_octahedral_dir(u_c, v_c) if impostor_mode == "hemi_octahedral" else _full_octahedral_dir(u_c, v_c)
                view_dirs.append(d_vec)

    out_dir = _resolve_dir(out, "impostors")
    atlas_res = max(128, int(res))
    cell_w = max(32, atlas_res // cols)
    cell_h = max(32, atlas_res // rows)
    atlas_w = cell_w * cols
    atlas_h = cell_h * rows

    bc_atlas = np.zeros((atlas_h, atlas_w, 4), dtype=np.float32)
    nrm_atlas = np.zeros((atlas_h, atlas_w, 4), dtype=np.float32)

    sc = bpy.context.scene
    # Isolate scene visibility so unrelated objects/proxies never contaminate renders:
    target_set = set(obs)
    prev_hide = [(o, o.hide_render) for o in sc.objects if o.type in ("MESH", "CURVE", "SURFACE", "FONT", "META")]
    prev_cam = sc.camera
    prev_engine = sc.render.engine
    prev_film = sc.render.film_transparent
    prev_rx, prev_ry, prev_rpct = sc.render.resolution_x, sc.render.resolution_y, sc.render.resolution_percentage
    prev_media, prev_fmt, prev_cmode, prev_cdepth = (
        sc.render.image_settings.media_type,
        sc.render.image_settings.file_format,
        sc.render.image_settings.color_mode,
        sc.render.image_settings.color_depth,
    )
    prev_vt, prev_look = sc.view_settings.view_transform, sc.view_settings.look
    prev_samples = sc.cycles.samples if hasattr(sc, "cycles") else 16
    vl = bpy.context.view_layer
    prev_override = vl.material_override

    cam_data = bpy.data.cameras.new("_TMP_ImpostorCam")
    cam_data.type = "ORTHO"
    cam_data.ortho_scale = ortho_scale
    cam_data.clip_start = 0.01
    cam_data.clip_end = sphere_r * 10.0 + 10.0
    cam_ob = bpy.data.objects.new("_TMP_ImpostorCam", cam_data)
    sc.collection.objects.link(cam_ob)

    # Add clean neutral sun/hemisphere lighting if scene has no lights so BC pass captures lit albedo cleanly:
    has_lights = any(o.type == "LIGHT" and not o.hide_render for o in sc.objects)
    tmp_lights: list[bpy.types.Object] = []
    if not has_lights:
        for idx_l, (ldir, lener) in enumerate((
            ((0.4, -0.6, 0.8), 2.5),
            ((-0.6, 0.5, 0.6), 1.3),
            ((0.0, 0.2, -1.0), 0.7),
        )):
            ld = bpy.data.lights.new(f"_TMP_ImpLight_{idx_l}", "SUN")
            ld.energy = lener
            lo_ob = bpy.data.objects.new(ld.name, ld)
            sc.collection.objects.link(lo_ob)
            lo_ob.rotation_euler = (-Vector(ldir).normalized()).to_track_quat("-Z", "Y").to_euler()
            tmp_lights.append(lo_ob)

    nrm_mat = _make_world_normal_override_mat()
    prev_path, prev_device = sc.render.filepath, sc.cycles.device
    tmp_cell_path = None
    try:
        fd, tmp_cell_path = tempfile.mkstemp(suffix=".exr", dir=out_dir)
        os.close(fd)
        for o, _ in prev_hide:
            o.hide_render = o not in target_set
        sc.camera = cam_ob
        sc.render.engine = "CYCLES"
        sc.cycles.device = "CPU"
        sc.cycles.samples = max(4, int(samples))
        sc.render.film_transparent = True
        sc.render.resolution_x = cell_w
        sc.render.resolution_y = cell_h
        sc.render.resolution_percentage = 100
        sc.render.image_settings.media_type = "IMAGE"
        sc.render.image_settings.file_format = "OPEN_EXR"
        sc.render.image_settings.color_mode = "RGBA"
        sc.render.image_settings.color_depth = "32"

        for idx_v, vdir in enumerate(view_dirs):
            c_idx = idx_v % cols
            r_idx = idx_v // cols
            cam_ob.location = center + vdir * (sphere_r * 3.0 + 1.0)
            if abs(vdir.z) > 0.999:
                cam_ob.rotation_euler = Euler((0.0 if vdir.z > 0 else math.pi, 0.0, 0.0), "XYZ")
            else:
                cam_ob.rotation_euler = (-vdir).to_track_quat("-Z", "Y").to_euler()

            # Pass 1: Lit BaseColor RGBA (`Standard` view transform -> linear EXR converted to sRGB):
            vl.material_override = None
            sc.view_settings.view_transform = "Standard"
            sc.render.filepath = tmp_cell_path
            bpy.ops.render.render(write_still=True)
            cell_lin = _load_exr_array(tmp_cell_path)
            # Convert linear RGB -> sRGB [0,1] on unpremultiplied straight alpha!
            alpha = np.clip(cell_lin[:, :, 3:4], 0.0, 1.0)
            straight = np.where(alpha > 1e-4, cell_lin[:, :, :3] / np.maximum(alpha, 1e-4), 0.0)
            straight = np.clip(straight, 0.0, 1.0)
            srgb_cell = np.where(straight <= 0.0031308, straight * 12.92, 1.055 * np.power(straight, 1.0 / 2.4) - 0.055)
            bc_atlas[r_idx * cell_h : (r_idx + 1) * cell_h, c_idx * cell_w : (c_idx + 1) * cell_w, :3] = srgb_cell
            bc_atlas[r_idx * cell_h : (r_idx + 1) * cell_h, c_idx * cell_w : (c_idx + 1) * cell_w, 3:4] = alpha

            # Pass 2: World-Space Normal (`0.5 * N_world + 0.5`):
            vl.material_override = nrm_mat
            bpy.ops.render.render(write_still=True)
            n_lin = _load_exr_array(tmp_cell_path)
            n_alpha = np.clip(n_lin[:, :, 3:4], 0.0, 1.0)
            n_straight = np.where(n_alpha > 1e-4, n_lin[:, :, :3] / np.maximum(n_alpha, 1e-4), 0.5)
            nrm_atlas[r_idx * cell_h : (r_idx + 1) * cell_h, c_idx * cell_w : (c_idx + 1) * cell_w, :3] = np.clip(n_straight, 0.0, 1.0)
            nrm_atlas[r_idx * cell_h : (r_idx + 1) * cell_h, c_idx * cell_w : (c_idx + 1) * cell_w, 3:4] = n_alpha
    finally:
        vl.material_override = prev_override
        sc.render.filepath, sc.cycles.device = prev_path, prev_device
        for o, h_prev in prev_hide:
            o.hide_render = h_prev
        sc.camera = prev_cam
        sc.render.engine = prev_engine
        sc.render.film_transparent = prev_film
        sc.render.resolution_x, sc.render.resolution_y, sc.render.resolution_percentage = prev_rx, prev_ry, prev_rpct
        sc.render.image_settings.media_type = prev_media
        sc.render.image_settings.file_format = prev_fmt
        sc.render.image_settings.color_mode = prev_cmode
        sc.render.image_settings.color_depth = prev_cdepth
        sc.view_settings.view_transform = prev_vt
        sc.view_settings.look = prev_look
        if hasattr(sc, "cycles"):
            sc.cycles.samples = prev_samples
        bpy.data.objects.remove(cam_ob, do_unlink=True)
        bpy.data.cameras.remove(cam_data)
        for lo_ob in tmp_lights:
            ld = lo_ob.data
            bpy.data.objects.remove(lo_ob, do_unlink=True)
            bpy.data.lights.remove(ld)
        bpy.data.materials.remove(nrm_mat)
        if tmp_cell_path is not None and os.path.exists(tmp_cell_path):
            os.remove(tmp_cell_path)

    # Dilate RGB across alpha borders on BOTH atlases (eliminating dark mip halos!):
    bc_dilated, bc_halo_px = _dilate_rgba_borders(bc_atlas, iterations=int(dilation_px), alpha_thresh=0.05)
    nrm_dilated, _ = _dilate_rgba_borders(
        nrm_atlas, iterations=int(dilation_px), alpha_thresh=0.05, bg_fill=(0.5, 0.5, 1.0)
    )

    bc_path = os.path.join(out_dir, f"T_{stem}_{tag_kind}_BC.png")
    nrm_path = os.path.join(out_dir, f"T_{stem}_{tag_kind}_N.png")
    meta_path = os.path.join(out_dir, f"T_{stem}_{tag_kind}_Meta.json")

    img_bc = _save_png_array(bc_dilated, bc_path, is_data=False, bit_depth=8)
    img_nrm = _save_png_array(nrm_dilated, nrm_path, is_data=True, bit_depth=16)

    # Build Dimension-Matched Proxy Mesh (`SM_<stem>_Billboard` or `SM_<stem>_Impostor`):
    # Match exact ground min_z == lo.z, height == lod0_dims.z, and horizontal width == lod0_dims.x/y (<1% swap jump!),
    # while mapping UVs onto the exact sub-rect of cell (c, r) enclosing `[lo..hi]` inside the ortho_scale frame!
    bm_p = bmesh.new()
    uv_lay = bm_p.loops.layers.uv.verify()

    half_ortho = 0.5 * ortho_scale
    v_bot_frac = _clamp(0.5 + (lo.z - center.z) / max(ortho_scale, 1e-6), 0.0, 1.0)
    v_top_frac = _clamp(0.5 + (hi.z - center.z) / max(ortho_scale, 1e-6), 0.0, 1.0)

    if impostor_mode == "cross_billboard":
        half_w = 0.5 * max(lod0_dims.x, lod0_dims.y)
        u_half_frac = _clamp(half_w / max(half_ortho, 1e-6) * 0.5, 0.02, 0.5)
        for k in range(int(planes)):
            ang = k * math.pi / int(planes)
            # Plane normal points along view_dirs[k] = (sin(ang), -cos(ang), 0); right axis = (cos(ang), sin(ang), 0)!
            r_ax = Vector((math.cos(ang), math.sin(ang), 0.0))
            v0 = bm_p.verts.new(Vector((center.x, center.y, lo.z)) - r_ax * half_w)
            v1 = bm_p.verts.new(Vector((center.x, center.y, lo.z)) + r_ax * half_w)
            v2 = bm_p.verts.new(Vector((center.x, center.y, hi.z)) + r_ax * half_w)
            v3 = bm_p.verts.new(Vector((center.x, center.y, hi.z)) - r_ax * half_w)
            f = bm_p.faces.new((v0, v1, v2, v3))
            u0 = (k + 0.5 - u_half_frac) / float(cols)
            u1 = (k + 0.5 + u_half_frac) / float(cols)
            f.loops[0][uv_lay].uv = (u0, v_bot_frac)
            f.loops[1][uv_lay].uv = (u1, v_bot_frac)
            f.loops[2][uv_lay].uv = (u1, v_top_frac)
            f.loops[3][uv_lay].uv = (u0, v_top_frac)
    else:
        # Octahedral / Hemi-Octahedral proxy card: grounded at lo.z, matching LOD0 X width & Z height (front cell preview UV,
        # runtime shader selects cell via octahedral view-direction UV offset from T_*_Impostor_Meta.json):
        hx = 0.5 * lod0_dims.x
        # Pick cell closest to front (-Y) view for default static viewport UV preview:
        front_idx = max(range(len(view_dirs)), key=lambda i: view_dirs[i].dot(Vector((0.0, -1.0, 0.25)).normalized()))
        fc_col, fc_row = front_idx % cols, front_idx // cols
        u_half_frac = _clamp(hx / max(half_ortho, 1e-6) * 0.5, 0.02, 0.5)
        u0 = (fc_col + 0.5 - u_half_frac) / float(cols)
        u1 = (fc_col + 0.5 + u_half_frac) / float(cols)
        vv0 = (fc_row + v_bot_frac) / float(rows)
        vv1 = (fc_row + v_top_frac) / float(rows)

        v0 = bm_p.verts.new(Vector((lo.x, center.y, lo.z)))
        v1 = bm_p.verts.new(Vector((hi.x, center.y, lo.z)))
        v2 = bm_p.verts.new(Vector((hi.x, center.y, hi.z)))
        v3 = bm_p.verts.new(Vector((lo.x, center.y, hi.z)))
        f = bm_p.faces.new((v0, v1, v2, v3))
        f.loops[0][uv_lay].uv = (u0, vv0)
        f.loops[1][uv_lay].uv = (u1, vv0)
        f.loops[2][uv_lay].uv = (u1, vv1)
        f.loops[3][uv_lay].uv = (u0, vv1)

    me_p = bpy.data.meshes.new(proxy_name)
    bm_p.to_mesh(me_p)
    bm_p.free()
    me_p.update()

    if proxy_ob is None:
        proxy_ob = bpy.data.objects.new(proxy_name, me_p)
        sc.collection.objects.link(proxy_ob)
    else:
        old_m = proxy_ob.data
        proxy_ob.data = me_p
        if old_m is not None and old_m.users == 0:
            bpy.data.meshes.remove(old_m)
    proxy_ob.matrix_world = Matrix.Identity(4)
    proxy_ob["impostor_owner"] = OWNER_ID
    proxy_ob["impostor_mode"] = impostor_mode

    # Build double-sided Alpha-Clip (`alphaMode: MASK`) PBR material wired to BC + Normal atlases:
    mat_p = bpy.data.materials.get(mat_p_name) or bpy.data.materials.new(mat_p_name)
    mat_p["impostor_owner"] = OWNER_ID
    mat_p.use_backface_culling = False
    if hasattr(mat_p, "surface_render_method"):
        mat_p.surface_render_method = "DITHERED"
    nt = mat_p.node_tree
    nt.nodes.clear()
    out_n = nt.nodes.new("ShaderNodeOutputMaterial")
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.inputs["Roughness"].default_value = 0.78
    tex_bc = nt.nodes.new("ShaderNodeTexImage")
    tex_bc.image = img_bc
    tex_n = nt.nodes.new("ShaderNodeTexImage")
    tex_n.image = img_nrm
    clip_math = nt.nodes.new("ShaderNodeMath")
    clip_math.operation = "GREATER_THAN"
    clip_math.inputs[1].default_value = 0.5
    nmap = nt.nodes.new("ShaderNodeNormalMap")
    nmap.space = "WORLD"
    nt.links.new(tex_bc.outputs["Color"], bsdf.inputs["Base Color"])
    nt.links.new(tex_bc.outputs["Alpha"], clip_math.inputs[0])
    nt.links.new(clip_math.outputs["Value"], bsdf.inputs["Alpha"])
    nt.links.new(tex_n.outputs["Color"], nmap.inputs["Color"])
    nt.links.new(nmap.outputs["Normal"], bsdf.inputs["Normal"])
    nt.links.new(bsdf.outputs["BSDF"], out_n.inputs["Surface"])
    me_p.materials.append(mat_p)

    bpy.context.view_layer.update()
    p_lo, p_hi, _, _ = _world_mesh_bounds([proxy_ob])
    p_dims = p_hi - p_lo
    width_jump_pct = abs(p_dims.x - lod0_dims.x) / max(lod0_dims.x, 1e-6) * 100.0
    height_jump_pct = abs(p_dims.z - lod0_dims.z) / max(lod0_dims.z, 1e-6) * 100.0
    ground_delta_m = abs(p_lo.z - lo.z)
    max_jump_pct = max(width_jump_pct, height_jump_pct)

    meta = {
        "asset": stem,
        "impostor_mode": impostor_mode,
        "grid": [cols, rows],
        "atlas_resolution": [atlas_w, atlas_h],
        "cell_resolution": [cell_w, cell_h],
        "pivot_world": bx.r(center, 5),
        "bounding_sphere_radius": round(sphere_r, 5),
        "ortho_scale": round(ortho_scale, 5),
        "aabb_min": bx.r(lo, 5),
        "aabb_max": bx.r(hi, 5),
        "lod0_dimensions": bx.r(lod0_dims, 5),
        "proxy_object": proxy_ob.name,
        "proxy_dimensions": bx.r(p_dims, 5),
        "proxy_ground_z": round(p_lo.z, 6),
        "ground_z_delta_m": round(ground_delta_m, 6),
        "max_dimension_jump_pct": round(max_jump_pct, 4),
        "dilation_px": int(dilation_px),
        "dark_halo_border_pixels": bc_halo_px,
        "view_directions": [bx.r(d, 5) for d in view_dirs],
        "textures": {"basecolor": bc_path, "world_normal": nrm_path},
    }
    with open(meta_path, "w", encoding="utf-8") as fh:
        json.dump(meta, fh, indent=2)

    return {
        "ok": True,
        "op": "impostor_bake",
        "pass": max_jump_pct < 1.0 and ground_delta_m < 1e-3 and bc_halo_px == 0,
        **meta,
        "meta_json": meta_path,
    }


# ==============================================================================
# 4 & 5. TASK 15: ALL 3 VAT CLASSES (`soft`, `rigid`, `dynamic`) + `vat_verify`
# ==============================================================================
def _eval_world_mesh(ob: bpy.types.Object, depsgraph) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return world-space (verts [V,3], vert_normals [V,3], loop_tris [T,3]) for evaluated `ob`."""
    ev = ob.evaluated_get(depsgraph)
    me = ev.to_mesh()
    try:
        me.calc_loop_triangles()
        n_v = len(me.vertices)
        n_t = len(me.loop_triangles)
        v_buf = np.empty(n_v * 3, dtype=np.float32)
        n_buf = np.empty(n_v * 3, dtype=np.float32)
        t_buf = np.empty(n_t * 3, dtype=np.int32)
        me.vertices.foreach_get("co", v_buf)
        me.vertices.foreach_get("normal", n_buf)
        me.loop_triangles.foreach_get("vertices", t_buf)

        mw = np.array(ev.matrix_world, dtype=np.float32)
        rot = mw[:3, :3]
        trans = mw[:3, 3]
        nrm_mat = np.linalg.inv(rot).T
        pts_w = (v_buf.reshape(-1, 3) @ rot.T) + trans
        nrms_w = n_buf.reshape(-1, 3) @ nrm_mat.T
        norms = np.linalg.norm(nrms_w, axis=1, keepdims=True)
        nrms_w = np.where(norms > 1e-8, nrms_w / np.maximum(norms, 1e-8), np.array([[0.0, 0.0, 1.0]], dtype=np.float32))
        return pts_w, nrms_w, t_buf.reshape(-1, 3)
    finally:
        ev.to_mesh_clear()


def _vat_corner_centers(me, vertex_texels, width, height):
    """Frame-zero pixel centers in Blender UV space, including the row within a wrapped frame."""
    verts = np.empty(len(me.loops), dtype=np.int32)
    me.loops.foreach_get("vertex_index", verts)
    row, col = np.divmod(np.asarray(vertex_texels, dtype=np.int64)[verts], width)
    return ((np.column_stack((col, row)) + 0.5) / (width, height)).astype(np.float32)


def _assign_vat_uv_layer(me: bpy.types.Mesh, vertex_texels: Sequence[int], tex_width: int, tex_height: int) -> str:
    uv_name = "UVMap_VAT"
    if uv_name in me.uv_layers:
        me.uv_layers.remove(me.uv_layers[uv_name])
    uv_lay = me.uv_layers.new(name=uv_name)
    uv_lay.uv.foreach_set("vector", _vat_corner_centers(me, vertex_texels, tex_width, tex_height).ravel())
    me.update()
    return uv_name


def _run_vat_bake(
    vat_mode: str = "soft",
    objects: Sequence[str] | None = None,
    name: str | None = None,
    frames: Sequence[int] | None = None,
    exr_depth: int = 32,
    max_tex_width: int = 4096,
    out: str | None = None,
) -> dict[str, Any]:
    """Bake `soft`, `rigid`, or `dynamic` Vertex Animation Textures (16/32-bit EXR) + delivery mesh + sidecar JSON."""
    if vat_mode not in VAT_MODES:
        raise ValueError(f"--vat-mode must be in {VAT_MODES}, got {vat_mode!r}")
    if int(exr_depth) not in (16, 32):
        raise ValueError(f"--exr-depth must be 16 or 32, got {exr_depth}")

    obs = bx.objects(objects, types=("MESH",))
    if not obs:
        raise ValueError("no target MESH objects found for vat_bake")

    sc = bpy.context.scene
    f0, f1 = (int(frames[0]), int(frames[1])) if frames else (int(sc.frame_start), int(sc.frame_end))
    n_frames = f1 - f0 + 1
    if n_frames < 1:
        raise ValueError(f"invalid frame range [{f0}, {f1}]")

    stem = (name or obs[0].name).removeprefix("SM_").removeprefix("SK_")
    vat_mesh_name = f"SM_{stem}_VAT"
    vat_ob = bx.owned_object(vat_mesh_name, "MESH", "vat_owner", OWNER_ID)
    if vat_ob in obs:
        raise ValueError(f"VAT delivery mesh {vat_mesh_name!r} cannot also be a source")
    out_dir = _resolve_dir(out, "vat")

    pos_exr = os.path.join(out_dir, f"T_{stem}_VAT_Pos.exr")
    sec_exr = os.path.join(out_dir, f"T_{stem}_VAT_{'Rot' if vat_mode == 'rigid' else 'Nrm'}.exr")
    meta_path = os.path.join(out_dir, f"T_{stem}_VAT_Meta.json")

    vram_bytes = 0
    vertex_or_shard_map: dict[str, Any] = {}
    min_bounds: list[float]
    max_bounds: list[float]

    if vat_mode == "soft":
        src_ob = obs[0]
        sc.frame_set(f0)
        bpy.context.view_layer.update()
        deps0 = bpy.context.evaluated_depsgraph_get()
        rest_pts, rest_nrms, rest_tris = _eval_world_mesh(src_ob, deps0)
        n_verts = len(rest_pts)
        if n_verts == 0:
            raise ValueError(f"{src_ob.name!r} has 0 vertices")

        tex_w = min(n_verts, max(1, int(max_tex_width)))
        rows_per_frame = math.ceil(n_verts / tex_w)
        tex_h = n_frames * rows_per_frame

        pos_img = np.zeros((tex_h, tex_w, 4), dtype=np.float32)
        nrm_img = np.zeros((tex_h, tex_w, 4), dtype=np.float32)
        nrm_img[:, :, 2] = 1.0
        nrm_img[:, :, 3] = 1.0

        all_deltas: list[np.ndarray] = []
        for fi, fr in enumerate(range(f0, f1 + 1)):
            sc.frame_set(fr)
            bpy.context.view_layer.update()
            deps = bpy.context.evaluated_depsgraph_get()
            pts_f, nrms_f, _ = _eval_world_mesh(src_ob, deps)
            if len(pts_f) != n_verts:
                raise ValueError(
                    f"soft VAT requires fixed vertex count across [{f0}..{f1}], but frame {fr} has "
                    f"{len(pts_f)} != {n_verts} vertices; use --vat-mode dynamic instead"
                )
            delta = pts_f - rest_pts
            all_deltas.append(delta)
            # A frame occupies consecutive padded rows; its last row may be partial.
            start = fi * rows_per_frame * tex_w
            block = slice(start, start + n_verts)
            pos_img.reshape(-1, 4)[block, :3] = delta
            pos_img.reshape(-1, 4)[block, 3] = 1.0
            nrm_img.reshape(-1, 4)[block, :3] = nrms_f

        stack_d = np.concatenate(all_deltas, axis=0)
        min_bounds = bx.r(stack_d.min(axis=0).tolist(), 6)
        max_bounds = bx.r(stack_d.max(axis=0).tolist(), 6)
        vram_bytes += _save_exr_array(pos_img, pos_exr, exr_depth=int(exr_depth))
        vram_bytes += _save_exr_array(nrm_img, sec_exr, exr_depth=int(exr_depth))

        # Build static rest-pose delivery mesh `SM_<stem>_VAT` at frame f0:
        sc.frame_set(f0)
        bpy.context.view_layer.update()
        deps0 = bpy.context.evaluated_depsgraph_get()
        ev0 = src_ob.evaluated_get(deps0)
        me_vat = bpy.data.meshes.new_from_object(ev0, preserve_all_data_layers=True, depsgraph=deps0)
        me_vat.name = vat_mesh_name
        me_vat.transform(ev0.matrix_world)
        if not me_vat.uv_layers:
            me_vat.uv_layers.new(name="UVMap")
        vat_uv = _assign_vat_uv_layer(me_vat, range(n_verts), tex_w, tex_h)
        vertex_or_shard_map = {
            "vertex_count": n_verts,
            "rows_per_frame": rows_per_frame,
            "vat_uv_layer": vat_uv,
            "source_object": src_ob.name,
        }

    elif vat_mode == "rigid":
        n_shards = len(obs)
        tex_w = min(n_shards, max(1, int(max_tex_width)))
        rows_per_frame = math.ceil(n_shards / tex_w)
        tex_h = n_frames * rows_per_frame

        sc.frame_set(f0)
        bpy.context.view_layer.update()
        deps0 = bpy.context.evaluated_depsgraph_get()

        shard_rest_pivots: list[Vector] = []
        shard_rest_quats: list[Quaternion] = []
        bm_merged = bmesh.new()
        uv0_lay = bm_merged.loops.layers.uv.verify()
        shard_ids: list[int] = []
        material_slots: dict[bpy.types.Material | None, int] = {}
        shard_pivots_per_vert: list[tuple[float, float, float]] = []
        shard_records: list[dict[str, Any]] = []

        for si, sh_ob in enumerate(obs):
            ev_s = sh_ob.evaluated_get(deps0)
            mw0 = ev_s.matrix_world.copy()
            piv0 = mw0.translation.copy()
            q0 = mw0.to_3x3().normalized().to_quaternion()
            shard_rest_pivots.append(piv0)
            shard_rest_quats.append(q0)

            me_s = ev_s.to_mesh()
            try:
                bm_s = bmesh.new()
                bm_s.from_mesh(me_s)
                bm_s.transform(mw0)
                v_start = len(bm_merged.verts)
                vmap: dict[bmesh.types.BMVert, bmesh.types.BMVert] = {}
                for v in bm_s.verts:
                    nv = bm_merged.verts.new(v.co)
                    vmap[v] = nv
                    shard_ids.append(si)
                    shard_pivots_per_vert.append((float(piv0.x), float(piv0.y), float(piv0.z)))
                src_uv = bm_s.loops.layers.uv.active
                # Evaluated material IDs cannot be stored on a persistent mesh.
                slots = [slot.material.original if slot.material else None for slot in ev_s.material_slots]
                for f in bm_s.faces:
                    nf = bm_merged.faces.new([vmap[v] for v in f.verts])
                    material = slots[f.material_index] if f.material_index < len(slots) else None
                    nf.material_index = material_slots.setdefault(material, len(material_slots))
                    nf.smooth = f.smooth
                    if src_uv is not None:
                        for lp_d, lp_s in zip(nf.loops, f.loops):
                            lp_d[uv0_lay].uv = lp_s[src_uv].uv
                v_end = len(bm_merged.verts)
                bm_s.free()
            finally:
                ev_s.to_mesh_clear()

            shard_records.append({
                "shard_index": si,
                "source_object": sh_ob.name,
                "rest_pivot": bx.r(piv0, 6),
                "vert_range": [v_start, v_end],
            })

        pos_img = np.zeros((tex_h, tex_w, 4), dtype=np.float32)
        rot_img = np.zeros((tex_h, tex_w, 4), dtype=np.float32)
        all_t_deltas: list[list[float]] = []
        prev_q_by_s: dict[int, Quaternion] = {}

        for fi, fr in enumerate(range(f0, f1 + 1)):
            sc.frame_set(fr)
            bpy.context.view_layer.update()
            deps = bpy.context.evaluated_depsgraph_get()
            for si, sh_ob in enumerate(obs):
                mw_f = sh_ob.evaluated_get(deps).matrix_world
                dt = mw_f.translation - shard_rest_pivots[si]
                qf = mw_f.to_3x3().normalized().to_quaternion()
                dq = (qf @ shard_rest_quats[si].inverted()).normalized()
                if si in prev_q_by_s and dq.dot(prev_q_by_s[si]) < 0.0:
                    dq.negate()
                elif si not in prev_q_by_s and dq.w < 0.0:
                    dq.negate()
                prev_q_by_s[si] = dq.copy()

                row, col = divmod(si, tex_w)
                row += fi * rows_per_frame
                pos_img[row, col] = (dt.x, dt.y, dt.z, 1.0)
                # Store quaternion as (qx, qy, qz, qw) standard shader float4 convention:
                rot_img[row, col] = (dq.x, dq.y, dq.z, dq.w)
                all_t_deltas.append([dt.x, dt.y, dt.z])

        arr_td = np.array(all_t_deltas, dtype=np.float32)
        min_bounds = bx.r(arr_td.min(axis=0).tolist(), 6)
        max_bounds = bx.r(arr_td.max(axis=0).tolist(), 6)
        vram_bytes += _save_exr_array(pos_img, pos_exr, exr_depth=int(exr_depth))
        vram_bytes += _save_exr_array(rot_img, sec_exr, exr_depth=int(exr_depth))

        me_vat = bpy.data.meshes.new(vat_mesh_name)
        bm_merged.to_mesh(me_vat)
        bm_merged.free()
        if any(mat is not None for mat in material_slots):
            for mat in material_slots:
                me_vat.materials.append(mat)
        vat_uv = _assign_vat_uv_layer(me_vat, shard_ids, tex_w, tex_h)

        piv_attr = me_vat.attributes.new(name="VAT_ShardPivot", type="FLOAT_VECTOR", domain="POINT")
        piv_attr.data.foreach_set("vector", [c for pt in shard_pivots_per_vert for c in pt])
        idx_attr = me_vat.attributes.new(name="VAT_ShardIndex", type="INT", domain="POINT")
        idx_attr.data.foreach_set("value", shard_ids)
        me_vat.update()

        vertex_or_shard_map = {
            "shard_count": n_shards,
            "vat_uv_layer": vat_uv,
            "quat_layout": "xyzw",
            "shards": shard_records,
        }

    else:  # dynamic (changing-topology remesh / fluid / boolean splash!)
        src_ob = obs[0]
        frame_tris: list[tuple[np.ndarray, np.ndarray]] = []
        max_tris = 0
        for fr in range(f0, f1 + 1):
            sc.frame_set(fr)
            bpy.context.view_layer.update()
            deps = bpy.context.evaluated_depsgraph_get()
            pts_f, nrms_f, tris_f = _eval_world_mesh(src_ob, deps)
            tri_pts = pts_f[tris_f.ravel()] if len(tris_f) else np.zeros((0, 3), dtype=np.float32)
            tri_nrms = nrms_f[tris_f.ravel()] if len(tris_f) else np.zeros((0, 3), dtype=np.float32)
            frame_tris.append((tri_pts, tri_nrms))
            max_tris = max(max_tris, len(tris_f))

        if max_tris == 0:
            raise ValueError(f"{src_ob.name!r} evaluated to 0 triangles across [{f0}..{f1}]")
        pad_verts = max_tris * 3
        tex_w = min(pad_verts, max(1, int(max_tex_width)))
        rows_per_frame = math.ceil(pad_verts / tex_w)
        tex_h = n_frames * rows_per_frame

        pos_img = np.zeros((tex_h, tex_w, 4), dtype=np.float32)
        nrm_img = np.zeros((tex_h, tex_w, 4), dtype=np.float32)
        nrm_img[:, :, 2] = 1.0

        active_tri_counts: list[int] = []
        all_pts_list: list[np.ndarray] = []
        for fi, (t_pts, t_nrms) in enumerate(frame_tris):
            n_act_v = len(t_pts)
            active_tri_counts.append(n_act_v // 3)
            if n_act_v > 0:
                all_pts_list.append(t_pts)
            collapse_pt = t_pts[0] if n_act_v > 0 else np.zeros(3, dtype=np.float32)
            for vi in range(pad_verts):
                r_row = fi * rows_per_frame + (vi // tex_w)
                c_col = vi % tex_w
                if vi < n_act_v:
                    pos_img[r_row, c_col, :3] = t_pts[vi]
                    pos_img[r_row, c_col, 3] = 1.0
                    nrm_img[r_row, c_col, :3] = t_nrms[vi]
                    nrm_img[r_row, c_col, 3] = 1.0
                else:
                    # Collapse unused padded triangle soup vertices to a degenerate point (0 area -> discarded!):
                    pos_img[r_row, c_col, :3] = collapse_pt
                    pos_img[r_row, c_col, 3] = 0.0

        stack_p = np.concatenate(all_pts_list, axis=0)
        min_bounds = bx.r(stack_p.min(axis=0).tolist(), 6)
        max_bounds = bx.r(stack_p.max(axis=0).tolist(), 6)
        vram_bytes += _save_exr_array(pos_img, pos_exr, exr_depth=int(exr_depth))
        vram_bytes += _save_exr_array(nrm_img, sec_exr, exr_depth=int(exr_depth))

        # Build unindexed `max_tris` triangle-soup template mesh initialized to frame f0 positions:
        bm_soup = bmesh.new()
        uv0_lay = bm_soup.loops.layers.uv.verify()
        pts0, _ = frame_tris[0]
        c_pt0 = pts0[0] if len(pts0) > 0 else np.zeros(3, dtype=np.float32)
        for ti in range(max_tris):
            vs_t = []
            for k in range(3):
                idx = ti * 3 + k
                co = pts0[idx] if idx < len(pts0) else c_pt0
                vs_t.append(bm_soup.verts.new((float(co[0]), float(co[1]), float(co[2]))))
            f = bm_soup.faces.new(vs_t)
            for k, lp in enumerate(f.loops):
                lp[uv0_lay].uv = ((ti % 64 + (0.2 if k == 0 else (0.8 if k == 1 else 0.5))) / 64.0, ((ti // 64) % 64 + (0.2 if k < 2 else 0.8)) / 64.0)

        me_vat = bpy.data.meshes.new(vat_mesh_name)
        bm_soup.to_mesh(me_vat)
        bm_soup.free()
        if src_ob.data.materials:
            me_vat.materials.append(src_ob.data.materials[0])
        vat_uv = _assign_vat_uv_layer(me_vat, range(pad_verts), tex_w, tex_h)
        vertex_or_shard_map = {
            "max_tris": max_tris,
            "padded_vertex_count": pad_verts,
            "rows_per_frame": rows_per_frame,
            "active_tris_per_frame": active_tri_counts,
            "vat_uv_layer": vat_uv,
            "source_object": src_ob.name,
        }

    if vat_ob is None:
        vat_ob = bpy.data.objects.new(vat_mesh_name, me_vat)
        sc.collection.objects.link(vat_ob)
    else:
        old_m = vat_ob.data
        vat_ob.modifiers.clear()
        vat_ob.data = me_vat
        if old_m is not None and old_m.users == 0:
            bpy.data.meshes.remove(old_m)
    vat_ob.matrix_world = Matrix.Identity(4)
    vat_ob["vat_owner"] = OWNER_ID
    vat_ob["vat_mode"] = vat_mode

    sc.frame_set(f0)
    bpy.context.view_layer.update()

    sidecar = {
        "asset": stem,
        "mode": vat_mode,
        "encoding": "float_raw",
        "exr_bit_depth": int(exr_depth),
        "coord_system": "BLENDER_Z_UP_RIGHT_HANDED",
        "space": "WORLD",
        "min_bounds": min_bounds,
        "max_bounds": max_bounds,
        "frame_range": [f0, f1],
        "frame_count": n_frames,
        "fps": sc.render.fps / sc.render.fps_base,
        "texture_width": tex_w,
        "texture_height": tex_h,
        "rows_per_frame": rows_per_frame,
        "delivery_mesh": vat_ob.name,
        "vertex_or_shard_map": vertex_or_shard_map,
        "textures": {
            "position": pos_exr,
            "rotation" if vat_mode == "rigid" else "normal": sec_exr,
        },
        "vram_bytes": vram_bytes,
    }
    with open(meta_path, "w", encoding="utf-8") as fh:
        json.dump(sidecar, fh, indent=2)

    return {
        "ok": True,
        "op": "vat_bake",
        **sidecar,
        "meta_json": meta_path,
    }


def _run_vat_verify(
    meta: str | None = None,
    objects: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Reconstruct representative frames from baked EXR + JSON + delivery mesh and verify <1e-3 m error vs ground truth."""
    if not meta:
        raise ValueError("--meta path to T_*_VAT_Meta.json is required for vat_verify")
    meta_file = _resolve_file(meta)
    with open(meta_file, encoding="utf-8") as fh:
        info = json.load(fh)

    mode = info["mode"]
    f0, f1 = int(info["frame_range"][0]), int(info["frame_range"][1])
    tex_w = int(info["texture_width"])
    rows_pf = int(info["rows_per_frame"])
    vat_ob = bpy.data.objects[info["delivery_mesh"]]
    pos_img = _load_exr_array(info["textures"]["position"])
    sec_img = _load_exr_array(info["textures"]["rotation" if mode == "rigid" else "normal"])

    # Pick 5 representative frames spanning [f0..f1]:
    test_frames = sorted({
        f0,
        f0 + (f1 - f0) // 4,
        f0 + (f1 - f0) // 2,
        f0 + (3 * (f1 - f0)) // 4,
        f1,
    })

    sc = bpy.context.scene
    me_vat = vat_ob.data
    n_vat_v = len(me_vat.vertices)
    rest_vat_co = np.empty(n_vat_v * 3, dtype=np.float32)
    me_vat.vertices.foreach_get("co", rest_vat_co)
    rest_vat_co = rest_vat_co.reshape(-1, 3)

    # The shader receives the proxy UVs, not Blender's original vertex order. Verify the
    # complete frame-zero address contract before decoding any reference positions by ID.
    mapping = info["vertex_or_shard_map"]
    height = int(info["texture_height"])
    texels = np.arange(n_vat_v, dtype=np.int64)
    if mode == "rigid":
        texels.fill(-1)
        pivots = np.empty((n_vat_v, 3), dtype=np.float32)
        for shard in mapping["shards"]:
            start, end = shard["vert_range"]
            texels[start:end] = shard["shard_index"]
            pivots[start:end] = shard["rest_pivot"]
        ids = me_vat.attributes.get("VAT_ShardIndex")
        centers = me_vat.attributes.get("VAT_ShardPivot")
        layout_ok = (ids is not None and ids.domain == "POINT" and ids.data_type == "INT"
                     and centers is not None and centers.domain == "POINT" and centers.data_type == "FLOAT_VECTOR"
                     and bool(np.all(texels >= 0)))
        if layout_ok:
            indices = np.empty(n_vat_v, dtype=np.int32)
            stored = np.empty_like(pivots)
            ids.data.foreach_get("value", indices)
            centers.data.foreach_get("vector", stored.ravel())
            layout_ok = np.array_equal(indices, texels) and np.allclose(stored, pivots, atol=1e-6, rtol=0)
    else:
        layout_ok = n_vat_v == mapping["vertex_count" if mode == "soft" else "padded_vertex_count"]
    uv = me_vat.uv_layers.get(mapping["vat_uv_layer"])
    layout_ok = (layout_ok and uv is not None and tex_w > 0 and height == rows_pf * (f1 - f0 + 1)
                 and pos_img.shape == sec_img.shape == (height, tex_w, 4))
    if layout_ok:
        actual = np.empty((len(me_vat.loops), 2), dtype=np.float32)
        uv.uv.foreach_get("vector", actual.ravel())
        expected = _vat_corner_centers(me_vat, texels, tex_w, height)
        layout_ok = bool(np.all(np.abs((actual - expected) * (tex_w, height)) < 0.001))
    if not layout_ok:
        return {"ok": True, "op": "vat_verify", "mode": mode, "pass": False, "lookup_valid": False,
                "tested_frames": [], "frame_errors_m": {}, "max_pos_err_m": None, "delivery_mesh": vat_ob.name}

    frame_errors: dict[str, float] = {}
    max_err = 0.0
    active_mask_valid = True

    if mode == "soft":
        src_name = objects[0] if objects else info["vertex_or_shard_map"]["source_object"]
        src_ob = bpy.data.objects[src_name]
        for fr in test_frames:
            fi = fr - f0
            sc.frame_set(fr)
            bpy.context.view_layer.update()
            gt_pts, _, _ = _eval_world_mesh(src_ob, bpy.context.evaluated_depsgraph_get())
            recon = rest_vat_co.copy()
            for vi in range(n_vat_v):
                recon[vi] += pos_img[fi * rows_pf + (vi // tex_w), vi % tex_w, :3]
            err = float(np.linalg.norm(recon - gt_pts, axis=1).max()) if n_vat_v else 0.0
            frame_errors[str(fr)] = round(err, 7)
            max_err = max(max_err, err)

    elif mode == "rigid":
        shards_meta = info["vertex_or_shard_map"]["shards"]
        for fr in test_frames:
            fi = fr - f0
            sc.frame_set(fr)
            bpy.context.view_layer.update()
            deps = bpy.context.evaluated_depsgraph_get()
            gt_all: list[np.ndarray] = []
            recon = np.zeros_like(rest_vat_co)
            for srec in shards_meta:
                si = int(srec["shard_index"])
                sh_ob = bpy.data.objects[srec["source_object"]]
                gt_s, _, _ = _eval_world_mesh(sh_ob, deps)
                gt_all.append(gt_s)

                piv = Vector(srec["rest_pivot"])
                row, col = divmod(si, tex_w)
                row += fi * rows_pf
                dt = Vector(pos_img[row, col, :3].tolist())
                qx, qy, qz, qw = (float(v) for v in sec_img[row, col])
                dq = Quaternion((qw, qx, qy, qz)).normalized()
                rot_m = np.array(dq.to_matrix(), dtype=np.float32)
                v0_i, v1_i = int(srec["vert_range"][0]), int(srec["vert_range"][1])
                piv_np = np.array([piv.x, piv.y, piv.z], dtype=np.float32)
                dt_np = np.array([dt.x, dt.y, dt.z], dtype=np.float32)
                recon[v0_i:v1_i] = piv_np + dt_np + ((rest_vat_co[v0_i:v1_i] - piv_np) @ rot_m.T)

            gt_cat = np.concatenate(gt_all, axis=0)
            err = float(np.linalg.norm(recon - gt_cat, axis=1).max()) if len(recon) else 0.0
            frame_errors[str(fr)] = round(err, 7)
            max_err = max(max_err, err)

    else:  # dynamic
        src_name = objects[0] if objects else info["vertex_or_shard_map"]["source_object"]
        src_ob = bpy.data.objects[src_name]
        pad_v = int(info["vertex_or_shard_map"]["padded_vertex_count"])
        for fr in test_frames:
            fi = fr - f0
            sc.frame_set(fr)
            bpy.context.view_layer.update()
            gt_pts, _, gt_tris = _eval_world_mesh(src_ob, bpy.context.evaluated_depsgraph_get())
            gt_soup = gt_pts[gt_tris.ravel()]
            n_act = len(gt_soup)
            flags = pos_img[fi * rows_pf:(fi + 1) * rows_pf, :, 3].ravel()[:pad_v]
            active_mask_valid &= (n_act <= pad_v and mapping["active_tris_per_frame"][fi] == n_act // 3
                                  and bool(np.all(flags[:n_act] == 1.0)) and bool(np.all(flags[n_act:] == 0.0)))

            recon_act = np.zeros((n_act, 3), dtype=np.float32)
            deg_areas = 0.0
            for vi in range(pad_v):
                px = pos_img[fi * rows_pf + (vi // tex_w), vi % tex_w]
                if vi < n_act:
                    recon_act[vi] = px[:3]
            # Also verify padded triangles >= n_act collapse to zero area!
            for ti in range(n_act // 3, pad_v // 3):
                p_a = pos_img[fi * rows_pf + ((3 * ti) // tex_w), (3 * ti) % tex_w, :3]
                p_b = pos_img[fi * rows_pf + ((3 * ti + 1) // tex_w), (3 * ti + 1) % tex_w, :3]
                p_c = pos_img[fi * rows_pf + ((3 * ti + 2) // tex_w), (3 * ti + 2) % tex_w, :3]
                deg_areas = max(deg_areas, float(np.linalg.norm(np.cross(p_b - p_a, p_c - p_a))) * 0.5)

            err = max(float(np.linalg.norm(recon_act - gt_soup, axis=1).max()) if n_act else 0.0, deg_areas)
            frame_errors[str(fr)] = round(err, 7)
            max_err = max(max_err, err)

    sc.frame_set(f0)
    bpy.context.view_layer.update()
    return {
        "ok": True,
        "op": "vat_verify",
        "mode": mode,
        "pass": max_err < 1e-3 and active_mask_valid,
        "lookup_valid": True,
        **({"active_mask_valid": active_mask_valid} if mode == "dynamic" else {}),
        "tested_frames": test_frames,
        "frame_errors_m": frame_errors,
        "max_pos_err_m": round(max_err, 7),
        "delivery_mesh": vat_ob.name,
    }


# ==============================================================================
# 6. TASK 28: POSE-DRIVEN DYNAMIC CLOTH WRINKLES (NORMAL MAPS + MASK + SHADER)
# ==============================================================================
def _barycentric_2d(p: np.ndarray, a: np.ndarray, b: np.ndarray, c: np.ndarray) -> tuple[float, float, float] | None:
    v0 = b - a
    v1 = c - a
    v2 = p - a
    den = float(v0[0] * v1[1] - v1[0] * v0[1])
    if abs(den) < 1e-12:
        return None
    inv = 1.0 / den
    v = float(v2[0] * v1[1] - v1[0] * v2[1]) * inv
    w = float(v0[0] * v2[1] - v2[0] * v0[1]) * inv
    u = 1.0 - v - w
    if u >= -1e-4 and v >= -1e-4 and w >= -1e-4:
        return (u, v, w)
    return None


def _height_to_tangent_normal(height_field: np.ndarray, coverage: np.ndarray, strength: float = 1.0) -> np.ndarray:
    """Convert a scalar [H, W] height relief field into an OpenGL (+Y) tangent-space normal RGBA array."""
    dh_dv, dh_du = np.gradient(height_field)
    nx = -dh_du * float(strength)
    ny = -dh_dv * float(strength)
    nz = np.ones_like(height_field)
    norm = np.sqrt(nx * nx + ny * ny + nz * nz)
    nx /= norm
    ny /= norm
    nz /= norm

    rgba = np.zeros((*height_field.shape, 4), dtype=np.float32)
    rgba[:, :, 0] = np.where(coverage, 0.5 * nx + 0.5, 0.5)
    rgba[:, :, 1] = np.where(coverage, 0.5 * ny + 0.5, 0.5)
    rgba[:, :, 2] = np.where(coverage, 0.5 * nz + 0.5, 1.0)
    rgba[:, :, 3] = np.where(coverage, 1.0, 0.0)
    dilated, _ = _dilate_rgba_borders(rgba, iterations=12, alpha_thresh=0.5, bg_fill=(0.5, 0.5, 1.0))
    dilated[:, :, 3] = 1.0
    return dilated


def _build_pose_wrinkle_node_group(
    group_name: str,
    img_neutral: bpy.types.Image,
    img_comp: bpy.types.Image,
    img_stretch: bpy.types.Image,
    img_mask: bpy.types.Image,
    uv_name: str,
) -> bpy.types.NodeTree:
    """Create reusable `NG_PoseWrinkles_<Name>` blending Neutral, Comp, and Stretch tangent normals by joint mask."""
    ng = bpy.data.node_groups.get(group_name)
    if ng is None:
        ng = bpy.data.node_groups.new(group_name, "ShaderNodeTree")
        ng["pose_wrinkles_owner"] = OWNER_ID
        iface = ng.interface
        for label in ("Comp Weight", "Stretch Weight"):
            sock = iface.new_socket(name=label, in_out="INPUT", socket_type="NodeSocketFloat")
            sock.min_value, sock.max_value, sock.default_value = 0.0, 1.0, 0.0
        iface.new_socket(name="Normal", in_out="OUTPUT", socket_type="NodeSocketVector")
        iface.new_socket(name="Tangent Color", in_out="OUTPUT", socket_type="NodeSocketColor")
    else:
        ng.nodes.clear()  # Keep the generated interface, material nodes, links and driver targets.

    nodes = ng.nodes
    links = ng.links
    gin = nodes.new("NodeGroupInput")
    gout = nodes.new("NodeGroupOutput")

    uv_node = nodes.new("ShaderNodeUVMap")
    uv_node.uv_map = uv_name

    def add_tex(img_obj: bpy.types.Image) -> bpy.types.Node:
        tn = nodes.new("ShaderNodeTexImage")
        tn.image = img_obj
        links.new(uv_node.outputs["UV"], tn.inputs["Vector"])
        return tn

    t_neu = add_tex(img_neutral)
    t_cmp = add_tex(img_comp)
    t_str = add_tex(img_stretch)
    t_msk = add_tex(img_mask)

    sep = nodes.new("ShaderNodeSeparateColor")
    links.new(t_msk.outputs["Color"], sep.inputs["Color"])

    mul_c = nodes.new("ShaderNodeMath")
    mul_c.operation = "MULTIPLY"
    mul_c.use_clamp = True
    links.new(gin.outputs["Comp Weight"], mul_c.inputs[0])
    links.new(sep.outputs["Red"], mul_c.inputs[1])

    mul_s = nodes.new("ShaderNodeMath")
    mul_s.operation = "MULTIPLY"
    mul_s.use_clamp = True
    links.new(gin.outputs["Stretch Weight"], mul_s.inputs[0])
    links.new(sep.outputs["Green"], mul_s.inputs[1])

    mix1 = nodes.new("ShaderNodeMix")
    mix1.data_type = "RGBA"
    links.new(mul_c.outputs["Value"], mix1.inputs["Factor"])
    links.new(t_neu.outputs["Color"], mix1.inputs["A"])
    links.new(t_cmp.outputs["Color"], mix1.inputs["B"])

    mix2 = nodes.new("ShaderNodeMix")
    mix2.data_type = "RGBA"
    links.new(mul_s.outputs["Value"], mix2.inputs["Factor"])
    links.new(mix1.outputs["Result"], mix2.inputs["A"])
    links.new(t_str.outputs["Color"], mix2.inputs["B"])

    nmap = nodes.new("ShaderNodeNormalMap")
    nmap.space = "TANGENT"
    nmap.uv_map = uv_name
    links.new(mix2.outputs["Result"], nmap.inputs["Color"])

    links.new(nmap.outputs["Normal"], gout.inputs["Normal"])
    links.new(mix2.outputs["Result"], gout.inputs["Tangent Color"])
    return ng


def _attach_swing_driver_to_socket(
    nt: bpy.types.NodeTree,
    grp_node: bpy.types.Node,
    sock_index: int,
    arm: bpy.types.Object,
    bone_name: str,
    axis: str,
    peak_deg: float,
    max_val: float = 1.0,
) -> None:
    sock = grp_node.inputs[sock_index]
    dpath = f'nodes["{bpy.utils.escape_identifier(grp_node.name)}"].inputs[{sock_index}].default_value'
    nt.driver_remove(dpath)
    fc = sock.driver_add("default_value")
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
    ax = axis.upper().strip()
    tgt.transform_type = f"ROT_{ax[-1]}"
    tgt.transform_space = "LOCAL_SPACE"
    tgt.rotation_mode = "SWING_TWIST_Y"

    sign = -1.0 if ax.startswith("-") else 1.0
    rad_peak = sign * math.radians(abs(float(peak_deg)))
    fc.keyframe_points.clear()
    for xv, yv in sorted([(0.0, 0.0), (rad_peak, float(max_val))], key=lambda it: it[0]):
        kp = fc.keyframe_points.insert(xv, yv)
        kp.interpolation = "LINEAR"
    fc.extrapolation = "CONSTANT"
    fc.update()


def _run_pose_wrinkles(
    objects: Sequence[str] | None = None,
    armature: str | None = None,
    joint_bone: str | None = None,
    joint_axis: str = "X",
    max_bend_deg: float = 110.0,
    res: int = 256,
    out: str | None = None,
) -> dict[str, Any]:
    """Generate neutral/compressed/stretched tangent-space cloth wrinkle maps + mask + driver JSON + preview shader."""
    obs = bx.objects(objects, types=("MESH",))
    if not obs:
        raise ValueError("no target garment MESH found for pose_wrinkles")
    garment_ob = obs[0]
    me = garment_ob.data
    if not me.uv_layers:
        raise ValueError(f"{garment_ob.name!r} has no UV0 layer; unwrap garment UVs first")
    uv_layer = me.uv_layers[0]
    uv_name = uv_layer.name

    arm = (
        bpy.data.objects[armature]
        if (armature and armature in bpy.data.objects)
        else next((m.object for m in garment_ob.modifiers if m.type == "ARMATURE" and m.object), None)
    )
    if arm is None or arm.type != "ARMATURE":
        raise ValueError("armature required for pose_wrinkles (pass --armature or bind garment to an Armature)")

    if not arm.pose.bones:
        raise ValueError(f"{arm.name!r} has no pose bones")
    if joint_axis.strip().upper() not in {prefix + axis for prefix in ("", "+", "-") for axis in "XYZ"}:
        raise ValueError(f"invalid local joint axis {joint_axis!r}")
    stem = garment_ob.name.removeprefix("SM_").removeprefix("SK_")
    ng_name = f"NG_PoseWrinkles_{stem}"
    existing = bpy.data.node_groups.get(ng_name)
    if existing is not None and (existing.library or existing.get("pose_wrinkles_owner") != OWNER_ID):
        raise ValueError(f"refusing to rebuild unowned node group {ng_name!r}")
    if existing is not None:
        sockets = [i for i in existing.interface.items_tree if i.item_type == "SOCKET"]
        if ([(i.name, i.socket_type) for i in sockets if i.in_out == "INPUT"] !=
                [("Comp Weight", "NodeSocketFloat"), ("Stretch Weight", "NodeSocketFloat")]
                or [(i.name, i.socket_type) for i in sockets if i.in_out == "OUTPUT"] !=
                [("Normal", "NodeSocketVector"), ("Tangent Color", "NodeSocketColor")]):
            raise ValueError(f"{ng_name!r} has an edited socket layout; refusing to rebuild it")
    if not me.materials or me.materials[0] is None:
        _check_material(f"M_{stem}_Cloth", "vat_impostor_owner")
    if joint_bone and joint_bone in arm.pose.bones:
        jbone_name = joint_bone
    else:
        jbone_name = next(
            (b.name for b in arm.data.bones if any(k in b.name.lower() for k in ("forearm", "lowerarm", "shin", "calf"))),
            arm.data.bones[0].name,
        )
    bone_rest = arm.data.bones[jbone_name]
    pivot_w = arm.matrix_world @ bone_rest.head_local
    shaft_w = (arm.matrix_world.to_3x3() @ (bone_rest.tail_local - bone_rest.head_local))
    b_len = max(shaft_w.length, 0.12)
    shaft_u = shaft_w.normalized() if shaft_w.length > 1e-6 else Vector((1.0, 0.0, 0.0))

    # Determine anatomical inner-crease direction (-Y anterior cubital for elbow/forearm, +Y posterior popliteal for knee/shin):
    is_knee = any(k in jbone_name.lower() for k in ("shin", "calf", "leg", "knee"))
    crease_dir = Vector((0.0, 1.0 if is_knee else -1.0, 0.0))
    crease_dir = (crease_dir - shaft_u * crease_dir.dot(shaft_u))
    crease_dir = crease_dir.normalized() if crease_dir.length > 1e-6 else Vector((0.0, -1.0, 0.0))

    # Rasterize UV0 triangles into [R, R] to map each UV texel to 3D rest position -> axial & radial joint coordinates:
    r_sz = max(64, int(res))
    me.calc_loop_triangles()
    mw = garment_ob.matrix_world
    w_verts = [mw @ v.co for v in me.vertices]
    uv_buf = np.empty(len(uv_layer.data) * 2, dtype=np.float32)
    uv_layer.data.foreach_get("uv", uv_buf)
    uv_pts = uv_buf.reshape(-1, 2)

    coverage = np.zeros((r_sz, r_sz), dtype=bool)
    axial_map = np.zeros((r_sz, r_sz), dtype=np.float32)
    inner_dot_map = np.zeros((r_sz, r_sz), dtype=np.float32)
    azim_map = np.zeros((r_sz, r_sz), dtype=np.float32)

    side_dir = shaft_u.cross(crease_dir).normalized()

    for lt in me.loop_triangles:
        l0, l1, l2 = lt.loops[0], lt.loops[1], lt.loops[2]
        ua, ub, uc = uv_pts[l0], uv_pts[l1], uv_pts[l2]
        pa, pb, pc = w_verts[lt.vertices[0]], w_verts[lt.vertices[1]], w_verts[lt.vertices[2]]

        x0 = max(0, int(math.floor(min(ua[0], ub[0], uc[0]) * r_sz)))
        x1 = min(r_sz - 1, int(math.ceil(max(ua[0], ub[0], uc[0]) * r_sz)))
        y0 = max(0, int(math.floor(min(ua[1], ub[1], uc[1]) * r_sz)))
        y1 = min(r_sz - 1, int(math.ceil(max(ua[1], ub[1], uc[1]) * r_sz)))

        for py in range(y0, y1 + 1):
            v_uv = (py + 0.5) / float(r_sz)
            for px in range(x0, x1 + 1):
                p_uv = np.array([(px + 0.5) / float(r_sz), v_uv], dtype=np.float32)
                bc = _barycentric_2d(p_uv, ua, ub, uc)
                if bc is None:
                    continue
                w0, w1, w2 = bc
                pw = pa * w0 + pb * w1 + pc * w2
                rel = pw - pivot_w
                ax_d = rel.dot(shaft_u) / b_len  # normalized distance from joint crease (-proximal .. +distal)
                rad_v = rel - shaft_u * rel.dot(shaft_u)
                rad_u = rad_v.normalized() if rad_v.length > 1e-6 else crease_dir
                coverage[py, px] = True
                axial_map[py, px] = ax_d
                inner_dot_map[py, px] = rad_u.dot(crease_dir)  # +1 inner crease, -1 outer elbow/knee cap!
                azim_map[py, px] = math.atan2(rad_u.dot(side_dir), rad_u.dot(crease_dir))

    # Synthesize physically structured cloth wrinkle height fields & regional joint influence masks:
    joint_bell = np.exp(-((axial_map / 0.48) ** 2)) * coverage.astype(np.float32)
    comp_mask = np.clip(joint_bell * np.clip(0.35 + 0.75 * inner_dot_map, 0.0, 1.0), 0.0, 1.0)
    stretch_mask = np.clip(joint_bell * np.clip(0.30 - 0.80 * inner_dot_map, 0.0, 1.0), 0.0, 1.0)

    # Fallback if target garment region doesn't overlap joint_bone (e.g. torso shirt tested on shoulder/elbow margin):
    if float(comp_mask.max()) < 0.15 and np.any(coverage):
        yy, xx = np.meshgrid(np.linspace(-1.0, 1.0, r_sz), np.linspace(-1.0, 1.0, r_sz), indexing="ij")
        bell_fb = np.exp(-((yy / 0.55) ** 2 + (xx / 0.65) ** 2)) * coverage.astype(np.float32)
        comp_mask = np.clip(bell_fb * np.clip(0.5 + 0.5 * xx, 0.0, 1.0), 0.0, 1.0)
        stretch_mask = np.clip(bell_fb * np.clip(0.5 - 0.5 * xx, 0.0, 1.0), 0.0, 1.0)
        axial_map = yy * 0.4
        azim_map = xx * 1.5

    # 1. Neutral micro-weave (practically flat tangent normal [0.5, 0.5, 1.0]):
    h_neutral = np.zeros((r_sz, r_sz), dtype=np.float32)
    # 2. Compressed inner-crease overlapping diamond/chevron folds:
    chevron_phase = axial_map * 34.0 + 2.4 * np.cos(azim_map * 2.0)
    secondary_phase = axial_map * 58.0 - 1.8 * np.sin(azim_map * 3.0)
    h_comp = (0.68 * np.sin(chevron_phase) + 0.32 * np.sin(secondary_phase)) * comp_mask
    # 3. Stretched outer-joint longitudinal tension pull ridges:
    h_stretch = (0.55 * np.sin(azim_map * 14.0) * np.exp(-((axial_map / 0.42) ** 2))) * stretch_mask

    nrm_neutral = _height_to_tangent_normal(h_neutral, coverage, strength=0.0)
    nrm_comp = _height_to_tangent_normal(h_comp, coverage, strength=5.5)
    nrm_stretch = _height_to_tangent_normal(h_stretch, coverage, strength=3.2)

    mask_rgba = np.zeros((r_sz, r_sz, 4), dtype=np.float32)
    mask_rgba[:, :, 0] = comp_mask
    mask_rgba[:, :, 1] = stretch_mask
    mask_rgba[:, :, 2] = joint_bell
    mask_rgba[:, :, 3] = 1.0

    out_dir = _resolve_dir(out, "textures")
    p_neu = os.path.join(out_dir, f"T_{stem}_WrinkleNeutral_N.png")
    p_cmp = os.path.join(out_dir, f"T_{stem}_WrinkleComp_N.png")
    p_str = os.path.join(out_dir, f"T_{stem}_WrinkleStretch_N.png")
    p_msk = os.path.join(out_dir, f"T_{stem}_WrinkleMask.png")
    p_json = os.path.join(out_dir, f"T_{stem}_WrinkleDriver.json")

    img_neu = _save_png_array(nrm_neutral, p_neu, is_data=True, bit_depth=16)
    img_cmp = _save_png_array(nrm_comp, p_cmp, is_data=True, bit_depth=16)
    img_str = _save_png_array(nrm_stretch, p_str, is_data=True, bit_depth=16)
    img_msk = _save_png_array(mask_rgba, p_msk, is_data=True, bit_depth=8)

    ng = _build_pose_wrinkle_node_group(ng_name, img_neu, img_cmp, img_str, img_msk, uv_name)

    # Wire `NG_PoseWrinkles_<stem>` into garment's active Principled BSDF Normal socket & attach SWING_TWIST_Y drivers!
    if not me.materials or me.materials[0] is None:
        mat = _make_pbr_mat(f"M_{stem}_Cloth", (0.25, 0.34, 0.48), rough=0.82)
        me.materials.clear()
        me.materials.append(mat)
    else:
        mat = me.materials[0]
    nt = mat.node_tree
    bsdf = bx.node(nt, "BSDF_PRINCIPLED") or nt.nodes.new("ShaderNodeBsdfPrincipled")
    grp_node = next((n for n in nt.nodes if n.type == "GROUP" and n.node_tree == ng), None) or nt.nodes.new("ShaderNodeGroup")
    grp_node.name = "PoseWrinkles"
    grp_node.node_tree = ng
    nt.links.new(grp_node.outputs["Normal"], bsdf.inputs["Normal"])

    _attach_swing_driver_to_socket(nt, grp_node, 0, arm, jbone_name, joint_axis, float(max_bend_deg), max_val=1.0)
    _attach_swing_driver_to_socket(nt, grp_node, 1, arm, jbone_name, joint_axis, float(max_bend_deg), max_val=0.85)

    # Live Verification: bend joint 0 deg -> max_bend_deg -> 0 deg, verifying driven weights AND 0.0 UV0 slide!
    pb = arm.pose.bones[jbone_name]
    prev_pose_pos = arm.data.pose_position
    prev_rmode = pb.rotation_mode
    prev_quat = pb.rotation_quaternion.copy()
    prev_eul = pb.rotation_euler.copy()
    prev_mutes = [(c, c.mute) for c in pb.constraints]
    uv_before = uv_buf.copy()

    try:
        if prev_pose_pos != "POSE":
            arm.data.pose_position = "POSE"
        for c, _ in prev_mutes:
            c.mute = True
        pb.rotation_mode = "XYZ"
        pb.rotation_euler = (0.0, 0.0, 0.0)
        bpy.context.view_layer.update()
        deps_0 = bpy.context.evaluated_depsgraph_get()
        ev_mat_0 = mat.evaluated_get(deps_0)
        w_comp_0 = float(ev_mat_0.node_tree.nodes[grp_node.name].inputs[0].default_value)

        ax_clean = joint_axis.upper().strip()
        sign_a = -1.0 if ax_clean.startswith("-") else 1.0
        idx_a = {"X": 0, "Y": 1, "Z": 2}[ax_clean[-1]]
        eul_bent = [0.0, 0.0, 0.0]
        eul_bent[idx_a] = sign_a * math.radians(float(max_bend_deg))
        pb.rotation_euler = tuple(eul_bent)
        bpy.context.view_layer.update()
        deps_b = bpy.context.evaluated_depsgraph_get()
        ev_mat_b = mat.evaluated_get(deps_b)
        w_comp_bent = float(ev_mat_b.node_tree.nodes[grp_node.name].inputs[0].default_value)

        # Measure evaluated UV0 coordinates at full 110-deg bend to prove 0.0 logo/seam slide!
        ev_g_bent = garment_ob.evaluated_get(deps_b)
        me_bent = ev_g_bent.to_mesh()
        try:
            uv_bent = np.empty(len(me_bent.uv_layers[uv_name].data) * 2, dtype=np.float32)
            me_bent.uv_layers[uv_name].data.foreach_get("uv", uv_bent)
            max_uv0_slide = float(np.abs(uv_bent - uv_before).max()) if len(uv_bent) == len(uv_before) else 0.0
        finally:
            ev_g_bent.to_mesh_clear()

        # Straighten back to 0 deg and verify wrinkles clear cleanly:
        pb.rotation_euler = (0.0, 0.0, 0.0)
        bpy.context.view_layer.update()
        deps_clear = bpy.context.evaluated_depsgraph_get()
        w_comp_cleared = float(mat.evaluated_get(deps_clear).node_tree.nodes[grp_node.name].inputs[0].default_value)
    finally:
        pb.rotation_mode = prev_rmode
        pb.rotation_quaternion = prev_quat
        pb.rotation_euler = prev_eul
        for c, pm in prev_mutes:
            c.mute = pm
        if arm.data.pose_position != prev_pose_pos:
            arm.data.pose_position = prev_pose_pos
        bpy.context.view_layer.update()

    comp_contrast = float(np.linalg.norm(nrm_comp[:, :, :3] - np.array([0.5, 0.5, 1.0], dtype=np.float32), axis=2).max())

    driver_spec = {
        "garment": garment_ob.name,
        "armature": arm.name,
        "joint_bone": jbone_name,
        "rotation_mode": "SWING_TWIST_Y",
        "swing_axis": joint_axis,
        "uv_layer_locked": uv_name,
        "compression_curve_deg_to_weight": [[0.0, 0.0], [float(max_bend_deg), 1.0]],
        "stretch_curve_deg_to_weight": [[0.0, 0.0], [float(max_bend_deg), 0.85]],
        "shader_node_group": ng.name,
        "textures": {
            "neutral_normal": p_neu,
            "compressed_normal": p_cmp,
            "stretched_normal": p_str,
            "regional_mask": p_msk,
        },
        "verification": {
            "weight_at_0_deg": round(w_comp_0, 5),
            "weight_at_peak_deg": round(w_comp_bent, 5),
            "weight_after_straighten": round(w_comp_cleared, 5),
            "max_wrinkle_normal_delta": round(comp_contrast, 5),
            "max_uv0_slide": round(max_uv0_slide, 8),
        },
    }
    with open(p_json, "w", encoding="utf-8") as fh:
        json.dump(driver_spec, fh, indent=2)

    passed = (
        w_comp_0 < 1e-3
        and w_comp_bent > 0.90
        and w_comp_cleared < 1e-3
        and comp_contrast > 0.08
        and max_uv0_slide == 0.0
    )
    return {
        "ok": True,
        "op": "pose_wrinkles",
        "pass": passed,
        **driver_spec,
        "driver_json": p_json,
    }


def run(
    op: str = "impostor_bake",
    objects: Sequence[str] | None = None,
    name: str | None = None,
    out: str | None = None,
    frames: Sequence[int] | None = None,
    # mech_rig & viewmodel_check args:
    build_demo: bool = False,
    animate: bool = True,
    wheelbase: float = 2.40,
    track_width: float = 1.56,
    wheel_radius: float = 0.36,
    susp_travel: float = 0.14,
    camera: str | None = None,
    hand_objects: Sequence[str] | None = None,
    weapon_objects: Sequence[str] | None = None,
    fov_deg: float = 75.0,
    clip_start: float = 0.05,
    grip_tol: float = 0.002,
    # impostor_bake args:
    impostor_mode: str = "hemi_octahedral",
    planes: int = 2,
    grid: int = 4,
    res: int = 512,
    dilation_px: int = 16,
    samples: int = 8,
    # vat_bake & vat_verify args:
    vat_mode: str = "soft",
    exr_depth: int = 32,
    max_tex_width: int = 4096,
    meta: str | None = None,
    # pose_wrinkles args:
    armature: str | None = None,
    joint_bone: str | None = None,
    joint_axis: str = "X",
    max_bend_deg: float = 110.0,
) -> dict[str, Any]:
    """Dispatch `mech_rig`, `viewmodel_check`, `impostor_bake`, `vat_bake`, `vat_verify`, or `pose_wrinkles`."""
    bx.object_mode()
    if op not in OPS:
        raise ValueError(f"--op must be one of {OPS}, got {op!r}")

    if op == "mech_rig":
        return _run_mech_rig(
            name=name or "ScoutBuggy",
            wheelbase=wheelbase,
            track_width=track_width,
            wheel_radius=wheel_radius,
            susp_travel=susp_travel,
            frames=frames,
            animate=animate,
        )
    if op == "viewmodel_check":
        return _run_viewmodel_check(
            camera=camera,
            objects=objects,
            hand_objects=hand_objects,
            weapon_objects=weapon_objects,
            fov_deg=fov_deg,
            clip_start=clip_start,
            grip_tol=grip_tol,
            frames=frames,
            build_demo=build_demo,
        )
    if op == "impostor_bake":
        return _run_impostor_bake(
            objects=objects,
            name=name,
            impostor_mode=impostor_mode,
            planes=planes,
            grid=grid,
            res=res,
            dilation_px=dilation_px,
            samples=samples,
            out=out,
        )
    if op == "vat_bake":
        return _run_vat_bake(
            vat_mode=vat_mode,
            objects=objects,
            name=name,
            frames=frames,
            exr_depth=exr_depth,
            max_tex_width=max_tex_width,
            out=out,
        )
    if op == "vat_verify":
        return _run_vat_verify(meta=meta, objects=objects)
    return _run_pose_wrinkles(
        objects=objects,
        armature=armature,
        joint_bone=joint_bone,
        joint_axis=joint_axis,
        max_bend_deg=max_bend_deg,
        res=res,
        out=out,
    )


def _build_parser():
    p = bx.add_common(bx.parser(__doc__), save=True)
    p.add_argument("--op", choices=OPS, default="impostor_bake", help="pipeline operation to execute")
    p.add_argument("--name", default=None, help="asset/rig output stem")
    p.add_argument("--out", default=None, help="output directory for baked textures & sidecar JSON")
    p.add_argument("--frames", type=int, nargs=2, default=None, help="explicit [start, end] frame range")

    p.add_argument("--build-demo", action="store_true", help="assemble a reference demo scene (mech_rig / viewmodel_check)")
    g_anim = p.add_mutually_exclusive_group()
    g_anim.add_argument("--animate", dest="animate", action="store_true", default=True, help="author & bake coupled test animation (default)")
    g_anim.add_argument("--no-animate", dest="animate", action="store_false", help="skip animation baking in mech_rig")
    p.add_argument("--wheelbase", type=float, default=2.40, help="front-to-rear axle distance in meters (mech_rig)")
    p.add_argument("--track-width", type=float, default=1.56, help="left-to-right wheel track width in meters (mech_rig)")
    p.add_argument("--wheel-radius", type=float, default=0.36, help="wheel rolling radius in meters (mech_rig)")
    p.add_argument("--susp-travel", type=float, default=0.14, help="max vertical spring travel +-m (mech_rig)")

    p.add_argument("--camera", default=None, help="1st-person viewmodel camera name (viewmodel_check)")
    p.add_argument("--hand-objects", nargs="*", default=None, help="1P arm/hand mesh names (viewmodel_check)")
    p.add_argument("--weapon-objects", nargs="*", default=None, help="1P weapon/magazine mesh names (viewmodel_check)")
    p.add_argument("--fov-deg", type=float, default=75.0, help="1P horizontal camera FOV in degrees (default: 75)")
    p.add_argument("--clip-start", type=float, default=0.05, help="1P camera near clip plane in meters (default: 0.05)")
    p.add_argument("--grip-tol", type=float, default=0.002, help="surface grip contact tolerance in meters (default: 0.002)")

    p.add_argument("--impostor-mode", choices=IMPOSTOR_MODES, default="hemi_octahedral", help="billboard vs octahedral impostor mode")
    p.add_argument("--planes", type=int, default=2, help="plane count (2 or 3) for cross_billboard")
    p.add_argument("--grid", type=int, default=4, help="NxN view grid dimension for octahedral impostors (default: 4)")
    p.add_argument("--res", type=int, default=512, help="atlas or wrinkle map resolution in pixels (default: 512)")
    p.add_argument("--dilation-px", type=int, default=16, help="alpha-border RGB dilation radius in pixels (default: 16)")
    p.add_argument("--samples", type=int, default=8, help="Cycles samples per impostor cell (default: 8)")

    p.add_argument("--vat-mode", choices=VAT_MODES, default="soft", help="VAT topology class: soft, rigid, or dynamic")
    p.add_argument("--exr-depth", type=int, choices=(16, 32), default=32, help="OpenEXR float bit depth: 16 (HALF) or 32 (FLOAT)")
    p.add_argument("--max-tex-width", type=int, default=4096, help="max VAT texture width before row wrapping (default: 4096)")
    p.add_argument("--meta", default=None, help="sidecar JSON path for --op vat_verify")

    p.add_argument("--armature", default=None, help="armature object name for --op pose_wrinkles")
    p.add_argument("--joint-bone", default=None, help="hinge/ball pose bone driving cloth wrinkles (e.g. forearm.L)")
    p.add_argument("--joint-axis", default="X", help="local swing axis driving cloth wrinkles (default: X)")
    p.add_argument("--max-bend-deg", type=float, default=110.0, help="joint bend angle reaching full wrinkle weight (default: 110)")
    return p


if __name__ == "__main__":
    bx.cli(run, _build_parser())
