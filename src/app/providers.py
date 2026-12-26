"""Independent provider registry and CurrentUser DPAPI credentials."""
from __future__ import annotations
import copy, ctypes, json, os, re, sys, threading, time, uuid
from pathlib import Path

from ai_platform_bridge import load_platform
load_platform()
from ai_platform.contracts.inference import MicuError
from ai_platform.providers.common import normalize_base_url as _normalize_base_url

_DATA = Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'ModelWorkbench'
_LOCK = threading.RLock()
PROTOCOLS = {'anthropic', 'chat_completions', 'responses'}
KIMI_CLI_BASE_URL = 'https://api.kimi.com/coding/v1'
KNOWN_IMAGE_INPUT_MODELS = {
    'claude-fable-5', 'claude-fable-5-1', 'claude-fable-5-2', 'claude-opus-4-5', 'claude-opus-4-5-20251101',
    'claude-opus-4-6', 'claude-opus-4-7', 'claude-opus-4-8', 'claude-opus-5', 'claude-opus-5-5', 'claude-opus-5-6',
    'claude-sonnet-4-5-20250929', 'claude-sonnet-4-6', 'claude-sonnet-5', 'claude-sonnet-5-5', 'claude-sonnet-5-6',
    'claude-haiku-4-5-20251001', 'claude-haiku-5-5', 'grok-4.7',
    # Exact IDs: Image input supported by their official model pages (2026-11-19).
    'gpt-6.3-astra', 'gpt-6.2-astra', 'gpt-6.2-sol', 'gpt-6-luna',
    'kimi-k3', 'kimi-k2.6', 'kimi-k2.7-code', 'kimi-k2.7-code-highspeed',
    'k3', 'k3-256k', 'k3.1-pro', 'k3.1-pro-highspeed', 'kimi-for-coding', 'kimi-for-coding-highspeed', 'deepseek-flash',
    'gemini-2.5-pro', 'gemini-2.5-flash', 'gemini-2.5-flash-lite', 'gemini-3-flash-preview',
    'gemini-3.1-pro-preview', 'gemini-3.1-flash-lite', 'gemini-3.1-flash-lite-preview',
    'gemini-3.5-flash', 'gemini-3.5-flash-lite', 'gemini-3.6-flash', 'gemini-3.7-flash', 'gemini-3.8-flash',
    'gemini-4-argon', 'gemini-4-carbon', 'gemini-4-hydrogen', 'gemini-4-neon',
}
KNOWN_TEXT_ONLY_MODELS = {'deepseek-v4-pro'}
# Per-call output budget. 0 in a source record means "automatic" (this default).
# Current Claude/Gemini/Grok/DeepSeek/Kimi tool models accept at least 32000;
# a source whose upstream rejects it can set its own value in 高级选项.
DEFAULT_MAX_OUTPUT_TOKENS = 32000
MIN_MAX_OUTPUT_TOKENS, MAX_MAX_OUTPUT_TOKENS = 1024, 131072
# Automatic resend of a model request after transient network/gateway errors.
DEFAULT_RETRY_COUNT, MAX_RETRY_COUNT = 3, 10
DEFAULT_RETRY_INTERVAL, MIN_RETRY_INTERVAL, MAX_RETRY_INTERVAL = 5, 1, 300
# Characters of conversation history/memory sent per turn. 0 in a source record means automatic.
DEFAULT_CONTEXT_CHARS, MIN_CONTEXT_CHARS, MAX_CONTEXT_CHARS = 150000, 20000, 1000000
# This is a user-declared window, never inferred from a model name. Zero is unknown.
MAX_CONTEXT_WINDOW_TOKENS = 10000000
MODEL_OVERRIDE_FIELDS = {'options', 'max_output_tokens', 'context_chars', 'context_window_tokens'}
SERVICE_TIERS = ('auto', 'default', 'flex', 'priority', 'ultrafast')
# Unregistered chat models (2026-12-06). The former 150,000-character fallback left
# 1M-class models with roughly 40K effective tokens: checkpoints every few steps, and two
# GPT-6.2 sessions thrashed on readbacks. This workbench runs long-context models, so an
# unknown window is assumed to be the smallest common long-context window. A larger real
# window is merely under-used; a larger assumption could make a provider reject requests
# whose overflow wording the shared transport cannot recognise (Gemini, Qwen, GLM) and so
# cannot recover from. An explicit context_chars setting keeps the legacy character budget.
ASSUMED_CONTEXT_WINDOW_TOKENS = 128000
ASSUMED_CONTEXT_REFERENCE = '未登记官方窗口，按长上下文模型保守假定 128K'
# Exact IDs only. These are reference capabilities, NOT a measurement of a
# relay/account's capacity. Input-kind entries are maximum input tokens (no output
# deducted); total-kind entries share the window with the output reserve. Aliases
# stay unknown unless the vendor states the limit for that exact ID; the source's
# explicit overrides always take precedence.
# Evidence: work/model-context-capabilities-20261102/ and work/20261206-context-windows/.
KNOWN_CONTEXT_CAPABILITIES = {}


def _register_context(models, tokens, kind, reference, source='official_model_docs'):
    for model in models:
        KNOWN_CONTEXT_CAPABILITIES[model] = {'tokens': tokens, 'kind': kind,
                                            'source': source, 'reference': reference}


_register_context((
    'claude-fable-5', 'claude-fable-5-1', 'claude-fable-5-2', 'claude-opus-4-6', 'claude-opus-4-7',
    'claude-opus-4-8', 'claude-opus-5', 'claude-opus-5-5', 'claude-opus-5-6',
    'claude-sonnet-4-6', 'claude-sonnet-5', 'claude-sonnet-5-5', 'claude-sonnet-5-6', 'claude-haiku-5-5',
), 1000000, 'total', 'https://platform.claude.com/docs/en/build-with-claude/context-windows')
_register_context((
    'claude-opus-4-5', 'claude-opus-4-5-20251101', 'claude-sonnet-4-5-20250929',
    'claude-sonnet-4-5', 'claude-haiku-4-5-20251001', 'claude-haiku-4-5',
), 200000, 'total', 'https://platform.claude.com/docs/en/build-with-claude/context-windows')
# Retired on Anthropic's platform but still listed by relays (Sub2API Claude-Kiro):
# "Other Claude models have a 200k-token context window" (verified 2026-12-06).
_register_context((
    'claude-opus-4-1-20250805', 'claude-opus-4-20250514', 'claude-sonnet-4-20250514',
    'claude-3-7-sonnet-20250219', 'claude-3-5-haiku-20241022', 'claude-3-5-sonnet-20241022',
    'claude-3-5-sonnet-20240620',
), 200000, 'total', 'https://platform.claude.com/docs/en/models/overview')
_register_context(('deepseek-flash', 'deepseek-v4-pro'), 1000000, 'total',
                  'https://api-docs.deepseek.com/quick_start/pricing/')
for _grok in ('grok-4.5', 'grok-4.6', 'grok-4.7'):
    # Re-verified 2026-12-06 (docs moved from docs.x.ai): "500,000 tokens".
    _register_context((_grok,), 500000, 'total', 'https://docs.grok.com/developers/models/' + _grok)


def _register_openai(models, tokens, kind):
    """Each ID with the model page that lists it (a dated snapshot uses its base page)."""
    for model in models:
        page = model if isinstance(model, str) else model[0]
        for name in (model,) if isinstance(model, str) else model:
            _register_context((name,), tokens, kind, 'https://developers.openai.com/api/docs/models/' + page)


# OpenAI, checked 2026-12-06, GPT-6.3 Astra added 2026-12-15. Where a page shows "Maximum input
# tokens", that ceiling plus the 128,000 maximum output fills the whole window, so the
# input-kind entry is exact; the former 1,050,000/400,000 totals overstated the input by
# 96,000 / 96,000 tokens once the default output reserve was deducted.
_register_openai(('gpt-5.6-terra', 'gpt-5.6-luna', 'gpt-5.6-sol', 'gpt-6-astra', 'gpt-6-sol', 'gpt-6-luna',
                  'gpt-6.1-sol', 'gpt-6.1-terra', 'gpt-6.2-sol', 'gpt-6.2-astra', 'gpt-6.3-astra'), 922000, 'input')
_register_openai((('gpt-5.4-mini', 'gpt-5.4-mini-2026-03-17'), ('gpt-5.4-nano', 'gpt-5.4-nano-2026-03-17'),
                  'gpt-5.3-codex', ('gpt-5', 'gpt-5-2025-08-07'), ('gpt-5-mini', 'gpt-5-mini-2025-08-07'),
                  ('gpt-5-nano', 'gpt-5-nano-2025-08-07'), 'chat-latest'), 272000, 'input')
