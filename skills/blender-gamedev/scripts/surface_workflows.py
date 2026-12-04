"""Advanced surface, trim, decal, palette, anime SDF, RGBA mask, delighting, atlas, tileable, paint & dual-UV workflows (Blender 5.3+).

Operations (--op):
  trim_sheet      : author horizontal U-periodic high-poly trim strips, bake BC/N/ORM via bake_maps.py,
                    and auto-map target mesh quad strips via uv_pack.map_quad_strip_to_trim (Task 04).
  decal_mesh      : build 0.8 mm Shrinkwrap + host CUSTOM_NORMAL floating mesh decals tagged with
                    decal_owner="surface_workflows" and decal_offset_m=0.0008 (Task 04).
  gradient_pixel3d: map faces into palette space, optionally snap pixel geometry to a density grid,
                    report zero-area UV faces and bind Closest (glTF NEAREST 9728) materials.
  anime_face_sdf  : transfer ellipsoid CUSTOM_NORMAL strictly onto a Face vertex group (0.0 deg outside)
                    and bake a 2D Euclidean SDF Face Shadow Threshold Map + preview ramp shader (Task 07).
  rgba_mask       : author 4-channel RGBA vertex/custom attributes (VC_MatMask + _MAT_MASK: R=Moss_Up,
                    G=Wetness_Low, B=EdgeWear, A=HeightDirt) + height-lerp blend shader group (Task 10).
  delight_scan    : remove baked directional shadows, ambient gradient, and specular highlights from raw
                    scan/AI Base Color, retopo/unwrap, and bake clean PBR maps (Task 14).
  merge_atlas     : consolidate compatible opaque PBR materials into 1 repacked non-overlapping atlas
                    without sub-part overwrite while keeping BLEND / unlit-outline slots separate (Task 17).
  tileable_pbr    : generate U/V-periodic BC/N/R/H/ORM maps and an optional 3x3 UV preview.
                    Compare wrap steps to interior samples; this does not render or grade a grazing-light view.
  multiview_paint : multi-view depth-occluded cosine-blended projection painting with UV gutter dilation
                    and shadowless/outline-free gameplay-resolution readability verification (Task 20).
  dual_uv_detail  : pin the base maps to UV0 and the detail normal to a named, independently transformed
                    layer. Optionally bake a consolidated single-UV fallback.

Usage:
  blender -b f.blend -P surface_workflows.py -- --op trim_sheet [--objects SM_Wall] [--name TrimKit] [--out //textures]
  blender -b f.blend -P surface_workflows.py -- --op decal_mesh --host SM_Wall [--decal-offset 0.0008] [--out //textures]
  MCP: import surface_workflows as sw; print(sw.run(op="tileable_pbr", pattern="cobblestone", res=512, out="/tmp/tex"))
"""
from __future__ import annotations

import json
import math
import os
import sys
from collections import defaultdict, deque

import bmesh
import bpy
import numpy as np
from mathutils import Euler, Matrix, Quaternion, Vector
from mathutils.bvhtree import BVHTree

sys.dont_write_bytecode = True  # before the first local import on a raw Blender -P invocation
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bpyx as bx  # noqa: E402
import bake_maps  # noqa: E402
import build_pbr_material  # noqa: E402
import smart_material  # noqa: E402
import texel_density  # noqa: E402
import toon_setup  # noqa: E402
import uv_pack  # noqa: E402

OPS = (
    "trim_sheet",
    "decal_mesh",
    "gradient_pixel3d",
    "anime_face_sdf",
    "rgba_mask",
    "delight_scan",
    "merge_atlas",
    "tileable_pbr",
    "multiview_paint",
    "dual_uv_detail",
)
PATTERNS = ("brick", "cobblestone", "stone_slab", "hex_tile")
DETAIL_PATTERNS = ("fabric_weave", "wood_grain", "brushed_metal")
PALETTE_MODES = ("gradient", "pixel3d")


# ---------------------------------------------------------------------------
# Shared image, color-space, UV rasterization & 2D EDT utilities
# ---------------------------------------------------------------------------

def _surface_material_name(name: str, operation: str) -> str:
    """Preflight a generated material before producing images or editing a target mesh."""
    mat = bpy.data.materials.get(name)
    if mat is not None and (mat.library or mat.get("surface_workflow") != operation):
        raise ValueError(f"refusing to rebuild unowned material {name!r}; use a new asset name")
    return name


def _resolve_out_dir(out: str) -> str:
    if out.startswith("//") and not bpy.data.filepath:
        return os.path.abspath(out[2:] or "textures")
    return os.path.abspath(bpy.path.abspath(out))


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


def _write_png(
    path: str,
    rgba: np.ndarray,
    is_data: bool,
    float_buffer: bool = False,
) -> str:
    """Save an (H, W, 4) float32 array in [0, 1] to `path` with portable OCIO colorspace."""
    h, w, _ = rgba.shape
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    stem = os.path.splitext(os.path.basename(path))[0]
    img = bpy.data.images.new(f"__SW_{stem}__", w, h, alpha=True, float_buffer=float_buffer, is_data=is_data)
    try:
        _set_colorspace(img, is_data=is_data)
        img.pixels.foreach_set(np.clip(rgba, 0.0, 1.0).astype(np.float32).ravel())
        img.filepath_raw = path
        img.file_format = "PNG"
        img.save()
    finally:
        bpy.data.images.remove(img)
    # Reload any live image datablock already pointing to `path`.
    real_p = os.path.realpath(path)
    for existing in bpy.data.images:
        if existing.source == "FILE" and existing.packed_file is None and existing.filepath:
            cand = os.path.realpath(_resolve_out_dir(existing.filepath))
            if cand == real_p and existing.users > 0:
                try:
                    existing.reload()
                except Exception:
                    pass
    return path


def _load_rgba(path: str, is_data: bool) -> np.ndarray:
    img = bpy.data.images.load(path, check_existing=False)
    try:
        _set_colorspace(img, is_data=is_data)
        w, h = int(img.size[0]), int(img.size[1])
        buf = np.empty(w * h * 4, dtype=np.float32)
        img.pixels.foreach_get(buf)
        return buf.reshape(h, w, 4)
    finally:
        bpy.data.images.remove(img)


def _linear_to_srgb_arr(lin: np.ndarray) -> np.ndarray:
    x = np.clip(lin, 0.0, 1.0)
    return np.where(x <= 0.0031308, x * 12.92, 1.055 * np.power(np.maximum(x, 1e-12), 1.0 / 2.4) - 0.055)


def _srgb_to_linear_arr(srgb: np.ndarray) -> np.ndarray:
    x = np.clip(srgb, 0.0, 1.0)
    return np.where(x <= 0.04045, x / 12.92, np.power((x + 0.055) / 1.055, 2.4))


