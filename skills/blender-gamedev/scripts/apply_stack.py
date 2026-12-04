"""Build (and optionally apply) a non-destructive hard-surface modifier stack for game assets.

Presets:
  lowpoly  : [Booleans] -> [Weld] -> Smooth by Angle only (zero bevel, zero subdiv)        [strict low-poly]
  fwn      : [Booleans] -> [Weld] -> Bevel (1 segment) -> face-influenced Weighted Normal -> [Guide]
  midpoly  : Same as fwn with a 2-segment bevel
  subd     : [Booleans] -> [Weld] -> Bevel (2 segments, profile 1.0) -> smooth Catmull-Clark (level 2)
  highpoly : Same as fwn with a 4-segment bevel
FWN stacks mark affected face strengths, not bevel edges as sharp; existing sharp edges are respected.

Usage:
  blender -b f.blend -P apply_stack.py -- --objects Body [--preset lowpoly|fwn|midpoly|subd|highpoly]
      [--width 0.01] [--segments 2] [--angle 30] [--limit-method AUTO|ANGLE|WEIGHT]
      [--weld 0.0005] [--guide UncutCyl] [--guide-dist 0.005] [--guide-vgroup Exterior] [--cutters CutA CutB]
      [--solver EXACT|MANIFOLD|FLOAT] [--operation DIFFERENCE|UNION|INTERSECT]
      [--triangulate] [--apply] [--apply-all] [--save out.blend]
  MCP: import apply_stack; print(apply_stack.run(objects=["Body"], preset="fwn", cutters=["Hole"], guide="UncutCyl"))
"""
from __future__ import annotations

import math
import os
import sys

import bpy

sys.dont_write_bytecode = True  # before the first local import on a raw Blender -P invocation
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bpyx as bx  # noqa: E402

PREFIX = "HS_"
DEFORM_MOD_TYPES = {"ARMATURE", "HOOK", "LATTICE", "CURVE", "MESH_DEFORM", "SURFACE_DEFORM", "SIMPLE_DEFORM"}


def _has_bevel_weights(mesh: bpy.types.Mesh) -> bool:
    attr = mesh.attributes.get("bevel_weight_edge")
    if attr is None or attr.domain != "EDGE" or len(attr.data) == 0:
        return False
    buf = [0.0] * len(attr.data)
    attr.data.foreach_get("value", buf)
    return any(w > 1e-6 for w in buf)


def _needs_smooth_prep(mesh: bpy.types.Mesh) -> bool:
    if mesh.attributes.get("sharp_face") is not None:
        return True
    if mesh.polygons:
        smooth_flags = [False] * len(mesh.polygons)
        mesh.polygons.foreach_get("use_smooth", smooth_flags)
        return not all(smooth_flags)
    return False


def _ensure_smooth_base(ob: bpy.types.Object) -> None:
    """Ensure smooth face flags without mutating shared multi-user Mesh datablocks."""
    if not _needs_smooth_prep(ob.data):
        return
    if ob.data.users > 1:
        ob.data = ob.data.copy()
    attr = ob.data.attributes.get("sharp_face")
    if attr is not None:
        ob.data.attributes.remove(attr)
    if ob.data.polygons:
        ob.data.polygons.foreach_set("use_smooth", [True] * len(ob.data.polygons))


def _load_smooth_by_angle_group() -> bpy.types.NodeTree | None:
    existing = bpy.data.node_groups.get("Smooth by Angle")
    if existing is not None and existing.bl_idname == "GeometryNodeTree":
        return existing
    ess_path = os.path.join(
        bpy.utils.system_resource("DATAFILES"),
        "assets",
        "nodes",
        "geometry_nodes_essentials.blend",
    )
    if not os.path.exists(ess_path):
        return None
    with bpy.data.libraries.load(ess_path, link=False) as (src, dst):
        if "Smooth by Angle" in src.node_groups:
            dst.node_groups = ["Smooth by Angle"]
    return bpy.data.node_groups.get("Smooth by Angle")


