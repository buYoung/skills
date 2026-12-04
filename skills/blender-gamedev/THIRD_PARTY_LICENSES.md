# Third-Party Licenses

This MIT-licensed package combines local Blender engineering with adaptations of two MIT-licensed projects. The file map distinguishes Python implementation lineage from reference material. Adapted files also contain local changes: the shared runtime and launcher in particular are **not exclusively original**. Both upstream notices are reproduced below.

## Scope of Upstream Attributions

| Upstream Project | Source Repository | Adapted Scope in `blender-gamedev` |
|---|---|---|
| `blender-skills` | `https://github.com/EL4CTEO/blender-skills` | Headless CLI / live MCP execution model and refactored modifier, UV, bake, material, rigging, animation, LOD, and scene-audit script workflows |
| `arjun988-blender-skills` | `https://github.com/arjun988/blender-skills` | Engine-agnostic polycount/VRAM budget baselines, visual reference-matching rubric structure, and static asset QA checklist categories |

## Python file map (41 files)

Each row covers one distributed Python file. “Original package implementation” describes the implementation here, not ownership of Blender APIs, file formats, mathematical methods or engine naming conventions. The [EL4CTEO source tree](https://github.com/EL4CTEO/blender-skills/tree/71f20f214239fa50b39b5a5fce7bc374899c9848) provides the script and workflow lineage below. The [arjun988 source tree](https://github.com/arjun988/blender-skills/tree/904f095d8f36a6e72adaebb08d07f884a074743d) supplies reference material, particularly budget tables, a visual comparison rubric and QA categories; it is not a second set of 41 vendored scripts. The Blender version guides and revision checks are local documentation.

| Local file | Implementation or adaptation |
|---|---|
| [_bpyx.py](scripts/_bpyx.py) | EL4CTEO adaptation · [upstream file](https://github.com/EL4CTEO/blender-skills/blob/71f20f214239fa50b39b5a5fce7bc374899c9848/shared/_bpyx.py) · shared CLI and Blender API helper |
| [apply_stack.py](scripts/apply_stack.py) | EL4CTEO adaptation · [upstream file](https://github.com/EL4CTEO/blender-skills/blob/71f20f214239fa50b39b5a5fce7bc374899c9848/skills/blender-hardsurface-modeling/scripts/apply_stack.py) |
| [auto_retopo.py](scripts/auto_retopo.py) | EL4CTEO adaptation · [upstream file](https://github.com/EL4CTEO/blender-skills/blob/71f20f214239fa50b39b5a5fce7bc374899c9848/skills/blender-retopology-uv/scripts/auto_retopo.py) |
| [bake_action.py](scripts/bake_action.py) | EL4CTEO adaptation · [upstream file](https://github.com/EL4CTEO/blender-skills/blob/71f20f214239fa50b39b5a5fce7bc374899c9848/skills/blender-animation/scripts/bake_action.py) |
| [bake_maps.py](scripts/bake_maps.py) | EL4CTEO adaptation · [upstream file](https://github.com/EL4CTEO/blender-skills/blob/71f20f214239fa50b39b5a5fce7bc374899c9848/skills/blender-texture-baking/scripts/bake_maps.py) |
| [batch_process.py](scripts/batch_process.py) | EL4CTEO adaptation · [upstream file](https://github.com/EL4CTEO/blender-skills/blob/71f20f214239fa50b39b5a5fce7bc374899c9848/skills/blender-pipeline-automation/scripts/batch_process.py) |
| [bind_mesh.py](scripts/bind_mesh.py) | EL4CTEO adaptation · [upstream file](https://github.com/EL4CTEO/blender-skills/blob/71f20f214239fa50b39b5a5fce7bc374899c9848/skills/blender-character-rigging/scripts/bind_mesh.py) |
| [body_builder.py](scripts/body_builder.py) | Original package implementation · Parametric body cage, head assembly and seam correspondence |
| [build_pbr_material.py](scripts/build_pbr_material.py) | EL4CTEO adaptation · [upstream file](https://github.com/EL4CTEO/blender-skills/blob/71f20f214239fa50b39b5a5fce7bc374899c9848/skills/blender-pbr-materials/scripts/build_pbr_material.py) |
| [creature_builder.py](scripts/creature_builder.py) | Original package implementation · Creature forms, skeletons and motion |
| [env_geo_ops.py](scripts/env_geo_ops.py) | Original package implementation · Voxel, spline, panel, relief and terrain construction |
| [env_report.py](scripts/env_report.py) | EL4CTEO adaptation · [upstream file](https://github.com/EL4CTEO/blender-skills/blob/71f20f214239fa50b39b5a5fce7bc374899c9848/skills/blender-core/scripts/env_report.py) |
| [foliage_prep.py](scripts/foliage_prep.py) | Original package implementation · Canopy normal transfer and wind encoding |
| [form_builder.py](scripts/form_builder.py) | Original package implementation · Form construction and deformation |
| [garment.py](scripts/garment.py) | EL4CTEO adaptation · [upstream file](https://github.com/EL4CTEO/blender-skills/blob/71f20f214239fa50b39b5a5fce7bc374899c9848/skills/blender-clothing/scripts/garment.py) |
| [gn_builder.py](scripts/gn_builder.py) | EL4CTEO adaptation · [upstream file](https://github.com/EL4CTEO/blender-skills/blob/71f20f214239fa50b39b5a5fce7bc374899c9848/skills/blender-geometry-nodes/scripts/gn_builder.py) |
| [groom.py](scripts/groom.py) | EL4CTEO adaptation · [upstream file](https://github.com/EL4CTEO/blender-skills/blob/71f20f214239fa50b39b5a5fce7bc374899c9848/skills/blender-hair-grooming/scripts/groom.py) |
| [head_builder.py](scripts/head_builder.py) | Original package implementation · Parametric head, feature windows and expression geometry |
| [kit_check.py](scripts/kit_check.py) | EL4CTEO adaptation · [upstream file](https://github.com/EL4CTEO/blender-skills/blob/71f20f214239fa50b39b5a5fce7bc374899c9848/skills/blender-environment-kits/scripts/kit_check.py) |
| [loop_check.py](scripts/loop_check.py) | EL4CTEO adaptation · [upstream file](https://github.com/EL4CTEO/blender-skills/blob/71f20f214239fa50b39b5a5fce7bc374899c9848/skills/blender-animation/scripts/loop_check.py) |
| [make_colliders.py](scripts/make_colliders.py) | Original package implementation · Primitive fitting and concavity-driven compound hull generation; see arjun988 collision conventions, not a vendored Python module |
| [make_lods.py](scripts/make_lods.py) | EL4CTEO adaptation · [upstream file](https://github.com/EL4CTEO/blender-skills/blob/71f20f214239fa50b39b5a5fce7bc374899c9848/skills/blender-game-optimization/scripts/make_lods.py) |
| [mesh_stats.py](scripts/mesh_stats.py) | EL4CTEO adaptation · [upstream file](https://github.com/EL4CTEO/blender-skills/blob/71f20f214239fa50b39b5a5fce7bc374899c9848/skills/blender-game-optimization/scripts/mesh_stats.py); local checks/limits also draw on arjun988 reference material |
| [part_split.py](scripts/part_split.py) | Original package implementation · Part interfaces, splitting and seam locking |
| [qa_check.py](scripts/qa_check.py) | EL4CTEO adaptation · [upstream file](https://github.com/EL4CTEO/blender-skills/blob/71f20f214239fa50b39b5a5fce7bc374899c9848/skills/blender-asset-qa/scripts/qa_check.py); local checks/limits also draw on arjun988 reference material |
| [retarget.py](scripts/retarget.py) | EL4CTEO adaptation · [upstream file](https://github.com/EL4CTEO/blender-skills/blob/71f20f214239fa50b39b5a5fce7bc374899c9848/skills/blender-animation/scripts/retarget.py) |
| [review_shots.py](scripts/review_shots.py) | EL4CTEO adaptation · [upstream file](https://github.com/EL4CTEO/blender-skills/blob/71f20f214239fa50b39b5a5fce7bc374899c9848/skills/blender-asset-qa/scripts/review_shots.py) |
| [rig_check.py](scripts/rig_check.py) | EL4CTEO adaptation · [upstream file](https://github.com/EL4CTEO/blender-skills/blob/71f20f214239fa50b39b5a5fce7bc374899c9848/skills/blender-character-rigging/scripts/rig_check.py) |
| [rigify_build.py](scripts/rigify_build.py) | EL4CTEO adaptation · [upstream file](https://github.com/EL4CTEO/blender-skills/blob/71f20f214239fa50b39b5a5fce7bc374899c9848/skills/blender-character-rigging/scripts/rigify_build.py) |
| [run_in_blender.py](scripts/run_in_blender.py) | EL4CTEO adaptation · [upstream file](https://github.com/EL4CTEO/blender-skills/blob/71f20f214239fa50b39b5a5fce7bc374899c9848/skills/blender-core/scripts/run_in_blender.py) · host launcher |
| [scene_audit.py](scripts/scene_audit.py) | EL4CTEO adaptation · [upstream file](https://github.com/EL4CTEO/blender-skills/blob/71f20f214239fa50b39b5a5fce7bc374899c9848/skills/blender-scene-setup/scripts/scene_audit.py) |
| [sculpt_ops.py](scripts/sculpt_ops.py) | EL4CTEO adaptation · [upstream file](https://github.com/EL4CTEO/blender-skills/blob/71f20f214239fa50b39b5a5fce7bc374899c9848/skills/blender-sculpting/scripts/sculpt_ops.py) |
| [shapekeys.py](scripts/shapekeys.py) | EL4CTEO adaptation · [upstream file](https://github.com/EL4CTEO/blender-skills/blob/71f20f214239fa50b39b5a5fce7bc374899c9848/skills/blender-facial-shapekeys/scripts/shapekeys.py) |
| [smart_material.py](scripts/smart_material.py) | EL4CTEO adaptation · [upstream file](https://github.com/EL4CTEO/blender-skills/blob/71f20f214239fa50b39b5a5fce7bc374899c9848/skills/blender-texturing/scripts/smart_material.py) |
| [stress_poses.py](scripts/stress_poses.py) | EL4CTEO adaptation · [upstream file](https://github.com/EL4CTEO/blender-skills/blob/71f20f214239fa50b39b5a5fce7bc374899c9848/skills/blender-character-rigging/scripts/stress_poses.py) |
| [surface_workflows.py](scripts/surface_workflows.py) | Original package implementation · Surface maps, palettes, atlases and masks |
| [texel_density.py](scripts/texel_density.py) | EL4CTEO adaptation · [upstream file](https://github.com/EL4CTEO/blender-skills/blob/71f20f214239fa50b39b5a5fce7bc374899c9848/skills/blender-retopology-uv/scripts/texel_density.py) |
| [toon_setup.py](scripts/toon_setup.py) | EL4CTEO adaptation · [upstream file](https://github.com/EL4CTEO/blender-skills/blob/71f20f214239fa50b39b5a5fce7bc374899c9848/skills/blender-stylized-npr/scripts/toon_setup.py) |
| [uv_pack.py](scripts/uv_pack.py) | EL4CTEO adaptation · [upstream file](https://github.com/EL4CTEO/blender-skills/blob/71f20f214239fa50b39b5a5fce7bc374899c9848/skills/blender-retopology-uv/scripts/uv_pack.py) |
| [vat_and_impostor.py](scripts/vat_and_impostor.py) | Original package implementation · Mechanical rigs, impostor capture and VAT baking/decoding checks |
| [verify_export.py](scripts/verify_export.py) | Original package implementation · Reimport inventory and sampled parity |

---

## `blender-skills` (`EL4CTEO/blender-skills` — adapted scripts and execution workflows)

```text
MIT License

Copyright (c) 2026 EL4CTEO

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

---

## `arjun988-blender-skills` (`arjun988/blender-skills` — adapted reference tables and checklists)

```text
MIT License

Copyright (c) 2026 blender-skills contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
