# MapTile decision record

Prepared December 10, 2026. These decisions capture the originating discussion. Update this file when evidence changes a decision, retaining the reason and practical consequence.

## D01 — The output serves later AI analysis

Status: agreed.

The primary deliverable is an analysis-ready image asset for examining buildings, trees, yards, colors, and shapes, potentially supporting game-map creation. The live viewer supports collection and inspection. Public map publishing is outside scope.

Consequence: fidelity, traceable coordinates, windowed access, and source provenance take priority over cosmetic seam hiding.

## D02 — No geolocation required

Status: agreed.

Use image pixel coordinates. No basemap, CRS, GIS dependency, or fabricated geographic reference is required. Physical dimensions cannot be inferred without a separate scale reference.

## D03 — Test whole-pixel translation first

Status: updated after measuring the original pair and first 2 × 2 capture grid.

The original plan assumed that fixed zoom and orientation would support translation-only placement. On the first pair, the whole-pixel shift had 3.6 px RMS error on held-out native-resolution patches, versus 0.8 px for affine. All four simple shifts also failed on the first grid. A shift with uniform scale and rotation passed the loop and performed about as well as full affine. The top join exceeded the maximum error in one validation split and remains in review. See the [first capture grid results](PLAN.md#first-capture-grid-results).

Use a whole-pixel shift when it passes the measured criteria. Place automatically with a fractional shift or with uniform scale and rotation when the evidence passes the [validation criteria](PLAN.md#stage-1--validate-alignment-and-prove-the-export-path). Record geometry and interpolation for resampled output.

## D04 — Preserve originals and use derived previews

Status: agreed.

Original screenshots remain unchanged. Working previews, feature caches, exports, and enhanced versions are separate. Reducing preview resolution is acceptable; reducing master resolution is not the default optimization.

Consequence: lossless compression has no guaranteed reduction ratio. Decoded memory depends on pixel count, not just compressed file size.

## D05 — Match source images; keep a saved layout

Status: agreed.

Store placements and match evidence instead of repeatedly flattening and recompressing a growing mosaic. Use original sources for final rendering and matching, with reusable previews/features for speed.

Consequence: the app decides placements from the available evidence. Uncertain sources stay pending and are retried when stronger overlap arrives. A new bridge can connect separate groups automatically. The viewer explains uncertain joins and allows optional inspection.

## D06 — Resolve overlap without default color blending

Status: agreed direction for analysis use.

The master should select original source pixels under a documented seam/priority rule. Color balancing, feathering, and other alterations can exist as derived versions.

Consequence: retain provenance and inspect seam accuracy. Seam selection removes duplicate coverage in the master; it does not repair misalignment. Any unavoidable resampling must be explicit.

## D07 — Use tiled storage and smaller overviews

Status: selected direction; library implementation to verify.

A full-resolution, losslessly compressed tiled TIFF with inspection overviews is the initial consolidated format. BigTIFF is appropriate if needed. One large internally tiled file can support efficient partial reads; a single giant JPEG/PNG is not the default master.

Consequence: generate and read blocks with bounded memory. Smaller overview layers support viewing; AI detail extraction uses the full-resolution layer. A separate tile-folder export is optional.

## D08 — Storage tiles differ from analysis patches

Status: agreed.

Internal blocks organize storage. AI patches are task-dependent crops that may be larger and overlap. Their local coordinates must map back to the project. Later analysis must reconcile duplicate detections from overlapping patches.

Consequence: do not fix the future detector's input size to the TIFF block size or bake one model into the stitcher.

## D09 — Coordinate identity must survive project growth

Status: engineering default required by the agreed analysis workflow.

Use a stable project frame anchored to the first placed image. Allow negative positions. Record any export-origin shift and coordinate conventions. Version exports and record any layout revisions that move sources or groups.

Consequence: a result stored at a pixel location remains interpretable after adding images to the left or top. Moving an already analyzed source requires invalidating or transforming affected results; never silently reuse them.

## D10 — Missing data and screenshot controls are explicit

Status: agreed requirement; exact masking method to test.

Exclude visible window controls or other UI through reversible masks. Export valid-data coverage. Do not fill missing regions with invented content or treat them as ordinary scene pixels.

Consequence: a clean rectangular bounding box can still contain gaps. Coverage percentage requires a target boundary that has not been defined.

## D11 — Image modifications are reproducible derivatives

Status: agreed.

Grayscale, contrast changes, thresholding, edge maps, and color correction must be saved separately with source coordinates and parameters. Do not overwrite the evidence-preserving master. Measure screenshot colors from the unmodified representation with documented color handling.

Consequence: processing may reveal existing contrast; it cannot establish absent detail. Roof boundaries, ground footprints, and inferred 3D geometry must be distinguished.

## D12 — Local first; stage the scope

Status: agreed product direction; stack still open.

Run the 2 × 2 capture test and prove the alignment-to-crop path before building the incremental engine and live UI. AI classifiers, game generation, online hosting, and native distribution packaging are deferred.

Consequence: choose a small practical stack for the actual machine, document it, and proceed through the plan without routine approval pauses. Escalate missing evidence and material changes in scope.
