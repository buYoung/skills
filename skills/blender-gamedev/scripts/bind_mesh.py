"""Bind meshes to an armature with robust automatic weights, max-4 limit, and normalization (Blender 5.3+).

Methods:
  auto     bone heat; auto-falls back to manifold voxel proxy if >2% vertices remain unweighted
  proxy    voxel-remeshed manifold proxy receives heat weights, transferred back via DATA_TRANSFER
  envelope envelope-based skinning
  empty    create empty deform bone vertex groups only

Replaces ONLY actual deform-bone vertex groups (`bone.use_deform == True`), preserving all
non-bone AND non-deform-bone utility vertex groups (e.g. Hidden_* Mask, ClothMask, region/scalp/
outline masks). Recursively inspects all non-Armature modifiers (including nested Cloth, SoftBody,
Fluid, GeometryNodes interface bindings AND Named Attribute nodes that can reach the group
output across nested node groups, particle systems, and shape keys) on the target AND on every
other object sharing its mesh data, and refuses upfront (`ok: false`) if an active deform bone
collides with any utility vertex-group consumer. Named Attribute nodes count only if they feed an
output that is used: at the top level the modifier's Geometry output or an output bound to an
attribute name, in a nested group an output its caller uses. If an unrequested object sharing the mesh
data deforms through a different armature, the requested meshes get their own copy of the data
first (reported as `isolated_mesh_from`), so that object's skin keeps its weights; so does an
unrequested object deforming through the same armature at a placement no requested object has (one at
a requested placement keeps sharing). Requested objects sharing mesh data share a copy only if they sit
at the same armature-relative placement; otherwise each placement gets its own copy (one weight set
cannot fit both). Placements are read after a view-layer update. --method proxy
refuses mesh data that stays multi-user (Blender cannot apply the transfer modifier there);
--method auto skips its proxy fallback on it.

Usage:
  blender -b f.blend -P bind_mesh.py -- --armature GAME_RIG --meshes Body Head
      [--method auto|proxy|envelope|empty] [--limit 4] [--clean 0.01]
      [--rigid-islands [GROUP ...]] [--smooth-twist] [--symmetrize] [--mirror-tol 0.002] [--save out.blend]
  MCP: import bind_mesh; bind_mesh.run(armature="GAME_RIG", meshes=["Body"], limit=4, smooth_twist=True, symmetrize=True)
"""
from __future__ import annotations

import os
import re
import sys
from collections import deque

import bpy
from mathutils import Matrix, Vector
from mathutils.kdtree import KDTree

sys.dont_write_bytecode = True  # before the first local import on a raw Blender -P invocation
sys.path.insert(0, os.path.dirname(__file__))
import _bpyx as bx  # noqa: E402


def _rna_is_id_type(rna_struct) -> bool:
    cur = rna_struct
    while cur is not None:
        if getattr(cur, "identifier", "") == "ID":
            return True
        cur = getattr(cur, "base", None)
    return False


def _walk_vg_refs(struct, valid_vgs: set[str], seen: set[int], depth: int = 0) -> set[str]:
    """Recursively collect vertex-group string properties across modifier settings and sub-structs."""
    found: set[str] = set()
    if struct is None or depth > 5:
        return found
    ptr = struct.as_pointer() if hasattr(struct, "as_pointer") else id(struct)
    if ptr in seen:
        return found
    seen.add(ptr)

    rna = getattr(struct, "bl_rna", None)
    if rna is None:
        return found

    for prop in rna.properties:
        pid = prop.identifier
        if pid in ("rna_type", "name", "id_data"):
            continue
        if prop.type == "STRING":
            low = pid.lower()
            if "vertex_group" in low or "vgroup" in low or low.endswith("_group"):
                val = getattr(struct, pid, "")
                if isinstance(val, str) and val:
                    found.add(val)
        elif prop.type == "POINTER":
            ft = prop.fixed_type
            if ft is not None and _rna_is_id_type(ft):
                continue
            try:
                sub = getattr(struct, pid, None)
            except Exception:
                continue
            if sub is not None and hasattr(sub, "bl_rna"):
                found.update(_walk_vg_refs(sub, valid_vgs, seen, depth + 1))
        elif prop.type == "COLLECTION":
            ft = prop.fixed_type
            if ft is not None and _rna_is_id_type(ft):
                continue
            if pid in ("vertices", "edges", "polygons", "loops", "uv_layers", "attributes", "color_attributes"):
                continue
            try:
                coll = getattr(struct, pid, None)
            except Exception:
                continue
            if coll is not None and len(coll) <= 256:
                for item in coll:
                    if hasattr(item, "bl_rna"):
                        found.update(_walk_vg_refs(item, valid_vgs, seen, depth + 1))
    return found


NAMED_ATTR_NODE_TYPES = {
    "GeometryNodeInputNamedAttribute",
    "GeometryNodeStoreNamedAttribute",
    "GeometryNodeRemoveAttribute",
}


