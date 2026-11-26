"""Read recent messages through the signed-in client's ordinary history view."""
from contextvars import ContextVar
from pathlib import Path
import statistics
import tempfile
import time

from native_tools import ToolError
from ai_platform.control.resources import OperationLock
from wechat_client_text import select_client_messages
from wechat_history_navigation import ensure_history_window, scroll_history
from wechat_history_view import HistoryViewError, read_history_window


_want_previews = ContextVar("wechat_image_previews", default=False)


def _key(row):
    # Native item text and time remain available as its sender header scrolls
    # past the viewport. Geometry disambiguates repeated native labels.
    sender = '' if row.get('native_label') else row.get('sender_display') or ''
    body = row['text'] if row.get('native_label') else row.get('image_ocr_text') or row['text']
    return (row['time'] or row.get('time_label'), ''.join(sender.split()),
            ''.join(body.split()))


def _layout(page):
    # Geometry distinguishes consecutive duplicate messages without treating a
    # hover highlight or blinking search caret as a different history page.
    return [(_key(row), row['bbox'][1]) for row in page['messages']]


def _page(chat, hwnd):
    for attempt in range(3):
        page = read_history_window(chat, image_previews=True) if _want_previews.get() else read_history_window(chat)
        if page['hwnd'] != hwnd:
            raise ToolError('wechat_client_changed', '查询期间历史窗口已切换，请重试。')
        state = page.get('query_is_empty')
        if state is True:
            return page
        if state is False:
            raise ToolError('wechat_client_filter', '请清除微信历史窗口内的搜索或日期筛选，再读取最新消息。')
        # A capture while the native view animates can obscure the search
        # placeholder. Recheck the same window without clicking or scrolling.
        if attempt < 2:
            time.sleep(.15)
    raise ToolError('wechat_client_filter_unknown', '无法核实当前窗口的搜索和日期筛选状态。')


def _scroll(chat, hwnd, direction, amount):
    result = scroll_history(chat, direction, amount, expected_hwnd=hwnd)
    if result['hwnd'] != hwnd:
        raise ToolError('wechat_client_changed', '查询期间历史窗口已切换。')
    time.sleep(.22)
    return _page(chat, hwnd)


def _newest_page(chat, window):
    hwnd = window['hwnd']
    page = _page(chat, hwnd)
    if page.get('at_top') is True:
        return page, True
    moved = False
    for attempt in range(6):
        latest = _scroll(chat, hwnd, 'up', 4 if attempt == 0 else 100)
        if latest.get('at_top') is True:
            return latest, True
        if _layout(latest) == _layout(page):
            if moved and latest.get('at_top') is not False:
                return latest, True
            # Check that this view actually responds to scrolling. Some client
            # versions acknowledge a wheel message without moving the list.
            probe = _scroll(chat, hwnd, 'down', 2)
            moved = _layout(probe) != _layout(latest)
            if moved:
                restored = _scroll(chat, hwnd, 'up', 6)
                return restored, restored.get('at_top') is not False and _layout(restored) == _layout(latest)
            return latest, False
        page = latest
        moved = True
    return page, False


def _overlap(old, new):
    # Windows OCR may read the same pixels slightly differently after a scroll.
    # Headers that belong to the same widgets move together. Require an ordered
    # suffix/prefix, a common displacement and an independent text/time anchor.
    candidates = []
    for size in range(min(len(old), len(new)), 0, -1):
        pairs = list(zip(old[-size:], new[:size]))
        if any(_key(a)[0] != _key(b)[0] for a, b in pairs):
            continue
        shifts = [a['bbox'][1] - b['bbox'][1] for a, b in pairs]
        delta = statistics.median(shifts)
        if delta <= 0 or max(abs(x - delta) for x in shifts) > 6:
            continue
        same = sum(_key(a) == _key(b) and bool(a['text']) for a, b in pairs)
        strong = same >= 2 or (size >= 3 and len({_key(a)[0] for a, _ in pairs}) >= 2)
        if size == 1 or not strong:
            anchor = _key(pairs[-1][0])
            strong = bool(same and anchor == _key(pairs[-1][1]) and
                          sum(_key(r) == anchor for r in old) == sum(_key(r) == anchor for r in new) == 1)
        if strong:
            candidates.append((size, delta))
    return candidates[0] if len(candidates) == 1 else (0, 0)


