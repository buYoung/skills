"""Generate a low-poly retopology copy (<source>_low) at a target triangle budget.

Methods:
  quadriflow : clean quad flow (scale applied on <source>_low + local voxel-remesh, with direct fallback)
  decimate   : fast collapse decimation preserving existing UVs and silhouette
  planar     : hard-surface dissolve of coplanar faces while respecting seams/sharp/UVs

QuadriFlow and decimation use nearest-surface Shrinkwrap back to the source. This is not a
bounded ray projection; check which surface was chosen across nearby fingers or thin walls.
Only a low mesh marked for this tool and source can be rebuilt at the output name.

Usage:
  blender -b f.blend -P auto_retopo.py -- --objects Sculpt [--method quadriflow|decimate|planar]
      [--tris 10000] [--voxel 0] [--planar-angle 5] [--symmetry] [--keep-source-visible] [--save out.blend]
  MCP: import auto_retopo; print(auto_retopo.run(objects=["Sculpt"], tris=8000))
"""
from __future__ import annotations

import math
import os
import sys

import bpy
from mathutils import Matrix

sys.dont_write_bytecode = True  # before the first local import on a raw Blender -P invocation
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bpyx as bx  # noqa: E402


def _bake_scale_on_copy(ob: bpy.types.Object) -> None:
    """Apply scale/shear into `ob.data` while preserving world location and pure rotation."""
    mw = ob.matrix_world.copy()
    loc, rot, _ = mw.decompose()
    rigid_mw = Matrix.Translation(loc) @ rot.to_matrix().to_4x4()
    scale_shear = Matrix.Identity(4) if mw.is_identity else rigid_mw.inverted() @ mw
    if any(abs(scale_shear[r][c] - (1.0 if r == c else 0.0)) > 1e-6 for r in range(4) for c in range(4)):
        ob.data.transform(scale_shear)
        if scale_shear.determinant() < 0:
            ob.data.flip_normals()
        ob.data.update()
    ob.parent = None
    ob.matrix_parent_inverse.identity()
    ob.delta_location = (0.0, 0.0, 0.0)
    ob.delta_rotation_euler = (0.0, 0.0, 0.0)
    ob.delta_rotation_quaternion = (1.0, 0.0, 0.0, 0.0)
    ob.delta_scale = (1.0, 1.0, 1.0)
    ob.matrix_world = rigid_mw
    # The next modifier/remesh operator evaluates this transform; the intervening count reads base data.


def _quadriflow(ob: bpy.types.Object, target_faces: int, voxel: float, symmetry: bool) -> None:
    qf_kwargs = {
        "mode": "FACES",
        "target_faces": target_faces,
        "use_mesh_symmetry": symmetry,
        "use_preserve_sharp": True,
        "seed": 0,
    }
    backup = ob.data.copy()
    # Scale is already applied on `ob`, so polygon area and remesh_voxel_size are both in exact meters.
    surface_area = sum(p.area for p in ob.data.polygons)
    ob.data.remesh_voxel_size = voxel if voxel > 0.0 else max(math.sqrt(surface_area / max(target_faces * 4, 1)), 1e-4)

    with bx.obj_ctx(ob):
        bpy.ops.object.voxel_remesh()
        res = bpy.ops.object.quadriflow_remesh(**qf_kwargs)
    if res != {"FINISHED"}:
        # Retry directly on source geometry if voxelized mesh fails quadriflow validation.
        failed_mesh = ob.data
        ob.data = backup
        backup.name = failed_mesh.name
        bpy.data.meshes.remove(failed_mesh)
        with bx.obj_ctx(ob):
            res = bpy.ops.object.quadriflow_remesh(**qf_kwargs)
    else:
        bpy.data.meshes.remove(backup)

    if res != {"FINISHED"}:
        raise RuntimeError(f"{ob.name}: quadriflow failed on both voxel-remeshed and source geometry")


