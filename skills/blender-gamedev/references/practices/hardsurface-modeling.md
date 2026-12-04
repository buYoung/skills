# Hard surfaces: control the silhouette and the reflection separately

A bevel changes geometry. A split or weighted normal changes the direction used for shading, not the edge profile. Inspect an untextured model under a long, moving highlight and against a contrasting background. If the outline facets, add or redistribute segments. If the outline is right but the large panels look inflated, inspect face orientation, smooth/sharp boundaries and corner normals before subdividing the entire asset.

## Pick the cage and stack for the surface

| Situation | Useful approach | Tradeoff |
|---|---|---|
| Mostly planar machinery seen at gameplay distance | A small bevel plus smooth faces and area-weighted corner normals (FWN). One segment can catch a highlight. Weight selected structural edges to avoid beveling every longitudinal facet in a low-sided cylinder. | Does not make the silhouette round. Broad smooth faces with a bad shading split can still look dented. |
| Close curved casing with a changing reflection | Coarse continuous cage → Catmull-Clark with well-spaced support → fitted panels. | Extra loops near an opening affect the surrounding highlight. Look at subdivision levels 1 and 2, not just the control wire. |
| Dense surface detail but a fixed runtime budget | Put shallow recesses, stamped detail and small fasteners on a high source; bake to the final triangulated low. | A normal map cannot cut a real hole or change the outline. Match cage projection and tangent basis; see [baking](texture-baking.md). |

Modifiers evaluate from top to bottom. A working order for one cut housing is **Mirror → Boolean → local cleanup → Bevel → Weighted Normal**. Mirror first if both halves need the same opening; place the Boolean first if only the cutter's result should be mirrored. A cutter should extend through a closed target, not die exactly on a face. Weld only known near-duplicates: a broad threshold closes intended slots. Nonuniform object scale changes the apparent width of a local-space bevel; fix scale on an editable copy, not blindly on a skinned or animated source.

**Solidify** offsets a shell using surface normals. Whether you cut before or after Solidify determines whether the aperture gets a rim from that modifier or the cutter removes already-built side walls. Inspect concave turns for self-intersection; Even Thickness is not a collision solver. **Shrinkwrap** projects vertices to a target (nearest surface or directional projection). Nearest can jump to the back of a thin wall; test axis/culling, vertex-group restriction and offset. Shrinkwrap before Solidify when one face must follow the host but added thickness must remain free. Reversing them can collapse both sides onto the guide.

## Bevel width and corner joins

The Width number is not interchangeable between width types, especially where the face angle changes.

| `offset_type` | What stays controlled | When to choose it |
|---|---|---|
| `OFFSET` | Distance from original edge to the new edge on each face | Keep a consistent setback on panel faces. |
| `WIDTH` | Distance between the two bevel boundaries | Match a chamfer specified across its face. |
| `DEPTH` | Perpendicular distance from original edge to the bevel face | Control how much material is cut inward. |
| `PERCENT` | Fraction (given as a percentage) of adjacent edge length | Proportional stylized cut; adjacent edges of different lengths give different physical widths. |
| `ABSOLUTE` | Exact distance travelled along adjacent edges | Place endpoints a measured distance along rails; it differs from perpendicular offset at skew intersections. |

Where two beveled edges meet, the side of the miter over 180° is the **outer** side; under 180° it is the **inner** side. `MITER_SHARP` brings the rails to a point, preserving a crisp corner but concentrating edges. Outer `MITER_PATCH` keeps the point and inserts supporting vertices so the corner patch is less crowded; useful under subdivision, but costs faces. `MITER_ARC` rounds the join between added vertices; use it for a radiused meeting rather than a hard intersection. **Inner supports only SHARP or ARC, not PATCH**; `spread` controls the inner arc's reach. Increase segments only until the actual highlight reads. A narrow neighboring sliver can trigger Clamp Overlap and shrink the width far from the apparent fault: inspect the short edge before increasing Width.

```python
import bpy
# Object Mode, factory Cube or a disposable mesh with corners. Keep the cage editable.
ob = bpy.context.object
for face in ob.data.polygons:
    face.use_smooth = True
bev = ob.modifiers.new("Measured chamfer", 'BEVEL')
bev.limit_method, bev.offset_type = 'ANGLE', 'WIDTH'
bev.width, bev.segments, bev.profile = 0.003, 1, 0.5
bev.harden_normals = False
bev.face_strength_mode = 'FSTR_AFFECTED'
bev.miter_outer, bev.miter_inner = 'MITER_PATCH', 'MITER_SHARP'
wn = ob.modifiers.new("Panel normals", 'WEIGHTED_NORMAL')
wn.mode, wn.weight = 'FACE_AREA', 50
wn.keep_sharp, wn.use_face_influence = True, True
```

### Two stacks that solve different problems