def _resolve_gn_string_socket(
    sock,
    mod_inputs,
    caller_stack: list[dict[str, object]],
    depth: int = 0,
) -> tuple[str | None, bool]:
    """Resolve a Geometry Nodes STRING input socket statically, returning (value, is_ambiguous)."""
    if sock is None or depth > 16:
        return None, True
    if not sock.is_linked:
        val = getattr(sock, "default_value", "")
        return (str(val) if isinstance(val, str) else None), False

    # If multiple links or non-string source, treat as ambiguous.
    lk = sock.links[0]
    src_node = lk.from_node
    src_sock = lk.from_socket
    if src_node is None:
        return None, True

    if src_node.bl_idname == "FunctionNodeInputString":
        return str(getattr(src_node, "string", "")), False

    if src_node.bl_idname == "NodeReroute":
        if src_node.inputs:
            return _resolve_gn_string_socket(src_node.inputs[0], mod_inputs, caller_stack, depth + 1)
        return None, True

    if src_node.bl_idname == "NodeGroupInput":
        ident = getattr(src_sock, "identifier", "")
        if caller_stack:
            parent_inputs = caller_stack[-1]
            parent_sock = parent_inputs.get(ident)
            if parent_sock is not None:
                return _resolve_gn_string_socket(parent_sock, mod_inputs, caller_stack[:-1], depth + 1)
        elif mod_inputs is not None and ident:
            prop = getattr(mod_inputs, ident, None)
            if prop is not None:
                if getattr(prop, "type", None) == "ATTRIBUTE":
                    return None, True
                val = getattr(prop, "value", None)
                if isinstance(val, str):
                    return val, False
        return None, True

    # Dynamic string expression (e.g., StringJoin, Switch, ValueToString): cannot resolve statically.
    return None, True


def _live_nodes(nt, used_outputs: set[str] | None = None) -> dict[int, set[str] | None]:
    """Map nodes that can influence the used group outputs to the output sockets they feed them through.

    Walks unmuted links upstream from the active Group Output (only its `used_outputs` sockets when
    given, else all) and pairs zone input/output nodes. Inside a reached node every input counts. A
    value of None means all outputs of that node count.
    """
    outputs = [n for n in nt.nodes if n.bl_idname == "NodeGroupOutput"]
    roots = [n for n in outputs if getattr(n, "is_active_output", False)] or outputs
    partners: dict[int, list] = {}
    for n in nt.nodes:
        paired = getattr(n, "paired_output", None)
        if paired is not None:
            partners.setdefault(n.as_pointer(), []).append(paired)
            partners.setdefault(paired.as_pointer(), []).append(n)
    links_into: dict[int, list] = {}
    for lk in nt.links:
        if getattr(lk, "is_muted", False):
            continue
        links_into.setdefault(lk.to_node.as_pointer(), []).append(lk)

    live: dict[int, set[str] | None] = {}
    stack: list = []

    def reach(node, socket_id: str | None) -> None:
        ptr = node.as_pointer()
        if ptr not in live:
            live[ptr] = None if socket_id is None else {socket_id}
            stack.append(node)
        elif live[ptr] is not None:
            if socket_id is None:
                live[ptr] = None
            else:
                live[ptr].add(socket_id)

    for root in roots:
        live[root.as_pointer()] = None
        for lk in links_into.get(root.as_pointer(), ()):
            if used_outputs is None or lk.to_socket.identifier in used_outputs:
                reach(lk.from_node, lk.from_socket.identifier)
    while stack:
        n = stack.pop()
        for lk in links_into.get(n.as_pointer(), ()):
            reach(lk.from_node, lk.from_socket.identifier)
        for partner in partners.get(n.as_pointer(), ()):
            reach(partner, None)
    return live


def _modifier_used_outputs(mod) -> set[str] | None:
    """Group outputs a Geometry Nodes modifier actually consumes: its first Geometry output, plus every
    other output the modifier binds to a non-empty attribute name. None means "all" (bindings unknown).
    """
    outs = getattr(getattr(mod, "properties", None), "outputs", None)
    if outs is None:
        return None
    used: set[str] = set()
    geometry_seen = False
    for item in mod.node_group.interface.items_tree:
        if item.item_type != "SOCKET" or item.in_out != "OUTPUT":
            continue
        if item.socket_type == "NodeSocketGeometry":
            if not geometry_seen:
                used.add(item.identifier)
                geometry_seen = True
            continue
        prop = getattr(outs, item.identifier, None)
        if prop is not None and getattr(prop, "attribute_name", ""):
            used.add(item.identifier)
    return used


def _scan_gn_tree_named_attrs(
    nt,
    mod_inputs,
    active_trees: set[int],
    caller_stack: list[dict[str, object]],
    used_outputs: set[str] | None = None,
) -> tuple[set[str], bool]:
    """Recursively scan a GeometryNodeTree (and nested groups) for Named Attribute vertex-group readers/writers.

    Only nodes that reach the used outputs count; a nested group is scanned from the outputs its caller uses.
    """
    found: set[str] = set()
    ambiguous = False
    if nt is None:
        return found, ambiguous
    ptr = nt.as_pointer()
    if ptr in active_trees:
        return found, ambiguous
    active_trees.add(ptr)
    live = _live_nodes(nt, used_outputs)
    try:
        for node in nt.nodes:
            # Disconnected draft nodes cannot read or write attributes for this modifier.
            if getattr(node, "mute", False) or node.as_pointer() not in live:
                continue
            if node.bl_idname in NAMED_ATTR_NODE_TYPES:
                name_sock = node.inputs.get("Name")
                if name_sock is not None:
                    val, is_amb = _resolve_gn_string_socket(name_sock, mod_inputs, caller_stack)
                    if is_amb:
                        ambiguous = True
                    elif val:
                        found.add(val)
            elif node.bl_idname == "GeometryNodeGroup" and getattr(node, "node_tree", None) is not None:
                sub_nt = node.node_tree
                in_items = [
                    it for it in sub_nt.interface.items_tree
                    if it.item_type == "SOCKET" and it.in_out == "INPUT"
                ]
                sub_map: dict[str, object] = {}
                for idx, it in enumerate(in_items):
                    if idx < len(node.inputs):
                        sub_map[it.identifier] = node.inputs[idx]
                sub_found, sub_amb = _scan_gn_tree_named_attrs(
                    sub_nt, mod_inputs, active_trees, caller_stack + [sub_map], live[node.as_pointer()]
                )
                found.update(sub_found)
                ambiguous = ambiguous or sub_amb
    finally:
        active_trees.discard(ptr)
    return found, ambiguous


