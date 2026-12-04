"""Headless-safe sculpt preparation and procedural surface ops (never enters Sculpt Mode).

Ops execute sequentially in the order given:
  remesh=SIZE              voxel remesh (uniform topology, preserves volume) e.g. remesh=0.02
  symmetrize=+X            mirror one side onto the other (+X|-X|+Y|-Y|+Z|-Z; before Multires or after apply=all)
  multires=LEVELS          add/reuse Multires modifier and Catmull-Clark subdivide LEVELS times
  inflate=DIST             push vertices along normals (meters)
  detail=STR,SCALE[,DEPTH] procedural CLOUDS noise displacement (LOCAL coordinates)
  height_stamp=IMG,DEPTH[,BASE[,DEG[,U0,V0,U1,V1]]] calibrated local UV-bounded height-relief stamp (delegates to env_geo_ops.py)
  smooth=ITER[,FACTOR]     volume-preserving Laplacian smooth (default factor 0.5)
  apply[=all]              apply modifiers (refuses applying post-Multires ops onto coarse base unless apply=all)

Usage:
  blender -b mesh.blend -P sculpt_ops.py -- --objects Blob
      --ops remesh=0.02 symmetrize=+X multires=2 detail=0.02,0.25 smooth=5 apply=all [--save out.blend]
  MCP: import sculpt_ops; print(sculpt_ops.run(objects=["Blob"], ops=["remesh=0.02", "smooth=5", "apply"]))
"""
from __future__ import annotations

import os
import sys

import bpy

sys.dont_write_bytecode = True  # before the first local import on a raw Blender -P invocation
sys.path.insert(0, os.path.dirname(__file__))
import _bpyx as bx  # noqa: E402

SYMM_AXES = {
    "+X": "POSITIVE_X", "-X": "NEGATIVE_X",
    "+Y": "POSITIVE_Y", "-Y": "NEGATIVE_Y",
    "+Z": "POSITIVE_Z", "-Z": "NEGATIVE_Z",
}


def _cleanup_orphan_detail_textures(candidates: list[bpy.types.Texture]) -> None:
    for tex in candidates:
        try:
            if tex is not None and tex.users == 0:
                bpy.data.textures.remove(tex)
        except ReferenceError:
            pass


def _apply_stack(ob: bpy.types.Object, keep_multires: bool = True) -> list[str]:
    mr_idx = next((i for i, m in enumerate(ob.modifiers) if m.type == "MULTIRES"), None)
    if keep_multires and mr_idx is not None:
        mr = ob.modifiers[mr_idx]
        below = [m.name for m in list(ob.modifiers)[mr_idx + 1:]]
        if below:
            raise ValueError(
                f"{ob.name}: cannot apply modifier(s) {below} below active Multires ({mr.name!r}) without "
                "flattening subdivided levels; pass apply=all to bake into mesh or keep modifiers live"
            )
        above = [m.name for m in list(ob.modifiers)[:mr_idx]]
        if above and mr.total_levels > 0:
            raise ValueError(
                f"{ob.name}: cannot apply modifier(s) {above} above subdivided Multires ({mr.name!r}) "
                "without invalidating multires levels; pass apply=all first"
            )
        targets = above
    else:
        targets = [m.name for m in ob.modifiers]

    temp_textures = [
        m.texture
        for m in ob.modifiers
        if m.name in targets and m.type == "DISPLACE" and getattr(m, "texture", None) is not None
        and m.texture.get("sculpt_ops_temp") is True
    ]
    applied = bx.apply_modifiers(ob, targets)
    _cleanup_orphan_detail_textures(temp_textures)
    return applied


def _symmetrize_object(ob: bpy.types.Object, direction: str) -> None:
    """Safely symmetrize `ob` in Edit Mode, guarding active Multires and hidden/unlinked states."""
    mr = next((m for m in ob.modifiers if m.type == "MULTIRES"), None)
    if mr is not None:
        if mr.total_levels > 0:
            raise ValueError(
                f"{ob.name}: cannot symmetrize in Edit Mode while Multires ({mr.name!r}, levels={mr.total_levels}) "
                "is active; run symmetrize before multires=... or pass apply=all first"
            )
        ob.modifiers.remove(mr)

    if ob.modifiers:
        _apply_stack(ob, keep_multires=False)

    temp_linked = False
    if ob.name not in bpy.context.view_layer.objects:
        bpy.context.scene.collection.objects.link(ob)
        temp_linked = True

    prev_hide_vp = ob.hide_viewport
    prev_hide = ob.hide_get()
    temp_scene_link = False
    try:
        ob.hide_viewport = False
        ob.hide_set(False)
        bpy.context.view_layer.update()
        if not ob.visible_get() and ob.name not in bpy.context.scene.collection.objects:
            bpy.context.scene.collection.objects.link(ob)
            temp_scene_link = True
            bpy.context.view_layer.update()

        bx.select_only([ob], active=ob)
        with bx.obj_ctx(ob):
            bpy.ops.object.mode_set(mode="EDIT")
            try:
                bpy.ops.mesh.select_all(action="SELECT")
                bpy.ops.mesh.symmetrize(direction=direction)
            finally:
                bpy.ops.object.mode_set(mode="OBJECT")
    finally:
        if temp_scene_link and ob.name in bpy.context.scene.collection.objects:
            bpy.context.scene.collection.objects.unlink(ob)
        ob.hide_set(prev_hide)
        ob.hide_viewport = prev_hide_vp
        if temp_linked and ob.name in bpy.context.scene.collection.objects:
            bpy.context.scene.collection.objects.unlink(ob)
        bpy.context.view_layer.update()


