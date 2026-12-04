# Sculpting form that can move

Start at a distance where you cannot see pores. Identify the silhouette, angle of the rib cage to the pelvis, planes of the skull, and contacts against the ground or equipment. Proportion systems such as facial thirds or head units are measuring devices: compare the subject against them, do not force the subject to match a preset. A front view cannot establish skull depth or the position of an ear behind the jaw.

## Interactive Sculpt Mode: choose a surface first

| Method | What changes | Choose it when / avoid it when |
|---|---|---|
| **Dyntopo** | Subdivides or collapses local triangles under the brush as detail demands. | Use for exploratory protrusions and changing topology. Inspect triangle size as you zoom; uneven density can leave fine strokes next to faceted areas. Do not use on a final UV-mapped, keyed or weighted cage that must keep vertex correspondence. |
| **Voxel Remesh** | Samples a volume and reconstructs a new surface at a specified voxel size. | Good for fusing separate primary masses or resetting stretched topology. A gap, finger or eyelid finer than the voxel grid may close or disappear. Check scale on a duplicate, start coarse and retain a pre-remesh copy. UVs, weights and thin open sheets are not safe by assumption. |
| **Multiresolution** | Keeps a base mesh and subdivision hierarchy with sculpt displacement at higher levels. | Use a well-routed cage when the broad shape has settled and you need coarse-to-fine sculpting or a detail bake. Change silhouette at a low level, then check the higher levels. Changing base topology after detailing breaks the correspondence that carries those details. |

### Choose resolution in the units of the decision

In Dyntopo, **Relative Detail** uses view pixels: zoom in with the same detail size and the next stroke will create smaller triangles. **Constant Detail** sets resolution in object/Blender units (higher resolution = shorter edges); use a known scale and sample a reference patch to keep both sides comparable. **Brush Detail** follows a percentage of radius: shrinking the brush also changes tessellation. **Manual Detail** separates a deliberate detail flood fill from ordinary shaping. Subdivide, Collapse, and Subdivide/Collapse decide whether a stroke can add, remove, or do both to local tessellation. If a crease breaks up on the next smoothing stroke, compare the resulting edge lengths first; adding brush strength does not restore lost sampling. Dyntopo does not preserve UV seams, vertex indices or the locked topology needed by an existing facial rig.

Voxel Remesh samples the volume, not the brush. For a 12 mm gap between two fingers, a 10 mm voxel is marginal; compare 4 mm and 2 mm on expendable copies, inspect the gap after remeshing and compare vertex cost. Keep several cells through thin forms, thicken the exploratory shell or isolate parts before remeshing. Increasing Adaptivity can introduce triangles on flatter regions; values above zero disable Fix Poles in 5.3. For a clean deform cage, voxel precision is not edge-loop design. In Multires use coarse levels to move rib cage/pelvis and higher levels for tendons/creases; each Catmull-Clark level roughly quadruples quad count. Level 3 is about 64 faces per base quad. Don't add two levels to solve a wrong pelvis angle. Keep a separate low master and bake only detail that will remain visible at game distance.

**Blocking → secondary forms → tertiary detail.** With a large radius, **Grab** moves proportional masses without inflating them; **Clay Strips** lays overlapping planes of volume. Orbit between strokes. **Snake Hook** draws out long tips; if the mesh stretches into ribbons there is insufficient resolution, not too little brush strength. Use Dyntopo or remesh the exploratory copy. For secondary forms, **Scrape** establishes a bony plane, **Inflate** expands along local normals (watch thin lips), and **Crease** narrows a valley while drawing its sides together. **Draw Sharp** cuts a narrow change of plane; **Pinch** gathers existing vertices, it does not add them. Use **Smooth** lightly across transitions; smoothing the ridge and valley equally can erase the landmark you just established. At tertiary scale add folds or skin breakup where the chosen camera can resolve them. Compare a smooth and detailed copy in the same light before baking.

**A deformation test for the sculpt.** In Front and Side views mark the outer rim of the orbit, the zygomatic arch and the angle of the jaw. Rough in the dental cylinder, not a flat mouth pasted against the cranium. As the jaw opens, the chin follows an arc; if the lower lip simply moves straight down, the volume between lower lip and chin lengthens implausibly. Inspect the clearance of lip against teeth from three-quarter view. A target that reads only in a frontal still needs work before retopology.

**Exercise in the viewport:** on a copy of a low-resolution head, put one eye region in its own Face Set and isolate it. At a low Multires level, use Grab to wrap the lid volume over the globe. Increase one level, use Clay Strips for the upper lid fold, smooth the transition and inspect the half-closed outline from the side. If the rim is already faceted at the low level, fix the base or redistribute its rings rather than carving an ever-deeper high-level groove. Check the other eye again with the Face Set visible; isolation can hide a discontinuity at the brow.

**Localize a stroke.** A mask gives continuous protection; a Face Set partitions faces and can be isolated or used as a stroke boundary. On touching lips, enable topology automasking to avoid jumping between disconnected surfaces. It cannot separate two regions of a *connected* cheek: use a mask, Face Set or view/normal restriction there. If a stroke stops at an invisible border, check Face Sets, masks, hidden faces and brush-level **and** paint-level automasking before increasing pressure. In 5.2+ brush automasking is nested, not a flat Brush property:

```python
import bpy
# Demonstrate the brush setting without changing the active brush or making a stroke.
study = bpy.data.brushes.new("Face Set study", mode='SCULPT')
try:
    masks = study.mesh_automasking_settings
    masks.use_automasking_face_sets = True
    print(masks.use_automasking_face_sets, masks.use_automasking_topology)
finally:
    bpy.data.brushes.remove(study)
```

