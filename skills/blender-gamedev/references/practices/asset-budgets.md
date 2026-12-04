# Choose an asset budget by its actual cost

Measure the representation that is visible at one time. Count evaluated triangles on the character *with* its worn gear, but not all alternative outfits and distance levels stacked together. A library of nearby decorations may cost more in aggregate than one hero prop. Start from the target camera, maximum simultaneous instances, material passes, target hardware and frame budget; “low-poly” alone doesn't define a triangle ceiling.

**Geometry vs. shading cost.** A quad is generally two render triangles; UV seams, sharp normals and material partitions can split one position into several GPU vertices. Count active face assignments, not every unused slot in a .blend. Repeated parts can share mesh data but still incur transform, culling and draw overhead. A second inverted-hull outline adds geometry and often a draw; a single-material outline attribute only works if the engine supplies a shader. Hair and leaf cards can be limited by transparent-pixel overdraw rather than triangle count.

**Texture memory is not PNG size.** Under simple assumptions a 2048² RGBA8 base level is 16 MiB; a full square mip chain is roughly 4/3 of that. Block compression, streamed mip residency, actual channel format and shared images change the cost. A 4K normal, color and ORM set uses three textures, not one because the UV layout is shared. Inspect at the intended on-screen size before increasing resolution.

**When over budget:** locate the largest contributor first. Simplify geometry on hidden or straight surfaces without moving silhouette/contact edges. Compare atlas consolidation against wasted space and alpha incompatibility. Reduce texture resolution by viewing it at distance; halve each dimension and the base texel count quarters. Test the edit at the same camera/pose. Only a profiler on the target can establish frame-time savings.

## Convert a platform goal into something measurable

At **60 Hz** the entire frame has about 16.67 ms; at **90 Hz**, 11.11 ms. One asset cannot spend all of it. Count the maximum simultaneous *visible* instances, shadow/depth passes, skinned characters, screen coverage and material changes for the scene that matters. As an example, twenty props of 5,000 triangles imply 100,000 visible triangles before shadows or character geometry. Reusing one material can reduce state changes; it doesn't automatically merge animated meshes into one draw. A slow transparent canopy filling the screen can improve more by trimming its alpha cards than by halving triangles on an opaque prop that covers 50 pixels.

| Item | Quick planning calculation | What the game must still measure |
|---|---|---|
| Geometry | Cube with 8 positions and sharp flat sides can need at least 24 normal/UV corner records and 36 triangle indices. Count **evaluated** LODs separately on the chosen assembly. | Actual vertex formats, tangent/color overhead, index width, instancing and draw calls per pass. |
| Texture bandwidth/residency | One 2K RGBA8 image incl. full mips ≈ **21.33 MiB**. A 4×4 block format at 16 bytes/block (e.g. BC7) ≈ **5.33 MiB** incl. mips at that resolution. | Target compression and alpha/normal quality, streamed levels, array padding, number of distinct resident textures. File size on disk is not resident size. |
| Skin/morph | Count **deform** bones and retained influences per vertex on exported primitives. Each additional active morph displaces samples on its affected mesh. | Bone-palette chunking, pruning/renormalization and which morphs actually animate during the expensive frame. |
| Atlas vs. extra draw | Compare the new atlas area (including gutters) with all replaced images and material passes. Keep genuinely different alpha modes separate. | Actual batching and overdraw; combining an opaque hat and blended hair can *increase* cost. |

Set a trial number per asset **plus a maximum count at that LOD**, then prototype with the closest camera and worst crowd density. For a side-view mobile game, compare an opaque cap plus a few edge cards against all blended cards at the *same* projected area; for stereo VR account for both views and a shorter frame budget. Keep quality checks (readable silhouette, animation and material response) next to any timings. Exceeding a starting tier is a reason to measure, not permission to silently resize every texture or discard required animation.

## Optional bundled automation

[mesh_stats.py](../../scripts/mesh_stats.py) reports evaluated geometry, estimated split vertices/draws, assigned materials, reachable textures, and bones. A budget verdict appears **only with a selected tier**. These are this tool's reference limits, not hardware facts:

| Tier | Character triangles | Prop triangles | Materials | Max texture dimension | Deform bones |
|---|---:|---:|---:|---:|---:|
| lowpoly | 4,000 | 1,500 | 1 | 512 | 45 |
| mobile | 20,000 | 5,000 | 3 | 2,048 | 75 |
| web | 30,000 | 8,000 | 3 | 2,048 | 100 |
| vr | 40,000 | 10,000 | 3 | 2,048 | 100 |
| console | 80,000 | 35,000 | 4 | 4,096 | 250 |
| pc | 100,000 | 50,000 | 6 | 4,096 | 300 |

[qa_check.py](../../scripts/qa_check.py) has separate mobile/lowpoly **assembly** triangle limits (20,000/4,000 by default), not the prop-specific budget above. See [LOD strategy](lod-and-optimization.md) and [visual QA](asset-qa.md).
