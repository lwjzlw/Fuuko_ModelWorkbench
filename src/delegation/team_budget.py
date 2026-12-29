"""Durable team-wide usage ledger; limits are optional advisory stop checks.

``usage`` accepts a worker usage/compaction_usage event (raw/protocol and a
step/sequence or event_id) or a complete list of normalized request records.
``steps`` is a run's cumulative model-step count, never a delta or tool count.
Result settlement must not send an aggregate usage object after request events.
No credentials, raw prompts, model calls, or process termination happen here.
"""
from __future__ import annotations

from contextlib import contextmanager
from decimal import Decimal
import json
import math
from pathlib import Path
import sqlite3
import time
import uuid

import handoff_usage

from usage_stats import FIELDS, normalize_usage, sanitize_usage, summarize_usages


TERMINAL = frozenset({'completed', 'complete', 'done', 'returned', 'failed', 'cancelled',
                      'interrupted', 'stopped', 'budget_exhausted', 'error'})


class TeamBudgetError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _text(value, label, empty=False):
    if not isinstance(value, str) or len(value) > 500 or '\x00' in value or (not empty and not value.strip()):
        raise TeamBudgetError('team_budget', label + '格式无效。')
    return value


def _number(value):
    return value if type(value) in (int, float) and math.isfinite(value) and value >= 0 else None


def _count(value):
    return value if type(value) is int and value >= 0 else None


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def _money(value):
    if not isinstance(value, dict) or _number(value.get('amount')) is None:
        return None
    currency = value.get('currency')
    if not isinstance(currency, str) or len(currency) != 3 or not currency.isascii() or not currency.isalpha():
        return None
    return {'amount': value['amount'], 'currency': currency.upper()}


def _price(value):
    if not isinstance(value, dict):
        return None
    result = {key: value[key] for key in ('input_per_million', 'cached_input_per_million',
               'output_per_million', 'per_request') if _number(value.get(key)) is not None}
    currency = value.get('currency')
    if not result or not isinstance(currency, str) or len(currency) != 3 or not currency.isascii() or not currency.isalpha():
        return None
    result['currency'] = currency.upper()
    return result


def _usage(value, protocol):
    """Keep one normalized response; reasoning is already in output_tokens."""
    if not isinstance(value, dict):
        return normalize_usage({}, protocol)
    if value.get('schema_version') == 1 and any(key in value for key in FIELDS):
        return {'schema_version': 1, 'protocol': value.get('protocol', protocol),
                **{key: _count(value.get(key)) for key in FIELDS},
                'raw': sanitize_usage(value.get('raw', {}))}
    # Plain records with MW's normalized cache names are also accepted. Raw
    # Anthropic input is ambiguous without the protocol and must be normalized.
    if 'uncached_input_tokens' in value or 'cache_read_tokens' in value or 'cache_write_tokens' in value:
        return {'schema_version': 1, 'protocol': protocol,
                **{key: _count(value.get(key)) for key in FIELDS}, 'raw': sanitize_usage(value)}
    return normalize_usage(value, protocol)


def _estimate(usage, price):
    """Known subtotal plus completeness; absent cache data/rates stay unknown."""
    if not price or usage.get('usage_missing'):
        return None, False
    amount, known, complete = Decimal(0), False, True
    if 'per_request' in price:
        amount += Decimal(str(price['per_request']))
        known = True
    variable = any(key in price for key in ('input_per_million', 'cached_input_per_million', 'output_per_million'))
    if not variable:
        return float(amount), True
    input_total, output = usage.get('input_tokens'), usage.get('output_tokens')
    cached, written = usage.get('cache_read_tokens'), usage.get('cache_write_tokens')
    plain = usage.get('uncached_input_tokens')
    if plain is None and all(type(v) is int for v in (input_total, cached, written)):
        plain = input_total - cached - written
        if plain < 0:
            plain = None
    # When both declared input rates coincide and the source reports zero
    # cache writes, unknown read split cannot affect the estimate.
    if input_total is not None and written == 0 and price.get('input_per_million') is not None and price.get('cached_input_per_million') == price.get('input_per_million'):
        input_parts = [(input_total, 'input_per_million')]
    else:
        input_parts = [(plain, 'input_per_million'), (cached, 'cached_input_per_million')]
        if written is None or written > 0:
            # Route settings currently contain no separate write-cache tariff;
            # never invent a vendor multiplier or add writes twice to input.
            complete = False
    for tokens, field in [*input_parts, (output, 'output_per_million')]:
        if tokens == 0:
            continue
        if tokens is None or price.get(field) is None:
            complete = False
            continue
        amount += Decimal(tokens) * Decimal(str(price[field])) / Decimal(1000000)
        known = True
    if input_total == 0 and output == 0:
        known = True
    return (float(amount) if known else None), complete


