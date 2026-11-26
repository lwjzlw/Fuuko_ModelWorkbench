"""Per-turn reasoning effort: which levels a source/model offers, how a level is sent, and what was verified.

One selection ('' = follow the source or CLI setting) travels with a send request.
Executors differ:

- API sources map the level onto their own protocol field at request time
  (Anthropic ``output_config.effort``, Responses ``reasoning.effort``,
  Chat Completions ``reasoning_effort``); saved source options stay untouched.
- Claude Code / Codex / Kimi Code / DSH receive the level as a one-turn override
  of their CLI option (or, for DSH, of the source option it translates).
- agy encodes the tier in the model ID (``gemini-4-neon-high``); its control
  switches between sibling variants instead of sending a flag.

Every candidate level of the executor is offered (families known to lack
adjustable reasoning only offer levels with explicit evidence); untested ones are
marked unverified. A probe through ``/api/model/test`` records accepted and
rejected levels in ``<data_dir>/effort_catalog.json``; a successful real turn
records its explicitly known level as ``actual_use``. Verified levels are shown
as such and rejected ones are hidden. Nothing here asserts that an upstream
honours a level it accepted.
"""
import copy
import json
import os
import re
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

LEVELS = ('none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra')
LABELS = {'': '默认', 'none': '关闭', 'minimal': '最低', 'low': '低', 'medium': '中',
          'high': '高', 'xhigh': '超高', 'max': '极限', 'ultra': 'Ultra'}
CORE = ('low', 'medium', 'high')
CATALOG_NAME = 'effort_catalog.json'
CATALOG_LIMIT = 4000

EXECUTORS = {'anthropic': 'anthropic', 'responses': 'responses', 'chat_completions': 'chat_completions',
             'cli_claude': 'claude', 'cli_codex': 'codex', 'cli_kimi': 'kimi', 'cli_dsh': 'dsh', 'cli_agy': 'agy'}
EXECUTOR_LABELS = {'anthropic': 'Anthropic 接口', 'responses': 'OpenAI Responses 接口',
                   'chat_completions': 'Chat Completions 接口', 'claude': 'Claude Code', 'codex': 'Codex',
                   'kimi': 'Kimi Code', 'dsh': 'DSH', 'agy': 'agy'}
# Every level a probe may try per executor; only CORE is offered before a probe.
CANDIDATES = {
    'anthropic': ('low', 'medium', 'high', 'xhigh', 'max'),
    'claude': ('low', 'medium', 'high', 'xhigh', 'max'),
    'responses': ('none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra'),
    'codex': ('none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra'),
    'chat_completions': ('none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max'),
    'dsh': ('none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max'),
    'kimi': ('none', 'low', 'medium', 'high', 'max'),
}
# Model families that expose no adjustable reasoning (or are not chat models).
_NO_REASONING = re.compile(
    r'(?i)(^|[/_-])(gpt-4o|gpt-4\.1|gpt-3\.5|chatgpt-4o|claude-3|claude-haiku-4-5)'
    r'|image|tts|embedding|moderation|realtime|transcribe|whisper|dall-e|seedance|video|robotics|codex-auto-review')
AGY_TIERS = ('low', 'medium', 'high', 'xhigh', 'max')
_LOCK = threading.Lock()


def executor(item):
    return EXECUTORS.get((item or {}).get('protocol'), '') if isinstance(item, dict) else ''


def label(value):
    return LABELS.get(value, value)


def valid_value(value):
    return value == '' or value in LEVELS


# ------------------------------------------------------------------ catalog

def _catalog_path(data_dir):
    return Path(data_dir) / CATALOG_NAME


