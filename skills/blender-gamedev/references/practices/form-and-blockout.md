# From a gameplay silhouette to an editable cage

Choose the view in which the player has to recognize or use the object. At that distance, separate its main masses and test their proportions before adding edge loops. Match the camera projection before correcting a supposed length error. An opening is worth modeling if background should show through it; a shallow recess seen only in a highlight might need a bevel or normal bake instead. Neither asymmetry nor any fixed percentage of detail is required.

## Choose an Edit Mode operation by what must stay fixed

| Need | Operation and mechanism | How to tell it went wrong |
|---|---|---|
| Move a broad mass without making a dent | **Proportional Editing** weights nearby vertices by distance from the selection and a falloff curve. Change the radius *during* the transform. Connected Only follows mesh connectivity; Projected from View measures projected distance. | Orbit: the far cheek or a separate strap may have moved. Reduce the radius, isolate the island or use Connected Only. This changes positions, not mesh density. |
| Insert a cut with a designed outline | **Knife** traces across face interiors through clicked points. Use snapping and choose whether to cut through occluded faces. **Bisect** intersects the selection with one plane; choose which side, if any, to clear. Fill closes a planar cut, not a ready-made quad patch. | Look from the back for unintended cuts. A diagonal ending mid-panel or an almost coincident cut can leave slivers which later clamp a bevel. |
| Place a crease without disturbing the adjacent shape too much | **Edge Slide** moves an edge chain along its neighboring rails; **Vertex Slide** moves one vertex along a chosen incident edge. Neither guarantees constant world distance or preservation of curvature. | Compare the silhouette before/after. At a fork choose the rail explicitly; do not flatten a curved shoulder by sliding along a long chord. |
| Add a ring or flanking support | **Loop Cut and Slide** follows opposite edges through a strip of quads; it stops at a triangle, boundary or ambiguous pole. **Offset Edge Slide** adds parallel loops alongside a selected loop and slides them; it is not a bevel with a rounded profile. | If the preview takes a detour, inspect connectivity rather than increasing the cut count. Set spacing on both sides of a SubD corner and check the evaluated result. |
| Close a cap vs. connect two sections | **Grid Fill** constructs a quad grid across a compatible boundary. On an even perimeter adjust *Span* and *Offset* to place its corners. **Bridge Edge Loops** connects corresponding vertices on two boundaries; align their start and twist before adding intermediate cuts. | A cap can be all quads and still have poor curvature. A twisted bridge often indicates mismatched start vertices, direction or counts. Dissolve or resample in low-curvature regions, not at a sharp profile corner. |

**Try it in Edit Mode.** On a working copy of a four-sided tube, make a Loop Cut (`Ctrl-R` in the default keymap), then cancel only the slide to leave the cut centered. Slide it toward one rim and toggle subdivision: a narrow ring tightens that rim, it does not sharpen the other end. For a through-opening, inset two opposing faces, delete *faces* to leave two rims, select both loops and use Bridge Edge Loops. For a closed end instead, select its single rim and try Grid Fill. Inspect the inside with Face Orientation; two intact caps behind a successful-looking bridge leave internal faces.

**Native BMesh example.** Bisect a disposable cube in mesh-local coordinates; the remaining open rim is intentional for use with Mirror. No viewport context or skill module is needed.

```python
import bmesh
bm = bmesh.new()
try:
    bmesh.ops.create_cube(bm, size=1)
    cut = bmesh.ops.bisect_plane(
        bm, geom=[*bm.verts, *bm.edges, *bm.faces], dist=1e-6,
        plane_co=(0, 0, 0), plane_no=(1, 0, 0), clear_inner=True)
    print("rim edges:", sum(e.is_boundary for e in bm.edges))
finally:
    bm.free()
```

### When the first edit changes the wrong surface

