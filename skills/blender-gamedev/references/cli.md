# Blender game-asset CLI

Use the [task and script index](workflows.md) to choose a tool. Its own help lists the supported flags; for example, `form_builder.py` uses `--mode`, `env_geo_ops.py` uses `--op`, and `sculpt_ops.py` takes an ordered `--ops` list.

## From a shell

Run these examples from the installed skill directory. The [launcher](../scripts/run_in_blender.py) runs in host Python 3.9+ without `bpy`. It looks for Blender via `BLENDER_EXE`, then `PATH`, then standard install locations. It uses background Blender and factory startup by default; put `--user-prefs` on the launcher side when installed preferences or add-ons are needed.

```bash
python3 scripts/run_in_blender.py --which
python3 scripts/run_in_blender.py scripts/env_report.py
python3 scripts/run_in_blender.py --expr 'import bpy; print(bpy.app.version_string)'
python3 scripts/run_in_blender.py --help                     # launcher options
python3 scripts/run_in_blender.py scripts/make_colliders.py -- --help  # tool options
```

`--which` prints the discovered executable; `--expr` runs Blender Python instead of a script. Script paths resolve as given, then relative to the bundled `scripts/` directory. The launcher handles MSYS-rewritten drive and blend-relative paths on Windows Git Bash.

`--blend FILE` **opens an input**. The `.py` selects the Blender-side tool; arguments after `--` go to that tool's parser. Do not assume every tool accepts `--objects` or `--save`. For tools using the shared object resolver, explicit names target those objects; omitting names uses matching selected objects, then visible ones. Other tools have their own selection rules.

**Example: modify, check, export.** Assume `asset.blend` contains one deliverable prop named `SM_Prop`. Use new output paths; replace object names and budget with those for your asset. Each command starts a new process. Stop after a failed check rather than delivering the example outputs unexamined.

```bash
python3 scripts/run_in_blender.py --blend asset.blend scripts/make_colliders.py -- \
  --objects SM_Prop --mode decompose --save asset_col.blend
python3 scripts/run_in_blender.py --blend asset_col.blend scripts/qa_check.py -- --objects SM_Prop --profile game
python3 scripts/run_in_blender.py --blend asset_col.blend scripts/mesh_stats.py -- --objects SM_Prop --budget lowpoly --kind prop
python3 scripts/run_in_blender.py --blend asset_col.blend scripts/review_shots.py -- \
  --objects SM_Prop --mode material --engine cycles --out review.png
```

Also check the hulls listed in the collider result’s `created` field with the `collider` QA profile and inspect `review.png`. When ready, convert the saved scene and check the **exported file**, not just the source:

```bash
python3 scripts/run_in_blender.py scripts/batch_process.py -- --in asset_col.blend --op convert --to glb --out export/
python3 scripts/run_in_blender.py scripts/verify_export.py -- \
  --file export/asset_col.glb --reference-blend asset_col.blend --expect-objects SM_Prop
```

**Shape keys and modifiers.** Conversion applies modifiers by default: `export_apply=True` for GLB/glTF and `use_mesh_modifiers=True` for FBX. A mesh with only an Armature modifier keeps its morphs. A modifier that rebuilds the mesh, such as Bevel or Triangulate, drops them all in either format; FBX also drops them for any other enabled modifier, including Weighted Normal. The conversion still reports `ok: true`, and the per-file record names the affected mesh under `warnings`. This check covers only objects in the active view layer, not other scenes or meshes inside collection instances. To keep the morphs, turn off modifier application with `--set export_apply=false` (GLB/glTF) or `--set use_mesh_modifiers=false` (FBX). The exported mesh then **lacks the effect of those modifiers**, so build any geometry you need into the mesh before adding its shape keys. The shape-key values saved in the file become the default morph weights of a GLB/glTF; set them to 0 first if the asset should start neutral.

```bash
python3 scripts/run_in_blender.py scripts/batch_process.py -- --in face.blend --op convert --to glb --out export/ --set export_apply=false
```

To review the delivered appearance, capture the imported GLB rather than rendering the source a second time. The nested `result.sheet` is the path to open. For multiple inputs, use distinct output paths.

```bash
python3 scripts/run_in_blender.py scripts/batch_process.py -- --in export/asset_col.glb --op script --script review_shots.py \
  --kwargs '{"objects":["SM_Prop"],"mode":"material","engine":"cycles","out":"review/asset-delivered.png"}'
```

Set the expected collider names/count as well when collision is required; add LOD, clip or morph expectations when contracted. Counts or exact names are accepted by `--expect-colliders` and `--expect-lods` (e.g. `--expect-colliders 1` or `--expect-lods SM_Prop_LOD0 SM_Prop_LOD1`); see [delivery checks](practices/export-hints.md) for interpretation. For an animated reference comparison, select clips by name and, when needed, supply explicit sample frames. A sample is not a review of the whole motion.

