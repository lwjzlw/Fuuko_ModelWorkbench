import unittest
import ctypes as ct
import os
from pathlib import Path
import subprocess
from ctypes import wintypes as wt
from unittest.mock import MagicMock, call, patch

import wechat_history_navigation as nav
from wechat_history_view import HistoryViewError


def frame(lines=(), dots=False):
    w, h = 1238, 500
    pixels = bytearray(b"\x00"*54 + b"\xfa"*(w*h*4))
    if dots:
        for x in (1196, 1202, 1208):
            for dx, dy in ((0,0), (1,0), (0,1), (1,1)):
                i = 54 + 4*((55+dy)*w + x+dx)
                pixels[i:i+4] = b"\x22"*4
    return nav._Frame(w,h,1,bytes(pixels), [{"text": t, "bbox": list(box)} for t, box in lines])


class NavigationTests(unittest.TestCase):
    def setUp(self):
        self.real_backend = nav._Navigate
        self.backend = MagicMock()
        self.backend.open_accessible_history.return_value = False
        p = patch.object(nav, "_Navigate", return_value=self.backend)
        p.start()
        self.addCleanup(p.stop)
        p = patch.object(nav.time, "sleep")
        p.start()
        self.addCleanup(p.stop)
        self.absent = HistoryViewError("wechat_history_not_open", "absent")
        self.head = ("合 成", (313,47,58,16))
        self.search = ("查 找 聊 天 内 容", (1000,183,92,16))
        self.settings = [("消 息 免 打 扰", (1002,257,91,15)), ("置顶聊天",(1000,315,80,15))]

    def test_reuse_only_the_exact_history_or_surface_ambiguity(self):
        self.backend.target.return_value = (500, "exact")
        self.assertFalse(nav.ensure_history_window("合成")["opened"])
        self.backend.main.assert_not_called()
        self.backend.target.side_effect = HistoryViewError("wechat_history_ambiguous", "ambiguous")
        with self.assertRaises(HistoryViewError):
            nav.ensure_history_window("合成")
        self.backend.main.assert_not_called()

    def test_invisible_caller_desktop_is_not_misreported_as_minimized_wechat(self):
        backend = self.real_backend.__new__(self.real_backend)
        backend.find = MagicMock(return_value=None)
        for context, code in (({"station": "WinSta0", "desktop": "exebox-test"}, "wechat_history_desktop"),
                              ({"station": "WinSta0", "desktop": "Default"}, "wechat_history_navigation"),
                              (None, "wechat_history_navigation")):
            with patch.object(nav, "desktop_context", return_value=context):
                with self.assertRaises(HistoryViewError) as caught:
                    backend.main()
                self.assertEqual(caught.exception.code, code)
        backend.find = MagicMock(side_effect=[12, None])
        backend.matches = backend.visible = lambda *_: True
        backend.iconic = lambda *_: False
        with patch.object(nav, "desktop_context") as query:
            self.assertEqual(backend.main(), (12, "微信"))
            query.assert_not_called()

    def test_native_search_checks_selected_title_before_opening(self):
        backend = self.real_backend.__new__(self.real_backend)
        backend.target = MagicMock(return_value=(500, "exact"))
        backend._ready = MagicMock()
        contact = {"state": "contact", "entered": True}
        button = {"state": "history"}
        backend.control = MagicMock(side_effect=[contact, {"state": "not_selected"}, button, {"state": "invoked"}])
        backend.press_control = MagicMock()
        self.assertTrue(backend.open_accessible_history(12, "微信", "合成"))
        self.assertEqual(backend.press_control.call_args_list,
                         [call(12, "微信", "合成", contact)])
        self.assertEqual(backend.control.call_args_list[-1], call(12, "微信", "合成", "invoke_history"))

    def test_transient_native_reads_recover_without_ocr_or_duplicate_activation(self):
        backend = self.real_backend.__new__(self.real_backend)
        backend.target = MagicMock(return_value=(500, "exact"))
        backend._ready = MagicMock()
        contact = {"state": "contact", "entered": True}
        button = {"state": "history"}
        backend.control = MagicMock(side_effect=[
            {"state": "unavailable", "entered": True, "reason": "uia_timeout"}, contact,
            {"state": "unavailable"}, button, {"state": "invoked"}])
        backend.press_control = MagicMock()
        self.assertTrue(backend.open_accessible_history(12, "微信", "合成"))
        self.assertEqual(backend.press_control.call_args_list, [call(12, "微信", "合成", contact)])
        self.assertEqual([c.args[-1] for c in backend.control.call_args_list],
                         ["open", "open", "selected", "selected", "invoke_history"])

    def test_native_invoke_falls_back_only_when_pattern_is_unsupported(self):
        backend = self.real_backend.__new__(self.real_backend)
        button = {"state": "history"}
        backend.control = MagicMock(side_effect=[button, {"state": "invoke_unsupported"}])
        backend.press_control = MagicMock()
        self.assertTrue(backend.open_accessible_history(12, "微信", "合成"))
        backend.press_control.assert_called_once_with(12, "微信", "合成", button)
        backend.press_control.reset_mock()
        backend.control = MagicMock(side_effect=[button, {"state": "not_selected"}])
        with self.assertRaisesRegex(HistoryViewError, "目标会话标题"):
            backend.open_accessible_history(12, "微信", "合成")
        backend.press_control.assert_not_called()

    def test_unavailable_click_confirmation_reports_reason_and_never_clicks(self):
        backend = self.real_backend.__new__(self.real_backend)
        backend.control = MagicMock(return_value={"state": "unavailable", "reason": "uia_timeout"})
        backend.event = MagicMock()
        backend.press = MagicMock()
        with self.assertRaisesRegex(HistoryViewError, "点击前.*uia_timeout"):
            backend.press_control(12, "微信", "合成", {"state": "session", "target": 12})
        self.assertEqual(backend.control.call_count, 3)
        backend.event.assert_not_called()
        backend.press.assert_not_called()

    def test_uncertain_invoke_observes_result_without_repeating_action(self):
        backend = self.real_backend.__new__(self.real_backend)
        backend.press_control = MagicMock()
        backend._ready = MagicMock()
        for opened in (False, True):
            backend.control = MagicMock(side_effect=[{"state": "history"},
                {"state": "unavailable", "reason": "uia_timeout"}])
            backend.target = MagicMock(return_value=(500, "exact"))
            if not opened:
                backend.target.side_effect = self.absent
                with self.assertRaisesRegex(HistoryViewError, "uia_timeout"):
                    backend.open_accessible_history(12, "微信", "合成")
            else:
                self.assertTrue(backend.open_accessible_history(12, "微信", "合成"))
            self.assertEqual(backend.control.call_count, 2)
            backend.press_control.assert_not_called()

    def test_acknowledged_but_noop_native_invoke_uses_one_reverified_click(self):
        backend = self.real_backend.__new__(self.real_backend)
        button = {"state": "history", "target": 12}
        backend.press_control = MagicMock()
        backend._ready = MagicMock()
        for appeared_late in (False, True):
            backend.press_control.reset_mock()
            backend.control = MagicMock(side_effect=[button, {"state":"invoked"}, button])
            backend.target = MagicMock(side_effect=[self.absent]*16 +
                                       ([(500,"exact")] if appeared_late else [self.absent]))
            self.assertTrue(backend.open_accessible_history(12,"微信","合成"))
            if appeared_late:
                backend.press_control.assert_not_called()
            else:
                backend.press_control.assert_called_once_with(12,"微信","合成",button)
        backend.control = MagicMock(side_effect=[button, {"state":"invoked"}, {"state":"not_selected"}])
        backend.target = MagicMock(side_effect=self.absent)
        with self.assertRaisesRegex(HistoryViewError, "目标会话或按钮已改变"):
            backend.open_accessible_history(12,"微信","合成")
        backend.press_control.assert_not_called()

    def test_failed_probes_are_bounded_and_preserve_query_cleanup_and_reason(self):
        backend = self.real_backend.__new__(self.real_backend)
        backend.control = MagicMock(side_effect=[
            {"state": "unavailable", "entered": True}, {"state": "unavailable"},
            {"state": "unavailable", "reason": "uia_timeout"}, {"state": "done"}])
        self.assertFalse(backend.open_accessible_history(12, "微信", "合成"))
        self.assertEqual([c.args[-1] for c in backend.control.call_args_list], ["open"]*3 + ["clear"])
        self.backend.native_unavailable = backend.native_unavailable
        self.backend.main.return_value = (123, "微信")
        self.backend.target.side_effect = self.absent
        self.backend.frame.return_value = frame()
        with self.assertRaisesRegex(HistoryViewError, "open: uia_timeout.*截图定位失败"):
            nav.ensure_history_window("合成")

    def test_native_search_stops_on_unrelated_query_and_ambiguous_results(self):
        backend = self.real_backend.__new__(self.real_backend)
        backend.press_control = MagicMock()
        for reason in ("ambiguous", "search_in_use", "no_result"):
            backend.control = MagicMock(return_value={"state": reason})
            with self.assertRaises(HistoryViewError):
                backend.open_accessible_history(12, "微信", "合成")
            backend.press_control.assert_not_called()
            backend.control.assert_called_once()
        backend.control = MagicMock(side_effect=[{"state": "no_result", "entered": True}, {"state": "done"}])
        with self.assertRaises(HistoryViewError):
            backend.open_accessible_history(12, "微信", "合成")
        self.assertEqual(backend.control.call_args_list[-1], call(12, "微信", "合成", "clear"))

    def test_popup_coordinates_and_ownership(self):
        control = {"state": "contact", "rect": [-1882, 975, 480, 96],
                   "window": [-1918, 915, 552, 342], "target": 15}
        self.assertEqual(nav._control_center(control, 368, 228), (184, 72))
        self.assertEqual(nav._control_center(control, 368, 340), (184, 72))
        other = {**control, "rect": [-2040, 975, 480, 96]}
        with self.assertRaises(HistoryViewError):
            nav._control_center(other, 368, 228)
        backend = self.real_backend.__new__(self.real_backend)
        backend.control = MagicMock(return_value=control)
        backend.get_window = MagicMock(return_value=18)
        backend.event = MagicMock()
        with self.assertRaises(HistoryViewError):
            backend.press_control(12, "微信", "合成", control)
        backend.event.assert_not_called()
        resized = {**control, "window": [-1918, 917, 552, 430]}
        backend.control = MagicMock(side_effect=[resized, resized])
        backend.get_window = MagicMock(return_value=18)
        with self.assertRaises(HistoryViewError):
            backend.press_control(12, "微信", "合成", control)
        self.assertEqual(backend.control.call_count, 2)
        backend.get_window.assert_called_once_with(15, 4)
        backend.event.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "Windows PowerShell UI Automation")
    def test_native_script_invokes_only_verified_title_and_supported_pattern(self):
        script = r"""
        . ([scriptblock]::Create([IO.File]::ReadAllText('wechat_history_controls.ps1')))
        $root = [pscustomobject]@{Current=@{Name='微信';ProcessId=123}}
        $request = @{pid=123;chat='示例';stage='invoke_history'}
        $script:invoked=0; $script:supported=$true; $script:title='示例'
        $script:patternObject = [pscustomobject]@{}
        $script:patternObject | Add-Member ScriptMethod Invoke { $script:invoked++ }
        $button = [pscustomobject]@{}
        $button | Add-Member ScriptMethod TryGetCurrentPattern {
            param($patternId, $result)
            $result.Value = $script:patternObject
            return $script:supported
        }
        function Get-Process { [pscustomobject]@{ProcessName='Weixin'} }
        function Find-Controls($parent, $property, $value, $kind) {
            if ($value.EndsWith('.current_chat_name_label')) {
                [pscustomobject]@{Current=@{Name=$script:title}}
            } elseif ($value.EndsWith('.right_ui_')) { [pscustomobject]@{}
            } elseif ($value -ceq '聊天记录') { $button }
        }
        if ((Get-NextControl).state -cne 'invoked' -or $script:invoked -ne 1) { exit 1 }
        $script:supported=$false
        if ((Get-NextControl).state -cne 'invoke_unsupported' -or $script:invoked -ne 1) { exit 2 }
        $script:title='另一个会话'
        if ((Get-NextControl).state -cne 'not_selected' -or $script:invoked -ne 1) { exit 3 }
        """
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                       check=True, timeout=10, cwd=Path(nav.__file__).parent)

    @unittest.skipUnless(os.name == "nt", "Windows PowerShell UI Automation")
    def test_native_result_classifier_uses_local_sections_and_rejects_web_and_messages(self):
        script = r"""
        . ([scriptblock]::Create([IO.File]::ReadAllText('wechat_history_controls.ps1')))
        function Row($name, $id, $class) {
            [pscustomobject]@{Current=@{Name=$name; AutomationId=$id; ClassName=$class; IsEnabled=$true; ProcessId=123}}
        }
        $name='示例'
        $hit=Row $name 'search_item_示例' 'mmui::SearchContentCellView'
        foreach ($section in @('联系人','群聊','最常使用','聊天记录','搜索网络结果')) {
            $rows = @((Row $section '' 'mmui::XTableCell'), $hit,
                      (Row $name 'search_item_示例' 'mmui::SearchMessageCellView'))
            $expected = [int]($section -cin @('联系人','群聊','最常使用'))
            if (@(Find-LocalResult $rows $name 123).Count -ne $expected) { exit 1 }
            if (@(Find-LocalResult $rows $name 456).Count -ne 0) { exit 1 }
        }
        """
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                       check=True, timeout=10, cwd=Path(nav.__file__).parent)

    def test_confirm_title_dots_and_drawer_before_each_click(self):
        self.backend.main.return_value = (123, "微信")
        self.backend.target.side_effect = [self.absent, (500, "exact")]
        self.backend.frame.side_effect = [frame([self.head], dots=True),
                                         frame([self.head, self.search, *self.settings])]
        self.assertTrue(nav.ensure_history_window("合成")["opened"])
        points = [call.args[3] for call in self.backend.press.call_args_list]
        self.assertEqual(len(points), 2)
        self.assertLessEqual(abs(points[0][0]-1202), 1)
        self.assertEqual(points[1], (1046,191))

    def test_near_name_message_body_and_missing_button_are_not_controls(self):
        self.backend.main.return_value = (123, "微信")
        self.backend.target.side_effect = self.absent
        for lines in ([("合成字", (313,47,60,16))], [self.head, self.search]):
            self.backend.frame.return_value = frame(lines)
            with self.assertRaises(HistoryViewError):
                nav.ensure_history_window("合成")
            self.backend.press.assert_not_called()

    def test_fixed_ocr_substitutions_need_corroboration_in_real_drawer_order(self):
        action = {"text": "吉 找 聊 天 内 容", "bbox": [1493,280,107,18]}
        mute = {"text": "消患免打扰", "bbox": [1493,358,89,17]}
        pin = {"text": "首顶聊天", "bbox": [1493,407,71,18]}
        clear = {"text": "滔空聊天记录", "bbox": [1605,482,108,17]}
        screen = nav._Frame(1853,1227,1.5,b"",[action,mute,pin,clear])
        self.assertEqual(nav._drawer_action(screen), action["bbox"])
        for labels in ([action,pin,clear], [action,mute,clear]):
            screen.lines = labels
            self.assertEqual(nav._drawer_action(screen), action["bbox"])
        for labels in ([action,mute], [action,{**mute,"bbox":pin["bbox"]},{**pin,"bbox":mute["bbox"]}],
                       [action,mute,{**pin,"bbox":[1080,407,71,18]}], [{**action,"text":"寻找聊天内容"},mute,pin]):
            screen.lines = labels
            self.assertIsNone(nav._drawer_action(screen))
        screen.lines = [action]
        self.assertFalse(nav._exact(screen, "查找聊天内容"))

    def test_sidebar_needs_unique_exact_name_and_same_row_activity_date(self):
        entry = ("合 成", (105,93,60,17))
        timestamp = ("昨天", (240,94,38,14))
        self.assertIsNotNone(nav._sidebar_entry(frame([entry,timestamp]), "合成"))
        for lines in ([entry], [entry, timestamp, ("合成", (105,165,60,17))]):
            self.assertIsNone(nav._sidebar_entry(frame(lines), "合成"))
        self.backend.main.return_value = (123, "微信")
        self.backend.target.side_effect = [self.absent, (500, "exact")]
        self.backend.frame.side_effect = [frame([entry,timestamp]), frame([self.head,self.search,*self.settings])]
        self.assertTrue(nav.ensure_history_window("合成")["opened"])
        self.assertEqual(self.backend.press.call_args_list[0].args[3], (135,101))

    def test_scroll_is_only_dispatched_to_a_verified_window(self):
        self.backend.target.return_value = (500,"exact")
        for direction, amount, expected in (("up",2,120), ("down",3,-120), ("up",120,120)):
            self.backend.event.reset_mock()
            result = nav.scroll_history("合成", direction, amount)
            self.assertEqual(result["hwnd"], 500)
            self.assertEqual(self.backend.event.call_args_list, [call(500, "exact", None, wheel=expected)] * amount)
        self.backend.event.reset_mock()
        self.backend.target.side_effect = self.absent
        for direction, amount in (("up",0), ("left",2), ("up",True), ("up",1)):
            with self.assertRaises(HistoryViewError):
                nav.scroll_history("合成", direction, amount)
        self.backend.event.assert_not_called()

    def test_scroll_stops_when_the_window_changes_during_a_burst(self):
        self.backend.target.return_value = (500, "exact")
        self.backend.event.side_effect = [None, None, HistoryViewError("wechat_history_inactive", "inactive")]
        with self.assertRaisesRegex(HistoryViewError, "2/100"):
            nav.scroll_history("合成", "up", 100)
        self.assertEqual(self.backend.event.call_count, 3)

    def test_native_wheel_uses_list_client_point_and_screen_message_coordinates(self):
        backend = self.real_backend.__new__(self.real_backend)
        backend._ready = MagicMock()
        backend.dpi = MagicMock(return_value=1)
        backend.scale = lambda _: 144
        def bounds(_, ptr):
            rect = ct.cast(ptr, ct.POINTER(wt.RECT)).contents
            rect.right, rect.bottom = 840, 1080
            return True
        def translate(_, ptr):
            point = ct.cast(ptr, ct.POINTER(wt.POINT)).contents
            point.x -= 900
            point.y += 120
            return True
        def process(hwnd, ptr):
            ct.cast(ptr, ct.POINTER(wt.DWORD)).contents.value = hwnd
            return 44
        backend.bounds, backend.screen = bounds, translate
        backend.local = lambda *_: True
        backend.child_at = lambda hwnd, *_: hwnd
        backend.ancestor = lambda hwnd, _: hwnd
        backend.process_id = process
        backend.message = MagicMock()
        backend.target = MagicMock(return_value=(500, "exact"))
        nav._Navigate.return_value = backend
        nav.scroll_history("合成", "down", 120)
        expected = call(500, 0x020a, (-120 & 0xffff) << 16,
                        nav._coords(round(840*.52)-900, round(1080*.64)+120))
        self.assertEqual(backend.message.call_args_list, [expected] * 120)
        self.assertGreaterEqual(backend._ready.call_count, 120)
        backend.message.reset_mock()
        backend.child_at = lambda *_: 501
        backend.ancestor = lambda *_: 500
        with self.assertRaises(HistoryViewError):
            backend.event(500, "exact", None, wheel=120)
        backend.message.assert_not_called()
