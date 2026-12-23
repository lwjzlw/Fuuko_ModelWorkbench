"""Offline worker for desktop_handover_ui.test.cjs. Only emits public fixture events."""
import json
from pathlib import Path
import subprocess
import sys
import time


def emit(kind, **fields):
    print(json.dumps(dict(type=kind, **fields)), flush=True)


def wait_for(marker):
    deadline = time.monotonic() + 75
    while not marker.exists():
        if time.monotonic() > deadline:
            raise TimeoutError(marker.name)
        time.sleep(.03)


if __name__ == "__main__":
    request = json.load(sys.stdin)
    data = Path(request["data_dir"])
    emit("text", text="已核对需要接管的任务。", segment={"final": False, "seq": 1, "step": 1, "saved": False})
    emit("delta", text="升级前")
    emit("delta", text="第一段，")
    wait_for(data / "restart")
    # Trigger the update from the worker being handed over, just like a model
    # invoking the launcher. Never inherit the run journal as launcher stdout.
    launcher = subprocess.Popen([sys.executable, "-B", str(Path(__file__).resolve().parents[1] / "Launch.pyw"),
                                 "--serve", "--data-dir", str(data)], stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    wait_for(data / "continue")
    emit("delta", text="升级后")
    emit("delta", text="第二段。")
    if launcher.wait(timeout=45) != 0:
        raise RuntimeError("launcher failed")
    (data / "launched").touch()
    # Keep the preview on screen until the test has checked it. An authoritative
    # result could otherwise hide a missing or duplicated delta during replay.
    wait_for(data / "finish")
    inbox = data / "run-inbox" / request["run_id"]
    notes = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(inbox.glob("*.json"))]
    emit("input_ack", ids=[note["id"] for note in notes])
    emit("result", text="接管完成，共收到 %d 条补充。" % len(notes))
