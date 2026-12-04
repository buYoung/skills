# Retarget, bake and verify a game clip

A pose bone's local rotation is expressed in its own rest axes and parent frame. Copying Euler numbers between a T-pose and an A-pose can lift the shoulders even when names match. Separate three frames of reference: **source rest**, **animated source**, and **target rest**. Map the source change from rest, apply it to the target rest orientation in a common space, then convert back through the target parent. Test one elbow and the pelvis before committing a whole action.

## Decide what owns translation and twist

- Calibrate a known neutral pose when the source's first frame is not its rest pose. Check axes, units, hip height, relative limb lengths and bone roll. Matching a wrist orientation does not place the hand on a table when arm lengths differ; use an IK/contact adjustment for that goal.
- Keep forward translation on one root if gameplay consumes root motion. For an in-place cycle keep intended stride length/speed separately. Subtracting translation only from the hips while rotating a shared root can move props and other direct children twice. Inspect both root and a foot in world space; compare the planted phase in the moving gameplay frame.
- Transfer **swing** (axis direction) and **twist** (rotation about the bone) separately if the source and target have different twist chains. Distribute twist along the target in pose and weights. Look at intermediate pronation, not only the hand target.

## Blender Actions, slots and a portable bake

In 5.x an Action may carry different slots for an armature object and several mesh Key datablocks. Inspect the slot assigned to each actual owner; finding the Action's name in a file is insufficient. NLA tracks add time mapping, mute state, repeat and blending. For an isolated comparison solo the intended take or bind the intended slots, evaluate the scene, then restore the previous state. For export bake evaluated constraints to deform-bone transforms and driven expressions to explicit weights. Multiple meshes sharing a facial or breathing action need their own bound channels. Not all exporters combine NLA tracks under the same naming rules.

```python
import bpy
# Report what the live scene actually binds; includes shape-key owners.
for ob in bpy.context.scene.objects:
    ids = [ob, getattr(ob.data, "shape_keys", None)]
    for owner in filter(None, ids):
        ad = owner.animation_data
        if not ad:
            continue
        if ad.action:
            slot = ad.action_slot
            print("active", owner.name, ad.action.name, slot.identifier if slot else None)
        for track in ad.nla_tracks:
            for strip in track.strips:
                if strip.type == 'CLIP' and strip.action:
                    slot = strip.action_slot
                    print("strip", owner.name, track.name, strip.action.name,
                          slot.identifier if slot else None, strip.frame_start, strip.frame_end,
                          ad.use_nla, track.mute, track.is_solo, strip.mute)
```

## Diagnose a pop, hitch or apparent lost animation

Inspect contact → passing pose → recovery. Compare positions at the first and last pose and the incoming/outgoing velocities across the seam. A duplicated endpoint is appropriate for a closed authoring range but can cause an extra hold in a repeating player. A uniform-speed check is not appropriate for a deliberately accented or easing action. Separate root trajectory from cyclic limb motion.

Compare source and reimport at **elapsed seconds**: `source_start + t * source_fps` versus `import_start + t * import_fps`, using effective fps (`fps / fps_base`). Evaluate subframes when rapid blinks or extremities matter. Matching integer samples can conceal interpolation changes between baked keys. A clip name, two identical rest poses or an undriven morph channel provides no evidence of motion. Check actual evaluated points, bone rotations or weights and a short sequence from the assembled asset.

## Optional bundled automation

[retarget.py](../../scripts/retarget.py) can show the mapping before writing an action; an explicit map is target-bone → source-bone. [bake_action.py](../../scripts/bake_action.py) bakes skeletal clips, can extract root motion and optionally bake synchronized morphs. [loop_check.py](../../scripts/loop_check.py) reports `loops`, `pops` and `hitches`; inspect before using its fix mode. [verify_export.py](../../scripts/verify_export.py) compares named clips to a reference at sampled **frame numbers**; it does not automatically align different frame rates. See [delivery checks](export-hints.md).

On two existing armatures, inspect the map before writing a retargeted take:

```bash
python3 scripts/run_in_blender.py --blend retarget.blend scripts/retarget.py -- --source Capture --target Actor --show-map
```