def _referenced_utility_groups_ex(ob) -> tuple[set[str], bool]:
    """Collect ALL vertex groups consumed by non-Armature modifiers, GN Named Attributes, shape keys, or particles."""
    valid_vgs = {g.name for g in ob.vertex_groups}
    refs: set[str] = set()
    seen: set[int] = set()
    ambiguous = False

    for mod in ob.modifiers:
        if mod.type == "ARMATURE":
            continue
        refs.update(_walk_vg_refs(mod, valid_vgs, seen))
        if mod.type == "NODES" and getattr(mod, "node_group", None) is not None:
            props_in = getattr(mod.properties, "inputs", None) if hasattr(mod, "properties") else None
            props_out = getattr(mod.properties, "outputs", None) if hasattr(mod, "properties") else None
            if hasattr(mod, "properties"):
                for item in mod.node_group.interface.items_tree:
                    if item.item_type != "SOCKET":
                        continue
                    if item.in_out == "INPUT" and props_in is not None:
                        sock_prop = getattr(props_in, item.identifier, None)
                        if sock_prop is not None and getattr(sock_prop, "type", None) == "ATTRIBUTE":
                            aname = getattr(sock_prop, "attribute_name", "")
                            if aname and aname in valid_vgs:
                                refs.add(aname)
                    elif item.in_out == "OUTPUT" and props_out is not None:
                        sock_prop = getattr(props_out, item.identifier, None)
                        aname = getattr(sock_prop, "attribute_name", "") if sock_prop is not None else ""
                        if aname and aname in valid_vgs:
                            refs.add(aname)
            gn_names, gn_amb = _scan_gn_tree_named_attrs(
                mod.node_group, props_in, set(), [], _modifier_used_outputs(mod)
            )
            refs.update(gn_names)
            ambiguous = ambiguous or gn_amb

    if ob.data.shape_keys is not None:
        for kb in ob.data.shape_keys.key_blocks:
            if kb.vertex_group:
                refs.add(kb.vertex_group)

    for ps in getattr(ob, "particle_systems", ()):
        refs.update(_walk_vg_refs(ps, valid_vgs, seen))

    return refs, ambiguous


def _referenced_utility_groups(ob) -> set[str]:
    """Return explicit utility vertex-group names referenced on `ob` (modifiers, GN, shape keys, particles)."""
    refs, _ = _referenced_utility_groups_ex(ob)
    return refs


def shared_mesh_users(ob) -> list:
    """Other objects using the same mesh datablock (vertex groups live on that shared data)."""
    data = getattr(ob, "data", None)
    if data is None or data.users <= 1:
        return []
    return [o for o in bpy.data.objects if o is not ob and o.data == data]


def _skin_rigs(ob) -> set:
    """Armatures `ob` deforms through (Armature modifiers and an ARMATURE parent)."""
    rigs = {m.object for m in ob.modifiers if m.type == "ARMATURE" and m.object is not None}
    if ob.parent is not None and ob.parent_type == "ARMATURE":
        rigs.add(ob.parent)
    return rigs


def separately_bound_twins(ob, arm, requested) -> list:
    """Unrequested objects sharing `ob`'s mesh that deform through a different armature.

    Their skin reads the same deform weights, so a weight write for `arm` would reach them.
    """
    return [twin for twin in shared_mesh_users(ob) if twin not in requested and _skin_rigs(twin) - {arm}]


def _bind_transform_key(ob, arm) -> tuple:
    """Armature-relative placement of `ob` (rounded); bind weights for one mesh depend on it."""
    rel = arm.matrix_world.inverted_safe() @ ob.matrix_world
    return tuple(round(v, 5) for row in rel for v in row)


def plan_mesh_isolation(obs, arm, by_transform: bool = True) -> dict[str, dict[str, list[str]]]:
    """Plan which requested meshes need their own copy of shared mesh data before a deform-weight write.

    Requested objects sharing one mesh are grouped, by armature-relative placement when `by_transform`
    (a bind solution is only valid for one placement). Each group gets its own copy when an unrequested
    object sharing the data keeps a skin the write must not reach (it deforms through a different
    armature, or through `arm` at a placement none of the requested users has), or when the requested users
    fall into several groups; if no unrequested object uses the data, the first group keeps the original.
    An unrequested object on `arm` at a requested user's placement keeps sharing (one weight set fits both).
    Placements are read after a view-layer update, so transforms set just before the call count.
    Returns {object name: {"group": names sharing the new copy, "from": users no longer sharing it}}.
    """
    bpy.context.view_layer.update()
    requested = set(obs)
    by_data: dict = {}
    for ob in obs:
        by_data.setdefault(ob.data, []).append(ob)
    plan: dict[str, dict[str, list[str]]] = {}
    for data, users in by_data.items():
        groups: dict = {}
        for ob in users:
            groups.setdefault(_bind_transform_key(ob, arm) if by_transform else None, []).append(ob)
        other_skins = separately_bound_twins(users[0], arm, requested)
        placements = {_bind_transform_key(ob, arm) for ob in users}
        other_skins += [
            o for o in shared_mesh_users(users[0])
            if o not in requested and arm in _skin_rigs(o) and _bind_transform_key(o, arm) not in placements
        ]
        if not other_skins and len(groups) == 1:
            continue
        all_users = [o for o in bpy.data.objects if o.data == data]
        keep_first = not any(o not in requested for o in all_users)
        for idx, members in enumerate(groups.values()):
            if keep_first and idx == 0:
                continue
            names = sorted(o.name for o in members)
            moved_from = sorted(o.name for o in all_users if o not in members)
            for ob in members:
                plan[ob.name] = {"group": names, "from": moved_from}
    return plan


