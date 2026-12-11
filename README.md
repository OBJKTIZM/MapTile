# MapTile

MapTile is a local macOS app that stitches overlapping satellite-map screenshots into a zoomable mosaic. Capture adjacent views at the same zoom and orientation, then drop the screenshots into MapTile. The app aligns them automatically, saves the project as it grows, and flags uncertain joins for optional review.

The original goal was to turn a series of screenshots of one area into a single, full-resolution image asset. That asset can support later AI analysis of visible features such as roads, buildings, and vegetation, as well as game-map and 3D asset workflows. MapTile exports a lossless TIFF with a coverage mask and a manifest that records how the screenshots were placed. It preserves the original screenshots.

## Launch

Requires macOS and Python 3.12 or later. Run these commands from the repository root.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m maptile
```

Open the local viewer at [MapTile](http://127.0.0.1:8765/). Drop a batch of PNG or JPEG screenshots onto the mosaic. MapTile copies them into the current project folder. If no project is open, choose **Open** or **New** to import the batch. The Finder button beside the project name opens the folder so you can also add screenshots there directly.

The viewer waits for files to finish copying before checking their joins. It keeps your pan and zoom as the mosaic grows. A later screenshot can automatically connect a source that was waiting for overlap.

During a batch, the status at the bottom right shows the active step and its progress. The previous preview stays visible until the updated layout is ready. MapTile tries whole-pixel shifts first, then fractional shifts, scale, and rotation as needed. For larger collections, it screens possible neighbors before running full registration and checks additional candidates for images that remain pending.

When images have several verified paths to one another, MapTile reconciles their positions together to reduce drift. New overlap can improve earlier placements while the project origin stays anchored. The Alignment panel shows disagreements that remain.

Pass a different folder to watch it, or pass `--batch` to read it once. A list of individual files also runs as a batch. The first usable input anchors the project pixel coordinates. Use `--port 8766` for a second instance. If the source screenshots all have controls in the top-left corner, mask the relevant rectangle with `--mask-corner WIDTH HEIGHT`.

## Reopen a project

Click **Open** in the sidebar and choose the saved project folder. MapTile verifies the saved screenshots and shows the saved overview while it matches new captures. The layout is saved in `.maptile.json` beside the original screenshots. Projects saved under the old `.map-scan.json` name still open and are converted on their next save. To open a folder from the terminal, run `python -m maptile /path/to/project`.

To start fresh, click **New**, name the project, and choose where to put its folder. MapTile saves the empty project immediately.

## Export the mosaic

Under **Export**, click **Mosaic TIFF**, choose a mode, and click **Export TIFF**. MapTile writes a versioned folder under `exports/` and shows the location and download links when the files are ready.

- **Full Mosaic** keeps all covered pixels within the mosaic’s rectangular bounds.
- **Clean Rectangle** finds the largest rectangle with complete native-resolution coverage. The preview outlines the crop and shows its dimensions and the percentage of covered imagery it retains. Interior gaps count as missing coverage.

- `mosaic.tif` is the full-resolution RGB master with 512 × 512 tiles, lossless DEFLATE compression, and internal zoom overviews.
- `coverage.tif` uses the same pixel grid. A value of 255 marks valid imagery, and 0 marks a gap.
- `manifest.json` records the layout revision, pixel origin, source hashes and transforms, and flagged alignment checks.

An export captures the layout shown when you start it. Placement updates can continue while the export writes that snapshot. Use `--exports-dir PATH` to change the destination. To export a saved layout without the viewer, run `python -m maptile /path/to/project --export`.

Add `--clean-rectangle` to that command to export the gap-free crop. The manifest records the cropped origin and bounds, the full mosaic bounds, and the fraction of covered pixels retained.

## Inspect and crop

Drag to pan and scroll to zoom. Use **Fit** at the top right to return to the whole mosaic. Expand **Alignment** and click a flagged join to see its details and source outlines. A source can be placed through a different join while a narrow or conflicting join remains flagged.

The viewer draws a small overview while you move, then loads native-resolution detail for the visible area when you pause at close zoom. It keeps up to 256 MiB of decoded source pixels, 320 MiB of matching data and reduced overview copies, and 64 MiB of screening thumbnails in memory, evicting the least recently used entries. An overview saved in `.maptile.preview` speeds up reopening and can be regenerated from the project. While MapTile is running, temporary copies of the original compressed bytes keep a viewed or exporting revision stable if files in the watched folder change.

Under **Export**, click **Crop PNG** to start with a centered selection or drag a custom rectangle. Use **Preview** to inspect it and **Save PNG** to download it. Crop sizes are in source-resolution project pixels. The crop renders directly from the originals, and the PNG carries an alpha coverage mask and an embedded record of the source transforms. Whole-pixel placements copy source samples. Scale and rotation use bicubic resampling once, during rendering.

The terminal crop uses the saved layout and its pixel coordinates.

```sh
python -m maptile /path/to/project --crop 1160 1575 680 560 --output crop.png
```

Exported bundles remain on disk as independent snapshots of their saved layout.

## Repository layout

- `maptile/` contains the stitcher, local server, and browser UI.
- `docs/` contains the [project brief](docs/PROJECT.md), [implementation plan](docs/PLAN.md), and [decision record](docs/DECISIONS.md).

Keep local projects under `projects/` or outside the checkout. The Git ignore rules exclude local project data, screenshots, and exports.

Run the saved-project and export tests with `python -m unittest discover -s tests`.
