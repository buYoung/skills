# Verify what the game receives

Treat the editable Blender scene and the interchange file as different artifacts. Make a short delivery list: render assembly, optional attachment nodes, skeleton, named clips and morphs, required UVs/materials, LOD pairs, collision pieces and external dependencies. Keep authoring helpers out. Decide what should be visible in the default scene if the file carries alternatives. A target that loads every glTF scene at once can display mutually exclusive variants together.

## GLB/glTF vs. FBX

- **Static geometry:** agree on axes, unit conversion and pivots. Evaluate geometry as intended, keep triangles/tangent normals consistent with the bake, and inspect transforms on parented parts. The same position may be exported multiple times for distinct UVs or normals. Counting imported vertices is not enough to diagnose a surface mismatch.
- **Materials:** glTF documents metal/roughness inputs, UV channels and sampler state. Verify the material's connected textures, color/data interpretation, alpha mode, sidedness, unlit extensions and any nearest sampler actually required. A source-side “Closest” is not a universal promise in FBX; configure point filtering in the receiving material. Separate .gltf includes dependent buffers/images; moving only its JSON breaks the asset. Check required extensions if compressing geometry or textures ([5.3 delta](../versions/5.3.md)).
- **Skin/morphs:** Blender modifiers, drivers and control rigs are not a portable skeleton. Bake deform transforms and weights at appropriate intervals, preserve slot bindings on each animated owner and avoid applying constructive modifiers in a way that drops shape keys. For FBX check scale on the imported root, optional leaf bones, selected objects, NLA muting and which takes exported. Test one extreme pose on the reimport, not just bone names.
- **Time:** glTF animation keys use seconds. An importer may reconstruct frame numbers using a different scene FPS or start offset. Compare elapsed seconds from the first key of each clip; sample a sharp blink or moving tip at fractional times. Identical frame numbers can falsely fail a valid retimed clip, and matching endpoint poses can hide a lost middle expression.

**Native check.** In a separate Blender session reimport the file, inspect the Outliner and material images, select one clip at a time and compare evaluated world coordinates, orientations and facial weights against their reference changes. Use the same camera/projection for a material render. This small snippet in a loaded scene samples a noninteger frame without truncating the requested time:

```python
import bpy, math
sc = bpy.context.scene
start, seconds = 1.0, 0.35  # replace start with this clip's first frame
f = start + seconds * sc.render.fps / sc.render.fps_base
previous = (sc.frame_current, sc.frame_subframe)
try:
    sc.frame_set(math.floor(f), subframe=f - math.floor(f))
    print(sc.frame_current_final, bpy.context.object.matrix_world.translation[:])
finally:
    sc.frame_set(previous[0], subframe=previous[1])
```

## Use a witness that will reveal a conversion error

Build a one-metre asymmetric reference, a marked forward face and an offset socket. Blender is Z-up, glTF is right-handed Y-up in metres; an exporter performs the basis change. A receiving editor may display centimetres or a rotated root and still place all world vertices correctly. Don't add a compensating −90° rotation or 100× scale to both mesh and exporter until you have measured the imported dimension **and direction**. In an FBX pipeline agree on unit scale, forward/up, leaf bones, deform-only export, selected hierarchy and baked actions with the importer. A negative scale can flip winding, and a rotated child of a scaled parent can carry shear that ordinary animated TRS does not express. Check one off-axis point in an intermediate pose.

Write a tiny inventory for the published artifact: one render assembly with expected parts, socket names/transforms, each LOD's actual triangle count, morph owner plus range of nonzero weights, clips with **seconds** and distinct motion, proxies and per-primitive materials. In a GLB, inspect the default scene and alternatives, primitive attributes (POSITION, normals, TEXCOORD_n, COLOR_n or custom semantics), material texture indices and samplers. For example, nearest magnification in glTF is **9728**; don't confuse `minFilter` mip variants with `magFilter`. Packed ORM needs both occlusion and metallic-roughness bindings. For FBX verify textures beside the file or actually embedded; path strings in a material do not imply image bytes were delivered.

**Run a falsifiable comparison.** If both clips start at frame 1, at 0.35 seconds a 24 fps reimport should sample **9.4**, a 30 fps source **11.5**. Compare world position, local rotation or key weight at those two times and check another subframe near the fastest change. Normalize quaternion sign before comparing rotations; q and −q represent the same orientation. Define a world-unit tolerance, e.g. 1 mm on a human-scale mating part, and a separate dimensionless tolerance for morph weights. A 0.05 weight difference is not 0.05 metres. If bounds agree but a hand clips, compare corresponding bone tips or evaluated vertices instead of only the bounds. Reopen from the **delivery folder without working-source fallback paths**, and treat the engine import preset, shader, cooked collision and switching behavior as a handoff until observed on target.

## Optional bundled automation

[batch_process.py](../../scripts/batch_process.py) can convert and filter LODs/colliders/helpers in a disposable process. It applies modifiers by default (`export_apply=True` for GLB/glTF, `use_mesh_modifiers=True` for FBX). When that drops shape keys, the conversion still succeeds and the file's record lists the mesh under `warnings`: Bevel or Triangulate causes it in both formats, Weighted Normal only in FBX, and an Armature modifier alone in neither. `--set export_apply=false` or, for FBX, `--set use_mesh_modifiers=false` keeps the morphs but leaves those modifiers out of the exported mesh. Confirm the result with `--expect-morphs`. [verify_export.py](../../scripts/verify_export.py) accepts GLB/glTF, FBX and OBJ/USD-family import paths. Compare named clips **with a reference** for sampled motion; without a reference the presence of a name isn't motion parity. Its default sample is start/middle/end and explicit frames are integers. It does **not** align two scene time bases automatically. Compare intended texture slots to the imported material; an empty list of missing files does not guarantee every intended map exists. Inspect the published reimport visually and report target-engine behavior as unverified unless actually tested.

```bash
python3 scripts/run_in_blender.py scripts/verify_export.py -- --file out/hero.glb --reference-blend hero.blend --expect-objects SK_Hero --expect-clips Idle Reach --expect-uvs 1
```
