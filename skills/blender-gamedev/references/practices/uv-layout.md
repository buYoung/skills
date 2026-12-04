# UV layout: decide what each channel must preserve

UVs belong to face corners. Two triangles can share a position yet sample different texels there. A seam lets a curved surface flatten; every extra island costs padding and can split runtime vertices. Decide whether a surface needs a unique bake, mirrored color/detail, repeating trim or unique lightmap before optimizing tile occupancy.

## Cut, unwrap, orient, then pack

1. Apply a square numbered checker. Mark seams where distortion or discontinuity is least objectionable: a longitudinal cut on a tube plus separate caps, a garment's sewn seam, the underside of a handle. A hard-normal boundary generally benefits from a UV split for tangent baking; a UV split does **not** automatically require a hard edge.
2. In Edit Mode unwrap along seams. Angle-based/minimum-stretch methods help organic shapes; conformal or Follow Active Quads often suits strips. For a belt, straighten one reference quad, select the connected quad strip with the reference active, and follow it. If a branch or triangle breaks the strip, unwrap that section separately. Verify direction in 3D: a good rectangular island can still run wood grain *across* the beam.
3. Size islands by visible use. Approximate density for a square texture as `resolution × sqrt(UV area / world surface area)` in pixels per metre. Sum absolute face areas before taking the square root. A high mean can hide a tiny face or one badly stretched axis: inspect a checker and the range across islands. Apply the world transform in the measurement, especially on linked nonuniformly scaled instances. One shared UV map cannot satisfy incompatible world densities on every instance.
4. Pack with the *delivered resolution* and mip chain in mind. Eight pixels at 2048 becomes one pixel three mips down. Leave space for both islands' dilated colors; rotate only when material direction permits. A strict occupancy percentage never outranks padding, a bake cage seam or a readable painted mark.

## Reuse color deliberately; keep lighting unique

A mirrored UV can reuse fabric or painted detail if tangent handedness survives export. For a directional bake, isolate the representative side during baking rather than projecting both sides onto the same pixels. Trims can extend in the tiling direction; UV coordinates outside 0–1 are not automatically a defect for a repeating texture. A lightmap is different: give surfaces that receive different lighting distinct islands, within the assigned tile, with padding at **lightmap** resolution. Duplicate a UV channel before rebuilding it. Confirm which UV set every texture uses after import; “two layers exist” is not a check of their contents.

```python
import bpy, math
# Read-only density of the active mesh's first UV set on evaluated world geometry.
ob = bpy.context.object.evaluated_get(bpy.context.evaluated_depsgraph_get())
me = ob.to_mesh()
try:
    me.calc_loop_triangles()
    uv = me.uv_layers[0].uv
    auv = aw = 0.0
    for tri in me.loop_triangles:
        a, b, c = [uv[i].vector for i in tri.loops]
        auv += abs((b.x-a.x)*(c.y-a.y) - (b.y-a.y)*(c.x-a.x)) / 2
        x, y, z = [ob.matrix_world @ me.vertices[i].co for i in tri.vertices]
        aw += (y-x).cross(z-x).length / 2
    print(1024 * math.sqrt(auv / aw) if aw else None)  # 1024-square map, 1 BU = 1 m
finally:
    ob.to_mesh_clear()
```

**Diagnose a seam.** View the same checker with a plain diffuse material, then with the normal map. Checker distortion suggests bad unwrap or inconsistent scale; a seam only in specular points to normals, tangent basis, a mirrored green channel or insufficient bake padding. A line visible only at distance suggests mip bleed. See [baking](texture-baking.md) and [trim/detail workflows](advanced-texturing-and-trim.md).

## Translate density and gutter into game units

Divide pixels/metre by **100** to get px/cm: 256, 512, 1024 and 2048 px/m are 2.56, 5.12, 10.24 and 20.48 px/cm. A 50 cm plank at 5.12 px/cm needs about 256 texels along its length; on a 1K sheet its island spans about 0.25 in that axis. As starting points compare distant modules near 2.56–5.12 px/cm, ordinary props around 5.12–10.24 and hero/first-person markings around 10.24–20.48. These are **tests at a stated camera**, not platform limits. A shared trim can satisfy a long plank without giving each instance its own 1K texture. When the checker is square on one axis but stretched on the other, compare both lengths rather than correcting only the area-based mean.

| Square delivery texture | Starting dilation per island edge | UV distance per side |
|---:|---:|---:|
| 512 | 4 px | 0.0078125 |
| 1024 | 8 px | 0.0078125 |
| 2048 | 16 px | 0.0078125 |
| 4096 | 32 px | 0.0078125 |

These are **per-side** working values: two unrelated islands each needing 8 px of fully dilated color need about **16 px between** their covered edges. A packer's margin may mean the full gap or a fractional UV distance; measure the packed gap in pixels. Halving resolution halves each margin in texels too. A 16 px guard becomes 2 px at mip 3 and 1 at mip 4; a more distant mip can still blend neighbors, especially under anisotropic filtering. Pad *outside* the silhouette with meaningful extended color/normal values, not transparent black. On a tightly packed trim repeat U deliberately and protect the V borders independently. Lightmaps use the bake/lightmap resolution and its own chart rules, not the albedo texture size.

**Before export:** inspect the smallest island, the UV of one known label and a pair of neighboring modular pieces. Compare the same object after applying its parent scale in a test scene. If density differs by a factor of 100, verify whether scene distances are centimetres or metres and whether import scaled the root twice. If texture direction flips on one mirrored part, check tangent handedness, not just U coordinate bounds.

## Optional bundled automation

[uv_pack.py](../../scripts/uv_pack.py) supports smart projection, seam unwrap, minimum stretch or keeping coordinates; keeping the unwrap does not disable packing by itself. Use `--lightmap-only` to build the lightmap without repacking UV0; preserve the master before editing. [texel_density.py](../../scripts/texel_density.py) measures the chosen layer at the requested resolution; only `--set` equalizes islands. Its fit result checks coordinate bounds, not absence of overlap. Shared, by-material, separate and no packing answer different atlas contracts.

Add a lighting map to a copy without repacking the existing color UVs:

```bash
python3 scripts/run_in_blender.py --blend wall.blend scripts/uv_pack.py -- --objects SM_Wall --lightmap-only --res 1024 --save wall_lightmap.blend
```