_register_openai((('gpt-5.5', 'gpt-5.5-2026-04-23'), ('gpt-5.5-pro', 'gpt-5.5-pro-2026-04-23'),
                  ('gpt-5.4', 'gpt-5.4-2026-03-05'), ('gpt-5.4-pro', 'gpt-5.4-pro-2026-03-05')), 1050000, 'total')
_register_openai((('gpt-5.2', 'gpt-5.2-2025-12-11'), ('gpt-5.2-pro', 'gpt-5.2-pro-2025-12-11'),
                  ('gpt-5.1', 'gpt-5.1-2025-11-13'), ('gpt-5-pro', 'gpt-5-pro-2025-10-06')), 400000, 'total')
_register_openai((('o3', 'o3-2025-04-16'),), 200000, 'total')
_register_openai((('gpt-4.1', 'gpt-4.1-2025-04-14'), ('gpt-4.1-mini', 'gpt-4.1-mini-2025-04-14')), 1047576, 'total')
_register_openai((('gpt-4o', 'gpt-4o-2024-08-06', 'gpt-4o-2024-11-20'), ('gpt-4o-mini', 'gpt-4o-mini-2024-07-18')),
                 128000, 'total')
for _gemini in (
    'gemini-2.5-pro', 'gemini-2.5-flash', 'gemini-2.5-flash-lite', 'gemini-3-flash-preview',
    'gemini-3.1-pro-preview', 'gemini-3.1-pro-preview-customtools',
    'gemini-3.1-flash-lite',
    'gemini-3.5-flash', 'gemini-3.5-flash-lite', 'gemini-3.6-flash',
    'gemini-3.7-flash', 'gemini-3.8-flash',
):
    _register_context((_gemini,), 1048576, 'input', 'https://ai.google.dev/gemini-api/docs/models/' +
                      ('gemini-3.1-pro-preview' if _gemini.endswith('-customtools') else _gemini))
_register_context(('k3', 'k3.1-pro', 'k3.1-pro-highspeed', 'kimi-for-coding'),
                  1048576, 'total', 'Kimi Code config.toml max_context_size (2026-11-02)', 'native_cli_config')
_register_context(('k3-256k', 'kimi-for-coding-highspeed'),
                  262144, 'total', 'Kimi Code config.toml max_context_size (2026-11-02)', 'native_cli_config')
for _gemini in ('gemini-4-argon', 'gemini-4-carbon', 'gemini-4-hydrogen', 'gemini-4-neon'):
    _register_context((_gemini,), 1048576, 'total', 'https://aistudio.google.com/docs/models/' + _gemini)
# Gemini API models.get inputTokenLimit for these exact IDs (2026-12-06), including the
# -latest IDs the API itself reports. aqa is not a chat model (generateAnswer only).
_GEMINI_API = 'Gemini API models.get inputTokenLimit (2026-12-06)'
_register_context(('gemini-3.1-flash-lite-preview', 'gemini-flash-latest', 'gemini-flash-lite-latest',
                   'gemini-pro-latest'), 1048576, 'input', _GEMINI_API, 'provider_api')
_register_context(('gemma-4-26b-a4b-it', 'gemma-4-31b-it'), 262144, 'input', _GEMINI_API, 'provider_api')
_register_context(('gemini-2.5-computer-use-preview-10-2025',), 131072, 'input', _GEMINI_API, 'provider_api')


def _register_bailian(page, models, tokens, kind='total'):
    _register_context(models, tokens, kind, 'https://help.aliyun.com/zh/model-studio/' + page)


# Alibaba Cloud Model Studio (百炼) 上下文限制 tables, verified 2026-12-06. Totals are the
# 上下文长度; with the output reserve deducted each stays under the page's 最大输入长度
# (thinking mode included). Hosted GLM IDs are shared with relays that list the same IDs.
_register_bailian('qwen4-max', ('qwen4-max',), 1000000)
_register_bailian('qwen3-8-max', ('qwen3.8-max', 'qwen3.8-max-0902'), 1000000)
_register_bailian('qwen3-7-max', ('qwen3.7-max', 'qwen3.7-max-2026-05-20', 'qwen3.7-max-2026-06-08',
                                  'qwen3.7-max-preview', 'qwen3.7-max-2026-05-17'), 1000000)
_register_bailian('qwen3-7-plus', ('qwen3.7-plus', 'qwen3.7-plus-2026-05-26'), 1000000)
_register_bailian('qwen3-6-plus', ('qwen3.6-plus', 'qwen3.6-plus-2026-04-02'), 1000000)
_register_bailian('qwen3-5-plus', ('qwen3.5-plus', 'qwen3.5-plus-2026-04-20', 'qwen3.5-plus-2026-02-15'), 1000000)
_register_bailian('qwen3-8-flash', ('qwen3.8-flash',), 1000000)
_register_bailian('qwen-plus', ('qwen-plus', 'qwen-plus-latest', 'qwen-plus-2025-12-01'), 1000000)
_register_bailian('qwen-plus', ('qwen-plus-2025-07-14', 'qwen-plus-2025-04-28'), 98304, 'input')
_register_bailian('qwen-plus', ('qwen-plus-2025-01-25',), 131072)
_register_bailian('qwen-flash', ('qwen-flash', 'qwen-flash-2025-07-28'), 1000000)
_register_bailian('qwen-long', ('qwen-long',), 10000000)
_register_bailian('glm-5-2', ('glm-5.2',), 1048576)
_register_bailian('glm-5-3', ('glm-5.3',), 1048576)
_register_bailian('glm-5-4', ('glm-5.4',), 1048576)
_register_bailian('glm-5-1', ('glm-5.1',), 169984, 'input')  # 202,745 total; thinking-mode input ceiling
KNOWN_CONTEXT_WINDOWS = {name: value['tokens'] for name, value in KNOWN_CONTEXT_CAPABILITIES.items()}


def context_window_for(item, model=''):
    """Declared window first, then the documented window of the exact model; 0 is unknown.

    Never the long-context assumption: callers with their own fallback keep it.
    """
    policy = context_policy(item, model)
    return 0 if policy['window_source'] == 'assumed' else policy['window_tokens']


def context_policy(item, model='', output_tokens=None):
    """Resolve the selected model's input token allowance without a character cap.

    A declared window is a total input+output budget. Official input-only
    limits remain distinct. Explicit source/model token limits precede reference
    capabilities. A source/model that only configures legacy context_chars keeps
    that character budget; otherwise an unknown window is the long-context
    assumption (window_source 'assumed'). This never asserts relay validation.
    """
    item = item if isinstance(item, dict) else {}
    name = model or item.get('model', '')
    effective = effective_provider(item, name) if isinstance(name, str) else item
    declared = effective.get('context_window_tokens', 0)
    reference = KNOWN_CONTEXT_CAPABILITIES.get(name, {}) if isinstance(name, str) else {}
    window = declared or reference.get('tokens', 0)
    kind = 'total' if declared else reference.get('kind', 'unknown')
    source = 'configured' if declared else reference.get('source', 'unknown')
    note = 'source/model override' if declared else reference.get('reference', '')
    configured = effective.get('context_chars', 0)
    if not window and not configured:
        window, kind, source, note = ASSUMED_CONTEXT_WINDOW_TOKENS, 'total', 'assumed', ASSUMED_CONTEXT_REFERENCE
    output = output_budget(effective) if output_tokens is None else output_tokens
    if type(output) is not int or output < 0:
        raise ValueError('输出预留必须为非负 token 整数。')
    available = max(0, window - (output if kind == 'total' else 0)) if window else 0
    chars = None if window else configured
    return {'model': name, 'window_tokens': window, 'window_kind': kind,
            'window_source': source, 'reference': note,
            'reserved_output_tokens': output, 'available_input_tokens': available,
            'budget_mode': 'tokens' if window else 'characters',
            'soft_input_token_limit': (available * 85 + 99) // 100 if window else None,
            'context_chars': chars,
            'context_chars_source': 'not_used' if window else 'configured',
            'output_reserve_exhausts_window': bool(window and kind == 'total' and output >= window)}

def context_budget(item, model=''):
    """Character budget only for sources that configure context_chars without a window; else None."""
    return context_policy(item, model)['context_chars']


# CLI shells that receive MW's window (DSH contextWindow, Kimi max_context_size, Codex
# model_context_window). Claude Code and the built-in login CLIs size their own context.
WINDOW_CLI_PROTOCOLS = ('cli_dsh', 'cli_kimi', 'cli_codex')