- **Extrude Region vs Individual Faces.** A region extrusion keeps shared edges inside the selected patch; individual extrusions create separate side walls. Move the new region along a constrained axis or along normals (Shrink/Fatten) when a tilted surface must stay offset locally. Canceling only the move after Extrude can leave new vertices on top of the old ones. Undo the extrusion rather than assuming an unchanged silhouette means unchanged topology. For an adjacent flush extrusion, Extrude Manifold can dissolve intervening coplanar geometry; inspect the inside before using it on a hollow piece.
- **Inset Region vs Individual.** A region inset on the front of a panel leaves one border to extrude inward. Individual inset on a grid produces a separate cell in *every* face. Toggle Boundary when the inset reaches an open edge, and inspect concave corners where a wide inset can cross itself. Select only the inner ring before sliding a recess deeper. On a bent shell, conform the cutter/cage to the host instead of assuming that an Edit Mode transform in view space is normal to every face.
- **Proportional Editing at a contact.** Compare Smooth with Sharp falloff using the same radius and move. A wide Smooth move can preserve the cheek plane while moving the *far lip*; Connected Only helps across islands, not across a single connected mouth. Hide or mask the protected area, scale the influence radius to the feature, and orbit. For silhouette-only corrections, Projected from View deliberately ignores depth separation; it is usually the wrong choice when a back strap must stay still.
- **Cut vs dissolve.** Use Knife to route a local diagonal between existing corners; use Bisect when the entire section must lie on one plane. Neither creates an offset support loop. Limited Dissolve can remove redundant edges on a rigid planar plate but can also erase UV/material/sharp delimiters or deforming joints if allowed across them. Check what was removed at the bend and re-triangulate the evaluated copy before baking. Subdivide a selected *run* to give Simple Deform enough stations rather than subdividing every mounting face.

## Choose a construction that leaves the right controls

- **Lathe:** sketch a radial profile, spin it about a known axis, weld the angular seam and cap the poles. More profile points describe the shoulder of a vessel; more angular steps smooth its silhouette. They solve different problems.
- **Sweep:** use for constant or smoothly varying sections along a path. A Bézier spline interpolates its control points; aligned/automatic handles give smooth tangents, vector handles give corners. Tilt rotates the section about the tangent. A NURBS spline generally approximates its weighted control polygon; order and endpoint settings change how it approaches the ends. Do not place an intermediate control point on a required contact and assume the curve passes through it.
- **Profile bevel and taper:** set a Curve's bevel depth for a round section, or supply a separate 2D bevel object for a molding. Check the profile's local axes and applied scale on a straight test span first. Point radius or a taper curve varies section size; taper varies along the path, not in world height. A profile wider than a tight bend may self-intersect. Reduce the radius, ease the bend, or construct that corner explicitly.
- **Loft:** a bevel profile is one repeated shape; it does not by itself loft a square end into a round one. Build matching section rings, retain landmark corners while resampling, align winding and starting indices, then bridge successive rings. Inspect longitudinal rails for a spiral and oblique faces in the bend. Use multiple stations or parallel-transport frames where a naive path normal flips at an inflection.
- **Branching forms:** Skin on an edge graph gives a connected envelope with per-vertex radii. Mark a root for each component; check branch junctions at low resolution before subdivision. For a cable that hangs between supports use a sagging free curve; for a cable attached to a rail project to the host and check clearance instead.

**A native two-station loft.** This makes an open eight-sided section between two rings. Both rings start at +X and have the same winding; shift only the index on the upper ring by one and inspect the resulting twist. This correspondence, not just equal counts, is what matters when bridging a real profile.

```python
import bpy, math
n = 8
verts = [(rx*math.cos(i*math.tau/n), ry*math.sin(i*math.tau/n), z)
         for rx, ry, z in [(0.22, 0.10, 0.0), (0.12, 0.14, 0.32)]
         for i in range(n)]
faces = [(i, (i+1)%n, n+(i+1)%n, n+i) for i in range(n)]
mesh = bpy.data.meshes.new("Section study")
mesh.from_pydata(verts, [], faces)
mesh.update()
bpy.context.collection.objects.link(bpy.data.objects.new("Open loft", mesh))
```

