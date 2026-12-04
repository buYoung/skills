# Clothing: draw the forces before the folds

Mark where the garment is held, where it touches the body, where it hangs free and where spare length must go when a joint bends. A belt is a support; the cloth below it can hang. A raised arm pulls a diagonal line toward the fastened cuff; it does not create evenly spaced grooves across the entire sleeve. Check the garment from two views in the neutral pose and in the gesture that changes those contacts.

## Read seven fold families

These names describe patterns of cloth under load, not seven decorations to apply to every outfit.

| Family | Mechanical cause and a place to look | What to model |
|---|---|---|
| **Pipe** | Fabric hangs from a row of supports or gathers under gravity, as below a waistband. | Alternating convex ridges and open channels. Broaden them as the cloth leaves the gathers; do not make seven equal cylinders. |
| **Zigzag** | Excess fabric compresses along a limb without a single hard hinge; typical in a loose sleeve or trouser leg. | Staggered alternating ridges that follow the tube around the limb. Check their continuation from the reverse side. |
| **Diaper** | Material sags between two distinct tension points, such as a pinned cape between clasps. | Nested U-shaped valleys between the anchors, with tension fanning out near each support. Move one pin and the pattern should become asymmetric. |
| **Spiral** | Cloth twists around a support: a sleeve follows a rotated forearm while its cuff restrains it. | Helical ridges with changing pitch. If the cuff turns freely, reduce the twist rather than engraving a screw thread. |
| **Half-lock** | A fairly sharp bend traps surplus material on the inside of an elbow or knee. | One part buckles over another and stops at a compressed corner. Keep the outer bend longer and smoother. Test opening the joint. |
| **Drop** | Cloth falls from a single elevated point, such as a corner lifted in one hand. | Let ridges radiate from the point and hang toward gravity; the unsupported hem establishes the silhouette. |
| **Inert** | Cloth comes to rest against another surface, as a long hem pools on a floor. | Piles flatten at the contact plane; unsupported layers arch over them. Don't model the bottom as if it were hanging in air. |

## Match the wavelength to the fabric and budget

A stiff, thick coat bridges across small body hollows, breaks in broad planes and changes the silhouette at the hem. Soft lightweight cloth can pack many shallow folds into the same span. Stretch knit under tension may show almost no hanging folds. Warp/weft direction, bias cut, seam allowances and linings can change the response even for the same material. Separate stiffness from surface roughness: shinier does not mean stiffer.

1. In Edit Mode lay out pattern panels around the rest body with **ease**, not just a uniformly enlarged copy. Put loops across the fold where the cross-section bends; run long edges down stable ridges. Preserve a clear inside/outside and matching seam endpoints. Compare a wire overlay against the posed profile before subdividing.
2. For a drape study use a duplicate with reasonably even edge lengths, pin the supported vertices with a weight group, add a body collision surface and settle the cloth at the intended scale. Vary bending stiffness with the same mesh and pins. If cloth passes through skin, check initial intersections, collision distance, time steps and scale before increasing thickness. Keep the simulation source separate from the runtime mesh.
3. Retopologize large silhouette folds; bake shallow creases that merely modulate a highlight. Add thickness only where lining, collar or open cuffs are seen. Solidify before finalizing morph topology if the extra vertices must receive expressions; a rim-only turn is cheaper than a full lining but exposes a missing back face from some views.
4. Transfer deform weights from the unmasked rest body, then paint areas that should slide, bridge or follow a belt instead. Test a lifted shoulder, deep elbow and sitting hip at intermediate frames. If the cloth crosses skin only on a smile/breath or bulging joint, compare matching **morph weights** as well as bone weights. Hide skin only after checking fit; verify each swap exposes the right body regions.

```python
import bpy
# In a disposable scene, active Object Mode garment with an authored "Pins" vertex group.
coat = bpy.context.object
if coat.vertex_groups.get("Pins"):
    sim = coat.modifiers.new("Drape study", 'CLOTH')
    sim.settings.vertex_group_mass = "Pins"
    sim.settings.quality = 8
    print(sim.settings.bending_stiffness)  # vary this between copies, not the pin layout
```

**Experiment:** pin two upper corners of a rectangular cloth swatch and let it settle over a smooth support. Keep pin positions, mesh resolution, scale and collision distance fixed. Duplicate the study, increase bending stiffness and reset the cache before settling again. Compare the lower hem silhouette and the spacing of the sagging folds. If nothing changes, check whether you are replaying the old cache; if the fabric passes through the support in *both* runs, solve collision before drawing conclusions about stiffness.

## Optional bundled automation

[garment.py](../../scripts/garment.py) extracts complete body faces by group or height range; it is a fitted shell generator, not a sewing-pattern solver. Optional static drape, rim-only or full thickness, weight transfer, morph sync, hidden-body mask and posed penetration check serve different purposes. Resting a simulated shell is not runtime cloth. [bake_action.py](../../scripts/bake_action.py) can sample garment and body morph channels into named clips. [vat_and_impostor.py](../../scripts/vat_and_impostor.py) provides a pose-wrinkle authoring example; a driver preview is not an exported engine shader. See [rigging](rigging-and-skinning.md) and [interchangeable parts](part-separation.md).

For a working body mesh with a painted Torso group:

```bash
python3 scripts/run_in_blender.py --blend tailor.blend scripts/garment.py -- --body Body --group Torso --name Shirt --offset 0.008 --save tailor_shirt.blend
```
