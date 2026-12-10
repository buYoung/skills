# Author materials for a metal/roughness renderer

Start with a plausible material response under neutral moving light, not a pleasing screenshot under one HDRI. Base color describes diffuse reflectance for a dielectric and specular tint for a metal. Metalness selects the model; it is not a brightness slider. Roughness changes the spread of reflections: a dark object with a broad readable highlight usually needs roughness or lighting adjustment, not white paint in its base color.

## Calibrate under neutral light before painting

At normal incidence, dielectric reflectance in air is approximately **F0 = ((IOR − 1)/(IOR + 1))²**. At IOR 1.5 that is 0.04 (4%). Principled **Specular IOR Level 0.5** is the neutral multiplier for the IOR-derived response, not 50% reflected light; leave it there for an ordinary dry dielectric unless a measurement or stylization calls for another value. Roughness widens the reflection without turning a dielectric into a conductor. An unpolarized photograph taken at grazing incidence includes Fresnel reflection and is a poor way to sample albedo.

For an opaque non-metal, a useful first review band is **0.02–0.8 linear diffuse reflectance** (roughly 39–231 of 255 in sRGB for neutral gray). Measured dark charcoal and bright snow approach opposite ends; a glowing display, transparent medium or deliberate art direction need not sit in this band. These are screening values, not per-channel clamps on saturated pigments. Avoid encoding a shadow at zero or a highlight at one from a lit photograph. Inspect the image in its source space before exposure and view transform; an sRGB byte of 128 is about 0.216 linear, **not** 0.5.

| Bare conductor | Representative normal-incidence RGB, linear | Reading |
|---|---|---|
| Iron | 0.560, 0.570, 0.580 | Moderate neutral reflectance; rust is a different, dielectric layer. |
| Aluminium | 0.913, 0.922, 0.924 | Bright, nearly neutral; broaden a brushed reflection using roughness/direction, not dark paint. |
| Silver | 0.972, 0.960, 0.915 | Very bright when clean; tarnish changes the surface. |
| Copper | 0.955, 0.638, 0.538 | Warm specular tint, not orange diffuse under a white reflection. |
| Gold | 1.000, 0.766, 0.336 | Blue reflects much less strongly than red. |

