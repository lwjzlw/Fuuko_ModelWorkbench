"""Reviewed full-agent picker profiles. Raw provider catalogs remain addressable by exact ID."""
from __future__ import annotations

import re
from urllib.parse import urlsplit


# Ordered within a brand by generation and general agent capability. This is a
# conservative recommendation floor (DeepSeek Flash), not a benchmark score.
# In particular, tool support or a large context window alone is insufficient.
BRANDS = {
    'GPT': ('gpt-6.3-astra', 'gpt-6.2-astra', 'gpt-6.2-sol', 'gpt-6.1-sol', 'gpt-6.1-terra', 'gpt-6-astra', 'gpt-6-sol',
            'gpt-6-luna', 'gpt-5.6-luna'),
    'Claude': ('claude-fable-5-2', 'claude-opus-5-6', 'claude-opus-5-5', 'claude-sonnet-5-6', 'claude-sonnet-5-5', 'claude-fable-5-1',
               'claude-fable-5', 'claude-opus-5', 'claude-sonnet-5'),
    'Gemini': ('gemini-4-carbon', 'gemini-pro-orchestrator', 'gemini-4-neon', 'gemini-pro-orchestrator-neon',
               'gemini-4-hydrogen', 'gemini-pro-orchestrator-argon'),
    # Keep Pro addressable by exact ID for earlier conversations. Reordering
    # alone would bring it back on single-choice providers if Flash were down.
    'DeepSeek': ('deepseek-flash', 'deepseek-v4.1-flash'),
    'Qwen': ('qwen4-max', 'qwen3.8-max', 'qwen3.7-max'),
    'Kimi': ('kimi-k3.1-pro', 'kimi-k3', 'kimi-k2.7-code'),
    'GLM': ('glm-5.4', 'glm-5.3', 'glm-5.2'),
    'Grok': ('grok-4.7', 'grok-4.6', 'grok-4.5'),
    'MiniMax': ('minimax-m4', 'minimax-m3', 'minimax-m3.1-flash'),
    'Step': ('step-5',),
    'MiMo': ('mimo-v2.6-pro', 'mimo-v2.6-pro-ultraspeed'),
}
PROFILES = {name: (brand, index * 100 + order)
            for index, (brand, models) in enumerate(BRANDS.items()) for order, name in enumerate(models)}
# LocalLLM publishes these routing modes in /v1/models. Their generic IDs
# (especially "auto") mean something else on other providers and CLI bindings.
LOCAL_MODES = {'auto': '本机自动', 'fast': '本机轻档', 'daily': '本机强档'}
MODEL_ALIASES = {'k3.1-pro': 'kimi-k3.1-pro', 'k3.1-pro-highspeed': 'kimi-k3.1-pro',
                 'kimi-k3.1-pro-highspeed': 'kimi-k3.1-pro', 'k3': 'kimi-k3', 'k3-256k': 'kimi-k3'}
CLI_NAMES = {'agy': 'Antigravity', 'claude': 'Claude Code', 'codex': 'Codex', 'dsh': 'DSH',
             'kimi': 'Kimi Code', 'qoder': 'Qoder'}
HOST_NAMES = {'micuapi.ai': 'Micu', 'zhiqiao.ai': '智桥', '4router.net': '4Router',
              'api.deepseek.com': 'DeepSeek', 'api.openai.com': 'OpenAI', 'api.kimi.com': 'Kimi',
              'generativelanguage.googleapis.com': 'Google', 'dashscope.aliyuncs.com': '百炼',
              'dashscope-intl.aliyuncs.com': '百炼', 'dashscope-us.aliyuncs.com': '百炼'}
NAMESPACES = {'deepseek', 'vanchin', 'zhipu', 'minimax', 'kimi', 'kimi-code', 'stepfun', 'xiaomi'}


def host(source):
    return (urlsplit(source.get('base_url', '')).hostname or '').lower().removeprefix('www.')


def short_name(source):
    if source.get('builtin'):
        return CLI_NAMES.get(source['protocol'].removeprefix('cli_'), source['label'])
    vendor = source.get('vendor', '').lower()
    if vendor == 'sub2api':
        return 'Sub2API'
    return HOST_NAMES.get(host(source)) or source.get('label') or source['id']


def set_labels(sources):
    owners = {row['id']: row for row in sources if not row.get('api_source_id')}
    groups = {}
    eligible_owners = {row.get('api_source_id') or row['id'] for row in sources
                       if row.get('models') and not row.get('picker_unavailable')}
    for identity in eligible_owners.intersection(owners):
        owner = owners[identity]
        groups.setdefault(short_name(owner), set()).add(owner.get('group', ''))
    for source in sources:
        owner = owners.get(source.get('api_source_id'), source)
        name = short_name(owner)
        group = owner.get('group', '')
        if len(groups.get(name, ())) <= 1:
            group = ''
        group = re.sub(r'【稳定】$', '', group).strip()
        cli = source.get('protocol', '').removeprefix('cli_')
        executor = CLI_NAMES.get(cli, '') if not source.get('builtin') else ''
        source.update(picker_source_label=name, picker_group_label=group,
                      picker_label=' · '.join(part for part in (name, group, executor) if part))


def curated(source, catalog):
    if source.get('configured') is False or source.get('picker_unavailable'):
        return []
    blocked = set(source.get('picker_unavailable_models', ()))
    catalog = [row for row in catalog if row.get('selectable', True) and row['id'] not in blocked]
    if source.get('protocol') == 'cli_agy':
        import reasoning_effort
        catalog = reasoning_effort.fold_model_variants(source, catalog)
    qoder = source.get('protocol') == 'cli_qoder'
    local = (source.get('id') == 'local_llm' and source.get('vendor') == 'local'
             and source.get('protocol') == 'chat_completions' and not source.get('api_source_id')
             and urlsplit(source.get('base_url', '')).hostname in ('127.0.0.1', 'localhost', '::1'))
    one_per_brand = qoder or HOST_NAMES.get(host(source)) == '百炼'
    candidates = []
    for row in catalog:
        if local:
            mode = row['id']
            if mode not in LOCAL_MODES:
                continue
            row = {**row, 'label': LOCAL_MODES[mode]}
            profile = ('本地 AI', len(BRANDS) * 100 + tuple(LOCAL_MODES).index(mode))
        else:
            name = (row.get('label', row['id']) if qoder else row['id']).lower()
            prefix, sep, tail = name.partition('/')
            if sep and prefix in NAMESPACES:
                name = tail
            canonical = MODEL_ALIASES.get(name, name)
            profile = PROFILES.get(canonical)
        if not profile:
            continue
        caps = set(row.get('capabilities', ()))
        if ('non_chat' in caps or (row.get('capability_source') == 'configured'
                                   and not caps.intersection(('tools', 'tool')))):
            continue
        brand, rank = profile
        candidates.append({**row, 'picker_brand': brand, 'picker_rank': rank,
                           'family': 'local' if local else brand.lower(), 'capabilities': list(dict.fromkeys(
                               [*row.get('capabilities', ()), 'text', 'tools']))})
    # Prefer a provider's unnamespaced ID when both spellings are equally ranked.
    candidates.sort(key=lambda row: (row['picker_rank'], '/' in row['id'], row['id'].casefold()))
    if not one_per_brand:
        return candidates
    best = {}
    for row in candidates:
        best.setdefault(row['picker_brand'], row)
    return list(best.values())
