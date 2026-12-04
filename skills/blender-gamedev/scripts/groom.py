"""Game hair-card and strand-atlas generation pipeline (Blender 5.3+ procedural hair assets).

IMPORTANT: Raw Blender hair curves (CURVES objects created by --surface) are ONLY an intermediate
generation and bake source for hair cards and strand atlas textures. NEVER export raw hair curves
to a game engine — always convert to game-ready UV-mapped hair-card meshes + atlas maps via --cards.

Stage 1 (--surface): builds procedural guide/child curves on a UV-mapped scalp mesh using
Blender's bundled `procedural_hair_node_assets.blend` modifiers.
Stage 2 (--cards): samples well-spaced ribbons along the evaluated groom (<name>_Cards mesh,
UV v: root 0 -> tip 1, one atlas column per card) and projects representative clumps, radii,
and material color/melanin from the actual supplied groom (using cumulative root-to-tip arc
length and a local curve frame so upward, downward, horizontal, and 3D grooms all project cleanly)
into orthographic Cycles CPU strand atlases: T_<name>_BC.png, T_<name>_RootTip.png, T_<name>_ID.png.
Preflights output ownership so pre-existing artist meshes/curves are never overwritten.
Stage 1 rebuilds record each generated modifier's name AND all of its input values; a stock hair
modifier at a recorded name whose inputs no longer match (replaced or edited by an artist, or recorded
without input values by an older version), or whose inputs are keyed or driven, is never updated or
deleted: it is kept when its pass is disabled and the rebuild is refused when its pass is still requested.

Usage:
  blender -b head.blend -P groom.py -- --surface Head [--mask Scalp] [--density 2000]
      [--children 100000] [--viewport 0.2] [--length 0.12] [--points 12] [--clump 0.5]
      [--curl 0] [--droop 0.8] [--noise 0.003] [--radius 0.00005] [--name Hair] [--save out.blend]
  blender -b head.blend -P groom.py -- --cards Hair [--tier base|volume|flyaway]
      [--card-count 120] [--card-segments 4] [--card-width 0.012] [--taper 0.7] [--alpha-clip 0.5]
      [--card-name Hair_Cards] [--reuse-atlas //textures] [--atlas-columns 8] [--atlas-res 1024]
      [--atlas-samples 16] [--out //textures] [--save out.blend]
  MCP: import groom; print(groom.run(surface="Head", density=2000, length=0.12))
"""
from __future__ import annotations

import json
import math
import os
import random
import re
import sys
import tempfile
from contextlib import contextmanager, nullcontext

import bpy
import numpy as np
from mathutils import Matrix, Vector

sys.dont_write_bytecode = True  # before the first local import on a raw Blender -P invocation
sys.path.insert(0, os.path.dirname(__file__))
import _bpyx as bx  # noqa: E402

ASSETS = (
    "Generate Hair Curves",
    "Interpolate Hair Curves",
    "Clump Hair Curves",
    "Curl Hair Curves",
    "Displace Hair Curves",
    "Shrinkwrap Hair Curves",
    "Hair Curves Noise",
    "Set Hair Curve Profile",
)

RAW_CURVES_EXPORT_NOTE = (
    "Raw hair curves (CURVES) are an intermediate bake/card-generation source only and must NEVER "
    "be exported raw to a game engine. Run groom.py --cards <HairName> to generate game-ready "
    "hair-card meshes and strand atlas textures."
)

CARDS_EXPORT_NOTE = (
    "Export the generated *_Cards mesh and T_<name>_BC / RootTip / ID strand atlas textures. "
    "Exclude or remove the intermediate CURVES source object before exporting to a game engine."
)

CARD_TIERS: dict[str, dict[str, float]] = {
    "base": {"width": 0.016, "taper": 0.45, "alpha_clip": 0.35},
    "volume": {"width": 0.012, "taper": 0.70, "alpha_clip": 0.50},
    "flyaway": {"width": 0.005, "taper": 0.90, "alpha_clip": 0.55},
}


def _preflight_output(name: str, expected_type: str, source_name: str) -> None:
    """Refuse overwriting source objects or pre-existing unowned artist objects."""
    if not name:
        raise ValueError("output object name must be non-empty")
    if name == source_name:
        raise ValueError(f"output name {name!r} collides with source object {source_name!r}")
    existing = bpy.data.objects.get(name)
    if existing is None:
        return
    is_owned = (
        existing.type == expected_type
        and existing.get("groom_owner") == "groom"
        and existing.get("groom_source") == source_name
    )
    if not is_owned:
        raise ValueError(
            f"refusing to overwrite existing object {name!r} not owned by groom.py for {source_name!r}"
        )


def _load_hair_assets() -> dict[str, bpy.types.NodeTree]:
    path = os.path.join(
        bpy.utils.system_resource("DATAFILES"),
        "assets",
        "nodes",
        "procedural_hair_node_assets.blend",
    )
    if not os.path.exists(path):
        raise FileNotFoundError(f"Blender bundled hair node assets not found at {path}")
    need = [n for n in ASSETS if n not in bpy.data.node_groups]
    if need:
        with bpy.data.libraries.load(path, link=False) as (_, dst):
            dst.node_groups = list(need)
    return {n: bpy.data.node_groups[n] for n in ASSETS}


def _load_owned_modifiers(hair: bpy.types.Object) -> dict[str, dict[str, str | None]]:
    """Load {asset: {"name", "inputs"}}; older string-only records load with inputs=None (unverifiable)."""
    raw = hair.get("groom_owned_modifiers")
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                out: dict[str, dict[str, str | None]] = {}
                for k, v in parsed.items():
                    if isinstance(v, dict) and isinstance(v.get("name"), str):
                        inputs = v.get("inputs")
                        out[str(k)] = {"name": v["name"], "inputs": inputs if isinstance(inputs, str) else None}
                    elif isinstance(v, str):
                        out[str(k)] = {"name": v, "inputs": None}
                return out
        except ValueError:
            pass
    return {}


def _save_owned_modifiers(hair: bpy.types.Object, owned: dict[str, dict[str, str | None]]) -> None:
    hair["groom_owned_modifiers"] = json.dumps(owned, sort_keys=True)


def _modifier_input_state(md) -> str:
    """Serialize every group input value/attribute binding of a hair modifier (its generated identity)."""
    state: dict[str, object] = {}
    group = md.node_group
    for item in group.interface.items_tree if group is not None else ():
        if getattr(item, "in_out", "") != "INPUT":
            continue
        sock = getattr(md.properties.inputs, item.identifier, None)
        if sock is None:
            continue
        if getattr(sock, "type", "VALUE") == "ATTRIBUTE":
            state[item.identifier] = ["ATTR", sock.attribute_name]
            continue
        val = getattr(sock, "value", None)
        if isinstance(val, bpy.types.ID):
            val = ["ID", val.name]
        elif isinstance(val, float):
            val = round(val, 6)
        elif val is not None and not isinstance(val, (bool, int, str)):
            try:
                val = [round(float(x), 6) for x in val]
            except TypeError:
                val = str(val)
        state[item.identifier] = val
    return json.dumps(state, sort_keys=True)


def _is_stock_pass(md, asset_name: str) -> bool:
    return md is not None and md.type == "NODES" and md.node_group is not None and md.node_group.name == asset_name


