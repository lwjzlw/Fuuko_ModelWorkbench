"""Offline worker for the reasoning-effort UI test: records the received level, no network."""
import json
from pathlib import Path
import sys

request = json.load(sys.stdin)
record = Path(request['data_dir']) / 'effort-requests.jsonl'
with record.open('a', encoding='utf-8') as handle:
    handle.write(json.dumps({'provider': request['provider'], 'model': request['model'],
                             'effort': request.get('effort', '')}, ensure_ascii=False) + '\n')
if request.get('effort'):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import mw_paths  # noqa: E402,F401  (module folders under src/)
    import reasoning_effort
    reasoning_effort.record(request['data_dir'], request['provider'], request['model'], request['effort'],
                            {'ok': True, 'usage': {}}, origin='actual_use')
print(json.dumps({'type': 'result', 'text': '离线：已收到。', 'usage': {}}, ensure_ascii=False), flush=True)