def context_windows():
    """The window MW applies to each catalog model of every source that uses it.

    For the model picker and audits; numbers and enums only, no keys or URLs.
    """
    out = {}
    for item in providers():
        kind = source_kind(item)
        if kind == 'cli' or kind == 'cli_api' and item.get('protocol') not in WINDOW_CLI_PROTOCOLS:
            continue
        rows = {}
        for row in item.get('models') or []:
            name = row.get('id') if isinstance(row, dict) else row
            if not isinstance(name, str) or not name:
                continue
            policy = context_policy(item, name)
            rows[name] = {'tokens': policy['window_tokens'], 'kind': policy['window_kind'],
                          'source': policy['window_source'], 'budget_mode': policy['budget_mode'],
                          'available_input_tokens': policy['available_input_tokens']}
        out[item['id']] = rows
    return out

def output_budget(item):
    """Effective max output tokens for one model call from a normalized source."""
    configured = item.get('max_output_tokens', 0) if isinstance(item, dict) else 0
    return configured if configured else DEFAULT_MAX_OUTPUT_TOKENS

def effective_provider(item, model):
    """Copy a normalized source and apply only its exact model's bounded overrides.

    Options merge by top-level key; nested protocol objects replace their source
    defaults as a unit. Endpoint, auth, provider identity and binding stay intact.
    Unknown models inherit source defaults; no window or effort is guessed.
    """
    # Workflow choices do not change transport options or the endpoint fingerprint.
    result = copy.deepcopy({key: value for key, value in item.items() if key != 'harness'})
    override = result.get('model_overrides', {}).get(model, {})
    for field in MODEL_OVERRIDE_FIELDS - {'options'}:
        if field in override: result[field] = override[field]
    result['options'] = {**result.get('options', {}), **override.get('options', {})}
    return result

def _normalize_options(options, protocol, *, strict=True):
    """Validate the explicit API option allowlist without translating protocols."""
    allowed = {'thinking', 'reasoning', 'reasoning_effort', 'temperature', 'top_p', 'include', 'output_config', 'service_tier'}
    if not isinstance(options, dict):
        raise ValueError('高级参数必须是 JSON 对象。')
    if strict and set(options) - allowed:
        raise ValueError('高级参数仅支持 thinking/reasoning/reasoning_effort/temperature/top_p/include/output_config/service_tier。')
    if not strict:
        options = {key: value for key, value in options.items() if key in allowed}
    if 'reasoning_effort' in options and (not isinstance(options['reasoning_effort'], str) or options['reasoning_effort'] not in ('none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra')):
        raise ValueError('reasoning_effort 无效。')
    if 'output_config' in options:
        config = options['output_config']
        if (protocol != 'anthropic' or not isinstance(config, dict) or set(config) != {'effort'}
                or not isinstance(config['effort'], str) or config['effort'] not in ('low', 'medium', 'high', 'xhigh', 'max')):
            raise ValueError('output_config 仅支持 Anthropic 的 effort：low/medium/high/xhigh/max。')
    if 'service_tier' in options:
        tier = options['service_tier']
        if protocol not in ('responses', 'chat_completions') or not isinstance(tier, str) or tier not in SERVICE_TIERS:
            raise ValueError('service_tier 仅支持 OpenAI 协议的 auto/default/flex/priority/ultrafast。')
    try:
        if len(json.dumps(options, allow_nan=False)) > 10000: raise ValueError('高级参数过大。')
    except (TypeError, RecursionError): raise ValueError('高级参数必须是 JSON 数据。') from None
    return copy.deepcopy(options)

def _normalize_budgets(value):
    """Validate optional budget fields for both sources and exact model profiles."""
    checks = {
        'max_output_tokens': (MIN_MAX_OUTPUT_TOKENS, MAX_MAX_OUTPUT_TOKENS, '单次输出上限'),
        'context_chars': (MIN_CONTEXT_CHARS, MAX_CONTEXT_CHARS, '上下文字符预算'),
        'context_window_tokens': (1024, MAX_CONTEXT_WINDOW_TOKENS, '声明的上下文 token 窗口'),
    }
    result = {}
    for field, (minimum, maximum, label) in checks.items():
        if field not in value: continue
        amount = value[field]
        if type(amount) is not int or not (amount == 0 or minimum <= amount <= maximum):
            raise ValueError(f'{label}必须为 0（未指定）或 {minimum} 到 {maximum} 的整数。')
        result[field] = amount
    return result

def _exact_model_id(model):
    _text(model, '精确模型名')
    if model != model.strip() or '*' in model or any(ord(c) < 32 for c in model):
        raise ValueError('模型专属配置必须使用精确模型名。')


def _normalize_native_harness(value, *, strict=True):
    """Validate sparse local preferences without letting a damaged optional field hide other sources."""
    if not isinstance(value, dict):
        if strict: raise ValueError('单助手工作流必须是对象。')
        return {}
    if not value:
        return {}
    from native_harness import CHOICES
    if strict and set(value) - {'default', 'models'}:
        raise ValueError('单助手工作流仅支持来源默认和指定模型设置。')

    def policy(raw):
        if not isinstance(raw, dict):
            if strict: raise ValueError('单助手工作流设置必须是对象。')
            return {}
        result = {}
        for key, choice in raw.items():
            if key in CHOICES and choice in CHOICES[key]:
                result[key] = choice
            elif strict:
                raise ValueError('单助手工作流的选项或取值无效。')
        return result

    defaults = policy(value.get('default', {}))
    profiles = value.get('models', {})
    if not isinstance(profiles, dict) or len(profiles) > 10000:
        if strict: raise ValueError('单助手工作流须使用精确模型映射。')
        profiles = {}
    models = {}
    for model, raw in profiles.items():
        try:
            _exact_model_id(model)
        except ValueError:
            if strict: raise
            continue
        override = policy(raw)
        if override:
            models[model] = override
    return {**({'default': defaults} if defaults else {}), **({'models': models} if models else {})}


def native_harness_for(item, model):
    """Merge a normalized source's sparse preferences for the exact requested model."""
    if not isinstance(item, dict) or item.get('protocol') not in PROTOCOLS:
        return {}
    harness = item.get('harness', {})
    return {**harness.get('default', {}), **harness.get('models', {}).get(model, {})}


def _normalize_model_overrides(value, protocol, *, strict=True):
    if not isinstance(value, dict) or len(value) > 10000: raise ValueError('模型专属配置必须是有限的精确模型映射。')
    result = {}
    for model, override in value.items():
        _exact_model_id(model)
        if not isinstance(override, dict) or set(override) - MODEL_OVERRIDE_FIELDS:
            raise ValueError('模型专属配置仅支持 options/max_output_tokens/context_chars/context_window_tokens。')
        result[model] = _normalize_budgets(override)
        if 'options' in override: result[model]['options'] = _normalize_options(override['options'], protocol, strict=strict)
    return result


def configure(data_dir):
    global _DATA
    with _LOCK:
        _DATA = Path(data_dir).resolve()
        _DATA.mkdir(parents=True, exist_ok=True)
    return _DATA

def _text(value, name, limit=256, empty=False):
    if not isinstance(value, str) or len(value) > limit or '\x00' in value or (not empty and not value.strip()): raise ValueError(name + '无效。')
    return value

def _id(value):
    if not isinstance(value, str) or not re.fullmatch(r'[a-z][a-z0-9_-]{0,63}', value): raise ValueError('API 来源 ID 无效。')
    return value

def muted_sources(data_dir=None):
    """A local, reversible policy. Never filter _read(), which also feeds writes."""
    path = (_DATA if data_dir is None else Path(data_dir)) / 'muted-sources.json'
    try:
        values = json.loads(path.read_text(encoding='utf-8-sig'))
        if not isinstance(values, list): raise ValueError()
        return frozenset(_id(value) for value in values)
    except FileNotFoundError:
        return frozenset()
    except (OSError, ValueError):
        raise ValueError('无法读取静默来源列表，请检查 muted-sources.json 中的来源 ID 数组。') from None

def _require_active(identity, muted):
    if identity in muted:
        raise ValueError('该来源已静默，请先解除静默或手动选择其他来源。')

def normalize_url(value):
    return _normalize_base_url(value)

def _string_list(value, name):
    if not isinstance(value, list) or len(value) > 100: raise ValueError(name + '必须是有限字符串列表。')
    return [_text(item, name, 100) for item in value]

def _gpt_profile(name):
    """OpenAI catalog ids -> (tier, capabilities). Non-chat endpoints get 'non_chat'."""
    parts = name.split('-')
    special = [cap for token, cap in (('image', 'image'), ('tts', 'audio'), ('audio', 'audio'),
                                       ('realtime', 'audio'), ('transcribe', 'audio'), ('live', 'audio'),
                                       ('whisper', 'audio'), ('embedding', 'embedding'),
                                       ('moderation', 'moderation'), ('search', 'search'),
                                       ('instruct', 'completion')) if token in parts]
    if name.startswith(('babbage-', 'davinci-', 'chatgpt-image')): special.append('completion')
    if special: return 'unknown', list(dict.fromkeys(special + ['non_chat']))
    tier = 'economy' if 'nano' in parts else 'fast' if 'mini' in parts else 'unknown'
    return tier, ['text', 'tools']


