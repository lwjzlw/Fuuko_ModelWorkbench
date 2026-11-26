"""Start/status/stop the dedicated API 36 MW test device; never select a phone."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import time

ROOT = Path(__file__).resolve().parents[2]
import sys  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import remote_paths  # noqa: E402
SDK = remote_paths.android_sdk() or Path('android-sdk-not-configured')
AVD_HOME = remote_paths.android_avd_home() or Path('android-avd-not-configured')
AVD = 'mw_android16'
SERIAL = 'emulator-5582'
PORT = 5582


def environment():
    env = os.environ.copy()
    env.update(ANDROID_HOME=str(SDK), ANDROID_SDK_ROOT=str(SDK),
               ANDROID_AVD_HOME=str(AVD_HOME))
    return env


def adb(*args, check=True, timeout=20):
    result = subprocess.run([str(SDK / 'platform-tools/adb.exe'), '-s', SERIAL, *args],
                            env=environment(), text=True, encoding='utf-8', errors='replace',
                            capture_output=True, timeout=timeout,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if check and result.returncode:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip())
    return result


def target_identity():
    state = adb('get-state', check=False)
    if state.returncode:
        return None
    result = adb('emu', 'avd', 'name', check=False)
    if result.returncode:
        return None
    name = next((line.strip() for line in result.stdout.splitlines()
                 if line.strip() and line.strip() != 'OK'), '')
    if not name:
        return None
    if name != AVD:
        raise RuntimeError(f'{SERIAL} belongs to {name!r}, refusing to operate on it')
    return name


def status():
    if not target_identity():
        occupied = occupied_ports()
        return dict(avd=AVD, serial=SERIAL, running=None if occupied else False,
                    adb_ready=False, occupied_ports=occupied)
    prop = lambda name: adb('shell', 'getprop', name).stdout.strip()
    return dict(avd=AVD, serial=SERIAL, running=True,
                boot_completed=prop('sys.boot_completed') == '1',
                android=prop('ro.build.version.release'), api=prop('ro.build.version.sdk'),
                size=adb('shell', 'wm', 'size', check=False).stdout.strip(),
                density=adb('shell', 'wm', 'density', check=False).stdout.strip())


def occupied_ports():
    occupied = []
    for port in (PORT, PORT + 1):
        with socket.socket() as sock:
            if sock.connect_ex(('127.0.0.1', port)) == 0:
                occupied.append(port)
    return occupied


def check_ports():
    # Never kill a process merely because it owns this port.
    occupied = occupied_ports()
    if occupied:
        raise RuntimeError(f'Ports {occupied} are occupied; no process was stopped')


def start(show=False, wait_seconds=240):
    if target_identity():
        deadline = time.monotonic() + wait_seconds
        while time.monotonic() < deadline:
            info = status()
            if info.get('boot_completed') and info.get('api') == '36':
                if show:
                    info['window_note'] = 'Already running. If headless, stop it before starting with --show.'
                return info
            if info.get('api') not in (None, '', '36'):
                raise RuntimeError(f'Expected API 36, got {info}')
            time.sleep(2)
        raise RuntimeError('Existing dedicated emulator did not finish booting')
    check_ports()
    if not (AVD_HOME / f'{AVD}.avd/config.ini').is_file():
        raise RuntimeError(f'Missing dedicated AVD: {AVD_HOME / AVD}')
    log_root = ROOT / 'work/android-emulator-runs'
    log_root.mkdir(parents=True, exist_ok=True)
    run_dir = log_root / time.strftime('%Y%m%d-%H%M%S')
    run_dir.mkdir()
    command = [str(SDK / 'emulator/emulator.exe'), '-avd', AVD, '-port', str(PORT),
               '-gpu', 'swiftshader', '-no-audio', '-no-boot-anim',
               '-no-snapshot', '-timezone', 'Asia/Shanghai']
    if not show:
        command.append('-no-window')
    flags = (getattr(subprocess, 'DETACHED_PROCESS', 0)
             | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0))
    with (run_dir / 'stdout.log').open('wb') as out, (run_dir / 'stderr.log').open('wb') as err:
        proc = subprocess.Popen(command, env=environment(), stdin=subprocess.DEVNULL,
                                stdout=out, stderr=err, creationflags=flags)
    (run_dir / 'launch.json').write_text(json.dumps(dict(
        avd=AVD, serial=SERIAL, pid=proc.pid, command=command), indent=2), encoding='utf-8')
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f'Emulator exited ({proc.returncode}); logs: {run_dir}')
        if target_identity():
            info = status()
            if info['boot_completed']:
                if info['api'] != '36':
                    raise RuntimeError(f'Expected API 36, got {info}; no app installed')
                info['logs'] = str(run_dir)
                return info
        time.sleep(2)
    raise RuntimeError(f'Boot timeout; emulator left intact. Check status/logs: {run_dir}')


def stop():
    if not target_identity():
        check_ports()
        return dict(avd=AVD, running=False, stopped=False)
    adb('emu', 'kill')
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if not occupied_ports():
            return dict(avd=AVD, running=False, stopped=True)
        time.sleep(1)
    raise RuntimeError('Dedicated emulator has not exited yet; no global process kill attempted')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['start', 'status', 'stop'])
    parser.add_argument('--show', action='store_true', help='Show the interactive emulator window')
    parser.add_argument('--wait-seconds', type=int, default=240)
    args = parser.parse_args()
    result = start(args.show, args.wait_seconds) if args.action == 'start' else (
        stop() if args.action == 'stop' else status())
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
