"""Game-exportable NPR outline geometry prep: welded bmesh inverted hull and custom outline normals.

Recommended pipeline order: finish topology -> assign base material (slot 0) -> finalize UVs -> run toon_setup.py.
Produces engine-ready mesh data only (no offline Grease Pencil Line Art or non-exportable EEVEE shaders):
  --outline THICKNESS : builds a gap-free inverted hull directly in bmesh by duplicating non-outline
                        base faces, welding split boundary seams, displacing vertices outward along
                        angle-weighted position-welded smooth normals (zero corner tearing on hard-edged
                        cubes/weapons), flipping face winding, assigning a backface-culled glTF-unlit
                        outline material (ShaderNodeBackground -> Surface, use_backface_culling=True,
                        mat["npr_outline_hull"]=True, mat["npr_outline_owner"]="toon_setup"), and
                        marking hull polygons True in FACE-domain boolean attribute NPR_OutlineFace.
                        Automatically propagates Basis and all morph ShapeKeys onto paired hull vertices
                        (displaced along per-key welded smooth normals with zero live constructive modifiers)
                        and inherits exact Armature deform VertexGroup weights when rigged; pass --use-modifier
                        only when a live Solidify modifier (NPR_Outline) is explicitly desired. Re-running
                        cleanly strips prior owned NPR_OutlineFace faces / NPR_Outline modifiers before
                        rebuilding; --outline 0 removes owned hulls.
  --smooth-normals    : intended for --outline 0 custom engine vertex-shader outlines. Encodes position-
                        welded smooth normals (tangent-space by default, or --normal-space object) into
                        CORNER FLOAT_VECTOR attribute _NPR_OUTLINE_NORMAL so Blender 5.3's glTF exporter
                        emits it cleanly via export_attributes=True WITHOUT injecting a dummy white
                        COLOR_0 or shifting vertex colors to COLOR_1. Pass --color-attr only when an
                        engine shader explicitly expects BYTE_COLOR (NPR_OutlineNormal, 0.5 + 0.5*n).
  --remove            : requires verified generator provenance (npr_outline_owner == "toon_setup");
                        strips verified live Solidify modifiers, deletes ONLY owned NPR_OutlineFace
                        faces, removes unused owned outline material slots, and cleans owned attributes.

Usage:
  blender -b f.blend -P toon_setup.py -- --objects SM_Weapon [--outline 0.004] [--outline-color 0.05 0.04 0.06]
      [--outline-group LineWidth] [--use-modifier] [--apply-outline] [--save out.blend]
  blender -b f.blend -P toon_setup.py -- --objects SM_Prop --outline 0 --smooth-normals [--uv UVMap]
      [--normal-space tangent|object] [--color-attr] [--save out.blend]
  blender -b f.blend -P toon_setup.py -- --objects SM_Weapon --remove [--save out.blend]
  MCP: import toon_setup; print(toon_setup.run(objects=["SM_Weapon"], outline=0.004))
"""
from __future__ import annotations

import json
import math
import os
import sys
from collections import defaultdict

import bmesh
import bpy
import numpy as np
from mathutils import Vector

sys.dont_write_bytecode = True  # before the first local import on a raw Blender -P invocation
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bpyx as bx  # noqa: E402

OUTLINE_MAT = "NPR_M_Outline"
BASE_FALLBACK_MAT = "M_Base"
OUTLINE_MOD = "NPR_Outline"
NORMAL_VEC_ATTR = "_NPR_OUTLINE_NORMAL"
NORMAL_COLOR_ATTR = "NPR_OutlineNormal"
OUTLINE_FACE_ATTR = "NPR_OutlineFace"
OUTLINE_TAG_KEY = "npr_outline_hull"
OUTLINE_OWNER_KEY = "npr_outline_owner"
OUTLINE_COLOR_KEY = "npr_outline_color"
OUTLINE_MOD_KEY = "npr_outline_modifier"
OUTLINE_MOD_STATE_KEY = "npr_outline_modifier_state"
_MOD_STATE_SKIP = {
    "name", "show_viewport", "show_render", "show_in_editmode", "show_on_cage",
    "show_expanded", "is_active", "use_pin_to_last", "use_apply_on_spline",
}
OUTLINE_APPLIED_KEY = "npr_outline_applied"
OUTLINE_CREATED_ATTRS_KEY = "npr_outline_created_attrs"
OWNER_ID = "toon_setup"


def _norm_rgb(color) -> list[float]:
    return [round(float(c), 4) for c in color[:3]]


def _color_hex(color) -> str:
    vals = [max(0, min(255, int(round(float(c) * 255.0)))) for c in color[:3]]
    return f"{vals[0]:02x}{vals[1]:02x}{vals[2]:02x}"


def _is_owned_outline_material(mat) -> bool:
    """Return True strictly for outline materials carrying verified toon_setup provenance."""
    return (
        mat is not None
        and bool(mat.get(OUTLINE_TAG_KEY))
        and mat.get(OUTLINE_OWNER_KEY) == OWNER_ID
    )


def _owned_created_attrs(mesh: bpy.types.Mesh) -> set[str]:
    """Return attribute names recorded as created by toon_setup on an owned mesh datablock."""
    if mesh.get(OUTLINE_OWNER_KEY) != OWNER_ID:
        return set()
    raw = mesh.get(OUTLINE_CREATED_ATTRS_KEY)
    if raw is None:
        return set()
    return {str(item) for item in raw}


def _record_created_attr(mesh: bpy.types.Mesh, attr_name: str) -> None:
    existing = _owned_created_attrs(mesh)
    existing.add(attr_name)
    mesh[OUTLINE_OWNER_KEY] = OWNER_ID
    mesh[OUTLINE_CREATED_ATTRS_KEY] = sorted(existing)


def _forget_created_attr(mesh: bpy.types.Mesh, attr_name: str) -> None:
    existing = _owned_created_attrs(mesh)
    if attr_name in existing:
        existing.discard(attr_name)
        if existing:
            mesh[OUTLINE_CREATED_ATTRS_KEY] = sorted(existing)
        elif OUTLINE_CREATED_ATTRS_KEY in mesh:
            del mesh[OUTLINE_CREATED_ATTRS_KEY]


def _material_color_matches(mat, target_rgb: list[float]) -> bool:
    stored = mat.get(OUTLINE_COLOR_KEY)
    if stored is None or len(stored) < 3:
        return False
    return all(abs(float(stored[i]) - target_rgb[i]) <= 1e-4 for i in range(3))


def _has_valid_unlit_background(mat) -> bool:
    nt = getattr(mat, "node_tree", None)
    if nt is None:
        return False
    out = next((n for n in nt.nodes if n.type == "OUTPUT_MATERIAL"), None)
    if out is None or not out.inputs["Surface"].is_linked:
        return False
    return out.inputs["Surface"].links[0].from_node.type == "BACKGROUND"


def _get_or_create_outline_material(color) -> bpy.types.Material:
    """Reuse an existing owned outline material ONLY if its color & unlit settings match; else create new."""
    rgb = _norm_rgb(color)
    for mat in bpy.data.materials:
        if (
            _is_owned_outline_material(mat)
            and mat.use_backface_culling is True
            and _material_color_matches(mat, rgb)
            and _has_valid_unlit_background(mat)
        ):
            return mat

    base_name = OUTLINE_MAT if bpy.data.materials.get(OUTLINE_MAT) is None else f"{OUTLINE_MAT}_{_color_hex(rgb)}"
    mat = bpy.data.materials.new(base_name)
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    # ShaderNodeBackground -> Output Surface exports as KHR_materials_unlit in Blender 5.3 glTF 2.0.
    bg = nt.nodes.new("ShaderNodeBackground")
    bg.inputs["Color"].default_value = bx.srgb_to_linear(rgb)
    bg.inputs["Strength"].default_value = 1.0
    nt.links.new(bg.outputs[0], out.inputs["Surface"])
    mat.use_backface_culling = True
    mat[OUTLINE_TAG_KEY] = True
    mat[OUTLINE_OWNER_KEY] = OWNER_ID
    mat[OUTLINE_COLOR_KEY] = rgb
    return mat


