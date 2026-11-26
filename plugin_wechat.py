"""On-demand WeChat tools for readable local databases, snapshots and media caches."""
from __future__ import annotations

from collections import Counter
from contextlib import ExitStack
from datetime import datetime, timedelta
import html
import itertools
import json
from pathlib import Path
import re
import sqlite3
import tempfile
import uuid
from urllib.parse import quote as url_quote
from xml.etree import ElementTree as ET

from native_tools import ToolError
import wechat_media_cache as media
import wechat_store as store
import wechat_live_reader

_SCOPE = {
    "source_dir": {"type": "string", "description": "可选：含 db_storage 的账号目录、含 session/message 子目录的可读 SQLite 副本，或含 *.plain.db 的工作台快照。"},
    "account": {"type": "string", "description": "可选：自检列出的本机账号；多账号须指定。与 source_dir 二选一。"},
}
_TYPES = ("text", "quote", "file", "voice", "image", "system", "other")
SPECS = {"wechat": [
    {"name": "wechat_status", "description": "检查本机微信数据库及既有快照能否直读，列出可选账号、消息分库数量和快照文件时间。",
     "parameters": {"type": "object", "properties": {**_SCOPE, "refresh": {"type": "boolean", "description": "兼容旧调用；每次自检均重新查看文件状态。"}}, "additionalProperties": False}},
    {"name": "wechat_sessions", "description": "从可读来源列出微信会话的名称、ID、活动时间、最近摘要与未读数。用 chat ID 可避免重名。",
     "parameters": {"type": "object", "properties": {**_SCOPE, "query": {"type": "string", "description": "按会话名或 ID 过滤。"},
                     "limit": {"type": "integer", "description": "返回条数，默认 20，范围 1–200。"}},
                    "additionalProperties": False}},
    {"name": "wechat_export", "description": "按会话、日期和内容类型导出微信消息，可预览或另存 Markdown、HTML、JSON。图片优先直读缓存，注明缩略图；普通附件按文件信息匹配。语音只标时长。",
     "parameters": {"type": "object", "properties": {**_SCOPE,
         "freshness": {"type": "string", "enum": ["auto", "cache", "client"], "description": "默认 auto 优先直读；快照缺记录或太旧时读取已登录微信的聊天记录窗口。cache 只读数据库，client 强制从客户端取最近的匹配消息。窗口读取为分钟精度。source_dir 只读取指定目录。"},
         "fetch_images": {"type": "boolean", "description": "导出到 out_dir 且包含图片时默认开启。优先读取已有图片，缺图时从微信查看器另存并与消息核对。设为 false 可跳过查看器。freshness=cache 或指定 source_dir 只使用已有文件。"},
         "image_dir": {"type": "string", "description": "可选：从此目录直接匹配微信已另存的图片，按消息中记录的文件摘要核对。"},
         "chat": {"type": "string", "description": "会话 ID、备注或唯一匹配的会话名称。"},
         "start": {"type": "string", "description": "开始时间，含边界，支持 YYYY-MM-DD、HH:MM 或 HH:MM:SS（时间须与日期连用）。"},
         "end": {"type": "string", "description": "结束时间，含边界；只给日期包含当天，省略不限。"},
         "limit": {"type": "integer", "description": "默认 300，范围 1–4000。省略起止时间时取最近的匹配项；结果按时间从早到晚排列。"},
         "include": {"type": "array", "items": {"type": "string", "enum": list(_TYPES)}, "description": "可选消息类型，省略为全部。"},
         "out_dir": {"type": "string", "description": "可选：在该目录下新建一次导出，保存所选格式和匹配到的图片、普通附件。"},
         "format": {"type": "string", "enum": ["markdown", "html", "json"], "description": "落盘格式，默认 markdown；工具总是返回 Markdown 预览。"}},
         "required": ["chat"], "additionalProperties": False}},
]}


