# MapTile implementation plan

Read [PROJECT.md](PROJECT.md) and [DECISIONS.md](DECISIONS.md) first. The [local prototype](../README.md) watches a screenshot folder and supports saved projects, alignment inspection, native-resolution PNG crops, and full tiled mosaic exports.

## Prototype and release status

The drop-and-stitch workflow runs locally. It has placed the five inputs in `test-images/`, kept narrow joins visible for optional inspection, and produced source-resolution PNG crops. The live watcher passed slow-copy, left/up growth, and unrelated-image checks in a separate test folder.

The 56-image run produced a verified tiled TIFF master, coverage mask, and manifest. The app also reopened the saved project with the same 56 transforms and layout revision, without repeating screening, registration, or refinement. A native crop from the restored layout matched the TIFF and coverage mask exactly. Continue testing automatic placement on other capture sets.

### Larger unattended run

The 56-image capture set placed all inputs in one connected mosaic. Screening reduced 1,540 possible pairs to 181 full alignment checks. The measured command-line run took 81 seconds before preview rendering. The live viewer now reports the active stage and completed checks.

The initial layout spanned 10,123 × 9,690 pixels and flagged 80 joins. Automatic refinement now reconciles verified overlaps together instead of committing the layout to a single path through the captures. The project anchor and selected whole-pixel relationships remain fixed.

On the same 56 inputs, RMS disagreement across held-out patches on 177 trusted overlaps fell from 4.55 px to 0.70 px. All 56 sources remained placed and eight joins remained flagged. In the reported roof crop, the right edge stepped about 9 px at the old seam and about 1 px after refinement. The adjusted layout spans 10,124 × 9,713 pixels.

## Stage 0 — Run the 2 × 2 capture test

1. Capture `A` (upper-left), `B` (upper-right), `C` (lower-left), and `D` (lower-right) from a fixed, flat 2D satellite view. Keep the map zoom, orientation, tilt, app or browser zoom, window size, and display scale constant. Pan about two-thirds of a frame per step, with roughly one-third overlap horizontally and vertically. Wait for imagery to settle and keep each original PNG.
2. Record capture settings, dimensions, embedded ICC profiles, and the position of any window controls or overlays. Mask those areas during matching, along with borders and transparent pixels. Use the original pair as a comparison. Its whole-pixel shift had 3.6 px RMS validation error, and an affine fit reduced that to 0.8 px.
3. Measure `A–B`, `A–C`, `B–D`, and `C–D` using the alignment criteria below. For each join, report overlap, the spread of local offsets, held-out errors, resulting placement decisions, and a 1:1 diagnostic over recognizable features.
4. Compare the two placements of `D` in `A`'s pixel frame via `B` and via `C`. Measure disagreement in pixels at several shared textured locations. Apply the same provisional 1 px RMS and 2 px maximum limits to this loop check. Report disagreement and withhold the affected joins as placement evidence.
5. Record which model passes the pairwise and loop checks. If the evidence remains ambiguous, report the uncertain joins and test the capture setup again before expanding the geometry.

If the grid files are unavailable, keep the real-capture gate pending. The original pair and controlled fixtures can support independent work on the matcher, masks, and export reader.

### First capture grid results

The grid in `test-images/` used captures at 10:26:03 PM (A), 10:26:34 PM (B), 10:26:08 PM (C), and 10:26:43 PM (D). The 10:25:33 PM file was an extra view of A and was outside the loop test. All images were 1978 × 1852 PNGs with the same embedded ICC profile. Horizontal overlaps measured about 69 px and 105 px at the centerline. Vertical overlaps measured about 497 px and 740 px.

| Join | Whole-pixel shift RMS | Shift, uniform scale, and rotation RMS | Full affine RMS |
| --- | ---: | ---: | ---: |
| A–B | 12.73 px | 0.45 px | 0.50 px |
| A–C | 2.20 px | 0.37 px | 0.27 px |
| B–D | 24.31 px | 0.89 px | 0.93 px |
| C–D | 6.58 px | 0.42 px | 0.42 px |
| Loop | 37.66 px | 0.67 px | 0.52 px |

