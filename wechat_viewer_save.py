"""Save displayed media through the signed-in WeChat viewer's native Save dialog."""
from __future__ import annotations

import ctypes as ct
from ctypes import wintypes as wt
from contextlib import ExitStack
from datetime import datetime
from hashlib import file_digest
import re
import struct
import tempfile
import time
from pathlib import Path
from uuid import uuid4

from wechat_history_view import HistoryViewError, _bind, _Windows


VIEWER = '图片和视频'
SAVE_TITLES = ('保存', '另存为', '保存图片', 'Save As', 'Save')
DEFAULT_NAME = re.compile(r'微信图片[_ ]?(\d{14})(?:_\d{1,16}){0,4}\.(?:png|jpe?g|webp|bmp|gif|tiff?)', re.I)
SUFFIX = {'PNG': '.png', 'JPEG': '.jpg', 'WEBP': '.webp', 'BMP': '.bmp', 'GIF': '.gif', 'TIFF': '.tif'}


def _error(text):
    return HistoryViewError('wechat_viewer_save', text)


def _wait(predicate, seconds):
    deadline = time.monotonic() + seconds
    while True:
        result = predicate()
        if result or time.monotonic() >= deadline:
            return result
        time.sleep(.09)


# Normalized outlines of the download and neighboring translate controls.
# The third landmark is a three-dot More icon. All three must be present.
_DOWNLOAD = """
.......##.......
.......##.......
.......##.......
.......##.......
######.##.######
##.....##.....##
##.....##.....##
##.....##.....##
##.....##.....##
##.....##.....##
##...#.##.#...##
##...######...##
##....####....##
##.....##.....##
##............##
##............##
##............##
##............##
.##############.
""".split()
_TRANSLATE = """
#####......#####
##............##
#..............#
#..............#
#.....##.......#
#......##......#
...#########....
....########....
......#..#......
......##.#......
......####......
.......###......
......##.#......
#...###..###...#
#...#......#...#
#..............#
#..............#
##............##
#####......#####
""".split()
_TRANSLATE_96 = """
.####......####.
#####......#####
##............##
##............##
##............##
##.....#......##
....########....
.....##..##.....
......#..#......
.......###......
.......###......
.......##.......
......##.##.....
##..##....##..##
##............##
##............##
##............##
#####......#####
.####......####.
""".split()


def _similar_icon(mask, box, pattern):
    from PIL import Image
    small = mask.crop(box).resize((16, 19), Image.Resampling.BOX)
    expected = {i for i, c in enumerate(''.join(pattern)) if c == '#'}
    found = {i for i, p in enumerate(small.tobytes()) if p >= 110}
    return 2 * len(found & expected) / (len(found) + len(expected)) >= .77


def _toolbar_download(strip, scale):
    """Identify the download arrow in its verified set of adjacent toolbar controls."""
    if not .9 <= scale <= 2.0 or strip.height != 64:
        return None
    gray = strip.convert('L')
    hist = gray.crop((0, 0, gray.width, max(1, round(5*scale)))).histogram()
    background = max(range(256), key=hist.__getitem__)
    mask = gray.point(lambda p: 255 if abs(p - background) > 52 else 0)
    y0, y1 = round(7*scale), round(31*scale)
    projection = mask.crop((0, y0, gray.width, y1)).getprojection()[0]
    groups = []
    for x, ink in enumerate(projection):
        if ink:
            if groups and x - groups[-1][-1] <= round(6*scale):
                groups[-1][-1] = x
            else:
                groups.append([x, x])
    boxes = []
    for left, right in groups:
        bbox = mask.crop((left, y0, right+1, y1)).getbbox()
        if bbox:
            boxes.append((left, bbox[1]+y0, right+1, bbox[3]+y0))
    centers = []
    for prev, arrow, more in zip(boxes, boxes[1:], boxes[2:]):
        ax, ay, bx, by = arrow
        cx, cy = (ax+bx)//2, (ay+by)//2
        # The left tool group has fixed spacing. The right-aligned More
        # button moves with the window edge; the blank gap grows with width.
        if not (9*scale <= bx-ax <= 18*scale and 12*scale <= by-ay <= 22*scale and
                32*scale <= cx-(prev[0]+prev[2])/2 <= 49*scale and
                (more[0]+more[2])/2-cx >= 24*scale and
                abs((more[1]+more[3])/2-cy) <= 4*scale and
                9*scale <= more[2]-more[0] <= 20*scale and 1*scale <= more[3]-more[1] <= 5*scale):
            continue
        dotcols = mask.crop(more).getprojection()[0]
        dots = list(re.finditer(b'\x01+', bytes(bool(value) for value in dotcols)))
        if len(dots) != 3:
            continue
        widths = [d.end()-d.start() for d in dots]
        spacing = [b.start()-a.start() for a,b in zip(dots,dots[1:])]
        if max(widths)-min(widths) > scale or abs(spacing[0]-spacing[1]) > scale:
            continue
        translate_pattern = _TRANSLATE_96 if scale == 1 else _TRANSLATE
        if _similar_icon(mask, arrow, _DOWNLOAD) and _similar_icon(mask, prev, translate_pattern):
            centers.append((cx, cy))
    return centers[0] if len(centers) == 1 else None


