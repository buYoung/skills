# Hair cards: preserve the mass, then break its edge

Hair cards approximate thousands of strands with textured ribbons. Begin with the large groom masses, parting and gravity direction. From the closest gameplay camera, identify where skin should show through and where the haircut must read as solid. A dense layer of transparent cards can cost more fragment shading than an opaque hair cap, even with few triangles.

Build a base cap or overlapping broad cards to prevent holes; put branching mid-scale clumps over it; reserve sparse, tapered flyaways for the silhouette. Anchor roots to the scalp. Bend a strip through the clump instead of using a single flat plane that disappears edge-on. Give enough segments for curvature, but don't add perpendicular loops that cannot change its outline. Vary the width and paths deliberately: rotating every copy at its root can reveal the repeated texture.

**Atlas and shading.** Map roots and tips consistently along the strip so a root-to-tip gradient or tangent direction agrees. Fill color into transparent borders before mip generation; otherwise a fringe appears on dark or light backgrounds. Compare clip, dither and blend using the target importer. A double-sided preview may hide flipped faces; inspect both sides and camera motion near the hairline. Alpha sorting artifacts and skin poking through need different fixes.

**Deformation and distance.** Keep hair tied to the head or an explicit spring/bone chain. Test a head turn and blink with brows/lashes attached, and switch LOD at the same pose. Drop fine flyaways first; recover coverage in the lower LOD rather than uniformly decimating away roots. Review alpha overdraw, not just triangle count.

## Distribute coverage by projected width

| Layer | Useful initial study for human-scale hair | Check at the closest *and* LOD-switch distance |
|---|---|---|
| Base | Broad, scalp-hugging opaque cap or ~15–25 mm ribbons with a relatively low cutout threshold (e.g. 0.35). | Partings and the hairline still reveal intended skin; the cap does not show as a shiny helmet. |
| Volume | Grouped curved clumps, often ~8–15 mm wide; try cutoff 0.5. | Strips follow the groom flow; cross two or angle them where an edge-on view would erase the mass. |
| Flyaways | Sparse tapered strips, e.g. 3–6 mm near the root; test a higher cutoff around 0.55. | Drop sub-pixel tips before they crawl. Do not compensate for lost distant coverage with dozens of stacked alpha layers. |

These are scale-dependent starting values, not prescribed density or art style. In a perspective camera at distance d, a projected face-on width w occupies roughly w × focal_length_in_pixels / d pixels. At 1000 px focal length a 5 mm strand strip at 5 m is only one pixel wide *before* alpha clipping. Design the apparent clump coverage, not thousands of individually recognizable subpixel strands. Put longitudinal segments where the silhouette bends and the shading tangent changes; a tight spiral needs more than a straight hanging lock.

**Atlas channels:** dilate strand color under transparent pixels; keep alpha/opacity and roughness as data. A root-to-tip coordinate and clump ID can drive consistent tint and anisotropic tangent variation if the receiver actually reads them. Don't pack a color-treated ID as if it were linear. In UV view inspect a known root at V=0 and its tip at V=1, or document the opposite convention. If the highlight runs across rather than along a lock, verify the tangent axis and mirrored ribbons before rotating the whole texture. A baked translucent scalp shadow in albedo turns with the head and can double darken in-engine.

**Diagnose shimmer and sorting independently.** Put a light and dark card behind the fringe, orbit and downsample by two mips. A white/black fringe at all angles suggests RGB bleeding; hard switches when two cards cross suggest transparency sorting; vanishing thin tips suggest thresholded coverage at the smaller mip. A cutout generally avoids order sorting, while dither or blend trades different noise/overdraw. Review coverage-preserving mips in the importer and, for two-sided hair, check the backface lighting just as for foliage. Skin the roots with the scalp attachment, taper motion along the length, and compare a fast turn on the exported cards with the groom hidden.

## Optional bundled automation

[groom.py](../../scripts/groom.py) has two distinct invocations: build an intermediate curves groom on a surface, **or** turn a named `CURVES` groom into cards and a strand atlas. The card tiers are base, volume and flyaway; omitting the tier uses volume settings. One call does not automatically build all layers or attach suitable game skinning. Reuse a compatible atlas if desired. Deliver mesh cards and their textures, not raw authoring curves. See [foliage cards](foliage-cards.md) for related alpha/LOD problems.
