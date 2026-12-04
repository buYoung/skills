"""Audit game-asset scene hygiene: units, transforms, naming, collections, materials, images, orphans.

Optional safe fixes (--fix):
  purge : recursively remove unused orphan data-blocks
  scale : apply rotation and scale on single-user meshes, transforming all shape keys alongside
          basis (and flipping normals cleanly on negative scale) while preserving child transforms
  paths : convert external file paths to blend-relative paths

Usage:
  blender -b f.blend -P scene_audit.py -- [--objects A B] [--fix purge scale paths] [--save out.blend]
  MCP: import scene_audit; print(scene_audit.run(fix=["purge"]))
"""
from __future__ import annotations

import os
import re
import sys

import bpy
from mathutils import Matrix, Vector

sys.dont_write_bytecode = True  # before the first local import on a raw Blender -P invocation
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bpyx as bx  # noqa: E402

DEFAULT_NAME_RE = re.compile(
    r"^(Cube|Plane|Sphere|Cylinder|Cone|Torus|Suzanne|Circle|Icosphere|Grid|Monkey|"
    r"Mesh|Empty|Armature|Camera|Light|Material|Object|BezierCurve|Text)(\.\d{3})?$"
)
DUP_SUFFIX_RE = re.compile(r"\.\d{3}$")
TRANSFORM_TYPES = {"MESH", "CURVE", "ARMATURE", "FONT", "SURFACE"}
ORPHAN_BLOCKS = ("meshes", "materials", "images", "node_groups", "actions", "textures", "armatures")
EPS = 1e-4


def _apply_rot_scale(ob: bpy.types.Object) -> bool:
    """Bake rotation and scale into mesh vertices and all shape keys, preserving children."""
    if ob.type != "MESH" or ob.data.users > 1:
        return False
    loc, rot, sca = ob.matrix_basis.decompose()
    xform = Matrix.LocRotScale(None, rot, sca)
    bx.transform_mesh_data(ob.data, xform)
    ob.matrix_basis = Matrix.Translation(loc)
    for child in ob.children:
        child.matrix_parent_inverse = xform @ child.matrix_parent_inverse
    if sca.x * sca.y * sca.z < 0.0:
        ob.data.flip_normals()
    return True


def _has_unapplied_rotation(ob: bpy.types.Object) -> bool:
    """Detect unapplied rotation across Euler, Quaternion, and Axis-Angle modes without reflection false positives."""
    s = ob.scale
    if s.x * s.y * s.z >= 0.0:
        return ob.matrix_basis.decompose()[1].angle > EPS
    inv_s = Matrix.Diagonal((
        1.0 / s.x if abs(s.x) > 1e-9 else 1.0,
        1.0 / s.y if abs(s.y) > 1e-9 else 1.0,
        1.0 / s.z if abs(s.z) > 1e-9 else 1.0,
    ))
    return (ob.matrix_basis.to_3x3() @ inv_s).to_quaternion().angle > EPS


def _audit_objects(obs: list[bpy.types.Object], scene: bpy.types.Scene) -> dict[str, list[str]]:
    issues: dict[str, list[str]] = {
        "unapplied_scale": [],
        "negative_scale": [],
        "rotated": [],
        "default_names": [],
        "duplicate_suffix": [],
        "in_scene_root": [],
        "no_material": [],
        "empty_material_slots": [],
        "multi_user_mesh": [],
        "origin_far": [],
    }
    root_names = set(scene.collection.objects.keys())
    for ob in obs:
        if ob.type in TRANSFORM_TYPES:
            s = ob.scale
            if any(abs(v - 1.0) > EPS for v in s):
                issues["unapplied_scale"].append(ob.name)
            if s.x * s.y * s.z < 0.0:
                issues["negative_scale"].append(ob.name)
            if ob.type == "MESH" and _has_unapplied_rotation(ob):
                issues["rotated"].append(ob.name)

        if DEFAULT_NAME_RE.match(ob.name):
            issues["default_names"].append(ob.name)
        elif DUP_SUFFIX_RE.search(ob.name):
            issues["duplicate_suffix"].append(ob.name)

        if ob.name in root_names and ob.type not in {"CAMERA", "LIGHT"}:
            issues["in_scene_root"].append(ob.name)

        if ob.type == "MESH":
            if not ob.material_slots:
                issues["no_material"].append(ob.name)
            elif any(slot.material is None for slot in ob.material_slots):
                issues["empty_material_slots"].append(ob.name)
            if ob.data.users > 1:
                issues["multi_user_mesh"].append(ob.name)
            if ob.data.vertices:
                local_center = sum((Vector(corner) for corner in ob.bound_box), Vector()) / 8.0
                max_dim = max(ob.dimensions) or 1.0
                if local_center.length * max(abs(v) for v in ob.scale) > 2.0 * max_dim:
                    issues["origin_far"].append(ob.name)
    return issues