def _viewport_overlap(old, new):
    tight, delta = _overlap(old, new)
    if tight:
        return tight, delta
    # A header can be lost or mistyped at the edge of either capture. Two
    # distinct unchanged records moving by the same distance anchor the
    # viewport even if the entire overlapping sequence was not recognized.
    displacements = {}
    for a in old:
        if not a['text']:
            continue
        for b in new:
            shift = a['bbox'][1] - b['bbox'][1]
            if shift > 0 and _key(a) == _key(b):
                displacements.setdefault(shift, set()).add(_key(a))
    solutions = []
    for shift in displacements:
        anchors = set().union(*(keys for dist, keys in displacements.items() if abs(dist - shift) <= 5))
        if len(anchors) < 2:
            continue
        matched = sum(any(_key(a)[0] == _key(b)[0] and abs(a['bbox'][1] - b['bbox'][1] - shift) <= 5
                          for a in old) for b in new)
        if matched >= 2:
            solutions.append((matched, len(anchors), shift))
    if not solutions:
        return 0, 0
    matches, anchors, dy = max(solutions)
    if any(n == matches and k == anchors and abs(s - dy) > 5 for n, k, s in solutions):
        return 0, 0
    consumed = sum(b['bbox'][1] + dy <= old[-1]['bbox'][1] + 5 for b in new)
    return consumed, dy


def _rows(page):
    return [r for r in page['messages'] if (r.get('time') or r.get('time_label')) and not r.get('possibly_cut_off')]


def _enrich_native_overlap(previous, originals, rows, overlap, shift):
    # A newly visible header or full picture can belong to a row already
    # retained. Match its full native label and geometric displacement.
    linked = []
    for row in rows[:overlap]:
        matches = [origin for earlier, origin in zip(previous, originals) if origin is not None
                   and row.get('native_label') and earlier.get('native_label') and _key(earlier) == _key(row)
                   and abs(earlier['bbox'][1] - row['bbox'][1] - shift) <= 5]
        origin = matches[0] if len(matches) == 1 else None
        if origin is not None:
            sender = row.get('sender_display')
            if sender and not origin.get('_sender_conflict'):
                if origin.get('sender_display') and origin['sender_display'] != sender:
                    origin.update(sender_display=None, _sender_conflict=True)
                else:
                    origin['sender_display'] = sender
            if row.get('preview_png') and not origin.get('preview_png'):
                origin['preview_png'] = row['preview_png']
        linked.append(origin)
    return linked + rows[overlap:]