class _Viewer(_Windows):
    def __init__(self):
        super().__init__()
        u = ct.WinDLL('user32', use_last_error=True)
        self.class_name = _bind(u, 'GetClassNameW', ct.c_int, wt.HWND, wt.LPWSTR, ct.c_int)
        self.owner = _bind(u, 'GetWindow', wt.HWND, wt.HWND, wt.UINT)
        self.root = _bind(u, 'GetAncestor', wt.HWND, wt.HWND, wt.UINT)
        self.child = _bind(u, 'IsChild', wt.BOOL, wt.HWND, wt.HWND)
        self.enabled = _bind(u, 'IsWindowEnabled', wt.BOOL, wt.HWND)
        self.id = _bind(u, 'GetDlgCtrlID', ct.c_int, wt.HWND)
        self.callback = ct.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
        self.children = _bind(u, 'EnumChildWindows', wt.BOOL, wt.HWND, self.callback, wt.LPARAM)
        self.send = _bind(u, 'SendMessageTimeoutW', wt.LPARAM, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM,
                          wt.UINT, wt.UINT, ct.POINTER(ct.c_size_t))
        self.post = _bind(u, 'PostMessageW', wt.BOOL, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
        self.foreground = _bind(u, 'GetForegroundWindow', wt.HWND)
        self.scan_code = _bind(u, 'MapVirtualKeyW', wt.UINT, wt.UINT, wt.UINT)
        self.get_dpi = _bind(u, 'GetDpiForWindow', wt.UINT, wt.HWND)
        self.saved_viewer = None
        self.bound_viewer = None
        self.expected_history = None

    def _class(self, hwnd):
        name = ct.create_unicode_buffer(128)
        return name.value if self.class_name(hwnd, name, len(name)) else ''

    def _pid(self, hwnd):
        pid = wt.DWORD()
        return pid.value if self.process_id(hwnd, ct.byref(pid)) else 0

    def _message(self, hwnd, message, wparam=0, lparam=0):
        value = ct.c_size_t()
        if not self.send(hwnd, message, wparam, lparam, 3, 1300, ct.byref(value)):
            raise _error('微信窗口未确认原生控件操作。')
        return value.value

    def _text(self, hwnd):
        buf = ct.create_unicode_buffer(4096)
        self._message(hwnd, 0x000D, len(buf), ct.addressof(buf))  # WM_GETTEXT
        return buf.value

    def _windows(self, title):
        hwnd = None
        while (hwnd := self.find(None, hwnd, None, title)):
            if self.visible(hwnd) and not self.iconic(hwnd) and self.matches(hwnd, title):
                yield hwnd

    def viewer(self, expected=None):
        windows = list(self._windows(VIEWER))
        if len(windows) != 1 or (expected is not None and windows[0] != expected):
            raise _error('请在已登录微信中只保留指定图片的「图片和视频」查看器。')
        return windows[0], self._pid(windows[0])

    def _owned(self, dialog, viewer):
        hwnd = dialog
        for _ in range(8):
            hwnd = self.owner(hwnd, 4)  # GW_OWNER
            if hwnd == viewer:
                return True
            if not hwnd:
                break
        return False

    def dialog(self, viewer):
        hwnd, pid = viewer
        if self.viewer(hwnd) != viewer:
            raise _error('指定的微信查看器已更换。')
        candidates = [d for title in SAVE_TITLES for d in self._windows(title) if self._class(d) == '#32770'
                      and self._pid(d) == pid and self._owned(d, hwnd)]
        if len(candidates) > 1:
            raise _error('该查看器存在多个保存对话框。')
        return candidates[0] if candidates else None

    def _ready_for_key(self, viewer):
        hwnd,pid = viewer
        if self.dialog(viewer) or not self.enabled(hwnd):
            return False
        fore = self.foreground()
        if fore == hwnd or self.bound_viewer == viewer:
            return True
        if self.saved_viewer != viewer or not fore or self._pid(fore) != pid:
            return False
        # A common Save dialog can hand focus back to the viewer's owner,
        # rather than the Qt viewer itself. The key still goes only to hwnd.
        if self._owned(hwnd, fore):
            return True
        if fore == self.expected_history:
            title = ct.create_unicode_buffer(512)
            self.title(fore, title, len(title))
            return title.value.startswith('与') and title.value.endswith('的聊天记录') and self.matches(fore,title.value)
        return False

    def _viewer_key(self, viewer, vk, *, ctrl=False):
        hwnd, _ = viewer
        if not _wait(lambda:self._ready_for_key(viewer), 1.6 if self.saved_viewer == viewer else .25):
            raise _error('请将已核对的微信图片查看器置于前台。')
        # Address all events to this exact HWND. Do not type into whichever
        # application later happens to acquire foreground focus.
        keys = [0x11, vk] if ctrl else [vk]
        for down, key in [(True, k) for k in keys] + [(False, k) for k in reversed(keys)]:
            flags = 1 | ((self.scan_code(key, 0) & 0xff) << 16)
            if key == 0x25:
                flags |= 1 << 24
            if not down:
                flags |= (1 << 30) | (1 << 31)
            if not self.post(hwnd, 0x0100 if down else 0x0101, key, flags):
                raise _error('微信查看器未接受按键。')

    def toolbar_strip(self, viewer):
        """Render only the first 64 physical client rows into an equally narrow DIB."""
        from PIL import Image
        hwnd = viewer[0]
        if self.dialog(viewer) or self.hung(hwnd) or not self.enabled(hwnd):
            raise _error('微信查看器工具栏当前不可用。')
        with ExitStack() as cleanup:
            old = self.dpi(-4)
            if old:
                cleanup.callback(self.dpi, old)
            rect = wt.RECT()
            if not self.bounds(hwnd, ct.byref(rect)) or not 250 <= rect.right <= 12000 or rect.bottom < 128:
                raise _error('查看器客户区布局无法核实。')
            width, height = rect.right, 64
            header = struct.pack('<IiiHHIIiiII', 40, width, -height, 1, 32, 0, width*height*4, 0, 0, 0, 0)
            source = self.window_dc(hwnd)
            if not source:
                raise _error('未能读取查看器工具栏。')
            cleanup.callback(self.release_dc, hwnd, source)
            dc = self.create_dc(source)
            if not dc:
                raise _error('未能读取查看器工具栏。')
            cleanup.callback(self.delete_dc, dc)
            bits = ct.c_void_p()
            bitmap = self.bitmap(source, header, 0, ct.byref(bits), None, 0)
            if not bitmap or not bits.value:
                raise _error('未能读取查看器工具栏。')
            cleanup.callback(self.delete_object, bitmap)
            old_bitmap = self.select(dc, bitmap)
            if not old_bitmap or old_bitmap == ct.c_void_p(-1).value:
                raise _error('未能读取查看器工具栏。')
            cleanup.callback(self.select, dc, old_bitmap)
            if not self.print_window(hwnd, dc, 3) or self.viewer(hwnd) != viewer:
                raise _error('未能读取查看器工具栏。')
            self.flush()
            strip = Image.frombytes('RGB', (width, height), ct.string_at(bits, width*height*4), 'raw', 'BGRX')
            return strip, (width, rect.bottom)

    def open_dialog(self, viewer):
        existing = self.dialog(viewer)
        if existing:
            return existing, False
        # Qt may ignore posted modifier keys in background windows, but its
        # visible toolbar accepts addressed mouse events with no focus change.
        if self._ready_for_key(viewer):
            from wechat_history_navigation import _Navigate

            def find_toolbar():
                # A new Qt window may render its picture before the toolbar.
                # Each capture revalidates the HWND, owner and modal state.
                before, size = self.toolbar_strip(viewer)
                scale = self.get_dpi(viewer[0])/96
                point = _toolbar_download(before, scale)
                return (point, size, scale) if point else None

            located = _wait(find_toolbar, 1.2)
            if located:
                point, size, scale = located
                after, current_size = self.toolbar_strip(viewer)
                if current_size != size or _toolbar_download(after, scale) != point or self.dialog(viewer):
                    raise _error('图片查看器工具栏已改变。')
                try:
                    _Navigate().event(viewer[0], VIEWER, point, expected_size=size)
                except HistoryViewError:
                    # A modal Save can enter its nested loop before WM_LBUTTONUP returns.
                    pass
                dialog = _wait(lambda: self.dialog(viewer), 2.0)
                if not dialog:
                    raise _error('微信未响应工具栏保存按钮。')
                return dialog, True
        self._viewer_key(viewer, ord('S'), ctrl=True)
        dialog = _wait(lambda: self.dialog(viewer), .85)
        if not dialog and self._ready_for_key(viewer):
            # Some Windows UI frameworks handle the standard application
            # Save command instead of posted shortcut key messages.
            self.post(viewer[0], 0x0319, viewer[0], 32 << 16)  # WM_APPCOMMAND / SAVE
            dialog = _wait(lambda: self.dialog(viewer), 1.0)
        if not dialog:
            raise _error('查看器未打开保存框，可在该图片上按 Ctrl+S 后再次读取。')
        return dialog, True

    def _controls(self, dialog):
        found = []
        @self.callback
        def add(hwnd, unused):
            if self.visible(hwnd) and self.enabled(hwnd):
                found.append(hwnd)
            return True
        self.children(dialog, add, 0)
        return found

    def _check(self, viewer, dialog, control=None):
        if self.dialog(viewer) != dialog or not self.enabled(dialog):
            raise _error('目标保存对话框已关闭或发生切换。')
        if control and (not self.child(dialog, control) or self.root(control, 2) != dialog
                        or self._pid(control) != viewer[1] or not self.enabled(control)):
            raise _error('保存对话框的控件归属无法确认。')

    def name(self, viewer, dialog):
        self._check(viewer, dialog)
        fields = [hwnd for hwnd in self._controls(dialog)
                  if self._class(hwnd) == 'Edit' and self.id(hwnd) in (1001, 1148, 1152)]
        names = []
        for edit in fields:
            self._check(viewer, dialog, edit)
            names.append((edit, self._text(edit)))
        matches = [(edit, name) for edit, name in names if DEFAULT_NAME.fullmatch(name)]
        if len(matches) != 1:
            raise _error('保存框没有唯一可核实的微信图片默认名。')
        return matches[0]

    def _click(self, viewer, dialog, ctrl_id, labels):
        self._check(viewer, dialog)
        buttons = [c for c in self._controls(dialog) if self.id(c) == ctrl_id and self._class(c) == 'Button'
                   and self._text(c).replace('&', '').split('(')[0].strip().casefold() in labels]
        if len(buttons) != 1:
            raise _error('未找到唯一的原生对话框按钮。')
        self._check(viewer, dialog, buttons[0])
        if not self.post(buttons[0], 0x00F5, 0, 0):  # BM_CLICK
            raise _error('原生对话框按钮操作失败。')

    def save(self, viewer, dialog, edit, name, destination):
        self._check(viewer, dialog, edit)
        if self._text(edit) != name or self.name(viewer, dialog) != (edit, name):
            raise _error('图片默认名发生变化，停止保存。')
        value = ct.create_unicode_buffer(str(destination))
        self._message(edit, 0x000C, 0, ct.addressof(value))  # WM_SETTEXT
        try:
            if self._text(edit) != str(destination):
                raise _error('保存框中的目标文件名未能核实。')
            self._click(viewer, dialog, 1, {'保存','save'})
            if not _wait(lambda: self.dialog(viewer) is None and destination.is_file(), 12):
                raise _error('保存未完成，请检查微信原生对话框。')
            self.saved_viewer = viewer
        except HistoryViewError:
            # Restore only our own text, in the same still-enabled edit.
            if self.dialog(viewer) == dialog and self.enabled(dialog):
                self._check(viewer, dialog, edit)
                if self._text(edit) == str(destination):
                    previous = ct.create_unicode_buffer(name)
                    self._message(edit, 0x000C, 0, ct.addressof(previous))
            raise

    def cancel(self, viewer, dialog):
        if self.dialog(viewer) == dialog:
            self._click(viewer, dialog, 2, {'取消','cancel'})

    def previous(self, viewer):
        self._viewer_key(viewer, 0x25)
        time.sleep(.4)


def _inspect(path):
    from PIL import Image
    with path.open('rb') as stream:
        with Image.open(stream) as pic:
            suffix = SUFFIX.get(pic.format)
            width, height = pic.size
            if not suffix or not (0 < width*height <= 100_000_000):
                raise ValueError('保存的媒体不是支持的图片。')
            pic.verify()
    with Image.open(path) as pic:
        pic.load()
    with path.open('rb') as stream:
        sha256 = file_digest(stream, 'sha256').hexdigest()
        stream.seek(0)
        md5 = file_digest(stream, 'md5').hexdigest()
    return suffix, {'width': width, 'height': height, 'sha256': sha256, 'md5': md5}


def save_viewer_images(destination, timestamps, *, limit=1, expected_viewer=None, expected_local_ids=None,
                       expected_history=None, on_saved=None):
    """Save consecutive allowed viewer items; associate only by exact suggested-name timestamp.

    Starts at the currently displayed item and uses Left to reach older items.
    A pre-existing Save dialog is preserved if its initial item cannot be used.
    on_saved receives each verified record synchronously, before any navigation.
    """
    if isinstance(timestamps, str):
        raise ValueError('timestamps 需要一组精确到秒的时间。')
    if on_saved is not None and not callable(on_saved):
        raise ValueError('on_saved 应为可调用的保存回调。')
    wanted = set(timestamps)
    if not wanted or len(wanted) > 4000 or type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError('需提供目标图片时间，单次可读取 1–200 项。')
    for stamp in wanted:
        if not isinstance(stamp, str) or not re.fullmatch(r'\d{14}', stamp):
            raise ValueError('图片时间应为 YYYYMMDDHHMMSS。')
        datetime.strptime(stamp, '%Y%m%d%H%M%S')
    ids = expected_local_ids or {}
    if not isinstance(ids, dict) or any(s not in wanted or type(v) != int or v <= 0 for s,v in ids.items()):
        raise ValueError('expected_local_ids 应为目标时间到正整数消息 local_id 的映射。')
    output = Path(destination).resolve()
    native = _Viewer()
    native.expected_history = expected_history
    viewer = native.viewer(expected_viewer)
    if expected_viewer is not None:
        native.bound_viewer = viewer
    items = []
    reason = '已读到请求条数。'
    for index in range(min(limit, len(wanted))):
        try:
            if index:
                native.previous(viewer)
            dialog, opened = native.open_dialog(viewer)
            try:
                edit, name = native.name(viewer, dialog)
                stamp = DEFAULT_NAME.fullmatch(name).group(1)
                id_match = re.fullmatch(r'微信图片[_ ]?[0-9]{14}_([0-9]{1,16})_[0-9]{1,16}\.[a-z]+', name, re.I)
                suggested_id = int(id_match[1]) if id_match else None
                if stamp not in wanted:
                    reason = '当前图片的默认名时间不在剩余目标内。'
                    break
                if stamp in ids and ids[stamp] != suggested_id:
                    reason = '当前图片默认名的序号与指定消息 local_id 不符。'
                    break
                output.mkdir(parents=True, exist_ok=True)
                with tempfile.TemporaryDirectory(prefix='.wx-viewer-', dir=output) as folder:
                    staged = Path(folder) / ('image' + Path(name).suffix.lower())
                    native.save(viewer, dialog, edit, name, staged)
                    opened = False
                    suffix, info = _inspect(staged)
                    target = output / ('wechat-viewer-' + uuid4().hex + suffix)
                    staged.rename(target)
                items.append({'timestamp': stamp, 'suggested_name': name, 'suggested_local_id': suggested_id,
                              'path': str(target), **info})
                if on_saved is not None:
                    try:
                        on_saved(dict(items[-1]))
                    except Exception as exc:
                        reason = f'图片已保存，保存回调失败：{exc}'
                        break
                wanted.remove(stamp)
            finally:
                if opened:
                    native.cancel(viewer, dialog)
        except (HistoryViewError, OSError, ValueError) as exc:
            reason = str(exc)
            break
    return {'items': items, 'stop_reason': reason if wanted else '已读取全部指定时间。'}
