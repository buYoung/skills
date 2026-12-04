"""Render a multi-angle visual inspection contact sheet for game-asset QA.

Uses BLENDER_WORKBENCH when a GPU/EGL/Metal context is available, and safely detects missing
headless GPU contexts via a lightweight probe so background runs never segfault:
  --engine auto      (default) Workbench when GPU/EGL/Metal is ready, else Cycles CPU fallback
  --engine workbench Workbench only; returns ok=False if no GPU/EGL/Metal context exists
  --engine cycles    Force deterministic Cycles CPU clay/wire/material render (works anywhere headless)

Modes: solid (neutral clay), random (distinct color per object), wire (wireframe overlay),
material (source material colors/textures under Khronos PBR Neutral). Never mutates source material
slots or face indices, strips verified NPR outline shells in solid/random/wire modes so inner
geometry is visible, and splices backface transparency into Cycles material renders so backface-culled
outline hulls render crisp silhouettes instead of opaque black blobs.
Cardinal views (front/back/right/left/top/bottom) and isometric (X=54.736 deg, Z=45 deg) use
orthographic framing fitted to bounds; three_quarter and three_quarter_back use perspective framing.

Usage:
  blender -b asset.blend -P review_shots.py -- [--objects A B] [--out review.png]
      [--views front right top three_quarter three_quarter_back isometric]
      [--mode solid|random|wire|material] [--res 512] [--engine auto|workbench|cycles]
      [--samples 8] [--frame N] [--spread 0.0]
  MCP: import review_shots; print(review_shots.run(out="review.png", mode="solid"))
"""
from __future__ import annotations

import colorsys
import math
import os
import re
import subprocess
import sys
import tempfile

import bmesh
import bpy
import numpy as np
from mathutils import Euler, Vector

sys.dont_write_bytecode = True  # before the first local import on a raw Blender -P invocation
sys.path.insert(0, os.path.dirname(__file__))
import _bpyx as bx  # noqa: E402

_SKIP_DEFAULT_OBS_RE = re.compile(
    r"^(?:UCX|UBX|USP|UCP|PREVIEW|WGT)[_-]|_COL(?:_\d+)?$|_(?:high|cage|guide)(?:\.\d+)?$",
    re.IGNORECASE,
)

DIRS = {
    "front": (0.0, -1.0, 0.0),
    "back": (0.0, 1.0, 0.0),
    "right": (1.0, 0.0, 0.0),
    "left": (-1.0, 0.0, 0.0),
    "top": (0.0, 0.0, 1.0),
    "bottom": (0.0, 0.0, -1.0),
    "three_quarter": (1.0, -1.0, 0.6),
    "three_quarter_back": (-1.0, 1.0, 0.6),
    "isometric": (1.0, -1.0, 1.0),  # True Blender isometric: X=54.736 deg, Y=0, Z=45 deg
}

ORTHO_VIEWS = {"front", "back", "right", "left", "top", "bottom", "isometric"}

_HEADLESS_GPU_CACHE: bool | None = None


