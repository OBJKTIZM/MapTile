"""Write a versioned, window-readable asset from a fixed mosaic snapshot."""

from base64 import b64encode
from datetime import datetime, timezone
import json
from os.path import relpath
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from threading import Lock, Thread
from uuid import uuid4
from warnings import catch_warnings, simplefilter

import numpy as np
from PIL.TiffImagePlugin import ImageFileDirectory_v2

from .coverage import find_clean_rectangle
from .project import RENDER_TILE_SIZE as TILE_SIZE, is_whole_pixel_shift

MOSAIC_FILE = "mosaic.tif"
MASK_FILE = "coverage.tif"
MANIFEST_FILE = "manifest.json"
EXPORT_FILES = {MOSAIC_FILE: "image/tiff", MASK_FILE: "image/tiff", MANIFEST_FILE: "application/json"}
EXPORT_ID = re.compile(r"mosaic-\d{8}T\d{6}Z-[0-9a-f]{8}")
FULL_MOSAIC = "full"
CLEAN_RECTANGLE = "clean-rectangle"


class ExportQueue:
    """Keep one export running without blocking the source watcher or viewer."""

    def __init__(self, directory):
        self.directory = Path(directory).resolve()
        self.status = {"status": "idle"}
        self.rectangle = {"status": "idle"}
        self._selection = None
        self._lock = Lock()

    def analyze_rectangle(self, mosaic, revision):
        with self._lock:
            if self.rectangle.get("revision") == revision and self.rectangle["status"] in ("running", "ready"):
                return True
            if self.rectangle["status"] == "running":
                return False
            self.rectangle = {"status": "running", "revision": revision}
            self._selection = None
        Thread(target=self._find_rectangle, args=(mosaic, revision), name="clean-rectangle", daemon=True).start()
        return True

    def _find_rectangle(self, mosaic, revision):
        def report(done, total):
            self.rectangle = {"status": "running", "revision": revision, "completed": done, "total": total}

        try:
            selection = find_clean_rectangle(mosaic, report)
        except Exception as error:
            self.rectangle = {"status": "failed", "revision": revision, "message": str(error)}
            return
        with self._lock:
            self._selection = selection
            self.rectangle = {"status": "ready", "revision": revision, "bounds": selection.bounds,
                              "pixels": selection.pixels, "covered_pixels": selection.covered_pixels}

    def start(self, mosaic, revision, mode=FULL_MOSAIC):
        with self._lock:
            if self.status["status"] == "running":
                return False
            selection = None
            if mode == CLEAN_RECTANGLE:
                if self.rectangle.get("revision") != revision or self.rectangle["status"] != "ready":
                    raise ValueError("Preview the clean rectangle for this mosaic before exporting.")
                selection = self._selection
            self.status = {"status": "running", "message": "Starting export", "revision": revision, "mode": mode}
        Thread(target=self._run, args=(mosaic, revision, mode, selection), name="mosaic-export").start()
        return True

    def _run(self, mosaic, revision, mode, selection):
        def report(message, done=0, total=0):
            self.status = {"status": "running", "message": message, "completed": done,
                           "total": total, "revision": revision, "mode": mode}
            if done == total or done % 50 == 0:
                print(f"{message} {done}/{total}" if total else message, flush=True)

        try:
            target = export_mosaic(mosaic, self.directory, revision, report, rectangle=selection)
            files = [{"name": name, "bytes": (target / name).stat().st_size} for name in EXPORT_FILES]
        except Exception as error:
            self.status = {"status": "failed", "message": str(error), "revision": revision, "mode": mode}
            print(f"Could not export mosaic: {error}", flush=True)
            return
        self.status = {"status": "saved", "id": target.name, "folder": str(target),
                       "files": files, "revision": revision, "mode": mode}
        print(f"Saved mosaic to {target}", flush=True)

    def file(self, export_id, name):
        if name not in EXPORT_FILES or not EXPORT_ID.fullmatch(export_id):
            return None
        folder = self.directory / export_id
        path = (folder / name).resolve()
        return path if path.parent == folder and path.is_file() else None


