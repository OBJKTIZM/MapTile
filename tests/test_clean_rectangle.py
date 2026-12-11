import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from warnings import catch_warnings, simplefilter

import numpy as np
from PIL import Image
import rasterio
from rasterio.errors import NotGeoreferencedWarning

from maptile.coverage import _largest_rectangle, find_clean_rectangle
from maptile.export import export_mosaic
from maptile.project import Mosaic


class CleanRectangleTests(TestCase):
    def test_rectangle_matches_exhaustive_search_across_strips(self):
        rng = np.random.default_rng(31)
        for _ in range(30):
            mask = rng.choice([0, 255, 255, 255], size=(5, 7))
            bounds, covered = _largest_rectangle(mask.shape[1], (mask[:2], mask[2:]))
            left, top, right, bottom = bounds
            largest = max(((x1 - x) * (y1 - y) for y in range(5) for y1 in range(y + 1, 6)
                           for x in range(7) for x1 in range(x + 1, 8)
                           if (mask[y:y1, x:x1] == 255).all()), default=0)
            self.assertEqual((right - left) * (bottom - top), largest)
            self.assertEqual(covered, np.count_nonzero(mask))
            self.assertTrue((mask[top:bottom, left:right] == 255).all())

    def test_export_keeps_native_pixels_at_the_selected_project_origin(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            image = np.zeros((620, 680, 4), dtype=np.uint8)
            image[:, :, 0] = np.arange(680) % 251
            image[:, :, 1] = np.arange(620)[:, None] % 251
            image[:, :, 2] = 211
            image[41:600, 63:650, 3] = 255
            image[200:300, :63, 3] = 255
            image[41:75, 650:, 3] = 255
            source = folder / "stepped.png"
            Image.fromarray(image).save(source)
            mosaic = Mosaic([source])
            self.addCleanup(mosaic.images.directory.cleanup)

            rectangle = find_clean_rectangle(mosaic)
            self.assertEqual(rectangle.bounds, (63, 41, 650, 600))
            result = export_mosaic(mosaic, folder / "exports", "a" * 32, rectangle=rectangle)
            manifest = json.loads((result / "manifest.json").read_text())
            self.assertEqual(manifest["coordinates"]["export_origin_in_project"], [63, 41])
            self.assertEqual(manifest["coordinates"]["project_bounds"], list(rectangle.bounds))
            self.assertEqual(manifest["selection"]["source_mosaic_bounds"], [0, 0, 680, 620])
            self.assertEqual(manifest["coverage"]["valid_pixels"], rectangle.pixels)
            with catch_warnings():
                simplefilter("ignore", NotGeoreferencedWarning)
                with rasterio.open(result / "mosaic.tif") as master, rasterio.open(result / "coverage.tif") as mask:
                    np.testing.assert_array_equal(np.moveaxis(master.read(), 0, -1), image[41:600, 63:650, :3])
                    self.assertTrue((mask.read(1) == 255).all())
