"""Shared runtime helpers for blender-gamedev scripts (Blender 5.3+).

Contract shared by the Blender-side tools in this directory:
  Python / MCP : result = module.run(**kwargs)  # returns JSON-serializable dict
  Headless CLI : blender -b [file.blend] -P script.py -- [args]
                 emits "@@JSON@@{...}" on stdout; exits 1 in background if
                 an exception is raised OR result.get("ok") is False.
                 Note: "ok" tracks execution status; QA tools report asset
                 acceptance separately via "pass".
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Iterable, Sequence
from typing import Any

import bpy

sys.dont_write_bytecode = True
MARK = "@@JSON@@"


def argv() -> list[str]:
    """Return CLI arguments passed after '--' (ignored by Blender itself)."""
    return sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []


def _json_default(obj: Any) -> Any:
    if isinstance(obj, (set, frozenset)):
        return sorted(obj)
    if getattr(obj, "ndim", 0) > 0 and callable(getattr(obj, "tolist", None)):
        return obj.tolist()
    if hasattr(obj, "item") and callable(obj.item):
        val = obj.item()
        return round(val, 5) if isinstance(val, float) else val
    if hasattr(obj, "__len__") and not isinstance(obj, (str, bytes)):
        try:
            return [round(v, 5) if isinstance(v, float) else v for v in obj]
        except TypeError:
            pass
    return str(obj)


def emit(data: Any) -> Any:
    """Emit compact JSON on a single marked stdout line for host parsing."""
    payload = json.dumps(data, separators=(",", ":"), default=_json_default)
    print(f"{MARK}{payload}", flush=True)
    return data


def parser(doc: str | None) -> argparse.ArgumentParser:
    """Create an ArgumentParser titled with the docstring's first line."""
    lines = [ln.strip() for ln in (doc or "").splitlines() if ln.strip()]
    return argparse.ArgumentParser(description=lines[0] if lines else "")


def add_common(p: argparse.ArgumentParser, save: bool = True) -> argparse.ArgumentParser:
    """Attach shared --objects and optional --save CLI flags."""
    p.add_argument(
        "--objects",
        nargs="*",
        default=None,
        help="target object names (default: selected, else all visible matching objects)",
    )
    if save:
        p.add_argument("--save", default=None, help="save modified .blend to this path")
    return p