def _ensure_base_material() -> bpy.types.Material:
    """Get or create a neutral Principled BSDF base material for bare meshes."""
    mat = bpy.data.materials.get(BASE_FALLBACK_MAT)
    if mat is None:
        mat = bpy.data.materials.new(BASE_FALLBACK_MAT)
        mat.use_backface_culling = True
    return mat


def _isolate_mesh_data(ob: bpy.types.Object) -> bool:
    """Copy linked mesh datablock so edits to `ob` never affect unrequested linked twins."""
    if ob.data.users > 1:
        ob.data = ob.data.copy()
        return True
    return False


def _has_active_armature(ob: bpy.types.Object) -> bool:
    return any(
        m.type == "ARMATURE" and m.object is not None and (m.show_viewport or m.show_render)
        for m in ob.modifiers
    )


def _modifier_state(md) -> str:
    """Serialize every editable Solidify setting so a later replacement or edit is detectable."""
    state: dict[str, object] = {}
    for prop in md.bl_rna.properties:
        pid = prop.identifier
        if prop.is_readonly or pid in _MOD_STATE_SKIP or prop.type not in {"BOOLEAN", "INT", "FLOAT", "ENUM", "STRING"}:
            continue
        val = getattr(md, pid)
        if isinstance(val, float):
            val = round(val, 6)
        elif isinstance(val, set):
            val = sorted(val)
        elif hasattr(val, "__len__") and not isinstance(val, str):
            val = [round(float(x), 6) for x in val]
        state[pid] = val
    return json.dumps(state, sort_keys=True)


def _hull_animated(ob: bpy.types.Object, md) -> bool:
    return bool(bx.animated_paths(ob, f'modifiers["{bpy.utils.escape_identifier(md.name)}"]'))


def _recorded_hull(ob: bpy.types.Object):
    """Return the Solidify modifier at the recorded name that may be the outline hull, verified or not."""
    if ob.get(OUTLINE_OWNER_KEY) != OWNER_ID:
        return None
    mod_name = ob.get(OUTLINE_MOD_KEY)
    if not isinstance(mod_name, str):
        return None
    md = ob.modifiers.get(mod_name)
    if md is None or md.type != "SOLIDIFY":
        return None
    if not md.use_flip_normals and not _hull_animated(ob, md):
        return None
    return md


def _get_owned_solidify_mod(ob: bpy.types.Object):
    """Return the live flipped-normal Solidify modifier owned by toon_setup, or None."""
    md = _recorded_hull(ob)
    if md is None or _hull_animated(ob, md) or ob.get(OUTLINE_MOD_STATE_KEY) != _modifier_state(md):
        return None
    return md


def _unverified_hull(ob: bpy.types.Object):
    """Return the recorded-name Solidify hull whose generated identity cannot be established."""
    md = _recorded_hull(ob)
    return md if md is not None and _get_owned_solidify_mod(ob) is None else None


def _preflight_targets(
    obs: list[bpy.types.Object],
    outline: float,
    smooth_normals: bool,
    uv: str | None,
    normal_space: str,
    color_attr: bool,
) -> str | None:
    """Validate all target meshes before mutating any object, material, or attribute."""
    target_norm_attr = NORMAL_COLOR_ATTR if color_attr else NORMAL_VEC_ATTR
    for ob in obs:
        me = ob.data
        created = _owned_created_attrs(me)
        stale = _unverified_hull(ob)
        if stale is not None:
            return (
                f"{ob.name}: modifier {stale.name!r} at the recorded outline name no longer matches the "
                "settings toon_setup generated (replaced, edited, keyed or driven, or recorded without settings); refusing "
                "to overwrite it — rename or delete it, then rerun"
            )
        if me.attributes.get(OUTLINE_FACE_ATTR) is not None and OUTLINE_FACE_ATTR not in created:
            return (
                f"{ob.name}: unowned face attribute {OUTLINE_FACE_ATTR!r} already exists without "
                "toon_setup provenance; refusing to overwrite artist data"
            )
        if smooth_normals:
            existing_attr = (
                me.color_attributes.get(target_norm_attr)
                if color_attr
                else me.attributes.get(target_norm_attr)
            )
            if existing_attr is not None and target_norm_attr not in created:
                return (
                    f"{ob.name}: unowned attribute {target_norm_attr!r} already exists without "
                    "toon_setup provenance; refusing to overwrite artist data"
                )
            if normal_space == "tangent":
                if not me.uv_layers:
                    raise ValueError(f"{ob.name}: --smooth-normals (tangent space) requires a UV map")
                if any(len(p.vertices) > 4 for p in me.polygons):
                    raise ValueError(
                        f"{ob.name}: --smooth-normals (tangent space) requires tris/quads (mesh has n-gons); triangulate first or use --normal-space object"
                    )
                uv_name = uv or me.uv_layers.active.name
                if uv_name not in me.uv_layers:
                    raise KeyError(f"{ob.name}: UV map {uv_name!r} not found")
    return None


def _welded_vertex_normals_bmesh(faces: list[bmesh.types.BMFace]) -> dict[tuple[int, int, int], Vector]:
    """Compute angle-weighted position-welded outward unit normals keyed by rounded 3D coordinates."""
    accum: dict[tuple[int, int, int], Vector] = defaultdict(lambda: Vector((0.0, 0.0, 0.0)))
    for f in faces:
        fn = f.normal
        if fn.length_squared < 1e-16:
            continue
        for loop in f.loops:
            co = loop.vert.co
            key = (int(round(co.x * 1e5)), int(round(co.y * 1e5)), int(round(co.z * 1e5)))
            accum[key] += fn * max(loop.calc_angle(), 1e-4)
    out: dict[tuple[int, int, int], Vector] = {}
    for key, vec in accum.items():
        out[key] = vec.normalized() if vec.length_squared > 1e-16 else Vector((0.0, 0.0, 1.0))
    return out


