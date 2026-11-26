"""Navigate only verified Windows WeChat client and exact-chat history windows."""
from __future__ import annotations

import ctypes as ct
from ctypes import wintypes as wt
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import statistics
import subprocess
import time

import wechat_history_view as view


def _fail(detail=None):
    return view.HistoryViewError("wechat_history_navigation",
                                 (detail or "未能确认当前微信窗口中的目标会话或导航按钮。") +
                                 "请打开目标会话的聊天记录窗口后重试。")


def _coords(x, y):
    return (x & 0xffff) | ((y & 0xffff) << 16)


def desktop_context():
    """Inspect the caller's desktop only; never change desktops or permissions."""
    if os.name != "nt":
        return None
    user = ct.WinDLL("user32", use_last_error=True)
    kernel = ct.WinDLL("kernel32", use_last_error=True)
    station = view._bind(user, "GetProcessWindowStation", wt.HANDLE)
    desktop = view._bind(user, "GetThreadDesktop", wt.HANDLE, wt.DWORD)
    thread = view._bind(kernel, "GetCurrentThreadId", wt.DWORD)
    info = view._bind(user, "GetUserObjectInformationW", wt.BOOL, wt.HANDLE, ct.c_int,
                      wt.LPVOID, wt.DWORD, ct.POINTER(wt.DWORD))
    result = {}
    for key, handle in (("station", station()), ("desktop", desktop(thread()))):
        value, needed = ct.create_unicode_buffer(256), wt.DWORD()
        if not handle or not info(handle, 2, value, ct.sizeof(value), ct.byref(needed)):
            return None
        result[key] = value.value
    return result