class TeamBudget:
    def __init__(self, data_dir):
        self.path = Path(data_dir).resolve() / 'team_budget.sqlite3'
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript('''
                CREATE TABLE IF NOT EXISTS budget_teams (
                    team_id TEXT PRIMARY KEY, started_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS budget_runs (
                    team_id TEXT NOT NULL, run_id TEXT NOT NULL, role TEXT NOT NULL,
                    route_json TEXT NOT NULL, started_at REAL NOT NULL, settled_at REAL,
                    status TEXT NOT NULL, steps INTEGER, PRIMARY KEY(team_id,run_id)
                );
                CREATE TABLE IF NOT EXISTS budget_usage (
                    team_id TEXT NOT NULL, run_id TEXT NOT NULL, event_id TEXT NOT NULL,
                    usage_json TEXT NOT NULL, confirmed_json TEXT,
                    PRIMARY KEY(team_id,run_id,event_id)
                );
            ''')

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def start(self, team_id, run_id, route, settings=None, role='executor'):
        _text(team_id, '项目组标识'); _text(run_id, '运行标识'); _text(role, '职责')
        if not isinstance(route, dict):
            raise TeamBudgetError('team_budget', '路线须为对象。')
        safe = {key: str(route.get(key) or '') for key in ('route_id', 'provider', 'model', 'source_kind',
                'protocol', 'access_channel', 'account_pool', 'config_fingerprint')}
        safe['price'] = _price(route.get('price'))
        safe['billing_kind'] = route.get('billing_kind') or ('subscription' if route.get('access_channel') == 'native_login' else 'metered')
        if safe['billing_kind'] not in ('metered', 'subscription', 'unknown'):
            safe['billing_kind'] = 'unknown'
        stamp = time.time()
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('INSERT OR IGNORE INTO budget_teams VALUES (?,?)', (team_id, stamp))
            previous = db.execute('SELECT route_json,role FROM budget_runs WHERE team_id=? AND run_id=?', (team_id, run_id)).fetchone()
            if previous:
                if json.loads(previous['route_json']) != safe or previous['role'] != role:
                    raise TeamBudgetError('team_budget_binding', '同一运行已绑定不同路线或职责，账本未改写。')
            else:
                steps = 0 if safe['source_kind'] == 'api' else None
                db.execute('INSERT INTO budget_runs VALUES (?,?,?,?,?,?,?,?)',
                           (team_id, run_id, role, _json(safe), stamp, None, 'running', steps))
        return {'team_id': team_id, 'run_id': run_id, 'started': previous is None}

    def observe(self, team_id, run_id, usage=None, steps=None, status=None):
        _text(team_id, '项目组标识'); _text(run_id, '运行标识')
        if steps is not None and _count(steps) is None:
            raise TeamBudgetError('team_budget', 'steps 须为累计非负整数或空。')
        if status is not None:
            _text(status, '运行状态')
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM budget_runs WHERE team_id=? AND run_id=?', (team_id, run_id)).fetchone()
            if row is None:
                raise TeamBudgetError('team_budget_missing', '请先将运行登记到账本。')
            route = json.loads(row['route_json'])
            protocol = route['protocol'] if route['protocol'] in ('responses', 'anthropic', 'chat_completions') else 'unknown'
            if usage is not None:
                snapshot = isinstance(usage, list)
                records = usage if snapshot else [usage]
                if snapshot:
                    db.execute('DELETE FROM budget_usage WHERE team_id=? AND run_id=?', (team_id, run_id))
                for index, event in enumerate(records, 1):
                    if not isinstance(event, dict):
                        event = {}
                    event_protocol = event.get('protocol', protocol)
                    raw = event.get('raw', event.get('usage', event)) if event.get('schema_version') != 1 else event
                    kind = str(event.get('type') or event.get('kind') or event.get('event_kind') or 'usage')
                    sequence = event.get('step', event.get('sequence'))
                    identity = str(event.get('event_id') or (f'usage:{index}' if snapshot else
                                   f'{kind}:{sequence}' if sequence is not None else 'unkeyed:' + uuid.uuid4().hex))
                    if kind == 'compaction_usage' and event.get('event_id'):
                        identity = 'compaction_usage:id:' + identity
                    _text(identity, '用量事件标识')
                    # The worker's result aggregates business and runtime usage
                    # but never the host's preflight. Prefer itemized events.
                    if not snapshot:
                        if identity == 'result-usage':
                            if db.execute("SELECT 1 FROM budget_usage WHERE team_id=? AND run_id=? "
                                          "AND event_id NOT GLOB 'compaction_usage:id:preflight:*' "
                                          "AND event_id!='result-usage'", (team_id,run_id)).fetchone():
                                continue
                        elif event.get('stage') != 'preflight':
                            db.execute("DELETE FROM budget_usage WHERE team_id=? AND run_id=? "
                                       "AND event_id='result-usage'", (team_id,run_id))
                    normalized = _usage(raw, event_protocol)
                    if event.get('usage_missing') is True:
                        normalized['usage_missing'] = True
                    if kind == 'compaction_usage':
                        handoff_usage.mark_summary(normalized,event)
                    normalized['event_kind'] = kind
                    confirmed = _money(event.get('confirmed_cost'))
                    db.execute('INSERT INTO budget_usage VALUES (?,?,?,?,?) ON CONFLICT(team_id,run_id,event_id) '
                               'DO UPDATE SET usage_json=excluded.usage_json, '
                               'confirmed_json=COALESCE(excluded.confirmed_json,budget_usage.confirmed_json)',
                               (team_id, run_id, identity, _json(normalized), _json(confirmed) if confirmed else None))
            new_steps = max(row['steps'] or 0, steps) if steps is not None else row['steps']
            new_status = row['status'] if row['status'] in TERMINAL else status or row['status']
            settled = row['settled_at']
            if new_status in TERMINAL and settled is None:
                settled = time.time()
            db.execute('UPDATE budget_runs SET steps=?,status=?,settled_at=? WHERE team_id=? AND run_id=?',
                       (new_steps, new_status, settled, team_id, run_id))
        return {'team_id': team_id, 'run_id': run_id, 'status': new_status, 'steps': new_steps}

    def evaluation_metrics(self, team_id, run_id):
        """Attempt-local time and complete same-currency cash from the usage ledger."""
        with self.connection() as db:
            db.execute('BEGIN')
            run = db.execute('SELECT * FROM budget_runs WHERE team_id=? AND run_id=?', (team_id, run_id)).fetchone()
            rows = db.execute('SELECT * FROM budget_usage WHERE team_id=? AND run_id=?', (team_id, run_id)).fetchall()
        if not run:
            return {}
        duration = int(max(0, (run['settled_at'] or time.time()) - run['started_at']) * 1000)
        route = json.loads(run['route_json'])
        amounts, complete = [], bool(rows)
        for row in rows:
            confirmed = json.loads(row['confirmed_json']) if row['confirmed_json'] else None
            if confirmed:
                amounts.append((confirmed['currency'], confirmed['amount']))
            elif route.get('billing_kind') == 'subscription':
                complete = False
            else:
                price = route.get('price')
                amount, known = _estimate(json.loads(row['usage_json']), price)
                complete = complete and known
                if amount is not None:
                    amounts.append((price['currency'], amount))
        currency = next(iter({c for c, _ in amounts}), None)
        comparable = complete and len({c for c, _ in amounts}) == 1
        return {'duration_ms': duration, 'cash_amount': sum(a for _, a in amounts) if comparable else None,
                'currency': currency if comparable else None}

    def snapshot(self, team_id, settings=None):
        _text(team_id, '项目组标识')
        with self.connection() as db:
            # One read transaction keeps run state and usage rows coherent.
            db.execute('BEGIN')
            team = db.execute('SELECT * FROM budget_teams WHERE team_id=?', (team_id,)).fetchone()
            runs = db.execute('SELECT * FROM budget_runs WHERE team_id=? ORDER BY started_at,run_id', (team_id,)).fetchall()
            records = db.execute('SELECT * FROM budget_usage WHERE team_id=? ORDER BY run_id,event_id', (team_id,)).fetchall()
        by_run = {}
        for record in records:
            by_run.setdefault(record['run_id'], []).append(record)
        cash, pools, details = {}, {}, []
        unknown_requests, unknown_steps, known_steps, unknown_runs = 0, 0, 0, 0
        metered_unknown_requests, metered_runs_without_usage = 0, 0

        def cash_row(currency):
            return cash.setdefault(currency, {'currency': currency, 'confirmed': None, 'estimated': None,
                                  'unknown_requests': 0, 'priced_requests': 0})

        def add_money(box, field, amount):
            box[field] = float(Decimal(str(box[field] or 0)) + Decimal(str(amount)))

        for row in runs:
            route = json.loads(row['route_json'])
            usage_rows = by_run.get(row['run_id'], [])
            usages = [json.loads(r['usage_json']) for r in usage_rows]
            usage_summary = summarize_usages(usages)
            summaries = [record for record in usages if record.get('event_kind') == 'compaction_usage']
            # Preserve the user's existing step limit. Preflight is billed but
            # does not consume additional native execution steps.
            compaction_steps = sum(record.get('purpose') != 'preflight' for record in summaries)
            if row['steps'] is None:
                unknown_steps += 1
            else:
                known_steps += row['steps'] + compaction_steps
            if not usage_rows:
                unknown_runs += 1
                # The first usage record normally arrives after launch. It is
                # missing only once this metered run has actually settled.
                if route['billing_kind'] == 'metered' and row['status'] in TERMINAL:
                    metered_runs_without_usage += 1
            if route['billing_kind'] == 'subscription':
                pool = pools.setdefault(route['account_pool'], {'account_pool': route['account_pool'], 'run_ids': [], 'records': []})
                pool['run_ids'].append(row['run_id'])
                pool['records'].extend(usages)
            for record, normalized in zip(usage_rows, usages):
                confirmed = json.loads(record['confirmed_json']) if record['confirmed_json'] else None
                if confirmed:
                    box = cash_row(confirmed['currency'])
                    add_money(box, 'confirmed', confirmed['amount'])
                    box['priced_requests'] += 1
                elif route['billing_kind'] == 'subscription':
                    # Subscription usage is not a zero-dollar cash estimate.
                    continue
                else:
                    price = route['price']
                    amount, complete = _estimate(normalized, price)
                    if price:
                        box = cash_row(price['currency'])
                        if amount is not None:
                            add_money(box, 'estimated', amount)
                            box['priced_requests'] += 1
                        if not complete:
                            box['unknown_requests'] += 1
                    if not complete:
                        unknown_requests += 1
                        if route['billing_kind'] == 'metered':
                            metered_unknown_requests += 1
            details.append({'run_id': row['run_id'], 'role': row['role'], 'route_id': route['route_id'],
                            'status': row['status'], 'steps': row['steps'], 'compaction_steps': compaction_steps, 'usage': usage_summary,
                            'handoff': handoff_usage.breakdown(summaries),
                            'billing_kind': route['billing_kind']})
        for box in cash.values():
            values = [box[k] for k in ('confirmed', 'estimated') if box[k] is not None]
            box['known_total'] = float(sum((Decimal(str(v)) for v in values), Decimal(0))) if values else None
            box['complete'] = not unknown_requests and not unknown_runs
            box['amount'] = box['known_total'] if box['complete'] else None
        subscriptions = []
        for pool in pools.values():
            subscriptions.append({'account_pool': pool['account_pool'], 'run_ids': pool['run_ids'],
                                  'usage': summarize_usages(pool['records']), 'remaining': None,
                                  'cash_attribution': None, 'note': '订阅用量单列；不能从本账本推算剩余额度或按项目折现。'})
        active = any(row['status'] not in TERMINAL for row in runs)
        end = time.time() if active else max((row['settled_at'] or row['started_at'] for row in runs), default=0)
        gaps = []
        if metered_unknown_requests:
            gaps.append(f'{metered_unknown_requests} 次按量计费请求的费用不完整')
        if metered_runs_without_usage:
            gaps.append(f'{metered_runs_without_usage} 次已结束的按量计费运行未回报用量')
        pause = bool(gaps) and (settings or {}).get('pause_on_unknown_cost') is True
        reason = ('、'.join(gaps) + '。已暂停新派发，在途任务继续。请等待费用补齐，或关闭“费用未知时暂停派发”后重新派发。') if pause else ''
        return {'team_id': team_id, 'started_at': team['started_at'] if team else None,
                'wall_seconds': max(0, end - team['started_at']) if team else 0, 'wall_includes_pauses': True,
                'cash': sorted(cash.values(), key=lambda x: x['currency']), 'subscriptions': subscriptions,
                'unknown_requests': unknown_requests, 'runs_without_usage': unknown_runs,
                'metered_unknown_requests': metered_unknown_requests,
                'metered_runs_without_usage': metered_runs_without_usage,
                'dispatch_paused': pause, 'dispatch_pause_reason': reason,
                'steps': known_steps if not unknown_steps else None, 'known_steps': known_steps,
                'runs_with_unknown_steps': unknown_steps, 'active_runs': sum(row['status'] not in TERMINAL for row in runs),
                'run_count': len(runs), 'runs': details, 'cash_is_estimate_threshold': True,
                'note': '现金按币种分别显示；未知不记零。墙钟从项目组首次运行累计，包含暂停和接续间隔。'}

    def check(self, team_id, settings):
        if not isinstance(settings, dict):
            raise TeamBudgetError('team_budget', '预算设置须为对象。')
        snapshot = self.snapshot(team_id, settings)
        reasons, warnings = [], []
        runtime = _number(settings.get('max_runtime'))
        steps = _count(settings.get('max_steps'))
        cash_limit = _number(settings.get('max_cash'))
        if runtime is not None and snapshot['wall_seconds'] >= runtime:
            reasons.append('项目组累计墙钟达到用户设置的时间预算（包含暂停）。')
        if steps is not None and snapshot['known_steps'] >= steps:
            reasons.append('负责人和成员的已记录累计步骤达到用户设置的预算。')
        if steps is not None and snapshot['runs_with_unknown_steps']:
            warnings.append('部分 CLI 的真实模型步骤未知，步骤预算无法严格控制全部调用。')
        if cash_limit is not None:
            currency = str(settings.get('cash_currency') or 'CNY').upper()
            box = next((box for box in snapshot['cash'] if box['currency'] == currency), None)
            known = box['known_total'] if box else None
            metered = any(run['billing_kind'] != 'subscription' for run in snapshot['runs'])
            if (known is not None and known >= cash_limit) or (cash_limit == 0 and metered):
                reasons.append('已确认及估算现金达到用户设置的停止阈值；在途支出可能尚未回报。')
            if snapshot['unknown_requests'] or snapshot['runs_without_usage'] or any(box['currency'] != currency for box in snapshot['cash']):
                warnings.append('存在未知费用、未回报用量或其他币种；未按零费用或默认汇率换算，现金预算不是硬限额。')
        # A dispatch hold is distinct from the watcher stop signal, which
        # cancels active workers, and must never block a coordinator's return.
        if snapshot['dispatch_paused']:
            warnings.append(snapshot['dispatch_pause_reason'])
        return {'stop': bool(reasons), 'reason': ' '.join(reasons), 'reasons': reasons,
                'dispatch_paused': snapshot['dispatch_paused'], 'dispatch_pause_reason': snapshot['dispatch_pause_reason'],
                'warnings': warnings, 'cost': snapshot, 'strict_cash_limit': False}
