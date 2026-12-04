"""Audit evaluated triangle, vertex, face-assigned material, bone, and reachable texture VRAM budgets for game assets.

Counts materials actually assigned to evaluated faces (including Geometry Nodes SetMaterial
and object-linked material overrides, while reporting unused slots separately). Traces ONLY
image texture nodes reachable from active material outputs (recursively through nested
ShaderNodeGroup trees and glTF Material Output) for delivery texture budgets, while reporting
disconnected/unused authoring images separately under `unused_textures`.

Usage:
  blender -b asset.blend -P mesh_stats.py -- [--objects A B]
      [--budget lowpoly|mobile|web|vr|console|pc] [--kind auto|character|prop]
  MCP: import mesh_stats; print(mesh_stats.run(budget="mobile"))
"""
from __future__ import annotations

import os
import re
import sys

import bpy
import numpy as np

sys.dont_write_bytecode = True  # before the first local import on a raw Blender -P invocation
sys.path.insert(0, os.path.dirname(__file__))
import _bpyx as bx  # noqa: E402

_LOD1_PLUS_RE = re.compile(r"_LOD[1-9]\d*$", re.IGNORECASE)
_COLLIDER_RE = re.compile(r"^(?:UCX|UBX|USP|UCP)_|_COL(?:_\d+)?$", re.IGNORECASE)
_HELPER_RE = re.compile(r"^(?:PREVIEW_|WGT[-_]|RIG[_-])|_(?:high|cage|guide)(?:\.\d+)?$", re.IGNORECASE)

# Engine-agnostic per-asset reference budgets (aligned with references/practices/asset-budgets.md).
BUDGETS = {
    "lowpoly": {"char_tris": 4000,   "prop_tris": 1500,  "materials": 1, "tex": 512,  "bones": 45},
    "mobile":  {"char_tris": 20000,  "prop_tris": 5000,  "materials": 3, "tex": 2048, "bones": 75},
    "web":     {"char_tris": 30000,  "prop_tris": 8000,  "materials": 3, "tex": 2048, "bones": 100},
    "vr":      {"char_tris": 40000,  "prop_tris": 10000, "materials": 3, "tex": 2048, "bones": 100},
    "console": {"char_tris": 80000,  "prop_tris": 35000, "materials": 4, "tex": 4096, "bones": 250},
    "pc":      {"char_tris": 100000, "prop_tris": 50000, "materials": 6, "tex": 4096, "bones": 300},
}


def _is_pot(dim: int) -> bool:
    return dim > 0 and (dim & (dim - 1)) == 0


def _gpu_split_verts_est(me: bpy.types.Mesh) -> int:
    """Estimate GPU vertex buffer count after splitting along hard normals, UV seams, and materials."""
    n_loops = len(me.loops)
    if n_loops == 0:
        return len(me.vertices)
    vi = np.empty(n_loops, dtype=np.int32)
    me.loops.foreach_get("vertex_index", vi)
    cn = np.empty(n_loops * 3, dtype=np.float32)
    me.corner_normals.foreach_get("vector", cn)
    cols = [vi[:, None], np.round(cn.reshape(-1, 3) * 1000.0).astype(np.int32)]
    uv_layer = me.uv_layers.active
    if uv_layer is not None and len(uv_layer.uv) == n_loops:
        uv = np.empty(n_loops * 2, dtype=np.float32)
        uv_layer.uv.foreach_get("vector", uv)
        cols.append(np.round(uv.reshape(-1, 2) * 16384.0).astype(np.int32))
    poly_totals = np.empty(len(me.polygons), dtype=np.int32)
    poly_mats = np.empty(len(me.polygons), dtype=np.int32)
    me.polygons.foreach_get("loop_total", poly_totals)
    me.polygons.foreach_get("material_index", poly_mats)
    mat_per_loop = np.repeat(poly_mats, poly_totals)
    cols.append(mat_per_loop[:, None])
    packed = np.hstack(cols)
    # Integer rows compare equal exactly when their packed bytes match.
    row_type = np.dtype((np.void, packed.shape[1] * packed.itemsize))
    return int(np.unique(packed.view(row_type)).size)


def _vram_bytes(img: bpy.types.Image) -> float:
    w, h = img.size
    if w <= 0 or h <= 0:
        return 0.0
    bpp = 16 if img.is_float else 4
    return w * h * bpp * (4.0 / 3.0)  # uncompressed RGBA + mipmap chain upper bound