def _read(chat, start, end, limit, include):
    try:
        select_client_messages([], start=start, end=end, include=include)
    except ValueError as exc:
        raise ToolError('arguments', str(exc)) from None
    window = ensure_history_window(chat)
    hwnd = window['hwnd']
    page, newest = _newest_page(chat, window)
    gathered = []
    previous = []
    originals = []
    wheel_pixels = None
    amount = 2
    full_range = False
    undated = False
    unparsed = False
    untimed_recall = False
    def matches(row):
        if row['time'] is None:
            return start is None and end is None and (include is None or row['category'] in include)
        return bool(select_client_messages([row], start=start, end=end, include=include))
    stop_reason = '达到本次客户端翻页范围。'
    moved_down = False
    deadline = time.monotonic() + 90
    try:
        for _ in range(50):
            rows = _rows(page)
            if not rows:
                stop_reason = '当前画面缺少可完整辨认时间栏和内容的记录。'
                break
            dated = [r['time'] for r in rows if r['time']]
            if any(a < b for a, b in zip(dated, dated[1:])):
                stop_reason = '当前画面的消息时间顺序不确定。'
                break
            if previous:
                overlap, delta = _viewport_overlap(previous, rows)
                while not overlap and amount > 1:
                    # Seek a smaller step within the two views before declaring
                    # a gap. A long attachment can fill most of a viewport.
                    rewind = amount // 2
                    page = _scroll(chat, hwnd, 'up', rewind)
                    amount -= rewind
                    rows = _rows(page)
                    if rows:
                        dated = [r['time'] for r in rows if r['time']]
                        if all(a >= b for a, b in zip(dated, dated[1:])):
                            overlap, delta = _viewport_overlap(previous, rows)
                if not overlap:
                    stop_reason = '相邻页面缺少可核对的重叠记录，已保留连续读到的部分。'
                    break
                wheel_pixels = max(1, delta / max(1, amount))
            else:
                overlap, delta = 0, 0
            originals = _enrich_native_overlap(previous, originals, rows, overlap, delta)
            gathered.extend(rows[overlap:])
            unparsed |= bool(page.get('unparsed_native_items'))
            untimed_recall |= bool(page.get('untimed_recall_seen'))
            undated |= any(r['time'] is None for r in rows)
            if sum(matches(row) for row in gathered) >= limit:
                stop_reason = '已读到请求条数。'
                break
            if start and gathered[-1]['time'] and gathered[-1]['time'] < start:
                full_range = newest and not undated and not unparsed
                stop_reason = '已越过所选起始时间。'
                break
            if time.monotonic() >= deadline:
                break
            if wheel_pixels and len(rows) >= 3:
                delta = rows[len(rows) // 2]['bbox'][1] - rows[0]['bbox'][1]
                amount = min(24, max(1, int(delta / wheel_pixels)))
            next_page = _scroll(chat, hwnd, 'down', amount)
            moved_down = True
            if _layout(next_page) == _layout(page):
                stop_reason = '页面未继续移动，无法证明已覆盖全部记录。'
                break
            previous, page = rows, next_page
    except (ToolError, HistoryViewError) as exc:
        if not gathered:
            raise
        # Keep the last verified viewport. Further input could change the
        # user's new selection after they switch, close or filter the window.
        moved_down = False
        stop_reason = f'翻页中止，保留已核对的画面。{exc}'
    finally:
        if moved_down:
            try:
                scroll_history(chat, 'up', 120, expected_hwnd=hwnd)
            except HistoryViewError:
                pass
    if not gathered:
        raise ToolError('wechat_client_unreadable', stop_reason)
    # The client lists newest first. Select before sorting to keep the latest
    # N records even when a busy minute contains many messages.
    accepted = [r for r in gathered if matches(r)]
    result = []
    for row in reversed(accepted[:limit]):
        item = {key: row.get(key) for key in ('sender_display', 'category', 'text')}
        item['time'] = row['time'] or (row['time_label'] + '（日期未显示）')
        if _want_previews.get() and row['category'] == 'image' and isinstance(row.get('preview_png'), bytes):
            item['preview_png'] = row['preview_png']
        result.append(item)
    native_count = sum(bool(r.get('native_label')) for r in gathered)
    method = 'window_ocr'
    if native_count:
        method = 'window_native' if native_count == len(gathered) else 'window_native_and_ocr'
        coverage = '从微信历史列表读取客户端提供的正文与分钟时间。发送者由行标题 OCR 识别，读不清时留空。'
        if method == 'window_native_and_ocr':
            coverage += '个别条目使用 OCR。'
    else:
        coverage = ('取自已登录微信的指定聊天记录窗口，按分钟读取最近匹配项。'
                    'Windows OCR 可能错字、漏项，图片及文件卡片只读取可见信息。')
    coverage += stop_reason
    if not newest:
        coverage += '未能确认窗口已回到最新位置。'
    if unparsed:
        coverage += '有可见原生条目无法解析，所选范围内可能仍有其他消息。'
    if untimed_recall:
        coverage += '微信显示了没有独立时间的撤回提示，这些提示未计入带日期的消息。'
    if undated:
        coverage += '部分时间仅显示时分，带日期筛选时已略过日期未知的项。'
        if start or end:
            newest = False
    return {'messages': result, 'coverage': coverage, 'method': method,
            # Crossing the boundary covers the requested dates on screen; OCR
            # cannot certify every message. Never promote that to completeness.
            'complete': False, 'newest_verified': newest, 'range_traversed': full_range,
            'has_more': len(accepted) > limit or not full_range}


def read_client_history(display_name, *, start=None, end=None, limit=300, include=None, image_previews=False):
    lock = OperationLock(Path(tempfile.gettempdir()) / 'mw-wechat-history-navigation.lock')
    if not lock.acquire(blocking=False):
        raise ToolError('wechat_client_busy', '另一个工作台任务正在读取微信窗口，请稍后重试。')
    token = _want_previews.set(image_previews)
    try:
        return _read(display_name, start, end, limit, include)
    except HistoryViewError as exc:
        raise ToolError(exc.code, str(exc)) from None
    finally:
        _want_previews.reset(token)
        lock.release()