## Build landmarks before drawing creases

- **Shoulder girdle.** Establish sternum, clavicle, acromion and scapular spine; locate the humeral head *inside* the cap. Deltoid starts on lateral clavicle/acromion/scapular spine and converges on the lateral humerus. Pectoralis major runs from chest to humerus and forms the anterior axillary fold; latissimus, with teres major, defines the posterior fold as it approaches the upper arm. With the arm raised the scapula rotates and the folds change angle. Compare arm down, reaching forward and overhead: don't sculpt a ball glued to the torso. Let surface strips pass from chest/back into the arm with room beneath the axilla; test clavicle motion as well as humeral rotation.
- **Neck.** Follow each sternocleidomastoid from sternum and medial clavicle to the mastoid behind the ear. Turn the head and the opposite band stands out; the band changes prominence rather than sliding over the jaw as an engraved line. Anchor the jaw angle and clavicular notch before fitting neck rings. Check rotation plus side bend for a stretched texture seam or collapsing under-chin volume.
- **Elbow and wrist.** Locate the olecranon and humeral epicondyles, then place the soft cubital crease in front. Flexion compacts tissue on one side and extends it around the opposite bony tip. At the wrist locate the styloids: pronation is distributed through the forearm, not a hinge rotating a single wrist loop. Test a bent elbow *and* a turned palm; correct topology, pivot and twist weights before adding an elbow wrinkle.
- **Pelvis, knee and ankle.** Use iliac crest and greater trochanter to place the hip pivot inside the pelvis. In the knee, track the patella in front, femoral condyles at the sides and tendon below; the back of the knee folds as the thigh and calf approach. A single dark crease is not a replacement for the change of bulk. At the ankle preserve the asymmetric malleoli and Achilles silhouette through a foot roll. Keep extra geometry where these outlines change in the target pose.
- **Face.** Fit orbital rims and cheekbones around the globe and the lips over the dental cylinder before drawing eyelid creases. Orbicularis oculi closes the lid and gathers lateral skin; frontalis lifts the brow and compresses the forehead; zygomaticus pulls the mouth corner up and out; orbicularis oris closes and purses the lips. In a smile, cheek volume pushes against the relatively fixed side of the nose, creating a fold rather than a permanent incised groove. Compare neutral, half-expression and maximum in profile. See the **[canonical facial loop map](retopology.md#facial-loop-map-canonical-layout-guidance-not-a-generator-specification)** for where to carry those changes in topology.

**Trace anchors on the moving subject.** From behind, fix the scapular spine and acromion before adding trapezius; raise the arm and watch the inferior angle rotate away from the spine. From the front, locate the ASIS points, pelvic tilt and pubic midline before filling the abdomen. The greater trochanter is a lateral landmark, **not** the center of the femoral head. Mark the tibial tuberosity under the patella and follow the anterior tibial crest to the ankle so the calf belongs behind the shin, not as a symmetric swelling on both sides. Check which malleolus sits lower and farther back on the chosen subject. For a stylized figure preserve the relationships that explain motion without imposing canonical body proportions.

At the face, mark glabella, nasion, zygomatic arch, mandibular angle and chin in three-quarter view. Raise a brow, squint, purse and open the jaw one at a time on a copy. A groove that remains equally deep at rest, smile and jaw opening is probably engraved detail rather than compression between attached masses. Choose whether to correct the low planes, a migrating fold, or an expression delta by switching to the lower sculpt level. Keep pores and wrinkles out of this comparison; fine normal detail can make an anatomically misplaced plane look deceptively finished.

## Headless preparation is not brushwork

Voxelizing a disposable blockout, adjusting a Multires modifier and displacing an existing mesh are object-level operations. They can prepare a sculpt source in a background process. They do not reproduce the view, pressure, masking and repeated observation of interactive strokes. Do not rely on UI-dependent sculpt stroke operators in a background job. Keep the high source and create a separate [retopology](retopology.md) and [bake](texture-baking.md) target.

## Optional bundled automation

[head_builder.py](../../scripts/head_builder.py) builds **19 × 13 vertices on one side**, leaves rectangular windows for mouth, nostril, eye and ear, constructs local inset features, caps, mirrors and welds. Cheek and jaw contours come from positions on that grid. It does **not** construct dedicated continuous nasolabial or gonion loops. Use its optional eyes, brows, skin material and expression keys as a prototype, not proof of likeness or expression quality. Preserve existing artist topology on a revision.

[sculpt_ops.py](../../scripts/sculpt_ops.py) accepts an **ordered** list: `remesh`, `symmetrize`, `multires`, `inflate`, `detail`, **`height_stamp`** (alias `stamp`), `smooth`, `apply` or `apply=all`. A height stamp consumes an image and depth, optionally baseline, grain angle and UV rectangle (e.g. `height_stamp=@procedural,0.004,0.5,0,0.2,0.2,0.8,0.8`); it applies the preceding stack and delegates the relief to [env_geo_ops.py](../../scripts/env_geo_ops.py). Voxel remesh also flattens prior modifiers. Symmetrize before live Multires or deliberately flatten a copy first. [Adaptive sculpt resolution in Blender](https://docs.blender.org/manual/en/latest/sculpt_paint/sculpting/introduction/adaptive.html)

For a disposable UV-mapped slab, stamp a procedural height field rather than simulating a brush stroke:

```bash
python3 scripts/run_in_blender.py --blend relief.blend scripts/sculpt_ops.py -- --objects Slab --ops height_stamp=@procedural,0.004,0.5 --save relief_stamped.blend
```
