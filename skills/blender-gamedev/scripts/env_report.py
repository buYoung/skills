"""Report Blender 5.3+ runtime environment, engines, GPU backends, add-ons, and scene stats as JSON.

Usage:
  python3 run_in_blender.py env_report.py
  blender -b [file.blend] -P env_report.py
  MCP: import env_report; print(env_report.run())
"""
from __future__ import annotations

import os
import sys

import addon_utils
import bpy

sys.dont_write_bytecode = True  # before the first local import on a raw Blender -P invocation
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bpyx as bx  # noqa: E402


def _available_engines(scene: bpy.types.Scene) -> list[str]:
    """Probe registered render engines (dynamic enums are not fully listed in bl_rna)."""
    try:
        scene.render.engine = "__probe__"
    except TypeError as exc:
        msg = str(exc)
        if "in (" in msg:
            raw = msg.split("in (", 1)[-1].rstrip(")")
            return [item.strip().strip("'\"") for item in raw.split(",") if item.strip()]
    return bx.enum_ids(scene.render, "engine")


def _probe_gpu() -> dict:
    """Inspect viewport backend preference and Cycles compute devices without headless gpu.init()."""
    info: dict = {
        "viewport_backend": getattr(bpy.context.preferences.system, "gpu_backend", None),
    }
    cycles_addon = bpy.context.preferences.addons.get("cycles")
    if cycles_addon is None:
        info["cycles_backend"] = None
        info["devices"] = []
        return info
    try:
        prefs = cycles_addon.preferences
        prefs.refresh_devices()
        info["cycles_backend"] = prefs.compute_device_type
        info["devices"] = sorted({d.name for d in prefs.devices if d.type != "CPU"})
    except Exception as exc:
        info["error"] = f"{type(exc).__name__}: {exc}"
    return info


def run() -> dict:
    """Collect runtime version, engines, GPU info, enabled add-ons, units, and scene counts."""
    sc = bpy.context.scene
    us = sc.unit_settings
    obj_counts: dict[str, int] = {}
    if len(sc.objects) < 128:
        for ob in sc.objects:
            kind = ob.type
            obj_counts[kind] = obj_counts.get(kind, 0) + 1
    else:
        from array import array
        from collections import Counter
        ids = array("i", [0]) * len(sc.objects)
        sc.objects.foreach_get("type", ids)
        types = {item.value: item.identifier for item in bpy.types.Object.bl_rna.properties["type"].enum_items}
        obj_counts = {types[key]: n for key, n in Counter(ids).items()}

    data_collections = (
        "meshes",
        "materials",
        "images",
        "actions",
        "node_groups",
        "collections",
        "armatures",
    )
    return {
        "ok": True,
        "blender": bpy.app.version_string,
        "blender_version": list(bpy.app.version),
        "python": sys.version.split()[0],
        "background": bpy.app.background,
        "file": bpy.data.filepath or None,
        "engines": _available_engines(sc),
        "engine": sc.render.engine,
        "gpu": _probe_gpu(),
        "addons_enabled": sorted(bpy.context.preferences.addons.keys()),
        "rigify_available": any(m.__name__ == "rigify" for m in addon_utils.modules()),
        "units": {
            "system": us.system,
            "scale_length": us.scale_length,
            "length": us.length_unit,
        },
        "color": {
            "view": sc.view_settings.view_transform,
            "look": sc.view_settings.look,
            "display": sc.display_settings.display_device,
        },
        "frame_range": [sc.frame_start, sc.frame_end, sc.render.fps],
        "objects": obj_counts,
        "data": {name: len(getattr(bpy.data, name)) for name in data_collections},
    }


if __name__ == "__main__":
    bx.cli(run, bx.parser(__doc__))
