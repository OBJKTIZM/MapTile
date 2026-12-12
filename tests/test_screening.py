from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase

import numpy as np
from PIL import Image, ImageFilter

from maptile.alignment import MIN_NEIGHBOR_SCORE, RegistrationImage, screen_pair
from maptile.images import SourceImages


def _texture(width, height, seed):
    """Blurred noise at several scales, loosely like aerial imagery."""
    rng = np.random.default_rng(seed)
    total = np.zeros((height, width))
    for radius, weight in ((1, 0.3), (4, 0.4), (16, 0.3)):
        noise = Image.fromarray(rng.integers(0, 256, (height, width), dtype=np.uint8))
        total += weight * np.asarray(noise.filter(ImageFilter.GaussianBlur(radius)), dtype=float)
    total = (total - total.min()) / np.ptp(total) * 255
    return np.repeat(total.astype(np.uint8)[:, :, None], 3, axis=2)


class ScreeningTests(TestCase):
    def test_thumbnail_scale_follows_screenshot_size(self):
        def scale(width, height):
            return RegistrationImage(SimpleNamespace(size=(width, height), mask_corner=(0, 0)), None).screen_scale

        self.assertEqual(scale(2000, 2002), 8)
        self.assertEqual(scale(5120, 2880), 8)
        self.assertEqual(scale(1000, 1000), 4)
        self.assertEqual(scale(1000, 2000), 4)
        self.assertEqual(scale(600, 900), 2)

    def test_small_screenshots_separate_neighbors_from_unrelated_views(self):
        texture = _texture(3200, 1000, seed=5)
        with TemporaryDirectory() as directory:
            images = SourceImages()
            self.addCleanup(images.directory.cleanup)
            sources = []
            for index, x in enumerate((0, 750, 2200)):
                path = Path(directory) / f"{index}.png"
                Image.fromarray(texture[:, x:x + 1000]).save(path)
                sources.append(RegistrationImage(images.import_source(path, (0, 0)), images))
            first, neighbor, unrelated = sources

            score, hint = screen_pair(first, neighbor)
            self.assertGreaterEqual(score, MIN_NEIGHBOR_SCORE)
            self.assertIsNotNone(hint)
            np.testing.assert_allclose(hint[:2, 2], (750, 0), atol=8)
            self.assertLess(screen_pair(first, unrelated)[0], MIN_NEIGHBOR_SCORE)
            self.assertLess(screen_pair(neighbor, unrelated)[0], MIN_NEIGHBOR_SCORE)