The table uses the first held-out split. Fractional translation gave errors within 0.03 px RMS of the whole-pixel shifts. With the fitting and validation patches swapped, both resampled models still passed the loop, but the top join had a worst held-out error of about 3.5 px under both models. Keep that join flagged. Try the simpler uniform-scale and rotation fit first when a shift fails, and use wider horizontal overlap on the next capture. This test did not establish a need for shear.

## Stage 1 — Validate alignment and prove the export path

The command-line proof and live UI use Python, NumPy, and Pillow. Add a TIFF library with verified windowed reads and writes for the master export. Keep dependency versions, setup, and the launch command documented. Keep original imagery, caches, and generated exports out of version control.

### Alignment acceptance criteria

Compare models against the same distinct, textured validation patches withheld from fitting, with support distributed across the usable overlap. Use pixels at source resolution. Require a clear match and check for any systematic residual drift. Use **1 px RMS and 2 px maximum** as provisional error limits on held-out patches. Revisit these limits after inspecting the grid at 1:1 and document any change.

1. **Whole-pixel shift.** Fit a translation from reliable correspondences and check the best integer placement at native resolution. Accept it when the held-out errors are within both limits, offsets agree across the overlap, and any available loop check passes. Directly copy valid selected source pixels.
2. **Fractional shift.** Use the fractional translation automatically if it passes both limits and has unambiguous support while the integer placement fails. Record that the output resamples this source.
3. **Uniform scale and rotation.** Try this model when translation fails. Accept it when it meets both limits, improves held-out RMS by at least 25% over fractional translation as a provisional threshold, and has sufficient overlap and unambiguous support. Use available loop evidence to look for conflicts. Evaluate full affine separately if a later capture set shows systematic residuals under uniform scale and rotation.
4. **Unresolved join.** Flag low support, plausible competing matches, conflicts, and errors outside the limits. Use any independent verified path that can place the image. Leave unresolved sources pending and retry automatically as matching neighbors arrive.

### End-to-end verification

- Run controlled crop pairs with known integer offsets, including left/up placement. Add a known fractional shift, a mild affine transform, unrelated images, and repeated patterns to exercise the review decisions.
- Inspect real roof and road edges at 1:1. Save diagnostics separately from the original images and record the selected model, held-out errors, and overlap masks.
- Render one verified join into a small tiled TIFF with coverage and a manifest. Reopen it and extract a native-resolution PNG crop that crosses the seam. Verify project coordinates, validity, and ICC profile handling. On an integer fixture, compare selected export pixels with their exact source values.
- For resampled exports, render once from the originals and write the transform, interpolation method, and mask handling to the manifest. Check that excluded controls and missing pixels stay invalid, including at interpolation boundaries.

Finish this stage with a repeatable registration and crop command, documented results from the original pair and grid, and a verified tiled export round trip. The prototype places all grid sources automatically through verified paths and reports the top join separately.

## Stage 2 — Incremental project engine

MapTile automatically saves each completed watched-folder layout to `.map-scan.json`. The saved layout, source hashes, and cached matching evidence are reused on restart. A controlled bridge test verified that a resumed project can place a previously pending source when a new screenshot arrives.

- Define a versioned project state format with source hashes, file paths, masks, pairwise match evidence, and automatic placements.
- Keep one stable project coordinate frame. Support negative coordinates and separate groups with unknown relative positions.
- Match new sources to candidate originals, reusing cached features. Begin with a simple strategy; add candidate indexing only when measurements justify it.
- Reconcile validated overlaps across the connected mosaic and check the resulting geometry on patches reserved for validation. Preserve the project anchor and selected whole-pixel relationships. Keep unresolved conflicts visible for optional inspection.
- Test whether agreement from multiple neighbors can corroborate narrow joins. Store each transform and its evidence with any layout revision.
- Retry pending images and support bridging separate groups. Specify which frame stays fixed and record any moved group's transform.
- Store source priority/seam decisions so preview, export, and crop extraction agree.
- Save state atomically and resume interrupted queues. Handle missing or changed sources explicitly.

