# Round 5: repeated bakes, weighted bend probes and atomic cuts

Three failures in the [round-4 revision](round-4.md) were reproduced in Blender **5.3.0** (build `02f0899d78e3`, macOS arm64). The corrected cases below were measured on saved scenes or evaluated geometry, separately from the tools’ own verdicts. The [measurement receipt](round-5-checks.json) contains the fixtures, controls and all 41 current script hashes.

## H1 — bake the Action that was actually keyed

The [mechanical rig generator](../scripts/vat_and_impostor.py) now gives the control and baked Actions vehicle-specific ownership. It chooses a free pair of names and passes **`actions=[act.name]`** to the baker. When replacing an owned rig, it releases its old bindings before reclaiming its own unused takes. It does not delete an untagged Action by name, clear a shared Action’s fake-user flag, or overwrite an artist’s colliding baked-action name. Old untagged clips may therefore remain; inspect their users rather than purging them automatically.

Previously, a second invocation keyed `DriveTurnBump.001` but baked `DriveTurnBump`. The changed-radius rebuild reached **177.27°** of rotation error, and the second vehicle **0.20219 m** of position error. Four actual CLI runs saved and reopened their results:

| Case | Verdict | Max live/baked rotation | Max wheel step error |
|---|---|---:|---:|
| New vehicle, radius 0.36 m | pass | 0.00007° | 0.0000606° |
| Rebuild same vehicle, radius 0.55 m | pass | 0.00007° | 0.0000718° |
| Add BuggyB, radius 0.50 m, wheelbase 3 m | pass | 0.00002° | 0.0000742° |
| Artist’s pre-existing `DriveTurnBump` | pass | 0.00007° | 0.0000606° |

Each rig was sampled over frames 1–40, including all 14 deform-bone orientations, 160 tread steps and 320 strut axes. All 15 generated follow constraints were muted on playback. The fixed scenes logged no dependency cycles. Successive builds had **2 → 2 → 4 → 4** total Actions and no unused generated take. Artist key/handle data and externally referenced takes were unchanged; the artist’s separately saved object still evaluated to X = 5 and 12 at its two keys.

**Negative control:** twisting a non-wheel bone 7° around its own axis leaves head/tail positions, wheels and struts essentially correct. Round 4 accepted it. The new unrounded **≤0.1°** rotation gate rejected it; 0.09° passed and 0.11° failed. The old dead keyframe expression was removed.

## M1 — distinguish real skin deformation from a disposable UV test

The [dual-UV bend probe](../scripts/surface_workflows.py) examines enabled armature modifiers, deform flags and positive mesh weights, including modifier masks. It tries weighted children before roots and tries another candidate if a constrained or on-axis bone does not move the mesh. It temporarily switches REST to POSE when necessary and restores the original rotation channels and pose setting even if the evaluated read fails.

| Jacket fixture | Actual witness | Max vertex displacement | Pinned |
|---|---|---:|---|
| Last bone is unweighted foot.R | Weighted spine | 1.318027 m | yes |
| Last bone is non-deforming CTRL_IK | Weighted spine | 1.318027 m | yes |
| Same rig initially in REST | Weighted spine, REST restored | 1.318027 m | yes |
| Empty armature | Temporary rig on a mesh copy | 0.703555 m | yes |
| Viewport modifier disabled | Temporary rig on a mesh copy | 0.703555 m | yes |

The measurements above are for this 1.3 m fixture, not displacement targets. Both UV drifts were zero. During fallback, the **original** jacket moved 0 m; the result identifies the temporary rig. A rig with usable weights but locked bones correctly reported **0 m / not pinned**, rather than substituting synthetic success. A second weighted bone moved when the first was constrained. Checks covered positive and zero effective weights, subdivision, thrown probe errors and return to an unrelated object’s Edit Mode after fallback baking. Original pose, selection, active object and probe-ID inventories were restored; the requested UVs, material and textures are intentional outputs.

## M2 — prepare both halves before replacing either one

The [plane splitter](../scripts/part_split.py) checks both output names and prepares both bisections, caps, meshes, UVs, material slots and skin weights before publishing a pair. Rebinding keeps the previous mesh IDs and modifier/constraint stacks until both installs succeed. Hiding or deleting the source is last.

