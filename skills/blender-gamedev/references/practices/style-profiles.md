# Translate a style request into technical choices

A style is not a preset. Ask what must remain legible at gameplay distance: silhouette, face, material boundary, repeating module or interaction surface. Separate **appearance** (e.g. painted values), **projection** (e.g. fixed isometric view) and **resource constraint** (e.g. one 512 px atlas). “Stylized” alone fixes none of those numbers. When requirements conflict, name the tradeoff rather than choosing the most restrictive label automatically. Unifying an asset set under one style still preserves distinct material responses rather than flattening every subject to a single matte preset.

| Representation | Spend detail where it survives | Check for a false shortcut |
|---|---|---|
| Faceted / low-poly / retro | Let planes turn the light; use a small chamfer only if the highlight reads. Inspect with and without smooth normals. | A low triangle count with many transparent layers can still be expensive. PS1-inspired texture filtering, screen-space vertex jitter and low-poly geometry are distinct effects. |
| Pixel-3D | Choose a texel grid and consistent density, finite UV islands, a limited palette and nearest magnification. Look at the target size without editor zoom. | Vertex snapping can destroy thin details and apertures. A nearest sampler doesn't pixelate the final frame; a low-resolution render doesn't fix blurred texture sampling. |
| 2.5D / isometric | Test the *actual* projection. Use repeatable origins and enough thickness for rails, signs and eyes to occupy visible pixels. | “2.5D” does not require a single camera angle. Don't remove unseen faces if the camera or equipment can rotate. |
| Designed / NPR | Shape the value masses first, then choose painted gradients, a stepped response, custom normals or an outline if the brief calls for it. | Two-pass hull outlines need a draw/slot budget; baking lighting into color can look wrong under a moving light. |
| Relightable PBR / scan-derived | Work to scale, separate albedo from illumination, reserve correct data channels for normals and material response. | More texture resolution cannot restore an incorrect silhouette or remove baked-in highlights. |

**Camera check:** true isometric projection foreshortens all three axes equally. An orthographic camera at equal absolute X, Y and Z offsets aimed at the origin gives this view (elevation about 35.26°). A 2:1 pixel-art dimetric grid instead uses roughly 30° elevation with a diagonal horizontal bearing. Match the projection used by the project, then compare the rendered features in pixels.

```python
import bpy
from mathutils import Vector
cam = bpy.data.objects.new("Isometric study", bpy.data.cameras.new("Ortho"))
bpy.context.collection.objects.link(cam)
cam.data.type, cam.data.ortho_scale = 'ORTHO', 4
cam.location = (3, -3, 3)
cam.rotation_euler = (Vector((0, 0, 0)) - cam.location).to_track_quat('-Z', 'Y').to_euler()
# Use this camera for a comparison without replacing the artist's scene camera.
```

## Optional bundled automation

For a chosen style see [palette/trim workflows](advanced-texturing-and-trim.md), [outline construction](npr-outlines.md), [PBR and material identity](pbr-materials.md) and [budget measurement](asset-budgets.md). A mesh budget or generated preview can test one constraint; neither chooses the design.