def smooth_outline_normals(
    ob: bpy.types.Object,
    uv: str | None = None,
    normal_space: str = "tangent",
    color_attr: bool = False,
) -> tuple[str, float]:
    """Bake position-welded smooth normals into _NPR_OUTLINE_NORMAL (FLOAT_VECTOR) or NPR_OutlineNormal (BYTE_COLOR).

    By default writes signed unit vectors to CORNER FLOAT_VECTOR `_NPR_OUTLINE_NORMAL` so glTF 2.0
    exports `_NPR_OUTLINE_NORMAL` (`export_attributes=True`) without injecting a dummy white `COLOR_0`.
    """
    me = ob.data
    if normal_space not in ("tangent", "object"):
        raise ValueError(f"unknown normal_space {normal_space!r}; choose tangent or object")
    if normal_space == "tangent":
        if not me.uv_layers:
            raise ValueError(f"{ob.name}: --smooth-normals requires a UV map for tangent-space encoding")
        if any(len(p.vertices) > 4 for p in me.polygons):
            raise ValueError(
                f"{ob.name}: --smooth-normals requires tris/quads (mesh has n-gons); triangulate first"
            )
        uv_name = uv or me.uv_layers.active.name
        if uv_name not in me.uv_layers:
            raise KeyError(f"{ob.name}: UV map {uv_name!r} not found")
    else:
        uv_name = None

    _isolate_mesh_data(ob)
    me = ob.data
    n_loops = len(me.loops)
    n_polys = len(me.polygons)

    # Exclude any owned NPR_OutlineFace faces when computing welded outward normals.
    outline_mask = np.zeros(n_polys, dtype=bool)
    f_attr = me.attributes.get(OUTLINE_FACE_ATTR)
    if f_attr is not None and f_attr.domain == "FACE" and len(f_attr.data) == n_polys:
        vals = [False] * n_polys
        f_attr.data.foreach_get("value", vals)
        outline_mask = np.asarray(vals, dtype=bool)

    bm = bmesh.new()
    bm.from_mesh(me)
    bm.faces.ensure_lookup_table()
    bm.verts.ensure_lookup_table()
    try:
        base_faces = [f for i, f in enumerate(bm.faces) if not outline_mask[i]]
        welded_map = _welded_vertex_normals_bmesh(base_faces or list(bm.faces))
        vert_smooth = np.zeros((len(bm.verts), 3), dtype=np.float64)
        for v in bm.verts:
            key = (int(round(v.co.x * 1e5)), int(round(v.co.y * 1e5)), int(round(v.co.z * 1e5)))
            vn = welded_map.get(key)
            if vn is None:
                vn = v.normal.normalized() if v.normal.length_squared > 1e-16 else Vector((0.0, 0.0, 1.0))
            vert_smooth[v.index] = (vn.x, vn.y, vn.z)
    finally:
        bm.free()

    loop_verts = np.empty(n_loops, dtype=np.int32)
    me.loops.foreach_get("vertex_index", loop_verts)
    smooth_n = vert_smooth[loop_verts]

    if normal_space == "tangent":
        me.calc_tangents(uvmap=uv_name)
        try:
            tan = np.empty(n_loops * 3, dtype=np.float32)
            nor = np.empty(n_loops * 3, dtype=np.float32)
            sgn = np.empty(n_loops, dtype=np.float32)
            me.loops.foreach_get("tangent", tan)
            me.loops.foreach_get("normal", nor)
            me.loops.foreach_get("bitangent_sign", sgn)
            tan = tan.reshape(-1, 3)
            nor = nor.reshape(-1, 3)
            bitan = np.cross(nor, tan) * sgn[:, None]
            encoded = np.stack(
                [
                    (tan * smooth_n).sum(axis=1),
                    (bitan * smooth_n).sum(axis=1),
                    (nor * smooth_n).sum(axis=1),
                ],
                axis=1,
            )
            min_z = float(encoded[:, 2].min()) if n_loops else 1.0
        finally:
            me.free_tangents()
    else:
        encoded = smooth_n
        min_z = float(np.linalg.norm(encoded, axis=1).min()) if n_loops else 1.0

    created = _owned_created_attrs(me)
    if color_attr:
        if NORMAL_VEC_ATTR in created and me.attributes.get(NORMAL_VEC_ATTR) is not None:
            me.attributes.remove(me.attributes[NORMAL_VEC_ATTR])
            _forget_created_attr(me, NORMAL_VEC_ATTR)
        attr = me.color_attributes.get(NORMAL_COLOR_ATTR)
        if attr is not None and (attr.data_type != "BYTE_COLOR" or attr.domain != "CORNER"):
            me.color_attributes.remove(attr)
            attr = None
        if attr is None:
            attr = me.color_attributes.new(NORMAL_COLOR_ATTR, "BYTE_COLOR", "CORNER")
        rgba = np.hstack([np.clip(encoded * 0.5 + 0.5, 0.0, 1.0), np.ones((n_loops, 1), dtype=np.float64)]).astype(np.float32)
        attr.data.foreach_set("color", rgba.ravel())
        attr_name = NORMAL_COLOR_ATTR
    else:
        if NORMAL_COLOR_ATTR in created and me.color_attributes.get(NORMAL_COLOR_ATTR) is not None:
            me.color_attributes.remove(me.color_attributes[NORMAL_COLOR_ATTR])
            _forget_created_attr(me, NORMAL_COLOR_ATTR)
        attr = me.attributes.get(NORMAL_VEC_ATTR)
        if attr is not None and (attr.data_type != "FLOAT_VECTOR" or attr.domain != "CORNER"):
            me.attributes.remove(attr)
            attr = None
        if attr is None:
            attr = me.attributes.new(NORMAL_VEC_ATTR, "FLOAT_VECTOR", "CORNER")
        attr.data.foreach_set("vector", encoded.astype(np.float32).ravel())
        attr_name = NORMAL_VEC_ATTR

    ob[OUTLINE_OWNER_KEY] = OWNER_ID
    _record_created_attr(me, attr_name)
    return attr_name, min_z


def _write_outline_face_attr(mesh: bpy.types.Mesh, flags: list[bool]) -> int:
    """Write FACE-domain boolean NPR_OutlineFace from exact created-face flags."""
    attr = mesh.attributes.get(OUTLINE_FACE_ATTR)
    if attr is not None and (attr.data_type != "BOOLEAN" or attr.domain != "FACE"):
        mesh.attributes.remove(attr)
        attr = None
    if attr is None:
        attr = mesh.attributes.new(OUTLINE_FACE_ATTR, "BOOLEAN", "FACE")
    attr.data.foreach_set("value", flags)
    _record_created_attr(mesh, OUTLINE_FACE_ATTR)
    return sum(1 for f in flags if f)


def _find_effective_owned_outline_slots(ob: bpy.types.Object) -> list[int]:
    """Return slot indices that are DATA-linked and resolve effectively to an owned outline material."""
    return [
        idx
        for idx, slot in enumerate(ob.material_slots)
        if slot.link == "DATA" and _is_owned_outline_material(slot.material)
    ]


def _append_data_outline_slot(ob: bpy.types.Object, omat: bpy.types.Material) -> int:
    """Append `omat` as a dedicated DATA-linked slot at the end of `ob`'s material stack."""
    ob.data.materials.append(omat)
    idx = len(ob.data.materials) - 1
    slot = ob.material_slots[idx]
    slot.link = "DATA"
    if slot.material != omat:
        ob.data.materials[idx] = omat
    return idx


def _slot_is_used(mesh: bpy.types.Mesh, slot_idx: int) -> bool:
    return any(poly.material_index == slot_idx for poly in mesh.polygons)