def model_metadata(value):
    if isinstance(value, str): value = {'id': value}
    if not isinstance(value, dict): raise ValueError('模型元数据无效。')
    identity = _text(value.get('id'), '精确模型名')
    if identity != identity.strip() or any(ord(c) < 32 for c in identity): raise ValueError('精确模型名无效。')
    name = identity.lower()
    inferred_family = next((part for part in ('claude', 'grok', 'gemini', 'veo', 'gpt', 'deepseek', 'qwen', 'kimi', 'moonshot') if name.startswith(part + '-')), 'unknown')
    if inferred_family == 'moonshot' or name in ('k3', 'k3-256k', 'k3.1-pro', 'k3.1-pro-highspeed'): inferred_family = 'kimi'
    inferred_tier, inferred_caps = 'unknown', []
    if name.startswith('claude-'):
        inferred_tier = next((tier for part, tier in (('fable', 'flagship'), ('opus', 'flagship'), ('sonnet', 'balanced'), ('haiku', 'fast')) if part in name.split('-')), 'unknown')
        inferred_caps = ['text', 'tools']
    elif name.startswith('grok-'):
        inferred_caps = ['text', 'tools']
    elif name.startswith('gemini-'):
        inferred_tier = 'economy' if 'lite' in name else 'flagship' if 'pro' in name.split('-') else 'fast' if 'flash' in name else 'unknown'
        if 'pro' in name.split('-') or 'flash' in name.split('-') or name in ('gemini-4-carbon','gemini-4-argon','gemini-4-hydrogen','gemini-4-neon'): inferred_caps = ['text', 'tools']
    elif inferred_family == 'deepseek':
        inferred_tier = 'flagship' if 'pro' in name.split('-') else 'fast' if 'flash' in name.split('-') else 'unknown'
        inferred_caps = ['text', 'tools']
    elif inferred_family == 'kimi':
        inferred_tier = 'fast' if 'highspeed' in name.split('-') or 'turbo' in name.split('-') else 'flagship' if name in ('kimi-k3', 'k3', 'k3-256k', 'k3.1-pro') else 'balanced'
        inferred_caps = ['text', 'tools']
    elif inferred_family == 'gpt' or name.startswith(('chatgpt-', 'babbage-', 'davinci-')) or re.fullmatch(r'o\d+(?:-(?:mini|pro))?(?:-\d{4}-\d{2}-\d{2})?|chat-latest', name):
        inferred_family = 'gpt'
        inferred_tier, inferred_caps = _gpt_profile(name)
    modalities = [cap for token, cap in (('image', 'image'), ('tts', 'audio'), ('audio', 'audio'), ('embedding', 'embedding')) if token in name.split('-')]
    if name.startswith(('veo-', 'doubao-seedance-')) or re.fullmatch(r'wan[\d.]+-video(?:-.*)?', name): modalities.append('video')
    if name.startswith(('omni-moderation-', 'text-moderation-')): modalities.append('moderation')
    if name.startswith('whisper-'): modalities.append('audio')
    if name.startswith('dall-e-'): modalities.append('image')
    # Separate Gemini media/managed-agent endpoints from ordinary tool chat.
    if name.startswith(('gemini-omni-', 'genie-')): modalities.append('video')
    if name.startswith(('lyria-', 'gemini-3.5-transcribe')) or (name.startswith('gemini-') and re.search(r'(?:^|-)live(?:-|$)', name)): modalities.append('audio')
    if name.startswith(('nano-banana-', 'gemini-nano-banana-')): modalities.append('image')
    if name.startswith(('antigravity-', 'deep-research-', 'gemini-decision-', 'gemini-robotics-')):
        inferred_caps = ['non_chat']
    if modalities: inferred_caps = list(dict.fromkeys(modalities + (['non_chat'] if 'non_chat' in inferred_caps else [])))
    caps = _string_list(value.get('capabilities', []), '模型能力')
    cap_source = value.get('capability_source', 'configured' if caps else 'name_inference')
    if cap_source not in ('configured', 'name_inference'): raise ValueError('模型能力来源无效。')
    if cap_source == 'name_inference': caps = inferred_caps
    image_source = value.get('image_input_source', 'configured' if 'image_input' in caps or 'text_only' in caps else 'unknown')
    if image_source not in ('configured', 'official_model_docs', 'unknown'): raise ValueError('图片能力来源无效。')
    if name in KNOWN_TEXT_ONLY_MODELS:
        caps = [cap for cap in caps if cap != 'image_input']
        if 'text_only' not in caps: caps.append('text_only')
        image_source = 'official_model_docs'
    elif name in KNOWN_IMAGE_INPUT_MODELS and 'text_only' not in caps:
        if 'image_input' not in caps: caps.append('image_input')
        if image_source == 'unknown': image_source = 'official_model_docs'
    tier = _text(value.get('tier', 'unknown'), '模型级别', 100)
    tier_source = value.get('tier_source', 'configured' if tier != 'unknown' else 'name_inference')
    if tier_source not in ('configured', 'name_inference'): raise ValueError('模型级别来源无效。')
    if tier_source == 'name_inference': tier = inferred_tier
    family = _text(value.get('family', 'unknown'), '模型家族', 100)
    if family == 'unknown': family = inferred_family
    selectable = ('*' not in identity and value.get('selectable', True) is not False and
                  'non_chat' not in caps and not (set(caps).intersection({'image','audio','video','embedding','moderation','rerank'})
                                                   and not set(caps).intersection({'text','chat'})))
    if '*' in identity: caps = [cap for cap in caps if cap not in ('text', 'tools', 'tool', 'image_input')]
    record = {'id': identity, 'label': _text(value.get('label', identity), '模型名称'), 'family': family,
            'tier': tier, 'tier_source': tier_source, 'capabilities': caps, 'capability_source': cap_source,
            'image_input_source': image_source,
            'selectable': selectable, 'verified': value.get('verified') is True, 'default': value.get('default') is True}
    levels = value.get('supported_reasoning_efforts')
    if isinstance(levels, list):
        import reasoning_effort
        levels = [v for v in levels if v in reasoning_effort.LEVELS]
        if levels:
            record['supported_reasoning_efforts'] = list(dict.fromkeys(levels))
            if value.get('default_reasoning_effort') in levels:
                record['default_reasoning_effort'] = value['default_reasoning_effort']
    return record

def _classify_catalog(catalog):
    versions = {}
    for item in catalog:
        match = re.fullmatch(r'grok-(\d+(?:[.-]\d+)*)(?:-[a-z][a-z0-9-]*)?', item['id'].lower())
        if match and item['selectable']: versions[item['id']] = tuple(int(part) for part in re.split(r'[.-]', match.group(1)))
    newest = max(versions.values(), default=None)
    for item in catalog:
        if item['id'] in versions and item['tier_source'] == 'name_inference': item['tier'] = 'flagship' if versions[item['id']] == newest else 'balanced'
    return catalog

def picker_catalog(source, catalog):
    """Public agent options; exact request routing uses the original storage catalog."""
    import agent_catalog
    return agent_catalog.curated(source, catalog)


def _directory_state(owner):
    """Account+endpoint-specific listing evidence; never substitutes for inference health."""
    import agent_catalog
    path = _DATA / 'catalog-availability' / (owner['id'] + '.json')
    try:
        doc = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        doc = {}
    binding = [owner.get(k, '') for k in ('base_url', 'protocol', 'group')]
    if (isinstance(doc, dict) and doc.get('binding') == binding and type(doc.get('available')) is bool
            and isinstance(doc.get('at'), str)):
        return doc['available'], doc.get('at', '')
    # Published /api/pricing did not list these Anthropic groups on this date.
    # A subsequent successful group refresh or inference supersedes the observation.
    if agent_catalog.host(owner) == '4router.net' and owner.get('group') in ('ClaudeExtern', 'ccMax-sale'):
        return False, '2026-12-07T09:41:00+00:00'
    return True, ''


def _record_directory_state(owner, available):
    from datetime import datetime, timezone
    with _LOCK:
        if (available and _directory_state(owner)[0]) or get_provider(owner['id']) != owner:
            return
        path = _DATA / 'catalog-availability' / (owner['id'] + '.json')
        path.parent.mkdir(exist_ok=True)
        payload = {'binding': [owner.get(k, '') for k in ('base_url', 'protocol', 'group')],
                   'available': available, 'at': datetime.now(timezone.utc).isoformat(timespec='seconds')}
        _atomic(path, json.dumps(payload).encode('utf-8'))


