"""Cross-package compatibility with no Store or production data initialization."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import native_tools
from ai_platform.contracts.tools import ToolError, FILE_SCHEMAS
from ai_platform.tools.files import FileTools


class SharedFileAdapterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="shared-native-files-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.workspace = self.root / "project"
        self.workspace.mkdir()

    def adapter(self):
        tools = object.__new__(native_tools.NativeTools)
        tools.workspace, tools.data = self.workspace, self.root / "data"
        tools.run_id, tools.write_limit = "fixture", 1024 * 1024
        tools.elevated = False
        def resolve(value, *, write=False):
            selected = Path(value)
            selected = selected if selected.is_absolute() else self.workspace / selected
            selected = selected.resolve()
            if not selected.is_relative_to(self.workspace):
                raise ToolError("scope", "fixture denied")
            return selected
        tools.path = resolve
        return tools

    def test_old_error_class_and_wire_schemas_are_compatible(self):
        self.assertIs(native_tools.ToolError, ToolError)
        expected = {row["name"]: row for row in FILE_SCHEMAS}
        actual = {row["name"]: row for row in native_tools.SCHEMAS if row["name"] in expected}
        for name in expected:
            if name != 'edit_file':
                self.assertEqual(actual[name], expected[name])
        self.assertIn('edits', actual['edit_file']['parameters']['properties'])
        self.assertEqual(actual['edit_file']['parameters']['required'], ['path'])
        self.assertEqual(expected['edit_file']['parameters']['required'], ['path', 'old_text', 'new_text'])
        self.assertIsNot(actual["read_file"], expected["read_file"])

    def test_legacy_readonly_fixture_does_not_require_data_or_construct_store(self):
        tools = object.__new__(native_tools.NativeTools)
        target = self.workspace / "a.txt"
        target.write_text("fixture", encoding="utf-8")
        tools.path = lambda *args, **kwargs: target
        with patch.object(native_tools, "Store", side_effect=AssertionError("Store must stay unused")):
            self.assertEqual(tools.read_file("a.txt")["content"], "fixture")
        self.assertFalse((self.root / "data").exists())

    def test_shared_kernel_obeys_host_scope_and_original_backup_location(self):
        tools = self.adapter()
        target = self.workspace / "a.txt"
        target.write_text("before", encoding="utf-8")
        with patch.object(native_tools, "Store", side_effect=AssertionError("Store must stay unused")):
            result = tools._call_native("write_file", {"path": "a.txt", "content": "after"})
            self.assertEqual(target.read_text(encoding="utf-8"), "after")
            backup = Path(result["backup"])
            self.assertEqual(backup.parent, tools.data / "backups" / tools.run_id)
            self.assertEqual(backup.read_text(encoding="utf-8"), "before")
            with self.assertRaises(ToolError) as caught:
                tools._call_native("write_file", {"path": "../outside.txt", "content": "denied"})
            self.assertEqual(caught.exception.code, "scope")
        self.assertFalse((self.root / "outside.txt").exists())

    def test_argument_conflict_is_rejected_before_host_path_callback(self):
        tools = self.adapter()
        with patch.object(tools, "path", side_effect=AssertionError("must not access path")):
            with self.assertRaises(ToolError) as caught:
                tools._call_native("read_file", {"path": "a", "file_path": "b"})
        self.assertEqual(caught.exception.code, "arguments")


if __name__ == "__main__":
    unittest.main()