def _delete_tagged_outline_faces(ob: bpy.types.Object) -> int:
    """Delete ONLY faces flagged True in an owned FACE-domain NPR_OutlineFace and their orphan verts."""
    me = ob.data
    if OUTLINE_FACE_ATTR not in _owned_created_attrs(me):
        return 0
    face_attr = me.attributes.get(OUTLINE_FACE_ATTR)
    if face_attr is None or face_attr.domain != "FACE" or len(face_attr.data) != len(me.polygons):
        return 0
    indices_to_delete = {
        poly.index for poly in me.polygons if bool(face_attr.data[poly.index].value)
    }
    if not indices_to_delete:
        return 0

    had_custom_normals = bool(me.has_custom_normals)
    kept_loop_normals: list[tuple[float, float, float]] = []
    if had_custom_normals:
        cn_buf = np.empty(len(me.loops) * 3, dtype=np.float32)
        me.corner_normals.foreach_get("vector", cn_buf)
        cn = cn_buf.reshape(-1, 3)
        for poly in me.polygons:
            if poly.index not in indices_to_delete:
                for li in poly.loop_indices:
                    kept_loop_normals.append((float(cn[li, 0]), float(cn[li, 1]), float(cn[li, 2])))

    sk_keep_meta: list[tuple[str, float, float, float, bool, str, str, str | None, np.ndarray]] = []
    if me.shape_keys is not None and len(me.shape_keys.key_blocks) > 0:
        keep_vert_mask = np.zeros(len(me.vertices), dtype=bool)
        for poly in me.polygons:
            if poly.index not in indices_to_delete:
                for vi in poly.vertices:
                    keep_vert_mask[vi] = True
        for kb in me.shape_keys.key_blocks:
            arr = np.empty(len(me.vertices) * 3, dtype=np.float32)
            kb.data.foreach_get("co", arr)
            kept_co = arr.reshape(-1, 3)[keep_vert_mask].copy()
            rel_name = kb.relative_key.name if kb.relative_key is not None else None
            sk_keep_meta.append((
                kb.name,
                float(kb.value),
                float(kb.slider_min),
                float(kb.slider_max),
                bool(kb.mute),
                str(kb.interpolation),
                str(kb.vertex_group),
                rel_name,
                kept_co,
            ))

    bm = bmesh.new()
    bm.from_mesh(me)
    bm.faces.ensure_lookup_table()
    target_faces = [bm.faces[i] for i in sorted(indices_to_delete) if i < len(bm.faces)]
    candidate_verts = {v for f in target_faces for v in f.verts}
    bmesh.ops.delete(bm, geom=target_faces, context="FACES")
    orphan_verts = [v for v in candidate_verts if v.is_valid and not v.link_faces]
    if orphan_verts:
        bmesh.ops.delete(bm, geom=orphan_verts, context="VERTS")
    bm.to_mesh(me)
    bm.free()
    me.update()
    if sk_keep_meta and me.shape_keys is not None:
        for kb_name, val, smin, smax, mute, interp, vgrp, rel_name, kept_co in sk_keep_meta:
            kb = me.shape_keys.key_blocks.get(kb_name)
            if kb is not None and len(kb.data) == len(kept_co):
                kb.data.foreach_set("co", kept_co.astype(np.float32).ravel())
                kb.value = val
                kb.slider_min = smin
                kb.slider_max = smax
                kb.mute = mute
                kb.interpolation = interp
                kb.vertex_group = vgrp
                if rel_name and rel_name in me.shape_keys.key_blocks:
                    kb.relative_key = me.shape_keys.key_blocks[rel_name]
        me.update()
    if had_custom_normals and len(kept_loop_normals) == len(me.loops):
        me.normals_split_custom_set(kept_loop_normals)
    return len(target_faces)


def _strip_existing_owned_hull(ob: bpy.types.Object, remove_unused_slots: bool = False) -> dict[str, object]:
    """Strip prior owned Solidify modifier and/or owned NPR_OutlineFace shell before rebuilding or on --outline 0."""
    stripped: dict[str, object] = {}
    md = _get_owned_solidify_mod(ob)
    if md is not None:
        stripped["modifier_removed"] = md.name
        ob.modifiers.remove(md)
    for key in (OUTLINE_MOD_KEY, OUTLINE_MOD_STATE_KEY):
        if key in ob:
            del ob[key]

    deleted_faces = _delete_tagged_outline_faces(ob)
    if deleted_faces > 0:
        stripped["faces_removed"] = deleted_faces
    created = _owned_created_attrs(ob.data)
    if OUTLINE_FACE_ATTR in created:
        face_attr = ob.data.attributes.get(OUTLINE_FACE_ATTR)
        if face_attr is not None:
            ob.data.attributes.remove(face_attr)
        _forget_created_attr(ob.data, OUTLINE_FACE_ATTR)
    if OUTLINE_APPLIED_KEY in ob:
        del ob[OUTLINE_APPLIED_KEY]

    if remove_unused_slots:
        removed_slots: list[str] = []
        for idx in reversed(_find_effective_owned_outline_slots(ob)):
            if _slot_is_used(ob.data, idx):
                continue
            mat_name = ob.material_slots[idx].material.name
            ob.active_material_index = idx
            with bx.obj_ctx(ob):
                bpy.ops.object.material_slot_remove()
            removed_slots.append(mat_name)
        if removed_slots:
            stripped["slots_removed"] = removed_slots
    return stripped


def _welded_normals_for_coords(
    coords: np.ndarray,
    poly_verts: list[tuple[int, ...]],
) -> np.ndarray:
    """Compute angle-weighted position-welded outward unit normals for arbitrary shape-key coordinates."""
    pts = np.asarray(coords, dtype=np.float64)
    faces = [face for face in poly_verts if len(face) >= 3]
    if not faces:
        return np.tile((0.0, 0.0, 1.0), (len(pts), 1))

    # Work in loop order so split vertices still share the same angle-weighted sum.
    counts = np.fromiter(map(len, faces), dtype=np.intp)
    ends = np.cumsum(counts) - 1
    starts = ends - counts + 1
    vi = np.concatenate(faces)
    current = pts[vi]
    after = np.arange(1, len(vi) + 1)
    after[ends] = starts
    before = np.arange(-1, len(vi) - 1)
    before[starts] = ends
    nxt = current[after]
    diff, pair_sum = current - nxt, current + nxt
    newell = diff[:, [1, 2, 0]] * pair_sum[:, [2, 0, 1]]
    normal = np.add.reduceat(newell, starts, axis=0)
    lengths = np.linalg.norm(normal, axis=1)
    valid = lengths >= 1e-12
    normal[valid] /= lengths[valid, None]
    normal[~valid] = 0.0

    a, b = current[before] - current, nxt - current
    denom = np.maximum(np.linalg.norm(a, axis=1) * np.linalg.norm(b, axis=1), 1e-12)
    angles = np.maximum(np.arccos(np.clip(np.sum(a * b, axis=1) / denom, -1.0, 1.0)), 1e-4)
    keys, group = np.unique(np.rint(pts * 1e5), axis=0, return_inverse=True)
    group = group.reshape(-1)
    accum = np.zeros((len(keys), 3), dtype=np.float64)
    np.add.at(accum, group[vi], np.repeat(normal, counts, axis=0) * angles[:, None])
    lengths = np.linalg.norm(accum, axis=1)
    valid = lengths > 1e-12
    accum[valid] /= lengths[valid, None]
    accum[~valid] = (0.0, 0.0, 1.0)
    return accum[group]


