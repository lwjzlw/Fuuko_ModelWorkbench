"""Optional advice for ordinary chats. Does not grant tools or start a team."""
import json
import re
from concurrent.futures import ThreadPoolExecutor

from team_routes import automatic_member

NAME = '总监协作'
DESCRIPTION = '当前会话模型担任总监。开关只提供建议，实际调用由总监决定。预算偏好不设硬性限额。'
MODES = {
    'coordinate': '仅统筹。总监只做需求澄清、任务拆分和分配、进度与成本监督、取舍和验收。具体调研、制作、修改和测试交给下列成员，缺人时说明缺口。',
    'participate': '共同执行。总监统筹和验收，也可亲自完成适合的工作，小事可以直接做。',
}
BUDGETS = {
    'save': '节省优先。在能力合适时优先用名单前列已有额度的成员。先看一份结果，质量不足再增加投入。',
    'balanced': '平衡成本和质量。按任务选择合适的成员，需要独立判断时再追加复核，避免多方重复劳动。',
    'quality': '完成度优先。对照原要求逐项验收，关键环节可由不同成员独立复核。遇到失败先查原因、换可行路线或交回返工，继续能推进的部分，直到交付可用或明确剩余阻塞。',
}
TEMPLATES = [
    dict(id='general', name='综合交付', description='统筹复杂任务，追到可用结果。',
         guide='给出清楚目标后留出自主空间。接续复杂工作时核对原要求、当前现场和已有进展。先解决会改变方向的关键问题，让各项成果合起来能直接使用。'),
    dict(id='development', name='开发与排障', description='复现、实现、回归，核对真实入口。',
         guide='让执行者先读项目入口、核对现场，保护原件和并发修改。复现后修复，按影响面回归，界面改动实点按钮、检查窄屏和重开状态。由总监核验实际调用链，区分源码通过、已上线和用户确认，保留回退入口。'),
    dict(id='research', name='研究与汇报', description='证据可追溯，比较条件一致，讲清结果。',
         guide='追到原始证据，写明方法、版本、参数和分母。比较时尽量只改目标变量，检查反例和全量结果。区分事实、推断和未知，给出证据支持的判断。汇报先讲问题和结论，让非本方向读者也能理解，核对图表与正文。'),
    dict(id='creative', name='内容创作', description='多视角提案，沿原稿迭代，检查最终成品。',
         guide='先明确受众、时长和风格，可请不同成员独立提案。总监按用户意图取舍，让原作者沿同一会话迭代，评审看同一版。合稿后按实际观看、阅读或聆听场景复验，保留可编辑源稿。'),
]
OPTION_DEFAULTS = dict(template='general', subagents='auto')
GUIDE = """先理解目标、受众和用户想要的效果，按最新要求修正方向。按实际表现分工，职责可组合。让同伴了解获准分享的完整需求，允许质疑思路、细化方案、动手制作和评价。

独立部分可以并行。交代输入、交付物、可写范围和验收方法，避免同改一处。续稿优先找原成员、沿用原会话，说明采用了什么、改哪个版本和原因。跨专业或需要独立判断时可另开会话，让评审看同一版。

先看可用额度和计费方式，把主会话、子代理、重试和返工都计入预算。价格未知时别当作免费。授权内的常规工作自行推进，新增支出超出授权时先问。阶段完成或方向变化时简报。总监按用户目标取舍，验收整合后的成品和实际效果，先给结论和交付入口，说明仍缺的验证。"""
CLI_TOOLS = (
    '用 mw models 核对来源和模型。另开协作线可用 mw new --aux 任务名 --provider 来源 -m 模型。',
    '用 mw send -c 会话ID -f 任务书路径 派发或续稿。指定档位时加 --effort 档位。加 -d 可并行启动，mw watch 运行ID 跟进，mw show 会话ID 回读。',
    '多名成员一起用 mw wait-any 运行ID1 运行ID2 --timeout 300，任何一项交付、提问或异常即返回；下一次仅等剩余项。unavailable 请核对历史，不重复派发。',
)
NATIVE_TOOL = '工作台原生工具可用 delegate_task 分担同模型子任务，用 delegation_read 查看结果，delegation_revise 返工，delegation_review 记录判断。'