## What persists

- A headless edit to scene data disappears when Blender exits unless the scene is saved. On tools that expose `--save`, the [CLI wrapper](../scripts/_bpyx.py) saves after `run()` succeeds and adds `saved` to a dictionary result. A raised exception or `ok: false` skips this save. **It does not test `pass`.** A separate image, bake or exported file is not a saved `.blend`, and skipping a scene save does not roll back files already written.
- [Batch processing](practices/batch-processing.md) is **headless only**: `--in` supplies inputs, `--out` is the conversion destination, and `--op script --save-to DIR` writes modified `.blend` copies for successful child runs. Without `--save-to`, script mode does not persist child scene edits. A batch QA verdict is in the per-file `result`, not the summary `ok`.

## Live MCP / Blender Python

In `execute_blender_code`, import a single-scene tool from the installed `scripts` directory and call `run` directly. These are Python parameters and types, not shell arguments. All 39 Blender-side `run()` functions, including batch, have explicit signatures. An unknown keyword raises `TypeError` before scene work starts. For example, in a scene containing `SM_Prop`:

```python
import sys
sys.dont_write_bytecode = True  # before the first import from the skill directory
scripts_dir = "/absolute/path/to/blender-gamedev/scripts"  # replace with the installed path
if scripts_dir not in sys.path:
    sys.path.insert(0, scripts_dir)
import mesh_stats
report = mesh_stats.run(objects=["SM_Prop"], budget="lowpoly", kind="prop")
print(report["budget"])
```

The 38 single-scene tools operate in the current Blender session. A direct call returns a Python result or raises an exception; it does not produce a shell exit code. `--save` belongs to the CLI wrapper, not to single-scene `run()` functions. Calling `run(save=...)` raises `TypeError`; remove that keyword and save explicitly if needed. Back up before destructive work and save intentionally via Blender (e.g. `bpy.ops.wm.save_as_mainfile(filepath=absolute_output_path)` after checking the result). The background batch API rejects `save=` too; use `save_to=` for child copies. The launcher disables bytecode in its Blender child, and raw Blender script entry points do so before importing siblings. For **direct imports** set the flag as shown: Python can cache the very first module before executing its top-level code. It does not remove a cache someone already created. Do not call `batch_process.run` or reset to factory settings in an open user scene. `verify_export.run` uses a temporary collection there; prefer a fresh headless process for the delivery gate. For object context and headless-safe operations, see [Blender runtime](practices/bpy-runtime.md).

## Arguments whose omission matters

| Operation | Omitted | Explicit input |
|---|---|---|
| Environment voxel size | Python/CLI default is `None`: greedy occupancy uses **0.25 m**, distance-field meshing **0.03 m**. | `voxel_size=0.03` or `--voxel-size 0.03` makes a 3 cm cell in either operation. The height stamp's default UV rectangle is (0.2, 0.2, 0.8, 0.8); an explicit sequence is read in U0,V0,U1,V1 order. |
| Scene fixes / ordered sculpt operations | Direct and parser defaults are `None`; no fixes or sculpt operations run. | Empty lists (or just the CLI flag without values) also select none. A stamp is not implied by an empty list. |
| Export file / surface operation | Required by both interfaces: Python rejects an omitted `file` or `op` with TypeError; the CLI parser rejects a missing required flag. | An explicitly empty string is **not** a default file or operation: `verify_export.run(file="")` and `surface_workflows.run(op="")` raise ValueError. |

## Exit status and evidence

| Signal | What it means |
|---|---|
| Launcher exit `0` | Blender and the emitted records completed successfully, or help/discovery succeeded. For tool invocations the launcher streams each `@@JSON@@` payload without the marker; batch emits per-file records and a final summary, or just a preflight refusal. Successful unmarked output (such as tool help) is plain text. |
| Launcher exit `1` / `2` | `1`: invocation error, Blender failure, malformed marked JSON or a record with `ok: false`. `2`: Blender executable not found. Check the error record or log tail before inspecting asset verdicts. |
| Asset verdict | Require `qa_check.pass` with `complete: true`; `complete: false` means required checks did not run (see `skipped_checks`). Require `mesh_stats` → `budget.pass` **with a budget selected**. Read `pass` on applicable kit, rig and export reports, and `loops`, `pops` and `hitches` on loop checks. An unsuccessful verdict can accompany exit `0`. |
| Visual evidence | Open the review sheet. Inspect silhouette, material response, seams and representative motion frames against the brief. A `sheet` path or `ok: true` only tells you the capture ran. |
