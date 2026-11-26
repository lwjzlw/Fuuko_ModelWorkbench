"""Read-only cache telemetry report. Unknown measurements never become zero."""
from collections import defaultdict
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import statistics


def summarize(values):
    known = [(r, i) for r, i, _, _ in values if type(r) is int and 0 <= r <= i]
    uncached = [u for _, _, u, _ in values if type(u) is int and u >= 0]
    first = [f for _, _, _, f in values if type(f) is int and f >= 0]
    return {'samples': len(values), 'cache_reported': len(known),
            'cache_unknown': len(values) - len(known),
            'coverage': len(known) / len(values) if values else None,
            'hit_median': statistics.median(r / i for r, i in known) if known else None,
            'hit_total': sum(r for r, _ in known) / sum(i for _, i in known) if known else None,
            'zero_hit': sum(r == 0 for r, _ in known),
            'uncached_median': statistics.median(uncached) if uncached else None,
            'first_byte_median_ms': statistics.median(first) if first else None}


def collect(db_path, since='2026-10-21'):
    groups = defaultdict(lambda: defaultdict(list))
    with closing(sqlite3.connect(Path(db_path).resolve().as_uri() + '?mode=ro', uri=True)) as db:
        db.execute('PRAGMA query_only=ON')
        checkpoints = defaultdict(set)
        for mid, number, raw in db.execute('SELECT message_id, request, payload FROM message_context'):
            try:
                if json.loads(raw).get('checkpoint_details'): checkpoints[mid].add(number)
            except (ValueError, AttributeError):
                continue
        rows = db.execute('''SELECT m.provider,m.model,m.id,q.payload FROM message_requests q
            JOIN messages m ON m.id=q.message_id WHERE m.created_at>=? ORDER BY m.sequence,q.seq''', (since,))
        for provider, model, mid, raw in rows:
            try:
                event = json.loads(raw)
                performance = event.get('performance') or {}
                usage = performance.get('usage') or {}
                size = usage.get('input_tokens')
                if event.get('stage') != 'complete' or type(size) is not int or size <= 0: continue
                seq = event.get('request_seq')
                kind = 'turn_first' if seq == 1 else ('after_checkpoint' if seq in checkpoints[mid] else 'in_turn')
                groups[(provider, model)][kind].append((usage.get('cache_read_tokens'), size,
                    usage.get('uncached_input_tokens'), performance.get('first_byte_ms')))
            except (ValueError, TypeError, AttributeError):
                continue
    return [{'provider': p, 'model': m, 'groups': {kind: summarize(rows) for kind, rows in kinds.items()}}
            for (p, m), kinds in groups.items()]


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, required=True)
    parser.add_argument('--since', default='2026-10-21')
    args = parser.parse_args()
    print(json.dumps(collect(args.db, args.since), ensure_ascii=False, indent=2))