def probe_headless_gpu() -> bool:
    """Safely check whether Blender can initialize a GPU/EGL/Metal context in background mode."""
    global _HEADLESS_GPU_CACHE
    if not bpy.app.background:
        return True
    if _HEADLESS_GPU_CACHE is not None:
        return _HEADLESS_GPU_CACHE
    try:
        proc = subprocess.run(
            [
                bpy.app.binary_path,
                "-b",
                "--factory-startup",
                "--python-expr",
                "import gpu; gpu.init(); print('GPU_CONTEXT_OK')",
            ],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        _HEADLESS_GPU_CACHE = proc.returncode == 0 and "GPU_CONTEXT_OK" in proc.stdout
    except (OSError, subprocess.SubprocessError):
        _HEADLESS_GPU_CACHE = False
    return _HEADLESS_GPU_CACHE


def _world_corners(obs: list[bpy.types.Object]) -> list[Vector]:
    bpy.context.view_layer.update()
    pts = [o.matrix_world @ Vector(c) for o in obs for c in o.bound_box]
    return pts or [Vector((0.0, 0.0, 0.0))]


def _bounds(pts: list[Vector]) -> tuple[Vector, float]:
    lo = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
    hi = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
    return (lo + hi) * 0.5, max((hi - lo).length * 0.5, 1e-3)


def _view_rotation(view, direction: Vector) -> Euler:
    if view == "top":
        return Euler((0.0, 0.0, 0.0), "XYZ")
    if view == "bottom":
        return Euler((math.pi, 0.0, 0.0), "XYZ")
    return (-direction).to_track_quat("-Z", "Y").to_euler()


def _clay_material(name: str, rgba: tuple[float, float, float, float]) -> bpy.types.Material:
    mat = bpy.data.materials.new(name)
    bsdf = bx.node(mat.node_tree, "BSDF_PRINCIPLED")
    bsdf.inputs["Base Color"].default_value = rgba
    bsdf.inputs["Roughness"].default_value = 0.65
    return mat


def _is_tagged_outline_material(mat: bpy.types.Material | None) -> bool:
    return mat is not None and mat.get("npr_outline_hull") is True


def _is_verified_outline_solidify(ob: bpy.types.Object, md) -> bool:
    if md.type != "SOLIDIFY" or not md.use_flip_normals:
        return False
    off = int(getattr(md, "material_offset", 0))
    if off == 0:
        return False
    if ob.get("npr_outline_owner") == "toon_setup":
        return True
    n_slots = max(len(ob.material_slots), len(ob.data.materials))
    if n_slots <= 0:
        return False
    idx = min(max(off, 0), n_slots - 1)
    mat = (
        ob.material_slots[idx].material
        if idx < len(ob.material_slots) and ob.material_slots[idx].material is not None
        else (ob.data.materials[idx] if idx < len(ob.data.materials) else None)
    )
    return _is_tagged_outline_material(mat)


def _strip_outline_from_mesh(me: bpy.types.Mesh) -> None:
    attr = me.attributes.get("NPR_OutlineFace")
    if attr is None or attr.domain != "FACE" or len(attr.data) != len(me.polygons):
        return
    flags = [False] * len(me.polygons)
    if attr.data_type == "BOOLEAN":
        attr.data.foreach_get("value", flags)
        flags = [bool(v) for v in flags]
    elif attr.data_type in ("INT", "INT8", "FLOAT"):
        raw = [0] * len(me.polygons)
        attr.data.foreach_get("value", raw)
        flags = [bool(v) for v in raw]
    else:
        return
    if not any(flags):
        return
    bm = bmesh.new()
    try:
        bm.from_mesh(me)
        bm.faces.ensure_lookup_table()
        drop = [
            f for f in bm.faces
            if f.index < len(flags)
            and flags[f.index]
            and 0 <= f.material_index < len(me.materials)
            and _is_tagged_outline_material(me.materials[f.material_index])
        ]
        if not drop:
            return
        bmesh.ops.delete(bm, geom=drop, context="FACES")
        loose = [v for v in bm.verts if not v.link_faces]
        if loose:
            bmesh.ops.delete(bm, geom=loose, context="VERTS")
        bm.to_mesh(me)
        me.update()
    finally:
        bm.free()


def _adaptive_wire_thickness(ob: bpy.types.Object, radius: float, res: int) -> float:
    """Compute screen-adaptive wireframe thickness bounded by local edge length so dense meshes stay crisp."""
    px_world = (2.2 * radius) / max(int(res), 256)
    target = max(min(px_world * 0.65, radius * 0.004), 5e-5)
    if ob.type != "MESH" or not ob.data.edges:
        return target
    me = ob.data
    n_edges = len(me.edges)
    step = max(1, n_edges // 500)
    max_scl = max((abs(s) for s in ob.matrix_world.to_scale()), default=1.0) or 1.0
    verts = me.vertices
    lengths = [
        (verts[e.vertices[0]].co - verts[e.vertices[1]].co).length * max_scl
        for e in list(me.edges)[::step]
    ]
    pos_lengths = [ln for ln in lengths if ln > 1e-6]
    if pos_lengths:
        med_edge = float(np.median(pos_lengths))
        target = min(target, max(med_edge * 0.22, 5e-5))
    return target


def _make_cycles_backface_transparent(
    mat: bpy.types.Material,
    cache: dict[int, bpy.types.Material],
    temp_mats: list[bpy.types.Material],
) -> bpy.types.Material:
    """Clone a backface-culled material and splice Geometry.Backfacing -> Transparent BSDF for Cycles."""
    ptr = mat.as_pointer()
    if ptr in cache:
        return cache[ptr]
    cmat = mat.copy()
    cmat.name = f"QA_BF_{mat.name}"
    temp_mats.append(cmat)
    cache[ptr] = cmat

    nt = cmat.node_tree
    if nt is None:
        return cmat
    out_nodes = [n for n in nt.nodes if n.type == "OUTPUT_MATERIAL" and n.inputs["Surface"].is_linked]
    if not out_nodes:
        return cmat

    geom = nt.nodes.new("ShaderNodeNewGeometry")
    transp = nt.nodes.new("ShaderNodeBsdfTransparent")
    transp.inputs["Color"].default_value = (1.0, 1.0, 1.0, 1.0)
    fac_sock = geom.outputs["Backfacing"]
    if _is_tagged_outline_material(mat):
        # Outline hulls should never cast opaque direct-light shadows onto the enclosed asset in Cycles.
        lp = nt.nodes.new("ShaderNodeLightPath")
        mx = nt.nodes.new("ShaderNodeMath")
        mx.operation = "MAXIMUM"
        nt.links.new(geom.outputs["Backfacing"], mx.inputs[0])
        nt.links.new(lp.outputs["Is Shadow Ray"], mx.inputs[1])
        fac_sock = mx.outputs[0]

    for out_n in out_nodes:
        orig_src = out_n.inputs["Surface"].links[0].from_socket
        mix = nt.nodes.new("ShaderNodeMixShader")
        nt.links.new(fac_sock, mix.inputs[0])
        nt.links.new(orig_src, mix.inputs[1])
        nt.links.new(transp.outputs["BSDF"], mix.inputs[2])
        nt.links.new(mix.outputs["Shader"], out_n.inputs["Surface"])
    return cmat


def _clone_for_override(
    src: bpy.types.Object,
    sc: bpy.types.Scene,
    mat: bpy.types.Material | None = None,
    color=None,
    wire_thickness: float | None = None,
    strip_outline: bool = False,
    mat_remap: dict[int, bpy.types.Material] | None = None,
) -> bpy.types.Object:
    """Create an isolated temporary render copy without mutating source object or mesh data."""
    dup = src.copy()
    if src.type == "MESH":
        dup.data = src.data.copy()
        if strip_outline:
            for m_name in [m.name for m in dup.modifiers if _is_verified_outline_solidify(src, m)]:
                dup.modifiers.remove(dup.modifiers[m_name])
            _strip_outline_from_mesh(dup.data)
        if mat is not None:
            for slot in dup.material_slots:
                slot.link = "DATA"
            dup.data.materials.clear()
            dup.data.materials.append(mat)
        elif mat_remap:
            for i, m in enumerate(dup.data.materials):
                if m is not None and m.as_pointer() in mat_remap:
                    dup.data.materials[i] = mat_remap[m.as_pointer()]
            for slot in dup.material_slots:
                if slot.link == "OBJECT" and slot.material is not None and slot.material.as_pointer() in mat_remap:
                    slot.material = mat_remap[slot.material.as_pointer()]
        if wire_thickness is not None:
            wf = dup.modifiers.new("QA_Wire", "WIREFRAME")
            wf.thickness = wire_thickness
            wf.use_even_offset = False
    if color is not None:
        dup.color = color
    dup.hide_viewport = False
    dup.hide_render = False
    sc.collection.objects.link(dup)
    dup.hide_set(False)
    return dup


def _tile_contact_sheet(paths: list[str], out: str, res: int) -> tuple[int, int]:
    imgs = []
    for path in paths:
        im = bpy.data.images.load(path, check_existing=False)
        try:
            buf = np.empty(res * res * 4, dtype=np.float32)
            im.pixels.foreach_get(buf)
            imgs.append(buf.reshape(res, res, 4))
        finally:
            bpy.data.images.remove(im)

    n = len(imgs)
    cols = n if n <= 3 else (2 if n == 4 else 3)
    rows = math.ceil(n / cols)
    sheet = np.empty((rows * res, cols * res, 4), dtype=np.float32)
    sheet[:] = imgs[0][0, 0]
    for i, arr in enumerate(imgs):
        rr, cc = rows - 1 - i // cols, i % cols
        sheet[rr * res:(rr + 1) * res, cc * res:(cc + 1) * res] = arr

    im = bpy.data.images.new("QA_Sheet", cols * res, rows * res, alpha=True)
    try:
        im.pixels.foreach_set(sheet.ravel())
        im.filepath_raw = out
        im.file_format = "PNG"
        im.save()
    finally:
        bpy.data.images.remove(im)
    return cols, rows


def run(
    objects=None,
    out="",
    views=None,
    mode="solid",
    res=512,
    engine="auto",
    samples=8,
    frame: int | None = None,
    spread: float = 0.0,
):
    bx.object_mode()
    if mode not in ("solid", "random", "wire", "material"):
        raise ValueError(f"invalid mode {mode!r}")
    if engine not in ("auto", "workbench", "cycles"):
        raise ValueError(f"invalid engine {engine!r}")
    if int(res) <= 0:
        raise ValueError(f"--res must be positive, got {res}")
    spread = float(spread)

    raw_obs = bx.objects(objects, types=("MESH", "CURVE", "FONT", "SURFACE", "CURVES"))
    if objects is None:
        def _keep_default(o: bpy.types.Object) -> bool:
            return (
                o.type != "CURVES"
                and not bool(o.get("generated_collider"))
                and not bool(o.get("is_preview_helper"))
                and not _SKIP_DEFAULT_OBS_RE.search(o.name)
            )

        filtered = [o for o in raw_obs if _keep_default(o)]
        if not filtered:
            filtered = [
                o for o in bpy.context.scene.objects
                if o is not None
                and o.type in ("MESH", "CURVE", "FONT", "SURFACE")
                and o.visible_get()
                and _keep_default(o)
            ]
        obs = filtered or raw_obs
    else:
        obs = raw_obs
    if not obs:
        raise ValueError("no renderable objects found")

    views = list(views) if views else ["front", "right", "top", "three_quarter"]
    for v in views:
        if isinstance(v, str) and v not in DIRS:
            raise ValueError(f"unknown view {v!r}; choose from {list(DIRS)}")

    gpu_ok = probe_headless_gpu()
    if engine == "workbench" and not gpu_ok:
        return {
            "ok": False,
            "gpu_available": False,
            "engine": "BLENDER_WORKBENCH",
            "error": (
                "BLENDER_WORKBENCH requires a GPU/EGL/Metal context, which is unavailable in this "
                "headless environment. Re-run with --engine auto or --engine cycles for CPU fallback."
            ),
        }

    use_workbench = (engine == "workbench") or (engine == "auto" and gpu_ok)
    sc = bpy.context.scene
    if out:
        out_path = os.path.abspath(bpy.path.abspath(out))
    else:
        base_dir = os.path.dirname(bpy.data.filepath) if bpy.data.filepath else tempfile.gettempdir()
        out_path = os.path.join(base_dir, "review_sheet.png")
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)

    r, sh = sc.render, sc.display.shading
    saved = {
        "engine": r.engine,
        "rx": r.resolution_x,
        "ry": r.resolution_y,
        "pct": r.resolution_percentage,
        "fp": r.filepath,
        "cam": sc.camera,
        "transp": r.film_transparent,
        "media_type": r.image_settings.media_type,
        "file_format": r.image_settings.file_format,
        "light": sh.light,
        "color": sh.color_type,
        "cavity": sh.show_cavity,
        "outline": sh.show_object_outline,
        "backface": sh.show_backface_culling,
        "samples": sc.cycles.samples,
        "persistent": r.use_persistent_data,
        "device": sc.cycles.device,
        "max_bounces": sc.cycles.max_bounces,
        "transp_bounces": sc.cycles.transparent_max_bounces,
        "world": sc.world,
        "view_transform": sc.view_settings.view_transform,
        "look": sc.view_settings.look,
    }
    saved_frame = sc.frame_current
    hidden = {o: (o.hide_render, o.hide_viewport, o.hide_get()) for o in sc.objects}
    temp_obs: list[bpy.types.Object] = []
    temp_mats: list[bpy.types.Material] = []
    temp_world = None

    try:
        if frame is not None:
            sc.frame_set(int(frame))
        # Temporarily unhide explicitly requested objects (e.g. hidden LOD1+) so bounds and material renders evaluate.
        for o in obs:
            o.hide_viewport = False
            o.hide_set(False)
        bpy.context.view_layer.update()

        spread_offsets = {
            o.as_pointer(): Vector((idx * spread, 0.0, 0.0))
            for idx, o in enumerate(obs)
        }
        corners = [
            (o.matrix_world @ Vector(c)) + spread_offsets[o.as_pointer()]
            for o in obs
            for c in o.bound_box
        ] or [Vector((0.0, 0.0, 0.0))]
        center, radius = _bounds(corners)

        if mode == "material":
            try:
                sc.view_settings.look = "None"
            except (TypeError, ValueError):
                pass
            try:
                sc.view_settings.view_transform = "Khronos PBR Neutral"
            except (TypeError, ValueError):
                pass

        # Collect backface-culled materials when Cycles renders `material` mode so hulls don't turn black.
        bf_cache: dict[int, bpy.types.Material] = {}
        if not use_workbench and mode == "material":
            for o in obs:
                for slot in o.material_slots:
                    if slot.material is not None and slot.material.use_backface_culling:
                        _make_cycles_backface_transparent(slot.material, bf_cache, temp_mats)
                if o.type == "MESH":
                    for m in o.data.materials:
                        if m is not None and m.use_backface_culling:
                            _make_cycles_backface_transparent(m, bf_cache, temp_mats)

        # Render isolated temporary copies whenever stripping outlines, overriding clay/wire, spreading LODs, or splicing Cycles backfaces.
        use_temp_copies = (mode in ("solid", "random", "wire")) or bool(bf_cache) or (abs(spread) > 1e-6)
        for o in sc.objects:
            o.hide_render = True if use_temp_copies else (o not in obs)

        r.resolution_x = r.resolution_y = int(res)
        r.resolution_percentage = 100
        r.film_transparent = False
        r.image_settings.media_type = "IMAGE"
        r.image_settings.file_format = "PNG"

        def _apply_spread(dup_ob: bpy.types.Object, src_ob: bpy.types.Object) -> bpy.types.Object:
            off = spread_offsets.get(src_ob.as_pointer())
            if off is not None and off.length > 1e-6:
                dup_ob.matrix_world = dup_ob.matrix_world.copy()
                dup_ob.matrix_world.translation += off
            return dup_ob

        if use_workbench:
            r.engine = "BLENDER_WORKBENCH"
            sh.light = "STUDIO"
            sh.show_backface_culling = True
            sh.show_cavity = mode in ("solid", "wire")
            sh.show_object_outline = True
            sh.color_type = {"random": "RANDOM", "material": "MATERIAL", "wire": "OBJECT"}.get(mode, "SINGLE")
            if mode in ("solid", "random"):
                for o in obs:
                    temp_obs.append(_apply_spread(_clone_for_override(o, sc, strip_outline=True), o))
            elif mode == "wire":
                for o in obs:
                    temp_obs.append(_apply_spread(_clone_for_override(o, sc, color=(0.8, 0.8, 0.8, 1.0), strip_outline=True), o))
                    if o.type == "MESH":
                        wt = _adaptive_wire_thickness(o, radius, int(res))
                        temp_obs.append(
                            _apply_spread(
                                _clone_for_override(
                                    o, sc, color=(0.0, 0.0, 0.0, 1.0), wire_thickness=wt, strip_outline=True
                                ),
                                o,
                            )
                        )
            elif mode == "material" and abs(spread) > 1e-6:
                for o in obs:
                    temp_obs.append(_apply_spread(_clone_for_override(o, sc), o))
        else:
            r.engine = "CYCLES"
            if len(views) > 1:
                r.use_persistent_data = True
            sc.cycles.device = "CPU"
            sc.cycles.samples = max(1, int(samples))
            sc.cycles.max_bounces = 2
            sc.cycles.transparent_max_bounces = max(sc.cycles.transparent_max_bounces, 8)
            temp_world = bpy.data.worlds.new("QA_ReviewWorld")
            bg = bx.node(temp_world.node_tree, "BACKGROUND")
            if bg is not None:
                bg.inputs["Color"].default_value = (0.18, 0.18, 0.2, 1.0)
                bg.inputs["Strength"].default_value = 0.9
            sc.world = temp_world

            for lname, lenergy, ldir in (
                ("QA_Key", 3.0, Vector((1.2, -1.0, 1.4))),
                ("QA_Rim", 1.2, Vector((-1.1, 1.2, 0.8))),
            ):
                ldata = bpy.data.lights.new(lname, type="SUN")
                ldata.energy = lenergy
                lob = bpy.data.objects.new(lname, ldata)
                lob.rotation_euler = (-ldir.normalized()).to_track_quat("-Z", "Y").to_euler()
                sc.collection.objects.link(lob)
                temp_obs.append(lob)

            if mode in ("solid", "wire"):
                clay = _clay_material("QA_Clay", (0.65, 0.65, 0.68, 1.0))
                temp_mats.append(clay)
                wire_mat = _clay_material("QA_WireMat", (0.04, 0.04, 0.05, 1.0)) if mode == "wire" else None
                if wire_mat is not None:
                    temp_mats.append(wire_mat)
                for o in obs:
                    temp_obs.append(_apply_spread(_clone_for_override(o, sc, mat=clay, strip_outline=True), o))
                    if mode == "wire" and o.type == "MESH":
                        wt = _adaptive_wire_thickness(o, radius, int(res))
                        temp_obs.append(
                            _apply_spread(
                                _clone_for_override(o, sc, mat=wire_mat, wire_thickness=wt, strip_outline=True),
                                o,
                            )
                        )
            elif mode == "random":
                for idx, o in enumerate(obs):
                    hue = (idx * 0.61803398875) % 1.0
                    rgb = colorsys.hsv_to_rgb(hue, 0.55, 0.78)
                    mat = _clay_material(f"QA_Rand_{idx}", (*rgb, 1.0))
                    temp_mats.append(mat)
                    temp_obs.append(_apply_spread(_clone_for_override(o, sc, mat=mat, strip_outline=True), o))
            elif mode == "material" and (bf_cache or abs(spread) > 1e-6):
                for o in obs:
                    temp_obs.append(_apply_spread(_clone_for_override(o, sc, mat_remap=bf_cache or None), o))

        cam_data = bpy.data.cameras.new("QA_Cam")
        cam_data.lens = 50.0
        cam = bpy.data.objects.new("QA_Cam", cam_data)
        sc.collection.objects.link(cam)
        temp_obs.append(cam)
        sc.camera = cam

        fov = 2.0 * math.atan(cam_data.sensor_width / (2.0 * cam_data.lens))
        persp_dist = radius / math.sin(fov / 2.0) * 1.08
        ortho_dist = max(radius * 4.0, 2.0)

        paths: list[str] = []
        projections: dict[str, str] = {}
        stem = os.path.splitext(out_path)[0]
        for v in views:
            d = Vector(DIRS[v] if isinstance(v, str) else v).normalized()
            rot = _view_rotation(v, d)
            v_name = v if isinstance(v, str) else "custom"
            is_ortho = isinstance(v, str) and v in ORTHO_VIEWS

            if is_ortho:
                cam_data.type = "ORTHO"
                rot_mat = rot.to_matrix()
                right_ax = rot_mat @ Vector((1.0, 0.0, 0.0))
                up_ax = rot_mat @ Vector((0.0, 1.0, 0.0))
                xs = [(p - center).dot(right_ax) for p in corners]
                ys = [(p - center).dot(up_ax) for p in corners]
                span = max(max(xs) - min(xs), max(ys) - min(ys), 1e-3)
                cam_data.ortho_scale = span * 1.15
                cam.location = center + d * ortho_dist
                cam_data.clip_start = 1e-3
                cam_data.clip_end = max(ortho_dist * 3.0, 100.0)
                projections[v_name] = "ORTHO"
            else:
                cam_data.type = "PERSP"
                cam.location = center + d * persp_dist
                cam_data.clip_start = max(persp_dist / 1000.0, 1e-4)
                cam_data.clip_end = max(persp_dist * 4.0, 100.0)
                projections[v_name] = "PERSP"

            cam.rotation_euler = rot
            img_path = f"{stem}_{v_name}.png"
            r.filepath = img_path
            bpy.ops.render.render(write_still=True)
            paths.append(img_path)

        cols, rows = _tile_contact_sheet(paths, out_path, int(res))
        active_view_transform = sc.view_settings.view_transform
    finally:
        for o in temp_obs:
            data = o.data
            otype = o.type
            if o.name in bpy.data.objects:
                bpy.data.objects.remove(o, do_unlink=True)
            if data is not None and data.users == 0:
                if otype == "CAMERA":
                    bpy.data.cameras.remove(data)
                elif otype == "LIGHT":
                    bpy.data.lights.remove(data)
                elif otype == "MESH":
                    bpy.data.meshes.remove(data)
        for m in temp_mats:
            if m.users == 0:
                bpy.data.materials.remove(m)
        for o, (hr, hv, hg) in hidden.items():
            if o.name in bpy.data.objects:
                o.hide_render = hr
                o.hide_viewport = hv
                o.hide_set(hg)
        if sc.frame_current != saved_frame:
            sc.frame_set(saved_frame)
        sc.world = saved["world"]
        if temp_world is not None and temp_world.users == 0:
            bpy.data.worlds.remove(temp_world)
        r.use_persistent_data = saved["persistent"]
        r.engine = saved["engine"]
        r.resolution_x, r.resolution_y = saved["rx"], saved["ry"]
        r.resolution_percentage = saved["pct"]
        r.filepath = saved["fp"]
        sc.camera = saved["cam"]
        r.film_transparent = saved["transp"]
        r.image_settings.media_type = saved["media_type"]
        r.image_settings.file_format = saved["file_format"]
        sh.light, sh.color_type = saved["light"], saved["color"]
        sh.show_cavity, sh.show_object_outline = saved["cavity"], saved["outline"]
        sh.show_backface_culling = saved["backface"]
        sc.cycles.samples, sc.cycles.device = saved["samples"], saved["device"]
        sc.cycles.max_bounces = saved["max_bounces"]
        sc.cycles.transparent_max_bounces = saved["transp_bounces"]
        try:
            sc.view_settings.view_transform = saved["view_transform"]
        except (TypeError, ValueError):
            pass
        try:
            sc.view_settings.look = saved["look"]
        except (TypeError, ValueError):
            pass

    res_dict = {
        "ok": True,
        "sheet": out_path,
        "views": paths,
        "layout": f"{cols}x{rows}",
        "order": views,
        "projections": projections,
        "mode": mode,
        "view_transform": active_view_transform,
        "engine": "BLENDER_WORKBENCH" if use_workbench else "CYCLES_CPU",
        "gpu_available": gpu_ok,
    }
    if not use_workbench and engine == "auto":
        res_dict["note"] = (
            "Headless GPU/EGL/Metal context unavailable; used Cycles CPU fallback "
            "(BLENDER_WORKBENCH requires GPU/EGL/Metal)."
        )
    return res_dict


if __name__ == "__main__":
    p = bx.add_common(bx.parser(__doc__), save=False)
    p.add_argument("--out", default="", help="output contact-sheet PNG path (e.g. review.png)")
    p.add_argument("--views", nargs="*", default=None, choices=list(DIRS), help="camera angles to render")
    p.add_argument("--mode", default="solid", choices=("solid", "random", "wire", "material"))
    p.add_argument("--res", type=int, default=512, help="per-view tile resolution (px)")
    p.add_argument("--engine", default="auto", choices=("auto", "workbench", "cycles"))
    p.add_argument("--samples", type=int, default=8, help="Cycles CPU sample count when Cycles is active")
    p.add_argument("--frame", type=int, default=None, help="timeline frame to evaluate during capture")
    p.add_argument("--spread", type=float, default=0.0, help="X-axis spacing (m) to line up multiple objects/LODs side by side")
    bx.cli(run, p)
