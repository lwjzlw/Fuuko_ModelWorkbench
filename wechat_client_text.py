"""Parse the local minute-resolution text produced by WeChat's multi-select Copy."""

from datetime import datetime
import re


MAX_TEXT_CHARS = 4_000_000
MAX_RECORDS = 20_000
_STAMP = re.compile(r"([0-9]{4})年([0-9]{1,2})月([0-9]{1,2})日[ \t\u3000]+([0-9]{2}):([0-9]{2})")
# Recognize a partial/damaged date header at a record boundary, too. Never
# silently fold a malformed record into the preceding sender's message.
_DATE_LIKE = re.compile(r"[0-9]{4}年[0-9]{1,2}月(?:[0-9]{1,2}日?(?:[ \t\u3000]+[0-9:：]{0,10})?)?")
_FILTER = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}(?: [0-9]{2}:[0-9]{2})?")
_CATEGORIES = {"text", "file", "image", "voice", "quote", "system", "other"}


def _minute(line):
    match = _STAMP.fullmatch(line.strip())
    if not match:
        raise ValueError("客户端复制记录的时间须为 YYYY年M月D日 HH:MM。")
    try:
        parsed = datetime(*map(int, match.groups()))
    except ValueError:
        raise ValueError("客户端复制记录含无效日期或时间。") from None
    return parsed.isoformat(sep=" ", timespec="minutes")


def _category(body):
    value = body.strip()
    if value == "[图片]":
        return "image"
    if value == "[文件]" or re.fullmatch(r"\[文件\][ \t]+[^\n]+", value):
        return "file"
    if value == "[语音]" or re.fullmatch(r'\[语音\][ \t]*[0-9]{1,3}(?:秒|["″”])', value):
        return "voice"
    if value in {"[视频]", "[表情]", "[动画表情]", "[小程序]", "[位置]", "[聊天记录]", "[链接]"}:
        return "other"
    return "text"


def parse_client_text(text):
    """Return whole records in source order. Preserve duplicate and multiline bodies."""
    if not isinstance(text, str) or not text or len(text) > MAX_TEXT_CHARS or "\x00" in text:
        raise ValueError(f"请输入完整的 Unicode 客户端复制文本，最多 {MAX_TEXT_CHARS} 字符。")
    text = text.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    if text.count("\n") > 250_000:
        raise ValueError("复制文本行数过多，请分段读取。")
    lines = text.split("\n")
    first = next((i for i, line in enumerate(lines) if line.strip()), len(lines))
    if first + 2 >= len(lines):
        raise ValueError("复制文本不完整，需含发送者、分钟时间和正文。")

    records = []
    start = first
    while start < len(lines):
        sender = lines[start]
        if not sender.strip() or len(sender) > 1024 or _STAMP.fullmatch(sender.strip()):
            raise ValueError("复制文本缺少有效发送者。")
        minute = _minute(lines[start + 1])
        body_start = start + 2
        following = len(lines)
        for pos in range(body_start, len(lines)):
            stamp_line = lines[pos].strip()
            if _DATE_LIKE.fullmatch(stamp_line) and (
                    _STAMP.fullmatch(stamp_line)
                    or (pos >= body_start + 2 and not lines[pos - 2].strip())):
                if pos < body_start + 2 or not lines[pos - 1].strip() or lines[pos - 2].strip():
                    raise ValueError("复制文本的发送者与时间边界不完整或存在歧义。")
                following = pos - 1
                break
        body_end = following
        while body_end > body_start and not lines[body_end - 1].strip():
            body_end -= 1
        if body_end == body_start:
            raise ValueError("复制记录缺少正文，可能在消息中途截断。")
        body = "\n".join(lines[body_start:body_end])
        records.append({"time": minute, "sender_display": sender, "category": _category(body), "text": body})
        if len(records) > MAX_RECORDS:
            raise ValueError(f"一次最多读取 {MAX_RECORDS} 条复制记录，请分段读取。")
        start = following
    return records


def _bound(value, *, end):
    if value is None:
        return None
    if not isinstance(value, str) or not _FILTER.fullmatch(value.strip()):
        raise ValueError("客户端复制时间只精确到分钟，筛选须用 YYYY-MM-DD 或 YYYY-MM-DD HH:MM。")
    value = value.strip()
    if len(value) == 10:
        value += " 23:59" if end else " 00:00"
    try:
        return datetime.fromisoformat(value).isoformat(sep=" ", timespec="minutes")
    except ValueError:
        raise ValueError("筛选日期或时间无效。") from None


def select_client_messages(rows, *, start=None, end=None, include=None):
    """Filter by inclusive local minute/date and sort stably, earliest first."""
    low, high = _bound(start, end=False), _bound(end, end=True)
    if low and high and low > high:
        raise ValueError("start 晚于 end。")
    if include is not None and (not isinstance(include, (list, tuple, set, frozenset)) or not include
                                or any(not isinstance(x, str) or x not in _CATEGORIES for x in include)):
        raise ValueError("include 须为非空的有效消息类型列表。")
    selected = (row for row in rows
                if (not low or low <= row["time"]) and (not high or row["time"] <= high)
                and (include is None or row["category"] in include))
    return sorted(selected, key=lambda row: row["time"])
