# Round 4: signed wheel travel, guide masks and delivered branch outputs

Blender 5.3.0 (`02f0899d78e3`), macOS arm64. Two asset checks previously returned a positive result for wrong motion: a wheel could add hundreds of turns in one frame, and a dynamic VAT proxy could sample the wrong rows of an otherwise correct image. The [measurement receipt](round-4-checks.json) compares delivered data against evaluated geometry; it also identifies the 41 script revisions. [Round 3](round-3.md) remains the record of the previous revision.

## H1 — measure wheel travel before and after baking

The [vehicle demo](../scripts/vat_and_impostor.py) uses signed curvature rather than clamping a negative turning radius to a tiny positive number. With forward −Y, lateral offset x and signed yaw increment dψ, its longitudinal wheel step is **ds − x·dψ**. The axle bones point outwards, so opposite sides have opposite local twist signs for forward travel. This demo does not simulate tire slip; see the [steering and VAT guide](../references/practices/vat-impostors-and-mech-rigs.md) for the distinction from a full no-slip front-wheel path.

At frame 25 the previous FL/FR unwrapped steps were **−173,774.92° / +173,819.48°** instead of **24.71° / 19.85°**, yet the rig reported `pass: true`. Two witnesses now gate the verdict: the generated angle **before** quaternion conversion and the signed baked wheel twist **relative to the hull**. An independent check tracked one evaluated tread vertex per wheel against the translation and yaw of the baked hull, not the source rotation channel.

| Frame | Steering | FL / FR forward roll step | RL / RR forward roll step |
|---:|---:|---:|---:|
| 11 | +27.98° | 17.2370° / 24.4305° | 17.2370° / 24.4304° |
| 25 | −18.57° | 24.7142° / 19.8492° | 24.7141° / 19.8492° |
| 30 | −27.98° | 26.1283° / 18.4350° | 26.1284° / 18.4350° |
| 40 | 0° | 22.2817° / 22.2817° | 22.2817° / 22.2818° |

Across **160 wheel/frame samples** the public maximum step error was **0.0000606°**; the independent tread maximum was **0.00015081°**, also after reopening the uninstrumented CLI save. In separate equal-speed +28°/−28° runs, mirrored wheel steps agreed within 0.000112°; at zero steer the four-wheel spread stayed below 0.000196°. The standalone skeleton retained 14 deform bones and 15 muted follow constraints. All 320 strut axes agreed with the mount-to-mount direction within 0.000148°; no dependency cycle was logged.

Three spin faults failed: an added **360°** on FL (nearly invisible in the bake), reversal of RR (**41.7547°** error), and a **28°** edit to a baked wheel key with no change to the generated scalar. A separate wrong-pin control failed strut aim at **82.72°** while its wheel check stayed within tolerance.

## M1 / M2 — don't touch helpers without a target; mask the actual receiver

[apply_stack.py](../scripts/apply_stack.py) filters targets and validates an optional `guide_vgroup` before switching modes or preparing helpers. The old cutter-only call changed both helper objects to wire display, hid them from render and shadows, smoothed 322 guide faces and added a modifier despite returning an empty object map. Explicit empty targets, helper-only targets and an Edit Mode call now return that empty map without changing mesh links, selection, active object, mode, shading, modifiers or display state. A missing group on just the second target refuses the whole request. A CLI refusal left an existing output byte-for-byte unchanged.

The [hard-surface walkthrough](../references/practices/hardsurface-modeling.md) uses the target's exterior group, not a group on the donor. On a 32-sided ringed cylinder with a transverse bore and a capped guide, four CLI saves reopened with a nonempty exterior belt. Compare both the shared-edge seam and the change to the fillet relative to transfer **off**:

| Preset | Max seam, unmasked → masked | Max rim change, unmasked → masked |
|---|---:|---:|
| FWN | 100.40° → 0° | 0.00882° → 0.00932° |
| Midpoly | 100.40° → 0° | 44.88125° → 0.00536° |
| Highpoly | 100.40° → 0° | 44.86869° → 0.00362° |
| SubD | 106.34° → 0° | 71.43592° → 0.00001° |

The FWN rim was already close without masking; not every number decreased. To prove the modifier still acts inside the mask, deliberately tilt the donor wall normals: the measured belt then changed by **14.03–14.10°** in all four presets, while every excluded rim stayed within **0.01°** of transfer off. This tests this mask, not arbitrary projections.

