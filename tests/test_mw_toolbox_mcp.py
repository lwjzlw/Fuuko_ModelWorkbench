import base64
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import mw_paths  # noqa: E402,F401
import mw_toolbox
import mw_toolbox_mcp as mcp


class ToolboxMcpTests(unittest.TestCase):
    def setUp(self):
        # Hermetic when the suite itself runs inside an MW CLI task (bound tool context).
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for name in (mw_toolbox.ENV, 'MW_SESSION_BRIDGE_URL', 'MW_SESSION_BRIDGE_TOKEN'):
            os.environ.pop(name, None)
        self.temp = tempfile.TemporaryDirectory(prefix="mw-toolbox-mcp-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.ws_a = self.root / "ws-a"
        self.ws_b = self.root / "ws-b"
        self.ws_a.mkdir()
        self.ws_b.mkdir()
        self.data = self.root / "data"
        self.data.mkdir()
        self.server = mcp.Server(data_dir=self.data, workspace=str(self.ws_a), fresh=False)

    def send(self, method, params=None, *, server=None):
        target = server or self.server
        return target.handle({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})

    def init(self, server=None):
        return self.send("initialize", {"protocolVersion": mcp.PROTOCOL}, server=server)

    def test_initialize_ping_and_tools_list_schemas(self):
        uninit = self.send("tools/list")
        self.assertEqual(uninit["error"]["code"], -32602)
        ping = self.send("ping")
        self.assertEqual(ping["result"], {})

        init_reply = self.init()["result"]
        self.assertEqual(init_reply["protocolVersion"], mcp.PROTOCOL)
        self.assertEqual(init_reply["serverInfo"]["name"], "model-workbench-toolbox")

        listed = self.send("tools/list")["result"]["tools"]
        names = [tool["name"] for tool in listed]
        self.assertEqual(
            names,
            ["toolbox_list", "toolbox_search", "toolbox_describe", "toolbox_doctor", "toolbox_call"],
        )
        search_tool = next(t for t in listed if t["name"] == "toolbox_search")
        self.assertEqual(search_tool["inputSchema"]["required"], ["query"])
        call_tool = next(t for t in listed if t["name"] == "toolbox_call")
        self.assertEqual(call_tool["inputSchema"]["required"], ["tool"])

    def test_discovery_describe_and_call_with_per_call_workspace(self):
        (self.ws_a / "a.csv").write_text("col\nalpha_row\n", encoding="utf-8")
        (self.ws_b / "b.csv").write_text("col\nbeta_row\n", encoding="utf-8")
        server = mcp.Server(data_dir=self.data, fresh=False)
        self.init(server)

        packs = json.loads(
            self.send("tools/call", {"name": "toolbox_list", "arguments": {"workspace": str(self.ws_a)}}, server=server)[
                "result"
            ]["content"][0]["text"]
        )
        self.assertIn("spreadsheet", [p["id"] for p in packs["packs"]])
        self.assertIn("toolbox_describe", packs["note"])

        searched = json.loads(
            self.send(
                "tools/call",
                {"name": "toolbox_search", "arguments": {"query": "表格", "workspace": str(self.ws_a)}},
                server=server,
            )["result"]["content"][0]["text"]
        )
        self.assertIn("table_read", [m["tool"] for m in searched["matches"]])

        described = json.loads(
            self.send(
                "tools/call",
                {"name": "toolbox_describe", "arguments": {"tool": "table_read", "workspace": str(self.ws_a)}},
                server=server,
            )["result"]["content"][0]["text"]
        )
        self.assertEqual(described["call"]["tool"], "toolbox_call")
        self.assertIn("path", described["parameters"]["properties"])

        pack_desc = json.loads(
            self.send(
                "tools/call",
                {"name": "toolbox_describe", "arguments": {"pack": "spreadsheet", "workspace": str(self.ws_a)}},
                server=server,
            )["result"]["content"][0]["text"]
        )
        self.assertIn("table_read", [t["name"] for t in pack_desc["tools"]])

        doctor = json.loads(
            self.send(
                "tools/call",
                {"name": "toolbox_doctor", "arguments": {"pack": "spreadsheet", "workspace": str(self.ws_a)}},
                server=server,
            )["result"]["content"][0]["text"]
        )
        self.assertTrue(doctor["packs"][0]["available"])

        res_a = json.loads(
            self.send(
                "tools/call",
                {
                    "name": "toolbox_call",
                    "arguments": {"tool": "table_read", "arguments": {"path": "a.csv"}, "workspace": str(self.ws_a)},
                },
                server=server,
            )["result"]["content"][0]["text"]
        )
        res_b = json.loads(
            self.send(
                "tools/call",
                {
                    "name": "toolbox_call",
                    "arguments": {"tool": "table_read", "arguments": {"path": "b.csv"}, "workspace": str(self.ws_b)},
                },
                server=server,
            )["result"]["content"][0]["text"]
        )
        self.assertIn("alpha_row", json.dumps(res_a, ensure_ascii=False))
        self.assertIn("beta_row", json.dumps(res_b, ensure_ascii=False))

    def test_mode_ceiling_and_bound_mw_context_cannot_be_bypassed(self):
        read_server = mcp.Server(data_dir=self.data, workspace=str(self.ws_a), mode="read", fresh=False)
        self.init(read_server)
        self.init(self.server)
        for tool_name, args in (
            ("toolbox_list", {"mode": "full"}),
            ("toolbox_call", {"tool": "web_read", "arguments": {"url": "https://example.com"}, "mode": "full"}),
        ):
            denied = self.send("tools/call", {"name": tool_name, "arguments": args}, server=read_server)["result"]
            self.assertTrue(denied["isError"])
            self.assertEqual(json.loads(denied["content"][0]["text"])["code"], "mode")

        bound_ctx = mw_toolbox.context_value(
            {"workspace": str(self.ws_a), "data_dir": str(self.data), "mode": "full"},
            {"full_mode": "plan"},
        )
        with patch.dict(os.environ, {mw_toolbox.ENV: bound_ctx}):
            wrong_ws = self.send(
                "tools/call",
                {"name": "toolbox_list", "arguments": {"workspace": str(self.ws_b)}},
                server=read_server,
            )["result"]
            self.assertTrue(wrong_ws["isError"])
            self.assertIn("绑定", wrong_ws["content"][0]["text"])

            escalated = self.send(
                "tools/call",
                {"name": "toolbox_list", "arguments": {"mode": "full"}},
                server=self.server,
            )["result"]
            self.assertTrue(escalated["isError"])

    def test_dynamic_hot_reload_without_restarting_mcp_server(self):
        env = dict(os.environ, MW_DATA_DIR=str(self.data), PYTHONDONTWRITEBYTECODE="1")
        env.pop(mw_toolbox.ENV, None)
        proc = subprocess.Popen(
            [sys.executable, "-X", "utf8", "-B", str(Path(mcp.__file__)), "--workspace", str(self.ws_a)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )
        try:
            def rpc(req_id, method, params=None):
                line = json.dumps({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}}, ensure_ascii=False)
                proc.stdin.write((line + "\n").encode("utf-8"))
                proc.stdin.flush()
                raw = proc.stdout.readline()
                if not raw:
                    self.fail(proc.stderr.read().decode("utf-8", "replace"))
                return json.loads(raw.decode("utf-8"))

            self.assertEqual(rpc(1, "initialize", {"protocolVersion": mcp.PROTOCOL})["result"]["protocolVersion"], mcp.PROTOCOL)

            skill_dir = self.ws_a / ".agents" / "skills" / "hot-added"
            skill_dir.mkdir(parents=True)
            (skill_dir / "SKILL.md").write_text(
                "---\nname: hot-added\ndescription: HotReloadMarkerXYZ\n---\nHot reloaded body.",
                encoding="utf-8",
            )
            search_res = json.loads(
                rpc(2, "tools/call", {"name": "toolbox_search", "arguments": {"query": "HotReloadMarkerXYZ"}})[
                    "result"
                ]["content"][0]["text"]
            )
            self.assertTrue(search_res.get("skills"))
            self.assertEqual(search_res["skills"][0]["read"]["tool"], "toolbox_call")

            (self.data / "plugins.json").write_text(
                json.dumps({"version": 1, "enabled": {"spreadsheet": False}}),
                encoding="utf-8",
            )
            doc_res = json.loads(
                rpc(3, "tools/call", {"name": "toolbox_doctor", "arguments": {"pack": "spreadsheet"}})[
                    "result"
                ]["content"][0]["text"]
            )
            self.assertFalse(doc_res["packs"][0]["enabled"])

            denied = rpc(
                4,
                "tools/call",
                {"name": "toolbox_call", "arguments": {"tool": "table_read", "arguments": {"path": "x.csv"}}},
            )["result"]
            self.assertTrue(denied["isError"])
            self.assertEqual(json.loads(denied["content"][0]["text"])["code"], "toolbox_unknown")

            proc.stdin.close()
            rc = proc.wait(timeout=15)
            stderr_text = proc.stderr.read().decode("utf-8", "replace")
            self.assertEqual(rc, 0, stderr_text)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream is not None and not stream.closed:
                    stream.close()

    def test_unsaved_image_returned_as_mcp_image_block_and_stripped_from_text(self):
        png = bytes.fromhex(
            "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
            "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082"
        )
        (self.ws_a / "dot.png").write_bytes(png)
        self.init()
        res = self.send(
            "tools/call",
            {"name": "toolbox_call", "arguments": {"tool": "view_image", "arguments": {"path": "dot.png"}}},
        )["result"]
        self.assertFalse(res["isError"])
        self.assertEqual(len(res["content"]), 2)
        text_block, image_block = res["content"]
        self.assertEqual(text_block["type"], "text")
        payload = json.loads(text_block["text"])
        self.assertNotIn("images", payload)
        self.assertEqual(len(payload["images_attached"]), 1)
        self.assertEqual(image_block["type"], "image")
        self.assertEqual(image_block["mimeType"], "image/png")
        self.assertEqual(base64.b64decode(image_block["data"], validate=True), png)

    def test_seen_rules_validation_and_forwarding(self):
        self.init()
        score = json.loads(
            self.send("tools/call", {"name": "toolbox_call", "arguments": {"tool": "music_score_example"}})["result"][
                "content"
            ][0]["text"]
        )["result"]
        out_dir = self.ws_a / "out"
        out_dir.mkdir()
        rules = out_dir / "AGENTS.md"
        rules.write_text("rule v1", encoding="utf-8")
        digest = hashlib.sha256(rules.read_bytes()).hexdigest()

        base_args = {"score": score, "out_dir": "out/bundle", "reaper": False}
        unseen = self.send(
            "tools/call",
            {"name": "toolbox_call", "arguments": {"tool": "music_score_build", "arguments": base_args}},
        )["result"]
        self.assertTrue(unseen["isError"])
        self.assertEqual(json.loads(unseen["content"][0]["text"])["code"], "rules_unseen")

        ok = self.send(
            "tools/call",
            {
                "name": "toolbox_call",
                "arguments": {
                    "tool": "music_score_build",
                    "arguments": base_args,
                    "seen_rules": [{"path": str(rules), "sha256": digest}],
                },
            },
        )["result"]
        self.assertFalse(ok["isError"])
        self.assertTrue((out_dir / "bundle" / "song.mid").read_bytes().startswith(b"MThd"))

    def test_validation_error_redaction_and_stdio_bounds(self):
        self.init()
        for params in ({"name": "run_command", "arguments": {}}, {"name": "toolbox_list", "arguments": []}):
            self.assertEqual(self.send("tools/call", params)["error"]["code"], -32602)

        for desc_args in ({}, {"tool": "table_read", "pack": "spreadsheet"}):
            err = self.send("tools/call", {"name": "toolbox_describe", "arguments": desc_args})["result"]
            self.assertTrue(err["isError"])
            self.assertEqual(json.loads(err["content"][0]["text"])["code"], "arguments")

        with patch.object(self.server, "dispatch", side_effect=RuntimeError("SECRET_PATH_C:\\private\\token")):
            err = self.send("tools/call", {"name": "toolbox_list", "arguments": {}})
            self.assertEqual(err["error"]["code"], -32603)
            self.assertNotIn("SECRET_PATH", err["error"]["message"])
            self.assertIn("RuntimeError", err["error"]["message"])

        data = (
            b"{bad}\n"
            + json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}).encode()
            + b"\n"
            + json.dumps({"jsonrpc": "2.0", "id": 5, "method": "ping"}).encode()
            + b"\n"
        )
        out = io.BytesIO()
        self.assertEqual(mcp.serve(self.server, io.BytesIO(data), out), 0)
        replies = [json.loads(row) for row in out.getvalue().splitlines()]
        self.assertEqual(len(replies), 2)
        self.assertEqual(replies[0]["error"]["code"], -32700)
        self.assertEqual(replies[1], {"jsonrpc": "2.0", "id": 5, "result": {}})
        self.assertEqual(mcp.serve(self.server, io.BytesIO(b"x" * (mcp.MAX_LINE + 1)), io.BytesIO()), 1)


if __name__ == "__main__":
    unittest.main()
