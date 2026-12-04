"""Build static game-mesh Geometry Node trees and Shader Node graphs from JSON specs (Blender 5.3+).

Scoped strictly to generating and realizing static game meshes (procedural props, pipes,
modular repeats, vertex-color/height masks) and shader graphs. Excludes world scatter,
compositor graphs, and simulation zones (real-time physics/scatter belong in the game engine).
Validates specs, target objects, and --set assignments in isolation before mutating any live
tree or modifier, reconciles interface ordering while preserving existing socket identifiers
and per-object modifier values, and switches attribute sockets back to VALUE for constants.
--realize first realizes a private copy of the rebuilt tree on the actual target; the shared live
tree (and every other modifier user, group-node link and output binding) changes only after that
succeeds, and a failure restores the target's own modifier, inputs and output bindings.

Spec format (JSON file or dict):
  {
    "name": "GN_Pipe",
    "tree": "geometry" | "shader",
    "material": "M_Trim",                      # shader only: build inside this material
    "inputs":  [["Geometry", "GEOMETRY"], ["Radius", "FLOAT", 0.05, {"min": 0.005}]],
    "outputs": [["Geometry", "GEOMETRY"]],
    "nodes": {
      "c2m": ["GeometryNodeCurveToMesh", {}, {"Fill Caps": true}],
      "rep_in":  ["GeometryNodeRepeatInput"],
      "rep_out": ["GeometryNodeRepeatOutput", {}, {}, {"repeat_items": [["GEOMETRY", "Geometry"]]}]
    },
    "pairs": [["rep_in", "rep_out"]],          # repeat / foreach zones only (simulation zones rejected)
    "links": [["in.Geometry", "c2m.Curve"], ["c2m.Mesh", "out.Geometry"]]
  }

Socket refs use `node.SocketName` or `node.<index>`; `"in"` / `"out"` refer to Group Input/Output.

Usage:
  blender -b asset.blend -P gn_builder.py -- --spec pipe.json [--apply Pipe]
      [--set Radius=0.04] [--realize] [--save out.blend]
  blender -b -P gn_builder.py -- --describe GeometryNodeCurveToMesh ShaderNodeMix
  MCP: import gn_builder as g; print(g.run(spec={...}, apply_to="Pipe", set_values={"Radius": 0.04}, realize=True))
"""
from __future__ import annotations

import json
import os
import sys

import bpy

sys.dont_write_bytecode = True  # before the first local import on a raw Blender -P invocation
sys.path.insert(0, os.path.dirname(__file__))
import _bpyx as bx  # noqa: E402

SOCK = {
    k: f"NodeSocket{v}"
    for k, v in {
        "GEOMETRY": "Geometry", "FLOAT": "Float", "INT": "Int",
        "BOOLEAN": "Bool", "BOOL": "Bool", "VECTOR": "Vector",
        "COLOR": "Color", "RGBA": "Color", "STRING": "String",
        "OBJECT": "Object", "COLLECTION": "Collection", "MATERIAL": "Material",
        "IMAGE": "Image", "ROTATION": "Rotation", "MATRIX": "Matrix",
        "MENU": "Menu", "SHADER": "Shader", "BUNDLE": "Bundle", "CLOSURE": "Closure",
    }.items()
}

TREE = {
    "geometry": "GeometryNodeTree",
    "shader": "ShaderNodeTree",
}

FORBIDDEN_NODES = {
    "GeometryNodeSimulationInput",
    "GeometryNodeSimulationOutput",
}

NODES_OBJECT_TYPES = {
    "MESH",
    "CURVE",
    "CURVES",
    "FONT",
    "POINTCLOUD",
    "VOLUME",
    "GREASEPENCIL",
}

REALIZABLE_OBJECT_TYPES = {
    "MESH",
    "CURVE",
    "CURVES",
    "FONT",
    "POINTCLOUD",
    "GREASEPENCIL",
}


def _remove_id_block(data) -> None:
    if data is not None and getattr(data, "users", 1) == 0:
        bpy.data.batch_remove(ids=(data,))


def _validate_node_type(node_type: str) -> None:
    if node_type in FORBIDDEN_NODES or node_type.startswith("CompositorNode"):
        raise ValueError(
            f"node type {node_type!r} is excluded: gn_builder.py is scoped to static game-mesh "
            "Geometry Nodes and Shader graphs (no simulation zones or compositor trees)"
        )


