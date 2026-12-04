# Geometry Nodes for a static game asset

A Geometry Nodes graph computes geometry and fields on demand. A field such as Position is evaluated **where its consumer needs it**, on that consumer's element domain. An instance initially refers to a source and a transform; it is not a separate writable set of mesh vertices. Decide which controls should remain procedural in the Blender master and what the receiver must see: shared instances, one realized mesh, UVs, materials or a named attribute.

## Build a small graph before a production asset

- **Pipe along a path:** resample a curve closely enough at its tightest bend, supply a Curve Circle/profile to Curve to Mesh, set radius and caps, then shape smooth sides and hard cap transitions. Preserve a path coordinate and a circumference coordinate for UVs; a bare evaluated surface is not proof of usable unwrap. Inspect orientation and cross-section on an inflection and an end cap.
- **Repeat a module:** instance a module on points, control spacing in scene units, and vary a stable ID rather than a constantly renumbered point index when variation must persist. Keep instances for identical pieces if the delivery format preserves them. Realize **before** per-vertex operations that require actual mesh elements or when the deliverable must be a static mesh. Realizing a long fence can multiply memory and triangles.
- **Store a mask:** evaluate the source field on the intended domain, normalize its useful range, then Store Named Attribute before output. Use FACE/CORNER data when adjacent faces require different values. A point-domain coordinate cannot describe both sides of a UV seam without duplicated vertices. Look in the Spreadsheet on the evaluated component and domain; check the actual imported attribute and material binding.

**Native nodes.** On a disposable active mesh this makes a modifier with an explicit realization step. When the input already is a mesh, Realize Instances leaves its shape unchanged; feed instances upstream to see the difference.

```python
import bpy
ob = bpy.context.object
ng = bpy.data.node_groups.new("Static output", 'GeometryNodeTree')
ng.is_modifier = True
ng.interface.new_socket(name="Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
ng.interface.new_socket(name="Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')
src = ng.nodes.new('NodeGroupInput')
real = ng.nodes.new('GeometryNodeRealizeInstances')
out = ng.nodes.new('NodeGroupOutput')
ng.links.new(src.outputs["Geometry"], real.inputs["Geometry"])
ng.links.new(real.outputs["Geometry"], out.inputs["Geometry"])
mod = ob.modifiers.new("Static output", 'NODES')
mod.node_group = ng
```

**Diagnose a mismatch.** First check that the Group Output receives geometry rather than an empty branch. Toggle Realize Instances and compare the instance/mesh domains. For a missing mask, check name, data type, domain and the shader's read node. For backwards faces, inspect mirrored instances and corner normals on the converted result. For a setting that affects all users, a **group default** is not an **instance's modifier input**. Blender 5.2+ exposes input properties via the interface socket's identifier on `mod.properties.inputs`, not by guessing “Socket_2”. See the [5.2 API delta](../versions/5.2.md). Convert a copy and inspect evaluated triangles, normals, material indices and UV corners before discarding any graph.

## Optional bundled automation

[gn_builder.py](../../scripts/gn_builder.py) describes sockets or builds a geometry/shader graph from a spec. The Python call accepts a dict or a JSON **file path**, not an arbitrary inline JSON string passed as the filename. The tool’s `--apply` attaches a procedural modifier (unlike Blender’s native **Apply** command, which bakes it); `--realize` makes a static result and has additional restrictions on the target. Inspect socket identifiers after changing node data types. Simulation zones and compositing are not the purpose of this tool.

Discover the actual sockets without applying a modifier:

```bash
python3 scripts/run_in_blender.py scripts/gn_builder.py -- --describe GeometryNodeCurveToMesh GeometryNodeRealizeInstances
```