def _set_hair_modifier_inputs(md, group, vals: dict) -> None:
    ids: dict[str, str] = {}
    for item in group.interface.items_tree:
        if getattr(item, "in_out", "") == "INPUT":
            ids.setdefault(item.name, item.identifier)
            ids[f"{item.name}:{item.socket_type.removeprefix('NodeSocket')}"] = item.identifier
    for k, v in vals.items():
        sock = getattr(md.properties.inputs, ids[k])
        if isinstance(v, tuple) and v[0] == "ATTR":
            sock.type = "ATTRIBUTE"
            sock.attribute_name = v[1]
        else:
            if hasattr(sock, "type"):
                sock.type = "VALUE"
            sock.value = v


def _add_hair_modifier(ob: bpy.types.Object, group, vals: dict):
    md = ob.modifiers.get(group.name) or ob.modifiers.new(group.name, "NODES")
    if md.node_group != group:
        md.node_group = group
    _set_hair_modifier_inputs(md, group, vals)
    return md


def _owned_material(base_name: str, target_name: str) -> bpy.types.Material:
    """Reuse a groom-owned material matching `target_name`, or allocate a collision-free owned name."""
    candidates = [base_name, f"{base_name}_Groom"] + [f"{base_name}_Groom_{i}" for i in range(2, 100)]
    for cand in candidates:
        existing = bpy.data.materials.get(cand)
        if existing is None:
            mat = bpy.data.materials.new(cand)
            mat["groom_owner"] = "groom"
            mat["groom_target"] = target_name
            return mat
        if existing.get("groom_owner") == "groom" and existing.get("groom_target") == target_name:
            return existing
    mat = bpy.data.materials.new(f"{base_name}_Groom")
    mat["groom_owner"] = "groom"
    mat["groom_target"] = target_name
    return mat


def _preview_hair_material(
    name: str,
    melanin: float,
    redness: float,
    roughness: float,
    target_name: str | None = None,
) -> bpy.types.Material:
    mat = _owned_material(name, target_name or name)
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    hair_bsdf = nt.nodes.new("ShaderNodeBsdfHairPrincipled")
    hair_bsdf.model = "CHIANG"
    hair_bsdf.parametrization = "MELANIN"
    hair_bsdf.inputs["Melanin"].default_value = float(melanin)
    hair_bsdf.inputs["Melanin Redness"].default_value = float(redness)
    hair_bsdf.inputs["Roughness"].default_value = float(roughness)
    hair_bsdf.inputs["Radial Roughness"].default_value = 0.3
    nt.links.new(hair_bsdf.outputs[0], out.inputs["Surface"])
    return mat


def _melanin_to_rgb(melanin: float, redness: float) -> tuple[float, float, float]:
    """Map Principled Hair BSDF melanin/redness parameters to linear albedo RGB."""
    m = max(0.0, min(1.0, float(melanin)))
    red = max(0.0, min(1.0, float(redness)))
    eumel = m * (1.0 - 0.65 * red)
    pheo = m * red
    r = 0.86 * math.exp(-4.2 * (0.419 * eumel + 0.187 * pheo))
    g = 0.77 * math.exp(-4.2 * (0.697 * eumel + 0.400 * pheo))
    b = 0.58 * math.exp(-4.2 * (1.370 * eumel + 1.050 * pheo))
    return (round(r, 4), round(g, 4), round(b, 4))


def _extract_groom_color(hair: bpy.types.Object) -> tuple[tuple[float, float, float], str]:
    """Read hair albedo/melanin from the groom's material or Generate Hair Curves modifier."""
    mat = next((m for m in hair.data.materials if m is not None), None)
    if mat is None:
        for md in hair.modifiers:
            if md.type == "NODES" and md.node_group and md.node_group.name == "Generate Hair Curves":
                for it in md.node_group.interface.items_tree:
                    if getattr(it, "in_out", "") == "INPUT" and it.name == "Hair Material":
                        val = getattr(md.properties.inputs, it.identifier).value
                        if val is not None:
                            mat = val
                            break
    if mat is not None and mat.node_tree:
        hair_bsdf = bx.node(mat.node_tree, "BSDF_HAIR_PRINCIPLED")
        if hair_bsdf is not None:
            if hair_bsdf.parametrization == "MELANIN":
                mel = float(hair_bsdf.inputs["Melanin"].default_value)
                red = float(hair_bsdf.inputs["Melanin Redness"].default_value)
                return _melanin_to_rgb(mel, red), "groom_melanin"
            if hair_bsdf.parametrization == "COLOR":
                col = hair_bsdf.inputs["Color"].default_value
                return (float(col[0]), float(col[1]), float(col[2])), "groom_hair_color"
        bsdf = bx.node(mat.node_tree, "BSDF_PRINCIPLED")
        if bsdf is not None:
            col = bsdf.inputs["Base Color"].default_value
            return (float(col[0]), float(col[1]), float(col[2])), "groom_principled"
    return (0.12, 0.07, 0.04), "default_fallback"


def _evaluated_curves(hair: bpy.types.Object) -> tuple[np.ndarray, np.ndarray, np.ndarray | None]:
    ev = hair.evaluated_get(bpy.context.evaluated_depsgraph_get()).data
    n_pts = len(ev.points)
    pos = np.empty(n_pts * 3, dtype=np.float32)
    if n_pts:
        ev.attributes["position"].data.foreach_get("vector", pos)
    radii = None
    if n_pts and "radius" in ev.attributes:
        radii = np.empty(n_pts, dtype=np.float32)
        ev.attributes["radius"].data.foreach_get("value", radii)
    off = np.empty(len(ev.curves) + 1, dtype=np.int32)
    ev.curve_offset_data.foreach_get("value", off)
    mw = np.array(hair.matrix_world, dtype=np.float32)
    world_pos = pos.reshape(-1, 3) @ mw[:3, :3].T + mw[:3, 3]
    return world_pos, off, radii