def _validate_spec_static(spec: dict) -> None:
    """Preflight spec structure and exclusions before touching any Blender datablock."""
    if not isinstance(spec, dict):
        raise ValueError("spec must be a JSON object / dict")
    kind = spec.get("tree", "geometry")
    if kind not in TREE:
        raise ValueError(f"unsupported tree kind {kind!r}; gn_builder.py supports {list(TREE)} only")
    is_mat_shader = kind == "shader" and bool(spec.get("material"))
    if not is_mat_shader and not spec.get("name"):
        raise ValueError("spec must provide 'name' for node groups")
    for key in ("inputs", "outputs"):
        for item in spec.get(key, []):
            if len(item) < 2 or item[1].upper() not in SOCK:
                raise ValueError(f"invalid socket entry {item!r} in {key}")

    defined = set(spec.get("nodes", {}).keys())
    if not is_mat_shader:
        defined |= {"in", "out"}
    elif not spec.get("clear", True):
        existing_mat = bpy.data.materials.get(spec["material"])
        if existing_mat is not None and existing_mat.node_tree is not None:
            defined |= {n.name for n in existing_mat.node_tree.nodes}

    for key, raw_val in spec.get("nodes", {}).items():
        val = [raw_val] if isinstance(raw_val, str) else list(raw_val)
        if not val or not isinstance(val[0], str):
            raise ValueError(f"node {key!r} must specify a node bl_idname")
        _validate_node_type(val[0])
    for a, b in spec.get("pairs", []):
        if a not in defined or b not in defined:
            raise KeyError(f"pair ({a!r}, {b!r}) references undefined node")
    for src_ref, dst_ref in spec.get("links", []):
        for ref in (src_ref, dst_ref):
            node_key = ref.partition(".")[0]
            if node_key not in defined:
                raise KeyError(f"link ref {ref!r} references undefined node {node_key!r}")


def describe(types) -> dict:
    """Inspect enabled input/output sockets (name, identifier, type, default) and editable RNA props."""
    out: dict[str, dict] = {}
    for node_type in types:
        try:
            _validate_node_type(node_type)
        except ValueError as exc:
            out[node_type] = {"error": str(exc)}
            continue
        kind = (
            "GeometryNodeTree"
            if node_type.startswith(("GeometryNode", "FunctionNode", "Node"))
            else "ShaderNodeTree"
        )
        ng = bpy.data.node_groups.new("__describe__", kind)
        try:
            n = ng.nodes.new(node_type)

            def _sock_info(s):
                d = getattr(s, "default_value", None)
                if d is not None and hasattr(d, "__len__") and not isinstance(d, str):
                    d = [round(float(x), 4) for x in d]
                elif isinstance(d, float):
                    d = round(d, 4)
                entry = {"name": s.name, "identifier": s.identifier, "type": s.type}
                if d is not None and not isinstance(d, bpy.types.ID):
                    entry["default"] = d
                return entry

            base_props = set(bpy.types.Node.bl_rna.properties.keys())
            props = {
                prop.identifier: (
                    [it.identifier for it in prop.enum_items] if prop.type == "ENUM" else prop.type
                )
                for prop in n.bl_rna.properties
                if not prop.is_readonly and prop.identifier not in base_props
            }
            out[node_type] = {
                "inputs": [_sock_info(s) for s in n.inputs if s.enabled],
                "outputs": [_sock_info(s) for s in n.outputs if s.enabled],
                "props": props,
            }
        except RuntimeError as exc:
            out[node_type] = {"error": str(exc)}
        finally:
            bpy.data.node_groups.remove(ng)
    return out


def _sock(nodes: dict, ref: str, outputs: bool):
    name, _, key = ref.partition(".")
    if name not in nodes:
        raise KeyError(f"unknown node {name!r} in socket ref {ref!r}")
    node = nodes[name]
    coll = node.outputs if outputs else node.inputs
    if key.isdigit():
        return coll[int(key)]
    sock = (
        next((s for s in coll if s.name == key and s.enabled), None)
        or next((s for s in coll if s.identifier == key and s.enabled), None)
        or coll.get(key)
    )
    if sock is None:
        side = "output" if outputs else "input"
        avail = [(s.name, s.identifier) for s in coll if s.enabled]
        raise KeyError(f"{ref}: no {side} {key!r} on {node.bl_idname}; available: {avail}")
    return sock


def _resolve_datablock(prop_name: str, value):
    if not isinstance(value, str):
        return value
    if prop_name in {"object", "material", "collection", "image"}:
        return getattr(bpy.data, prop_name + "s")[value]
    return value


def _resolve_socket_value(sock_type: str, value):
    if not isinstance(value, str):
        return value
    lookups = {
        "OBJECT": bpy.data.objects,
        "MATERIAL": bpy.data.materials,
        "COLLECTION": bpy.data.collections,
        "IMAGE": bpy.data.images,
    }
    store = lookups.get(sock_type)
    return store.get(value, value) if store is not None else value