def load_catalog(data_dir):
    try:
        data = json.loads(_catalog_path(data_dir).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    entries = data.get('entries') if isinstance(data, dict) else None
    return entries if isinstance(entries, dict) else {}


def entry(catalog, provider, model):
    value = (catalog.get(provider) or {}).get(model) if isinstance(catalog, dict) else None
    return value if isinstance(value, dict) else {}


@contextmanager
def _catalog_file_lock(path):
    """Serialize read-modify-write across worker processes, not only threads."""
    lock_path = path.with_name(path.name + '.lock')
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open('a+b') as stream:
        locked = False
        try:
            if os.name == 'nt':
                import msvcrt
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
            locked = True
            yield
        finally:
            if locked:
                stream.seek(0)
                if os.name == 'nt':
                    import msvcrt
                    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def record(data_dir, provider, model, effort, result, *, origin='probe'):
    """Store one probe or actual-use outcome for an exact source, model and level."""
    if effort not in LEVELS:
        raise ValueError('推理强度无效。')
    if origin not in ('probe', 'actual_use'):
        raise ValueError('推理强度实测来源无效。')
    ok = isinstance(result, dict) and result.get('ok') is True
    usage = result.get('usage') if isinstance(result, dict) and isinstance(result.get('usage'), dict) else {}
    row = {'ok': ok, 'checked_at': time.strftime('%Y-%m-%dT%H:%M:%S%z'), 'origin': origin}
    if ok:
        reasoning = reasoning_tokens(usage)
        if reasoning is not None:
            row['reasoning_tokens'] = reasoning
        if isinstance(usage.get('output_tokens'), int):
            row['output_tokens'] = usage['output_tokens']
    else:
        row['error'] = str((result or {}).get('error') or '')[:300]
    path = _catalog_path(data_dir)
    with _LOCK, _catalog_file_lock(path):
        entries = load_catalog(data_dir)
        models = entries.setdefault(provider, {})
        models.setdefault(model, {})[effort] = row
        if sum(len(m) for m in entries.values()) > CATALOG_LIMIT:
            raise ValueError('推理强度实测记录过多。')
        temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
        try:
            temporary.write_text(json.dumps({'version': 1, 'entries': entries}, ensure_ascii=False, indent=1), encoding='utf-8')
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
    return row


_REJECTION = re.compile(r'(?i)\b(400|422)\b|invalid|unsupported|not support|not allowed|unknown|unrecognized|'
                        r'extra inputs|bad request|不支持|未公布|无效|参数或模型协议不匹配')
_TRANSIENT = re.compile(r'(?i)\b(408|429|500|502|503|504|529)\b|timeout|timed out|overloaded|rate limit|'
                        r'connection|超时|网关|限流|连接')


def looks_rejected(result):
    """True when a failed probe reads as the upstream rejecting the parameter, not a transient fault."""
    if not isinstance(result, dict) or result.get('ok') is True:
        return False
    if result.get('error_type') in ('Timeout', 'ProbeOutput', 'ClaudeLaunch', 'ClaudeMissing', 'ClaudeKey'):
        return False
    text = str(result.get('error') or '')
    return bool(_REJECTION.search(text)) and not _TRANSIENT.search(text) or result.get('error_type') in ('KimiEffort', 'ClaudeEffort')


def reasoning_tokens(usage):
    """Best-effort reasoning token count from normalized or raw usage shapes."""
    if not isinstance(usage, dict):
        return None
    for key in ('reasoning_tokens', 'thinking_tokens'):
        if isinstance(usage.get(key), int):
            return usage[key]
    for holder in ('output_tokens_details', 'completion_tokens_details'):
        value = usage.get(holder)
        if isinstance(value, dict) and isinstance(value.get('reasoning_tokens'), int):
            return value['reasoning_tokens']
    return None


# ------------------------------------------------------------------ capability

def agy_variants(model, models):
    """Sibling tier variants of an agy model ID, in level order; [] for untiered/fixed models."""
    base, _, tier = (model or '').rpartition('-')
    if not base or tier not in AGY_TIERS:
        return []
    siblings = {m.rpartition('-')[2]: m for m in models or []
                if isinstance(m, str) and m.rpartition('-')[0] == base and m.rpartition('-')[2] in AGY_TIERS}
    if len(siblings) < 2 or model not in siblings.values():
        return []
    return [(tier_name, siblings[tier_name]) for tier_name in AGY_TIERS if tier_name in siblings]


def supports_reasoning(model):
    return isinstance(model, str) and bool(model) and not _NO_REASONING.search(model)


def native_declared_levels(item, model, models):
    if executor(item) not in ('claude', 'codex') or (item.get('auth') or {}).get('mode') != 'cli' or item.get('base_url'):
        return None
    row = next((r for r in models or [] if isinstance(r, dict) and r.get('id') == model), {})
    levels = row.get('supported_reasoning_efforts')
    return [level for level in LEVELS if level in levels] if isinstance(levels, list) else None


def capability(item, model, *, catalog=None, default='', models=None):
    """What the reasoning control offers for one exact source and model.

    ``default`` is the level the source/CLI setting already applies ('' when unknown).
    """
    ex = executor(item)
    provider = (item or {}).get('id', '') if isinstance(item, dict) else ''
    base = {'provider': provider, 'model': model, 'executor': ex, 'executor_label': EXECUTOR_LABELS.get(ex, ''),
            'default': default if default in LEVELS else '', 'default_label': label(default) if default in LEVELS else ''}
    if ex == 'agy':
        variants = agy_variants(model, models)
        if not variants:
            return {**base, 'mode': 'none', 'options': [], 'current': '',
                    'note': 'agy 的推理强度由模型变体决定；此模型没有可切换的档位。'}
        current = model.rpartition('-')[2]
        return {**base, 'mode': 'variant', 'current': current,
                'options': [{'value': tier, 'label': label(tier), 'model': variant, 'status': 'verified'}
                            for tier, variant in variants],
                'note': 'agy 按模型变体切换强度，选择后本对话改用对应模型。'}
    if ex not in CANDIDATES:
        return {**base, 'mode': 'none', 'options': [], 'current': '', 'note': '此来源不支持调整推理强度。'}
    probed = entry(catalog or {}, provider, model)
    declared = native_declared_levels(item, model, models)
    if declared is not None:
        options = []
        for level in declared:
            result = (probed.get(level) or {}).get('ok')
            if result is not False:
                options.append({'value': level, 'label': label(level), 'status': 'verified' if result is True else 'declared'})
        return {**base, 'mode': 'level' if options else 'none', 'current': '', 'options': options,
                'note': '档位来自所选模型的本机 CLI 目录。标有「CLI 声明」的档位尚无该来源的成功实测或使用记录。'}
    accepted = [level for level in CANDIDATES[ex] if (probed.get(level) or {}).get('ok') is True]
    rejected = {level for level, row in probed.items() if isinstance(row, dict) and row.get('ok') is False}
    if not accepted and not supports_reasoning(model):
        return {**base, 'mode': 'none', 'options': [], 'current': '', 'note': '此模型不支持调整推理强度。'}
    # A relay that rejects every core level but "accepts" others is most likely dropping
    # unknown values; those acceptances prove nothing, so they are marked doubtful.
    doubtful = bool(accepted) and not any(level in CORE for level in accepted) and any(level in rejected for level in CORE)
    # Every candidate stays selectable until a probe or real turn rejects it: one recorded
    # level (e.g. a single real "high" turn) must not hide the untested ones such as max.
    # A family known to lack adjustable reasoning only offers levels with explicit evidence.
    open_ended = supports_reasoning(model)
    options = [{'value': level, 'label': label(level),
                'status': ('doubtful' if doubtful else 'verified') if level in accepted else 'unverified'}
               for level in CANDIDATES[ex] if level not in rejected and (open_ended or level in accepted)]
    if not options:
        return {**base, 'mode': 'none', 'options': [], 'current': '',
                'note': '实测中此模型没有接受任何推理强度档位。'}
    untested = [option['value'] for option in options if option['status'] == 'unverified']
    if doubtful:
        note = '实测中常规档位（低/中/高）均被拒绝，其余档位虽未报错，可能被上游忽略。'
    elif accepted:
        note = '已实测：' + '、'.join(label(level) for level in accepted) + (
            '；其余标「未实测」的档位尚未验证，上游可能拒绝或忽略。' if untested else '。')
    else:
        note = '未实测：档位可能被上游拒绝或忽略。'
    return {**base, 'mode': 'level', 'current': '', 'options': options, 'note': note}


def check(cap, effort):
    """Raise unless ``effort`` is selectable for this capability ('' is always allowed)."""
    if not isinstance(effort, str) or not valid_value(effort):
        raise ValueError('推理强度无效。')
    if effort == '':
        return ''
    if cap.get('mode') != 'level' or effort not in [o['value'] for o in cap.get('options', [])]:
        raise ValueError('所选模型不支持推理强度「' + label(effort) + '」，请重新选择。')
    return effort


def probe_levels(item, model, models=None):
    """Levels a probe should try for one source/model (agy variants are catalog-verified)."""
    ex = executor(item)
    if ex == 'agy' or ex not in CANDIDATES:
        return []
    declared = native_declared_levels(item, model, models)
    return declared if declared is not None else list(CANDIDATES[ex])


# ------------------------------------------------------------------ mapping

def source_default(item, model):
    """The level an API source already sends for this exact model ('' when none)."""
    import providers
    options = providers.effective_provider(item, model).get('options') or {}
    value = (options.get('reasoning_effort') or (options.get('reasoning') or {}).get('effort')
             or (options.get('output_config') or {}).get('effort') or '')
    return value if value in LEVELS else ''


def actual_level(request, item, options=None):
    """The level known to be sent for this turn; never infer an unknown default."""
    explicit = request.get('effort', '') if isinstance(request, dict) else ''
    if explicit:
        return explicit if explicit in LEVELS else ''
    ex = executor(item)
    model = request.get('model', '') if isinstance(request, dict) else ''
    if ex in ('anthropic', 'responses', 'chat_completions', 'dsh'):
        return source_default(item, model)
    if ex in ('claude', 'codex', 'kimi'):
        value = (options or {}).get('effort', '')
        if ex == 'kimi' and value == 'off':
            return 'none'
        return value if value in LEVELS else ''
    return ''


def apply_api(item, effort):
    """Copy of a resolved API source whose options carry ``effort`` for its protocol."""
    if not effort:
        return item
    if effort not in LEVELS:
        raise ValueError('推理强度无效。')
    result = copy.deepcopy(item)
    options = dict(result.get('options') or {})
    protocol = result.get('protocol')
    if protocol == 'anthropic':
        if effort not in CANDIDATES['anthropic']:
            raise ValueError('Anthropic 接口不支持推理强度「' + label(effort) + '」。')
        options['output_config'] = {'effort': effort}
    elif protocol == 'responses':
        reasoning = dict(options.get('reasoning') or {}) if isinstance(options.get('reasoning'), dict) else {}
        reasoning['effort'] = effort
        options['reasoning'] = reasoning
    elif protocol == 'chat_completions':
        options['reasoning_effort'] = effort
        thinking = options.get('thinking')
        if effort == 'none' and isinstance(thinking, dict) and thinking.get('type') in ('enabled', 'adaptive'):
            options['thinking'] = {'type': 'disabled'}
    else:
        raise ValueError('此来源不是 API 接口，不能按请求参数设置推理强度。')
    result['options'] = options
    return result


def cli_options(options, effort, executor_name):
    """One-turn CLI option override; '' keeps the saved CLI setting."""
    if not effort:
        return options
    result = dict(options or {})
    result['effort'] = 'off' if executor_name == 'kimi' and effort == 'none' else effort
    return result
