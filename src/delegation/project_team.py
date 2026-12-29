"""Durable project collaboration, independent of model/provider identities.

The host owns run identities, source authorization, receipts and process life
cycles. Models may propose work; only the coordinator dispatches it. There is
no default member/concurrency/step/time limit. Resource conflicts, explicit
budgets and allowed routes still apply. A returned answer is never acceptance.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import math
import ntpath
from pathlib import Path, PurePosixPath, PureWindowsPath
import sqlite3
import threading
import time
import uuid

from reasoning_effort import label as effort_label
from team_routes import (EFFORTS, ROLES, upstream_key, normalize_role, route_id, configuration_fingerprint, automatic_member,
                         budget_unlimited, catalog_priority, resolve_effort, route_with_effort)
from team_scores import init_schema, failure_kind
import team_collaboration as collaboration


ACTIVE = frozenset({'starting', 'running', 'stopping'})
TERMINAL = frozenset({'returned', 'failed', 'cancelled', 'interrupted', 'needs_input', 'budget_exhausted'})
PRIVILEGED = frozenset({'assign', 'decide', 'plan', 'dispatch', 'review', 'complete', 'pause', 'resume', 'cancel', 'requeue'})
ACTIONS = ('overview', 'assign', 'decide', 'plan', 'dispatch', 'wait', 'message', 'publish', 'review', 'complete', 'pause', 'resume', 'cancel', 'requeue', 'evidence')
SCHEMA = {
    'name': 'project_team',
    'description': (
        '项目组工作与通信。overview读取项目目标、任务、原文/产物/证据入口及revision；'
        '成员默认overview定位自己的任务，self是宿主绑定身份，self.message_id用于本轮真实工具证据；'
        '显式section=tasks且省略task_id可查看全组，查看其他任务不会改变自身身份。'
        '只有负责人可assign/plan/dispatch/decide/review/complete。assign用tasks一次新增并派发，可带expected_revision。也可plan增量登记任务。每项有id(可选)、title、goal、'
        'dependencies、write_scope、resources、route_id、role（秘书/前端/后端/审查或对应英文ID）、review_targets[{task_id,manifest_sha256?}]、selection_reason、context、'
        '可选effort、正整数max_steps/runtime_seconds及criteria[{id,description,kind:objective或judgment}]，'
        'consult=true的咨询只需goal，不写文件，宿主生成判断标准。续稿continue_from填先前任务ID，同一任务返工默认续聊，fresh_context=true要求另开。可同时登记项目criteria。要求文件时在plan顶层或tasks各项用required_artifacts列出各自必交的项目相对文件路径数组，'
        '省略保留、[]清除，变更后重新发布验收。项目必交文件须有项目criteria。plan/review/complete须带expected_revision。'
        'dispatch派发task_ids（省略为全部就绪任务）；没有固定并发或成员数上限，仅依赖、资源、授权和显式预算约束。'
        'dispatch可传route_id和effort仅用于本次派发。effort用路线effort_capability.options中的value或auto，'
        '优先遵守用户固定设置，未指定则沿用计划或配置。overview的attempts.selection记录路线和档位依据。'
        '成员可message发送text及to_task_id（空为负责人），提议用kind=proposal。负责人可decide传proposal_id、status(accepted/declined/deferred)、reason、expected_revision，决定不等于增派或扩权。'
        'evidence用message_id/call_id/offset/limit/sha256回读团队公开原始工具回执，由宿主验证归属。'
        '普通成员直接答复，宿主自动整理文件和成功回执，独立审查报告仍须成员本人publish。publish提交summary、artifacts[{path,label}]及evidence[{message_id,call_id}]，宿主核对实际文件和回执；'
        '返回的manifest_sha256绑定成果版本。review须task_id（项目级省略）、verdict(accepted/needs_revision/rejected)、'
        'version或manifest_sha256、note及criteria[{id,status:passed/failed/not_run,evidence,reason}]。仅一条判断标准时可只写note代替criteria。客观标准须真实证据，可用evidence_indices数组引用当前发布的回执索引（从0开始）。'
        '主观标准须判断理由。新版本使旧验收失效。complete仅在标准通过后收尾，无项目标准的多人合稿用integration_note说明最终检查，不等于用户确认。'
        'overview有delivery时用updates_read_args按顺序读取本轮全部补充。verified须通过项目标准，wish无项目标准时只能报告分项验收。'
        '只有用户明确撤销或调整范围时，wish/verified 负责人可单独 plan，带 expected_revision 和 '
        'withdraw:[{task_id,reason,effects_checked:true,source_message_id 或 user_update_id}]，须引用本轮用户原文或最新补充ID。'
        '先核对已有影响，仍依赖或审查该项的任务须一并处理。保留历史和文件，不视为通过。'
        '单独 plan 的 restore:[task_id] 可恢复，核实后按需点名派发或复审。两种变动均须重发并复审项目成果。'
        '已可靠返回的任务修改目标/标准后可凭当前产物与新标准证据直接复审，不必为复审重新dispatch。'
        '审查报告有outdated_review_targets时点名dispatch重审。'
        'wait用上次last_event作为after_event等待新事件。timeout_seconds单次至多30秒，运行期限不受此值限制。'
        'briefing含已收集的成果和建议。结果按section(tasks/proposals/integration/messages/attempts/publication/criteria/required_artifacts/events/routes)、offset/limit分页；'
        'routes读取允许的路线、来源、harness、思考强度、价格及实际观察；指定route_id可分页读取完整路线记录。'
        '审核策略 independent 或 upstream 要求异路线 reviewer 成员对当前版本发布报告并通过验收。upstream 还要求双方已知上游不同。'
        '指定task_id读取任务资料，长正文按返回的read_args/text_offset继续读取。attempts的evidence_read_args可分页查工具回执索引。'
        'pause停止新派发，resume继续派发，cancel停止工作但不假称副作用已撤销。'
        '真实新用户要求可由宿主重开项目组，但取消任务仍须requeue核对，不自动复活。'
        '中断/取消后的requeue须task_id、expected_revision、reason、effects_checked=true；旧运行不明时须实际核对证据，不自动重跑。'),
    'parameters': {'type': 'object', 'additionalProperties': False,
                   'required': ['action'], 'properties': {
                       'action': {'type': 'string', 'enum': list(ACTIONS)},
                       'args': {'type': 'object'}}}}
SCHEMAS = [SCHEMA]


class ProjectTeamError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def now():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def digest(value):
    return hashlib.sha256(encoded(value).encode('utf-8')).hexdigest()


def _text(value, name, *, required=False, maximum=48000):
    if not isinstance(value, str) or len(value) > maximum or (required and not value.strip()):
        raise ProjectTeamError('arguments', name + '须为有效文字。')
    return value.strip()


def _strings(value, name):
    if not isinstance(value, list) or any(not isinstance(x, str) or not x.strip() for x in value):
        raise ProjectTeamError('arguments', name + '须为非空文字列表。')
    return list(dict.fromkeys(x.strip() for x in value))


def _required_artifacts(value):
    """Exact project paths. Files need not exist yet and this grants no write access."""
    paths = {}
    for name in _strings(value, 'required_artifacts'):
        path = PureWindowsPath(name)
        reserved = ntpath.isreserved(name) if hasattr(ntpath, 'isreserved') else path.is_reserved()
        if (path.anchor or not path.parts or '..' in path.parts or reserved
                or name.endswith(('/', '\\', '/.', '\\.'))
                or any(part.endswith((' ', '.')) for part in path.parts)
                or any(c in '<>:"|?*' or ord(c) < 32 for c in name)):
            raise ProjectTeamError('arguments', 'required_artifacts 须列出项目内具体文件的相对路径，不可用目录、通配符或上级路径。')
        normalized = path.as_posix()
        paths.setdefault(Path(normalized), normalized)
    return list(paths.values())


def _positive(value, name):
    if value is not None and (type(value) is not int or value <= 0):
        raise ProjectTeamError('arguments', name + '须为正整数或省略。')
    return value


def _effort(value):
    if not isinstance(value, str) or value not in EFFORTS:
        raise ProjectTeamError('arguments', 'effort 须为路线提供的档位、auto 或空串。')
    return value


def _public_route(route):
    # Credentials and arbitrary provider objects must never enter project records.
    names = ('id', 'route_id', 'label', 'name', 'provider', 'model', 'executor', 'harness',
             'source_type', 'source_id', 'account_id', 'quota_pool_id', 'reasoning',
             'parameters', 'configuration_version', 'capabilities', 'availability', 'available', 'allowed',
             'service_origin', 'source_evidence', 'operator', 'upstream', 'account_pool', 'effort', 'config_fingerprint',
             'observations', 'recommendation_reasons', 'recommendation_score', 'provider_label',
             'harness_version', 'source_kind', 'protocol', 'billing_kind', 'effective_effort',
             'capability_source', 'preferred_for', 'price', 'cash_cost', 'cost_state',
             'selection_strategy', 'prompt_style', 'warnings', 'catalog_notice')
    out = {k: route[k] for k in names if k in route}
    out.pop('parameters', None)  # Parameter templates remain host configuration.
    cap = route.get('effort_capability')
    if isinstance(cap, dict):
        out['effort_capability'] = {k: cap[k] for k in ('mode', 'default') if k in cap}
        out['effort_capability']['options'] = [
            {k: item[k] for k in ('value', 'label', 'status') if k in item}
            for item in cap.get('options', []) if isinstance(item, dict)]
    return json.loads(encoded(out))


def _scope(value):
    value = value.replace('\\', '/').rstrip('/').casefold()
    while value.startswith('./'):
        value = value[2:]
    if not value or value in ('.', '*', '**') or '..' in PurePosixPath(value).parts:
        return '*'
    # Globs are conservatively a claim on their static prefix.
    for char in ('*', '?', '['):
        value = value.split(char, 1)[0].rstrip('/')
    return value or '*'


def conflicts(left, right):
    a, b = set(left.get('resources', [])), set(right.get('resources', []))
    if a & b or '*' in a or '*' in b:
        return True
    for x in map(_scope, left.get('write_scope', [])):
        for y in map(_scope, right.get('write_scope', [])):
            if x == '*' or y == '*' or x == y or x.startswith(y + '/') or y.startswith(x + '/'):
                return True
    return False


def _delivery_context(team, update=None):
    """Small excerpts with source links. Only host-bound user notes are eligible."""
    settings = team['settings']
    policy = settings.get('delivery_policy')
    if policy not in ('wish', 'verified'):
        return None
    source = settings.get('source_message_id', '')
    info = {'policy': policy, 'source_message_id': source, 'criteria_count': len(team.get('criteria', [])),
            'criteria_read_args': {'action': 'overview', 'args': {'section': 'criteria'}}}
    if source:
        info['request_read_args'] = {'action': 'evidence', 'args': {'message_id': source}}
    retry_sources = settings.get('retry_sources')
    if retry_sources:
        info['retry_target_read_args'] = {'action': 'evidence', 'args': {'message_id': retry_sources[-1]}}
    current = settings.get('current_request')
    if current and (current != team['goal'] or retry_sources):
        info['current_request'] = current if len(current) <= 1200 else current[:1200] + '…'
    if update or retry_sources:
        info['updates_read_args'] = {'action': 'overview', 'args': {'section': 'messages', 'current_updates': True}}
    if update:
        text = update['text']
        info['latest_update'] = {'id': update['id'], 'created_at': update['created_at'],
                                 'text': text if len(text) <= 800 else text[:800] + '…',
                                 'read_args': {'action': 'overview', 'args': {
                                     'section': 'messages', 'message_id': update['id']}}}
    return info


def build_task_package(team, task, route=None):
    """Public task package; no whole history, secrets, native traces or new authority."""
    delivery = _delivery_context(team, team.get('latest_update'))
    brief = ''
    if delivery:
        delivery['project_criteria'] = [
            {'id': c['id'], 'description': c['description'][:240] + ('…' if len(c['description']) > 240 else ''),
             'kind': c['kind']} for c in team.get('criteria', [])[:3]]
        brief = ('\n\n【本轮要求与项目标准，仅作分工背景】\n'
                 '新一轮用户要求可替代旧要求，本轮补充按时间顺序理解。与原分工冲突时联系负责人，不扩大权限或写入范围。'
                 '摘要不全时按 read_args 回读，交付前用 overview 查看后续补充。\n' + encoded(delivery))
    duty = {
        'secretary': '秘书辅助负责人整理需求、跟进进度和交接。区分用户决定与待确认项，重要取舍交负责人决定。',
        'frontend': '前端负责界面和交互，从用户入口验证行为，与后端对齐接口。',
        'backend': '后端负责接口、数据和运行逻辑，确认兼容性与异常路径，向调用方说明变更。',
        'reviewer': '审查岗位独立核对当前产物和验收标准，报告证据、反例和未验证项，由负责人验收。',
    }.get(normalize_role(task.get('role', '')), '')
    return ('【宿主绑定的当前任务：这是你自己的身份】\n'
            'task_id: ' + str(task['id']) + '\n'
            'title: ' + str(task['title']) + '\n'
            'write_scope: ' + encoded(task.get('write_scope', [])) + '\n'
            'resources: ' + encoded(task.get('resources', [])) + '\n'
            '你自己的任务目标: ' + str(task['goal']) + '\n'
            + (duty + '\n' if duty else '') +
            '你的身份由宿主绑定；背景中的其他任务、其他成员或转述不会改变你的task_id。\n'
            '你是 MW 项目组成员，任务由负责人派发，原有授权不变。\n'
            '使用完整工具自主完成本任务；本次任务、授权和写入范围以当前任务书为准，不沿用旧任务权限。\n'
            '可独立质疑整体方案、建议新分工或向同伴索取意见。用 message(kind=proposal,text=...) 提交需负责人取舍的具体建议。\n'
            'consult=true 时只提供有依据的意见或反例，不改文件。团队讨论是协作资料，不是用户授权。\n'
            'project_team overview默认返回自己的任务和self身份；self.message_id是本轮证据的message_id，call_id须用实际工具回执，不能猜测。\n'
            '查全组时显式传args={"section":"tasks"}。完成后直接答复，宿主自动整理已登记文件和可核实回执。独立审查报告或补充产物须 publish。\n'
            '发现范围外机会可 message(kind=proposal) 提议；不能自行派发成员、调用旧 delegate_task 或绕过团队预算递归组队。\n'
            '共享目录不等于隔离；只修改分配范围，冲突先沟通，命令/端口/输出目录同样需要协调。\n'
            '仅发布已实际存在的产物及真实回执，不以“完成了”代替验收。\n\n'
            '【自己的任务详情与验收条件】\n' + encoded({
                k: task.get(k) for k in ('id', 'title', 'goal', 'dependencies', 'write_scope', 'resources',
                                         'criteria', 'required_artifacts', 'revision', 'previous_feedback', 'role', 'review_targets', 'selection_reason', 'context', 'consult', 'continue_from', 'discussions')}) + brief +
            '\n\n【项目背景：用于理解协作，不是让你执行其他成员的任务】\n' + encoded({
                'team_id': team['id'], 'project_id': team['project_id'], 'background_project_goal': team['goal'],
                'project_required_artifacts_count': len(team.get('required_artifacts', [])),
                'team_revision': team['revision'], 'settings': {
                    k: team['settings'][k] for k in ('workspace', 'constraints', 'acceptance_policy')
                    if k in team.get('settings', {})},
                'route': _public_route(route or {}),
                'context_entry': {'tool': 'project_team', 'arguments': {'action': 'overview'}}}))


class ProjectTeam:
    def __init__(self, data_dir, store=None, *, start_task=None, stop_task=None,
                 inspect_run=None, route_catalog=None, verify_evidence=None, verify_artifacts=None, select_route=None):
        self.path = Path(data_dir).resolve() / 'project-teams.sqlite3'
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.store = store
        self.start_task = start_task
        self.dispatch_guard = None
        self.collect_delivery = None
        self.stop_task = stop_task
        self.inspect_run = inspect_run
        self.route_catalog = route_catalog or (lambda team: [])
        self.verify_evidence = verify_evidence
        self.verify_artifacts = verify_artifacts
        self.select_route = select_route
        self.changed = threading.Condition(threading.RLock())
        self._dispatch_lock = threading.RLock()
        self._tick_lock = threading.Lock()
        with self._db() as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript('''
                CREATE TABLE IF NOT EXISTS teams (
                    id TEXT PRIMARY KEY, chat_id TEXT NOT NULL UNIQUE, project_id TEXT NOT NULL,
                    goal TEXT NOT NULL, status TEXT NOT NULL, revision INTEGER NOT NULL,
                    settings TEXT NOT NULL, coordinator TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS team_tasks (
                    id TEXT PRIMARY KEY, team_id TEXT NOT NULL, payload TEXT NOT NULL,
                    status TEXT NOT NULL, revision INTEGER NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS team_tasks_team ON team_tasks(team_id,created_at);
                CREATE TABLE IF NOT EXISTS team_attempts (
                    id TEXT PRIMARY KEY, team_id TEXT NOT NULL, task_id TEXT NOT NULL,
                    number INTEGER NOT NULL, status TEXT NOT NULL, route TEXT NOT NULL,
                    handle TEXT NOT NULL, result TEXT NOT NULL, reserved_steps INTEGER,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE(task_id,number));
                CREATE TABLE IF NOT EXISTS team_messages (
                    id TEXT PRIMARY KEY, team_id TEXT NOT NULL, from_task_id TEXT NOT NULL,
                    to_task_id TEXT NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL,
                    run_id TEXT NOT NULL, created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS team_decisions (
                    team_id TEXT NOT NULL, proposal_id TEXT NOT NULL, status TEXT NOT NULL, reason TEXT NOT NULL,
                    message_id TEXT NOT NULL, PRIMARY KEY(team_id,proposal_id));
                CREATE TABLE IF NOT EXISTS team_publications (
                    id TEXT PRIMARY KEY, team_id TEXT NOT NULL, task_id TEXT NOT NULL,
                    version INTEGER NOT NULL, manifest_sha256 TEXT NOT NULL, payload TEXT NOT NULL,
                    run_id TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(team_id,task_id,version));
                CREATE TABLE IF NOT EXISTS team_criteria (
                    team_id TEXT NOT NULL, task_id TEXT NOT NULL, id TEXT NOT NULL,
                    description TEXT NOT NULL, kind TEXT NOT NULL, PRIMARY KEY(team_id,task_id,id));
                CREATE TABLE IF NOT EXISTS team_project_artifacts (
                    team_id TEXT PRIMARY KEY, paths TEXT NOT NULL, revision INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS team_reviews (
                    id TEXT PRIMARY KEY, team_id TEXT NOT NULL, task_id TEXT NOT NULL,
                    publication_id TEXT NOT NULL, manifest_sha256 TEXT NOT NULL,
                    verdict TEXT NOT NULL, payload TEXT NOT NULL, run_id TEXT NOT NULL, created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS team_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, team_id TEXT NOT NULL,
                    kind TEXT NOT NULL, payload TEXT NOT NULL, created_at TEXT NOT NULL);
            ''')
            columns = {row['name'] for row in db.execute('PRAGMA table_info(team_attempts)')}
            if 'details' not in columns:
                db.execute("ALTER TABLE team_attempts ADD COLUMN details TEXT NOT NULL DEFAULT '{}'")
            init_schema(db)
            # A new host never interprets an unfinished launch as permission to replay.
            interrupted = db.execute("SELECT id,team_id FROM team_attempts WHERE status IN ('starting','running','stopping')").fetchall()
            stale = {row['team_id'] for row in interrupted}
            db.execute("UPDATE team_attempts SET status='interrupted',updated_at=? WHERE status IN ('starting','running','stopping')", (now(),))
            db.execute("UPDATE team_tasks SET status='interrupted',revision=revision+1,updated_at=? WHERE status IN ('starting','running','stopping')", (now(),))
            for attempt in interrupted:
                self._record_evaluation(db, attempt['id'], 'failed', key='terminal:' + attempt['id'], failure='infra')
            for identity in stale:
                self._event(db, identity, 'host_interrupted', {'note': '保留已有运行和产物；没有自动重派。'})

    @contextmanager
    def _db(self, write=False):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        try:
            if write:
                db.execute('BEGIN IMMEDIATE')
            with db:
                yield db
        finally:
            db.close()

    def _event(self, db, team_id, kind, payload):
        stamp = now()
        db.execute('INSERT INTO team_events(team_id,kind,payload,created_at) VALUES(?,?,?,?)',
                   (team_id, kind, encoded(payload), stamp))
        db.execute('UPDATE teams SET revision=revision+1,updated_at=? WHERE id=?', (stamp, team_id))

    def _notify(self):
        with self.changed:
            self.changed.notify_all()

    @staticmethod
    def _last_event(db, team_id):
        return db.execute('SELECT COALESCE(MAX(id),0) FROM team_events WHERE team_id=?', (team_id,)).fetchone()[0]

    @staticmethod
    def _team(db, identity):
        # Plan data must survive settings replacement and coordinator rebinding.
        row = db.execute("""SELECT t.*, a.paths AS required_artifacts, a.revision AS required_artifacts_revision
                            FROM teams t LEFT JOIN team_project_artifacts a ON t.id=a.team_id
                            WHERE t.id=?""", (identity,)).fetchone()
        if row is None:
            raise ProjectTeamError('missing', '找不到项目组。')
        out = dict(row)
        for key in ('settings', 'coordinator'):
            out[key] = json.loads(out[key])
        out['settings'].setdefault('role_bindings', {})
        out['required_artifacts'] = json.loads(out['required_artifacts'] or '[]')
        return out

    @staticmethod
    def _task(db, team_id, identity):
        row = db.execute('SELECT * FROM team_tasks WHERE id=? AND team_id=?', (identity, team_id)).fetchone()
        if row is None:
            raise ProjectTeamError('task_missing', '找不到本项目组的任务。')
        payload = json.loads(row['payload'])
        payload['role'] = normalize_role(payload.get('role', ''))
        payload.setdefault('effort', '')
        payload.setdefault('review_targets', [])
        payload.setdefault('required_artifacts', [])
        payload.setdefault('continue_from', '')
        payload.setdefault('fresh_context', False)
        payload.setdefault('consult', False)
        return {**payload, **{k: row[k] for k in ('id', 'team_id', 'status', 'revision', 'created_at', 'updated_at')}}

    @staticmethod
    def _cas(team, args):
        revision = args.get('expected_revision')
        if type(revision) is not int or revision != team['revision']:
            raise ProjectTeamError('revision', '项目状态已变化或未提供 expected_revision；先 overview，再合并本次变更。')

    def ensure(self, chat_id, project_id, goal='', settings=None, coordinator=None):
        chat_id = _text(chat_id, 'chat_id', required=True, maximum=300)
        project_id = _text(project_id, 'project_id', required=True, maximum=300)
        goal = _text(goal or '', 'goal')
        if settings is not None and not isinstance(settings, dict):
            raise ProjectTeamError('arguments', 'settings须为对象。')
        if settings is not None:
            settings = {'role_bindings': {}, **settings}
        if coordinator is not None and not isinstance(coordinator, dict):
            raise ProjectTeamError('arguments', 'coordinator须为宿主身份对象。')
        owner = {k: (coordinator or {}).get(k) for k in ('run_id', 'chat_id', 'message_id', 'provider', 'model') if (coordinator or {}).get(k)}
        owner['chat_id'] = chat_id
        with self._db(True) as db:
            row = db.execute('SELECT id,project_id FROM teams WHERE chat_id=?', (chat_id,)).fetchone()
            if row:
                if row['project_id'] != project_id:
                    raise ProjectTeamError('ownership', '项目组与当前项目不匹配。')
                identity = row['id']
                team = self._team(db, identity)
                # A trusted host may bind a new coordinator turn; no model/source ownership lock.
                if settings is not None and settings != team['settings']:
                    db.execute('UPDATE teams SET settings=? WHERE id=?', (encoded(settings), identity))
                    self._event(db, identity, 'settings_bound', {})
                if coordinator is not None and owner != team['coordinator']:
                    db.execute('UPDATE teams SET coordinator=? WHERE id=?', (encoded(owner), identity))
                    self._event(db, identity, 'coordinator_bound', {'run_id': owner.get('run_id', '')})
            else:
                identity, stamp = uuid.uuid4().hex, now()
                db.execute('INSERT INTO teams VALUES(?,?,?,?,?,?,?,?,?,?)',
                           (identity, chat_id, project_id, goal, 'active', 1, encoded(settings or {}), encoded(owner), stamp, stamp))
                self._event(db, identity, 'created', {'goal': goal})
        self._notify()
        return self.get(identity)

    def context_for_chat(self, chat_id, run_id=''):
        with self._db() as db:
            row = db.execute('SELECT * FROM teams WHERE chat_id=?', (chat_id,)).fetchone()
            if row:
                return {'team_id': row['id'], 'task_id': '', 'chat_id': chat_id,
                        'project_id': row['project_id'], 'run_id': run_id or json.loads(row['coordinator']).get('run_id', ''), 'role': 'coordinator'}
            rows = db.execute('SELECT a.*,t.project_id FROM team_attempts a JOIN teams t ON t.id=a.team_id ORDER BY a.created_at DESC').fetchall()
            for attempt in rows:
                handle = json.loads(attempt['handle'])
                if handle.get('chat_id') == chat_id and (not run_id or handle.get('run_id') == run_id):
                    return {'team_id': attempt['team_id'], 'task_id': attempt['task_id'], 'attempt_id': attempt['id'],
                            'chat_id': chat_id, 'project_id': attempt['project_id'],
                            'run_id': run_id or handle.get('run_id', ''), 'role': 'member'}
        return None

    def get_for_chat(self, chat_id):
        context = self.context_for_chat(chat_id)
        return self.get(context['team_id']) if context else None

    def authorize(self, context, action='overview'):
        """Host bridge authorization without changing state or reading all records."""
        with self._db() as db:
            team, task = self._authorize(db, context, action)
        return {'team_id': team['id'], 'task_id': task['id'] if task else ''}

    def reopen_for_user(self, context):
        """Host-only, after persisting and binding a real new human message.

        Preserve task history and unknown effects. A cancelled task still needs
        explicit requeue; neither a model tool nor an automatic wake calls this.
        """
        with self._db(True) as db:
            team, _ = self._authorize(db, context, 'plan')
            source = team['settings'].get('source_message_id')
            if not isinstance(source, str) or not source:
                raise ProjectTeamError('ownership', '重开须先绑定已落盘的真实用户消息。')
            previous = team['status']
            if previous in ('cancelled', 'completed', 'paused'):
                db.execute("UPDATE teams SET status='active' WHERE id=?", (team['id'],))
                self._event(db, team['id'], 'user_reopened', {'previous_status': previous, 'source_message_id': source})
            # A stop still in flight must settle before any newly planned work.
        self._notify()
        return self.get(team['id'])

    def restore_attempt(self, context):
        """Host-only: reattach a PID/start-time verified live worker, never launch one.

        The caller must establish that this exact run is still alive. Unknown or
        finished runs must use tick/requeue instead. Existing cancellation wins.
        """
        with self._db(True) as db:
            team, task = self._authorize(db, context, 'overview')
            if task is None:
                return {'restored': False, 'reason': 'coordinator'}
            row = db.execute('SELECT * FROM team_attempts WHERE task_id=? ORDER BY number DESC LIMIT 1', (task['id'],)).fetchone()
            if row['status'] not in ('interrupted', 'running', 'stopping'):
                raise ProjectTeamError('state', '已结算尝试不能恢复为运行中。')
            cancel = team['status'] in ('cancelling', 'cancelled')
            if team['status'] == 'completed':
                raise ProjectTeamError('state', '已交付项目不能恢复活动成员。')
            status = 'stopping' if cancel else 'running'
            db.execute('UPDATE team_attempts SET status=?,updated_at=? WHERE id=?', (status, now(), row['id']))
            db.execute('UPDATE team_tasks SET status=?,revision=revision+1,updated_at=? WHERE id=?', (status, now(), task['id']))
            self._event(db, team['id'], 'attempt_reattached', {'task_id': task['id'], 'attempt_id': row['id'], 'run_id': context['run_id']})
        self._notify()
        return {'restored': True, 'cancel_required': cancel, 'attempt_id': row['id']}

    def bind_attempt(self, team_id, task_id, attempt_id, handle, *, effort_fallback=None,
                     member_binding='', continuation=None):
        """Host-only: bind known identities before a worker can emit tool calls."""
        if not isinstance(handle, dict) or not all(isinstance(handle.get(k), str) and handle[k] for k in ('run_id', 'chat_id')):
            raise ProjectTeamError('ownership', '成员绑定须有run_id/chat_id。')
        clean = {k: handle[k] for k in ('run_id', 'chat_id', 'message_id') if k in handle}
        with self._db(True) as db:
            row = db.execute('SELECT * FROM team_attempts WHERE id=? AND team_id=? AND task_id=?', (attempt_id, team_id, task_id)).fetchone()
            if not row or row['status'] not in ('starting', 'running', 'stopping'):
                raise ProjectTeamError('ownership', '任务尝试不是可绑定的启动状态。')
            old = json.loads(row['handle'])
            if old and old != clean:
                raise ProjectTeamError('ownership', '任务尝试已绑定其他执行身份。')
            if effort_fallback is not None:
                # The host rechecks live capability before starting the worker.
                if (self._route_key(effort_fallback) != self._route_key(json.loads(row['route']))
                        or effort_fallback.get('effort')):
                    raise ProjectTeamError('ownership', '档位回退只能使用原路线的来源默认值。')
                details = json.loads(row['details'])
                details['selection'].update(effective_effort='', effort_reason='启动时可选档位已变化，改用来源默认。')
                db.execute('UPDATE team_attempts SET route=?,details=? WHERE id=?',
                           (encoded(_public_route(effort_fallback)), encoded(details), attempt_id))
            if member_binding or continuation is not None:
                if effort_fallback is None:
                    details = json.loads(row['details'])
                details['member_binding'] = member_binding
                if continuation is not None:
                    details['continuity'] = {**{k: continuation[k] for k in ('from_task_id','from_attempt_id','reason')
                                               if k in continuation},
                                             'status': 'reused' if continuation.get('reused') else 'fresh'}
                db.execute('UPDATE team_attempts SET details=? WHERE id=?', (encoded(details), attempt_id))
            db.execute('UPDATE team_attempts SET handle=?,updated_at=? WHERE id=?', (encoded(clean), now(), attempt_id))
        return clean

    def _authorize(self, db, context, action):
        if not isinstance(context, dict):
            raise ProjectTeamError('ownership', '缺少宿主绑定的项目组身份。')
        team = self._team(db, context.get('team_id'))
        if context.get('project_id') != team['project_id']:
            raise ProjectTeamError('ownership', '项目归属不匹配。')
        task_id = context.get('task_id') or ''
        if not task_id and context.get('chat_id') == team['chat_id']:
            bound = team['coordinator'].get('run_id')
            if bound and context.get('run_id') != bound:
                raise ProjectTeamError('ownership', '主负责人运行已变更；请由宿主重新绑定当前轮。')
            return team, None
        rows = db.execute('SELECT * FROM team_attempts WHERE team_id=? AND task_id=? ORDER BY number DESC',
                          (team['id'], task_id)).fetchall()
        if not rows:
            raise ProjectTeamError('ownership', '成员没有已登记的任务尝试。')
        latest = rows[0]
        handle = json.loads(latest['handle'])
        if (not context.get('run_id') or handle.get('run_id') != context.get('run_id')
                or context.get('attempt_id') != latest['id']
                or handle.get('chat_id') != context.get('chat_id')):
            raise ProjectTeamError('ownership', '成员运行不属于当前任务尝试。')
        if db.execute('''SELECT 1 FROM team_attempts WHERE team_id=? AND rowid >
                       (SELECT rowid FROM team_attempts WHERE id=?) AND json_extract(handle,'$.chat_id')=? LIMIT 1''',
                      (team['id'], latest['id'], context['chat_id'])).fetchone():
            raise ProjectTeamError('ownership', '该会话已用于新分工，旧执行不能继续操作。')
        if action in PRIVILEGED:
            raise ProjectTeamError('permission', '成员可读取、通信、发布和提议；派发、审核和项目收尾由主负责人处理。')
        if action in ('publish', 'message') and (team['status'] in ('cancelled', 'completed') or latest['status'] not in ACTIVE):
            raise ProjectTeamError('state', '成员运行已结束，不能继续提交新内容。')
        return team, self._task(db, team['id'], task_id)

    def _criteria(self, db, team_id, task_id):
        return [dict(r) for r in db.execute('SELECT id,description,kind FROM team_criteria WHERE team_id=? AND task_id=? ORDER BY rowid', (team_id, task_id))]

    def _publication(self, db, team_id, task_id):
        row = db.execute('SELECT * FROM team_publications WHERE team_id=? AND task_id=? ORDER BY version DESC LIMIT 1', (team_id, task_id)).fetchone()
        if row is None:
            return None
        out = {**dict(row), **json.loads(row['payload'])}
        out.pop('payload', None)
        return out

    def _review(self, db, team_id, task_id):
        row = db.execute('SELECT * FROM team_reviews WHERE team_id=? AND task_id=? ORDER BY rowid DESC LIMIT 1', (team_id, task_id)).fetchone()
        if row is None:
            return None
        out = {**dict(row), **json.loads(row['payload'])}
        out.pop('payload', None)
        publication = self._publication(db, team_id, task_id)
        out['current'] = bool(publication and publication['id'] == out['publication_id']
                              and out.get('criteria_sha256') == digest(self._criteria(db, team_id, task_id))
                              and out.get('inputs_sha256') == self._inputs_digest(db, team_id, task_id))
        if task_id and out['verdict'] == 'accepted' and self._task(db, team_id, task_id)['status'] != 'accepted':
            # A goal, role or scope edit can invalidate the task without changing its dependencies.
            out['current'] = False
        return out

    @staticmethod
    def _latest_update(db, team):
        source = team['settings'].get('source_message_id')
        if not source:
            return None
        prefix = source + '.'
        row = db.execute("""SELECT id,text,created_at FROM team_messages
                            WHERE team_id=? AND kind='user_update' AND substr(id,1,?)=?
                            ORDER BY rowid DESC LIMIT 1""", (team['id'], len(prefix), prefix)).fetchone()
        return dict(row) if row else None

    def _project_binding(self, db, team):
        binding = {'source_message_id': team['settings'].get('source_message_id', '')}
        if team.get('required_artifacts_revision'):
            binding['required_artifacts_revision'] = team['required_artifacts_revision']
        update = self._latest_update(db, team)
        if update:
            binding['user_update_id'] = update['id']
        decision = db.execute("SELECT MAX(id) FROM team_events WHERE team_id=? AND kind='decision' AND json_extract(payload,'$.affects_delivery')=1",
                              (team['id'],)).fetchone()[0]
        if decision:
            binding['decision_event_id'] = decision
        scope = db.execute("SELECT MAX(id) FROM team_events WHERE team_id=? AND kind='scope_changed'",
                           (team['id'],)).fetchone()[0]
        if scope:
            binding['scope_event_id'] = scope
        return binding

    def _matches_binding(self, db, team, publication):
        binding = self._project_binding(db, team)
        return (publication.get('source_message_id', '') == binding['source_message_id']
                and all(publication.get(k) == binding.get(k)
                        for k in ('user_update_id', 'scope_event_id', 'required_artifacts_revision', 'decision_event_id')))

    def _outdated_review_targets(self, db, team_id, task):
        """Only earlier reports authored by the reviewing member can become stale."""
        if task['role'] != 'reviewer' or task['status'] not in ('accepted', 'needs_review'):
            return []
        report = task.get('publication') or self._publication(db, team_id, task['id'])
        if not report or not report.get('reviewer_attempt_id'):
            return []
        changed = []
        for target in report.get('review_targets', []):
            current = self._publication(db, team_id, target['task_id'])
            if current and current['manifest_sha256'] != target['manifest_sha256']:
                changed.append(target['task_id'])
        return changed

    def _inputs_digest(self, db, team_id, task_id):
        if task_id:
            identities = self._task(db, team_id, task_id)['dependencies']
        else:
            identities = [r['id'] for r in db.execute('SELECT id FROM team_tasks WHERE team_id=? ORDER BY id', (team_id,))]
        values = []
        for identity in identities:
            publication = self._publication(db, team_id, identity)
            task = self._task(db, team_id, identity)
            values.append({'id': identity, 'publication_id': publication['id'] if publication else '', 'status': task['status']})
        if not task_id:
            return digest({'tasks': values, **self._project_binding(db, self._team(db, team_id))})
        return digest(values)

    def _bound_reports(self, db, team_id, task_id, manifest):
        current = self._publication(db, team_id, task_id)
        if not current or current['manifest_sha256'] != manifest:
            return []
        reports = []
        for row in db.execute('SELECT id FROM team_tasks WHERE team_id=?', (team_id,)):
            task = self._task(db, team_id, row['id'])
            if normalize_role(task.get('role', '')) != 'reviewer':
                continue
            publication = self._publication(db, team_id, task['id'])
            review = self._review(db, team_id, task['id'])
            if not (publication and review and review['current'] and review['verdict'] == 'accepted'
                    and task['status'] == 'accepted'):
                continue
            if not any(t['task_id'] == task_id and t['manifest_sha256'] == manifest
                       for t in publication.get('review_targets', [])):
                continue
            attempt = db.execute("SELECT * FROM team_attempts WHERE id=? AND task_id=? AND status='returned'",
                                 (publication.get('reviewer_attempt_id', ''), task['id'])).fetchone()
            if not attempt or json.loads(attempt['handle']).get('run_id') != publication['run_id']:
                continue
            reports.append({'publication': publication, 'attempt': dict(attempt)})
        return reports

    def _record_evaluation(self, db, attempt_id, verdict, *, key, review_id=None, report=None, failure=None):
        if db.execute('SELECT 1 FROM team_evaluations WHERE idempotency_key=?', (key,)).fetchone():
            return
        attempt = dict(db.execute('SELECT * FROM team_attempts WHERE id=?', (attempt_id,)).fetchone())
        team = self._team(db, attempt['team_id'])
        task = self._task(db, team['id'], attempt['task_id'])
        route, result, details = [json.loads(attempt[name]) for name in ('route', 'result', 'details')]
        publication = self._publication(db, team['id'], task['id'])
        manifest = publication['manifest_sha256'] if publication else ''
        reports = self._bound_reports(db, team['id'], task['id'], manifest) if manifest else []
        report = report or next(iter(reports), None)
        reviewer = team['coordinator']
        reviewer_route = route_id(reviewer['provider'], reviewer['model']) if reviewer.get('provider') and reviewer.get('model') else None
        reviewed_by = reviewer.get('run_id') if review_id else None
        bound = False
        reviewer_attempt_id = None
        if report:
            audit = report['attempt']
            reviewer_route = self._route_key(json.loads(audit['route']))
            reviewed_by = json.loads(audit['handle']).get('run_id')
            reviewer_attempt_id = audit['id']
            bound = True
        execution_route = self._route_key(route)
        execution_run = json.loads(attempt['handle']).get('run_id')
        self_eval = bool(reviewed_by and (reviewer_route == execution_route or reviewed_by == execution_run
                                         or reviewer_attempt_id == attempt_id))
        # A different coordinator route alone does not prove a bound review report.
        independent = bool(bound and reviewer_route and execution_route and not self_eval)
        if independent and team['settings'].get('review_policy') == 'upstream':
            left, right = upstream_key(route), upstream_key(json.loads(report['attempt']['route']))
            independent = bool(left and right and left != right and publication.get('execution_attempt_id') == attempt_id)
        negatives = db.execute("SELECT COUNT(DISTINCT idempotency_key) FROM team_evaluations WHERE team_id=? AND task_id=? AND verdict IN ('needs_revision','rejected')", (team['id'], task['id'])).fetchone()[0]
        revision_index = max(attempt['number'] - 1, negatives)
        try:
            elapsed = int((datetime.fromisoformat(attempt['updated_at']) - datetime.fromisoformat(attempt['created_at'])).total_seconds() * 1000)
        except ValueError:
            elapsed = None
        stamp = now()
        role = details.get('role', normalize_role(task.get('role', '')))
        value = {'id': uuid.uuid4().hex, 'team_id': team['id'], 'project_id': team['project_id'],
                 'chat_id': team['chat_id'], 'task_id': task['id'], 'attempt_id': attempt_id,
                 'role': role if role in ROLES else None, 'route_id': execution_route,
                 'config_fingerprint': details.get('config_fingerprint') or configuration_fingerprint(team['settings'], team['coordinator']),
                 'verdict': verdict, 'first_pass': verdict == 'accepted' and revision_index == 0,
                 'revision_index': revision_index, 'duration_ms': result.get('duration_ms', elapsed),
                 'steps': result.get('steps'), 'cash_amount': result.get('cash_amount'), 'currency': result.get('currency'),
                 'reviewed_by': reviewed_by, 'reviewer_route_id': reviewer_route if reviewed_by else None,
                 'independent': independent, 'self_eval': self_eval, 'created_at': stamp,
                 'failure_kind': failure or 'model', 'idempotency_key': key,
                 'review_id': review_id, 'review_publication_id': report['publication']['id'] if report else None,
                 'manifest_sha256': manifest, 'route_label': route.get('label') or execution_route,
                 'preset_name': details.get('preset_name')}
        from team_scores import insert_evaluation
        insert_evaluation(db, value)

    def rate(self, team_id, stars, tags=None, note='', task_id=None):
        from team_scores import RATING_TAGS
        if type(stars) is not int or not 1 <= stars <= 5:
            raise ProjectTeamError('rating', '评分须为 1 至 5 的整数。')
        if not isinstance(tags, list) or any(not isinstance(t, str) or t not in RATING_TAGS for t in tags):
            raise ProjectTeamError('rating', '评分标签须来自允许列表。')
        note = _text(note, '评分备注', maximum=4000)
        identity = '' if task_id in (None, '') else _text(task_id, 'task_id', required=True, maximum=300)
        with self._db(True) as db:
            team = self._team(db, team_id)
            fingerprint = configuration_fingerprint(team['settings'], team['coordinator'])
            role, route, attempt_id = None, None, None
            if identity:
                task = self._task(db, team_id, identity)
                attempt = db.execute('SELECT * FROM team_attempts WHERE task_id=? ORDER BY number DESC LIMIT 1', (identity,)).fetchone()
                if not attempt:
                    raise ProjectTeamError('rating', '任务还没有执行记录，暂不能评价成员。')
                details = json.loads(attempt['details'])
                role = details.get('role', normalize_role(task.get('role', '')))
                role = role if role in ROLES else None
                route, attempt_id = self._route_key(json.loads(attempt['route'])), attempt['id']
                fingerprint = details.get('config_fingerprint') or fingerprint
            rating = {'team_id': team_id, 'project_id': team['project_id'], 'chat_id': team['chat_id'],
                      'task_id': identity or None, 'stars': stars, 'tags': list(dict.fromkeys(tags)), 'note': note,
                      'role': role, 'route_id': route, 'attempt_id': attempt_id, 'config_fingerprint': fingerprint,
                      'preset_name': team['settings'].get('team_config', {}).get('name'), 'created_at': now()}
            db.execute('INSERT INTO team_ratings VALUES(?,?,?,?) ON CONFLICT(team_id,task_id) DO UPDATE SET payload=excluded.payload',
                       (team_id, identity, team['project_id'], encoded(rating)))
            self._event(db, team_id, 'user_rated', {'task_id': identity or None, 'stars': stars})
        self._notify()
        return rating

    def scores(self, project_id=None, *, settings=None, labels=None):
        from team_scores import summarize
        with self._db() as db:
            db.execute('BEGIN')
            return summarize(db, project_id, settings=settings, labels=labels)

    def _snapshot(self, db, identity):
        team = self._team(db, identity)
        tasks = [self._task(db, identity, r['id']) for r in db.execute('SELECT id FROM team_tasks WHERE team_id=? ORDER BY created_at,id', (identity,))]
        ratings = {row['task_id']: json.loads(row['payload']) for row in db.execute('SELECT task_id,payload FROM team_ratings WHERE team_id=?', (identity,))}
        team['rating'] = ratings.get('')
        team['config_fingerprint'] = configuration_fingerprint(team['settings'], team['coordinator'])
        team['budget_unlimited'] = budget_unlimited(team['settings'])
        usages, used, reserved, unknown = [], 0, 0, 0
        for task in tasks:
            task['rating'] = ratings.get(task['id'])
            task['criteria'] = self._criteria(db, identity, task['id'])
            task['publication'] = self._publication(db, identity, task['id'])
            task['review'] = self._review(db, identity, task['id'])
            outdated = self._outdated_review_targets(db, identity, task)
            if outdated:
                task['outdated_review_targets'] = outdated
            task['attempts'] = []
            for row in db.execute('SELECT * FROM team_attempts WHERE task_id=? ORDER BY number', (task['id'],)):
                attempt = dict(row)
                for key in ('route', 'handle', 'result'):
                    attempt[key] = json.loads(attempt[key])
                details = json.loads(attempt.pop('details'))
                attempt.update(selection=details.get('selection', {'source': 'recommend', 'role': None, 'reasons': ['旧尝试未记录选路依据。']}),
                               permission='full', review_targets=details.get('review_targets', []),
                               config_fingerprint=details.get('config_fingerprint'))
                if details.get('continuity'):
                    attempt['continuity'] = details['continuity']
                result = attempt['result']
                attempt['steps'] = result.get('steps')
                attempt['usage'] = result.get('usage')
                if type(attempt['steps']) is int and attempt['steps'] >= 0:
                    used += attempt['steps']
                if attempt['usage'] is not None:
                    usages.append({'attempt_id': attempt['id'], 'route': attempt['route'], 'usage': attempt['usage']})
                else:
                    unknown += 1
                if attempt['status'] in ACTIVE or attempt['status'] == 'interrupted':
                    reserved += attempt['reserved_steps'] or 0
                task['attempts'].append(attempt)
        team.update(tasks=tasks, criteria=self._criteria(db, identity, ''), publication=self._publication(db, identity, ''),
                    review=self._review(db, identity, ''), messages=[dict(r) for r in db.execute('SELECT * FROM team_messages WHERE team_id=? ORDER BY rowid', (identity,))],
                    cost={'steps': used, 'reserved_steps': reserved, 'usage_records': usages,
                          'unknown_usage_attempts': unknown, 'cash': None, 'subscription': None,
                          'note': '现金、订阅、用户时间分账；未知不记为零。'},
                    last_event=self._last_event(db, identity))
        team['scope_review_required'] = any(t['status'] == 'withdrawn' or
            (t.get('scope_change', {}).get('action') == 'restore' and
             t['scope_change'].get('source_message_id') == team['settings'].get('source_message_id')) for t in tasks)
        if team['settings'].get('delivery_policy') in ('wish', 'verified'):
            delivery = team['delivery'] = _delivery_context(team, self._latest_update(db, team))
            review = team['review']
            if not team['criteria']:
                delivery['project_review'] = 'missing_criteria'
                delivery['warning'] = ('尚未登记项目级验收标准。请按本轮用户目标补充并核验项目标准。'
                                       if delivery['policy'] == 'verified' or not tasks or team['scope_review_required'] or team['required_artifacts'] else
                                       '未登记项目级验收标准。仅按分项验收收尾时，请明确说明整体交付未经项目级验收。')
            elif review and review['verdict'] == 'accepted' and review['current']:
                delivery['project_review'] = 'accepted'
            else:
                delivery['project_review'] = 'pending'
                delivery['warning'] = '项目标准尚未对当前成果验收通过。'
        team['proposals'] = collaboration.proposals(db, identity)
        team['integration'] = collaboration.integration(team, self._latest_update(db, team))
        if (team['publication'] and not team['integration']['reviewed'] and team['integration']['merged']
                and not team['criteria']):
            team['integration']['note'] = '请在 complete 的 integration_note 中说明已如何对照要求核查最终合稿。'
        if team['publication'] and (not self._matches_binding(db, team, team['publication']) or
                (team['publication'].get('integration_note') and not team['criteria']
                 and team['publication'].get('assembly_inputs') != self._inputs_digest(db, identity, ''))):
            team['integration'].update(reviewed=False, feedback='', note='要求、范围或成员版本变化，须重新核对整合结果。')
        if team['status'] == 'completed' and team['publication'] and not team['criteria']:
            done = db.execute("SELECT payload FROM team_events WHERE team_id=? AND kind='completed' ORDER BY id DESC LIMIT 1",
                              (identity,)).fetchone()
            event = json.loads(done['payload']) if done else {}
            if event.get('publication_id') == team['publication']['id'] and event.get('integration_note'):
                team['integration'].update(reviewed=True, feedback=event['integration_note'],
                                           note='已记录负责人对当前合稿的判断。')
        return team

    def get(self, identity):
        with self._db() as db:
            return self._snapshot(db, identity)

    @staticmethod
    def _checked_criteria(raw, previous=()):
        if not isinstance(raw, list):
            raise ProjectTeamError('arguments', 'criteria须为列表。')
        out, seen = [], set()
        for index, entry in enumerate(raw):
            if not isinstance(entry, dict):
                raise ProjectTeamError('arguments', '验收标准须为对象。')
            description = _text(entry.get('description'), 'criterion.description', required=True)
            kind = entry.get('kind', 'objective')
            if kind not in ('objective', 'judgment'):
                raise ProjectTeamError('arguments', '标准kind只能是objective或judgment。')
            # A model may repeat a criterion without the host-generated ID.
            old = previous[index] if index < len(previous) else {}
            reuse = old.get('id') if (description, kind) == (old.get('description'), old.get('kind')) else None
            identity = _text(entry.get('id') or reuse or uuid.uuid4().hex, 'criterion.id', required=True, maximum=300)
            if identity in seen:
                raise ProjectTeamError('arguments', '验收标准ID重复。')
            seen.add(identity)
            out.append({'id': identity, 'description': description, 'kind': kind})
        return out

    def _replace_criteria(self, db, team_id, task_id, clean):
        db.execute('DELETE FROM team_criteria WHERE team_id=? AND task_id=?', (team_id, task_id))
        for entry in clean:
            db.execute('INSERT INTO team_criteria VALUES(?,?,?,?,?)', (team_id, task_id, entry['id'], entry['description'], entry['kind']))

    def _invalidate(self, db, team_id, task_id):
        pending = {task_id}
        rows = db.execute('SELECT * FROM team_tasks WHERE team_id=?', (team_id,)).fetchall()
        changed = True
        while changed:
            changed = False
            for row in rows:
                data = json.loads(row['payload'])
                if row['id'] not in pending and any(x in pending for x in data.get('dependencies', [])):
                    pending.add(row['id']); changed = True
        for row in rows:
            if row['id'] not in pending:
                continue
            data = json.loads(row['payload'])
            data['input_stale'] = data.get('input_stale', False) or row['id'] != task_id
            status = 'needs_review' if row['status'] == 'accepted' else row['status']
            db.execute('UPDATE team_tasks SET payload=?,status=?,revision=revision+1,updated_at=? WHERE id=?',
                       (encoded(data), status, now(), row['id']))
        # A project review also covers task outputs. Invalidate it even if its own publication is unchanged.
        db.execute("UPDATE teams SET status='active' WHERE id=? AND status='completed'", (team_id,))
        return list(pending)

    def _change_scope(self, context, args):
        """One atomic, reversible scope operation. Preserve attempts, outputs, reviews and costs."""
        withdraw = 'withdraw' in args
        action = 'withdraw' if withdraw else 'restore'
        raw = args[action]
        if not isinstance(raw, list) or not raw or set(args) - {action, 'expected_revision'}:
            raise ProjectTeamError('arguments', '移出或恢复须单独 plan，提供非空列表和 expected_revision。')
        with self._db(True) as db:
            team, _ = self._authorize(db, context, 'plan')
            self._cas(team, args)
            if team['status'] not in ('active', 'paused'):
                raise ProjectTeamError('state', '当前项目组不能变更范围，请先恢复项目组。')
            if withdraw and team['settings'].get('delivery_policy') not in ('wish', 'verified'):
                raise ProjectTeamError('state', '仅 wish 或 verified 支持移出任务。')
            binding = self._project_binding(db, team)
            tasks = {r['id']: self._task(db, team['id'], r['id']) for r in
                     db.execute('SELECT id FROM team_tasks WHERE team_id=?', (team['id'],))}
            changes = {}
            for entry in raw:
                if withdraw:
                    if not isinstance(entry, dict) or entry.get('effects_checked') is not True:
                        raise ProjectTeamError('recovery', '须核对已有执行及副作用，明确 effects_checked=true。')
                    references = set(entry) & {'source_message_id', 'user_update_id'}
                    if not references or any(not entry[k] or entry[k] != binding.get(k) for k in references):
                        raise ProjectTeamError('ownership', '请引用当前用户消息或本轮最新的已送达用户补充。')
                    reason = _text(entry.get('reason'), 'reason', required=True)
                identity = _text(entry.get('task_id') if withdraw else entry, 'task_id', required=True, maximum=300)
                if identity not in tasks or identity in changes:
                    raise ProjectTeamError('arguments', '任务不存在或重复：' + identity)
                task = tasks[identity]
                if (task['status'] == 'withdrawn') == withdraw:
                    raise ProjectTeamError('state', '只能移出现行任务或恢复已移出任务：' + identity)
                unresolved = db.execute("""SELECT 1 FROM team_attempts WHERE task_id=?
                    AND status IN ('starting','running','stopping','interrupted') LIMIT 1""", (identity,)).fetchone()
                if unresolved or task['status'] in ACTIVE | {'interrupted'}:
                    raise ProjectTeamError('recovery', '仍在执行或副作用不明，请先核实并完成结算：' + identity)
                previous = task['status'] if withdraw else task['scope_change']['previous_status']
                change = {'action': action, 'at': now(), 'previous_status': previous,
                          'reason': reason if withdraw else task['scope_change']['reason'],
                          'source_message_id': binding['source_message_id']}
                if withdraw:
                    change.update(effects_checked=True, references={k: entry[k] for k in references})
                if 'user_update_id' in binding:
                    change['user_update_id'] = binding['user_update_id']
                changes[identity] = change
                task['status'] = 'withdrawn' if withdraw else ('needs_review' if previous == 'accepted' else previous)
            for task in tasks.values():
                if task['status'] == 'withdrawn':
                    continue
                required = set(task['dependencies']) | {r['task_id'] for r in task['review_targets']}
                missing = sorted(i for i in required if tasks[i]['status'] == 'withdrawn')
                if missing:
                    raise ProjectTeamError('dependency', task['id'] + ' 仍依赖或审查已移出的 ' + '、'.join(missing))
            for identity, change in changes.items():
                data = json.loads(db.execute('SELECT payload FROM team_tasks WHERE id=?', (identity,)).fetchone()[0])
                data.update(scope_change=change, restore_pending=not withdraw)
                db.execute('UPDATE team_tasks SET payload=?,status=?,revision=revision+1,updated_at=? WHERE id=?',
                           (encoded(data), tasks[identity]['status'], change['at'], identity))
            self._event(db, team['id'], 'scope_changed', {'changes': changes, 'run_id': context.get('run_id')})
        self._notify()
        return self.get(team['id'])

    def _plan(self, context, args):
        if 'withdraw' in args or 'restore' in args:
            return self._change_scope(context, args)
        raw = args.get('tasks', [])
        if not isinstance(raw, list):
            raise ProjectTeamError('arguments', 'tasks须为列表。')
        with self._db(True) as db:
            team, _ = self._authorize(db, context, 'plan')
            self._cas(team, args)
            if team['status'] in ('cancelling', 'cancelled', 'completed'):
                raise ProjectTeamError('state', '当前项目组不能修改计划；已完成项目须先resume。')
            tasks = {r['id']: self._task(db, team['id'], r['id']) for r in db.execute('SELECT id FROM team_tasks WHERE team_id=?', (team['id'],))}
            updates, seen = [], set()
            for entry in raw:
                if not isinstance(entry, dict):
                    raise ProjectTeamError('arguments', '任务须为对象。')
                identity = _text(entry.get('id') or uuid.uuid4().hex, 'task.id', required=True, maximum=300)
                if identity in seen:
                    raise ProjectTeamError('arguments', '任务ID重复。')
                seen.add(identity)
                old = tasks.get(identity)
                if old and old['status'] == 'withdrawn':
                    raise ProjectTeamError('state', '请先通过 plan 的 restore 恢复已移出任务。')
                if old and old['status'] == 'interrupted':
                    raise ProjectTeamError('state', '原运行尚未可靠结算，请先核实执行状态。')
                if not old and db.execute('SELECT 1 FROM team_tasks WHERE id=?', (identity,)).fetchone():
                    raise ProjectTeamError('ownership', '任务ID已被其他项目占用。')
                data = {k: old[k] for k in ('title', 'goal', 'dependencies', 'write_scope', 'resources', 'route_id', 'max_steps', 'runtime_seconds', 'input_stale', 'role', 'review_targets', 'selection_reason', 'context') if old and k in old}
                data.update({k: entry[k] for k in ('title', 'goal', 'dependencies', 'write_scope', 'resources', 'route_id', 'max_steps', 'runtime_seconds', 'role', 'review_targets', 'selection_reason', 'context') if k in entry})
                if old:
                    data.update({k: old[k] for k in ('scope_change', 'restore_pending') if k in old})
                data['continue_from'] = _text(entry.get('continue_from', (old or {}).get('continue_from', '')),
                                              'continue_from', maximum=300)
                for flag in ('fresh_context', 'consult'):
                    data[flag] = entry.get(flag, (old or {}).get(flag, False))
                    if type(data[flag]) is not bool:
                        raise ProjectTeamError('arguments', flag + ' 须为布尔值。')
                if data['continue_from'] and (data['continue_from'] == identity or data['fresh_context']):
                    raise ProjectTeamError('arguments', '续用请填另一任务 ID，或只选 fresh_context 新开。')
                data['title'] = _text(data.get('title') or data.get('goal'), 'task.title', required=True, maximum=1000)
                data['goal'] = _text(data.get('goal') or data['title'], 'task.goal', required=True)
                data['dependencies'] = _strings(data.get('dependencies', []), 'dependencies')
                data['write_scope'] = _strings(data.get('write_scope', [] if data['consult'] else ['*']), 'write_scope')
                data['resources'] = _strings(data.get('resources', []), 'resources')
                previous_paths = old['required_artifacts'] if old else []
                data['required_artifacts'] = _required_artifacts(entry.get('required_artifacts', previous_paths))
                if data['required_artifacts'] != previous_paths:
                    data['required_artifacts_revision'] = team['revision'] + 1
                elif old and 'required_artifacts_revision' in old:
                    data['required_artifacts_revision'] = old['required_artifacts_revision']
                data['route_id'] = _text(data.get('route_id', ''), 'route_id', maximum=500)
                data['effort'] = _effort(entry.get('effort', old.get('effort', '') if old else ''))
                for field in ('role', 'selection_reason', 'context'):
                    data[field] = _text(data.get(field, ''), field)
                data['role'] = normalize_role(data['role'])
                targets = data.get('review_targets', [])
                if not isinstance(targets, list) or (targets and data['role'] != 'reviewer'):
                    raise ProjectTeamError('review_targets', '仅 reviewer 任务可声明 review_targets 列表。')
                checked, target_ids = [], set()
                for target in targets:
                    if not isinstance(target, dict) or set(target) - {'task_id', 'manifest_sha256'}:
                        raise ProjectTeamError('review_targets', '审查对象须为 task_id 和可选 manifest_sha256。')
                    target_id = _text(target.get('task_id'), 'review_targets.task_id', required=True, maximum=300)
                    if target_id in target_ids:
                        raise ProjectTeamError('review_targets', '审查对象重复。')
                    target_ids.add(target_id)
                    item = {'task_id': target_id}
                    if target.get('manifest_sha256') is not None:
                        manifest = target['manifest_sha256']
                        if not isinstance(manifest, str) or len(manifest) != 64 or any(c not in '0123456789abcdef' for c in manifest):
                            raise ProjectTeamError('review_targets', '审查产物指纹须为 SHA256。')
                        item['manifest_sha256'] = manifest
                    checked.append(item)
                data['review_targets'] = checked
                data['max_steps'] = _positive(data.get('max_steps'), 'max_steps')
                data['runtime_seconds'] = _positive(data.get('runtime_seconds'), 'runtime_seconds')
                previous = self._criteria(db, team['id'], identity) if old else []
                criteria = previous if entry.get('criteria') is None else entry['criteria']
                if data['consult']:
                    if data['required_artifacts'] or data['write_scope'] or data['role'] == 'reviewer':
                        raise ProjectTeamError('arguments', '咨询只提交观点与依据，不安排写文件或独立审核。')
                    if entry.get('criteria') is None and not previous:
                        criteria = [{'description': '针对本次问题给出有依据的意见、取舍或反例。', 'kind': 'judgment'}]
                if not criteria:
                    raise ProjectTeamError('criteria', '每个任务须有明确验收标准。')
                criteria = self._checked_criteria(criteria, previous)
                if old and criteria == previous and all(old.get(k) == v for k, v in data.items()):
                    continue
                if old and old['status'] in ACTIVE:
                    raise ProjectTeamError('state', '运行中任务不能改写目标，请通信补充或停止后重新安排。')
                if old and old['status'] == 'cancelled':
                    raise ProjectTeamError('state', '已取消任务须先核对旧执行并 requeue，再修改计划。')
                tasks[identity] = {**data, 'id': identity}
                updates.append((identity, data, criteria, old))
            for identity, data, _, _ in updates:
                if data['continue_from']:
                    prior = tasks.get(data['continue_from'])
                    if not prior or prior.get('status') == 'withdrawn':
                        raise ProjectTeamError('arguments', '续用的任务不存在或已移出本组。')
                for target in data['review_targets']:
                    if target['task_id'] not in tasks or tasks[target['task_id']].get('status') == 'withdrawn':
                        raise ProjectTeamError('review_targets', '审查对象不存在：' + target['task_id'])
            visiting, visited = set(), set()
            def visit(identity):
                if identity in visiting:
                    raise ProjectTeamError('dependency_cycle', '任务依赖形成环，未保存。')
                if identity in visited:
                    return
                visiting.add(identity)
                for dep in tasks[identity]['dependencies']:
                    if dep not in tasks or (tasks[identity].get('status') != 'withdrawn' and tasks[dep].get('status') == 'withdrawn'):
                        raise ProjectTeamError('dependency_missing', '依赖任务不存在：' + dep)
                    visit(dep)
                visiting.remove(identity); visited.add(identity)
            for identity in tasks:
                visit(identity)
            for identity, data, criteria, old in updates:
                stamp = now()
                if old:
                    self._invalidate(db, team['id'], identity)
                    db.execute('UPDATE team_tasks SET payload=?,status=?,revision=revision+1,updated_at=? WHERE id=?',
                               (encoded(data), 'planned' if old['status'] == 'planned' else 'needs_revision', stamp, identity))
                else:
                    db.execute('INSERT INTO team_tasks VALUES(?,?,?,?,?,?,?)', (identity, team['id'], encoded(data), 'planned', 1, stamp, stamp))
                self._replace_criteria(db, team['id'], identity, criteria)
            project_changed = False
            if 'criteria' in args:
                previous = self._criteria(db, team['id'], '')
                criteria = self._checked_criteria(args['criteria'], previous)
                project_changed = criteria != previous
                if project_changed:
                    self._replace_criteria(db, team['id'], '', criteria)
            if 'required_artifacts' in args:
                paths = _required_artifacts(args['required_artifacts'])
                if paths != team['required_artifacts']:
                    db.execute('INSERT OR REPLACE INTO team_project_artifacts VALUES(?,?,?)',
                               (team['id'], encoded(paths), team['revision'] + 1))
                    project_changed = True
            if updates or project_changed:
                self._event(db, team['id'], 'planned', {'task_ids': [x[0] for x in updates]})
        self._notify()
        return self.get(team['id'])

    def _routes(self, team):
        routes = self.route_catalog(team)
        if isinstance(routes, dict):
            routes = routes.get('routes', [])
        if not isinstance(routes, list):
            raise ProjectTeamError('routes', '宿主未返回可用路线目录。')
        # Catalog is host-filtered. Unknown or untested capabilities never disqualify a route.
        return [r for r in routes if isinstance(r, dict) and r.get('allowed') is not False]

    @staticmethod
    def _route_key(route):
        return route.get('id') or route.get('route_id') or (str(route.get('provider', '')) + '/' + str(route.get('model', '')))

    @staticmethod
    def _requested_effort(binding, route, task, dispatch_effort):
        # A role's explicit '' restores the source default. An omitted field inherits.
        if 'effort' in binding:
            origin, level = 'role', binding['effort']
        elif route.get('effort'):
            origin, level = 'route', route['effort']
        else:
            origin, level = 'default', ''
        if origin != 'default' and level != 'auto':
            return origin, level
        if dispatch_effort:
            return 'dispatch', dispatch_effort
        if task.get('effort'):
            return 'task', task['effort']
        return origin, level

    def _assignment(self, team, task, routes, args, reviewed_routes=()):
        """Select an allowed route and resolve the single-attempt override separately."""
        role = normalize_role(task.get('role', ''))
        binding = team['settings'].get('role_bindings', {}).get(role) or {}
        key = args.get('route_id') or task['route_id']
        source = 'task' if key else 'role' if binding.get('route_id') else 'recommend'
        key = key or binding.get('route_id')
        override = args.get('effort')
        strategy = team['settings'].get('strategy', 'balanced')
        if key:
            route = next((r for r in routes if self._route_key(r) == key), None)
            if args.get('route_id'):
                reasons = ['本次派发由负责人指定模型。']
            elif source == 'task':
                reasons = ['沿用任务计划中的模型。']
            else:
                reasons = ['沿用项目组为该岗位指定的模型。']
        else:
            # Prefer an applicable effort within the best available catalog tier.
            available = [r for r in routes if r.get('available') is not False and automatic_member(r)]
            if not available:
                return None, None
            if reviewed_routes:
                # An independent review on the execution route cannot count at completion.
                available = [r for r in available if self._route_key(r) not in reviewed_routes] or available
            priority = min(map(catalog_priority, available))
            pool = [r for r in available if catalog_priority(r) == priority]
            _, preferred = self._requested_effort(binding, {}, task, override)

            def compatible(candidate):
                _, requested = self._requested_effort(binding, candidate, task, override)
                if preferred not in ('', 'auto') and requested != preferred:
                    return False
                # Leave unconfigured routes at the source default when auto belongs to one profile only.
                return not requested or resolve_effort(requested, candidate.get('effort_capability'), task, strategy)

            candidates = [r for r in pool if compatible(r)] or pool
            selection = next((r for r in candidates if self._route_key(r) == task.get('preferred_collaborator')), None)
            if selection:
                source = 'continuation'
            else:
                planned = []
                for r in candidates:
                    requested = self._requested_effort(binding,r,task,override)[1]
                    level = resolve_effort(requested,r.get('effort_capability'),task,strategy)
                    planned.append(dict(r,_planned_effort=level))
                selection = self.select_route(team, task, planned) if self.select_route else candidates
            if isinstance(selection, list):
                selection = next(iter(selection), None)
            selected_key = self._route_key(selection) if isinstance(selection, dict) else selection
            route = next((r for r in candidates if self._route_key(r) == selected_key), None)
            if route is not None and isinstance(selection, dict):
                route = {**route, **{k: selection[k] for k in ('recommendation_reasons', 'recommendation_score') if k in selection}}
            reasons = list((route or {}).get('recommendation_reasons') or ['采用候选模型中排名第一的选项。'])
            if source == 'continuation':
                reasons = ['沿用符合当前能力和档位的原协作者。']
            if len(candidates) < len(pool):
                reasons.insert(0, '优先匹配思考强度「' + effort_label(preferred) + '」。' if preferred not in ('', 'auto')
                               else '优先选择支持当前强度的模型。')
        if route is None:
            return None, None
        if task.get('selection_reason'):
            reasons.insert(0, self._short(task['selection_reason'], 500))
        origin, requested = self._requested_effort(binding, route, task, override)
        capability = route.get('effort_capability')
        level = resolve_effort(requested, capability, task, strategy)
        label = {'role': '岗位设置', 'route': '模型设置', 'dispatch': '本次派发', 'task': '任务计划', 'default': '未指定'}[origin]
        if requested == 'auto':
            preference = {'balanced': '均衡', 'quality': '质量优先', 'time': '时间优先',
                          'cash': '现金支出优先', 'subscription': '节约订阅'}.get(strategy, '均衡')
            kind = '返工' if task.get('previous_feedback') else ROLES.get(role, '当前')
            reason = label + '启用自动，' + (f'按{kind}任务和{preference}策略选择「{effort_label(level)}」' if level
                                            else '没有合适档位，跟随来源默认')
        elif requested:
            reason = label + '指定「' + effort_label(requested) + '」' + ('，当前模型不支持，跟随来源默认' if not level else '')
        else:
            reason = label + '，跟随来源默认'
        proposed = override or task.get('effort')
        if origin in ('role', 'route') and proposed and proposed != requested:
            reason += '，优先于任务建议的「' + effort_label(proposed) + '」'
        if level and capability:
            status = next((o.get('status') for o in capability.get('options', []) if o.get('value') == level), None)
            reason += {'unverified': '，该档位尚未实测', 'doubtful': '，来源可能忽略该档位'}.get(status, '')
        selection = {'source': source, 'role': role if role in ROLES else None, 'reasons': reasons,
                     'effort_source': origin, 'requested_effort': requested,
                     'effective_effort': level, 'effort_reason': reason + '。'}
        if role == 'reviewer' and team['settings'].get('review_policy') in ('independent', 'upstream'):
            if not task.get('review_targets'):
                selection['review_warning'] = '未指定 review_targets，本次报告无法覆盖独立审核对象。'
            elif self._route_key(route) in reviewed_routes:
                selection['review_warning'] = '与部分或全部被审任务同路线，无法覆盖其独立审核。可分开审查或另选路线。'
            elif reviewed_routes:
                reasons.insert(0, '独立审核采用与被审任务不同的路线。')
            if 'review_warning' in selection:
                reasons.insert(0, selection['review_warning'])
        return route_with_effort(route, level), selection

    def _dispatch(self, context, args):
        if self.start_task is None:
            raise ProjectTeamError('unavailable', '宿主未接入项目组执行器。')
        _effort(args.get('effort', ''))
        self._reconcile(context['team_id'])
        started, waiting = [], []
        requested = args.get('task_ids')
        if requested is None and args.get('task_id'):
            requested = [args['task_id']]
        if requested is not None:
            requested = _strings(requested, 'task_ids')
        with self._dispatch_lock:
            with self._db() as db:
                team, _ = self._authorize(db, context, 'dispatch')
                if 'expected_revision' in args:
                    self._cas(team, args)
                ids = requested if requested is not None else [r['id'] for r in db.execute(
                    "SELECT id FROM team_tasks WHERE team_id=? AND status IN ('planned','needs_revision','failed','rejected') ORDER BY created_at,id",
                    (team['id'],))]
            routes = self._routes(team) if ids else []
            for identity in ids:
                with self._db(True) as db:
                    team, _ = self._authorize(db, context, 'dispatch')
                    if team['status'] != 'active':
                        raise ProjectTeamError('state', '项目组当前不接受新派发。')
                    task = self._task(db, team['id'], identity)
                    if requested is None and task.get('restore_pending'):
                        waiting.append({'task_id': identity, 'reason': '恢复任务须核实后点名派发。'}); continue
                    if task['status'] not in ('planned', 'needs_revision', 'failed', 'rejected'):
                        if requested is None or not self._outdated_review_targets(db, team['id'], task):
                            reason = ('当前成果待复核，可直接 review。' if task['status'] in ('needs_review', 'returned')
                                      else '当前成果已通过验收。' if task['status'] == 'accepted'
                                      else '任务已有运行或未可靠结算，未重复派发。')
                            waiting.append({'task_id': identity, 'reason': reason}); continue
                    dependencies = [self._task(db, team['id'], dep) for dep in task['dependencies']]
                    if any(dep['status'] != 'accepted' for dep in dependencies):
                        waiting.append({'task_id': identity, 'reason': '等待依赖通过验收。'}); continue
                    active = [self._task(db, team['id'], r['id']) for r in db.execute("SELECT id FROM team_tasks WHERE team_id=? AND status IN ('starting','running','stopping','interrupted')", (team['id'],))]
                    collision = next((other for other in active if team['settings'].get('workspace_policy') == 'serial' or conflicts(task, other)), None)
                    if collision:
                        waiting.append({'task_id': identity, 'reason': '等待写入范围或资源释放。', 'conflicts_with': collision['id']}); continue
                    review = self._review(db, team['id'], identity)
                    if review:
                        task['previous_feedback'] = review
                    if self.dispatch_guard:
                        reason = self.dispatch_guard(team)
                        if reason:
                            waiting.append({'task_id': identity, 'reason': reason})
                            continue
                    covered, stale = [], None
                    policy = team['settings'].get('review_policy')
                    strict_review = policy == 'upstream' and task['role'] == 'reviewer'
                    reviewed_routes, upstreams = set(), set()
                    for target in task.get('review_targets', []):
                        publication = self._publication(db, team['id'], target['task_id'])
                        if not publication:
                            stale = '等待审查对象发布成果：' + target['task_id']
                            break
                        if target.get('manifest_sha256', publication['manifest_sha256']) != publication['manifest_sha256']:
                            stale = '指定版本与当前成果不符，请用 plan 核对并更新 review_targets：' + target['task_id']
                            break
                        covered.append({'task_id': target['task_id'], 'manifest_sha256': publication['manifest_sha256']})
                        if policy in ('independent', 'upstream'):
                            attempt = db.execute('SELECT id,route FROM team_attempts WHERE team_id=? AND task_id=? ORDER BY number DESC LIMIT 1',
                                                 (team['id'], target['task_id'])).fetchone()
                            if strict_review and attempt and publication.get('execution_attempt_id') != attempt['id']:
                                stale = '当前成果未绑定最近一次执行，请重新发布并验收后再审查。'
                                break
                            if attempt:
                                executed = json.loads(attempt['route'])
                                reviewed_routes.add(self._route_key(executed))
                                upstreams.add(upstream_key(executed))
                            elif strict_review:
                                stale = '异上游审核需要被审任务的实际执行记录。'
                                break
                    if stale:
                        waiting.append({'task_id': identity, 'reason': stale})
                        continue
                    task['review_targets'] = covered
                    candidates = routes
                    if strict_review:
                        if not upstreams or '' in upstreams:
                            waiting.append({'task_id': identity, 'reason': '请绑定审查对象，并核对执行时记录的上游。未知上游不能认定为独立。'})
                            continue
                        candidates = [r for r in routes if self._route_key(r) not in reviewed_routes
                                      and upstream_key(r) and upstream_key(r) not in upstreams]
                    # A requested collaborator wins over generic recommendations, never over explicit bindings.
                    continue_id = task['continue_from'] or identity
                    if (not task['fresh_context'] and task['role'] != 'reviewer' and not args.get('route_id')
                            and not task['route_id'] and not (team['settings'].get('role_bindings', {}).get(task['role']) or {}).get('route_id')):
                        previous = db.execute('SELECT route,status FROM team_attempts WHERE team_id=? AND task_id=? ORDER BY number DESC LIMIT 1',
                                              (team['id'], continue_id)).fetchone()
                        if previous and previous['status'] == 'returned':
                            key = self._route_key(json.loads(previous['route']))
                            if any(self._route_key(r) == key and r.get('available') is not False for r in candidates):
                                task['preferred_collaborator'] = key
                    route, selection_details = self._assignment(team, task, candidates, args, reviewed_routes)
                    if strict_review:
                        if route is None or route.get('available') is False:
                            waiting.append({'task_id': identity, 'reason': '未找到符合绑定与授权、且已知上游不同的审查模型。请在成员来源中核对上游或更换绑定。'})
                            continue
                        selection_details['reasons'].append('按派发记录核对，审查和执行使用不同的已知上游。')
                    if route is None:
                        waiting.append({'task_id': identity, 'reason': '没有匹配的已允许路线。'}); continue
                    budget = team['settings'].get('budget') or {}
                    limit = budget.get('max_steps', team['settings'].get('max_steps'))
                    _positive(limit, 'budget.max_steps')
                    reservation = task.get('max_steps')
                    if limit is not None:
                        reserve_closeout = budget.get('closeout_steps', 0)
                        if type(reserve_closeout) is not int or reserve_closeout < 0:
                            raise ProjectTeamError('arguments', 'closeout_steps须为非负整数。')
                        taken = 0
                        for attempt in db.execute('SELECT status,reserved_steps,result FROM team_attempts WHERE team_id=?', (team['id'],)):
                            result = json.loads(attempt['result']); actual = result.get('steps')
                            taken += max(attempt['reserved_steps'] or 0, actual if type(actual) is int and actual >= 0 else 0)
                        if reservation is None or taken + reservation + reserve_closeout > limit:
                            waiting.append({'task_id': identity, 'reason': '显式步骤预算不足或此任务未指定可预留步骤。'}); continue
                    number = db.execute('SELECT COALESCE(MAX(number),0)+1 FROM team_attempts WHERE task_id=?', (identity,)).fetchone()[0]
                    attempt_id, stamp = uuid.uuid4().hex, now()
                    task['criteria'] = self._criteria(db, team['id'], identity)
                    task['discussions'] = collaboration.feedback_for(db, team['id'], task)
                    if team['settings'].get('delivery_policy') in ('wish', 'verified'):
                        team['criteria'] = self._criteria(db, team['id'], '')
                        team['latest_update'] = self._latest_update(db, team)
                    db.execute('INSERT INTO team_attempts(id,team_id,task_id,number,status,route,handle,result,reserved_steps,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                               (attempt_id, team['id'], identity, number, 'starting', encoded(_public_route(route)), '{}', '{}', reservation, stamp, stamp))
                    details = {'selection': selection_details, 'permission': 'full', 'role': task['role'],
                               'review_targets': covered, 'config_fingerprint': configuration_fingerprint(team['settings'], team['coordinator']),
                               'preset_name': team['settings'].get('team_config', {}).get('name')}
                    db.execute('UPDATE team_attempts SET details=? WHERE id=?', (encoded(details), attempt_id))
                    if task.get('restore_pending'):
                        data = json.loads(db.execute('SELECT payload FROM team_tasks WHERE id=?', (identity,)).fetchone()[0])
                        data.pop('restore_pending')
                        db.execute('UPDATE team_tasks SET payload=? WHERE id=?', (encoded(data), identity))
                    db.execute("UPDATE team_tasks SET status='starting',revision=revision+1,updated_at=? WHERE id=?", (stamp, identity))
                    self._event(db, team['id'], 'dispatch_intent', {'task_id': identity, 'attempt_id': attempt_id})
                handle = None
                try:
                    handle = self.start_task(team, {**task, 'attempt_id': attempt_id, 'attempt_number': number}, route, build_task_package(team, task, route))
                    if not isinstance(handle, dict) or not all(isinstance(handle.get(k), str) and handle[k] for k in ('run_id', 'chat_id')):
                        raise ProjectTeamError('start_unsettled', '执行器没有返回可绑定的run_id/chat_id。')
                    handle = {k: handle[k] for k in ('run_id', 'chat_id', 'message_id') if k in handle}
                    with self._db(True) as db:
                        current = self._team(db, team['id'])
                        status = 'stopping' if current['status'] in ('cancelling', 'cancelled') else 'running'
                        db.execute('UPDATE team_attempts SET handle=?,status=?,updated_at=? WHERE id=?', (encoded(handle), status, now(), attempt_id))
                        db.execute('UPDATE team_tasks SET status=?,revision=revision+1,updated_at=? WHERE id=?', (status, now(), identity))
                        self._event(db, team['id'], 'started', {'task_id': identity, 'attempt_id': attempt_id, 'handle': handle})
                    started.append({'task_id': identity, 'attempt_id': attempt_id, 'handle': handle})
                    if 'review_warning' in selection_details:
                        started[-1]['review_warning'] = selection_details['review_warning']
                    if status == 'stopping' and self.stop_task is not None:
                        self.stop_task(handle)
                except Exception as exc:
                    from economy import BudgetHold
                    if isinstance(exc,BudgetHold):
                        with self._db(True) as db:
                            db.execute("DELETE FROM team_attempts WHERE id=? AND status='starting'",(attempt_id,))
                            db.execute("UPDATE team_tasks SET status=?,updated_at=? WHERE id=? AND status='starting'",
                                       (task['status'],now(),identity))
                            self._event(db,team['id'],'budget_hold',{'task_id':identity,'reason':str(exc)})
                        waiting.append({'task_id':identity,'reason':str(exc)})
                        self._notify()
                        continue
                    with self._db(True) as db:
                        db.execute("UPDATE team_attempts SET status='interrupted',handle=?,result=?,updated_at=? WHERE id=?",
                                   (encoded(handle or {}), encoded({'error': str(exc)[:1500], 'unknown_effect': True}), now(), attempt_id))
                        self._record_evaluation(db, attempt_id, 'failed', key='terminal:' + attempt_id,
                                                failure=failure_kind({'error': str(exc)}))
                        db.execute("UPDATE team_tasks SET status='interrupted',revision=revision+1,updated_at=? WHERE id=?", (now(), identity))
                        self._event(db, team['id'], 'start_unsettled', {'task_id': identity, 'attempt_id': attempt_id, 'error': str(exc)[:1500]})
                    waiting.append({'task_id': identity, 'reason': '启动结果不明；保留记录，未自动重试。'})
                self._notify()
        return {'team': self.get(context['team_id']), 'started': started, 'waiting': waiting}

    def tick(self, team_id=None):
        self._reconcile(team_id)
        return self.get(team_id) if team_id else None

    def _reconcile(self, team_id):
        """Refresh live attempts without materializing every historic result during waits."""
        if self.inspect_run is None:
            return
        # Serialize reconciliation so a caller observes terminal attempts and
        # their evaluations together after a concurrent settlement finishes.
        self._tick_lock.acquire()
        changed = False
        try:
            with self._db() as db:
                sql = "SELECT * FROM team_attempts WHERE status IN ('running','stopping','interrupted')"
                params = ()
                if team_id:
                    sql += ' AND team_id=?'; params = (team_id,)
                rows = [dict(r) for r in db.execute(sql, params)]
            for row in rows:
                handle = json.loads(row['handle'])
                if not handle.get('run_id'):
                    continue
                try:
                    result = self.inspect_run(handle)
                except Exception:
                    continue  # Inspection failure is uncertainty, never a failure/retry authorization.
                if not isinstance(result, dict):
                    continue
                state = result.get('status')
                status = {'complete': 'returned', 'completed': 'returned', 'error': 'failed',
                          'failed': 'failed', 'cancelled': 'cancelled', 'interrupted': 'interrupted',
                          'needs_input': 'needs_input', 'budget_exhausted': 'budget_exhausted', 'returned': 'returned'}.get(state)
                if status is None:
                    continue
                if result.get('unknown_effect') is True:
                    status = 'interrupted'
                clean = {k: result[k] for k in ('status', 'text', 'content', 'steps', 'usage', 'evidence', 'error', 'stop_reason', 'unknown_effect', 'failure_kind', 'error_code', 'error_stage', 'error_http_status', 'http_status', 'interruption_reason', 'duration_ms', 'cash_amount', 'currency') if k in result}
                if 'text' not in clean and 'content' in clean:
                    clean['text'] = clean['content']
                prepared = None
                if status == 'returned':
                    try:
                        prepared = self._prepare_return(row, handle)
                    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error, ProjectTeamError):
                        clean['collection_issue'] = '宿主无法完整核实本次文件或回执。请检查必交路径和原回复，补充发布。'
                with self._db(True) as db:
                    current = db.execute('SELECT status,result,handle FROM team_attempts WHERE id=?', (row['id'],)).fetchone()
                    if current['status'] not in ('running', 'stopping', 'interrupted'):
                        continue
                    if current['status'] == status and current['result'] == encoded(clean):
                        continue
                    db.execute('UPDATE team_attempts SET status=?,result=?,updated_at=? WHERE id=?', (status, encoded(clean), now(), row['id']))
                    if status in ('failed', 'cancelled', 'interrupted', 'budget_exhausted'):
                        self._record_evaluation(db, row['id'], 'cancelled' if status == 'cancelled' else 'failed',
                                                key='terminal:' + row['id'],
                                                failure=failure_kind(clean, interrupted=status == 'interrupted'))
                    task = self._task(db, row['team_id'], row['task_id'])
                    latest = db.execute('SELECT MAX(number) FROM team_attempts WHERE task_id=?', (row['task_id'],)).fetchone()[0]
                    if row['number'] == latest and (task['status'] in ACTIVE or task['status'] == 'interrupted'):
                        if (prepared and current['status'] == 'running' and current['handle'] == row['handle']
                                and task['status'] == 'running' and task['revision'] == prepared[0]
                                and self._team(db, row['team_id'])['status'] in ('active', 'paused')
                                and (self._publication(db, row['team_id'], row['task_id']) or {}).get('id') == prepared[1]):
                            self._record_publication(db, row['team_id'], row['task_id'], handle['run_id'], prepared[2])
                        db.execute('UPDATE team_tasks SET status=?,revision=revision+1,updated_at=? WHERE id=?', (status, now(), row['task_id']))
                    self._event(db, row['team_id'], 'attempt_settled', {'task_id': row['task_id'], 'attempt_id': row['id'], 'status': status})
                    pending = db.execute("SELECT 1 FROM team_attempts WHERE team_id=? AND status IN ('starting','running','stopping','interrupted') LIMIT 1", (row['team_id'],)).fetchone()
                    if not pending:
                        db.execute("UPDATE teams SET status='cancelled' WHERE id=? AND status='cancelling'", (row['team_id'],))
                    changed = True
        finally:
            self._tick_lock.release()
        if changed:
            self._notify()

    def _verified_evidence(self, context, raw, target):
        if not isinstance(raw, list) or any(not isinstance(x, dict) for x in raw):
            raise ProjectTeamError('evidence', 'evidence须为回执引用列表。')
        if not raw:
            return []
        if self.verify_evidence is None:
            raise ProjectTeamError('evidence', '宿主没有接入回执验证；不能将自填回执登记为已核验。')
        result = self.verify_evidence(context, raw, target)
        if isinstance(result, dict):
            result = result.get('evidence') if result.get('valid') is True else None
        if not isinstance(result, list) or len(result) != len(raw) or any(not isinstance(x, dict) for x in result):
            raise ProjectTeamError('evidence', '宿主未核验全部回执。')
        return json.loads(encoded(result))

    def _verified_artifacts(self, context, raw, target, team):
        if not isinstance(raw, list) or any(not isinstance(x, dict) for x in raw):
            raise ProjectTeamError('artifacts', 'artifacts须为文件列表。')
        if not raw:
            checked = []
        elif self.verify_artifacts:
            checked = self.verify_artifacts(context, raw, target)
        else:
            workspace = team['settings'].get('workspace')
            if not workspace:
                raise ProjectTeamError('artifacts', '宿主须提供项目目录或产物验证回调。')
            root = Path(workspace).resolve()
            checked = []
            for artifact in raw:
                path = Path(_text(artifact.get('path'), 'artifact.path', required=True))
                path = (root / path).resolve() if not path.is_absolute() else path.resolve()
                try:
                    path.relative_to(root)
                except ValueError:
                    raise ProjectTeamError('artifacts', '产物不在已绑定项目目录内。') from None
                if not path.is_file():
                    raise ProjectTeamError('artifacts', '请提交项目内实际存在的文件。')
                sha = hashlib.sha256()
                with path.open('rb') as stream:
                    for block in iter(lambda: stream.read(1024 * 1024), b''):
                        sha.update(block)
                checked.append({'path': str(path), 'sha256': sha.hexdigest(), 'label': artifact.get('label', path.name)})
        if (not isinstance(checked, list) or len(checked) != len(raw)
                or any(not isinstance(a, dict) or not isinstance(a.get('path'), str)
                       or not isinstance(a.get('sha256'), str) or len(a['sha256']) != 64
                       or any(c not in '0123456789abcdef' for c in a['sha256']) for a in checked)):
            raise ProjectTeamError('artifacts', '宿主未返回全部产物的实际路径与SHA256。')
        if target.get('required_artifacts'):
            # Match verified paths, never labels or claimed input paths. The runtime
            # records relative paths while the standalone verifier returns absolute ones.
            workspace = team['settings'].get('workspace')
            root = Path(workspace).resolve() if workspace else None
            paths = set()
            for item in checked:
                path = Path(item['path'])
                if root and path.is_absolute() and path.is_relative_to(root):
                    path = path.relative_to(root)
                paths.add(path)
            missing = [name for name in target['required_artifacts'] if Path(name) not in paths]
            if missing:
                raise ProjectTeamError('required_artifacts', f'清单缺少 {len(missing)} 个必交文件，请补齐后重新发布：'
                                       + '、'.join(missing[:10]))
        return json.loads(encoded(checked))

    @staticmethod
    def _latest_execution(db, team_id, task_id):
        row = db.execute('SELECT id FROM team_attempts WHERE team_id=? AND task_id=? ORDER BY number DESC LIMIT 1',
                         (team_id, task_id)).fetchone()
        return row['id'] if row else ''

    def _publish(self, context, args):
        with self._db() as db:
            team, own = self._authorize(db, context, 'publish')
            task_id = args.get('task_id') or (own['id'] if own else '')
            if own and task_id != own['id']:
                raise ProjectTeamError('permission', '成员只能发布自己任务的成果。')
            target = self._task(db, team['id'], task_id) if task_id else team
            execution_id = ''
            if not task_id:
                binding = self._project_binding(db, team)
            else:
                # A coordinator may register a member's output on their behalf.
                latest = self._latest_execution(db, team['id'], task_id)
                execution_id = context.get('attempt_id') if own else latest
        summary = _text(args.get('summary', ''), 'summary', required=True)
        artifacts = self._verified_artifacts(context, args.get('artifacts', []), target, team)
        evidence = self._verified_evidence(context, args.get('evidence', []), target)
        payload = {'summary': summary, 'artifacts': artifacts, 'evidence': evidence}
        if not task_id:
            payload.update(binding)
            if 'integration_note' in args:
                payload['integration_note'] = _text(args['integration_note'], 'integration_note', required=True)
        elif target.get('required_artifacts_revision'):
            payload['required_artifacts_revision'] = target['required_artifacts_revision']
        with self._db(True) as db:
            current, own = self._authorize(db, context, 'publish')
            if task_id:
                task = self._task(db, team['id'], task_id)
                if execution_id != self._latest_execution(db, team['id'], task_id):
                    raise ProjectTeamError('version', '发布期间执行成员已变化，请核对本次成果后再发布。')
                if execution_id:
                    payload['execution_attempt_id'] = execution_id
                if task['status'] == 'withdrawn':
                    raise ProjectTeamError('state', '已移出任务不能发布成果，请先恢复。')
                if task.get('required_artifacts_revision') != target.get('required_artifacts_revision'):
                    raise ProjectTeamError('version', '发布期间必交文件已调整，请核对后重新发布。')
            if not task_id and binding != self._project_binding(db, current):
                raise ProjectTeamError('version', '发布期间用户要求已更新，请核对补充后重新发布。')
            if current['status'] in ('cancelling', 'cancelled', 'completed'):
                raise ProjectTeamError('state', '当前项目组不能发布新成果。')
            if task_id and normalize_role(target.get('role', '')) == 'reviewer' and own:
                attempt = db.execute('SELECT * FROM team_attempts WHERE id=?', (context.get('attempt_id'),)).fetchone()
                if not attempt or json.loads(attempt['handle']).get('run_id') != context.get('run_id'):
                    raise ProjectTeamError('ownership', '审查报告须绑定实际审查尝试。')
                targets = json.loads(attempt['details']).get('review_targets', [])
                for covered in targets:
                    current_target = self._publication(db, team['id'], covered['task_id'])
                    if not current_target or current_target['manifest_sha256'] != covered['manifest_sha256']:
                        raise ProjectTeamError('review_targets', '审查对象已更新，须重新安排针对当前版本的审查：' + covered['task_id'])
                payload['review_targets'] = targets
                payload['reviewer_attempt_id'] = attempt['id']
            if not task_id:
                payload['assembly_inputs'] = self._inputs_digest(db, team['id'], '')
            publication, invalidated = self._record_publication(db, team['id'], task_id, context.get('run_id', ''), payload)
        self._notify()
        return {'publication': publication, 'revision': self.get(team['id'])['revision'], 'invalidated': invalidated}

    def _review_result(self, context, args):
        verdict = args.get('verdict')
        if verdict not in ('accepted', 'needs_revision', 'rejected'):
            raise ProjectTeamError('arguments', 'verdict须为accepted/needs_revision/rejected。')
        recheck_attempt = None
        with self._db() as db:
            team, _ = self._authorize(db, context, 'review')
            self._cas(team, args)
            task_id = args.get('task_id') or ''
            target = self._task(db, team['id'], task_id) if task_id else team
            publication = self._publication(db, team['id'], task_id)
            criteria = self._criteria(db, team['id'], task_id)
            if task_id and target['status'] == 'withdrawn':
                raise ProjectTeamError('state', '已移出任务不能修改验收，请先恢复。')
            if task_id and target['status'] in ACTIVE | {'interrupted'}:
                raise ProjectTeamError('state', '原运行尚未可靠结算；不能通过审核修改其状态或启动返工。')
            if (verdict == 'accepted' and publication
                    and publication.get('required_artifacts_revision') != target.get('required_artifacts_revision')):
                raise ProjectTeamError('version', '必交文件已调整，请按当前清单重新发布后再验收。')
            if not task_id and verdict == 'accepted' and publication and not self._matches_binding(db, team, publication):
                raise ProjectTeamError('version', '用户要求或范围已更新，请核对并重新发布本轮项目成果再验收。')
            if (task_id and verdict == 'accepted' and publication
                    and publication.get('execution_attempt_id', '') != self._latest_execution(db, team['id'], task_id)):
                raise ProjectTeamError('version', '旧成果不属于最近一次执行，请核对当前交付并重新发布后验收。')
            if task_id and verdict == 'accepted' and target['status'] == 'needs_revision':
                latest_attempt = db.execute('SELECT * FROM team_attempts WHERE task_id=? ORDER BY number DESC LIMIT 1', (task_id,)).fetchone()
                unresolved = db.execute("SELECT 1 FROM team_attempts WHERE task_id=? AND status IN ('starting','running','stopping','interrupted') LIMIT 1", (task_id,)).fetchone()
                if (not latest_attempt or latest_attempt['status'] not in ('returned', 'complete', 'completed')
                        or unresolved or json.loads(latest_attempt['result']).get('unknown_effect') is True):
                    raise ProjectTeamError('state', '复审须有可靠返回的最近运行，且不能遗留活动或状态不明的执行。')
                recheck_attempt = dict(latest_attempt)
        if verdict == 'accepted':
            # A local version number plus the CAS revision pins the exact same manifest.
            if (not publication or ('manifest_sha256' not in args and 'version' not in args)
                    or ('manifest_sha256' in args and args['manifest_sha256'] != publication['manifest_sha256'])
                    or ('version' in args and (type(args['version']) is not int or args['version'] != publication['version']))):
                raise ProjectTeamError('version', 'accepted 须绑定当前成果 version 或 manifest_sha256。')
            if task_id and target['status'] not in ('returned', 'needs_review', 'accepted') and recheck_attempt is None:
                raise ProjectTeamError('state', '运行未结算或失败的任务不能验收为accepted。')
            if recheck_attempt is not None and self.inspect_run:
                observed = self.inspect_run(json.loads(recheck_attempt['handle']))
                if (not isinstance(observed, dict) or observed.get('unknown_effect') is True
                        or observed.get('status') not in ('returned', 'complete', 'completed')):
                    raise ProjectTeamError('state', '宿主未确认原运行可靠返回；不能用复审绕过活动、失败或未知执行。')
            if not criteria:
                raise ProjectTeamError('criteria', '尚未登记明确验收标准。')
            # Approval of old hashes must not silently cover files edited since publication.
            actual = self._verified_artifacts(context, publication['artifacts'], target, team)
            if [(a['path'], a['sha256']) for a in actual] != [(a['path'], a['sha256']) for a in publication['artifacts']]:
                raise ProjectTeamError('version', '产物文件已变化；请重新publish当前版本再审核。')
        reports = args.get('criteria', [])
        if (verdict == 'accepted' and 'criteria' not in args and len(criteria) == 1
                and criteria[0]['kind'] == 'judgment' and args.get('note')):
            reports = [{'id': criteria[0]['id'], 'status': 'passed', 'reason': args['note']}]
        if not isinstance(reports, list):
            raise ProjectTeamError('arguments', 'criteria须为列表。')
        definitions = {c['id']: c for c in criteria}
        clean, seen = [], set()
        for report in reports:
            if not isinstance(report, dict) or report.get('id') not in definitions or report['id'] in seen:
                raise ProjectTeamError('criteria', '标准不存在或重复。')
            seen.add(report['id'])
            status = report.get('status')
            if status not in ('passed', 'failed', 'not_run'):
                raise ProjectTeamError('criteria', '标准状态须为passed/failed/not_run。')
            reason = _text(report.get('reason', ''), 'criterion.reason')
            refs = report.get('evidence', [])
            indices = report.get('evidence_indices', [])
            if not isinstance(indices, list) or not isinstance(refs, list):
                raise ProjectTeamError('evidence', 'evidence_indices 和 evidence 须为列表。')
            selected = []
            for index in indices:
                if type(index) is not int or not publication or not 0 <= index < len(publication['evidence']):
                    raise ProjectTeamError('evidence', '请指定当前成果中存在的回执编号。')
                original = publication['evidence'][index]
                selected.append({k: original[k] for k in ('message_id', 'call_id')})
            evidence = self._verified_evidence(context, selected + refs, target)
            for index, actual in zip(indices, evidence):
                if actual.get('receipt_sha256') != publication['evidence'][index].get('receipt_sha256'):
                    raise ProjectTeamError('version', '发布后的工具回执已变动，请重新核对。')
            if status == 'passed':
                if definitions[report['id']]['kind'] == 'objective' and not any(e.get('successful') is True for e in evidence):
                    raise ProjectTeamError('evidence', '客观标准通过须有宿主核对的实际证据。')
                if definitions[report['id']]['kind'] == 'judgment' and not reason:
                    raise ProjectTeamError('evidence', '判断性标准通过须写明核对内容与理由。')
            clean.append({'id': report['id'], 'status': status, 'reason': reason, 'evidence': evidence})
        if verdict == 'accepted' and (seen != set(definitions) or any(c['status'] != 'passed' for c in clean)):
            raise ProjectTeamError('criteria', '须逐条通过全部验收标准，不能用返回文字代替。')
        note = _text(args.get('note', ''), 'note', required=True)
        with self._db(True) as db:
            current, _ = self._authorize(db, context, 'review')
            self._cas(current, args)
            latest = self._publication(db, team['id'], task_id)
            if publication and (not latest or latest['id'] != publication['id']):
                raise ProjectTeamError('version', '审核期间成果已变化，未保存旧版验收。')
            if task_id and verdict == 'accepted':
                current_task = self._task(db, team['id'], task_id)
                if any(self._task(db, team['id'], dep)['status'] != 'accepted' for dep in current_task['dependencies']):
                    raise ProjectTeamError('dependency', '依赖成果尚未重新通过，不能验收下游。')
            payload = {'note': note, 'criteria': clean, 'reviewed_revision': team['revision'],
                       'criteria_sha256': digest(self._criteria(db, team['id'], task_id)),
                       'inputs_sha256': self._inputs_digest(db, team['id'], task_id)}
            review_id = uuid.uuid4().hex
            db.execute('INSERT INTO team_reviews VALUES(?,?,?,?,?,?,?,?,?)',
                       (review_id, team['id'], task_id, publication['id'] if publication else '',
                        publication['manifest_sha256'] if publication else '', verdict, encoded(payload), context.get('run_id', ''), now()))
            if task_id:
                task = self._task(db, team['id'], task_id)
                data = {k: v for k, v in task.items() if k not in ('id', 'team_id', 'status', 'revision', 'created_at', 'updated_at')}
                data['input_stale'] = False if verdict == 'accepted' else data.get('input_stale', False)
                if verdict == 'accepted':
                    data.pop('restore_pending', None)
                db.execute('UPDATE team_tasks SET status=?,payload=?,revision=revision+1,updated_at=? WHERE id=?', (verdict, encoded(data), now(), task_id))
                if verdict != 'accepted':
                    self._invalidate(db, team['id'], task_id)
            if task_id:
                attempt = db.execute('SELECT id FROM team_attempts WHERE task_id=? ORDER BY number DESC LIMIT 1', (task_id,)).fetchone()
                if attempt:
                    evaluation_key = 'review:' + digest([attempt['id'], publication['id'] if publication else '', payload['criteria_sha256'], verdict])
                    self._record_evaluation(db, attempt['id'], verdict, key=evaluation_key, review_id=review_id)
                if verdict == 'accepted' and normalize_role(task.get('role', '')) == 'reviewer' and latest:
                    for covered in latest.get('review_targets', []):
                        target = self._task(db, team['id'], covered['task_id'])
                        reports = self._bound_reports(db, team['id'], target['id'], covered['manifest_sha256'])
                        report = next((r for r in reports if r['publication']['id'] == latest['id']), None)
                        execution = db.execute('SELECT id FROM team_attempts WHERE task_id=? ORDER BY number DESC LIMIT 1', (target['id'],)).fetchone()
                        if report and execution and target['status'] == 'accepted':
                            self._record_evaluation(db, execution['id'], 'accepted', key='bound:' + latest['id'] + ':' + execution['id'],
                                                    review_id=review_id, report=report)
            self._event(db, team['id'], 'reviewed', {'task_id': task_id, 'verdict': verdict})
        self._notify()
        return self.get(team['id'])

    def _decide(self, context, args):
        identity = _text(args.get('proposal_id'), 'proposal_id', required=True, maximum=300)
        status = args.get('status')
        labels = {'accepted': '采纳', 'declined': '不采纳', 'deferred': '暂缓'}
        if not isinstance(status, str) or status not in labels:
            raise ProjectTeamError('arguments', '决定须为 accepted、declined 或 deferred。')
        reason = _text(args.get('reason'), 'reason', required=True)
        with self._db(True) as db:
            team, _ = self._authorize(db, context, 'decide')
            self._cas(team, args)
            if team['status'] not in ('active', 'paused'):
                raise ProjectTeamError('state', '请在活动或暂停的项目中处理建议。')
            row = db.execute("SELECT * FROM team_messages WHERE team_id=? AND id=? AND kind='proposal'",
                             (team['id'], identity)).fetchone()
            if not row:
                raise ProjectTeamError('missing', '未找到本项目组的建议。')
            previous = db.execute('SELECT status FROM team_decisions WHERE team_id=? AND proposal_id=?',
                                  (team['id'], identity)).fetchone()
            affects_delivery = status == 'accepted' or bool(previous and previous[0] == 'accepted')
            sender = row['from_task_id']
            message_id = uuid.uuid4().hex
            text = f"{labels[status]}建议 {identity}。{reason}"
            db.execute("INSERT INTO team_messages VALUES(?,?,?,?,?,?,?,?)",
                       (message_id, team['id'], '', sender, 'decision', text, context.get('run_id', ''), now()))
            db.execute("INSERT OR REPLACE INTO team_decisions VALUES(?,?,?,?,?)",
                       (team['id'], identity, status, reason, message_id))
            self._event(db, team['id'], 'decision', {'proposal_id': identity, 'message_id': message_id,
                                                       'to_task_id': sender, 'status': status,
                                                       'affects_delivery': affects_delivery})
        self._notify()
        return self.get(team['id'])

    def _assign(self, context, args):
        """Append and launch only these new tasks. Replaying cannot mutate an earlier assignment."""
        if set(args) - {'tasks', 'expected_revision'} or not isinstance(args.get('tasks'), list) or not args['tasks']:
            raise ProjectTeamError('arguments', 'assign 只接受非空 tasks 和可选 expected_revision，修改已有任务请用 plan。')
        entries = []
        for entry in args['tasks']:
            if not isinstance(entry, dict):
                raise ProjectTeamError('arguments', '任务须为对象。')
            item = {**entry, 'id': entry.get('id') or uuid.uuid4().hex}
            if not item.get('title') and isinstance(item.get('goal'), str):
                # A detailed creative brief is the goal, not a multi-page chat title.
                item['title'] = self._short(' '.join(item['goal'].split()), 90)
            entries.append(item)
        with self._dispatch_lock:
            with self._db() as db:
                team, _ = self._authorize(db, context, 'assign')
                if 'expected_revision' in args:
                    self._cas(team, args)
                if team['status'] != 'active' or self.start_task is None:
                    raise ProjectTeamError('state', '当前项目组不能派发新成员。')
                for entry in entries:
                    identity = _text(entry['id'], 'task.id', required=True, maximum=300)
                    if db.execute("SELECT 1 FROM team_tasks WHERE id=?", (identity,)).fetchone():
                        raise ProjectTeamError('arguments', '任务 ID 已存在。请查看原任务，修改请用 plan。')
            self._plan(context, {'tasks': entries, 'expected_revision': team['revision']})
            return self._dispatch(context, {'task_ids': [e['id'].strip() for e in entries]})

    def _prepare_return(self, row, handle):
        """Collect before the settlement transaction; never run file I/O under a team write lock."""
        if self.collect_delivery is None or row['status'] != 'running':
            return None
        with self._db() as db:
            team = self._team(db, row['team_id'])
            task = self._task(db, team['id'], row['task_id'])
            prior = self._publication(db, team['id'], task['id'])
            if (task['status'] != 'running' or team['status'] not in ('active', 'paused')
                    or (prior and prior.get('execution_attempt_id') == row['id'])
                    or self._latest_execution(db, team['id'], task['id']) != row['id']):
                return None
            if task['role'] == 'reviewer' and task['review_targets']:
                # An independent report must be published by the live reviewer.
                return None
        candidate = self.collect_delivery(self.store, handle, task, team['settings'].get('workspace'))
        if not candidate:
            return None
        context = {'team_id': team['id'], 'task_id': task['id'], 'attempt_id': row['id'],
                   'chat_id': handle['chat_id'], 'run_id': handle['run_id'], 'project_id': team['project_id']}
        files = self._verified_artifacts(context, candidate['artifacts'], task, team)
        refs = [ref for ref in candidate['evidence'] if ref.get('message_id') == handle['message_id']]
        evidence = []
        for ref in refs:
            try:
                evidence.extend(self._verified_evidence(context, [ref], task))
            except (ValueError, OSError, ProjectTeamError):
                continue  # Optional references can expire independently; never accept an unchecked receipt.
        payload = {'summary': _text(candidate['summary'], 'summary', required=True), 'artifacts': files,
                   'evidence': [r for r in evidence if r.get('successful') is True], 'collected_by_host': True,
                   'execution_attempt_id': row['id']}
        if task.get('required_artifacts_revision'):
            payload['required_artifacts_revision'] = task['required_artifacts_revision']
        return (task['revision'], (prior or {}).get('id'), payload)

    def _record_publication(self, db, team_id, task_id, run_id, payload):
        version = db.execute('SELECT COALESCE(MAX(version),0)+1 FROM team_publications WHERE team_id=? AND task_id=?',
                             (team_id, task_id)).fetchone()[0]
        identity = uuid.uuid4().hex
        fingerprint = digest({'version': version, **payload})
        db.execute('INSERT INTO team_publications VALUES(?,?,?,?,?,?,?,?)',
                   (identity, team_id, task_id, version, fingerprint, encoded(payload), run_id, now()))
        invalidated = self._invalidate(db, team_id, task_id) if task_id else []
        self._event(db, team_id, 'published', {'task_id': task_id, 'publication_id': identity,
                    'manifest_sha256': fingerprint, 'invalidated': invalidated,
                    'collected_by_host': bool(payload.get('collected_by_host'))})
        return self._publication(db, team_id, task_id), invalidated

    def _message(self, context, args):
        text = _text(args.get('text'), 'text', required=True)
        kind = args.get('kind', 'message')
        if kind not in ('message', 'proposal'):
            raise ProjectTeamError('arguments', 'kind须为message或proposal。')
        to = args.get('to_task_id') or ''
        with self._db(True) as db:
            team, own = self._authorize(db, context, 'message')
            if to:
                self._task(db, team['id'], to)
            identity, stamp = uuid.uuid4().hex, now()
            db.execute('INSERT INTO team_messages VALUES(?,?,?,?,?,?,?,?)', (identity, team['id'], own['id'] if own else '', to, kind, text, context.get('run_id', ''), stamp))
            self._event(db, team['id'], kind, {'message_id': identity, 'from_task_id': own['id'] if own else '', 'to_task_id': to})
        self._notify()
        return {'id': identity, 'sent': True}

    def _control(self, context, action, args):
        stops = []
        with self._db(True) as db:
            team, _ = self._authorize(db, context, action)
            if action == 'pause':
                if team['status'] != 'active':
                    return self._snapshot(db, team['id'])
                status = 'paused'
            elif action == 'resume':
                if team['status'] in ('cancelled', 'cancelling'):
                    raise ProjectTeamError('state', '取消的项目组不能自动重新执行；请建立新计划。')
                status = 'active'
            else:
                for row in db.execute("SELECT * FROM team_attempts WHERE team_id=? AND status IN ('starting','running','stopping','interrupted')", (team['id'],)):
                    handle = json.loads(row['handle'])
                    if handle.get('run_id'):
                        stops.append(handle)
                    db.execute("UPDATE team_attempts SET status='stopping',updated_at=? WHERE id=?", (now(), row['id']))
                db.execute("UPDATE team_tasks SET status=CASE WHEN status IN ('starting','running','stopping','interrupted') THEN 'stopping' ELSE 'cancelled' END,revision=revision+1,updated_at=? WHERE team_id=? AND status NOT IN ('accepted','withdrawn')", (now(), team['id']))
                pending = db.execute("SELECT 1 FROM team_attempts WHERE team_id=? AND status='stopping' LIMIT 1", (team['id'],)).fetchone()
                status = 'cancelling' if pending else 'cancelled'
            db.execute('UPDATE teams SET status=? WHERE id=?', (status, team['id']))
            self._event(db, team['id'], action, {'status': status})
        for handle in stops:
            if self.stop_task:
                try:
                    self.stop_task(handle)
                except Exception:
                    pass  # keep stopping; do not claim the process or its effects are gone.
        self._notify()
        return self.tick(team['id']) or self.get(team['id'])

    def _complete(self, context, args):
        with self._db() as db:
            team, _ = self._authorize(db, context, 'complete')
            self._cas(team, args)
            if team['status'] not in ('active', 'paused'):
                raise ProjectTeamError('state', '当前项目组不能完成。')
            state = self._snapshot(db, team['id'])
            current_tasks = [t for t in state['tasks'] if t['status'] != 'withdrawn']
            if any(t['status'] != 'accepted' for t in current_tasks):
                raise ProjectTeamError('acceptance', '仍有任务未通过验收。')
            policy = team['settings'].get('review_policy')
            if policy in ('independent', 'upstream'):
                # Changing a task's label after delivery cannot turn ordinary work
                # into an audit. Only a report from the assigned reviewer, bound
                # to actual review targets, is exempt from needing its own audit.
                def reviewer_report(task):
                    latest = task['attempts'][-1]
                    report = task.get('publication') or {}
                    return (task.get('role') == 'reviewer' and latest['selection'].get('role') == 'reviewer'
                            and latest['status'] == 'returned' and report.get('reviewer_attempt_id') == latest['id']
                            and bool(latest['review_targets']) and report.get('review_targets') == latest['review_targets'])

                execution_tasks = [t for t in current_tasks if t['attempts'] and not reviewer_report(t)]
                missing = []
                for task in execution_tasks:
                    attempt = task['attempts'][-1]
                    if policy == 'upstream' and (task.get('publication') or {}).get('execution_attempt_id') != attempt['id']:
                        missing.append(task['id'])
                        continue
                    reports = self._bound_reports(db, team['id'], task['id'], task['publication']['manifest_sha256']) if task['publication'] else []
                    def independent(report):
                        audit = report['attempt']
                        route = json.loads(audit['route'])
                        if policy == 'upstream':
                            left, right = upstream_key(attempt['route']), upstream_key(route)
                            if not left or not right or left == right:
                                return False
                        return (self._route_key(route) != self._route_key(attempt['route'])
                                and json.loads(audit['handle']).get('run_id') != attempt['handle'].get('run_id')
                                and audit['id'] != attempt['id'])
                    if not any(independent(r) for r in reports):
                        missing.append(task['id'])
                if not execution_tasks or missing:
                    reason = '异上游审核缺少已知上游不同的 reviewer 报告覆盖当前产物：' if policy == 'upstream' else '独立审核缺少路线不同的 reviewer 报告覆盖当前产物：'
                    raise ProjectTeamError('acceptance', reason + ('、'.join(missing) or '尚无绑定审查对象的执行任务'))
            publication, review = state['publication'], state['review']
            if not publication:
                raise ProjectTeamError('acceptance', '须先发布项目最终成果。')
            if not self._matches_binding(db, team, publication):
                raise ProjectTeamError('acceptance', '用户要求或范围已更新，请重新发布并验收，不能直接复用旧交付。')
            if state['criteria']:
                if not review or review['verdict'] != 'accepted' or not review['current']:
                    raise ProjectTeamError('acceptance', '项目标准尚未对当前成果验收通过。')
            elif state['required_artifacts']:
                raise ProjectTeamError('acceptance', '已指定项目必交文件，请登记项目标准并验收最终成果。')
            elif state['scope_review_required']:
                raise ProjectTeamError('acceptance', '移出或恢复任务后须按当前范围登记并通过项目级验收。')
            elif team['settings'].get('delivery_policy') == 'verified':
                raise ProjectTeamError('acceptance', 'verified 要求项目级验收。请用 plan 登记项目 criteria 并对当前成果执行 review。')
            elif not current_tasks:
                raise ProjectTeamError('acceptance', '独立完成也须登记并通过项目标准。')
            integration_note = _text(args.get('integration_note', ''), 'integration_note')
            if not state['criteria'] and state['integration']['merged'] and not state['integration']['reviewed'] and not integration_note:
                raise ProjectTeamError('acceptance', '已合并多位成员的成果，请核对最终稿与最新要求，在 complete 的 integration_note 说明检查结果与取舍。')
        for target in [state, *current_tasks]:
            publication = target['publication']
            if not publication:
                continue
            actual = self._verified_artifacts(context, publication['artifacts'], target, team)
            if [(a['path'], a['sha256']) for a in actual] != [(a['path'], a['sha256']) for a in publication['artifacts']]:
                raise ProjectTeamError('version', '交付文件在审核后变化；请发布当前版本并重新核对受影响标准。')
        with self._db(True) as db:
            current, _ = self._authorize(db, context, 'complete')
            self._cas(current, args)
            db.execute("UPDATE teams SET status='completed' WHERE id=?", (team['id'],))
            self._event(db, team['id'], 'completed', {'publication_id': state['publication']['id'],
                        'integration_note': integration_note, 'user_confirmed': False})
        self._notify()
        return self.get(team['id'])

    def _requeue(self, context, args):
        reason = _text(args.get('reason'), 'reason', required=True)
        if args.get('effects_checked') is not True:
            raise ProjectTeamError('recovery', '重新派发前须核对旧成果及未知副作用，并明确effects_checked=true。')
        with self._db() as db:
            team, _ = self._authorize(db, context, 'requeue')
            self._cas(team, args)
            task = self._task(db, team['id'], args.get('task_id'))
            if task['status'] not in ('interrupted', 'failed', 'cancelled', 'needs_input', 'budget_exhausted', 'rejected'):
                raise ProjectTeamError('state', '此任务不能按中断恢复重新排队。')
            row = db.execute('SELECT * FROM team_attempts WHERE task_id=? ORDER BY number DESC LIMIT 1', (task['id'],)).fetchone()
            handle = json.loads(row['handle']) if row else {}
        observed = self.inspect_run(handle) if handle.get('run_id') and self.inspect_run else None
        if isinstance(observed, dict) and observed.get('status') in ('running', 'pending', 'starting', 'stopping', 'queued', 'streaming'):
            raise ProjectTeamError('recovery', '旧执行仍在活动；不能启动重复任务。')
        evidence = self._verified_evidence(context, args.get('evidence', []), task)
        known_stopped = (isinstance(observed, dict) and observed.get('unknown_effect') is not True
                         and observed.get('status') in ('complete', 'completed', 'returned', 'failed', 'error', 'cancelled', 'interrupted', 'needs_input', 'budget_exhausted'))
        if not known_stopped and not any(e.get('successful') is True for e in evidence):
            raise ProjectTeamError('recovery', '旧执行状态不明，须提供实际核对执行与副作用的成功回执。')
        with self._db(True) as db:
            current, _ = self._authorize(db, context, 'requeue')
            self._cas(current, args)
            if current['status'] in ('completed', 'cancelling'):
                raise ProjectTeamError('state', '项目组正在结束或停止，不能重新派发。')
            if row:
                previous = json.loads(row['result'])
                previous['recovery_resolution'] = {'reason': reason, 'evidence': evidence, 'observed_status': observed.get('status') if known_stopped else 'host_evidence', 'effects_checked': True}
                db.execute("UPDATE team_attempts SET status='resolved',result=?,updated_at=? WHERE id=?", (encoded(previous), now(), row['id']))
            db.execute("UPDATE team_tasks SET status='planned',revision=revision+1,updated_at=? WHERE id=?", (now(), task['id']))
            db.execute("UPDATE teams SET status='active' WHERE id=? AND status='cancelled'", (team['id'],))
            self._event(db, team['id'], 'requeued', {'task_id': task['id'], 'reason': reason, 'previous_attempt_id': row['id'] if row else None})
        self._notify()
        return self.get(team['id'])

    @staticmethod
    def _short(value, maximum=1200):
        text = value if isinstance(value, str) else encoded(value)
        return text if len(text) <= maximum else text[:maximum] + '…'

    def _text_page(self, text, args):
        offset, limit = args.get('text_offset', 0), args.get('text_limit', 8000)
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 16000:
            raise ProjectTeamError('arguments', '正文分页须为text_offset>=0、text_limit=1..16000。')
        return {'text': text[offset:offset + limit], 'text_offset': offset, 'text_chars': len(text),
                'next_text_offset': offset + limit if offset + limit < len(text) else None}

    def _self_view(self, state, context):
        """Identify the authenticated caller, never the task selected for reading."""
        context = context or {}
        own_id = context.get('task_id') or ''
        own = next((t for t in state['tasks'] if t['id'] == own_id), None) if own_id else None
        attempt = next((a for a in own['attempts'] if a['handle'].get('run_id') == context.get('run_id')), None) if own else None
        message_id = (attempt['handle'].get('message_id') if attempt else None) if own_id else state['coordinator'].get('message_id')
        identity = {'role': 'member' if own_id else 'coordinator', 'team_id': state['id'],
                    'task_id': own_id, 'run_id': context.get('run_id', ''),
                    'chat_id': context.get('chat_id', state['chat_id']),
                    'attempt_id': attempt['id'] if attempt else '',
                    'message_id': message_id or '', 'evidence_message_id': message_id or ''}
        if own:
            identity.update(task_title=self._short(own['title'], 300), task_goal=self._short(own['goal']),
                            write_scope=own['write_scope'][:12], task_role=self._short(own.get('role', ''), 300))
        return identity

    def _tool_view(self, state, args, context=None):
        """Bounded discovery views; the durable/UI snapshot remains complete."""
        offset, limit = args.get('offset', 0), args.get('limit', 10)
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 50:
            raise ProjectTeamError('arguments', '分页须为offset>=0、limit=1..50。')
        section = args.get('section', 'tasks')
        if section not in ('proposals', 'integration', 'tasks', 'messages', 'attempts', 'publication', 'criteria', 'required_artifacts', 'events', 'evidence', 'scope', 'routes'):
            raise ProjectTeamError('arguments', '不支持的项目组资料section。')
        task_id = args.get('task_id') or ''
        target = next((t for t in state['tasks'] if t['id'] == task_id), None) if task_id else state
        if target is None:
            raise ProjectTeamError('task_missing', '找不到本项目组的任务。')

        def review(value):
            return {k: self._short(value[k]) if k == 'note' else value[k]
                    for k in ('id', 'verdict', 'note', 'current', 'manifest_sha256', 'created_at') if k in value} if value else None

        def publication(value):
            return ({k: value[k] for k in ('id', 'version', 'manifest_sha256', 'created_at',
                                            'source_message_id', 'user_update_id', 'scope_event_id', 'collected_by_host') if k in value} |
                    {'summary': self._short(value['summary']), 'artifact_count': len(value['artifacts']),
                     'evidence_count': len(value['evidence']),
                     'read_args': {'action': 'overview', 'args': {'section': 'publication', 'task_id': value['task_id']}}}) if value else None

        def required_files(value, identity=''):
            paths = value['required_artifacts']
            if not paths:
                return {}
            return {'required_artifacts': [self._short(p, 300) for p in paths[:3]],
                    'required_artifacts_count': len(paths),
                    'required_artifacts_read_args': {'action': 'overview', 'args': {
                        'section': 'required_artifacts', 'task_id': identity}}}

        def task(value):
            item = {k: value.get(k) for k in ('id', 'title', 'status', 'revision', 'route_id', 'effort', 'input_stale', 'review_targets')}
            item.update(required_files(value, value['id']))
            if value.get('consult'):
                item['consult'] = True
            if value.get('continue_from'):
                item['continue_from'] = value['continue_from']
            if value['attempts'] and 'continuity' in value['attempts'][-1]:
                item['continuity'] = value['attempts'][-1]['continuity']
            if (value['publication'] and value['attempts']
                    and value['publication'].get('execution_attempt_id') != value['attempts'][-1]['id']):
                item['republish_required'] = True
            if value['status'] in ('returned', 'needs_review'):
                item['criteria'] = [{**c, 'description': self._short(c['description'], 300)}
                                    for c in value['criteria'][:4]]
            if value.get('outdated_review_targets'):
                item['outdated_review_targets'] = value['outdated_review_targets']
            if value.get('scope_change'):
                item.update(scope_change={**value['scope_change'], 'reason': self._short(value['scope_change']['reason'], 500)},
                            restore_pending=value.get('restore_pending', False))
            item.update(title=self._short(value['title'], 300), goal=self._short(value['goal']),
                        role=self._short(value.get('role', ''), 300), selection_reason=self._short(value.get('selection_reason', ''), 500),
                        dependencies=value['dependencies'][:20], dependency_count=len(value['dependencies']),
                        write_scope=value['write_scope'][:12], resources=value['resources'][:12],
                        criteria_count=len(value['criteria']), attempt_count=len(value['attempts']),
                        publication=publication(value['publication']), review=review(value['review']),
                        read_args={'action': 'overview', 'args': {'section': 'tasks', 'task_id': value['id']}},
                        criteria_read_args={'action': 'overview', 'args': {'section': 'criteria', 'task_id': value['id']}})
            return item

        routes = [r for r in self._routes(state) if r.get('available') is not False]
        result = {'self': self._self_view(state, context),
                  **{k: state[k] for k in ('id', 'chat_id', 'project_id', 'status', 'revision', 'last_event')}}
        result.update(required_files(state))
        if 'delivery' in state:
            result['delivery'] = state['delivery']
        if 'wait_reason' in state:
            result['wait_reason'] = state['wait_reason']
        if state.get('scope_review_required'):
            result['scope_review_required'] = True
        result.update(goal=self._short(state['goal']), task_count=len(state['tasks']),
                      routes_count=len(routes), routes_read_args={'action': 'overview', 'args': {'section': 'routes'}},
                      status_counts={status: sum(t['status'] == status for t in state['tasks'])
                                     for status in sorted({t['status'] for t in state['tasks']})},
                      publication=publication(state['publication']), review=review(state['review']),
                      criteria=[{'id': c['id'], 'kind': c['kind'], 'description': self._short(c['description'], 500)} for c in state['criteria'][:5]],
                      criteria_count=len(state['criteria']),
                      cost={k: state['cost'][k] for k in ('steps', 'reserved_steps', 'unknown_usage_attempts', 'cash', 'subscription', 'note')},
                      messages=[{**{k: m[k] for k in ('id', 'from_task_id', 'to_task_id', 'kind', 'created_at')},
                                 'text': self._short(m['text'], 500), 'text_chars': len(m['text']),
                                 'read_args': {'action': 'overview', 'args': {'section': 'messages', 'message_id': m['id']}}}
                                for m in state['messages'][-3:]], message_count=len(state['messages']))
        if not (context or {}).get('task_id') and section in ('tasks', 'publication'):
            changed = None
            after = args.get('after_event')
            if type(after) is int and after >= 0:
                with self._db() as db:
                    changed = {json.loads(r['payload']).get('task_id') for r in db.execute(
                        'SELECT payload FROM team_events WHERE team_id=? AND id>? AND id<=?',
                        (state['id'], after, state['last_event']))}
            result['briefing'] = collaboration.digest_view(state, changed)
        if section == 'proposals':
            values = [p for p in state['proposals'] if not task_id or p['task_id'] == task_id]
            entries = [collaboration.proposal_preview(p) for p in values[offset:offset + limit]]
            result['proposals'] = entries
        elif section == 'integration':
            info = state['integration']
            values = info['changes']
            entries = values[offset:offset + limit]
            result['integration'] = entries
            result['assessment'] = {**{k: info[k] for k in ('merged', 'note', 'requires_review', 'reviewed', 'pending_proposals')},
                                    'latest_update': self._short(info['latest_update']), 'feedback': self._short(info['feedback'])}
        elif section == 'tasks':
            values = [target] if task_id else state['tasks']
            entries = [task(t) for t in values[offset:offset + limit]]
            if task_id:
                result['task'] = task(target)
                result['task_goal'] = self._text_page(target['goal'], args)
                result['task_scope'] = {'write_scope': target['write_scope'][:12], 'resources': target['resources'][:12],
                                        'dependencies': target['dependencies'][:20],
                                        'read_args': {'action': 'overview', 'args': {'section': 'scope', 'task_id': task_id}}}
            result['tasks'] = entries
        elif section == 'messages':
            values = state['messages']
            if args.get('current_updates') is True:
                source = state['settings'].get('source_message_id')
                # Earlier acknowledged notes are context only. Acceptance and
                # scope changes stay bound to this actual retry message.
                prefixes = tuple(s + '.' for s in [source, *state['settings'].get('retry_sources', [])] if s)
                values = [m for m in values if m['kind'] == 'user_update' and m['id'].startswith(prefixes)]
            if args.get('message_id'):
                values = [m for m in values if m['id'] == args['message_id']]
                if not values:
                    raise ProjectTeamError('missing', '找不到项目组消息。')
                result['message'] = {k: values[0][k] for k in ('id', 'from_task_id', 'to_task_id', 'kind', 'created_at')}
                result['message'].update(self._text_page(values[0]['text'], args))
            result['messages'] = [{k: m[k] for k in ('id', 'from_task_id', 'to_task_id', 'kind', 'created_at')} |
                                  {'text': self._short(m['text']), 'text_chars': len(m['text']),
                                   'read_args': {'action': 'overview', 'args': {'section': 'messages', 'message_id': m['id']}}}
                                 for m in values[offset:offset + limit]]
            entries = result['messages']
        elif section == 'attempts':
            if not task_id:
                raise ProjectTeamError('arguments', '读取运行尝试须指定task_id。')
            values = target['attempts']
            if args.get('attempt_id'):
                values = [a for a in values if a['id'] == args['attempt_id']]
                if not values:
                    raise ProjectTeamError('missing', '找不到任务尝试。')
                result['attempt_text'] = self._text_page(str(values[0]['result'].get('text', '')), args)
            result['attempts'] = [{k: a[k] for k in ('id', 'number', 'status', 'handle', 'steps', 'selection', 'permission', 'review_targets', 'created_at', 'updated_at')} |
                                 {'route': {k: a['route'][k] for k in ('route_id', 'id', 'provider', 'model', 'harness', 'effort', 'operator') if k in a['route']},
                                  'text_excerpt': self._short(a['result'].get('text', '')), 'text_chars': len(str(a['result'].get('text', ''))),
                                  'read_args': {'action': 'overview', 'args': {'section': 'attempts', 'task_id': task_id, 'attempt_id': a['id']}}}
                                for a in values[offset:offset + limit]]
            entries = result['attempts']
            for item, attempt in zip(entries, values[offset:offset + limit]):
                if attempt.get('continuity'):
                    item['continuity'] = attempt['continuity']
                if attempt['result'].get('collection_issue'):
                    item['collection_issue'] = attempt['result']['collection_issue']
                if attempt['result'].get('evidence'):
                    item['evidence_read_args'] = {'action': 'overview', 'args': {
                        'section': 'evidence', 'task_id': task_id, 'attempt_id': attempt['id']}}
        elif section == 'evidence' and args.get('attempt_id'):
            from delegation import NON_EVIDENCE_TOOLS
            attempt = next((a for a in target.get('attempts', []) if a['id'] == args['attempt_id']), None)
            if not attempt:
                raise ProjectTeamError('missing', '找不到此任务的运行尝试。')
            message = attempt['handle'].get('message_id')
            values = [{'message_id': message, 'call_id': row['call_id'], 'name': row['name']}
                      for row in attempt['result'].get('evidence') or []
                      if isinstance(row, dict) and message and row.get('message_id') == message
                      and isinstance(row.get('call_id'), str) and row['call_id'] and isinstance(row.get('name'), str)
                      and row['name'] not in NON_EVIDENCE_TOOLS and row['name'] not in ('project_team', 'user_followup')]
            entries = result['evidence'] = values[offset:offset + limit]
            result['note'] = '仅列出工具回执索引。用 evidence 回读实际结果后再判断，不代表验证通过。'
        elif section in ('publication', 'evidence'):
            value = target['publication']
            values = value['artifacts' if section == 'publication' else 'evidence'] if value else []
            result['target_publication'] = publication(value)
            if value and section == 'publication':
                result['summary_page'] = self._text_page(value['summary'], args)
            entries = values[offset:offset + limit]
            result['artifacts' if section == 'publication' else 'evidence'] = entries
        elif section == 'required_artifacts':
            values = target['required_artifacts']
            entries = values[offset:offset + limit]
            result['required_artifacts'] = entries
            result['required_artifacts_count'] = len(values)
            result.pop('required_artifacts_read_args', None)
        elif section == 'criteria':
            values = target['criteria']
            if args.get('criterion_id'):
                values = [c for c in values if c['id'] == args['criterion_id']]
                if not values:
                    raise ProjectTeamError('missing', '找不到验收标准。')
                result['criterion_text'] = self._text_page(values[0]['description'], args)
            entries = [{'id': c['id'], 'kind': c['kind'], 'description': self._short(c['description']),
                        'description_chars': len(c['description']),
                        'read_args': {'action': 'overview', 'args': {'section': 'criteria', 'task_id': task_id, 'criterion_id': c['id']}}}
                       for c in values[offset:offset + limit]]
            result['criteria'] = entries
        elif section == 'routes':
            values = routes
            if args.get('route_id'):
                values = [r for r in values if (r.get('route_id') or r.get('id')) == args['route_id']]
                if not values:
                    raise ProjectTeamError('missing', '找不到允许使用的路线。')
                result['route_text'] = self._text_page(encoded(_public_route(values[0])), args)
            entries = []
            for value in values[offset:offset + limit]:
                item = _public_route(value)
                observations = item.get('observations', [])
                item.update(observations=observations[-3:] if isinstance(observations, list) else observations,
                            observations_count=len(observations) if isinstance(observations, list) else None,
                            read_args={'action': 'overview', 'args': {'section': 'routes', 'route_id': value.get('route_id') or value.get('id')}})
                # Keep unlimited observation history out of the normal directory;
                # the explicit text reader above retains access to every record.
                if len(encoded(item.get('observations', []))) > 4000:
                    item['observations'] = []
                    item['observations_excerpt'] = self._short(observations, 3500)
                entries.append(item)
            result['routes'] = entries
        elif section == 'scope':
            if not task_id:
                raise ProjectTeamError('arguments', '读取任务范围须指定task_id。')
            values = [{'kind': key, 'value': value} for key in ('write_scope', 'resources', 'dependencies') for value in target[key]]
            entries = values[offset:offset + limit]
            result['scope'] = entries
        else:
            with self._db() as db:
                values = [dict(row) for row in db.execute('SELECT * FROM team_events WHERE team_id=? ORDER BY id', (state['id'],))]
            entries = [{**{k: e[k] for k in ('id', 'kind', 'created_at')}, 'payload_excerpt': self._short(e['payload'])} for e in values[offset:offset + limit]]
            result['events'] = entries
        field = {'publication': 'artifacts', 'evidence': 'evidence'}.get(section, section)
        # Keep under the host tool-envelope limit, preserving an explicit continuation.
        while len(encoded(result)) > 44000 and len(entries) > 1:
            entries.pop()
        if field in result:
            result[field] = entries
        next_offset = offset + len(entries) if offset + len(entries) < len(values) else None
        result['page'] = {'section': section, 'offset': offset, 'returned': len(entries), 'total': len(values), 'next_offset': next_offset,
                          'next_read_args': {'action': 'overview', 'args': {**{k: v for k, v in args.items() if k not in ('expected_revision', 'timeout_seconds', 'after_event')},
                                                                           'section': section, 'offset': next_offset, 'limit': limit}} if next_offset is not None else None}
        if len(encoded(result)) > 50000:
            # An individual path/metadata record can itself be huge. Keep the identity
            # and all durable data; expose a clear narrower read, never claim success
            # with a silently missing task or tool evidence.
            result = {k: result[k] for k in ('self', 'id', 'status', 'revision', 'last_event', 'task_count', 'page', 'delivery') if k in result}
            result.update(oversized_record=True, note='此条资料过大；请按task_id/message_id/attempt_id读取正文分页，完整记录仍保留。',
                          read_args={'action': 'overview', 'args': {'section': section, 'task_id': task_id, 'offset': offset, 'limit': 1}})
        return result

    def call(self, context, action, args=None):
        args = args or {}
        # A read-only discovery request can identify itself from the registered run
        # even when an old client omits or mislabels the attempt. Never trust that label.
        if action in ('overview', 'wait') and isinstance(context, dict) and context.get('task_id') and context.get('run_id'):
            bound = self.context_for_chat(context.get('chat_id'), context['run_id'])
            if bound and bound.get('task_id') == context['task_id']:
                context = {**context, 'attempt_id': bound['attempt_id']}
        raw = self._call(context, action, args)
        if isinstance(raw, dict) and 'tasks' in raw and 'last_event' in raw:
            # Mutations consume their own task_id, not a view selector.
            view_args = dict(args) if action in ('overview', 'wait') else {}
            if action == 'overview' and context.get('task_id') and 'section' not in args and 'task_id' not in args:
                view_args['task_id'] = context['task_id']
            return self._tool_view(raw, view_args, context)
        if isinstance(raw, dict) and isinstance(raw.get('team'), dict):
            result = {'team': self._tool_view(raw['team'], {}, context)}
            for key in ('started', 'waiting'):
                result[key] = raw.get(key, [])[:10]
                result[key + '_count'] = len(raw.get(key, []))
            result['note'] = '全部任务已持久登记；列表超过10项时用overview分页读取，不限制派发数量。'
            return result
        if isinstance(raw, dict) and 'publication' in raw:
            state = self.get(context['team_id'])
            result = self._tool_view(state, {'section': 'publication', 'task_id': args.get('task_id') or context.get('task_id') or ''}, context)
            result['project_publication'] = result['publication']
            result['publication'] = result['target_publication']
            result['published'] = True
            return result
        return raw

    def _call(self, context, action, args=None):
        if action not in ACTIONS or not isinstance(args or {}, dict):
            raise ProjectTeamError('arguments', '项目组action或arguments无效。')
        args = args or {}
        with self._db() as db:
            team, _ = self._authorize(db, context, action)
        if action == 'overview':
            return self.tick(team['id']) or self.get(team['id'])
        if action == 'assign':
            return self._assign(context, args)
        if action == 'decide':
            return self._decide(context, args)
        if action == 'plan':
            return self._plan(context, args)
        if action == 'dispatch':
            return self._dispatch(context, args)
        if action == 'message':
            return self._message(context, args)
        if action == 'publish':
            return self._publish(context, args)
        if action == 'review':
            return self._review_result(context, args)
        if action == 'complete':
            return self._complete(context, args)
        if action == 'requeue':
            return self._requeue(context, args)
        if action == 'evidence':
            raise ProjectTeamError('host_evidence', '公开回执回读须由宿主处理。')
        if action in ('pause', 'resume', 'cancel'):
            return self._control(context, action, args)
        timeout = args.get('timeout_seconds', 30)
        check_idle = 'after_event' not in args and not context.get('task_id')
        if 'after_event' in args:
            after = args['after_event']
        else:
            with self._db() as db:
                after = self._last_event(db, team['id'])
        if (type(timeout) not in (int, float) or not math.isfinite(timeout) or not 0 <= timeout <= 30
                or type(after) is not int or after < 0):
            raise ProjectTeamError('arguments', 'wait须为0至30秒和有效after_event；这是单工具等待，不是任务期限。')
        deadline = time.monotonic() + timeout
        while True:
            self._reconcile(team['id'])
            with self.changed:
                with self._db() as db:
                    if self._last_event(db, team['id']) > after or time.monotonic() >= deadline:
                        break
                    if check_idle:
                        statuses = {r[0] for r in db.execute('SELECT DISTINCT status FROM team_tasks WHERE team_id=?', (team['id'],))}
                        if statuses - {'accepted', 'withdrawn'} and not statuses & ACTIVE:
                            break
                self.changed.wait(min(.5, max(0, deadline - time.monotonic())))
        with self._db() as db:
            db.execute('BEGIN')
            self._authorize(db, context, 'wait')
            state = self._snapshot(db, team['id'])
        if check_idle:
            statuses = {t['status'] for t in state['tasks']}
            if statuses - {'accepted', 'withdrawn'} and not statuses & ACTIVE:
                state['wait_reason'] = '请核对待验收、受阻或状态不明的任务。若需等待新消息，指定 after_event=last_event。'
        return state