def _layout(nt) -> None:
    """Assign left-to-right column coordinates by longest path from source nodes."""
    depth = {n: 0 for n in nt.nodes}
    for _ in range(len(nt.nodes)):
        changed = False
        for lk in nt.links:
            d = depth[lk.from_node] + 1
            if d > depth[lk.to_node]:
                depth[lk.to_node] = d
                changed = True
        if not changed:
            break
    rows: dict[int, int] = {}
    for n, d in sorted(depth.items(), key=lambda kv: kv[1]):
        row = rows.get(d, 0)
        n.location = (d * 260, -row * 220)
        rows[d] = row + 1


def _sync_interface_in_place(nt, spec: dict) -> None:
    """Reconcile node-group interface sockets and order in place while preserving identifiers."""
    desired: list[tuple[str, str, str, object, dict]] = []
    # Match Blender's native interface ordering: OUTPUT sockets first, then INPUT sockets.
    for io, key in (("OUTPUT", "outputs"), ("INPUT", "inputs")):
        for item in spec.get(key, []):
            sock_type = SOCK[item[1].upper()]
            default_val = item[2] if len(item) > 2 else None
            extras = item[3] if len(item) > 3 else {}
            desired.append((io, item[0], sock_type, default_val, extras))

    existing_sockets = [
        it for it in nt.interface.items_tree if getattr(it, "item_type", "") == "SOCKET"
    ]
    used_ids: set[str] = set()
    ordered_items = []

    for io, name, sock_type, default_val, extras in desired:
        match = next(
            (
                it for it in existing_sockets
                if it.identifier not in used_ids
                and it.in_out == io
                and it.name == name
                and it.socket_type == sock_type
            ),
            None,
        )
        if match is None:
            match = nt.interface.new_socket(name, in_out=io, socket_type=sock_type)
        used_ids.add(match.identifier)
        if default_val is not None and hasattr(match, "default_value"):
            match.default_value = default_val
        for k, v in extras.items():
            setattr(match, {"min": "min_value", "max": "max_value"}.get(k, k), v)
        ordered_items.append(match)

    # Remove obsolete sockets before reconciling final positions.
    for it in list(nt.interface.items_tree):
        if getattr(it, "item_type", "") == "SOCKET" and it.identifier not in used_ids:
            nt.interface.remove(it)

    # Reconcile ordering cleanly (each target_pos pulls its socket upward while preserving identifiers).
    if hasattr(nt.interface, "move"):
        for target_pos, it in enumerate(ordered_items):
            if getattr(it, "position", target_pos) != target_pos:
                nt.interface.move(it, target_pos)


def _populate_nodes_and_links(nt, spec: dict, is_mat_shader: bool, additive: bool = False) -> None:
    if not additive:
        nt.nodes.clear()
    nodes: dict[str, bpy.types.Node] = {n.name: n for n in nt.nodes} if additive else {}
    if not is_mat_shader and not additive:
        nodes["in"] = nt.nodes.new("NodeGroupInput")
        nodes["out"] = nt.nodes.new("NodeGroupOutput")

    for key, raw_val in spec.get("nodes", {}).items():
        val = [raw_val] if isinstance(raw_val, str) else list(raw_val)
        _validate_node_type(val[0])
        n = nt.nodes.new(val[0])
        n.name = n.label = key
        props = val[1] if len(val) > 1 else {}
        if "data_type" in props and hasattr(n, "data_type"):
            n.data_type = props["data_type"]
        for k, v in props.items():
            if k == "data_type":
                continue
            setattr(n, k, _resolve_datablock(k, v))
        for coll_name, items in (val[3] if len(val) > 3 else {}).items():
            coll = getattr(n, coll_name)
            coll.clear()
            for it in items:
                coll.new(*it)
        nodes[key] = n

    for a, b in spec.get("pairs", []):
        nodes[a].pair_with_output(nodes[b])

    for key, raw_val in spec.get("nodes", {}).items():
        val = [raw_val] if isinstance(raw_val, str) else list(raw_val)
        for k, v in (val[2] if len(val) > 2 else {}).items():
            s = _sock(nodes, f"{key}.{k}", outputs=False)
            s.default_value = _resolve_socket_value(s.type, v)

    for src_ref, dst_ref in spec.get("links", []):
        nt.links.new(_sock(nodes, src_ref, outputs=True), _sock(nodes, dst_ref, outputs=False))

    if not additive:
        _layout(nt)