def _picker_sources(rows, health):
    import agent_catalog, cli_registry
    directory = {row['id']: _directory_state(row) for row in rows if not row.get('api_source_id')}
    cli_types = {cli_registry.kind(row) for row in rows if is_cli(row)}
    installed = {kind: cli_registry.available(kind) for kind in cli_types}
    account_events = {}
    for row in rows:
        owner = row.get('api_source_id') or row['id']
        for mark in health.get(row['id'], {}).get('models', {}).values():
            kind = mark.get('kind')
            if not kind or (kind in ('auth', 'billing') and mark.get('state') == 'problem'):
                event = (mark.get('at', ''), not bool(kind))
                account_events[owner] = max(account_events.get(owner, ('', True)), event)
    for row in rows:
        owner = row.get('api_source_id') or row['id']
        seen, allowed = account_events.get(owner, ('', True))
        listed, listed_at = directory.get(owner, (True, ''))
        source_errors = {}
        for source_id in dict.fromkeys((owner, row['id'])):
            for model, mark in health.get(source_id, {}).get('models', {}).items():
                if model not in source_errors or mark.get('at', '') >= source_errors[model].get('at', ''):
                    source_errors[model] = mark
        row.update(kind=source_kind(row), picker_filtered=True,
                   picker_unavailable=(not row.get('configured') or not allowed
                       or (not listed and seen <= listed_at)
                       or (is_cli(row) and not installed.get(cli_registry.kind(row)))),
                   picker_unavailable_models=sorted(mid for mid, mark in source_errors.items()
                       if mark.get('state') == 'problem' and mark.get('kind') == 'model_unavailable'))
        row['models'] = picker_catalog(row, row['models'])
    agent_catalog.set_labels(rows)
    return rows

# off = no cache fields; anthropic_5m / anthropic_1h = explicit breakpoints with that TTL.
PROMPT_CACHE_MODES = ('off', 'anthropic_5m', 'anthropic_1h')

def normalize(value, *, strict_optional=True):
    if not isinstance(value, dict): raise ValueError('来源配置必须是对象。')
    if any(key in value for key in ('key', 'api_key', 'token', 'secret')): raise ValueError('密钥必须通过独立隐藏输入传入。')
    identity, protocol = _id(value.get('id')), value.get('protocol')
    if not isinstance(protocol, str) or protocol not in PROTOCOLS | CLI_API_PROTOCOLS: raise ValueError('接口协议无效。')
    api_source_id = value.get('api_source_id', '')
    if api_source_id:
        api_source_id = _id(api_source_id)
        if protocol not in CLI_API_PROTOCOLS or api_source_id == identity:
            raise ValueError('CLI 只能引用另一个已登记的 API 来源。')
    cli_api_protocol = value.get('cli_api_protocol', 'anthropic' if protocol == 'cli_claude' else 'responses' if protocol == 'cli_codex' else 'chat_completions')
    if protocol in CLI_API_PROTOCOLS:
        import cli_registry
        if cli_api_protocol not in cli_registry.TYPES[cli_registry.kind(protocol)]['api_protocols']:
            raise ValueError('此 CLI 不支持所选 API 协议。')
        value = {**value, 'auth': value.get('auth', {'mode': 'bearer'})}
    prompt_cache = value.get('prompt_cache', 'off')
    if not isinstance(prompt_cache, str) or prompt_cache not in PROMPT_CACHE_MODES:
        raise ValueError('提示词缓存设置无效。')
    if prompt_cache != 'off' and protocol != 'anthropic':
        raise ValueError('显式提示词缓存仅支持 Anthropic Messages 协议。')
    auth = value.get('auth', {'mode': 'anthropic' if protocol == 'anthropic' else 'bearer'})
    if not isinstance(auth, dict) or auth.get('mode') not in ('none', 'bearer', 'anthropic', 'both', 'custom', 'kimi_cli'): raise ValueError('鉴权方式无效。')
    auth = {'mode': auth['mode'], 'header': auth.get('header', 'X-API-Key'), 'prefix': auth.get('prefix', '')}
    if not isinstance(auth['header'], str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9-]{0,99}', auth['header']): raise ValueError('鉴权头名称无效。')
    if not isinstance(auth['prefix'], str) or len(auth['prefix']) > 100 or any(ord(c) < 32 or ord(c) > 126 for c in auth['prefix']): raise ValueError('鉴权前缀无效。')
    agent = _text(value.get('user_agent', 'ModelWorkbench/2.0'), 'User-Agent', 512)
    if any(ord(c) < 32 or ord(c) > 126 for c in agent): raise ValueError('User-Agent 必须是无控制字符的 ASCII。')
    base_url = normalize_url(value.get('base_url'))
    if auth['mode'] == 'kimi_cli':
        if protocol != 'chat_completions' or base_url != KIMI_CLI_BASE_URL: raise ValueError('Kimi CLI 登录仅允许固定 Coding 接口 https://api.kimi.com/coding/v1 和 chat_completions 协议。')
        agent = 'ModelWorkbench/2.0'
    headers = value.get('headers', {})
    if not isinstance(headers, dict) or len(headers) > 20: raise ValueError('额外请求头无效。')
    for name, content in headers.items():
        if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9-]{0,99}', name) or any(word in name.lower() for word in ('key', 'token', 'auth', 'cookie', 'host')): raise ValueError('敏感请求头不得写入普通配置。')
        if not isinstance(content, str) or len(content) > 2000 or any(ord(c) < 32 or ord(c) > 126 for c in content): raise ValueError('额外请求头值无效。')
    timeout = value.get('timeout_seconds', 0)
    if isinstance(timeout, bool) or not isinstance(timeout, (float, int)) or not (timeout == 0 or 1 <= timeout <= 600): raise ValueError('超时必须为 0（不限时）或 1 到 600 秒。')
    budget = value.get('max_output_tokens', 0)
    if isinstance(budget, bool) or not isinstance(budget, int) or not (budget == 0 or MIN_MAX_OUTPUT_TOKENS <= budget <= MAX_MAX_OUTPUT_TOKENS):
        raise ValueError('单次输出上限必须为 0（自动）或 1024 到 131072 的整数。')
    retry_count = value.get('retry_count', DEFAULT_RETRY_COUNT)
    if isinstance(retry_count, bool) or not isinstance(retry_count, int) or not 0 <= retry_count <= MAX_RETRY_COUNT:
        raise ValueError('自动重试次数必须为 0 到 10 的整数。')
    context_chars = value.get('context_chars', 0)
    if isinstance(context_chars, bool) or not isinstance(context_chars, int) or not (context_chars == 0 or MIN_CONTEXT_CHARS <= context_chars <= MAX_CONTEXT_CHARS):
        raise ValueError('上下文预算必须为 0（自动）或 20000 到 1000000 的整数（字符）。')
    context_window_tokens = _normalize_budgets({'context_window_tokens': value.get('context_window_tokens', 0)})['context_window_tokens']
    retry_interval = value.get('retry_interval_seconds', DEFAULT_RETRY_INTERVAL)
    if isinstance(retry_interval, bool) or not isinstance(retry_interval, (float, int)) or not MIN_RETRY_INTERVAL <= retry_interval <= MAX_RETRY_INTERVAL:
        raise ValueError('重试间隔必须为 1 到 300 秒。')
    catalog = value.get('models', [])
    if not isinstance(catalog, list) or len(catalog) > 10000: raise ValueError('模型目录过大或格式无效。')
    catalog = [model_metadata(item) for item in catalog]
    if len({item['id'] for item in catalog}) != len(catalog): raise ValueError('模型目录包含重复 ID。')
    default = _text(value.get('model', ''), '默认模型', empty=True)
    if default and 'models' not in value: catalog.append(model_metadata({'id': default, 'default': True}))
    catalog = _classify_catalog(catalog)
    wire_protocol = cli_api_protocol if protocol in CLI_API_PROTOCOLS else protocol
    options = _normalize_options(value.get('options', {}), wire_protocol, strict=strict_optional)
    model_overrides = _normalize_model_overrides(value.get('model_overrides', {}), wire_protocol, strict=strict_optional)
    harness = _normalize_native_harness(value.get('harness', {}), strict=strict_optional) if protocol in PROTOCOLS else {}
    quota_estimate = _normalize_quota_estimate(value.get('quota_estimate'), strict=strict_optional)
    return {'id': identity, 'label': _text(value.get('label', identity), '来源名称'), 'vendor': _text(value.get('vendor', 'custom'), '供应商', 100),
            'protocol': protocol, 'prompt_cache': prompt_cache, 'base_url': base_url, 'model': default, 'group': _text(value.get('group', ''), '令牌分组', 256, True),
            'user_agent': agent, 'auth': auth, 'headers': dict(headers), 'models': catalog, 'capabilities': _string_list(value.get('capabilities', []), '来源能力'),
            'timeout_seconds': timeout, 'max_output_tokens': budget, 'context_chars': context_chars, 'retry_count': retry_count,
            'retry_interval_seconds': retry_interval, 'options': options,
            'context_window_tokens': context_window_tokens, 'model_overrides': model_overrides,
            **({'harness': harness} if harness else {}),
            **({'quota_estimate': quota_estimate} if quota_estimate else {}),
            **({'cli_api_protocol': cli_api_protocol, 'api_source_id': api_source_id} if protocol in CLI_API_PROTOCOLS else {})}

