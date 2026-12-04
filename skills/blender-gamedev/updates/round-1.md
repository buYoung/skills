# Domain-first revision — first review

This is a record of this revision, not the package index or a certification of every Blender feature. For current guidance start at [the entry point](../SKILL.md). The [verification receipt](round-1-checks.json) records the tested source hashes, command arguments, results and scope.

## Instruction and API decisions

- Conceptual and diagnostic requests now start with mechanisms, choices, failure modes and native Blender examples. Executing work is a distinct route. All practice guides are directly linked. The guides separate the native workflow from optional bundled automation; the [CLI guide](../references/cli.md) owns invocation and persistence.
- The detailed concepts include interactive cage editing, stack dependencies and bevel miters, SubD intersections and pole redirection, curve sampling, sculpting resolution and brush decisions, anatomy in motion, and fabric tension and fold families. The [facial loop map](../references/practices/retopology.md#facial-loop-map-canonical-layout-guidance-not-a-generator-specification) describes a design target, not a generated guarantee.
- No generator geometry was changed to make a prose claim true. Head construction, knee/elbow ring spacing, the wrist transition and the height-stamp path are described as implemented. One returned count **was** wrong: the body stitcher read a different key from the one returned by seam locking. The public `locked_pairs` field now propagates the measured `seam_pairs_locked` count.
- **Direct Python/MCP migration:** remove `save=` from single-scene calls and use explicit Blender saving after inspecting the result. Misspellings are errors, not ignored extra options. CLI flags and their defaults are unchanged: the wrapper consumes the optional save path before invoking the tool. Batch's existing background `save_to` / `--save-to` path remains separate.
- The older shipped review reports and PNG/GIF galleries were removed instead of presenting their inventories or pictures as current evidence. The two upstream MIT notices remain intact in [the attribution file](../THIRD_PARTY_LICENSES.md).

## Source cross-check: every Blender-side tool

These are distinctions checked against the dispatcher, API or underlying implementation. The representative **executed** case for each row is in the receipt; reviewing a branch does not mean it was run on every input.

| Tool | What the guide must and must not imply |
|---|---|
| [apply_stack](../scripts/apply_stack.py) | Mid-poly is the default; render aliases high-poly. Bevel uses outer ARC; the parser does not offer an inner miter or width-type switch. Guide normals affect shading, not shape. |
| [auto_retopo](../scripts/auto_retopo.py) | QuadriFlow and decimate use nearest-surface Shrinkwrap with no maximum-distance check. Planar dissolve respects delimiters; the requested triangle target is not an exact promise. |
| [bake_action](../scripts/bake_action.py) | Listing actions does not bake them. Skeletal and optional per-Key morph channels are different; root extraction and track muting are explicit choices. |
| [bake_maps](../scripts/bake_maps.py) | Self and selected-to-active paths have different default map sets; a low mesh needs UVs. Missing packed ORM inputs can be constants, not baked measurements. |
| [batch_process](../scripts/batch_process.py) | Background only. Conversion and child script execution differ; CLI streams, Python defaults to records in a list. Saving modified child copies tests child execution, not geometry acceptance. |
| [bind_mesh](../scripts/bind_mesh.py) | Four named methods; auto's proxy fallback depends on unweighted count and sharing. Empty groups and rigid islands do not mean automatic smooth skin weights. |
| [body_builder](../scripts/body_builder.py) | Three contiguous 12-vertex knee/elbow rings with positional shaping, not pole fans. The 3-to-1 helper is used at the wrist/palm. Welding and modular locking are distinct. |
| [build_pbr_material](../scripts/build_pbr_material.py) | Presets vs. suffix/prefix-matched texture sets; ORM supersedes separate components. Linear is the interpolation default, not a palette/point default. |
| [creature_builder](../scripts/creature_builder.py) | Six families with family-specific variants; defaults to rigged, animated dragon. A generated loop or grounded rest mesh is not proof of contact during motion. |
| [env_geo_ops](../scripts/env_geo_ops.py) | Seven dispatch paths. Greedy meshing merges like exposed faces per slice of a 3D grid. Height stamp uses the first resolved mesh or creates a specimen; many other ops generate kits. |
| [env_report](../scripts/env_report.py) | Environment, devices, add-ons and scene inventory. No tool options or asset verdict. |
| [foliage_prep](../scripts/foliage_prep.py) | Existing cards, named canopy or analytical dome; optional wind data, not a tree generator or runtime wind simulation. |
| [form_builder](../scripts/form_builder.py) | Eight construction/deformation modes. A heterogeneous loft uses successive stations; surface wrap projects to a host whereas catenary solves a free cable. |
| [garment](../scripts/garment.py) | Body-region shell, optional subdivision/settled drape, then thickness before morph transfer. Rim-only default is distinct from full lining. Penetration is scope/pose dependent. |
| [gn_builder](../scripts/gn_builder.py) | Describe needs no graph spec; Python spec is a dict or path. Attach, evaluate and realize are not synonyms. Inputs use interface identifiers. |
| [groom](../scripts/groom.py) | Source and cards are mutually exclusive stages. Cards require a curves object; omitting the tier selects volume settings, not all tiers. |
| [head_builder](../scripts/head_builder.py) | Builds a mirrored 19 × 13 half-grid with four inset feature windows. Neither a nasolabial ring nor a gonion loop is constructed as a dedicated path. Demo motion is opt-in. |
| [kit_check](../scripts/kit_check.py) | Arch and tile footprints differ. Mating results apply to the tested pairs; no pairs checked is not seam proof. |
| [loop_check](../scripts/loop_check.py) | Slot-dependent pose/velocity seam, explicit frames or slot range. Verdict is `loops`, not a generic `pass`, nor a contact assessment. |
| [make_colliders](../scripts/make_colliders.py) | Auto, primitive, convex and decomposition paths. Limits on hull count/vertices do not test traversal or engine cooking. |
| [make_lods](../scripts/make_lods.py) | Default ratios are relative to source; source cleanup, normal transfer and keeping morphs are separate choices. Index-dependent modifier state cannot simply be copied to a new topology. |
| [mesh_stats](../scripts/mesh_stats.py) | Uses evaluated triangles, face-assigned materials, reachable images and maximum deform bone count. Split vertices/draws/VRAM are estimates; budget verdict needs an explicit tier. |
| [part_split](../scripts/part_split.py) | Nine modes plus an attachment shortcut. `lock_seams` returns matched cluster count and maximum gap for the evaluated pose; no matches can yield zero gap. |
| [qa_check](../scripts/qa_check.py) | Profiles set different severities. BVH guard can return incomplete; exact UV clipping has independent size limits. A decal needs a host for an offset measurement. |
| [retarget](../scripts/retarget.py) | Explicit maps run target → source. Showing a map does not write an action; rest calibration and in-place translation are separate concerns. |
| [review_shots](../scripts/review_shots.py) | A frame samples the current animation. Modes and camera views produce files, not a visual grade. |
| [rig_check](../scripts/rig_check.py) | Rig structure and bound deform groups; a game profile and cleanup do not guarantee a natural bend or correct motion. |
| [rigify_build](../scripts/rigify_build.py) | Add, fit, generate controls and extract game bones are distinct operations; none by itself paints the asset's skin. |
| [scene_audit](../scripts/scene_audit.py) | Inventory by default. Purge/path fixes affect the file. Keyed/driven mesh rotation-scale can refuse the combined fix before edits. |
| [sculpt_ops](../scripts/sculpt_ops.py) | Ordered object-level operations, including `height_stamp`/`stamp` delegated to the environment tool per target. Not a headless brush engine. |
| [shapekeys](../scripts/shapekeys.py) | Creating named slots does not sculpt deltas. Splitting uses the relative key; reporting need not create Basis. |
| [smart_material](../scripts/smart_material.py) | Reversible procedural layers, material-user isolation, optional textures/bake. Shader presence isn't portable wear in the delivery. |
| [stress_poses](../scripts/stress_poses.py) | Recognized bones yield a temporary action and role coverage; clear restores its session. It does not measure a modular seam or grade locomotion. |
| [surface_workflows](../scripts/surface_workflows.py) | Ten ops with different inputs. Pixel3D snaps vertices; named multiview images are positional with synthetic fallback. Atlas merging separates incompatible materials. |
| [texel_density](../scripts/texel_density.py) | Inspection without a target density; equalizing and packing are conditional. Fit within the tile does not mean overlap-free. |
| [toon_setup](../scripts/toon_setup.py) | Positive thickness defaults to mesh hull, live Solidify is opt-in. Encoding extrusion normals alone supplies no engine shader. |
| [uv_pack](../scripts/uv_pack.py) | Keep unwrap and skip pack are separate settings. Lightmap-only protects primary UV; regular lightmap behavior depends on explicit overrides. |
| [vat_and_impostor](../scripts/vat_and_impostor.py) | Six ops. Mechanical mode generates a vehicle, not an arbitrary subject rig. Soft VAT checks count, not correspondence; VAT verification samples up to five frames. |
| [verify_export](../scripts/verify_export.py) | Also imports OBJ and USD-family formats. Named motion parity needs a reference; integer frame samples do not align different frame rates or guarantee interpolation. |

The additional Python files are the [shared helper](../scripts/_bpyx.py) and [host launcher](../scripts/run_in_blender.py), not two more Blender-side tools.

## Verification boundary

Smoke fixtures used a UV-mapped prop, two small armatures, a short Action, and small generated inputs where an operation required them. CLI and direct calls were run in Blender 5.3.0, not substituted with mock Blender objects. Each save-capable CLI was exercised on a separate output and the result reopened. Other controls included successful batch copies, an unknown child keyword, file preservation on execution failure, a negative asset verdict that still saved on execution success, an actual height stamp, and matched/unmatched neck seams.

Native snippets in the practice guides were run with their stated prerequisites; shell walkthroughs used named fixture inputs. This did not simulate interactive brush strokes, exercise all option combinations, certify visual quality, or test a game-engine importer or later Blender version.
