# MapTile project brief

This brief records the original design. See the [README](../README.md) for the current app and launch instructions.
Prepared: December 10, 2026.

## Purpose

Build a local tool that assembles overlapping satellite-map screenshots into a large, clean image dataset. The user adds images to a watched folder and sees a growing, zoomable mosaic. The exported asset will support later AI analysis of buildings, trees, yards, colors, outlines, and other visible features, potentially feeding game-map and 3D asset creation.

The immediate task is image collection, reliable stitching, and analysis-ready export. The user drops in screenshots and the app makes placement decisions from the available evidence. Placement inspection is optional. Object detection and game generation are later consumers of the asset.

## First milestone — 2 × 2 capture test

Capture four original PNGs in a fixed, flat 2D satellite view. Keep map zoom, orientation, tilt, app or browser zoom, window size, and display scale fixed. Pan horizontally and vertically with roughly one-third overlap in each direction and let the imagery settle before each capture. Keep the originals and label their grid positions so the expected joins are known.

Check all four neighboring joins at native resolution. The two paths from the upper-left capture to the lower-right capture must agree on shared landmarks within the alignment tolerance. The test determines whether the capture workflow supports whole-pixel placement or still needs a geometry correction. See the [capture and alignment gates](PLAN.md#stage-0--run-the-2--2-capture-test).

On the first grid, all four simple shifts exceeded the error limits. Uniform scale and rotation with a shift brought the loop below 0.7 px RMS. Full affine gave similar results. The top join remains flagged because a validation patch exceeded 2 px after swapping the fit and validation sets. See the [first capture grid results](PLAN.md#first-capture-grid-results).

### Evidence from the original pair

Both screenshots are 3696 × 1852 PNGs with the same embedded DELL S2725QS ICC profile. The left side of the second screenshot overlaps the right side of the first by about 30% of the frame width. The best whole-pixel placement put the second screenshot about 2576 pixels right and 146 pixels down. Both screenshots contain window controls in the upper-left corner.

Of 36 native-resolution overlap patches, 18 were used to fit each model and 18 were reserved for validation. The whole-pixel shift had 3.6 px RMS validation error. An affine fit reduced that to 0.8 px RMS. The local horizontal offsets spanned about 13 px, and the projective fit offered no meaningful improvement over affine on this pair. This establishes an affine option to evaluate on the grid. The cause of the varying offset and its behavior across multiple joins remain open.

## User context and agreed assumptions

- Primary computer: Mac. Prefer a simple local workflow without cloud services or accounts.
- Capture each set from the same map source at fixed zoom and orientation. Treat whole-pixel alignment as a result to verify for each set.
- No geographic coordinates, basemap, map projection, or GIS installation is required.
- The target might cover a town roughly one to two miles across, but pixel dimensions and image count determine resource needs. Actual scale and total volume remain unknown.
- Input files may be around 10 MB each. Do not assume that they can be substantially reduced with lossless compression.

## Core workflow

1. Create or reopen a project and select its input folder.
2. Import existing images and watch for new or modified files.
3. Wait until each file is complete and decodable; process it in a background queue.
4. Record source identity, dimensions, and relevant image/color metadata. Detect exact duplicates.
5. Generate a working preview and reusable visual features. Exclude configured screenshot controls or borders through a non-destructive mask.
6. Find candidate matches among original source images and apply the [alignment policy](#alignment-policy) using native-resolution evidence.
7. Place confident matches automatically. Keep ambiguous or disconnected images pending and show the reason.
8. Refresh the affected preview areas and save project state automatically.
9. Retry pending images automatically as new connections become available. Use independent matching neighbors to confirm placement and catch conflicting joins.
10. Export a resolved full-resolution master, coverage mask, and manifest. Provide region extraction for downstream software.

Images may arrive in any order. The app should be able to connect previously separate groups when a bridging image arrives. Sources without visual overlap cannot be automatically positioned relative to each other from appearance alone.

## Initial interface

The live preview is a collection and quality-control tool, rather than a public mapping product.

- Main area: zoomable, pannable mosaic; fit-all and 1:1 inspection.
- Optional overlays: image boundaries, selected source, coverage, alignment warnings.
- Gaps: checkerboard or another explicit missing-data display.
- Show clear source states such as copying, processing, placed, waiting for overlap, duplicate, and failed.
- Keep the controls focused on choosing the folder, navigating the mosaic, optionally inspecting uncertain seams, and exporting.
- Adding an image should not unexpectedly reset the user's zoom or pan.
- Show useful failure reasons without blocking the rest of the queue.

Without a user-defined target boundary, gaps mean uncovered space within the assembled extent; they do not imply a known percentage of the town is complete.

## Alignment policy

| Evidence | Placement decision |
| --- | --- |
| One whole-pixel horizontal and vertical offset fits well across the overlap. | Use the simple shift. Copy selected source pixels directly for the master. |
| A single fractional offset fits across the overlap and rounding fails. | Place automatically using the verified fractional shift. Record that output rendering resamples this source. |
| Local offsets change systematically across the overlap. | Try uniform scale and rotation with a shift. Place automatically when the model passes validation and available neighboring joins agree. |
| Evidence is sparse, ambiguous, inconsistent with the loop, or outside tolerance. | Show why the join is uncertain. Leave any source without another verified path pending and retry it when new overlap arrives. |

Measure alignment in native pixels using distinct landmarks across the overlap and validation patches withheld from fitting. Store residuals and the chosen model with the placement. The [implementation plan](PLAN.md#stage-1--validate-alignment-and-prove-the-export-path) sets provisional tolerances and defines how to test them. Full affine is an experiment for capture sets that demonstrate a need for more than uniform scale and rotation.

## Image fidelity

- Preserve original files unchanged. Keep prepared previews and derived files separate.
- Compose whole-pixel placements by direct pixel selection. For placements with fractional shifts, scale, or rotation, resample once from each original into the export grid. Record the transform, interpolation method, mask treatment, and affected sources in the manifest.
- Do not repeatedly flatten the mosaic and use that flattened result as the source of later matches or exports.
- Preserve source colors in the analysis master. Resolve overlap by selecting source pixels with a documented priority/seam policy. Blending and color balancing are optional derived outputs, not the default master.
- A clean-looking seam is not sufficient proof of accurate alignment. Repeated roads and rooftops can produce false matches.
- Missing regions and excluded screenshot controls must be represented as invalid data, not plausible terrain or ordinary black pixels.
- Preserve available color-profile information and record explicit conversions. Original screenshot colors are not calibrated physical reflectance values.
- No generative filling or super-resolution in the evidence-preserving master. Enhancement cannot establish details absent from the sources.

## Saved project and export contract

A saved project preserves source references, hashes, masks, placement transforms, match evidence, and export settings. Use relative paths where practical so the project can be moved. Detect missing or changed sources on reopen.

The first placed image establishes a stable project pixel frame. Permit negative positions as the mosaic grows left/up. Export may shift these coordinates to a nonnegative raster origin, but must record that shift. Existing object locations must remain traceable across exports.

| Output | Required content |
| --- | --- |
| Full-resolution master | Losslessly compressed tiled TIFF; use BigTIFF if required by output size; zoom overviews for convenient inspection |
| Coverage mask | Same pixel frame as the master; distinguishes valid imagery from gaps and excluded content |
| Manifest | Schema version, project/export identity, dimensions, pixel-coordinate conventions, source placements, export-origin shift, seam policy, color handling, and relative paths |
| Region extraction | Read a requested rectangle at native resolution into an ordinary PNG plus metadata locating it in the project and export |

A COG-style export is an optional interoperability choice; no CRS should be fabricated. Tiled TIFF is the initial direction, subject to a real round-trip read test with the selected libraries. Generate output in blocks instead of requiring a full-town uncompressed canvas in memory. Do not silently export disconnected groups as if their relative positions were known.

## Downstream AI processing

The master must support accessing full-resolution regions without feeding the whole town to a model at once.

- Storage tiles and AI analysis patches are separate concepts. A TIFF might use 512-pixel blocks while a later detector requests larger overlapping patches.
- Analysis patches need configurable overlap and context to reduce boundary truncation. Patch size depends on the model and target objects; it is not fixed yet.
- Patch metadata must map local detections back to stable project coordinates. Duplicate detections across overlapping patches will need reconciliation in the later analysis pipeline.
- Save grayscale, contrast, threshold, edge, and color-adjusted versions as derived layers/crops with processing settings and source references. Never overwrite the master.
- Preserve room for later labels, bounding boxes, polygons, segmentation masks, confidence, and model/version information. Implementing classifiers is outside the first release.
- Distinguish visible roof outlines from inferred building ground footprints. Physical dimensions require an external scale reference that this app does not currently have.

## First-release success criteria

The user can drop overlapping screenshots into a folder and watch the app place them automatically. Uncertain joins are explained in the viewer and reconsidered automatically when more overlap becomes available. Closing and reopening preserves progress. Another program can retrieve correctly located full-resolution crops from the exported master.

The 2 × 2 capture test must establish which alignment path the real workflow supports. Validate the joins and loop at 1:1, then exercise gaps, arrival order, repeated structures, and disconnected images on a broader set. Report measured processing and export performance on the actual machine and images.

## Scope boundaries

In scope: folder ingestion, automatic placement and retry, live preview, optional alignment inspection, persistence, lossless consolidation, coverage and provenance metadata, and crop extraction. Manual placement and image editing are outside the product scope.

Later: full AI classification, editing pipelines, 3D reconstruction, game-engine integrations, multiple zoom levels among source screenshots, arbitrary perspective stitching, geographic mapping, online publishing, and distributable native packaging.

## Reference starting points

- OpenCV stitching concepts: https://docs.opencv.org/4.11.0/d1/d46/group__stitching.html
- GDAL tiled TIFF options and masks: https://gdal.org/en/stable/drivers/raster/gtiff.html
- GDAL COG layout and overviews: https://gdal.org/en/stable/drivers/raster/cog.html
- OpenSeadragon zoomable image formats: https://openseadragon.github.io/examples/creating-zooming-images/
- SAHI paper, relevant to later patch-based detection: https://arxiv.org/abs/2202.06934

These are references, not fixed dependency versions or a requirement to use every library.
