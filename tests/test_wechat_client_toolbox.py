"""Exercise cache/client routing via the model-facing tool. All messages and desktop replies are fixtures."""
import hashlib
import json
import os
from contextlib import closing
from datetime import datetime
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from native_tools import NativeTools, ToolError
import local_settings
import wechat_store


class WeChatClientToolboxTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        self.data, self.project = base / "data", base / "project"
        self.project.mkdir()
        self.account = base / "fixture-account"
        patcher = patch.object(wechat_store, "find_accounts", return_value=[self.account])
        patcher.start()
        self.addCleanup(patcher.stop)
        services = patch.object(local_settings, "tool_services_dir", return_value=base / "services")
        services.start()
        self.addCleanup(services.stop)
        self.native = NativeTools({"workspace": str(self.project), "data_dir": str(self.data),
                                   "mode": "full", "project_id": "fixture", "run_id": "fixture",
                                   "provider": "fixture", "model": "fixture"})
        self.addCleanup(self.native.close)
        self.snapshot = self.data / "wechat-cache" / self.account.name
        self.snapshot.mkdir(parents=True)
        self.chat, self.title = "fixture-user", "Fixture Contact"
        db = self.snapshot / "session.plain.db"
        stamp = int(datetime(2026, 11, 20, 9, 15, 42).timestamp())
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("create table SessionTable(username, summary, last_timestamp, sort_timestamp, type, unread_count)")
            conn.execute("insert into SessionTable values (?, '', ?, ?, 1, 0)", (self.chat, stamp, stamp))
            conn.commit()
        with closing(sqlite3.connect(self.snapshot / "contact.plain.db")) as conn:
            conn.execute("create table contact(username, remark, nick_name)")
            conn.execute("insert into contact values (?, ?, '')", (self.chat, self.title))
            conn.commit()
        table = "Msg_" + hashlib.md5(self.chat.encode()).hexdigest()
        with closing(sqlite3.connect(self.snapshot / "message_0.plain.db")) as conn:
            conn.execute("create table Name2Id(user_name)")
            conn.execute("insert into Name2Id values (?)", (self.chat,))
            conn.execute(f"create table {table}(create_time, local_id, server_id, local_type, real_sender_id, message_content)")
            conn.execute(f"insert into {table} values (?, 1, 12, 1, 1, 'cache-only fixture')", (stamp,))
            conn.commit()
        for path in self.snapshot.iterdir():
            snap = datetime(2026, 11, 21, 2).timestamp()
            os.utime(path, (snap, snap))
            name = path.name.replace(".plain.db", ".db")
            folder = "message" if name.startswith("message_") else path.name.split(".")[0]
            original = self.account / "db_storage" / folder / name
            original.parent.mkdir(parents=True, exist_ok=True)
            original.write_bytes(b"not a readable SQLite fixture")
            newer = datetime(2026, 11, 22, 12).timestamp()
            os.utime(original, (newer, newer))

    def export(self, **options):
        envelope = {"tool": "wechat_export", "arguments": {"chat": self.title, **options}}
        result = self.native.call("toolbox_call", envelope)
        self.assertEqual((result["pack"], result["tool"]), ("wechat", "wechat_export"))
        return result["result"]

    def test_covered_date_explicit_cache_and_supplied_copy_do_not_open_client(self):
        supplied = self.project / "provided"
        shutil.copytree(self.snapshot, supplied)
        with patch("wechat_live_reader.read_client_history", side_effect=AssertionError("unexpected desktop call")):
            covered = self.export(start="2026-11-20", end="2026-11-20")
            self.assertEqual(covered["count"], 1)
            self.assertEqual(covered["source"]["kind"], "workbench_snapshot")
            self.assertIn("cache-only fixture", covered["markdown"])
            cached = self.export(freshness="cache", end="2026-11-22")
            self.assertEqual(cached["source"]["kind"], "workbench_snapshot")
            later = self.export(freshness="cache", start="2026-11-22")
            self.assertEqual(later["count"], 0)
            self.assertIn("早于查询起点", later["notice"])
            explicit = self.export(source_dir=str(supplied), end="2026-11-22")
            self.assertEqual(explicit["source"]["kind"], "provided")

    @staticmethod
    def client_reply():
        row = {"time": "2026-11-22 09:15", "sender_display": "Client Sender",
               "category": "text", "text": "same-minute <fixture>\nsecond line"}
        return {"messages": [row.copy(), row.copy()], "complete": False, "newest_verified": False,
                "method": "synthetic-client-page", "coverage": "只覆盖当前页"}

    def test_forced_and_auto_client_serialize_minutes_and_true_duplicates(self):
        for fmt in ("markdown", "html", "json"):
            with self.subTest(fmt=fmt), patch("wechat_live_reader.read_client_history",
                                              return_value=self.client_reply()) as read:
                result = self.export(start="2026-11-22", end="2026-11-22", format=fmt,
                                     out_dir="output", **({"freshness": "client"} if fmt == "html" else {}))
                read.assert_called_once()
                self.assertEqual(read.call_args.args[0], self.title)
                self.assertEqual(read.call_args.kwargs["start"], "2026-11-22")
                self.assertEqual(read.call_args.kwargs["end"], "2026-11-22")
                self.assertEqual(result["count"], 2)
                self.assertEqual((result["from"], result["to"]), ("2026-11-22 09:15", "2026-11-22 09:15"))
                self.assertNotIn("09:15:00", result["markdown"])
                source = result["source"]
                self.assertEqual((source["kind"], source["method"]), ("wechat_client", "synthetic-client-page"))
                self.assertFalse(source["complete"])
                self.assertFalse(source["newest_verified"])
                path = Path(result["saved"][0])
                self.assertTrue(path.resolve().is_relative_to(self.project / "output"))
                rendered = path.read_text(encoding="utf-8")
                if fmt == "json":
                    items = json.loads(rendered)
                    self.assertEqual([row["text"] for row in items], [self.client_reply()["messages"][0]["text"]] * 2)
                elif fmt == "html":
                    self.assertEqual(rendered.count("same-minute &lt;fixture&gt;"), 2)
                else:
                    self.assertEqual(rendered.count("same-minute <fixture>"), 2)
                self.assertNotIn("09:15:00", rendered)

    def test_missing_conversation_empty_range_and_missing_snapshot_use_client(self):
        for options in ({"chat": "Other Fixture", "start": "2026-11-20", "end": "2026-11-20"},
                        {"start": "2026-11-19", "end": "2026-11-19"}):
            page = self.client_reply()
            for message in page["messages"]:
                message["time"] = options["start"] + " 09:15"
            with self.subTest(options=options), patch("wechat_live_reader.read_client_history",
                                                       return_value=page) as read:
                result = self.export(**options)
                read.assert_called_once()
                self.assertEqual(result["source"]["kind"], "wechat_client")
        # The only remaining source is a synthetic unreadable database.
        self.snapshot.rename(self.project / "archived-snapshot")
        with patch("wechat_live_reader.read_client_history", return_value=self.client_reply()) as read:
            self.assertEqual(self.export()["source"]["kind"], "wechat_client")
            read.assert_called_once()

    def test_failed_client_marks_real_snapshot_stale_and_never_claims_freshness(self):
        unavailable = ToolError("wechat_history_not_open", "指定窗口未打开。")
        with patch("wechat_live_reader.read_client_history", side_effect=unavailable):
            result = self.export(start="2026-11-20", end="2026-11-22")
            self.assertEqual(result["count"], 1)
            self.assertEqual(result["source"]["kind"], "workbench_snapshot")
            self.assertTrue(result["source"]["live_fallback_error"])
            self.assertFalse(result["source"]["newest_verified"])
            self.assertIn("cache-only fixture", result["markdown"])
            with self.assertRaises(ToolError):
                self.export(freshness="client")
            self.snapshot.rename(self.project / "archived-snapshot")
            with self.assertRaises(ToolError):
                self.export()

    def test_nonempty_stale_snapshot_gets_newer_text_and_missing_shard_invalidates_closed_range(self):
        with patch("wechat_live_reader.read_client_history", return_value=self.client_reply()) as read:
            cached = self.export(freshness="cache")
            current = self.export()
            self.assertEqual(current["source"]["kind"], "wechat_client")
            self.assertGreater(current["to"], cached["to"])
            self.assertIn("same-minute <fixture>", current["markdown"])
            read.assert_called_once()
            missing = self.account / "db_storage" / "message" / "message_1.db"
            missing.write_bytes(b"new synthetic shard")
            reply = self.client_reply()
            for row in reply["messages"]:
                row["time"] = "2026-11-20 11:20"
            read.return_value = reply
            bounded = self.export(start="2026-11-20", end="2026-11-20")
            self.assertEqual(bounded["source"]["kind"], "wechat_client")
            self.assertEqual(read.call_count, 2)
