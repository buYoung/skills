"""Bake PBR texture maps with Cycles: high-to-low or procedural self-bake + ORM packing (Blender 5.3+).

Maps: normal, ao, roughness, basecolor, metallic, opacity, emit, id, thickness, curvature
(derived from high-to-low tangent normal map when --high is given, or baked from Cycles
Geometry.Pointiness in self-bake mode), combined, position.
--pack-orm writes T_<name>_ORM.png (R=AO, G=Roughness, B=Metallic, data/Non-Color) and explicitly
reports any omitted channels filled with constants in orm_fallback_channels.
--bit-depth 8|16 controls PNG quantization (16-bit uses float_buffer=True to eliminate normal
banding on smooth gradients). --triangulate attaches a TRIANGULATE modifier (keep_custom_normals=True)
so bake and export share identical MikkTSpace tangents.
Isolates scene render visibility (hiding unrelated scene meshes during baking so adjacent parts/floors
never bleed AO), writes deterministic T_<name>_<SUFFIX>.png paths (never .001.png on repeat runs),
cleans temporary staging images/slots, and restores all scene, render, bake, Cycles GPU preference,
UV, visibility, and selection state in finally.

Usage:
  blender -b f.blend -P bake_maps.py -- --low SM_Crate --high Crate_high [Crate_bolts]
      [--maps normal ao curvature] [--res 2048] [--samples 64] [--margin-px 16] [--bit-depth 8|16]
      [--triangulate] [--extrusion 0.02] [--cage Crate_cage] [--directx] [--out //textures]
      [--name Crate] [--pack-orm] [--no-clear] [--device GPU|CPU] [--uv-layer UVMap] [--save out.blend]
  Self-bake (omit --high): bakes the low mesh's own shader/smart_material layers to flat maps.
  MCP: import bake_maps; bake_maps.run(low="SM_Crate", high=["Crate_high"], maps=["normal", "ao"], bit_depth=16)
"""
from __future__ import annotations

import hashlib
import os
import sys

import bpy
import numpy as np

sys.dont_write_bytecode = True  # before the first local import on a raw Blender -P invocation
sys.path.insert(0, os.path.dirname(__file__))
import _bpyx as bx  # noqa: E402

NATIVE = {
    "normal": "NORMAL",
    "ao": "AO",
    "roughness": "ROUGHNESS",
    "emit": "EMIT",
    "combined": "COMBINED",
    "position": "POSITION",
}
OVERRIDE = {"basecolor": "Base Color", "metallic": "Metallic", "opacity": "Alpha"}
SUFFIX = {
    "normal": "N",
    "ao": "AO",
    "roughness": "R",
    "basecolor": "BC",
    "metallic": "M",
    "opacity": "OP",
    "emit": "E",
    "id": "ID",
    "thickness": "TH",
    "curvature": "CURV",
    "combined": "C",
    "position": "POS",
}
COLOR_MAPS = {"basecolor", "emit", "combined", "id"}
ALL_MAPS = sorted(set(NATIVE) | set(OVERRIDE) | {"id", "thickness", "curvature"})


def _set_colorspace(img: bpy.types.Image, is_data: bool) -> str:
    interop = "data" if is_data else "srgb_rec709_display"
    fallback = "Non-Color" if is_data else "sRGB"
    try:
        img.colorspace_settings.interop_id = interop
    except Exception:
        pass
    if bool(img.colorspace_settings.is_data) != is_data:
        img.colorspace_settings.name = fallback
    return img.colorspace_settings.name


def _resolve_out_dir(out: str) -> str:
    if out.startswith("//") and not bpy.data.filepath:
        return os.path.abspath(out[2:] or "textures")
    return os.path.abspath(bpy.path.abspath(out))


def _snapshot_cycles_prefs() -> tuple[object | None, str | None, dict[tuple[str, str], bool]]:
    try:
        prefs = bpy.context.preferences.addons["cycles"].preferences
        prev_type = str(prefs.compute_device_type)
        prev_uses = {(d.id, d.type): bool(d.use) for d in prefs.devices}
        return prefs, prev_type, prev_uses
    except Exception:
        return None, None, {}