def _set_modifier_inputs(mod, nt, values: dict) -> None:
    """Assign constant or @attribute values onto a NodesModifier via Blender 5.2+/5.3 RNA."""
    ids = {
        item.name: item.identifier
        for item in nt.interface.items_tree
        if getattr(item, "in_out", "") == "INPUT"
    }
    sock_types = {
        item.name: item.socket_type
        for item in nt.interface.items_tree
        if getattr(item, "in_out", "") == "INPUT"
    }
    for k, v in values.items():
        if k not in ids:
            raise KeyError(f"input {k!r} not on {nt.name}; available: {sorted(ids)}")
        prop_sock = getattr(mod.properties.inputs, ids[k])
        if isinstance(v, str) and v.startswith("@"):
            if not hasattr(prop_sock, "type"):
                raise TypeError(f"input {k!r} ({sock_types[k]}) does not accept attribute references")
            prop_sock.type = "ATTRIBUTE"
            prop_sock.attribute_name = v[1:]
        else:
            if hasattr(prop_sock, "type"):
                prop_sock.type = "VALUE"
            st = sock_types[k].replace("NodeSocket", "").upper()
            prop_sock.value = _resolve_socket_value(st, v)


def _copy_prop_val(val):
    if isinstance(val, (bool, int, float, str, bpy.types.ID)) or val is None:
        return val
    if hasattr(val, "copy") and callable(val.copy):
        return val.copy()
    if hasattr(val, "__len__"):
        return tuple(val)
    return val


def _snapshot_modifier_inputs(mod, nt) -> dict[str, tuple[str, object, str]]:
    """Capture per-instance modifier input values and @attribute bindings keyed by socket identifier."""
    snap: dict[str, tuple[str, object, str]] = {}
    if mod is None or nt is None:
        return snap
    for item in nt.interface.items_tree:
        if getattr(item, "in_out", "") != "INPUT":
            continue
        prop_sock = getattr(mod.properties.inputs, item.identifier, None)
        if prop_sock is None:
            continue
        sock_mode = getattr(prop_sock, "type", "VALUE")
        if sock_mode == "ATTRIBUTE":
            snap[item.identifier] = ("ATTRIBUTE", getattr(prop_sock, "attribute_name", ""), item.socket_type)
        elif hasattr(prop_sock, "value"):
            snap[item.identifier] = ("VALUE", _copy_prop_val(prop_sock.value), item.socket_type)
    return snap


def _snapshot_modifier_outputs(mod, nt) -> dict[str, str]:
    """Capture per-instance output attribute bindings (attribute_name) keyed by socket identifier."""
    snap: dict[str, str] = {}
    if mod is None or nt is None:
        return snap
    for item in nt.interface.items_tree:
        if getattr(item, "in_out", "") != "OUTPUT":
            continue
        prop_sock = getattr(mod.properties.outputs, item.identifier, None)
        if prop_sock is not None and hasattr(prop_sock, "attribute_name"):
            snap[item.identifier] = prop_sock.attribute_name
    return snap


def _restore_modifier_outputs(mod, snap: dict[str, str]) -> None:
    for ident, name in snap.items():
        prop_sock = getattr(mod.properties.outputs, ident, None)
        if prop_sock is not None and hasattr(prop_sock, "attribute_name"):
            prop_sock.attribute_name = name


def _restore_modifier_inputs(mod, nt, snap: dict[str, tuple[str, object, str]]) -> None:
    """Restore snapshotted per-instance values/@attributes onto matching surviving socket identifiers."""
    if mod is None or nt is None or not snap:
        return
    valid_types = {
        item.identifier: item.socket_type
        for item in nt.interface.items_tree
        if getattr(item, "in_out", "") == "INPUT"
    }
    for ident, (mode, val, stype) in snap.items():
        if valid_types.get(ident) != stype:
            continue
        prop_sock = getattr(mod.properties.inputs, ident, None)
        if prop_sock is None:
            continue
        if mode == "ATTRIBUTE" and hasattr(prop_sock, "type"):
            prop_sock.type = "ATTRIBUTE"
            prop_sock.attribute_name = val
        elif hasattr(prop_sock, "value"):
            if hasattr(prop_sock, "type"):
                prop_sock.type = "VALUE"
            prop_sock.value = val