def _normalize_quota_estimate(value, *, strict=True):
    """Optional local grant used for a balance estimate; None/0 disables it.

    Two exclusive forms: a repeating monthly grant (``monthly_usd`` +
    ``reset_day``) and a one-time credit such as a welcome voucher
    (``grant_usd`` + ``grant_date``). Both only subtract the spend this
    workbench recorded for the source; other apps and the web console are not
    included.
    """
    if value is None or value == {}: return None
    if not isinstance(value, dict):
        raise ValueError('额度估算设置无效。')
    if strict and (set(value) - {'monthly_usd', 'reset_day', 'grant_usd', 'grant_date'}):
        raise ValueError('额度估算设置无效。')
    amount, day = value.get('monthly_usd', 0), value.get('reset_day', 1)
    grant, since = value.get('grant_usd', 0), value.get('grant_date', '')
    if isinstance(amount, bool) or not isinstance(amount, (int, float)) or not 0 <= amount <= 100000: raise ValueError('每月额度须为 0 到 100000 美元。')
    if isinstance(grant, bool) or not isinstance(grant, (int, float)) or not 0 <= grant <= 100000: raise ValueError('一次性额度须为 0 到 100000 美元。')
    if amount > 0 and grant > 0: raise ValueError('额度估算只能选每月或一次性其中一种。')
    if isinstance(day, bool) or not isinstance(day, int) or not 1 <= day <= 28: raise ValueError('额度刷新日须为 1 到 28 的整数。')
    if grant > 0:
        if not isinstance(since, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', since):
            raise ValueError('一次性额度的起始日期须为 YYYY-MM-DD。')
        try:
            from datetime import date
            date.fromisoformat(since)
        except ValueError:
            raise ValueError('一次性额度的起始日期无效。') from None
        return {'grant_usd': float(grant), 'grant_date': since}
    return {'monthly_usd': float(amount), 'reset_day': day} if amount > 0 else None

def _read(data_dir=None):
    path = (Path(data_dir) if data_dir is not None else _DATA) / 'providers.json'
    if not path.exists(): return []
    try:
        value = json.loads(path.read_text(encoding='utf-8-sig'))
        if not isinstance(value, dict) or value.get('schema_version') != 1 or not isinstance(value.get('providers'), list): raise ValueError()
        items = [normalize(item, strict_optional=False) for item in value['providers']]
        if len({item['id'] for item in items}) != len(items): raise ValueError()
        return items
    except (OSError, ValueError, TypeError): raise ValueError('来源配置文件无效，原文件未修改。') from None

def _atomic(path, raw):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    temporary.write_bytes(raw)
    os.replace(temporary, path)

def _dpapi(raw, encrypt=False):
    if sys.platform != 'win32': raise MicuError('credential', '加密凭据仅支持 Windows 当前用户。')
    if not raw or len(raw) > 65536: raise MicuError('credential', '加密凭据大小无效。')
    class Blob(ctypes.Structure):
        _fields_ = [('cbData', ctypes.c_uint32), ('pbData', ctypes.POINTER(ctypes.c_ubyte))]
    library, kernel = ctypes.WinDLL('crypt32', use_last_error=True), ctypes.WinDLL('kernel32', use_last_error=True)
    operation = library.CryptProtectData if encrypt else library.CryptUnprotectData
    operation.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(Blob)]
    operation.restype = ctypes.c_int
    kernel.LocalFree.argtypes, kernel.LocalFree.restype = [ctypes.c_void_p], ctypes.c_void_p
    buffer = (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw)
    incoming, outgoing = Blob(len(raw), buffer), Blob()
    if not operation(ctypes.byref(incoming), None, None, None, None, 1, ctypes.byref(outgoing)): raise MicuError('credential', '当前 Windows 用户无法处理此加密凭据。')
    try: return ctypes.string_at(outgoing.pbData, outgoing.cbData)
    finally:
        ctypes.memset(buffer, 0, len(raw))
        if outgoing.pbData:
            ctypes.memset(outgoing.pbData, 0, outgoing.cbData)
            kernel.LocalFree(outgoing.pbData)

CLI_PROTOCOLS = {'cli_agy', 'cli_claude', 'cli_codex', 'cli_dsh', 'cli_kimi', 'cli_qoder'}
# CLI agent + a stored workbench API source; the key only reaches a local gateway.
CLI_API_PROTOCOLS = {'cli_claude', 'cli_codex', 'cli_dsh', 'cli_kimi'}
BUILTIN_PROVIDER_IDS = {'agy_cli', 'claude_cli', 'codex_cli', 'kimi_cli', 'qoder_cli'}


def is_cli(item):
    """Shell-mode sources run an external CLI agent; API budgets/probes do not apply."""
    return isinstance(item, dict) and item.get('protocol') in CLI_PROTOCOLS


def is_cli_api(item):
    return isinstance(item, dict) and item.get('protocol') in CLI_API_PROTOCOLS and not item.get('builtin')


def source_kind(item):
    """Model-picker category: 'api' (workbench agent loop over an API), 'cli'
    (external CLI agent with its own login and models), 'cli_api' (external CLI
    agent driven by a workbench API source through the local gateway)."""
    if not isinstance(item, dict): return 'api'
    if is_cli_api(item): return 'cli_api'
    if item.get('kind') in ('cli', 'cli_api'): return item['kind']
    return 'cli' if is_cli(item) else 'api'


def _builtin_agy():
    """Virtual read-only source for the local agy CLI; absent when agy is not installed.

    Listing sources never starts agy: only an already cached ``agy models``
    result is used. The models endpoint performs discovery on demand."""
    try:
        import cli_agy
        if not cli_agy.available(): return None
        rows = cli_agy.cached_models()
    except Exception: return None
    catalog = []
    for row in rows:
        try: catalog.append(model_metadata({'id': row['id'], 'label': row.get('label') or row['id']}))
        except ValueError: continue
    return {'id': cli_agy.PROVIDER_ID, 'label': cli_agy.LABEL, 'vendor': 'Google Antigravity CLI',
            'protocol': cli_agy.PROTOCOL, 'prompt_cache': 'off', 'base_url': '',
            'model': catalog[0]['id'] if catalog else '', 'group': '', 'user_agent': 'ModelWorkbench/2.0',
            'auth': {'mode': 'none', 'header': 'X-API-Key', 'prefix': ''}, 'headers': {}, 'models': catalog,
            'capabilities': ['cli_shell'], 'timeout_seconds': 0, 'max_output_tokens': 0, 'context_chars': 0,
            'retry_count': 0, 'retry_interval_seconds': DEFAULT_RETRY_INTERVAL, 'options': {},
            'context_window_tokens': 0, 'model_overrides': {}, 'builtin': True, 'readonly': True,
            'kind': 'cli', 'cli': 'agy', 'models_loaded': cli_agy.models_cached()}


def _builtin_cli(identity):
    if identity == 'agy_cli':
        item = _builtin_agy()
    else:
        import cli_registry
        name = identity.removesuffix('_cli')
        if name not in cli_registry.TYPES or not cli_registry.available(name):
            return None
        adapter = cli_registry.module('cli_' + name)
        rows = getattr(adapter, 'cached_models', lambda: [])()
        catalog = [model_metadata(row) for row in rows]
        default = next((r['id'] for r in catalog if r.get('default')), (catalog[0]['id'] if catalog else ''))
        item = {'id': identity, 'label': cli_registry.TYPES[name]['label']+' · 本机登录',
                'vendor': cli_registry.TYPES[name]['label'], 'protocol': 'cli_'+name,
                'prompt_cache': 'off', 'base_url': '', 'model': default, 'group': '', 'user_agent': 'ModelWorkbench/2.0',
                'auth': {'mode': 'cli'}, 'headers': {}, 'models': catalog,
                'capabilities': ['cli_shell'], 'timeout_seconds': 0, 'max_output_tokens': 0, 'context_chars': 0,
                'retry_count': 0, 'retry_interval_seconds': DEFAULT_RETRY_INTERVAL, 'options': {},
                'context_window_tokens': 0, 'model_overrides': {}, 'builtin': True, 'readonly': True,
                'kind': 'cli', 'cli': name, 'models_loaded': bool(getattr(adapter, 'models_cached', lambda: False)()), 'login_verified': False}
    if item:
        import cli_registry
        item.update(cli_registry.capabilities(item))
    return item