def _resolved_materials(ob: bpy.types.Object, me: bpy.types.Mesh) -> list[bpy.types.Material | None]:
    """Resolve effective material per polygon material_index (object overrides + mesh/GN materials)."""
    n = max(len(me.materials), len(ob.material_slots))
    out: list[bpy.types.Material | None] = []
    for i in range(n):
        mat = None
        if i < len(ob.material_slots) and ob.material_slots[i].link == "OBJECT":
            mat = ob.material_slots[i].material
        elif i < len(me.materials) and me.materials[i] is not None:
            mat = me.materials[i]
        elif i < len(ob.material_slots):
            mat = ob.material_slots[i].material
        out.append(mat)
    return out


def _collect_all_images(node_tree, imgs: set[bpy.types.Image], visited_trees: set[int]) -> None:
    """Recursively collect every image referenced anywhere inside `node_tree` (for unused-texture diagnostics)."""
    if node_tree is None:
        return
    ptr = node_tree.as_pointer()
    if ptr in visited_trees:
        return
    visited_trees.add(ptr)
    for node in node_tree.nodes:
        if node.type == "TEX_IMAGE" and node.image is not None:
            imgs.add(node.image)
        elif node.type == "GROUP" and getattr(node, "node_tree", None) is not None:
            _collect_all_images(node.node_tree, imgs, visited_trees)


def _match_socket(sockets, identifier: str, name: str):
    return (
        next((s for s in sockets if s.identifier == identifier), None)
        or next((s for s in sockets if s.name == name), None)
    )


def _trace_input_socket(
    nt,
    sock,
    reachable: set[bpy.types.Image],
    visited: set[tuple[tuple[int, ...], int, int, str]],
    group_stack: tuple[tuple[object, object], ...],
    active_trees: frozenset[int],
) -> None:
    """Walk upstream links from `sock` through nodes and nested ShaderNodeGroups (cycle-safe)."""
    call_path = tuple(grp_node.as_pointer() for _, grp_node in group_stack)
    key = (call_path, nt.as_pointer(), sock.node.as_pointer(), sock.identifier)
    if key in visited:
        return
    visited.add(key)

    for lk in sock.links:
        if getattr(lk, "is_muted", False) or not getattr(lk, "is_valid", True):
            continue
        src_node = lk.from_node
        src_sock = lk.from_socket
        if getattr(src_node, "mute", False):
            # Muted node (incl. muted ShaderNodeGroup): follow internal bypass links in caller context.
            for il in getattr(src_node, "internal_links", ()):
                if il.to_socket == src_sock and il.from_socket is not None and il.from_socket.is_linked:
                    _trace_input_socket(nt, il.from_socket, reachable, visited, group_stack, active_trees)
            continue
        if src_node.type == "TEX_IMAGE":
            if src_node.image is not None:
                reachable.add(src_node.image)
            # Also trace Vector input in case another texture drives coordinates.
            for inp in src_node.inputs:
                if inp.is_linked:
                    _trace_input_socket(nt, inp, reachable, visited, group_stack, active_trees)
        elif src_node.type == "GROUP" and getattr(src_node, "node_tree", None) is not None:
            inner_nt = src_node.node_tree
            inner_ptr = inner_nt.as_pointer()
            if inner_ptr in active_trees:
                continue  # Guard against cyclic group-tree references.
            out_nodes = [n for n in inner_nt.nodes if n.type == "GROUP_OUTPUT"]
            active_outs = [n for n in out_nodes if getattr(n, "is_active_output", False)] or out_nodes
            next_stack = group_stack + ((nt, src_node),)
            next_active = active_trees | {inner_ptr}
            for go in active_outs:
                inner_in = _match_socket(go.inputs, src_sock.identifier, src_sock.name)
                if inner_in is not None and inner_in.is_linked:
                    _trace_input_socket(inner_nt, inner_in, reachable, visited, next_stack, next_active)
        elif src_node.type == "GROUP_INPUT" and group_stack:
            outer_nt, outer_group = group_stack[-1]
            outer_in = _match_socket(outer_group.inputs, src_sock.identifier, src_sock.name)
            if outer_in is not None and outer_in.is_linked:
                next_active = active_trees - {nt.as_pointer()}
                _trace_input_socket(outer_nt, outer_in, reachable, visited, group_stack[:-1], next_active)
        else:
            for inp in src_node.inputs:
                if inp.is_linked:
                    _trace_input_socket(nt, inp, reachable, visited, group_stack, active_trees)