def apply_mesh_isolation(obs, plan: dict[str, dict[str, list[str]]]) -> None:
    """Give each planned group one fresh copy of its original mesh data (shared within the group)."""
    copies: dict[tuple[str, ...], object] = {}
    for ob in obs:
        entry = plan.get(ob.name)
        if entry is None:
            continue
        key = tuple(entry["group"])
        if key not in copies:
            copies[key] = ob.data.copy()
        ob.data = copies[key]


def _real_users(data) -> int:
    return data.users - int(bool(getattr(data, "use_fake_user", False)))


def find_deform_utility_conflicts(ob, arm) -> tuple[list[str], bool]:
    """Shared non-mutating conflict check: return (conflicting_group_names, has_ambiguous_gn_reader).

    Consumers on every object sharing `ob`'s mesh data count, because a weight write reaches them too.
    """
    deform = {b.name for b in arm.data.bones if b.use_deform}
    existing_vgs = {g.name for g in ob.vertex_groups}
    refs: set[str] = set()
    ambiguous = False
    for user in [ob, *shared_mesh_users(ob)]:
        user_refs, user_amb = _referenced_utility_groups_ex(user)
        refs |= user_refs
        ambiguous = ambiguous or user_amb
    direct = deform & refs
    amb_hits = (deform & existing_vgs) if ambiguous else set()
    return sorted(direct | amb_hits), bool(ambiguous and amb_hits)


def _snapshot_groups(ob, group_names: set[str]) -> dict[str, list[tuple[int, float]]]:
    snap: dict[str, list[tuple[int, float]]] = {}
    targets = {g.index: g.name for g in ob.vertex_groups if g.name in group_names}
    if not targets:
        return snap
    for name in targets.values():
        snap[name] = []
    for v in ob.data.vertices:
        for g in v.groups:
            nm = targets.get(g.group)
            if nm is not None:
                snap[nm].append((v.index, float(g.weight)))
    return snap


def _restore_groups(ob, snap: dict[str, list[tuple[int, float]]]) -> None:
    for name, entries in snap.items():
        vg = ob.vertex_groups.get(name) or ob.vertex_groups.new(name=name)
        all_verts = list(range(len(ob.data.vertices)))
        if all_verts:
            vg.remove(all_verts)
        for vi, w in entries:
            vg.add([vi], w, "REPLACE")


def unweighted_count(me_ob, arm) -> int:
    deform = {b.name for b in arm.data.bones if b.use_deform}
    gi = {g.index for g in me_ob.vertex_groups if g.name in deform}
    return sum(1 for v in me_ob.data.vertices if not any(g.group in gi and g.weight > 1e-4 for g in v.groups))


def _parent_bind(meshes, arm, kind: str):
    bx.select_only(list(meshes) + [arm], active=arm)
    return bpy.ops.object.parent_set(type=kind, keep_transform=True)


def _proxy_weights(ob, arm) -> None:
    """Compute bone-heat weights on a manifold voxel proxy and transfer ONLY deform-bone groups back."""
    deform_names = {b.name for b in arm.data.bones if b.use_deform}
    proxy_mesh = ob.data.copy()
    proxy = ob.copy()
    proxy.data = proxy_mesh
    proxy.modifiers.clear()
    proxy.vertex_groups.clear()
    proxy.parent = None
    proxy.matrix_world = ob.matrix_world.copy()
    bpy.context.scene.collection.objects.link(proxy)
    try:
        bpy.context.view_layer.update()
        proxy.data.remesh_voxel_size = max(max(ob.dimensions) / 150.0, 1e-4)
        with bx.obj_ctx(proxy):
            bpy.ops.object.voxel_remesh()
        _parent_bind([proxy], arm, "ARMATURE_AUTO")

        for vg in [g for g in proxy.vertex_groups if g.name not in deform_names]:
            proxy.vertex_groups.remove(vg)

        for vg in [g for g in ob.vertex_groups if g.name in deform_names]:
            ob.vertex_groups.remove(vg)

        dt = ob.modifiers.new("WeightTransfer", "DATA_TRANSFER")
        dt.object = proxy
        dt.use_vert_data = True
        dt.data_types_verts = {"VGROUP_WEIGHTS"}
        dt.vert_mapping = "POLYINTERP_NEAREST"
        dt.layers_vgroup_select_src = "ALL"
        dt.layers_vgroup_select_dst = "NAME"
        with bx.obj_ctx(ob):
            bpy.ops.object.datalayout_transfer(modifier=dt.name)
            bpy.ops.object.modifier_move_to_index(modifier=dt.name, index=0)
            bpy.ops.object.modifier_apply(modifier=dt.name)
    finally:
        bpy.data.objects.remove(proxy, do_unlink=True)
        if proxy_mesh.users == 0:
            bpy.data.meshes.remove(proxy_mesh)