def _tiff_options(width, height, bands):
    # Count padded tiles and overview storage conservatively before the size
    # of the compressed file is known.
    tiles = ((width + TILE_SIZE - 1) // TILE_SIZE) * ((height + TILE_SIZE - 1) // TILE_SIZE)
    bigtiff = "YES" if tiles * TILE_SIZE**2 * bands > 3 * 1024**3 else "NO"
    return {"driver": "GTiff", "width": width, "height": height, "count": bands, "dtype": "uint8",
            "tiled": True, "blockxsize": TILE_SIZE, "blockysize": TILE_SIZE, "compress": "DEFLATE",
            "BIGTIFF": bigtiff}


def _manifest(mosaic, bounds, revision, destination, created, coverage_pixels, contributors, overviews, rectangle):
    left, top, right, bottom = bounds
    sources = []
    for index, source in enumerate(mosaic.sources):
        mapping = mosaic.placements.get(index)
        sources.append({"id": index, "path": relpath(source.path.resolve(), destination),
                        "sha256": source.content_hash, "width": source.size[0],
                        "height": source.size[1], "top_left_mask": list(source.mask_corner),
                        "source_to_project": mapping.tolist() if mapping is not None else None,
                        "contributes_pixels": index in contributors,
                        "resampled": not is_whole_pixel_shift(mapping) if mapping is not None else False})
    manifest = {
        "schema_version": 1,
        "export_id": destination.name,
        "created_at": created.isoformat(),
        "layout_revision": revision,
        "project_anchor_sha256": mosaic.frame,
        "files": {"mosaic": MOSAIC_FILE, "coverage": MASK_FILE},
        "image": {"width": right - left, "height": bottom - top, "channels": "RGB",
                  "sample_type": "uint8", "tile_width": TILE_SIZE, "tile_height": TILE_SIZE,
                  "compression": "DEFLATE (lossless)", "overview_factors": overviews,
                  "overview_resampling": "nearest"},
        "coordinates": {"axes": {"x": "right", "y": "down"}, "units": "pixels",
                        "project_bounds": list(bounds), "export_origin_in_project": [left, top],
                        "bounds_convention": "left and top inclusive, right and bottom exclusive",
                        "source_transform_convention": "source pixel centers to project pixel centers",
                        "crs": None},
        "coverage": {"valid": 255, "invalid": 0, "valid_pixels": coverage_pixels,
                     "total_pixels": (right - left) * (bottom - top)},
        "rendering": {"overlap_priority": "First valid sample in input order",
                      "resampling": "One bicubic transform from the original where required",
                      "mask_handling": "Require an opaque interpolation neighborhood. Invalid RGB is zero.",
                      "color": mosaic.color, "icc_profile_embedded": bool(mosaic.profile)},
        "sources": sources,
        "alignment": {"placed_sources": len(mosaic.placements),
                      "refinement": mosaic.refinement,
                      "flagged_joins": mosaic.state()["review"], "skipped_inputs": mosaic.skipped},
    }
    if rectangle:
        manifest["selection"] = {"mode": CLEAN_RECTANGLE, "source_mosaic_bounds": list(mosaic.bounds),
                                 "source_covered_pixels": rectangle.covered_pixels,
                                 "retained_coverage_fraction": rectangle.pixels / rectangle.covered_pixels}
    return manifest


def _render_box(mosaic, bounds, window, tiles=None):
    left, top, _, _ = bounds
    x, y = left + int(window.col_off), top + int(window.row_off)
    return mosaic.render_region((x, y, x + int(window.width), y + int(window.height)), tiles=tiles)


def _tiff_tile_size(path):
    # The Rasterio is_tiled heuristic can report false when a 512 px image
    # has one full-width tile per row. Check the physical TIFF tags.
    with open(path, "rb") as stream:
        header = stream.read(8)
        if header[2] == 43:
            header += stream.read(8)
        directory = ImageFileDirectory_v2(header)
        stream.seek(directory.next)
        directory.load(stream)
        return directory.get(322), directory.get(323)


def _verify(mosaic, bounds, master, coverage, overviews, export_id, Window):
    left, top, right, bottom = bounds
    width, height = right - left, bottom - top
    stored_overviews = master.overviews(1)
    for dataset, bands in ((master, 3), (coverage, 1)):
        if (dataset.width, dataset.height, dataset.count) != (width, height, bands):
            raise ValueError("Exported TIFF dimensions or bands do not match the mosaic.")
        if _tiff_tile_size(dataset.name) != (TILE_SIZE, TILE_SIZE):
            raise ValueError("The TIFF is missing its tile layout.")
        if dataset.compression is None or dataset.compression.value.lower() != "deflate":
            raise ValueError("The TIFF does not use lossless DEFLATE.")
        if dataset.crs is not None or dataset.tags().get("MAPTILE_EXPORT_ID") != export_id:
            raise ValueError("The TIFF metadata does not match the export.")
        if dataset.overviews(1) != stored_overviews or len(stored_overviews) != len(overviews):
            raise ValueError("The TIFF overview levels do not match the export.")
    embedded = master.tags(ns="COLOR_PROFILE").get("SOURCE_ICC_PROFILE")
    if mosaic.profile and embedded != b64encode(mosaic.profile).decode("ascii"):
        raise ValueError("The mosaic TIFF is missing the original export color profile.")
    # The centerline window crosses a tile boundary. The edge check includes
    # partial tiles when dimensions are not a multiple of the block size.
    cx = min(width - 1, max(0, (width // (2 * TILE_SIZE)) * TILE_SIZE - 8))
    cy = min(height - 1, max(0, (height // (2 * TILE_SIZE)) * TILE_SIZE - 8))
    windows = (Window(cx, cy, min(17, width - cx), min(17, height - cy)),
               Window(max(0, width - 17), max(0, height - 17), min(17, width), min(17, height)))
    for window in windows:
        expected, _ = _render_box(mosaic, bounds, window)
        rgba = np.asarray(expected)
        if not np.array_equal(np.moveaxis(master.read(window=window), 0, -1), rgba[:, :, :3]):
            raise ValueError("Reading a TIFF window returned different image pixels.")
        if not np.array_equal(coverage.read(1, window=window), rgba[:, :, 3]):
            raise ValueError("Reading a TIFF window returned a different coverage mask.")
    return stored_overviews


def export_mosaic(mosaic, directory, revision=None, progress=lambda _message, _done=0, _total=0: None, *,
                  rectangle=None):
    """Render, verify, and publish a full-resolution asset folder."""
    if not mosaic.bounds:
        raise ValueError("There are no placed screenshots to export.")
    try:
        import rasterio
        from rasterio.enums import Resampling
        from rasterio.errors import NotGeoreferencedWarning
        from rasterio.windows import Window
    except ImportError as error:
        raise RuntimeError("Install the project requirements to enable TIFF export.") from error

    created = datetime.now(timezone.utc)
    export_id = f"mosaic-{created:%Y%m%dT%H%M%SZ}-{uuid4().hex[:8]}"
    directory = Path(directory).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / export_id
    bounds = rectangle.bounds if rectangle else mosaic.bounds
    left, top, right, bottom = bounds
    if rectangle:
        ml, mt, mr, mb = mosaic.bounds
        if not (ml <= left < right <= mr and mt <= top < bottom <= mb and
                rectangle.pixels <= rectangle.covered_pixels <= (mr - ml) * (mb - mt)):
            raise ValueError("The clean rectangle does not match the mosaic.")
    width, height = right - left, bottom - top
    overviews = [factor for factor in (2, 4, 8, 16) if min(width, height) >= factor * 16]
    color = {"SOURCE_ICC_PROFILE": b64encode(mosaic.profile).decode("ascii")} if mosaic.profile else {}
    valid_pixels = 0
    contributors = set()
    total = ((width + TILE_SIZE - 1) // TILE_SIZE) * ((height + TILE_SIZE - 1) // TILE_SIZE)

    with TemporaryDirectory(prefix=".export-", dir=directory) as temporary:
        staging = Path(temporary) / "asset"
        staging.mkdir()
        master_path, coverage_path = staging / MOSAIC_FILE, staging / MASK_FILE
        with catch_warnings(), rasterio.Env(GDAL_PAM_ENABLED="NO", GDAL_CACHEMAX=64 * 1024 * 1024):
            simplefilter("ignore", NotGeoreferencedWarning)
            progress("Writing TIFF tiles", 0, total)
            with (rasterio.open(master_path, "w", **_tiff_options(width, height, 3),
                                photometric="RGB", predictor=2, **color) as master,
                  rasterio.open(coverage_path, "w", **_tiff_options(width, height, 1)) as coverage):
                # A clean rectangle is not aligned to the render grid, so neighboring
                # windows share grid tiles. Render each shared tile once.
                tiles = {}
                for done, (_, window) in enumerate(master.block_windows(1), 1):
                    rendered, used = _render_box(mosaic, bounds, window, tiles)
                    rgba = np.asarray(rendered)
                    master.write(np.moveaxis(rgba[:, :, :3], -1, 0), window=window)
                    coverage.write(rgba[:, :, 3], 1, window=window)
                    valid_pixels += int(np.count_nonzero(rgba[:, :, 3] == 255))
                    contributors.update(used)
                    progress("Writing TIFF tiles", done, total)
                for dataset in (master, coverage):
                    dataset.update_tags(MAPTILE_EXPORT_ID=export_id, TIFFTAG_SOFTWARE="MapTile")
            if rectangle and valid_pixels != width * height:
                raise ValueError("The clean rectangle contains uncovered pixels.")
            if overviews:
                progress("Building zoom overviews")
                for path in (master_path, coverage_path):
                    with rasterio.open(path, "r+") as dataset:
                        dataset.build_overviews(overviews, Resampling.nearest)
            progress("Verifying exported files")
            with rasterio.open(master_path) as master, rasterio.open(coverage_path) as coverage:
                stored_overviews = _verify(mosaic, bounds, master, coverage, overviews, export_id, Window)

        manifest = _manifest(mosaic, bounds, revision, target, created, valid_pixels, contributors,
                             stored_overviews, rectangle)
        (staging / MANIFEST_FILE).write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        staging.rename(target)
    return target
