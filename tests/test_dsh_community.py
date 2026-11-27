"""Real community DSH plugin through the bridge (offline).

Plugin: uckkk/dsh-live-data @ 91e8bb5f8826d81ab67c936ef4b6ce05f2118af2 (MIT),
pinned verbatim under dsh_bridge/fixtures/community-uckkk-dsh-live-data/.
All calls run with net_mode='fixture' or 'deny': no real network, no credentials.
Live network availability is checked separately (see TASK_REAL_RESULT.json).
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)

import dsh_compat  # noqa: E402

COMM = ROOT / "dsh_bridge" / "fixtures" / "community-uckkk-dsh-live-data"
PKG = COMM / "package"
ENTRY = PKG / "lib" / "index.js"
NETFIX = COMM / "net-fixtures.json"
TOOLS = ["fx_live", "weather_live", "npm_live", "github_live", "pypi_live",
         "bilibili_live", "stock_live", "index_live", "gold_live", "ip_live"]


def _node_ok():
    node = shutil.which("node")
    if not node:
        return False
    out = subprocess.run([node, "-p", "process.versions.node"], capture_output=True, text=True, timeout=20).stdout.strip()
    try:
        return tuple(int(x) for x in out.split(".")[:2]) >= (22, 6)
    except ValueError:
        return False


NODE_OK = _node_ok()


def _git_blob_sha1(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


class PinnedSourceTests(unittest.TestCase):
    def test_source_pinned_and_licensed(self):
        meta = json.loads((COMM / "SOURCE.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["commit"], "91e8bb5f8826d81ab67c936ef4b6ce05f2118af2")
        self.assertTrue(meta["license"].startswith("MIT"))
        listed = {row["path"] for row in meta["files"]}
        on_disk = {p.relative_to(COMM).as_posix() for p in PKG.rglob("*") if p.is_file()}
        self.assertEqual(listed, on_disk)
        for row in meta["files"]:
            data = (COMM / row["path"]).read_bytes()
            self.assertEqual(hashlib.sha256(data).hexdigest(), row["sha256"], row["path"])
            self.assertEqual(_git_blob_sha1(data), row["git_blob_sha1"], row["path"])
        self.assertIn("MIT License", (PKG / "LICENSE").read_text(encoding="utf-8"))
        pkg = json.loads((PKG / "package.json").read_text(encoding="utf-8"))
        self.assertNotIn("scripts", pkg)

    def test_static_classification(self):
        r = dsh_compat.inspect_package(PKG)
        self.assertEqual((r["category"], r["status"]), ("pure_tool", "static_candidate"))
        self.assertFalse(r["runtime_verified"])
        self.assertEqual(r["inject"], ["tools"])
        self.assertEqual(r["refused_host_imports"], ["@deepseek-ai/dsh-typert-protocol"])
        self.assertFalse(r["has_install_scripts"])


@unittest.skipUnless(NODE_OK, "node >= 22.6 required")
class CommunityBridgeTests(unittest.TestCase):
    def client(self, mode="fixture"):
        kw = {"net_mode": mode}
        if mode == "fixture":
            kw["net_fixtures"] = NETFIX
        return dsh_compat.BridgeClient(**kw)

    def test_load_describe_and_settings_degradation_is_reported(self):
        with self.client() as c:
            r = c.load(ENTRY, dsh_compat.file_sha256(ENTRY))
            self.assertEqual(r["tools"], TOOLS)
            self.assertEqual(r["net_mode"], "fixture")
            self.assertTrue(any("settings service unavailable" in w["message"] and "TypertRemoteService" in w["message"]
                                for w in r["warnings"]), r["warnings"])
            d = c.describe()
            self.assertEqual([t["name"] for t in d["tools"]], TOOLS)
            fx = d["tools"][0]["inputSchema"]
            self.assertEqual(set(fx["properties"]), {"from", "to", "amount"})
            self.assertEqual(fx["properties"]["amount"]["type"], "number")

    def test_offline_calls_with_fixed_responses(self):
        with self.client() as c:
            c.load(ENTRY, dsh_compat.file_sha256(ENTRY))
            out = c.call("fx_live", {"from": "usd", "to": "CNY", "amount": 10}, 10000)
            v = out["value"]["output"]
            self.assertEqual(v["汇率"], "1 USD = 7.25 CNY")
            self.assertEqual(v["换算"], "10 USD = 72.5 CNY")
            self.assertEqual(v["反向汇率"], "1 CNY = 0.1379 USD")
            self.assertEqual(out["network"]["requests"][0]["outcome"], "fixture")
            self.assertEqual(out["content"][0]["type"], "text")
            self.assertIn("72.5", out["content"][0]["text"])

            v = c.call("weather_live", {"city": "杭州"}, 10000)["value"]["output"]
            self.assertEqual((v["天气"], v["风力"], v["风向"], v["穿衣建议"]), ("多云", "3级（微风）", "东风", "微凉，建议加件外套"))

            v = c.call("npm_live", {"package": "express"}, 10000)["value"]["output"]
            self.assertEqual(v["安装命令"], "npm install express@9.9.9")

            # pre-releases filtered, numeric sort (plugin's own parser on fixed HTML)
            v = c.call("pypi_live", {"package": "requests"}, 10000)["value"]["output"]
            self.assertEqual(v["最新版本"], "2.32.3")

            # defaults come from DEFAULT_CONFIG because the settings service is refused
            v = c.call("index_live", {"index": "不存在"}, 10000)
            self.assertEqual(v["network"]["requests"], [])
            self.assertIn("未知指数", v["value"]["output"]["error"])

    def test_network_failure_is_visible_not_silent(self):
        # The plugin converts fetch errors into output.error; the bridge still records the refusal.
        with self.client("deny") as c:
            c.load(ENTRY, dsh_compat.file_sha256(ENTRY))
            out = c.call("github_live", {"repo": "uckkk/dsh-live-data"}, 10000)
            self.assertIn("GitHub 查询失败", out["value"]["output"]["error"])
            self.assertEqual(out["network"], {"mode": "deny", "requests": [
                {"url": "https://api.github.com/repos/uckkk/dsh-live-data", "mode": "deny", "outcome": "refused"}]})
        with self.client() as c:
            c.load(ENTRY, dsh_compat.file_sha256(ENTRY))
            out = c.call("stock_live", {"code": "600519"}, 10000)
            self.assertEqual(out["network"]["requests"][0]["outcome"], "no_fixture")
            self.assertIn("error", out["value"]["output"])

    def test_invalid_arguments_rejected_before_execute(self):
        with self.client("deny") as c:
            c.load(ENTRY, dsh_compat.file_sha256(ENTRY))
            with self.assertRaises(dsh_compat.BridgeError) as cm:
                c.call("fx_live", {"amount": "ten"}, 10000)
            self.assertEqual(cm.exception.code, "invalid_arguments")

    def test_tampered_entry_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "index.js"
            copy.write_bytes(ENTRY.read_bytes() + b"\n// tampered\n")
            with self.client("deny") as c:
                with self.assertRaises(dsh_compat.BridgeError) as cm:
                    c.load(copy, dsh_compat.file_sha256(ENTRY))
                self.assertEqual(cm.exception.code, "entry_not_reviewed")

    def test_fixture_mode_requires_file(self):
        with self.assertRaises(dsh_compat.BridgeError):
            dsh_compat.BridgeClient(net_mode="fixture")
        with self.assertRaises(dsh_compat.BridgeError):
            dsh_compat.BridgeClient(net_mode="bogus")

    def test_typert_service_without_fallback_fails_load(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "p.mjs"
            p.write_text(
                "import { TypertRemoteService } from '@deepseek-ai/dsh-typert-protocol'\n"
                "export const inject = ['tools']\n"
                "export function apply(ctx) { new (class S extends TypertRemoteService {})(ctx, 's') }\n", encoding="utf-8")
            with self.client("deny") as c:
                with self.assertRaises(dsh_compat.BridgeError) as cm:
                    c.load(p, dsh_compat.file_sha256(p))
                self.assertEqual(cm.exception.code, "unsupported_host_api")


if __name__ == "__main__":
    unittest.main()
