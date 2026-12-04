# Rig for the deformation that will ship

A control rig is a way to pose an asset. The deform skeleton, vertex weights, morphs and sampled clips are what a typical game importer consumes. A beautiful pose driven by Blender constraints or segmented B-Bones does not establish the same deformation with exported rigid bone segments and linear blend skinning (LBS).

## Place joints using motion, not bone names

Start in Edit Mode on the armature and align rest bones to the mesh. The local Y axis follows the bone; roll sets the axes for bending and twisting. Show bone axes and compare mirrored sides in local space. Place the shoulder pivot inside the humeral head, not at the tip of the shoulder silhouette. Allow the clavicle to lift with an overhead reach. Center the elbow near the hinge between the epicondyles and the knee behind the patella; use a slight rest bend if an IK solver needs a stable bend plane. The wrist rotates near the styloids; toes roll around the ball of the foot, not the ankle. Exact distances follow the subject's anatomy and stance. See [landmarks](sculpting-and-anatomy.md) and [edge flow](retopology.md).

For a mechanical linkage, place a rigid pivot at the hinge or guide axis, and attach the entire rigid piece to that bone (or parent to the bone). A smooth weight gradient along a metal latch makes it bend like rubber. A telescoping rod should translate or change its exposed length without scaling its surrounding bracket. Test the pivot with all constraints temporarily disabled on a copy; then test the coupled mechanism across its travel.

## Diagnose pivot, topology and weights separately

1. **Bind pose:** the mesh should remain stationary when the Armature modifier first targets a rig in rest position. If it jumps, check object transforms, parenting inverse, bind pose and double transforms before painting weights.
2. **A single bend:** rotate just the elbow. If the entire forearm arcs around empty space, correct the pivot. If a single spike follows the opposite hand, inspect cross-limb influences. If the inner skin buckles but its neighbors follow the right bones, slide the inner rings to make room or add a pose corrective. The outside of the joint needs length; additional loops with identical weights do not distribute a bend.
3. **Axial twist:** LBS averages transformed positions and can narrow the wrist like a twisted wrapper. Place a twist bone down the span, share axial rotation and distribute influence along the forearm, leaving the wrist crease free to hinge. Compare palm-up, palm-down and a flexed elbow. Blender's Preserve Volume or segmented B-Bones can mask a collapse a target renderer will show.
4. **Weight budget:** inspect weights only for deform bones; masks named for a sleeve are not skin influences. Normalize after pruning, preserve intentionally rigid regions and do not remove utility groups just to meet an export budget. Four influences is a common target, not a law of skinning. Re-test with the target's actual pruning and normalization.
5. **Clips and accessories:** check the game skeleton without the control rig supplying hidden motion, plus clothing and both variants of a socket. A pose library diagnoses the *observed* bends; it is not a walk, loop verdict or skin penetration measurement.

```python
import bpy
# Active skinned mesh in Object Mode; read the actual deform influences on its base vertices.
mesh = bpy.context.object
arm = mesh.find_armature()
if arm:
    deform = {b.name for b in arm.data.bones if b.use_deform}
    ids = {g.index for g in mesh.vertex_groups if g.name in deform}
    counts = [sum(g.group in ids and g.weight > 1e-4 for g in v.groups)
              for v in mesh.data.vertices]
    print("unweighted:", counts.count(0), "above four:", sum(n > 4 for n in counts))
```

For interchange, keep a deform skeleton with a clear root and bake the evaluated pose relative to its rest axes. A B-Bone's curved interpolation within Blender is not automatically another set of joints in a GLB. If the rig uses object scale or inherited shear, test a child pivot on reimport at an intermediate time. Bake synchronized object and shape-key channels to the appropriate action slots; see [animation and retargeting](animation-and-retargeting.md).

## Separate Rigify's layers of responsibility

A **metarig** defines rest proportions and rig types. Fit it before generating; generating again may replace control-rig edits. In the generated rig, artist controls drive mechanism bones (`MCH-`) and original-chain bones (`ORG-`); **`DEF-`** chains typically deform the mesh. These are roles, not a guarantee that every deform bone has the prefix. Use bone collections to show the controls for posing and reveal deform bones to debug; visibility is not an export filter. In 5.x these are collections, not the old numbered armature-layer mask. For delivery build/select the game deform skeleton, keep needed root/attachment ancestors and bake the evaluated control result onto it. Check one wrist in world space with the control rig removed and an accessory still attached. Copying only bones with visible controls usually exports the wrong hierarchy.

