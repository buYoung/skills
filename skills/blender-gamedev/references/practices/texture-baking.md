# Bake detail onto the mesh that will ship

A high-to-low bake looks up a point on the high surface for each covered texel of the low mesh. A tangent normal stores how that surface normal differs from the low mesh's tangent frame. It cannot repair a poor silhouette, an inverted face or a dented cage. A self-bake instead evaluates the material on the same surface; it can flatten a procedural shader without any high mesh.

## Set up a repeatable selected-to-active bake

1. Keep separate working copies of high, low and optional cage. Check common transforms, alignment, outward normals and the low's unique bake UVs. Lock the **final triangles**, including the diagonal of a nonplanar quad, before the tangent bake. MikkTSpace uses UV orientation, split normals and these triangles; changing any of them afterwards can put an X-shaped crease across a smooth panel.
2. In Cycles assign a target image via the **active Image Texture node in each used low material**. Select the intended high objects, select the low last and make it active. Keep a named target UV set. For a self-bake select the low only and turn Selected to Active off. Avoid sampling from the very image being overwritten.
3. With a simple close-fitting high, start with short ray distance / cage extrusion. Increase enough to reach all of the intended surface but not the back wall or the next part. For deep recesses or a narrow gap, duplicate the final low to build a matching-topology cage and adjust it locally. Cage directions can skew projections on broad tapered faces; add supporting vertices to the low or split a sub-bake by part rather than inflating the whole cage.
4. Dilate islands into padding at the final texture resolution. Do not put two unique surfaces on the same texels. For moving overlaps bake matched high/low pairs in isolation (or translate both copies identically for an exploded projection); assemble the asset again for contact and AO review. Store normal and scalar passes as data, not display colors.

| Symptom | Discriminating check | Likely correction |
|---|---|---|
| Black or empty patches | Bake a flat emission color on the low. If that also fails, inspect active target image, UVs and face orientation before the cage. | Repair degenerate UVs, choose a target image for every used material or provide the missing ray coverage. |
| A nearby bolt imprints through the wall | Re-bake the affected low with only its own high selected. | Shorten the ray distance, edit the cage or isolate the pair. |
| Bevel looks inverted | Move a light across a known convex edge with the normal map on/off. Check color space and Y convention. | Convert the tangent convention once. Don't negate an entire tangent map to fix shared winding. |
| Seams only on import or at distance | Reimport the actual triangulated mesh and compare tangent UV, hard splits and normal-map scale; then inspect lower mips. | Keep bake and runtime triangulation, normals and tangent basis consistent; increase gutter or dilation if lower mips bleed. |
| “Metallic” bake has studio lighting | Compare an unlit scalar routed to emission against a Combined bake. | Bake the scalar value, not the shaded appearance. AO belongs in its own channel; a thickness or curvature approximation is not measured material color. |

**Plain bpy setup.** This selects the destination node; it does not launch a bake or overwrite a file. Use a disposable mesh/material, or make the material single-user first.

```python
import bpy
ob = bpy.context.object
mat = ob.active_material
img = bpy.data.images.new("Tangent study", 256, 256, alpha=False, float_buffer=True)
try:
    img.colorspace_settings.interop_id = "data"
except (AttributeError, TypeError):  # older API or config without the interop ID
    img.colorspace_settings.name = 'Non-Color'
nt = mat.node_tree
target = nt.nodes.new('ShaderNodeTexImage')
target.image = img
nt.nodes.active = target
target.select = True
print(ob.data.uv_layers.active.name, nt.nodes.active.image.name)
```

**Tangent-space control:** duplicate the final low. On one copy flip the diagonal of a single visibly twisted quad, keeping its UVs, material and high source unchanged. Under a moving highlight a new diagonal line with the *same bake* implicates the tangent frame, not insufficient samples. Compare with both copies triangulated identically before changing extrusion. For a logo baked at a shallow angle, inspect the cage ray directions separately: tangent mismatch rotates a normal; skew moves the projected feature itself.

## Choose padding and the Y convention at delivery

Dilation is measured at the resolution actually shipped. Start with **4 / 8 / 16 / 32 px** per side for a 512 / 1K / 2K / 4K square bake; keep room for the *two* opposing dilations between unrelated charts. At mip n each guard shrinks by 2ⁿ. If a 1K bake is reduced to 256 its 8 px guard has become 2 px before runtime mips. In Blender compare a high-contrast neighboring island at full size and the intended lowest mip. If the artifact appears only at a distance, try more gutter/dilated color before moving the cage. See [UV layout](uv-layout.md) for translating that into UV distance and px/cm.

Use the same tangent UVs, triangulation, split normals, MikkTSpace handedness and green-channel convention through bake and import. glTF and Blender use OpenGL-style **+Y** tangent normals; Godot's standard material and the usual Unity normal-map import expect +Y inputs. Unreal's conventional DirectX content expects **−Y**; glTF importers or texture import settings may already convert it. A neutral normal is (0.5,0.5,1): it cannot reveal a Y flip. Bake a ridge on an asymmetrical, **V-directed slope** and compare the lit side as a light moves along +bitangent. Where conversion is needed invert G **once** (1−G, or invert the signed y after decode), not both the exported file and the texture importer. Import as a normal map, with no sRGB transfer on its vector components. Compression or a mirrored tangent frame may also alter highlights; a successful green-flip test is not evidence that the geometry is watertight.

For scalar maps isolate one value at a time: e.g. directly route material Roughness to emission on a copy and compare dark/light patches in linear data. Separate **material AO** from scene contact shadows that will be applied again. Normal output is relative to the low frame, not an RGB photograph; changing view transform or baking a Combined pass into a normal target is not a correction. Save the image to a new path or pack it into the intended artifact; an active target in memory disappears when a headless process exits.

## Optional bundled automation

[bake_maps.py](../../scripts/bake_maps.py) self-bakes without a high mesh; with high objects it uses selected-to-active projection. Supported outputs include normal, AO, base color, roughness, metallic, opacity, emit, ID, position, combined, thickness and curvature. Curvature takes different paths for a high source and a self-bake. With ORM packing, missing channels can be filled with constants; read that report before calling a channel baked. Use an isolated output directory, keep the low triangulation, and inspect the exported material. [Advanced texturing](advanced-texturing-and-trim.md) covers de-lighting and atlases.

For a prepared high/low pair with a unique low UV set:

```bash
python3 scripts/run_in_blender.py --blend housing.blend scripts/bake_maps.py -- --low SM_Housing --high Housing_high --maps normal ao --triangulate --res 1024 --out //bakes --save housing_baked.blend
```
