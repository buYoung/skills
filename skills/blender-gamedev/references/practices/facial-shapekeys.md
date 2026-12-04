# Facial expressions: preserve contacts, not just target names

A relative shape key stores a displacement per vertex against its relative key. A key named “blink” may contain no displacement; a moving slider may never be animated in the delivered clip. Separate three questions: **does the shape change, does the lid or lip keep contact, and does that change play after export?**

Start from the [facial loop map](retopology.md#facial-loop-map-canonical-layout-guidance-not-a-generator-specification). Wrap lids around the globe, give lips thickness and leave enough interior geometry for an open mouth. Rotate the jaw about its hinge and decide whether the opening is skeletal, a morph, or a combination. Avoid applying the full opening in both systems. Teeth anchored to the lower jaw should move with it; lips and cheeks need softer transitions.

## Build and test on the actual face

1. Finish topology-changing edits on a working copy. Add Basis and an expression; edit the target without altering vertex order. Keep symmetric motion and asymmetry separately editable.
2. Sweep through several weights. Linear interpolation takes chords: endpoints that clear a sphere can pass through the cornea halfway. Inspect the lid from the side. Adjust the travel of the lid, add a breakdown/corrective or use a rotation-based rig; pushing the entire eye backwards fixes the wrong shape.
3. Test combinations (blink + smile, jaw open + lip seal). A smile lifts cheek volume and changes the lower lid, not merely the mouth corners. Keep the original relative-key relationship when splitting or mirroring; a delta against another corrective is not a delta against Basis. Don't assume a symmetric correspondence for scars or an asymmetric mouth.
4. In the Dope Sheet check the Action and slot on the mesh's **Key datablock**. A driver evaluated on a controller in Blender is not a glTF weights channel. Bake sampled values when necessary. Reimport at matched elapsed time, check intermediate weights and inspect the evaluated face and attached lashes.

```python
import bpy
keys = bpy.context.object.data.shape_keys
if keys:
    for key in list(keys.key_blocks)[1:]:
        ref = key.relative_key
        peak = max(((v.co-r.co).length for v, r in zip(key.data, ref.data)), default=0)
        print(key.name, peak)  # object-space displacement, not a playback verdict
```

## Optional bundled automation

[shapekeys.py](../../scripts/shapekeys.py) can create ARKit/viseme **slots** on an existing mesh, split a sculpted delta, mirror a key in place, wire drivers/JCMs, or report deltas. Creating empty slots does not sculpt expressions. [head_builder.py](../../scripts/head_builder.py) separately creates a parametric head with optional generated expression shapes and an opt-in demo action. For a supplied face, refine the supplied mesh; neither route is mandatory.