**Resample for the game view.** Duplicate the editable curve before Object → Convert → Mesh. Curve resolution adds samples *per span*, not at constant distance. Inspect the outermost turn at the closest intended camera: keep more segments there, dissolve redundant collinear rings on straight runs, preserve cap rims, hard corners, UV seams and attachment positions. Check for doubled endpoints, flipped winding, twists and degenerate faces. Identical vertex counts do not imply two sections share the same seam phase.

```python
import bpy
# Standalone beveled cable in a disposable scene. Keep the Curve as the editable master.
curve = bpy.data.curves.new("Cable path", "CURVE")
curve.dimensions = '3D'
s = curve.splines.new('BEZIER')
s.bezier_points.add(2)
for pt, co in zip(s.bezier_points, [(0, 0, 1), (0.5, 0.1, 0.7), (1, 0, 1)]):
    pt.co = co
    pt.handle_left_type = pt.handle_right_type = 'AUTO'
curve.resolution_u, curve.bevel_depth, curve.bevel_resolution = 8, 0.018, 2
curve.use_fill_caps = True
obj = bpy.data.objects.new("Cable", curve)
bpy.context.collection.objects.link(obj)
```

### Stop a swept section from rolling or over-tessellating

A path supplies a tangent, not a unique “up.” On a 3D Curve use **Minimum Twist** for a frame transported along the path; **Z-Up** is useful for an upright rail until the tangent approaches vertical, where its horizontal reference degenerates. **Tangent** follows changes of direction and can roll through an inflection. A round rope hides this fault; sweep an asymmetric rectangle with one marked corner and inspect an S-bend and the closing seam. Correct point **tilt**, the path direction and the profile's local axes separately. For a cyclic handrail the last frame may arrive rotated relative to the first; distribute the correction along the path instead of twisting one segment 180°. For NURBS inspect endpoint/weight/order behavior before changing controls just to hit a socket.

High curve resolution per span oversamples straight segments without guaranteeing the same length per game segment. In Geometry Nodes, Resample Curve in **Length** mode for roughly uniform arc distance, or Count when two mating profiles must have the same number of samples. For curvature radius R and angular step Δθ the chord misses the arc by R(1−cos(Δθ/2)). A 0.2 m bend sampled every 30° has about 6.8 mm of sagitta; at 15° about 1.7 mm. Project that error into pixels at the **closest specified view**. Increase samples at tight bends or preserve a corner explicitly; downsample straight rails without shifting openings or endpoints. Compare independent settings for longitudinal resampling and cross-section bevel resolution. Halving both can turn a smooth hose into a visibly polygonal tube even when its centerline still looks correct.

## Deform the cage or deform its result?

Mirror early when a weldable centerline should drive subsequent operations: the mirror plane is local to the object or its mirror object. Merge needs vertices within the threshold; Clipping constrains editing near the plane, it does not seal arbitrary gaps. **Lattice** interpolates a whole volume through a sparse control cage; fit its rest cage to the subject before bending it. **Curve** deforms an existing mesh along a guide: test origins and the selected local deform axis on a short strip. **Simple Deform** bends, twists, tapers or stretches in its local/origin frame. A two-endpoint beam cannot bend into an arc: add longitudinal subdivisions *before* deformation. Place finishing bevels before deformation if they should stretch with the form, after it if they need a consistent final width. Compare against [hard-surface stacks](hardsurface-modeling.md).

## Optional bundled automation

[form_builder.py](../../scripts/form_builder.py) offers `parts`, `lathe`, `sweep`, `loft`, `surface_wrap`, `catenary`, `skin` and `deform`. Use a separate output name for prototypes. A loft needs at least two section definitions; a surface wrap needs a real target. For repeated operations, see the [CLI contract](../cli.md); none of the editing techniques above depends on it.

Create a new lathe study in a separate file.

```bash
python3 scripts/run_in_blender.py scripts/form_builder.py -- --name SM_Vessel --mode lathe --profile '[[0,0],[0.12,0.02],[0.10,0.18],[0,0.2]]' --uv --save vessel.blend
```
