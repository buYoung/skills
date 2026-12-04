# Retopology: design the path of a moving surface

Start from what will bend, touch or be seen in silhouette, not a target quad count. A rigid bracket may only need a stable outline and clean bake; a face that speaks needs continuous motion around the mouth. Automated reduction can make a useful static low, not infer the muscle action of a particular face.

## Build and inspect the cage in Blender

Keep the sculpt separate. Enable face snapping or use a Shrinkwrap modifier on the new cage. Trace a few closed landmark rings and connect broad patches first. Check the side and underside: nearest-point projection can jump across eyelids, lips, close fingers or thin shells. Restrict projection or work on an isolated target region; offset the cage just enough to see it, then check the true surface again.

On a regular interior quad grid four edges meet at a vertex. An **E-pole** has five incident edges and redirects an extra strip; an **N-pole** has three and allows a strip to turn or terminate. These valences are not defects by themselves. Catmull-Clark averages the neighborhood differently there. Unequal edge lengths or several poles on one tight highlight can form a star-shaped dent. Put the transition on a relatively flat, quiet area, away from the peak stretch, mouth corner, bending crease and silhouette. Boundary vertices have different expected valences; do not count every rim vertex as a pole to “fix.”

| Density change | How to lay it out on a patch |
|---|---|
| 2-to-1 | Follow the two incoming strips. Turn one laterally into a neighboring strip using a separated 3/5-pole pair; continue the other along the coarse direction. The extra edge exits into the side of the patch, it does not vanish by collapsing two vertices atop one another. |
| 3-to-1 | Carry one central strip across; redirect the outer two around a diamond-shaped transition and into the sides. Give it room along the surface. Useful from palm density into a narrower wrist. |
| 4-to-2 | Stagger two 2-to-1 transitions along the length rather than putting four poles on a single transverse line. Keep the two surviving rails on the silhouette or principal bend; check the neighboring patch can accept the redirected edges. |

**A concrete 3-to-1 patch.** On the dense side mark four consecutive vertices A0–A3; on the coarse side put B0 opposite A0 and B3 opposite A3. Add two interior vertices P and Q between the rows. Fill four quads, in order around each face: `(B0,P,A1,A0)`, `(P,Q,A2,A1)`, `(Q,B3,A3,A2)`, `(B0,B3,Q,P)`. The patch exposes three edges on A and one on B. Follow the edge paths out into the surrounding mesh before deciding where the resulting poles belong; count valence *after* attaching it. Stretching this patch across a bending knuckle to save two edges trades a small triangle saving for a conspicuous pinch.

Use Edge Slide to tune spacing, not extra subdivision to hide poor routing. At a cylinder branch turn the excess strips along the broad host, off the saddle; see the [intersection walkthrough](hardsurface-modeling.md). A triangle on a flat fixed cap may be cheaper than a pole on the curved side. For a dark dimple, compare the cage, level-one SubD, flat normals and final triangulation in sequence before blaming the texture.

### Trace the redirection before filling it

On the dense edge, number the incoming rails and follow **opposite** edges across each quad. Mark where each surviving rail must leave the coarse side. A two-to-one reduction is not a triangle collapsed to zero area: the surplus strip must *turn out a side* or be balanced by another transition. In a closed all-quad patch its boundary must have an even number of edges (four per face minus twice each interior edge). Three dense edges and one coarse edge can be bridged by the patch above; two dense edges, one coarse edge and two one-edge sides give five boundary edges and **cannot** be filled all-quad without changing a side. Extend/split the side, redirect the strip, or place a deliberate triangle where flat shading and deformation permit it. A four-to-two patch can use two staggered redirects with space to relax between them instead of one concentrated high-valence junction.

**The spiral trap:** tracing an intended mouth, sleeve or finger ring should return to its *starting vertex*, not to the neighboring row one station higher. A one-vertex phase shift repeated in each bridge makes a helix that looks like a regular quad grid from the front. Select an edge loop around the opening, follow it past the hidden back and count how many rows it enters. Redo the bridge's twist/starting correspondence or reroute a pair of poles on the quiet flank; don't add supporting rings to reinforce the spiral. On a pole, loop-select stops or chooses a different continuation: inspect the wire beyond it rather than assuming the ring closed. Any **interior non-four-valence** vertex of a quad cage is extraordinary, not just the common 3 and 5. A six- or eight-way star on the peak of a contracting cheek needs particular scrutiny under level-one subdivision; on a flat static disk a deliberate fan can be entirely appropriate.

### Six native loop-editing operations in 5.3

Work on selected **edges/vertices** in Edit Mode, not filled face regions. These tools *move existing samples*; neither normalizing spacing nor fitting a circle fixes the wrong connectivity.

