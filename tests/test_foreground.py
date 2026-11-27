"""Window-raising choice logic for files/folders opened from reply links; no real windows are touched."""
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import foreground


class ForegroundChoiceTests(unittest.TestCase):
    def test_names_for_files_and_folders(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "Project"
            root.mkdir()
            report = root / "report.docx"
            report.write_text("x", encoding="utf-8")
            self.assertEqual(foreground.names_for(report, "open"), ["report.docx", "report"])
            self.assertEqual(foreground.names_for(root / "a.py", "open"), ["a.py"])  # short stems are too vague
            self.assertEqual(foreground.names_for(report, "folder"), ["Project"])  # /select opens the parent
            self.assertEqual(foreground.names_for(root, "folder"), ["Project"])

    def test_prefers_new_named_window(self):
        before = {1: "模型工作台", 2: "Project - 文件资源管理器"}
        now = {**before, 3: "Other", 4: "Project"}
        self.assertEqual(foreground.choose(before, now, ["Project"], {1}, 0.2, False), 4)

    def test_existing_window_only_after_head_start(self):
        before = {1: "模型工作台", 2: "app.js - ModelWorkbench - Visual Studio Code"}
        self.assertIsNone(foreground.choose(before, before, ["app.js"], {1}, 0.3, False))
        self.assertEqual(foreground.choose(before, before, ["app.js"], {1}, 1.2, False), 2)

    def test_excludes_workbench_and_unnamed_until_deadline(self):
        before = {1: "report.txt 讨论 - 模型工作台"}
        now = {**before, 5: "照片"}
        self.assertIsNone(foreground.choose(before, now, ["report.txt"], {1}, 2.0, False))
        self.assertEqual(foreground.choose(before, now, ["report.txt"], {1}, 6.0, True), 5)
        self.assertIsNone(foreground.choose(before, {**now, 6: "Another"}, ["report.txt"], {1}, 6.0, True))

    def test_raise_later_is_noop_without_state(self):
        self.assertIsNone(foreground.raise_later(None, ["x"]))

    def test_only_one_watcher_runs_at_a_time(self):
        """Concurrent watchers inject Alt taps and fight for the foreground, which eats keystrokes."""
        if os.name != "nt":
            self.skipTest("raise_later only watches windows on Windows")
        started = threading.Event()
        release = threading.Event()

        def slow_snapshot():
            started.set()
            release.wait(5)
            return {}

        with patch.object(foreground, "snapshot", slow_snapshot):
            first = foreground.raise_later((({}, set())), ["x"], wait=0.3)
            self.assertIsNotNone(first)
            self.assertTrue(started.wait(5))
            self.assertIsNone(foreground.raise_later((({}, set())), ["y"], wait=0.3))
            release.set()
            first.join(10)
        # The slot is free again once the watcher finishes.
        second = foreground.raise_later((({}, set())), ["z"], wait=0.0)
        self.assertIsNotNone(second)
        second.join(10)


if __name__ == "__main__":
    unittest.main()
