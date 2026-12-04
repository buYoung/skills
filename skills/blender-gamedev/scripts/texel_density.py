"""Measure and optionally equalize texel density (px/m) on active UV maps.

Reports area-weighted mean px/m, island min/max, island count, and max/min spread.
When --set TARGET is given, operates ONCE per unique (mesh, active UV map) so linked
mesh instances with identical per-island density scales are never scaled twice, and refuses
upfront (ok: false) if ANY corresponding UV island across linked users requires a different
UV scale (including anisotropic scales with matching averages such as (2,1,1) vs (1,2,1)).
Repacks without rescaling according to --pack:
  shared      : pack all unique target meshes together into one shared 0-1 atlas (default)
  by-material : group targets by assigned material set and pack each group together
  separate    : pack each unique mesh independently into its own 0-1 UV space
  none        : scale islands in place without repacking

Usage:
  blender -b f.blend -P texel_density.py -- [--objects A B] [--res 2048] [--set 512]
      [--margin-px 8] [--pack shared|by-material|separate|none] [--uv-layer UVMap] [--save out.blend]
  MCP: import texel_density; print(texel_density.run(objects=["SM_Crate"], res=2048, set=512))
"""
from __future__ import annotations

import math
import os
import sys

import bmesh
import bpy

sys.dont_write_bytecode = True  # before the first local import on a raw Blender -P invocation
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bpyx as bx  # noqa: E402

PACK_MODES = ("shared", "by-material", "separate", "none")
LINKED_SCALE_TOL_RATIO = 1.01


def _collect_uv_islands(bm: bmesh.types.BMesh, uv_layer) -> list[list[bmesh.types.BMFace]]:
    """Group faces connected across shared UV edge coordinates into UV islands."""
    visited: set[int] = set()
    islands: list[list[bmesh.types.BMFace]] = []
    for face in bm.faces:
        if face.index in visited:
            continue
        stack = [face]
        island: list[bmesh.types.BMFace] = []
        visited.add(face.index)
        while stack:
            cur = stack.pop()
            island.append(cur)
            for loop in cur.loops:
                radial = loop.link_loop_radial_next
                nbr = radial.face
                if nbr.index in visited or radial == loop:
                    continue
                a1, a2 = loop[uv_layer].uv, loop.link_loop_next[uv_layer].uv
                b1, b2 = radial.link_loop_next[uv_layer].uv, radial[uv_layer].uv
                if (a1 - b1).length < 1e-5 and (a2 - b2).length < 1e-5:
                    visited.add(nbr.index)
                    stack.append(nbr)
        islands.append(island)
    return islands


def _face_uv_area(face: bmesh.types.BMFace, uv_layer) -> float:
    pts = [loop[uv_layer].uv for loop in face.loops]
    return abs(sum(pts[i].x * pts[i - 1].y - pts[i - 1].x * pts[i].y for i in range(len(pts)))) * 0.5


def _mesh_uv_areas(me):
    """Shoelace area in polygon-loop order; include the closing edge of each polygon."""
    import numpy as np
    xy = np.empty((len(me.loops), 2), dtype=np.float32)
    me.uv_layers.active.uv.foreach_get("vector", xy.ravel())
    xy = xy.astype(np.float64)
    counts = np.empty(len(me.polygons), dtype=np.int32)
    me.polygons.foreach_get("loop_total", counts)
    ends = np.cumsum(counts)
    starts = ends - counts
    previous = np.arange(len(xy)) - 1
    previous[starts] = ends - 1
    terms = xy[:, 0] * xy[previous, 1] - xy[previous, 0] * xy[:, 1]
    # Use the same Python summation and polygon order as the BMesh path.
    values = terms.tolist()
    return [abs(sum(values[a:b])) * 0.5 for a, b in zip(starts.tolist(), ends.tolist())]


def _measure_density(ob: bpy.types.Object, res: int):
    """Return (mean_px_per_m, [(island_px_per_m, [face_indices]), ...]) or (None, None) if no UV."""
    bm = bmesh.new()
    bm.from_mesh(ob.data)
    try:
        bm.transform(ob.matrix_world)
        uv_layer = bm.loops.layers.uv.active
        if uv_layer is None:
            return None, None
        bm.faces.ensure_lookup_table()
        island_stats: list[tuple[float, list[int]]] = []
        total_world = 0.0
        total_uv = 0.0
        areas = _mesh_uv_areas(ob.data) if len(bm.faces) >= 128 else None
        for island in _collect_uv_islands(bm, uv_layer):
            world_area = sum(f.calc_area() for f in island)
            uv_area = sum(_face_uv_area(f, uv_layer) for f in island) if areas is None else sum(areas[f.index] for f in island)
            total_world += world_area
            total_uv += uv_area
            if world_area > 1e-10:
                density = math.sqrt(uv_area / world_area) * res
                island_stats.append((density, sorted(f.index for f in island)))
        mean = math.sqrt(total_uv / total_world) * res if total_world > 1e-10 else 0.0
        return mean, island_stats
    finally:
        bm.free()


