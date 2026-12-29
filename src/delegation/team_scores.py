"""Traceable host evaluations and explicitly attributed user ratings.

All writes use ProjectTeam's transaction. Read-only history queries never create
databases and never contact a model or alter a route binding.
"""
from __future__ import annotations

from collections import defaultdict
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
import statistics

RATING_TAGS = ('一次到位', '理解准确', '返工较多', '偏慢', '偏贵', '越界修改', '沟通好')
RUBRIC_VERSION = 2
SUGGESTION_MIN_SAMPLES = 5
SUGGESTION_MARGIN = 0.15


def init_schema(db):
    db.executescript('''
        CREATE TABLE IF NOT EXISTS team_evaluations (
            id TEXT PRIMARY KEY, team_id TEXT NOT NULL, project_id TEXT NOT NULL,
            task_id TEXT NOT NULL, attempt_id TEXT NOT NULL, role TEXT, route_id TEXT NOT NULL,
            config_fingerprint TEXT NOT NULL, verdict TEXT NOT NULL, failure_kind TEXT NOT NULL,
            idempotency_key TEXT NOT NULL UNIQUE, payload TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS team_evaluations_project ON team_evaluations(project_id,role,route_id);
        CREATE TABLE IF NOT EXISTS team_ratings (
            team_id TEXT NOT NULL, task_id TEXT NOT NULL DEFAULT '', project_id TEXT NOT NULL,
            payload TEXT NOT NULL, PRIMARY KEY(team_id,task_id)
        );
    ''')


def failure_kind(result, *, interrupted=False):
    """Prefer terminal host metadata, then narrowly contextualized error text."""
    if result.get('failure_kind') in ('model', 'infra', 'unknown'):
        return result['failure_kind']
    if interrupted:
        return 'infra'
    codes = {str(result.get(key) or '').lower() for key in
             ('error_code', 'stop_reason', 'interruption_reason')}
    if codes & {'step_limit', 'tree_budget', 'task_timeout', 'context_budget',
                'native_archive_budget', 'readback_loop', 'readback_repeat',
                'tool_call', 'tool_arguments'}:
        return 'model'
    if codes & {'cancelled', 'local_failure', 'validation'}:
        return 'unknown'
    if codes & {'network', 'connection_reset', 'connection_closed', 'connection_refused',
                'dns', 'tls', 'host_restart', 'host_restarted', 'backend_restart'}:
        return 'infra'
    if 'timeout' in codes:
        return 'infra' if result.get('error_stage') == 'model' else 'unknown'
    for key in ('error_http_status', 'http_status'):
        status = result.get(key)
        if isinstance(status, str) and status.isascii() and status.isdigit():
            status = int(status)
        if type(status) is int and 100 <= status <= 599:
            return 'infra' if status == 429 or status >= 500 else 'unknown'
    text = ' '.join(str(result.get(key) or '') for key in ('error', 'text', 'stop_reason')).lower()
    infra = (r'\b(?:http(?:/\d(?:\.\d)?)?|status(?:\s+code)?)\s*[:=]?\s*(?:429|5\d\d|5xx)\b|'
             r'\b429\s+too many requests\b|\brate[ -]limit(?:ed|ing)?\b|'
             r'\bconnection (?:reset|refused|closed|aborted|timed out)\b|'
             r'\bnetwork (?:disconnected|unreachable|is unreachable|error|timeout)\b|'
             r'\bupstream (?:returned|error|unavailable|timed out)\b|'
             r'\bhost restart(?:ed)?\b|网络连接|网络中断|网络错误|上游返回|上游错误|宿主重启')
    return 'infra' if re.search(infra, text) else 'unknown'


def insert_evaluation(db, value):
    """Immutable logical event. Repeated receipt delivery keeps the original row."""
    names = ('id', 'team_id', 'project_id', 'task_id', 'attempt_id', 'role', 'route_id',
             'config_fingerprint', 'verdict', 'failure_kind', 'idempotency_key')
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)
    db.execute('INSERT OR IGNORE INTO team_evaluations VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
               (*[value[key] for key in names], payload, value['created_at']))


def _task(event):
    return event['team_id'], event['task_id']


def _attempts(events):
    # Later reviews replace the verdict, not the chronological position of a run.
    latest = {}
    for event in events:
        latest[_task(event), event['attempt_id']] = event
    return [e for e in latest.values() if e['failure_kind'] != 'infra']