def _validate_staged(
    spec: dict,
    apply_to: str | None = None,
    parsed_values: dict | None = None,
    realize: bool = False,
) -> None:
    """Dry-run build spec, preserved per-instance modifier inputs, evaluation, and realization in isolation."""
    _validate_spec_static(spec)
    kind = spec.get("tree", "geometry")
    is_mat_shader = kind == "shader" and bool(spec.get("material"))
    additive = is_mat_shader and not spec.get("clear", True)

    target = None
    if apply_to:
        if kind != "geometry":
            raise ValueError("--apply requires a GeometryNodeTree spec")
        if apply_to not in bpy.data.objects:
            raise KeyError(f"object {apply_to!r} not found")
        target = bpy.data.objects[apply_to]
        if target.type not in NODES_OBJECT_TYPES or target.data is None:
            raise TypeError(
                f"cannot apply Geometry Nodes to {target.name!r} (type {target.type}): "
                f"target must have geometry data ({sorted(NODES_OBJECT_TYPES)})"
            )
        if target.library is not None or target.data.library is not None:
            raise ValueError(f"cannot apply Geometry Nodes to linked library object {target.name!r}")
        if realize:
            if target.type not in REALIZABLE_OBJECT_TYPES:
                raise TypeError(
                    f"cannot --realize Geometry Nodes onto {target.name!r} (type {target.type}); "
                    f"supported types: {sorted(REALIZABLE_OBJECT_TYPES)}"
                )
            if (
                target.name not in bpy.context.view_layer.objects
                or target.hide_viewport
                or target.hide_get()
                or not target.visible_get()
            ):
                raise ValueError(
                    f"cannot --realize onto hidden or unlinked object {target.name!r} "
                    "(object, view-layer or collection visibility)"
                )
            if target.type == "MESH":
                if target.data.shape_keys is not None and len(target.data.shape_keys.key_blocks) > 0:
                    raise ValueError(
                        f"cannot --realize onto {target.name!r}: Blender cannot apply a Geometry Nodes "
                        "modifier to a mesh with shape keys"
                    )
                if target.data.users > 1:
                    raise ValueError(
                        f"cannot --realize onto {target.name!r}: mesh data is shared by {target.data.users} objects"
                    )

    existing_ng = None
    if not is_mat_shader:
        existing_ng = bpy.data.node_groups.get(spec["name"])
        if existing_ng is not None and existing_ng.bl_idname != TREE[kind]:
            raise TypeError(
                f"existing node group {existing_ng.name!r} has type {existing_ng.bl_idname}, "
                f"cannot overwrite with {TREE[kind]}"
            )

    if is_mat_shader:
        existing_mat = bpy.data.materials.get(spec["material"])
        tmp_mat = existing_mat.copy() if (additive and existing_mat is not None) else bpy.data.materials.new("__gn_validate_mat__")
        try:
            _populate_nodes_and_links(tmp_mat.node_tree, spec, is_mat_shader=True, additive=additive)
        finally:
            bpy.data.materials.remove(tmp_mat)
        return

    # Clone existing tree when rebuilding so staged socket identifiers match live reconciliation 1:1.
    if existing_ng is not None:
        tmp_ng = existing_ng.copy()
        tmp_ng.name = "__gn_builder_validate_ng__"
    else:
        tmp_ng = bpy.data.node_groups.new("__gn_builder_validate_ng__", TREE[kind])
    tmp_ob = None
    tmp_data = None
    prev_active = bpy.context.view_layer.objects.active
    prev_selected = [o for o in bpy.context.view_layer.objects if o is not None and o.select_get()]
    try:
        real_mod = (
            next((m for m in target.modifiers if m.type == "NODES" and existing_ng is not None and m.node_group == existing_ng), None)
            if target is not None
            else None
        )
        real_snap = _snapshot_modifier_inputs(real_mod, existing_ng) if real_mod is not None else {}

        _sync_interface_in_place(tmp_ng, spec)
        if kind == "geometry":
            tmp_ng.is_modifier = True
        _populate_nodes_and_links(tmp_ng, spec, is_mat_shader=False, additive=False)
        if target is not None:
            if realize:
                _ensure_realize_instances(tmp_ng)
            tmp_ob = target.copy()
            tmp_data = target.data.copy()
            tmp_ob.data = tmp_data
            tmp_ob.hide_viewport = False
            bpy.context.scene.collection.objects.link(tmp_ob)
            tmp_ob.hide_set(False)
            tmp_mod = (
                next((m for m in tmp_ob.modifiers if m.type == "NODES" and existing_ng is not None and m.node_group == existing_ng), None)
                or tmp_ob.modifiers.new("__gn_validate__", "NODES")
            )
            if tmp_mod is None:
                raise TypeError(f"cannot add Geometry Nodes modifier to {target.name!r} (type {target.type})")
            tmp_mod.node_group = tmp_ng
            _restore_modifier_inputs(tmp_mod, tmp_ng, real_snap)
            if parsed_values:
                _set_modifier_inputs(tmp_mod, tmp_ng, parsed_values)
            bpy.context.view_layer.update()
            eval_tmp = tmp_ob.evaluated_get(bpy.context.evaluated_depsgraph_get())
            eval_me = eval_tmp.to_mesh()
            try:
                if eval_me is None and realize:
                    raise RuntimeError(f"evaluated Geometry Nodes output on {target.name!r} produced no mesh")
            finally:
                eval_tmp.to_mesh_clear()
            if realize:
                if tmp_ob.type != "MESH":
                    with bx.obj_ctx(tmp_ob):
                        bpy.ops.object.convert(target="MESH")
                    if tmp_ob.type != "MESH":
                        raise RuntimeError(f"failed to convert {target.name!r} to MESH during --realize validation")
                else:
                    applied = bx.apply_modifiers(tmp_ob, [tmp_mod.name])
                    if any(s.startswith("FAILED:") for s in applied):
                        raise RuntimeError(f"failed to apply Geometry Nodes modifier onto {target.name!r}: {applied}")
    finally:
        cur_data = tmp_ob.data if tmp_ob is not None else None
        if tmp_ob is not None:
            bpy.data.objects.remove(tmp_ob, do_unlink=True)
        _remove_id_block(cur_data)
        if tmp_data is not cur_data:
            _remove_id_block(tmp_data)
        bpy.data.node_groups.remove(tmp_ng)
        live_sel = [o for o in prev_selected if o.name in bpy.context.view_layer.objects]
        live_act = prev_active if (prev_active is not None and prev_active.name in bpy.context.view_layer.objects) else None
        bx.select_only(live_sel, active=live_act)


