# Process many assets without changing the artist's scene

Opening a .blend replaces the active database; importing into a dirty scene can make an output appear to contain objects it never shipped. Use a separate background Blender process for multi-file work. Decide whether each job is an inventory, a conversion or an edit requiring a saved copy. An input path is not an output destination.

**Plan before writing.** Map every source to its destination, including images, .bin and .mtl files. Equal basenames in different folders, case/Unicode variants, symlinks or hard links can alias the same physical file. Two glTF files can reference the same texture path but require different bytes. Preserve subpaths or isolate each bundle. Partition a batch only after checking the whole plan; otherwise two individually valid shards can overwrite each other.

**Control what ships.** Define visibility for render meshes, optional LODs/colliders and authoring helpers. A visible guide, rig widget or hidden Boolean operand is not a render asset just because it exists in the scene. Retain an operand long enough to evaluate the target, then verify it didn't export as another part. Save .blend working copies separately from interchange deliverables. Open a successful output in a fresh session and check a deliberately failing input too.

**Native approach:** open each source in its own `blender -b` process, use `bpy.ops.wm.save_as_mainfile(filepath=absolute_copy, copy=True)` for an edited copy, or an explicit format exporter for a delivery. Do not loop `open_mainfile` inside a live user session. For a mass edit, compare file hashes and one reopened result before scaling to the entire directory.

**A two-input rehearsal.** Give two copies different source folders but the same basename, a shared-looking texture name and deliberately different pixel colors. Deliver **both** into a clean tree. Open each from its own folder and check a known material sample; a successful exporter can overwrite the first asset's sidecar with the second and still report success twice. Re-run one input with a bad child parameter. Its existing published file should remain unchanged and the error should be attributable to that input. If a relative path still resolves only because the source tree is mounted, the rehearsal hasn't tested a portable bundle.

For a fleet, distinguish “files seen”, “operations executed”, “copies actually written” and “assets that met the requested gate.” Record the source relative path in each category; summing successful process exits is not a QA report. In particular, an inspection returning a negative asset verdict can still have completed correctly and be eligible for a scene save. Save/discard belongs to the caller, not to the asset's visual quality.

## Optional bundled automation

[batch_process.py](../../scripts/batch_process.py) is headless only. Its three operations are **report**, **convert** and **script**. Conversion supports GLB, separate glTF, FBX, OBJ, STL, USD, USDZ and blend; import support is broader. LOD and collider inclusion default on for filtered interchange export. GLB/glTF and FBX conversion also applies modifiers by default, which can drop a mesh's shape keys; check each record for `warnings` as well as `ok`. `--set export_apply=false` (GLB/glTF) or `--set use_mesh_modifiers=false` (FBX) keeps the keys, but it applies to every file in the run and leaves those modifiers out of the exported meshes, so convert the affected files separately. See the [CLI guide](../cli.md) for which modifiers matter. The batch function itself rejects a stray `save=` before processing inputs. Script mode calls the child's explicit Python signature: use `--save-to DIR` for modified blend copies, not a child `save` keyword. It saves on child execution success, not on an asset QA pass.

```bash
python3 scripts/run_in_blender.py scripts/batch_process.py -- --in "assets/**/*.blend" --op script --script qa_check.py --kwargs '{"profile":"game"}'
```

The CLI normally streams one record per file plus a summary; a preflight refusal can be the only record. The child verdict lives under the per-file `result`. Direct background Python calls default to a list of records rather than streaming. Shard indices are zero based. For launcher options, exclusions and exit status see the [CLI guide](../cli.md).
