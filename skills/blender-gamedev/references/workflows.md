# Game-asset practice and script index

Pick a row for the current task. For invocation, result fields and saving, see [Running the tools](cli.md); for API migrations, see the [version index](versions/index.md).

## Planning and runtime

| Task and practice guide | Bundled source |
|---|---|
| [Blender Python, scene context and shared helper](practices/bpy-runtime.md) | [_bpyx.py](../scripts/_bpyx.py), [run_in_blender.py](../scripts/run_in_blender.py), [env_report.py](../scripts/env_report.py) |
| [Headless conversion, scripted edits and reports across files](practices/batch-processing.md) | [batch_process.py](../scripts/batch_process.py) |
| [Scale, axes, naming, transforms and visibility](practices/scene-hygiene.md) | [scene_audit.py](../scripts/scene_audit.py) |
| [Compare the assembled asset with a reference at gameplay distance](practices/reference-matching.md) | [review_shots.py](../scripts/review_shots.py) |
| [Choose rendering and geometry constraints for the target style](practices/style-profiles.md) | [toon_setup.py](../scripts/toon_setup.py), [mesh_stats.py](../scripts/mesh_stats.py) |
| [Set triangle, slot, texture and VRAM budgets](practices/asset-budgets.md) | [mesh_stats.py](../scripts/mesh_stats.py) |

## Geometry and modular assets

| Task and practice guide | Bundled source |
|---|---|
| [Primitive assemblies, lathe, sweep, heterogeneous loft, surface wrap, catenary, SKIN and deform](practices/form-and-blockout.md) | [form_builder.py](../scripts/form_builder.py) |
| [Hard-surface stacks, guide booleans and continuous doubly curved SubD panels](practices/hardsurface-modeling.md) | [apply_stack.py](../scripts/apply_stack.py), [env_geo_ops.py](../scripts/env_geo_ops.py) |
| [Greedy voxel meshes, spline roads/rivers and Flow UVs, cliff/roof kits, SDF CSG and height stamps](practices/spline-voxel-and-terrain-kits.md) | [env_geo_ops.py](../scripts/env_geo_ops.py), [sculpt_ops.py](../scripts/sculpt_ops.py) |
| [Static Geometry Nodes: pipes, repeats, height masks and realization](practices/geometry-nodes-static.md) | [gn_builder.py](../scripts/gn_builder.py) |
| [Grid and 2.5D kits: test mating seams and T-junctions](practices/modular-kits.md) | [kit_check.py](../scripts/kit_check.py) |
| [RPG slots and seam locks, prop and weapon parts, sockets, dismemberment, exploded previews and Voronoi fracture](practices/part-separation.md) | [part_split.py](../scripts/part_split.py) |
| [Foliage cards, canopy normals, wind attributes and LODs](practices/foliage-cards.md) | [foliage_prep.py](../scripts/foliage_prep.py), [form_builder.py](../scripts/form_builder.py), [make_lods.py](../scripts/make_lods.py) |

## Characters, creatures and motion

