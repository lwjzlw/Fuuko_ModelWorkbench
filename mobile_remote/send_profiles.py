"""User-initiated USB handoff from desktop MW to the paired Android app.

The GUI lists public API metadata. It never accepts a CLI secret, sends a CLI
login, or offers an HTTP endpoint. Credential resolution follows the user's
confirmation, APK check and a fresh paired-phone proof, in that order.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import socket
import struct
import subprocess
import sys
import threading
from queue import Empty, Queue
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

HERE = Path(__file__).resolve().parent
MOBILE_RELEASES = 'https://github.com/lwjzlw/Fuuko_ModelWorkbench_Mobile/releases'
INFO = b'MW/phone-profiles/v1'
PROOF = b'MW/phone-proof/v1'
ADDRESS = 'localabstract:mw.mobile.profiles.v1'
PROTOCOLS = {'responses': 'responses', 'chat_completions': 'chat'}
PACKAGE = 'io.github.fuuko.mw'


class Rejected(Exception):
    """Only pass fixed, user-facing text to this exception."""


def supported(row):
    try:
        url = row['base_url']
        u = urlsplit(url)
        return (row.get('kind', 'api') == 'api' and not row.get('api_source_id')
                and row['protocol'] in PROTOCOLS and row['auth']['mode'] == 'bearer'
                and not row.get('headers') and row.get('label', '').strip()
                and len(row['label']) <= 100 and row['label'].isprintable()
                and url.startswith('https://') and u.hostname not in (None, '', 'localhost', '::1')
                and not u.hostname.startswith('127.') and not u.query and not u.fragment
                and u.username is None and u.password is None and '\\' not in url
                and not re.search(r'[\s?#]', url) and u.port != 0)
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


def model_ids(row):
    models = [m['id'] if isinstance(m, dict) and 'id' in m else m for m in row.get('models', [])]
    return list(dict.fromkeys(m for m in [row.get('model'), *models]
                              if isinstance(m, str) and re.fullmatch(r'[a-zA-Z0-9._:/+-]{1,160}', m)))


def resolve(row, model, registry):
    current = registry.get_provider(row['id'])
    if (not supported(current) or model not in model_ids(current)
            or any(current.get(k) != row.get(k)
                   for k in ('label', 'id', 'base_url', 'auth', 'headers', 'protocol', 'api_source_id'))):
        raise Rejected('来源有变化，请重新打开窗口核对。')
    key = registry.get_key(row['id'], expected=current)
    if not isinstance(key, str) or not re.fullmatch('[!-~]{1,8192}', key):
        raise Rejected('所选来源的密钥不可用。')
    return [{'name': row['label'], 'model': model, 'baseUrl': row['base_url'],
             'protocol': PROTOCOLS[row['protocol']], 'key': key}]


def read_exact(stream, length):
    data = bytearray()
    while len(data) < length:
        part = stream.recv(length - len(data))
        if not part:
            raise EOFError
        data.extend(part)
    return bytes(data)


def exchange(stream, token, load_selection):
    if len(token) < 32:
        raise Rejected('请先配对手机上的 Workstation。')
    client = os.urandom(32)
    stream.sendall(client)
    challenge = client + read_exact(stream, 32)
    proof = read_exact(stream, 32)
    if not hmac.compare_digest(proof, hmac.digest(token, PROOF + challenge, 'sha256')):
        raise Rejected('手机配对不符，未读取 API 密钥。')
    secret = HKDF(algorithm=hashes.SHA256(), length=32, salt=challenge, info=INFO).derive(token)
    nonce = os.urandom(12)
    payload = json.dumps(load_selection(), ensure_ascii=False).encode('utf-8')
    frame = nonce + AESGCM(secret).encrypt(nonce, payload, INFO + challenge)
    if len(frame) > 65536:
        raise Rejected('来源太大，未发送。')
    try:
        stream.sendall(struct.pack('>I', len(frame)) + frame)
        if read_exact(stream, 1) != b'\x01':
            raise EOFError
    except (OSError, EOFError):
        raise Rejected('未收到保存回执。请查看手机，已有同名来源时不会覆盖。') from None


def adb(*args, serial=None):
    target = ['-s', serial] if serial else ['-d']
    result = subprocess.run(['adb', *target, *args], capture_output=True, timeout=12,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if result.returncode:
        raise Rejected('请连接一台 USB 手机，确认已授权调试并安装统一版 MW。')
    return result.stdout.decode('utf8', 'replace').strip()


def phone():
    serial = adb('get-serialno')
    if not re.fullmatch(r'[A-Za-z0-9_.-]{3,120}', serial) or serial == 'unknown':
        raise Rejected('无法核对 USB 手机。')
    return serial, adb('shell', 'getprop', 'ro.product.model', serial=serial)


def verify_package(serial):
    import urllib.request
    info = adb('shell', 'dumpsys', 'package', PACKAGE, serial=serial)
    versions = set(re.findall(r'(?m)^\s*versionName=(\d{1,6}\.\d{1,6}\.\d{1,6})\s*$', info))
    if len(versions) != 1:
        raise Rejected('未找到可验证的 MW 手机公开版。')
    version = versions.pop()
    installed = adb('shell', 'pm', 'path', PACKAGE, serial=serial).removeprefix('package:')
    if not re.fullmatch(r'/data/app/(?:~~[-=A-Za-z0-9_]+/)?' + re.escape(PACKAGE)
                        + r'-[-=A-Za-z0-9_]+/base\.apk', installed):
        raise Rejected('手机安装包位置无效。')
    apk = f'MW-Mobile-{version}.apk'
    url = f'{MOBILE_RELEASES}/download/v{version}/{apk}.sha256'

    class AssetsOnly(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            parsed = urlsplit(newurl)
            if (parsed.scheme != 'https' or parsed.hostname not in
                    ('github.com', 'release-assets.githubusercontent.com', 'objects.githubusercontent.com')
                    or parsed.username is not None or parsed.port not in (None, 443)):
                raise ValueError()
            return super().redirect_request(req, fp, code, msg, headers, newurl)
    try:
        with urllib.request.build_opener(AssetsOnly()).open(url, timeout=10) as response:
            line = response.read(513).decode('ascii').strip()
        match = re.fullmatch(r'([0-9a-f]{64})  ' + re.escape(apk), line)
        if not match:
            raise ValueError()
    except Exception:
        raise Rejected('未能从 GitHub 核验该版本的发布清单，请检查网络与版本。') from None
    if adb('shell', 'sha256sum', installed, serial=serial).split()[0] != match[1]:
        raise Rejected('实际安装包与手机公开版校验值不符。')


def transfer(device, token_loader, load_selection):
    if phone() != device:
        raise Rejected('连接的设备有变化，请重新打开窗口。')
    serial = device[0]
    verify_package(serial)
    port = int(adb('forward', 'tcp:0', ADDRESS, serial=serial))
    try:
        with socket.create_connection(('127.0.0.1', port), timeout=8) as stream:
            exchange(stream, token_loader(), load_selection)
    finally:
        try:
            adb('forward', '--remove', f'tcp:{port}', serial=serial)
        except Exception:
            raise Rejected('未能清理 USB 转发，请检查 adb forward --list 和手机保存结果。') from None


def main():
    import tkinter as tk
    from tkinter import ttk
    if str(HERE.parent) not in sys.path:
        sys.path.insert(0, str(HERE.parent))
    import mw
    import mw_paths  # noqa: F401
    import remote_paths

    root = tk.Tk()
    root.title('MW · 传送 API 来源')
    root.resizable(False, False)
    root.option_add('*Font', ('Microsoft YaHei UI', 10))
    panel = ttk.Frame(root, padding=22)
    panel.pack(fill='both', expand=True)
    def line(msg, **opts):
        label = ttk.Label(panel, text=msg, **opts)
        label.pack(anchor='w', pady=4)
        return label
    line('传送 API 来源', font=('Microsoft YaHei UI', 15, 'bold'))
    try:
        client = mw.Client(mw.default_data_dir(), autostart=False)
        rows = [r for r in client.bootstrap()['providers'] if r.get('has_key') and r.get('configured')
                and supported(r) and model_ids(r)]
        device = phone()
        if not rows:
            raise Rejected()
    except Exception:
        line('请启动 MW，检查 HTTPS API 来源和 USB 连接后重试。')
        root.mainloop()
        return
    line('USB 手机  ' + device[1] + '  ·  尾号 ' + device[0][-4:])
    line('点击发送后将联网核验手机公开版的 GitHub 校验值。')
    line('在手机 Mobile 设置里点「从电脑接收」，然后在这里确认。')
    line('仅传所选 API 来源、模型和密钥。手机会加密保存，不覆盖已有来源。')
    source = ttk.Combobox(panel, state='readonly', width=56, values=[
        f"{i+1}. {r['label']}   ·   {urlsplit(r['base_url']).netloc}" for i, r in enumerate(rows)])
    source.pack(pady=(12, 5), fill='x')
    models = ttk.Combobox(panel, state='readonly', width=56)
    models.pack(pady=5, fill='x')

    def select(_=None):
        row = rows[source.current()]
        ids = model_ids(row)
        models.configure(values=ids)
        models.current(ids.index('gpt-6.3-astra') if 'gpt-6.3-astra' in ids else 0)
    source.bind('<<ComboboxSelected>>', select)
    source.current(next((i for i, r in enumerate(rows) if r['protocol'] == 'responses'
                         and r.get('vendor') == 'Sub2API' and 'gpt-6.3-astra' in model_ids(r)), 0))
    select()
    status = line('请核对手机和来源。使用手机 API 会消耗该来源的额度。', wraplength=495)
    results = Queue()
    def send(row, model):
        def selection():
            import providers
            providers.configure(mw.default_data_dir())
            return resolve(row, model, providers)
        def paired():
            return (remote_paths.state_dir() / 'access-token.txt').read_bytes().strip()
        try:
            transfer(device, paired, selection)
            results.put((True, '手机已加密保存。可在 Mobile 设置中获取模型列表。'))
        except Rejected as error:
            results.put((False, str(error)))
        except Exception:
            results.put((False, '未完成。请在手机重新点「从电脑接收」，并核对连接和配对。'))
    def finish():
        try:
            ok, msg = results.get_nowait()
        except Empty:
            root.after(150, finish)
            return
        status.configure(text=msg)
        root.protocol('WM_DELETE_WINDOW', root.destroy)
        if ok:
            action.configure(text='完成', command=root.destroy, state='normal')
            root.title('MW · 手机已保存 API 来源')
        else:
            root.title('MW · 未确认保存，请检查手机')
            source.configure(state='readonly')
            models.configure(state='readonly')
            action.configure(state='normal')
    def confirm():
        row, model = rows[source.current()], models.get()
        for widget in (source, models, action):
            widget.configure(state='disabled')
        root.protocol('WM_DELETE_WINDOW', lambda: None)
        root.title('MW · 正在验证手机')
        status.configure(text='正在核对安装包和配对…')
        threading.Thread(target=send, args=(row, model), daemon=True).start()
        root.after(150, finish)
    action = ttk.Button(panel, text='发送到手机', command=confirm)
    action.pack(anchor='e', pady=(12, 0))
    root.attributes('-topmost', True)
    root.after(1500, lambda: root.attributes('-topmost', False))
    root.mainloop()


if __name__ == '__main__':
    main()