**B-Bones, volume and scale.** A multi-segment Blender B-Bone can bend and vary its local frame along a single bone; ordinary engine LBS blends a finite list of joint matrices. One exported joint cannot reconstruct those internal frames. For a twisting forearm use an explicit short chain of deform/twist joints and distributed weights, or a tested corrective morph; compare the mesh with Preserve Volume off to approximate the LBS failure. Four normalized weights do not preserve volume if they blend opposite rotations. Avoid driving squash with nonuniform scale on a rotating parent when children must stay rigid. A nonuniform scale followed by a rotated child produces **shear**: the transformed basis axes cease to be perpendicular. A quaternion plus diagonal scale cannot encode that matrix exactly in an animated TRS channel. Compare Inherit Scale Full, Aligned or Fix Shear in Blender, then test the **baked** child basis and pin positions at 45°, not just orthogonal endpoints. These settings change evaluation; none is an interchange guarantee.

**Correctives without executing Python drivers.** For a joint-corrective morph (JCM), sculpt the *residual* after weights and pivot are right. Drive it with a Transform Channel in **LOCAL_SPACE**, swing/twist around the bone's longitudinal **Y** axis: ROT_Y measures twist, ROT_X/Z a swing component. Do not choose “Euler Y” merely because the elbow looks vertical in world view. A built-in **SUM** driver with one transform variable and a keyed response curve needs no scripted expression or trusted-file autoexec. For flexion about local X from 0° to 90°, a linear driver curve maps 0 radians → 0, π/2 → 1, with constant extrapolation. Reverse the sign for the opposite bend rather than applying the same unsigned correction on both sides.

On a disposable skinned mesh with a sculpted relative key named `ElbowFix` and a deform bone named `forearm.L`, this adds the native response; do not replace an existing artist driver in place.

```python
import bpy, math
mesh = bpy.context.object
arm = mesh.find_armature()
key = mesh.data.shape_keys.key_blocks["ElbowFix"]
fc = key.driver_add("value")
for modifier in list(fc.modifiers):
    fc.modifiers.remove(modifier)
fc.keyframe_points.clear()  # discard any identity mapping, including the point at one radian
fc.driver.type = 'SUM'
v = fc.driver.variables.new()
v.type = 'TRANSFORMS'
t = v.targets[0]
t.id, t.bone_target = arm, "forearm.L"
t.transform_space, t.rotation_mode, t.transform_type = 'LOCAL_SPACE', 'SWING_TWIST_Y', 'ROT_X'
for radians, weight in [(0, 0), (math.pi / 2, 1)]:
    fc.keyframe_points.insert(radians, weight).interpolation = 'LINEAR'
fc.extrapolation = 'CONSTANT'
fc.update()
```

Rotate just that bone to 0°, 45° and 90°: expect approximately 0, 0.5 and 1. Twist the forearm separately to check the chosen swing channel. A working Blender driver will not travel as executable logic in glTF/FBX; sample **Key weights as well as bone transforms** into the target clip, then compare both at matched seconds. A posed joint can look improved even though a delivered weights channel is missing.

## Optional bundled automation

- [body_builder.py](../../scripts/body_builder.py) is an optional A-pose prototype, not a prerequisite for rigging. Its knees and elbows use shaped continuous rings, not pole fans. Lock mode reports the actual matched boundary clusters as `stitch_head.locked_pairs`; zero is not a verified join. In lock mode a keyed head's bottom cap is opened in Edit Mode on Basis so Blender remaps all the expression keys together. Compare the count against both rim counts and re-test the blink; a partial match is not a sealed ring. Welding a compatible generated head consumes that head; do not stitch a supplied character by name in a populated user scene.
- [rigify_build.py](../../scripts/rigify_build.py) adds/fits a metarig, can generate controls, and can extract a deform skeleton. Fitting does not paint weights. [bind_mesh.py](../../scripts/bind_mesh.py) supports automatic, voxel-proxy, envelope and empty-group binding. Automatic binding can fall back when more than 2% of vertices lack weights; proxy fallback is skipped on multi-user mesh data. Inspect the resulting rig modifier and deform groups.
- [rig_check.py](../../scripts/rig_check.py) audits and optionally cleans weights. [stress_poses.py](../../scripts/stress_poses.py) creates a temporary test action for recognized humanoid/creature bones and can restore its session with `--clear`. Inspect the posed mesh and joints yourself. For a custom skeleton use explicit poses appropriate to it.

Inspect an existing skin before requesting a fix:

```bash
python3 scripts/run_in_blender.py --blend actor.blend scripts/rig_check.py -- --armature GAME_RIG_Actor --meshes SK_Actor
```