def _world_height(obs) -> float:
    zs = [(ob.matrix_world @ Vector(c)).z for ob in obs for c in ob.bound_box]
    return (max(zs) - min(zs)) if zs else 0.0


def _heat_scale(obs) -> float:
    """Scale factor bringing rig/meshes to ~1.8 m for reliable bone-heat weighting."""
    h = _world_height(obs)
    if h <= 1e-9 or 0.5 <= h <= 20.0:
        return 1.0
    return 1.8 / h


def _point_segment_dist_sq(pt: Vector, a: Vector, b: Vector) -> float:
    ab = b - a
    len_sq = ab.length_squared
    if len_sq <= 1e-12:
        return (pt - a).length_squared
    t = max(0.0, min(1.0, (pt - a).dot(ab) / len_sq))
    return (pt - (a + ab * t)).length_squared


def _connected_components(me, allowed_verts: set[int] | None = None) -> list[list[int]]:
    nverts = len(me.vertices)
    pool = set(range(nverts)) if allowed_verts is None else (set(allowed_verts) & set(range(nverts)))
    if not pool:
        return []
    adj: dict[int, list[int]] = {vi: [] for vi in pool}
    for ed in me.edges:
        u, v = ed.vertices[0], ed.vertices[1]
        if u in pool and v in pool:
            adj[u].append(v)
            adj[v].append(u)
    visited: set[int] = set()
    comps: list[list[int]] = []
    for start in sorted(pool):
        if start in visited:
            continue
        comp: list[int] = []
        q = deque([start])
        visited.add(start)
        while q:
            cur = q.popleft()
            comp.append(cur)
            for nb in adj[cur]:
                if nb not in visited:
                    visited.add(nb)
                    q.append(nb)
        comps.append(comp)
    return comps


def _assign_rigid_islands(
    ob,
    arm,
    deform_names: set[str],
    group_filter: list[str] | None = None,
) -> int:
    """Assign each disconnected mesh island (or island within `group_filter`) 100% to its dominant/nearest deform bone."""
    me = ob.data
    if len(me.vertices) == 0:
        return 0

    if group_filter is None:
        components = _connected_components(me, None)
    else:
        components = []
        for gname in group_filter:
            vg_sel = ob.vertex_groups.get(gname)
            if vg_sel is None:
                continue
            gi_sel = vg_sel.index
            vset = {
                v.index
                for v in me.vertices
                if any(g.group == gi_sel and g.weight > 0.1 for g in v.groups)
            }
            components.extend(_connected_components(me, vset))

    if not components:
        return 0

    deform_bones = [b for b in arm.data.bones if b.name in deform_names]
    arm_mw = arm.matrix_world
    bone_segs = [(b.name, arm_mw @ b.head_local, arm_mw @ b.tail_local) for b in deform_bones]
    deform_idx_to_name = {g.index: g.name for g in ob.vertex_groups if g.name in deform_names}
    ob_mw = ob.matrix_world

    for comp in components:
        totals: dict[str, float] = {}
        for vi in comp:
            for g in me.vertices[vi].groups:
                bname = deform_idx_to_name.get(g.group)
                if bname is not None and g.weight > 1e-5:
                    totals[bname] = totals.get(bname, 0.0) + float(g.weight)
        if totals:
            best_bone = max(totals.items(), key=lambda kv: (round(kv[1], 6), kv[0]))[0]
        else:
            centroid = sum((ob_mw @ me.vertices[vi].co for vi in comp), Vector()) / float(len(comp))
            best_bone = min(
                bone_segs,
                key=lambda item: (_point_segment_dist_sq(centroid, item[1], item[2]), item[0]),
            )[0]

        for vg in ob.vertex_groups:
            if vg.name in deform_names and vg.name != best_bone:
                vg.remove(comp)
        dst_vg = ob.vertex_groups.get(best_bone) or ob.vertex_groups.new(name=best_bone)
        dst_vg.add(comp, 1.0, "REPLACE")
        deform_idx_to_name[dst_vg.index] = best_bone

    return len(components)


def _cleanup_deform_python(ob, deform_names: set[str], limit: int, clean: float) -> None:
    """Pure data-API deform-only prune, cap, and normalize (preserves non-deform groups untouched)."""
    vg_by_idx = {g.index: g for g in ob.vertex_groups if g.name in deform_names}
    if not vg_by_idx:
        return
    for v in ob.data.vertices:
        pairs = [(g.group, float(g.weight)) for g in v.groups if g.group in vg_by_idx]
        if not pairs or (len(pairs) == 1 and pairs[0][1] == 1.0):
            continue
        kept = [(gi, w) for gi, w in pairs if w >= clean]
        if not kept:
            kept = [max(pairs, key=lambda item: item[1])]
        kept.sort(key=lambda item: item[1], reverse=True)
        kept = kept[:max(1, limit)]
        kept_ids = {gi for gi, _ in kept}
        for gi, _ in pairs:
            if gi not in kept_ids:
                vg_by_idx[gi].remove([v.index])
        total = sum(w for _, w in kept)
        if total > 1e-8:
            for gi, w in kept:
                vg_by_idx[gi].add([v.index], w / total, "REPLACE")


