---
name: blender-gamedev
description: >-
  Blender 5.3+ and 3D/2.5D game modeling guidance and asset production.
  Use to explain modeling mechanisms, choose between designs or diagnose topology,
  subdivision pinching, shading, deformation, UVs, texture baking or export discrepancies,
  even when no file or script is requested. Also use to create, repair, animate and
  inspect characters, creatures, props and modular environments for gameplay.
  Not for offline Cycles look development or film rendering, compositing, VSE, archviz,
  shot VFX, world-scale set dressing, Blender add-on development or engine programming.
license: MIT
---

# Blender game modeling

**A. Explain, compare or diagnose.** Answer the question without launching Blender or a bundled tool by default. Start with the mechanism; show the practical pattern, when it applies and when it doesn't, the likely trap, and a small **native Blender operation or plain bpy/bmesh example** that exposes the difference. For a diagnosis, distinguish the observation from a suspected cause and give a reversible comparison with an expected result. If you cannot see the mesh, say which view, pose or stack toggle would discriminate between causes; do not claim to have inspected it.

**B. Make, repair or verify an asset.** Start from the requested use, reference, camera distance and deliverables. For revisions, inspect and preserve the supplied work. Choose interactive tools, Blender Python or optional bundled automation to suit the asset; a preset is not a design requirement. Inspect the result at gameplay scale. For moving or interchangeable parts, check intermediate poses and the assembled join. Report what was actually saved, measured and seen; execution success alone is not acceptance.

**Headless Python boundary.** Use headless `bpy`/`bmesh` for hard-surface props, modular kits, retopology/decimation, UV and texture repair, PBR wiring, rigging and animation, baking, QA and engine export. Do not build expressive or sculpturally demanding organic characters, faces or creatures from scratch out of procedural primitives, and do not overwrite a higher-detail sculpted or generated source mesh with a faceted procedural rebuild. Preserve the existing mesh with localized edits, or start from an artist sculpt or an image generation tool → Image-to-3D base mesh and post-process and rig it in Blender.

**Set the assumptions that change the answer.** Target Blender 5.3+; the version guides cover **4.x–5.3** migration, and the checked runtime is **5.3.0**. Prefer 5.3.1 where available: it [fixes 5.3.0 problems](references/versions/5.3.md#fixed-in-531) with Cycles persistent data, rotation conversion and driven shape keys. For later releases check the official release notes before assuming an API or default. State the engine/importer, format (GLB/glTF vs FBX), platform/budget and closest game-camera distance or projected size. Branch on the target: Unreal’s usual DirectX tangent normals use **−Y**, Unity/Godot/glTF usually **+Y** (OpenGL); check whether the importer already converts them. Unreal FBX `UCX_` names, Unity Mesh Collider components and Godot collision suffixes are not interchangeable; use the target cooker’s limits. Use the supplied dimensions, view and files. If unspecified, a design explanation can proceed with explicit working assumptions (e.g. one metre per unit, 1080p, a prop 2 m away and GLB for interchange); don't silently assume the same limits for a first-person hero and a mobile background prop. Ask only if the choice would change what must be built or delivered.

## Route by the symptom

| If the problem looks like this… | Start here |
|---|---|
| It matches the front image but not the orbit; the sprite/low-poly read disappears at game size | [Reference and camera matching](references/practices/reference-matching.md) · [Style and representation](references/practices/style-profiles.md) |
| A tube twists, a broad edit dents the form, or the bevel vanishes after a cut | [Edit Mode, blockout and curves](references/practices/form-and-blockout.md) · [Hard surfaces, FWN and SubD](references/practices/hardsurface-modeling.md) |
| A brush eats a thin lid; a mouth ring spirals or pinches at half-smile | [Sculpt Mode and anatomical landmarks](references/practices/sculpting-and-anatomy.md) · [Retopology and facial loop map](references/practices/retopology.md) · [Expression deltas and contacts](references/practices/facial-shapekeys.md) |
| A wrist collapses, paws slip, or the cloth folds stay engraved through a bend | [Skinning and corrective drivers](references/practices/rigging-and-skinning.md) · [Creature form and movement](references/practices/fantasy-creatures.md) · [Cloth support and seven folds](references/practices/clothing-and-drape.md) |
| Hair flickers, or leaves go black from below and all flutter in phase | [Hair card tiers](references/practices/hair-cards.md) · [Foliage normals and wind](references/practices/foliage-cards.md) |
| A variant floats, the tenth wall drifts off-grid, or the roof/river breaks at the corner | [Part separation and sockets](references/practices/part-separation.md) · [Modular mating tests](references/practices/modular-kits.md) · [Splines, voxels and terrain](references/practices/spline-voxel-and-terrain-kits.md) |
| A procedural fence exports empty, scale changes on a child, or a setting vanished in 5.x | [Static Geometry Nodes](references/practices/geometry-nodes-static.md) · [Scene transforms and hygiene](references/practices/scene-hygiene.md) · [Version and API differences](references/versions/index.md) |
| A checker stretches, a bevel inverts under light, or a label bleeds at a distant mip | [UV layout and density](references/practices/uv-layout.md) · [Tangent baking and padding](references/practices/texture-baking.md) · [Trims, decals and pixel palettes](references/practices/advanced-texturing-and-trim.md) |
| Gold looks like plastic, wear leaks through a wall, or an outline tints the base | [PBR and ORM wiring](references/practices/pbr-materials.md) · [Wear-layer masks](references/practices/smart-wear-layers.md) · [NPR outline data](references/practices/npr-outlines.md) |
| A retarget jumps, a blink vanishes on reimport, or wheels/VAT stutter between frames | [Animation, slots and retargeting](references/practices/animation-and-retargeting.md) · [Mechanical rigs, VAT and impostors](references/practices/vat-impostors-and-mech-rigs.md) · [Export and matched-time checks](references/practices/export-hints.md) |
| A seam pops at distance, texture memory is high, or an open arch blocks the player | [LOD strategy](references/practices/lod-and-optimization.md) · [Asset budgets](references/practices/asset-budgets.md) · [Collision proxies](references/practices/collision-proxies.md) |
| The check “succeeded” but a part is missing; a background edit didn't persist | [QA scope and visual evidence](references/practices/asset-qa.md) · [Blender Python and context](references/practices/bpy-runtime.md) · [Batch processing](references/practices/batch-processing.md) · [CLI, saves and results](references/cli.md) |

**Handoff:** author the Blender asset, portable maps, proxies, motion and the data contract a receiver needs. A Cycles *bake for a game map* is in scope; offline film/lookdev, compositing, VSE, archviz, shot VFX, world-scale set dressing and add-on development are not. Specify wind/outline/VAT decoding, collision naming and verification criteria where relevant; implementing an engine shader or physics system and certifying game FPS are separate from a Blender reimport. Keep untested integration explicit.

[Optional script index](references/workflows.md) · [Third-party notices](THIRD_PARTY_LICENSES.md)
