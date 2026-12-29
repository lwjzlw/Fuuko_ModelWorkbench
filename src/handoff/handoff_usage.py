"""Per-run summary breakdown. Records are a subset of ordinary ledger totals."""
from usage_stats import summarize_usages


def mark_summary(record, event):
    """Keep only safe counters. The full handoff stays in its own store."""
    record['purpose'] = 'preflight' if event.get('stage') == 'preflight' else 'runtime_compaction'
    duration = event.get('elapsed_ms')
    if type(duration) is int and 0 <= duration <= 2**53 - 1:
        record['elapsed_ms'] = duration
    if record['purpose'] == 'preflight' and type(event.get('installed')) is bool:
        record['installed'] = event['installed']


def breakdown(records):
    if not records:
        return None
    preflight = [r for r in records if r.get('purpose') == 'preflight']
    durations = [r['elapsed_ms'] for r in records if r.get('elapsed_ms') is not None]
    return dict(preflight_attempts=len(preflight),
                preflight_segments=sum(r.get('installed') is True for r in preflight),
                runtime_attempts=len(records) - len(preflight),
                elapsed_ms=sum(durations) if len(durations) == len(records) else None,
                timed_attempts=len(durations), known_ms=sum(durations) if durations else None,
                usage=summarize_usages(records))
