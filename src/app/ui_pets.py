"""An opt-in, local companion library. Preferences are separate from theme exports."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import threading

from ui_theme import _write

_LOCK = threading.Lock()
_FILE = 'ui_pets.json'
_SCOPES = ('default', 'openai', 'claude', 'gemini', 'deepseek', 'kimi', 'qwen', 'grok', 'glm', 'other')


def _empty():
    return {'settings': {'enabled': False, 'autoExpressions': True, 'size': 120, 'x': 1, 'y': 1, 'bindings': {}}, 'items': []}


def _path(root, key):
    if not isinstance(key, str) or not re.fullmatch('[0-9a-f]{32}', key):
        raise ValueError('角色编号无效。')
    return Path(root) / 'ui_pets' / (key + '.json')


def _settings(value):
    for name, low, high in (('x', 0, 1), ('y', 0, 1), ('size', 56, 240)):
        if type(value.get(name)) not in (int, float) or not low <= value[name] <= high:
            raise ValueError('角色位置或大小超出范围。')
    if not isinstance(value.get('enabled'), bool) or not isinstance(value.get('autoExpressions', True), bool):
        raise ValueError('显示选项无效。')
    bindings = value.get('bindings')
    if not isinstance(bindings, dict) or any(k not in _SCOPES or not isinstance(v, str) for k, v in bindings.items()):
        raise ValueError('模型与角色关联无效。')
    return {**{k: value[k] for k in ('enabled', 'x', 'y', 'size', 'bindings')},
            'autoExpressions': value.get('autoExpressions', True)}


def catalog(root):
    path = Path(root) / _FILE
    if not path.exists():
        return _empty()
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
        items = value['items']
        if not isinstance(items, list):
            raise ValueError
        for item in items:
            _path(root, item['id'])
            if not isinstance(item['name'], str) or item['kind'] not in ('codex', 'poses'):
                raise ValueError
        return {'items': items, 'settings': _settings(value['settings'])}
    except (ValueError, OSError, KeyError, TypeError, AttributeError, RecursionError):
        raise ValueError('角色库配置损坏，未覆盖原文件。') from None


def get(root, key):
    import theme_pet
    path = _path(root, key)
    try:
        if path.is_symlink() or path.stat().st_size > 34 * 1024 * 1024:
            raise ValueError
        content = path.read_bytes()
        if hashlib.sha256(content).hexdigest()[:32] != key:
            raise ValueError
        return theme_pet.normalize(json.loads(content))
    except (ValueError, OSError, RecursionError):
        raise ValueError('角色文件缺失或已改变，请重新导入。') from None


def update(root, body):
    import theme_pet
    with _LOCK:
        state = catalog(root)
        settings, items = state['settings'], state['items']
        keys = {item['id'] for item in items}
        settings.update({k: body[k] for k in ('enabled', 'autoExpressions', 'x', 'y', 'size') if k in body})
        _settings(settings)
        bindings = settings['bindings']
        remove = None
        if 'remove' in body:
            key = body['remove']
            remove = _path(root, key)
            if key not in keys or key in bindings.values():
                raise ValueError('请先解除模型与该角色的关联。')
            if remove.exists():
                get(root, key)  # Only remove unmodified copies belonging to this library.
            items[:] = [p for p in items if p['id'] != key]
        elif 'scope' in body:
            scope = body['scope']
            if scope not in _SCOPES:
                raise ValueError('未知的模型类型。')
            if 'pet' in body:
                pet = theme_pet.normalize(body['pet'])
                content = json.dumps(pet, ensure_ascii=False, sort_keys=True).encode('utf-8')
                key = hashlib.sha256(content).hexdigest()[:32]
                path = _path(root, key)
                if path.exists():
                    get(root, key)
                else:
                    _write(path, content)
                if key not in keys:
                    items.append({'id': key, 'name': pet['name'], 'kind': pet['kind']})
            else:
                key = body.get('id')
                if not isinstance(key, str) or (key and key not in keys):
                    raise ValueError('请选择已导入的角色。')
            if key:
                bindings[scope] = key
            else:
                bindings.pop(scope, None)
        _write(Path(root) / _FILE, json.dumps(state, ensure_ascii=False).encode('utf-8'))
        if remove:
            remove.unlink(missing_ok=True)
        return state
