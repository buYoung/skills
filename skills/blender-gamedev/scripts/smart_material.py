"""Reversible procedural smart-material weathering layers meant to bake to game textures (Blender 5.3+).

Inserts a shared TX_Layers shader group ahead of Principled BSDF (Base Color, Roughness, Metallic)
for curvature-driven edge wear, cavity grime, up-facing dust, rust, and roughness breakup.
Existing compatible TX_Layers groups are reused without clearing their interface, preserving socket
identities, links, and per-asset parameter values across multiple targets.
Shared materials also used by untargeted scene objects are automatically forked onto the targeted
objects so untargeted siblings never turn grimy from missing TX_Curvature. Curvature filters KDTree
neighbors by normal agreement (nr[j].dot(nr[i]) > 0) so thin walls never suffer opposite-face
100% convex wear. Mask images assign portable OCIO interop_id = "data" ("Non-Color").
Use --remove to restore original links/values cleanly. Bake down to flat game PBR textures via
bake_maps.py (self-bake, without --high).

Usage:
  blender -b f.blend -P smart_material.py -- --objects Crate [--wear 0.5] [--grime 0.4] [--dust 0.3]
      [--rust 0] [--breakup 0.3] [--scale 0.1] [--edge-width 0.02] [--under-color 0.56 0.57 0.58]
      [--under-metallic 1] [--under-roughness 0.35] [--grime-color R G B] [--dust-color R G B]
      [--curvature-map T_CURV.png] [--ao-map T_AO.png] [--uv UVMap] [--bake-out //textures] [--save out.blend]
  blender -b f.blend -P smart_material.py -- --objects Crate --remove
  MCP: import smart_material as sm; sm.run(objects=["Crate"], wear=0.6, grime=0.4)
"""
from __future__ import annotations

import json
import os
import sys

import bpy
import numpy as np
from mathutils.kdtree import KDTree

sys.dont_write_bytecode = True  # before the first local import on a raw Blender -P invocation
sys.path.insert(0, os.path.dirname(__file__))
import _bpyx as bx  # noqa: E402

GROUP = "TX_Layers"
GROUP_VERSION = 1
TAG = "TX_"
KEY = "tx_layers"
LOBE_KEY = "tx_layers_lobes"
SOURCE_MAT_KEY = "tx_layers_source_mat"
ATTR = "TX_Curvature"
ATTR_OWNER = "smart_material_curvature_owner"


def _remove_owned_curvature(me):
    if me.get(ATTR_OWNER) == ATTR:
        attr = me.attributes.get(ATTR)
        if attr is not None:
            me.attributes.remove(attr)
        del me[ATTR_OWNER]
WRAPPED = ("Base Color", "Roughness", "Metallic")
PRESERVED_LOBES = (
    "Coat Weight",
    "Coat Roughness",
    "Coat IOR",
    "Coat Tint",
    "Coat Normal",
    "Emission Color",
    "Emission Strength",
    "Sheen Weight",
    "Sheen Roughness",
    "Sheen Tint",
    "Subsurface Weight",
    "Subsurface Radius",
    "Subsurface Scale",
    "Normal",
)

INPUT_SPECS = (
    ("Base Color", "NodeSocketColor", (0.8, 0.8, 0.8, 1.0)),
    ("Roughness", "NodeSocketFloat", 0.5),
    ("Metallic", "NodeSocketFloat", 0.0),
    ("Curvature", "NodeSocketFloat", 0.5),
    ("AO", "NodeSocketFloat", 1.0),
    ("Wear", "NodeSocketFloat", 0.0),
    ("Grime", "NodeSocketFloat", 0.0),
    ("Dust", "NodeSocketFloat", 0.0),
    ("Rust", "NodeSocketFloat", 0.0),
    ("Breakup", "NodeSocketFloat", 0.3),
    ("Scale", "NodeSocketFloat", 0.1),
    ("Under Color", "NodeSocketColor", (0.27, 0.28, 0.29, 1.0)),
    ("Under Metallic", "NodeSocketFloat", 1.0),
    ("Under Roughness", "NodeSocketFloat", 0.35),
    ("Grime Color", "NodeSocketColor", (0.04, 0.03, 0.02, 1.0)),
    ("Dust Color", "NodeSocketColor", (0.45, 0.40, 0.33, 1.0)),
)
OUTPUT_SPECS = (
    ("Base Color", "NodeSocketColor"),
    ("Roughness", "NodeSocketFloat"),
    ("Metallic", "NodeSocketFloat"),
    ("Wear Mask", "NodeSocketFloat"),
)


