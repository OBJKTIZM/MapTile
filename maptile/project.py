"""Lay out verified joins and render previews and native-resolution regions."""

from dataclasses import dataclass, replace
from io import BytesIO
from itertools import combinations
import json

import numpy as np
from PIL import Image, ImageChops
from PIL.PngImagePlugin import PngInfo

from .alignment import (MAX_LIMIT, MIN_NEIGHBOR_SCORE, RMS_LIMIT, Candidate, RegistrationImage,
                        align, project, screen_pair)
from .images import SourceImages
from .layout import refine_layout

IMAGE_TYPES = {".png", ".jpg", ".jpeg"}
MAX_CROP_EDGE = 4096
RENDER_TILE_SIZE = 512
VIEWER_PNG_COMPRESSION = 3
MIN_CORRECTED_OVERLAP = 0.045
SCREEN_FROM = 16
FALLBACKS_PER_SOURCE = 4


@dataclass(frozen=True)
class LayoutHistory:
    """Reusable alignment evidence and the exact published layout."""

    mask_corner: tuple[int, int]
    source_hashes: tuple[str, ...]
    placements: dict[int, np.ndarray]
    join_order: tuple[tuple[int, int], ...]
    used_pairs: frozenset[tuple[int, int]]
    matches: dict[tuple[str, str], Candidate | None]
    screened: dict[tuple[str, str], float]
    refinement: dict | None


class SavedLayoutMismatch(ValueError):
    """The current screenshots cannot reproduce the saved layout exactly."""


def _corners(source):
    width, height = source.size
    return np.array([[0, 0], [width, 0], [0, height], [width, height]])


def _overlap(a, b, matrix):
    """Bounding-box overlap fraction along the axis with the least overlap."""
    new_corners = project(matrix, _corners(b))
    lower = np.maximum(new_corners.min(axis=0), 0)
    upper = np.minimum(new_corners.max(axis=0), a.size)
    return float(np.clip(np.min((upper - lower) / a.size), 0, 1))


def _bounds(source, matrix):
    corners = project(matrix, _corners(source))
    return (*np.floor(corners.min(axis=0)).astype(int), *np.ceil(corners.max(axis=0)).astype(int))


def _sample_corner_matrix(matrix):
    adjusted = matrix.copy()
    adjusted[:2, 2] += 0.5 - matrix[:2, :2] @ np.array([0.5, 0.5])
    return adjusted


def _contributors(pasted, clip):
    """Sources whose pasted pixels fall inside clip, or anywhere when clip is None."""
    return sorted(index for index, mask, (left, top) in pasted
                  if clip is None or mask.crop((clip[0] - left, clip[1] - top,
                                                clip[2] - left, clip[3] - top)).getbbox())


def _overview_level(scale_x, scale_y):
    """The largest power-of-two reduction, up to 8, that stays at or above the output scale."""
    scale = max(scale_x, scale_y)
    level = 1
    while level < 8 and level * 2 * scale <= 1:
        level *= 2
    return level


def is_whole_pixel_shift(matrix):
    return (np.allclose(matrix[:2, :2], np.eye(2), atol=1e-9, rtol=0) and
            np.allclose(matrix[:2, 2], np.rint(matrix[:2, 2]), atol=1e-9, rtol=0))


