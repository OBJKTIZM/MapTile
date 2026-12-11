"""Find the largest axis-aligned rectangle with uninterrupted native coverage."""

from dataclasses import dataclass

import numpy as np

from .project import RENDER_TILE_SIZE


@dataclass(frozen=True)
class CleanRectangle:
    bounds: tuple[int, int, int, int]
    covered_pixels: int

    @property
    def pixels(self):
        left, top, right, bottom = self.bounds
        return (right - left) * (bottom - top)


def _largest_rectangle(width, strips):
    heights = np.zeros(width, dtype=np.int32)
    best = (0, 0, 0, 0)
    area = covered_pixels = bottom = 0
    for strip in strips:
        valid = strip == 255
        covered_pixels += int(np.count_nonzero(valid))
        for row in valid:
            bottom += 1
            heights += 1
            heights[~row] = 0
            # Equal-height runs form one bar, so long uninterrupted rows stay cheap.
            starts = np.flatnonzero(heights[1:] != heights[:-1]) + 1
            stack = []
            bars = zip(starts.tolist(), heights[starts].tolist())
            for right, height in ((0, int(heights[0])), *bars, (width, 0)):
                left = right
                while stack and stack[-1][1] > height:
                    left, bar = stack.pop()
                    candidate = (right - left) * bar
                    if candidate > area:
                        area = candidate
                        best = (left, bottom - bar, right, bottom)
                if height and (not stack or height > stack[-1][1]):
                    stack.append((left, height))
    return best, covered_pixels


def find_clean_rectangle(mosaic, progress=lambda _done, _total: None):
    if not mosaic.bounds:
        raise ValueError("There are no placed screenshots to export.")
    left, top, right, bottom = mosaic.bounds
    width, height = right - left, bottom - top
    # Bound the size of each strip and align it to the native render grid
    # whenever the width leaves room for a whole tile row.
    rows = min(RENDER_TILE_SIZE, max(1, (8 * 1024**2) // width))

    def strips():
        progress(0, height)
        tiles = {}
        for y in range(top, bottom, rows):
            end = min(bottom, y + rows)
            image, _ = mosaic.render_region((left, y, right, end), tiles=tiles)
            yield np.asarray(image.getchannel("A"))
            progress(end - top, height)

    (x, y, end_x, end_y), covered_pixels = _largest_rectangle(width, strips())
    if not covered_pixels:
        raise ValueError("This mosaic has no covered pixels to export.")
    return CleanRectangle((x + left, y + top, end_x + left, end_y + top), covered_pixels)