class _Navigate(view._Windows):
    def __init__(self):
        super().__init__()
        user = ct.WinDLL("user32", use_last_error=True)
        self.scale = view._bind(user, "GetDpiForWindow", wt.UINT, wt.HWND)
        self.screen = view._bind(user, "ClientToScreen", wt.BOOL, wt.HWND, ct.POINTER(wt.POINT))
        self.local = view._bind(user, "ScreenToClient", wt.BOOL, wt.HWND, ct.POINTER(wt.POINT))
        self.child_at = view._bind(user, "ChildWindowFromPointEx", wt.HWND, wt.HWND, wt.POINT, wt.UINT)
        self.ancestor = view._bind(user, "GetAncestor", wt.HWND, wt.HWND, wt.UINT)
        self.get_window = view._bind(user, "GetWindow", wt.HWND, wt.HWND, wt.UINT)
        self.enabled = view._bind(user, "IsWindowEnabled", wt.BOOL, wt.HWND)
        self.send = view._bind(user, "SendMessageTimeoutW", wt.LPARAM, wt.HWND, wt.UINT, wt.WPARAM,
                               wt.LPARAM, wt.UINT, wt.UINT, ct.POINTER(ct.c_size_t))

    def main(self):
        hwnd = None
        main = []
        while (hwnd := self.find(None, hwnd, None, "微信")):
            if self.matches(hwnd, "微信") and self.visible(hwnd) and not self.iconic(hwnd):
                main.append(hwnd)
        if len(main) != 1:
            context = desktop_context() if not main else None
            if context and (context["station"].casefold() != "winsta0" or context["desktop"].casefold() != "default"):
                raise view.HistoryViewError("wechat_history_desktop",
                    f"当前命令运行在 Windows 桌面 {context['station']}\\{context['desktop']}，此处看不到微信主窗口。"
                    "这不能说明用户桌面的微信已最小化。若已配置 workbench_wechat MCP，请直接调用其中的同名工具；"
                    "否则通过当前 CLI 正式支持的交互桌面执行/审批机制调用本工具，"
                    "或在用户登录桌面的终端调用；仅重开微信或模型会话不能改变命令的桌面。")
            raise _fail("没有找到唯一、可见且已还原的微信主窗口。")
        return main[0], "微信"

    def _ready(self, hwnd, title):
        if not self.matches(hwnd, title):
            raise _fail("微信窗口的标题或所属进程已改变。")
        if not self.visible(hwnd) or self.iconic(hwnd) or self.hung(hwnd) or not self.enabled(hwnd):
            raise view.HistoryViewError("wechat_history_inactive",
                                        "目标微信窗口不可见、已最小化或暂不能响应。请显示窗口并关闭其模态对话框后重试。")

    def frame(self, hwnd, title):
        # Capture & OCR the same physical pixels. OCR and the small header icon
        # detector use these client-relative coordinates only for this action.
        bmp, width, height = self.capture(hwnd, title)
        words = view._recognize(bmp)
        return _Frame(width, height, self.scale(hwnd) / 96, bmp,
                      view._positioned_lines(words["lines"], width))

    def control(self, hwnd, title, chat, stage):
        self._ready(hwnd, title)
        pid = wt.DWORD()
        if not self.process_id(hwnd, ct.byref(pid)):
            raise _fail("原生控件查询前，无法取得微信窗口的所属进程。")
        system = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        script = Path(__file__).with_name("wechat_history_controls.ps1").read_text(encoding="utf-8")
        request = json.dumps(dict(hwnd=hwnd, pid=pid.value, chat=chat, stage=stage)).encode("utf-8")
        try:
            result = subprocess.run([str(system), "-NoProfile", "-NonInteractive", "-Command", script],
                                    input=request, capture_output=True, timeout=8, creationflags=subprocess.CREATE_NO_WINDOW)
            if result.returncode == 0:
                value = json.loads(result.stdout.decode("utf-8-sig"))
                if isinstance(value, dict) and isinstance(value.get("state"), str):
                    return value
                return {"state": "unavailable", "reason": "invalid_response"}
            return {"state": "unavailable", "reason": f"process_exit_{result.returncode}"}
        except subprocess.TimeoutExpired:
            return {"state": "unavailable", "reason": "uia_timeout"}
        except (OSError, ValueError) as exc:
            return {"state": "unavailable", "reason": type(exc).__name__}

    def probe_control(self, hwnd, title, chat, stage):
        """Retry a transient UIA read, never replay an activation."""
        if stage not in ("open", "confirm", "selected"):
            raise ValueError("Only discovery stages may be retried")
        entered = False
        for attempt in range(3):
            control = self.control(hwnd, title, chat, stage)
            entered |= control.get("entered", False)
            if entered:
                control = {**control, "entered": True}
            if control["state"] != "unavailable":
                return control
            if attempt < 2:
                time.sleep(.15)
        self.native_unavailable = f"{stage}: {control.get('reason', 'control_not_ready')}"
        return control

    def press_control(self, hwnd, title, chat, control):
        # UIA reports physical pixels; WeChat's frameless main window can serve
        # a DPI-virtualized client even to a per-monitor aware caller.
        for _ in range(3):
            same = self.probe_control(hwnd, title, chat, "confirm")
            if same["state"] == "unavailable":
                raise _fail("点击前原生控件连续读取失败（" + same.get("reason", "control_not_ready") + "）。")
            if any(same.get(k) != control[k] for k in ("state", "target")):
                raise view.HistoryViewError("wechat_history_changed", "点击前微信控件或当前会话已改变，请重试。")
            # The results popup grows downward while queries populate. Its
            # height does not move a stable result within the same popup.
            extent = 3 if control["state"] == "contact" else 4
            if same["rect"] == control["rect"] and same["window"][:extent] == control["window"][:extent]:
                control = same
                break
            # More results may resize the existing popup. Reconfirm the exact
            # row and its bounds after the layout has settled.
            control = same
        else:
            raise view.HistoryViewError("wechat_history_changed", "微信控件仍在移动，未执行点击。")
        if control["state"] == "contact":
            popup = control["target"]
            # Qt displays results in a separate owned popup over the sidebar.
            # Clicking the main HWND at these coordinates targets the row behind it.
            if self.get_window(popup, 4) != hwnd:
                raise _fail("搜索结果弹层的所属窗口已改变。")
            buf = ct.create_unicode_buffer(256)
            self.title(popup, buf, len(buf))
            self._ready(popup, buf.value)
            old_dpi = self.dpi(-4)
            bounds = wt.RECT()
            try:
                if not self.bounds(popup, ct.byref(bounds)):
                    raise _fail("无法取得搜索结果弹层的客户区尺寸。")
            finally:
                if old_dpi:
                    self.dpi(old_dpi)
            size = (bounds.right, bounds.bottom)
            self.event(popup, buf.value, _control_center(control, *size), expected_size=size)
            return
        if control["target"] != hwnd:
            raise _fail("聊天记录按钮的所属窗口已改变。")
        bmp, w, h = self.capture(hwnd, title)
        point = _control_center(control, w, h)
        frame = _Frame(w, h, self.scale(hwnd)/96, bmp, [])
        self.press(hwnd, title, frame, point, [(point[0]-4, point[1]-4, 9, 9)])

    def open_accessible_history(self, hwnd, title, chat):
        control = self.probe_control(hwnd, title, chat, "open")
        entered = control.get("entered", False)
        try:
            state = control["state"]
            if state in ("contact", "session"):
                self.press_control(hwnd, title, chat, control)
                for _ in range(3):
                    control = self.probe_control(hwnd, title, chat, "selected")
                    if control["state"] == "history":
                        entered = False  # Selecting the result closed our search popup.
                        break
                    if control["state"] == "unavailable":
                        return False
                else:
                    raise view.HistoryViewError("wechat_history_selection", "已定位目标会话，但未能核实选中后的会话标题和聊天记录按钮。")
            elif state == "unavailable":
                return False
            elif state != "history":
                reasons = {"search_in_use": "微信搜索框中已有其他查询，已保留原内容。",
                           "ambiguous": "微信本地搜索返回多个同名联系人或群聊。",
                           "no_result": "微信本地搜索中没有可确认的同名联系人或群聊。"}
                raise view.HistoryViewError("wechat_history_navigation", reasons.get(state, "微信主窗口已变化。") +
                                            "可打开指定会话的聊天记录窗口后重试。")
            # Invoke the verified native button. The coordinate/pixel route is
            # retained only for clients that do not expose InvokePattern.
            invoked = self.control(hwnd, title, chat, "invoke_history")
            if invoked["state"] == "invoked":
                try:
                    _wait_for_history(self, chat)
                    return True
                except view.HistoryViewError as exc:
                    if exc.code != "wechat_history_navigation":
                        raise
                # Some Qt builds advertise InvokePattern but acknowledge it
                # without opening anything. Only a completed, non-timeout
                # invocation may use one freshly verified coordinate fallback.
                control = self.probe_control(hwnd, title, chat, "selected")
                if control["state"] != "history":
                    raise view.HistoryViewError("wechat_history_changed", "原生按钮未开窗，且当前目标会话或按钮已改变。")
                try:
                    opened, opened_title = self.target(chat)
                except view.HistoryViewError as exc:
                    if exc.code != "wechat_history_not_open":
                        raise
                else:
                    self._ready(opened, opened_title)
                    return True
                self.press_control(hwnd, title, chat, control)
                return True
            if invoked["state"] == "invoke_unsupported":
                self.press_control(hwnd, title, chat, control)
                return True
            if invoked["state"] == "unavailable":
                # A timed-out UIA action might already have executed. Observe
                # its exact target instead of replaying a possibly sent click.
                try:
                    _wait_for_history(self, chat)
                    return True
                except view.HistoryViewError as exc:
                    if exc.code != "wechat_history_navigation":
                        raise
                raise _fail("原生聊天记录按钮调用未得到确认（" +
                            invoked.get("reason", "control_not_ready") + "）。")
            raise view.HistoryViewError("wechat_history_changed", "调用聊天记录按钮前，目标会话标题或原生控件已改变。")
        finally:
            if entered:
                try:
                    self.control(hwnd, title, chat, "clear")
                except view.HistoryViewError:
                    pass  # A switched or closed window no longer owns our query.

    def press(self, hwnd, title, frame, point, guards):
        bmp, width, height = self.capture(hwnd, title)
        if (width, height) != (frame.width, frame.height):
            raise _fail("点击前微信窗口尺寸已改变。")
        # The conversation or sidebar may move during OCR; check the label
        # and the actual control again just before delivering the click.
        for x, y, w, h in guards:
            if x < 0 or y < 0 or x + w > width or y + h > height:
                raise _fail("点击前需要核对的画面区域已超出窗口。")
            for row in range(y, y + h):
                start = 54 + 4 * (width * row + x)
                end = start + 4 * w
                if frame.bmp[start:end] != bmp[start:end]:
                    raise _fail("点击前微信按钮画面仍在变化。")
        self.event(hwnd, title, point, expected_size=(width, height))

    def event(self, hwnd, title, point, wheel=0, expected_size=None):
        self._ready(hwnd, title)
        old_dpi = self.dpi(-4)
        try:
            r = wt.RECT()
            if not self.bounds(hwnd, ct.byref(r)) or r.right <= 0 or r.bottom <= 0:
                raise _fail("投递操作前，微信客户区尺寸不可用。")
            if expected_size and expected_size != (r.right, r.bottom):
                raise _fail("投递操作前微信窗口尺寸已改变。")
            if point is None:  # Middle of the history list, below the tabs/search.
                if min(r.right, r.bottom) < 250 * (self.scale(hwnd) / 96):
                    raise _fail("聊天记录窗口过小，无法确定可滚动区域。")
                point = (round(r.right * .52), round(r.bottom * .64))
            x, y = point
            if not (0 < x < r.right and 0 < y < r.bottom):
                raise _fail("操作位置已超出微信客户区。")
            absolute = wt.POINT(x, y)
            if not self.screen(hwnd, ct.byref(absolute)):
                raise _fail("无法将微信控件位置转换为屏幕坐标。")
            target = hwnd
            for _ in range(16):
                client = wt.POINT(absolute.x, absolute.y)
                if not self.local(target, ct.byref(client)):
                    raise _fail("无法将控件位置转换为微信子窗口坐标。")
                child = self.child_at(target, client, 7)  # skip hidden/disabled/transparent
                if not child or child == target:
                    break
                target = child
            else:
                raise _fail("微信子窗口层级超过可核对范围。")
            pid, sub_pid = wt.DWORD(), wt.DWORD()
            if (self.ancestor(target, 2) != hwnd or not self.process_id(hwnd, ct.byref(pid))
                    or not self.process_id(target, ct.byref(sub_pid)) or pid.value != sub_pid.value):
                raise _fail("操作位置对应的子窗口不属于已核对的微信窗口或进程。")
            self._ready(hwnd, title)
            if wheel:
                if not (-32768 <= absolute.x <= 32767 and -32768 <= absolute.y <= 32767):
                    raise _fail("滚动位置超出了 Windows 消息可表示的屏幕坐标范围。")
                self.message(target, 0x020a, (wheel & 0xffff) << 16, _coords(absolute.x, absolute.y))
            else:
                pos = _coords(client.x, client.y)
                self.message(target, 0x0201, 1, pos)
                self.message(target, 0x0202, 0, pos)
        finally:
            if old_dpi:
                self.dpi(old_dpi)

    def message(self, hwnd, message, keys, lparam):
        ack = ct.c_size_t()
        if not self.send(hwnd, message, keys, lparam, 3, 800, ct.byref(ack)):
            raise _fail("微信窗口未在限定时间内确认控件操作。")