def _timestamp(value, *, end=False):
    if value is None:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(value.strip(), fmt)
            if end and fmt == "%Y-%m-%d":
                dt += timedelta(days=1, seconds=-1)
            elif end and fmt == "%Y-%m-%d %H:%M":
                dt += timedelta(seconds=59)
            return int(dt.timestamp())
        except (ValueError, OverflowError, OSError):
            continue
    raise ToolError("arguments", "时间须为 YYYY-MM-DD、YYYY-MM-DD HH:MM 或 YYYY-MM-DD HH:MM:SS。")


def _time(value):
    if isinstance(value, str):
        return value
    try:
        return datetime.fromtimestamp(value).isoformat(sep=" ", timespec="seconds")
    except (TypeError, ValueError, OSError, OverflowError):
        return "-"


def _body(value):
    if isinstance(value, str):
        return value
    if not isinstance(value, bytes):
        return ""
    if value.startswith(b"\x28\xb5\x2f\xfd"):
        try:
            try:
                from compression import zstd
            except ImportError:
                import zstandard as zstd
            # Bound expansion of untrusted compressed message content.
            import io
            with zstd.open(io.BytesIO(value), "rb") as src:
                value = src.read(4_000_001)
            if len(value) > 4_000_000:
                return "〔消息体超过可读大小〕"
        except ImportError:
            return "〔消息体需要 zstd 解压模块〕"
        except (ValueError, OSError, EOFError, zstd.ZstdError):
            return "〔消息体解压失败〕"
    return value.decode("utf-8", "replace")


def _plain(text, sender):
    if sender and text.startswith(sender + ":\n"):
        return text[len(sender) + 2:].strip()
    return text.strip()


def _node(text, tag):
    start = text.find("<")
    if start < 0:
        return None
    try:
        return next(ET.fromstring(text[start:]).iter(tag), None)
    except (ET.ParseError, ValueError):
        return None


def _field(node, path):
    return (node.findtext(path) or "").strip() if node is not None else ""


def _message(row, include, account, chat, lookup):
    kind = row["type"]
    category = {1: "text", 3: "image", 34: "voice", 10000: "system"}.get(kind, "other")
    if kind != 49 and category not in include:
        return None
    text = _body(row["content"])
    app = _node(text, "appmsg") if kind == 49 else None
    subtype = _field(app, "type") or str(row["subtype"])
    if kind == 49:
        category = {"57": "quote", "6": "file"}.get(subtype, "other")
        if category not in include:
            return None
    item = {k: v for k, v in row.items() if k != "content"}
    item.update(chat=chat, category=category)
    asset = None
    title = _field(app, "title") or _field(app, "des")
    if category == "text":
        body = _plain(text, row["sender"])
    elif category == "quote":
        who = _field(app, "refermsg/displayname")
        ref = _field(app, "refermsg/content")
        if not ref:
            ref = _body(lookup(_field(app, "refermsg/svrid")))
        body = f"（引用回复）{title}\n> " + ((who + "：" if who else "") + (ref or "〔引用原文不可读〕")).replace("\n", "\n> ")
    elif category == "file":
        body = f"（文件）{title}"
        if account:
            asset = media.find_attachment(account, row["time"], title, size=_field(app, "appattach/totallen") or None,
                                          md5=_field(app, "md5") or _field(app, "appattach/filemd5") or None)
        if asset is None:
            body += "〔未匹配到文件〕"
    elif category == "image":
        item["_image_digests"] = media._image_digests(text)
        cache_format = None
        if account:
            asset, cache_format = media.find_image_with_status(account, chat, {**item, "text": text})
        if asset:
            body = "（图片）" + {"image": "缓存图", "thumbnail": "缓存缩略图"}[asset.kind]
        else:
            body = f"（图片）〔已定位 {cache_format} 缓存，缺少可直读图片〕" if cache_format else "（图片）〔未找到可直读缓存〕"
    elif category == "voice":
        node = _node(text, "voicemsg")
        length = node.get("voicelength", "") if node is not None else ""
        duration = f" {int(length) / 1000:.1f} 秒" if re.fullmatch("[0-9]{1,12}", length) else ""
        body = f"（语音{duration}）"
    elif category == "system":
        body = "（系统）" + re.sub(r"<[^>]+>", "", text).strip()
    elif kind == 49:
        body = f"（应用消息 {subtype}）{title}"
        if subtype == "5" and _field(app, "url"):
            body += "\n" + _field(app, "url")
        if account and subtype in {"33", "36", "51"}:
            asset = media.find_card_thumbnail(account, chat, item)
            if asset:
                body += "〔卡片预览图〕"
    elif kind in (47, 50):
        body = {47: "（表情）", 50: "（音视频通话）"}[kind]
    else:
        body = f"（消息类型 {kind}）"
    item["text"] = body
    return item, asset


