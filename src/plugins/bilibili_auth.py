"""Local Bilibili QR login. Cookies never cross the public HTTP/tool boundary."""
from __future__ import annotations

import base64
import hashlib
from http.cookies import SimpleCookie
import importlib
import json
import os
from pathlib import Path
import re
import struct
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zlib

import local_settings
from ai_platform_bridge import load_platform
load_platform()
from ai_platform.tools.services import _crypt, _safe_path
from ai_platform.control.resources import OperationLock

_LOCK = threading.RLock()
_SESSIONS = {}
_COOKIE_NAMES = ('SESSDATA', 'bili_jct', 'DedeUserID', 'DedeUserID__ckMd5', 'buvid3', 'buvid4')
_GENERATE = 'https://passport.bilibili.com/x/passport-login/web/qrcode/generate'
_POLL = 'https://passport.bilibili.com/x/passport-login/web/qrcode/poll'
_NAV = 'https://api.bilibili.com/x/web-interface/nav'
_LIMIT = 128 * 1024


def _path(data_dir):
    return _safe_path(Path(local_settings.tool_services_dir(data_dir)).absolute() / 'credentials' / 'bilibili.dpapi')


def _read_encrypted(path):
    try:
        with _safe_path(path).open('rb') as stream:
            raw = stream.read(65537)
        if not raw or len(raw) > 65536:
            raise ValueError('B 站登录凭据不可用，请重新扫码。')
        return raw
    except FileNotFoundError:
        return b''


def _fingerprint(path):
    return hashlib.sha256(_read_encrypted(path)).hexdigest()


def _valid_cookies(cookies):
    if not isinstance(cookies, dict) or not {'SESSDATA', 'bili_jct', 'DedeUserID'} <= cookies.keys():
        raise ValueError('B 站没有返回完整登录凭据，原登录状态保持。')
    if any(k not in _COOKIE_NAMES or not isinstance(v, str) or not v or len(v) > 8192
           or any(ord(c) < 33 or ord(c) > 126 or c in ';,\\"' for c in v) for k, v in cookies.items()):
        raise ValueError('B 站返回的登录凭据格式无效，原登录状态保持。')
    return cookies


def get_cookie(data_dir):
    """Internal trusted adapter only; never register this function as a model tool."""
    raw = _read_encrypted(_path(data_dir))
    if not raw:
        return ''
    try:
        cookies = _valid_cookies(json.loads(_crypt(raw, False).decode('utf-8')))
    except Exception:
        raise ValueError('B 站登录凭据不可用，请重新扫码。') from None
    return '; '.join(k + '=' + cookies[k] for k in _COOKIE_NAMES if k in cookies)


def public_status(data_dir):
    configured = _path(data_dir).is_file()
    return {'configured': configured, 'verified': False,
            'status': '已保存登录，请检查是否有效' if configured else '未登录；公开信息可直接读取'}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError('B 站接口发生重定向，已停止请求。')


def _request(url, cookie=''):
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != 'https' or parsed.netloc not in ('passport.bilibili.com', 'api.bilibili.com'):
        raise ValueError('B 站登录接口地址无效。')
    headers = {'User-Agent': 'Mozilla/5.0 ModelWorkbench Bilibili', 'Referer': 'https://www.bilibili.com/',
               'Accept': 'application/json', 'Accept-Encoding': 'identity'}
    if cookie:
        if parsed.netloc != 'api.bilibili.com':
            raise ValueError('登录凭据只能发送到 B 站数据接口。')
        headers['Cookie'] = cookie
    try:
        opener = urllib.request.build_opener(_NoRedirect())
        with opener.open(urllib.request.Request(url, headers=headers), timeout=15) as response:
            if response.status != 200:
                raise ValueError('B 站登录接口暂不可用。')
            raw = response.read(_LIMIT + 1)
            if len(raw) > _LIMIT:
                raise ValueError('B 站登录接口返回过大。')
            value = json.loads(raw)
            cookies = response.headers.get_all('Set-Cookie') or []
    except urllib.error.HTTPError as error:
        error.close()
        raise ValueError('B 站登录请求失败，请稍后重试。') from None
    except (OSError, urllib.error.URLError, json.JSONDecodeError, UnicodeError):
        raise ValueError('B 站登录请求失败，请稍后重试。') from None
    if url == _NAV and isinstance(value, dict) and value.get('code') == -101:
        return {'isLogin': False}, []
    if not isinstance(value, dict) or value.get('code') != 0:
        raise ValueError('B 站暂未接受登录请求，请稍后重试。')
    data = value.get('data') or {}
    if not isinstance(data, dict):
        raise ValueError('B 站登录接口响应格式无效。')
    return data, cookies


