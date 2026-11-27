"""ConPTY sidecar. The parent attaches this process to its Job before sending argv."""
import json
import os
from pathlib import Path
import subprocess
import sys
import threading


def send(**event):
    sys.stdout.buffer.write(json.dumps(event, ensure_ascii=True).encode('ascii') + b'\n')
    sys.stdout.buffer.flush()


def main():
    try:
        from winpty import PTY
    except ImportError:
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'vendor' / 'terminal'))
        from winpty import PTY
    config = json.loads(sys.stdin.buffer.readline())
    command = config['command']
    pty = PTY(config['cols'], config['rows'])
    environment = '\0'.join(f'{k}={v}' for k, v in sorted(config['env'].items())) + '\0'
    argv = ' ' + subprocess.list2cmdline(command[1:]) if len(command) > 1 else None
    pty.spawn(command[0], cwd=config['cwd'], env=environment, cmdline=argv)
    send(ready=True)

    def input_loop():
        try:
            for raw in sys.stdin.buffer:
                event = json.loads(raw)
                if 'text' in event:
                    pty.write(event['text'])
                else:
                    pty.set_size(event['cols'], event['rows'])
        except Exception:
            pass
        os._exit(0)

    threading.Thread(target=input_loop, daemon=True).start()
    while True:
        try:
            data = pty.read(blocking=True)
        except Exception:
            if pty.isalive():
                raise
            break
        if data:
            send(text=data)
        if not data and (pty.iseof() or not pty.isalive()):
            break
    send(exit=pty.get_exitstatus())


if __name__ == '__main__':
    try:
        main()
    except ImportError:
        send(error='当前 Windows Python 缺少匹配的 pywinpty。请为运行 MW 的 Python 安装 pywinpty。')
    except Exception as error:
        send(error='原生终端未能运行（' + type(error).__name__ + '）。')
    os._exit(0)