- **Fresh miss:** for a 2 m cube and an X plane at +3 m, round 4 leaked a stump, mesh and cap material. Now both +3 m and −3 m raise `ValueError`; object/mesh/material counts stay **1/1/1 → 1/1/1**, including unused IDs.
- **Failed rebuild:** the old stump surface area went from **15.995200 m² to 24 m²**. Now both halves stay at **15.995200 m²**. Coordinates, face indices, weights, UVs, material assignments, object/mesh IDs and artist shader data stay unchanged. A failing CLI invocation did not overwrite an existing output file.
- **Late failures:** injected errors in the second cap, second mesh’s skin preparation and second output’s armature binding left the old pair intact, including an object-linked material override, custom property, modifier and constraint. A valid skinned rebuild kept its object IDs; after reopening, the gap was **1.999974 mm** and both pieces followed their rig. A sheet that cannot be capped can still be split explicitly without caps; two already separate closed islands need no artificial cap material.

## Adjacent checks and retained coverage

The three edited scripts were also scanned for late name/input checks, fixed-name Action lookup and destructive publication. Additional controls covered preview Action/camera reruns, impostor output collisions, wrinkle group/driver reuse, missing scan/paint inputs, failed atlas baking with a pre-existing scratch-like UV name, grouped split collisions and empty fracture results. A valid five-shard fracture retained **99.813%** of the test volume with the specified gap. These are scene-state checks for the exercised operations, not a transaction guarantee for arbitrary external texture files.

Round-4 controls were rerun: seven empty/refused stack cases preserved state; all four masked non-lowpoly presets reopened with **0°** maximum seam; the spin and strut faults still failed. Soft, rigid and dynamic multi-row VATs reconstructed from saved proxy UVs and decoded EXRs over five frames; maximum position error was **1.20×10⁻⁷ m** on these moving fixtures. The original changing-Array fixture reproduced its **0 m** lookup error on all five frames. Damaged lookup, rigid pivot and dynamic alpha controls failed. The previous report’s normal-error rounding was corrected to **5.96×10⁻⁸**; its source-hash receipt was not changed.

**Interfaces and documentation:** 41/41 sources compiled; 39/39 tools rejected both direct `save=` and `objeects=`. All **588** non-wrapper parser actions matched their defaults or required-argument contracts; 33 CLI-only save switches were checked separately. All 39 tools ran through CLI and direct calls, and all 33 CLI scene saves reopened. All **27** documented Python blocks (22 practice, 5 elsewhere) ran under `--disable-autoexec`. The 46 Markdown files have 438 valid relative links, including 3 anchors; the 41-file license map is unchanged. The distribution contains 92 files (2.7M by `du -sh`), without hidden files or bytecode. No claim is made about arbitrary production rigs, visual quality, or runtime behavior in a game engine.

## Post-audit adjacent fixes

Two pre-existing edge cases surfaced during independent Round 5 auditing were also fixed and re-verified in Blender **5.3.0**:

- **`merge_atlas` `OBJECT`-linked overrides ([surface_workflows.py](../scripts/surface_workflows.py)):** copied `OBJECT`-linked slot overrides onto the disposable bake mesh `me_tmp` before baking. Verified in live Cycles bakes for `DATA=Red / OBJECT=Blue` (`[0.2471, 0.2471, 0.953]`), `DATA=None / OBJECT=Green` (`[0.2471, 0.9293, 0.2471]`), and a 3-slot mixed mesh (`M_Slot1ObjCyan` `[0.2471, 0.9294, 0.9294]` while keeping `BLENDED` `M_Glass` separate).
- **`pose_wrinkles` `REST` rig toggle ([vat_and_impostor.py](../scripts/vat_and_impostor.py)):** switched `arm.data.pose_position` to `"POSE"` inside `try/finally` during live bend verification and restored the original setting afterward. Both `REST` and `POSE` rigs passed (`weight_at_0_deg=0.0`, `weight_at_peak_deg=1.0`, `max_uv0_slide=0.0`) with original `pose_position` and Euler pose restored.