def scroll_history(chat, direction, amount=3, *, expected_hwnd=None):
    """Deliver individual scroll notches to the same verified history list."""
    if direction not in ("up", "down") or type(amount) is not int or not 1 <= amount <= 120:
        raise view.HistoryViewError("wechat_history_arguments", "滚动方向须为 up/down，格数须为 1–120 的整数。")
    nav = _Navigate()
    hwnd, title = nav.target(chat)
    if expected_hwnd is not None and hwnd != expected_hwnd:
        raise view.HistoryViewError("wechat_history_changed", "指定的历史窗口已关闭或更换。")
    delta = 120 if direction == "up" else -120
    # Qt caps the motion produced by one Windows wheel message, irrespective
    # of its magnitude. Give the view time to process individual notches and
    # refresh longer lists between bursts. event() revalidates the window.
    for index in range(amount):
        if index:
            time.sleep(.065 if index % 12 == 0 else .024)
        try:
            nav.event(hwnd, title, None, wheel=delta)
        except view.HistoryViewError as exc:
            if index:
                raise view.HistoryViewError(exc.code, f"已投递 {index}/{amount} 格滚动，随后中止。{exc}") from exc
            raise
    return {"hwnd": hwnd, "title": title, "direction": direction, "amount": amount}


@dataclass
class _Frame:
    width: int
    height: int
    dpi: float
    bmp: bytes
    lines: list