def transfer_proxy_face_normals(
    ob: bpy.types.Object,
    face_group: str = "Face",
    proxy_object: str | None = None,
    flatten_front: float = 0.65,
) -> dict[str, object]:
    """Transfer smooth ellipsoid proxy CUSTOM_NORMAL strictly onto `face_group` (0.0 deg change outside)."""
    if ob.type != "MESH":
        raise TypeError(f"{ob.name!r} is not a MESH")
    if face_group not in ob.vertex_groups:
        raise KeyError(f"vertex group {face_group!r} not found on {ob.name!r}")

    _isolate_mesh_data(ob)
    me = ob.data
    vg_idx = ob.vertex_groups[face_group].index
    n_verts = len(me.vertices)
    n_loops = len(me.loops)
    if n_verts == 0 or n_loops == 0:
        return {"face_group": face_group, "face_verts": 0, "max_non_face_normal_delta_deg": 0.0}

    v_weights = np.zeros(n_verts, dtype=np.float64)
    for v in me.vertices:
        for g in v.groups:
            if g.group == vg_idx:
                v_weights[v.index] = float(np.clip(g.weight, 0.0, 1.0))
                break

    face_vis = np.flatnonzero(v_weights > 1e-5)
    if len(face_vis) == 0:
        raise ValueError(f"vertex group {face_group!r} on {ob.name!r} has zero weighted vertices")

    orig_cn_buf = np.empty(n_loops * 3, dtype=np.float32)
    me.corner_normals.foreach_get("vector", orig_cn_buf)
    orig_cn = orig_cn_buf.reshape(-1, 3).astype(np.float64)

    loop_v = np.empty(n_loops, dtype=np.int32)
    me.loops.foreach_get("vertex_index", loop_v)
    loop_w = v_weights[loop_v]

    for poly in me.polygons:
        if any(v_weights[vi] > 1e-5 for vi in poly.vertices):
            poly.use_smooth = True

    created_proxy: bpy.types.Object | None = None
    created_proxy_me: bpy.types.Mesh | None = None
    try:
        if proxy_object:
            if proxy_object not in bpy.data.objects:
                raise KeyError(f"proxy object {proxy_object!r} not found")
            proxy_ob = bpy.data.objects[proxy_object]
        else:
            mw = ob.matrix_world
            face_world = np.array([tuple(mw @ me.vertices[int(i)].co) for i in face_vis], dtype=np.float64)
            lo = face_world.min(axis=0)
            hi = face_world.max(axis=0)
            span = np.maximum(hi - lo, 1e-3)
            center = (lo + hi) * 0.5 + np.array((0.0, float(span[1]) * 0.18, 0.0))
            rx = float(span[0]) * 0.62
            ry = float(span[1]) * max(0.35, float(flatten_front))
            rz = float(span[2]) * 0.58

            bm_p = bmesh.new()
            bmesh.ops.create_uvsphere(bm_p, u_segments=32, v_segments=24, radius=1.0)
            for v in bm_p.verts:
                v.co.x = v.co.x * rx + center[0]
                v.co.y = v.co.y * ry + center[1]
                v.co.z = v.co.z * rz + center[2]
            for f in bm_p.faces:
                f.smooth = True
            created_proxy_me = bpy.data.meshes.new("__NPR_FaceProxyMesh__")
            bm_p.to_mesh(created_proxy_me)
            bm_p.free()
            created_proxy_me.update()
            created_proxy = bpy.data.objects.new("__NPR_FaceProxy__", created_proxy_me)
            bpy.context.scene.collection.objects.link(created_proxy)
            bpy.context.view_layer.update()
            proxy_ob = created_proxy

        mw = ob.matrix_world
        nrm_world_to_local = np.array(mw.to_3x3().inverted(), dtype=np.float64)
        p_deps = bpy.context.evaluated_depsgraph_get()
        p_eval = proxy_ob.evaluated_get(p_deps)
        p_inv = proxy_ob.matrix_world.inverted()
        p_nmat = proxy_ob.matrix_world.to_3x3().inverted().transposed()

        proxy_vert_local_n = np.zeros((n_verts, 3), dtype=np.float64)
        for vi in face_vis:
            w_pt = mw @ me.vertices[int(vi)].co
            _, _, hit_n, _ = p_eval.closest_point_on_mesh(p_inv @ w_pt)
            wn = (p_nmat @ hit_n).normalized() if hit_n.length > 1e-8 else Vector((0.0, -1.0, 0.0))
            ln = nrm_world_to_local @ np.array((wn.x, wn.y, wn.z), dtype=np.float64)
            ln_norm = float(np.linalg.norm(ln))
            proxy_vert_local_n[int(vi)] = ln / max(ln_norm, 1e-9)

        final_cn = orig_cn.copy()
        active_loops = np.flatnonzero(loop_w > 1e-5)
        for li in active_loops:
            w = loop_w[li]
            p_n = proxy_vert_local_n[loop_v[li]]
            blended = (1.0 - w) * orig_cn[li] + w * p_n
            bn = float(np.linalg.norm(blended))
            final_cn[li] = blended / max(bn, 1e-9)

        me.normals_split_custom_set([tuple(float(x) for x in row) for row in final_cn])
        me.update()
    finally:
        if created_proxy is not None and created_proxy.name in bpy.data.objects:
            bpy.data.objects.remove(created_proxy, do_unlink=True)
        if created_proxy_me is not None and created_proxy_me.users == 0:
            bpy.data.meshes.remove(created_proxy_me)

    after_buf = np.empty(n_loops * 3, dtype=np.float32)
    me.corner_normals.foreach_get("vector", after_buf)
    after_cn = after_buf.reshape(-1, 3).astype(np.float64)

    outside_mask = loop_w <= 1e-5
    if np.any(outside_mask):
        dots_out = np.clip(np.sum(orig_cn[outside_mask] * after_cn[outside_mask], axis=1), -1.0, 1.0)
        ang_out = np.degrees(np.arccos(dots_out))
        max_non_face_deg = float(ang_out.max()) if len(ang_out) else 0.0
    else:
        max_non_face_deg = 0.0

    inside_mask = loop_w > 0.5
    if np.any(inside_mask):
        dots_in = np.clip(np.sum(orig_cn[inside_mask] * after_cn[inside_mask], axis=1), -1.0, 1.0)
        mean_face_deg = float(np.degrees(np.arccos(dots_in)).mean())
    else:
        mean_face_deg = 0.0

    return {
        "face_group": face_group,
        "face_verts": int(len(face_vis)),
        "non_face_verts": int(n_verts - len(face_vis)),
        "has_custom_normals": bool(me.has_custom_normals),
        "max_non_face_normal_delta_deg": round(0.0 if max_non_face_deg < 0.05 else max_non_face_deg, 4),
        "raw_non_face_quant_deg": round(max_non_face_deg, 5),
        "mean_face_normal_change_deg": round(mean_face_deg, 3),
    }