def _restore_cycles_prefs(prefs, prev_type: str | None, prev_uses: dict[tuple[str, str], bool]) -> None:
    if prefs is None or prev_type is None:
        return
    try:
        prefs.compute_device_type = prev_type
        prefs.refresh_devices()
        for dev in prefs.devices:
            key = (dev.id, dev.type)
            if key in prev_uses:
                dev.use = prev_uses[key]
    except Exception:
        pass


def _set_device(sc, device: str) -> str:
    sc.cycles.device = "CPU"
    if device == "CPU":
        return "CPU"
    try:
        prefs = bpy.context.preferences.addons["cycles"].preferences
        for backend in ("OPTIX", "CUDA", "HIP", "METAL", "ONEAPI"):
            try:
                prefs.compute_device_type = backend
            except TypeError:
                continue
            prefs.refresh_devices()
            if any(d.type != "CPU" for d in prefs.devices):
                for d in prefs.devices:
                    d.use = d.type != "CPU"
                sc.cycles.device = "GPU"
                return backend
    except Exception:
        pass
    return "CPU"


def _active_output_node(nt):
    """Resolve the active Material Output node evaluated by Cycles."""
    if hasattr(nt, "get_output_node"):
        out = nt.get_output_node("CYCLES")
        if out is not None:
            return out
    return next(
        (n for n in nt.nodes if n.type == "OUTPUT_MATERIAL" and n.is_active_output and n.target in ("CYCLES", "ALL")),
        None,
    ) or bx.node(nt, "OUTPUT_MATERIAL")


def _resolve_active_principled(mat, key: str):
    """Trace the node feeding the active Cycles Material Output Surface; require BSDF_PRINCIPLED."""
    nt = mat.node_tree
    if nt is None:
        raise ValueError(f"material {mat.name!r} has no shader node tree (cannot bake {key!r})")
    out = _active_output_node(nt)
    if out is None:
        raise ValueError(f"material {mat.name!r} has no Cycles Material Output node (cannot bake {key!r})")
    surf = out.inputs["Surface"]
    if not surf.is_linked:
        raise ValueError(f"material {mat.name!r} has disconnected Cycles Output Surface (cannot bake {key!r})")
    src_node = surf.links[0].from_node
    if src_node.type != "BSDF_PRINCIPLED":
        raise ValueError(
            f"material {mat.name!r} active Cycles Surface feeds from {src_node.type!r}, not BSDF_PRINCIPLED "
            f"(unsupported shader graph for {key!r} override bake)"
        )
    return out, src_node


def _signal_override(mats, key: str, thick_dist: float) -> list:
    """Temporarily route a material's active Cycles signal into an Emission shader for exact baking."""
    undo = []
    for mat in mats:
        nt = mat.node_tree
        if nt is None:
            continue
        if key in OVERRIDE:
            out, bsdf = _resolve_active_principled(mat, key)
        else:
            out = _active_output_node(nt)
            bsdf = None
            if out is None:
                continue
        prev = out.inputs["Surface"].links[0].from_socket if out.inputs["Surface"].is_linked else None
        em = nt.nodes.new("ShaderNodeEmission")
        em.inputs["Strength"].default_value = 1.0
        col = em.inputs["Color"]
        if key in OVERRIDE and bsdf is not None:
            sock = bsdf.inputs[OVERRIDE[key]]
            if sock.is_linked:
                nt.links.new(sock.links[0].from_socket, col)
            else:
                val = sock.default_value
                col.default_value = tuple(val) if hasattr(val, "__len__") else (val, val, val, 1.0)
        elif key == "id":
            digest = hashlib.md5(mat.name.encode()).digest()
            col.default_value = (digest[0] / 255.0, digest[1] / 255.0, digest[2] / 255.0, 1.0)
        elif key == "thickness":
            ao = nt.nodes.new("ShaderNodeAmbientOcclusion")
            ao.inside = True
            ao.samples = 16
            ao.inputs["Distance"].default_value = thick_dist
            nt.links.new(ao.outputs["AO"], col)
            undo.append((nt, ao, None, None))
        elif key == "curvature":
            geo = nt.nodes.new("ShaderNodeNewGeometry")
            mr = nt.nodes.new("ShaderNodeMapRange")
            mr.clamp = True
            mr.inputs["From Min"].default_value = 0.42
            mr.inputs["From Max"].default_value = 0.58
            mr.inputs["To Min"].default_value = 0.0
            mr.inputs["To Max"].default_value = 1.0
            nt.links.new(geo.outputs["Pointiness"], mr.inputs["Value"])
            nt.links.new(mr.outputs["Result"], col)
            undo.append((nt, mr, None, None))
            undo.append((nt, geo, None, None))
        nt.links.new(em.outputs["Emission"], out.inputs["Surface"])
        undo.append((nt, em, out, prev))
    return undo


