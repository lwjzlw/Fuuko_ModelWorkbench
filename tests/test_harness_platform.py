"""The harness measures and ablates the shared file implementation it executes."""
import hashlib
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import harness_eval
import native_tools
import ai_platform_bridge
from ai_platform.tools.files import FileTools


class HarnessPlatformTests(unittest.TestCase):
    def test_report_contains_verified_shared_sources_manifest_and_bridge(self):
        hashes = harness_eval.code_hashes()
        self.assertEqual(hashes["ai_platform_bridge.py"],
                         hashlib.sha256((mw_paths.module_file("ai_platform_bridge")).read_bytes()).hexdigest())
        root = ai_platform_bridge.platform_root()
        snapshot = ai_platform_bridge.platform_snapshot()
        expected = {"ai_platform/" + Path(path).relative_to(root).as_posix(): digest
                    for path, digest in snapshot.items()}
        actual = {name: digest for name, digest in hashes.items() if name.startswith("ai_platform/")}
        self.assertEqual(actual, expected)
        self.assertIn("ai_platform/src/ai_platform/tools/files.py", actual)
        self.assertIn("ai_platform/src/ai_platform/contracts/tools.py", actual)
        self.assertIn("ai_platform/manifest.json", actual)
        self.assertEqual(len(actual), len(ai_platform_bridge.APPROVED_MODULES) + 1 + len(json.loads((root/'manifest.json').read_text())['assets']))
        self.assertIn('ai_platform/src/ai_platform/providers/native_transport.py', actual)

    def test_file_conflict_ablation_targets_shared_guard_and_restores_it(self):
        original = FileTools._expected_sha
        # Patching the compatibility name must not become the test's supposed
        # ablation target again: the actual implementation now owns the guard.
        def obsolete(*args, **kwargs):
            raise AssertionError("obsolete compatibility guard invoked")
        with patch.object(native_tools.NativeTools, "_expected_sha", staticmethod(obsolete)):
            result = harness_eval.run_scenario("file_conflict", ablate=True)
        self.assertIs(FileTools._expected_sha, original)
        self.assertTrue(result["ok"], result)
        self.assertFalse(result["passed"], result)
        self.assertEqual(result["verdict"], "expected_failure")
        self.assertEqual(result["failed_checks"],
                         ["external_change_untouched", "stale_edit_refused"])
        self.assertEqual(result["model_steps"], 5)
        self.assertEqual(result["tool_executions"], 4)
        self.assertIsNone(result["error_code"])


if __name__ == "__main__":
    unittest.main()