def _resolve_cli(item, rows):
    item = copy.deepcopy(item)
    if not is_cli(item):
        return item
    import cli_registry
    item.update(cli_registry.capabilities(item))
    target_id = item.get('api_source_id')
    if target_id:
        target = next((r for r in rows if r['id'] == target_id), None)
        if target is None or target['protocol'] not in PROTOCOLS:
            raise ValueError('CLI 引用的 API 来源不存在或不是普通 API。')
        if target['protocol'] not in cli_registry.TYPES[cli_registry.kind(item)]['api_protocols']:
            raise ValueError('CLI 与引用的 API 来源协议不兼容。')
        item['cli_api_protocol'] = target['protocol']
        item['api_source_snapshot'] = {k: copy.deepcopy(target.get(k)) for k in ('id','protocol','base_url','auth','headers','user_agent')}
        for field in ('base_url','auth','headers','user_agent','models','options','model_overrides','timeout_seconds','max_output_tokens','context_window_tokens'):
            item[field] = copy.deepcopy(target[field])
        if not item.get('model'):
            item['model'] = target['model']
    return item


def get_provider(identity):
    _id(identity)
    muted = muted_sources()
    _require_active(identity, muted)
    if identity == 'claude_cli':
        # Versions before native Claude permitted this ID on user-owned API sources.
        with _LOCK:
            rows = _read()
            existing = next((row for row in rows if row['id'] == identity), None)
        if existing is not None:
            _require_active(existing.get('api_source_id'), muted)
            return _resolve_cli(existing, rows)
    if identity in BUILTIN_PROVIDER_IDS:
        item = _builtin_cli(identity)
        if item is None: raise ValueError('该 API 来源尚未配置。')
        return item
    with _LOCK:
        rows = _read()
        item = next((row for row in rows if row['id'] == identity), None)
    if item is None: raise ValueError('该 API 来源尚未配置。')
    _require_active(item.get('api_source_id'), muted)
    return _resolve_cli(item, rows)

def providers():
    with _LOCK:
        rows = []
        muted = muted_sources()
        saved = _read()
        for raw in saved:
            if raw['id'] in muted or raw.get('api_source_id') in muted: continue
            try:
                item = _resolve_cli(raw, saved)
            except ValueError as error:
                rows.append({**raw, 'configured': False, 'has_key': False, 'configuration_error': str(error)})
                continue
            has_key = (_DATA / 'credentials' / ((item.get('api_source_id') or item['id']) + '.dpapi')).is_file()
            if item['auth']['mode'] == 'kimi_cli':
                try:
                    import kimi_auth
                    configured = kimi_auth.is_available() is True
                except Exception: configured = False
            else: configured = item['auth']['mode'] == 'none' or has_key
            rows.append({**item, 'configured':configured, 'has_key':has_key})
    for identity in sorted(BUILTIN_PROVIDER_IDS):
        if identity in muted: continue
        builtin = _builtin_cli(identity)
        if builtin is not None and all(row['id'] != builtin['id'] for row in rows):
            rows.append({**builtin, 'configured': True, 'has_key': False})
    import source_health
    return _picker_sources(rows, source_health.summary(_DATA)['providers'])

def get_key(identity, expected=None):
    """Bind credential selection to the exact endpoint/auth snapshot used by a request."""
    with _LOCK:
        item = get_provider(identity)
        if expected is not None and (not isinstance(expected, dict) or any(item.get(field) != expected.get(field) for field in ('id', 'auth', 'base_url', 'protocol','api_source_id','api_source_snapshot','cli_api_protocol'))):
            raise MicuError('config_changed', 'API 来源的地址、协议或鉴权已更改，请重新发起任务；未读取新凭据或发送请求。')
        return _get_key_from_snapshot(get_provider(item['api_source_id']) if item.get('api_source_id') else item)

def openai_image_key(data_dir, identity, *, check_only=False):
    """Read a pinned, direct OpenAI source without rebinding the process-wide registry."""
    _id(identity)
    root = Path(data_dir).resolve()
    _require_active(identity, muted_sources(root))
    with _LOCK:
        item = next((row for row in _read(root) if row['id'] == identity), None)
        if (not item or item['protocol'] not in ('responses', 'chat_completions')
                or item.get('api_source_id') or item['auth']['mode'] != 'bearer'
                or item['base_url'].rstrip('/') not in ('https://api.openai.com', 'https://api.openai.com/v1')
                or any(k.lower() in ('openai-organization', 'openai-project') for k in item.get('headers', {}))):
            # Never silently drop billing selectors or forward a relay's key to OpenAI.
            raise ValueError('需要直连的 OpenAI 官方来源。')
        if check_only:
            return (root / 'credentials' / (identity + '.dpapi')).is_file()
        return _get_key_from_snapshot(item, data_dir=root)


def bailian_video_key(data_dir, identity, *, check_only=False):
    """Use the selected mainland DashScope key, never a compatible gateway or CLI link."""
    _id(identity)
    root = Path(data_dir).resolve()
    _require_active(identity, muted_sources(root))
    with _LOCK:
        item = next((row for row in _read(root) if row['id'] == identity), None)
        if (not item or item['protocol'] not in ('chat_completions', 'responses')
                or item.get('api_source_id') or item['auth']['mode'] != 'bearer' or item.get('headers')
                or item['base_url'].rstrip('/') not in ('https://dashscope.aliyuncs.com',
                    'https://dashscope.aliyuncs.com/compatible-mode/v1', 'https://dashscope.aliyuncs.com/api/v1')):
            raise ValueError('需要北京地域直连的百炼来源。')
        if check_only:
            return (root / 'credentials' / (identity + '.dpapi')).is_file()
        return _get_key_from_snapshot(item, data_dir=root)


def _get_key_from_snapshot(item, *, data_dir=None):
    # Caller holds _LOCK: do not re-read configuration when choosing a credential.
    if is_cli(item) and not is_cli_api(item): raise MicuError('cli_source', 'CLI 外壳来源不使用 API 密钥，也不能发送 API 请求。')
    if item['auth']['mode'] == 'none': return ''
    if item['auth']['mode'] == 'kimi_cli':
        try:
            import kimi_auth
            key = kimi_auth.get_token()
        except Exception: raise MicuError('kimi_cli_auth', '无法取得 Kimi CLI 本机登录授权，请先在 Kimi CLI 登录后重试。') from None
        if not isinstance(key, str) or not key or len(key) > 8192 or any(ord(c) < 33 or ord(c) > 126 for c in key): raise MicuError('kimi_cli_auth', 'Kimi CLI 返回的授权格式无效。')
        return key
    try:
        root = _DATA if data_dir is None else data_dir
        with (root / 'credentials' / (item['id'] + '.dpapi')).open('rb') as handle: encrypted = handle.read(65537)
        key = _dpapi(encrypted).decode('utf-8').strip()
    except FileNotFoundError: raise MicuError('missing_key', '该来源尚未保存加密密钥。') from None
    except (OSError, UnicodeError): raise MicuError('credential', '无法读取本机加密密钥。') from None
    if not key or len(key) > 8192 or any(ord(c) < 33 or ord(c) > 126 for c in key): raise MicuError('credential', '密钥格式无效，请重新保存。')
    return key

def save_provider(record, key=''):
    muted = muted_sources()
    if isinstance(record, dict) and record.get('protocol') in CLI_PROTOCOLS - CLI_API_PROTOCOLS:
        raise ValueError('内置的 CLI 外壳来源由本机 CLI 提供，不能编辑或删除。')
    if isinstance(record, dict) and record.get('api_source_id'):
        # A saved link remains editable even while its API owner is muted.
        owner = _id(record['api_source_id'])
        if owner in muted:
            with _LOCK:
                target = next((row for row in _read() if row['id'] == owner), None)
            if target is None: raise ValueError('该 API 来源尚未配置。')
        else:
            target = get_provider(owner)
        if target['protocol'] not in PROTOCOLS:
            raise ValueError('只能复用普通 API 来源，不能形成 CLI 引用链。')
        if key:
            raise ValueError('复用 API 来源时无需再次填写密钥。')
        record = {**record, 'base_url': target['base_url'], 'cli_api_protocol': target['protocol'],
                  'auth': {'mode':'bearer'}, 'models': [], 'options': {}, 'model_overrides': {}}
    item = normalize(record)
    if not isinstance(key, str): raise ValueError('密钥输入必须是字符串。')
    key = key.strip()
    if key and (len(key) > 8192 or any(ord(c) < 33 or ord(c) > 126 for c in key)): raise ValueError('密钥不得包含空白或非 ASCII 字符。')
    if key and item['auth']['mode'] == 'kimi_cli': raise ValueError('Kimi CLI 登录模式不接受静态密钥，请保持密钥输入为空。')
    with _LOCK:
        items = _read()
        previous = next((i for i, entry in enumerate(items) if entry['id'] == item['id']), None)
        if item['id'] in BUILTIN_PROVIDER_IDS and not (item['id'] == 'claude_cli' and previous is not None):
            raise ValueError('内置的 CLI 外壳来源由本机 CLI 提供，不能编辑或删除。')
        if previous is None: items.append(item)
        else: items[previous] = item
        if key: _atomic(_DATA / 'credentials' / (item['id'] + '.dpapi'), _dpapi(key.encode('utf-8'), True))
        _atomic(_DATA / 'providers.json', json.dumps({'schema_version': 1, 'providers': items}, ensure_ascii=False, indent=2).encode('utf-8'))
    # The policy can change during an edit. A committed save must not
    # throw StopIteration when its owner is now hidden from the picker.
    return next((row for row in providers() if row['id'] == item['id']),
                {**item, 'configured': False, 'has_key': False, 'muted': True, 'picker_unavailable': True})

