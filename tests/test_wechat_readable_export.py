import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import patch

import plugin_wechat as plugin
import wechat_store as store
from native_tools import ToolError


class WeChatExportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.account = self.base / "demo-account"
        self.db = self.account / "db_storage"
        self.session = self.db / "session/session.db"
        self.session.parent.mkdir(parents=True)
        self.messages = self.db / "message"
        self.messages.mkdir()
        self.chat = "room@chatroom"
        self.table = "Msg_" + hashlib.md5(self.chat.encode()).hexdigest()
        self.ts = 1_799_900_000
        with closing(sqlite3.connect(self.session)) as con:
            con.execute("create table SessionTable(username, summary, last_timestamp, sort_timestamp, type, unread_count)")
            con.execute("insert into SessionTable values(?, 'summary', ?, ?, 1, 2)", (self.chat, self.ts, self.ts))
            con.commit()
        def resolve(path, *, write=False):
            if write and self.native.mode != "full":
                raise ToolError("mode", "read only")
            return (self.base / path).resolve()
        self.native = SimpleNamespace(mode="full", data=self.base / "mw", path=resolve, require_visible_write_rules=lambda p: None)
        self.discover = patch.object(store, "find_accounts", return_value=[self.account]).start()
        self.addCleanup(patch.stopall)

    def shard(self, n, rows):
        path = self.messages / f"message_{n}.db"
        with closing(sqlite3.connect(path)) as con:
            con.execute("create table Name2Id(user_name)")
            con.execute("insert into Name2Id values('sender')")
            con.execute(f"create table {self.table}(local_id,server_id,local_type,real_sender_id,create_time,message_content)")
            con.executemany(f"insert into {self.table} values(?,?,?,1,?,?)", rows)
            con.commit()
        return path

    def export(self, **args):
        return plugin.call(self.native, "wechat_export", {"chat": self.chat, **args})

    def test_snapshot_when_source_encrypted_and_without_wechat(self):
        shard = self.shard(0, [(1, 11, 1, self.ts, "readable text")])
        snapshot = self.native.data / "wechat-cache" / self.account.name
        snapshot.mkdir(parents=True)
        for path in (self.session, shard):
            (snapshot / (path.stem + ".plain.db")).write_bytes(path.read_bytes())
            path.write_bytes(b"unreadable source")
        status = plugin.call(self.native, "wechat_status", {"refresh": True})
        self.assertFalse(status["sources"][0]["session_readable"])
        self.assertTrue(status["export_available"])
        self.discover.return_value = []
        result = self.export()
        self.assertEqual(result["source"]["kind"], "workbench_snapshot")
        self.assertIn("readable text", result["markdown"])
        self.assertIn("快照", result["markdown"])
        self.assertIn("snapshot_file_times", result["source"])

    def test_shards_filter_limit_quotes_and_json_agree(self):
        quote = '<msg><appmsg><type>57</type><title>reply</title><refermsg><svrid>110</svrid></refermsg></appmsg></msg>'
        self.shard(0, [(1, 110, 1, self.ts, "source text"), (2, 120, 3, self.ts+2, b"<msg/>")])
        self.shard(1, [(3, 130, (57 << 32) + 49, self.ts+1, quote.encode()),
                       (4, 140, 1, self.ts+3, "last")])
        result = self.export(include=["quote"], limit=1, out_dir="export", format="json")
        self.assertEqual((result["count"], result["has_more"]), (1, False))
        self.assertIn("source text", result["markdown"])
        output = Path(result["saved"][0])
        rows = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual([(r["server_id"], r["category"]) for r in rows], [(130, "quote")])
        self.assertNotIn("<appmsg>", rows[0]["text"])
        limited = self.export(limit=2)
        self.assertTrue(limited["has_more"])
        self.assertIn("last", limited["markdown"])
        self.assertNotIn("reply", limited["markdown"])
        bounded = self.export(start=plugin._time(self.ts), limit=2)
        self.assertTrue(bounded["has_more"])
        self.assertIn("reply", bounded["markdown"])
        self.assertNotIn("last", bounded["markdown"])
        other = Path(self.export(include=["text"], out_dir="export", format="html")["saved"][0])
        self.assertTrue(output.is_file())
        self.assertNotEqual(other.parent, output.parent)
        self.assertIn("source text", other.read_text(encoding="utf-8"))

    def test_wal_is_included_and_sources_are_untouched(self):
        path = self.shard(0, [])
        with closing(sqlite3.connect(path)) as writer:
            writer.execute("pragma journal_mode=wal")
            writer.execute("pragma wal_autocheckpoint=0")
            writer.execute(f"insert into {self.table} values(1,1,1,1,?,'WAL text')", (self.ts,))
            writer.commit()
            def identity():
                return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in path.parent.iterdir()}
            before = identity()
            self.assertIn("WAL text", self.export()["markdown"])
            self.assertEqual(identity(), before)
            writer.execute(f"insert into {self.table} values(2,2,1,1,?,'WAL update')", (self.ts+1,))
            writer.commit()
            self.assertIn("WAL update", self.export()["markdown"])

    def test_ambiguous_name_source_selection_and_missing_shard(self):
        self.shard(0, [])
        with closing(sqlite3.connect(self.session)) as con:
            con.execute("insert into SessionTable values('other-room', '', 0, 0, 0, 0)")
            con.commit()
        with self.assertRaisesRegex(ToolError, "多个会话"):
            self.export(chat="room")
        self.discover.return_value += [self.base / "another"]
        with self.assertRaisesRegex(ToolError, "多个账号"):
            self.export()
        self.assertIn("没有匹配消息", self.export(account=self.account.name)["notice"])
        (self.messages / "message_1.db").write_bytes(b"unreadable shard")
        with self.assertRaisesRegex(ToolError, "完整消息分库"):
            self.export(account=self.account.name)
        sessions = plugin.call(self.native, "wechat_sessions", {"source_dir": str(self.db)})
        self.assertEqual(sessions["count"], 2)

    def test_cache_thumbnail_is_portable_and_scope_is_enforced(self):
        self.shard(0, [(1, 1, 3, self.ts, "<msg/>")])
        month = plugin.datetime.fromtimestamp(self.ts).strftime("%Y-%m")
        thumbnail = self.account / "cache" / month / "Message" / self.table[4:] / "Thumb" / f"1_{self.ts}_thumb.jpg"
        thumbnail.parent.mkdir(parents=True)
        thumbnail.write_bytes(b"\x89PNG\r\n\x1a\nfixture")
        result = self.export(source_dir=str(self.account), out_dir="output", format="json")
        path = Path(result["saved"][0])
        media = json.loads(path.read_text(encoding="utf-8"))[0]["media"]
        self.assertEqual(media["kind"], "thumbnail")
        saved = path.parent / media["path"]
        self.assertEqual((saved.suffix, saved.read_bytes()), (".png", thumbnail.read_bytes()))
        html = Path(self.export(out_dir="output", format="html")["saved"][0]).read_text(encoding="utf-8")
        self.assertIn('src="media/', html)
        self.assertIn("![缓存图](media/", result["markdown"])
        with self.assertRaisesRegex(ToolError, "目录之外"):
            self.export(out_dir=str(self.account / "output"))
        self.native.mode = "read"
        with self.assertRaises(ToolError):
            self.export(out_dir="read-output")
        self.assertFalse((self.base / "read-output").exists())

    def test_card_preview_does_not_count_as_chat_image(self):
        xml = "<msg><appmsg><type>51</type><title>card</title></appmsg></msg>"
        self.shard(0, [(9, 12, (51 << 32) + 49, self.ts, xml)])
        month = plugin.datetime.fromtimestamp(self.ts).strftime("%Y-%m")
        path = self.account / "cache" / month / "Message" / self.table[4:] / "Thumb" / f"9_{self.ts}_thumb.jpg"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"\xff\xd8\xfffixture")
        result = self.export(include=["other"])
        self.assertEqual(result["media_counts"], {"thumbnail": 1})
        self.assertIn("卡片预览图", result["markdown"])
        self.assertEqual(self.export(include=["image"])["count"], 0)

    def test_attachment_copy_and_overlapping_shard_ids(self):
        xml = ("<msg><appmsg><title>file.txt</title><type>6</type><appattach><totallen>5</totallen>"
               "</appattach></appmsg></msg>")
        record = (1, 110, (6 << 32) + 49, self.ts, xml)
        self.shard(0, [record, (2, 0, 1, self.ts+1, "local A")])
        self.shard(1, [record, (3, 0, 1, self.ts+1, "local B")])
        month = plugin.datetime.fromtimestamp(self.ts).strftime("%Y-%m")
        cached = self.account / "msg" / "file" / month / "file.txt"
        cached.parent.mkdir(parents=True)
        cached.write_bytes(b"hello")
        result = self.export(out_dir="exports", format="json")
        path = Path(result["saved"][0])
        self.assertEqual(result["count"], 3)
        first = json.loads(path.read_text(encoding="utf-8"))[0]
        self.assertEqual(first["media"]["kind"], "file")
        self.assertEqual((path.parent / first["media"]["path"]).read_bytes(), b"hello")

    def test_compressed_messages_date_filter_and_copy_failure(self):
        try:
            from compression import zstd
        except ImportError:
            self.skipTest("fixture needs Python stdlib zstd")
        self.shard(0, [(1, 11, 1, self.ts, zstd.compress("压缩文本".encode()))])
        self.assertIn("压缩文本", self.export()["markdown"])
        self.assertEqual(self.export(start="2099-01-01")["count"], 0)
        with self.assertRaises(ToolError):
            self.export(start="today")
        with patch.object(plugin, "_save", side_effect=OSError("test write failure")), self.assertRaises(ToolError):
            self.export(out_dir="output")
        self.assertEqual(list((self.base / "output").iterdir()), [])