def _add_smooth_by_angle(ob: bpy.types.Object, mod_name: str, angle_deg: float) -> bpy.types.Modifier:
    """Attach a dedicated Smooth by Angle modifier without hijacking pre-existing artist modifiers."""
    ng = _load_smooth_by_angle_group()
    if ng is not None:
        md = ob.modifiers.new(mod_name, "NODES")
        md.node_group = ng
        for item in ng.interface.items_tree:
            if getattr(item, "in_out", "") != "INPUT":
                continue
            if item.name == "Angle":
                getattr(md.properties.inputs, item.identifier).value = math.radians(angle_deg)
            elif item.name == "Ignore Sharpness":
                getattr(md.properties.inputs, item.identifier).value = False
        return md

    # Fallback if bundled asset library is missing: snapshot existing modifiers so none are hijacked.
    before = {m.name for m in ob.modifiers}
    with bx.obj_ctx(ob):
        bpy.ops.object.shade_auto_smooth(use_auto_smooth=True, angle=math.radians(angle_deg))
    added = next((m for m in ob.modifiers if m.name not in before), None)
    if added is not None:
        added.name = mod_name
        return added
    raise RuntimeError(f"{ob.name}: failed to attach Smooth by Angle modifier cleanly")


def _resolve_cutters(cutter_names) -> list[bpy.types.Object]:
    cutters: list[bpy.types.Object] = []
    for name in cutter_names or []:
        if name not in bpy.data.objects:
            raise KeyError(f"cutter object not found: {name}")
        c = bpy.data.objects[name]
        if c.type != "MESH":
            raise TypeError(f"cutter {name!r} must be MESH, got {c.type}")
        cutters.append(c)
    return cutters


def _resolve_guide(guide_name: str | None) -> bpy.types.Object | None:
    if not guide_name:
        return None
    if guide_name not in bpy.data.objects:
        raise KeyError(f"guide object not found: {guide_name}")
    g = bpy.data.objects[guide_name]
    if g.type != "MESH":
        raise TypeError(f"guide object {guide_name!r} must be MESH, got {g.type}")
    return g


def _prepare_guide(g: bpy.types.Object, angle_deg: float) -> None:
    # If the uncut guide is a raw flat-shaded primitive with no normal modifiers, give it Smooth by Angle
    # so curved walls interpolate smoothly while flat caps stay crisp.
    has_nrm_mod = any(
        m.type in {"WEIGHTED_NORMAL", "DATA_TRANSFER", "NORMAL_EDIT"}
        or (m.type == "NODES" and m.node_group is not None and "Smooth" in m.node_group.name)
        for m in g.modifiers
    )
    if not g.data.has_custom_normals and not has_nrm_mod and _needs_smooth_prep(g.data):
        _ensure_smooth_base(g)
        _add_smooth_by_angle(g, f"{PREFIX}GuideSmooth", max(angle_deg, 45.0))