## M3 — open what each branch actually delivered

Nine fixture outputs were saved and reopened; two additional CLI invocations verified the VAT saves. A zero exit or the tool's own verdict was not the comparison.

| Workflow | Independent evidence |
|---|---|
| Pixel palette / tileable PBR | Pixel-3D geometry landed on the 16-cells/m grid; every face had nonzero UV area and the exported GLB used NEAREST (9728). The five tile maps drove a 3×3 repeat preview. Roughness matched ORM green exactly; normals reconstructed from the **decoded** periodic height (including wrap) differed by at most 0.000048 per component. This was not a visual grazing-light review. |
| Mesh decals / dual UV | Two decals exported as `MASK`; their 98 vertices were **0.712–0.800 mm** from the host. Dual-UV GLBs used color on texCoord 0 and normals on **1**, or **2** with a prior lightmap. Previous UV arrays were unchanged. Six fallback maps decoded at 256×256 on the fallback case. The bend probe now compares evaluated rest and posed meshes at the same topology and measures actual displacement; quaternion, axis-angle and Euler controls restored their original channels. |
| Rigid / dynamic VAT | Two turning rigid pieces kept both materials and their effective **23.976023 fps**. From proxy UVs, shard pivots and decoded EXR quaternions/translations, all nine frames reconstructed within **9.65×10⁻⁸ m**. On the five-frame changing mesh, the previous 19×40 atlas had **125** misaddressed corners and up to **2.00040 m** error despite passing. The new proxy stores the row as well as the column: zero misaddresses, zero measured position or active-mask error, maximum active-normal component error **5.96×10⁻⁸**. Damaging only the lookup now fails both modes; changing only the EXR active mask also fails with zero position error. Separate wrapped HALF tests exercised soft and rigid data. **Rebake older multi-row proxies** rather than assuming an old positive verdict still applies. |
| Capped split / fracture | Two posed, skinned test-panel halves were closed, carried working normalized weights and had a measured **2.00003 mm** gap. All five seeded crate shards were closed with positive-volume interiors and nonzero cap UV areas; summed volume was **99.813%** of the intact mesh with the specified gap. The source and unused material slot survived. UV-less linked sources remained untouched, and the output exteriors received UVs. Named artist cap/interior materials kept their original shader settings. |

Name-collision controls covered the tile grid, second decal, VAT proxy, second split half and a fracture shard. The four surface operations also refuse an unowned same-named shader graph before replacing geometry or writing textures; a second run on their own newly tagged material succeeds. Give older untagged materials a distinct output name. Explicitly chosen texture paths are not a general file rollback mechanism.

## Interface, examples and limits

- **41** sources compiled. **39/39** tools ran through both CLI and direct calls; all rejected both `save=` and `objeects=` on direct calls. **33/33** CLI scene outputs reopened. Across the real parsers, **588 non-wrapper argument actions** were checked: 576 optional spellings (555 distinct per-tool destinations) and 12 required switches. The 33 CLI-only save flags were checked separately. The new mask's parser, omitted parse and Python defaults are all `None`. All 30 statically identifiable sibling `run` calls bind.
- **22/22** native practice blocks ran with autoexec disabled. All five other Python blocks ran with their prerequisites: [CLI](../references/cli.md), [5.0 Action slots](../references/versions/5.0.md), [5.2 modifier properties](../references/versions/5.2.md), [5.3 image interpretation](../references/versions/5.3.md) and the older keyed-neck demonstration (24 pairs, 70 keys). A generated ORM swatch exported correctly before, but was not actually packed in the scene; the revised example writes the pixels before packing. After reopen, the GLB's AO and metallic/roughness slots shared one image decoding to **(0.251, 0.651, 0.149, 1)**.
- A marked right-angle fold, the one-segment FWN toggle, three paired flags, an artist-named stamp mask, realized geometry, autoexec-disabled corrective weights and fractional-time sampling were rechecked. The earlier receipts and license map were not rewritten. All 32 practices are directly routed. The distribution has 90 files (2.6M by `du -sh`, up from 2.5M), no scratch media or bytecode, and 431 valid relative links in 45 Markdown files, including 3 anchors. Blender-side measurements do not establish aesthetic quality, interactive usability, engine decoder behavior, runtime FPS or compatibility with a later Blender release.