These [measured-material reference values](https://dev.epicgames.com/documentation/en-us/unreal-engine/physically-based-materials-in-unreal-engine) are starting points. Use the approximate F0 triplets as **linear** Principled Base Color with Metallic = 1 for a bare surface; do not decode them from sRGB a second time. Alloy, oxide, fingerprints and clear coating change the measured response. Compare a clean swatch and a coated patch under the *same* moving large light. Metalness zero on the opaque paint layer is normally more convincing than reducing the underlying metal's F0 everywhere.

## Decide what is color and what is data

| Signal | Blender and interchange decision |
|---|---|
| Base color and visible emission color | Interpret a display-encoded color image as sRGB (or its actual source color space). Avoid painting cast shadows, white highlights or ambient occlusion into albedo that will be relit. |
| Roughness, metallic, AO, height and masks | Treat as linear data (Non-Color). Metals under opaque paint generally read as dielectric paint until it wears through. Intermediate metallic values often describe filtered boundaries or mixtures rather than a whole homogeneous surface. |
| Tangent normal | Read as data, through a Normal Map node, with the same UV set and tangent convention as the bake. A DirectX-style Y channel may need one inversion for an OpenGL/glTF pipeline; inverting twice recreates the fault. |
| glTF ORM | R = occlusion, G = roughness, B = metallic. Occlusion and metallic-roughness have distinct roles even when they reference the same image. Inspect the exported texture assignments, not just a packed filename. |

Prefer one small test asset with known metal and dielectric zones. In Material Preview and a material render, rotate the light: painted highlights stay fixed, real ones move. If every region looks wet, inspect roughness color space, channel wiring and exposure before changing metalness. In layered materials, mix substrates and roughness alongside color; adding black at every edge is not exposed metal. See [wear layers](smart-wear-layers.md).

**Preserve material identity.** Do not flatten assets whose identity depends on gloss, wetness, translucency, metalness or emission (such as slime, jelly, glass, polished metal/armor or lava) into a single dark matte-clay preset (e.g. Roughness ~0.94, Metallic ~0 and a fixed low-value ceiling). Likewise, do not inject artificial noise or chisel grooves into surfaces that should remain smooth (such as slime, skin or glass) just to satisfy a normal-angle metric like a mean normal deviation threshold.

**Transparency and scale.** Use a silhouette cutout for opaque leaf fragments and alpha blending when fractional transmission is actually needed. A viewport dither setting, an exported glTF alpha mode and an engine's sorting policy are different decisions. Inspect the alpha channel, threshold, sidedness and mips against light and dark backgrounds. A double-sided material doesn't give a sheet a physical edge. On tiling materials, change the mapping scale in known world units; check a logo or directional textile to catch rotated or mirrored UVs. For pixel palettes use nearest sampling; on FBX check texture filtering in the receiving application.

**Alpha at interchange.** Blender 5.3's surface render methods are `DITHERED` and `BLENDED`; a render method is not a glTF alpha mode. OPAQUE ignores alpha. For a binary leaf silhouette feed a thresholded alpha into Principled Alpha (image Alpha → Math Greater Than, e.g. cutoff 0.5 → Alpha). With a recognizable graph the exporter can write `alphaMode: MASK` and its cutoff; inspect the actual JSON (0.5 is the glTF default if the cutoff is omitted). BLEND retains partial coverage but can sort intersecting cards incorrectly. Dithered alone does **not** guarantee MASK. Test a 0.4/0.6 patch at the same cutoff after import, then inspect the distant mip edge.

**Native ORM graph.** From factory startup this builds its own data image, material and exporter-recognized AO input. Use a copy of an existing production image if changing its color space would affect other materials. Add the study material to a UV-mapped test mesh to export it.

```python
import bpy
# Replace the small packed swatch with the real, linear ORM map for production.
mat = bpy.data.materials.new("Surface study")
nt = mat.node_tree
pbr = next(n for n in nt.nodes if n.type == 'BSDF_PRINCIPLED')
pbr.inputs["Metallic"].default_value = 0.0
pbr.inputs["Roughness"].default_value = 0.55
img_node = nt.nodes.new('ShaderNodeTexImage')
orm = bpy.data.images.new("ORM swatch", width=4, height=4, alpha=False)
orm.colorspace_settings.interop_id = "data"
orm.pixels[:] = (0.25, 0.65, 0.15, 1.0) * 16  # write all 4 × 4 texels before packing
orm.pack()
img_node.image = orm
split = nt.nodes.new('ShaderNodeSeparateColor')
nt.links.new(img_node.outputs["Color"], split.inputs["Color"])
nt.links.new(split.outputs["Green"], pbr.inputs["Roughness"])
nt.links.new(split.outputs["Blue"], pbr.inputs["Metallic"])
group = bpy.data.node_groups.get("glTF Material Output")
if group is None:
    group = bpy.data.node_groups.new("glTF Material Output", 'ShaderNodeTree')
    group.interface.new_socket(name="Occlusion", in_out='INPUT', socket_type='NodeSocketFloat')
ao = nt.nodes.new('ShaderNodeGroup')
ao.node_tree = group  # an existing group must have the same Occlusion input
nt.links.new(split.outputs["Red"], ao.inputs["Occlusion"])
```

An image separator without the group instance leaves Red unused; multiplying AO into Base Color is not a substitute for `occlusionTexture`. On export check that the material contains **both** occlusionTexture and metallicRoughnessTexture, that their texture sources and UV sets are the intended ones, and that the RGB pixels are distinct. A visually plausible gray swatch could hide swapped channels.

If it changes only after export, isolate a single Principled material, one connected image per input and explicit UV coordinates. A Blender procedural or complex mix can look correct yet not translate; bake an equivalent map or document an engine-side shader. Check applied textures, missing files, UV selection and decoded pixels. A connected texture with the wrong contents still loads successfully.

## Optional bundled automation

[build_pbr_material.py](../../scripts/build_pbr_material.py) recognizes map suffixes, selects a prefix to avoid binding another asset's images and offers material presets and dual-UV detail. Its default interpolation is Linear, not Closest. Existing ORM supersedes separate AO/roughness/metallic inputs. [surface_workflows.py](../../scripts/surface_workflows.py) offers palette and detail workflows; neither a preset nor an exporter's successful return proves the surface matches the brief.

For a directory containing maps for more than one asset, specify the intended prefix:

```bash
python3 scripts/run_in_blender.py --blend case.blend scripts/build_pbr_material.py -- --objects SM_Case --name M_Case --textures //textures --prefix Case --save case_pbr.blend
```