def _parse_op(op: str):
    key, _, val = op.partition("=")
    parts = [p.strip() for p in val.split(",") if p.strip()]
    if key == "remesh":
        size = float(val)
        if not size > 0:
            raise ValueError(f"remesh voxel size must be positive: {val!r}")
        return key, size
    if key == "symmetrize":
        axis = (val or "+X").upper()
        if axis not in SYMM_AXES:
            raise ValueError(f"invalid symmetrize axis {val!r}; choose from {list(SYMM_AXES)}")
        return key, SYMM_AXES[axis]
    if key == "multires":
        levels = int(val)
        if levels < 0:
            raise ValueError(f"multires levels must be nonnegative: {val!r}")
        return key, levels
    if key == "inflate":
        return key, float(val)
    if key == "detail" and len(parts) in (2, 3):
        return key, (float(parts[0]), float(parts[1]), int(parts[2]) if len(parts) == 3 else 4)
    if key in ("height_stamp", "stamp") and len(parts) in (2, 3, 4, 8):
        path = parts[0]
        if path != "@procedural" and not os.path.isfile(bpy.path.abspath(path)):
            raise FileNotFoundError(f"heightmap not found: {path!r}")
        nums = [float(x) for x in parts[1:]]
        return key, (path, nums[0], nums[1] if len(nums) > 1 else 0.5,
                     nums[2] if len(nums) > 2 else 0.0, nums[3:] or [0.20, 0.20, 0.80, 0.80])
    if key == "smooth" and len(parts) in (1, 2):
        return key, (int(parts[0]), float(parts[1]) if len(parts) == 2 else 0.5)
    if key == "apply" and val.lower() in ("", "all"):
        return key, val.lower()
    raise ValueError(f"unknown or malformed sculpt op {op!r}")


def run(objects=None, ops=None):
    bx.object_mode()
    obs = bx.objects(objects, types=("MESH",))
    if not obs:
        raise ValueError("no mesh objects found")

    plan = [(op, *_parse_op(op)) for op in ops or []]
    out: dict[str, dict] = {}
    for ob in obs:
        log: list[str] = []
        stamp_reports: list[dict] = []
        for op, key, val in plan:
            if key == "remesh":
                voxel_size = val
                _apply_stack(ob, keep_multires=False)
                ob.data.remesh_voxel_size = voxel_size
                ob.data.use_remesh_preserve_volume = True
                with bx.obj_ctx(ob):
                    bpy.ops.object.voxel_remesh()
            elif key == "symmetrize":
                _symmetrize_object(ob, val)
            elif key == "multires":
                levels = val
                mod = next((m for m in ob.modifiers if m.type == "MULTIRES"), None) or ob.modifiers.new("Multires", "MULTIRES")
                for _ in range(levels):
                    with bx.obj_ctx(ob):
                        bpy.ops.object.multires_subdivide(modifier=mod.name, mode="CATMULL_CLARK")
                mod.levels = mod.sculpt_levels = mod.render_levels = mod.total_levels
            elif key == "inflate":
                mod = ob.modifiers.new("Inflate", "DISPLACE")
                mod.mid_level = 0.0
                mod.strength = float(val)
            elif key == "detail":
                strength, scale, depth = val
                tex = bpy.data.textures.new(f"{ob.name}_detail", "CLOUDS")
                tex["sculpt_ops_temp"] = True
                tex.noise_scale = scale
                tex.noise_depth = depth
                mod = ob.modifiers.new("Detail", "DISPLACE")
                mod.texture = tex
                mod.strength = strength
                mod.texture_coords = "LOCAL"
            elif key in ("height_stamp", "stamp"):
                img_arg, depth_arg, base_arg, grain_arg, uv_arg = val
                _apply_stack(ob, keep_multires=False)
                import env_geo_ops

                st_res = env_geo_ops.run(
                    op="height_stamp",
                    objects=[ob.name],
                    heightmap=img_arg,
                    depth_m=depth_arg,
                    baseline=base_arg,
                    grain_angle_deg=grain_arg,
                    uv_rect=uv_arg,
                )
                stamp_reports.append(st_res)
            elif key == "smooth":
                iterations, factor = val
                mod = ob.modifiers.new("Smooth", "LAPLACIANSMOOTH")
                mod.iterations = iterations
                mod.lambda_factor = factor
                mod.use_volume_preserve = True
            elif key == "apply":
                _apply_stack(ob, keep_multires=(val.lower() != "all"))
            else:
                raise ValueError(f"unknown sculpt op {op!r}")
            log.append(op)

        bpy.context.view_layer.update()
        mr = next((m for m in ob.modifiers if m.type == "MULTIRES"), None)
        rec = {
            "ops": log,
            "base_faces": len(ob.data.polygons),
            "evaluated_tris": bx.mesh_tris(ob, evaluated=True),
            "multires_levels": mr.total_levels if mr else 0,
            "stack": [m.name for m in ob.modifiers],
        }
        if stamp_reports:
            rec["height_stamps"] = stamp_reports
        out[ob.name] = rec
    return {"ok": True, "objects": out}


if __name__ == "__main__":
    p = bx.add_common(bx.parser(__doc__))
    p.add_argument("--ops", nargs="*", default=None, help="ordered list of sculpt operations")
    bx.cli(run, p)