def _island_density_map(island_stats: list[tuple[float, list[int]]]) -> dict[tuple[int, ...], float]:
    return {tuple(faces): density for density, faces in island_stats}


def _check_linked_compatibility(
    entries: list[tuple[bpy.types.Object, float, list[tuple[float, list[int]]]]],
) -> str | None:
    """Verify every corresponding UV island across linked users requires the same UV scale."""
    if len(entries) <= 1:
        return None
    maps = [_island_density_map(islands) for _, _, islands in entries]
    names = [ob.name for ob, _, _ in entries]
    mesh_name = entries[0][0].data.name

    all_keys = set().union(*(m.keys() for m in maps))
    for ikey in sorted(all_keys):
        vals = [m.get(ikey) for m in maps]
        if any(v is None for v in vals):
            return (
                f"linked mesh conflict: objects {names} share mesh {mesh_name!r} with mismatched "
                "non-degenerate UV islands; make mesh data single-user or unify object transforms before --set"
            )
        lo, hi = min(vals), max(vals)
        if hi > 1e-6 and (hi / max(lo, 1e-6)) > LINKED_SCALE_TOL_RATIO:
            return (
                f"linked mesh conflict: objects {names} share mesh {mesh_name!r} with incompatible "
                f"per-island world scales ({round(lo, 2)} vs {round(hi, 2)} px/m on faces {list(ikey[:4])}); "
                "make mesh data single-user or unify object scales before --set"
            )
    return None


def _scale_islands(
    ob: bpy.types.Object,
    island_stats: list[tuple[float, list[int]]],
    target: float,
) -> int:
    """Scale every non-degenerate UV island on `ob` to `target` px/m around its UV centroid."""
    bm = bmesh.new()
    bm.from_mesh(ob.data)
    uv_layer = bm.loops.layers.uv.active
    bm.faces.ensure_lookup_table()
    skipped_degenerate = 0
    for density, face_indices in island_stats:
        if density <= 1e-6:
            skipped_degenerate += 1
            continue
        scale_factor = target / density
        loops = [loop for idx in face_indices for loop in bm.faces[idx].loops]
        center = sum((loop[uv_layer].uv for loop in loops), loops[0][uv_layer].uv * 0.0) / len(loops)
        for loop in loops:
            loop[uv_layer].uv = center + (loop[uv_layer].uv - center) * scale_factor
    bm.to_mesh(ob.data)
    bm.free()
    return skipped_degenerate


def _pack_group(group: list[bpy.types.Object], res: int, margin_px: int) -> None:
    """Repack UV islands across `group` together without rescaling."""
    if not group:
        return
    bx.select_only(group)
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.uv.select_all(action="SELECT")
    bpy.ops.uv.pack_islands(
        scale=False,
        rotate=True,
        rotate_method="CARDINAL",
        shape_method="AABB",
        margin_method="FRACTION",
        margin=margin_px / res,
    )
    bpy.ops.object.mode_set(mode="OBJECT")


def _build_pack_groups(obs: list[bpy.types.Object], pack_mode: str) -> list[list[bpy.types.Object]]:
    if pack_mode == "none":
        return []
    if pack_mode == "shared":
        return [obs] if obs else []
    if pack_mode == "separate":
        return [[ob] for ob in obs]
    groups: dict[tuple[str, ...], list[bpy.types.Object]] = {}
    for ob in obs:
        sig = tuple(sorted({s.material.name for s in ob.material_slots if s.material}))
        groups.setdefault(sig, []).append(ob)
    return list(groups.values())