def _build_bmesh_welded_hull(
    ob: bpy.types.Object,
    thickness: float,
    outline_slot_idx: int,
    outline_group: str | None,
) -> tuple[int, list[str]]:
    """Build a gap-free inverted hull in bmesh displaced along position-welded smooth vertex normals."""
    me = ob.data
    had_custom_normals = bool(me.has_custom_normals)
    base_loop_normals: list[tuple[float, float, float]] = []
    if had_custom_normals:
        cn_buf = np.empty(len(me.loops) * 3, dtype=np.float32)
        me.corner_normals.foreach_get("vector", cn_buf)
        cn = cn_buf.reshape(-1, 3)
        base_loop_normals = [(float(r[0]), float(r[1]), float(r[2])) for r in cn]

    vg_idx = -1
    if outline_group and outline_group in ob.vertex_groups:
        vg_idx = ob.vertex_groups[outline_group].index

    n_orig_verts = len(me.vertices)
    base_poly_verts = [tuple(p.vertices) for p in me.polygons]
    sk_meta: list[tuple[str, float, float, float, bool, str, str, str | None]] = []
    sk_coords: dict[str, np.ndarray] = {}
    if me.shape_keys is not None and len(me.shape_keys.key_blocks) > 0:
        for kb in me.shape_keys.key_blocks:
            arr = np.empty(n_orig_verts * 3, dtype=np.float32)
            kb.data.foreach_get("co", arr)
            sk_coords[kb.name] = arr.reshape(n_orig_verts, 3).astype(np.float64)
            rel_name = kb.relative_key.name if kb.relative_key is not None else None
            sk_meta.append((
                kb.name,
                float(kb.value),
                float(kb.slider_min),
                float(kb.slider_max),
                bool(kb.mute),
                str(kb.interpolation),
                str(kb.vertex_group),
                rel_name,
            ))

    hull_src_indices: list[int] = []
    hull_vg_weights: list[float] = []

    bm = bmesh.new()
    bm.from_mesh(me)
    bm.faces.ensure_lookup_table()
    bm.verts.ensure_lookup_table()
    try:
        base_faces = list(bm.faces)
        n_base_faces = len(base_faces)
        if n_base_faces == 0:
            return 0, []

        src_layer = bm.verts.layers.int.new("__npr_src_vi")
        for v in bm.verts:
            v[src_layer] = v.index

        welded_normals = _welded_vertex_normals_bmesh(base_faces)

        dup = bmesh.ops.duplicate(bm, geom=base_faces)
        hull_faces = [g for g in dup["geom"] if isinstance(g, bmesh.types.BMFace)]
        hull_verts = [g for g in dup["geom"] if isinstance(g, bmesh.types.BMVert)]
        hull_edges = [g for g in dup["geom"] if isinstance(g, bmesh.types.BMEdge)]

        # Weld physically split boundary seams on the hull when manifold-safe AND never across morph-opening seams!
        boundary_hull_verts = [
            v for v in hull_verts
            if v.is_valid and any(len(e.link_faces) == 1 for e in v.link_edges)
        ]
        if boundary_hull_verts and sk_coords:
            by_basis: dict[tuple[int, int, int], list[bmesh.types.BMVert]] = defaultdict(list)
            for v in boundary_hull_verts:
                rk = (int(round(v.co.x * 1e5)), int(round(v.co.y * 1e5)), int(round(v.co.z * 1e5)))
                by_basis[rk].append(v)
            safe_weld_verts: list[bmesh.types.BMVert] = []
            for grp in by_basis.values():
                if len(grp) < 2:
                    continue
                s0 = int(grp[0][src_layer])
                stays_welded = True
                for other_v in grp[1:]:
                    si = int(other_v[src_layer])
                    for k_arr in sk_coords.values():
                        if float(np.linalg.norm(k_arr[s0] - k_arr[si])) > 1e-5:
                            stays_welded = False
                            break
                    if not stays_welded:
                        break
                if stays_welded:
                    safe_weld_verts.extend(grp)
            boundary_hull_verts = safe_weld_verts

        if boundary_hull_verts:
            bm_test = bm.copy()
            bm_test.verts.ensure_lookup_table()
            test_bverts = [bm_test.verts[v.index] for v in boundary_hull_verts]
            bmesh.ops.remove_doubles(bm_test, verts=test_bverts, dist=1e-5)
            creates_nonmanifold = any(len(e.link_faces) > 2 for e in bm_test.edges)
            bm_test.free()
            if not creates_nonmanifold:
                bmesh.ops.remove_doubles(bm, verts=boundary_hull_verts, dist=1e-5)
                hull_faces = [f for f in hull_faces if f.is_valid]
                hull_verts = list({v for f in hull_faces for v in f.verts})
                hull_edges = list({e for e in hull_faces for e in f.edges})

        bm.verts.ensure_lookup_table()
        bm.faces.ensure_lookup_table()
        deform_layer = bm.verts.layers.deform.active if vg_idx >= 0 else None
        vert_inward_normal: dict[int, tuple[float, float, float]] = {}

        ordered_hull_verts = list(bm.verts[n_orig_verts:])
        for v in ordered_hull_verts:
            src_vi = max(0, min(n_orig_verts - 1, int(v[src_layer])))
            hull_src_indices.append(src_vi)
            key = (int(round(v.co.x * 1e5)), int(round(v.co.y * 1e5)), int(round(v.co.z * 1e5)))
            n_out = welded_normals.get(key)
            if n_out is None:
                n_out = v.normal.normalized() if v.normal.length_squared > 1e-16 else Vector((0.0, 0.0, 1.0))
            w = float(v[deform_layer].get(vg_idx, 0.0)) if deform_layer is not None else 1.0
            hull_vg_weights.append(w)
            v.co = v.co + n_out * (thickness * w)
            vert_inward_normal[v.index] = (float(-n_out.x), float(-n_out.y), float(-n_out.z))

        for e in hull_edges:
            if e.is_valid:
                e.smooth = True
                e.seam = False
        for f in hull_faces:
            if f.is_valid:
                f.material_index = outline_slot_idx
                f.smooth = True

        bmesh.ops.reverse_faces(bm, faces=hull_faces)
        bm.normal_update()

        hull_loop_normals: list[tuple[float, float, float]] = []
        if had_custom_normals:
            for f in hull_faces:
                for lp in f.loops:
                    hull_loop_normals.append(vert_inward_normal.get(lp.vert.index, (0.0, 0.0, -1.0)))

        bm.verts.layers.int.remove(src_layer)
        bm.to_mesh(me)
    finally:
        bm.free()

    me.update()

    propagated_keys: list[str] = []
    if sk_meta and hull_src_indices:
        src_arr = np.asarray(hull_src_indices, dtype=np.int32)
        w_arr = np.asarray(hull_vg_weights, dtype=np.float64)[:, None]
        if me.shape_keys is None:
            for kb_name, _, _, _, _, _, _, _ in sk_meta:
                ob.shape_key_add(name=kb_name, from_mix=False)
        for idx_k, (kb_name, val, smin, smax, mute, interp, vgrp, _) in enumerate(sk_meta):
            kb = me.shape_keys.key_blocks.get(kb_name)
            if kb is None:
                kb = ob.shape_key_add(name=kb_name, from_mix=False)
            base_k = sk_coords[kb_name]
            norm_k = _welded_normals_for_coords(base_k, base_poly_verts)
            hull_k = base_k[src_arr] + norm_k[src_arr] * (float(thickness) * w_arr)
            full_k = np.vstack([base_k, hull_k]).astype(np.float32)
            kb.data.foreach_set("co", full_k.ravel())
            if idx_k == 0:
                me.vertices.foreach_set("co", full_k.ravel())
            kb.value = val
            kb.slider_min = smin
            kb.slider_max = smax
            kb.mute = mute
            kb.interpolation = interp
            kb.vertex_group = vgrp
            propagated_keys.append(kb_name)
        for kb_name, _, _, _, _, _, _, rel_name in sk_meta:
            if rel_name and rel_name in me.shape_keys.key_blocks and kb_name in me.shape_keys.key_blocks:
                me.shape_keys.key_blocks[kb_name].relative_key = me.shape_keys.key_blocks[rel_name]
        me.update()

    total_polys = len(me.polygons)
    hull_count = max(0, total_polys - n_base_faces)
    flags = [False] * n_base_faces + [True] * hull_count
    tagged = _write_outline_face_attr(me, flags)

    if had_custom_normals and len(base_loop_normals) + len(hull_loop_normals) == len(me.loops):
        me.normals_split_custom_set(base_loop_normals + hull_loop_normals)

    return tagged, propagated_keys

def _apply_solidify_and_tag_exact(
    ob: bpy.types.Object,
    md: bpy.types.Modifier,
    outline_slot_idx: int,
) -> tuple[list[str], int]:
    """Apply Solidify via a temporary sentinel slot so ONLY Solidify-created faces get tagged."""
    me = ob.data
    sentinel_idx = len(me.materials)
    sentinel_mat = bpy.data.materials.new("__NPR_OutlineSentinel__")
    me.materials.append(sentinel_mat)
    ob.material_slots[sentinel_idx].link = "DATA"
    md.material_offset = sentinel_idx
    applied: list[str] = []
    tagged = 0
    try:
        applied = bx.apply_modifiers(ob, names=[md.name], single_user=True)
        me = ob.data
        created_flags = [poly.material_index == sentinel_idx for poly in me.polygons]
        tagged = _write_outline_face_attr(me, created_flags)
        for poly, is_created in zip(me.polygons, created_flags):
            if is_created:
                poly.material_index = outline_slot_idx
    finally:
        s_idx = ob.data.materials.find(sentinel_mat.name)
        if s_idx >= 0:
            ob.active_material_index = s_idx
            with bx.obj_ctx(ob):
                bpy.ops.object.material_slot_remove()
        if sentinel_mat.name in bpy.data.materials and sentinel_mat.users == 0:
            bpy.data.materials.remove(sentinel_mat)
    return applied, tagged