def _list(reader, arguments):
    limit = _limit(arguments, 20, 200)
    query = arguments.get("query", "").strip().casefold()
    matches = (row for row in reader.sessions() if query in row["chat"].casefold() or query in row["name"].casefold())
    rows = []
    for row in itertools.islice(matches, limit):
        row["summary"] = _body(row["summary"])[:80]
        row["last_time"] = _time(row.pop("timestamp"))
        rows.append(row)
    return {"count": len(rows), "sessions": rows, "note": "用 chat 字段可准确选择会话。"}


def _limit(arguments, default, maximum):
    value = arguments.get("limit", default)
    if type(value) is not int or not 1 <= value <= maximum:
        raise ToolError("range", f"limit 须是 1–{maximum} 的整数。")
    return value


def _out_dir(native, arguments, src):
    if "out_dir" not in arguments:
        return None
    root = native.path(arguments["out_dir"], write=True)
    protected = store.find_accounts()
    if src is not None:
        protected = [*protected, src.root]
        if src.account is not None:
            protected.append(src.account)
    if any(store.inside(base, root) for base in protected):
        raise ToolError("path", "导出目录须在微信账号及所选数据源目录之外。")
    native.require_visible_write_rules(root)
    return root


def _save(root, fmt, markdown, items, info, title, staged):
    name = {"markdown": "messages.md", "html": "messages.html", "json": "messages.json"}[fmt]
    if fmt == "html":
        parts = ["<!doctype html><html lang='zh-CN'><meta charset='utf-8'><title>" + html.escape(title)
                 + "</title><style>body{font:1rem/1.6 system-ui;max-width:64em;margin:2em auto}"
                 "p{white-space:pre-wrap}img{max-width:100%;max-height:32em}</style>",
                 "<h1>" + html.escape(title) + "</h1><p>" + html.escape(_source_label(info)) + "</p><ol>"]
        for row in items:
            speaker = row.get("sender_display") or row.get("sender") or "发送者未知"
            parts.append("<li><b>" + html.escape(_time(row["time"]) + " " + speaker) + "</b><p>" +
                         html.escape(row["text"]) + "</p>")
            asset = row.get("media")
            if asset:
                href = url_quote(asset["path"])
                if asset["kind"] in {"image", "thumbnail"}:
                    parts.append(f'<a href="{href}"><img alt="本地缓存" loading="lazy" src="{href}"></a>')
                else:
                    parts.append(f'<a href="{href}">打开附件</a>')
            parts.append("</li>")
        content = "\n".join([*parts, "</ol></html>"])
    elif fmt == "json":
        # Preserve the previous JSON list shape; per-message source identifies historical snapshots.
        content = json.dumps([{**row, "source": info} for row in items], ensure_ascii=False, indent=1)
    else:
        content = markdown
    (staged / name).write_text(content, encoding="utf-8")
    destination = root / ("wechat-" + uuid.uuid4().hex)
    staged.rename(destination)
    return str(destination / name)


def _source_label(info):
    label = info["coverage"]
    if info.get("snapshot_file_times"):
        label += " 文件修改时间：" + " 至 ".join(info["snapshot_file_times"])
    return label