On a planar panel, first try one bevel segment followed by **face-weighted normals** (FWN). A single strip gives a real chamfer; its area is tiny beside the panel. Smooth the faces and let Bevel assign **Affected** face strengths: the original faces next to the cut get strong influence, so their corners follow the panel rather than the narrow chamfer. **New** alone ranks the generated faces but does not give those adjacent panels that priority. Weighted Normal must have **Face Influence** enabled to read these strengths; **Keep Sharp** preserves deliberately split, unbeveled edges. The broad face should shade almost on its geometric normal while the narrow strip catches the moving reflection. A one-segment chamfer is straight whatever its profile slider says. Do not infer a rounded silhouette from the highlight. Toggle the normal modifier on the **evaluated** smooth mesh: compare a broad face's corner normals, not the base vertex normals. With flat shading the modifier may appear to do nothing. The size of the toggle effect is a coarse-chamfer diagnostic, not a universal quality target: with more bevel segments the corner adjacent to the panel is already closer to its final direction. Compare the on-state panel error separately from the off/on change.

**Two normal operations can conflict.** Bevel’s Harden Normals can mark its new boundaries as `sharp_edge`. A following Weighted Normal with Keep Sharp then treats those boundaries as separate smoothing fans: a one-segment cube or cylinder can show a roughly **35–45° jump** even while a broad panel looks perfectly flat. Turning Weighted Normal off may not change that panel at all. Compare both face-corner normals **at the same endpoint on opposite sides of an edge**, not normals at opposite ends of the edge. On a test copy, turn hardening off, use Affected plus Face Influence, and repeat; the new bevel boundaries should agree while a deliberately sharp right-angle edge still differs by 90°.

For a SubD casing try Bevel **2 segments, profile 1.0**, then Catmull-Clark level 1 or 2. This builds support rails; subdivision rounds the cage between them. Start with smooth faces on **both** the host and any Boolean cutter: the inside wall inherits cutter-face shading. Do not reclassify a smooth fillet with Smooth by Angle after subdivision: it can introduce sharp seams into an otherwise continuous limit surface. Use the angle split for the deliberately unbeveled low-poly route. A profile of 0.5 instead puts an already rounded intermediate section in the cage. Look along the corner and at a three-way intersection: two stacks that seem identical from the front need not have the same limit surface. Widen or move the supports if the highlight is too sharp. Weighted Normal after a broken support cage cannot straighten its silhouette. Prefer a crease when one adjustable crease line is what matters, not when the part needs two measured boundaries around a physical fillet.

**The cylinder trap:** adjacent side faces on a regular N-sided cylinder turn by **360°/N**. An eight-sided tube turns 45° along every axial edge; with Bevel limited by Angle at 30°, the long sides bevel as well as the cap rims. On a 16-sided tube the turn is only 22.5°. Don't redesign a silhouette to satisfy a threshold. In Edge Select, assign weights to the intended rim only: a float attribute named `bevel_weight_edge` on the **EDGE** domain, 1 on the rim and 0 elsewhere, with Bevel limited by Weight. Check the evaluated straight rails as well as both rim rings. Auto smooth/sharp markings do not author these weights.

**When bevel width collapses after a Boolean:** a sliver at the cutter exit may have only a fraction of a millimetre of usable edge. Clamp Overlap prevents the offset rails from crossing; one tight corner can limit the width of a whole bevel. Inspect shortest edges and double vertices in wireframe with the Boolean visible and Bevel off. On a metre-scale housing with intended features several millimetres apart, try a **Weld immediately before Bevel at 0.0005–0.001 m** with unit scale. Check how many vertices it joins, whether the slot is still open, and the highlight width at the far end. This is not a weld tolerance for jewellery or a rigged seam. Move the cutter or rebuild the sliver if its endpoints are legitimately distinct. Simply disabling Clamp can produce an attractive reflection over intersecting faces.

## Route a cylinder intersection or a curved cutout

1. Keep an uncut copy of the host cylinder. Decide whether the branch is welded material or a separate flange. A separate fitted part does not need its two edge grids merged; avoid coplanar contact faces.
2. For a continuous SubD joint, block the intersection at modest radial resolution. Mark the four principal directions around the opening and match them to the branch ring. Use a Boolean as a layout guide if helpful; remove long slivers and diagonal spokes rather than subdividing the raw intersection.
3. Build an even boundary ring and a second ring following the tangent of the host. Connect the branch's axial rails through the four quadrants. When counts differ, redirect a pair of strips onto the broad flank using offset 3-/5-valence vertices, **not** onto the lip, saddle apex or silhouette. Slide the diverted edges along the uncut curvature. See [density transitions](retopology.md).
4. Add support only where the radius changes. Tight parallel loops pinch a round tube if one quadrant's spacing collapses. A *crease* weights an existing edge in subdivision without continuous extra rings; useful for adjustable sharpness or a dense junction. It is an interpolation instruction, not guaranteed export geometry. Support loops cost triangles but explicitly describe a finite highlight band. Apply/evaluate a copy at delivery resolution and inspect both.

