"""Default model for new chats, kept in the data directory's settings.json.

settings.json may hold other keys; they are preserved on every write.
When no valid choice is saved (missing file, damaged JSON, or a source that
has since been removed or unconfigured), the default falls back to the
source marked as default, else the first configured source ("auto").

Only a choice saved through save() carries CHOSEN_KEY and counts as the
user's default ("user"), which new chats always start on. Older
default_provider/default_model values without the marker ("legacy") keep
their previous meaning: the initial selection when the page first loads.
"""
from __future__ import annotations

import json
import os
import uuid
from pathlib import Path

FILE_NAME = 'settings.json'
MAX_MODEL_CHARS = 200
CHOSEN_KEY = 'default_model_chosen'


def _configured(source: dict) -> bool:
    # Same rule /api/bootstrap has always used.
    return bool(source.get('configured', source.get('has_key', True)))


def _read(data_dir: Path) -> dict:
    try:
        value = json.loads((Path(data_dir) / FILE_NAME).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _write(data_dir: Path, settings: dict) -> None:
    target = Path(data_dir) / FILE_NAME
    temporary = target.with_name('settings-' + uuid.uuid4().hex + '.tmp')
    temporary.write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(temporary, target)


def preferences(data_dir):
    values = _read(data_dir)
    limit = values.get('parallel_limit')
    excluded = values.get('exclude_auto_sources')
    return {'parallel_limit': limit if type(limit) is int and limit > 0 else None,
            'exclude_auto_sources': sorted({item for item in excluded if isinstance(item, str) and item})
            if isinstance(excluded, list) else []}


def save_preferences(data_dir, body, sources):
    """Caller holds the app lock. Refuse stale edits made in another window."""
    if not isinstance(body, dict) or set(body) != {'previous', 'parallel_limit', 'exclude_auto_sources'}:
        raise ValueError('普通任务设置格式无效。')
    previous = preferences(data_dir)
    if body['previous'] != previous:
        raise ValueError('另一窗口已更新普通任务设置，请刷新页面后重试。')
    limit, excluded = body['parallel_limit'], body['exclude_auto_sources']
    if limit is not None and (type(limit) is not int or limit < 1):
        raise ValueError('并发上限请留空或填正整数。')
    known = {s['id'] for s in sources} | set(previous['exclude_auto_sources'])
    if not isinstance(excluded, list) or any(not isinstance(k, str) or k not in known for k in excluded):
        raise ValueError('排除列表包含无效的模型来源，请刷新后重试。')
    settings = _read(data_dir)
    for key, value in (('parallel_limit', limit), ('exclude_auto_sources', sorted(set(excluded)))):
        if value:
            settings[key] = value
        else:
            settings.pop(key, None)
    _write(data_dir, settings)
    return preferences(data_dir)


def _automatic(sources: list) -> dict:
    configured = [s for s in sources if isinstance(s, dict) and _configured(s)]
    source = next((s for s in configured if s.get('default')), next(iter(configured), {}))
    return {'provider': source.get('id', ''), 'model': source.get('model', '') or '', 'source': 'auto'}


def _picker_id(source, wanted=''):
    if not _configured(source) or source.get('picker_unavailable'):
        return ''
    if not source.get('picker_filtered'):
        return wanted or source.get('model', '')
    rows = source.get('models', [])
    for row in rows:
        if wanted == row['id'] or wanted in (row.get('effort_variants') or {}).values():
            return row['id']
    if (not rows and source.get('builtin') and source.get('models_loaded') is False
            and wanted and wanted == source.get('model')):
        import providers
        initial = providers.picker_catalog(source, [providers.model_metadata(wanted)])
        if initial:
            return initial[0]['id']
    return ''


def effective(data_dir: Path, sources: list) -> dict:
    """The default to use now: {'provider', 'model', 'source': 'user'|'legacy'|'auto'}."""
    saved = _read(data_dir)
    excluded = saved.get('exclude_auto_sources')
    if isinstance(excluded, list) and excluded:
        sources = [s for s in sources if isinstance(s, dict) and s.get('id') not in excluded]
    provider, model = saved.get('default_provider'), saved.get('default_model')
    if isinstance(provider, str) and isinstance(model, str) and model.strip():
        source = next((s for s in sources if isinstance(s, dict) and s.get('id') == provider), None)
        selected = _picker_id(source, model) if source else ''
        if selected:
            # Legacy agy defaults may carry the effort in the native ID. The
            # picker renders its family, but new unattended runs still need the
            # exact saved route until the user chooses a new default.
            return {'provider': provider, 'model': model, 'source': 'user' if saved.get(CHOSEN_KEY) is True else 'legacy'}
    if any(s.get('picker_filtered') for s in sources):
        # Prefer the saved source when only its default model lost eligibility.
        for source in sorted(sources, key=lambda s: (s.get('id') != provider, not s.get('default'))):
            if not _configured(source) or source.get('picker_unavailable'):
                continue
            selected = _picker_id(source, source.get('model'))
            rows = source.get('models', [])
            if selected or rows:
                return {'provider': source['id'], 'model': selected or rows[0]['id'], 'source': 'auto'}
        return {'provider': '', 'model': '', 'source': 'auto'}
    return _automatic(sources)


def save(data_dir: Path, value, sources: list) -> dict:
    """Store {'provider','model'}; an empty provider and model clears back to auto."""
    if not isinstance(value, dict):
        raise ValueError('默认模型设置格式无效。')
    provider, model = value.get('provider', ''), value.get('model', '')
    if not isinstance(provider, str) or not isinstance(model, str):
        raise ValueError('默认模型设置格式无效。')
    provider, model = provider.strip(), model.strip()
    settings = _read(data_dir)
    if not provider and not model:
        settings.pop('default_provider', None)
        settings.pop('default_model', None)
        settings.pop(CHOSEN_KEY, None)
        _write(data_dir, settings)
        return effective(data_dir, sources)
    source = next((s for s in sources if isinstance(s, dict) and s.get('id') == provider), None)
    if source is None:
        raise ValueError('找不到这个模型来源。')
    if provider in preferences(data_dir)['exclude_auto_sources']:
        raise ValueError('此来源已排除自动选择，请先在设置 → 常规取消排除。')
    if not _configured(source):
        raise ValueError('请先连接这个模型来源，再设为默认。')
    if not model or len(model) > MAX_MODEL_CHARS or '*' in model or any(ord(c) < 32 for c in model):
        raise ValueError('请提供可调用的精确模型名。')
    if source.get('picker_filtered') and not _picker_id(source, model):
        raise ValueError('请选择当前目录里可用的 Agent 模型。')
    settings['default_provider'], settings['default_model'] = provider, model
    settings[CHOSEN_KEY] = True
    _write(data_dir, settings)
    return effective(data_dir, sources)
