"""LaoZhang personal access credential and shared local alert setting.

No chat provider, model key, server connection or database is needed by the CLI.
"""
from __future__ import annotations

from functools import cache
import json
import os
from pathlib import Path
import re
import uuid

import local_settings

SOURCE_ID = 'laozhang_image_quota'
ORIGIN = 'https://api.laozhang.ai'
DEFAULT_IMAGES = 50
MAX_IMAGES = 1_000_000


@cache
def _services():
    from ai_platform_bridge import load_platform
    load_platform()
    from ai_platform.tools import services
    return services


def _credential(data_dir):
    return local_settings.tool_services_dir(data_dir).absolute() / 'credentials' / 'laozhang-usage.dpapi'


def revision(data_dir):
    """A cheap cache binding. Discovery never decrypts a credential."""
    if data_dir is None:
        return None
    try:
        path = _credential(data_dir)
        if path.is_file():
            stat = _services()._safe_path(path).stat()
            return [stat.st_mtime_ns, stat.st_size, stat.st_ino]
    except Exception:
        # An unavailable optional tool must not break startup or unrelated cards.
        return None
    return None


def _publish(path, content, *, replace):
    services = _services()
    services._safe_path(path)
    if not replace and path.exists():
        raise ValueError('已有老张用量凭据，未覆盖。')
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    stream = temporary.open('xb')
    try:
        with stream:
            stream.write(content)
        services._safe_path(path)
        # Current-user DPAPI runs on Windows, where rename refuses overwrites.
        (os.replace if replace else os.rename)(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _validated(raw):
    if not re.fullmatch(rb'nap_[A-Za-z0-9_-]{12,4092}', raw):
        raise ValueError('个人访问令牌格式无效。')
    return raw


def import_file(data_dir, file):
    """One-shot, create only. Never use argv, stdout or a temporary file for plaintext."""
    with Path(file).open('rb') as stream:
        raw = stream.read(4102)
    if len(raw) >= 4102:
        raise ValueError('读取失败。')
    raw = _validated(raw.removeprefix(b'\xef\xbb\xbf').rstrip(b'\r\n'))
    services = _services()
    path = _credential(data_dir)
    encrypted = services._crypt(raw, True)
    if services._crypt(encrypted, False) != raw:
        raise ValueError('加密验证失败。')
    _publish(path, encrypted, replace=False)
    if read_token(data_dir).encode('ascii') != raw:
        raise ValueError('读回验证失败。')


def read_token(data_dir):
    services = _services()
    with services._safe_path(_credential(data_dir)).open('rb') as stream:
        return _validated(services._crypt(stream.read(65537), False)).decode('ascii')


def _settings_path(data_dir):
    return local_settings.tool_services_dir(data_dir).absolute() / 'laozhang-quota.json'


def _valid_threshold(value):
    return type(value) is int and 1 <= value <= MAX_IMAGES


def threshold(data_dir):
    try:
        path = _settings_path(data_dir)
        if path.is_file():
            with _services()._safe_path(path).open('rb') as stream:
                doc = json.loads(stream.read(1024))
            value = doc.get('threshold_images') if isinstance(doc, dict) else None
            if _valid_threshold(value):
                return value
    except Exception:
        pass
    return DEFAULT_IMAGES


def save_threshold(data_dir, value):
    if not _valid_threshold(value):
        raise ValueError('提醒张数须为 1 至 1000000 的整数。')
    if revision(data_dir) is None:
        raise ValueError('请先导入老张用量凭据。')
    try:
        content = json.dumps({'threshold_images': value}).encode('ascii')
        _publish(_settings_path(data_dir), content, replace=True)
    except Exception:
        raise ValueError('无法保存提醒张数，请检查工具服务目录权限。') from None
