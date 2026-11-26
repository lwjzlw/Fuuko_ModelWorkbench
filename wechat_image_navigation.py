"""Open one verified image bubble in the signed-in Chinese Windows WeChat client."""
import ctypes as ct
from ctypes import wintypes as wt
from datetime import datetime
from io import BytesIO
import time

import wechat_history_navigation as navigation
import wechat_history_view as view
import wechat_live_reader as live
from native_tools import ToolError

VIEWER = '图片和视频'


def _fail(detail):
    return view.HistoryViewError('wechat_image_navigation', detail)


def _viewers(nav):
    hwnd, found = None, set()
    while (hwnd := nav.find(None, hwnd, None, VIEWER)):
        if nav.matches(hwnd, VIEWER) and nav.visible(hwnd):
            found.add(hwnd)
    return found


class _ImageClick(navigation._Navigate):
    """Use the history navigator's verified hit testing and deliver a double click."""

    def click_bubble(self, hwnd, title, point, size):
        self.history = (hwnd, title)
        self.event(hwnd, title, point, expected_size=size)

    def message(self, target, message, keys, point):
        if message not in (0x201, 0x202):
            raise _fail('此入口只支持图片气泡双击。')
        super().message(target, message, keys, point)
        if message == 0x202 and not _viewers(self):
            # The first click already opens the viewer in some client builds.
            hwnd, title = self.history
            self._ready(hwnd, title)
            if self.ancestor(target, 2) != hwnd:
                raise _fail('图片气泡所属窗口已变化。')
            super().message(target, 0x203, 1, point)  # WM_LBUTTONDBLCLK
            super().message(target, 0x202, 0, point)


def _minute(stamp):
    if isinstance(stamp, datetime):
        dt = stamp
    elif type(stamp) is int:
        dt = datetime.fromtimestamp(stamp)
    elif isinstance(stamp, str):
        dt = datetime.fromisoformat(stamp)
        if len(stamp.strip()) < 16:
            raise ValueError('需要包含时分的本地日期时间。')
    else:
        raise ValueError('需要本地日期时间或整数时间戳。')
    if dt.tzinfo:
        dt = dt.astimezone()
    return dt.strftime('%Y-%m-%d %H:%M')


def _candidate(page, minute, sender):
    """Require both boundaries of this minute and one attributable picture."""
    rows = page['messages']
    dated = [r['time'] for r in rows if r.get('time')]
    if any(a < b for a,b in zip(dated, dated[1:])):
        raise _fail('历史列表的分钟顺序无法核实。')
    indices = [i for i, row in enumerate(rows) if row.get('time') == minute]
    if not indices:
        return None
    first, last = indices[0], indices[-1]
    upper = (first == 0 and page.get('at_top') is True) or (first and (rows[first-1].get('time') or '') > minute)
    lower = last+1 < len(rows) and rows[last+1].get('time') and rows[last+1]['time'] < minute
    same_minute = rows[first:last+1]
    if not upper or not lower:
        return None
    if any(row.get('time') != minute for row in same_minute):
        raise _fail('同一分钟内有日期不明的记录。')
    images = [r for r in same_minute if r.get('category') == 'image']
    if sender:
        if any(not r.get('sender_display') for r in images):
            raise _fail('同一分钟内有发件人不明的图片。')
        images = [r for r in images if r['sender_display'] == sender]
    if len(images) != 1:
        raise _fail('该分钟和发送者无法唯一对应到一张图片。')
    row = images[0]
    if not row.get('sender_display') or not row.get('preview_png') or not row.get('preview_bbox') or row.get('possibly_cut_off'):
        raise _fail('当前画面没有可核实的完整图片气泡边界。')
    # A link card can contain a rectangular thumbnail plus a title, domain
    # or action button. Never double-click a thumbnail with a separate label.
    rx, ry, rw, rh = row['bbox']
    x, y, w, h = row['preview_bbox']
    lines = page.get('lines', [])
    boxes = (line['bbox'] for line in lines)
    head = max((ly+lh for lx,ly,_,lh in boxes
                if abs(ly-ry) <= 4 and rx-5 <= lx < rx+rw), default=ry+14)
    for line in lines:
        lx, ly, lw, lh = line['bbox']
        if (lx < rx-5 or lx+lw > rx+rw+5 or ly < head+2 or ly+lh > ry+rh
                or not line['text'].strip()):
            continue
        if x-4 <= lx and lx+lw <= x+w+4 and y-4 <= ly and ly+lh <= y+h+4:
            continue
        # A recall is drawn at the center of the history window without its own
        # timestamp. The row above therefore encloses this separate system entry.
        if ly >= y+h+max(6,lh) and abs(lx+lw/2-page['width']/2) <= max(3,lh*.8):
            name = view._compact(row['sender_display'])
            notice = view._compact(line['text'])
            if any(notice == left+name+right+word for left,right in (('"','"'), ('“','”'))
                   for word in ('撤回了一条消息','撤回了一條消息')):
                continue
        raise _fail('同一行的图片旁还有文字或控件，无法确认它是普通图片气泡。')
    return row