def _collect_reachable_images(mat: bpy.types.Material, reachable: set[bpy.types.Image]) -> None:
    """Collect image textures reachable from active material outputs (and glTF Material Output)."""
    nt = mat.node_tree
    if nt is None:
        return
    roots = []
    seen_ptrs: set[int] = set()
    for target in ("EEVEE", "CYCLES", "ALL"):
        out_node = nt.get_output_node(target)
        if out_node is not None and out_node.as_pointer() not in seen_ptrs:
            seen_ptrs.add(out_node.as_pointer())
            roots.append(out_node)
    for node in nt.nodes:
        if (
            node.type == "GROUP"
            and not getattr(node, "mute", False)
            and getattr(node, "node_tree", None) is not None
            and node.node_tree.name == "glTF Material Output"
            and node.as_pointer() not in seen_ptrs
        ):
            seen_ptrs.add(node.as_pointer())
            roots.append(node)

    visited: set[tuple[tuple[int, ...], int, int, str]] = set()
    active_trees = frozenset({nt.as_pointer()})
    for root in roots:
        for inp in root.inputs:
            if inp.is_linked:
                _trace_input_socket(nt, inp, reachable, visited, (), active_trees)


def _armature_bones(ob: bpy.types.Object) -> tuple[int, int, str | None, int]:
    """Return (deform_bones, total_bones, arm_name, rigify_ctrl_bones) for the first valid Armature modifier."""
    arm = next((m.object for m in ob.modifiers if m.type == "ARMATURE" and m.object), None)
    if arm is None or arm.type != "ARMATURE":
        return 0, 0, None, 0
    bones = arm.data.bones
    deform = sum(1 for b in bones if b.use_deform)
    ctrl = sum(1 for b in bones if b.name.startswith(("ORG-", "MCH-")))
    return deform, len(bones), arm.name, ctrl


def _format_textures(imgs: set[bpy.types.Image]) -> tuple[list[dict], float]:
    tex_list = [
        {"name": img.name, "size": [int(img.size[0]), int(img.size[1])], "mb": round(_vram_bytes(img) / (1024**2), 2)}
        for img in sorted(imgs, key=lambda i: i.name)
    ]
    total_mb = round(sum(_vram_bytes(i) for i in imgs) / (1024**2), 2)
    return tex_list, total_mb


def _is_non_primary_deliverable(ob: bpy.types.Object) -> str | None:
    if bool(ob.get("is_preview_helper")) or _HELPER_RE.search(ob.name):
        return "helper"
    if bool(ob.get("generated_collider")) or _COLLIDER_RE.search(ob.name):
        return "collider"
    if any(c.name == "COL_Collision" or c.name.lower().endswith("_collision") for c in ob.users_collection):
        return "collider"
    if bool(ob.get("generated_lod")) or _LOD1_PLUS_RE.search(ob.name):
        return "lod"
    return None