def _set_data_colorspace(img: bpy.types.Image) -> None:
    try:
        img.colorspace_settings.interop_id = "data"
    except Exception:
        pass
    if not img.colorspace_settings.is_data:
        img.colorspace_settings.name = "Non-Color"


class _Graph:
    def __init__(self, nt):
        self.nt = nt

    def link(self, a, b):
        self.nt.links.new(a, b)

    def bind(self, sock, val):
        if isinstance(val, bpy.types.NodeSocket):
            self.link(val, sock)
        elif val is not None and (not isinstance(val, (int, float)) or sock.default_value != val):
            sock.default_value = val

    def node(self, bl_idname: str, **props):
        nd = self.nt.nodes.new(bl_idname)
        for k, v in props.items():
            if getattr(nd, k) != v:
                setattr(nd, k, v)
        return nd

    def math(self, op: str, a, b=0.0, c=None, clamp: bool = False):
        m = self.node("ShaderNodeMath", operation=op, use_clamp=clamp)
        for i, v in enumerate((a, b, c)):
            self.bind(m.inputs[i], v)
        return m.outputs[0]

    def map_range(self, val, fmin, fmax, tmin=0.0, tmax=1.0):
        m = self.node("ShaderNodeMapRange", clamp=True)
        for i, x in enumerate((val, fmin, fmax, tmin, tmax)):
            self.bind(m.inputs[i], x)
        return m.outputs[0]

    def mix(self, kind: str, fac, a, b):
        m = self.node("ShaderNodeMix", data_type=kind)
        idx = {"FLOAT": (0, 2, 3, 0), "RGBA": (0, 6, 7, 2)}[kind]
        self.bind(m.inputs[idx[0]], fac)
        self.bind(m.inputs[idx[1]], a)
        self.bind(m.inputs[idx[2]], b)
        return m.outputs[idx[3]]

    def noise(self, vec, scale, detail: float = 4.0, rough: float = 0.6):
        n = self.node("ShaderNodeTexNoise")
        self.bind(n.inputs["Vector"], vec)
        self.bind(n.inputs["Scale"], scale)
        n.inputs["Detail"].default_value = detail
        n.inputs["Roughness"].default_value = rough
        return n.outputs["Factor"]


def _is_compatible_group(ng) -> bool:
    if ng is None or ng.bl_idname != "ShaderNodeTree":
        return False
    if ng.get("tx_layers_version") != GROUP_VERSION:
        return False
    if not ng.links:
        return False
    has_in = any(n.type == "GROUP_INPUT" for n in ng.nodes)
    has_out = any(n.type == "GROUP_OUTPUT" for n in ng.nodes)
    if not (has_in and has_out):
        return False
    in_items = [
        (it.name, it.socket_type)
        for it in ng.interface.items_tree
        if it.item_type == "SOCKET" and it.in_out == "INPUT"
    ]
    out_items = [
        (it.name, it.socket_type)
        for it in ng.interface.items_tree
        if it.item_type == "SOCKET" and it.in_out == "OUTPUT"
    ]
    expected_in = [(nm, st) for nm, st, _ in INPUT_SPECS]
    expected_out = list(OUTPUT_SPECS)
    return in_items == expected_in and out_items == expected_out