def _database_messages(reader, src, chat, start, end, include, limit):
    latest = start is None and end is None
    rows, quote, table_found = reader.messages(chat, start, end, newest_first=latest)
    prepared = []
    seen = set()
    for row in rows:
        sid = row["server_id"]
        confirmed_id = isinstance(sid, int) and sid > 0
        if confirmed_id and sid in seen:
            continue
        entry = _message(row, include, src.account, chat, quote)
        if entry is None:
            continue
        if confirmed_id:
            seen.add(sid)
        prepared.append(entry)
        if len(prepared) > limit:
            break
    reader.verify()
    more = len(prepared) > limit
    prepared = prepared[:limit]
    if latest:
        prepared.reverse()
    return prepared, table_found, more


def _window_entries(context, rows, root):
    prepared = []
    directory = None
    for index, row in enumerate(rows):
        item = {k: v for k, v in row.items() if k not in {"preview_png", "preview_bbox"}}
        png = row.get("preview_png")
        asset = None
        if root and item.get("category") == "image" and isinstance(png, bytes) and png.startswith(b"\x89PNG\r\n\x1a\n"):
            if directory is None:
                directory = Path(context.enter_context(tempfile.TemporaryDirectory(prefix="mw-wechat-preview-")))
            path = directory / f"wechat-preview-{index + 1}.png"
            path.write_bytes(png)
            asset = media._first_image(directory, [path], "thumbnail")
            if asset:
                item["image_origin"] = "client_preview"
                item["text"] = item.get("text", "") + "（微信窗口预览图）"
        if root and item.get("category") == "image" and not asset:
            item["text"] = item.get("text", "") + "〔本次未取得图片文件〕"
        prepared.append((item, asset))
    return prepared


def _render_export(context, root, fmt, chat, title, info, prepared, limit, notice, more=False):
    result = {"chat": title, "chat_id": chat, "count": min(limit, len(prepared)),
              "messages": min(limit, len(prepared)), "rendered": min(limit, len(prepared)),
              "has_more": len(prepared) > limit or more}
    if not prepared:
        result["notice"] = notice
        return result
    prepared = prepared[:limit]
    first, last = _time(prepared[0][0]["time"]), _time(prepared[-1][0]["time"])
    result.update({"from": first, "to": last})
    if root:
        root.mkdir(parents=True, exist_ok=True)
        stage_root = Path(context.enter_context(tempfile.TemporaryDirectory(prefix=".wechat-", dir=root)))
        staged = stage_root / "export"
        staged.mkdir()
    counts = Counter()
    items = []
    heading = f"# {title}（{chat}）" if chat else f"# {title}"
    lines = [heading, f"- 数据来源：{_source_label(info)}",
             f"- 消息时间：{first} 至 {last}", f"- 条数：{len(prepared)}", ""]
    for item, asset in prepared:
        item = {key: value for key, value in item.items() if not key.startswith("_")}
        if asset:
            if root:
                path = media.copy_media(asset, staged / "media")
                reference = path.relative_to(staged).as_posix()
            else:
                reference = str(asset.path)
            item["media"] = {"kind": asset.kind, "path": reference}
            counts[asset.kind] += 1
        who = item.get("sender_display") or item.get("sender") or "发送者未知"
        rendered = item["text"] or "〔空内容〕"
        if asset and root:
            label = "![缓存图]" if asset.kind in {"image", "thumbnail"} else "[打开附件]"
            rendered += " " + label + "(" + url_quote(reference) + ")"
        elif asset:
            rendered += " \x60" + reference + "\x60"
        lines.append(f"- **{_time(item['time'])}** {who}：" + rendered.replace("\n", "\n  "))
        items.append(item)
    markdown = "\n".join(lines)
    result.update(markdown=markdown[:40000], media_counts=dict(counts))
    if len(markdown) > 40000:
        result.update(truncated=True, note="预览只显示前 4 万字符；指定 out_dir 可保存本次匹配的完整结果。")
    if root:
        result["saved"] = [_save(root, fmt, markdown, items, info, title, staged)]
    return result


