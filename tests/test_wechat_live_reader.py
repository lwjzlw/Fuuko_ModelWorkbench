import unittest
from unittest.mock import patch

import wechat_live_reader as live
from native_tools import ToolError


def msg(minute, y, text, *, clipped=False):
    return {"time": f"2026-11-20 20:{minute:02d}", "sender_display": "demo", "text": text,
            "category": "text", "bbox": [70, y, 200, 70], "possibly_cut_off": clipped}


class WindowContinuityTests(unittest.TestCase):
    def test_native_overlap_can_recover_visible_sender_without_guessing_between_duplicates(self):
        earlier = [{**msg(21,100,'同文'), 'native_label':True,'sender_display':None},
                   {**msg(21,220,'同文'), 'native_label':True,'sender_display':None}]
        later = [{**row,'bbox':[70,row['bbox'][1]-30,200,70], 'sender_display':name}
                 for row,name in zip(earlier,['甲','乙'])]
        later[0]['preview_png']=b'preview'
        self.assertEqual(live._enrich_native_overlap(earlier,earlier,later,2,30),earlier)
        self.assertEqual([r['sender_display'] for r in earlier],['甲','乙'])
        self.assertEqual(earlier[0]['preview_png'],b'preview')
        later[0]['sender_display']='丙'
        live._enrich_native_overlap(earlier,earlier,later,2,30)
        self.assertIsNone(earlier[0]['sender_display'])

    def test_open_ended_read_preserves_bare_clock_without_guessing_date(self):
        row = {**msg(20, 210, "latest"), "time": None, "time_label": "09:20"}
        dated = msg(19, 290, "earlier")
        view = {"messages": [row, dated], "at_top": True, "hwnd": 8}
        with patch.object(live, "ensure_history_window", return_value={"hwnd": 8}), \
             patch.object(live, "_newest_page", return_value=(view, True)):
            recent = live._read("demo", None, None, 1, None)
            self.assertEqual(recent["messages"][0]["text"], "latest")
            self.assertIn("日期未显示", recent["messages"][0]["time"])
            dated_only = live._read("demo", "2026-11-20", "2026-11-20", 1, None)
            self.assertEqual(dated_only["messages"][0]["text"], "earlier")
            self.assertFalse(dated_only["newest_verified"])

    def test_missing_edge_header_can_be_bridged_by_two_independent_anchors(self):
        old = [msg(58, 200, "a"), msg(57, 270, "b"), msg(56, 340, "c"), msg(55, 410, "d")]
        after = [msg(57, 130, "b"), msg(55, 270, "d"), msg(54, 340, "e")]
        self.assertEqual(live._viewport_overlap(old, after), (2, 140))

    def test_layout_anchor_preserves_duplicate_messages_and_tolerates_ocr(self):
        before = [msg(58, 220, "last"), msg(58, 300, "file copy"), msg(57, 390, "same"),
                  msg(57, 470, "same"), msg(56, 580, "plain")]
        after = [msg(58, 200, "filecopy."), msg(57, 290, "same"),
                 msg(57, 370, "same"), msg(56, 480, "plain"), msg(55, 620, "older")]
        self.assertEqual(live._overlap(before, after), (4, 100))
        after[2]["bbox"][1] += 22
        self.assertEqual(live._overlap(before, after), (0, 0))

    def test_identical_overlap_needs_independent_evidence(self):
        old = [msg(1, 390, "same"), msg(1, 470, "same")]
        self.assertEqual(live._overlap(old, [msg(1, 100, "same")]), (0, 0))

    def test_new_or_stationary_window_alone_does_not_prove_newest(self):
        page = {"messages": [msg(58, 220, "text")], "at_top": None}
        with patch.object(live, "_page", return_value=page), patch.object(live, "_scroll", return_value=page):
            self.assertFalse(live._newest_page("demo", {"hwnd": 8, "opened": True})[1])
        with patch.object(live, "_page", return_value={**page, "at_top": True}), patch.object(live, "_scroll") as move:
            self.assertTrue(live._newest_page("demo", {"hwnd": 8})[1])
            move.assert_not_called()

    def test_window_identity_and_filters_checked_on_every_page(self):
        view = {"hwnd": 1, "height": 1000, "lines": [], "query_is_empty": False}
        with patch.object(live, "read_history_window", return_value=view):
            for hwnd, code in ((2, "wechat_client_changed"), (1, "wechat_client_filter")):
                with self.assertRaises(ToolError) as error:
                    live._page("demo", hwnd)
                self.assertEqual(error.exception.code, code)

    def test_rechecks_transient_unknown_without_navigation(self):
        frame = {"hwnd": 4, "query_is_empty": None}
        with patch.object(live, "read_history_window", side_effect=[frame, {**frame, "query_is_empty": True}]), \
             patch.object(live.time, "sleep"):
            self.assertTrue(live._page("demo", 4)["query_is_empty"])

    def test_interrupted_scan_keeps_verified_rows_and_stops_scrolling(self):
        page = {"hwnd": 4, "messages": [msg(58, 220, "verified")]}
        with patch.object(live, "ensure_history_window", return_value={"hwnd": 4}), \
             patch.object(live, "_newest_page", return_value=(page, True)), \
             patch.object(live, "_scroll", side_effect=ToolError("wechat_client_changed", "已切换")), \
             patch.object(live, "scroll_history") as reset:
            result = live._read("demo", None, None, 3, None)
        self.assertEqual([row["text"] for row in result["messages"]], ["verified"])
        self.assertFalse(result["complete"])
        self.assertTrue(result["has_more"])
        self.assertIn("翻页中止", result["coverage"])
        reset.assert_not_called()
