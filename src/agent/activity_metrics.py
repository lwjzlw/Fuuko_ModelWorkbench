"""Content-free wall time for disjoint worker phases; nested HTTP timing is separate."""
from contextlib import contextmanager
from datetime import datetime, timezone
import sys
import time

KINDS = ('model_step', 'tool_batch', 'user_wait')
COUNTERS = ('tool_count', 'checkpoint_count', 'readback_calls', 'readback_chars')


def clean_event(event):
    if not isinstance(event, dict) or event.get('kind') not in KINDS:
        raise ValueError('执行计量阶段无效。')
    clean = {'kind': event['kind']}
    for key, low, high in (('seq', 1, 50000), ('step', 1, 1024), ('elapsed_ms', 0, 10**12)):
        value = event.get(key)
        if type(value) is not int or not low <= value <= high:
            raise ValueError('执行计量计数无效。')
        clean[key] = value
    if event.get('status') not in ('complete', 'error'):
        raise ValueError('执行计量状态无效。')
    clean['status'] = event['status']
    stamp = event.get('timestamp')
    if not isinstance(stamp, str) or len(stamp) > 40:
        raise ValueError('执行计量时间无效。')
    parsed = datetime.fromisoformat(stamp.replace('Z', '+00:00'))
    if parsed.utcoffset() is None or parsed.utcoffset().total_seconds() != 0:
        raise ValueError('执行计量须使用 UTC 时间。')
    clean['timestamp'] = parsed.isoformat()
    for key in COUNTERS:
        value = event.get(key)
        if type(value) is int and 0 <= value <= 10**12:
            clean[key] = value
    return clean


def summarize(records):
    if not records:
        return None
    unique = {row['seq']: row for row in records}
    records = [unique[key] for key in sorted(unique)]
    return {'events': len(records),
            'elapsed_ms': {kind: sum(row['elapsed_ms'] for row in records if row['kind'] == kind) for kind in KINDS},
            'errors': sum(row['status'] == 'error' for row in records),
            'readback_calls': sum(row.get('readback_calls', 0) for row in records),
            'readback_chars': sum(row.get('readback_chars', 0) for row in records),
            'last': records[-1], 'recent': records[-20:]}


class Recorder:
    def __init__(self, sink, clock=time.monotonic):
        self.sink, self.clock, self.seq = sink, clock, 0

    @contextmanager
    def measure(self, kind, step, **counts):
        started = self.clock()
        try:
            yield counts
        finally:
            self.seq += 1
            event = dict(counts, kind=kind, step=step, seq=self.seq,
                         elapsed_ms=max(0, round((self.clock() - started) * 1000)),
                         status='error' if sys.exc_info()[0] else 'complete',
                         timestamp=datetime.now(timezone.utc).isoformat())
            try:
                self.sink(clean_event(event))
            except Exception:
                pass  # Optional metering cannot mask an execution failure.