def curve_stats(hair: bpy.types.Object, surf: bpy.types.Object) -> dict:
    pos, off, _ = _evaluated_curves(hair)
    if len(off) < 2:
        return {"curves": 0, "points": 0}
    roots, tips = pos[off[:-1]], pos[off[1:] - 1]
    seg = np.linalg.norm(np.diff(pos, axis=0), axis=1)
    lens = np.array([seg[a:b - 1].sum() for a, b in zip(off[:-1], off[1:])], dtype=np.float32)
    sinv = surf.matrix_world.inverted()
    sev = surf.evaluated_get(bpy.context.evaluated_depsgraph_get())
    stride = max(1, len(roots) // 400)
    gap = max(
        (surf.matrix_world @ sev.closest_point_on_mesh(sinv @ Vector(r))[1] - Vector(r)).length
        for r in roots[::stride]
    )
    return {
        "curves": int(len(off) - 1),
        "points": int(len(pos)),
        "length_mean_m": round(float(lens.mean()), 4),
        "root_gap_max_m": round(float(gap), 5),
        "tip_z_mean": round(float(tips[:, 2].mean()), 4),
    }


def groom_source(
    surface: str,
    mask=None,
    density=2000.0,
    children=100000.0,
    viewport=0.2,
    length=0.12,
    points=12,
    clump=0.5,
    curl=0.0,
    droop=0.8,
    noise=0.003,
    radius=0.00005,
    melanin=0.65,
    redness=0.1,
    roughness=0.3,
    seed=0,
    name="Hair",
) -> dict:
    if surface not in bpy.data.objects:
        raise KeyError(f"surface object {surface!r} not found")
    surf = bpy.data.objects[surface]
    if not surf.data.uv_layers:
        raise ValueError(f"{surface!r} requires a UV map (hair curves attach via UV)")
    if mask and mask not in surf.vertex_groups:
        raise KeyError(f"vertex group {mask!r} not found on {surface!r}")

    _preflight_output(name, "CURVES", surface)
    existing_hair = bpy.data.objects.get(name)
    desired_passes = _desired_passes(surf, mask, density, children, viewport, length, points, clump, curl, droop, noise, radius, seed)
    desired_names = {asset_name for asset_name, _ in desired_passes}

    # Classify recorded modifiers BEFORE any mutation: only an unchanged recorded generation is owned.
    prev_owned: dict[str, str] = {}
    preserved: list[str] = []
    if existing_hair is not None:
        records = _load_owned_modifiers(existing_hair)
        if not records:
            # Pre-registry grooms: stock modifiers at default names have no verifiable generated identity.
            records = {
                asset_name: {"name": asset_name, "inputs": None}
                for asset_name in ASSETS
                if _is_stock_pass(existing_hair.modifiers.get(asset_name), asset_name)
            }
        ambiguous: list[str] = []
        for asset_name, rec in records.items():
            cand = existing_hair.modifiers.get(rec["name"])
            if not _is_stock_pass(cand, asset_name):
                continue
            # groom.py never animates its passes: keyed or driven inputs mean another owner, whatever the
            # values at the current frame.
            animated = bx.animated_paths(existing_hair, f'modifiers["{bpy.utils.escape_identifier(cand.name)}"]')
            if rec["inputs"] is not None and _modifier_input_state(cand) == rec["inputs"] and not animated:
                prev_owned[asset_name] = cand.name
            elif asset_name in desired_names:
                ambiguous.append(cand.name)
            else:
                preserved.append(cand.name)
        if ambiguous:
            raise ValueError(
                f"groom {name!r}: modifier(s) {ambiguous} at recorded generated names no longer match the inputs "
                "groom.py generated (replaced, edited, keyed or driven by an artist, or recorded by an older version); refusing "
                "to overwrite or duplicate them — rename or delete them, or build under a new --name"
            )

    if existing_hair is not None:
        # Preserve the existing groom Object ID and artist modifiers/stack order in place.
        hair = existing_hair
        old_data = hair.data
        new_curves = bpy.data.hair_curves.new(name)
        new_curves.surface = surf
        if surf.data.uv_layers.active is not None:
            new_curves.surface_uv_map = surf.data.uv_layers.active.name
        hair.data = new_curves
        if old_data is not None and old_data.users == 0:
            bpy.data.hair_curves.remove(old_data)
            new_curves.name = name
        for md in list(hair.modifiers):
            if md.name == "Hair Dynamics" or (
                md.type == "NODES" and md.node_group is not None and md.node_group.name == "Hair Dynamics"
            ):
                hair.modifiers.remove(md)
    else:
        before_objs = set(bpy.data.objects)
        before_surf_mods = {m.name for m in surf.modifiers}
        before_ngs = set(bpy.data.node_groups)
        bx.select_only([surf])
        with bx.obj_ctx(surf):
            bpy.ops.object.curves_empty_hair_add()
        hair = next(o for o in bpy.data.objects if o not in before_objs and o.type == "CURVES")
        hair.name = hair.data.name = name
        # Strip Blender 5.3's auto-injected 'Capture Rest Geometry' off surf so Head shape keys survive export,
        # and remove 'Hair Dynamics' off hair so no simulation modifier remains.
        for md in list(surf.modifiers):
            if md.name not in before_surf_mods and (
                md.name.startswith("Capture Rest Geometry")
                or (md.type == "NODES" and md.node_group is not None and md.node_group.name == "Capture Rest Geometry")
            ):
                surf.modifiers.remove(md)
        for md in list(hair.modifiers):
            if md.name == "Hair Dynamics" or (
                md.type == "NODES" and md.node_group is not None and md.node_group.name == "Hair Dynamics"
            ):
                hair.modifiers.remove(md)
        for ng in [g for g in bpy.data.node_groups if g not in before_ngs and g.users == 0]:
            bpy.data.node_groups.remove(ng)
    hair["groom_owner"] = "groom"
    hair["groom_source"] = surface

    assets = _load_hair_assets()
    for asset_name, mod_name in list(prev_owned.items()):
        if asset_name not in desired_names:
            hair.modifiers.remove(hair.modifiers[mod_name])
            del prev_owned[asset_name]

    surviving_indices = [
        i for i, md in enumerate(hair.modifiers)
        if md.name in prev_owned.values()
    ]
    next_idx = min(surviving_indices) if surviving_indices else 0

    new_owned: dict[str, str] = {}
    for asset_name, vals in desired_passes:
        group = assets[asset_name]
        prev_name = prev_owned.get(asset_name)
        md = hair.modifiers.get(prev_name) if prev_name else None
        if md is not None:
            # Update verified owned modifier strictly in place to preserve artist modifier stack order.
            _set_hair_modifier_inputs(md, group, vals)
        else:
            md = hair.modifiers.new(asset_name, "NODES")
            md.node_group = group
            _set_hair_modifier_inputs(md, group, vals)
            if existing_hair is not None:
                cur_idx = list(hair.modifiers).index(md)
                target_idx = min(next_idx, len(hair.modifiers) - 1)
                if cur_idx != target_idx:
                    with bx.obj_ctx(hair):
                        bpy.ops.object.modifier_move_to_index(modifier=md.name, index=target_idx)
        new_owned[asset_name] = md.name
        next_idx = list(hair.modifiers).index(md) + 1

    mat = _preview_hair_material(f"M_{name}_Source", melanin, redness, roughness, target_name=name)
    hair.data.materials.clear()
    hair.data.materials.append(mat)
    gen_md = hair.modifiers.get(new_owned["Generate Hair Curves"])
    if gen_md is not None and gen_md.node_group is not None:
        ids = {i.name: i.identifier for i in gen_md.node_group.interface.items_tree if getattr(i, "in_out", "") == "INPUT"}
        getattr(gen_md.properties.inputs, ids["Hair Material"]).value = mat

    # Record the generated identity only after every input (including Hair Material) is final.
    _save_owned_modifiers(hair, {
        asset_name: {"name": mod_name, "inputs": _modifier_input_state(hair.modifiers[mod_name])}
        for asset_name, mod_name in new_owned.items()
    })

    stats = curve_stats(hair, surf)
    result = {
        "ok": True,
        "pipeline_stage": "intermediate_bake_source",
        "hair": hair.name,
        "surface": surface,
        "modifiers": [m.name for m in hair.modifiers],
        "surface_modifiers": [m.name for m in surf.modifiers],
        "material": mat.name,
        **stats,
        "export_note": RAW_CURVES_EXPORT_NOTE,
    }
    if preserved:
        result["preserved_unverified_modifiers"] = preserved
    return result


def _desired_passes(surf, mask, density, children, viewport, length, points, clump, curl, droop, noise, radius, seed):
    """Ordered (asset name, input values) for every requested procedural hair pass."""
    desired_passes: list[tuple[str, dict[str, object]]] = []
    gen_vals: dict[str, object] = {
        "Hair Length": float(length),
        "Density": float(density),
        "Control Points": int(points),
        "Seed": int(seed),
        "Density Mask": ("ATTR", mask) if mask else 1.0,
    }
    desired_passes.append(("Generate Hair Curves", gen_vals))

    if children > 0:
        ch_vals: dict[str, object] = {
            "Density": float(children),
            "Viewport Amount": float(viewport),
            "Interpolation Guides": 4,
            "Seed": int(seed),
            "Density Mask": ("ATTR", mask) if mask else 1.0,
        }
        desired_passes.append(("Interpolate Hair Curves", ch_vals))

    guide_dist = max(0.004, float(length) * 0.1)
    if clump > 0:
        desired_passes.append((
            "Clump Hair Curves",
            {"Factor": float(clump), "Shape": 0.5, "Guide Distance": guide_dist, "Seed": int(seed)},
        ))
    if curl > 0:
        desired_passes.append((
            "Curl Hair Curves",
            {"Factor": 1.0, "Radius": float(curl), "Frequency": 3.0, "Guide Distance": guide_dist, "Seed": int(seed)},
        ))
    if droop > 0:
        desired_passes.append((
            "Displace Hair Curves",
            {"Displace Vector": (0.0, 0.0, -float(droop) * float(length)), "Shape": 0.35},
        ))
        desired_passes.append((
            "Shrinkwrap Hair Curves",
            {"Surface Input Type": "Object", "Surface:Object": surf, "Offset Distance": 0.002, "Lock Roots": True},
        ))
    if noise > 0:
        desired_passes.append(("Hair Curves Noise", {"Distance": float(noise), "Seed": int(seed)}))

    desired_passes.append(("Set Hair Curve Profile", {"Radius": float(radius), "Shape": 0.5}))
    return desired_passes


def _farthest_point_sample(roots: np.ndarray, k: int, rng: random.Random) -> list[int]:
    k = min(k, len(roots))
    if k <= 0:
        return []
    pick = [rng.randrange(len(roots))]
    dist = np.linalg.norm(roots - roots[pick[0]], axis=1)
    for _ in range(k - 1):
        idx = int(dist.argmax())
        pick.append(idx)
        dist = np.minimum(dist, np.linalg.norm(roots - roots[idx], axis=1))
    return pick


def build_cards(
    hair: bpy.types.Object,
    count: int = 120,
    width: float = 0.012,
    columns: int = 8,
    seed: int = 0,
    segments: int = 4,
    taper: float = 0.70,
    mesh_name: str | None = None,
):
    out_name = mesh_name or f"{hair.name}_Cards"
    me, count, quads = _build_card_mesh(hair, count, width, columns, seed, segments, taper, out_name)
    return _install_cards(hair, out_name, me), count, quads


def _build_card_mesh(hair, count, width, columns, seed, segments, taper, out_name):
    segments = int(segments)
    if not (2 <= segments <= 12):
        raise ValueError(f"--card-segments must be in 2..12, got {segments}")
    taper = float(np.clip(taper, 0.0, 0.98))
    _preflight_output(out_name, "MESH", hair.name)

    surf = hair.data.surface
    pos, off, _ = _evaluated_curves(hair)
    if len(off) < 2:
        raise ValueError(f"{hair.name!r} evaluated to zero hair curves; check density/mask before --cards")
    roots = pos[off[:-1]]
    idx = _farthest_point_sample(roots, int(count), random.Random(seed))
    depsgraph = bpy.context.evaluated_depsgraph_get()
    sev = surf.evaluated_get(depsgraph) if surf else None
    sinv = surf.matrix_world.inverted() if surf else None
    snrm_mat = surf.matrix_world.to_3x3().inverted().transposed() if surf else None

    # Compute outward scalp/canopy dome center slightly below the root mass for smooth cohesive card shading.
    if surf is not None and len(surf.data.vertices) > 0:
        s_mw = surf.matrix_world
        s_pts = np.array([tuple(s_mw @ v.co) for v in surf.data.vertices], dtype=np.float32)
        s_lo, s_hi = s_pts.min(axis=0), s_pts.max(axis=0)
        dome_center = Vector((
            float((s_lo[0] + s_hi[0]) * 0.5),
            float((s_lo[1] + s_hi[1]) * 0.5),
            float(s_lo[2] + (s_hi[2] - s_lo[2]) * 0.35),
        ))
    else:
        r_lo, r_hi = roots.min(axis=0), roots.max(axis=0)
        dome_center = Vector((
            float((r_lo[0] + r_hi[0]) * 0.5),
            float((r_lo[1] + r_hi[1]) * 0.5),
            float(r_lo[2] - max(float(r_hi[2] - r_lo[2]) * 0.35, 0.05)),
        ))

    verts: list[Vector] = []
    vert_normals: list[tuple[float, float, float]] = []
    faces: list[tuple[int, int, int, int]] = []
    uvs: list[tuple[float, float]] = []
    n_pts = segments + 1

    for c, ci in enumerate(idx):
        raw_pts = pos[off[ci]:off[ci + 1]]
        if len(raw_pts) < 2:
            continue
        pts = _resample_curve(raw_pts, n_pts)
        nrm = Vector((0.0, 0.0, 1.0))
        if sev is not None and snrm_mat is not None and sinv is not None:
            hit_n = sev.closest_point_on_mesh(sinv @ Vector(pts[0]))[2]
            if hit_n.length > 1e-8:
                nrm = (snrm_mat @ hit_n).normalized()
        else:
            rad_n = Vector(pts[0]) - dome_center
            if rad_n.length > 1e-8:
                nrm = rad_n.normalized()

        col = c % columns
        # Inset column UVs slightly inside strip boundaries to prevent mipmap bleed across columns.
        u0 = (col + 0.02) / columns
        u1 = (col + 0.98) / columns
        base = len(verts)
        for j in range(n_pts):
            tangent = Vector(pts[min(j + 1, n_pts - 1)] - pts[max(j - 1, 0)]).normalized()
            side = tangent.cross(nrm)
            if side.length < 1e-6:
                side = tangent.orthogonal()
            side.normalize()
            half_w = width * 0.5 * (1.0 - taper * j / (n_pts - 1))
            pt_vec = Vector(pts[j])
            v_left = pt_vec - side * half_w
            v_right = pt_vec + side * half_w
            verts.extend((v_left, v_right))
            for vp in (v_left, v_right):
                dome_dir = vp - dome_center
                dome_n = dome_dir.normalized() if dome_dir.length > 1e-8 else nrm
                surf_n = dome_n
                if sev is not None and snrm_mat is not None and sinv is not None:
                    hn = sev.closest_point_on_mesh(sinv @ vp)[2]
                    if hn.length > 1e-8:
                        surf_n = (snrm_mat @ hn).normalized()
                blended = surf_n + dome_n
                vn = blended.normalized() if blended.length > 1e-8 else nrm
                vert_normals.append((float(vn.x), float(vn.y), float(vn.z)))
            v_coord = 0.01 + 0.98 * (j / (n_pts - 1))
            uvs.extend(((u0, v_coord), (u1, v_coord)))
        for j in range(n_pts - 1):
            a = base + 2 * j
            faces.append((a, a + 1, a + 3, a + 2))

    me = bpy.data.meshes.new(out_name)
    me.from_pydata([tuple(v) for v in verts], [], faces)
    if me.polygons:
        me.polygons.foreach_set("use_smooth", [True] * len(me.polygons))
    uv_layer = me.uv_layers.new(name="UVMap")
    loop_v = np.empty(len(me.loops), dtype=np.int32)
    me.loops.foreach_get("vertex_index", loop_v)
    uv_layer.uv.foreach_set("vector", np.array(uvs, dtype=np.float32)[loop_v].ravel())
    me.update()
    if vert_normals:
        me.normals_split_custom_set_from_vertices(vert_normals)

    return me, len(idx), len(faces)


def _install_cards(hair, out_name, me):
    ob = bpy.data.objects.get(out_name)
    if ob is None:
        ob = bpy.data.objects.new(out_name, me)
        bpy.context.scene.collection.objects.link(ob)
    else:
        old_me = ob.data if ob.type == "MESH" else None
        ob.data = me
        if old_me is not None and old_me.users == 0:
            bpy.data.meshes.remove(old_me)
    # Reset object transform to world identity before re-parenting so rebuilt world-space geometry never shifts.
    ob.parent = None
    ob.matrix_parent_inverse.identity()
    ob.delta_location = (0.0, 0.0, 0.0)
    ob.delta_rotation_euler = (0.0, 0.0, 0.0)
    ob.delta_rotation_quaternion = (1.0, 0.0, 0.0, 0.0)
    ob.delta_scale = (1.0, 1.0, 1.0)
    ob.matrix_world = Matrix.Identity(4)
    ob["groom_owner"] = "groom"
    ob["groom_source"] = hair.name
    return ob


def _resolve_out_dir(out: str) -> str:
    if out.startswith("//") and not bpy.data.filepath:
        rel = out[2:].lstrip("/\\") or "hair_atlas"
        return os.path.join(tempfile.gettempdir(), rel)
    return os.path.abspath(bpy.path.abspath(out))


def _enabled_sock(collection, name: str):
    return next(s for s in collection if s.name == name and s.enabled)


def _resample_curve(pts: np.ndarray, n_out: int) -> np.ndarray:
    """Uniformly resample a polyline `pts` (M, 3) to `n_out` points by arc length."""
    if len(pts) == n_out:
        return pts.copy()
    segs = np.linalg.norm(np.diff(pts, axis=0), axis=1)
    arc = np.concatenate(([0.0], np.cumsum(segs)))
    total = float(arc[-1])
    if total < 1e-8:
        return np.repeat(pts[:1], n_out, axis=0)
    t_dst = np.linspace(0.0, total, n_out)
    out = np.empty((n_out, 3), dtype=np.float32)
    for ax in range(3):
        out[:, ax] = np.interp(t_dst, arc, pts[:, ax])
    return out


def _project_groom_to_atlas(
    hair: bpy.types.Object,
    columns: int,
    res: int,
    seed: int,
    pts_per_strand: int = 16,
    strands_per_col: int = 32,
) -> tuple[np.ndarray, np.ndarray, int]:
    """Project real evaluated groom clumps and radii into `columns` 2D orthographic atlas strips.

    Uses cumulative root-to-tip arc length for V ([0.02, 0.96]) and an orthonormal local frame
    around each guide's root-to-tip chord for lateral deviation, so upward, downward, horizontal,
    rotated, and scalp-draped grooms all produce full root-to-tip strand coverage.
    """
    pos, off, src_radii = _evaluated_curves(hair)
    n_curves = len(off) - 1
    if n_curves <= 0:
        raise ValueError(f"{hair.name!r} has zero evaluated curves for atlas bake")

    rng = np.random.default_rng(seed)
    roots = pos[off[:-1]]
    surf = hair.data.surface
    sev = surf.evaluated_get(bpy.context.evaluated_depsgraph_get()) if surf else None
    sinv = surf.matrix_world.inverted() if surf else None

    lengths = np.empty(n_curves, dtype=np.float32)
    for i in range(n_curves):
        p = pos[off[i]:off[i + 1]]
        lengths[i] = float(np.linalg.norm(np.diff(p, axis=0), axis=1).sum()) if len(p) > 1 else 0.0
    max_len = max(float(lengths.max()), 1e-4)

    guides = _farthest_point_sample(roots, min(columns, n_curves), random.Random(seed))
    while len(guides) < columns:
        guides.append(guides[len(guides) % len(guides)])

    if src_radii is not None and len(src_radii) > 0:
        med_r = float(np.median(src_radii))
        base_px = float(np.clip(0.8 + (med_r / max_len) * 80.0, 0.7, 2.4))
    else:
        base_px = 1.1

    total_strands = columns * strands_per_col
    out_pos = np.zeros((total_strands, pts_per_strand, 3), dtype=np.float32)
    out_rad = np.full((total_strands, pts_per_strand), base_px / (2.0 * res), dtype=np.float32)
    t_lin = np.linspace(0.0, 1.0, pts_per_strand, dtype=np.float32)

    for c in range(columns):
        gi = guides[c]
        g_root = roots[gi]
        dists = np.linalg.norm(roots - g_root, axis=1)
        nearest = np.argsort(dists)[: min(strands_per_col, n_curves)]
        col_w = 1.0 / columns
        cx = (c + 0.5) * col_w

        # Reference normal for tilt contrast: scalp normal if attached, else world +Z.
        if sev is not None and surf is not None and sinv is not None:
            hit_n = sev.closest_point_on_mesh(sinv @ Vector(g_root))[2]
            ref_axis = np.array((surf.matrix_world.to_3x3() @ hit_n).normalized(), dtype=np.float32)
        else:
            ref_axis = np.array((0.0, 0.0, 1.0), dtype=np.float32)

        # Build orthonormal root-to-tip local frame (t_axis, u_axis, w_axis) for this guide clump.
        g_pts = _resample_curve(pos[off[gi]:off[gi + 1]], pts_per_strand)
        chord = g_pts[-1] - g_pts[0]
        chord_len = float(np.linalg.norm(chord))
        if chord_len > 1e-6:
            t_axis = chord / chord_len
        elif len(g_pts) > 1 and float(np.linalg.norm(g_pts[1] - g_pts[0])) > 1e-6:
            t_axis = (g_pts[1] - g_pts[0]) / float(np.linalg.norm(g_pts[1] - g_pts[0]))
        else:
            t_axis = ref_axis.copy()

        # Tilt relative to reference normal preserves directional sweep differences across grooms.
        tilt_vec = t_axis - float(np.dot(t_axis, ref_axis)) * ref_axis
        tilt_sin = float(np.linalg.norm(tilt_vec))
        if tilt_sin > 1e-4:
            u_raw = tilt_vec / tilt_sin
            u_axis = u_raw - float(np.dot(u_raw, t_axis)) * t_axis
            u_axis /= max(float(np.linalg.norm(u_axis)), 1e-6)
        else:
            alt = np.array((1.0, 0.0, 0.0), dtype=np.float32) if abs(t_axis[0]) < 0.9 else np.array((0.0, 1.0, 0.0), dtype=np.float32)
            u_axis = np.cross(t_axis, alt)
            u_axis /= max(float(np.linalg.norm(u_axis)), 1e-6)
        w_axis = np.cross(t_axis, u_axis)
        w_axis /= max(float(np.linalg.norm(w_axis)), 1e-6)

        for s in range(strands_per_col):
            ci = int(nearest[s % len(nearest)])
            pts = _resample_curve(pos[off[ci]:off[ci + 1]], pts_per_strand)
            rel = pts - pts[0]

            # Monotonically increasing cumulative arc length from root (0) to tip (curve_len / max_len).
            segs = np.linalg.norm(np.diff(pts, axis=0), axis=1)
            arc = np.concatenate(([0.0], np.cumsum(segs)))
            v_norm = arc / max_len
            if float(v_norm[-1]) < 1e-5:
                v_norm = t_lin * (lengths[ci] / max_len)

            # Lateral curvature/curl orthogonal to guide chord + real tilt sweep + clump root spread.
            along = rel @ t_axis
            rel_perp = rel - np.outer(along, t_axis)
            lat_dev = (rel_perp @ u_axis + 0.35 * (rel_perp @ w_axis)) / max_len
            sweep = tilt_sin * v_norm * 0.55
            root_spread = float(np.dot(pts[0] - g_root, u_axis)) / max_len

            base_jitter = rng.uniform(-0.20, 0.20) * col_w
            root_x = cx + base_jitter + float(np.clip(root_spread, -0.18, 0.18)) * col_w - 0.15 * tilt_sin * col_w
            x_curve = root_x + (lat_dev + sweep) * (0.45 * col_w)
            x_min = c * col_w + 0.04 * col_w
            x_max = (c + 1) * col_w - 0.04 * col_w
            x_curve = np.clip(x_curve, x_min, x_max)

            z_curve = np.clip(0.02 + v_norm * 0.94, 0.01, 0.99)
            k = c * strands_per_col + s
            out_pos[k, :, 0] = x_curve
            out_pos[k, :, 1] = float(rng.uniform(-0.01, 0.01))
            out_pos[k, :, 2] = z_curve

            if src_radii is not None:
                c_rad = src_radii[off[ci]:off[ci + 1]]
                if len(c_rad) > 1:
                    r_resamp = np.interp(t_lin, np.linspace(0.0, 1.0, len(c_rad)), c_rad)
                    r_scale = np.clip(r_resamp / max(float(np.median(src_radii)), 1e-7), 0.35, 2.0)
                    out_rad[k] = (base_px / (2.0 * res)) * r_scale

    return out_pos, out_rad, total_strands


def render_atlas(
    hair: bpy.types.Object,
    name: str,
    columns: int = 8,
    res: int = 1024,
    samples: int = 16,
    out: str = "//textures",
    seed: int = 0,
) -> tuple[dict[str, str], dict[str, object]]:
    """Render orthographic Cycles CPU strand atlases derived from `hair` curves and material."""
    out_dir = _resolve_out_dir(out)
    os.makedirs(out_dir, exist_ok=True)
    color, color_source = _extract_groom_color(hair)
    pos, rad_arr, total_strands = _project_groom_to_atlas(hair, columns, res, seed)
    pts = pos.shape[1]

    prev_scene = bpy.context.window.scene if bpy.context.window else bpy.context.scene
    sc = curves = ob = cam_data = cam = mat = None
    paths: dict[str, str] = {}
    try:
        sc = bpy.data.scenes.new("HairAtlas")
        curves = bpy.data.hair_curves.new("HairAtlas")
        curves.add_curves([pts] * total_strands)
        curves.attributes["position"].data.foreach_set("vector", pos.ravel())
        rad = curves.attributes.get("radius") or curves.attributes.new("radius", "FLOAT", "POINT")
        rad.data.foreach_set("value", rad_arr.ravel())

        ob = bpy.data.objects.new("HairAtlas", curves)
        sc.collection.objects.link(ob)
        cam_data = bpy.data.cameras.new("AtlasCam")
        cam = bpy.data.objects.new("AtlasCam", cam_data)
        sc.collection.objects.link(cam)
        cam_data.type = "ORTHO"
        cam_data.ortho_scale = 1.0
        cam.location = (0.5, -2.0, 0.5)
        cam.rotation_euler = (np.pi / 2.0, 0.0, 0.0)
        sc.camera = cam

        sc.render.engine = "CYCLES"
        # All three atlas passes share the same temporary scene and strand geometry.
        sc.render.use_persistent_data = True
        sc.cycles.samples = max(1, int(samples))
        sc.cycles.device = "CPU"
        sc.render.resolution_x = sc.render.resolution_y = int(res)
        sc.render.film_transparent = True
        sc.render.image_settings.media_type = "IMAGE"
        sc.render.image_settings.file_format = "PNG"
        sc.render.image_settings.color_mode = "RGBA"

        mat = bpy.data.materials.new("HairAtlas_Emit")
        nt = mat.node_tree
        nt.nodes.clear()
        out_node = nt.nodes.new("ShaderNodeOutputMaterial")
        em = nt.nodes.new("ShaderNodeEmission")
        info = nt.nodes.new("ShaderNodeHairInfo")
        nt.links.new(em.outputs[0], out_node.inputs["Surface"])
        curves.materials.append(mat)
        for key, setup in (("BC", "color"), ("RootTip", "Intercept"), ("ID", "Random")):
            for lk in list(em.inputs["Color"].links):
                nt.links.remove(lk)
            if setup == "color":
                mix = nt.nodes.get("rootdark") or nt.nodes.new("ShaderNodeMix")
                mix.name = "rootdark"
                mix.data_type = "RGBA"
                _enabled_sock(mix.inputs, "A").default_value = tuple(x * 0.45 for x in color) + (1.0,)
                _enabled_sock(mix.inputs, "B").default_value = (*color, 1.0)
                nt.links.new(info.outputs["Intercept"], _enabled_sock(mix.inputs, "Factor"))
                nt.links.new(_enabled_sock(mix.outputs, "Result"), em.inputs["Color"])
            else:
                nt.links.new(info.outputs[setup], em.inputs["Color"])
            sc.view_settings.view_transform = "Standard" if key == "BC" else "Raw"
            filepath = os.path.join(out_dir, f"T_{name}_{key}.png")
            sc.render.filepath = filepath
            with bpy.context.temp_override(scene=sc):
                bpy.ops.render.render(write_still=True, scene=sc.name)
            paths[key] = filepath
    finally:
        for obj in (ob, cam):
            if obj is not None:
                bpy.data.objects.remove(obj, do_unlink=True)
        if sc is not None:
            bpy.data.scenes.remove(sc)
        for block, store in ((curves, bpy.data.hair_curves), (cam_data, bpy.data.cameras), (mat, bpy.data.materials)):
            if block is not None and block.users == 0:
                store.remove(block)
        if bpy.context.window and prev_scene.name in bpy.data.scenes:
            bpy.context.window.scene = prev_scene

    meta = {
        "atlas_source": "groom_projected",
        "atlas_color_source": color_source,
        "atlas_color_rgb": bx.r(color, 4),
        "atlas_strands_baked": total_strands,
    }
    return paths, meta


@contextmanager
def _card_atlas(hair, stem, columns, res, samples, out_dir, seed):
    """Render privately and retain the previous atlas until its new card mesh can be installed."""
    os.makedirs(out_dir, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out_dir) as stage:
        paths, meta = render_atlas(hair, stem, columns, res, samples, stage, seed)
        final = {key: os.path.join(out_dir, os.path.basename(path)) for key, path in paths.items()}
        backups, installed = {}, []
        try:
            for key, dest in final.items():
                if os.path.isdir(dest):
                    raise IsADirectoryError(dest)
                if os.path.lexists(dest):
                    backup = os.path.join(stage, key + ".previous")
                    os.replace(dest, backup)
                    backups[dest] = backup
                os.replace(paths[key], dest)
                installed.append(dest)
            yield final, meta
        except BaseException:
            for dest in installed:
                os.unlink(dest)
            for dest, backup in backups.items():
                os.replace(backup, dest)
            raise


def _resolve_reused_atlas(
    reuse_atlas: str,
    out_dir: str,
    hair_name: str,
) -> tuple[dict[str, str], dict[str, object]]:
    """Resolve an existing strand atlas (directory, prefix, stem, or BC file) without touching/re-baking files."""
    raw = reuse_atlas.strip()
    if not raw:
        raise ValueError("--reuse-atlas must be a non-empty directory, prefix, stem, or BC image path")

    resolved = _resolve_out_dir(raw) if raw.startswith("//") else os.path.abspath(bpy.path.abspath(raw))
    bc_path: str | None = None

    if os.path.isfile(resolved):
        if resolved.lower().endswith("_bc.png"):
            bc_path = resolved
        else:
            stem_base = re.sub(r"_(?:roottip|id|bc)$", "", os.path.splitext(resolved)[0], flags=re.IGNORECASE)
            cand = f"{stem_base}_BC.png"
            bc_path = cand if os.path.isfile(cand) else resolved
    elif os.path.isdir(resolved):
        bc_files = sorted(
            os.path.join(resolved, fn)
            for fn in os.listdir(resolved)
            if fn.lower().endswith("_bc.png") and os.path.isfile(os.path.join(resolved, fn))
        )
        if not bc_files:
            raise FileNotFoundError(f"no *_BC.png strand atlas found in --reuse-atlas directory {resolved!r}")
        if len(bc_files) == 1:
            bc_path = bc_files[0]
        else:
            pref_order = [
                f"T_{hair_name}_BC.png".lower(),
                f"T_{hair_name}_BaseCards_BC.png".lower(),
                f"T_{hair_name}_VolumeCards_BC.png".lower(),
                f"T_{hair_name}_Cards_BC.png".lower(),
            ]
            by_lower = {os.path.basename(fp).lower(): fp for fp in bc_files}
            bc_path = next((by_lower[p] for p in pref_order if p in by_lower), None)
            if bc_path is None:
                matching = [
                    fp for fp in bc_files
                    if os.path.basename(fp).lower().startswith(f"t_{hair_name.lower()}_")
                ]
                if len(matching) == 1:
                    bc_path = matching[0]
                elif matching:
                    bc_path = matching[0]
                else:
                    raise ValueError(
                        f"multiple strand atlases in {resolved!r} ({[os.path.basename(f) for f in bc_files]}); "
                        "pass --reuse-atlas <dir>/T_<Stem> explicitly"
                    )
    else:
        parent_dir = os.path.dirname(resolved) if os.path.dirname(raw) else out_dir
        leaf = os.path.basename(resolved)
        leaf_no_ext = os.path.splitext(leaf)[0]
        leaf_clean = re.sub(r"_(?:bc|roottip|id)$", "", leaf_no_ext, flags=re.IGNORECASE)
        candidates = [
            os.path.join(parent_dir, f"{leaf_clean}_BC.png"),
            os.path.join(parent_dir, f"T_{leaf_clean.removeprefix('T_')}_BC.png"),
            os.path.join(out_dir, f"{leaf_clean}_BC.png"),
            os.path.join(out_dir, f"T_{leaf_clean.removeprefix('T_')}_BC.png"),
        ]
        bc_path = next((c for c in candidates if os.path.isfile(c)), None)
        if bc_path is None:
            raise FileNotFoundError(
                f"could not find reused strand atlas BC image for --reuse-atlas {reuse_atlas!r} "
                f"(checked {candidates[:2]})"
            )

    prefix_base = bc_path[:-7] if bc_path.lower().endswith("_bc.png") else os.path.splitext(bc_path)[0]
    paths: dict[str, str] = {"BC": bc_path}
    for key in ("RootTip", "ID"):
        cand = f"{prefix_base}_{key}.png"
        if os.path.isfile(cand):
            paths[key] = cand
    meta: dict[str, object] = {
        "atlas_source": "reused",
        "reused_from": bc_path,
        "atlas_strands_baked": 0,
    }
    return paths, meta


def card_material(
    name: str,
    bc_path: str,
    target_name: str | None = None,
    alpha_clip: float = 0.5,
    reload_image: bool = True,
) -> bpy.types.Material:
    mat = _owned_material(f"M_{name}", target_name or f"{name}_Cards")
    nt = mat.node_tree
    bsdf = bx.node(nt, "BSDF_PRINCIPLED")
    if bsdf is None:
        nt.nodes.clear()
        out_node = nt.nodes.new("ShaderNodeOutputMaterial")
        bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
        nt.links.new(bsdf.outputs["BSDF"], out_node.inputs["Surface"])
    tex = bx.node(nt, "TEX_IMAGE") or nt.nodes.new("ShaderNodeTexImage")
    img = bpy.data.images.load(bc_path, check_existing=True)
    if reload_image:
        img.reload()
    if hasattr(img.colorspace_settings, "interop_id"):
        try:
            img.colorspace_settings.interop_id = "srgb_rec709_display"
        except TypeError:
            img.colorspace_settings.name = "sRGB"
    else:
        img.colorspace_settings.name = "sRGB"
    tex.image = img
    tex.extension = "CLIP"
    tex.location = (bsdf.location.x - 520, bsdf.location.y)

    gt = nt.nodes.get("AlphaClip")
    if gt is None or gt.type != "MATH":
        gt = nt.nodes.new("ShaderNodeMath")
        gt.name = "AlphaClip"
    gt.operation = "GREATER_THAN"
    gt.inputs[1].default_value = float(alpha_clip)
    gt.location = (bsdf.location.x - 240, bsdf.location.y - 160)

    for lk in list(bsdf.inputs["Base Color"].links):
        nt.links.remove(lk)
    for lk in list(bsdf.inputs["Alpha"].links):
        nt.links.remove(lk)
    for lk in list(gt.inputs[0].links):
        nt.links.remove(lk)

    nt.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
    nt.links.new(tex.outputs["Alpha"], gt.inputs[0])
    nt.links.new(gt.outputs["Value"], bsdf.inputs["Alpha"])
    bsdf.inputs["Roughness"].default_value = 0.45
    mat.surface_render_method = "DITHERED"
    mat.use_backface_culling = False
    return mat


def run(
    surface=None,
    cards=None,
    mask=None,
    density=2000.0,
    children=100000.0,
    viewport=0.2,
    length=0.12,
    points=12,
    clump=0.5,
    curl=0.0,
    droop=0.8,
    noise=0.003,
    radius=0.00005,
    melanin=0.65,
    redness=0.1,
    roughness=0.3,
    seed=0,
    name="Hair",
    tier: str | None = None,
    card_count=120,
    card_segments=4,
    card_width=None,
    taper=None,
    alpha_clip=None,
    card_name=None,
    reuse_atlas: str | None = None,
    atlas_columns=8,
    atlas_res=1024,
    atlas_samples=16,
    out="//textures",
):
    bx.object_mode()
    if surface and cards:
        raise ValueError("specify either --surface or --cards, not both in one call")
    if not surface and not cards:
        raise ValueError("specify --surface (build intermediate curve groom) or --cards HAIR_OBJECT (bake hair cards + atlas)")

    if surface:
        if float(density) <= 0 or float(length) <= 0 or int(points) < 2 or float(radius) <= 0:
            raise ValueError("--density, --length, --radius must be > 0 and --points >= 2")
        if float(children) < 0 or float(viewport) <= 0:
            raise ValueError("--children must be >= 0 and --viewport > 0")
        return groom_source(
            surface, mask, density, children, viewport, length, points, clump, curl, droop,
            noise, radius, melanin, redness, roughness, seed, name,
        )

    tier_explicit = tier is not None
    eff_tier = "volume" if tier is None else tier
    if eff_tier not in CARD_TIERS:
        raise ValueError(f"--tier must be one of {list(CARD_TIERS)}, got {eff_tier!r}")
    tier_cfg = CARD_TIERS[eff_tier]
    eff_width = float(tier_cfg["width"] if card_width is None else card_width)
    eff_taper = float(tier_cfg["taper"] if taper is None else taper)
    eff_alpha_clip = float(tier_cfg["alpha_clip"] if alpha_clip is None else alpha_clip)

    # Validate --cards arguments and output ownership upfront before creating geometry or render data.
    if int(card_count) <= 0:
        raise ValueError(f"--card-count must be positive, got {card_count}")
    if not (2 <= int(card_segments) <= 12):
        raise ValueError(f"--card-segments must be in 2..12, got {card_segments}")
    if int(atlas_columns) <= 0:
        raise ValueError(f"--atlas-columns must be positive, got {atlas_columns}")
    if eff_width <= 0:
        raise ValueError(f"--card-width must be positive, got {eff_width}")
    if not (0.0 < eff_alpha_clip < 1.0):
        raise ValueError(f"--alpha-clip must be in (0, 1), got {eff_alpha_clip}")
    if int(atlas_res) <= 0:
        raise ValueError(f"--atlas-res must be positive, got {atlas_res}")
    if int(atlas_samples) <= 0:
        raise ValueError(f"--atlas-samples must be positive, got {atlas_samples}")

    if cards not in bpy.data.objects:
        raise KeyError(f"hair curves object {cards!r} not found")
    hair = bpy.data.objects[cards]
    if hair.type != "CURVES":
        raise TypeError(f"{cards!r} is {hair.type}, expected CURVES")

    out_mesh_name = card_name or (
        f"{hair.name}_{eff_tier.capitalize()}Cards" if tier_explicit else f"{hair.name}_Cards"
    )
    _preflight_output(out_mesh_name, "MESH", hair.name)
    out_dir = _resolve_out_dir(out)
    reused_bundle = _resolve_reused_atlas(reuse_atlas, out_dir, hair.name) if reuse_atlas else None

    parent_inverse = hair.parent.matrix_world.inverted() if hair.parent is not None else None
    candidate, n_cards, quads = _build_card_mesh(
        hair,
        count=int(card_count),
        width=eff_width,
        columns=int(atlas_columns),
        seed=int(seed),
        segments=int(card_segments),
        taper=eff_taper,
        out_name=out_mesh_name,
    )
    atlas_stem = (
        out_mesh_name.removeprefix("T_")
        if (tier_explicit or card_name is not None)
        else hair.name
    )
    bundle = nullcontext(reused_bundle) if reused_bundle is not None else _card_atlas(
        hair, atlas_stem, int(atlas_columns), int(atlas_res), int(atlas_samples), out_dir, int(seed)
    )
    mat_stem = hair.name if (not tier_explicit and not card_name and not reuse_atlas) else out_mesh_name
    try:
        with bundle as (paths, atlas_meta):
            mat = card_material(mat_stem, paths["BC"], target_name=out_mesh_name,
                                alpha_clip=eff_alpha_clip, reload_image=reused_bundle is None)
            candidate.materials.append(mat)
            card_ob = _install_cards(hair, out_mesh_name, candidate)
            if parent_inverse is not None:
                card_ob.parent = hair.parent
                card_ob.matrix_parent_inverse = parent_inverse
    finally:
        if candidate.users == 0:
            bpy.data.meshes.remove(candidate)

    return {
        "ok": True,
        "pipeline_stage": "game_ready_hair_cards",
        "cards": card_ob.name,
        "tier": eff_tier,
        "card_count": n_cards,
        "card_segments": int(card_segments),
        "card_width_m": round(eff_width, 5),
        "taper": round(eff_taper, 3),
        "alpha_clip": round(eff_alpha_clip, 3),
        "tris": quads * 2,
        "has_custom_normals": bool(card_ob.data.has_custom_normals),
        "atlas": paths,
        **atlas_meta,
        "material": mat.name,
        "export_note": CARDS_EXPORT_NOTE,
    }


if __name__ == "__main__":
    p = bx.parser(__doc__)
    p.add_argument("--surface", default=None, help="UV-mapped scalp mesh for intermediate hair curve generation")
    p.add_argument("--cards", default=None, help="intermediate CURVES object to convert into game hair cards + atlas")
    p.add_argument("--mask", default=None, help="surface vertex group used as density mask")
    for flag, typ, default in (
        ("density", float, 2000.0), ("children", float, 100000.0), ("viewport", float, 0.2),
        ("length", float, 0.12), ("points", int, 12), ("clump", float, 0.5), ("curl", float, 0.0),
        ("droop", float, 0.8), ("noise", float, 0.003), ("radius", float, 0.00005),
        ("melanin", float, 0.65), ("redness", float, 0.1), ("roughness", float, 0.3), ("seed", int, 0),
        ("card-count", int, 120), ("card-segments", int, 4), ("atlas-columns", int, 8),
        ("atlas-res", int, 1024), ("atlas-samples", int, 16),
    ):
        p.add_argument(f"--{flag}", type=typ, default=default)
    p.add_argument("--tier", choices=tuple(CARD_TIERS), default=None,
                   help="hair-card layer tier preset (defaults card mesh & atlas stem to <Hair>_<Tier>Cards)")
    p.add_argument("--card-width", type=float, default=None, help="override ribbon root width in meters")
    p.add_argument("--taper", type=float, default=None, help="override tip width taper fraction (0..0.98)")
    p.add_argument("--alpha-clip", type=float, default=None, help="override GREATER_THAN alpha cutout threshold (0..1)")
    p.add_argument("--card-name", default=None, help="optional output card mesh name (default: <cards>_Cards or <cards>_<Tier>Cards)")
    p.add_argument("--reuse-atlas", default=None, help="share an existing strand atlas directory, prefix, or BC PNG without re-baking")
    p.add_argument("--name", default="Hair", help="name for generated intermediate CURVES object")
    p.add_argument("--out", default="//textures", help="output directory for rendered strand atlas PNGs")
    p.add_argument("--save", default=None, help="save modified .blend to this path")
    bx.cli(run, p)