class Mosaic:
    def __init__(self, paths, mask_corner=(0, 0), progress=lambda _message: None, *,
                 previous=None, fingerprints=None, on_progress=None, saved_layout=None,
                 require_saved_layout=False, images=None):
        paths = list(paths)
        self.images = images if images is not None else (previous.images if previous else SourceImages())

        def report(phase, done, total):
            if on_progress is not None:
                on_progress(phase, done, total)
            elif done == 0 or done == total or done % 25 == 0:
                progress(f"{phase} {done}/{total}")

        seen = set()
        self.sources = []
        self.skipped = []
        self.joins = []
        self.source_cache = {}
        self.match_cache = {}
        self.screen_cache = {}
        self.mask_corner = mask_corner
        self.bounds = None
        self.frame = None
        self.color = None
        self.placements = {}
        self.used = set()
        self.refinement = None
        self.restored = False
        if previous and previous.mask_corner != mask_corner:
            previous = None
        old_sources = previous.source_cache if previous else {}
        history = previous.history() if previous else saved_layout
        if history and history.mask_corner != mask_corner:
            history = None
        old_matches = history.matches if history else {}
        old_screen = history.screened if history else {}
        known_hashes = frozenset(history.source_hashes) if history else frozenset()
        report("Reading screenshots", 0, len(paths))
        for index, path in enumerate(paths, 1):
            expected = fingerprints.get(path) if fingerprints is not None else None
            cached = old_sources.get(path)
            if cached is not None and cached[0] == expected:
                _, source, message = cached
            else:
                try:
                    source = self.images.import_source(path, mask_corner, expected, known_hashes)
                    message = ""
                except (OSError, ValueError, Image.DecompressionBombError):
                    source = cached[1] if cached else None
                    message = "Could not read screenshot"
                    if source is not None:
                        message += ". Showing the previous version"
            self.source_cache[path] = (expected, source, message)
            report("Reading screenshots", index, len(paths))
            if message:
                self.skipped.append(f"{path.name} · {message}")
            if source is None:
                continue
            if source.content_hash in seen:
                self.skipped.append(f"{path.name} · Duplicate")
                continue
            seen.add(source.content_hash)
            self.sources.append(source)
        source_hashes = tuple(source.content_hash for source in self.sources)
        if require_saved_layout and (history is None or source_hashes != history.source_hashes):
            raise SavedLayoutMismatch("The screenshots no longer match the saved layout. Open the project to update it.")
        if not self.sources:
            if fingerprints is None:
                raise ValueError("No readable PNG or JPEG screenshots were found.")
            self.restored = bool(history is not None and not history.source_hashes and previous is None)
            return
        self.frame = source_hashes[0]

        def add_join(a, b, estimate):
            key = (source_hashes[a], source_hashes[b])
            self.match_cache[key] = estimate
            self.screen_cache.pop(key, None)
            if estimate is None:
                return
            estimate = replace(estimate)
            overlap = _overlap(self.sources[a], self.sources[b], estimate.matrix)
            if estimate.accepted and estimate.model == "Scale + rotation" and overlap < MIN_CORRECTED_OVERLAP:
                estimate.reason = "Very narrow overlap. Insufficient evidence to place from this join"
            self.joins.append((a, b, estimate, overlap))

        if history and source_hashes == history.source_hashes:
            self.match_cache = dict(old_matches)
            self.screen_cache = dict(old_screen)
            for a, b in history.join_order:
                add_join(a, b, old_matches[source_hashes[a], source_hashes[b]])
            self._retain_placements(history, source_hashes)
            self.refinement = history.refinement
            self.restored = previous is None
            if self.restored:
                report("Restored saved placements", len(self.placements), len(self.sources))
            self._finish_layout()
            return

        pending = []
        for a, b in combinations(range(len(self.sources)), 2):
            key = (source_hashes[a], source_hashes[b])
            if key in old_matches:
                add_join(a, b, old_matches[key])
            else:
                pending.append((a, b))

        matching = [RegistrationImage(source, self.images) for source in self.sources] if pending else []
        primary = []
        reserve = []
        if len(self.sources) < SCREEN_FROM:
            primary = [(a, b, None) for a, b in pending]
        elif pending:
            report("Finding likely neighbors", 0, len(pending))
            for index, (a, b) in enumerate(pending, 1):
                key = (source_hashes[a], source_hashes[b])
                if key in old_screen:
                    score, hint = old_screen[key], None
                else:
                    score, hint = screen_pair(matching[a], matching[b])
                if score >= MIN_NEIGHBOR_SCORE:
                    primary.append((a, b, hint))
                else:
                    self.screen_cache[key] = score
                    reserve.append((score, a, b))
                report("Finding likely neighbors", index, len(pending))

        def check(jobs, phase):
            if not jobs:
                return
            report(phase, 0, len(jobs))
            for index, (a, b, hint) in enumerate(jobs, 1):
                add_join(a, b, align(matching[a], matching[b], hint))
                report(phase, index, len(jobs))

        check(primary, "Checking likely joins" if len(self.sources) >= SCREEN_FROM else "Checking joins")
        self.placements[0] = np.eye(3)
        if history:
            self._retain_placements(history, source_hashes)
        self._place()
        if reserve and len(self.placements) < len(self.sources):
            attempts = {index: 0 for index in range(len(self.sources)) if index not in self.placements}
            extra = []
            for _, a, b in sorted(reserve, reverse=True):
                waiting = [index for index in (a, b) if index in attempts]
                if any(attempts[index] < FALLBACKS_PER_SOURCE for index in waiting):
                    extra.append((a, b, None))
                    for index in waiting:
                        attempts[index] += 1
            check(extra, "Retrying pending screenshots")
            self._place()
        if len(self.joins) >= len(self.placements):
            report("Reconciling overlapping paths", 0, 0)
            self.placements, self.refinement = refine_layout(self.placements, self.joins, self.used)
        self._finish_layout()

    def history(self):
        return LayoutHistory(
            self.mask_corner, tuple(source.content_hash for source in self.sources),
            self.placements, tuple((a, b) for a, b, _, _ in self.joins),
            frozenset(self.joins[i][:2] for i in self.used),
            self.match_cache, self.screen_cache, self.refinement,
        )

    def _finish_layout(self):
        self._flag_conflicts()
        self.footprints = {i: _bounds(self.sources[i], matrix) for i, matrix in self.placements.items()}
        boxes = np.array(list(self.footprints.values()))
        self.bounds = (*boxes[:, :2].min(axis=0).tolist(), *boxes[:, 2:].max(axis=0).tolist())
        self._set_color_profile()

    def _retain_placements(self, history, source_hashes):
        """Retain the existing layout when the update consists only of additions."""
        if source_hashes[:len(history.source_hashes)] != history.source_hashes:
            return
        self.placements.update(history.placements)
        self.used = {index for index, (a, b, _, _) in enumerate(self.joins) if (a, b) in history.used_pairs}

    def _place(self):
        verified = sorted(
            ((i, a, b, result, overlap) for i, (a, b, result, overlap) in enumerate(self.joins) if result.accepted),
            key=lambda join: ((0.15 + join[3].rms) / np.sqrt(max(join[4], 0.01)),
                              -len(join[3].left_points)))
        # Only proven edges can place a source. A flagged redundant seam can
        # still be inspected when an independent route places both images.
        while True:
            for index, a, b, result, _ in verified:
                if (a in self.placements) == (b in self.placements):
                    continue
                if a in self.placements:
                    self.placements[b] = self.placements[a] @ result.matrix
                else:
                    self.placements[a] = self.placements[b] @ np.linalg.inv(result.matrix)
                self.used.add(index)
                break
            else:
                break

    def _flag_conflicts(self):
        for index, (a, b, result, _) in enumerate(self.joins):
            if a not in self.placements or b not in self.placements or not result.validated:
                continue
            if index in self.used and self.refinement is None:
                continue
            inferred = np.linalg.solve(self.placements[a], self.placements[b])
            drift = np.linalg.norm(project(inferred, result.right_points) -
                                   project(result.matrix, result.right_points), axis=1)
            rms = np.sqrt(np.mean(drift**2))
            if rms > RMS_LIMIT or drift.max() > MAX_LIMIT:
                label = "Placed overlap" if index in self.used else "Alternate path"
                conflict = f"{label} differs by {rms:.2f} px RMS"
                result.reason = f"{result.reason}. {conflict}" if result.reason else conflict

    def _set_color_profile(self):
        profiles = {self.sources[index].profile for index in self.placements}
        self.convert_to_srgb = len(profiles) > 1
        if self.convert_to_srgb:
            self.profile = self.images.srgb.tobytes()
            self.color = "Mixed profiles converted to sRGB. Untagged sources treated as sRGB"
        else:
            self.profile = next(iter(profiles))
            self.color = "Shared source ICC profile" if self.profile else "Untagged source RGB"

    def _render_window(self, box, scale_x=1.0, scale_y=1.0, clip=None):
        output, pasted = self._compose(box, scale_x, scale_y)
        return output, _contributors(pasted, clip)

    def _compose(self, box, scale_x=1.0, scale_y=1.0):
        """Render a window and record each source's pasted mask for contributor checks."""
        x, y, x1, y1 = box
        width = max(1, round((x1 - x) * scale_x))
        height = max(1, round((y1 - y) * scale_y))
        output = Image.new("RGBA", (width, height))
        pasted = []
        target_from_project = np.array([[scale_x, 0., -x * scale_x], [0., scale_y, -y * scale_y], [0., 0., 1.]])
        for index in sorted(self.placements):
            a, b, c, d = self.footprints[index]
            if c <= x or a >= x1 or d <= y or b >= y1:
                continue
            source = self.sources[index]
            transform = self.placements[index]
            mapping = target_from_project @ _sample_corner_matrix(transform)
            # Overviews sample a cached, box-filtered level of each source instead of the
            # full-resolution pixels, and only transform the source's own footprint.
            level = _overview_level(scale_x, scale_y)
            if level > 1:
                original = self.images.level(source, level, self.convert_to_srgb)
                mapping = mapping @ np.diag([level, level, 1.])
                fl, ft = np.floor([(a - x) * scale_x - 2, (b - y) * scale_y - 2]).astype(int)
                fr, fb = np.ceil([(c - x) * scale_x + 2, (d - y) * scale_y + 2]).astype(int)
                fl, ft, fr, fb = max(0, fl), max(0, ft), min(width, fr), min(height, fb)
                if fr <= fl or fb <= ft:
                    continue
                mapping = np.array([[1., 0., -fl], [0., 1., -ft], [0., 0., 1.]]) @ mapping
                inverse = np.linalg.inv(mapping)[:2].ravel()
                pixels = original.transform((fr - fl, fb - ft), Image.Transform.AFFINE, inverse,
                                            Image.Resampling.BICUBIC, fillcolor=(0, 0, 0, 0))
                valid = self.images.safe_alpha(source, original, level).transform(
                    pixels.size, Image.Transform.AFFINE, inverse, Image.Resampling.NEAREST, fillcolor=0)
                pixels.putalpha(valid)
                destination = (fl, ft)
            elif is_whole_pixel_shift(mapping):
                original = self.images.rgba(source, self.convert_to_srgb)
                tx, ty = np.rint(mapping[:2, 2]).astype(int)
                left, top = max(0, tx), max(0, ty)
                right, bottom = min(width, tx + original.width), min(height, ty + original.height)
                if right <= left or bottom <= top:
                    continue
                pixels = original.crop((left - tx, top - ty, right - tx, bottom - ty))
                destination = (left, top)
            else:
                original = self.images.rgba(source, self.convert_to_srgb)
                inverse = np.linalg.inv(mapping)[:2].ravel()
                pixels = original.transform(
                    output.size, Image.Transform.AFFINE, inverse,
                    Image.Resampling.BICUBIC, fillcolor=(0, 0, 0, 0))
                # Require the entire interpolation neighborhood to be valid.
                valid = self.images.safe_alpha(source, original).transform(
                    output.size, Image.Transform.AFFINE, inverse, Image.Resampling.NEAREST, fillcolor=0)
                pixels.putalpha(valid)
                destination = (0, 0)
            mask = pixels.getchannel("A").point([0] * 255 + [255])
            pl, pt = destination
            covered = output.getchannel("A").crop((pl, pt, pl + pixels.width, pt + pixels.height))
            mask = ImageChops.subtract(mask, covered)
            if extent := mask.getbbox():
                output.paste(pixels, destination, mask)
                pasted.append((index, mask.crop(extent), (pl + extent[0], pt + extent[1])))
                if output.getchannel("A").getextrema()[0] == 255:
                    break
        return output, pasted

    def render_region(self, box, scale_x=1.0, scale_y=1.0, tiles=None):
        """Render a box. Pass a dict as tiles to reuse grid tiles across a row-major pass."""
        if scale_x != 1 or scale_y != 1:
            return self._render_window(box, scale_x, scale_y)
        x, y, x1, y1 = box
        origin_x, origin_y, right, bottom = self.bounds
        first_x = origin_x + ((x - origin_x) // RENDER_TILE_SIZE) * RENDER_TILE_SIZE
        first_y = origin_y + ((y - origin_y) // RENDER_TILE_SIZE) * RENDER_TILE_SIZE
        # Render native pixels on a fixed grid so interpolation and nearest
        # mask samples make the same decisions for exports and subregions.
        if (x, y, x1, y1) == (first_x, first_y, min(x + RENDER_TILE_SIZE, right),
                               min(y + RENDER_TILE_SIZE, bottom)):
            return self._render_window(box)
        output = Image.new("RGBA", (x1 - x, y1 - y))
        contributors = set()
        for tile_y in range(first_y, y1, RENDER_TILE_SIZE):
            for tile_x in range(first_x, x1, RENDER_TILE_SIZE):
                tile_x1 = min(tile_x + RENDER_TILE_SIZE, right)
                tile_y1 = min(tile_y + RENDER_TILE_SIZE, bottom)
                clip = (max(x, tile_x) - tile_x, max(y, tile_y) - tile_y,
                        min(x1, tile_x1) - tile_x, min(y1, tile_y1) - tile_y)
                if tiles is not None and (tile_x, tile_y) in tiles:
                    tile, pasted = tiles[tile_x, tile_y]
                else:
                    tile, pasted = self._compose((tile_x, tile_y, tile_x1, tile_y1))
                    if tiles is not None:
                        tiles[tile_x, tile_y] = tile, pasted
                output.paste(tile.crop(clip), (tile_x + clip[0] - x, tile_y + clip[1] - y))
                contributors.update(_contributors(pasted, clip))
        if tiles is not None:
            # Later requests in a row-major pass lie to the right or below this box.
            for key in [key for key in tiles if key[0] + RENDER_TILE_SIZE <= x1 and key[1] + RENDER_TILE_SIZE <= y1]:
                del tiles[key]
        return output, sorted(contributors)

    def _png(self, image, *, compress_level=6):
        buffer = BytesIO()
        options = {"icc_profile": self.profile} if self.profile else {}
        if comment := image.info.get("pnginfo"):
            options["pnginfo"] = comment
        image.save(buffer, format="PNG", compress_level=compress_level, **options)
        return buffer.getvalue()

    def preview(self):
        left, top, right, bottom = self.bounds
        factor = min(1, 1600 / max(right - left, bottom - top))
        image, _ = self.render_region(self.bounds, factor, factor)
        return self._png(image, compress_level=VIEWER_PNG_COMPRESSION)

    def crop(self, x, y, width, height, *, metadata=True):
        left, top, right, bottom = self.bounds
        if not (1 <= width <= MAX_CROP_EDGE and 1 <= height <= MAX_CROP_EDGE):
            raise ValueError(f"Crop dimensions must be between 1 and {MAX_CROP_EDGE} pixels.")
        if x < left or y < top or x + width > right or y + height > bottom:
            raise ValueError("Select a crop inside the mosaic bounds.")
        image, sources = self.render_region((x, y, x + width, y + height))
        if not metadata:
            return self._png(image, compress_level=VIEWER_PNG_COMPRESSION)
        # Reconstruct provenance using the same priority and transforms.
        # This reports contributors in priority order and records the review state.
        metadata = {"x": x, "y": y, "width": width, "height": height, "color": self.color,
                    "priority": "First valid sample in input order",
                    "sources": [{"file": self.sources[i].path.name, "sha256": self.sources[i].content_hash,
                                 "transform": self.placements[i].tolist(),
                                 "resampled": not is_whole_pixel_shift(self.placements[i])}
                                for i in sources],
                    "review": self.state()["review"]}
        info = PngInfo()
        # Preserve the provenance field used by existing crop readers.
        info.add_itxt("MapTile", json.dumps(metadata))
        image.info["pnginfo"] = info
        return self._png(image)

    def state(self):
        review = []
        joins = []
        for index, (a, b, result, overlap) in enumerate(self.joins):
            entry = {"a": a, "b": b, "model": result.model, "reason": result.reason,
                     "rms": round(result.rms, 2) if result.validated else None,
                     "max": round(result.maximum, 2) if result.validated else None,
                     "overlap": round(overlap * 100, 1), "used": index in self.used}
            if len(result.left_points) and a in self.placements:
                entry["focus"] = project(self.placements[a], result.left_points.mean(axis=0)).tolist()
            joins.append(entry)
            if result.reason:
                review.append(entry)
        return {"bounds": self.bounds, "frame": self.frame, "color": self.color, "joins": joins, "review": review,
                "refinement": self.refinement,
                "skipped": self.skipped,
                "sources": [{"id": str(source.path), "name": source.path.name,
                             "placed": i in self.placements,
                             "corners": project(self.placements[i], _corners(source)[[0, 1, 3, 2]]).tolist()
                             if i in self.placements else None}
                            for i, source in enumerate(self.sources)]}