def _center(box):
    x, y, w, h = box
    return (x + w // 2, y + h // 2)


def _control_center(control, width, height):
    wx, wy, ww, wh = control["window"]
    x, y, w, h = control["rect"]
    is_popup = control["state"] == "contact"
    if (ww <= 0 or wh <= 0 or w <= 0 or h <= 0 or (not is_popup and abs(ww*height/wh-width) > 3)
            or x < wx or y < wy or x+w > wx+ww or y+h > wy+wh):
        raise _fail("微信控件与窗口边界或缩放比例不一致。")
    scale_y = width/ww if is_popup else height/wh
    if (y-wy+h)*scale_y > height+1:
        raise _fail("搜索结果条目超出了当前弹层高度。")
    return round((x-wx+w/2)*width/ww), round((y-wy+h/2)*scale_y)


def _exact(frame, name):
    return [line["bbox"] for line in frame.lines
            if line["text"].strip() == name or view._display(line["text"]) == name]


def _selected(frame, chat):
    # In the desktop layout the current title is in the first header row of
    # the conversation pane. Exclude the left list, menu drawer and caption.
    s = frame.dpi
    hits = [b for b in _exact(frame, chat) if 215*s < b[0] < min(frame.width*.65, 620*s)
            and 24*s < _center(b)[1] < 80*s]
    return hits[0] if len(hits) == 1 else None


_LIST_TIME = re.compile(r"(?:[0-2]?[0-9]:[0-5][0-9]|昨天|前天|今天|(?:周|星期)[一二三四五六日天]|"
                        r"(?:[0-9]{4}[-/])?[0-9]{1,2}[-/][0-9]{1,2}|[0-9]{1,2}月[0-9]{1,2}日)")


def _sidebar_entry(frame, chat):
    s = frame.dpi
    hits = [b for b in _exact(frame, chat) if 70*s < b[0] < 245*s and _center(b)[1] > 79*s]
    if len(hits) != 1:
        return None
    match = hits[0]
    # Sidebar previews can contain a contact's exact name. Only title rows
    # have an independent right-hand activity date/time on the same baseline.
    stamps = [line["bbox"] for line in frame.lines if _LIST_TIME.fullmatch(view._compact(line["text"]))]
    adjacent = [b for b in stamps if match[0] + match[2] < b[0] < 360*s
                and abs(_center(b)[1] - _center(match)[1]) <= max(3*s, match[3] * .48)]
    return (match, adjacent[0]) if len(adjacent) == 1 else None


def _drawer_action(frame):
    s = frame.dpi
    # Only fixed control labels accept the observed OCR glyph substitutions.
    # Chat names are still compared independently by _exact and native title.
    labels = [(view._compact(line["text"]), line["bbox"]) for line in frame.lines]
    hits = [b for text, b in labels if text in ("查找聊天内容", "吉找聊天内容")
            and max(frame.width * .52, frame.width - 340*s) < b[0] and _center(b)[1] > 80*s]
    if len(hits) != 1:
        return None
    action = hits[0]
    # The two switches are left aligned and the final clear-history label can
    # be centered. All corroborating controls must be distinct, in order.
    settings = [(("消息免打扰", "消患免打扰"), 36), (("置顶聊天", "首顶聊天"), 36),
                (("清空聊天记录", "滔空聊天记录"), 120)]
    last_y, count = _center(action)[1], 0
    for names, right_shift in settings:
        matches = [b for text, b in labels if text in names and -18*s <= b[0] - action[0] <= right_shift*s]
        if not matches:
            continue
        y = _center(matches[0])[1]
        if len(matches) != 1 or not 12*s <= y-last_y <= 200*s:
            return None
        last_y, count = y, count + 1
    return action if count >= 2 else None


def _more_button(frame, title_box):
    # Windows WeChat's unlabelled control consists of three horizontally
    # aligned, equally spaced round dots at the right end of the title row.
    s = frame.dpi
    row = _center(title_box)[1]
    left, right = max(0, round(frame.width-61*s)), min(frame.width, round(frame.width-12*s))
    top, bottom = max(0, round(row-11*s)), min(frame.height, round(row+11*s))
    if top >= bottom or left >= right:
        return None
    pixels = memoryview(frame.bmp)[54:]
    luminance = {}
    for y in range(top, bottom):
        for x in range(left, right):
            i = 4*(y*frame.width + x)
            b, g, r = pixels[i:i+3]
            luminance[x,y] = (r+2*g+b)//4
    background = statistics.median(luminance.values())
    ink = {point for point, value in luminance.items() if abs(value-background) >= 50}
    dots = []
    while ink:
        seed = ink.pop()
        pending, found = [seed], [seed]
        while pending:
            x, y = pending.pop()
            for nxt in ((x-1,y), (x+1,y), (x,y-1), (x,y+1)):
                if nxt in ink:
                    ink.remove(nxt)
                    pending.append(nxt)
                    found.append(nxt)
        xs, ys = zip(*found)
        w, h = max(xs)-min(xs)+1, max(ys)-min(ys)+1
        if (max(1, .8*s) <= min(w,h) and max(w,h) <= max(4, 5*s)
                and .55 <= w/h <= 1.8 and len(found) >= w*h*.55):
            dots.append((min(xs)+(w-1)/2, min(ys)+(h-1)/2))
    dots.sort()
    hits = []
    for a,b,c in zip(dots, dots[1:], dots[2:]):
        d1, d2 = b[0]-a[0], c[0]-b[0]
        if (2.5*s <= d1 <= 9*s and abs(d1-d2) <= max(1, 1.2*s)
                and max(a[1],b[1],c[1])-min(a[1],b[1],c[1]) <= max(1, 1.1*s)
                and abs(b[1]-row) <= 6*s and abs(frame.width-b[0]-35*s) <= 14*s):
            hits.append((round(b[0]), round(b[1])))
    if len(hits) != 1:
        return None
    x, y = hits[0]
    rx, ry = round(12*s), round(5*s)
    return hits[0], (x-rx, y-ry, rx*2+1, ry*2+1)


def ensure_history_window(chat):
    """Return the exact open window, navigating via recognized controls if needed."""
    nav = _Navigate()
    try:
        hwnd, title = nav.target(chat)
        nav._ready(hwnd, title)
        return {"hwnd": hwnd, "title": title, "opened": False}
    except view.HistoryViewError as exc:
        if exc.code != "wechat_history_not_open":
            raise
    hwnd, title = nav.main()
    if nav.open_accessible_history(hwnd, title, chat):
        return _wait_for_history(nav, chat)
    try:
        return _open_ocr_history(nav, hwnd, title, chat)
    except view.HistoryViewError as exc:
        reason = getattr(nav, "native_unavailable", "")
        if isinstance(reason, str) and reason:
            raise view.HistoryViewError(exc.code, f"原生控件连续读取失败（{reason}）；{exc}") from exc
        raise


def _open_ocr_history(nav, hwnd, title, chat):
    frame = nav.frame(hwnd, title)
    selected = _selected(frame, chat)
    if not selected:
        entry = _sidebar_entry(frame, chat)
        if not entry:
            raise _fail("截图定位失败：未识别到目标会话标题或侧栏条目。")
        nav.press(hwnd, title, frame, _center(entry[0]), entry)
        time.sleep(.25)
        frame = nav.frame(hwnd, title)
        selected = _selected(frame, chat)
        if not selected:
            raise _fail("点击侧栏后，截图仍未识别到目标会话标题。")
    action = _drawer_action(frame)
    if not action:
        more = _more_button(frame, selected)
        if not more:
            raise _fail("已识别到会话标题，但未识别到更多按钮。")
        nav.press(hwnd, title, frame, more[0], (selected, more[1]))
        time.sleep(.3)
        frame = nav.frame(hwnd, title)
        selected, action = _selected(frame, chat), _drawer_action(frame)
        if not selected or not action:
            raise _fail("展开会话菜单后，未同时识别到目标会话标题和查找聊天内容入口。")
    nav.press(hwnd, title, frame, _center(action), (selected, action))
    return _wait_for_history(nav, chat)


def _wait_for_history(nav, chat):
    for attempt in range(16):
        try:
            history, history_title = nav.target(chat)
            nav._ready(history, history_title)
            return {"hwnd": history, "title": history_title, "opened": True}
        except view.HistoryViewError as exc:
            if exc.code != "wechat_history_not_open":
                raise
            if attempt < 15:
                time.sleep(.15)
    raise _fail("已操作聊天记录入口，但在等待时间内未发现对应的历史窗口。")
