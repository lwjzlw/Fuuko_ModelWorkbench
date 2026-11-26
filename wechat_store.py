"""Read WeChat's readable SQLite files and existing Workbench snapshots."""
from __future__ import annotations

from contextlib import ExitStack, closing
from dataclasses import dataclass
from datetime import datetime
import hashlib
import heapq
import os
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile

from native_tools import ToolError


def find_accounts():
    roots = [Path.home() / "Documents" / "xwechat_files"]
    config = Path(os.environ.get("APPDATA") or Path.home() / "AppData/Roaming") / "Tencent/xwechat/config"
    for ini in config.glob("*.ini"):
        try:
            if ini.stat().st_size <= 4096:
                value = ini.read_text(encoding="utf-8-sig").strip()
                if value and Path(value).is_absolute():
                    roots.append(Path(value))
        except (OSError, ValueError):
            continue
    accounts = set()
    for root in roots:
        if (root / "xwechat_files").is_dir():
            root = root / "xwechat_files"
        if root.is_dir():
            accounts.update(child.resolve() for child in root.iterdir() if (child / "db_storage").is_dir())
    return sorted(accounts)


def inside(base, path):
    return path.resolve().is_relative_to(base.resolve())


def sqlite_file(path):
    try:
        with path.open("rb") as src:
            return src.read(16) == b"SQLite format 3\0"
    except OSError:
        return False


@dataclass
class Source:
    root: Path
    kind: str
    account: Path | None
    flat: bool = False

    def files(self):
        session = self.root / ("session.plain.db" if self.flat else "session/session.db")
        contact = self.root / ("contact.plain.db" if self.flat else "contact/contact.db")
        msg_dir = self.root if self.flat else self.root / "message"
        suffix = ".plain.db" if self.flat else ".db"
        shards = sorted((p for p in msg_dir.glob("message_[0-9]*" + suffix)
                         if re.fullmatch(r"message_[0-9]+" + re.escape(suffix), p.name)),
                        key=lambda p: int(p.name.split("_")[1].split(".")[0])) if inside(self.root, msg_dir) else []
        return session, contact, shards

    def readable(self, path):
        return inside(self.root, path) and sqlite_file(path)

    def describe(self):
        session, contact, shards = self.files()
        readable = [path for path in shards if self.readable(path)]
        session_ok = self.readable(session)
        info = {"kind": self.kind, "session_readable": session_ok, "contacts_readable": self.readable(contact),
                "message_shards": len(shards), "readable_message_shards": len(readable)}
        if self.kind == "workbench_snapshot" or self.flat:
            snapshots = [p for p in [session, *readable] if self.readable(p)]
            times = [p.stat().st_mtime for p in snapshots]
            if times:
                info["snapshot_file_times"] = [datetime.fromtimestamp(t).isoformat(timespec="seconds")
                                               for t in (min(times), max(times))]
            info["coverage"] = "已有快照，文件时间仅供识别；更新的消息可能尚未收录。"
            if self.kind == "workbench_snapshot" and self.account:
                originals = Source(self.account / "db_storage", "local_database", self.account)
                _, _, actual_shards = originals.files()
                shard_names = {p.name.replace(".plain.db", ".db") for p in shards}
                original_names = {p.name for p in actual_shards}
                missing = len(original_names - shard_names)
                if missing:
                    info["missing_message_shards"] = missing
                    info["coverage"] += f"原库有 {missing} 个消息分库未出现在快照中。"
                all_present = bool(snapshots) and shard_names == original_names
                for snapshot in snapshots:
                    filename = snapshot.name.replace(".plain.db", ".db")
                    folder = "session" if filename == "session.db" else "message"
                    original = self.account / "db_storage" / folder / filename
                    all_present = all_present and inside(self.account, original) and original.is_file()
                    if any(inside(self.account, path) and path.is_file() and
                           path.stat().st_mtime_ns > snapshot.stat().st_mtime_ns
                           for path in (original, Path(str(original) + "-wal"))):
                        info["source_files_newer"] = True
                        info["coverage"] += "检测到原数据库或事务日志的修改时间晚于对应快照。"
                        break
                else:
                    if all_present:
                        info["source_files_newer"] = False
        elif self.kind == "provided":
            info["coverage"] = "用户指定的 SQLite 数据，以所提供的文件为准。"
        else:
            info["coverage"] = "本机可读数据库，以本次查询可见的数据为准。"
        return info