def build(spec: dict, _validated: bool = False):
    """Validate spec in isolation, then build or update the target Geometry/Shader tree safely."""
    if not _validated:
        _validate_staged(spec)
    kind = spec.get("tree", "geometry")
    is_mat_shader = kind == "shader" and bool(spec.get("material"))
    additive = is_mat_shader and not spec.get("clear", True)

    if is_mat_shader:
        mat = bpy.data.materials.get(spec["material"]) or bpy.data.materials.new(spec["material"])
        nt = mat.node_tree
        _populate_nodes_and_links(nt, spec, is_mat_shader=True, additive=additive)
        return nt

    nt = bpy.data.node_groups.get(spec["name"])
    if nt is None:
        nt = bpy.data.node_groups.new(spec["name"], TREE[kind])
    elif nt.bl_idname != TREE[kind]:
        raise TypeError(
            f"existing node group {nt.name!r} has type {nt.bl_idname}, cannot overwrite with {TREE[kind]}"
        )

    _sync_interface_in_place(nt, spec)
    if kind == "geometry":
        nt.is_modifier = True
    _populate_nodes_and_links(nt, spec, is_mat_shader=False, additive=False)
    return nt


def _ensure_realize_instances(nt) -> bool:
    """Splice GeometryNodeRealizeInstances (with Preserve Normals enabled) directly before GroupOutput."""
    out_node = next((n for n in nt.nodes if n.bl_idname == "NodeGroupOutput"), None)
    if out_node is None:
        return False
    geom_in = next((s for s in out_node.inputs if s.type == "GEOMETRY" and s.is_linked), None)
    if geom_in is None:
        return False
    lk = geom_in.links[0]
    if lk.from_node.bl_idname == "GeometryNodeRealizeInstances":
        pn_existing = lk.from_node.inputs.get("Preserve Normals")
        if pn_existing is not None and not pn_existing.is_linked:
            pn_existing.default_value = True
        return False
    from_sock = lk.from_socket
    nt.links.remove(lk)
    ri = nt.nodes.new("GeometryNodeRealizeInstances")
    ri.name = ri.label = "RealizeForGameExport"
    ri.location = (out_node.location.x - 220, out_node.location.y)
    pn = ri.inputs.get("Preserve Normals")
    if pn is not None:
        pn.default_value = True
    nt.links.new(from_sock, ri.inputs["Geometry"])
    nt.links.new(ri.outputs["Geometry"], geom_in)
    return True


