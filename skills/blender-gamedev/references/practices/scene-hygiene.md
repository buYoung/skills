# Keep coordinate systems and asset ownership explicit

Measure at least one known dimension. Blender units, the display unit scale and exporter conversion are different things: changing the display from metres to centimetres does not resize a mesh. Check the exported size in the consumer's coordinates. A grounded crate, a wall that snaps by its corner and a helmet that fits a socket need different origins.

**Before applying transforms**, distinguish object's local mesh coordinates, object transform, parent inverse, constraints and animated channels. A nonuniform object scale changes the apparent width of a Bevel or Solidify. Baking that scale into a static copy can help; doing it to shared mesh data changes every instance using it. A rotated, nonuniformly scaled parent may introduce shear. An animated scale cannot be “fixed” by applying the current frame to every frame.

For a mesh with relative shape keys, transforming only Basis puts every other shape in the wrong coordinate system. Transform the mesh and key coordinates together on a single-user copy. Negative determinants require a face winding and normal check. Test the same rest point, morph, socket pivot and child world transform before and after. A reset numeric scale of 1 is not the test.

```python
import bpy
from mathutils import Vector
ob = bpy.context.object
world = [ob.matrix_world @ Vector(corner) for corner in ob.bound_box]
print("origin:", tuple(ob.matrix_world.translation),
      "lowest box corner:", min(p.z for p in world),
      "reflected:", ob.matrix_world.to_3x3().determinant() < 0)
# For exact ground contact on a rotated/deforming mesh inspect its evaluated vertices instead.
```

Partition authoring sources (highs, cages, guides, control rigs, groom curves), actual render meshes, alternative parts, LODs and collision proxies. Hide-in-viewport, hide-for-render, excluded collections and exporter selection are different filters. Use unique meaningful names but don't use a name as evidence of ownership. For revisions preserve an existing asset in a working copy; inspect linked data, unpacked image paths and children before replacing or purging anything.

## Optional bundled automation

[scene_audit.py](../../scripts/scene_audit.py) inventories issues without a fix request. The scale fix refuses keyed or driven mesh rotation/scale; the orphan-purge and path fixes are **file-wide**, not limited to named meshes. Use a separate save destination. [Batch](batch-processing.md) handles disposable export scenes; [reimport](export-hints.md) tests what actually shipped.