def _read(chat, hwnd):
    for _ in range(2):
        page = view.read_history_window(chat, image_previews=True)
        if page['hwnd'] != hwnd:
            raise _fail('目标聊天记录窗口已切换。')
        if page.get('query_is_empty') is True:
            return page
        if page.get('query_is_empty') is False:
            break
        time.sleep(.15)
    raise _fail('无法确认微信聊天记录的搜索和日期筛选均为空。')


def _checked_point(nav, hwnd, title, page, row):
    # A slow OCR result must not turn into a click on new content. Compare
    # the entire observed picture crop with a fresh capture, pixel for pixel.
    from PIL import Image
    data, width, height = nav.capture(hwnd, title)
    if (width, height) != (page['width'], page['height']):
        raise _fail('微信历史窗口尺寸已变化。')
    x, y, w, h = row['preview_bbox']
    rx, ry, rw, rh = row['bbox']
    if not (w >= 12 and h >= 12 and max(0,rx-12) <= x < x+w <= min(width,rx+rw)
            and 0 <= ry < y < y+h <= min(height,ry+rh)):
        raise _fail('预览区域位于图片消息外。')
    with Image.open(BytesIO(row['preview_png'])) as observed:
        start = 54 + 4*(width*y + x)
        current = Image.frombytes('RGB', (w,h), memoryview(data)[start:], 'raw', 'BGRX', 4*width, 1)
        if observed.size != (w,h) or current.tobytes() != observed.convert('RGB').tobytes():
            raise _fail('微信画面在识别之后发生了变化。')
    return x+w//2, y+h//2


def open_chat_image(chat, timestamp, sender=None):
    """Return the new viewer HWND. The caller owns the history navigation lock."""
    try:
        minute = _minute(timestamp)
    except (ValueError, OSError, OverflowError) as exc:
        raise _fail('图片定位需要有效的本地日期和分钟。') from exc
    nav = _ImageClick()
    if _viewers(nav):
        raise _fail('已有图片和视频窗口，请先关闭该窗口再查询另一张图。')
    window = navigation.ensure_history_window(chat)
    hwnd, title = window['hwnd'], window['title']
    page = _read(chat, hwnd)
    row = _candidate(page, minute, sender)
    if row is None and page.get('at_top') is not True:
        try:
            _, at_top = live._newest_page(chat, window)
        except ToolError as exc:
            raise _fail(str(exc)) from None
        if not at_top:
            raise _fail('无法定位到聊天记录顶部。')
        page = _read(chat, hwnd)
        row = _candidate(page, minute, sender)
    deadline = time.monotonic() + 75
    for _ in range(45):
        if row is not None:
            break
        dates = [r['time'] for r in page['messages'] if r.get('time')]
        if not dates or dates[0] < minute or time.monotonic() >= deadline:
            raise _fail('无法在所读范围内核实目标图片。')
        step = 2 if dates[-1] <= minute else 6
        navigation.scroll_history(chat, 'down', step, expected_hwnd=hwnd)
        time.sleep(.22)
        after = _read(chat, hwnd)
        if live._layout(after) == live._layout(page):
            raise _fail('微信历史列表未继续移动。')
        page = after
        row = _candidate(page, minute, sender)
    if row is None:
        raise _fail('已达到本次图片查找范围。')
    confirmed = _read(chat, hwnd)
    again = _candidate(confirmed, minute, sender)
    if not again or again['preview_bbox'] != row['preview_bbox'] or again['preview_png'] != row['preview_png']:
        raise _fail('点击前图片所在行发生变化。')
    point = _checked_point(nav, hwnd, title, confirmed, again)
    if _viewers(nav) or nav.target(chat) != (hwnd, title):
        raise _fail('点击前客户端窗口发生变化。')
    owner = wt.DWORD()
    if not nav.process_id(hwnd, ct.byref(owner)):
        raise _fail('无法核实当前聊天窗口的归属。')
    nav.click_bubble(hwnd, title, point, (confirmed['width'], confirmed['height']))
    for _ in range(20):
        found = _viewers(nav)
        if found:
            if len(found) != 1:
                raise _fail('图片查看器无法唯一确定。')
            viewer = found.pop()
            pid = wt.DWORD()
            if not nav.process_id(viewer, ct.byref(pid)) or pid.value != owner.value:
                raise _fail('新图片查看器的进程与聊天记录不一致。')
            nav._ready(viewer, VIEWER)
            return viewer
        time.sleep(.1)
    raise _fail('双击后没有出现可确认归属的微信图片查看器。')
