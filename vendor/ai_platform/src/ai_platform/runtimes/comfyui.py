"""Explicit ComfyUI wire and discovery adapter; no process or application ownership.

The host provides the registered output root and path policy. A submission is
never retried after an unknown outcome.
"""
from __future__ import annotations

import json
from pathlib import Path
import urllib.error
import urllib.request

from ai_platform.contracts.media import AmbiguousSubmission, MediaError

def _bytes(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


class Http:
    """Loopback only. Even a lost response to /prompt never causes another POST."""
    def __init__(self, port=8188):
        if type(port) is not int or not 1024 <= port <= 65535:
            raise MediaError("invalid_port", "本地绘图端口无效。")
        self.base = f"http://127.0.0.1:{port}"
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def request(self, method, path, body=None):
        request = urllib.request.Request(self.base + path, method=method,
            data=None if body is None else _bytes(body), headers={"Content-Type": "application/json"})
        try:
            with self.opener.open(request, timeout=15) as response:
                raw = response.read(16 << 20)
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            try:
                if path == "/prompt" and exc.code >= 500:
                    raise AmbiguousSubmission() from exc
                raise MediaError("http_error", f"本地绘图接口 {path} 返回 HTTP {exc.code}。") from exc
            finally:
                exc.close()
        except (OSError, ValueError) as exc:
            if path == "/prompt":
                raise AmbiguousSubmission() from exc
            raise MediaError("connection_unknown", "无法确认绘图服务状态；保留任务，不会重投。") from exc


def queue(client):
    value = client.request("GET", "/queue")
    if not isinstance(value, dict) or any(not isinstance(value.get(key), list)
                                         for key in ("queue_running", "queue_pending")):
        raise MediaError("queue_unknown", "绘图队列格式无法确认。")
    identities = []
    for key in ("queue_running", "queue_pending"):
        for row in value[key]:
            if not isinstance(row, list) or len(row) < 2 or not isinstance(row[1], str):
                raise MediaError("queue_unknown", "绘图队列项目无法确认。")
            identities.append(row[1])
    return identities


def ensure_idle(client):
    if queue(client):
        raise MediaError("image_busy", "绘图服务有任务，已保留；请完成后重试。")


def ensure_healthy(client, *, output_root, check_path):
    stats = client.request("GET", "/system_stats")
    if not isinstance(stats, dict) or not isinstance(stats.get("system"), dict):
        raise MediaError("service_unknown", "绘图服务信息格式无效。")
    argv = stats.get("system", {}).get("argv", [])
    if not isinstance(argv, list):
        raise MediaError("service_unknown", "绘图服务启动信息格式无效。")
    raw = None
    for index, item in enumerate(argv):
        if item == "--output-directory" and index + 1 < len(argv):
            raw = argv[index + 1]
        elif isinstance(item, str) and item.startswith("--output-directory="):
            raw = item.split("=", 1)[1]
    if not raw or Path(raw).resolve() != Path(output_root).resolve():
        raise MediaError("output_root", "绘图服务未使用登记的图片输出目录。")
    check_path(Path(output_root))


def normalize_workflow(body, info):
    fields = {"UNETLoader": "unet_name", "CLIPLoader": "clip_name", "VAELoader": "vae_name",
              "CheckpointLoaderSimple": "ckpt_name"}
    for node in body["prompt"].values():
        kind = node["class_type"]
        if kind not in info:
            raise MediaError("missing_node", "绘图服务缺少已登记工作流的节点。")
        if kind in fields:
            field = fields[kind]
            choices = info[kind]["input"]["required"][field][0]
            want = node["inputs"][field].replace("\\", "/").casefold()
            matches = [value for value in choices if isinstance(value, str)
                       and value.replace("\\", "/").casefold() == want]
            if len(matches) != 1:
                raise MediaError("missing_model", "绘图服务未找到唯一匹配的模型文件。")
            node["inputs"][field] = matches[0]
    return body


