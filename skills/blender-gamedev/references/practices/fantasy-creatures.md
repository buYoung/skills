# Creature form and motion

Work outward from how the creature supports and propels itself. If its design is open, choose an anatomy consistent with the brief rather than fitting the subject to a stock skeleton. A living asset should have appropriate motion unless requested static; a broad fin moving through air or water should not be judged by a quadruped foot-contact test.

## Build motion into the blockout

Mark rigid masses, flexible spans, joint centers and attachment sites. Block the trunk and appendages in a rest pose that leaves room for their intended arcs. At the intended game view, test three poses before adding scales or fur. If shortening a limb or thickening a membrane makes all three poses unreadable, changing the skin texture will not solve it.

| Movement | Geometry and rig choice | Pose check |
|---|---|---|
| Weight-bearing leg | Place hip/shoulder, knee/elbow, ankle/wrist and contact points separately. The elevated hock of a digitigrade leg is not a backwards knee. Volume must shift with the pelvis and shoulder girdle. | In stance track the support surface and foot position. Check for penetration, slip relative to intended travel speed, and a leg snapping straight at full reach. In an in-place clip account for the intended root speed before measuring slip. |
| Wing or broad fin | Give leading spars a pivot and enough membrane strips between moving supports. A membrane can change camber without every point folding at the root. | Compare upstroke, transition and recovery from front and side. Check intersections at the body and continuity where the membrane spans joints. |
| Segmented armor or exoskeleton | Separate rigid plates and bend at pivots; overlap can hide the seam if plates clear one another at full range. Smooth weights are appropriate for the tissue beneath, not automatically for the plates. | Rotate one hinge at a time, then several together. An attached part that stays in place in rest pose may still be weighted to the wrong joint. |
| Tail, tentacle or soft body | Distribute phase shifts and amplitude along a flexible chain, or use volume-preserving shape changes where no skeleton makes sense. | Inspect thickness during the reversal. A tail rotating as one rod, or squash with no lateral bulge, communicates different material from a flexible living surface. |

Block contact, weight transfer and recovery before looping; then add overlapping motion of the tail, ears, skin or gear. A matching first/last pose does not prevent a hitch when velocity reverses or when a foot changes support. Check the assembled load and a second equipment variant at middle frames. For review, orbit in solid mode to see penetrations, then use a material view to check that shading does not disguise a disconnected island. See [rigs and weights](rigging-and-skinning.md) and [clip timing](animation-and-retargeting.md).

## Optional bundled automation

[creature_builder.py](../../scripts/creature_builder.py) builds six prototype families: quadruped, dragon, golem, arachnid, tentacle orb and undead. A variant belongs to one family. The default family is dragon; rig and animation are on by default and action generation needs a rig. The returned mesh, armature, action and sockets describe the generated asset, not proof of natural motion. [rigify_build.py](../../scripts/rigify_build.py) also offers animal metarigs; [stress_poses.py](../../scripts/stress_poses.py) recognizes certain bone names and is a diagnostic pose set, not locomotion. Model or rig directly when these recipes don't fit.
