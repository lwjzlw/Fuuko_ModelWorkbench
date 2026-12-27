"""T2: per-tool usage report from the workbench history, read-only.

Counts calls, failures, error codes and result size per tool (and per plugin
bucket), optionally filtered by date / provider. Only tool names, statuses,
error codes and character counts leave the database: arguments and result
text are measured, never copied into the report.

    python -B scripts/tool_usage_report.py --db path/to/workbench.sqlite3 \
        --created-after 2026-10-20 --output work/tool-usage.json
"""
from __future__ import annotations

import argparse
import collections
from contextlib import closing
from datetime import datetime, timezone
import importlib
import json
from pathlib import Path
import re
import sqlite3
import statistics
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)

CODE = re.compile(r'^[a-z][a-z0-9_]{0,39}$')   # only fixed identifiers, never free text


def _distribution(values):
    values = sorted(values)
    if not values:
        return {'n': 0, 'median': None, 'p90': None, 'max': None, 'sum': 0}
    return {'n': len(values), 'median': statistics.median(values),
            'p90': values[max(0, (len(values) * 9 + 9) // 10 - 1)], 'max': values[-1], 'sum': sum(values)}


def _tool_registry():
    """Read trusted source definitions, never settings, runtime tools or arguments."""
    from native_tools import SCHEMAS
    from toolbox import ENTRY_TOOLS, EXTENSION_TOOLS
    from work_plugins import CATALOG
    packs = {row['name']: ('extensions' if row['name'] in EXTENSION_TOOLS else
                           'toolbox' if row['name'] in ENTRY_TOOLS else 'core') for row in SCHEMAS}
    for pack in CATALOG:
        try:
            module = importlib.import_module(pack['module'])
        except ModuleNotFoundError as exc:
            if exc.name != pack['module']:
                raise
            continue
        # Optional integrations can retain a catalog entry with no installed
        # definitions. Treat their wire names as unknown, never infer from history.
        for spec in module.SPECS.get(pack['id'], ()):
            packs[spec['name']] = pack['id']
    packs.update({name: 'core' for name in ('ask_user', 'report_progress', 'user_followup')})
    return packs


def _identity(entry, packs):
    """Keep wire identity but group valid toolbox calls by their logical tool."""
    raw = entry['name']
    wire = raw if raw in packs else 'unknown_tool'
    tool = wire
    arguments = entry.get('arguments')
    if (wire == 'toolbox_call' and isinstance(arguments, dict)
            and set(arguments) == {'tool', 'arguments'} and isinstance(arguments['arguments'], dict)):
        inner = arguments.get('tool')
        if isinstance(inner, str) and packs.get(inner) not in (None, 'core', 'toolbox'):
            tool = inner
    return tool, packs.get(tool, 'unknown'), wire


def _business_result(entry, tool, pack):
    payload = entry.get('result')
    output = payload.get('result') if isinstance(payload, dict) else None
    if entry['name'] == 'toolbox_call':
        # Only the known, one-level wrapper is transparent. Do not interpret
        # arbitrary fetched content containing isError/exit_code as status.
        if (tool == 'toolbox_call' or not isinstance(output, dict)
                or output.get('tool') != tool or output.get('pack') != pack):
            return None
        output = output.get('result')
    return output if isinstance(output, dict) else None


def _failed(entry, output):
    result = entry.get('result')
    return (entry.get('status') == 'error' or (isinstance(result, dict) and result.get('ok') is False)
            or (isinstance(output, dict) and bool(output.get('timed_out')
                or output.get('exit_code', 0) != 0 or output.get('isError'))))


def _error_code(entry, output):
    result = entry.get('result')
    error = result.get('error') if isinstance(result, dict) else None
    code = error.get('code') if isinstance(error, dict) else None
    if isinstance(code, str) and CODE.fullmatch(code):
        return code
    if isinstance(output, dict) and output.get('timed_out') is True:
        return 'timed_out'
    if isinstance(output, dict) and type(output.get('exit_code')) is int and output['exit_code'] != 0:
        return 'exit_nonzero'   # run_command finished but the script failed: not a tool fault
    if isinstance(output, dict) and output.get('isError'):
        return 'mcp_error'
    return 'unknown'


def collect(db_path, created_after='', provider=''):
    packs = _tool_registry()
    tools = collections.defaultdict(lambda: {'calls': 0, 'failed': 0, 'codes': collections.Counter(),
                                             'result_chars': [], 'argument_chars': [],
                                             'wire_tools': collections.Counter()})
    turns, turn_chars = 0, []
    with closing(sqlite3.connect(Path(db_path).resolve().as_uri() + '?mode=ro', uri=True)) as db:
        db.execute('PRAGMA query_only=ON')
        query = ('SELECT t.payload FROM message_tools t JOIN messages m ON m.id=t.message_id '
                 'WHERE m.created_at>=?' + (' AND m.provider=?' if provider else '') + ' ORDER BY m.sequence')
        for (raw,) in db.execute(query, (created_after, provider) if provider else (created_after,)):
            try:
                entries = json.loads(raw)
            except (TypeError, ValueError):
                continue
            if not isinstance(entries, list):
                continue
            turns += 1
            total = 0
            for entry in entries:
                if not isinstance(entry, dict) or not isinstance(entry.get('name'), str):
                    continue
                name, pack, wire = _identity(entry, packs)
                row = tools[name]
                row['calls'] += 1
                row['wire_tools'][wire] += 1
                output = _business_result(entry, name, pack)
                if _failed(entry, output):
                    row['failed'] += 1
                    row['codes'][_error_code(entry, output)] += 1
                size = len(json.dumps(entry.get('result'), ensure_ascii=False))
                row['result_chars'].append(size)
                row['argument_chars'].append(len(json.dumps(entry.get('arguments'), ensure_ascii=False)))
                total += size
            turn_chars.append(total)
    all_chars = sum(sum(r['result_chars']) for r in tools.values()) or 1
    report = []
    for name, row in sorted(tools.items(), key=lambda item: -sum(item[1]['result_chars'])):
        report.append({'tool': name, 'pack': packs.get(name, 'unknown'),
                       'wire_tools': dict(row['wire_tools']), 'calls': row['calls'], 'failed': row['failed'],
                       'failure_rate': round(row['failed'] / row['calls'], 3),
                       'error_codes': dict(row['codes'].most_common(8)),
                       'result_chars': _distribution(row['result_chars']),
                       'result_share': round(sum(row['result_chars']) / all_chars, 3),
                       'argument_chars': _distribution(row['argument_chars'])})
    return {'schema_version': 2, 'created_at': datetime.now(timezone.utc).isoformat(),
            'created_after': created_after, 'provider': provider or None,
            'summary': {'turns_with_tools': turns, 'calls': sum(r['calls'] for r in report),
                        'failed': sum(r['failed'] for r in report), 'distinct_tools': len(report),
                        'result_chars_per_turn': _distribution(turn_chars)},
            'tools': report,
            'notes': ['result_chars 是保存到历史的工具结果 JSON 长度，模型实际收到的可能因预览或续接更短。',
                      '只统计名称、状态、错误码和字符数；未复制参数或结果内容。',
                      'tool/pack 按可信工具目录解析；wire_tools 保留直接调用或 toolbox_call 的次数，未知名称不回显。',
                      '旧 toolbox_call 的业务失败按已知结果包装补计；不改写历史，JSON 字符数仍含原保存包装。',
                      '旧记录可能缺少错误码，记为 unknown。']}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--db', type=Path, required=True)
    parser.add_argument('--created-after', default='')
    parser.add_argument('--provider', default='')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    report = collect(args.db, args.created_after, args.provider)
    if args.output:
        if args.output.exists():
            parser.error('output exists; preserve the previous report')
        with args.output.open('x', encoding='utf-8') as handle:
            json.dump(report, handle, ensure_ascii=False, indent=1)
            handle.write('\n')
    print(json.dumps(report['summary'], ensure_ascii=False))
    for row in report['tools'][:25]:
        print('{tool:24} calls={calls:5} failed={failed:4} rate={failure_rate:.3f} share={result_share:.3f} '
              'median={m}'.format(m=row['result_chars']['median'], **row))


if __name__ == '__main__':
    main()