def _realize_target_first(spec: dict, ob, existed_ng, values: dict) -> dict:
    """Realize a private copy of the rebuilt tree on the real target before the shared live tree changes."""
    kind = TREE[spec.get("tree", "geometry")]
    stage_ng = existed_ng.copy() if existed_ng is not None else bpy.data.node_groups.new(spec["name"], kind)
    stage_ng.name = "__gn_builder_commit__"
    stage_ng.use_fake_user = False
    mod = next(
        (m for m in ob.modifiers if m.type == "NODES" and existed_ng is not None and m.node_group == existed_ng),
        None,
    )
    created = mod is None
    mod_name = None if created else mod.name
    in_snap = _snapshot_modifier_inputs(mod, existed_ng) if mod is not None else {}
    out_snap = _snapshot_modifier_outputs(mod, existed_ng) if mod is not None else {}
    info: dict[str, object] = {}
    try:
        _sync_interface_in_place(stage_ng, spec)
        stage_ng.is_modifier = True
        _populate_nodes_and_links(stage_ng, spec, is_mat_shader=False, additive=False)
        before_counts = (len(stage_ng.nodes), len(stage_ng.links))
        inserted = _ensure_realize_instances(stage_ng)
        if created:
            mod = ob.modifiers.new(spec["name"], "NODES")
            mod_name = mod.name
        mod.node_group = stage_ng
        _restore_modifier_inputs(mod, stage_ng, in_snap)
        _set_modifier_inputs(mod, stage_ng, values)
        eval_ob = ob.evaluated_get(bpy.context.evaluated_depsgraph_get())
        me = eval_ob.to_mesh()
        try:
            info["evaluated"] = {"verts": len(me.vertices), "faces": len(me.polygons)} if me else None
        finally:
            eval_ob.to_mesh_clear()
        info["modifier"] = mod_name
        warns = [w.message for w in getattr(mod, "node_warnings", [])]
        if warns:
            info["node_warnings"] = warns[:10]
        if ob.type != "MESH":
            with bx.obj_ctx(ob):
                bpy.ops.object.convert(target="MESH")
            if ob.type != "MESH":
                raise RuntimeError(f"failed to convert {ob.name!r} to MESH during --realize")
        else:
            applied = bx.apply_modifiers(ob, [mod_name])
            if any(s.startswith("FAILED:") for s in applied):
                raise RuntimeError(f"failed to apply modifier {mod_name!r} onto {ob.name!r}: {applied}")
        if existed_ng is None:
            info["_built"] = (stage_ng, before_counts, inserted)
        return info
    except Exception:
        live = ob.modifiers.get(mod_name) if mod_name else None
        if live is not None:
            if created:
                ob.modifiers.remove(live)
            else:
                live.node_group = existed_ng
                _restore_modifier_inputs(live, existed_ng, in_snap)
                _restore_modifier_outputs(live, out_snap)
            bpy.context.view_layer.update()
        raise
    finally:
        if "_built" not in info and stage_ng.users == 0:
            bpy.data.node_groups.remove(stage_ng)


def apply_modifier(nt, ob_name: str, values: dict):
    """Attach GeometryNodeTree modifier and set inputs via Blender 5.2+/5.3 mod.properties.inputs."""
    if nt.bl_idname != "GeometryNodeTree":
        raise ValueError("--apply requires a GeometryNodeTree spec")
    if ob_name not in bpy.data.objects:
        raise KeyError(f"object {ob_name!r} not found")
    ob = bpy.data.objects[ob_name]
    mod = (
        next((m for m in ob.modifiers if m.type == "NODES" and m.node_group == nt), None)
        or ob.modifiers.new(nt.name, "NODES")
    )
    if mod.node_group != nt:
        mod.node_group = nt
    _set_modifier_inputs(mod, nt, values)
    return mod


def _parse_val(s: str):
    for caster in (int, float):
        try:
            return caster(s)
        except ValueError:
            pass
    if "," in s:
        return tuple(float(x.strip()) for x in s.split(","))
    low = s.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    return s


def _normalize_values(raw) -> dict:
    if not raw:
        return {}
    if isinstance(raw, dict):
        return dict(raw)
    parsed: dict[str, object] = {}
    for entry in raw:
        k, sep, v = entry.partition("=")
        if not sep:
            raise ValueError(f"expected KEY=VALUE for --set, got {entry!r}")
        parsed[k] = _parse_val(v)
    return parsed


