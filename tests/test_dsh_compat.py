"""Tests for dsh_compat (static checker) and dsh_bridge (pure-tool Node bridge).

No network, no credentials, no real model calls. Bridge tests need Node >= 22.6
(type stripping) and are skipped when node is absent.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)

import dsh_compat  # noqa: E402

FIX = ROOT / "dsh_bridge" / "fixtures"
UP = FIX / "upstream-f3803c9"
PURE = FIX / "pure-text-tools" / "src" / "index.ts"
REJ = FIX / "reject-cases"


def _node_ok():
    node = shutil.which("node")
    if not node:
        return False
    out = subprocess.run([node, "-p", "process.versions.node"], capture_output=True, text=True, timeout=20).stdout.strip()
    try:
        major, minor = (int(x) for x in out.split(".")[:2])
    except ValueError:
        return False
    return (major, minor) >= (22, 6)


def _pid_alive(pid):
    if os.name == "nt":
        import ctypes
        k32 = ctypes.WinDLL("kernel32")
        h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        k32.GetExitCodeProcess(h, ctypes.byref(code))
        k32.CloseHandle(h)
        return code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


NODE_OK = _node_ok()
sha = dsh_compat.file_sha256


class StaticCheckerTests(unittest.TestCase):
    def test_upstream_sources_pinned(self):
        meta = json.loads((UP / "SOURCE.json").read_text(encoding="utf-8-sig"))
        self.assertEqual(meta["commit"], dsh_compat.DSH_BASELINE)
        import hashlib
        for row in meta["files"]:
            data = (UP / row["fixture"]).read_bytes()
            self.assertEqual(hashlib.sha256(data).hexdigest(), row["sha256"], row["fixture"])

    def test_tool_todo_is_deep_host(self):
        r = dsh_compat.inspect_package(UP / "tool-todo")
        self.assertEqual((r["category"], r["status"]), ("deep_host", "unsupported"))
        self.assertEqual(r["version"], "0.2.2-alpha.2")
        self.assertIn("sessionProjections", r["unsupported_services"])
        self.assertTrue(any("exec.agent" in x for x in r["reasons"]))

    def test_ask_user_is_deep_host(self):
        r = dsh_compat.inspect_package(UP / "tool-ask-user")
        self.assertEqual((r["category"], r["status"]), ("deep_host", "unsupported"))
        self.assertIn("userQuestions", r["unsupported_services"])

    def test_playwright_mcp_is_standalone_wrap(self):
        r = dsh_compat.inspect_package(UP / "browser-use-playwright-mcp")
        self.assertEqual(r["category"], "standalone_mcp_cli")
        self.assertEqual(r["status"], "unsupported")
        self.assertEqual(r["mcp_wrap_hint"]["upstream_servers"], {"@playwright/mcp": "0.0.80"})

    def test_skill_office_import_only(self):
        r = dsh_compat.inspect_package(UP / "skill-office")
        self.assertEqual((r["category"], r["status"]), ("skill_static", "import_only"))
        names = sorted(s["name"] for s in r["skills"])
        self.assertEqual(len(names), 7)
        self.assertIn("office-docx", names)
        self.assertTrue(all(s["status"] == "import_only" for s in r["skills"]))

    def test_controlled_fixture_supported(self):
        r = dsh_compat.inspect_package(FIX / "pure-text-tools")
        self.assertEqual((r["category"], r["status"]), ("pure_tool", "static_candidate"))
        self.assertEqual(r["inject"], ["tools"])
        self.assertEqual(r["runtime_imports"], ["@deepseek-ai/dsh-tools"])
        self.assertIn("@deepseek-ai/cordis", r["type_only_imports"])

    def test_unknown_paths_never_supported(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            self.assertEqual(dsh_compat.inspect_package(t)["status"], "unknown")  # no package.json
            (t / "package.json").write_text("[1]", encoding="utf-8")
            self.assertEqual(dsh_compat.inspect_package(t)["status"], "unknown")
            (t / "package.json").write_text('{"name":"x","version":"1.0.0"}', encoding="utf-8")
            self.assertEqual(dsh_compat.inspect_package(t)["status"], "unknown")  # no entry
            (t / "src").mkdir()
            (t / "src" / "index.ts").write_text("export const x = 1\n", encoding="utf-8")
            self.assertEqual(dsh_compat.inspect_package(t)["status"], "unknown")  # no apply
            # inject built dynamically -> not statically recognised
            (t / "src" / "index.ts").write_text(
                "import { defineTool } from '@deepseek-ai/dsh-tools'\nexport const inject = makeInject()\n"
                "export function apply(ctx) { ctx.tools.register(defineTool({})) }\n", encoding="utf-8")
            self.assertEqual(dsh_compat.inspect_package(t)["status"], "unknown")
            # third-party runtime dependency -> unknown until installed and reviewed
            (t / "src" / "index.ts").write_text(
                "import lodash from 'lodash'\nimport { defineTool } from '@deepseek-ai/dsh-tools'\n"
                "export const inject = ['tools']\nexport function apply(ctx) { ctx.tools.register(defineTool({})) }\n",
                encoding="utf-8")
            r = dsh_compat.inspect_package(t)
            self.assertEqual((r["category"], r["status"]), ("pure_tool", "unknown"))

    def test_entry_outside_package_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp) / "pkg"
            t.mkdir()
            (Path(tmp) / "evil.js").write_text("export function apply(ctx){ctx.tools.register()}", encoding="utf-8")
            (t / "package.json").write_text('{"name":"x","main":"../evil.js"}', encoding="utf-8")
            r = dsh_compat.inspect_package(t)
            self.assertIsNone(r["entry"])
            self.assertEqual(r["status"], "unknown")

    def test_class_service_and_hook(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            (t / "package.json").write_text('{"name":"x"}', encoding="utf-8")
            (t / "index.mjs").write_text("import { Service } from '@deepseek-ai/cordis'\nexport default class A extends Service {}\n", encoding="utf-8")
            self.assertEqual(dsh_compat.inspect_package(t)["category"], "deep_host")
            (t / "index.mjs").write_text("export const inject = ['tools']\nexport function apply(ctx) { ctx.on('tools/pre-execute', () => {}) }\n", encoding="utf-8")
            r = dsh_compat.inspect_package(t)
            self.assertEqual((r["category"], r["status"]), ("deep_host", "unsupported"))

    def test_cli_fixtures(self):
        out = subprocess.run([sys.executable, str(ROOT / "scripts" / "check_dsh_compat.py"), "--fixtures", "--json"],
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        rows = json.loads(out.stdout)
        self.assertEqual([r["status"] for r in rows], ["unsupported", "unsupported", "unsupported", "import_only", "static_candidate"])
        bad = subprocess.run([sys.executable, str(ROOT / "scripts" / "check_dsh_compat.py")], capture_output=True, text=True, timeout=60)
        self.assertEqual(bad.returncode, 2)


@unittest.skipUnless(NODE_OK, "node >= 22.6 required")
class BridgeTests(unittest.TestCase):
    def test_describe_and_call(self):
        with dsh_compat.BridgeClient() as c:
            res = c.load(PURE, sha(PURE), {"prefix": "P:"})
            self.assertEqual(res["plugin"], "pure-text-tools")
            self.assertIn("word_count", res["tools"])
            d = c.describe()
            self.assertEqual(d["supported_services"], ["tools"])
            wc = next(t for t in d["tools"] if t["name"] == "word_count")
            self.assertEqual(wc["inputSchema"]["required"], ["text"])
            out = c.call("word_count", {"text": "a b  c a", "unique": True})
            self.assertEqual(out["value"], {"words": 3, "chars": 8, "label": "P:"})
            self.assertEqual(out["content"], [{"type": "text", "text": "P:3 words"}])
            self.assertEqual(c.call("disposed_flag", {})["value"], False)

    def test_structured_errors(self):
        with dsh_compat.BridgeClient() as c:
            c.load(PURE, sha(PURE))
            cases = [
                (("word_count", {}), "invalid_arguments"),
                (("word_count", {"text": 3}), "invalid_arguments"),
                (("nope", {}), "unknown_tool"),
                (("bad_output", {}), "invalid_output"),
                (("fail", {"message": "boom"}), "tool_error"),
            ]
            for (name, args), code in cases:
                with self.assertRaises(dsh_compat.BridgeError) as cm:
                    c.call(name, args)
                self.assertEqual(cm.exception.code, code, (name, args))
            # bridge stays usable after errors
            self.assertEqual(c.call("word_count", {"text": "x"})["value"]["words"], 1)

    def test_not_loaded_and_double_load(self):
        with dsh_compat.BridgeClient() as c:
            with self.assertRaises(dsh_compat.BridgeError) as cm:
                c.describe()
            self.assertEqual(cm.exception.code, "not_loaded")
            c.load(PURE, sha(PURE))
            with self.assertRaises(dsh_compat.BridgeError) as cm:
                c.load(PURE, sha(PURE))
            self.assertEqual(cm.exception.code, "already_loaded")

    def test_large_request_and_reply_within_configured_tool_budget(self):
        text = 'x' * (1024 * 1024 + 1)
        with dsh_compat.BridgeClient(max_output_bytes=5 * 1024 * 1024) as c:
            c.load(PURE, sha(PURE))
            result = c.call("repeat", {"s": text, "n": 4}, timeout_ms=5000)
            self.assertTrue(result["value"] == text * 4)
            self.assertFalse(c.status()["poisoned"])

    def test_output_cap(self):
        with dsh_compat.BridgeClient(max_output_bytes=1024) as c:
            c.load(PURE, sha(PURE))
            self.assertEqual(c.call("repeat", {"s": "ab", "n": 10})["value"], "ab" * 10)
            with self.assertRaises(dsh_compat.BridgeError) as cm:
                c.call("repeat", {"s": "x", "n": 5000})
            self.assertEqual(cm.exception.code, "output_too_large")

    def test_cancel(self):
        with dsh_compat.BridgeClient() as c:
            c.load(PURE, sha(PURE))
            slot = c.start_call("sleep_ms", {"ms": 10000})
            time.sleep(0.3)
            self.assertEqual(c.cancel(slot)["cancel_requested"], slot.rid)
            t0 = time.monotonic()
            with self.assertRaises(dsh_compat.BridgeError) as cm:
                c.wait(slot, 5)
            self.assertEqual(cm.exception.code, "cancelled")
            self.assertIs(cm.exception.stopped, True)  # stopped only because the host killed the Job tree
            self.assertLess(time.monotonic() - t0, 5)
            self.assertIsNotNone(c.proc.poll())
            self.assertTrue(c.poisoned)
            with self.assertRaises(dsh_compat.BridgeError) as cm:
                c.call("word_count", {"text": "x y"})
            self.assertEqual(cm.exception.code, "bridge_poisoned")
        with dsh_compat.BridgeClient() as c:
            c.load(PURE, sha(PURE))
            with self.assertRaises(dsh_compat.BridgeError) as cm:
                c.request("cancel", 5, target=9999)
            self.assertEqual(cm.exception.code, "unknown_call")
            self.assertIsNone(c.poisoned)  # cancel of unknown call does not tear down

    def test_cooperative_timeout_still_tears_down(self):
        hang = REJ / "hang-on-exit.mjs"
        with dsh_compat.BridgeClient() as c:
            c.load(hang, sha(hang))
            with self.assertRaises(dsh_compat.BridgeError) as cm:
                c.call("cooperative_sleep", {"ms": 10000}, timeout_ms=200)
            self.assertEqual((cm.exception.code, cm.exception.stopped), ("timeout", True))
            self.assertTrue(c.poisoned)
            self.assertIsNotNone(c.proc.poll())

    def test_abort_rejecting_tool_leaves_no_child(self):
        # Tool spawns a long-lived child and rejects immediately on abort without
        # killing it: a settled promise must not be taken as proof of stop.
        hang = REJ / "hang-on-exit.mjs"
        for mode, detached in (("cancel", False), ("timeout", False), ("cancel", True), ("timeout", True)):
            with self.subTest(mode=mode, detached=detached), tempfile.TemporaryDirectory() as tmp:
                pidfile = Path(tmp) / "child.pid"
                c = dsh_compat.BridgeClient()
                try:
                    c.load(hang, sha(hang))
                    slot = c.start_call("spawn_then_reject", {"pidfile": str(pidfile), "detached": detached},
                                        timeout_ms=60000 if mode == "cancel" else 1500)
                    deadline = time.monotonic() + 10
                    while not pidfile.exists() and time.monotonic() < deadline:
                        time.sleep(0.05)
                    time.sleep(0.1)
                    child = int(pidfile.read_text())
                    self.assertTrue(_pid_alive(child))
                    if mode == "cancel":
                        c.cancel(slot)
                    with self.assertRaises(dsh_compat.BridgeError) as cm:
                        c.wait(slot, 10)
                    self.assertEqual(cm.exception.code, "cancelled" if mode == "cancel" else "timeout")
                    self.assertIs(cm.exception.stopped, True)
                    # checked immediately, before close(): the error path itself killed the tree
                    self.assertFalse(_pid_alive(child), f"child {child} survived {mode} (detached={detached})")
                finally:
                    c.close()
                    if _pid_alive(child):  # never leave a stray process behind a failing test
                        os.kill(child, 9)

    def test_uncooperative_timeout_poisons_and_kills_tree(self):
        hang = REJ / "hang-on-exit.mjs"
        c = dsh_compat.BridgeClient(stop_grace_ms=300)
        try:
            c.load(hang, sha(hang))
            t0 = time.monotonic()
            with self.assertRaises(dsh_compat.BridgeError) as cm:
                c.call("ignore_abort", {}, timeout_ms=200)
            self.assertEqual(cm.exception.code, "stop_unconfirmed")
            self.assertIs(cm.exception.stopped, True)  # only after host killed the tree
            self.assertLess(time.monotonic() - t0, 5)
            self.assertIsNotNone(c.proc.poll())
            self.assertTrue(c.poisoned)
            with self.assertRaises(dsh_compat.BridgeError) as cm:
                c.describe()
            self.assertEqual(cm.exception.code, "bridge_poisoned")
        finally:
            c.close()

    def test_ignored_cancel_prevents_late_side_effect(self):
        hang = REJ / "hang-on-exit.mjs"
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "marker.txt"
            c = dsh_compat.BridgeClient(stop_grace_ms=200)
            try:
                c.load(hang, sha(hang))
                slot = c.start_call("late_side_effect", {"marker": str(marker), "delay_ms": 1500})
                time.sleep(0.2)
                c.cancel(slot)
                with self.assertRaises(dsh_compat.BridgeError) as cm:
                    c.wait(slot, 5)
                self.assertEqual(cm.exception.code, "stop_unconfirmed")
            finally:
                c.close()
            time.sleep(2.0)  # past the tool's own deadline
            self.assertFalse(marker.exists(), "work continued after the stop was reported")

    def test_close_kills_spawned_grandchild(self):
        hang = REJ / "hang-on-exit.mjs"
        with tempfile.TemporaryDirectory() as tmp:
            pidfile = Path(tmp) / "child.pid"
            c = dsh_compat.BridgeClient(stop_grace_ms=200)
            try:
                c.load(hang, sha(hang))
                slot = c.start_call("spawn_child", {"pidfile": str(pidfile)}, timeout_ms=60000)
                deadline = time.monotonic() + 10
                while not pidfile.exists() and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertTrue(pidfile.exists())
                time.sleep(0.1)
                child = int(pidfile.read_text())
                self.assertTrue(_pid_alive(child))
            finally:
                c.close()  # bridge exits cleanly on shutdown; tree teardown must still reach the child
            deadline = time.monotonic() + 5
            while _pid_alive(child) and time.monotonic() < deadline:
                time.sleep(0.1)
            self.assertFalse(_pid_alive(child), f"grandchild {child} survived close()")
            del slot

    def test_kill_when_bridge_unresponsive(self):
        c = dsh_compat.BridgeClient()
        c.proc.stdin.close()  # bridge exits via readline close
        c.proc.wait(10)
        self.assertIsNotNone(c.close())

    def test_entry_must_be_reviewed_file(self):
        with dsh_compat.BridgeClient() as c:
            with self.assertRaises(dsh_compat.BridgeError) as cm:
                c.load(FIX / "pure-text-tools", "0" * 64)
            self.assertEqual(cm.exception.code, "entry_not_file")
            with self.assertRaises(dsh_compat.BridgeError) as cm:
                c.load(PURE, "0" * 64)
            self.assertEqual(cm.exception.code, "entry_not_reviewed")

    def test_reject_paths(self):
        expected = {
            "needs-llm.mjs": "unsupported_service",
            "ctx-extra.mjs": "unsupported_host_api",
            "host-import.mjs": "unsupported_dependency",
            "class-service.mjs": "unsupported_plugin_form",
            "bad-schema.mjs": "unsupported_schema",
        }
        for fname, code in expected.items():
            with dsh_compat.BridgeClient() as c:
                with self.assertRaises(dsh_compat.BridgeError) as cm:
                    c.load(REJ / fname, sha(REJ / fname))
                self.assertEqual(cm.exception.code, code, fname)

    def test_real_upstream_tool_todo_rejected_by_bridge(self):
        # Real pinned upstream source; refused before apply() runs any host-dependent code.
        with dsh_compat.BridgeClient() as c:
            with self.assertRaises(dsh_compat.BridgeError) as cm:
                c.load(UP / "tool-todo" / "src" / "index.ts", sha(UP / "tool-todo" / "src" / "index.ts"))
            self.assertIn(cm.exception.code, {"unsupported_dependency", "unsupported_service"})

    def test_temp_plugin_and_unsupported_define_option(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "p.mjs"
            p.write_text(
                "import { defineTool } from '@deepseek-ai/dsh-tools'\n"
                "export const inject = ['tools']\n"
                "export function apply(ctx) { ctx.tools.register(defineTool({ name: 't', parameters: {}, timeoutMs: 5,"
                " output: { schema: { type: 'null' } }, async execute() { return null } })) }\n", encoding="utf-8")
            with dsh_compat.BridgeClient() as c:
                with self.assertRaises(dsh_compat.BridgeError) as cm:
                    c.load(p, sha(p))
                self.assertEqual(cm.exception.code, "unsupported_schema")
            # official contract: explicit object node must declare additionalProperties
            p.write_text(
                "import { defineTool } from '@deepseek-ai/dsh-tools'\n"
                "export const inject = ['tools']\n"
                "export function apply(ctx) { ctx.tools.register(defineTool({ name: 't', parameters: {},"
                " output: { schema: { type: 'object', properties: {} } }, async execute() { return {} } })) }\n", encoding="utf-8")
            with dsh_compat.BridgeClient() as c:
                with self.assertRaises(dsh_compat.BridgeError) as cm:
                    c.load(p, sha(p))
                self.assertEqual(cm.exception.code, "unsupported_schema")
                self.assertIn("additionalProperties", cm.exception.message)
            p.write_text("export const inject = ['tools']\nexport function apply(ctx) { throw new Error('x') }\n", encoding="utf-8")
            with dsh_compat.BridgeClient() as c:
                with self.assertRaises(dsh_compat.BridgeError) as cm:
                    c.load(p, sha(p))
                self.assertEqual(cm.exception.code, "apply_failed")
                with self.assertRaises(dsh_compat.BridgeError) as cm:
                    c.request("load", 10, path=str(Path(tmp) / "missing.mjs"))
                self.assertEqual(cm.exception.code, "load_failed")


if __name__ == "__main__":
    unittest.main()