def _populate_group(ng) -> None:
    ng.nodes.clear()
    ng.interface.clear()

    for nm, socket_type, default in INPUT_SPECS:
        sock = ng.interface.new_socket(nm, in_out="INPUT", socket_type=socket_type)
        sock.default_value = default
    for nm, socket_type in OUTPUT_SPECS:
        ng.interface.new_socket(nm, in_out="OUTPUT", socket_type=socket_type)

    g = _Graph(ng)
    gi, go = g.node("NodeGroupOutput" if False else "NodeGroupInput"), g.node("NodeGroupOutput")
    inp = gi.outputs

    obj = g.node("ShaderNodeTexCoord").outputs["Object"]
    inv = g.math("DIVIDE", 1.0, g.math("MAXIMUM", inp["Scale"], 1e-4))
    up = g.node("ShaderNodeSeparateXYZ")
    g.link(g.node("ShaderNodeNewGeometry").outputs["Normal"], up.inputs[0])

    convex = g.map_range(inp["Curvature"], 0.5, 1.0)
    concave = g.map_range(inp["Curvature"], 0.5, 0.0)

    chips = g.math("SUBTRACT", g.noise(obj, g.math("MULTIPLY", inv, 2.0), 8.0, 0.7), 0.5)
    w_thr = g.math("SUBTRACT", 1.0, inp["Wear"])
    wear = g.map_range(g.math("MULTIPLY_ADD", chips, 1.2, convex), w_thr, g.math("ADD", w_thr, 0.08))
    wear = g.math("MULTIPLY", wear, g.math("GREATER_THAN", inp["Wear"], 0.0))

    cav = g.math("MAXIMUM", concave, g.math("SUBTRACT", 1.0, inp["AO"]))
    blot = g.noise(obj, inv, 4.0, 0.55)
    g_thr = g.math("SUBTRACT", 1.0, inp["Grime"])
    grime = g.map_range(
        g.math("MULTIPLY_ADD", g.math("SUBTRACT", blot, 0.5), 0.8, cav),
        g_thr,
        g.math("ADD", g_thr, 0.2),
    )
    grime = g.math("MULTIPLY", grime, g.math("GREATER_THAN", inp["Grime"], 0.0))

    d_thr = g.math("SUBTRACT", 1.0, inp["Dust"])
    d_lo = g.math("MULTIPLY", d_thr, 0.75)
    patches = g.map_range(g.noise(obj, g.math("MULTIPLY", inv, 0.5), 5.0, 0.6), d_lo, g.math("ADD", d_lo, 0.15))
    dust = g.math("MULTIPLY", g.map_range(up.outputs["Z"], 0.45, 0.85), patches)
    dust = g.math("MULTIPLY", dust, g.math("GREATER_THAN", inp["Dust"], 0.0))

    r_noise = g.noise(obj, g.math("MULTIPLY", inv, 0.7), 6.0, 0.65)
    r_seed = g.math("ADD", g.math("MAXIMUM", concave, wear), r_noise)
    r_thr = g.math("MULTIPLY_ADD", inp["Rust"], -0.9, 1.45)
    rust = g.map_range(r_seed, r_thr, g.math("ADD", r_thr, 0.12))
    rust = g.math("MULTIPLY", rust, g.math("GREATER_THAN", inp["Rust"], 0.0))
    rust_col = g.mix(
        "RGBA",
        g.noise(obj, g.math("MULTIPLY", inv, 6.0)),
        (0.12, 0.03, 0.01, 1.0),
        (0.30, 0.10, 0.03, 1.0),
    )

    br = g.math(
        "MULTIPLY_ADD",
        g.math("SUBTRACT", g.noise(obj, g.math("MULTIPLY", inv, 4.0), 6.0), 0.5),
        g.math("MULTIPLY", inp["Breakup"], 0.5),
        1.0,
    )

    col = g.mix("RGBA", wear, inp["Base Color"], inp["Under Color"])
    rough = g.mix("FLOAT", wear, inp["Roughness"], inp["Under Roughness"])
    metal = g.mix("FLOAT", wear, inp["Metallic"], inp["Under Metallic"])

    col = g.mix("RGBA", rust, col, rust_col)
    rough = g.mix("FLOAT", rust, rough, 0.85)
    metal = g.mix("FLOAT", rust, metal, 0.0)

    col = g.mix("RGBA", g.math("MULTIPLY", grime, 0.85), col, inp["Grime Color"])
    rough = g.mix("FLOAT", grime, rough, g.math("MAXIMUM", rough, 0.7))
    metal = g.mix("FLOAT", grime, metal, 0.0)

    col = g.mix("RGBA", dust, col, inp["Dust Color"])
    rough = g.mix("FLOAT", dust, rough, 0.9)
    metal = g.mix("FLOAT", dust, metal, 0.0)

    g.link(col, go.inputs["Base Color"])
    g.link(g.math("MULTIPLY", rough, br, clamp=True), go.inputs["Roughness"])
    g.link(metal, go.inputs["Metallic"])
    g.link(wear, go.inputs["Wear Mask"])
    ng["tx_layers_version"] = GROUP_VERSION


