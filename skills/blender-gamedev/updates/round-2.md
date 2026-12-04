# Round 2: engineering guidance and effect checks

The [entry point](../SKILL.md) separates explanation from asset work and routes symptoms to the same 32 practices. This revision restores the mechanisms, units, equations and failure tests behind those routes; it does not prescribe an artistic style. The [machine-readable receipt](round-2-checks.json) distinguishes **measured effects**, **negative controls**, **representative execution** and **structural checks**. The [first review](round-1.md) remains a record of its own revision, not the current verdict on keyed neck caps.

## What changed in the guides

| Question | Where to look |
|---|---|
| Why did a bevel collapse, a cylinder facet get beveled, a loop spiral, or a sculpt lose a thin gap? | [Hard surfaces](../references/practices/hardsurface-modeling.md), [retopology](../references/practices/retopology.md), [blockout](../references/practices/form-and-blockout.md) and [sculpting](../references/practices/sculpting-and-anatomy.md) distinguish shading from support geometry, teach density transitions and give scale-dependent tests. |
| Why is gold plastic, an outline white, a leaf back dark, or a distant bake fringed? | [Physical material response](../references/practices/pbr-materials.md), [outline encodings](../references/practices/npr-outlines.md), [canopy normals and wind](../references/practices/foliage-cards.md), [density/gutters](../references/practices/uv-layout.md) and [tangent conventions](../references/practices/texture-baking.md). |
| What must survive a pose or a topology change? | [Game rigs and corrective drivers](../references/practices/rigging-and-skinning.md), [active Action and NLA slots](../references/practices/animation-and-retargeting.md), [partial and complete seams](../references/practices/part-separation.md), and [Ackermann steering, impostor projection and VAT addressing](../references/practices/vat-impostors-and-mech-rigs.md). |
| When do dimensions, fit or measured cost mislead? | [SDF thresholds, arc-length UVs and hip pitch](../references/practices/spline-voxel-and-terrain-kits.md), [modular pieces](../references/practices/modular-kits.md), [collision cookers](../references/practices/collision-proxies.md), [budgets](../references/practices/asset-budgets.md), [QA](../references/practices/asset-qa.md) and [export](../references/practices/export-hints.md). Hair tiers and wear-mask density have their own decision tests. |

The canonical facial-loop table, the concrete four-quad 3-to-1 patch, the seven fold families and all five version-reference files are preserved. The [license map](../THIRD_PARTY_LICENSES.md) covers all 41 Python files: 30 adaptations and 11 local implementations. It distinguishes reference material from Python lineage and retains both MIT notices unchanged.

## What actually changed on a test asset

Blender **5.3.0**, build `02f0899d78e3`, macOS arm64. Fresh factory or named fixture scenes; native JCM tests ran with Python auto-execution disabled. The following are assertions about **data**, not visual grades.

| Effect / negative control | Observation |
|---|---|
| **Keyed modular neck** | In the frozen first-round scene: 0/24 matched on the cage, 0/48 one subdivision up. Now: **24/24** and **48/48**, with distinct matching vertices and **0 m maximum rest gap after reopening**. Removing the cap on Basis in Edit Mode preserves the Key datablock, all **70 keys**, relative-key links, active key, UV layer names and Action. The full alignment/reopen changed the nonzero `eyeBlinkLeft` displacement by at most **1.20e−7 m per component** on surviving original vertex IDs; the cap-and-snap step alone changed it by zero in these cases. The unkeyed 24-pair lock, auto-weld and a zero-match control also ran. An unedited linked head kept its original data. |
| **Partial seam** | On offset neighboring keyed/unkeyed patches, the old base coordinates met but the evaluated half-morph still had a **2 mm** gap. Now the two matched pairs also meet in Basis and the evaluated half-morph (**0 m**); the separate authored **0.10 m** flex delta remains. Unmatched vertices are not reported as locked. |
| **Explicit voxel size** | Same occupied 8 × 8 × 6 cells. Greedy omission yields **2 × 2 × 1.5 m**. Explicit **0.03 m** used to give that same result; now it yields **0.24 × 0.24 × 0.18 m**. An explicit 0.05 yields **0.4 × 0.4 × 0.3 m**. Checked direct and CLI, including saved mesh dimensions. SDF omission and 0.03 produce identical geometry; 0.05 produces fewer faces. |
| **SDF isovalue** | Separate native Mesh to SDF Grid → Grid to Mesh: at 0.025 m voxels and an eight-voxel band, changing Threshold from the factory 0.1 to 0.0 moved the positive wall of a 2 m cube from x≈1.100 to 1.000 m. This is not a conversion rule for fog density. |
| **Weighted normals** | On the same factory Cube, switching Weighted Normal on/off in the old flat-face example gave **0** maximum change. In the corrected smooth-face, hardened-bevel example it changed a face-corner unit normal by **0.606** (Euclidean vector difference); broad panel corners aligned with their panel normals. A separate weight-only control disabled bevel hardening. |
| **ORM and alpha in real GLBs** | With the same input swatch, the old example exported metallic/roughness but **no occlusionTexture**. In a factory file the new example creates and instantiates the named group, routes R/G/B to AO/roughness/metallic, and marks the image as data. Both texture roles reference the **same embedded image**. Decoded RGB ≈ **0.251, 0.651, 0.149** for the 0.25, 0.65, 0.15 input. A separate Greater Than 0.47 graph exported **MASK**, cutoff 0.47. |
| **Pose, graph and attribute effects** | A SUM / SWING_TWIST_Y corrective gave **0 / 0.5 / 1** at 0° / 45° / 90° and clamped outside the range. Both an active object slot and an NLA-only Key slot were found; its final blink weight was 1. At **0.35 s** the native sampler read **9.4 / 11.5** at 24/30 fps from frame 1 and restored the original time. The Geometry Nodes modifier realized two cube instances as **16 vertices, 12 faces**. The retopo example found an **interior valence-6** vertex. |
| **Outline, foliage and VAT** | With custom attribute export, the signed outline vector arrived without COLOR_0. The alternate byte-color case exported white COLOR_0 and encoded directions in COLOR_1. Two leaf islands had stable, distinct phases; radial and tip channels spanned 0–1. A 5-vertex, 3-frame soft VAT wrapped across two rows per frame in a 4 × 6 atlas: the independent frame-1/vertex-4 texel read 0.136963 m (half) or 0.137000 m (float), with zero padding. This tests delivered data, not engine shader playback. |
| **Height-stamp diagnostic found during replay** | The previous post-decimation check measured a host-local Y coordinate, not normal displacement. On an XY slab it reported **0.51923 m** for a measured **0.004030 m** relief. Signed distance from the original surface now reports 0.00403 m; an independent planar measurement agreed for horizontal, vertical, nonuniformly scaled/tilted and group-limited targets. |