def run(
    spec=None,
    apply_to=None,
    set_values=None,
    realize=False,
    describe_types=None,
    apply=None,
    set=None,  # noqa: A002
    describe: object = None,  # noqa: F811
):
    bx.object_mode()
    if apply_to is None and apply is not None:
        apply_to = apply
    if describe_types is None and describe is not None:
        describe_types = describe
    if isinstance(describe_types, str):
        describe_types = [describe_types]
    if describe_types:
        return {"ok": True, "nodes": globals()["describe"](describe_types)}
    if spec is None:
        raise ValueError("provide --spec (JSON file or dict) or --describe NODE_TYPE...")
    if isinstance(spec, str):
        with open(bpy.path.abspath(spec), encoding="utf-8") as fh:
            spec = json.load(fh)

    raw_vals = set_values if set_values is not None else set
    parsed_vals = _normalize_values(raw_vals) if apply_to else {}

    # Stage & validate ENTIRE spec + preserved per-instance inputs + evaluation + realization before mutating live data.
    _validate_staged(spec, apply_to=apply_to, parsed_values=parsed_vals, realize=bool(realize))

    kind = spec.get("tree", "geometry")
    is_mat_shader = kind == "shader" and bool(spec.get("material"))
    existed_ng = None if is_mat_shader else bpy.data.node_groups.get(spec["name"])
    target_ob = bpy.data.objects.get(apply_to) if apply_to else None
    realized_info = (
        _realize_target_first(spec, target_ob, existed_ng, parsed_vals)
        if target_ob is not None and realize
        else None
    )
    backup_ng = existed_ng.copy() if existed_ng is not None else None
    live_mod_snaps = (
        [
            (o, m.name, _snapshot_modifier_inputs(m, existed_ng), _snapshot_modifier_outputs(m, existed_ng))
            for o in bpy.data.objects
            for m in o.modifiers
            if m.type == "NODES" and m.node_group == existed_ng
        ]
        if existed_ng is not None
        else []
    )
    prev_target_mod_names = {m.name for m in target_ob.modifiers} if target_ob is not None else frozenset()
    nt = None

    try:
        built = realized_info.pop("_built", None) if realized_info is not None else None
        if built is None:
            nt = build(spec, _validated=True)
            counts = len(nt.nodes), len(nt.links)
        else:
            nt, counts, inserted = built
            nt.name = spec["name"]
        res: dict[str, object] = {
            "ok": True,
            "tree": nt.name,
            "tree_type": nt.bl_idname,
            "nodes": counts[0],
            "links": counts[1],
        }

        if realized_info is not None:
            res["realize_node_inserted"] = inserted if built is not None else _ensure_realize_instances(nt)
            res.update(realized_info)
            res["realized"] = True
            res["final_tris"] = bx.mesh_tris(target_ob, evaluated=False)
            res["final_verts"] = len(target_ob.data.vertices)
        elif apply_to:
            mod = apply_modifier(nt, apply_to, parsed_vals)
            ob = bpy.data.objects[apply_to]

            eval_ob = ob.evaluated_get(bpy.context.evaluated_depsgraph_get())
            me = eval_ob.to_mesh()
            try:
                res["evaluated"] = {"verts": len(me.vertices), "faces": len(me.polygons)} if me else None
            finally:
                eval_ob.to_mesh_clear()

            res["modifier"] = mod.name
            warns = [w.message for w in getattr(mod, "node_warnings", [])]
            if warns:
                res["node_warnings"] = warns[:10]

            if realize:
                if ob.type != "MESH":
                    with bx.obj_ctx(ob):
                        bpy.ops.object.convert(target="MESH")
                    if ob.type != "MESH":
                        raise RuntimeError(f"failed to convert {ob.name!r} to MESH during --realize")
                else:
                    applied = bx.apply_modifiers(ob, [mod.name])
                    if any(s.startswith("FAILED:") for s in applied):
                        raise RuntimeError(f"failed to apply modifier {mod.name!r} onto {ob.name!r}: {applied}")
                res["realized"] = True
                res["final_tris"] = bx.mesh_tris(ob, evaluated=False)
                res["final_verts"] = len(ob.data.vertices)
        return res
    except Exception:
        # Roll back any live node-group or modifier changes if commit/realize raises unexpectedly.
        if target_ob is not None:
            for m in list(target_ob.modifiers):
                if m.name not in prev_target_mod_names:
                    target_ob.modifiers.remove(m)
        if not is_mat_shader:
            if existed_ng is not None and backup_ng is not None:
                orig_name = existed_ng.name
                existed_ng.user_remap(backup_ng)
                bpy.data.node_groups.remove(existed_ng)
                backup_ng.name = orig_name
                for o, m_name, snap, out_snap in live_mod_snaps:
                    m = o.modifiers.get(m_name)
                    if m is not None:
                        _restore_modifier_inputs(m, backup_ng, snap)
                        _restore_modifier_outputs(m, out_snap)
                backup_ng = None
                bpy.context.view_layer.update()
            elif existed_ng is None and nt is not None and nt.users == 0:
                bpy.data.node_groups.remove(nt)
        raise
    finally:
        if backup_ng is not None:
            bpy.data.node_groups.remove(backup_ng)


if __name__ == "__main__":
    p = bx.parser(__doc__)
    p.add_argument("--spec", default=None, help="JSON node-tree specification path")
    p.add_argument("--apply", dest="apply_to", default=None, help="object name to attach Geometry Nodes modifier")
    p.add_argument("--set", dest="set_values", nargs="*", default=None, help="modifier inputs as Key=Value or Key=@attr")
    p.add_argument("--realize", action="store_true", help="realize instances and convert modifier result to static mesh")
    p.add_argument("--describe", dest="describe_types", nargs="*", default=None, help="inspect node sockets & properties")
    p.add_argument("--save", default=None, help="save modified .blend to this path")
    bx.cli(run, p)