def run(
    objects=None,
    preset: str = "midpoly",
    width: float | None = None,
    segments: int | None = None,
    angle: float = 30.0,
    limit_method: str = "AUTO",
    weld: float = 0.0,
    guide: str | None = None,
    guide_dist: float | None = None,
    cutters=None,
    solver: str = "EXACT",
    operation: str = "DIFFERENCE",
    triangulate: bool = False,
    apply: bool = False,
    apply_all: bool = False,
    guide_vgroup: str | None = None,
) -> dict:
    """Attach (and optionally apply) a hard-surface modifier stack to target meshes."""
    if preset == "render":  # alias for highpoly bake stack
        preset = "highpoly"
    if preset not in ("lowpoly", "fwn", "midpoly", "subd", "highpoly"):
        raise ValueError(f"unknown preset {preset!r}: expected lowpoly, fwn, midpoly, subd, or highpoly")
    limit_method_up = (limit_method or "AUTO").upper()
    if limit_method_up not in ("AUTO", "ANGLE", "WEIGHT"):
        raise ValueError(f"unknown limit_method {limit_method!r}: expected AUTO, ANGLE, or WEIGHT")
    if weld < 0:
        raise ValueError(f"--weld must be >= 0, got {weld}")

    obs = bx.objects(objects, types=("MESH",))
    cut_obs = _resolve_cutters(cutters)
    guide_ob = _resolve_guide(guide)
    if cut_obs:
        for prop, value in (("operation", operation), ("solver", solver)):
            choices = bx.enum_ids(bpy.types.BooleanModifier, prop)
            if value not in choices:
                raise ValueError(f"unknown Boolean {prop} {value!r}; choose from {choices}")
    skip_set = set(cut_obs) | ({guide_ob} if guide_ob is not None else set())
    targets = [ob for ob in obs if ob not in skip_set]
    if guide_vgroup is not None:
        if guide_ob is None:
            raise ValueError("--guide-vgroup requires --guide")
        missing = [ob.name for ob in targets if ob.vertex_groups.get(guide_vgroup) is None]
        if missing:
            raise ValueError(f"guide vertex group {guide_vgroup!r} missing on targets: {missing}")
    if not targets:
        return {"ok": True, "preset": preset, "objects": {}}

    # Preflight upstream constructive modifiers BEFORE mutating any object when --apply is requested.
    if apply and not apply_all:
        for ob in targets:
            if ob.data.shape_keys:
                continue
            upstream = [
                m.name for m in ob.modifiers
                if not m.name.startswith(PREFIX) and m.type not in DEFORM_MOD_TYPES
            ]
            if upstream:
                raise ValueError(
                    f"{ob.name}: unapplied upstream modifier(s) {upstream} sit above {PREFIX}* stack; "
                    "apply them first or pass --apply-all"
                )

    bx.object_mode()
    for helper in skip_set:
        helper.display_type = "WIRE"
        helper.hide_render = True
        helper.visible_shadow = False
    if guide_ob is not None:
        _prepare_guide(guide_ob, angle)
    if preset != "lowpoly":
        for cutter in cut_obs:
            _ensure_smooth_base(cutter)  # Boolean cut faces inherit shading from the operand.
    report: dict = {}

    for ob in targets:
        for mod in [m for m in ob.modifiers if m.name.startswith(PREFIX)]:
            ob.modifiers.remove(mod)

        _ensure_smooth_base(ob)
        needs_bounds = (width is None and preset != "lowpoly") or (guide_ob is not None and guide_dist is None)
        if needs_bounds:
            bpy.context.view_layer.update()

        for cutter in cut_obs:
            bmod = ob.modifiers.new(f"{PREFIX}Bool_{cutter.name}", "BOOLEAN")
            bmod.object = cutter
            bmod.operation = operation
            bx.set_enum(bmod, "solver", solver)

        if weld > 0.0:
            wmod = ob.modifiers.new(f"{PREFIX}Weld", "WELD")
            wmod.merge_threshold = float(weld)

        if needs_bounds:
            max_dim = max(max(ob.dimensions), 1e-4)
            max_scale = max((abs(v) for v in ob.scale), default=1.0)
        bevel_w = 0.0
        eff_limit = None

        if preset == "lowpoly":
            _add_smooth_by_angle(ob, f"{PREFIX}SmoothByAngle", angle)
        else:
            bevel_w = width if width is not None else (max_dim * 0.01 / max(max_scale, 1e-6))
            eff_limit = (
                ("WEIGHT" if any(_has_bevel_weights(m.data) for m in (ob, *cut_obs)) else "ANGLE")
                if limit_method_up == "AUTO"
                else limit_method_up
            )

            bevel = ob.modifiers.new(f"{PREFIX}Bevel", "BEVEL")
            bevel.width = bevel_w
            bevel.limit_method = eff_limit
            if eff_limit == "ANGLE":
                bevel.angle_limit = math.radians(angle)
            bevel.use_clamp_overlap = True
            bevel.miter_outer = "MITER_ARC"

            if preset == "subd":
                # True Catmull-Clark holding loops: 2 segments + superellipse profile 1.0 preserves sharp corner bounds.
                bevel.segments = segments or 2
                bevel.profile = 1.0
                sub = ob.modifiers.new(f"{PREFIX}Subd", "SUBSURF")
                sub.levels = 2
                sub.render_levels = 2
            else:
                default_segs = {"fwn": 1, "midpoly": 2, "highpoly": 4}[preset]
                bevel.segments = segments or default_segs
                bevel.profile = 0.5
                bevel.harden_normals = False
                bevel.face_strength_mode = "FSTR_AFFECTED"
                wn = ob.modifiers.new(f"{PREFIX}WeightedNormal", "WEIGHTED_NORMAL")
                wn.mode = "FACE_AREA"
                wn.weight = 50
                wn.keep_sharp = True
                wn.use_face_influence = True

        if guide_ob is not None:
            dt = ob.modifiers.new(f"{PREFIX}GuideNormals", "DATA_TRANSFER")
            dt.object = guide_ob
            if guide_vgroup is not None:
                dt.vertex_group = guide_vgroup
            dt.use_object_transform = True
            dt.use_loop_data = True
            dt.data_types_loops = {"CUSTOM_NORMAL"}
            dt.loop_mapping = "POLYINTERP_LNORPROJ"
            dt.use_max_distance = True
            dt.max_distance = (
                float(guide_dist)
                if guide_dist is not None
                else max(bevel_w * 0.75, (max_dim / max(max_scale, 1e-6)) * 0.005, 0.002)
            )

        if triangulate:
            tri = ob.modifiers.new(f"{PREFIX}Triangulate", "TRIANGULATE")
            tri.keep_custom_normals = True
            tri.quad_method = "FIXED"
            tri.ngon_method = "BEAUTY"

        tris_base = bx.mesh_tris(ob, evaluated=False)
        applied: list[str] = []
        if apply and ob.data.shape_keys:
            applied.append("SKIPPED: mesh has shape keys (stack kept live)")
        elif apply:
            if apply_all:
                to_apply = [m.name for m in ob.modifiers if m.type not in DEFORM_MOD_TYPES]
            else:
                to_apply = [m.name for m in ob.modifiers if m.name.startswith(PREFIX)]
            applied = bx.apply_modifiers(ob, names=to_apply, single_user=True)
            bpy.context.view_layer.update()

        tris_final = bx.mesh_tris(ob, evaluated=True)

        entry = {
            "bevel_width": round(bevel_w, 5),
            "tris_base": tris_base,
            "tris_final": tris_final,
            "stack": [m.name for m in ob.modifiers],
            "applied": applied,
        }
        if eff_limit is not None:
            entry["limit_method"] = eff_limit
        if guide_ob is not None:
            entry["guide"] = guide_ob.name
            if guide_vgroup is not None:
                entry["guide_vgroup"] = guide_vgroup
        report[ob.name] = entry

    return {"ok": True, "preset": preset, "objects": report}