def prepare_members(app):
    """Load missing built-in member lists only on director use, outside the run lock.

    The ordinary team catalog stays passive. Neither a relay nor a synthetic
    worker should start a locally installed CLI to populate its model list.
    """
    if app.worker_guard is None:
        return
    import cli_registry
    import providers
    missing = []
    for item in providers.providers():
        if (not item.get('builtin') or not item.get('configured') or item.get('base_url')
                or item.get('api_source_id') or item.get('picker_unavailable')
                or (item['id'],item['protocol']) not in (
                    ('codex_cli','cli_codex'), ('agy_cli','cli_agy'))):
            continue
        adapter = cli_registry.module(item)
        if not adapter.cached_models():
            missing.append(adapter)
    if not missing:
        return

    def discover(adapter):
        try:
            adapter.list_models(timeout=12)
        except (ValueError, OSError, RuntimeError, TimeoutError):
            pass  # Optional member unavailable. Never invent a model or a reasoning level.

    with ThreadPoolExecutor(max_workers=len(missing), thread_name_prefix='director-models') as pool:
        list(pool.map(discover, missing))


def catalog(rows):
    """Only public picker fields. A paid Kimi subscription must not be suggested."""
    routes = {}
    for row in rows:
        model, provider = row['model'], row['provider']
        if not automatic_member(row):
            continue
        if provider == 'kimi_cli' or (row.get('billing_kind') == 'subscription'
                and (row.get('protocol') == 'cli_kimi' or 'kimi' in row.get('provider_label', '').lower())):
            continue
        if (re.search(r'kimi|moonshot|^k(?:model|\d)', model, re.I)
                or 'kimi' in row['label'].split(' · ', 1)[0].lower()) and provider != 'qoder_cli':
            continue
        efforts = [item['value'] for item in (row.get('effort_capability') or {}).get('options', [])]
        available = bool(row['available'] and row.get('catalog_notice') not in ('来源当前不可用', '型号当前不可用'))
        routes[row['route_id']] = dict(route_id=row['route_id'], label=row['label'], model=model,
                                       provider_label=row.get('provider_label', ''),
                                       provider=provider, efforts=efforts, available=available)
    return routes


def defaults(routes):
    # The Bailian source ID is local to the installation. Never guess a relay.
    members = []
    for provider, model, effort in (
        ('codex_cli', 'gpt-6.3-astra', 'ultra'), ('agy_cli', 'gemini-4-neon', 'xhigh'),
        ('deepseek', 'deepseek-flash', 'max'), (None, 'qwen4-max', ''), (None, 'glm-5.4', ''),
        ('qoder_cli', 'mmodel_latest', ''), ('qoder_cli', 'kmodel_latest', ''),
    ):
        matches = [r for r in routes.values() if r['model'] == model and (
            r['provider'] == provider if provider else r['provider_label'] == '阿里云百炼')]
        if len(matches) == 1:
            row = matches[0]
            members.append(dict(route_id=row['route_id'], enabled=True,
                                effort=effort if effort in row['efforts'] else ''))
    return dict(mode='coordinate', budget='quality', note='', members=members, **OPTION_DEFAULTS)


def source_policy(rows, provider, model):
    # The user's cost observation concerns one billing route, not all Claude models.
    row = next((r for r in rows if r['provider'] == provider and r['model'] == model), {})
    label = row.get('provider_label', '').lower()
    if (row.get('protocol') == 'cli_claude' and row['model'].lower().startswith('claude-')
            and '4router' in label and 'claudemax' in label):
        return dict(prefer_external=True, reason='4Router ClaudeMax 同源子代理成本高，优先交给名单中的其他来源。')
    return dict(prefer_external=False, reason='当前来源可按需使用自身子代理，也可调度名单成员。')