| Task and practice guide | Bundled source |
|---|---|
| [Loomis heads, anatomical topology and headless sculpt prep](practices/sculpting-and-anatomy.md) | [head_builder.py](../scripts/head_builder.py), [sculpt_ops.py](../scripts/sculpt_ops.py) |
| [Fit game topology to a sculpt and preserve facial and joint loops](practices/retopology.md) | [auto_retopo.py](../scripts/auto_retopo.py) |
| [ARKit and viseme morphs, eyes, lashes, drivers and left/right splits](practices/facial-shapekeys.md) | [shapekeys.py](../scripts/shapekeys.py), [head_builder.py](../scripts/head_builder.py) |
| [Articulated bodies, human/animal deform rigs, rigid or smooth binding and stress poses](practices/rigging-and-skinning.md) | [body_builder.py](../scripts/body_builder.py), [rigify_build.py](../scripts/rigify_build.py), [bind_mesh.py](../scripts/bind_mesh.py), [rig_check.py](../scripts/rig_check.py), [stress_poses.py](../scripts/stress_poses.py) |
| [Creature anatomy and gait; six optional monster archetypes](practices/fantasy-creatures.md) | [creature_builder.py](../scripts/creature_builder.py), [rigify_build.py](../scripts/rigify_build.py), [stress_poses.py](../scripts/stress_poses.py), [loop_check.py](../scripts/loop_check.py) |
| [Fitted garments, static draping, pose-driven wrinkles and synchronized morphs](practices/clothing-and-drape.md) | [garment.py](../scripts/garment.py), [vat_and_impostor.py](../scripts/vat_and_impostor.py), [bake_action.py](../scripts/bake_action.py) |
| [Groom curves to tiered hair cards with strand atlases](practices/hair-cards.md) | [groom.py](../scripts/groom.py) |
| [Slotted Actions, retargeting, skeletal/morph clip baking and loop continuity](practices/animation-and-retargeting.md) | [retarget.py](../scripts/retarget.py), [bake_action.py](../scripts/bake_action.py), [loop_check.py](../scripts/loop_check.py) |
| [Vehicle/mech rigs, first-person viewmodel checks, cross-billboards and octahedral impostors, soft/rigid/dynamic VAT](practices/vat-impostors-and-mech-rigs.md) | [vat_and_impostor.py](../scripts/vat_and_impostor.py), [bake_action.py](../scripts/bake_action.py) |

## UVs and materials

| Task and practice guide | Bundled source |
|---|---|
| [UV seams and packing, atlas texel density, trim bands and lightmap UV2](practices/uv-layout.md) | [uv_pack.py](../scripts/uv_pack.py), [texel_density.py](../scripts/texel_density.py) |
| [Trim sheets, mesh decals, pixel palettes, anime face SDF, RGBA masks, scan de-lighting, atlas merge, tileable PBR, multiview paint and dual-UV detail](practices/advanced-texturing-and-trim.md) | [surface_workflows.py](../scripts/surface_workflows.py), [uv_pack.py](../scripts/uv_pack.py), [bake_maps.py](../scripts/bake_maps.py), [build_pbr_material.py](../scripts/build_pbr_material.py) |
| [Principled PBR, alpha, normal conventions, material masks and detail shaders](practices/pbr-materials.md) | [build_pbr_material.py](../scripts/build_pbr_material.py), [surface_workflows.py](../scripts/surface_workflows.py) |
| [Shared-material-safe wear, grime, dust and rust](practices/smart-wear-layers.md) | [smart_material.py](../scripts/smart_material.py) |
| [High-to-low and self-bakes, cages and ORM packing](practices/texture-baking.md) | [bake_maps.py](../scripts/bake_maps.py), [surface_workflows.py](../scripts/surface_workflows.py) |
| [Morph-preserving inverted hulls, smoothed normals and anime face shading](practices/npr-outlines.md) | [toon_setup.py](../scripts/toon_setup.py), [surface_workflows.py](../scripts/surface_workflows.py) |

## Optimization and delivery

| Task and practice guide | Bundled source |
|---|---|
| [LOD chains with morph transfer and object-motion sync](practices/lod-and-optimization.md) | [mesh_stats.py](../scripts/mesh_stats.py), [make_lods.py](../scripts/make_lods.py) |
| [Primitive collision and multi-convex decomposition](practices/collision-proxies.md) | [make_colliders.py](../scripts/make_colliders.py), [qa_check.py](../scripts/qa_check.py) |
| [Geometry, UV, weight and collider gates; material and animated review sheets](practices/asset-qa.md) | [qa_check.py](../scripts/qa_check.py), [review_shots.py](../scripts/review_shots.py) |
| [Export filters and clean-session round-trip checks for GLB/glTF and FBX](practices/export-hints.md) | [verify_export.py](../scripts/verify_export.py), [batch_process.py](../scripts/batch_process.py) |
