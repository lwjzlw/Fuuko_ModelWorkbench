"""Media submission, reconciliation and output validation mechanisms.

All persistent writes, filesystem policy and engine/resource transitions remain
explicit host dependencies. No application module or production path is loaded.
"""
from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path, PureWindowsPath
import struct
import zlib

from ai_platform.contracts.media import AmbiguousSubmission, MediaError

def _bytes(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def inspect_png(path, root, *, allowed_sizes, max_bytes, check_path, digest):
    path, root = Path(path), Path(root)
    check_path(path)
    resolved = path.resolve()
    if not resolved.is_relative_to(root.resolve()) or not resolved.is_file():
        raise MediaError("unsafe_output", "绘图输出超出本任务目录或不存在。")
    size = resolved.stat().st_size
    if not 33 <= size <= max_bytes:
        raise MediaError("invalid_output", "图片文件大小异常。")
    raw = resolved.read_bytes()
    header = raw[:24]
    if header[:8] != b"\x89PNG\r\n\x1a\n" or header[12:16] != b"IHDR":
        raise MediaError("invalid_output", "输出不是有效 PNG 图片头。")
    width, height = struct.unpack(">II", header[16:24])
    if width not in allowed_sizes or height not in allowed_sizes:
        raise MediaError("invalid_output", "输出尺寸超出图片工具范围。")
    offset, seen = 8, set()
    while offset + 12 <= len(raw):
        length = struct.unpack(">I", raw[offset:offset + 4])[0]
        end = offset + 12 + length
        if end > len(raw):
            raise MediaError("invalid_output", "PNG 数据不完整。")
        kind = raw[offset + 4:offset + 8]
        if zlib.crc32(raw[offset + 4:end - 4]) & 0xFFFFFFFF != struct.unpack(">I", raw[end - 4:end])[0]:
            raise MediaError("invalid_output", "PNG 校验失败。")
        seen.add(kind)
        offset = end
        if kind == b"IEND":
            break
    if offset != len(raw) or not {b"IHDR", b"IDAT", b"IEND"}.issubset(seen):
        raise MediaError("invalid_output", "PNG 数据不完整。")
    return {"path": str(resolved), "bytes": size, "width": width, "height": height,
            "sha256": digest(resolved)}


def collect_outputs(record, history, *, output_root, inspect_output):
    output_root = Path(output_root)
    output = []
    root = output_root / "assistant" / record["request_id"]
    nodes = history.get("outputs", {})
    if not isinstance(nodes, dict):
        raise MediaError("invalid_output", "图片输出记录格式无效。")
    for node in nodes.values():
        if not isinstance(node, dict) or not isinstance(node.get("images", []), list):
            raise MediaError("invalid_output", "图片输出记录格式无效。")
        for item in node.get("images", []):
            if not isinstance(item, dict) or item.get("type") != "output":
                raise MediaError("unsafe_output", "生成图片没有保存到正式输出目录。")
            pieces = [item.get("subfolder", ""), item.get("filename", "")]
            for piece in pieces:
                if not isinstance(piece, str):
                    raise MediaError("unsafe_output", "生成图片路径无效。")
                candidate = PureWindowsPath(piece)
                if (candidate.is_absolute() or candidate.drive
                        or candidate.root or ".." in candidate.parts or ":" in piece):
                    raise MediaError("unsafe_output", "生成图片路径无效。")
            path = output_root / pieces[0] / pieces[1]
            value = inspect_output(path, root)
            if (value["width"], value["height"]) != (record["request"]["width"], record["request"]["height"]):
                raise MediaError("invalid_output", "输出图片尺寸与请求不一致。")
            value["id"] = record["request_id"] + "-" + str(len(output))
            output.append(value)
    if len(output) != 1:
        raise MediaError("invalid_output", "未找到唯一的已保存图片。")
    return output


def terminal_history(record, client, *, outputs, save):
    values = client.request("GET", "/history/" + record["prompt_id"])
    if not isinstance(values, dict):
        raise MediaError("history_unknown", "绘图历史格式无法确认。")
    history = values.get(record["prompt_id"])
    if not isinstance(history, dict):
        return False
    status = history.get("status", {})
    if not isinstance(status, dict):
        raise MediaError("history_unknown", "绘图历史状态无法确认。")
    if not (status.get("completed") or status.get("status_str") in ("success", "error")):
        return False
    record["terminal_received"] = True
    if status.get("status_str") == "success":
        record.update(outputs=outputs(record, history), state="success", ok=True, outcome="success", error=None)
    else:
        interrupted = any("interrupt" in str(message).lower() for message in status.get("messages", []))
        record.update(state="cancelled" if interrupted or record.get("cancel_requested") else "error",
                      outcome="failed", error={"code": "cancelled" if interrupted else "execution_failed",
                      "message": "图片任务已取消。" if interrupted else "绘图执行失败；未自动重试。"})
    save(record)
    return True


def poll(record, client, cancel_event, *, terminal, queue, save, sleep, poll_seconds):
    absent = 0
    cancellation_polls = 0
    while True:
        if terminal(record, client):
            return
        if cancel_event is not None and cancel_event.is_set():
            if not record.get("cancel_requested"):
                record["cancel_requested"] = True
                save(record)
                client.request("POST", "/api/jobs/" + record["prompt_id"] + "/cancel", {})
            cancellation_polls += 1
        queued = record["prompt_id"] in queue(client)
        if record.get("cancel_requested") and not queued:
            record.update(state="cancelled", terminal_received=True, outcome="failed",
                          error={"code": "cancelled", "message": "本次图片任务已取消。"})
            save(record)
            return
        absent = 0 if queued else absent + 1
        if absent >= 3:
            raise AmbiguousSubmission()
        if cancellation_polls >= 10:
            record.update(state="cancelling", error={"code": "cancel_pending",
                          "message": "已请求取消，服务仍在结束本任务；没有强制停止服务。"})
            return
        record["state"] = "cancelling" if record.get("cancel_requested") else "running"
        save(record)
        sleep(poll_seconds)


def submit_once(record, prompt, client, cancel_event, *, save, poll_job, on_submit):
    """Persist intent before the sole POST, then reconcile even a lost response."""
    record.update(state="submitting", submitted=True, submitted_body=prompt,
                  submitted_hash=hashlib.sha256(_bytes(prompt)).hexdigest())
    save(record)
    on_submit()
    try:
        response = client.request("POST", "/prompt", prompt)
        if not isinstance(response, dict) or response.get("prompt_id") != record["prompt_id"]:
            raise AmbiguousSubmission()
    except AmbiguousSubmission:
        record["state"] = "submission_unknown"
        save(record)
    except MediaError:
        record["terminal_received"] = True
        raise
    poll_job(record, client, cancel_event)


def normalize_openai_request(body, *, validate_request, allowed_sizes, default_size, default_model):
    if not isinstance(body, dict):
        raise ValueError("图片请求必须是对象。")
    allowed = {"request_id", "prompt", "negative_prompt", "model", "size", "n", "seed", "response_format"}
    if set(body) - allowed:
        raise ValueError("图片接口包含未知参数。")
    if body.get("response_format", "b64_json") != "b64_json":
        raise ValueError("本机图片接口只返回 b64_json，不发布公网图片地址。")
    size = body.get("size", default_size)
    if size not in allowed_sizes:
        raise ValueError("size 只支持 768 或 1024 的宽高组合。")
    width, height = map(int, size.split("x"))
    return validate_request({
        "request_id": body.get("request_id"), "prompt": body.get("prompt"),
        "negative_prompt": body.get("negative_prompt", ""), "workflow": body.get("model", default_model),
        "width": width, "height": height, "seed": body.get("seed"), "n": body.get("n", 1),
    })


def openai_response(result, *, read_output, clock):
    data = []
    if result.get("ok"):
        for item in result.get("outputs", []):
            data.append({"b64_json": base64.b64encode(read_output(item["id"])).decode("ascii")})
    return {"created": int(clock()), "data": data, "local_job": result}