def sources(native, arguments):
    selected = arguments.get("account")
    supplied = arguments.get("source_dir")
    if selected is not None and (not selected.strip() or supplied is not None):
        raise ToolError("arguments", "account 用于选择本机账号；指定 source_dir 时请省略 account。")
    if supplied is not None:
        root = native.path(supplied)
        if not root.is_dir():
            raise ToolError("wechat_data", "source_dir 应为包含可读微信库的目录。")
        account = None
        if (root / "db_storage").is_dir():
            if not inside(root, root / "db_storage"):
                raise ToolError("wechat_data", "db_storage 超出所选账号目录。")
            account, root = root, native.path(str(root / "db_storage"))
        elif root.name == "db_storage":
            account = root.parent
        flat = (root / "session.plain.db").is_file()
        return [], [Source(root, "provided", account, flat)]

    accounts = find_accounts()
    cache = native.data / "wechat-cache"
    cache_dirs = {}
    if inside(native.data, cache) and cache.is_dir():
        cache_dirs = {p.name: p for p in cache.iterdir()
                      if p.is_dir() and inside(cache, p) and inside(p, p / "session.plain.db")
                      and (p / "session.plain.db").is_file()}
    groups = {a.name: a for a in accounts}
    for name in cache_dirs:
        if not any(a.name[:40] == name for a in accounts):
            groups[name] = None
    choices = sorted(groups)
    if selected is None and len(choices) != 1:
        return choices, []
    name = selected if selected is not None else choices[0]
    if name not in groups:
        raise ToolError("wechat_account", "未找到指定账号，请用 wechat_status 查看可选账号。")
    account = groups[name]
    result = []
    if account is not None and inside(account, account / "db_storage"):
        result.append(Source(account / "db_storage", "local_database", account))
    # Old versions truncated the directory name at 40 characters.
    short = name[:40]
    if short in cache_dirs and sum(a.name[:40] == short for a in accounts) <= 1:
        result.append(Source(cache_dirs[short], "workbench_snapshot", account, True))
    return choices, result


def choose(candidates, choices, need_messages):
    for src in candidates:
        info = src.describe()
        if info["session_readable"] and (not need_messages or
                0 < info["message_shards"] == info["readable_message_shards"]):
            return src, info
    if not candidates and len(choices) > 1:
        raise ToolError("wechat_account", "本机有多个账号，请从 wechat_status 选择 account。")
    raise ToolError("wechat_data", "缺少可直读的会话库或完整消息分库。可用 source_dir 指向可读 SQLite 副本；媒体缓存可保存图片，但不能补出缺失的文字记录。")


def fingerprint(path):
    result = []
    for suffix in ("", "-wal", "-journal"):
        try:
            stat = Path(str(path) + suffix).stat()
            result.append((stat.st_ino, stat.st_size, stat.st_mtime_ns))
        except FileNotFoundError:
            result.append(None)
    return tuple(result)