def cli(run_fn, p: argparse.ArgumentParser) -> None:
    """Parse CLI args after '--', execute run_fn, optionally save, and emit JSON."""
    kwargs = vars(p.parse_args(argv()))
    save_path = kwargs.pop("save", None)
    try:
        result = run_fn(**kwargs)
        ok = not (isinstance(result, dict) and result.get("ok") is False)
        if save_path and ok:
            abs_path = os.path.abspath(bpy.path.abspath(save_path))
            parent = os.path.dirname(abs_path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            bpy.ops.wm.save_as_mainfile(filepath=abs_path)
            if isinstance(result, dict):
                result["saved"] = save_path
        emit(result)
        if not ok and bpy.app.background:
            sys.exit(1)
    except Exception as exc:
        emit({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        if bpy.app.background:
            sys.exit(1)


def objects(
    names: Sequence[str] | None = None,
    types: Sequence[str] | None = ("MESH",),
) -> list[bpy.types.Object]:
    """Resolve explicit object names or fall back to selected/visible scene objects."""
    type_set = set(types) if types else None
    if names is not None:
        if len(names) == 0:
            return []
        missing = [n for n in names if n not in bpy.data.objects]
        if missing:
            raise KeyError(f"objects not found: {missing}")
        resolved = [bpy.data.objects[n] for n in names]
        if type_set is not None:
            resolved = [o for o in resolved if o.type in type_set]
        return resolved
    pool = [
        o for o in bpy.context.scene.objects
        if o is not None and (type_set is None or o.type in type_set)
    ]
    selected = [o for o in pool if o.select_get()]
    return selected or [o for o in pool if o.visible_get()]


def owned_object(name: str, obj_type: str, key: str, owner: str):
    """Find an output that the caller can replace; a name alone is not ownership."""
    ob = bpy.data.objects.get(name)
    if ob is not None and (ob.type != obj_type or ob.get(key) != owner):
        raise ValueError(f"refusing to overwrite unowned existing object {name!r}")
    return ob


def object_mode() -> None:
    """Ensure the active object is in OBJECT mode before data-API operations."""
    ob = bpy.context.view_layer.objects.active
    if ob is not None and ob.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")


def select_only(
    objs: Sequence[bpy.types.Object],
    active: bpy.types.Object | None = None,
) -> None:
    """Select only `objs` in the active view layer and set the active object."""
    if any(ob is None for ob in bpy.context.view_layer.objects):
        bpy.context.view_layer.update()
    for ob in bpy.context.view_layer.objects:
        if ob is not None:
            ob.select_set(False)
    valid = [ob for ob in objs if ob is not None]
    for ob in valid:
        ob.select_set(True)
    target_active = active if active is not None else (valid[0] if valid else None)
    bpy.context.view_layer.objects.active = target_active


def obj_ctx(
    ob: bpy.types.Object,
    selected: Sequence[bpy.types.Object] | None = None,
):
    """Return a headless-safe context override targeting `ob`."""
    sel = [o for o in (selected if selected is not None else [ob]) if o is not None]
    return bpy.context.temp_override(
        object=ob,
        active_object=ob,
        selected_objects=sel,
        selected_editable_objects=sel,
    )


def apply_modifiers(
    ob: bpy.types.Object,
    names: Sequence[str] | None = None,
    single_user: bool = False,
) -> list[str]:
    """Apply modifiers safely by snapshotting names before each call frees the struct."""
    targets = list(names) if names is not None else [m.name for m in ob.modifiers]
    applied: list[str] = []
    for name in targets:
        if ob.modifiers.get(name) is None:
            continue
        with obj_ctx(ob):
            res = bpy.ops.object.modifier_apply(modifier=name, single_user=single_user)
        applied.append(name if res == {"FINISHED"} else f"FAILED:{name}")
    return applied


def transform_mesh_data(mesh: bpy.types.Mesh, matrix) -> None:
    """Transform mesh geometry AND every shape-key block so authored morphs keep world coordinates."""
    mesh.transform(matrix, shape_keys=True)
    mesh.update()


def node(tree, node_type: str):
    """Return the first node matching `node_type` (safe across UI locales)."""
    return next((n for n in tree.nodes if n.type == node_type), None)


def enum_ids(owner, prop: str) -> list[str]:
    """Return valid identifier strings for a Blender RNA enum property."""
    return [item.identifier for item in owner.bl_rna.properties[prop].enum_items]


def set_enum(owner, prop: str, value: str) -> None:
    """Assign an enum property, raising ValueError listing valid choices on mismatch."""
    try:
        setattr(owner, prop, value)
    except TypeError as exc:
        valid = enum_ids(owner, prop)
        choices = f" (valid: {valid})" if valid else ""
        raise ValueError(f"{prop}={value!r} invalid{choices}: {exc}") from None


def mesh_tris(ob: bpy.types.Object, evaluated: bool = True) -> int:
    """Return triangle count for a mesh object (evaluated applies modifier stack)."""
    if evaluated:
        depsgraph = bpy.context.evaluated_depsgraph_get()
        eval_ob = ob.evaluated_get(depsgraph)
        me = eval_ob.to_mesh()
        try:
            me.calc_loop_triangles()
            return len(me.loop_triangles)
        finally:
            eval_ob.to_mesh_clear()
    me = ob.data
    me.calc_loop_triangles()
    return len(me.loop_triangles)


def animated_paths(idblock, prefix: str = "") -> list[str]:
    """Return the RNA paths under `prefix` that `idblock` keys or drives.

    Scans the assigned slot of the active Action (and of the Action stored during NLA tweak mode),
    every NLA strip including meta-strip children, and drivers.
    """
    adt = getattr(idblock, "animation_data", None)
    if adt is None:
        return []
    from bpy_extras import anim_utils

    found: set[str] = set()

    def scan(action, slot) -> None:
        if action is None or slot is None:
            return
        bag = anim_utils.action_get_channelbag_for_slot(action, slot)
        if bag is not None:
            found.update(fc.data_path for fc in bag.fcurves if fc.data_path.startswith(prefix))

    def strips(items):
        for st in items:
            yield st
            yield from strips(st.strips)

    scan(adt.action, adt.action_slot)
    tweak = getattr(adt, "action_tweak_storage", None)
    if tweak is not None:
        handle = getattr(adt, "action_slot_handle_tweak_storage", None)
        scan(tweak, next((s for s in tweak.slots if s.handle == handle), None))
    for tr in adt.nla_tracks:
        for st in strips(tr.strips):
            scan(st.action, st.action_slot)
    found.update(fc.data_path for fc in adt.drivers if fc.data_path.startswith(prefix))
    return sorted(found)


def srgb_to_linear(color: Sequence[float]) -> tuple[float, float, float, float]:
    """Convert an sRGB 3- or 4-component color into linear RGBA."""
    rgb = tuple(
        c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
        for c in color[:3]
    )
    alpha = float(color[3]) if len(color) > 3 else 1.0
    return (rgb[0], rgb[1], rgb[2], alpha)


def r(value: float | Iterable[float], digits: int = 4):
    """Round a scalar float or numeric iterable for compact JSON output."""
    if isinstance(value, (int, float)):
        return round(float(value), digits)
    return [round(float(x), digits) for x in value]
