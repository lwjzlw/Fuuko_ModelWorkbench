"""Summarize persisted numeric telemetry with a read-only SQLite snapshot.

No messages, tool arguments/results or native protocol bodies are selected.
Missing measurements remain unknown. Ratios calibrate observation only; they
never relax the conservative request budget or estimate provider charges.
"""
import argparse
import collections
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import statistics
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from activity_metrics import clean_event as clean_activity, summarize as activity_summary
from request_timeline import clean_event as clean_request
from request_performance import NUMERIC_FIELDS


def distribution(values):
    values = sorted(v for v in values if isinstance(v, (int, float)) and not isinstance(v, bool))
    if not values:
        return {'reported': 0, 'median': None, 'p90': None, 'max': None}
    return {'reported': len(values), 'median': statistics.median(values),
            'p90': values[max(0, (len(values)*9+9)//10-1)], 'max': values[-1]}


def summarize_turn(row, requests, contexts, activities):
    attempts = {}
    for event in requests:
        if event['stage'] in ('complete', 'error'):
            attempts[(event['request_seq'], event['attempt'])] = event
    starts = {(e['request_seq'], e['attempt']) for e in requests if e['stage'] == 'start'}
    calibration = []
    for event in attempts.values():
        usage = event.get('performance', {}).get('usage', {})
        context = contexts.get(event['request_seq'], {})
        actual, estimate, chars = usage.get('input_tokens'), context.get('input_token_estimate'), context.get('request_chars')
        if (context.get('request_seq') == event['request_seq'] and type(actual) is int and actual > 0
                and type(estimate) is int and estimate > 0 and type(chars) is int and chars > 0):
            calibration.append({'request_seq': event['request_seq'], 'attempt': event['attempt'],
                                'reported_input_tokens': actual, 'estimate': estimate, 'chars': chars,
                                'reported_to_estimate': actual/estimate, 'reported_per_char': actual/chars})
    observed = bool(requests)
    return {**dict(row), 'request_telemetry_observed': observed,
            'requests': len({e['request_seq'] for e in requests}) if observed else None,
            'attempts': len(starts) if observed else None,
            'missing_terminal': len(starts-attempts.keys()) if observed else None,
            'failed_attempts': sum(e['stage'] == 'error' for e in attempts.values()) if observed else None,
            'request_elapsed_ms': sum(e['elapsed_ms'] for e in attempts.values()) if attempts else None,
            'performance_ms': {key: distribution([e.get('performance', {}).get(key) for e in attempts.values()])
                               for key in sorted(NUMERIC_FIELDS) if key.endswith('_ms')},
            'activity': activity_summary(activities),
            'checkpoints': [c['checkpoint_details'] for c in contexts.values() if c.get('checkpoint_details')],
            'calibration': calibration,
            'error_reasons': dict(collections.Counter(e.get('diagnostics', {}).get('reason', 'unknown')
                for e in attempts.values() if e['stage'] == 'error'))}


def collect(db_path, created_after='', limit=1000):
    turns = []
    with closing(sqlite3.connect(Path(db_path).resolve().as_uri()+'?mode=ro', uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        rows = db.execute('''SELECT id,sequence,provider,model,status,created_at,updated_at FROM messages
            WHERE role='assistant' AND created_at>=? ORDER BY sequence DESC LIMIT ?''', (created_after, limit)).fetchall()
        for row in reversed(rows):
            requests, contexts, activities = [], {}, []
            if 'message_requests' in tables:
                for raw in db.execute('SELECT payload FROM message_requests WHERE message_id=? ORDER BY seq', (row['id'],)):
                    try: requests.append(clean_request(json.loads(raw[0])))
                    except (ValueError, TypeError): pass
            if 'message_context' in tables:
                for number, raw in db.execute('SELECT request,payload FROM message_context WHERE message_id=? ORDER BY request', (row['id'],)):
                    try:
                        value = json.loads(raw)
                        if not isinstance(value, dict):
                            continue
                        # Only selected sizes and fixed checkpoint fields, never arbitrary JSON.
                        from request_performance import clean_checkpoint_details
                        context = {key: value[key] for key in ('request_seq', 'request_chars', 'input_token_estimate')
                                   if type(value.get(key)) is int and value[key] >= 0}
                        details = clean_checkpoint_details(value.get('checkpoint_details'))
                        if details: context['checkpoint_details'] = details
                        contexts[number] = context
                    except (ValueError, TypeError): pass
            if 'message_activity' in tables:
                for raw in db.execute('SELECT payload FROM message_activity WHERE message_id=? ORDER BY seq', (row['id'],)):
                    try: activities.append(clean_activity(json.loads(raw[0])))
                    except (ValueError, TypeError): pass
            turns.append(summarize_turn(row, requests, contexts, activities))
        db.rollback()
    grouped = collections.defaultdict(list)
    for turn in turns:
        grouped[(turn['provider'], turn['model'])].extend(turn['calibration'])
    return {'schema_version': 1, 'created_at': datetime.now(timezone.utc).isoformat(),
            'mode': 'read_only_persisted_telemetry', 'requested_limit': limit, 'created_after': created_after,
            'turns': turns, 'summary': {'turns': len(turns),
                'statuses': dict(collections.Counter(t['status'] for t in turns)),
                'attempts': sum(t['attempts'] or 0 for t in turns) if any(t['request_telemetry_observed'] for t in turns) else None,
                'failed_attempts': sum(t['failed_attempts'] or 0 for t in turns) if any(t['request_telemetry_observed'] for t in turns) else None,
                'turns_with_request_telemetry': sum(t['request_telemetry_observed'] for t in turns),
                'request_coverage_complete': all(t['request_telemetry_observed'] for t in turns),
                'turns_with_activity': sum(t['activity'] is not None for t in turns)},
            'calibration_by_model': [{'provider': p, 'model': m, 'samples': len(values),
                'reported_to_estimate': distribution([v['reported_to_estimate'] for v in values]),
                'reported_per_char': distribution([v['reported_per_char'] for v in values])} for (p,m), values in grouped.items()],
            'notes': ['All selected final statuses retained; request/attempt sums cover observed telemetry only.',
                'Missing counters are unknown; no billing or speedup inference.',
                'model_step contains HTTP/prepare/retry time: nested durations must not be added.',
                'Calibration uses per-attempt reported usage only; no order-based guess for older records.',
                'Native traces, message bodies and tool output were not read.']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, required=True)
    parser.add_argument('--created-after', default='')
    parser.add_argument('--limit', type=int, default=1000)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if not 1 <= args.limit <= 10000: parser.error('--limit must be 1..10000')
    if args.output.exists(): parser.error('output exists; preserve the previous report')
    report = collect(args.db, args.created_after, args.limit)
    with args.output.open('x', encoding='utf-8') as handle:
        json.dump(report, handle, ensure_ascii=False, indent=2)
        handle.write('\n')
    print(json.dumps(report['summary'], ensure_ascii=False))


if __name__ == '__main__':
    main()