def _restore_nodes(undo: list) -> None:
    for nt, node, out, prev in reversed(undo):
        nt.nodes.remove(node)
        if out is not None and prev is not None:
            nt.links.new(prev, out.inputs["Surface"])


def _prepare_low_slots(low: bpy.types.Object) -> tuple[bpy.types.Material | None, bool, list[tuple[int, str]]]:
    """Ensure every slot on `low` resolves to a valid node-tree material for baking, recording undo state."""
    temp_mat: bpy.types.Material | None = None
    appended_slot = False
    filled_slots: list[tuple[int, str]] = []

    def get_temp() -> bpy.types.Material:
        nonlocal temp_mat
        if temp_mat is None:
            temp_mat = bpy.data.materials.new("__BakeLowTemp__")
        return temp_mat

    if len(low.material_slots) == 0:
        low.data.materials.append(get_temp())
        low.material_slots[0].link = "DATA"
        appended_slot = True
        return temp_mat, appended_slot, filled_slots

    for idx, slot in enumerate(low.material_slots):
        if slot.material is None:
            tmat = get_temp()
            filled_slots.append((idx, slot.link))
            if slot.link == "OBJECT":
                slot.material = tmat
            else:
                if idx < len(low.data.materials):
                    low.data.materials[idx] = tmat
                else:
                    slot.material = tmat
    return temp_mat, appended_slot, filled_slots


def _restore_low_slots(
    low: bpy.types.Object,
    temp_mat: bpy.types.Material | None,
    appended_slot: bool,
    filled_slots: list[tuple[int, str]],
) -> None:
    for idx, link_mode in filled_slots:
        if idx < len(low.material_slots):
            slot = low.material_slots[idx]
            if link_mode == "OBJECT":
                slot.material = None
            elif idx < len(low.data.materials):
                low.data.materials[idx] = None
    if appended_slot and len(low.data.materials) > 0 and low.data.materials[-1] == temp_mat:
        low.data.materials.pop(index=len(low.data.materials) - 1)
    if temp_mat is not None and temp_mat.name in bpy.data.materials and temp_mat.users == 0:
        bpy.data.materials.remove(temp_mat)


def _attach_target_nodes(low, img) -> tuple[list, list[tuple]]:
    """Create temporary active Image Texture nodes pointing at `img` on every effective low-poly material."""
    created = []
    prev_state = []
    seen = set()
    for slot in low.material_slots:
        mat = slot.material
        if mat is None or mat in seen or mat.node_tree is None:
            continue
        seen.add(mat)
        nt = mat.node_tree
        prev_state.append((nt, nt.nodes.active, [n for n in nt.nodes if n.select]))
        nd = nt.nodes.new("ShaderNodeTexImage")
        nd.image = img
        nd.label = "BAKE_TARGET"
        for other in nt.nodes:
            other.select = False
        nd.select = True
        nt.nodes.active = nd
        created.append((nt, nd))
    return created, prev_state


def _detach_target_nodes(created: list, prev_state: list[tuple]) -> None:
    for nt, nd in created:
        nt.nodes.remove(nd)
    for nt, prev_active, prev_selected in prev_state:
        for n in nt.nodes:
            n.select = n in prev_selected
        nt.nodes.active = prev_active


def _new_staging_image(
    stem_name: str,
    res: int,
    float_buffer: bool,
    is_data: bool,
    staging_list: list[bpy.types.Image],
) -> bpy.types.Image:
    """Allocate a private image; the output path does not depend on its datablock name."""
    img = bpy.data.images.new(
        stem_name,
        res,
        res,
        alpha=False,
        float_buffer=float_buffer,
        is_data=is_data,
    )
    _set_colorspace(img, is_data=is_data)
    staging_list.append(img)
    return img