## Reproduce the keyed-neck check

In a disposable **factory** Blender session, run from the installed skill directory. Original vertex IDs are used because deleting a cap renumbers the remaining mesh; comparing equal array indices before/after would be the wrong test.

```python
import bpy, sys
from pathlib import Path
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path.cwd() / "scripts"))
import head_builder, body_builder

head_builder.run(name="Head", subdiv=0, arkit=True, eyes=True, brows_lashes=True)
head = bpy.data.objects["Head"]
ids = head.data.attributes.new("OriginalVertex", 'INT', 'POINT')
ids.data.foreach_set("value", list(range(len(head.data.vertices))))
def blink_deltas(mesh):
    key = mesh.shape_keys.key_blocks["eyeBlinkLeft"]
    return [v.co - r.co for v, r in zip(key.data, key.relative_key.data)]
before = blink_deltas(head.data)
assert max(d.length for d in before) > 0.001
r = body_builder.run(name="Body", subdiv=0, stitch_head="Head", stitch_mode="lock",
                     uv=False, skin_shader=False)
assert r["stitch_head"]["locked_pairs"] == 24
assert len(head.data.shape_keys.key_blocks) == 70
ids = head.data.attributes["OriginalVertex"].data
assert max((d - before[i.value]).length for d, i in zip(blink_deltas(head.data), ids)) < 4e-7
```

## Interfaces, distribution and limits

- All **39** tools reject misspellings and `save=` on direct invocation, including batch. Batch still writes successful child copies via `save_to`. Single-scene CLI saving is unchanged: an execution error preserves an existing destination; an executed check with a negative asset verdict can still save. `verify_export.run` now requires the file argument; an explicitly empty file or surface operation is rejected. The [CLI guide](../references/cli.md) records the four parser-default representations that changed. No flag was added or removed.
- **41/41** sources compiled; **39/39** representative operations ran both directly and via Blender CLI, **33/33** save-capable tools wrote and reopened their files, and **30** internal calls bound to the revised signatures. **22** native practice examples and **28** documented shell invocations ran on prepared inputs. Post-run checks included reading a new lightmap beside unchanged UV0, reading the delivered maps and sampling two different exported clips. Save, execution and asset acceptance are separate checks.
- The 32 practices grew from **19,936 to 30,599 whitespace-delimited words**. Using the same first-round proxy (whole lines with tool markers), the share changed from **13.5% to 9.6%**. It is not a semantic score. The final package is **2.5M** by `du -sh` (86 files; no bytecode, hidden scratch or benchmark images). All **411** relative links, including the **3** anchor references, resolve across 43 Markdown files. Raw Blender script entry points and the launcher avoid writing caches; set the flag before the first live import as shown above.
- Not certified: interactive brushwork, aesthetics, later Blender releases, all possible mesh/rig/UV inputs, live MCP, importer-specific shaders, collision cooking, LOD switching or target frame time. No model comparison or speedup is claimed. Catalog registration is separate.
