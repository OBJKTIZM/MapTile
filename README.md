# MapTile

MapTile stitches overlapping satellite screenshots into a zoomable mosaic on your Mac. It tries whole-pixel shifts first, then fractional shifts, scale, and rotation as needed. The Alignment panel flags uncertain joins for review.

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

During a batch, the status at the bottom right shows the active step and its progress. The previous preview stays visible until the updated layout is ready. For larger collections, MapTile screens possible neighbors before running full registration and checks additional candidates for images that remain pending.

When images have several verified paths to one another, MapTile reconciles their positions together to reduce drift. New overlap can improve earlier placements while the project origin stays anchored. The Alignment panel shows disagreements that remain.

Pass a different folder to watch it, or pass `--batch` to read it once. A list of individual files also runs as a batch. The first usable input anchors the project pixel coordinates. Use `--port 8766` for a second instance. If the source screenshots all have controls in the top-left corner, mask the relevant rectangle with `--mask-corner WIDTH HEIGHT`.

## Reopen a project

Click **Open** in the sidebar and choose the saved project folder. MapTile restores its layout and watches for new screenshots. The layout is saved in `.map-scan.json` beside the original screenshots. Existing projects keep working under the new app name. To open a folder from the terminal, run `python -m maptile /path/to/project`.

To start fresh, click **New**, name the project, and choose where to put its folder. MapTile saves the empty project immediately.

## Export the mosaic

Under **Export**, click **Mosaic TIFF** to save the current stitched layout. MapTile writes a versioned folder under `exports/` and shows the location and download links when the files are ready.

- `mosaic.tif` is the full-resolution RGB master with 512 × 512 tiles, lossless DEFLATE compression, and internal zoom overviews.
- `coverage.tif` uses the same pixel grid. A value of 255 marks valid imagery, and 0 marks a gap.
- `manifest.json` records the layout revision, pixel origin, source hashes and transforms, and flagged alignment checks.

An export captures the layout shown when you start it. Placement updates can continue while the export writes that snapshot. Use `--exports-dir PATH` to change the destination. To write the same bundle without the viewer, run `python -m maptile /path/to/project --export`.

## Inspect and crop

Drag to pan and scroll to zoom. Use **Fit** at the top right to return to the whole mosaic. Expand **Alignment** and click a flagged join to see its details and source outlines. A source can be placed through a different join while a narrow or conflicting join remains flagged.

The viewer draws a small overview while you move, then loads native-resolution detail for the visible area when you pause at close zoom. It keeps up to 256 MiB of decoded source pixels and 320 MiB of matching data in memory, evicting the least recently used entries. An overview saved in `.map-scan.preview` speeds up reopening and can be regenerated from the project. While MapTile is running, temporary copies of the original compressed bytes keep a viewed or exporting revision stable if files in the watched folder change.

Under **Export**, click **Crop PNG** to start with a centered selection or drag a custom rectangle. Use **Preview** to inspect it and **Save PNG** to download it. Crop sizes are in source-resolution project pixels. The crop renders directly from the originals, and the PNG carries an alpha coverage mask and an embedded record of the source transforms. Whole-pixel placements copy source samples. Scale and rotation use bicubic resampling once, during rendering.

The same crop renderer is available without the viewer.

```sh
python -m maptile /path/to/project --crop 1160 1575 680 560 --output crop.png
```

Exported bundles remain on disk as independent snapshots of their saved layout.

## Repository layout

- `maptile/` contains the stitcher, local server, and browser UI.
- `docs/` contains the [project brief](docs/PROJECT.md), [implementation plan](docs/PLAN.md), and [decision record](docs/DECISIONS.md).

Keep local projects under `projects/` or outside the checkout. The Git ignore rules exclude local project data, screenshots, and exports.