def _smooth_twist_gradients(ob, arm, deform_names: set[str]) -> int:
    """Redistribute combined weight smoothly along collinear `(seg_bone, .001/twist_bone)` deform pairs."""
    twist_re = re.compile(r"(\.00\d$|twist)", re.I)
    pairs: list[tuple[str, str, Vector, Vector]] = []
    arm_mw = arm.matrix_world
    for b in arm.data.bones:
        if b.name not in deform_names or twist_re.search(b.name):
            continue
        seg_dir = b.tail_local - b.head_local
        if seg_dir.length <= 1e-6:
            continue
        seg_u = seg_dir.normalized()
        for ch in b.children:
            if ch.name not in deform_names or not twist_re.search(ch.name):
                continue
            ch_dir = ch.tail_local - ch.head_local
            if ch_dir.length > 1e-6 and seg_u.dot(ch_dir.normalized()) > 0.85:
                pairs.append((b.name, ch.name, arm_mw @ b.head_local, arm_mw @ ch.tail_local))
                break

    if not pairs:
        return 0
    me = ob.data
    ob_mw = ob.matrix_world
    refined = 0
    for seg_name, tw_name, p0_w, p1_w in pairs:
        vg_seg = ob.vertex_groups.get(seg_name)
        vg_tw = ob.vertex_groups.get(tw_name)
        if vg_seg is None and vg_tw is None:
            continue
        vg_seg = vg_seg or ob.vertex_groups.new(name=seg_name)
        vg_tw = vg_tw or ob.vertex_groups.new(name=tw_name)
        gi_s, gi_t = vg_seg.index, vg_tw.index
        axis_v = p1_w - p0_w
        len_sq = axis_v.length_squared
        if len_sq <= 1e-10:
            continue
        touched = False
        for v in me.vertices:
            ws = wt = 0.0
            for g in v.groups:
                if g.group == gi_s:
                    ws = float(g.weight)
                elif g.group == gi_t:
                    wt = float(g.weight)
            w_sum = ws + wt
            if w_sum <= 1e-4:
                continue
            t = max(0.0, min(1.0, ((ob_mw @ v.co) - p0_w).dot(axis_v) / len_sq))
            # Smooth linear twist ramp from 95/5 at proximal joint to 5/95 at distal joint:
            tw_frac = 0.05 + 0.90 * t
            vg_seg.add([v.index], w_sum * (1.0 - tw_frac), "REPLACE")
            vg_tw.add([v.index], w_sum * tw_frac, "REPLACE")
            touched = True
        if touched:
            refined += 1
    return refined


def _flip_deform_side(name: str) -> str | None:
    for a, b in ((".L", ".R"), (".R", ".L"), ("_L", "_R"), ("_R", "_L"), ("Left", "Right"), ("Right", "Left")):
        if name.endswith(a):
            return name[: -len(a)] + b
        if a + "." in name:
            return name.replace(a + ".", b + ".", 1)
    return None


def _symmetrize_deform_weights(ob, deform_names: set[str], tol: float = 0.002) -> int:
    """Mirror +X deform-bone weights onto -X counterparts via KDTree so bilateral skinning is exact."""
    me = ob.data
    nverts = len(me.vertices)
    if nverts == 0:
        return 0
    kd = KDTree(nverts)
    for v in me.vertices:
        kd.insert(v.co, v.index)
    kd.balance()

    deform_vgs = {g.index: g.name for g in ob.vertex_groups if g.name in deform_names}
    for bname in deform_names:
        opp = _flip_deform_side(bname)
        if opp and opp in deform_names and opp not in ob.vertex_groups and bname in ob.vertex_groups:
            vg_new = ob.vertex_groups.new(name=opp)
            deform_vgs[vg_new.index] = opp
    vg_by_name = {g.name: g for g in ob.vertex_groups if g.name in deform_names}

    src_weights: dict[int, dict[str, float]] = {}
    for v in me.vertices:
        if v.co.x >= -1e-6:
            src_weights[v.index] = {
                deform_vgs[g.group]: float(g.weight)
                for g in v.groups
                if g.group in deform_vgs and g.weight > 1e-6
            }

    mirrored = 0
    eff_tol = max(float(tol), 1e-6)
    for v in me.vertices:
        if v.co.x >= -1e-6:
            if abs(v.co.x) <= 1e-5:
                # Enforce balanced L/R weights strictly on X=0 midline vertices.
                wmap = dict(src_weights.get(v.index, {}))
                changed_mid = False
                for bname, wval in list(wmap.items()):
                    opp = _flip_deform_side(bname)
                    if opp and opp in vg_by_name:
                        avg = 0.5 * (wval + wmap.get(opp, 0.0))
                        wmap[bname] = avg
                        wmap[opp] = avg
                        changed_mid = True
                if changed_mid:
                    for vg in vg_by_name.values():
                        vg.remove([v.index])
                    for bname, wval in wmap.items():
                        if wval > 1e-6:
                            vg_by_name[bname].add([v.index], wval, "REPLACE")
            continue
        _, src_idx, dist = kd.find(Vector((-v.co.x, v.co.y, v.co.z)))
        if src_idx is None or dist > eff_tol or src_idx not in src_weights:
            continue
        for vg in vg_by_name.values():
            vg.remove([v.index])
        for bname, wval in src_weights[src_idx].items():
            opp = _flip_deform_side(bname)
            dst_name = opp if (opp and opp in vg_by_name) else bname
            if dst_name in vg_by_name and wval > 1e-6:
                vg_by_name[dst_name].add([v.index], wval, "REPLACE")
        mirrored += 1
    return mirrored


