"""Read only the current page of a named, already open Windows WeChat history window."""
from __future__ import annotations

import ctypes as ct
from ctypes import wintypes as wt
from collections import Counter
from datetime import date, datetime, timedelta
import json
import os
from pathlib import Path
import re
import statistics
import struct
import subprocess
import unicodedata


class HistoryViewError(Exception):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


def _bind(dll, name, result, *args):
    func = getattr(dll, name)
    func.restype, func.argtypes = result, args
    return func


class _Windows:
    def __init__(self):
        if os.name != 'nt':
            raise HistoryViewError('wechat_history_platform', '历史窗口读取需要 Windows。')
        user, kernel, gdi = (ct.WinDLL(name, use_last_error=True) for name in ('user32', 'kernel32', 'gdi32'))
        ptr, uint, handle = ct.c_void_p, wt.UINT, wt.HANDLE
        self.find = _bind(user, 'FindWindowExW', wt.HWND, wt.HWND, wt.HWND, wt.LPCWSTR, wt.LPCWSTR)
        self.title = _bind(user, 'GetWindowTextW', ct.c_int, wt.HWND, wt.LPWSTR, ct.c_int)
        self.process_id = _bind(user, 'GetWindowThreadProcessId', wt.DWORD, wt.HWND, ct.POINTER(wt.DWORD))
        self.open_process = _bind(kernel, 'OpenProcess', handle, wt.DWORD, wt.BOOL, wt.DWORD)
        self.image_name = _bind(kernel, 'QueryFullProcessImageNameW', wt.BOOL, handle, wt.DWORD, wt.LPWSTR, ct.POINTER(wt.DWORD))
        self.close = _bind(kernel, 'CloseHandle', wt.BOOL, handle)
        self.iconic = _bind(user, 'IsIconic', wt.BOOL, wt.HWND)
        self.visible = _bind(user, 'IsWindowVisible', wt.BOOL, wt.HWND)
        self.hung = _bind(user, 'IsHungAppWindow', wt.BOOL, wt.HWND)
        self.dpi = _bind(user, 'SetThreadDpiAwarenessContext', handle, handle)
        self.bounds = _bind(user, 'GetClientRect', wt.BOOL, wt.HWND, ct.POINTER(wt.RECT))
        self.window_dc = _bind(user, 'GetDC', handle, wt.HWND)
        self.release_dc = _bind(user, 'ReleaseDC', ct.c_int, wt.HWND, handle)
        self.create_dc = _bind(gdi, 'CreateCompatibleDC', handle, handle)
        self.bitmap = _bind(gdi, 'CreateDIBSection', handle, handle, ptr, uint, ct.POINTER(ptr), handle, wt.DWORD)
        self.select = _bind(gdi, 'SelectObject', handle, handle, handle)
        self.delete_object = _bind(gdi, 'DeleteObject', wt.BOOL, handle)
        self.delete_dc = _bind(gdi, 'DeleteDC', wt.BOOL, handle)
        self.print_window = _bind(user, 'PrintWindow', wt.BOOL, wt.HWND, handle, uint)
        self.flush = _bind(gdi, 'GdiFlush', wt.BOOL)

    def matches(self, hwnd, title):
        # Identify the owner without opening its memory. Check the title again because
        # FindWindowExW uses case-insensitive matching and HWNDs can be reused.
        buf = ct.create_unicode_buffer(1024)
        self.title(hwnd, buf, len(buf))
        if buf.value != title:
            return False
        pid = wt.DWORD()
        if not self.process_id(hwnd, ct.byref(pid)):
            return False
        process = self.open_process(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not process:
            return False
        try:
            path = ct.create_unicode_buffer(32768)
            size = wt.DWORD(len(path))
            return bool(self.image_name(process, 0, path, ct.byref(size)) and
                        Path(path.value).name.casefold() == 'weixin.exe')
        finally:
            self.close(process)

    def target(self, chat):
        if not isinstance(chat, str) or not chat.strip() or len(chat) > 256 or any(ord(c) < 32 for c in chat):
            raise HistoryViewError('wechat_history_chat', '请提供历史窗口标题中的完整会话显示名。')
        matches = {}
        for title in (f'与"{chat}"的聊天记录', f'与“{chat}”的聊天记录'):
            hwnd = None
            while (hwnd := self.find(None, hwnd, None, title)):
                if self.matches(hwnd, title):
                    matches[hwnd] = title
        if not matches:
            raise HistoryViewError('wechat_history_not_open', '未找到显示名完全匹配的微信历史窗口。')
        if len(matches) != 1:
            raise HistoryViewError('wechat_history_ambiguous', '有多个同名微信历史窗口，无法确定当前页。')
        return next(iter(matches.items()))

    def capture(self, hwnd, title):
        error = HistoryViewError('wechat_history_capture', '指定微信窗口未能提供可读画面。')
        if not hwnd or not title or not self.visible(hwnd) or self.iconic(hwnd) or self.hung(hwnd) or not self.matches(hwnd, title):
            raise error
        previous_dpi = self.dpi(-4)  # PER_MONITOR_AWARE_V2, thread-local
        source = dc = bitmap = previous = None
        try:
            rect = wt.RECT()
            if not self.bounds(hwnd, ct.byref(rect)):
                raise error
            width, height = rect.right, rect.bottom
            size = width * height * 4
            if width <= 0 or height <= 0 or size > 48 * 1024 * 1024:
                raise error
            header = struct.pack('<IiiHHIIiiII', 40, width, -height, 1, 32, 0, size, 0, 0, 0, 0)
            # Negative height produces a top-down BMP, preserving client coordinates.
            source = self.window_dc(hwnd)
            if not source or not (dc := self.create_dc(source)):
                raise error
            pixels = ct.c_void_p()
            bitmap = self.bitmap(source, header, 0, ct.byref(pixels), None, 0)
            if not bitmap or not pixels.value:
                raise error
            previous = self.select(dc, bitmap)
            if not previous or previous == ct.c_void_p(-1).value:
                raise error
            if not self.print_window(hwnd, dc, 3):  # PW_CLIENTONLY | PW_RENDERFULLCONTENT
                raise error
            self.flush()
            if not self.matches(hwnd, title):
                raise error
            bmp = struct.pack('<2sIHHI', b'BM', 54 + size, 0, 0, 54) + header + ct.string_at(pixels, size)
            return bmp, width, height
        finally:
            if previous and previous != ct.c_void_p(-1).value:
                self.select(dc, previous)
            if bitmap:
                self.delete_object(bitmap)
            if dc:
                self.delete_dc(dc)
            if source:
                self.release_dc(hwnd, source)
            if previous_dpi:
                self.dpi(previous_dpi)


def _recognize(bmp):
    system = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    script = Path(__file__).with_name('wechat_history_ocr.ps1').read_text(encoding='utf-8')
    try:
        response = subprocess.run(
            [str(system), '-NoProfile', '-NonInteractive', '-Command', script],
            input=bmp, capture_output=True, timeout=20, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if response.returncode:
            raise ValueError('recognizer unavailable')
        return json.loads(response.stdout.decode('utf-8-sig'))
    except (OSError, ValueError, subprocess.TimeoutExpired):
        raise HistoryViewError('wechat_history_ocr', 'Windows 中文 OCR 未能识别当前页，请检查系统中文 OCR 语言包。') from None


_FULL_TIME = re.compile(
    r'(?:(?P<year>\d{4})[年./\-](?P<month>\d{1,2})[月./\-](?P<day>\d{1,2})(?:日|曰|T)|(?P<relative>今天|昨天|前天))'
    r'(?:[（(]?(?:星期|周)[一二三四五六日天][)）]?)?[,，]?(?P<period>上午|下午)?'
    r'(?P<hour>\d{1,2}):(?P<minute>\d{2})(?::\d{2})?'
)
_CLOCK = re.compile(r'(?:[01]?\d|2[0-3]):[0-5]\d')
_FILENAME = re.compile(r'\.[a-z0-9]{1,10}$', re.I)
_FILE_SIZE = re.compile(r'\d+(?:[.,]\d+)?(?:[kmgt]i?b|bytes?|字节|b)', re.I)
_HAN = r'[\u3400-\u9fff]'


def _compact(text):
    return ''.join(unicodedata.normalize('NFKC', text).split())


def _display(text):
    # WinRT inserts a space between individual Chinese characters.
    return re.sub(f'(?<={_HAN}) +(?={_HAN})', '', text).strip()


def _time_label(text, today):
    separated = re.sub(r'^(\s*\d{4}\s*[./-]\s*\d{1,2}\s*[./-]\s*\d{1,2})\s+(?=\d)', r'\1T', text)
    value = _compact(separated)
    match = _FULL_TIME.fullmatch(value)
    if not match:
        return (None, value) if _CLOCK.fullmatch(value) else None
    try:
        if match['relative']:
            d = today - timedelta(days={'今天': 0, '昨天': 1, '前天': 2}[match['relative']])
        else:
            d = date(int(match['year']), int(match['month']), int(match['day']))
        hour = int(match['hour'])
        if match['period']:
            if not 1 <= hour <= 12:
                return None
            hour = hour % 12 + (12 if match['period'] == '下午' else 0)
        stamp = datetime(d.year, d.month, d.day, hour, int(match['minute']))
    except ValueError:
        return None
    return stamp.strftime('%Y-%m-%d %H:%M'), value


def _bbox(words):
    xs, ys, widths, heights = zip(*(word['bbox'] for word in words))
    x, y = min(xs), min(ys)
    return [x, y, max(a + b for a, b in zip(xs, widths)) - x,
            max(a + b for a, b in zip(ys, heights)) - y]


def _positioned_lines(raw_lines, width):
    lines = []
    for line in raw_lines:
        # A recognizer may put a left-hand sender and its right-aligned date in
        # one OCR line. Keep the two text columns separate even in that case.
        words = []
        for word in line['words']:
            x, _, _, h = word['bbox']
            if words and x - (words[-1]['bbox'][0] + words[-1]['bbox'][2]) > max(3*h, width*0.07):
                lines.append({'text': ' '.join(w['text'] for w in words), 'bbox': _bbox(words), 'words': words})
                words = []
            words.append(word)
        if words:
            lines.append({'text': ' '.join(w['text'] for w in words), 'bbox': _bbox(words), 'words': words})
    return sorted(lines, key=lambda line: (line['bbox'][1], line['bbox'][0]))


def _thumbnail_signal(bmp, width, height, box, unit):
    """Look for a substantial colored or textured rectangle, not a lone file icon.

    Sample adjacent small patches inside the message body. OCR of bitmap text
    alone cannot distinguish a picture of text from typed chat content.
    """
    left, top, right, bottom = box
    step = max(3, round(5 * unit))
    edge = 6 * step
    if bottom - top < 2 * edge or right - left < 2 * edge:
        return False
    pixels = memoryview(bmp)[54:]
    # A document screenshot may be almost entirely white, with fine black
    # text and no richly textured/colorful patches. Look for a broad white
    # panel with the same right edge over a sustained run, on the history
    # list's *different* background. Ordinary text is painted on the list.
    panel = []
    for y in range(max(0, top), min(bottom, height), step):
        bg = 4 * (width*y + min(width-1, right-1))
        if max(pixels[bg:bg+3]) > 251:
            panel = []
            continue
        white = []
        for x in range(max(0, left), min(width, right), step):
            k = 4*(width*y+x)
            if min(pixels[k:k+3]) >= 253:
                white.append(x)
        if (len(white)*step >= 42*unit and white[0]-left <= 2*edge and
                white[-1]-white[0] >= 75*unit and len(white)*step >= (white[-1]-white[0])*.54):
            if panel and abs(white[-1] - panel[-1][1]) > step*2:
                panel = []
            panel.append((y, white[-1]))
            if y-panel[0][0] >= 40*unit:
                return True
        elif panel and y-panel[-1][0] > 3*step:
            panel = []
    previous = set()
    for y in range(max(0, top), min(bottom, height) - edge + 1, edge):
        varied = set()
        for x in range(max(0, left), min(right, width) - edge + 1, edge):
            colors = set()
            for dy in range(0, edge, step):
                index = ((y + dy) * width + x) * 4
                for dx in range(0, edge, step):
                    i = index + 4 * dx
                    b, g, r = pixels[i], pixels[i+1], pixels[i+2]
                    colors.add((r // 24, g // 24, b // 24))
            if len(colors) >= 9:
                varied.add(x)
        if any(x in previous and x + edge in previous and x + edge in varied for x in varied):
            return True
        previous = varied
    return False


def _category(lines, has_image):
    labels = [_compact(line['text']) for line in lines]
    has_file_detail = any(_FILE_SIZE.fullmatch(label) or '微信电脑版' in label or '微信PC版' in label for label in labels)
    has_filename = any(_FILENAME.search(label) for label in labels)
    if has_file_detail and has_filename:
        return 'file', '文件卡片（OCR）'
    if has_image or any(label in ('[图片]', '[动画表情]', '[缩略图]') for label in labels):
        return 'image', '疑似图片或图文缩略图（可见区域）'
    return ('text', '文字（OCR）') if lines else ('other', '当前可见部分没有识别出正文')


def _blank_below_text(bmp, width, height, left, top, right, line_height):
    # A short chat may have just one timestamp. Verify an extended empty
    # area below its text before accepting a row without a following header.
    left, right = max(1, left), min(width-1, right)
    if height-top < 6*line_height or right-left < 4*line_height:
        return False
    pixels = memoryview(bmp)[54:]
    for y in range(top, height-2, 2):
        start = 4 * (y*width + left)
        line = bytes(pixels[start:start + 4*(right-left)])
        if line.count(line[:4]) < (right-left)*.995:
            return False
    return True


def _messages(lines, width, height, *, today, thumbnail, blank_tail=None, preview=None):
    anchors = []
    for line in lines:
        x, _, _, _ = line['bbox']
        # The history column stays centered when the outer window is widened.
        if x < width * .45:
            continue
        value = _time_label(line['text'], today)
        if value:
            anchors.append((line, value))
    # A clock inside a card or screenshot can look like a genuine timestamp.
    # Use the recurring right alignment of the list timestamps when available.
    if len(anchors) > 1:
        def right(anchor):
            x, _, w, _ = anchor[0]['bbox']
            return x + w
        columns = [[other for other in anchors if abs(right(other) - right(anchor)) <= anchor[0]['bbox'][3]]
                   for anchor in anchors]
        best = max(columns, key=lambda column: (len(column), right(column[0])))
        if len(best) >= 2:
            anchors = best
    messages = []
    for i, (clock, (stamp, label)) in enumerate(anchors):
        x, y, clock_width, h = clock['bbox']
        center = y + h / 2
        lower = anchors[i + 1][0]['bbox'][1] if i + 1 < len(anchors) else height
        headers = [line for line in lines if line['bbox'][0] < x and
                   abs(line['bbox'][1] + line['bbox'][3] / 2 - center) <= max(3, h * .6)]
        sender = ' '.join(_display(line['text']) for line in headers)
        left = min((line['bbox'][0] for line in headers), default=round(width * .12))
        start = y + h
        content_right = x + clock_width
        indent = max(3*h, (content_right-left)*.15)
        body = []
        for line in lines:
            lx, ly, lw, _ = line['bbox']
            if not (left-h*.45 <= lx <= left+indent and lx+lw <= content_right+h and start <= ly < lower-h*.5):
                continue
            if lx > left+2*h and re.search(r'撤回了?(?:一条|一條)消息', _compact(line['text'])):
                continue
            body.append(line)
        image_region = (left, start, min(width, content_right), lower)
        image_signal = thumbnail(image_region, max(.6, h / 16))
        category, presentation = _category(body, image_signal)
        body_text = '\n'.join(_display(line['text']) for line in body)
        text = '[疑似图片或图文缩略图]' if category == 'image' else body_text
        clipped = i + 1 == len(anchors)
        if len(anchors) == 1 and headers and body and category == 'text' and blank_tail:
            bottom = max(r['bbox'][1] + r['bbox'][3] for r in body)
            clipped = not blank_tail(left, bottom + h, content_right, h)
        messages.append({'time': stamp, 'time_label': label, 'sender_display': sender or None,
                         'category': category, 'text': text, 'presentation': presentation,
                         'possibly_cut_off': clipped, 'bbox': [left, y, content_right - left, lower - y]})
        if category == 'image' and body_text:
            messages[-1]['image_ocr_text'] = body_text
        if preview and image_signal and category == 'image' and len(headers) == 1 and sender:
            # Keep the entire sender line and timestamp above the crop,
            # including descenders if OCR put the two baselines slightly apart.
            _, sy, _, sh = headers[0]['bbox']
            box = (left, max(start, sy+sh), content_right, lower)
            found = preview(box, h)
            if found:
                png, bounds = found
                messages[-1].update(preview_png=png, preview_bbox=bounds,
                                    presentation='微信客户端显示预览', possibly_cut_off=False)
    return messages


_TABS = ('文件', '图片', '链接', '音乐', '小程序', '日期', '群成员', '视频号')
_PLACEHOLDER = re.compile(r'[0OoQq〇○]?搜索')


def _tab_row(lines, height):
    # Anchor to several simultaneous history controls. A message that happens
    # to say "日期" or "搜索" is not a header or a filter.
    for line in lines:
        _, y, _, h = line['bbox']
        if h < 6 or y > min(height * .45, h * 14) or not any(s in _compact(line['text']) for s in _TABS):
            continue
        peers = [r for r in lines if abs(r['bbox'][1] - y) <= h * .4]
        names = {s for r in peers for s in _TABS if s in _compact(r['text'])}
        if len(names) >= 3 and len(peers) >= 2:
            return peers, round(statistics.median(r['bbox'][3] for r in peers))
    return [], 0


def _magnifier_outline(ink):
    xs, ys, _ = zip(*ink)
    left, top = min(xs), min(ys)
    w, h = max(xs)-left+1, max(ys)-top+1
    points = [((x-left)/w, (y-top)/h) for x, y, _ in ink]
    core = sum(.25 < x < .52 and .25 < y < .52 for x, y in points)
    return (core <= max(1, w*h*.009) and any(.17 < x < .6 and y < .19 for x,y in points)
            and any(x < .16 and .2 < y < .65 for x,y in points)
            and any(.57 < x < .86 and .2 < y < .5 for x,y in points)
            and any(x > .76 and y > .76 for x,y in points))


def _search_state(lines, tabs, h, top, bottom, width, height, rgb, light):
    # The stock light-theme search box has two long thin horizontal edges
    # surrounding a centered field. Unknown skins have no positive empty proof.
    bands = []
    center = width // 2
    for y in range(max(1, top - 6*h), max(1, top - h//2)):
        tone = light(center, y)
        if not 5 <= light(1, y) - tone <= 100 or max(rgb(center, y)) - min(rgb(center, y)) > 8:
            continue
        if any(abs(light(x, y) - tone) > 3 for x in (center-4*h, center+4*h) if 0 <= x < width):
            continue
        left = center
        while left > 0 and abs(light(left-1, y) - tone) <= 3:
            left -= 1
        right = center
        while right + 1 < width and abs(light(right+1, y) - tone) <= 3:
            right += 1
        if right-left < max(10*h, width*.23) or abs(width-1-right-left) > 2*h:
            continue
        if bands and bands[-1][1] == y-1:
            bands[-1][1] = y
        else:
            bands.append([y, y, left, right])
    pairs = [(a, b) for a, b in zip(bands, bands[1:]) if 1.8*h <= b[0]-a[1] <= 4.5*h
             and max(abs(a[2]-b[2]), abs(a[3]-b[3])) <= h]
    empty = None
    if len(pairs) == 1:
        a, b = pairs[0]
        left, right = max(a[2], b[2]), min(a[3], b[3])
        inside = [r for r in lines if left <= r['bbox'][0] < right and a[1] < r['bbox'][1] < b[0]]
        label = ''.join(_compact(r['text']) for r in sorted(inside, key=lambda r: r['bbox'][0]))
        placeholder = bool(_PLACEHOLDER.fullmatch(label))
        icon_only = label in ('', '0', 'O', 'o', 'Q', '〇', '○')
        if label and not placeholder and not icon_only:
            empty = False
        elif placeholder or icon_only:
            y1, y2 = a[1] + max(2, h//3), b[0] - max(2, h//3)
            base = light(right - h//2, y1)
            ink = [(x, y, base - light(x, y)) for y in range(y1, y2)
                   for x in range(left, right) if abs(base - light(x, y)) >= 27]
            # The magnifier sits at the left of an otherwise empty rounded box.
            if ink and base >= 180:
                xs, ys, contrasts = zip(*ink)
                limit = left + (5.8 if placeholder else 2.3)*h
                span = max(xs)-min(xs)+1
                shape = (.55*h <= max(ys)-min(ys)+1 <= 2*h and
                         (1.4*h <= span <= 5.8*h if placeholder else .55*h <= span <= 1.7*h))
                if (min(xs) < left + 2*h and max(xs) < limit and shape and
                        35 <= max(contrasts) <= 150 and min(contrasts) > 0 and
                        (placeholder or _magnifier_outline(ink))):
                    empty = True
        if empty is True:
            # A visibly selected/underlined tab or an extra marked date in the
            # header is not the ordinary, unfiltered view. Do not infer a
            # filter merely because the normal action labels are present.
            if any(re.search(r'(?:日期|类型)[:：]|\d{4}[年/.-]\d', _compact(r['text'])) for r in tabs):
                empty = False
            else:
                colors = []
                for tab in tabs:
                    x, y, w, hh = tab['bbox']
                    ink_colors = Counter(rgb(xx, yy) for yy in range(y, min(height,y+hh))
                                         for xx in range(x, min(width,x+w))
                                         if abs(light(xx, yy)-light(1, yy)) > 55)
                    if ink_colors:
                        colors.append(ink_colors.most_common(1)[0][0])
                    if any(sum(abs(light(xx, yy) - light(1, yy)) > 45 for xx in range(x, min(width, x+w)))
                           >= w*.65 for yy in range(y+hh+1, min(height, bottom+h//2))):
                        empty = None
                        break
                if len(colors) < 2 or any(max(channel)-min(channel) > 35 for channel in zip(*colors)):
                    empty = None
    return empty


def _scroll_position(h, bottom, width, height, rgb, light):
    # A full-width horizontal divider establishes where the scroll track
    # starts. Date-label positions do not establish this boundary.
    list_top = None
    for y in range(bottom + 2, min(bottom + 3*h, height-6)):
        bg = light(1, y-2)
        tone = light(1, y)
        samples = (width//6, width//3, width//2, width*2//3, width*5//6, width-2)
        if not 5 <= bg-tone <= 100 or any(abs(light(x, y)-tone) > 3 for x in samples):
            continue
        for dy in range(1, min(6, max(3, h//3))):
            if abs(light(1, y+dy)-bg) <= 3 and all(abs(light(x, y+dy)-bg) <= 5 for x in samples):
                list_top = y + dy
                break
        if list_top is not None:
            break
    position = None
    if list_top is not None and height - list_top > 4*h and width > 4*h:
        spans = []
        margin = max(8, round(h * .95))
        for y in range(list_top, height):
            bg = light(width-margin-4, y)
            marks = [x for x in range(width-margin, width) if bg-light(x, y) >= 18]
            if not marks:
                continue
            x1, x2 = marks[0], marks[-1]
            color = rgb((x1+x2)//2, y)
            if not (max(2, h*.10) <= x2-x1+1 <= max(5,h*.62) and
                    len(marks) == x2-x1+1 and max(color)-min(color) <= 12):
                continue
            middle = (x1+x2)/2
            if spans and spans[-1][1] == y-1 and abs(spans[-1][2]-middle) <= 2:
                spans[-1][1] = y
            else:
                spans.append([y, y, middle])
        thumbs = [(a, b) for a, b, _ in spans if max(16, h*1.25) <= b-a+1 <= height-list_top-max(8,h)]
        if len(thumbs) == 1:
            gap = thumbs[0][0] - list_top
            if gap <= max(2, round(h*.25)):
                position = True
            elif gap >= h:
                position = False
    return position


def _page_controls(bmp, width, height, lines):
    """Read only known header controls and the list's narrow right scrollbar."""
    tabs, h = _tab_row(lines, height)
    if not tabs:
        return {'at_top': None, 'query_is_empty': None}
    top = min(r['bbox'][1] for r in tabs)
    bottom = max(r['bbox'][1] + r['bbox'][3] for r in tabs)
    pixels = memoryview(bmp)[54:]

    def rgb(x, y):
        i = 4 * (y * width + x)
        return tuple(pixels[i:i+3])

    def light(x, y):
        b, g, r = rgb(x, y)
        return (b + 2 * g + r) // 4

    return {'at_top': _scroll_position(h, bottom, width, height, rgb, light),
            'query_is_empty': _search_state(lines, tabs, h, top, bottom, width, height, rgb, light)}


def _window_frame(windows, hwnd, title, *, native_rows_available=False):
    bmp, width, height = windows.capture(hwnd, title)
    try:
        recognized = _recognize(bmp)
    except HistoryViewError as exc:
        if not native_rows_available or exc.code != 'wechat_history_ocr':
            raise
        recognized = {'lines': [], 'language': None}
    lines = _positioned_lines(recognized['lines'], width)
    if not lines and not native_rows_available:
        raise HistoryViewError('wechat_history_blank', '历史窗口画面没有可识别的文字。')
    return bmp, {'hwnd': hwnd, 'width': width, 'height': height,
                 'ocr_language': recognized['language'], 'lines': lines}


def recognize_window(hwnd, title):
    """OCR the client of a previously selected exact-title Weixin HWND in physical pixels."""
    _, frame = _window_frame(_Windows(), hwnd, title)
    return frame


def read_history_window(chat, *, image_previews=False):
    """Read the exact window. Opt-in image rows may carry a cropped preview_png."""
    windows = _Windows()
    hwnd, title = windows.target(chat)
    import wechat_history_native as native_view
    pid = wt.DWORD()
    native = (native_view.snapshot(hwnd, title, pid.value) if windows.process_id(hwnd, ct.byref(pid)) else None)
    today = date.today()
    bmp, frame = _window_frame(windows, hwnd, title, native_rows_available=bool(native and native['rows']))
    width, height = frame['width'], frame['height']
    controls = _page_controls(bmp, width, height, frame['lines'])
    if native and all(native['bounds'][i] > 0 for i in (2,3)):
        state = native_view.controls(native, bmp, width, height)
        if state is False or (state is True and controls['query_is_empty'] is not False):
            controls['query_is_empty'] = state
    else:
        native = None
    preview = None
    if image_previews and controls['query_is_empty'] is True:
        from wechat_history_preview import picture_preview
        preview = lambda box, h: picture_preview(bmp, width, height, box, h)
    messages = _messages(frame['lines'], width, height, today=today,
                         thumbnail=lambda box, unit: _thumbnail_signal(bmp, width, height, box, unit),
                         blank_tail=lambda *bounds: _blank_below_text(bmp, width, height, *bounds),
                         preview=preview)
    native_report = {}
    if native:
        sender_headers = {}
        try:
            sender_headers = native_view.sender_headers(native, bmp, width, height, today,
                                                       _time_label, _recognize, _positioned_lines)
        except HistoryViewError:
            pass
        messages = native_view.messages(native, width, height, messages, today, _time_label,
                                        {k:{**v,'name':_display(v['name'])} for k,v in sender_headers.items()},
                                        preview, native_report)
    if windows.target(chat) != (hwnd, title):
        raise HistoryViewError('wechat_history_changed', '读取期间指定聊天记录窗口发生变化。')
    has_native = any(row.get('native_label') for row in messages)
    notice = ('仅含当前页能识别到时间栏的可见条目，OCR 可能错字、漏行，图文只能辨认可见部分。'
              '时间精确到分钟。仅有时分时日期未知。滚动位置只反映当前筛选下的本地列表。')
    if not messages:
        notice = '本页没有识别到可归属消息的时间栏，无法判断是否有聊天记录。' + notice
    elif has_native:
        notice = ('微信历史列表提供逐条正文和时间。发送者由行标题 OCR 识别，读不清时留空。'
                  '混合页面可包含 OCR 条目。时间精确到分钟，仅有时分的条目保留日期未知。')
    return {**frame, **controls, **native_report,
            'source': 'wechat_history_window_native' if has_native else 'wechat_history_window_ocr', 'chat': chat,
            'time_precision': 'minute', 'may_have_earlier': None,
            'messages': messages, 'notice': notice}