| Operation (search in Blender, or mesh operator) | Useful comparison |
|---|---|
| Space Evenly · `space_edge_loops_evenly` | Redistribute a strip without adding vertices. Pin/retain important end contacts and check spacing at a sharp corner. |
| Circularize · `circularize` | Regularize a hole rim before bridging a round fitting. Inspect its fitting plane: a side-on elliptical projection is not necessarily a bad circle. |
| Flatten · `flatten` | Fit selected vertices to a plane for a seating surface. Restrict selection to the flange; flattening neighboring cylindrical rails introduces a highlight dent. |
| Relax · `relax_edge_loops` | Smooth a wavy loop, optionally with even spacing. One or two iterations on a copy are easier to evaluate; relaxation can shrink the silhouette. |
| Curve between selected · `curve_edge_loops_between_selected` | Shape the path through selected control vertices on a loop. Check cubic overshoot near a lid corner; use linear interpolation or an extra anchor there. |
| Fit to annotation · `fit_edge_loops_to_annotation` | Reshape selected edges toward a drawn guide; the stroke and viewing projection matter. An orthographic front fit can move too far in depth; check a second view and reproject to the sculpt. |

Compare the [5.2](../versions/5.2.md) and [5.3](../versions/5.3.md) names before relying on an optional add-on. To finish a retopo patch, test normal continuity *and* a pose: an even neutral checker becoming diamond-shaped only in one rotation locates stretch that a nicely relaxed rest mesh would hide.

## Facial loop map (canonical layout guidance, not a generator specification)

| Region | What moves or must keep contact | Route and test |
|---|---|---|
| Eyelids and orbit | Upper and lower rims slide around a convex globe; the canthi anchor them. | Build loops along the lid margin and around the socket. Add transition density above the upper lid for the fold; turn poles out onto the nasal bridge or cheek plane. Test half-blink and closed from the side, not just neutral. |
| Mouth and cheek | Orbicularis closes the aperture; smile draws the corner up and out and compresses the cheek against the muzzle. | Carry concentric lip loops around the opening, turn some flow from nose wing past the outer mouth toward chin, give the mouth depth if it opens. Put reductions off the lip seal. Test a purse, smile and open jaw; look for a pinched star or leaking corner. |
| Nose, jaw and neck | The nose root is relatively stable; nostril rim, jaw angle and jaw/neck transition change silhouette or compress. | Follow the nostril return and mandibular border; let the cheek bridge between them without a hard crease at rest. Redirect excess detail onto flatter temple/scalp areas. Turn the head and open the mouth before committing UVs. |

More rings enable a closer shot or a second wrinkle, but a dense symmetric grid of loops is not an expression. For anatomical landmarks and how to sculpt the masses these rings carry, see [Sculpt Mode and anatomy](sculpting-and-anatomy.md).

**Shoulder, elbow and knee.** Build room for the deltoid to roll over the upper arm and for the armpit to fold. On a hinge, retain enough length around the outside of the bend and leave room for the inside to compress. Try three continuous rings with asymmetric spacing first. Only redirect or reduce strips on the compressed side if a posed test shows bunching; a pole fan is a design option, not a universal rule. Twist is distributed over a span, not across one bracelet-like ring. Compare rest, half bend, deep bend and axial twist on the intended [game rig](rigging-and-skinning.md).

```python
import bpy, bmesh
# Inspect rather than change the active mesh. Interior extraordinary vertices only.
bm = bmesh.new()
try:
    bm.from_mesh(bpy.context.object.data)
    for v in bm.verts:
        valence = len(v.link_edges)
        if v.is_manifold and not v.is_boundary and valence != 4:
            print(v.index, {3: "N", 5: "E"}.get(valence, "extraordinary"), valence, tuple(v.co))
finally:
    bm.free()
```

**Viewport exercise:** on an editable half-face, extrude a narrow strip along the closed lip margin, then a second strip around the muzzle. Route the opening into the mouth rather than capping it immediately behind the lips. Pull one corner into a half-smile with Proportional Editing on a copy. If the cheek makes a triangular hollow, inspect *which rail turns there* and move its pole away from the fold. Return to neutral to check that a correction for one pose did not emboss a permanent diagonal crease.

## Optional bundled automation

[auto_retopo.py](../../scripts/auto_retopo.py) offers QuadriFlow, collapse decimation and planar dissolving; inspect the resulting count and projected detail rather than treating the requested budget as exact. Its QuadriFlow and decimate paths finish with nearest-surface Shrinkwrap, without a maximum-distance gate; inspect close fingers and thin shells. [head_builder.py](../../scripts/head_builder.py) provides inset openings, not the complete loop map above. [body_builder.py](../../scripts/body_builder.py) bridges three equal-count 12-vertex rings at each knee and elbow and shapes them by moving vertices. Its 3-to-1 quad reducers connect wrist to palm, **not** knee or elbow. Retopologize an existing character intentionally rather than rebuilding its expression topology.

For a static sculpt, retain a separate working result:

```bash
python3 scripts/run_in_blender.py --blend sculpt.blend scripts/auto_retopo.py -- --objects Sculpt --method decimate --tris 8000 --keep-source-visible --save sculpt_low.blend
```