def run(
    objects=None,
    method: str = "quadriflow",
    tris: int = 10000,
    voxel: float = 0.0,
    planar_angle: float = 5.0,
    symmetry: bool = False,
    keep_source_visible: bool = False,
) -> dict:
    """Create low-poly retopology copies (<name>_low) for target mesh objects."""
    if method not in ("quadriflow", "decimate", "planar"):
        raise ValueError(f"unknown method {method!r}: expected quadriflow, decimate, or planar")

    bx.object_mode()
    raw_targets = bx.objects(objects, types=("MESH",))
    if objects is None:
        raw_targets = [o for o in raw_targets if o.get("retopo_owner") != "auto_retopo"]
    if not raw_targets:
        raise ValueError("no target mesh objects found for retopology")

    target_set = set(raw_targets)
    report: dict = {}
    for src in raw_targets:
        low_name = f"{src.name}_low"
        existing = bpy.data.objects.get(low_name)
        if existing is not None:
            if existing in target_set:
                raise ValueError(f"source object {src.name!r} collides with target output {low_name!r}")
            if existing.type != "MESH":
                raise ValueError(f"cannot overwrite non-mesh object {low_name!r} (type {existing.type})")

            if existing.get("retopo_owner") != "auto_retopo" or existing.get("retopo_source") != src.name:
                raise ValueError(f"refusing to overwrite unowned retopology mesh {low_name!r}")

    for src in raw_targets:
        low_name = f"{src.name}_low"
        existing = bpy.data.objects.get(low_name)
        new_me = src.data.copy()
        if existing is not None:
            low = existing
            old_me = low.data
            low.modifiers.clear()
            low.data = new_me
            if old_me is not None and old_me.users == 0:
                bpy.data.meshes.remove(old_me)
            low.matrix_world = src.matrix_world.copy()
            low.hide_viewport = False
            low.hide_set(False)
            low.hide_render = False
        else:
            low = src.copy()
            low.data = new_me
            low.name = low_name
            cols = list(src.users_collection) or [bpy.context.scene.collection]
            for col in cols:
                if low.name not in col.objects:
                    col.objects.link(low)
            low.hide_viewport = False
            low.hide_set(False)
            low.hide_render = False
        low.data.name = low_name
        low["retopo_owner"] = "auto_retopo"
        low["retopo_source"] = src.name

        had_keys = bool(low.data.shape_keys)
        if had_keys:
            low.shape_key_clear()
        bx.apply_modifiers(low)
        _bake_scale_on_copy(low)

        faces_before = len(low.data.polygons)
        tris_before = bx.mesh_tris(low, evaluated=False)
        target_faces = max(tris // 2, 4)

        if method == "quadriflow":
            _quadriflow(low, target_faces, voxel, symmetry)
        elif method == "decimate":
            mod = low.modifiers.new("Decimate", "DECIMATE")
            mod.decimate_type = "COLLAPSE"
            mod.ratio = min(1.0, tris / max(tris_before, 1))
            mod.use_symmetry = symmetry
            mod.use_collapse_triangulate = False
            bx.apply_modifiers(low)
        elif method == "planar":
            mod = low.modifiers.new("Decimate", "DECIMATE")
            mod.decimate_type = "DISSOLVE"
            mod.angle_limit = math.radians(planar_angle)
            mod.delimit = {"SEAM", "SHARP", "MATERIAL", "UV"}
            bx.apply_modifiers(low)

        if method != "planar":
            prev_src_vp = src.hide_viewport
            try:
                if prev_src_vp:
                    src.hide_viewport = False
                    bpy.context.view_layer.update()
                sw = low.modifiers.new("Shrinkwrap", "SHRINKWRAP")
                sw.target = src
                sw.wrap_method = "NEAREST_SURFACEPOINT"
                sw.wrap_mode = "ON_SURFACE"
                bx.apply_modifiers(low)
            finally:
                if prev_src_vp:
                    src.hide_viewport = prev_src_vp

        if not keep_source_visible:
            src.hide_set(True)
            src.hide_render = True
        entry = {
            "low": low.name,
            "faces_before": faces_before,
            "faces_after": len(low.data.polygons),
            "tris_before": tris_before,
            "tris_after": bx.mesh_tris(low, evaluated=False),
            "uvs_kept": bool(low.data.uv_layers) and method != "quadriflow",
            "source_hidden": not keep_source_visible,
        }
        if had_keys:
            entry["shape_keys_dropped"] = True
        report[src.name] = entry

    return {
        "ok": True,
        "method": method,
        "objects": report,
        "next": "inspect edge flow, unwrap with uv_pack.py, and bake detail maps with bake_maps.py",
    }


if __name__ == "__main__":
    p = bx.add_common(bx.parser(__doc__))
    p.add_argument("--method", default="quadriflow", choices=["quadriflow", "decimate", "planar"])
    p.add_argument("--tris", type=int, default=10000, help="target triangle budget")
    p.add_argument("--voxel", type=float, default=0.0, help="override pre-remesh voxel size in meters")
    p.add_argument("--planar-angle", type=float, default=5.0, help="dissolve angle in degrees for planar method")
    p.add_argument("--symmetry", action="store_true", help="preserve X-axis symmetry")
    p.add_argument("--keep-source-visible", action="store_true", help="do not hide high-poly source after retopo")
    bx.cli(run, p)