Verify out-of-order arrival, a disconnected source that later connects without intervention, contradictory matches, exact duplicate files under different names, and reopen/resume. Reopening the same inputs must preserve placements and evidence.

## Stage 3 — Folder watcher and live preview

- Import existing files and watch for additions and changes.
- Wait for files to finish writing and decode successfully. Deduplicate filesystem events; avoid watching generated outputs recursively.
- Queue work off the UI thread. Retry pending images as their file or match evidence changes while continuing to process other valid images.
- Render a pan/zoom canvas using reduced-resolution previews and detailed regions as needed; do not rebuild one enormous bitmap on every addition.
- Show processing status, source boundaries, gaps, and a read-only list of uncertain joins with optional seam inspection.
- Preserve the viewport while new images are added. Report actual queue and processing times.

Verification: add a file while the preview is open, simulate a slow/incomplete copy, import a corrupt image, restart the application, and pan/zoom while work is queued. Confirm failures remain isolated and actionable.

## Stage 4 — Consolidation and analysis-ready export

The 56-source export was verified at 10,124 × 9,713 px with 512 × 512 tiles, lossless DEFLATE, and four zoom overviews. Rasterio and Pillow both reproduced the 821 × 405 roof-seam crop and its coverage mask exactly. The manifest retains the 56 source placements and eight flagged joins. Native crop and export rendering use the same tile grid.

- Compose only the requested blocks from original imagery using the same validated placement and seam rules as the preview.
- Copy samples directly for integer placements. Record resampling in the manifest. Render from the originals once and use the coverage mask to keep invalid sample neighborhoods out of interpolation.
- Write a losslessly compressed tiled TIFF, enabling BigTIFF as needed, and generate inspection overviews. Do not fabricate a geographic reference.
- Write a coverage mask and manifest. Track selected-source provenance through a source-index raster or reproducible seam/priority metadata; choose the simplest adequate representation.
- Crop to the chosen group's valid extent while keeping internal gaps explicit. Keep disconnected groups in separate exports with their own frames.
- Include the export-to-project coordinate mapping and immutable export/version identifier.
- Provide a CLI or callable operation to extract a native-resolution rectangle as PNG with coordinate metadata. Handle out-of-bounds and partially uncovered requests explicitly.
- Write to temporary output paths and finalize only after successful validation. Do not leave a partial export looking complete.

Verification:

- Reopen the TIFF with an independent read path where practical and read small windows.
- Compare exported valid pixels against selected source pixels for an integer-translation, unblended fixture.
- Confirm gaps and masked controls remain invalid rather than becoming scene content.
- Verify a crop crossing storage-block and source-image boundaries has the expected pixels and coordinates.
- Verify left/up growth and export-origin shifts do not change the meaning of existing project locations.
- Measure peak memory and elapsed export time on available real images. Do not require the whole mosaic in RAM.

## Stage 5 — Handoff and initial release

- Document installation, startup, project creation, automatic placement and pending states, reopening, export, and region extraction.
- Run a representative multi-image collection with the user-supplied imagery when available.
- Summarize demonstrated capabilities, actual measurements, known failures, and remaining constraints.
- Provide one practical launch path. Native installer/signing work is deferred unless requested.
- Keep the next-stage AI interface documented, without implementing a detector or a general image editor in this release.

## Testing approach

Use focused tests for consequential behavior: geometric correctness, false-match rejection, state recovery, unchanged pixels, and coordinate round trips. Small controlled fixtures complement real screenshot tests. Do not add tests that merely duplicate implementation details. Run appropriate checks once they are meaningful, and rerun when relevant changes or failures justify it.

## Defaults and unresolved questions

Proceed with fixed-view, local-only capture. Use automatic whole-pixel placements and validated resampled placements. Inspect actual files before selecting input-format support or memory limits. Calibrate thresholds on a larger capture and document why they changed.

Ask for user input when capture evidence is missing or a product decision materially expands scope. Keep useful independent work moving and verify the analysis asset at native resolution.