def _qr_image(url):
    vendor = Path(__file__).resolve().parents[2] / 'vendor' / 'bilibili'
    with _LOCK:
        sys.path.insert(0, str(vendor))
        try:
            qrcode = importlib.import_module('qrcode')
            if not Path(qrcode.__file__).resolve().is_relative_to(vendor.resolve()):
                raise ValueError('二维码组件来源不匹配，请重新启动工作台。')
        finally:
            sys.path.remove(str(vendor))
    qr = qrcode.QRCode(border=4, error_correction=qrcode.constants.ERROR_CORRECT_M)
    qr.add_data(url)
    qr.make(fit=True)
    matrix = qr.get_matrix()
    scale = max(2, 280 // len(matrix))
    side = len(matrix) * scale
    pixels = b''.join((b'\0' + b''.join((b'\0' if c else b'\xff') * scale for c in row)) * scale for row in matrix)
    def chunk(kind, data):
        return struct.pack('!I', len(data)) + kind + data + struct.pack('!I', zlib.crc32(kind + data) & 0xffffffff)
    png = b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('!2I5B', side, side, 8, 0, 0, 0, 0))
    png += chunk(b'IDAT', zlib.compress(pixels)) + chunk(b'IEND', b'')
    return 'data:image/png;base64,' + base64.b64encode(png).decode('ascii')


def _prune():
    now = time.monotonic()
    for key, item in list(_SESSIONS.items()):
        if item['expires'] < now:
            del _SESSIONS[key]


def start(data_dir):
    path = _path(data_dir)
    before = _fingerprint(path)
    data, _ = _request(_GENERATE)
    url, key = data.get('url'), data.get('qrcode_key')
    if not isinstance(url, str) or len(url) > 2048 or not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9_-]{8,256}', key):
        raise ValueError('B 站二维码响应无效。')
    parsed = urllib.parse.urlsplit(url)
    # Current web QR login moved its scan page to account.bilibili.com.
    # This URL is only encoded into the local QR image; HTTP/Cookie hosts above stay fixed.
    if parsed.scheme != 'https' or parsed.netloc not in ('passport.bilibili.com', 'account.bilibili.com'):
        raise ValueError('B 站二维码地址无效。')
    image = _qr_image(url)
    identity = uuid.uuid4().hex
    with _LOCK:
        _prune()
        if len(_SESSIONS) >= 8:
            raise ValueError('已有登录正在进行，请稍后重试。')
        _SESSIONS[identity] = {'path': str(path), 'before': before, 'key': key,
                               'expires': time.monotonic() + 180, 'polling': False, 'last_poll': 0}
    return {'session_id': identity, 'qr_image': image, 'expires_in': 180, 'state': 'waiting', 'status': '请用 B 站客户端扫码并确认登录'}


def _session(data_dir, identity):
    if not isinstance(identity, str) or not re.fullmatch('[a-f0-9]{32}', identity):
        raise ValueError('登录会话无效，请重新生成二维码。')
    item = _SESSIONS.get(identity)
    if item is None or item['path'] != str(_path(data_dir)):
        raise ValueError('登录会话已结束，请重新生成二维码。')
    return item


