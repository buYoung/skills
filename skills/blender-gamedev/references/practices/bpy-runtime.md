# Read and edit the right Blender data

A .blend stores data blocks. Objects place them in a scene; several objects can share the same mesh or material. Changing a shared mesh's vertices edits every user; moving one object's transform does not. Decide which unit is owned by the task and whether to make a single-user copy before changing it. For a conceptual question, explain this distinction without opening or modifying a scene.

**Base, edit or evaluated?** Object Mode mesh data is the editable cage. Edit Mode has a live BMesh: use `bmesh.from_edit_mesh(me)` and `bmesh.update_edit_mesh(me)` after changes; don't free the session-owned edit mesh. A separately created BMesh is yours to free. Geometry after modifiers, armatures and animation is available through the dependency graph. Temporary evaluated meshes are for reading; release them on the evaluated object that created them. World space is separate again. An apparent increase in vertex count could be subdivision, instances, triangulation or attribute seams; compare the same representation at the same time.

```python
import bpy
ob = bpy.context.object
dg = bpy.context.evaluated_depsgraph_get()
eo = ob.evaluated_get(dg)
me = eo.to_mesh()
try:
    me.calc_loop_triangles()
    print(ob.name, len(ob.data.polygons), len(me.loop_triangles))
finally:
    eo.to_mesh_clear()
```

**Operator vs. data API.** Creating a data block or assigning a property works without a 3D View. An operator may need an active editable object, selected objects, a mode, region or window. Check its poll and result; a context override cannot manufacture a live viewport or a GPU. Avoid resetting a live scene just to obtain predictable selection. Restore the previous mode, frame, action/slot, visibility and active object after temporary inspection. For rendering, baking or multi-file conversion, prefer a disposable background scene. Work on a copy before destructive edits.

**Version traps.** In 5.x use slotted Actions and channelbags instead of assuming a global action F-curve list. Read node types/socket identifiers rather than localized labels, especially for changing GN socket types. Use the image color space appropriate to the data and inspect import/export operator RNA when a tutorial option is missing. For edition-specific changes and working native patterns see the [4.x–5.3 index](../versions/index.md).

**Edit Mode example.** With an active mesh already in Edit Mode, select one vertex in the viewport. This reads the live selection rather than a stale copy in the Object Mode data block:

```python
import bpy, bmesh
ob = bpy.context.edit_object
bm = bmesh.from_edit_mesh(ob.data)
print([(v.index, len(v.link_edges)) for v in bm.verts if v.select])
# No update or free is needed for this read-only view.
```

**Inspect before saving a live edit.** The host launcher and a Blender-side script do not share a Python interpreter. To keep a cold direct import from caching the first module under the installed skill, set `sys.dont_write_bytecode = True` **before** importing from its scripts directory. This is a session-wide Python flag, not a Blender file preference. The supplied launcher takes care of it in the background child. If you want to save changes made by a Python function, choose a **new** `.blend` path and call Blender's save operation yourself after checking the result; a returned Python dictionary does not write a file.

## Optional bundled automation

There are 38 single-scene tools, one headless batch tool, one host launcher and one shared helper. In Blender/Python or live MCP, use the single-scene module's `run()` directly; unexpected keywords, **including `save`**, raise `TypeError`. It returns a result or raises; it doesn't implement the CLI scene-save step. Some operations explicitly write other files (textures, renders or exports). The shared [_bpyx.py](../../scripts/_bpyx.py) CLI pops the optional save path before dispatch, saves on execution success, then emits a marked result. For tools using its object resolver, omitted names select matching selected objects, then visible ones; an explicit empty list is empty. Not every tool uses this resolver.

[env_report.py](../../scripts/env_report.py) reports the local runtime; it is not an asset gate. Use the [CLI/Python walkthrough](../cli.md) for execution and the [script index](../workflows.md) to find a tool. Never run the [batch processor](batch-processing.md) in a live user scene.
