"""llama.cpp router protocol and polling with explicit host dependencies.

This module owns no configuration, process handles, storage or resource locks.
The host validates model targets and owns engine launch/stop and GPU scheduling.
"""
from __future__ import annotations

from pathlib import Path
from urllib.parse import quote
import urllib.error



def server_command(executable, preset, *, port, idle_seconds) -> list[str]:
    return [str(executable), "--models-preset", str(preset), "--models-max", "1",
            "--host", "127.0.0.1", "--port", str(port),
            # 默认 * 会让任意网页读到本机模型的回复；只允许本机来源
            "--cors-origins", "localhost",
            "--no-models-autoload",  # 常规对话请求不绕过控制台预检来加载另一模型。
            "--sleep-idle-seconds", str(idle_seconds)]


def registered_server(record, *, pid_alive, process_exe) -> dict | None:
    """控制台登记的 llama-server；PID 已退出或路径对不上时返回 None。"""
    if not isinstance(record, dict) or not isinstance(record.get("pid"), int):
        return None
    if not pid_alive(record["pid"]):
        return None
    exe = process_exe(record["pid"])
    if not exe or Path(exe).resolve() != Path(record.get("exe", "")).resolve():
        return None
    return record


def router_models(url, *, request_json) -> list[dict] | None:
    try:
        data = request_json(url + "/models", timeout=1.5)
    except (urllib.error.URLError, OSError, ValueError):
        return None
    out = []
    for item in data.get("data", []):
        status = item.get("status") or {}
        out.append({"id": item.get("id"), "status": status.get("value", "unknown"), "failed": bool(status.get("failed"))})
    return out


def load_model(mode_id, name, url, *, request_json, models_provider, monotonic, sleep, log,
               timeout: float = 240) -> None:
    log(f"加载参数模式 {name}（{mode_id}）……")
    # router 的卸载是异步的：旧模型还没退干净时 load 会返回 500 "model limit reached"，等一会儿重试
    retry_until = monotonic() + 30
    while True:
        try:
            request_json(url + "/models/load", {"model": mode_id}, timeout=15)
            break
        except urllib.error.HTTPError as exc:
            with exc:
                detail = exc.read().decode("utf-8", "replace")
            if "model limit reached" not in detail or monotonic() > retry_until:
                raise RuntimeError(f"llama-server 拒绝加载：HTTP {exc.code} {detail[:200]}") from None
            sleep(1)
    deadline = monotonic() + timeout
    reported = 0
    while monotonic() < deadline:
        models = {m["id"]: m for m in (models_provider() or [])}
        state = models.get(mode_id, {})
        if state.get("status") == "loaded":
            log(f"{name} 已加载。")
            return
        if state.get("failed"):
            raise RuntimeError(f"{name} 加载失败，看日志（多半是显存或提交内存不够）。")
        elapsed = int(timeout - (deadline - monotonic()))
        if elapsed >= reported + 5:
            log(f"仍在加载 {name}，已等待 {elapsed} 秒。")
            reported = elapsed
        sleep(1)
    raise RuntimeError(f"{name} {int(timeout)} 秒内没有加载完。")


def wait_idle(url, *, models_provider, request_json, monotonic, sleep, log, wait: float = 120) -> None:
    """先确认现有请求结束；不能读取状态时保留当前服务。"""
    deadline = monotonic() + wait
    reported = False
    while True:
        models = models_provider()
        if models is None:
            raise RuntimeError("无法确认模型是否空闲，已保留服务。请检查服务状态后重试。")
        processing = []
        for model in models:
            if model["status"] == "loading":
                processing.append(model["id"])
            elif model["status"] == "loaded":
                try:
                    slots = request_json(url + "/slots?model=" + quote(model["id"]) + "&autoload=false")
                except (OSError, ValueError) as exc:
                    raise RuntimeError("无法确认正在进行的请求，已保留当前模型。") from exc
                if (not isinstance(slots, list) or not slots
                        or any(not isinstance(slot, dict) or type(slot.get("is_processing")) is not bool
                               for slot in slots)):
                    raise RuntimeError("无法识别模型任务状态，已保留当前模型。")
                if any(slot.get("is_processing") for slot in slots):
                    processing.append(model["id"])
        if not processing:
            return
        if not reported:
            log("等待当前模型任务完成：" + "、".join(processing))
            reported = True
        if monotonic() >= deadline:
            raise RuntimeError("模型仍有任务，未卸载。任务结束后可重试。")
        sleep(1)


def unload_all(url, *, models_provider, request_json, wait_idle, monotonic, sleep, log,
               wait: float = 30) -> None:
    """卸载全部模型，并等到 router 里不再有已加载/加载中的实例（卸载是异步的）。"""
    busy = ("loaded", "loading", "sleeping")
    models = models_provider()
    if models is None:
        raise RuntimeError("模型状态查询失败，没有确认卸载。")
    targets = [m for m in models if m["status"] in busy]
    if targets:
        wait_idle()
    for model in targets:
        try:
            request_json(url + "/models/unload", {"model": model["id"]}, timeout=15)
            log(f"正在卸载 {model['id']}……")
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise RuntimeError(f"卸载 {model['id']} 失败：{exc}") from exc
    if not targets:
        return
    deadline = monotonic() + wait
    while monotonic() < deadline:
        current = models_provider()
        if current is None:
            raise RuntimeError("卸载后状态查询失败，尚未确认资源释放。")
        left = [m["id"] for m in current if m["status"] in busy]
        if not left:
            log("模型已卸载。")
            return
        sleep(0.5)
    raise RuntimeError(f"等了 {int(wait)} 秒仍未卸载完：{', '.join(left)}")


def remaining_children(children: list[dict], *, pid_alive, process_exe) -> list[dict]:
    """保留仍存活且身份一致/无法读取的进程；PID 已复用时不碰新进程。"""
    remaining = []
    for child in children:
        if not isinstance(child, dict) or not isinstance(child.get("pid"), int):
            continue
        if not pid_alive(child["pid"]):
            continue
        actual = process_exe(child["pid"])
        expected = child.get("exe")
        if not actual or not expected or Path(actual).resolve() == Path(expected).resolve():
            remaining.append({"pid": child["pid"], "exe": expected or ""})
    return remaining