def run(objects=None, budget=None, kind="auto"):
    bx.object_mode()
    if budget is not None and budget not in BUDGETS:
        raise ValueError(f"unknown budget {budget!r}; choose from {list(BUDGETS)}")
    if kind not in ("auto", "character", "prop"):
        raise ValueError(f"unknown kind {kind!r}; choose auto, character, or prop")

    raw_obs = bx.objects(objects, types=("MESH",))
    if objects is None:
        primary_obs = [o for o in raw_obs if _is_non_primary_deliverable(o) is None]
        if not primary_obs:
            primary_obs = [
                o for o in bpy.context.scene.objects
                if o is not None and o.type == "MESH" and o.visible_get() and _is_non_primary_deliverable(o) is None
            ]
        obs = primary_obs or raw_obs
    else:
        obs = raw_obs
    if not obs:
        raise ValueError("no mesh objects found")

    depsgraph = bpy.context.evaluated_depsgraph_get()
    per: dict[str, dict] = {}
    mats: set[bpy.types.Material] = set()
    reachable_imgs: set[bpy.types.Image] = set()
    all_imgs: set[bpy.types.Image] = set()
    visited_all_trees: set[int] = set()
    total_tris = total_verts = total_gpu_verts = total_unused_slots = 0
    max_deform_bones = max_total_bones = 0
    unextracted_rigs: dict[str, int] = {}
    has_armature = False

    for ob in obs:
        eval_ob = ob.evaluated_get(depsgraph)
        me = eval_ob.to_mesh()
        try:
            me.calc_loop_triangles()
            tris = len(me.loop_triangles)
            verts = len(me.vertices)
            gpu_verts = _gpu_split_verts_est(me)
            resolved = _resolved_materials(eval_ob, me)
            if me.polygons:
                mat_idx = [0] * len(me.polygons)
                me.polygons.foreach_get("material_index", mat_idx)
                used_indices = set(mat_idx)
            else:
                used_indices = set()
            used_mats = {
                resolved[i]
                for i in used_indices
                if i < len(resolved) and resolved[i] is not None
            }
            unused_slots = sum(1 for i in range(len(resolved)) if i not in used_indices)
            uv_maps = len(me.uv_layers)
        finally:
            eval_ob.to_mesh_clear()

        mats |= used_mats
        for mat in used_mats:
            _collect_reachable_images(mat, reachable_imgs)
            _collect_all_images(mat.node_tree, all_imgs, visited_all_trees)

        deform_b, total_b, arm_name, ctrl_b = _armature_bones(ob)
        if total_b > 0:
            has_armature = True
            max_deform_bones = max(max_deform_bones, deform_b)
            max_total_bones = max(max_total_bones, total_b)
            if ctrl_b > 0 and arm_name is not None:
                unextracted_rigs[arm_name] = ctrl_b

        per[ob.name] = {
            "tris": tris,
            "verts": verts,
            "gpu_verts_est": gpu_verts,
            "materials": len(used_mats),
            "unused_material_slots": unused_slots,
            "modifiers": [m.type for m in ob.modifiers],
            "uv_maps": uv_maps,
            "color_attributes": [a.name for a in getattr(ob.data, "color_attributes", ())],
            "has_custom_normals": bool(ob.data.has_custom_normals),
            "shape_keys": len(ob.data.shape_keys.key_blocks) if ob.data.shape_keys else 0,
        }
        total_tris += tris
        total_verts += verts
        total_gpu_verts += gpu_verts
        total_unused_slots += unused_slots

    resolved_kind = ("character" if has_armature else "prop") if kind == "auto" else kind
    tex_list, total_vram_mb = _format_textures(reachable_imgs)
    non_pot = [
        t["name"]
        for t in tex_list
        if t["size"][0] > 0 and t["size"][1] > 0 and not (_is_pot(t["size"][0]) and _is_pot(t["size"][1]))
    ]
    unused_imgs = all_imgs - reachable_imgs
    unused_tex_list, unused_vram_mb = _format_textures(unused_imgs)

    warnings: list[str] = []
    if non_pot:
        warnings.append(f"non-power-of-two deliverable textures (breaks mipmaps/BC7/ASTC): {non_pot}")
    for r_name, c_cnt in sorted(unextracted_rigs.items()):
        warnings.append(
            f"{r_name}: un-extracted Rigify control rig detected ({c_cnt} ORG-/MCH- bones); "
            "extract a clean deform skeleton via rigify_build.py --game-skeleton before export"
        )

    report = {
        "ok": True,
        "kind": resolved_kind,
        "objects": per,
        "total_tris": total_tris,
        "total_verts": total_verts,
        "total_gpu_verts_est": total_gpu_verts,
        "draw_calls_est": sum(p["materials"] or 1 for p in per.values()),
        "unique_materials": len(mats),
        "unused_material_slots_total": total_unused_slots,
        "textures": tex_list,
        "non_pot_textures": non_pot,
        "texture_vram_mb_uncompressed": total_vram_mb,
        "unused_textures": unused_tex_list,
        "unused_texture_vram_mb_uncompressed": unused_vram_mb,
        "bones": max_deform_bones,
        "total_bones": max_total_bones,
        "warnings": warnings,
    }

    if budget:
        lim = BUDGETS[budget]
        tri_cap = lim["char_tris"] if resolved_kind == "character" else lim["prop_tris"]
        over: list[str] = []
        if total_tris > tri_cap:
            over.append(f"tris {total_tris} > {tri_cap}")
        if len(mats) > lim["materials"]:
            over.append(f"materials {len(mats)} > {lim['materials']} (merge or atlas)")
        oversized = [t["name"] for t in tex_list if max(t["size"], default=0) > lim["tex"]]
        if oversized:
            over.append(f"textures > {lim['tex']}px: {oversized}")
        if lim["bones"] and max_deform_bones > lim["bones"]:
            over.append(f"bones {max_deform_bones} > {lim['bones']}")
        report["budget"] = {"name": budget, "limits": lim, "over": over, "pass": not over}

    return report


if __name__ == "__main__":
    p = bx.add_common(bx.parser(__doc__), save=False)
    p.add_argument("--budget", choices=list(BUDGETS), default=None, help="reference tier to audit against")
    p.add_argument("--kind", choices=("auto", "character", "prop"), default="auto", help="asset category override")
    bx.cli(run, p)