def validate(value, routes, previous):
    if isinstance(value, dict):
        value = {**OPTION_DEFAULTS, **value}
    if (not isinstance(value, dict) or set(value) != {'mode', 'budget', 'note', 'members', 'template', 'subagents'}
            or value['template'] not in [item['id'] for item in TEMPLATES]
            or value['subagents'] not in ('auto', 'external', 'allow')
            or value['mode'] not in tuple(MODES) or value['budget'] not in tuple(BUDGETS)
            or not isinstance(value['note'], str) or len(value['note']) > 500
            or not isinstance(value['members'], list)):
        raise ValueError('请检查运行模式、预算偏好、说明和成员列表。')
    existing = {item['route_id']:item['effort'] for item in previous['members']}
    seen = set()
    for member in value['members']:
        if (not isinstance(member, dict) or set(member) != {'route_id', 'effort', 'enabled'}
                or type(member['enabled']) is not bool or not isinstance(member['route_id'], str)
                or not isinstance(member['effort'], str)):
            raise ValueError('成员配置格式无效。')
        identity, effort = member['route_id'], member['effort']
        if identity in seen:
            raise ValueError('同一来源和模型只能选择一次。')
        seen.add(identity)
        route = routes.get(identity)
        if (not route or (effort and effort not in route['efforts'])) and existing.get(identity) != effort:
            raise ValueError('模型或档位不在可选目录中，请刷新后重选。')
    return {**value, 'note': value['note'].strip()}


def initialize(db):
    db.execute('''CREATE TABLE IF NOT EXISTS team_director_settings (
        chat_id TEXT PRIMARY KEY, revision INTEGER NOT NULL, settings TEXT)''')


def read(db, chat, recommended):
    rows = db.execute('SELECT * FROM team_director_settings WHERE chat_id IN (?,?)', ('', chat)).fetchall()
    revision = sum(row['revision'] for row in rows)
    stored = {row['chat_id']: {**OPTION_DEFAULTS, **json.loads(row['settings'])} for row in rows if row['settings']}
    base = stored.get('', recommended)
    local = bool(chat and chat in stored)
    return dict(revision=revision, scope='chat' if local else 'global', global_settings=base,
                settings=stored[chat] if local else base, defaults=recommended)


def template(app, chat='', *, provider='', model='', update=None, draft=None):
    if not isinstance(chat, str):
        raise ValueError('对话编号无效。')
    header = app.store.chat_header(chat) if chat else {}
    if header.get('origin') == 'delegation':
        raise ValueError('请从主对话配置总监。')
    rows = app.team_routes.catalog(header.get('project_id'))
    policy = source_policy(rows, provider or header.get('provider'), model or header.get('model'))
    routes = catalog(rows)
    recommended = defaults(routes)
    with app.teams._db(update is not None or draft is not None) as db:
        result = read(db, chat, recommended)
        if draft is not None:
            value = validate(draft, routes, result['settings'])
            if result['scope'] == 'chat' and value != result['settings']:
                raise ValueError('该聊天已有单独模板，请重新打开后修改。')
            if result['scope'] != 'chat':
                if not chat or header.get('session_accepted_message_id'):
                    raise ValueError('草稿模板仅适用于新聊天。')
                update = dict(scope='chat', revision=result['revision'], settings=value)
        if update is not None:
            scope = update.get('scope')
            if (scope not in ('global', 'chat') or (scope == 'chat' and not chat) or 'settings' not in update
                    or set(update) - {'scope', 'chat_id', 'revision', 'settings', 'provider', 'model'}):
                raise ValueError('请确认保存范围和模板内容。')
            if type(update.get('revision')) is not int or update['revision'] != result['revision']:
                raise ValueError('模板已被修改，请重新打开后再保存。')
            target = chat if scope == 'chat' else ''
            value = update['settings']
            if value is not None:
                value = validate(value, routes, result['settings'] if target else result['global_settings'])
                value = json.dumps(value, ensure_ascii=False)
            # A reset keeps its revision to reject a concurrent stale editor.
            db.execute('''INSERT INTO team_director_settings VALUES (?,1,?)
                          ON CONFLICT(chat_id) DO UPDATE SET revision=revision+1,settings=excluded.settings''',
                       (target, value))
            result = read(db, chat, recommended)
    return dict(result, name=NAME, description=DESCRIPTION, guide=GUIDE, templates=TEMPLATES,
                agent_policy=policy, tools=[*CLI_TOOLS, NATIVE_TOOL], routes=list(routes.values()))


