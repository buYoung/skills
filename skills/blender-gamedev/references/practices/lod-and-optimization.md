# Reduce what the camera can no longer resolve

Choose LOD transitions by projected size and movement, not just a fixed distance in metres. Compare near and far variants from the same camera at the proposed switch point. The contour, material silhouette, pivot and part contacts usually matter longer than flat internal subdivisions. Preserve details seen edge-on; consider transferring normal detail to a texture instead of preserving interior geometry.

**Choose the reduction method.** Collapse decimation removes edges by geometric cost; it doesn't know which finger grasps the prop. Planar dissolve suits rigid flat panels if it respects UV seams, material boundaries and hard edges. Hand retopology is often preferable on a moving face or kit boundary. Simplification after subdivision may spend the entire budget approximating bevels rather than the main form. Count the evaluated result; a stack after decimation can add triangles back.

**Check interchangeability.** Switch one module while its neighbor stays at LOD0. If a seam opens, preserve boundary positions, normals and the local pivot. On skinned LODs, transfer deform weights and compare the same pose; preserving only rest positions does not preserve motion. A keyed expression must be reprojected onto the reduced topology if it should survive. Validate actual vertex delta at a nonzero weight and sample the clip on every required LOD. A matching key name is not enough. For normal transfer, bound projection distance to avoid copying the opposite wall of a thin part.

**Measure simple geometry without changing it:**

```python
import bpy
dg = bpy.context.evaluated_depsgraph_get()
for ob in bpy.context.selected_objects:
    if ob.type == 'MESH':
        eo = ob.evaluated_get(dg)
        me = eo.to_mesh()
        try:
            me.calc_loop_triangles()
            print(ob.name, len(me.loop_triangles), list(eo.matrix_world.translation))
        finally:
            eo.to_mesh_clear()
```

## Optional bundled automation

[make_lods.py](../../scripts/make_lods.py) defaults to ratios 0.5, 0.25 and 0.125 relative to the source; measure actual triangles rather than promising exact counts. Optional cleanup targets LOD copies unless source cleanup is explicitly requested. Pre-armature geometry and live post-armature modifiers are treated differently; index-/simulation-bound post-deform data cannot simply be copied onto a decimated mesh. Select the morphs to keep and verify them on reimport. [mesh_stats.py](../../scripts/mesh_stats.py) compares selected representations against an agreed [budget](asset-budgets.md). Engine LOD thresholds and switching remain integration tasks.
