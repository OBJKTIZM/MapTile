from contextlib import redirect_stderr
from hashlib import sha256
from io import StringIO
from itertools import count
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import numpy as np
from PIL import Image

from maptile.__main__ import Activity, Workspace, command_mosaic, main
from maptile.persistence import (LEGACY_PREVIEW_FILE, LEGACY_PROJECT_FILE, PREVIEW_FILE, PROJECT_FILE, read_preview,
                                 read_project, write_preview, write_project)
from maptile.project import LayoutHistory
from maptile.watch import Fingerprint


class SavedProjectTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        self.first = self.folder / "z.png"
        self.second = self.folder / "a.png"
        Image.new("RGB", (80, 72), "blue").save(self.first)
        Image.new("RGB", (80, 72), "red").save(self.second)
        self.paths = (self.first, self.second)
        self.contents = {path: path.read_bytes() for path in self.paths}
        hashes = tuple(sha256(self.contents[path]).hexdigest() for path in self.paths)
        placements = {0: np.eye(3), 1: np.array([[1., 0., 60.], [0., 1., 0.], [0., 0., 1.]])}
        self.revision = "a" * 32
        self.record = self.folder / PROJECT_FILE
        history = LayoutHistory((4, 4), hashes, placements, (), frozenset(), {}, {}, None)
        write_project(self.record, self.revision, self.paths, self.paths, history)

    def test_terminal_render_uses_saved_layout_instead_of_sorting_inputs(self):
        mosaic, revision = command_mosaic(sorted(self.paths), self.folder, None)
        self.addCleanup(mosaic.images.directory.cleanup)
        self.assertEqual(revision, self.revision)
        self.assertEqual(mosaic.bounds, (0, 0, 140, 72))
        self.assertEqual([source.path for source in mosaic.sources], list(self.paths))
        image, _ = mosaic.render_region((0, 0, 10, 10))
        self.assertEqual(image.getpixel((1, 1)), (0, 0, 0, 0))
        self.assertEqual(image.getpixel((6, 6)), (0, 0, 255, 255))

    def test_project_saved_under_old_name_opens_and_migrates(self):
        legacy = self.folder / LEGACY_PROJECT_FILE
        self.record.replace(legacy)
        saved = read_project(self.record)
        self.assertEqual(saved.revision, self.revision)
        write_project(self.record, saved.revision, saved.inputs, saved.source_paths, saved.layout)
        self.assertTrue(self.record.exists())
        self.assertFalse(legacy.exists())

        (self.folder / LEGACY_PREVIEW_FILE).write_bytes(b"x" * 64)
        self.assertIsNone(read_preview(self.folder, self.revision))
        write_preview(self.folder, self.revision, b"png")
        self.assertEqual(read_preview(self.folder, self.revision), b"png")
        self.assertFalse((self.folder / LEGACY_PREVIEW_FILE).exists())

    def test_terminal_crop_cannot_replace_saved_project_files(self):
        preview = self.folder / PREVIEW_FILE
        preview.write_bytes(b"cached preview")
        for path in (self.record, preview):
            with self.subTest(path=path.name):
                original = path.read_bytes()
                args = ["maptile", str(self.folder), "--crop", "0", "0", "12", "12", "--output", str(path)]
                with patch("sys.argv", args), redirect_stderr(StringIO()) as stderr:
                    with self.assertRaises(SystemExit) as exit:
                        main()
                self.assertEqual(exit.exception.code, 2)
                self.assertIn("saved project files", stderr.getvalue())
                self.assertEqual(path.read_bytes(), original)

    def test_open_keeps_layout_until_missing_sources_return(self):
        original = self.record.read_bytes()
        for path in self.paths:
            path.unlink()
        workspace = Workspace(self.folder)
        self.addCleanup(workspace.images.directory.cleanup)
        ticks, polls = count(), count()

        def advance(_):
            self.assertEqual(self.record.read_bytes(), original)
            iteration = next(polls)
            if iteration == 0:
                self.assertIn("original screenshots", workspace.activity.message)
                for path, contents in self.contents.items():
                    path.write_bytes(contents)
            if workspace.snapshots:
                self.assertTrue(workspace.project_status["restored"])
                self.assertEqual(workspace.snapshots[0].revision, self.revision)
                raise StopIteration
            self.assertLess(iteration, 6)

        with patch("maptile.__main__.sleep", side_effect=advance), patch("maptile.watch.monotonic", ticks.__next__):
            with self.assertRaises(StopIteration):
                workspace.watch(None)

    def test_saved_overview_appears_before_new_screenshots_are_matched(self):
        mosaic, _ = command_mosaic(self.paths, self.folder, None)
        self.addCleanup(mosaic.images.directory.cleanup)
        preview = mosaic.preview()
        write_preview(self.folder, self.revision, preview)
        added = self.folder / "new.png"
        Image.new("RGB", (80, 72), "green").save(added)
        workspace = Workspace(self.folder)
        self.addCleanup(workspace.images.directory.cleanup)
        ticks, polls = count(), count()

        def advance(_):
            iteration = next(polls)
            if iteration == 0:
                self.assertEqual(workspace.snapshots[0].revision, self.revision)
                self.assertEqual(workspace.snapshots[0].preview, preview)
            if workspace.snapshots[0].revision != self.revision:
                raise StopIteration
            self.assertLess(iteration, 6)

        def check_join(*_):
            status = workspace.status()
            self.assertTrue(status["busy"])
            self.assertEqual(status["status"], "ready")
            self.assertEqual(status["revision"], self.revision)
            self.assertEqual(workspace.snapshots[0].preview, preview)
            return None

        with patch("maptile.__main__.sleep", side_effect=advance), patch("maptile.watch.monotonic", ticks.__next__), \
             patch("maptile.project.align", side_effect=check_join) as align:
            with self.assertRaises(StopIteration):
                workspace.watch(None)
        self.assertGreater(align.call_count, 0)
        self.assertEqual([source.path for source in workspace.snapshots[0].mosaic.sources], [*self.paths, added])

    def test_status_omits_only_the_layout_the_browser_already_has(self):
        workspace = Workspace(self.folder)
        self.addCleanup(workspace.images.directory.cleanup)
        saved = read_project(self.record)
        fingerprints = {path: Fingerprint.of(path) for path in self.paths}
        self.assertTrue(workspace.build(self.paths, saved.layout.mask_corner, fingerprints, saved=saved))
        full = workspace.status()
        self.assertIn("sources", full)
        self.assertIn("joins", full)
        workspace.activity = Activity(True, "Checking joins", 3, 1, 2)
        workspace.exports.status = {"status": "running", "revision": self.revision}
        current = workspace.status(self.revision, full["project_id"])
        self.assertNotIn("sources", current)
        self.assertNotIn("joins", current)
        self.assertEqual(current["progress"]["completed"], 1)
        self.assertEqual(current["export"]["status"], "running")
        self.assertIn("sources", workspace.status(self.revision, "another-project"))
        self.assertIn("sources", workspace.status("another-revision", full["project_id"]))

    def test_changed_saved_screenshot_does_not_publish_old_overview(self):
        Image.new("RGB", (80, 72), "green").save(self.first)
        workspace = Workspace(self.folder)
        self.addCleanup(workspace.images.directory.cleanup)
        ticks, polls = count(), count()

        def advance(_):
            iteration = next(polls)
            if iteration == 0:
                self.assertFalse(workspace.snapshots)
                self.assertEqual(read_project(self.record).revision, self.revision)
            if workspace.snapshots:
                self.assertNotEqual(workspace.snapshots[0].revision, self.revision)
                self.assertFalse(workspace.project_status["restored"])
                raise StopIteration
            self.assertLess(iteration, 6)

        with patch("maptile.__main__.sleep", side_effect=advance), patch("maptile.watch.monotonic", ticks.__next__), \
             patch("maptile.project.align", return_value=None):
            with self.assertRaises(StopIteration):
                workspace.watch(None)