**Density at a tee.** Think in segments per quadrant: a 16-sided branch brings four edges to each quadrant, not sixteen rails to carry around the entire host. Reserve four matching segments per opening quadrant, with more length allowed on the stretched side of an oblique cut. If the host has only two usable segments there, extend the opening patch into a broader strip and reduce from four to two away from the saddle. In side view compare the uncut cylinder, the control cage and level 2: an eight-sided host cannot become a true tight-radius fillet by adding dozens of rings *only* around the hole. Keep the circumference, the branch silhouette and the saddle tangent under separate control.

**Stack controls worth testing in isolation.** Mirror Bisect trims the side crossing the symmetry plane; Flip changes which side remains. Keep Clipping for editing a centerline and Merge for actually joining it. Mirrored UV U and a UV offset control texture orientation/overlap independently of geometry. Weld the centerline before Shrinkwrap; a nearest-surface wrap across a thin double wall can grab its back, so restrict the group or project one way with culling and a distance limit. For Solidify compare Simple with Complex on intersecting corners; Offset 0 centers the shell and ±1 places the thickness to one side. Inspect necks narrower than twice the inset and preview the rim. In Bevel, Loop Slide follows an adjacent unbeveled rail and can sacrifice even width at a tilted junction; compare on/off there. Transfer only the outside corner normals *last* from a continuous guide after any operation which changes those corners. None of these settings repairs duplicate interior faces.

**Isolate a shading defect.** Disable normal transfer, normal map, bevel and subdivision one at a time. If a pinch remains in the untextured subdivided silhouette, move poles or equalize cage spacing. A long thin triangle in a curved fan or a twisted nonplanar quad can flip a diagonal between viewport and engine; triangulate a copy and compare both diagonals. On a planar non-deforming region an n-gon or triangle may be fine if its final triangulation and highlight are stable. For a sound cylindrical shape with broken highlights at a cut, transfer **face-corner custom normals** from the uncut guide after the bevel (projected/interpolated face mapping, bounded distance or a surface group). Restrict transfer to the exterior: a recess wall should not inherit the cylinder's normal. This repairs shading, not missing curvature or z-fighting.

**Native transfer setup.** In a working scene with a clean object named `UncutGuide` and a distinct active panel, transfer only face-corner normals. Choose the example distance in the scale of the part. A **capped cylinder** has two candidate normal fields near its rim: radial wall normals and axial cap normals. A target bevel between them should keep an intermediate direction. A broad transfer can instead choose a cap or wall corner, even with no sharp-edge flags on the target. On a 32-sided cut cylinder with a 20 mm, two-segment bevel, an unmasked capped guide turned a rim corner nearly **45°** relative to the same stack with transfer off. Mask out cap, bevel and bore on the **target**; transfer only to the exterior wall that should follow the guide. Inspect the *evaluated* mask after Boolean/SubD. Shortening Max Distance can help but is not a substitute for that mask; simply removing the guide’s caps can project their rim corners to its wall instead. If no clean projection is possible, omit transfer. Check both seam angles *and* changes of direction along a smooth fillet.

Keep Sharp respects an intentional smoothing split; it does not assign a prescribed 90° normal difference to any edge bearing a flag. A marked fold on an open right-angle sheet or a closed ring separating cap and wall has two distinct face fans. A lone marked edge terminating within a smooth fan can still share an endpoint normal, and Catmull-Clark rounds a geometric corner unless the cage supports or creases it.

```python
import bpy
panel = bpy.context.object
guide = bpy.data.objects["UncutGuide"]
exterior = panel.vertex_groups["Exterior"]  # authored wall mask; excludes bore, bevel and cap
dt = panel.modifiers.new("Exterior shading", 'DATA_TRANSFER')
dt.object, dt.use_loop_data = guide, True
dt.vertex_group = exterior.name
dt.data_types_loops = {'CUSTOM_NORMAL'}
dt.loop_mapping = 'POLYINTERP_LNORPROJ'
dt.use_max_distance, dt.max_distance = True, 0.002
```

## Optional bundled automation

[apply_stack.py](../../scripts/apply_stack.py) can build FWN, mid-poly, SubD, high-poly and low-poly stacks. Its bevel chooses outer ARC; it does not expose a miter or width-type CLI switch. Change other joins on the native modifier. SubD defaults to a two-segment profile-1 bevel; lowpoly skips it. [env_geo_ops.py](../../scripts/env_geo_ops.py) includes a doubly curved panel prototype. Use either on a working copy, not as a substitute for routing a specific intersection. [Blender bevel manual](https://docs.blender.org/manual/en/latest/modeling/modifiers/generate/bevel.html)

`--guide-vgroup` uses evaluated weights on **each target**, not the guide. Without it the bore and cap rim can inherit the wrong normals. Exclude both; compare against transfer off. Example with an authored `Exterior` group:

```bash
python3 scripts/run_in_blender.py --blend housing.blend scripts/apply_stack.py -- --objects SM_Panel --preset fwn --guide UncutGuide --guide-vgroup Exterior --triangulate --save housing_shaded.blend
```