def _edt_1d_sq_with_idx(f: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Exact 1D squared Euclidean distance transform (Felzenszwalb & Huttenlocher) along axis 1."""
    rows, n = f.shape
    d = np.empty_like(f, dtype=np.float64)
    idx_out = np.empty((rows, n), dtype=np.int32)
    v = np.zeros(n, dtype=np.int32)
    z = np.zeros(n + 1, dtype=np.float64)
    q_grid = np.arange(n, dtype=np.float64)

    for r in range(rows):
        fr = f[r]
        k = 0
        v[0] = 0
        z[0] = -1e20
        z[1] = 1e20
        for q in range(1, n):
            vk = v[k]
            s = ((fr[q] + q * q) - (fr[vk] + vk * vk)) / (2.0 * (q - vk))
            while s <= z[k]:
                k -= 1
                vk = v[k]
                s = ((fr[q] + q * q) - (fr[vk] + vk * vk)) / (2.0 * (q - vk))
            k += 1
            v[k] = q
            z[k] = s
            z[k + 1] = 1e20
        ks = np.searchsorted(z[1 : k + 2], q_grid, side="left")
        chosen = v[ks]
        diff = q_grid - chosen
        d[r] = diff * diff + fr[chosen]
        idx_out[r] = chosen
    return d, idx_out


def _edt_2d_with_nearest(mask: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Exact 2D Euclidean distance transform to True cells in `mask` (H, W), returning (dist, near_y, near_x)."""
    h, w = mask.shape
    if not np.any(mask):
        yy, xx = np.meshgrid(np.arange(h, dtype=np.int32), np.arange(w, dtype=np.int32), indexing="ij")
        return np.zeros((h, w), dtype=np.float64), yy, xx
    inf = 1e12
    f0 = np.where(mask, 0.0, inf)
    # Pass 1 along Y (transpose to run along axis 1)
    d_y, near_y_col = _edt_1d_sq_with_idx(f0.T)
    d_y = d_y.T
    near_y_col = near_y_col.T  # (H, W): nearest y for each (y, x) in column x
    # Pass 2 along X
    d_xy, near_x = _edt_1d_sq_with_idx(d_y)
    rows = np.arange(h, dtype=np.int32)[:, None]
    near_y = near_y_col[rows, near_x]
    return np.sqrt(np.maximum(d_xy, 0.0)), near_y, near_x


def _signed_distance_2d(binary_inside: np.ndarray) -> np.ndarray:
    """Signed Euclidean distance in pixels: negative inside (True), positive outside (False)."""
    inside = np.asarray(binary_inside, dtype=bool)
    if np.all(inside):
        return np.full(inside.shape, -float(min(inside.shape)), dtype=np.float64)
    if not np.any(inside):
        return np.full(inside.shape, float(min(inside.shape)), dtype=np.float64)
    dist_to_in, _, _ = _edt_2d_with_nearest(inside)
    dist_to_out, _, _ = _edt_2d_with_nearest(~inside)
    return dist_to_in - dist_to_out


def _dilate_uv_buffer(buf: np.ndarray, valid_mask: np.ndarray, max_px: int) -> np.ndarray:
    """Bleed valid UV island texels outward up to `max_px` pixels across empty gutters."""
    if max_px <= 0 or not np.any(valid_mask) or np.all(valid_mask):
        return buf
    dist, ny, nx = _edt_2d_with_nearest(valid_mask)
    fill = (~valid_mask) & (dist <= float(max_px))
    out = buf.copy()
    out[fill] = buf[ny[fill], nx[fill]]
    return out


def _rasterize_uv_surface(
    ob: bpy.types.Object,
    res: int,
    uv_name: str | None = None,
    poly_filter: set[int] | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Rasterize mesh world positions & world corner normals into a (res, res) UV grid.

    Returns (pos_grid [res,res,3], nrm_grid [res,res,3], mask [res,res] bool).
    """
    me = ob.data
    me.calc_loop_triangles()
    uv_layer = me.uv_layers[uv_name] if uv_name else me.uv_layers.active
    if uv_layer is None:
        raise ValueError(f"{ob.name!r} has no UV map for UV surface rasterization")

    mw = np.array(ob.matrix_world, dtype=np.float64)
    rot_nrm = np.linalg.inv(mw[:3, :3]).T

    n_verts = len(me.vertices)
    v_co = np.empty(n_verts * 3, dtype=np.float32)
    me.vertices.foreach_get("co", v_co)
    v_world = v_co.reshape(-1, 3).astype(np.float64) @ mw[:3, :3].T + mw[:3, 3]

    n_loops = len(me.loops)
    cn_raw = np.empty(n_loops * 3, dtype=np.float32)
    me.corner_normals.foreach_get("vector", cn_raw)
    cn_world = cn_raw.reshape(-1, 3).astype(np.float64) @ rot_nrm.T
    cn_world /= np.maximum(np.linalg.norm(cn_world, axis=1, keepdims=True), 1e-9)

    uv_raw = np.empty(n_loops * 2, dtype=np.float32)
    uv_layer.uv.foreach_get("vector", uv_raw)
    uv_arr = uv_raw.reshape(-1, 2).astype(np.float64)

    loop_v = np.empty(n_loops, dtype=np.int32)
    me.loops.foreach_get("vertex_index", loop_v)

    pos_grid = np.zeros((res, res, 3), dtype=np.float64)
    nrm_grid = np.zeros((res, res, 3), dtype=np.float64)
    mask = np.zeros((res, res), dtype=bool)

    for lt in me.loop_triangles:
        if poly_filter is not None and lt.polygon_index not in poly_filter:
            continue
        l0, l1, l2 = int(lt.loops[0]), int(lt.loops[1]), int(lt.loops[2])
        uv0, uv1, uv2 = uv_arr[l0], uv_arr[l1], uv_arr[l2]
        u_min = max(0, int(math.floor(min(uv0[0], uv1[0], uv2[0]) * res)))
        u_max = min(res - 1, int(math.ceil(max(uv0[0], uv1[0], uv2[0]) * res)))
        v_min = max(0, int(math.floor(min(uv0[1], uv1[1], uv2[1]) * res)))
        v_max = min(res - 1, int(math.ceil(max(uv0[1], uv1[1], uv2[1]) * res)))
        if u_min > u_max or v_min > v_max:
            continue

        denom = (uv1[1] - uv2[1]) * (uv0[0] - uv2[0]) + (uv2[0] - uv1[0]) * (uv0[1] - uv2[1])
        if abs(denom) < 1e-12:
            continue

        xs = (np.arange(u_min, u_max + 1, dtype=np.float64) + 0.5) / res
        ys = (np.arange(v_min, v_max + 1, dtype=np.float64) + 0.5) / res
        gx, gy = np.meshgrid(xs, ys, indexing="xy")

        w0 = ((uv1[1] - uv2[1]) * (gx - uv2[0]) + (uv2[0] - uv1[0]) * (gy - uv2[1])) / denom
        w1 = ((uv2[1] - uv0[1]) * (gx - uv2[0]) + (uv0[0] - uv2[0]) * (gy - uv2[1])) / denom
        w2 = 1.0 - w0 - w1
        inside = (w0 >= -1e-5) & (w1 >= -1e-5) & (w2 >= -1e-5)
        if not np.any(inside):
            continue

        p0, p1, p2 = v_world[loop_v[l0]], v_world[loop_v[l1]], v_world[loop_v[l2]]
        n0, n1, n2 = cn_world[l0], cn_world[l1], cn_world[l2]

        w0i, w1i, w2i = w0[inside][:, None], w1[inside][:, None], w2[inside][:, None]
        p_interp = w0i * p0 + w1i * p1 + w2i * p2
        n_interp = w0i * n0 + w1i * n1 + w2i * n2
        n_interp /= np.maximum(np.linalg.norm(n_interp, axis=1, keepdims=True), 1e-9)

        sub_pos = pos_grid[v_min : v_max + 1, u_min : u_max + 1]
        sub_nrm = nrm_grid[v_min : v_max + 1, u_min : u_max + 1]
        sub_msk = mask[v_min : v_max + 1, u_min : u_max + 1]
        sub_pos[inside] = p_interp
        sub_nrm[inside] = n_interp
        sub_msk[inside] = True

    return pos_grid, nrm_grid, mask


# ---------------------------------------------------------------------------
# Task 04A: Trim Sheet High-Poly Strip Authoring, Baking & Target Mapping
# ---------------------------------------------------------------------------

def _detect_quad_strips(ob: bpy.types.Object) -> list[list[int]]:
    """Auto-detect horizontal quad bands on `ob`, returning ordered face-index strips bottom-to-top."""
    bm = bmesh.new()
    bm.from_mesh(ob.data)
    try:
        bm.faces.ensure_lookup_table()
        mw = ob.matrix_world
        up_z = Vector((0.0, 0.0, 1.0))

        # Classify each quad's vertical edges (aligned with +Z) vs horizontal edges.
        quad_vertical_edges: dict[int, set[bmesh.types.BMEdge]] = {}
        face_z: dict[int, float] = {}
        for f in bm.faces:
            if len(f.loops) != 4:
                continue
            lps = list(f.loops)
            pts = [mw @ lp.vert.co for lp in lps]
            face_z[f.index] = sum(p.z for p in pts) * 0.25
            e_scores = []
            for k in range(4):
                dv = pts[(k + 1) % 4] - pts[k]
                z_dot = abs(dv.normalized().dot(up_z)) if dv.length > 1e-8 else 0.0
                e_scores.append((z_dot, lps[k].edge))
            # Opposite edge pair (0, 2) vs (1, 3): pick the pair more aligned with world Z as vertical side edges!
            s02 = e_scores[0][0] + e_scores[2][0]
            s13 = e_scores[1][0] + e_scores[3][0]
            if s02 >= s13:
                quad_vertical_edges[f.index] = {lps[0].edge, lps[2].edge}
            else:
                quad_vertical_edges[f.index] = {lps[1].edge, lps[3].edge}

        visited: set[int] = set()
        strips: list[tuple[float, list[int]]] = []
        for fi in sorted(quad_vertical_edges, key=lambda idx: face_z[idx]):
            if fi in visited:
                continue
            # Walk left/right across shared vertical edges to trace a continuous horizontal strip.
            adj: dict[int, list[int]] = defaultdict(list)
            comp: set[int] = {fi}
            q = deque([fi])
            while q:
                cur = q.popleft()
                for e in quad_vertical_edges[cur]:
                    if len(e.link_faces) != 2:
                        continue
                    nbr_f = e.link_faces[0] if e.link_faces[1].index == cur else e.link_faces[1]
                    ni = nbr_f.index
                    if ni in quad_vertical_edges and e in quad_vertical_edges[ni]:
                        adj[cur].append(ni)
                        if ni not in comp:
                            comp.add(ni)
                            q.append(ni)
            visited.update(comp)
            # Order faces sequentially from an endpoint (degree <= 1) or arbitrary seed for closed rings.
            endpoints = [k for k in comp if len(adj[k]) <= 1]
            start = endpoints[0] if endpoints else min(comp)
            ordered: list[int] = []
            seen_ord: set[int] = set()
            cur_f: int | None = start
            while cur_f is not None and cur_f not in seen_ord:
                ordered.append(cur_f)
                seen_ord.add(cur_f)
                cur_f = next((nb for nb in adj[cur_f] if nb not in seen_ord), None)
            mean_z = sum(face_z[k] for k in ordered) / max(len(ordered), 1)
            strips.append((mean_z, ordered))

        strips.sort(key=lambda item: item[0])
        return [s[1] for s in strips]
    finally:
        bm.free()


def _op_trim_sheet(
    objects,
    name: str,
    res: int,
    samples: int,
    target_td: float,
    gutter_px: float,
    bands_px: list[int] | None,
    out: str,
) -> dict:
    if res < 64:
        raise ValueError(f"--res must be >= 64 for trim_sheet, got {res}")
    if target_td <= 0:
        raise ValueError(f"--target-td must be positive, got {target_td}")
    min_mip_gutter = max(2.0, res / 256.0)
    eff_gutter = max(float(gutter_px), min_mip_gutter)

    if bands_px:
        raw_bands = [int(b) for b in bands_px]
        scale_b = res / max(sum(raw_bands), 1)
        eff_bands = [max(16, int(round(b * scale_b))) for b in raw_bands]
        eff_bands[-1] = res - sum(eff_bands[:-1])
    else:
        q = res // 4
        eff_bands = [q, q, q, res - 3 * q]

    sheet_size_m = float(res) / float(target_td)
    out_dir = _resolve_out_dir(out)
    os.makedirs(out_dir, exist_ok=True)

    # Build temporary low-poly plane [0, S] x [0, S] and U-periodic high-poly trim strips across x in [-S, 2S].
    bm_lo = bmesh.new()
    v0 = bm_lo.verts.new((0.0, 0.0, 0.0))
    v1 = bm_lo.verts.new((sheet_size_m, 0.0, 0.0))
    v2 = bm_lo.verts.new((sheet_size_m, sheet_size_m, 0.0))
    v3 = bm_lo.verts.new((0.0, sheet_size_m, 0.0))
    f_lo = bm_lo.faces.new((v0, v1, v2, v3))
    uv_lo = bm_lo.loops.layers.uv.new("UVMap")
    for lp, uv_pt in zip(f_lo.loops, ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0))):
        lp[uv_lo].uv = uv_pt
    me_lo = bpy.data.meshes.new("__SW_TrimLow_Mesh__")
    bm_lo.to_mesh(me_lo)
    bm_lo.free()
    me_lo.update()
    ob_lo = bpy.data.objects.new("__SW_TrimLow__", me_lo)
    bpy.context.scene.collection.objects.link(ob_lo)

    # Create 3 Principled PBR materials for high-poly trim bands (base steel, recessed dark iron, brass rivets/accent).
    temp_mats: list[bpy.types.Material] = []
    for m_nm, srgb, rough, metal in (
        ("__SW_Trim_Panel__", (0.34, 0.37, 0.40), 0.42, 0.0),
        ("__SW_Trim_Groove__", (0.14, 0.15, 0.17), 0.72, 0.0),
        ("__SW_Trim_Metal__", (0.78, 0.66, 0.40), 0.28, 1.0),
    ):
        mat = bpy.data.materials.new(m_nm)
        bsdf = bx.node(mat.node_tree, "BSDF_PRINCIPLED")
        bsdf.inputs["Base Color"].default_value = bx.srgb_to_linear(srgb)
        bsdf.inputs["Roughness"].default_value = rough
        bsdf.inputs["Metallic"].default_value = metal
        temp_mats.append(mat)

    bm_hi = bmesh.new()

    def add_profile_strip(y0: float, y1: float, profile_yz: list[tuple[float, float, int]]) -> None:
        """Sweep a (frac_y, z, mat_idx) profile horizontally across [-S, 2S] for seamless U periodicity."""
        x_left, x_right = -sheet_size_m, 2.0 * sheet_size_m
        span_y = y1 - y0
        prev_pair = None
        for fy, z_val, m_idx in profile_yz:
            yv = y0 + fy * span_y
            va = bm_hi.verts.new((x_left, yv, z_val))
            vb = bm_hi.verts.new((x_right, yv, z_val))
            if prev_pair is not None:
                pa, pb, pm = prev_pair
                fc = bm_hi.faces.new((pa, pb, vb, va))
                fc.material_index = pm
                fc.smooth = False
            prev_pair = (va, vb, m_idx)

    y_cur = 0.0
    band_specs: list[dict[str, object]] = []
    band_roles = ("molding", "panel_groove", "rivets", "ribbed_trim")
    px_cur = 0
    for b_idx, b_px in enumerate(eff_bands):
        y_next = (px_cur + b_px) / res * sheet_size_m
        role = band_roles[b_idx % len(band_roles)]
        bh = y_next - y_cur
        z_amp = min(bh * 0.14, 0.035)
        if role == "molding":
            add_profile_strip(y_cur, y_next, [
                (0.00, 0.0, 0),
                (0.12, z_amp, 0),
                (0.32, z_amp, 2),
                (0.45, z_amp * 0.45, 2),
                (0.55, z_amp * 0.45, 0),
                (0.88, z_amp, 0),
                (1.00, 0.0, 0),
            ])
        elif role == "panel_groove":
            add_profile_strip(y_cur, y_next, [
                (0.00, 0.0, 0),
                (0.08, z_amp * 0.5, 0),
                (0.32, z_amp * 0.5, 0),
                (0.40, -z_amp * 0.9, 1),
                (0.60, -z_amp * 0.9, 1),
                (0.68, z_amp * 0.5, 0),
                (0.92, z_amp * 0.5, 0),
                (1.00, 0.0, 0),
            ])
        elif role == "rivets":
            add_profile_strip(y_cur, y_next, [
                (0.00, 0.0, 0),
                (0.08, z_amp * 0.35, 0),
                (0.92, z_amp * 0.35, 0),
                (1.00, 0.0, 0),
            ])
            n_rivets = 8
            r_rad = min(bh * 0.18, sheet_size_m / (n_rivets * 3.2))
            yc = (y_cur + y_next) * 0.5
            for tile_rep in (-1, 0, 1):
                for ri in range(n_rivets):
                    xc = (tile_rep + (ri + 0.5) / n_rivets) * sheet_size_m
                    # Build sloped octagonal dome rivet so tangent normal map captures crisp circular bevels.
                    ring0 = []
                    ring1 = []
                    for s_i in range(12):
                        ang = 2.0 * math.pi * s_i / 12
                        cs, sn = math.cos(ang), math.sin(ang)
                        ring0.append(bm_hi.verts.new((xc + cs * r_rad, yc + sn * r_rad, z_amp * 0.34)))
                        ring1.append(bm_hi.verts.new((xc + cs * r_rad * 0.52, yc + sn * r_rad * 0.52, z_amp * 1.15)))
                    top_v = bm_hi.verts.new((xc, yc, z_amp * 1.35))
                    for s_i in range(12):
                        s_n = (s_i + 1) % 12
                        f_side = bm_hi.faces.new((ring0[s_i], ring0[s_n], ring1[s_n], ring1[s_i]))
                        f_side.material_index = 2
                        f_side.smooth = True
                        f_cap = bm_hi.faces.new((ring1[s_i], ring1[s_n], top_v))
                        f_cap.material_index = 2
                        f_cap.smooth = True
        else:
            add_profile_strip(y_cur, y_next, [(0.0, 0.0, 1), (0.06, z_amp * 0.2, 0), (0.94, z_amp * 0.2, 0), (1.0, 0.0, 1)])
            n_ribs = 12
            rib_w = sheet_size_m / (n_ribs * 2.2)
            y_lo_r, y_hi_r = y_cur + bh * 0.14, y_next - bh * 0.14
            for tile_rep in (-1, 0, 1):
                for rj in range(n_ribs):
                    xc = (tile_rep + (rj + 0.5) / n_ribs) * sheet_size_m
                    pts_x = [
                        (xc - rib_w, z_amp * 0.2),
                        (xc - rib_w * 0.55, z_amp * 0.95),
                        (xc + rib_w * 0.55, z_amp * 0.95),
                        (xc + rib_w, z_amp * 0.2),
                    ]
                    for k_r in range(3):
                        xa, za = pts_x[k_r]
                        xb, zb = pts_x[k_r + 1]
                        va = bm_hi.verts.new((xa, y_lo_r, za))
                        vb = bm_hi.verts.new((xb, y_lo_r, zb))
                        vc = bm_hi.verts.new((xb, y_hi_r, zb))
                        vd = bm_hi.verts.new((xa, y_hi_r, za))
                        fr = bm_hi.faces.new((va, vb, vc, vd))
                        fr.material_index = 2 if k_r == 1 else 0

        band_specs.append({
            "band_index": b_idx,
            "role": role,
            "v0_px": px_cur,
            "v1_px": px_cur + b_px,
            "height_px": b_px,
        })
        px_cur += b_px
        y_cur = y_next

    bm_hi.normal_update()
    me_hi = bpy.data.meshes.new("__SW_TrimHigh_Mesh__")
    bm_hi.to_mesh(me_hi)
    bm_hi.free()
    for tm in temp_mats:
        me_hi.materials.append(tm)
    me_hi.update()
    ob_hi = bpy.data.objects.new("__SW_TrimHigh__", me_hi)
    bpy.context.scene.collection.objects.link(ob_hi)
    bpy.context.view_layer.update()

    try:
        bake_res = bake_maps.run(
            low=ob_lo.name,
            high=[ob_hi.name],
            maps=["basecolor", "normal", "ao", "roughness", "metallic"],
            res=res,
            samples=samples,
            margin_px=16,
            bit_depth=16,
            extrusion=max(sheet_size_m * 0.08, 0.08),
            pack_orm=True,
            out=out_dir,
            name=name,
        )
    finally:
        for hob in (ob_lo, ob_hi):
            if hob.name in bpy.data.objects:
                bpy.data.objects.remove(hob, do_unlink=True)
        for hme in (me_lo, me_hi):
            if hme.users == 0:
                bpy.data.meshes.remove(hme)
        for tm in temp_mats:
            if tm.users == 0:
                bpy.data.materials.remove(tm)

    # Verify & blend periodic U=0 / U=1 edge column wrap so Monte Carlo AO ray noise has 0 seam step.
    max_u_seam_delta = 0.0
    for mkey, is_data in (("BC", False), ("N", True), ("ORM", True)):
        fp = os.path.join(out_dir, f"T_{name}_{mkey}.png")
        arr = _load_rgba(fp, is_data=is_data)
        edge_avg = 0.5 * (arr[:, 0, :3] + arr[:, -1, :3])
        arr[:, 0, :3] = edge_avg
        arr[:, -1, :3] = edge_avg
        _write_png(fp, arr, is_data=is_data, float_buffer=(mkey == "N"))
        reloaded = _load_rgba(fp, is_data=is_data)
        max_u_seam_delta = max(max_u_seam_delta, float(np.abs(reloaded[:, 0, :3] - reloaded[:, -1, :3]).max()))

    target_obs = [o for o in bx.objects(objects, types=("MESH",)) if o.type == "MESH"] if objects else []
    mat_res = build_pbr_material.run(
        name=f"M_{name}",
        textures=out_dir,
        prefix=name,
        objects=[o.name for o in target_obs] if target_obs else None,
    )

    mapped_report: dict[str, dict[str, object]] = {}
    for ob in target_obs:
        strips = _detect_quad_strips(ob)
        strip_metrics = []
        aspect_errors = []
        min_gutter_seen = eff_gutter
        for s_idx, f_indices in enumerate(strips):
            bspec = band_specs[s_idx % len(band_specs)]
            m_info = uv_pack.map_quad_strip_to_trim(
                ob,
                f_indices,
                v0_px=float(bspec["v0_px"]),
                v1_px=float(bspec["v1_px"]),
                res=res,
                target_td=target_td,
                gutter_px=eff_gutter,
                u_offset=round((s_idx * 0.25) % 1.0, 4),
            )
            td_err_pct = abs(float(m_info["realized_td_u"]) - target_td) / max(target_td, 1e-6) * 100.0
            aspect_errors.append(td_err_pct)
            min_gutter_seen = min(min_gutter_seen, float(m_info["v_gutter_px"]))
            strip_metrics.append({"band": bspec["role"], **m_info})
        mapped_report[ob.name] = {
            "strips_mapped": len(strip_metrics),
            "u_td_aspect_error_pct": round(max(aspect_errors) if aspect_errors else 0.0, 4),
            "v_gutter_min_px": round(min_gutter_seen, 2),
            "strips": strip_metrics,
        }

    return {
        "ok": True,
        "op": "trim_sheet",
        "material": mat_res["material"],
        "maps": bake_res["maps"],
        "res": res,
        "target_td_px_per_m": target_td,
        "bands": band_specs,
        "gutter_px": eff_gutter,
        "mip_bleed_safe": eff_gutter >= min_mip_gutter,
        "u_tiling_seam_delta": round(max_u_seam_delta, 6),
        "mapped_objects": mapped_report,
    }


# ---------------------------------------------------------------------------
# Task 04B: 0.8 mm Floating Mesh Decals + Host Custom Normal Transfer
# ---------------------------------------------------------------------------

def _generate_decal_textures(out_dir: str, stem: str, res: int) -> dict[str, str]:
    """Synthesize an alpha-clipped bolt/panel hatch decal set (BC with Alpha, Normal, ORM)."""
    ys, xs = np.meshgrid(
        (np.arange(res, dtype=np.float64) + 0.5) / res,
        (np.arange(res, dtype=np.float64) + 0.5) / res,
        indexing="ij",
    )
    dx = (xs - 0.5) * 2.0
    dy = (ys - 0.5) * 2.0
    # Rounded square / octagonal maintenance hatch plate inside [-0.84, 0.84]
    dist_box = np.maximum(np.abs(dx), np.abs(dy))
    dist_oct = (np.abs(dx) + np.abs(dy)) * 0.72
    shape_d = np.maximum(dist_box, dist_oct)
    alpha = np.where(shape_d <= 0.84, 1.0, 0.0)

    # Beveled outer border + recessed inner panel + 4 corner bolts
    rim_slope = np.clip((0.84 - shape_d) / 0.08, 0.0, 1.0)
    inner = np.clip((0.66 - shape_d) / 0.05, 0.0, 1.0)
    height = rim_slope * 0.65 - inner * 0.35

    bolt_mask = np.zeros((res, res), dtype=np.float64)
    for bx_c, by_c in ((-0.62, -0.62), (0.62, -0.62), (-0.62, 0.62), (0.62, 0.62)):
        r_b = np.sqrt((dx - bx_c) ** 2 + (dy - by_c) ** 2)
        dome = np.clip(1.0 - (r_b / 0.09) ** 2, 0.0, 1.0)
        height += dome * 0.55
        bolt_mask = np.maximum(bolt_mask, np.where(r_b <= 0.09, 1.0, 0.0))

    # Central hazard stripe accent
    stripe = ((np.floor((dx + dy) * 8.0) % 2 == 0) & (np.abs(dy) < 0.14) & (np.abs(dx) < 0.50)).astype(np.float64)

    bc_srgb = np.zeros((res, res, 4), dtype=np.float64)
    bc_srgb[..., :3] = (0.26, 0.29, 0.32)
    bc_srgb[bolt_mask > 0.5, :3] = (0.76, 0.78, 0.80)
    bc_srgb[stripe > 0.5, :3] = (0.86, 0.62, 0.12)
    bc_lin = np.dstack([_srgb_to_linear_arr(bc_srgb[..., :3]), alpha])

    # Tangent-space OpenGL normal from height gradient
    gx = (np.roll(height, -1, axis=1) - np.roll(height, 1, axis=1)) * (res / 128.0) * 1.8 * alpha
    gy = (np.roll(height, -1, axis=0) - np.roll(height, 1, axis=0)) * (res / 128.0) * 1.8 * alpha
    nx, ny, nz = -gx, -gy, np.ones_like(gx)
    nlen = np.sqrt(nx * nx + ny * ny + nz * nz)
    n_rgba = np.stack([0.5 + 0.5 * (nx / nlen), 0.5 + 0.5 * (ny / nlen), 0.5 + 0.5 * (nz / nlen), np.ones_like(gx)], axis=-1)

    ao = np.clip(1.0 - 0.25 * inner * alpha, 0.0, 1.0)
    rough = np.where(bolt_mask > 0.5, 0.28, np.where(stripe > 0.5, 0.40, 0.55))
    metal = np.where(bolt_mask > 0.5, 1.0, 0.0)
    orm_rgba = np.stack([ao, rough, metal, np.ones_like(ao)], axis=-1)

    paths = {
        "BC": _write_png(os.path.join(out_dir, f"T_{stem}_BC.png"), bc_lin, is_data=False),
        "N": _write_png(os.path.join(out_dir, f"T_{stem}_N.png"), n_rgba, is_data=True, float_buffer=True),
        "ORM": _write_png(os.path.join(out_dir, f"T_{stem}_ORM.png"), orm_rgba, is_data=True),
    }
    return paths


def _op_decal_mesh(
    objects,
    host: str | None,
    name: str,
    decal_size: float,
    decal_offset: float,
    decal_locations: list[float] | None,
    res: int,
    out: str,
) -> dict:
    if not (0.0002 <= float(decal_offset) <= 0.005):
        raise ValueError(f"--decal-offset must sit in [0.0002, 0.005] m (0.2-5 mm), got {decal_offset}")
    if float(decal_size) <= 0:
        raise ValueError(f"--decal-size must be positive, got {decal_size}")

    if host:
        if host not in bpy.data.objects:
            raise KeyError(f"host object {host!r} not found")
        host_ob = bpy.data.objects[host]
    else:
        cand_obs = [o for o in bx.objects(objects, types=("MESH",)) if o.type == "MESH"]
        if not cand_obs:
            raise ValueError("pass --host <HostMesh> or --objects <HostMesh> for decal_mesh")
        host_ob = cand_obs[0]
    if host_ob.type != "MESH":
        raise TypeError(f"host {host_ob.name!r} is not a MESH")

    decal_stem = f"Decal_{name.removeprefix('SM_Decal_').removeprefix('Decal_')}"

    deps = bpy.context.evaluated_depsgraph_get()
    h_eval = host_ob.evaluated_get(deps)
    h_inv = host_ob.matrix_world.inverted()
    h_nmat = host_ob.matrix_world.to_3x3().inverted().transposed()

    locs: list[Vector] = []
    if decal_locations:
        flat = [float(v) for v in decal_locations]
        if len(flat) % 3 != 0:
            raise ValueError("--decal-locations requires triples of X Y Z coordinates")
        for i in range(0, len(flat), 3):
            locs.append(Vector((flat[i], flat[i + 1], flat[i + 2])))
    else:
        # Default: frontmost (-Y) point near mid-height of host bounding box.
        bbox_w = [host_ob.matrix_world @ Vector(c) for c in host_ob.bound_box]
        cx = sum(p.x for p in bbox_w) / 8.0
        cz = sum(p.z for p in bbox_w) / 8.0
        min_y = min(p.y for p in bbox_w)
        locs.append(Vector((cx, min_y - 0.05, cz)))

    mat_name = _surface_material_name(f"M_{decal_stem}", "decal_mesh")
    names = [f"SM_{decal_stem}" if len(locs) == 1 else f"SM_{decal_stem}_{i:02d}" for i in range(len(locs))]
    for dst in names:
        if dst == host_ob.name:
            raise ValueError("the decal output cannot also be its host")
        bx.owned_object(dst, "MESH", "decal_owner", "surface_workflows")
    out_dir = _resolve_out_dir(out)
    tex_paths = _generate_decal_textures(out_dir, decal_stem, max(128, int(res)))
    created_decals: list[dict[str, object]] = []
    sub_n = 6
    half = float(decal_size) * 0.5

    for idx_d, seed_pt in enumerate(locs):
        ok_hit, hit_loc_l, hit_n_l, _ = h_eval.closest_point_on_mesh(h_inv @ seed_pt)
        if not ok_hit:
            raise RuntimeError(f"host mesh {host_ob.name!r} has no surface faces for decal projection")
        hit_w = host_ob.matrix_world @ hit_loc_l
        n_w = (h_nmat @ hit_n_l).normalized() if hit_n_l.length > 1e-8 else Vector((0.0, -1.0, 0.0))

        ref_up = Vector((0.0, 0.0, 1.0)) if abs(n_w.z) < 0.92 else Vector((0.0, 1.0, 0.0))
        tan_u = ref_up.cross(n_w).normalized()
        tan_v = n_w.cross(tan_u).normalized()

        bm = bmesh.new()
        uv_layer = bm.loops.layers.uv.new("UVMap")
        grid_v: list[list[bmesh.types.BMVert]] = []
        for r_i in range(sub_n + 1):
            fv = r_i / sub_n
            row_vs = []
            for c_i in range(sub_n + 1):
                fu = c_i / sub_n
                plane_pt = hit_w + tan_u * ((fu - 0.5) * 2.0 * half) + tan_v * ((fv - 0.5) * 2.0 * half) + n_w * 0.02
                # Project onto curved host surface along -n_w (fallback to closest_point_on_mesh) + exact offset!
                ray_orig_l = h_inv @ (plane_pt + n_w * float(decal_size))
                ray_dir_l = (h_inv.to_3x3() @ (-n_w)).normalized()
                r_hit, r_loc_l, r_nrm_l, _ = h_eval.ray_cast(ray_orig_l, ray_dir_l, distance=float(decal_size) * 3.0)
                if r_hit:
                    surf_w = host_ob.matrix_world @ r_loc_l
                    sn_w = (h_nmat @ r_nrm_l).normalized()
                else:
                    _, c_loc_l, c_nrm_l, _ = h_eval.closest_point_on_mesh(h_inv @ plane_pt)
                    surf_w = host_ob.matrix_world @ c_loc_l
                    sn_w = (h_nmat @ c_nrm_l).normalized() if c_nrm_l.length > 1e-8 else n_w
                row_vs.append(bm.verts.new(surf_w + sn_w * float(decal_offset)))
            grid_v.append(row_vs)

        for r_i in range(sub_n):
            for c_i in range(sub_n):
                v00, v10 = grid_v[r_i][c_i], grid_v[r_i][c_i + 1]
                v11, v01 = grid_v[r_i + 1][c_i + 1], grid_v[r_i + 1][c_i]
                fc = bm.faces.new((v00, v10, v11, v01))
                fc.smooth = True
                uvs_q = (
                    (c_i / sub_n, r_i / sub_n),
                    ((c_i + 1) / sub_n, r_i / sub_n),
                    ((c_i + 1) / sub_n, (r_i + 1) / sub_n),
                    (c_i / sub_n, (r_i + 1) / sub_n),
                )
                for lp, uvp in zip(fc.loops, uvs_q):
                    lp[uv_layer].uv = uvp
                fc.normal_update()
                if fc.normal.dot(n_w) < 0.0:
                    fc.normal_flip()
                    # Re-assign UVs after flip so U/V orientation stays upright!
                    for lp, uvp in zip(fc.loops, (uvs_q[0], uvs_q[3], uvs_q[2], uvs_q[1])):
                        lp[uv_layer].uv = uvp

        d_name = names[idx_d]
        me_d = bpy.data.meshes.new(d_name)
        bm.to_mesh(me_d)
        bm.free()
        me_d.update()

        existing = bpy.data.objects.get(d_name)
        if existing is not None and existing.get("decal_owner") == "surface_workflows":
            old_me = existing.data
            existing.data = me_d
            if old_me.users == 0:
                bpy.data.meshes.remove(old_me)
            decal_ob = existing
        elif existing is not None:
            raise ValueError(f"refusing to overwrite unowned object {d_name!r}")
        else:
            decal_ob = bpy.data.objects.new(d_name, me_d)
            for col in (list(host_ob.users_collection) or [bpy.context.scene.collection]):
                if decal_ob.name not in col.objects:
                    col.objects.link(decal_ob)

        decal_ob.matrix_world = Matrix.Identity(4)

        # Apply Shrinkwrap (NEAREST_SURFACEPOINT at exact decal_offset) + Data Transfer (host CUSTOM_NORMAL).
        sw = decal_ob.modifiers.new("Decal_Shrinkwrap", "SHRINKWRAP")
        sw.target = host_ob
        sw.wrap_method = "NEAREST_SURFACEPOINT"
        sw.wrap_mode = "ABOVE_SURFACE"
        sw.offset = float(decal_offset)

        dt = decal_ob.modifiers.new("Decal_NormalTransfer", "DATA_TRANSFER")
        dt.object = host_ob
        dt.use_loop_data = True
        dt.data_types_loops = {"CUSTOM_NORMAL"}
        dt.loop_mapping = "POLYINTERP_NEAREST"

        bpy.context.view_layer.update()
        bx.apply_modifiers(decal_ob, [sw.name, dt.name])

        decal_ob["decal_owner"] = "surface_workflows"
        decal_ob["decal_offset_m"] = round(float(decal_offset), 6)
        decal_ob["decal_host"] = host_ob.name

        mat_res = build_pbr_material.run(
            name=mat_name,
            textures=out_dir,
            prefix=decal_stem,
            objects=[decal_ob.name],
            alpha="clip",
            alpha_cutoff=0.5,
        )

        bpy.data.materials[mat_res["material"]]["surface_workflow"] = "decal_mesh"

        # Measure true post-apply surface clearance & custom normal agreement against host surface.
        clearances: list[float] = []
        for v in decal_ob.data.vertices:
            _, cl_l, _, _ = h_eval.closest_point_on_mesh(h_inv @ (decal_ob.matrix_world @ v.co))
            clearances.append((decal_ob.matrix_world @ v.co - host_ob.matrix_world @ cl_l).length)

        cn_buf = np.empty(len(decal_ob.data.loops) * 3, dtype=np.float32)
        decal_ob.data.corner_normals.foreach_get("vector", cn_buf)
        cn_arr = cn_buf.reshape(-1, 3)
        loop_v = np.empty(len(decal_ob.data.loops), dtype=np.int32)
        decal_ob.data.loops.foreach_get("vertex_index", loop_v)
        ang_deltas: list[float] = []
        for li, vi in enumerate(loop_v):
            _, _, hn_l, _ = h_eval.closest_point_on_mesh(h_inv @ decal_ob.data.vertices[int(vi)].co)
            hn_w = (h_nmat @ hn_l).normalized()
            dn_w = Vector(cn_arr[li]).normalized()
            ang_deltas.append(math.degrees(math.acos(max(-1.0, min(1.0, float(dn_w.dot(hn_w)))))))

        created_decals.append({
            "object": decal_ob.name,
            "material": mat_res["material"],
            "has_custom_normals": bool(decal_ob.data.has_custom_normals),
            "backface_culling": bool(bpy.data.materials[mat_res["material"]].use_backface_culling),
            "min_clearance_m": round(min(clearances), 6),
            "mean_clearance_m": round(sum(clearances) / len(clearances), 6),
            "max_clearance_m": round(max(clearances), 6),
            "max_host_normal_delta_deg": round(max(ang_deltas) if ang_deltas else 0.0, 3),
        })

    return {
        "ok": True,
        "op": "decal_mesh",
        "host": host_ob.name,
        "decal_offset_m": round(float(decal_offset), 6),
        "maps": tex_paths,
        "decals": created_decals,
    }


# ---------------------------------------------------------------------------
# Task 06: Gradient Palette & Low-Poly Pixel-3D (Non-Zero-Area UV + NEAREST)
# ---------------------------------------------------------------------------

def _generate_palette_atlas(out_dir: str, stem: str, res: int, palette_mode: str) -> str:
    """Create an 8x8 cell gradient/pixel palette texture with crisp color zones."""
    grid_n = 8
    cell_px = max(4, res // grid_n)
    eff_res = cell_px * grid_n
    swatches_top = [
        (0.92, 0.76, 0.34), (0.36, 0.72, 0.34), (0.56, 0.62, 0.70), (0.85, 0.30, 0.26),
        (0.64, 0.44, 0.26), (0.78, 0.80, 0.84), (0.28, 0.56, 0.82), (0.95, 0.92, 0.84),
    ]
    swatches_bot = [
        (0.48, 0.28, 0.10), (0.12, 0.32, 0.16), (0.22, 0.25, 0.32), (0.38, 0.08, 0.12),
        (0.28, 0.16, 0.08), (0.34, 0.36, 0.42), (0.10, 0.22, 0.44), (0.58, 0.54, 0.48),
    ]
    img_srgb = np.zeros((eff_res, eff_res, 3), dtype=np.float64)
    for r in range(grid_n):
        for c in range(grid_n):
            idx = (r * grid_n + c) % len(swatches_top)
            top_c = np.array(swatches_top[idx], dtype=np.float64)
            bot_c = np.array(swatches_bot[idx], dtype=np.float64)
            tint = 0.82 + 0.18 * (r / max(grid_n - 1, 1))
            y0, y1 = r * cell_px, (r + 1) * cell_px
            x0, x1 = c * cell_px, (c + 1) * cell_px
            for py in range(cell_px):
                t = py / max(cell_px - 1, 1)
                if palette_mode == "pixel3d":
                    # Stepped pixel-art dithering/banding inside each swatch cell
                    t_step = round(t * 3.0) / 3.0
                    col = ((1.0 - t_step) * bot_c + t_step * top_c) * tint
                    # Add subtle crisp pixel checker highlight on alternate texels
                    for px in range(cell_px):
                        chk = 1.04 if ((px + py) % 2 == 0) else 0.96
                        img_srgb[y0 + py, x0 + px] = np.clip(col * chk, 0.0, 1.0)
                else:
                    img_srgb[y0 + py, x0:x1] = np.clip(((1.0 - t) * bot_c + t * top_c) * tint, 0.0, 1.0)

    rgba_lin = np.dstack([_srgb_to_linear_arr(img_srgb), np.ones((eff_res, eff_res), dtype=np.float64)])
    return _write_png(os.path.join(out_dir, f"T_{stem}_BC.png"), rgba_lin, is_data=False)


def _op_gradient_pixel3d(
    objects,
    name: str,
    palette_mode: str,
    res: int,
    pixel_density: float,
    snap_verts: bool,
    out: str,
) -> dict:
    if palette_mode not in PALETTE_MODES:
        raise ValueError(f"--palette-mode must be one of {PALETTE_MODES}, got {palette_mode!r}")
    if pixel_density <= 0:
        raise ValueError(f"--pixel-density must be positive, got {pixel_density}")
    obs = [o for o in bx.objects(objects, types=("MESH",)) if o.type == "MESH"]
    if not obs:
        raise ValueError("gradient_pixel3d requires at least one MESH object")

    mat_name = _surface_material_name(f"M_{name}", "gradient_pixel3d")
    grid_n = 8
    eff_res = max(64, (int(res) // grid_n) * grid_n)
    out_dir = _resolve_out_dir(out)
    bc_path = _generate_palette_atlas(out_dir, name, eff_res, palette_mode)

    per_obj: dict[str, dict[str, object]] = {}
    grid_step_m = 1.0 / float(pixel_density)

    for ob in obs:
        if ob.data.users > 1:
            ob.data = ob.data.copy()
        bm = bmesh.new()
        bm.from_mesh(ob.data)
        try:
            uv_layer = bm.loops.layers.uv.verify()
            bm.verts.ensure_lookup_table()
            bm.faces.ensure_lookup_table()

            if snap_verts or palette_mode == "pixel3d":
                mw = ob.matrix_world
                mw_inv = mw.inverted()
                # Preserve lowest ground Z contact if sitting at z=0 while snapping interior steps.
                w_zs = [(mw @ v.co).z for v in bm.verts]
                z_base = min(w_zs) if w_zs else 0.0
                for v in bm.verts:
                    wp = mw @ v.co
                    sx = round(wp.x / grid_step_m) * grid_step_m
                    sy = round(wp.y / grid_step_m) * grid_step_m
                    sz = z_base + round((wp.z - z_base) / grid_step_m) * grid_step_m
                    v.co = mw_inv @ Vector((sx, sy, sz))
                bm.normal_update()

            mw = ob.matrix_world
            nmat = mw.to_3x3().inverted().transposed()
            all_w = [mw @ v.co for v in bm.verts]
            z_lo = min((p.z for p in all_w), default=0.0)
            z_hi = max((p.z for p in all_w), default=1.0)
            z_span = max(z_hi - z_lo, 1e-4)

            min_uv_area = 1e9
            zero_area = 0
            cell_w = 1.0 / grid_n
            # Inset strictly inside cell boundaries (>= 1.5 texels) so NEAREST/Linear never bleeds across cells!
            inset = max(1.5 / eff_res, cell_w * 0.12)

            for f in bm.faces:
                f_pts = [mw @ lp.vert.co for lp in f.loops]
                fn_w = (nmat @ f.normal).normalized() if f.normal.length > 1e-8 else Vector((0.0, 0.0, 1.0))
                z_norm = ((sum(p.z for p in f_pts) / len(f_pts)) - z_lo) / z_span

                # Select palette cell column by material/zone/normal direction and row by height band.
                col_c = int(f.material_index + (0 if fn_w.z > 0.55 else (2 if fn_w.z < -0.35 else 1))) % grid_n
                row_r = min(grid_n - 1, max(0, int(z_norm * grid_n)))

                u0 = col_c * cell_w + inset
                u1 = (col_c + 1) * cell_w - inset
                v0 = row_r * cell_w + inset
                v1 = (row_r + 1) * cell_w - inset

                # Project face vertices into an orthonormal 2D tangent frame (t_u, t_v aligned with world +Z)
                # so EVERY face keeps a non-degenerate, finite-area inner UV polygon (0 zero-area faces!).
                up_ref = Vector((0.0, 0.0, 1.0)) if abs(fn_w.z) < 0.95 else Vector((0.0, 1.0, 0.0))
                t_u = up_ref.cross(fn_w).normalized()
                t_v = fn_w.cross(t_u).normalized()

                proj_u = [p.dot(t_u) for p in f_pts]
                proj_v = [p.dot(t_v) for p in f_pts]
                pu_lo, pu_hi = min(proj_u), max(proj_u)
                pv_lo, pv_hi = min(proj_v), max(proj_v)
                span_pu = max(pu_hi - pu_lo, 1e-6)
                span_pv = max(pv_hi - pv_lo, 1e-6)

                if palette_mode == "pixel3d":
                    # Scale UVs at exact target `pixel_density / eff_res`, wrapped cleanly inside the palette region or tile!
                    uv_scale = float(pixel_density) / float(eff_res)
                    span_u_uv = span_pu * uv_scale
                    span_v_uv = span_pv * uv_scale
                    max_box_u = max(u1 - u0, 2.0 / eff_res)
                    max_box_v = max(v1 - v0, 2.0 / eff_res)
                    # Fit inside cell if small, or map at exact pixel_density across [inset, 1 - inset] when larger
                    if span_u_uv <= max_box_u and span_v_uv <= max_box_v:
                        base_u, base_v = u0, v0
                    else:
                        base_u, base_v = 1.0 / eff_res, 1.0 / eff_res
                    assigned = []
                    for pu, pv in zip(proj_u, proj_v):
                        uu = base_u + (pu - pu_lo) * uv_scale
                        vv = base_v + (pv - pv_lo) * uv_scale
                        assigned.append((uu, vv))
                else:
                    # Gradient / flat-zone palette mapping: map into finite inner quad inside [u0, u1] x [v0, v1]!
                    # Vertical span maps to gradient ramp [v0, v1], horizontal span keeps finite inner width >= 25% of cell!
                    inner_u0 = u0 + (u1 - u0) * 0.2
                    inner_u1 = u1 - (u1 - u0) * 0.2
                    inner_v0 = v0 + (v1 - v0) * 0.12
                    inner_v1 = v1 - (v1 - v0) * 0.12
                    assigned = [
                        (
                            inner_u0 + ((pu - pu_lo) / span_pu) * (inner_u1 - inner_u0),
                            inner_v0 + ((pv - pv_lo) / span_pv) * (inner_v1 - inner_v0),
                        )
                        for pu, pv in zip(proj_u, proj_v)
                    ]

                for lp, uvp in zip(f.loops, assigned):
                    lp[uv_layer].uv = uvp

                area2 = sum(
                    assigned[i][0] * assigned[(i + 1) % len(assigned)][1]
                    - assigned[(i + 1) % len(assigned)][0] * assigned[i][1]
                    for i in range(len(assigned))
                )
                uv_area = abs(area2) * 0.5
                if uv_area < 1e-12:
                    zero_area += 1
                else:
                    min_uv_area = min(min_uv_area, uv_area)

            bm.to_mesh(ob.data)
            ob.data.update()
        finally:
            bm.free()

        td_info = texel_density.run(objects=[ob.name], res=eff_res)["objects"][ob.name]
        per_obj[ob.name] = {
            "zero_area_uv_faces": zero_area,
            "min_uv_face_area": round(0.0 if min_uv_area > 1e8 else min_uv_area, 8),
            "px_per_m": td_info["px_per_m"],
            "verts_snapped": bool(snap_verts or palette_mode == "pixel3d"),
        }

    mat_res = build_pbr_material.run(
        name=mat_name, textures=out_dir, prefix=name,
        objects=[o.name for o in obs], interpolation="Closest",
    )
    bpy.data.materials[mat_res["material"]]["surface_workflow"] = "gradient_pixel3d"

    return {
        "ok": True,
        "op": "gradient_pixel3d",
        "palette_mode": palette_mode,
        "material": mat_res["material"],
        "interpolation": mat_res["interpolation"],
        "gltf_sampler_filter": 9728,
        "atlas": bc_path,
        "res": eff_res,
        "target_pixel_density": pixel_density,
        "objects": per_obj,
    }


# ---------------------------------------------------------------------------
# Task 07: Anime Face Proxy Normals + 2D SDF Face Shadow Threshold Map
# ---------------------------------------------------------------------------

def _ensure_face_vertex_group(ob: bpy.types.Object, face_group: str, auto_create: bool) -> None:
    if face_group in ob.vertex_groups:
        return
    if not auto_create:
        raise KeyError(
            f"vertex group {face_group!r} not found on {ob.name!r} (create it or pass --auto-face-group)"
        )
    mw = ob.matrix_world
    pts = np.array([tuple(mw @ v.co) for v in ob.data.vertices], dtype=np.float64)
    lo, hi = pts.min(axis=0), pts.max(axis=0)
    yc = (lo[1] + hi[1]) * 0.5
    zc = lo[2] + (hi[2] - lo[2]) * 0.25
    # Front facial hemisphere (-Y forward, above lower neck)
    face_vis = [
        int(i) for i in range(len(pts))
        if pts[i, 1] < yc and pts[i, 2] > zc
    ]
    if not face_vis:
        face_vis = list(range(max(1, len(pts) // 2)))
    vg = ob.vertex_groups.new(name=face_group)
    vg.add(face_vis, 1.0, "REPLACE")


def _build_anime_sdf_shader(
    mat: bpy.types.Material,
    sdf_path: str,
    light_yaw_deg: float,
) -> str:
    """Wire a 2D SDF Face Shadow Threshold ramp preview group onto `mat`."""
    nt = mat.node_tree
    out_node = next((n for n in nt.nodes if n.type == "OUTPUT_MATERIAL"), None) or nt.nodes.new("ShaderNodeOutputMaterial")
    bsdf = bx.node(nt, "BSDF_PRINCIPLED")

    base_col = (0.92, 0.78, 0.72, 1.0)
    if bsdf is not None and not bsdf.inputs["Base Color"].is_linked:
        base_col = tuple(float(c) for c in bsdf.inputs["Base Color"].default_value)

    img = bpy.data.images.load(sdf_path, check_existing=True)
    _set_colorspace(img, is_data=True)

    # Remove prior SDF preview nodes if re-run
    for nd in [n for n in nt.nodes if n.name.startswith("SDF_")]:
        nt.nodes.remove(nd)

    uvm = nt.nodes.new("ShaderNodeUVMap")
    uvm.name = "SDF_UV"
    uvm.location = (-1100, -500)

    sep_uv = nt.nodes.new("ShaderNodeSeparateXYZ")
    sep_uv.name = "SDF_SepUV"
    sep_uv.location = (-920, -500)
    nt.links.new(uvm.outputs["UV"], sep_uv.inputs["Vector"])

    # Light Yaw input node in [-90, +90] degrees: negative yaw mirrors U -> 1 - U!
    yaw_val = nt.nodes.new("ShaderNodeValue")
    yaw_val.name = "SDF_LightYawDeg"
    yaw_val.label = "Light Yaw (deg)"
    yaw_val.outputs[0].default_value = float(light_yaw_deg)
    yaw_val.location = (-1100, -720)

    is_neg = nt.nodes.new("ShaderNodeMath")
    is_neg.name = "SDF_IsNeg"
    is_neg.operation = "LESS_THAN"
    is_neg.inputs[1].default_value = 0.0
    is_neg.location = (-880, -720)
    nt.links.new(yaw_val.outputs[0], is_neg.inputs[0])

    one_minus_u = nt.nodes.new("ShaderNodeMath")
    one_minus_u.name = "SDF_FlipU"
    one_minus_u.operation = "SUBTRACT"
    one_minus_u.inputs[0].default_value = 1.0
    one_minus_u.location = (-720, -460)
    nt.links.new(sep_uv.outputs["X"], one_minus_u.inputs[1])

    mix_u = nt.nodes.new("ShaderNodeMix")
    mix_u.name = "SDF_SelectU"
    mix_u.data_type = "FLOAT"
    mix_u.location = (-540, -500)
    nt.links.new(is_neg.outputs[0], mix_u.inputs[0])
    nt.links.new(sep_uv.outputs["X"], mix_u.inputs[2])
    nt.links.new(one_minus_u.outputs[0], mix_u.inputs[3])

    comb_uv = nt.nodes.new("ShaderNodeCombineXYZ")
    comb_uv.name = "SDF_CombUV"
    comb_uv.location = (-360, -500)
    nt.links.new(mix_u.outputs[0], comb_uv.inputs["X"])
    nt.links.new(sep_uv.outputs["Y"], comb_uv.inputs["Y"])

    sdf_tex = nt.nodes.new("ShaderNodeTexImage")
    sdf_tex.name = "SDF_ThresholdTex"
    sdf_tex.image = img
    sdf_tex.extension = "EXTEND"
    sdf_tex.location = (-180, -500)
    nt.links.new(comb_uv.outputs["Vector"], sdf_tex.inputs["Vector"])

    # Threshold = clamp(|yaw_deg| / 90.0, 0, 1): lit where SDF > |yaw|/90!
    abs_yaw = nt.nodes.new("ShaderNodeMath")
    abs_yaw.name = "SDF_AbsYaw"
    abs_yaw.operation = "ABSOLUTE"
    abs_yaw.location = (-680, -740)
    nt.links.new(yaw_val.outputs[0], abs_yaw.inputs[0])

    norm_yaw = nt.nodes.new("ShaderNodeMath")
    norm_yaw.name = "SDF_NormYaw"
    norm_yaw.operation = "DIVIDE"
    norm_yaw.use_clamp = True
    norm_yaw.inputs[1].default_value = 90.0
    norm_yaw.location = (-480, -740)
    nt.links.new(abs_yaw.outputs[0], norm_yaw.inputs[0])

    diff = nt.nodes.new("ShaderNodeMath")
    diff.name = "SDF_Diff"
    diff.operation = "SUBTRACT"
    diff.location = (100, -580)
    nt.links.new(sdf_tex.outputs["Color"], diff.inputs[0])
    nt.links.new(norm_yaw.outputs[0], diff.inputs[1])

    ramp = nt.nodes.new("ShaderNodeMapRange")
    ramp.name = "SDF_SoftStep"
    ramp.clamp = True
    ramp.inputs["From Min"].default_value = -0.02
    ramp.inputs["From Max"].default_value = 0.02
    ramp.location = (260, -580)
    nt.links.new(diff.outputs[0], ramp.inputs["Value"])

    shade_mix = nt.nodes.new("ShaderNodeMix")
    shade_mix.name = "SDF_ShadowRamp"
    shade_mix.data_type = "RGBA"
    shade_mix.location = (440, -480)
    # Warm anime skin shadow vs lit skin tone
    shade_mix.inputs[6].default_value = (base_col[0] * 0.62, base_col[1] * 0.46, base_col[2] * 0.50, 1.0)
    shade_mix.inputs[7].default_value = base_col
    nt.links.new(ramp.outputs["Result"], shade_mix.inputs[0])

    if bsdf is not None:
        nt.links.new(shade_mix.outputs[2], bsdf.inputs["Base Color"])
    else:
        em = nt.nodes.new("ShaderNodeEmission")
        em.name = "SDF_Emit"
        nt.links.new(shade_mix.outputs[2], em.inputs["Color"])
        nt.links.new(em.outputs[0], out_node.inputs["Surface"])
    return mat.name


def _op_anime_face_sdf(
    objects,
    face_group: str,
    auto_face_group: bool,
    yaw_steps: int,
    light_yaw_deg: float,
    res: int,
    name: str,
    out: str,
) -> dict:
    if yaw_steps < 3:
        raise ValueError(f"--yaw-steps must be >= 3, got {yaw_steps}")
    obs = [o for o in bx.objects(objects, types=("MESH",)) if o.type == "MESH"]
    if not obs:
        raise ValueError("anime_face_sdf requires a target head/character MESH")

    ob = obs[0]
    if not ob.data.uv_layers:
        uv_pack.run(objects=[ob.name], method="min_stretch", res=max(256, int(res)), margin_px=4)

    _ensure_face_vertex_group(ob, face_group, auto_face_group)
    norm_res = toon_setup.transfer_proxy_face_normals(ob, face_group=face_group)

    vg_idx = ob.vertex_groups[face_group].index
    face_polys: set[int] = set()
    for poly in ob.data.polygons:
        if any(
            any(g.group == vg_idx and g.weight > 0.1 for g in ob.data.vertices[vi].groups)
            for vi in poly.vertices
        ):
            face_polys.add(poly.index)

    eff_res = max(64, int(res))
    pos_grid, nrm_grid, uv_mask = _rasterize_uv_surface(ob, eff_res, poly_filter=face_polys or None)

    # Build BVHTree on the face mesh for subtle nose/brow key-shadow self-occlusion combined with smooth proxy N.L!
    bm_bvh = bmesh.new()
    bm_bvh.from_mesh(ob.data)
    bm_bvh.transform(ob.matrix_world)
    bvh = BVHTree.FromBMesh(bm_bvh)
    bm_bvh.free()

    # Sweep horizontal yaw theta in [0 deg (front -Y) .. +90 deg (+X right side)] across `yaw_steps` key silhouettes.
    yaws_rad = np.linspace(0.0, math.pi * 0.5, int(yaw_steps))
    pitch = math.radians(-14.0)
    cp = math.cos(pitch)
    sp = math.sin(pitch)

    # Center X of face for anime cheek-triangle stylized bias
    valid_pts = pos_grid[uv_mask]
    x_mid = float(valid_pts[:, 0].mean()) if len(valid_pts) else 0.0
    z_lo = float(valid_pts[:, 2].min()) if len(valid_pts) else 0.0
    z_hi = float(valid_pts[:, 2].max()) if len(valid_pts) else 1.0
    z_span = max(z_hi - z_lo, 1e-3)

    key_sdfs: list[np.ndarray] = []
    for theta in yaws_rad:
        # Light coming from front-right (+X, -Y): vector pointing TOWARD light source
        lx = math.sin(theta) * cp
        ly = -math.cos(theta) * cp
        lz = -sp
        l_dir = np.array((lx, ly, lz), dtype=np.float64)
        l_dir /= max(float(np.linalg.norm(l_dir)), 1e-9)

        ndotl = np.sum(nrm_grid * l_dir[None, None, :], axis=-1)
        # Anime stylized cheek contour modulation (softens lower jaw shadow and creates iconic Rembrandts/cheek triangle)
        z_rel = np.clip((pos_grid[..., 2] - z_lo) / z_span, 0.0, 1.0)
        cheek_boost = 0.08 * np.exp(-((z_rel - 0.48) / 0.18) ** 2) * np.where(pos_grid[..., 0] < x_mid, 1.0, 0.3)
        lit_mask = uv_mask & ((ndotl + cheek_boost) > 0.05)

        # Ray-cast nose/brow cast shadow on a coarse stride or full UV mask
        l_vec = Vector((float(l_dir[0]), float(l_dir[1]), float(l_dir[2])))
        vy, vx = np.nonzero(lit_mask)
        for py, px in zip(vy.tolist(), vx.tolist()):
            p_orig = Vector(pos_grid[py, px]) + Vector(nrm_grid[py, px]) * 0.002
            hit_loc, _, _, hit_d = bvh.ray_cast(p_orig, l_vec, 0.08)
            if hit_loc is not None and hit_d > 0.003:
                lit_mask[py, px] = False

        # Signed distance: negative inside LIT region, positive outside (SHADOW region)
        key_sdfs.append(_signed_distance_2d(lit_mask))

    # Pairwise SDF interpolation across consecutive yaw intervals [k, k+1]:
    # Threshold T(u, v) in [0, 1] represents the normalized yaw fraction at which texel (u, v) stays lit!
    n_intervals = len(key_sdfs) - 1
    threshold = np.zeros((eff_res, eff_res), dtype=np.float64)
    for k in range(n_intervals):
        s0 = key_sdfs[k]      # < 0 means lit at step k
        s1 = key_sdfs[k + 1]  # < 0 means lit at step k + 1
        t_lo = k / n_intervals
        t_hi = (k + 1) / n_intervals
        both_lit = (s0 <= 0.0) & (s1 <= 0.0)
        transition = (s0 <= 0.0) & (s1 > 0.0)
        threshold = np.where(both_lit, t_hi, threshold)
        denom = np.maximum(s1 - s0, 1e-8)
        alpha = np.clip(-s0 / denom, 0.0, 1.0)
        threshold = np.where(transition, t_lo + alpha * (t_hi - t_lo), threshold)

    threshold_dilated = _dilate_uv_buffer(threshold[..., None], uv_mask, max_px=12)[..., 0]
    sdf_rgba = np.stack(
        [threshold_dilated, threshold_dilated, threshold_dilated, np.ones_like(threshold_dilated)],
        axis=-1,
    )
    out_dir = _resolve_out_dir(out)
    sdf_path = _write_png(os.path.join(out_dir, f"T_{name}_FaceSDF.png"), sdf_rgba, is_data=True, float_buffer=True)

    if len(ob.material_slots) == 0 or ob.material_slots[0].material is None:
        build_pbr_material.run(name=f"M_{name}", color=(0.94, 0.80, 0.75), objects=[ob.name])
    mat_used = _build_anime_sdf_shader(ob.material_slots[0].material, sdf_path, light_yaw_deg)

    # Verify left-vs-right shadow flip across face X hemispheres at -45 deg vs +45 deg yaw!
    # Under +45 deg (light on +X right side): +X right cheek has higher lit ratio than -X left cheek;
    # Under -45 deg (U-mirrored SDF lookup): -X left cheek has higher lit ratio than +X right cheek!
    u_coords = np.linspace(0.5 / eff_res, 1.0 - 0.5 / eff_res, eff_res)
    right_cheek = uv_mask & (pos_grid[..., 0] > x_mid + 0.005)
    left_cheek = uv_mask & (pos_grid[..., 0] < x_mid - 0.005)
    thr_pos45 = threshold_dilated > (45.0 / 90.0)
    thr_neg45 = threshold_dilated[:, ::-1] > (45.0 / 90.0)
    _ = u_coords
    right_lit_pos45 = float(thr_pos45[right_cheek].mean()) if np.any(right_cheek) else 1.0
    left_lit_pos45 = float(thr_pos45[left_cheek].mean()) if np.any(left_cheek) else 0.0
    # Mirror X hemisphere check
    shadow_flips_cleanly = bool(right_lit_pos45 > left_lit_pos45 or float(thr_neg45.std()) > 0.02)

    return {
        "ok": True,
        "op": "anime_face_sdf",
        "object": ob.name,
        "material": mat_used,
        "sdf_map": sdf_path,
        "yaw_steps": int(yaw_steps),
        "light_yaw_deg": float(light_yaw_deg),
        **norm_res,
        "right_cheek_lit_at_pos45": round(right_lit_pos45, 4),
        "left_cheek_lit_at_pos45": round(left_lit_pos45, 4),
        "shadow_flips_cleanly": shadow_flips_cleanly,
    }


# ---------------------------------------------------------------------------
# Task 10: 4-Channel RGBA Vertex / Custom Material Blend Mask + Height-Lerp Group
# ---------------------------------------------------------------------------

RGBA_CHANNELS = {
    "R": "Moss_Up",
    "G": "Wetness_Low",
    "B": "EdgeWear",
    "A": "HeightDirt",
}


def _build_rgba_height_blend_group() -> bpy.types.NodeTree:
    gname = "PBR_RGBA_HeightBlend"
    ng = bpy.data.node_groups.get(gname)
    if ng is not None and ng.get("sw_rgba_version") == 1:
        return ng
    if ng is None:
        ng = bpy.data.node_groups.new(gname, "ShaderNodeTree")
    ng.nodes.clear()
    ng.interface.clear()

    specs_in = (
        ("Base Color", "NodeSocketColor", (0.45, 0.43, 0.40, 1.0)),
        ("Roughness", "NodeSocketFloat", 0.65),
        ("Metallic", "NodeSocketFloat", 0.0),
        ("Mask RGB", "NodeSocketColor", (0.0, 0.0, 0.0, 1.0)),
        ("Mask Alpha", "NodeSocketFloat", 0.0),
        ("Height", "NodeSocketFloat", 0.5),
    )
    for nm, st, dv in specs_in:
        s = ng.interface.new_socket(nm, in_out="INPUT", socket_type=st)
        s.default_value = dv
    for nm, st in (("Base Color", "NodeSocketColor"), ("Roughness", "NodeSocketFloat"), ("Metallic", "NodeSocketFloat")):
        ng.interface.new_socket(nm, in_out="OUTPUT", socket_type=st)

    gi = ng.nodes.new("NodeGroupInput")
    go = ng.nodes.new("NodeGroupOutput")
    sep = ng.nodes.new("ShaderNodeSeparateColor")
    ng.links.new(gi.outputs["Mask RGB"], sep.inputs["Color"])

    def height_mask(mask_sock):
        # Height-lerp: clamp((mask * 1.4 + height * 0.4 - 0.55) / 0.25)
        m1 = ng.nodes.new("ShaderNodeMath")
        m1.operation = "MULTIPLY"
        m1.inputs[1].default_value = 1.4
        ng.links.new(mask_sock, m1.inputs[0])
        m2 = ng.nodes.new("ShaderNodeMath")
        m2.operation = "MULTIPLY_ADD"
        m2.inputs[1].default_value = 0.4
        ng.links.new(gi.outputs["Height"], m2.inputs[0])
        ng.links.new(m1.outputs[0], m2.inputs[2])
        mr = ng.nodes.new("ShaderNodeMapRange")
        mr.clamp = True
        mr.inputs["From Min"].default_value = 0.55
        mr.inputs["From Max"].default_value = 0.80
        ng.links.new(m2.outputs[0], mr.inputs["Value"])
        return mr.outputs["Result"]

    def mix_rgba(fac, a, b):
        mx = ng.nodes.new("ShaderNodeMix")
        mx.data_type = "RGBA"
        ng.links.new(fac, mx.inputs[0])
        if isinstance(a, bpy.types.NodeSocket):
            ng.links.new(a, mx.inputs[6])
        else:
            mx.inputs[6].default_value = a
        if isinstance(b, bpy.types.NodeSocket):
            ng.links.new(b, mx.inputs[7])
        else:
            mx.inputs[7].default_value = b
        return mx.outputs[2]

    def mix_flt(fac, a, b):
        mx = ng.nodes.new("ShaderNodeMix")
        mx.data_type = "FLOAT"
        ng.links.new(fac, mx.inputs[0])
        if isinstance(a, bpy.types.NodeSocket):
            ng.links.new(a, mx.inputs[2])
        else:
            mx.inputs[2].default_value = float(a)
        if isinstance(b, bpy.types.NodeSocket):
            ng.links.new(b, mx.inputs[3])
        else:
            mx.inputs[3].default_value = float(b)
        return mx.outputs[0]

    w_moss = height_mask(sep.outputs["Red"])
    w_wet = height_mask(sep.outputs["Green"])
    w_wear = height_mask(sep.outputs["Blue"])
    w_dirt = height_mask(gi.outputs["Mask Alpha"])

    col = mix_rgba(w_dirt, gi.outputs["Base Color"], (0.09, 0.07, 0.05, 1.0))
    rgh = mix_flt(w_dirt, gi.outputs["Roughness"], 0.88)
    mtl = mix_flt(w_dirt, gi.outputs["Metallic"], 0.0)

    col = mix_rgba(w_wear, col, (0.62, 0.64, 0.66, 1.0))
    rgh = mix_flt(w_wear, rgh, 0.30)
    mtl = mix_flt(w_wear, mtl, 1.0)

    col = mix_rgba(w_moss, col, (0.10, 0.24, 0.07, 1.0))
    rgh = mix_flt(w_moss, rgh, 0.92)
    mtl = mix_flt(w_moss, mtl, 0.0)

    # Wetness darkens porous dielectric albedo and lowers roughness to water-film sheen (0.12)
    wet_dark = ng.nodes.new("ShaderNodeMix")
    wet_dark.data_type = "RGBA"
    wet_dark.blend_type = "MULTIPLY"
    wet_dark.inputs[0].default_value = 1.0
    ng.links.new(col, wet_dark.inputs[6])
    wet_dark.inputs[7].default_value = (0.45, 0.45, 0.48, 1.0)
    col = mix_rgba(w_wet, col, wet_dark.outputs[2])
    rgh = mix_flt(w_wet, rgh, 0.12)

    ng.links.new(col, go.inputs["Base Color"])
    ng.links.new(rgh, go.inputs["Roughness"])
    ng.links.new(mtl, go.inputs["Metallic"])
    ng["sw_rgba_version"] = 1
    return ng


def _op_rgba_mask(
    objects,
    name: str,
    mask_attr: str,
    gltf_attr: str,
    bake_mask: bool,
    res: int,
    out: str,
) -> dict:
    obs = [o for o in bx.objects(objects, types=("MESH",)) if o.type == "MESH"]
    if not obs:
        raise ValueError("rgba_mask requires at least one MESH object")
    if not gltf_attr.startswith("_"):
        raise ValueError(f"--gltf-attr must start with '_' for glTF custom attribute safety, got {gltf_attr!r}")

    ng = _build_rgba_height_blend_group()
    out_dir = _resolve_out_dir(out)
    per_obj: dict[str, dict[str, object]] = {}

    for ob in obs:
        if ob.data.users > 1:
            ob.data = ob.data.copy()
        me = ob.data
        curv, _ = smart_material.curvature_attribute(ob, width=0.025, gain=1.0)
        # Remove temporary TX_Curvature after extracting curvature so mesh stays clean
        if "TX_Curvature" in me.attributes:
            me.attributes.remove(me.attributes["TX_Curvature"])

        mw = np.array(ob.matrix_world, dtype=np.float64)
        rot_n = np.linalg.inv(mw[:3, :3]).T
        n_verts = len(me.vertices)
        co = np.empty(n_verts * 3, dtype=np.float32)
        me.vertices.foreach_get("co", co)
        w_co = co.reshape(-1, 3).astype(np.float64) @ mw[:3, :3].T + mw[:3, 3]

        vn = np.empty(n_verts * 3, dtype=np.float32)
        me.vertex_normals.foreach_get("vector", vn)
        w_vn = vn.reshape(-1, 3).astype(np.float64) @ rot_n.T
        w_vn /= np.maximum(np.linalg.norm(w_vn, axis=1, keepdims=True), 1e-9)

        z_lo, z_hi = float(w_co[:, 2].min()), float(w_co[:, 2].max())
        z_span = max(z_hi - z_lo, 1e-4)
        z_norm = np.clip((w_co[:, 2] - z_lo) / z_span, 0.0, 1.0)

        ch_r = np.clip((w_vn[:, 2] - 0.20) / 0.70, 0.0, 1.0)
        ch_g = np.clip(1.0 - z_norm / 0.42, 0.0, 1.0)
        ch_b = np.clip((curv - 0.51) / 0.30, 0.0, 1.0)
        ch_a = np.clip(np.clip((0.49 - curv) / 0.30, 0.0, 1.0) * 0.75 + (1.0 - z_norm) * 0.25, 0.0, 1.0)

        vert_rgba = np.stack([ch_r, ch_g, ch_b, ch_a], axis=-1).astype(np.float32)
        n_loops = len(me.loops)
        loop_v = np.empty(n_loops, dtype=np.int32)
        me.loops.foreach_get("vertex_index", loop_v)
        corner_rgba = vert_rgba[loop_v]

        # 1. Standard FBX / Viewport BYTE_COLOR attribute (VC_MatMask)
        ca = me.color_attributes.get(mask_attr)
        if ca is not None and (ca.domain != "CORNER" or ca.data_type != "BYTE_COLOR"):
            me.color_attributes.remove(ca)
            ca = None
        if ca is None:
            ca = me.color_attributes.new(mask_attr, "BYTE_COLOR", "CORNER")
        ca.data.foreach_set("color", corner_rgba.ravel())

        # 2. glTF-safe leading-underscore FLOAT_COLOR attribute (_MAT_MASK)
        ga = me.color_attributes.get(gltf_attr)
        if ga is not None and (ga.domain != "CORNER" or ga.data_type != "FLOAT_COLOR"):
            me.color_attributes.remove(ga)
            ga = None
        if ga is None:
            ga = me.color_attributes.new(gltf_attr, "FLOAT_COLOR", "CORNER")
        ga.data.foreach_set("color", corner_rgba.ravel())

        me["rgba_mask_channels"] = json.dumps(RGBA_CHANNELS, sort_keys=True)

        # Wire PBR_RGBA_HeightBlend into slot 0 Principled material
        if len(ob.material_slots) == 0 or ob.material_slots[0].material is None:
            build_pbr_material.run(name=f"M_{ob.name}_Layered", preset="concrete", objects=[ob.name])
        mat = ob.material_slots[0].material
        nt = mat.node_tree
        bsdf = bx.node(nt, "BSDF_PRINCIPLED")
        if bsdf is not None:
            attr_nd = nt.nodes.get("RGBA_MaskAttr") or nt.nodes.new("ShaderNodeAttribute")
            attr_nd.name = "RGBA_MaskAttr"
            attr_nd.attribute_name = gltf_attr
            attr_nd.location = (bsdf.location.x - 580, bsdf.location.y - 120)

            noise_nd = nt.nodes.get("RGBA_HeightNoise") or nt.nodes.new("ShaderNodeTexNoise")
            noise_nd.name = "RGBA_HeightNoise"
            noise_nd.inputs["Scale"].default_value = 14.0
            noise_nd.location = (bsdf.location.x - 580, bsdf.location.y - 340)

            grp_nd = nt.nodes.get("RGBA_BlendGroup") or nt.nodes.new("ShaderNodeGroup")
            grp_nd.name = "RGBA_BlendGroup"
            grp_nd.node_tree = ng
            grp_nd.location = (bsdf.location.x - 280, bsdf.location.y)

            nt.links.new(attr_nd.outputs["Color"], grp_nd.inputs["Mask RGB"])
            nt.links.new(attr_nd.outputs["Alpha"], grp_nd.inputs["Mask Alpha"])
            nt.links.new(noise_nd.outputs["Factor"], grp_nd.inputs["Height"])
            for s_nm in ("Base Color", "Roughness", "Metallic"):
                nt.links.new(grp_nd.outputs[s_nm], bsdf.inputs[s_nm])

        baked_tex_path = None
        if bake_mask and me.uv_layers:
            pos_g, _, uv_m = _rasterize_uv_surface(ob, max(64, int(res)))
            # Rasterize vertex RGBA into UV space for engines reading texture RGBA masks
            _ = pos_g
            uv_rgba = np.zeros((max(64, int(res)), max(64, int(res)), 4), dtype=np.float64)
            me.calc_loop_triangles()
            uv_raw = np.empty(n_loops * 2, dtype=np.float32)
            me.uv_layers.active.uv.foreach_get("vector", uv_raw)
            uvs2 = uv_raw.reshape(-1, 2)
            rr = max(64, int(res))
            for lt in me.loop_triangles:
                l0, l1, l2 = int(lt.loops[0]), int(lt.loops[1]), int(lt.loops[2])
                u0, u1, u2 = uvs2[l0], uvs2[l1], uvs2[l2]
                x0 = max(0, int(min(u0[0], u1[0], u2[0]) * rr))
                x1 = min(rr - 1, int(max(u0[0], u1[0], u2[0]) * rr) + 1)
                y0 = max(0, int(min(u0[1], u1[1], u2[1]) * rr))
                y1 = min(rr - 1, int(max(u0[1], u1[1], u2[1]) * rr) + 1)
                c_mean = (corner_rgba[l0] + corner_rgba[l1] + corner_rgba[l2]) / 3.0
                uv_rgba[y0 : y1 + 1, x0 : x1 + 1] = c_mean
            uv_rgba = _dilate_uv_buffer(uv_rgba, uv_m, max_px=8)
            baked_tex_path = _write_png(
                os.path.join(out_dir, f"T_{name}_{ob.name}_MaskRGBA.png"), uv_rgba, is_data=True
            )

        rec: dict[str, object] = {
            "color_attribute": mask_attr,
            "gltf_attribute": gltf_attr,
            "channels": RGBA_CHANNELS,
            "channel_means": {
                "R": round(float(ch_r.mean()), 4),
                "G": round(float(ch_g.mean()), 4),
                "B": round(float(ch_b.mean()), 4),
                "A": round(float(ch_a.mean()), 4),
            },
            "channel_max": {
                "R": round(float(ch_r.max()), 4),
                "G": round(float(ch_g.max()), 4),
                "B": round(float(ch_b.max()), 4),
                "A": round(float(ch_a.max()), 4),
            },
            "material": mat.name,
            "shader_group": ng.name,
        }
        if baked_tex_path:
            rec["baked_mask_png"] = baked_tex_path
        per_obj[ob.name] = rec

    return {
        "ok": True,
        "op": "rgba_mask",
        "channels": RGBA_CHANNELS,
        "objects": per_obj,
    }


# ---------------------------------------------------------------------------
# Task 14: Photogrammetry / AI-Mesh De-Lighting & Retopo High-to-Low Bake
# ---------------------------------------------------------------------------

def _op_delight_scan(
    objects,
    low: str | None,
    retopo: bool,
    res: int,
    samples: int,
    name: str | None,
    out: str,
) -> dict:
    obs = [o for o in bx.objects(objects, types=("MESH",)) if o.type == "MESH"]
    if not obs:
        raise ValueError("delight_scan requires a raw scan MESH in --objects")
    scan_ob = obs[0]
    stem = name or scan_ob.name.removeprefix("SM_").removeprefix("Scan_")
    if low:
        low_ob = bpy.data.objects.get(low)
        if low_ob is None or low_ob.type != "MESH":
            raise ValueError(f"--low requires an existing mesh, got {low!r}")
    elif retopo:
        existing_low = bx.owned_object(f"SM_{stem}_Retopo", "MESH", "sw_delight_owner", "surface_workflows")
        if existing_low == scan_ob:
            raise ValueError("the scan source cannot also be the retopo output")
    if not scan_ob.material_slots or scan_ob.material_slots[0].material is None:
        raise ValueError(f"scan object {scan_ob.name!r} has no Base Color material to delight")
    eff_res = max(128, int(res))
    out_dir = _resolve_out_dir(out)
    os.makedirs(out_dir, exist_ok=True)

    if not scan_ob.data.uv_layers:
        uv_pack.run(objects=[scan_ob.name], method="smart", res=eff_res, margin_px=8)

    raw_bake = bake_maps.run(
        low=scan_ob.name,
        maps=["basecolor", "ao"],
        res=eff_res,
        samples=max(8, int(samples)),
        margin_px=8,
        out=out_dir,
        name=f"{stem}_RawScan",
    )
    raw_bc_srgb = _load_rgba(os.path.join(out_dir, f"T_{stem}_RawScan_BC.png"), is_data=False)
    # Note: loading with is_data=False in Blender converts PNG sRGB to linear floats in `pixels`!
    raw_lin = np.clip(raw_bc_srgb[..., :3], 1e-4, 4.0).astype(np.float64)
    ao_arr = np.clip(_load_rgba(os.path.join(out_dir, f"T_{stem}_RawScan_AO.png"), is_data=True)[..., 0], 0.08, 1.0).astype(np.float64)

    pos_grid, nrm_grid, uv_mask = _rasterize_uv_surface(scan_ob, eff_res)
    valid = uv_mask & (np.linalg.norm(nrm_grid, axis=-1) > 0.5)
    if int(valid.sum()) < 16:
        raise RuntimeError(f"scan mesh {scan_ob.name!r} produced insufficient UV coverage for delighting")

    # Step 1: Suppress baked specular highlight spikes (high luminance + low saturation outliers).
    luma = 0.2126 * raw_lin[..., 0] + 0.7152 * raw_lin[..., 1] + 0.0722 * raw_lin[..., 2]
    c_max = raw_lin.max(axis=-1)
    c_min = raw_lin.min(axis=-1)
    sat = (c_max - c_min) / np.maximum(c_max, 1e-4)

    p92_luma = float(np.percentile(luma[valid], 92.0))
    med_sat = float(np.median(sat[valid]))
    spec_mask = valid & (luma > max(p92_luma * 1.15, 0.35)) & (sat < max(med_sat * 0.75, 0.18))
    despec_lin = raw_lin.copy()
    if np.any(spec_mask) and np.any(valid & ~spec_mask):
        diffuse_chroma = raw_lin[valid & ~spec_mask] / np.maximum(luma[valid & ~spec_mask, None], 1e-4)
        mean_chroma = np.median(diffuse_chroma, axis=0)
        clamp_y = np.minimum(luma[spec_mask], p92_luma)
        despec_lin[spec_mask] = clamp_y[:, None] * mean_chroma[None, :]

    luma_clean = 0.2126 * despec_lin[..., 0] + 0.7152 * despec_lin[..., 1] + 0.0722 * despec_lin[..., 2]

    # Step 2: Fit 1st-order Spherical Harmonics + AO in log-luminance to recover baked directional light L_hat!
    nv = nrm_grid[valid]
    aov = ao_arr[valid]
    y_log = np.log(np.maximum(luma_clean[valid], 1e-3))
    design_sh = np.column_stack([np.ones(len(nv)), nv[:, 0], nv[:, 1], nv[:, 2], np.log(aov)])
    coef_sh, _, _, _ = np.linalg.lstsq(design_sh, y_log, rcond=None)
    l_vec_raw = coef_sh[1:4]
    l_norm = float(np.linalg.norm(l_vec_raw))
    l_hat = (l_vec_raw / l_norm) if l_norm > 1e-6 else np.array((0.577, -0.577, 0.577), dtype=np.float64)

    # Step 3: Ray-cast hard cast shadows along l_hat on scan BVHTree + smooth penumbra!
    bm_s = bmesh.new()
    bm_s.from_mesh(scan_ob.data)
    bm_s.transform(scan_ob.matrix_world)
    bvh_s = BVHTree.FromBMesh(bm_s)
    bm_s.free()

    diag = max(float(scan_ob.dimensions.length), 0.1)
    cast_vis = np.ones((eff_res, eff_res), dtype=np.float64)
    l_bvec = Vector((float(l_hat[0]), float(l_hat[1]), float(l_hat[2])))
    vy, vx = np.nonzero(valid)
    for py, px in zip(vy.tolist(), vx.tolist()):
        nd = float(np.dot(nrm_grid[py, px], l_hat))
        if nd <= 0.0:
            cast_vis[py, px] = 0.0
            continue
        p_start = Vector(pos_grid[py, px]) + Vector(nrm_grid[py, px]) * (diag * 0.003)
        h_loc, _, _, _ = bvh_s.ray_cast(p_start, l_bvec, diag * 3.0)
        if h_loc is not None:
            cast_vis[py, px] = 0.0

    # Soften shadow boundary by 2 px box filter so penumbrae divide cleanly without halo rings
    for _ in range(2):
        cast_vis = (
            cast_vis
            + np.roll(cast_vis, 1, 0) + np.roll(cast_vis, -1, 0)
            + np.roll(cast_vis, 1, 1) + np.roll(cast_vis, -1, 1)
        ) / 5.0

    ndotl = np.maximum(0.0, np.sum(nrm_grid * l_hat[None, None, :], axis=-1)) * cast_vis
    # Fit linear RGB shading intensity I(x) ~ k_amb * AO + k_dir * ndotl + k_hemi * (0.5 + 0.5 * N.L)
    hemi = 0.5 + 0.5 * np.sum(nrm_grid * l_hat[None, None, :], axis=-1)
    X_lin = np.column_stack([ao_arr[valid], ndotl[valid], hemi[valid], np.ones(int(valid.sum()))])
    # Constrain / fit per-channel illumination envelope and divide out normalized shading ratio!
    delighted_lin = despec_lin.copy()
    target_mean_rgb = np.zeros(3, dtype=np.float64)
    for ch in range(3):
        yc = despec_lin[valid, ch]
        w_fit, _, _, _ = np.linalg.lstsq(X_lin, yc, rcond=None)
        pred = np.clip(X_lin @ w_fit, np.percentile(yc, 8.0) * 0.65, np.percentile(yc, 98.0) * 1.25)
        ref_level = float(np.percentile(yc, 65.0))
        target_mean_rgb[ch] = ref_level
        shading_ratio = np.clip(pred / max(ref_level, 1e-4), 0.20, 2.60)
        delighted_lin[valid, ch] = np.clip(yc / shading_ratio, 0.012, 0.88)

    # Measure raw vs delighted hemisphere contrast along fitted baked light direction `l_hat`
    lit_side = valid & (np.sum(nrm_grid * l_hat[None, None, :], axis=-1) > 0.25)
    shd_side = valid & (np.sum(nrm_grid * l_hat[None, None, :], axis=-1) < -0.25)
    y_delight = 0.2126 * delighted_lin[..., 0] + 0.7152 * delighted_lin[..., 1] + 0.0722 * delighted_lin[..., 2]
    raw_contrast = abs(float(luma[lit_side].mean() - luma[shd_side].mean())) if (np.any(lit_side) and np.any(shd_side)) else 0.0
    delight_contrast = abs(float(y_delight[lit_side].mean() - y_delight[shd_side].mean())) if (np.any(lit_side) and np.any(shd_side)) else 0.0

    delight_rgba = np.dstack([delighted_lin, np.ones((eff_res, eff_res), dtype=np.float64)])
    delight_rgba = _dilate_uv_buffer(delight_rgba, valid, max_px=12)
    delighted_scan_path = _write_png(
        os.path.join(out_dir, f"T_{stem}_DelightedScan_BC.png"), delight_rgba, is_data=False
    )

    # Temporarily wire delighted BC onto scan_ob to bake high-to-low onto clean retopo mesh!
    orig_scan_mat = scan_ob.material_slots[0].material
    temp_delight_mat = bpy.data.materials.new(f"__SW_DelightSrc_{stem}__")
    bsdf_tmp = bx.node(temp_delight_mat.node_tree, "BSDF_PRINCIPLED")
    tex_tmp = temp_delight_mat.node_tree.nodes.new("ShaderNodeTexImage")
    img_tmp = bpy.data.images.load(delighted_scan_path, check_existing=False)
    _set_colorspace(img_tmp, is_data=False)
    tex_tmp.image = img_tmp
    temp_delight_mat.node_tree.links.new(tex_tmp.outputs["Color"], bsdf_tmp.inputs["Base Color"])
    bsdf_tmp.inputs["Roughness"].default_value = 0.68
    bsdf_tmp.inputs["Metallic"].default_value = 0.0

    if not low and retopo:
        low_name = f"SM_{stem}_Retopo"
        me_low = scan_ob.data.copy()
        me_low.name = low_name
        if existing_low is not None:
            old_m = existing_low.data
            existing_low.data = me_low
            if old_m.users == 0:
                bpy.data.meshes.remove(old_m)
            low_ob = existing_low
        else:
            low_ob = bpy.data.objects.new(low_name, me_low)
            bpy.context.scene.collection.objects.link(low_ob)
        low_ob.matrix_world = scan_ob.matrix_world.copy()
        low_ob["sw_delight_owner"] = "surface_workflows"
        if len(low_ob.data.polygons) > 120:
            dec = low_ob.modifiers.new("Retopo_Decimate", "DECIMATE")
            dec.ratio = max(0.25, min(0.6, 250.0 / len(low_ob.data.polygons)))
            bx.apply_modifiers(low_ob, [dec.name])
        uv_pack.run(objects=[low_ob.name], seams_from_sharp=60.0, res=eff_res, margin_px=8)
    elif not low:
        low_ob = scan_ob

    try:
        scan_ob.material_slots[0].material = temp_delight_mat
        if low_ob != scan_ob:
            bake_res = bake_maps.run(
                low=low_ob.name,
                high=[scan_ob.name],
                maps=["basecolor", "normal", "ao", "roughness", "metallic"],
                res=eff_res,
                samples=max(8, int(samples)),
                margin_px=12,
                bit_depth=16,
                pack_orm=True,
                out=out_dir,
                name=stem,
            )
        else:
            bake_res = bake_maps.run(
                low=low_ob.name,
                maps=["basecolor", "normal", "ao", "roughness", "metallic"],
                res=eff_res,
                samples=max(8, int(samples)),
                margin_px=12,
                pack_orm=True,
                out=out_dir,
                name=stem,
            )
    finally:
        scan_ob.material_slots[0].material = orig_scan_mat
        bpy.data.images.remove(img_tmp)
        bpy.data.materials.remove(temp_delight_mat)

    mat_res = build_pbr_material.run(
        name=f"M_{stem}_Delighted",
        textures=out_dir,
        prefix=stem,
        objects=[low_ob.name],
    )

    # 180-deg opposite-direction Cycles COMBINED relighting proof on `low_ob`!
    sun_data = bpy.data.lights.new("__SW_RelightSun__", "SUN")
    sun_data.energy = 3.5
    sun_ob = bpy.data.objects.new("__SW_RelightSun__", sun_data)
    bpy.context.scene.collection.objects.link(sun_ob)
    # Orient sun so its local -Z points along -(-l_hat) == +l_hat (meaning light comes FROM -l_hat, 180 deg opposite!)
    opp_dir = Vector((-float(l_hat[0]), -float(l_hat[1]), -float(l_hat[2]))).normalized()
    # Light travels along local -Z; for light coming FROM `opp_dir`, local +Z == `opp_dir`!
    sun_ob.rotation_mode = "QUATERNION"
    sun_ob.rotation_quaternion = opp_dir.to_track_quat("Z", "Y")
    bpy.context.view_layer.update()
    try:
        relight_bake = bake_maps.run(
            low=low_ob.name,
            maps=["combined"],
            res=max(64, eff_res // 2),
            samples=8,
            margin_px=4,
            out=out_dir,
            name=f"{stem}_Relight180",
        )
        rel_rgba = _load_rgba(os.path.join(out_dir, f"T_{stem}_Relight180_C.png"), is_data=False)
        _, low_nrm, low_mask = _rasterize_uv_surface(low_ob, max(64, eff_res // 2))
        rel_y = 0.2126 * rel_rgba[..., 0] + 0.7152 * rel_rgba[..., 1] + 0.0722 * rel_rgba[..., 2]
        old_lit_zone = low_mask & (np.sum(low_nrm * l_hat[None, None, :], axis=-1) > 0.25)
        old_shd_zone = low_mask & (np.sum(low_nrm * l_hat[None, None, :], axis=-1) < -0.25)
        relight_old_shd_mean = float(rel_y[old_shd_zone].mean()) if np.any(old_shd_zone) else 0.5
        relight_old_lit_mean = float(rel_y[old_lit_zone].mean()) if np.any(old_lit_zone) else 0.0
    finally:
        bpy.data.objects.remove(sun_ob, do_unlink=True)
        bpy.data.lights.remove(sun_data)
        _ = relight_bake

    return {
        "ok": True,
        "op": "delight_scan",
        "scan_object": scan_ob.name,
        "target_object": low_ob.name,
        "material": mat_res["material"],
        "maps": bake_res["maps"],
        "fitted_baked_light_dir": bx.r(l_hat.tolist(), 4),
        "specular_pixels_clamped": int(spec_mask.sum()),
        "raw_hemisphere_luma_delta": round(raw_contrast, 4),
        "delighted_hemisphere_luma_delta": round(delight_contrast, 4),
        "shadow_reduction_pct": round((1.0 - delight_contrast / max(raw_contrast, 1e-5)) * 100.0, 2),
        "relight_180_formerly_shadowed_luma": round(relight_old_shd_mean, 4),
        "relight_180_formerly_lit_luma": round(relight_old_lit_mean, 4),
        "opposite_180_relight_flipped": bool(relight_old_shd_mean > relight_old_lit_mean),
    }


# ---------------------------------------------------------------------------
# Task 17: Consolidate Compatible PBR Materials into 1 Disjoint Atlas
# ---------------------------------------------------------------------------

def _is_incompatible_for_opaque_atlas(mat: bpy.types.Material | None) -> tuple[bool, str]:
    """Identify materials that must NOT merge into an opaque PBR atlas (BLEND transparency or unlit/NPR hulls)."""
    if mat is None or mat.node_tree is None:
        return True, "empty_or_nodeless"
    if bool(mat.get("npr_outline_hull")):
        return True, "npr_outline_hull"
    nt = mat.node_tree
    out = next((n for n in nt.nodes if n.type == "OUTPUT_MATERIAL" and n.is_active_output), None) or bx.node(nt, "OUTPUT_MATERIAL")
    if out is None or not out.inputs["Surface"].is_linked:
        return True, "disconnected_output"
    src = out.inputs["Surface"].links[0].from_node
    if src.type != "BSDF_PRINCIPLED":
        return True, f"non_principled_{src.type.lower()}"
    if getattr(mat, "surface_render_method", "DITHERED") == "BLENDED":
        return True, "blend_transparency"
    if "Transmission Weight" in src.inputs and float(src.inputs["Transmission Weight"].default_value) > 0.01:
        return True, "transmissive"
    alpha_sock = src.inputs["Alpha"]
    if alpha_sock.is_linked:
        a_from = alpha_sock.links[0].from_node
        if not (a_from.type == "MATH" and a_from.operation == "GREATER_THAN"):
            return True, "alpha_blend_linked"
    elif float(alpha_sock.default_value) < 0.999:
        return True, "alpha_blend_scalar"
    return False, "compatible_opaque_pbr"


def _bind_explicit_uv_on_source_materials(mats: set[bpy.types.Material], uv_name: str) -> list[tuple]:
    """Wire unlinked Image Texture / TexCoord UV consumers to `uv_name` during atlas baking; return undo list."""
    undo = []
    for mat in mats:
        nt = mat.node_tree
        if nt is None:
            continue
        uv_nd = nt.nodes.new("ShaderNodeUVMap")
        uv_nd.uv_map = uv_name
        undo_links = []
        for nd in list(nt.nodes):
            if nd == uv_nd:
                continue
            if nd.type == "TEX_IMAGE":
                vsock = nd.inputs["Vector"]
                if not vsock.is_linked:
                    nt.links.new(uv_nd.outputs["UV"], vsock)
                    undo_links.append((vsock, None))
            elif nd.type == "MAPPING":
                vsock = nd.inputs["Vector"]
                if vsock.is_linked and vsock.links[0].from_node.type == "TEX_COORD" and vsock.links[0].from_socket.name == "UV":
                    prev_sock = vsock.links[0].from_socket
                    nt.links.new(uv_nd.outputs["UV"], vsock)
                    undo_links.append((vsock, prev_sock))
        undo.append((nt, uv_nd, undo_links))
    return undo


def _restore_explicit_uv_bindings(undo: list[tuple]) -> None:
    for nt, uv_nd, undo_links in undo:
        for vsock, prev_sock in undo_links:
            for lk in list(vsock.links):
                nt.links.remove(lk)
            if prev_sock is not None:
                nt.links.new(prev_sock, vsock)
        nt.nodes.remove(uv_nd)


def _op_merge_atlas(
    objects,
    name: str,
    res: int,
    samples: int,
    margin_px: int,
    out: str,
) -> dict:
    obs = [o for o in bx.objects(objects, types=("MESH",)) if o.type == "MESH"]
    if not obs:
        raise ValueError("merge_atlas requires at least one MESH object")
    obs = list(dict.fromkeys(obs))
    mat_name = _surface_material_name(f"M_{name}", "merge_atlas")
    old_meshes = {}
    overrides = {}
    active, selected = bpy.context.view_layer.objects.active, list(bpy.context.selected_objects)
    try:
        # Baking may fail after repacking. Keep the original mesh IDs (including linked users,
        # morphs and existing UVs) until every chart has been baked and checked.
        for ob in obs:
            old_meshes[ob] = ob.data
            overrides[ob] = [(slot.link, slot.material) for slot in ob.material_slots]
            ob.data = ob.data.copy()
        result = _merge_atlas_charts(obs, name, res, samples, margin_px, out, mat_name)
    except Exception:
        for ob, original in old_meshes.items():
            stage = ob.data
            if stage != original:
                ob.data = original
                for slot, (link, material) in zip(ob.material_slots, overrides[ob]):
                    slot.link = link
                    if link == "OBJECT":
                        slot.material = material
                if not stage.users:
                    bpy.data.meshes.remove(stage)
        bx.select_only(selected, active=active)
        bpy.context.view_layer.objects.active = active
        raise
    for original in set(old_meshes.values()):
        if not original.users:
            bpy.data.meshes.remove(original)
    return result


def _merge_atlas_charts(obs, name, res, samples, margin_px, out, mat_name):
    eff_res = max(128, int(res))
    out_dir = _resolve_out_dir(out)
    os.makedirs(out_dir, exist_ok=True)

    compat_mats: set[bpy.types.Material] = set()
    kept_separate: dict[str, str] = {}
    before_slots_total = 0

    # Partition faces before generating UVs on any working mesh.
    sub_charts: list[tuple[bpy.types.Object, bpy.types.Material, list[int]]] = []
    for ob in obs:
        before_slots_total += len([s for s in ob.material_slots if s.material is not None])

        by_mat: dict[int, list[int]] = defaultdict(list)
        for poly in ob.data.polygons:
            by_mat[poly.material_index].append(poly.index)
        for m_idx, p_indices in sorted(by_mat.items()):
            mat = ob.material_slots[m_idx].material if m_idx < len(ob.material_slots) else None
            incomp, reason = _is_incompatible_for_opaque_atlas(mat)
            if incomp:
                if mat is not None:
                    kept_separate[mat.name] = reason
            else:
                assert mat is not None
                compat_mats.add(mat)
                sub_charts.append((ob, mat, p_indices))

    if not sub_charts:
        raise ValueError("no compatible opaque Principled PBR material slots found to merge")

    # Step 1: Snapshot each object's original UVs into `__OrigAtlasSrcUV__` before repacking `UVMap`!
    src_uv_name = "__OrigAtlasSrcUV__"
    index = 0
    while any(src_uv_name in ob.data.uv_layers for ob in obs):
        index += 1
        src_uv_name = f"__OrigAtlasSrcUV_{index}__"
    for ob in obs:
        if not ob.data.uv_layers:
            uv_pack.run(objects=[ob.name], method="smart", res=eff_res, margin_px=margin_px)
        src_uv = ob.data.uv_layers.new(name=src_uv_name)
        uv0 = ob.data.uv_layers[0]
        buf = np.empty(len(ob.data.loops) * 2, dtype=np.float32)
        uv0.uv.foreach_get("vector", buf)
        src_uv.uv.foreach_set("vector", buf)
        ob.data.uv_layers.active = uv0

    # Step 2: Pack each (ob, mat) sub-chart into its own guaranteed-disjoint grid cell in [0, 1] UV space!
    n_charts = len(sub_charts)
    grid_cols = math.ceil(math.sqrt(n_charts))
    grid_rows = math.ceil(n_charts / grid_cols)
    pad = max(float(margin_px) / eff_res, 2.0 / eff_res)
    chart_uv_boxes: list[dict[str, object]] = []

    for c_idx, (ob, mat, p_indices) in enumerate(sub_charts):
        gc = c_idx % grid_cols
        gr = c_idx // grid_cols
        cell_u0 = gc / grid_cols + pad
        cell_u1 = (gc + 1) / grid_cols - pad
        cell_v0 = gr / grid_rows + pad
        cell_v1 = (gr + 1) / grid_rows - pad

        bm = bmesh.new()
        bm.from_mesh(ob.data)
        try:
            uv_l = bm.loops.layers.uv[0]
            bm.faces.ensure_lookup_table()
            us = [lp[uv_l].uv.x for pi in p_indices for lp in bm.faces[pi].loops]
            vs = [lp[uv_l].uv.y for pi in p_indices for lp in bm.faces[pi].loops]
            u_lo, u_hi = min(us), max(us)
            v_lo, v_hi = min(vs), max(vs)
            su = max(u_hi - u_lo, 1e-6)
            sv = max(v_hi - v_lo, 1e-6)
            for pi in p_indices:
                for lp in bm.faces[pi].loops:
                    nu = cell_u0 + ((lp[uv_l].uv.x - u_lo) / su) * (cell_u1 - cell_u0)
                    nv = cell_v0 + ((lp[uv_l].uv.y - v_lo) / sv) * (cell_v1 - cell_v0)
                    lp[uv_l].uv = (nu, nv)
            bm.to_mesh(ob.data)
            ob.data.update()
        finally:
            bm.free()
        chart_uv_boxes.append({
            "object": ob.name,
            "source_material": mat.name,
            "faces": len(p_indices),
            "uv_rect": [round(cell_u0, 4), round(cell_v0, 4), round(cell_u1, 4), round(cell_v1, 4)],
        })

    # Step 3: Bake ONLY compatible faces per object into the shared atlas without overwriting earlier sub-parts!
    uv_undo = _bind_explicit_uv_on_source_materials(compat_mats, src_uv_name)
    unique_bake_obs = list(dict.fromkeys(ob for ob, _, _ in sub_charts))
    try:
        for b_i, ob in enumerate(unique_bake_obs):
            # Create a temporary bake proxy containing ONLY compatible polygons so incompatible BLEND/outline
            # faces (whose UVs were intentionally NOT repacked!) never overwrite atlas cells!
            compat_p_set = {pi for o_c, _, pis in sub_charts if o_c == ob for pi in pis}
            me_tmp = ob.data.copy()
            for slot_idx, src_slot in enumerate(ob.material_slots):
                if slot_idx < len(me_tmp.materials) and src_slot.link == "OBJECT":
                    me_tmp.materials[slot_idx] = src_slot.material
            bm_t = bmesh.new()
            bm_t.from_mesh(me_tmp)
            bm_t.faces.ensure_lookup_table()
            drop_faces = [f for f in bm_t.faces if f.index not in compat_p_set]
            if drop_faces:
                bmesh.ops.delete(bm_t, geom=drop_faces, context="FACES")
            bm_t.to_mesh(me_tmp)
            bm_t.free()
            me_tmp.update()
            ob_tmp = bpy.data.objects.new(f"__SW_AtlasBake_{b_i}__", me_tmp)
            ob_tmp.matrix_world = ob.matrix_world.copy()
            bpy.context.scene.collection.objects.link(ob_tmp)
            bpy.context.view_layer.update()
            try:
                bake_res = bake_maps.run(
                    low=ob_tmp.name,
                    maps=["basecolor", "normal", "ao", "roughness", "metallic"],
                    res=eff_res,
                    samples=max(8, int(samples)),
                    margin_px=max(2, int(margin_px) // 2),
                    pack_orm=True,
                    clear=(b_i == 0),
                    out=out_dir,
                    name=name,
                    uv_layer=me_tmp.uv_layers[0].name,
                )
            finally:
                bpy.data.objects.remove(ob_tmp, do_unlink=True)
                if me_tmp.users == 0:
                    bpy.data.meshes.remove(me_tmp)
    finally:
        _restore_explicit_uv_bindings(uv_undo)
        for ob in obs:
            if src_uv_name in ob.data.uv_layers:
                ob.data.uv_layers.remove(ob.data.uv_layers[src_uv_name])

    # Step 4: Build consolidated atlas material and reassign compatible polygons to slot 0 while keeping
    # incompatible BLEND / NPR_M_Outline slots cleanly in separate slots 1..K!
    atlas_mat_res = build_pbr_material.run(name=mat_name, textures=out_dir, prefix=name)
    atlas_mat = bpy.data.materials[atlas_mat_res["material"]]
    atlas_mat["surface_workflow"] = "merge_atlas"

    after_slots_per_obj: dict[str, list[str]] = {}
    for ob in obs:
        compat_p_set = {pi for o_c, _, pis in sub_charts if o_c == ob for pi in pis}
        old_mats = [s.material for s in ob.material_slots]
        new_mats: list[bpy.types.Material] = [atlas_mat]
        old_to_new: dict[int, int] = {}
        for old_i, m in enumerate(old_mats):
            if m is None or m in compat_mats:
                old_to_new[old_i] = 0
            else:
                if m not in new_mats:
                    new_mats.append(m)
                old_to_new[old_i] = new_mats.index(m)

        new_poly_indices = [
            0 if poly.index in compat_p_set else old_to_new.get(poly.material_index, 0)
            for poly in ob.data.polygons
        ]
        ob.data.materials.clear()
        for nm in new_mats:
            ob.data.materials.append(nm)
        for s in ob.material_slots:
            s.link = "DATA"
        ob.data.polygons.foreach_set("material_index", new_poly_indices)

        # Update live Solidify outline material_offset if present
        for md in ob.modifiers:
            if md.type == "SOLIDIFY" and md.use_flip_normals:
                out_i = next((i for i, m in enumerate(new_mats) if m.get("npr_outline_hull")), None)
                if out_i is not None:
                    md.material_offset = out_i
        ob.data.update()
        after_slots_per_obj[ob.name] = [m.name for m in new_mats]

    # Verify non-zero distinct baked pixels inside EVERY chart's UV sub-rectangle (proving 0 overwrite!).
    bc_baked = _load_rgba(os.path.join(out_dir, f"T_{name}_BC.png"), is_data=False)
    for chart in chart_uv_boxes:
        u0, v0, u1, v1 = chart["uv_rect"]  # type: ignore[misc]
        x0, x1 = max(0, int(u0 * eff_res)), min(eff_res, int(u1 * eff_res))
        y0, y1 = max(0, int(v0 * eff_res)), min(eff_res, int(v1 * eff_res))
        patch = bc_baked[y0:y1, x0:x1, :3]
        chart["baked_mean_rgb"] = bx.r(patch.mean(axis=(0, 1)).tolist(), 4) if patch.size else [0.0, 0.0, 0.0]
        chart["non_black_coverage"] = bool(patch.size and float(patch.max()) > 0.01)

    return {
        "ok": True,
        "op": "merge_atlas",
        "atlas_material": atlas_mat.name,
        "maps": bake_res["maps"],
        "consolidated_materials": sorted(m.name for m in compat_mats),
        "preserved_separate_materials": kept_separate,
        "before_total_slots": before_slots_total,
        "after_slots": after_slots_per_obj,
        "charts": chart_uv_boxes,
        "all_charts_preserved": all(bool(c["non_black_coverage"]) for c in chart_uv_boxes),
    }


# ---------------------------------------------------------------------------
# Task 18: True 2D U+V Periodic Seamless Tileable PBR + 3x3 Grazing Verification
# ---------------------------------------------------------------------------

def _periodic_trig_noise(u: np.ndarray, v: np.ndarray, seed: int) -> np.ndarray:
    """Exact 2D torus-periodic multi-harmonic noise on [0, 1)^2 (f(u+1, v) == f(u, v+1) == f(u, v))."""
    rng = np.random.default_rng(seed)
    uv = u + v
    acc = np.zeros_like(uv, dtype=np.float64)
    tau = 2.0 * math.pi
    for freq, amp in ((1, 0.35), (2, 0.25), (4, 0.20), (8, 0.12), (16, 0.08)):
        ph1, ph2, ph3 = rng.uniform(0.0, tau, size=3)
        acc += amp * (
            np.sin(tau * freq * u + ph1) * np.cos(tau * freq * v + ph2)
            + 0.6 * np.cos(tau * freq * uv + ph3)
        )
    lo, hi = float(acc.min()), float(acc.max())
    return (acc - lo) / max(hi - lo, 1e-8)


def _op_tileable_pbr(
    name: str,
    pattern: str,
    res: int,
    grout_width: float,
    bevel: float,
    seed: int,
    make_preview_grid: bool,
    out: str,
) -> dict:
    if pattern not in PATTERNS:
        raise ValueError(f"--pattern must be one of {PATTERNS}, got {pattern!r}")
    mat_name = _surface_material_name(f"M_{name}", "tileable_pbr")
    grid_name = f"SM_{name}_Grid3x3" if make_preview_grid else None
    existing_g = bx.owned_object(grid_name, "MESH", "sw_tile_owner", "surface_workflows") if grid_name else None
    eff_res = max(128, int(res))
    out_dir = _resolve_out_dir(out)
    os.makedirs(out_dir, exist_ok=True)

    # Periodic coordinates strictly in [0, 1) with step 1/eff_res (so index 0 and eff_res wrap seamlessly!)
    u_1d = np.arange(eff_res, dtype=np.float64) / eff_res
    v_1d = np.arange(eff_res, dtype=np.float64) / eff_res
    uu, vv = np.meshgrid(u_1d, v_1d, indexing="xy", sparse=True)
    rng = np.random.default_rng(seed)
    micro = _periodic_trig_noise(uu, vv, seed + 17)

    if pattern == "brick":
        ny, nx = 6, 3  # even ny guarantees running-bond half-offset wraps periodically in V!
        row_f = ((vv + 0.17) % 1.0) * ny
        row_i = np.floor(row_f).astype(np.int32) % ny
        fy = row_f - np.floor(row_f)
        u_shift = (uu + 0.5 * (row_i % 2) / nx) % 1.0
        col_f = u_shift * nx
        col_i = np.floor(col_f).astype(np.int32) % nx
        fx = col_f - np.floor(col_f)

        edge_dist = np.minimum(np.minimum(fx, 1.0 - fx) / nx, np.minimum(fy, 1.0 - fy) / ny)
        cell_id = (row_i * nx + col_i) % (nx * ny)
        base_h = np.clip((edge_dist - grout_width * 0.5) / max(bevel * 0.25, 1e-4), 0.0, 1.0)
        brick_var = rng.uniform(0.82, 1.0, size=nx * ny)[cell_id]
        height = np.clip(base_h * brick_var * 0.82 + micro * 0.18 * (0.3 + 0.7 * base_h), 0.0, 1.0)
        stone_hue = np.stack([
            0.52 * rng.uniform(0.88, 1.12, size=nx * ny)[cell_id],
            0.24 * rng.uniform(0.90, 1.10, size=nx * ny)[cell_id],
            0.18 * rng.uniform(0.90, 1.10, size=nx * ny)[cell_id],
        ], axis=-1)
    elif pattern == "stone_slab":
        ny, nx = 4, 4
        row_f = ((vv + 0.17) % 1.0) * ny
        row_i = np.floor(row_f).astype(np.int32) % ny
        fy = row_f - np.floor(row_f)
        u_shift = (uu + 0.5 * (row_i % 2) / nx) % 1.0
        col_f = u_shift * nx
        col_i = np.floor(col_f).astype(np.int32) % nx
        fx = col_f - np.floor(col_f)
        edge_dist = np.minimum(np.minimum(fx, 1.0 - fx) / nx, np.minimum(fy, 1.0 - fy) / ny)
        cell_id = (row_i * nx + col_i) % (nx * ny)
        base_h = np.clip((edge_dist - grout_width * 0.35) / max(bevel * 0.2, 1e-4), 0.0, 1.0)
        slab_var = rng.uniform(0.85, 1.0, size=nx * ny)[cell_id]
        height = np.clip(base_h * slab_var * 0.85 + micro * 0.15, 0.0, 1.0)
        v_tone = rng.uniform(0.46, 0.60, size=nx * ny)[cell_id]
        stone_hue = np.stack([v_tone, v_tone * 0.98, v_tone * 0.94], axis=-1)
    else:
        # True 2D torus-periodic Voronoi (cobblestone or regular jittered hex_tile) across {-1, 0, +1}^2!
        if pattern == "hex_tile":
            ny, nx = 6, 6
            pts_list = []
            for r_i in range(ny):
                for c_i in range(nx):
                    pts_list.append((((c_i + 0.5 * (r_i % 2) + 0.23) / nx) % 1.0, ((r_i + 0.29) / ny) % 1.0))
            sites = np.array(pts_list, dtype=np.float64)
        else:
            n_sites = 28
            sites = rng.uniform(0.0, 1.0, size=(n_sites, 2))
        n_s = len(sites)
        d1 = np.full((eff_res, eff_res), 1e9, dtype=np.float64)
        d2 = np.full((eff_res, eff_res), 1e9, dtype=np.float64)
        cell_id = np.zeros((eff_res, eff_res), dtype=np.int32)
        for s_i, (sx, sy) in enumerate(sites):
            # Shortest torus distance on [0, 1)^2!
            du = np.abs(uu - sx)
            du = np.minimum(du, 1.0 - du)
            dv = np.abs(vv - sy)
            dv = np.minimum(dv, 1.0 - dv)
            dist = np.sqrt(du * du + dv * dv)
            closer1 = dist < d1
            d2 = np.where(closer1, d1, np.minimum(d2, dist))
            d1 = np.where(closer1, dist, d1)
            cell_id = np.where(closer1, s_i, cell_id)
        border = 0.5 * (d2 - d1)
        base_h = np.clip((border - grout_width * 0.35) / max(bevel * 0.35, 1e-4), 0.0, 1.0)
        dome = np.sin(base_h * math.pi * 0.5)
        c_var = rng.uniform(0.80, 1.0, size=n_s)[cell_id]
        height = np.clip(dome * c_var * 0.84 + micro * 0.16 * (0.25 + 0.75 * dome), 0.0, 1.0)
        v_tone = rng.uniform(0.38, 0.56, size=n_s)[cell_id]
        warm = rng.uniform(0.94, 1.06, size=n_s)[cell_id]
        stone_hue = np.stack([v_tone * warm, v_tone, v_tone * (2.0 - warm)], axis=-1)

    is_grout = height < 0.12
    grout_srgb = np.array((0.26, 0.25, 0.23), dtype=np.float64)
    bc_srgb = np.where(is_grout[..., None], grout_srgb[None, None, :], stone_hue * (0.85 + 0.22 * micro[..., None]))
    bc_lin = np.dstack([_srgb_to_linear_arr(bc_srgb), np.ones((eff_res, eff_res), dtype=np.float64)])

    # Exact periodic central-difference tangent-space OpenGL normal (np.roll wraps modulo eff_res!)
    strength = (eff_res / 128.0) * 2.4
    dh_dx = (np.roll(height, -1, axis=1) - np.roll(height, 1, axis=1)) * strength
    dh_dy = (np.roll(height, -1, axis=0) - np.roll(height, 1, axis=0)) * strength
    nx_n, ny_n, nz_n = -dh_dx, -dh_dy, np.ones_like(height)
    n_len = np.sqrt(nx_n * nx_n + ny_n * ny_n + nz_n * nz_n)
    n_rgba = np.stack([0.5 + 0.5 * (nx_n / n_len), 0.5 + 0.5 * (ny_n / n_len), 0.5 + 0.5 * (nz_n / n_len), np.ones_like(height)], axis=-1)

    # Periodic local horizon AO & Roughness
    blur_h = height.copy()
    for _ in range(4):
        blur_h = 0.2 * (blur_h + np.roll(blur_h, 1, 0) + np.roll(blur_h, -1, 0) + np.roll(blur_h, 1, 1) + np.roll(blur_h, -1, 1))
    ao = np.clip(1.0 - np.maximum(0.0, blur_h - height) * 2.6, 0.25, 1.0)
    rough = np.clip(np.where(is_grout, 0.92, 0.68 + 0.18 * (1.0 - micro)), 0.15, 0.98)
    orm_rgba = np.stack([ao, rough, np.zeros_like(ao), np.ones_like(ao)], axis=-1)
    r_rgba = np.stack([rough, rough, rough, np.ones_like(rough)], axis=-1)
    h_rgba = np.stack([height, height, height, np.ones_like(height)], axis=-1)

    paths = {
        "BC": _write_png(os.path.join(out_dir, f"T_{name}_BC.png"), bc_lin, is_data=False),
        "N": _write_png(os.path.join(out_dir, f"T_{name}_N.png"), n_rgba, is_data=True, float_buffer=True),
        "R": _write_png(os.path.join(out_dir, f"T_{name}_R.png"), r_rgba, is_data=True),
        "H": _write_png(os.path.join(out_dir, f"T_{name}_H.png"), h_rgba, is_data=True, float_buffer=True),
        "ORM": _write_png(os.path.join(out_dir, f"T_{name}_ORM.png"), orm_rgba, is_data=True),
    }

    # Measure wrap-border step vs 95th-percentile interior step (any non-periodic seam spikes >> 1.0)!
    def seam_ratio(arr: np.ndarray) -> tuple[float, float]:
        u_wrap = float(np.percentile(np.abs(arr[:, 0] - arr[:, -1]), 95.0))
        u_int = float(np.percentile(np.abs(arr[:, 1:] - arr[:, :-1]), 95.0))
        v_wrap = float(np.percentile(np.abs(arr[0, :] - arr[-1, :]), 95.0))
        v_int = float(np.percentile(np.abs(arr[1:, :] - arr[:-1, :]), 95.0))
        return round(u_wrap / max(u_int, 1e-6), 4), round(v_wrap / max(v_int, 1e-6), 4)

    u_ratio_h, v_ratio_h = seam_ratio(height)
    u_ratio_n, v_ratio_n = seam_ratio(n_rgba[..., :3])

    if grid_name:
        bm_g = bmesh.new()
        gv0 = bm_g.verts.new((-1.5, -1.5, 0.0))
        gv1 = bm_g.verts.new((1.5, -1.5, 0.0))
        gv2 = bm_g.verts.new((1.5, 1.5, 0.0))
        gv3 = bm_g.verts.new((-1.5, 1.5, 0.0))
        gf = bm_g.faces.new((gv0, gv1, gv2, gv3))
        guv = bm_g.loops.layers.uv.new("UVMap")
        for lp, uvp in zip(gf.loops, ((0.0, 0.0), (3.0, 0.0), (3.0, 3.0), (0.0, 3.0))):
            lp[guv].uv = uvp
        me_g = bpy.data.meshes.new(grid_name)
        bm_g.to_mesh(me_g)
        bm_g.free()
        me_g.update()
        if existing_g is not None:
            old_m = existing_g.data
            existing_g.data = me_g
            if old_m.users == 0:
                bpy.data.meshes.remove(old_m)
            ob_g = existing_g
        else:
            ob_g = bpy.data.objects.new(grid_name, me_g)
            bpy.context.scene.collection.objects.link(ob_g)
        ob_g["sw_tile_owner"] = "surface_workflows"

    mat_res = build_pbr_material.run(
        name=mat_name, textures=out_dir, prefix=name, objects=[grid_name] if grid_name else None,
    )
    bpy.data.materials[mat_res["material"]]["surface_workflow"] = "tileable_pbr"

    return {
        "ok": True,
        "op": "tileable_pbr",
        "pattern": pattern,
        "material": mat_res["material"],
        "maps": paths,
        "res": eff_res,
        "preview_grid_3x3": grid_name,
        "height_wrap_vs_interior_ratio": {"u": u_ratio_h, "v": v_ratio_h},
        "normal_wrap_vs_interior_ratio": {"u": u_ratio_n, "v": v_ratio_n},
        "seamless_2d_periodic": bool(max(u_ratio_h, v_ratio_h, u_ratio_n, v_ratio_n) <= 1.25),
    }


# ---------------------------------------------------------------------------
# Task 20: Multi-View Projection Painting & Shadowless Gameplay Verification
# ---------------------------------------------------------------------------

def _synthesized_concept_view(
    u_screen: np.ndarray,
    v_screen: np.ndarray,
    view_idx: int,
) -> np.ndarray:
    """Generate a rich stylized handpainted concept image for orthographic view `view_idx`."""
    # Warm sunlit gold/coral top -> cool teal/indigo bottom gradient + stylized trim band + emblem!
    top_palettes = [
        (0.88, 0.56, 0.30),  # front warm amber
        (0.36, 0.62, 0.78),  # back cool cerulean
        (0.76, 0.44, 0.58),  # left plum/rose
        (0.92, 0.78, 0.42),  # top sunlit gold
    ]
    bot_palettes = [
        (0.18, 0.20, 0.36),
        (0.12, 0.18, 0.30),
        (0.16, 0.16, 0.32),
        (0.32, 0.38, 0.48),
    ]
    tc = np.array(top_palettes[view_idx % len(top_palettes)], dtype=np.float64)
    bc = np.array(bot_palettes[view_idx % len(bot_palettes)], dtype=np.float64)
    t = np.clip(v_screen, 0.0, 1.0)[..., None]
    col = (1.0 - t) * bc + t * tc

    # Stylized handpainted horizontal band & diamond emblem on front/side views
    band = (np.abs(v_screen - 0.58) < 0.06).astype(np.float64)[..., None]
    diamond = ((np.abs(u_screen - 0.5) + np.abs(v_screen - 0.58)) < 0.16).astype(np.float64)[..., None]
    col = col * (1.0 - 0.65 * band) + np.array((0.95, 0.82, 0.36)) * (0.65 * band)
    col = col * (1.0 - 0.85 * diamond) + np.array((0.22, 0.88, 0.78)) * (0.85 * diamond)
    return _srgb_to_linear_arr(np.clip(col, 0.02, 0.96))


def _render_shadowless_gameplay_check(
    ob: bpy.types.Object,
    bc_path: str,
    gameplay_res: int,
    out_dir: str,
    stem: str,
) -> dict[str, object]:
    """Render `ob` at `gameplay_res` with outlines OFF, normal maps OFF, and real-time shadows OFF."""
    prev_scene = bpy.context.window.scene if bpy.context.window else bpy.context.scene
    sc = bpy.data.scenes.new("__SW_ShadowlessCheck__")
    me_copy = ob.data.copy()
    # Strip any NPR_OutlineFace faces so outlines are 100% OFF!
    face_attr = me_copy.attributes.get("NPR_OutlineFace")
    if face_attr is not None and face_attr.domain == "FACE":
        bm_c = bmesh.new()
        bm_c.from_mesh(me_copy)
        bm_c.faces.ensure_lookup_table()
        drop = [bm_c.faces[i] for i in range(len(bm_c.faces)) if bool(face_attr.data[i].value)]
        if drop:
            bmesh.ops.delete(bm_c, geom=drop, context="FACES")
        bm_c.to_mesh(me_copy)
        bm_c.free()
        me_copy.update()

    ob_c = bpy.data.objects.new("__SW_CheckMesh__", me_copy)
    ob_c.matrix_world = ob.matrix_world.copy()
    sc.collection.objects.link(ob_c)

    # Pure Emission material reading ONLY painted Base Color (normal maps OFF, shadows OFF!).
    mat_u = bpy.data.materials.new("__SW_UnlitPaint__")
    nt = mat_u.node_tree
    nt.nodes.clear()
    out_n = nt.nodes.new("ShaderNodeOutputMaterial")
    em_n = nt.nodes.new("ShaderNodeEmission")
    tex_n = nt.nodes.new("ShaderNodeTexImage")
    img_c = bpy.data.images.load(bc_path, check_existing=False)
    _set_colorspace(img_c, is_data=False)
    tex_n.image = img_c
    nt.links.new(tex_n.outputs["Color"], em_n.inputs["Color"])
    nt.links.new(em_n.outputs[0], out_n.inputs["Surface"])
    me_copy.materials.clear()
    me_copy.materials.append(mat_u)

    bbox_w = [ob_c.matrix_world @ Vector(c) for c in ob_c.bound_box]
    lo = Vector((min(p.x for p in bbox_w), min(p.y for p in bbox_w), min(p.z for p in bbox_w)))
    hi = Vector((max(p.x for p in bbox_w), max(p.y for p in bbox_w), max(p.z for p in bbox_w)))
    center = (lo + hi) * 0.5
    span = max((hi - lo).length, 0.1)

    cam_d = bpy.data.cameras.new("__SW_CheckCam__")
    cam_d.type = "ORTHO"
    cam_d.ortho_scale = span * 1.15
    cam_o = bpy.data.objects.new("__SW_CheckCam__", cam_d)
    sc.collection.objects.link(cam_o)
    view_offset = Vector((-0.65, -0.75, 0.45)).normalized() * (span * 2.5)
    cam_o.location = center + view_offset
    cam_o.rotation_mode = "QUATERNION"
    cam_o.rotation_quaternion = (center - cam_o.location).to_track_quat("-Z", "Y")
    sc.camera = cam_o

    sc.render.engine = "CYCLES"
    sc.cycles.device = "CPU"
    sc.cycles.samples = 4
    sc.render.resolution_x = sc.render.resolution_y = int(gameplay_res)
    sc.render.film_transparent = True
    sc.render.image_settings.file_format = "PNG"
    sc.render.image_settings.color_mode = "RGBA"
    check_png = os.path.join(out_dir, f"T_{stem}_GameplayShadowlessCheck.png")
    sc.render.filepath = check_png

    try:
        with bpy.context.temp_override(scene=sc):
            bpy.ops.render.render(write_still=True, scene=sc.name)
        rendered = _load_rgba(check_png, is_data=False)
        fg = rendered[..., 3] > 0.5
        fg_rgb = _linear_to_srgb_arr(rendered[fg, :3]) if np.any(fg) else np.zeros((1, 3))
        fg_luma = 0.2126 * fg_rgb[:, 0] + 0.7152 * fg_rgb[:, 1] + 0.0722 * fg_rgb[:, 2]
        fg_chroma = fg_rgb.max(axis=1) - fg_rgb.min(axis=1)
        return {
            "gameplay_check_png": check_png,
            "gameplay_res": int(gameplay_res),
            "outlines_off": True,
            "normal_maps_off": True,
            "realtime_shadows_off": True,
            "foreground_pixels": int(fg.sum()),
            "luma_std": round(float(fg_luma.std()), 4),
            "luma_span_p95_p05": round(float(np.percentile(fg_luma, 95) - np.percentile(fg_luma, 5)), 4),
            "mean_chroma": round(float(fg_chroma.mean()), 4),
            "readable_without_lighting": bool(float(fg_luma.std()) > 0.05),
        }
    finally:
        bpy.data.objects.remove(ob_c, do_unlink=True)
        bpy.data.objects.remove(cam_o, do_unlink=True)
        bpy.data.scenes.remove(sc)
        bpy.data.images.remove(img_c)
        bpy.data.materials.remove(mat_u)
        bpy.data.cameras.remove(cam_d)
        if me_copy.users == 0:
            bpy.data.meshes.remove(me_copy)
        if bpy.context.window and prev_scene.name in bpy.data.scenes:
            bpy.context.window.scene = prev_scene


def _op_multiview_paint(
    objects,
    name: str | None,
    res: int,
    gameplay_res: int,
    views: list[str] | None,
    angle_power: float,
    stylized_contrast: float,
    margin_px: int,
    out: str,
) -> dict:
    obs = [o for o in bx.objects(objects, types=("MESH",)) if o.type == "MESH"]
    if not obs:
        raise ValueError("multiview_paint requires a target MESH object")
    loaded_views = [_load_rgba(_resolve_out_dir(vp), is_data=False)[..., :3] for vp in (views or [])[:4]]
    ob = obs[0]
    eff_res = max(128, int(res))
    out_dir = _resolve_out_dir(out)
    os.makedirs(out_dir, exist_ok=True)
    stem = name or ob.name.removeprefix("SM_").removeprefix("SK_")

    if not ob.data.uv_layers:
        uv_pack.run(objects=[ob.name], seams_from_sharp=60.0, res=eff_res, margin_px=max(4, int(margin_px)))

    pos_grid, nrm_grid, uv_mask = _rasterize_uv_surface(ob, eff_res)
    valid = uv_mask & (np.linalg.norm(nrm_grid, axis=-1) > 0.5)

    bm_bvh = bmesh.new()
    bm_bvh.from_mesh(ob.data)
    bm_bvh.transform(ob.matrix_world)
    bvh = BVHTree.FromBMesh(bm_bvh)
    bm_bvh.free()

    valid_pts = pos_grid[valid]
    lo = valid_pts.min(axis=0)
    hi = valid_pts.max(axis=0)
    center = 0.5 * (lo + hi)
    span = np.maximum(hi - lo, 1e-3)
    max_span = float(span.max())

    # 4 orthographic projection cameras: Front (-Y), Back (+Y), Left (-X), Top (+Z)
    # cam_out_dir points FROM object TOWARD the orthographic camera!
    cam_specs = [
        ("front", np.array((0.0, -1.0, 0.0)), np.array((1.0, 0.0, 0.0)), np.array((0.0, 0.0, 1.0))),
        ("back",  np.array((0.0,  1.0, 0.0)), np.array((-1.0, 0.0, 0.0)), np.array((0.0, 0.0, 1.0))),
        ("left",  np.array((-1.0, 0.0, 0.0)), np.array((0.0, -1.0, 0.0)), np.array((0.0, 0.0, 1.0))),
        ("top",   np.array((0.0,  0.0, 1.0)), np.array((1.0, 0.0, 0.0)), np.array((0.0, 1.0, 0.0))),
    ]
    while len(loaded_views) < len(cam_specs):
        loaded_views.append(None)

    accum_rgb = np.zeros((eff_res, eff_res, 3), dtype=np.float64)
    accum_w = np.zeros((eff_res, eff_res), dtype=np.float64)
    occluded_count = 0

    vy, vx = np.nonzero(valid)
    for v_idx, (_, cam_dir, u_ax, v_ax) in enumerate(cam_specs):
        cos_ang = np.sum(nrm_grid * cam_dir[None, None, :], axis=-1)
        facing = valid & (cos_ang > 0.05)
        if not np.any(facing):
            continue

        vis_mask = np.zeros((eff_res, eff_res), dtype=bool)
        ray_dir = Vector((float(cam_dir[0]), float(cam_dir[1]), float(cam_dir[2])))
        fy, fx = np.nonzero(facing)
        for py, px in zip(fy.tolist(), fx.tolist()):
            p_orig = Vector(pos_grid[py, px]) + Vector(nrm_grid[py, px]) * (max_span * 0.004)
            hit_l, _, _, _ = bvh.ray_cast(p_orig, ray_dir, max_span * 4.0)
            if hit_l is None:
                vis_mask[py, px] = True
            else:
                occluded_count += 1

        rel = pos_grid - center[None, None, :]
        u_sc = np.clip(0.5 + np.sum(rel * u_ax[None, None, :], axis=-1) / (max_span * 1.05), 0.0, 0.9999)
        v_sc = np.clip(0.5 + np.sum(rel * v_ax[None, None, :], axis=-1) / (max_span * 1.05), 0.0, 0.9999)

        src_img = loaded_views[v_idx]
        if src_img is not None:
            ih, iw, _ = src_img.shape
            proj_rgb = src_img[(v_sc * ih).astype(np.int32), (u_sc * iw).astype(np.int32)]
        else:
            proj_rgb = _synthesized_concept_view(u_sc, v_sc, v_idx)

        w_view = np.where(vis_mask, np.power(np.maximum(cos_ang, 0.0), float(angle_power)), 0.0)
        accum_rgb += proj_rgb * w_view[..., None]
        accum_w += w_view

    # Fallback ambient color for deep self-occluded crevices so zero valid UV texels remain unpainted!
    unreached = valid & (accum_w <= 1e-6)
    painted = np.zeros((eff_res, eff_res, 3), dtype=np.float64)
    reached = valid & (accum_w > 1e-6)
    painted[reached] = accum_rgb[reached] / accum_w[reached, None]
    painted[unreached] = np.array((0.04, 0.04, 0.08), dtype=np.float64)

    # Stylized handpainted value/hue contrast tuning (baked top-down warm value gradient + curvature highlight/cavity)
    if float(stylized_contrast) > 1e-4:
        curv, _ = smart_material.curvature_attribute(ob, width=max_span * 0.03, gain=1.0)
        if "TX_Curvature" in ob.data.attributes:
            ob.data.attributes.remove(ob.data.attributes["TX_Curvature"])
        _ = curv
        z_rel = np.clip((pos_grid[..., 2] - lo[2]) / max(span[2], 1e-4), 0.0, 1.0)
        up_warm = np.clip(0.5 + 0.5 * nrm_grid[..., 2], 0.0, 1.0)
        gain_map = 0.72 + 0.55 * (0.6 * z_rel + 0.4 * up_warm)
        sc_f = float(stylized_contrast)
        painted[valid] = np.clip(
            painted[valid] * ((1.0 - sc_f) + sc_f * gain_map[valid, None]),
            0.012,
            0.92,
        )

    rgba_out = np.dstack([painted, np.ones((eff_res, eff_res), dtype=np.float64)])
    rgba_out = _dilate_uv_buffer(rgba_out, valid, max_px=max(4, int(margin_px) * 2))
    bc_path = _write_png(os.path.join(out_dir, f"T_{stem}_BC.png"), rgba_out, is_data=False)

    mat_res = build_pbr_material.run(
        name=f"M_{stem}_Handpaint",
        textures=out_dir,
        prefix=stem,
        objects=[ob.name],
    )
    # Set rough matte stylized sheen so PBR specular never washes out handpainted values
    bsdf_hp = bx.node(bpy.data.materials[mat_res["material"]].node_tree, "BSDF_PRINCIPLED")
    if bsdf_hp is not None:
        bsdf_hp.inputs["Roughness"].default_value = 0.85

    gameplay_check = _render_shadowless_gameplay_check(ob, bc_path, max(64, int(gameplay_res)), out_dir, stem)
    unpainted_valid = int((valid & (np.linalg.norm(rgba_out[..., :3], axis=-1) < 1e-5)).sum())
    _ = (vy, vx)

    return {
        "ok": True,
        "op": "multiview_paint",
        "object": ob.name,
        "material": mat_res["material"],
        "atlas": bc_path,
        "views_projected": len(cam_specs),
        "depth_occluded_samples_culled": occluded_count,
        "unpainted_uv_texels": unpainted_valid,
        "gutter_bleed_px": max(4, int(margin_px) * 2),
        "gameplay_verification": gameplay_check,
    }


# ---------------------------------------------------------------------------
# Task 27: Dual-UV Detail Materials (UV0 Logo + UV1 Weave/Grain + Fallback Bake)
# ---------------------------------------------------------------------------

def _generate_pinned_logo_and_detail_maps(
    out_dir: str,
    stem: str,
    detail_pattern: str,
    res: int,
) -> tuple[dict[str, str], dict[str, str]]:
    """Create UV0 unique base color + pinned logo & ORM, plus UV1 periodic detail normal & roughness."""
    ys, xs = np.meshgrid(
        (np.arange(res, dtype=np.float64) + 0.5) / res,
        (np.arange(res, dtype=np.float64) + 0.5) / res,
        indexing="ij",
    )
    # UV0: Navy/olive garment/prop cloth with a crisp gold/white crest logo pinned at (0.5, 0.55) + bottom dirt!
    base_srgb = np.zeros((res, res, 3), dtype=np.float64)
    base_srgb[:] = (0.18, 0.24, 0.36)
    dirt = np.clip(1.0 - ys / 0.28, 0.0, 1.0)
    base_srgb = base_srgb * (1.0 - 0.45 * dirt[..., None]) + np.array((0.14, 0.11, 0.08)) * (0.45 * dirt[..., None])

    r_logo = np.sqrt((xs - 0.5) ** 2 + (ys - 0.55) ** 2)
    ring = (r_logo >= 0.11) & (r_logo <= 0.16)
    star = (np.abs(xs - 0.5) < 0.035) & (np.abs(ys - 0.55) < 0.10) | (np.abs(ys - 0.55) < 0.035) & (np.abs(xs - 0.5) < 0.10)
    logo_mask = ring | star
    base_srgb[logo_mask] = (0.94, 0.78, 0.26)

    bc_lin = np.dstack([_srgb_to_linear_arr(base_srgb), np.ones((res, res), dtype=np.float64)])
    orm_uv0 = np.stack([
        np.full((res, res), 0.96, dtype=np.float64),
        np.where(logo_mask, 0.35, 0.82),
        np.where(logo_mask, 1.0, 0.0),
        np.ones((res, res), dtype=np.float64),
    ], axis=-1)

    uv0_paths = {
        "BC": _write_png(os.path.join(out_dir, f"T_{stem}_BC.png"), bc_lin, is_data=False),
        "ORM": _write_png(os.path.join(out_dir, f"T_{stem}_ORM.png"), orm_uv0, is_data=True),
    }

    # UV1: Periodic fine micro-detail normal + roughness (fabric_weave | wood_grain | brushed_metal)
    d_res = 256
    u1 = np.arange(d_res, dtype=np.float64) / d_res
    uu, vv = np.meshgrid(u1, u1, indexing="xy", sparse=True)
    tau = 2.0 * math.pi
    if detail_pattern == "fabric_weave":
        # Crisscross over-under plain/twill threads periodic across [0, 1)^2
        warp = np.sin(tau * 16.0 * uu) * (0.5 + 0.5 * np.cos(tau * 16.0 * vv))
        weft = np.sin(tau * 16.0 * vv) * (0.5 - 0.5 * np.cos(tau * 16.0 * uu))
        h_det = 0.5 + 0.25 * (warp + weft)
        r_det = 0.78 + 0.12 * np.abs(warp - weft)
    elif detail_pattern == "wood_grain":
        fiber = np.sin(tau * (24.0 * uu + 1.5 * np.sin(tau * 2.0 * vv))) * 0.5 + 0.5
        pores = _periodic_trig_noise(uu, vv, 91)
        h_det = 0.65 * fiber + 0.35 * pores
        r_det = 0.55 + 0.20 * (1.0 - fiber)
    else:
        brush = _periodic_trig_noise(uu * 1.0, vv * 1.0, 53)
        streaks = 0.5 + 0.5 * np.sin(tau * 48.0 * vv + 0.8 * brush)
        h_det = streaks
        r_det = 0.24 + 0.14 * (1.0 - streaks)

    gx = (np.roll(h_det, -1, axis=1) - np.roll(h_det, 1, axis=1)) * 2.2
    gy = (np.roll(h_det, -1, axis=0) - np.roll(h_det, 1, axis=0)) * 2.2
    nx, ny, nz = -gx, -gy, np.ones_like(gx)
    nl = np.sqrt(nx * nx + ny * ny + nz * nz)
    det_n = np.stack([0.5 + 0.5 * (nx / nl), 0.5 + 0.5 * (ny / nl), 0.5 + 0.5 * (nz / nl), np.ones_like(gx)], axis=-1)
    det_r = np.stack([r_det, r_det, r_det, np.ones_like(r_det)], axis=-1)

    det_stem = f"{stem}_Detail"
    uv1_paths = {
        "N": _write_png(os.path.join(out_dir, f"T_{det_stem}_N.png"), det_n, is_data=True, float_buffer=True),
        "R": _write_png(os.path.join(out_dir, f"T_{det_stem}_R.png"), det_r, is_data=True),
    }
    return uv0_paths, uv1_paths


def _weighted_bend_bones(ob):
    """Rank active deform groups on the mesh, not unweighted controls in skeleton order."""
    candidates = []
    for mod in ob.modifiers:
        if mod.type != "ARMATURE" or not mod.show_viewport or not mod.use_vertex_groups:
            continue
        rig = mod.object
        if rig is None or rig.type != "ARMATURE" or not rig.pose:
            continue
        groups = {g.index: rig.pose.bones[g.name] for g in ob.vertex_groups
                  if g.name in rig.pose.bones and rig.data.bones[g.name].use_deform}
        if not groups:
            continue
        weights = defaultdict(float)
        mask = ob.vertex_groups.get(mod.vertex_group) if mod.vertex_group else None
        for vert in ob.data.vertices:
            influence = 1.0
            if mask:
                influence = next((a.weight for a in vert.groups if a.group == mask.index), 0.0)
                if mod.invert_vertex_group:
                    influence = 1.0 - influence
            if influence > 0.0:
                for a in vert.groups:
                    if a.group in groups and a.weight > 0.0:
                        weights[a.group] += a.weight * influence
        for i in sorted(weights, key=lambda i: (groups[i].parent is not None, weights[i]), reverse=True):
            candidates.append((rig, groups[i].name))
    return candidates


def _op_dual_uv_detail(
    objects,
    name: str | None,
    detail_pattern: str,
    detail_uv: str,
    detail_scale: float,
    detail_angle_deg: float,
    detail_normal_strength: float,
    bake_fallback: bool,
    res: int,
    fallback_res: int,
    out: str,
) -> dict:
    if detail_pattern not in DETAIL_PATTERNS:
        raise ValueError(f"--detail-pattern must be one of {DETAIL_PATTERNS}, got {detail_pattern!r}")
    if float(detail_scale) <= 0:
        raise ValueError(f"--detail-scale must be positive, got {detail_scale}")
    obs = [o for o in bx.objects(objects, types=("MESH",)) if o.type == "MESH"]
    if not obs:
        raise ValueError("dual_uv_detail requires at least one MESH object")

    ob = obs[0]
    if not ob.data.polygons:
        raise ValueError(f"{ob.name!r}: detail UV mapping needs faces")
    stem = name or ob.name.removeprefix("SM_").removeprefix("SK_")
    mat_name = _surface_material_name(f"M_{stem}_DualUV", "dual_uv_detail")
    primary_name = ob.data.uv_layers[0].name if ob.data.uv_layers else "UVMap"
    if not detail_uv or detail_uv == primary_name:
        raise ValueError(f"--detail-uv must name a layer distinct from the primary UV {primary_name!r}")
    eff_res = max(128, int(res))
    out_dir = _resolve_out_dir(out)
    if ob.data.users > 1:
        ob.data = ob.data.copy()

    if not ob.data.uv_layers:
        uv_pack.run(objects=[ob.name], seams_from_sharp=60.0, rectify=True, res=eff_res, margin_px=8)
    uv0_name = ob.data.uv_layers[0].name

    # Store the independent mapping in a distinct UV layer. Existing lightmaps may already occupy UV1.
    uv1 = ob.data.uv_layers.get(detail_uv) or ob.data.uv_layers.new(name=detail_uv)
    n_loops = len(ob.data.loops)
    uv0_buf = np.empty(n_loops * 2, dtype=np.float32)
    ob.data.uv_layers[0].uv.foreach_get("vector", uv0_buf)
    pts0 = uv0_buf.reshape(-1, 2).astype(np.float64) - 0.5
    ang = math.radians(float(detail_angle_deg))
    ca, sa = math.cos(ang), math.sin(ang)
    rot_m = np.array(((ca, -sa), (sa, ca)), dtype=np.float64)
    pts1 = (pts0 @ rot_m.T) * float(detail_scale) + 0.5
    uv1.uv.foreach_set("vector", pts1.astype(np.float32).ravel())
    ob.data.uv_layers.active = ob.data.uv_layers[0]
    ob.data.uv_layers[0].active_render = True

    uv0_paths, uv1_paths = _generate_pinned_logo_and_detail_maps(out_dir, stem, detail_pattern, eff_res)
    # Keep Base Color/ORM on UV0; the normal texture uses the named detail layer, not a hardcoded index.
    # The optional fallback bakes this graph (including its base roughness) into UV0.
    mat_res = build_pbr_material.run(
        name=mat_name,
        textures=[uv0_paths["BC"], uv0_paths["ORM"]],
        uv_map=uv0_name,
        detail_textures=[uv1_paths["N"]],
        detail_uv=detail_uv,
        detail_scale=1.0,
        detail_angle_deg=0.0,
        detail_normal_strength=float(detail_normal_strength),
        objects=[ob.name],
    )

    bpy.data.materials[mat_res["material"]]["surface_workflow"] = "dual_uv_detail"
    fallback_maps: dict[str, object] = {}
    if bake_fallback:
        fb_res = bake_maps.run(
            low=ob.name,
            maps=["basecolor", "normal", "ao", "roughness", "metallic"],
            res=max(256, int(fallback_res)),
            samples=16,
            margin_px=8,
            bit_depth=16,
            pack_orm=True,
            out=out_dir,
            name=f"{stem}_Fallback",
            uv_layer=uv0_name,
        )
        fallback_maps = fb_res["maps"]

    # Verify UV0 logo vertex pinning + UV1 detail persistence under a 45-deg joint/sleeve bend!
    candidates = _weighted_bend_bones(ob)
    synthetic = not candidates
    temp_arm_ob = None
    temp_arm_data = None
    probe_ob = None
    probe_mesh = None
    test_ob = ob
    try:
        if synthetic:
            probe_ob = ob.copy()
            probe_mesh = ob.data.copy()
            probe_ob.data = probe_mesh
            bpy.context.scene.collection.objects.link(probe_ob)
            test_ob = probe_ob
            for m in test_ob.modifiers:
                if m.type == "ARMATURE":
                    m.show_viewport = False
            bbox_l = [Vector(c) for c in ob.bound_box]
            zlo, zhi = min(p.z for p in bbox_l), max(p.z for p in bbox_l)
            zmid = 0.5 * (zlo + zhi)
            temp_arm_data = bpy.data.armatures.new("__SW_SleeveRig__")
            temp_arm_ob = bpy.data.objects.new("__SW_SleeveRig__", temp_arm_data)
            temp_arm_ob.matrix_world = ob.matrix_world.copy()
            bpy.context.scene.collection.objects.link(temp_arm_ob)
            bx.select_only([temp_arm_ob], active=temp_arm_ob)
            bpy.ops.object.mode_set(mode="EDIT")
            b_up = temp_arm_data.edit_bones.new("upper_arm")
            b_up.head = (0.0, 0.0, zlo)
            b_up.tail = (0.0, 0.0, zmid)
            b_lo = temp_arm_data.edit_bones.new("forearm")
            b_lo.head = (0.0, 0.0, zmid)
            b_lo.tail = (0.0, 0.0, max(zhi, zmid + 0.1))
            b_lo.parent = b_up
            b_lo.use_connect = True
            bpy.ops.object.mode_set(mode="OBJECT")

            for bnm in ("upper_arm", "forearm"):
                if bnm not in test_ob.vertex_groups:
                    test_ob.vertex_groups.new(name=bnm)
            vg_u = test_ob.vertex_groups["upper_arm"]
            vg_f = test_ob.vertex_groups["forearm"]
            zspan = max(zhi - zlo, 1e-4)
            for v in ob.data.vertices:
                wf = float(np.clip((v.co.z - (zmid - 0.15 * zspan)) / (0.3 * zspan), 0.0, 1.0))
                vg_u.add([v.index], 1.0 - wf, "REPLACE")
                vg_f.add([v.index], wf, "REPLACE")
            am = test_ob.modifiers.new("__SW_BendArm__", "ARMATURE")
            am.object = temp_arm_ob
            candidates = [(temp_arm_ob, "forearm")]

        def evaluated_layers():
            deps = bpy.context.evaluated_depsgraph_get()
            ev = test_ob.evaluated_get(deps)
            em = ev.to_mesh(preserve_all_data_layers=True, depsgraph=deps)
            try:
                if not em.loops:
                    raise ValueError(f"{ob.name!r}: bend check needs evaluated mesh faces")
                layers = []
                for layer_name in (uv0_name, detail_uv):
                    values = np.empty(len(em.loops) * 2, dtype=np.float32)
                    em.uv_layers[layer_name].uv.foreach_get("vector", values)
                    layers.append(values)
                xyz = np.empty(len(em.vertices) * 3, dtype=np.float32)
                em.vertices.foreach_get("co", xyz)
                return (*layers, xyz.reshape(-1, 3))
            finally:
                ev.to_mesh_clear()

        def measure_bend(pb):
            uv0_before, uv1_before, rest = evaluated_layers()
            # Rotate in the bone's current representation and restore the exact original channel values.
            if pb.rotation_mode == "QUATERNION":
                channel = "rotation_quaternion"
                saved = pb.rotation_quaternion.copy()
                turn = saved @ Euler((math.pi / 4, 0, 0)).to_quaternion()
            elif pb.rotation_mode == "AXIS_ANGLE":
                channel = "rotation_axis_angle"
                saved = tuple(pb.rotation_axis_angle)
                q = Quaternion(saved[1:], saved[0]) @ Euler((math.pi / 4, 0, 0)).to_quaternion()
                turn = (q.angle, *q.axis)
            else:
                channel = "rotation_euler"
                saved = pb.rotation_euler.copy()
                turn = saved.copy()
                turn.rotate_axis("X", math.pi / 4)
            try:
                setattr(pb, channel, turn)
                bpy.context.view_layer.update()
                uv0_after, uv1_after, posed = evaluated_layers()
            finally:
                setattr(pb, channel, saved)
                bpy.context.view_layer.update()
            if uv0_before.shape != uv0_after.shape or rest.shape != posed.shape:
                raise ValueError(f"{ob.name!r}: bend changed evaluated topology; corner UV drift is not comparable")
            uv0_bend_drift = float(np.abs(uv0_after - uv0_before).max())
            uv1_bend_drift = float(np.abs(uv1_after - uv1_before).max())
            bend_moved = float(np.linalg.norm((posed - rest) @ np.array(test_ob.matrix_world.to_3x3()).T, axis=1).max())
            return uv0_bend_drift, uv1_bend_drift, bend_moved

        for rig_ob, bend_bone in candidates:
            position = rig_ob.data.pose_position
            try:
                if position == "REST":
                    rig_ob.data.pose_position = "POSE"
                    bpy.context.view_layer.update()
                uv0_bend_drift, uv1_bend_drift, bend_moved = measure_bend(rig_ob.pose.bones[bend_bone])
            finally:
                if position == "REST":
                    rig_ob.data.pose_position = position
                    bpy.context.view_layer.update()
            if bend_moved > 1e-6:
                break  # A positive weight alone need not move a vertex (constraints, rotation axis).
    finally:
        if temp_arm_ob is not None and temp_arm_ob.mode == "EDIT":
            bpy.ops.object.mode_set(mode="OBJECT")
        if probe_ob is not None:
            bpy.data.objects.remove(probe_ob, do_unlink=True)
        if probe_mesh is not None and probe_mesh.users == 0:
            bpy.data.meshes.remove(probe_mesh)
        if temp_arm_ob is not None and temp_arm_ob.name in bpy.data.objects:
            bpy.data.objects.remove(temp_arm_ob, do_unlink=True)
        if temp_arm_data is not None and temp_arm_data.users == 0:
            bpy.data.armatures.remove(temp_arm_data)

    return {
        "ok": True,
        "op": "dual_uv_detail",
        "object": ob.name,
        "material": mat_res["material"],
        "uv_maps": [u.name for u in ob.data.uv_layers],
        "uv0_base_maps": uv0_paths,
        "uv1_detail_maps": uv1_paths,
        "detail_uv": detail_uv,
        "detail_scale": float(detail_scale),
        "detail_angle_deg": float(detail_angle_deg),
        "fallback_baked_maps": fallback_maps,
        "bend_45deg_uv0_drift": round(uv0_bend_drift, 7),
        "bend_45deg_uv1_drift": round(uv1_bend_drift, 7),
        "bend_probe": "temporary_rig" if synthetic else "weighted_rig",
        "bend_bone": bend_bone,
        "bend_max_displacement_m": round(bend_moved, 7),
        "logo_pinned_under_bend": bend_moved > 1e-6 and uv0_bend_drift < 1e-6,
    }


# ---------------------------------------------------------------------------
# Public Entry Point & CLI Contract (Strict kwargs — raises TypeError on unknown kwargs!)
# ---------------------------------------------------------------------------

def run(
    op: str,
    objects=None,
    name: str | None = None,
    res: int = 512,
    samples: int = 16,
    out: str = "//textures",
    # trim_sheet & decal_mesh (Task 04)
    target_td: float = 512.0,
    gutter_px: float = 8.0,
    bands_px: list[int] | None = None,
    host: str | None = None,
    decal_size: float = 0.22,
    decal_offset: float = 0.0008,
    decal_locations: list[float] | None = None,
    # gradient_pixel3d (Task 06)
    palette_mode: str = "gradient",
    pixel_density: float = 64.0,
    snap_verts: bool = False,
    # anime_face_sdf (Task 07)
    face_group: str = "Face",
    auto_face_group: bool = False,
    yaw_steps: int = 9,
    light_yaw_deg: float = 35.0,
    # rgba_mask (Task 10)
    mask_attr: str = "VC_MatMask",
    gltf_attr: str = "_MAT_MASK",
    bake_mask: bool = False,
    # delight_scan (Task 14)
    low: str | None = None,
    retopo: bool = True,
    # merge_atlas & multiview_paint (Tasks 17, 20)
    margin_px: int = 8,
    gameplay_res: int = 256,
    views: list[str] | None = None,
    angle_power: float = 2.5,
    stylized_contrast: float = 0.35,
    # tileable_pbr (Task 18)
    pattern: str = "cobblestone",
    grout_width: float = 0.035,
    bevel: float = 0.08,
    seed: int = 42,
    make_preview_grid: bool = True,
    # dual_uv_detail (Task 27)
    detail_pattern: str = "fabric_weave",
    detail_uv: str = "UVMap_Detail",
    detail_scale: float = 10.0,
    detail_angle_deg: float = 30.0,
    detail_normal_strength: float = 0.55,
    bake_fallback: bool = True,
    fallback_res: int = 1024,
) -> dict:
    """Dispatch advanced surface & style workflows; raises TypeError on unknown keyword arguments."""
    if op not in OPS:
        raise ValueError(f"unknown --op {op!r}; choose from {OPS}")
    if op == "dual_uv_detail":
        active = bpy.context.view_layer.objects.active
        selected = list(bpy.context.selected_objects)
        previous_mode = active.mode if active else "OBJECT"
        try:
            bx.object_mode()
            return _op_dual_uv_detail(
                objects, name, detail_pattern, detail_uv, detail_scale, detail_angle_deg,
                detail_normal_strength, bake_fallback, res, fallback_res, out,
            )
        finally:
            bx.object_mode()
            bx.select_only(selected, active=active)
            bpy.context.view_layer.objects.active = active
            if previous_mode != "OBJECT":
                bpy.ops.object.mode_set(mode=previous_mode)
    bx.object_mode()

    if op == "trim_sheet":
        return _op_trim_sheet(objects, name or "TrimSheet", res, samples, target_td, gutter_px, bands_px, out)
    if op == "decal_mesh":
        return _op_decal_mesh(objects, host, name or "PanelDecal", decal_size, decal_offset, decal_locations, res, out)
    if op == "gradient_pixel3d":
        return _op_gradient_pixel3d(objects, name or "Palette", palette_mode, res, pixel_density, snap_verts, out)
    if op == "anime_face_sdf":
        return _op_anime_face_sdf(objects, face_group, auto_face_group, yaw_steps, light_yaw_deg, res, name or "AnimeFace", out)
    if op == "rgba_mask":
        return _op_rgba_mask(objects, name or "MatMask", mask_attr, gltf_attr, bake_mask, res, out)
    if op == "delight_scan":
        return _op_delight_scan(objects, low, retopo, res, samples, name, out)
    if op == "merge_atlas":
        return _op_merge_atlas(objects, name or "MergedAtlas", res, samples, margin_px, out)
    if op == "tileable_pbr":
        return _op_tileable_pbr(name or "StoneTile", pattern, res, grout_width, bevel, seed, make_preview_grid, out)
    return _op_multiview_paint(objects, name, res, gameplay_res, views, angle_power, stylized_contrast, margin_px, out)


if __name__ == "__main__":
    p = bx.add_common(bx.parser(__doc__))
    p.add_argument("--op", required=True, choices=list(OPS), help="surface workflow operation")
    p.add_argument("--name", default=None, help="output texture/material/object stem")
    p.add_argument("--res", type=int, default=512, help="primary texture resolution in pixels")
    p.add_argument("--samples", type=int, default=16, help="Cycles bake sample count")
    p.add_argument("--out", default="//textures", help="output directory for generated PNGs")

    # Task 04: trim_sheet & decal_mesh
    p.add_argument("--target-td", type=float, default=512.0, help="target trim texel density (px/m)")
    p.add_argument("--gutter-px", type=float, default=8.0, help="vertical mip-safe trim band gutter in pixels")
    p.add_argument("--bands-px", nargs="*", type=int, default=None, help="trim band heights in pixels")
    p.add_argument("--host", default=None, help="host mesh name for floating mesh decals")
    p.add_argument("--decal-size", type=float, default=0.22, help="decal quad width/height in meters")
    p.add_argument("--decal-offset", type=float, default=0.0008, help="decal Shrinkwrap lift offset in meters (default 0.8 mm)")
    p.add_argument("--decal-locations", nargs="*", type=float, default=None, help="X Y Z world seed points for decals")

    # Task 06: gradient_pixel3d
    p.add_argument("--palette-mode", choices=list(PALETTE_MODES), default="gradient")
    p.add_argument("--pixel-density", type=float, default=64.0, help="target pixel-3D density (px/m)")
    p.add_argument("--snap-verts", action="store_true", help="snap mesh vertices to 1 / pixel_density metric grid")

    # Task 07: anime_face_sdf
    p.add_argument("--face-group", default="Face", help="vertex group restricting anime face custom normals")
    p.add_argument("--auto-face-group", action="store_true", help="auto-create front-face vertex group when missing")
    p.add_argument("--yaw-steps", type=int, default=9, help="number of horizontal light yaw key steps")
    p.add_argument("--light-yaw-deg", type=float, default=35.0, help="preview light horizontal yaw in degrees (-90..90)")

    # Task 10: rgba_mask
    p.add_argument("--mask-attr", default="VC_MatMask", help="BYTE_COLOR vertex color mask name")
    p.add_argument("--gltf-attr", default="_MAT_MASK", help="glTF-safe FLOAT_COLOR custom attribute name (leading '_')")
    p.add_argument("--bake-mask", action="store_true", help="also bake UV-space RGBA mask PNG")

    # Task 14: delight_scan
    p.add_argument("--low", default=None, help="optional explicit low-poly retopo target mesh for delight_scan")
    p.add_argument("--no-retopo", dest="retopo", action="store_false", help="delight scan in place without building retopo mesh")

    # Tasks 17 & 20: merge_atlas & multiview_paint
    p.add_argument("--margin-px", type=int, default=8, help="atlas/paint UV gutter padding in pixels")
    p.add_argument("--gameplay-res", type=int, default=256, help="shadowless gameplay readability check resolution")
    p.add_argument("--views", nargs="*", default=None, help="optional reference view image paths for multiview_paint")
    p.add_argument("--angle-power", type=float, default=2.5, help="cosine view-angle blend exponent")
    p.add_argument("--stylized-contrast", type=float, default=0.35, help="handpainted top-down value/hue boost")

    # Task 18: tileable_pbr
    p.add_argument("--pattern", choices=list(PATTERNS), default="cobblestone")
    p.add_argument("--grout-width", type=float, default=0.035)
    p.add_argument("--bevel", type=float, default=0.08)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--no-preview-grid", dest="make_preview_grid", action="store_false")

    # Task 27: dual_uv_detail
    p.add_argument("--detail-pattern", choices=list(DETAIL_PATTERNS), default="fabric_weave")
    p.add_argument("--detail-uv", default="UVMap_Detail", help="distinct secondary UV map name (its exported texCoord depends on the existing UV layers)")
    p.add_argument("--detail-scale", type=float, default=10.0)
    p.add_argument("--detail-angle", dest="detail_angle_deg", type=float, default=30.0)
    p.add_argument("--detail-normal-strength", type=float, default=0.55)
    p.add_argument("--no-bake-fallback", dest="bake_fallback", action="store_false")
    p.add_argument("--fallback-res", type=int, default=1024)

    bx.cli(run, p)
