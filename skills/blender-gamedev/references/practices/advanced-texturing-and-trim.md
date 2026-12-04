# Reusable surfaces: choose the mapping before painting

A unique unwrap buys one image location per surface point. A trim, palette, tile or vertex mask saves memory by deliberately reusing information. Decide which marks must stay unique (logo, damage, baked occlusion) and which can repeat (grain, panel edges). Check at gameplay resolution and at the next smaller mip; a detailed atlas seen only at full size is not evidence of readable detail in game.

## Trims, decals and palettes

**Horizontal trim sheet:** lay out bands with appropriate physical widths and gutters. For a long molding, map the length along the repeating U direction, V between the padded edges of one band. Straighten a reference quad and propagate along the strip. Preserve phase across modular joints and split at a deliberate change of material or direction. Painting unrelated parts into the same repeating band prevents later unique edits. A trim normal encodes tangent direction; rotating a UV strip can rotate its highlight.

**Mesh decal:** project a small sheet onto the host and match the exterior shading normals. Use enough separation to avoid depth fighting, not so much that the label floats in silhouette. Check the grazing view and the largest viewing distance. Thin surfaces and concave corners can project to the wrong side; restrict the target or divide the decal. Inspect the decal *with* the host. Use unique UV space instead if a decal adds more overdraw, sorting and draw calls than it saves.

**Pixel-3D and gradient palettes:** project a face into a finite patch within a swatch, not a single UV point (zero UV area makes a tangent basis undefined). Set nearest magnification if visible texel steps matter, align seams to texels and leave padding around swatches. A grid imposed on mesh positions changes geometry; it is not a post-process on a finished image. Verify the intended density and the shape of thin details on the receiving mesh.

## Data masks, atlas consolidation and detail UVs

Use vertex **color as data** only when the receiver knows its domain, channel meanings and color interpretation. A point-domain mask interpolates across shared positions; a corner-domain mask can break at an edge. Sparse vertices cannot encode a sharp small patch without extra cuts or a texture. Vary each RGBA channel independently under a debug color. For stylized face shading a smoothed proxy normal can stabilize the brow/nose lighting; a 2D threshold/SDF texture can move the drawn shadow boundary with a light angle. Restrict altered normals to the face and test the transition at ears and neck. A shader-specific threshold is not a physically lit normal map.

For tileables, compare **opposite borders and derivatives**: matching albedo endpoints do not guarantee seamless slopes in a height-derived normal. Tile in both axes, view at grazing light and repeat at small mips. For a dual-UV material pin logos to a unique map while independently scaling or rotating the detail map. The receiving tangent basis must match the normal map's UVs. When the target only supports one channel, bake a fallback at a documented distance; high frequency that exceeded that resolution cannot survive.

For a named detail UV, inspect `normalTexture.texCoord` on the exported material: it is typically 1 on a two-UV mesh but may be 2 if a lightmap already occupies the second layer. Preserve the source UVs; do not rename the primary layer as the detail target.

Atlas together only materials with compatible alpha, sidedness, lighting model and desired texel density. Preserve the source's existing texture mapping while baking *into* a new UV layout. Render both before and after under the same light. Combining slots is useful only if the exported primitives/draws actually reduce without overlarge maps.

## Projection and scans

Project front/back/side views with depth and facing tests: a camera shouldn't paint through an ear onto the far cheek. Blend grazing projections less and repair regions no camera saw. A synthetic fill is not observed reference detail. For scan albedo, compare material under reversed lighting: a cast shadow stuck in base color means illumination was baked in twice. Remove the lighting gradient and specular spots on a copy; clipped highlights do not contain the lost color.

## Optional bundled automation

[surface_workflows.py](../../scripts/surface_workflows.py) dispatches ten operations: `trim_sheet`, `decal_mesh`, `gradient_pixel3d`, `anime_face_sdf`, `rgba_mask`, `delight_scan`, `merge_atlas`, `tileable_pbr`, `multiview_paint`, `dual_uv_detail`. They do not all operate on the selection: tileable PBR generates maps, a mesh decal takes a host, and multiview paint takes positional images (front, back, left, top) with synthesized missing views. Pixel3D mode snaps mesh vertices even without an explicit snap flag. Use a working copy and a fresh texture directory. In a dual-UV bend report, `weighted_rig` tests a positively weighted deform bone on the actual mesh (check the displacement to see if it moved); `temporary_rig` tests a disposable copy, not the character’s skin binding. A locked weighted rig can legitimately report no motion. Palette, tile, decal, merged-atlas and dual-UV generators refuse a same-named material they did not create, including older untagged outputs; choose a new asset name instead of overwriting it. [UV layout](uv-layout.md) · [PBR](pbr-materials.md).

```bash
python3 scripts/run_in_blender.py --blend prop.blend scripts/surface_workflows.py -- --op gradient_pixel3d --objects SM_Prop --palette-mode pixel3d --res 128 --pixel-density 64 --out //textures --save prop_pixel.blend
```