def _route_summary(role, identity, events, ratings, paths=None):
    attempts = _attempts(events)
    tasks = defaultdict(list)
    for event in attempts:
        tasks[_task(event)].append(event)
    samples = [rows[-1] for rows in tasks.values()]
    count = len(samples)
    paths = paths or {}
    # A successor's acceptance cannot be credited to a previous route. A
    # successor also does not inherit the earlier route's rework count.
    def path(key):
        return paths.get(key, [identity])
    delivered = sum(e['verdict'] == 'accepted' and path(_task(e))[-1] == identity for e in samples)
    quality, weight = 1.5, 3.0  # Three prior samples at 0.5.
    for event in samples:
        event_weight = 1.0 if event['independent'] else 0.5
        if event['verdict'] == 'cancelled':
            event_weight *= 0.25
        if event['verdict'] == 'failed' and event['failure_kind'] == 'unknown':
            event_weight *= 0.5
        value = {'accepted': 1.0 if event['first_pass'] else 0.8,
                 'needs_revision': 0.25, 'rejected': 0, 'failed': 0, 'cancelled': 0}[event['verdict']]
        if event['verdict'] == 'accepted' and path(_task(event))[-1] != identity:
            value = 0.25
        quality += event_weight * value
        weight += event_weight
    for rating in ratings:
        quality += 2.0 * (rating['stars'] - 1) / 4
        weight += 2.0
    durations = [sum(e['duration_ms'] for e in rows) for rows in tasks.values()
                 if all(e.get('duration_ms') is not None for e in rows)]
    label = next((e.get('route_label') for e in reversed(events) if e.get('route_label')), identity)
    return {
        # Legacy samples and accept_rate remain attempt-based for API clients.
        'route_id': identity, 'label': label, 'samples': len(attempts), 'attempt_samples': len(attempts),
        'accept_rate': sum(e['verdict'] == 'accepted' for e in attempts) / len(attempts) if attempts else 0.0,
        'task_samples': count, 'delivered_tasks': delivered,
        'delivery_rate': delivered / count if count else None,
        'first_pass_rate': sum(bool(e['first_pass']) and len(path(_task(e))) == 1
                               for e in samples) / count if count else 0.0,
        'avg_revisions': (len(attempts) - count) / count if count else 0.0,
        'relay_tasks': sum(len(set(path(key))) > 1 for key in tasks),
        'relay_in': sum(any(a != identity and b == identity for a,b in zip(path(k), path(k)[1:])) for k in tasks),
        'relay_out': sum(any(a == identity and b != identity for a,b in zip(path(k), path(k)[1:])) for k in tasks),
        'median_duration_ms': statistics.median(durations) if durations else None,
        'user_stars': statistics.mean(r['stars'] for r in ratings) if ratings else None,
        'user_samples': len(ratings),
        'independent_samples': sum(bool(e['independent']) for e in samples),
        'infra_samples': len({e['attempt_id'] for e in events if e['failure_kind'] == 'infra'}),
        'score': max(0.0, min(1.0, quality / weight)), 'low_sample': count < 3,
    }


def summarize(db, project_id=None, *, settings=None, labels=None):
    where, args = (' WHERE project_id=?', (project_id,)) if project_id else ('', ())
    events = [json.loads(row['payload']) for row in db.execute(
        'SELECT payload FROM team_evaluations' + where + ' ORDER BY created_at,rowid', args)]
    ratings = [json.loads(row['payload']) for row in db.execute('SELECT payload FROM team_ratings' + where, args)]
    grouped_events, grouped_ratings = defaultdict(list), defaultdict(list)
    config_events, config_ratings = defaultdict(list), defaultdict(list)
    for event in events:
        grouped_events[event['role'], event['route_id']].append(event)
        config_events[event['config_fingerprint']].append(event)
    for rating in ratings:
        if rating['task_id']:
            if rating.get('route_id'):
                grouped_ratings[rating.get('role'), rating['route_id']].append(rating)
        else:
            config_ratings[rating['config_fingerprint']].append(rating)
    paths = defaultdict(list)
    for event in _attempts(events):
        paths[_task(event)].append(event['route_id'])
    roles = defaultdict(list)
    for role, identity in sorted(set(grouped_events) | set(grouped_ratings), key=lambda pair: (pair[0] or '', pair[1])):
        row = _route_summary(role, identity, grouped_events[role, identity], grouped_ratings[role, identity], paths)
        row['label'] = (labels or {}).get(identity, row['label'])
        roles[role].append(row)
    configs = []
    for fingerprint in sorted(set(config_events) | set(config_ratings)):
        samples = config_events[fingerprint]
        attempts = _attempts(samples)
        votes = config_ratings[fingerprint]
        row = {'config_fingerprint': fingerprint,
               'samples': len(attempts),
               'task_samples': len({_task(event) for event in attempts}),
               'user_stars': statistics.mean(r['stars'] for r in votes) if votes else None,
               'user_samples': len(votes)}
        name = next((e.get('preset_name') for e in reversed([*samples, *votes]) if e.get('preset_name')), None)
        if name:
            row['preset_name'] = name
        configs.append(row)
    suggestions = []
    settings = settings or {}
    for role, binding in settings.get('role_bindings', {}).items():
        if not binding or not binding.get('route_id'):
            continue
        current = next((r for r in roles[role] if r['route_id'] == binding['route_id']), None)
        baseline = current['score'] if current and not current['low_sample'] else 0.5
        candidates = [r for r in roles[role] if r['route_id'] != binding['route_id']
                      and r['route_id'] in settings.get('allowed_routes', [])
                      and r['task_samples'] >= SUGGESTION_MIN_SAMPLES
                      and r['score'] >= baseline + SUGGESTION_MARGIN]
        if candidates:
            candidate = max(candidates, key=lambda r: r['score'])
            suggestions.append({'role': role, 'current_route_id': binding['route_id'],
                'suggested_route_id': candidate['route_id'],
                'reason': f"提示：候选已有 {candidate['task_samples']} 个独立任务，收缩评分高出 {candidate['score'] - baseline:.2f}，可结合任务与独立样本核对。"})
    return {'rubric_version': RUBRIC_VERSION,
            'roles': [{'role': role, 'routes': rows} for role, rows in roles.items() if rows],
            'configs': configs, 'suggestions': suggestions}


def read_score_history(data_dir, project_id=None):
    path = Path(data_dir).resolve() / 'project-teams.sqlite3'
    empty = {'rubric_version': RUBRIC_VERSION, 'roles': [], 'configs': [], 'suggestions': []}
    if not path.exists():
        return empty
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=15)) as db:
        db.row_factory = sqlite3.Row
        db.execute('BEGIN')
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='team_evaluations'").fetchone():
            return empty
        return summarize(db, project_id)