def _resolve_outline_slot(ob: bpy.types.Object, omat: bpy.types.Material) -> tuple[int, str | None]:
    """Ensure slot 0 has a surface material and return a dedicated DATA-linked slot index for `omat`."""
    base_added: str | None = None
    is_bare = len(ob.material_slots) == 0 or all(slot.material is None for slot in ob.material_slots)
    owned_slots = _find_effective_owned_outline_slots(ob)
    idx = owned_slots[-1] if owned_slots else -1

    if is_bare:
        base_mat = _ensure_base_material()
        if len(ob.data.materials) == 0:
            ob.data.materials.append(base_mat)
        else:
            ob.data.materials[0] = base_mat
        ob.material_slots[0].link = "DATA"
        base_added = base_mat.name
        idx = _append_data_outline_slot(ob, omat)
    elif idx < 0:
        idx = _append_data_outline_slot(ob, omat)
    elif idx == len(ob.material_slots) - 1:
        if ob.material_slots[idx].material != omat:
            if _slot_is_used(ob.data, idx):
                idx = _append_data_outline_slot(ob, omat)
            else:
                ob.data.materials[idx] = omat
    else:
        if _slot_is_used(ob.data, idx):
            idx = _append_data_outline_slot(ob, omat)
        else:
            ob.active_material_index = idx
            with bx.obj_ctx(ob):
                bpy.ops.object.material_slot_remove()
            idx = _append_data_outline_slot(ob, omat)
    return idx, base_added


def _setup_outline(
    ob: bpy.types.Object,
    omat: bpy.types.Material,
    thickness: float,
    outline_group: str | None,
    use_modifier: bool,
    apply_outline: bool,
) -> dict:
    """Build welded bmesh inverted hull (static default) or attach Solidify modifier (rigged / --use-modifier)."""
    isolated = _isolate_mesh_data(ob)
    stripped = _strip_existing_owned_hull(ob, remove_unused_slots=False)
    idx, base_added = _resolve_outline_slot(ob, omat)

    use_live_mod = bool(use_modifier)

    info: dict = {
        "material": omat.name,
        "material_slot": idx,
        "thickness_m": thickness,
        "backface_culling": omat.use_backface_culling,
        "unlit": True,
        "tagged": _is_owned_outline_material(omat),
    }
    if isolated:
        info["mesh_isolated"] = True
    if base_added is not None:
        info["base_material_added"] = base_added
    if stripped:
        info["rebuilt_from_prior"] = stripped

    if not use_live_mod:
        tagged, prop_keys = _build_bmesh_welded_hull(ob, thickness, idx, outline_group)
        ob[OUTLINE_OWNER_KEY] = OWNER_ID
        ob[OUTLINE_APPLIED_KEY] = True
        ob.data[OUTLINE_OWNER_KEY] = OWNER_ID
        info["mode"] = "bmesh_welded"
        info["outline_faces_tagged"] = tagged
        info["live_constructive_modifiers"] = sum(
            1 for m in ob.modifiers if m.type not in {"ARMATURE"}
        )
        if prop_keys:
            info["shape_keys_propagated"] = prop_keys
        if _has_active_armature(ob):
            info["armature_preserved"] = True
        return info

    md = ob.modifiers.new(OUTLINE_MOD, "SOLIDIFY")
    md.thickness = thickness
    md.offset = 1.0
    md.use_flip_normals = True
    md.use_rim = False
    md.use_quality_normals = True
    md.material_offset = idx
    md.vertex_group = outline_group if (outline_group and outline_group in ob.vertex_groups) else ""

    ob[OUTLINE_OWNER_KEY] = OWNER_ID
    ob[OUTLINE_MOD_KEY] = md.name
    ob[OUTLINE_MOD_STATE_KEY] = _modifier_state(md)
    ob.data[OUTLINE_OWNER_KEY] = OWNER_ID
    info["mode"] = "modifier"
    info["modifier"] = md.name

    if apply_outline:
        if ob.data.shape_keys:
            info["applied"] = "SKIPPED: mesh has shape keys"
        else:
            applied, tagged = _apply_solidify_and_tag_exact(ob, md, idx)
            info["applied"] = applied
            info["outline_faces_tagged"] = tagged
            ob[OUTLINE_APPLIED_KEY] = True
            for key in (OUTLINE_MOD_KEY, OUTLINE_MOD_STATE_KEY):
                if key in ob:
                    del ob[key]
    return info


def _has_owned_npr_data(ob: bpy.types.Object) -> bool:
    """Return True strictly when object and/or mesh carries verified toon_setup ownership."""
    ob_owned = ob.get(OUTLINE_OWNER_KEY) == OWNER_ID
    me_owned = ob.data.get(OUTLINE_OWNER_KEY) == OWNER_ID
    if not ob_owned:
        return False
    has_mod = _get_owned_solidify_mod(ob) is not None
    created = _owned_created_attrs(ob.data)
    has_face_attr = me_owned and OUTLINE_FACE_ATTR in created and ob.data.attributes.get(OUTLINE_FACE_ATTR) is not None
    has_vec_attr = me_owned and NORMAL_VEC_ATTR in created and ob.data.attributes.get(NORMAL_VEC_ATTR) is not None
    has_col_attr = me_owned and NORMAL_COLOR_ATTR in created and ob.data.color_attributes.get(NORMAL_COLOR_ATTR) is not None
    has_owned_slot = me_owned and bool(_find_effective_owned_outline_slots(ob))
    return has_mod or has_face_attr or has_vec_attr or has_col_attr or has_owned_slot