def build_group():
    """Return a compatible TX_Layers group without mutating any live compatible group."""
    ng = bpy.data.node_groups.get(GROUP)
    if _is_compatible_group(ng):
        return ng
    if ng is None:
        ng = bpy.data.node_groups.new(GROUP, "ShaderNodeTree")
        _populate_group(ng)
        return ng
    if ng.users == 0 and ng.bl_idname == "ShaderNodeTree":
        _populate_group(ng)
        return ng
    vname = f"{GROUP}_v{GROUP_VERSION}"
    vng = bpy.data.node_groups.get(vname)
    if _is_compatible_group(vng):
        return vng
    vng = bpy.data.node_groups.new(vname, "ShaderNodeTree")
    _populate_group(vng)
    return vng


def curvature_attribute(ob, width: float = 0.02, gain: float = 1.0) -> tuple[np.ndarray, float]:
    """Compute TX_Curvature point attribute: 0.5 flat, >0.5 convex, <0.5 concave.

    Filters KDTree candidates by normal agreement (nr[j].dot(nr[i]) > 0.0) so opposite faces
    of thin walls (e.g. 8 mm plates) never contaminate flat-surface curvature.
    """
    me = ob.data
    n = len(me.vertices)
    if n == 0:
        return np.zeros(0, dtype=np.float32), 0.0

    co = np.empty(n * 3, np.float32)
    me.vertices.foreach_get("co", co)
    mw = np.array(ob.matrix_world, np.float32)
    co = co.reshape(n, 3) @ mw[:3, :3].T + mw[:3, 3]

    nr_raw = np.empty(n * 3, np.float32)
    me.vertex_normals.foreach_get("vector", nr_raw)
    nr = nr_raw.reshape(n, 3) @ np.linalg.pinv(mw[:3, :3])
    nr /= np.maximum(np.linalg.norm(nr, axis=1), 1e-9)[:, None]

    # Weld split-vertex normals at identical coordinates while keeping opposite-wall faces distinct.
    _, inv = np.unique(np.round(co, 5), axis=0, return_inverse=True)
    inv = inv.ravel()
    if int(inv.max()) + 1 < n:
        welded = np.zeros((int(inv.max()) + 1, 3), dtype=np.float64)
        np.add.at(welded, inv, nr)
        wnorm = np.linalg.norm(welded, axis=1, keepdims=True)
        valid_w = (wnorm.ravel() > 1e-6)[inv]
        welded /= np.maximum(wnorm, 1e-9)
        nr = np.where(valid_w[:, None], welded[inv].astype(np.float32), nr)

    ed = np.empty(len(me.edges) * 2, np.int32)
    me.edges.foreach_get("vertices", ed)
    ring: list[list[int]] = [[] for _ in range(n)]
    for a, b in zip(ed[0::2].tolist(), ed[1::2].tolist()):
        ring[a].append(b)
        ring[b].append(a)

    kd = KDTree(n)
    for i, pt in enumerate(co.tolist()):
        kd.insert(pt, i)
    kd.balance()

    curv = np.zeros(n, dtype=np.float32)
    for i in range(n):
        n_i = nr[i]
        idx = [
            j for _, j, dist_ij in kd.find_range(co[i], width)
            if j != i and dist_ij > 1e-7 and float(nr[j].dot(n_i)) > 0.0
        ]
        if len(idx) < 3:
            ring_same = [j for j in ring[i] if float(nr[j].dot(n_i)) > -0.2]
            idx = ring_same if ring_same else ring[i]
        if not idx:
            continue
        delta = co[idx] - co[i]
        dist = np.maximum(np.linalg.norm(delta, axis=1), 1e-9)
        valid = dist > 1e-7
        if not np.any(valid):
            continue
        curv[i] = float(-(delta[valid] @ n_i / dist[valid]).mean())

    curv = np.clip(0.5 + curv * gain * 2.0, 0.0, 1.0).astype(np.float32)
    attr = me.attributes.get(ATTR)
    if attr is not None and (attr.data_type != "FLOAT" or attr.domain != "POINT"):
        me.attributes.remove(attr)
        attr = None
    if attr is None:
        attr = me.attributes.new(ATTR, "FLOAT", "POINT")
    me[ATTR_OWNER] = ATTR
    attr.data.foreach_set("value", curv)

    edge_med = float(np.median(np.linalg.norm(co[ed[0::2]] - co[ed[1::2]], axis=1))) if len(ed) else 0.0
    return curv, edge_med