def poll(data_dir, identity):
    with _LOCK:
        item = _session(data_dir, identity)
        if item['expires'] < time.monotonic():
            del _SESSIONS[identity]
            return {'state': 'expired', 'status': '二维码已过期，原登录状态保持'}
        if item['polling'] or time.monotonic() - item['last_poll'] < 2:
            return {'state': 'waiting', 'status': '等待扫码或确认'}
        item.update(polling=True, last_poll=time.monotonic())
    try:
        data, headers = _request(_POLL + '?' + urllib.parse.urlencode({'qrcode_key': item['key']}))
        code = data.get('code')
        if code in (86101, 86090):
            return {'state': 'waiting' if code == 86101 else 'scanned', 'status': '等待扫码' if code == 86101 else '已扫码，请在 B 站客户端确认'}
        if code == 86038:
            with _LOCK:
                _SESSIONS.pop(identity, None)
            return {'state': 'expired', 'status': '二维码已过期，原登录状态保持'}
        if code != 0:
            raise ValueError('B 站登录尚未完成，原登录状态保持。')
        cookies = {}
        for header in headers:
            jar = SimpleCookie()
            try:
                jar.load(header)
            except Exception:
                continue
            for key, value in jar.items():
                if key in _COOKIE_NAMES:
                    cookies[key] = value.value
        _valid_cookies(cookies)
        encrypted = _crypt(json.dumps(cookies, ensure_ascii=True).encode('utf-8'), True)
        path = _path(data_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        lock = OperationLock(lambda: _safe_path(path.parent / '.bilibili.lock'))
        if not lock.acquire(blocking=False):
            raise ValueError('另一处正在更新 B 站登录，请稍后重试。')
        try:
            with _LOCK:
                if _SESSIONS.get(identity) is not item or item['expires'] < time.monotonic():
                    raise ValueError('登录已取消或过期，原登录状态保持。')
                if _fingerprint(path) != item['before']:
                    _SESSIONS.pop(identity, None)
                    raise ValueError('登录状态已在另一处更改，请重新扫码。')
                temporary = _safe_path(path.with_name('.bilibili-' + uuid.uuid4().hex + '.tmp'))
                try:
                    with temporary.open('xb') as stream:
                        stream.write(encrypted)
                        stream.flush()
                        os.fsync(stream.fileno())
                    os.replace(temporary, path)
                finally:
                    if temporary.exists():
                        temporary.unlink()
                del _SESSIONS[identity]
        finally:
            lock.release()
        return {'state': 'complete', 'configured': True, 'verified': False, 'status': '扫码完成，登录凭据已加密保存；可点击“检查登录”验证'}
    finally:
        with _LOCK:
            item['polling'] = False


def cancel(data_dir, identity):
    if not isinstance(identity, str) or not re.fullmatch('[a-f0-9]{32}', identity):
        raise ValueError('登录会话无效。')
    with _LOCK:
        if identity in _SESSIONS:
            _session(data_dir, identity)
            del _SESSIONS[identity]
    return public_status(data_dir)


def logout(data_dir):
    path = _path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = OperationLock(lambda: _safe_path(path.parent / '.bilibili.lock'))
    if not lock.acquire(blocking=False):
        raise ValueError('另一处正在更新 B 站登录，请稍后重试。')
    try:
        with _LOCK:
            for identity, item in list(_SESSIONS.items()):
                if item['path'] == str(path):
                    del _SESSIONS[identity]
            path.unlink(missing_ok=True)
    finally:
        lock.release()
    return {**public_status(data_dir), 'status': '已清除工作台保存的登录，不影响浏览器或 B 站客户端'}


def check(data_dir):
    cookie = get_cookie(data_dir)
    if not cookie:
        return public_status(data_dir)
    try:
        data, _ = _request(_NAV, cookie)
    except ValueError:
        return {**public_status(data_dir), 'status': '暂时无法验证登录；已保存凭据保持不变'}
    if type(data.get('isLogin')) is not bool:
        return {**public_status(data_dir), 'status': '登录检查响应无效；已保存凭据保持不变'}
    logged_in = data['isLogin']
    return {'configured': True, 'verified': True, 'logged_in': logged_in,
            'status': '登录有效' if logged_in else '登录已失效，请重新扫码'}


def action(data_dir, body):
    if not isinstance(body, dict) or set(body) - {'action', 'session_id'}:
        raise ValueError('B 站登录操作参数无效。')
    operation = body.get('action')
    if operation in ('start', 'check', 'logout') and 'session_id' not in body:
        return {'start': start, 'check': check, 'logout': logout}[operation](data_dir)
    if operation in ('poll', 'cancel'):
        return {'poll': poll, 'cancel': cancel}[operation](data_dir, body.get('session_id'))
    raise ValueError('B 站登录操作无效。')