if __name__ == "__main__":
    p = bx.add_common(bx.parser(__doc__))
    p.add_argument("--preset", default="midpoly", choices=["lowpoly", "fwn", "midpoly", "subd", "highpoly", "render"])
    p.add_argument("--width", type=float, default=None, help="bevel width in meters (default: 1%% max dim; ignored for lowpoly)")
    p.add_argument("--segments", type=int, default=None, help="override bevel segment count")
    p.add_argument("--angle", type=float, default=30.0, help="bevel/smoothing angle threshold in degrees")
    p.add_argument("--limit-method", default="AUTO", choices=["AUTO", "ANGLE", "WEIGHT"],
                   help="bevel edge selection: AUTO uses WEIGHT if bevel_weight_edge > 0 exists, else ANGLE")
    p.add_argument("--weld", type=float, default=0.0, help="pre-bevel Weld merge distance in meters (0=off)")
    p.add_argument("--guide", default=None, help="uncut curved guide mesh for post-bevel CUSTOM_NORMAL Data Transfer")
    p.add_argument("--guide-vgroup", default=None, help="target vertex group restricting --guide normal transfer (default: entire target)")
    p.add_argument("--guide-dist", type=float, default=None, help="max distance (m) for --guide normal transfer")
    p.add_argument("--cutters", nargs="*", default=None, help="boolean cutter object names")
    p.add_argument("--solver", default="EXACT", choices=["EXACT", "MANIFOLD", "FLOAT"])
    p.add_argument("--operation", default="DIFFERENCE", choices=["DIFFERENCE", "UNION", "INTERSECT"])
    p.add_argument("--triangulate", action="store_true", help="append deterministic FIXED Triangulate keeping custom normals")
    p.add_argument("--apply", action="store_true", help="apply generated HS_ modifiers")
    p.add_argument("--apply-all", action="store_true", help="when --apply is set, also apply upstream non-deform modifiers above HS_")
    bx.cli(run, p)