def _snapshot_socket(sock) -> dict:
    if sock.is_linked:
        lk = sock.links[0]
        return {"node": lk.from_node.name, "out": lk.from_socket.identifier}
    val = sock.default_value
    return {"value": list(val) if hasattr(val, "__len__") else val}


def _find_output(node, identifier: str):
    return next((s for s in node.outputs if s.identifier == identifier), None) or node.outputs.get(identifier)


def _resolve_path(path: str) -> str:
    if path.startswith("//") and not bpy.data.filepath:
        return os.path.abspath(path[2:])
    return os.path.abspath(bpy.path.abspath(path))


def _load_data_image(path: str) -> bpy.types.Image:
    real = os.path.realpath(_resolve_path(path))
    for im in bpy.data.images:
        if im.source == "FILE" and im.packed_file is None and im.filepath:
            if os.path.realpath(_resolve_path(im.filepath)) == real and im.colorspace_settings.is_data:
                return im
    img = bpy.data.images.load(real, check_existing=False)
    _set_data_colorspace(img)
    return img


def _image_node(nt, name: str, path: str, uv: str | None, x: float, y: float):
    nd = nt.nodes.get(name) or nt.nodes.new("ShaderNodeTexImage")
    nd.name = name
    nd.location = (x, y)
    nd.image = _load_data_image(path)
    if uv:
        uvm = nt.nodes.get(f"{name}_uv") or nt.nodes.new("ShaderNodeUVMap")
        uvm.name = f"{name}_uv"
        uvm.uv_map = uv
        uvm.location = (x - 200, y)
        nt.links.new(uvm.outputs["UV"], nd.inputs["Vector"])
    return nd.outputs["Color"]


def _set_link(nt, from_sock, to_sock) -> None:
    if to_sock.is_linked and len(to_sock.links) == 1 and to_sock.links[0].from_socket == from_sock:
        return
    for lk in list(to_sock.links):
        nt.links.remove(lk)
    nt.links.new(from_sock, to_sock)


def _isolate_shared_materials(obs: list[bpy.types.Object]) -> dict[str, str]:
    """Fork materials referenced by any untargeted scene object so siblings stay untouched."""
    obs_set = set(obs)
    forked_report: dict[str, str] = {}

    # Isolate shared mesh datablocks first when an untargeted object shares `ob.data`.
    for ob in obs:
        if ob.data.users > 1:
            has_external_mesh_user = any(
                other not in obs_set and getattr(other, "data", None) == ob.data
                for other in bpy.data.objects
            )
            if has_external_mesh_user:
                ob.data = ob.data.copy()

    external_mats: set[bpy.types.Material] = set()
    for other in bpy.data.objects:
        if other in obs_set:
            continue
        for s in getattr(other, "material_slots", ()):
            if s.material is not None:
                external_mats.add(s.material)
        other_data = getattr(other, "data", None)
        for m in getattr(other_data, "materials", ()):
            if m is not None:
                external_mats.add(m)

    fork_map: dict[bpy.types.Material, bpy.types.Material] = {}
    suffix = obs[0].name if len(obs) == 1 else "Smart"
    for ob in obs:
        for idx, slot in enumerate(ob.material_slots):
            mat = slot.material
            if mat is None or mat.node_tree is None or mat not in external_mats:
                continue
            if mat not in fork_map:
                cand_name = f"{mat.name}_{suffix}"
                existing_cand = bpy.data.materials.get(cand_name)
                if existing_cand is not None and existing_cand in external_mats:
                    k_idx = 2
                    while bpy.data.materials.get(f"{cand_name}_{k_idx}") is not None:
                        k_idx += 1
                    cand_name = f"{cand_name}_{k_idx}"
                elif (
                    existing_cand is not None
                    and existing_cand.get(SOURCE_MAT_KEY) == mat.name
                    and existing_cand.users == 0
                ):
                    bpy.data.materials.remove(existing_cand)
                forked = mat.copy()
                forked.name = cand_name
                forked[SOURCE_MAT_KEY] = mat.name
                fork_map[mat] = forked
                forked_report[mat.name] = forked.name
            new_mat = fork_map[mat]
            if slot.link == "OBJECT":
                slot.material = new_mat
            elif idx < len(ob.data.materials):
                ob.data.materials[idx] = new_mat
            else:
                slot.material = new_mat
    return forked_report


