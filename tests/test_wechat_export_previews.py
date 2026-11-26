import json
from contextlib import ExitStack
from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image
import plugin_wechat as plugin
import wechat_live_reader as live


class WindowImageExportTests(unittest.TestCase):
    def test_preview_survives_live_selection_and_exports_as_thumbnail(self):
        data = BytesIO()
        Image.new("RGB", (24, 18), "#33aaff").save(data, format="PNG")
        row = {"time": "2026-11-20 08:12", "sender_display": "demo", "text": "图片",
               "category": "image", "bbox": [10, 60, 50, 36], "preview_png": data.getvalue()}
        page = {"hwnd": 4, "query_is_empty": True, "messages": [row], "at_top": True}
        with patch.object(live, "ensure_history_window", return_value={"hwnd": 4}), \
                patch.object(live, "read_history_window", return_value=page) as read:
            result = live.read_client_history("demo", image_previews=True, limit=1)
            read.assert_called_once_with("demo", image_previews=True)
            normal = live.read_client_history("demo", limit=1)
            self.assertNotIn("preview_png", normal["messages"][0])
            self.assertEqual(read.call_args.kwargs, {})
        with tempfile.TemporaryDirectory() as export, ExitStack() as context:
            root = Path(export)
            entries = plugin._window_entries(context, result["messages"], root)
            result = plugin._render_export(context, root, "json", None, "demo",
                                          {"coverage": "window"}, entries, 1, "")
            report = Path(result["saved"][0])
            (item,) = json.loads(report.read_text(encoding="utf-8"))
            self.assertEqual(result["media_counts"], {"thumbnail": 1})
            self.assertEqual(item["image_origin"], "client_preview")
            self.assertEqual((report.parent / item["media"]["path"]).read_bytes(), data.getvalue())
            self.assertNotIn("preview_png", item)
            self.assertEqual(plugin._window_entries(context, [row], None)[0][1], None)

    def test_missing_preview_marks_image_row_and_preserves_text(self):
        with ExitStack() as context:
            rows = [{"category": "image", "text": "图片"}, {"category": "text", "text": "照片说明"}]
            entries = plugin._window_entries(context, rows, Path("output"))
            self.assertIn("未取得图片文件", entries[0][0]["text"])
            self.assertEqual(entries[1], (rows[1], None))