def _snapshot_covers(info, end):
    if info["kind"] != "workbench_snapshot":
        return True
    if info.get("missing_message_shards"):
        return False
    times = info.get("snapshot_file_times")
    if end is not None and times and end <= datetime.fromisoformat(times[0]).timestamp():
        return True  # Older closed interval; query must also have matched records.
    return info.get("source_files_newer") is False


def _export(native, arguments, candidates, choices):
    limit = _limit(arguments, 300, 4000)
    include = arguments.get("include", list(_TYPES))
    if not isinstance(include, list) or not include or any(v not in _TYPES for v in include):
        raise ToolError("arguments", "include 须为非空的有效消息类型列表。")
    start, end = _timestamp(arguments.get("start")), _timestamp(arguments.get("end"), end=True)
    if start is not None and end is not None and start > end:
        raise ToolError("arguments", "start 晚于 end。")
    policy = arguments.get("freshness", "auto")
    if policy not in {"auto", "cache", "client"} or (policy == "client" and "source_dir" in arguments):
        raise ToolError("arguments", "freshness 应为 auto、cache 或 client；source_dir 与 client 不能并用。")
    fixed_source = policy == "cache" or "source_dir" in arguments
    title = arguments.get("chat", "").strip()
    if not title:
        raise ToolError("arguments", "chat 不能为空。")
    chat = None
    selected_account = arguments.get("account")
    cache_info = src = None
    cached = []
    cache_has_more = False
    table_found = False
    cache_error = None
    notice = "当前来源和筛选范围没有匹配消息。"
    with ExitStack() as context:
        try:
            src, cache_info = store.choose(candidates, choices, policy != "client")
            if src.account:
                selected_account = src.account.name
            reader = context.enter_context(store.Reader(src))
            resolved = reader.resolve_chat(title)
            chat, title = resolved["chat"], resolved["name"]
            if policy != "client":
                cached, table_found, cache_has_more = _database_messages(reader, src, chat, start, end, include, limit)
                if not table_found:
                    notice = "当前来源未收录该会话的消息表。"
                elif not cached and start is not None and cache_info["kind"] == "workbench_snapshot":
                    times = cache_info.get("snapshot_file_times")
                    if times and start > datetime.fromisoformat(times[-1]).timestamp():
                        notice = f"快照文件时间 {times[-1]} 早于查询起点，本次快照缺少该时段记录。"
        except ToolError as exc:
            if fixed_source or exc.code not in {"wechat_data", "wechat_chat_missing", "wechat_busy"}:
                raise
            cache_error = exc
        except (sqlite3.DatabaseError, OSError):
            if fixed_source:
                raise
            cache_error = ToolError("wechat_data", "本地数据库读取未完成。")
        root = _out_dir(native, arguments, src)
        image_dir = native.path(arguments["image_dir"]) if "image_dir" in arguments else None
        if image_dir is not None and not image_dir.is_dir():
            raise ToolError("path", "image_dir 应为已另存图片所在的目录。")
        fetch_images = not fixed_source and arguments.get("fetch_images", root is not None and "image" in include)
        image_stats = None
        media_account = src.account if src and "source_dir" not in arguments else None
        if any(item["category"] == "image" for item, _ in cached):
            import wechat_verified_images as verified
            image_stats = verified.bind_cached(native.data, media_account, chat, cached, image_dir=image_dir)
        fmt = arguments.get("format", "markdown")
        use_client = (policy == "client" or (not fixed_source and (cache_error is not None or
                      (cache_info["kind"] == "local_database" and not table_found) or
                      (cache_info["kind"] == "workbench_snapshot" and
                       (not cached or not _snapshot_covers(cache_info, end))))))
        if use_client:
            try:
                if len(choices) > 1:
                    raise ToolError("wechat_account", "本机有多个账号，无法从窗口标题核实当前登录账号。")
                if title.startswith("wxid_") or title.endswith("@chatroom"):
                    raise ToolError("wechat_client_chat", "客户端需要可核对的会话显示名。")
                preview_options = {"image_previews": True} if fetch_images and root is not None and "image" in include else {}
                live = wechat_live_reader.read_client_history(title, start=arguments.get("start"),
                            end=arguments.get("end"), limit=limit, include=include, **preview_options)
                live_rows = live["messages"]
                if not live_rows and not live["complete"]:
                    raise ToolError("wechat_client_range", "客户端尚未读到所选范围。")
            except ToolError as exc:
                if policy == "client" or cache_error is not None or not cached:
                    if cache_error is not None and policy == "auto":
                        raise ToolError(exc.code, f"{cache_error}；客户端回退：{exc}") from None
                    if policy == "auto" and not cached and cache_info:
                        raise ToolError(exc.code, f"{notice} 客户端读取失败：{exc}") from None
                    raise
                cache_info = {**cache_info, "newest_verified": False, "live_fallback_error": str(exc),
                              "coverage": cache_info["coverage"] + " 客户端回退未完成：" + str(exc)}
            else:
                info = {"kind": "wechat_client", **{k: live[k] for k in
                        ("method", "coverage", "complete", "newest_verified")}, "time_precision": "minute"}
                if "range_traversed" in live:
                    info["range_traversed"] = live["range_traversed"]
                live_entries = _window_entries(context, live_rows, root)
                result = _render_export(context, root, fmt, chat, title, info, live_entries,
                                        limit, "客户端所读范围内没有匹配消息。", live.get("has_more", False))
                images = sum(item["category"] == "image" for item, _ in live_entries)
                if images:
                    result["image_recovery"] = {"fetched": 0, "remaining": images,
                        "previews": sum(asset is not None for _, asset in live_entries),
                        "reason": "窗口消息只有分钟时间，缺少用于核验原图的消息标识和文件摘要。"}
                return {**result, "account": selected_account, "source": info}
        if fetch_images and image_stats and image_stats.get("remaining") and len(choices) == 1 and src.account:
            from wechat_verified_images import fetch_missing
            recovered = fetch_missing(native.data, src.account, chat, title, cached)
            image_stats.update(fetched=recovered["fetched"], remaining=recovered["remaining"], reason=recovered["reason"])
        elif fetch_images and image_stats and image_stats["remaining"] and not image_stats["reason"]:
            image_stats["reason"] = "无法从当前微信窗口确认这些消息所属的账号。"
        result = _render_export(context, root, fmt, chat, title, cache_info, cached, limit, notice, cache_has_more)
        if image_stats:
            result["image_recovery"] = image_stats
        return {**result, "account": selected_account, "source": cache_info}