REMOVED_FILE = 'removed_providers.json'
MAX_REMOVED = 50


def delete_provider(identity):
    """Remove one user-owned source: its entry (with its model catalog) and its encrypted key.

    Built-in CLI shells cannot be removed, and a source that other CLI sources reuse
    (api_source_id) stays until they are removed or re-bound. Chats keep the provider id and
    simply show it as missing; the default model falls back automatically. The removed entry,
    which holds no secret, is kept in removed_providers.json so its settings can be re-entered.
    """
    _id(identity)
    with _LOCK:
        items = _read()
        index = next((i for i, entry in enumerate(items) if entry['id'] == identity), None)
        if index is None:
            if identity in BUILTIN_PROVIDER_IDS:
                raise ValueError('内置的 CLI 外壳来源由本机 CLI 提供，不能删除。')
            raise ValueError('该 API 来源尚未配置。')
        users = [entry.get('label') or entry['id'] for entry in items if entry.get('api_source_id') == identity]
        if users:
            raise ValueError('这些 CLI 来源复用了它：' + '、'.join(users) + '。请先删除或改绑它们再删除。')
        removed = items.pop(index)
        _atomic(_DATA / 'providers.json', json.dumps({'schema_version': 1, 'providers': items}, ensure_ascii=False, indent=2).encode('utf-8'))
        (_DATA / 'credentials' / (identity + '.dpapi')).unlink(missing_ok=True)
        try:
            history = json.loads((_DATA / REMOVED_FILE).read_text(encoding='utf-8'))
            history = history if isinstance(history, list) else []
        except (OSError, ValueError):
            history = []
        history.append({'removed_at': time.strftime('%Y-%m-%dT%H:%M:%S'), 'provider': removed})
        _atomic(_DATA / REMOVED_FILE, json.dumps(history[-MAX_REMOVED:], ensure_ascii=False, indent=2).encode('utf-8'))
    return {'deleted': identity, 'label': removed.get('label', identity)}

def _group_models(item):
    """Public 4Router Claude Code group listing; never use this source's CLI-only key."""
    import quota
    status, doc, _ = quota._request_json('https://4router.net/api/pricing', {'Accept': 'application/json'}, 20)
    if status != 200 or not isinstance(doc, dict) or doc.get('success') is not True or not isinstance(doc.get('data'), list):
        raise MicuError('models_format', '4Router 未返回有效的公开分组目录，已保留原目录。')
    ids = []
    for row in doc['data']:
        if not isinstance(row, dict) or not isinstance(row.get('enable_groups'), list):
            raise MicuError('models_format', '4Router 公开分组目录不完整，已保留原目录。')
        if item['group'] not in row['enable_groups']: continue
        if not isinstance(row.get('supported_endpoint_types'), list):
            raise MicuError('models_format', '4Router 未列出分组模型的端点，已保留原目录。')
        if 'anthropic' in row['supported_endpoint_types']: ids.append(row.get('model_name'))
    if not ids:
        _record_directory_state(item, False)
        raise MicuError('models_empty', '4Router 没有列出该分组的 Anthropic 模型，已保留原目录。')
    return ids


def _api_model_ids(item):
    import transport
    ids, cursors, extra = [], set(), {}
    secret = get_key(item['id'], expected=item)
    for _ in range(50):
        kind, payload = transport._request(item, '/v1/models', key=secret, timeout_seconds=30, **extra)
        if (kind != 'json' or not isinstance(payload, dict) or not isinstance(payload.get('data'), list)
                or payload.get('success') is False or payload.get('error')
                or type(payload.get('has_more', False)) is not bool):
            raise MicuError('models_format', '模型目录响应格式无效，已保留原目录。')
        for row in payload['data']:
            mid = row.get('id') if isinstance(row, dict) else None
            if not isinstance(mid, str): raise MicuError('models_format', '目录缺少模型 ID，已保留原目录。')
            # Google's OpenAI list returns resource names (models/<id>), while
            # chat requests and documented metadata use the bare model code.
            # Keep other providers' namespaced IDs unchanged.
            if item['base_url'].rstrip('/') == 'https://generativelanguage.googleapis.com/v1beta/openai':
                mid = mid.removeprefix('models/')
            if not secret or secret not in mid: ids.append(mid)
        if len(ids) > 10000: break
        if not payload.get('has_more'): return ids
        cursor = payload.get('last_id')
        if not isinstance(cursor, str) or not cursor or len(cursor) > 256 or cursor in cursors or (secret and secret in cursor): break
        cursors.add(cursor)
        extra = {'after_model': cursor}
    raise MicuError('models_format', '模型目录分页不完整或超出上限，已保留原目录。')


def models(identity, refresh=False):
    return model_catalogs(identity, refresh)['models']


def model_catalogs(identity, refresh=False):
    item = get_provider(identity)
    if not isinstance(refresh, bool): raise ValueError('refresh 必须是布尔值。')
    catalog = _model_catalog(item, refresh)
    owner = item.get('api_source_id') or identity
    shared = {source['id']: picker_catalog(source, catalog) for source in providers()
              if (source.get('api_source_id') or source['id']) == owner}
    return {'models': shared.get(identity, []), 'source_catalogs': shared}


def _model_catalog(item, refresh):
    identity = item['id']
    if item.get('builtin'):
        import cli_registry
        return _classify_catalog([model_metadata(row) for row in cli_registry.module(item).list_models(refresh=refresh)])
    if not refresh: return copy.deepcopy(item['models'])
    owner = item.get('api_source_id')
    if owner:
        _model_catalog(get_provider(owner), refresh=True)
        current = get_provider(identity)
        if current.get('api_source_id') != owner: raise MicuError('config_changed', 'CLI 引用的 API 来源已更改，请重新刷新。')
        return current['models']
    if is_cli_api(item):
        if not (item['protocol'] == 'cli_claude' and item['base_url'] in ('https://4router.net','https://4router.net/v1')
                and item['group'] in ('ClaudeMax','ccMax-sale')):
            return copy.deepcopy(item['models'])  # manual directory; never send a CLI-only key
        ids = _group_models(item)
    else:
        ids = _api_model_ids(item)
        if not ids:
            _record_directory_state(item, False)
        if not ids and item['models']:
            # A relay group with no usable channel lists nothing (seen with 4Router
            # ClaudeExtern answering 503 unsupported_model). Never let that erase the
            # configured catalog, the default model or the user's selections.
            raise MicuError('models_empty', '上游返回的模型目录为空（分组暂无可用模型或渠道故障），已保留原目录。')
    existing, catalog = {row['id']: row for row in item['models']}, {}
    for mid in ids:
        if not isinstance(mid, str): raise MicuError('models_format', '目录缺少模型 ID，已保留原目录。')
        if mid not in catalog:
            catalog[mid] = copy.deepcopy(existing[mid]) if mid in existing else model_metadata({'id': mid, 'default': mid == item['model']})
    result = _classify_catalog(list(catalog.values()))
    with _LOCK:
        if get_provider(identity) != item: raise MicuError('config_changed', '目录刷新期间来源配置已更改；已保留新配置，请重新刷新。')
        if ids:
            _record_directory_state(item, True)
        # Only replace the owning catalog. Preserve unrelated raw records, user
        # settings, historical defaults and encrypted credentials byte-for-byte.
        path = _DATA / 'providers.json'
        doc = json.loads(path.read_text(encoding='utf-8-sig'))
        row = next(r for r in doc['providers'] if r['id'] == identity)
        if row.get('models') != result:
            row['models'] = result
            _atomic(path, json.dumps(doc, ensure_ascii=False, indent=2).encode('utf-8'))
        return result

def reclassify_cached():
    """Persist inferred labels locally without network calls or changing defaults/verification."""
    with _LOCK:
        items = _read()
        _atomic(_DATA / 'providers.json', json.dumps({'schema_version': 1, 'providers': items}, ensure_ascii=False, indent=2).encode('utf-8'))
    return providers()