def run(
    objects=None,
    res: int = 2048,
    set: float | None = None,  # noqa: A002
    margin_px: int = 8,
    pack: str = "shared",
    uv_layer: str | None = None,
) -> dict:
    """Measure texel density (px/m) and optionally equalize and pack UV islands."""
    if res <= 0:
        raise ValueError("--res must be positive")
    if set is not None and set <= 0.0:
        raise ValueError("--set target density must be positive")
    if pack not in PACK_MODES:
        raise ValueError(f"unknown --pack {pack!r}: expected one of {PACK_MODES}")

    bx.object_mode()
    obs_all = [o for o in bx.objects(objects, types=("MESH",)) if o.type == "MESH"]
    saved_uv_active: dict[int, str] = {}
    if uv_layer:
        for ob in obs_all:
            if uv_layer not in ob.data.uv_layers:
                raise KeyError(f"UV layer {uv_layer!r} not found on {ob.name!r}")
        for ob in obs_all:
            ptr = ob.data.as_pointer()
            if ptr not in saved_uv_active and ob.data.uv_layers.active is not None:
                saved_uv_active[ptr] = ob.data.uv_layers.active.name
            ob.data.uv_layers.active = ob.data.uv_layers[uv_layer]

    report: dict = {}
    valid_entries: list[tuple[bpy.types.Object, float, list[tuple[float, list[int]]]]] = []
    atlas_fits: bool | None = None

    try:
        for ob in obs_all:
            mean, islands = _measure_density(ob, res)
            if mean is None:
                report[ob.name] = {"error": "no UV map"}
                continue
            densities = [d for d, _ in islands] or [0.0]
            report[ob.name] = {
                "px_per_m": round(mean, 1),
                "island_min": round(min(densities), 1),
                "island_max": round(max(densities), 1),
                "islands": len(islands),
                "spread": round(max(densities) / max(min(densities), 1e-6), 2),
            }
            valid_entries.append((ob, mean, islands))

        if set is not None and valid_entries:
            mesh_groups: dict[tuple[int, str], list[tuple[bpy.types.Object, float, list[tuple[float, list[int]]]]]] = {}
            for entry in valid_entries:
                ob = entry[0]
                key = (ob.data.as_pointer(), ob.data.uv_layers.active.name)
                mesh_groups.setdefault(key, []).append(entry)

            for entries in mesh_groups.values():
                err = _check_linked_compatibility(entries)
                if err is not None:
                    return {
                        "ok": False,
                        "res": res,
                        "pack": pack,
                        "objects": report,
                        "error": err,
                    }

            skipped_by_key: dict[tuple[int, str], int] = {}
            rep_obs: list[bpy.types.Object] = []
            for key, entries in mesh_groups.items():
                rep_ob, _, rep_islands = entries[0]
                skipped_by_key[key] = _scale_islands(rep_ob, rep_islands, set)
                rep_obs.append(rep_ob)
                if len(entries) > 1:
                    shared_names = [o.name for o, _, _ in entries]
                    for ob, _, _ in entries:
                        report[ob.name]["shared_mesh_users"] = shared_names

            for group in _build_pack_groups(rep_obs, pack):
                _pack_group(group, res, margin_px)

            all_fit = True
            for ob, _, _ in valid_entries:
                key = (ob.data.as_pointer(), ob.data.uv_layers.active.name)
                mean_after, islands_after = _measure_density(ob, res)
                dens_after = [d for d, _ in (islands_after or [])] or [0.0]
                if len(ob.data.polygons) >= 128:
                    import numpy as np
                    uv = ob.data.uv_layers.active.uv
                    raw = np.empty(len(uv) * 2, dtype=np.float32)
                    uv.foreach_get("vector", raw)
                    coords = raw.astype(np.float64)
                    overflow = bool(np.any(coords > 1.0001) or np.any(coords < -1e-4))
                else:
                    uv_coords = [d.uv for d in ob.data.uv_layers.active.data]
                    overflow = any(u.x > 1.0001 or u.y > 1.0001 or u.x < -1e-4 or u.y < -1e-4 for u in uv_coords)
                if overflow:
                    all_fit = False
                info: dict = {
                    "px_per_m": round(mean_after or 0.0, 1),
                    "island_min": round(min(dens_after), 1),
                    "island_max": round(max(dens_after), 1),
                    "spread": round(max(dens_after) / max(min(dens_after), 1e-6), 2),
                    "fits_0_1": not overflow,
                }
                if skipped_by_key.get(key):
                    info["skipped_zero_area_islands"] = skipped_by_key[key]
                if overflow:
                    info["hint"] = (
                        "density exceeds 0-1 UV space: lower --set, raise --res, or "
                        "split into modular material slots, trim sheets, or detail maps (avoid UDIMs in game engines)"
                    )
                report[ob.name]["after"] = info
            atlas_fits = all_fit
    finally:
        for ob in obs_all:
            prev_uv = saved_uv_active.get(ob.data.as_pointer())
            if prev_uv and prev_uv in ob.data.uv_layers:
                ob.data.uv_layers.active = ob.data.uv_layers[prev_uv]

    res_out: dict = {"ok": True, "res": res, "pack": pack, "objects": report}
    if uv_layer:
        res_out["uv_layer"] = uv_layer
    if atlas_fits is not None:
        res_out["atlas_fits_0_1"] = atlas_fits
    return res_out


if __name__ == "__main__":
    p = bx.add_common(bx.parser(__doc__))
    p.add_argument("--res", type=int, default=2048, help="texture resolution in pixels")
    p.add_argument("--set", type=float, default=None, help="equalize all islands to target px/m")
    p.add_argument("--margin-px", type=int, default=8, help="mip-safe island padding in pixels")
    p.add_argument("--pack", default="shared", choices=list(PACK_MODES),
                   help="repack strategy after scaling (shared default keeps multi-object atlases disjoint)")
    p.add_argument("--uv-layer", default=None, help="target UV map name (default: active UV map)")
    bx.cli(run, p)