def _save_and_sync_image(img: bpy.types.Image, path: str) -> None:
    """Save `img` strictly to `path` and reload any existing live FILE image referencing `path`."""
    img.filepath_raw = path
    img.file_format = "PNG"
    img.save()
    real_target = os.path.realpath(path)
    for other in bpy.data.images:
        if other != img and other.source == "FILE" and other.packed_file is None and other.filepath:
            cand = os.path.realpath(os.path.abspath(bpy.path.abspath(other.filepath)))
            if cand == real_target and other.users > 0:
                try:
                    other.reload()
                except Exception:
                    pass


def _box_blur(arr: np.ndarray, radius: int) -> np.ndarray:
    for axis in (0, 1):
        arr = sum(np.roll(arr, k, axis=axis) for k in range(-radius, radius + 1)) / (2 * radius + 1)
    return arr


def _curvature_from_normal(img_n, res: int, directx: bool = False, strength: float = 1.5) -> np.ndarray:
    """Divergence of tangent-space normal field: convex > 0.5, concave < 0.5."""
    buf = np.empty(res * res * 4, dtype=np.float32)
    img_n.pixels.foreach_get(buf)
    buf = buf.reshape(res, res, 4)
    rad = max(1, res // 512)
    nx = _box_blur(buf[..., 0] * 2.0 - 1.0, rad)
    ny = _box_blur(buf[..., 1] * 2.0 - 1.0, rad)
    if directx:
        ny = -ny
    dx = np.roll(nx, -1, axis=1) - np.roll(nx, 1, axis=1)
    dy = np.roll(ny, -1, axis=0) - np.roll(ny, 1, axis=0)
    curv = np.clip(0.5 + _box_blur(dx + dy, rad) * strength * (res / 512.0), 0.0, 1.0)
    out = np.stack([curv, curv, curv, np.ones_like(curv)], axis=-1)
    return out.ravel().astype(np.float32)


def run(
    low: str | None = None,
    high=None,
    maps=None,
    res: int = 2048,
    samples: int = 64,
    margin_px: int = 16,
    bit_depth: int = 8,
    triangulate: bool = False,
    extrusion: float | None = None,
    cage: str | None = None,
    directx: bool = False,
    out: str = "//textures",
    name: str | None = None,
    pack_orm: bool = False,
    clear: bool = True,
    device: str = "GPU",
    uv_layer: str | None = None,
) -> dict:
    # --- Preflight validation BEFORE mutating any scene, render, preference, visibility, or shader state ---
    if not low:
        raise ValueError("--low is required")
    if res <= 0:
        raise ValueError(f"--res must be positive, got {res}")
    if samples <= 0:
        raise ValueError(f"--samples must be positive, got {samples}")
    if bit_depth not in (8, 16):
        raise ValueError(f"--bit-depth must be 8 or 16, got {bit_depth}")
    if low not in bpy.data.objects:
        raise KeyError(f"low object {low!r} not found")
    lo = bpy.data.objects[low]
    if lo.type != "MESH":
        raise ValueError(f"low object {low!r} is not a MESH")
    if not lo.data.uv_layers:
        raise ValueError(f"{low} has no UVs (run uv_pack.py first)")
    if uv_layer and uv_layer not in lo.data.uv_layers:
        raise KeyError(f"UV layer {uv_layer!r} not found on {low!r}")

    high_list = [high] if isinstance(high, str) else list(high or [])
    his = []
    for hname in high_list:
        if hname not in bpy.data.objects:
            raise KeyError(f"high object {hname!r} not found")
        hob = bpy.data.objects[hname]
        if hob.type != "MESH":
            raise ValueError(f"high object {hname!r} is not a MESH")
        his.append(hob)

    cage_ob = None
    if cage:
        if cage not in bpy.data.objects:
            raise KeyError(f"cage object {cage!r} not found")
        cage_ob = bpy.data.objects[cage]
        if cage_ob.type != "MESH":
            raise ValueError(f"cage object {cage!r} is not a MESH")

    if maps is None:
        if his:
            maps = ["normal", "ao", "roughness", "metallic"] if pack_orm else ["normal", "ao"]
        else:
            maps = ["basecolor", "ao", "roughness", "metallic", "normal"] if pack_orm else [
                "basecolor", "roughness", "metallic", "normal"
            ]
    else:
        maps = [maps] if isinstance(maps, str) else list(maps)
    invalid_maps = [k for k in maps if k not in SUFFIX]
    if invalid_maps:
        raise ValueError(f"unsupported map(s) {invalid_maps}; valid: {ALL_MAPS}")

    # In high-to-low mode, curvature derives from the baked tangent normal map; in self-bake mode,
    # curvature bakes directly from Geometry.Pointiness (never from a flat self-normal map).
    derive_curv_from_normal = bool(his) and "curvature" in maps
    if derive_curv_from_normal and "normal" not in maps:
        maps = ["normal"] + maps

    vl_objs = set(bpy.context.view_layer.objects)
    for ob in [lo] + his:
        if ob not in vl_objs:
            raise ValueError(
                f"object {ob.name!r} is not in the active view layer "
                "(ensure its collection is linked and not excluded)"
            )

    src_objs = his or [lo]
    existing_src_mats = {s.material for o in src_objs for s in o.material_slots if s.material}
    override_keys = [k for k in maps if k in OVERRIDE]
    for key in override_keys:
        for mat in existing_src_mats:
            _resolve_active_principled(mat, key)

    asset_name = name or low.removeprefix("SM_")
    out_dir = _resolve_out_dir(out)
    os.makedirs(out_dir, exist_ok=True)

    warnings: list[str] = []
    tri_added = False
    has_tri_mod = any(m.type == "TRIANGULATE" and m.show_render and m.show_viewport for m in lo.modifiers)
    has_non_tris = any(len(p.vertices) > 3 for p in lo.data.polygons)
    if triangulate and not has_tri_mod:
        tri_mod = lo.modifiers.new("Bake_Triangulate", "TRIANGULATE")
        tri_mod.keep_custom_normals = True
        tri_mod.quad_method = "FIXED"
        tri_mod.ngon_method = "BEAUTY"
        tri_added = True
        has_tri_mod = True
    elif "normal" in maps and has_non_tris and not has_tri_mod:
        warnings.append(
            f"{lo.name} contains untriangulated quads/n-gons without a TRIANGULATE modifier; "
            "pass --triangulate (keep_custom_normals=True) so exported MikkTSpace tangents match baked normals"
        )

    # --- Snapshot ALL scene + global Cycles preference state, restored unconditionally in finally ---
    bx.object_mode()
    sc = bpy.context.scene
    bake = sc.render.bake
    prev_engine = sc.render.engine
    prev_device = sc.cycles.device
    prev_samples = sc.cycles.samples
    prev_denoise = sc.cycles.use_denoising
    cycles_prefs, prev_compute_type, prev_device_uses = _snapshot_cycles_prefs()
    bake_attrs = (
        "margin", "margin_type", "use_selected_to_active", "cage_extrusion",
        "max_ray_distance", "use_cage", "cage_object", "normal_space",
        "normal_r", "normal_g", "normal_b", "target", "use_clear",
    )
    prev_bake = {a: getattr(bake, a) for a in bake_attrs}
    prev_uv_active = lo.data.uv_layers.active
    prev_uv_render = next((u for u in lo.data.uv_layers if u.active_render), None)
    prev_sel = [o for o in bpy.context.view_layer.objects if o.select_get()]
    prev_active = bpy.context.view_layer.objects.active
    vis_targets = list(dict.fromkeys([lo] + his + ([cage_ob] if cage_ob and cage_ob in vl_objs else [])))
    prev_vis = [(ob, ob.hide_viewport, ob.hide_render, ob.hide_get()) for ob in vis_targets]
    prev_all_hide_render = [(ob, ob.hide_render) for ob in sc.objects]

    results: dict[str, str] = {}
    images: dict[str, bpy.types.Image] = {}
    staging_images: list[bpy.types.Image] = []
    orm_channels: dict[str, str] = {}
    orm_fallback_channels: dict[str, dict[str, object]] = {}
    backend = "CPU"
    ext = 0.0
    temp_low_mat = None
    appended_low_slot = False
    filled_low_slots: list[tuple[int, str]] = []

    try:
        # Isolate scene render visibility so unrelated meshes/floors/colliders never bleed AO or block rays.
        keep_render = set(vis_targets)
        for scene_ob in sc.objects:
            if scene_ob not in keep_render and scene_ob.type != "LIGHT":
                scene_ob.hide_render = True

        for ob in vis_targets:
            ob.hide_viewport = False
            ob.hide_render = False
            ob.hide_set(False)

        temp_low_mat, appended_low_slot, filled_low_slots = _prepare_low_slots(lo)
        src_mats = {s.material for o in src_objs for s in o.material_slots if s.material}

        sc.render.engine = "CYCLES"
        backend = _set_device(sc, device)
        sc.cycles.samples = samples
        sc.cycles.use_denoising = False

        bpy.context.view_layer.update()
        diag = max(lo.dimensions.length, 1e-3)
        thick_dist = diag * 0.1
        ext = extrusion if extrusion is not None else diag * 0.02

        bake.margin = margin_px
        bake.margin_type = "EXTEND"
        bake.use_selected_to_active = bool(his)
        bake.cage_extrusion = ext
        bake.max_ray_distance = ext * 2.0 if his else 0.0
        bake.use_cage = bool(cage_ob)
        if cage_ob is not None:
            bake.cage_object = cage_ob
        bake.normal_space = "TANGENT"
        bake.normal_r = "POS_X"
        bake.normal_g = "NEG_Y" if directx else "POS_Y"
        bake.normal_b = "POS_Z"
        bake.target = "IMAGE_TEXTURES"
        bake.use_clear = bool(clear)

        if uv_layer:
            lo.data.uv_layers.active = lo.data.uv_layers[uv_layer]

        bx.select_only(his + [lo], active=lo)

        for key in maps:
            if key == "curvature" and derive_curv_from_normal:
                continue
            is_data = key not in COLOR_MAPS
            stem_name = f"T_{asset_name}_{SUFFIX[key]}"
            use_float = (bit_depth == 16) or (key == "position")
            img = _new_staging_image(stem_name, res, use_float, is_data, staging_images)
            existing_fp = os.path.join(out_dir, f"{stem_name}.png")
            if not clear and os.path.isfile(existing_fp):
                prev_img = bpy.data.images.load(existing_fp, check_existing=False)
                try:
                    _set_colorspace(prev_img, is_data=is_data)
                    if int(prev_img.size[0]) == res and int(prev_img.size[1]) == res:
                        pbuf = np.empty(res * res * 4, dtype=np.float32)
                        prev_img.pixels.foreach_get(pbuf)
                        img.pixels.foreach_set(pbuf)
                finally:
                    bpy.data.images.remove(prev_img)
            elif key == "normal":
                img.generated_color = (0.5, 0.5, 1.0, 1.0)
                if not clear:
                    img.pixels.foreach_set(
                        np.tile(np.array((0.5, 0.5, 1.0, 1.0), dtype=np.float32), res * res)
                    )

            targets, prev_node_state = _attach_target_nodes(lo, img)
            undo = []
            try:
                if key in NATIVE:
                    btype = NATIVE[key]
                else:
                    undo = _signal_override(src_mats, key, thick_dist)
                    btype = "EMIT"
                ret = bpy.ops.object.bake(type=btype)
                if ret != {"FINISHED"}:
                    raise RuntimeError(f"bake {key} failed ({ret})")
            finally:
                _restore_nodes(undo)
                _detach_target_nodes(targets, prev_node_state)

            path = os.path.join(out_dir, f"{stem_name}.png")
            _save_and_sync_image(img, path)
            images[key] = img
            results[key] = path

        if derive_curv_from_normal:
            curv_stem = f"T_{asset_name}_CURV"
            img = _new_staging_image(curv_stem, res, bit_depth == 16, True, staging_images)
            img.pixels.foreach_set(_curvature_from_normal(images["normal"], res, directx=directx))
            path = os.path.join(out_dir, f"{curv_stem}.png")
            _save_and_sync_image(img, path)
            results["curvature"] = path

        if pack_orm:
            chans = []
            for ch_name, key, default in (("R", "ao", 1.0), ("G", "roughness", 0.5), ("B", "metallic", 0.0)):
                if key in images:
                    buf = np.empty(res * res * 4, dtype=np.float32)
                    images[key].pixels.foreach_get(buf)
                    chans.append(buf.reshape(-1, 4)[:, 0])
                    orm_channels[ch_name] = key
                else:
                    chans.append(np.full(res * res, default, dtype=np.float32))
                    orm_channels[ch_name] = f"default:{default}"
                    orm_fallback_channels[ch_name] = {"map": key, "constant": default}
            orm = np.stack(chans + [np.ones(res * res, dtype=np.float32)], axis=-1).ravel()
            orm_stem = f"T_{asset_name}_ORM"
            img = _new_staging_image(orm_stem, res, bit_depth == 16, True, staging_images)
            img.pixels.foreach_set(orm)
            path = os.path.join(out_dir, f"{orm_stem}.png")
            _save_and_sync_image(img, path)
            results["orm"] = path
    finally:
        _restore_low_slots(lo, temp_low_mat, appended_low_slot, filled_low_slots)
        for simg in staging_images:
            if simg.name in bpy.data.images and simg.users == 0:
                bpy.data.images.remove(simg)
        sc.render.engine = prev_engine
        sc.cycles.device = prev_device
        sc.cycles.samples = prev_samples
        sc.cycles.use_denoising = prev_denoise
        _restore_cycles_prefs(cycles_prefs, prev_compute_type, prev_device_uses)
        for attr, val in prev_bake.items():
            setattr(bake, attr, val)
        if prev_uv_active is not None and prev_uv_active.name in lo.data.uv_layers:
            lo.data.uv_layers.active = lo.data.uv_layers[prev_uv_active.name]
        if prev_uv_render is not None and prev_uv_render.name in lo.data.uv_layers:
            lo.data.uv_layers[prev_uv_render.name].active_render = True
        for ob, prev_hr in prev_all_hide_render:
            if ob.name in bpy.data.objects:
                ob.hide_render = prev_hr
        for ob, hv, hr, hvl in prev_vis:
            if ob.name in bpy.data.objects:
                ob.hide_viewport = hv
                ob.hide_render = hr
                ob.hide_set(hvl)
        bx.select_only([o for o in prev_sel if o in set(bpy.context.view_layer.objects)], active=prev_active)

    out_maps = {k: (bpy.path.relpath(v) if bpy.data.filepath else v) for k, v in results.items()}
    payload: dict[str, object] = {
        "ok": True,
        "device": backend,
        "extrusion": round(ext, 5),
        "res": res,
        "bit_depth": bit_depth,
        "triangulated": bool(has_tri_mod or not has_non_tris),
        "maps": out_maps,
    }
    if tri_added:
        payload["triangulate_modifier_added"] = "Bake_Triangulate"
    if pack_orm:
        payload["orm_channels"] = orm_channels
        payload["orm_fallback_channels"] = orm_fallback_channels
        if orm_fallback_channels:
            missing = [f"{ch}={info['map']}({info['constant']})" for ch, info in orm_fallback_channels.items()]
            warnings.append(f"ORM packed with constant fallback channel(s): {', '.join(missing)}")
    if warnings:
        payload["warnings"] = warnings
        payload["warning"] = "; ".join(warnings)
    return payload


if __name__ == "__main__":
    p = bx.parser(__doc__)
    p.add_argument("--low", required=True)
    p.add_argument("--high", nargs="*", default=None)
    p.add_argument("--maps", nargs="*", default=None, choices=ALL_MAPS)
    p.add_argument("--res", type=int, default=2048)
    p.add_argument("--samples", type=int, default=64)
    p.add_argument("--margin-px", type=int, default=16)
    p.add_argument("--bit-depth", type=int, choices=[8, 16], default=8,
                   help="PNG output bit depth (16 uses float_buffer=True to eliminate normal gradient banding)")
    p.add_argument("--triangulate", action="store_true",
                   help="attach TRIANGULATE modifier (keep_custom_normals=True) on low mesh to lock MikkTSpace tangents")
    p.add_argument("--extrusion", type=float, default=None)
    p.add_argument("--cage", default=None)
    p.add_argument("--directx", action="store_true")
    p.add_argument("--out", default="//textures")
    p.add_argument("--name", default=None)
    p.add_argument("--pack-orm", action="store_true")
    p.add_argument("--no-clear", dest="clear", action="store_false",
                   help="accumulate baked islands onto existing T_<name>_<SUFFIX>.png files without clearing")
    p.add_argument("--device", default="GPU", choices=["GPU", "CPU"])
    p.add_argument("--uv-layer", default=None)
    p.add_argument("--save", default=None)
    bx.cli(run, p)