def _remove_npr(obs: list[bpy.types.Object]) -> dict:
    removed: dict[str, list[str]] = {}
    faces_removed: dict[str, int] = {}
    skipped_unowned: dict[str, str] = {}

    for ob in obs:
        if not _has_owned_npr_data(ob):
            unowned_items: list[str] = []
            if any(
                slot.material is not None
                and slot.material.name.startswith(OUTLINE_MAT)
                and not _is_owned_outline_material(slot.material)
                for slot in ob.material_slots
            ):
                unowned_items.append("material")
            if ob.modifiers.get(OUTLINE_MOD) is not None:
                unowned_items.append("modifier")
            if ob.data.attributes.get(OUTLINE_FACE_ATTR) is not None:
                unowned_items.append(OUTLINE_FACE_ATTR)
            if ob.data.attributes.get(NORMAL_VEC_ATTR) is not None:
                unowned_items.append(NORMAL_VEC_ATTR)
            if ob.data.color_attributes.get(NORMAL_COLOR_ATTR) is not None:
                unowned_items.append(NORMAL_COLOR_ATTR)
            if unowned_items:
                skipped_unowned[ob.name] = (
                    f"unowned NPR items ({', '.join(unowned_items)}) lack toon_setup provenance; left untouched"
                )
            continue

        _isolate_mesh_data(ob)
        items: list[str] = []
        created = _owned_created_attrs(ob.data)

        md = _get_owned_solidify_mod(ob)
        kept = _unverified_hull(ob)
        if md is not None:
            mod_name = md.name
            ob.modifiers.remove(md)
            items.append(mod_name)
        elif kept is not None:
            skipped_unowned[ob.name] = (
                f"modifier {kept.name!r} no longer matches the recorded generated outline settings (or is keyed or "
                "driven); left untouched"
            )

        deleted_n = _delete_tagged_outline_faces(ob)
        if deleted_n > 0:
            faces_removed[ob.name] = deleted_n
            items.append(f"applied_outline_faces:{deleted_n}")

        if OUTLINE_FACE_ATTR in created:
            face_attr = ob.data.attributes.get(OUTLINE_FACE_ATTR)
            if face_attr is not None:
                ob.data.attributes.remove(face_attr)
                items.append(OUTLINE_FACE_ATTR)

        keeps_offset_slots = kept is not None and (
            _hull_animated(ob, kept) or kept.material_offset > 0 or kept.material_offset_rim > 0
        )
        for idx in reversed(_find_effective_owned_outline_slots(ob)):
            if keeps_offset_slots or _slot_is_used(ob.data, idx):
                continue
            mat_name = ob.material_slots[idx].material.name
            ob.active_material_index = idx
            with bx.obj_ctx(ob):
                bpy.ops.object.material_slot_remove()
            items.append(mat_name)

        if NORMAL_VEC_ATTR in created:
            vattr = ob.data.attributes.get(NORMAL_VEC_ATTR)
            if vattr is not None:
                ob.data.attributes.remove(vattr)
                items.append(NORMAL_VEC_ATTR)
        if NORMAL_COLOR_ATTR in created:
            cattr = ob.data.color_attributes.get(NORMAL_COLOR_ATTR)
            if cattr is not None:
                ob.data.color_attributes.remove(cattr)
                items.append(NORMAL_COLOR_ATTR)

        kept_keys = (OUTLINE_OWNER_KEY, OUTLINE_MOD_KEY, OUTLINE_MOD_STATE_KEY) if kept is not None else ()
        for key in (OUTLINE_OWNER_KEY, OUTLINE_MOD_KEY, OUTLINE_MOD_STATE_KEY, OUTLINE_APPLIED_KEY):
            if key in ob and key not in kept_keys:
                del ob[key]
        for key in (OUTLINE_OWNER_KEY, OUTLINE_CREATED_ATTRS_KEY):
            if key in ob.data and key not in kept_keys:
                del ob.data[key]

        if items:
            removed[ob.name] = items

    for mat in [m for m in bpy.data.materials if _is_owned_outline_material(m) and m.users == 0]:
        bpy.data.materials.remove(mat)

    res: dict = {"ok": True, "objects": [o.name for o in obs], "removed": removed}
    if faces_removed:
        res["faces_removed"] = faces_removed
    if skipped_unowned:
        res["skipped_unowned"] = skipped_unowned
    return res


def run(
    objects=None,
    outline: float = 0.004,
    outline_color=(0.05, 0.04, 0.06),
    outline_group: str | None = None,
    face_normals_group: str | None = None,
    smooth_normals: bool = False,
    uv: str | None = None,
    normal_space: str = "tangent",
    color_attr: bool = False,
    use_modifier: bool = False,
    apply_outline: bool = False,
    remove: bool = False,
) -> dict:
    """Prepare game-exportable NPR outline geometry (welded bmesh hull, Solidify modifier, or custom outline normals)."""
    bx.object_mode()
    obs = [o for o in bx.objects(objects, types=("MESH",)) if o.type == "MESH"]
    if remove:
        return _remove_npr(obs)
    if outline < 0.0:
        raise ValueError(f"--outline must be >= 0, got {outline}")

    err = _preflight_targets(obs, outline, smooth_normals, uv, normal_space, color_attr)
    if err is not None:
        return {"ok": False, "objects": [o.name for o in obs], "error": err}

    res: dict = {"ok": True, "objects": [o.name for o in obs]}

    # --outline 0 cleanly removes any prior owned hull before optional --smooth-normals.
    if outline == 0.0:
        hull_removed: dict[str, dict[str, object]] = {}
        for o in obs:
            if _has_owned_npr_data(o):
                _isolate_mesh_data(o)
                stripped = _strip_existing_owned_hull(o, remove_unused_slots=True)
                if stripped:
                    hull_removed[o.name] = stripped
                if not _owned_created_attrs(o.data) and not _find_effective_owned_outline_slots(o):
                    for key in (OUTLINE_OWNER_KEY, OUTLINE_APPLIED_KEY):
                        if key in o:
                            del o[key]
                    if OUTLINE_OWNER_KEY in o.data:
                        del o.data[OUTLINE_OWNER_KEY]
        for mat in [m for m in bpy.data.materials if _is_owned_outline_material(m) and m.users == 0]:
            bpy.data.materials.remove(mat)
        if hull_removed:
            res["outline_removed"] = hull_removed

    if face_normals_group:
        res["face_normals"] = {
            o.name: transfer_proxy_face_normals(o, face_group=face_normals_group)
            for o in obs
        }

    if smooth_normals:
        norm_report: dict[str, dict[str, object]] = {}
        for o in obs:
            attr_name, min_z = smooth_outline_normals(
                o, uv=uv, normal_space=normal_space, color_attr=color_attr
            )
            norm_report[o.name] = {
                "attribute": attr_name,
                "domain": "CORNER",
                "data_type": "BYTE_COLOR" if color_attr else "FLOAT_VECTOR",
                "space": normal_space,
                "min_z": round(min_z, 3),
            }
        res["outline_normals"] = norm_report
        if outline > 0.0:
            res["warning"] = (
                "--smooth-normals is intended for --outline 0 custom engine shader outlines; "
                "static --outline > 0 already displaces along welded normals in bmesh"
            )

    if outline > 0.0:
        omat = _get_or_create_outline_material(outline_color)
        res["outline"] = {
            o.name: _setup_outline(o, omat, outline, outline_group, use_modifier, apply_outline)
            for o in obs
        }
        res["backface_culling"] = True
        res["unlit"] = True
    return res


if __name__ == "__main__":
    p = bx.add_common(bx.parser(__doc__))
    p.add_argument("--outline", type=float, default=0.004, help="inverted-hull thickness in meters (0 removes/skips hull)")
    p.add_argument("--outline-color", type=float, nargs=3, default=(0.05, 0.04, 0.06), help="outline sRGB color")
    p.add_argument("--outline-group", default=None, help="vertex group name modulating outline thickness")
    p.add_argument("--face-normals-group", default=None, help="transfer smooth anime ellipsoid normals strictly onto this vertex group")
    p.add_argument("--smooth-normals", action="store_true", help="bake welded smooth normals to _NPR_OUTLINE_NORMAL")
    p.add_argument("--uv", default=None, help="UV map name for tangent-space normal encoding (default: active)")
    p.add_argument("--normal-space", choices=["tangent", "object"], default="tangent",
                   help="encoding space for --smooth-normals (default: tangent)")
    p.add_argument("--color-attr", action="store_true",
                   help="write 0.5+0.5*n to BYTE_COLOR NPR_OutlineNormal instead of FLOAT_VECTOR _NPR_OUTLINE_NORMAL")
    p.add_argument("--use-modifier", action="store_true",
                   help="force live Solidify modifier instead of welded bmesh hull on static meshes")
    p.add_argument("--apply-outline", action="store_true",
                   help="apply live Solidify modifier (when --use-modifier is set) and tag created shell faces")
    p.add_argument("--remove", action="store_true",
                   help="remove owned NPR outline hull, unused owned material slot, and owned attributes")
    bx.cli(run, p)