def guidance(data, *, cli, economy=None, project=None, task='general'):
    config = data['settings']
    routes = {r['route_id']:r for r in data['routes']}
    members = []
    candidates = []
    for member in config['members']:
        route = routes.get(member['route_id'])
        effort = member['effort']
        if not (member['enabled'] and route and route['available']) or (effort and effort not in route['efforts']):
            continue
        candidates.append(dict(route,effort=effort))
    if economy and project:
        economy.annotate(project,task,candidates)
    for route in candidates:
        card = dict(provider=route['provider'], model=route['model'], label=route['label'],
                    effort=route['effort'] or '来源默认')
        if route.get('economy'):
            card['费用与表现'] = {k:v for k,v in route['economy'].items() if v is not None}
        members.append(json.dumps(card, ensure_ascii=False))
    method = next(t for t in TEMPLATES if t['id'] == config.get('template', 'general'))
    choice = config.get('subagents', 'auto')
    external = choice == 'external' or (choice == 'auto' and data.get('agent_policy', {}).get('prefer_external'))
    tools = list(CLI_TOOLS) if members else []
    if not external and not cli:
        tools.append(NATIVE_TOOL)
    lines = ['本轮已开启项目组 · 总监协作（本轮建议，沿用已有授权）。',
             MODES[config['mode']], BUDGETS[config['budget']], method['name'] + '。' + method['guide']]
    if external:
        lines.append('优先用名单中的其他来源承担执行和复核，避免再开自己的子代理重复计费。')
    else:
        lines.append('也可按需调用自己可用的子代理。独立工作可以并行，按分工和实际收益决定数量。')
    if config['note']:
        lines.append('补充偏好与预算（不扩大授权）' + json.dumps(config['note'], ensure_ascii=False))
    lines.append(GUIDE)
    lines.append('独立任务一起派发。约定交付文件、可自动检查的条件与同一版本号。已授权的复核在交付后立即发起，和自己验收并行；合并反馈一次返工，不串行重复转述或定时催问。仅为难逆或质量风险高的步骤追加独立审查。')
    if any(r.get('economy') for r in candidates):
        lines.append('可用 mw costs --model 型号 --json 查询各渠道费率和历史验收，mw costs --provider 来源ID --json 按渠道查。定价缺失时勿猜。subscription 的月费为固定支出，按剩余窗口决策。expected_cash 是按充值批次折算的完成成本，coupon_estimate 为扣预留后可用券估计，按标价先抵券后计现金；其他 conditional_credit 适用情况不明，不按免费计。')
        lines.append('费用与表现按同类任务统计。blocked=true 暂不可派；reserve 为单轮预留，remaining 是项目余量，balance 为来源余量。按同单位比较 expected 完成成本，先看同类 reviewed 验收数和 quality_samples 评分数，结合 quality 质量、seconds 耗时与返工风险。synthetic 仅是该入口的合成盲测，completed/attempts 是返回情况，correct/questions 是短答，repairs_passed/repairs 是严格满分的整题数。sql_passed/sql_cases 是同一份 SQL 的用例数，review_points/review_max 是一次复核得分，空分表示未取得可评结果。样本不足勿推断长期优劣，不能当作项目验收，缺值未知。')
    if members:
        lines.extend(['可调度模型，按优先顺序列出。按需挑选，无需全部调用。Kimi 仅走 Qoder，DeepSeek 仅用 Flash。', *members])
    else:
        lines.append('名单中没有已启用且可用的成员。缺少执行人时可请用户调整成员或选择共同执行。')
    if tools:
        lines.extend(['可按需使用的入口（以当前可用工具为准）', *tools])
    return '\n'.join(lines)