def _audit_images() -> dict:
    info = {"missing": [], "packed": 0, "absolute_paths": []}
    for img in bpy.data.images:
        if img.source != "FILE":
            continue
        if img.packed_file is not None:
            info["packed"] += 1
            continue
        if not os.path.exists(bpy.path.abspath(img.filepath)):
            info["missing"].append(img.name)
        elif bpy.data.filepath and not img.filepath.startswith("//"):
            info["absolute_paths"].append(img.name)
    return info


def _count_orphans() -> int:
    return sum(
        1
        for block in ORPHAN_BLOCKS
        for item in getattr(bpy.data, block)
        if item.users == 0
    )


def run(objects=None, fix=None) -> dict:
    """Audit scene hygiene and optionally apply safe fixes."""
    bx.object_mode()
    fix_set = set(fix or [])
    sc = bpy.context.scene
    us = sc.unit_settings
    obs = bx.objects(objects, types=None) if objects is not None else list(sc.objects)
    issues = _audit_objects(obs, sc)
    issues_before = {k: v for k, v in issues.items() if v}
    images = _audit_images()
    orphans = _count_orphans()

    dirty = set(issues["unapplied_scale"]) | set(issues["rotated"])
    if "scale" in fix_set:
        for ob in obs:
            if ob.name in dirty and ob.type == "MESH" and any(
                path.startswith(("rotation_", "delta_rotation_")) or path in {"scale", "delta_scale"}
                for path in bx.animated_paths(ob)
            ):
                return {"ok": False, "error": f"{ob.name}: cannot apply keyed or driven rotation/scale",
                        "issues": issues_before, "fixed": []}

    fixed: list[str] = []
    if "purge" in fix_set:
        purged = bpy.data.orphans_purge(do_recursive=True)
        fixed.append(f"purged {purged} orphan blocks")
    if "scale" in fix_set:
        applied = [ob.name for ob in obs if ob.name in dirty and _apply_rot_scale(ob)]
        bpy.context.view_layer.update()
        fixed.append(f"applied rot/scale on {len(applied)} meshes")
    if "paths" in fix_set and bpy.data.filepath:
        bpy.ops.file.make_paths_relative()
        fixed.append("converted external paths to relative")

    if fix_set:
        obs = [ob for ob in obs if ob.name in bpy.data.objects]
        issues = _audit_objects(obs, sc)
        images = _audit_images()
        orphans = _count_orphans()

    unit_ok = us.system == "METRIC" and abs(us.scale_length - 1.0) < EPS
    res = {
        "ok": True,
        "units": {
            "system": us.system,
            "scale_length": us.scale_length,
            "length": us.length_unit,
            "warn": None if unit_ok else "non-standard metric scale (expected METRIC, scale_length=1.0)",
        },
        "objects": len(obs),
        "issues": {k: v for k, v in issues.items() if v},
        "images": images,
        "orphans": orphans,
        "linked_libraries": [lib.filepath for lib in bpy.data.libraries],
        "fixed": fixed,
    }
    if fix_set:
        res["issues_before"] = issues_before
    return res


if __name__ == "__main__":
    p = bx.parser(__doc__)
    p.add_argument("--objects", nargs="*", default=None, help="object names to audit (default: all scene objects)")
    p.add_argument("--fix", nargs="*", choices=["purge", "scale", "paths"], default=None)
    p.add_argument("--save", default=None, help="save modified .blend to this path")
    bx.cli(run, p)