def _apply_material(mat, ng, vals: dict, curv_map: str | None, ao_map: str | None, uv: str | None) -> bool:
    nt = mat.node_tree
    if nt is None:
        return False
    bsdfs = [n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"]
    if not bsdfs:
        return False

    record = json.loads(mat.get(KEY, "{}"))
    lobe_record = json.loads(mat.get(LOBE_KEY, "{}"))
    for bsdf in bsdfs:
        gname = TAG + bsdf.name
        gn = nt.nodes.get(gname)
        x, y = bsdf.location.x - 280, bsdf.location.y
        if gn is None:
            record[bsdf.name] = {k: _snapshot_socket(bsdf.inputs[k]) for k in WRAPPED}
            lobe_record[bsdf.name] = {
                k: _snapshot_socket(bsdf.inputs[k])
                for k in PRESERVED_LOBES
                if k in bsdf.inputs
            }
            gn = nt.nodes.new("ShaderNodeGroup")
            gn.name = gname
            gn.label = "TX Layers"
            gn.node_tree = ng
            gn.location = (x, y)
        elif gn.node_tree != ng:
            gn.node_tree = ng

        if bsdf.name not in record:
            record[bsdf.name] = {k: _snapshot_socket(gn.inputs[k]) for k in WRAPPED}
        if bsdf.name not in lobe_record:
            lobe_record[bsdf.name] = {
                k: _snapshot_socket(bsdf.inputs[k])
                for k in PRESERVED_LOBES
                if k in bsdf.inputs
            }

        for k, src in record[bsdf.name].items():
            if "node" in src and src["node"] in nt.nodes:
                out_sock = _find_output(nt.nodes[src["node"]], src["out"])
                if out_sock is not None:
                    _set_link(nt, out_sock, gn.inputs[k])
            elif "value" in src:
                for lk in list(gn.inputs[k].links):
                    nt.links.remove(lk)
                gn.inputs[k].default_value = src["value"]
            _set_link(nt, gn.outputs[k], bsdf.inputs[k])

        # Verify secondary Principled BSDF lobes & base Normal remain connected/preserved.
        for lk_name, lsrc in lobe_record.get(bsdf.name, {}).items():
            if lk_name not in bsdf.inputs:
                continue
            lsock = bsdf.inputs[lk_name]
            if "node" in lsrc and lsrc["node"] in nt.nodes and not lsock.is_linked:
                out_sock = _find_output(nt.nodes[lsrc["node"]], lsrc["out"])
                if out_sock is not None:
                    _set_link(nt, out_sock, lsock)
            elif "value" in lsrc and not lsock.is_linked:
                lsock.default_value = lsrc["value"]

        if curv_map:
            _set_link(nt, _image_node(nt, TAG + "curv", curv_map, uv, x - 260, y - 420), gn.inputs["Curvature"])
        else:
            at = nt.nodes.get(TAG + "attr") or nt.nodes.new("ShaderNodeAttribute")
            at.name = TAG + "attr"
            at.attribute_type = "GEOMETRY"
            at.attribute_name = ATTR
            at.location = (x - 260, y - 420)
            _set_link(nt, at.outputs["Fac"], gn.inputs["Curvature"])

        if ao_map:
            _set_link(nt, _image_node(nt, TAG + "ao", ao_map, uv, x - 260, y - 700), gn.inputs["AO"])

        for k, v in vals.items():
            gn.inputs[k].default_value = v

    mat[KEY] = json.dumps(record)
    mat[LOBE_KEY] = json.dumps(lobe_record)
    return True


def _remove_material(mat) -> bool:
    nt = mat.node_tree
    if nt is None or KEY not in mat:
        return False
    record = json.loads(mat.get(KEY, "{}"))
    for bname, socks in record.items():
        bsdf = nt.nodes.get(bname)
        if bsdf is None:
            continue
        for k, src in socks.items():
            sock = bsdf.inputs[k]
            for lk in list(sock.links):
                nt.links.remove(lk)
            if "node" in src and src["node"] in nt.nodes:
                out_sock = _find_output(nt.nodes[src["node"]], src["out"])
                if out_sock is not None:
                    nt.links.new(out_sock, sock)
            elif "value" in src:
                sock.default_value = src["value"]
    for nd in [nd for nd in nt.nodes if nd.name.startswith(TAG)]:
        nt.nodes.remove(nd)
    del mat[KEY]
    if LOBE_KEY in mat:
        del mat[LOBE_KEY]
    return True


def run(
    objects=None,
    wear: float = 0.0,
    grime: float = 0.0,
    dust: float = 0.0,
    rust: float = 0.0,
    breakup: float = 0.3,
    scale: float = 0.1,
    under_color=(0.56, 0.57, 0.58),
    under_metallic: float = 1.0,
    under_roughness: float = 0.35,
    grime_color=(0.22, 0.19, 0.15),
    dust_color=(0.71, 0.67, 0.60),
    curvature_map: str | None = None,
    ao_map: str | None = None,
    uv: str | None = None,
    edge_width: float = 0.02,
    gain: float = 1.0,
    bake_out: str | None = None,
    bake_res: int = 1024,
    bake_samples: int = 32,
    remove: bool = False,
) -> dict:
    bx.object_mode()
    names = [objects] if isinstance(objects, str) else objects
    obs = [o for o in bx.objects(names, types=("MESH",)) if o.type == "MESH"]

    if remove:
        mats = {s.material for o in obs for s in o.material_slots if s.material and s.material.node_tree}
        removed = sorted(m.name for m in mats if _remove_material(m))
        for ob in obs:
            if ob.data.get(ATTR_OWNER) == ATTR:
                if any(o not in obs and o.data == ob.data for o in bpy.data.objects):
                    ob.data = ob.data.copy()
                _remove_owned_curvature(ob.data)
            for idx, slot in enumerate(ob.material_slots):
                m = slot.material
                if m is not None and SOURCE_MAT_KEY in m and KEY not in m:
                    orig = bpy.data.materials.get(str(m[SOURCE_MAT_KEY]))
                    if orig is not None and KEY not in orig:
                        if slot.link == "OBJECT":
                            slot.material = orig
                        elif idx < len(ob.data.materials):
                            ob.data.materials[idx] = orig
        for m in [m for m in list(mats) if SOURCE_MAT_KEY in m and m.users == 0]:
            bpy.data.materials.remove(m)
        for gname in (GROUP, f"{GROUP}_v{GROUP_VERSION}"):
            ng = bpy.data.node_groups.get(gname)
            if ng is not None and ng.users == 0 and ng.get("tx_layers_version") == GROUP_VERSION:
                bpy.data.node_groups.remove(ng)
        return {"ok": True, "removed": removed, "objects": [o.name for o in obs]}

    if (curvature_map or ao_map or bake_out) and any(not o.data.uv_layers for o in obs):
        raise ValueError("--curvature-map/--ao-map/--bake-out require a UV map on target meshes")

    if not curvature_map:
        for ob in obs:
            if ATTR in ob.data.attributes and ob.data.get(ATTR_OWNER) != ATTR:
                raise ValueError(f"{ob.name}: refusing to overwrite unowned attribute {ATTR!r}")

    # ALWAYS isolate shared materials used by untargeted scene objects regardless of curvature source!
    forked = _isolate_shared_materials(obs)
    mats = {s.material for o in obs for s in o.material_slots if s.material and s.material.node_tree}

    res: dict[str, object] = {"ok": True, "objects": [o.name for o in obs], "materials": sorted(m.name for m in mats)}
    if forked:
        res["forked_materials"] = forked
    no_mat = [o.name for o in obs if not any(s.material for s in o.material_slots)]
    if no_mat:
        res["warning"] = f"no material (skipped): {no_mat}"

    if not curvature_map:
        coarse: list[str] = []
        stats: dict[str, dict[str, float]] = {}
        for ob in obs:
            curv, edge = curvature_attribute(ob, edge_width, gain)
            stats[ob.name] = {
                "convex_verts_pct": round(float((curv > 0.65).mean()) * 100, 1) if len(curv) else 0.0,
                "concave_verts_pct": round(float((curv < 0.35).mean()) * 100, 1) if len(curv) else 0.0,
            }
            if edge > 4.0 * edge_width:
                coarse.append(ob.name)
        res["curvature"] = stats
        if coarse:
            res["note"] = (
                f"{coarse}: low vertex density spreads vertex wear across broad faces; "
                "bake high-to-low curvature (bake_maps.py --low <low> --high <high> --maps normal curvature) "
                "or geometry pointiness (bake_maps.py --low <mesh> --maps curvature) and pass --curvature-map"
            )

    ng = build_group()
    vals = {
        "Wear": wear,
        "Grime": grime,
        "Dust": dust,
        "Rust": rust,
        "Breakup": breakup,
        "Scale": scale,
        "Under Color": bx.srgb_to_linear(under_color),
        "Under Metallic": under_metallic,
        "Under Roughness": under_roughness,
        "Grime Color": bx.srgb_to_linear(grime_color),
        "Dust Color": bx.srgb_to_linear(dust_color),
    }

    applied = sorted(m.name for m in mats if _apply_material(m, ng, vals, curvature_map, ao_map, uv))
    res["materials"] = applied
    res["group"] = ng.name
    res["params"] = {k: vals[k] for k in ("Wear", "Grime", "Dust", "Rust", "Breakup", "Scale")}
    res["bake_hint"] = "self-bake via bake_maps.py --low <mesh> --maps basecolor ao roughness metallic normal --pack-orm"

    if bake_out:
        import bake_maps
        import build_pbr_material

        baked_report: dict[str, object] = {}
        for ob in obs:
            mat0 = ob.material_slots[0].material if ob.material_slots else None
            has_emit = False
            if mat0 is not None and mat0.node_tree is not None:
                bsdf0 = bx.node(mat0.node_tree, "BSDF_PRINCIPLED")
                if bsdf0 is not None and "Emission Strength" in bsdf0.inputs:
                    est = float(bsdf0.inputs["Emission Strength"].default_value)
                    ecol = bsdf0.inputs["Emission Color"].default_value
                    has_emit = est > 1e-4 and (
                        bsdf0.inputs["Emission Color"].is_linked or max(ecol[:3]) > 1e-4
                    )
            b_maps = ["basecolor", "ao", "roughness", "metallic", "normal"] + (["emit"] if has_emit else [])
            stem = ob.name.removeprefix("SM_").removeprefix("SK_")
            b_res = bake_maps.run(
                low=ob.name,
                maps=b_maps,
                res=int(bake_res),
                samples=int(bake_samples),
                pack_orm=True,
                out=bake_out,
                name=stem,
                uv_layer=uv,
            )
            target_mat_name = mat0.name if mat0 is not None else f"M_{stem}_Game"
            m_res = build_pbr_material.run(
                name=target_mat_name,
                textures=bake_out,
                prefix=stem,
                objects=[ob.name],
                preserve_lobes=True,
            )
            _remove_owned_curvature(ob.data)
            baked_report[ob.name] = {"maps": b_res["maps"], "material": m_res["material"]}
        res["baked_down"] = baked_report
    return res


if __name__ == "__main__":
    p = bx.add_common(bx.parser(__doc__))
    for flag, default in (
        ("wear", 0.0), ("grime", 0.0), ("dust", 0.0), ("rust", 0.0), ("breakup", 0.3),
        ("scale", 0.1), ("edge-width", 0.02), ("under-metallic", 1.0), ("under-roughness", 0.35), ("gain", 1.0),
    ):
        p.add_argument(f"--{flag}", type=float, default=default)
    p.add_argument("--under-color", type=float, nargs=3, default=(0.56, 0.57, 0.58), help="sRGB 0-1")
    p.add_argument("--grime-color", type=float, nargs=3, default=(0.22, 0.19, 0.15), help="sRGB 0-1")
    p.add_argument("--dust-color", type=float, nargs=3, default=(0.71, 0.67, 0.60), help="sRGB 0-1")
    p.add_argument("--curvature-map", default=None)
    p.add_argument("--ao-map", default=None)
    p.add_argument("--uv", default=None, help="UV map for mask images (default: active)")
    p.add_argument("--bake-out", default=None, help="optional directory to self-bake & rewire game PBR maps while preserving secondary BSDF lobes")
    p.add_argument("--bake-res", type=int, default=1024)
    p.add_argument("--bake-samples", type=int, default=32)
    p.add_argument("--remove", action="store_true")
    bx.cli(run, p)