class Reader(ExitStack):
    """Owns read connections and verifies that a query used a stable source."""

    def __init__(self, source):
        super().__init__()
        self.source = source
        self.connections = {}
        self.versions = {}
        self.names = None

    def db(self, path):
        if path in self.connections:
            return self.connections[path]
        if not self.source.readable(path):
            raise ToolError("wechat_data", "所选数据库不可读。")
        if any(not inside(self.source.root, Path(str(path) + s)) for s in ("-wal", "-journal")):
            raise ToolError("wechat_data", "数据库日志路径超出了数据目录。")
        version = fingerprint(path)
        if version[2] and version[2][1]:
            raise ToolError("wechat_busy", "数据库有未处理的事务日志，请稍后重试或提供一致的副本。")
        if version[1] and version[1][1]:
            # Let SQLite apply committed WAL frames in a private copy. Opening a
            # writable WAL directory in mode=ro can still create shared memory.
            folder = Path(self.enter_context(tempfile.TemporaryDirectory(prefix="mw-wechat-")))
            copy = folder / "snapshot.db"
            shutil.copyfile(path, copy)
            shutil.copyfile(str(path) + "-wal", str(copy) + "-wal")
            uri = copy.as_uri() + "?mode=ro"
        else:
            uri = path.resolve().as_uri() + "?mode=ro&immutable=1"
        self.versions[path] = version
        con = self.enter_context(closing(sqlite3.connect(uri, uri=True)))
        con.execute("pragma trusted_schema=off")
        con.execute("pragma query_only=on")
        self.connections[path] = con
        return con

    def verify(self):
        if any(fingerprint(p) != version for p, version in self.versions.items()):
            raise ToolError("wechat_busy", "读取期间数据库发生更新，请重试。")

    def contacts(self):
        if self.names is None:
            _, contact, _ = self.source.files()
            self.names = {}
            if self.source.readable(contact):
                con = self.db(contact)
                columns = {row[1] for row in con.execute("pragma table_info(contact)")}
                for user, remark, nick in (con.execute("select username, remark, nick_name from contact")
                                           if {"username", "remark", "nick_name"} <= columns else ()):
                    self.names[user] = remark or nick or user
        return self.names

    def sessions(self):
        session, _, _ = self.source.files()
        con = self.db(session)
        names = self.contacts()
        # Some exports store a Name2Id row number; current Windows builds use text.
        ids = {}
        if con.execute("select 1 from sqlite_master where type='table' and name='Name2Id'").fetchone():
            ids = dict(con.execute("select rowid, user_name from Name2Id"))
        sql = ("select username, summary, last_timestamp, type, unread_count from SessionTable "
               "order by sort_timestamp desc, username")
        for value, summary, stamp, kind, unread in con.execute(sql):
            user = ids.get(value) if isinstance(value, int) else value
            if not isinstance(user, str) or not user or user.startswith("@placeholder") or user == "brandsessionholder":
                continue
            yield {"chat": user, "name": names.get(user) or user, "summary": summary,
                   "timestamp": stamp, "type": kind, "unread": unread}

    def resolve_chat(self, query):
        query = query.strip().casefold()
        if not query:
            raise ToolError("arguments", "chat 不能为空。")
        matches = []
        for row in self.sessions():
            if query == row["chat"].casefold():
                return row
            if query in row["name"].casefold() or query in row["chat"].casefold():
                matches.append(row)
        exact = [row for row in matches if query == row["name"].casefold()]
        matches = exact or matches
        if len(matches) == 1:
            return matches[0]
        if matches:
            raise ToolError("wechat_chat", "名称匹配多个会话，请用 wechat_sessions 查找准确的 chat ID。")
        raise ToolError("wechat_chat_missing", "所选来源没有这个会话，请用 wechat_sessions 查找。")

    def messages(self, user, start, end, *, newest_first=False):
        _, _, shards = self.source.files()
        table = "Msg_" + hashlib.md5(user.encode()).hexdigest()
        sql = (f'select create_time, local_id, server_id, local_type, real_sender_id, message_content, {{packed}} '
               f'from "{table}" where 1=1')
        params = []
        if start is not None:
            sql += " and create_time >= ?"
            params.append(start)
        if end is not None:
            sql += " and create_time <= ?"
            params.append(end)
        streams, dbs = [], []
        names = self.contacts()
        direction = "desc" if newest_first else "asc"
        sql += f" order by create_time {direction}, local_id {direction}"
        def stream(con, senders, packed_column):
            from wechat_media_cache import image_file_id
            for stamp, lid, sid, kind, sender, body, packed in con.execute(sql.format(packed=packed_column), params):
                uid = senders.get(sender, sender if isinstance(sender, str) else "")
                row = {"time": stamp, "local_id": lid, "server_id": sid, "type": kind & 0xffffffff,
                       "subtype": kind >> 32, "sender": uid, "sender_display": names.get(uid) or uid,
                       "content": body}
                if row["type"] == 3 and packed:
                    row["image_file_id"] = image_file_id(packed)
                yield row
        for path in shards:
            con = self.db(path)
            if con.execute("select 1 from sqlite_master where type='table' and name=?", (table,)).fetchone():
                dbs.append(con)
                columns = {record[1] for record in con.execute(f'pragma table_info("{table}")')}
                packed_column = "case when (local_type & 4294967295)=3 then packed_info_data end" if "packed_info_data" in columns else "NULL"
                streams.append(stream(con, dict(con.execute("select rowid, user_name from Name2Id")), packed_column))
        rows = heapq.merge(*streams, key=lambda row: (row["time"], row["local_id"]), reverse=newest_first)
        def quote(sid):
            if sid and len(sid) <= 19 and sid.isascii() and sid.isdecimal() and 0 < int(sid) <= 2**63 - 1:
                for con in dbs:
                    ref = con.execute(f'select message_content from "{table}" where server_id=? limit 1',
                                      (int(sid),)).fetchone()
                    if ref:
                        return ref[0]
            return None
        return rows, quote, bool(dbs)