def cleanup(ob, limit: int = 4, clean: float = 0.01, armature=None) -> None:
    """Prune tiny weights, cap deform influences to `limit`, and normalize deform groups ONLY."""
    if not ob.vertex_groups:
        return
    arm = armature or next(
        (m.object for m in ob.modifiers if m.type == "ARMATURE" and m.object is not None and m.object.type == "ARMATURE"),
        None,
    )
    if arm is not None:
        deform_names = {b.name for b in arm.data.bones if b.use_deform}
        _cleanup_deform_python(ob, deform_names, limit=limit, clean=clean)
    else:
        with bx.obj_ctx(ob):
            bpy.ops.object.vertex_group_clean(group_select_mode="ALL", limit=clean, keep_single=True)
            bpy.ops.object.vertex_group_limit_total(group_select_mode="ALL", limit=limit)
            bpy.ops.object.vertex_group_normalize_all(group_select_mode="ALL", lock_active=False)


METHODS = ("auto", "proxy", "envelope", "empty")


def run(
    armature: str | None = None,
    meshes=None,
    method: str = "auto",
    limit: int = 4,
    clean: float = 0.01,
    rigid_islands=False,
    smooth_twist: bool = False,
    symmetrize: bool = False,
    mirror_tol: float = 0.002,
) -> dict:
    if method not in METHODS:
        raise ValueError(f"unknown bind method {method!r}; choose from {METHODS}")
    bx.object_mode()
    if not armature:
        raise ValueError("--armature is required")
    arm = bpy.data.objects[armature]
    if arm.type != "ARMATURE":
        raise ValueError(f"{armature!r} is not an ARMATURE")
    deform = {b.name for b in arm.data.bones if b.use_deform}
    if not deform:
        raise ValueError(f"{armature!r} has no deform bones")

    mesh_names = [meshes] if isinstance(meshes, str) else meshes
    obs = bx.objects(mesh_names)
    if not obs:
        raise ValueError("no target meshes found")

    use_rigid = False
    rigid_group_names: list[str] | None = None
    if rigid_islands is True or (isinstance(rigid_islands, list) and len(rigid_islands) == 0):
        use_rigid = True
        rigid_group_names = None
    elif isinstance(rigid_islands, str) and rigid_islands:
        use_rigid = True
        rigid_group_names = [rigid_islands]
    elif isinstance(rigid_islands, (list, tuple)) and len(rigid_islands) > 0:
        use_rigid = True
        rigid_group_names = [str(x) for x in rigid_islands]

    if use_rigid and rigid_group_names:
        missing_rg = [
            g for g in rigid_group_names if not any(g in ob.vertex_groups for ob in obs)
        ]
        if missing_rg:
            raise ValueError(f"--rigid-islands vertex group(s) not found on target meshes: {missing_rg}")

    # Preflight: refuse upfront if ANY active deform bone collides with ANY modifier/GN Named Attribute/Cloth/shape-key consumer.
    isolate = plan_mesh_isolation(obs, arm, by_transform=True)
    for ob in obs:
        conflicts, has_amb = find_deform_utility_conflicts(ob, arm)
        if conflicts:
            amb_note = " (or ambiguous dynamic GeometryNodes Named Attribute reader)" if has_amb else ""
            twins = sorted(o.name for o in shared_mesh_users(ob))
            twin_note = f" on this mesh or object(s) sharing its mesh data {twins}" if twins else ""
            return {
                "ok": False,
                "error": (
                    f"{ob.name!r}: active deform bone(s) {conflicts} collide with utility vertex group consumer(s){twin_note} "
                    f"(modifier, Cloth/SoftBody settings, GeometryNodes attribute/Named Attribute{amb_note}, or shape key); "
                    "rename the bone or utility group before binding"
                ),
            }
        # After isolation a mesh is shared only within its group; objects moving to a copy leave the original.
        moving = sum(1 for o in obs if o.data == ob.data and o.name in isolate)
        users_after = len(isolate[ob.name]["group"]) if ob.name in isolate else _real_users(ob.data) - moving
        if method == "proxy" and users_after > 1:
            return {
                "ok": False,
                "error": (
                    f"{ob.name!r}: --method proxy applies a Data Transfer modifier, which Blender refuses on "
                    f"multi-user mesh data ({users_after} users); make the mesh single-user or use "
                    "--method auto/envelope"
                ),
            }

    # Split shared data before any weight write: an unrequested twin skinned to another armature keeps its
    # weights, and requested users at different bind placements each get their own solution.
    apply_mesh_isolation(obs, isolate)

    saved_non_deform = {
        ob.name: _snapshot_groups(ob, {g.name for g in ob.vertex_groups if g.name not in deform})
        for ob in obs
    }

    for ob in obs:
        for mod in [m for m in ob.modifiers if m.type == "ARMATURE"]:
            ob.modifiers.remove(mod)

    orig_height = _world_height(obs)
    k = _heat_scale(obs) if method in ("auto", "proxy") else 1.0
    arm_mw = arm.matrix_world.copy()
    orig_mws = {ob: ob.matrix_world.copy() for ob in obs}
    orig_parents = {
        ob: (ob.parent, ob.parent_type, ob.parent_bone, ob.matrix_parent_inverse.copy())
        for ob in obs
    }
    if k != 1.0:
        scale_mat = Matrix.Scale(k, 4)
        arm.matrix_world = scale_mat @ arm_mw
        bpy.context.view_layer.update()
        for ob, mw in orig_mws.items():
            ob.matrix_world = scale_mat @ mw
        bpy.context.view_layer.update()

    proxy_used: dict[str, str] = {}
    fallback_skipped_map: dict[str, bool] = {}
    try:
        if method in ("auto", "envelope", "empty"):
            kind = {"auto": "ARMATURE_AUTO", "envelope": "ARMATURE_ENVELOPE", "empty": "ARMATURE_NAME"}[method]
            _parent_bind(obs, arm, kind)

        for ob in obs:
            used = method
            nverts = len(ob.data.vertices)
            needs_fallback = method == "auto" and nverts > 0 and unweighted_count(ob, arm) > 0.02 * nverts
            fallback_skipped = needs_fallback and _real_users(ob.data) > 1
            if method == "proxy" or (needs_fallback and not fallback_skipped):
                used = "proxy"
                _proxy_weights(ob, arm)
                if not any(m.type == "ARMATURE" for m in ob.modifiers):
                    _parent_bind([ob], arm, "ARMATURE_NAME")
            proxy_used[ob.name] = used
            fallback_skipped_map[ob.name] = fallback_skipped
    finally:
        if k != 1.0:
            arm.matrix_world = arm_mw
            bpy.context.view_layer.update()
            arm_inv = arm_mw.inverted_safe()
            for ob, mw in orig_mws.items():
                if ob.parent == arm:
                    ob.matrix_parent_inverse = arm_inv.copy()
                    ob.matrix_world = mw
                else:
                    p_ob, p_type, p_bone, p_inv = orig_parents[ob]
                    ob.parent = p_ob
                    ob.parent_type = p_type
                    if p_bone:
                        ob.parent_bone = p_bone
                    ob.matrix_parent_inverse = p_inv
                    ob.matrix_world = mw
            bpy.context.view_layer.update()

    report: dict[str, dict[str, object]] = {}
    for ob in obs:
        if saved_non_deform[ob.name]:
            _restore_groups(ob, saved_non_deform[ob.name])

        rigid_count = 0
        if use_rigid:
            rigid_count = _assign_rigid_islands(ob, arm, deform, group_filter=rigid_group_names)

        twist_pairs = 0
        if smooth_twist and not use_rigid and method != "empty":
            twist_pairs = _smooth_twist_gradients(ob, arm, deform)

        mirrored_verts = 0
        if symmetrize and (method != "empty" or use_rigid):
            mirrored_verts = _symmetrize_deform_weights(ob, deform, tol=float(mirror_tol))

        if method != "empty" or use_rigid:
            cleanup(ob, limit=limit, clean=clean, armature=arm)

        gi = {g.index for g in ob.vertex_groups if g.name in deform}
        max_inf = 0
        unnorm = 0
        for v in ob.data.vertices:
            ws = [g.weight for g in v.groups if g.group in gi and g.weight > 1e-4]
            if ws:
                max_inf = max(max_inf, len(ws))
                if abs(sum(ws) - 1.0) > 0.01:
                    unnorm += 1
        preserved = sorted(g.name for g in ob.vertex_groups if g.name not in deform)
        report[ob.name] = {
            "method": proxy_used.get(ob.name, method),
            "groups": len(ob.vertex_groups),
            "deform_groups": len(gi),
            "preserved_non_deform_groups": preserved,
            "unweighted_verts": unweighted_count(ob, arm),
            "max_influences": max_inf,
            "not_normalized": unnorm,
        }
        if use_rigid:
            report[ob.name]["rigid_islands"] = rigid_count
        if smooth_twist:
            report[ob.name]["smoothed_twist_pairs"] = twist_pairs
        if symmetrize:
            report[ob.name]["symmetrized_verts"] = mirrored_verts
        if fallback_skipped_map.get(ob.name):
            report[ob.name]["proxy_fallback_skipped"] = "multi-user mesh data"
        if ob.name in isolate:
            report[ob.name]["isolated_mesh_from"] = isolate[ob.name]["from"]

    bx.select_only([arm])
    out: dict[str, object] = {"ok": True, "armature": arm.name, "limit": limit, "meshes": report}
    if k != 1.0:
        out["note"] = f"bound at {k:g}x world scale (meshes are {orig_height:.3g} m tall; bone heat expects ~1.8 m)"
    return out


if __name__ == "__main__":
    p = bx.parser(__doc__)
    p.add_argument("--armature", required=True)
    p.add_argument("--meshes", nargs="*", default=None)
    p.add_argument("--method", default="auto", choices=METHODS)
    p.add_argument("--limit", type=int, default=4)
    p.add_argument("--clean", type=float, default=0.01)
    p.add_argument(
        "--rigid-islands",
        nargs="*",
        default=False,
        help="assign disconnected mesh islands (or named vertex groups) 100%% weight to their dominant/nearest deform bone",
    )
    p.add_argument("--smooth-twist", action="store_true", help="redistribute longitudinal weights smoothly across .001/twist bone pairs")
    p.add_argument("--symmetrize", action="store_true", help="mirror +X (.L) deform weights onto -X (.R) via KDTree")
    p.add_argument("--mirror-tol", type=float, default=0.002, help="KDTree lookup tolerance in meters for --symmetrize (default: 0.002)")
    p.add_argument("--save", default=None)
    bx.cli(run, p)
