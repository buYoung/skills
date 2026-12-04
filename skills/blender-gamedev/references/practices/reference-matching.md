# Reference-image visual review

Use this loop to compare an asset to the requested design. If there is no reference image, use the brief, the intended gameplay view and the parts that must fit or move; don't invent a reference or require a particular style.

For revisions, inspect and edit the supplied asset in a working copy. A matching object name does not prove a generator owns it. If replacement is refused, keep the original and prototype separately.

1. **Identify what must match.** Record the distinguishing forms, dimensions, part relationships, palette and material response visible in the reference. Note what cannot be inferred (for example, the back of an object in a single front view).
2. **Match the view before judging the mesh.** Set [scale](scene-hygiene.md), projection and viewing distance. A foreshortened limb in perspective can look like a proportion error in an orthographic comparison. Keep a repeatable camera for before/after views.
3. **Inspect the blockout.** Compare the outer contour, major masses and gaps at gameplay size before working on detail. A flat silhouette is useful when shading hides a discrepancy. Use [constructive forms](form-and-blockout.md) or edit the existing mesh; cutouts, asymmetry and focal detail are choices, not mandatory features.
4. **Inspect the assembled result.** Use viewport captures or a [review sheet](asset-qa.md). Compare reference and asset from the same angle, then inspect another view for depth, seams or interference. For a face, inspect the intended expressions as well as neutral; for modular parts, check mating edges and sockets in place rather than only in exploded views. For moving work, inspect representative frames and transitions. Check material appearance in a material render, not just a solid view.
5. **Fix and verify.** Record a concrete mismatch, correct the source and recapture the same view. Finish with the [QA and budget checks](asset-qa.md); for interchange delivery, [verify and inspect the re-import](export-hints.md). Name the views, frames and files actually inspected, distinguishing a visual observation from a script's verdict.

**Two measurements that separate perspective from modeling.** On comparable orthographic views, record a dimensionless ratio (e.g. shoulder span / head width) and the pixel coordinates of two negative spaces (e.g. gaps between arm and torso). In perspective, match the camera first: backing away with a longer lens while keeping subject height constant changes apparent nose-to-ear depth. If the silhouette discrepancy reverses between front and three-quarter views, try a camera change on a **copy** before shrinking the geometry. With only one image, label depth and hidden surfaces as assumptions.

For a 1080p target, compare the asset cropped at its actual on-screen height, say 160 px, as well as a magnified diagnostic crop. A 1 px contour difference there and a 1 px difference in a 1,000 px close-up do not have the same meaning. Mark a mismatch as **measured** (end of strap 3 px outside the agreed contour), **observed** (strap disappears against the background during the turn), or **preference** (a chunkier strap is desired). Change the source or art direction accordingly. Never promote a user's impression into a claimed topology defect, or a good metric into a claim that the user preferred the look.

## Optional bundled automation

[review_shots.py](../../scripts/review_shots.py) can capture repeatable views when a file is available. For a design or critique question, a camera sketch, an annotated view or a native viewport comparison can establish the same discrepancy without running a tool.