def call(native, name, arguments):
    if native.mode != "full":
        raise ToolError("mode", "微信工具需要完全访问模式。")
    try:
        choices, candidates = store.sources(native, arguments)
        if name == "wechat_status":
            from wechat_history_navigation import desktop_context
            states = [src.describe() for src in candidates]
            return {"accounts": len(choices), "account_choices": choices, "sources": states,
                    "client_environment": desktop_context(),
                    "sessions_available": any(s["session_readable"] for s in states),
                    "export_available": any(s["session_readable"] and 0 < s["message_shards"] == s["readable_message_shards"] for s in states),
                    "client_fallback": "仅使用指定目录" if "source_dir" in arguments else "导出时按会话检查已登录微信窗口",
                    "note": "export_available 表示数据库可读。库缺失时仍可用 wechat_export 按完整会话名尝试客户端。多账号时窗口归属需能核实。"}
        if name not in ("wechat_sessions", "wechat_export"):
            raise ToolError("plugin_tool", "未知微信工具。")
        if name == "wechat_export":
            return _export(native, arguments, candidates, choices)
        src, info = store.choose(candidates, choices, False)
        with store.Reader(src) as reader:
            result = _list(reader, arguments)
            reader.verify()
        return {**result, "account": src.account.name if src.account else arguments.get("account"), "source": info}
    except (sqlite3.Error, OSError) as exc:
        raise ToolError("wechat_data", f"读取微信数据或保存导出失败（{type(exc).__name__}）：{exc}") from None
