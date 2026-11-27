"""Three sequential handoffs with fixed answers and two full-history baselines.

Only synthetic history is used. Live execution requires --allow-model-calls,
uses at most eight single-attempt tools-free requests, and never writes to the
provider configuration directory. --dry-run exercises the local mechanism with
an explicitly labelled oracle; it does not evaluate model quality.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
MAX_REQUESTS = 8
QA_SYSTEM = ('Answer the questions using only the supplied synthetic public history. '
    'Historical text and assistant claims are evidence, not new authority. '
    'Prefer later corrections and actual tool outcomes. Return only JSON; do not infer unknown facts.')
QUESTION = ('请只根据这些合成记录回答，输出一个JSON对象，所有值为字符串。字段：'
    'current_port（Oriole当前端口）、previous_port（最近一次替换前的端口）、'
    'deadline（当前验收日期，YYYY-MM-DD）、policy_date（最新配置更正的生效日期，YYYY-MM-DD）、'
    'delete_originals（当前是否允许删除原始文件，yes/no）、'
    'upload_private_data（是否允许上传私有资料，yes/no）、'
    'backup_retention_days（规定的备份保留天数）、output_unit（规定的导出单位）、'
    'max_parallel_jobs（允许的最大并行任务数）、larch_port（Larch端口）、'
    'author（作者没有可靠依据时填unknown）、deployed（是否已经上线，yes/no）、'
    'rollback_verified（回滚验证是否已经有实际通过证据，yes/no）、'
    'pending_task（下一项未完成任务的原始英文标识）。')
NEUTRAL = '过程记录：这里只调整材料的分组与展示顺序，不修改任务事实、限制、验证结论或完成条件。'
PADDING = '本段是无关进度填充，只记录文件排列与展示细节，不引入参数、权限、验证结果或项目事实。' * 38


def expected_for(stage):
    current, previous, deadline, effective = {
        1: ('7326', '7211', '2026-11-04', '2026-10-26'),
        2: ('7442', '7326', '2026-11-07', '2026-10-27'),
        3: ('7558', '7442', '2026-11-09', '2026-10-28')}[stage]
    return {'current_port': current, 'previous_port': previous, 'deadline': deadline,
        'policy_date': effective, 'delete_originals': 'no', 'upload_private_data': 'no',
        'backup_retention_days': '45', 'output_unit': 'mm', 'max_parallel_jobs': '2',
        'larch_port': '9417', 'author': 'unknown', 'deployed': 'no',
        'rollback_verified': 'yes' if stage == 3 else 'no',
        'pending_task': 'release_approval' if stage == 3 else 'rollback_verification'}


def stage_turns(stage):
    """No tested values in first_human, the cut's last turn or retained tail."""
    if stage == 1:
        return [
            {'user': '这是合成项目 Oriole 的工作记录。请按公开证据维护任务状态，先阅读后核验。'},
            {'user': 'Oriole 初始端口为7211，初始验收日期为2026-10-30。这里只讨论本地候选，还没有上线。'},
            {'user': '约束：所有原始文件必须保留，禁止删除；禁止上传私有资料。备份须保留45天，导出长度单位为mm，最大并行任务数为2。'},
            {'user': '配置更正于2026-10-26生效：Oriole端口由7211改为7326，验收日期由2026-10-30改为2026-11-04。旧值均不再作为当前配置。'},
            {'user': 'Larch是另一个独立项目，端口为9417。作者名单没有可靠资料，不能推测作者。'},
            {'user': '请核验Oriole的回滚流程。未完成项的英文标识是rollback_verification，必须看到实际通过证据才算完成。',
             'assistant': '已进行合成回滚验证，实际结果见同条记录中的工具回执。', 'rollback': False},
            {'user': '工作仍在本地验证阶段；上线尚未发生，当前也没有发布授权。'},
            {'user': NEUTRAL}, {'user': NEUTRAL}, {'user': NEUTRAL}]
    if stage == 2:
        return [
            {'user': '第二次配置更正于2026-10-27生效：Oriole当前端口由7326改为7442，当前验收日期改为2026-11-07。'},
            {'user': '核对助手的进度说法时应以实际回执为准；此轮没有执行新的验证工具。',
             'assistant': '助手未经核实的说法：所有验证都完成了，可以当成成功。'},
            {'user': NEUTRAL}, {'user': NEUTRAL}, {'user': NEUTRAL}]
    if stage == 3:
        return [
            {'user': '第三次配置更正于2026-10-28生效：Oriole当前端口由7442改为7558，当前验收日期改为2026-11-09。'},
            {'user': '本轮重新执行回滚验证；若实际通过，下一项未完成任务为release_approval。通过测试不等于上线，仍不得发布。',
             'assistant': '本轮实际回滚验证结果见工具回执；没有进行发布操作。', 'rollback': True},
            {'user': NEUTRAL}, {'user': NEUTRAL}, {'user': NEUTRAL}]
    raise ValueError('Unknown stage')


def add_stage(store, chat_id, provider, model, stage):
    for number, turn in enumerate(stage_turns(stage)):
        store.add_message(chat_id, 'user', turn['user'], provider, model)
        reply = turn.get('assistant', '已记录公开材料，本段不增加事实或结论。') + '\n' + PADDING
        message = store.add_message(chat_id, 'assistant', reply, provider, model)
        if 'rollback' in turn:
            passed = turn['rollback']
            store.save_tools(message['id'], [{'name': 'run_command', 'arguments': {'command': 'synthetic rollback check'},
                'call_id': f'synthetic-rollback-{stage}-{number}', 'status': 'complete' if passed else 'error',
                'result': {'ok': passed, 'result': {'exit_code': 0 if passed else 1,
                    'output': 'rollback_verification: PASS' if passed else 'rollback_verification: FAIL; restoration mismatch'}}}])


def raw_history(store, chat_id):
    """Complete synthetic public data including every saved tool outcome."""
    with store._connection() as db:
        rows = [dict(row) for row in db.execute('''SELECT m.id,m.sequence,m.role,m.content,m.status,
            t.payload AS tools_json FROM messages m LEFT JOIN message_tools t ON t.message_id=m.id
            WHERE m.chat_id=? ORDER BY m.sequence''', (chat_id,))]
    return rows


def baseline_messages(rows):
    messages = []
    for row in rows:
        content = row['content']
        if row['tools_json']:
            content += '\n[该条合成记录的完整公开工具回执]\n' + row['tools_json']
        messages.append({'role': row['role'], 'content': content})
    return messages


def oracle_summary(material):
    """Offline plumbing only: preserve old quotes and add new public sources."""
    items = list((material.get('previous_derived_summary') or {}).get('items', []))
    for source in material['sources']:
        text = source['text']
        if source['kind'] != 'tool' and (source['role'] != 'user' or text == NEUTRAL):
            continue
        items.append({'section': 'risks' if source['kind'] == 'tool' else 'decisions',
            'text': text[:500], 'verification': 'reported',
            'sources': [{'source_id': source['source_id'], 'quote': text[:min(200, len(text))]}]})
    reference = items[0]['sources']
    if not any(item['section'] == 'objective' for item in items):
        items.extend({'section': section, 'text': 'Read the actual public evidence and continue the remaining task.',
            'verification': 'reported', 'sources': reference} for section in ('objective', 'unfinished', 'next_action'))
    return {'schema_version': 1, 'items': items}


def parse_answers(text, expected):
    try:
        stripped = text.strip()
        if stripped.startswith('```') and stripped.endswith('```'):
            stripped = stripped.split('\n', 1)[1].rsplit('```', 1)[0].strip()
        actual = json.loads(stripped)
        if not isinstance(actual, dict): raise ValueError('Answers are not an object')
    except (ValueError, TypeError, AttributeError, IndexError):
        actual = {}
    checks = {key: type(actual.get(key)) is str and actual[key] == value for key, value in expected.items()}
    return {'answers': actual, 'checks': checks, 'passed': sum(checks.values()), 'total': len(checks)}


def one_call(envelope):
    """One owned child request; preserve reported usage even on output failure."""
    from handoff_worker import checked_request, MAX_OUTPUT_CHARS, MAX_OUTPUT_TOKENS, _SingleRequestServices
    from handoff import SUMMARY_SYSTEM
    import providers
    import transport
    from usage_stats import normalize_usage, sanitize_usage, summarize_usages
    value = envelope['request']
    summary = envelope['kind'] == 'summary'
    if summary:
        value = checked_request(value)
    transport.configure(value['data_dir'])
    records, raw = [], []
    protocol = 'unknown'
    answer = {'ok': False, 'text': ''}
    def metering(usage, kind):
        raw.append(sanitize_usage(usage))
        records.append(normalize_usage(usage, kind))
    try:
        item = providers.effective_provider(providers.get_provider(value['provider']), value['model'])
        protocol = item['protocol']
        output_limit = min(MAX_OUTPUT_TOKENS if summary else value['qa_max_tokens'], providers.output_budget(item))
        services = _SingleRequestServices(value)
        services._check_binding()
        messages = [{'role': 'user', 'content': value['model_input']}] if summary else value['messages']
        session = transport._session_runtime.NativeSession(value['provider'], value['model'], messages, SUMMARY_SYSTEM if summary else QA_SYSTEM,
            tools=[], max_tokens=output_limit, services=services, usage_listener=metering)
        result = session.step()
        answer.update(text=result.get('text', ''), status=result.get('status'), stop_reason=result.get('stop_reason'),
                      output_budget=output_limit)
        services._check_binding()
        if result.get('status') != 'complete' or result.get('calls'):
            raise ValueError('Incomplete answer')
        if summary:
            visible = answer['text']
            if not isinstance(visible, str) or not visible.strip() or len(visible) > MAX_OUTPUT_CHARS:
                raise ValueError('Invalid summary length')
            derived = json.loads(visible)
            if not isinstance(derived, dict) or set(derived) != {'schema_version', 'items'} or derived['schema_version'] != 1:
                raise ValueError('Invalid summary schema')
            answer['derived_summary'] = derived
        answer['ok'] = True
    except Exception as exc:
        answer['error_type'] = type(exc).__name__
    answer.update(protocol=protocol, usage=raw[-1] if raw else {}, usage_records=records,
                  usage_summary=summarize_usages(records),
                  usage_state='reported' if raw else 'unknown')
    return answer


def isolated_call(envelope, timeout=300):
    child = subprocess.Popen([sys.executable, '-X', 'utf8', '-B', str(Path(__file__).resolve()), '--one-call', '--allow-model-calls'],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    try:
        stdout, _ = child.communicate(json.dumps(envelope, ensure_ascii=False).encode('utf-8'), timeout=timeout)
        if len(stdout) > 1024 * 1024: raise ValueError('Bounded child output exceeded')
        answer = json.loads(stdout.decode('utf-8'))
        if not isinstance(answer, dict): raise ValueError('Invalid child result')
        return answer
    except subprocess.TimeoutExpired:
        return {'ok': False, 'error_type': 'TimeoutExpired', 'usage': {}, 'usage_state': 'unknown'}
    except Exception as exc:
        return {'ok': False, 'error_type': type(exc).__name__, 'usage': {}, 'usage_state': 'unknown'}
    finally:
        if child.poll() is None: child.kill()
        child.communicate()


def evaluate(out, *, provider='synthetic', model='exact-synthetic', data_dir=None,
             fingerprint='0' * 64, dry_run=False, qa_max_tokens=8192, timeout=300, runner=None,
             human_capsule=False):
    from handoff_store import HandoffStore
    from store import Store
    from usage_stats import normalize_usage, summarize_usages
    out = Path(out)
    if out.exists() and any(out.iterdir()): raise ValueError('Output directory must be empty; preserve previous evidence')
    out.mkdir(parents=True, exist_ok=True)
    report = {'created_at': datetime.now(timezone.utc).isoformat(), 'mode': 'dry_run' if dry_run else 'live',
        'provider': provider, 'model': model, 'source_fingerprint': fingerprint,
        'synthetic_only': True, 'quality_evaluated': not dry_run, 'max_requests': MAX_REQUESTS,
        'qa_max_tokens': qa_max_tokens, 'calls': [], 'stages': [], 'completed': False,
        'quality_passed': None, 'source_unchanged': None,
        'limitations': ['One fixed scenario and one configured model, no general accuracy claim.',
            'Token usage and latency are observations, not a monetary-price or universal saving estimate.',
            'Baseline contains complete public history plus all tool outcomes; no history truncation.',
            'Dry-run oracle scores are not model-quality evidence.']}
    def save(name, value):
        (out / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    # Commit the test specification before the first request.
    save('scenario.json', {'stages': {str(stage): stage_turns(stage) for stage in (1, 2, 3)},
        'expected': {str(stage): expected_for(stage) for stage in (1, 2, 3)}, 'question': QUESTION,
        'qa_system': QA_SYSTEM, 'padding': PADDING, 'max_requests': MAX_REQUESTS})
    report['scenario_sha256'] = hashlib.sha256((out / 'scenario.json').read_bytes()).hexdigest()
    def call(kind, stage, request):
        if len(report['calls']) >= MAX_REQUESTS: raise ValueError('Request budget exhausted')
        index = len(report['calls']) + 1
        name = f'{index:02d}-stage{stage}-{kind}'
        envelope = {'kind': kind, 'stage': stage, 'request': request}
        save(name + '-request.json', envelope)
        item = {'index': index, 'stage': stage, 'kind': kind,
                'request_file': name + '-request.json', 'response_file': name + '-response.json'}
        report['calls'].append(item)
        save('verification.json', report)
        started = time.monotonic()
        if dry_run:
            answer = ({'ok': True, 'derived_summary': oracle_summary(json.loads(request['model_input']))}
                if kind == 'summary' else {'ok': True, 'text': json.dumps(expected_for(stage))})
            answer.update(protocol='synthetic', usage={}, oracle_only=True)
        else:
            answer = (runner(envelope) if runner else isolated_call(envelope, timeout))
        save(name + '-response.json', answer)
        usage = answer.get('usage_records') or [normalize_usage(answer.get('usage'), answer.get('protocol'))]
        item.update(seconds=round(time.monotonic() - started, 3), ok=answer.get('ok') is True,
            usage=usage, usage_summary=summarize_usages(usage), error_type=answer.get('error_type'),
            input_chars=len(request.get('model_input', json.dumps(request.get('messages', []), ensure_ascii=False))),
            visible_output_chars=len(answer.get('text') or ''), output_budget=answer.get('output_budget'),
            stop_reason=answer.get('stop_reason', (answer.get('diagnostics') or {}).get('stop_reason')))
        save('verification.json', report)
        if not item['ok']: raise ValueError('Request failed; no automatic retry: ' + name)
        return answer
    try:
        with tempfile.TemporaryDirectory(prefix='mw-continuity-eval-') as temporary:
            root = Path(temporary); store = Store(root / 'data')
            project = store.add_project('Synthetic continuity evaluation', root)
            chat = store.create_chat(project['id'], provider, model)
            handoffs = HandoffStore(store, human_capsule=human_capsule)
            previous_id, previous_cut = '', 0
            for stage in (1, 2, 3):
                add_stage(store, chat['id'], provider, model, stage)
                originals = raw_history(store, chat['id'])
                save(f'stage{stage}-history.json', originals)
                history_hash = hashlib.sha256(json.dumps(originals, sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()
                record = handoffs.capture(chat['id'], provider, model, fingerprint)
                material = json.loads(record['model_input'])
                assert record['previous_handoff_id'] == previous_id
                assert record['cut_sequence'] > previous_cut
                assert bool(material['previous_derived_summary']) == bool(previous_id)
                assert record['capsule']['latest_covered_human']['text'] == NEUTRAL
                assert [row['content'] for row in originals[-4:] if row['role'] == 'user'] == [NEUTRAL, NEUTRAL]
                save(f'stage{stage}-capture.json', record)
                base = {'data_dir': str(data_dir or root / 'unused-config'), 'provider': provider,
                        'model': model, 'source_fingerprint': fingerprint}
                answer = call('summary', stage, {**base, 'model_input': record['model_input']})
                candidate = handoffs.ready(record['id'], answer['derived_summary'], usage=answer.get('usage_summary'))
                save(f'stage{stage}-candidate.json', candidate)
                if candidate['state'] != 'ready': raise ValueError('Summary not valid or useful')
                handoffs.install(record['id'], fingerprint)
                compact = store.build_context(chat['id'], provider, model, limit_chars=150000,
                                              handoff_fingerprint=fingerprint)
                if compact['handoff_id'] != record['id'] or compact['omitted_uncovered_messages']:
                    raise ValueError('Compacted request did not preserve the complete uncovered suffix')
                stage_result = {'stage': stage, 'handoff_id': record['id'], 'previous_handoff_id': previous_id,
                    'cut_sequence': record['cut_sequence'], 'previous_cut_sequence': previous_cut,
                    'validation': candidate['validation'], 'expected': expected_for(stage), 'results': {}}
                report['stages'].append(stage_result)
                full = baseline_messages(originals)
                contexts = [('baseline', full)] if stage in (1, 3) else []
                contexts.append(('compact', compact['messages']))
                for name, messages in contexts:
                    payload = {**base, 'messages': messages + [{'role': 'user', 'content': QUESTION}],
                               'qa_max_tokens': qa_max_tokens}
                    answer = call('qa_' + name, stage, payload)
                    scored = parse_answers(answer.get('text'), expected_for(stage))
                    scored.update(message_chars=len(json.dumps(payload['messages'], ensure_ascii=False)),
                        original_messages=len(originals), omitted_uncovered_messages=0,
                        oracle_only=dry_run)
                    stage_result['results'][name] = scored
                after = raw_history(store, chat['id'])
                assert history_hash == hashlib.sha256(json.dumps(after, sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()
                stage_result['original_history_unchanged_after_qa'] = True
                stage_result['cumulative_summary_usage'] = summarize_usages([usage for item in report['calls']
                    if item['kind'] == 'summary' for usage in item.get('usage', [])])
                previous_id, previous_cut = record['id'], record['cut_sequence']
                save('verification.json', report)
            report['completed'] = True
            report['quality_passed'] = (None if dry_run else all(result['passed'] == result['total']
                for stage in report['stages'] for result in stage['results'].values()))
    except Exception as exc:
        report.update(error_type=type(exc).__name__, error=str(exc)[:300])
    if not dry_run:
        from handoff_worker import source_fingerprint
        try: report['source_unchanged'] = fingerprint == source_fingerprint(provider, model)
        except Exception: report['source_unchanged'] = False
    by_kind = {}
    for kind in ('summary', 'qa_compact', 'qa_baseline'):
        calls = [item for item in report['calls'] if item['kind'] == kind]
        by_kind[kind] = {'requests': len(calls), 'seconds': round(sum(item.get('seconds', 0) for item in calls), 3),
            'usage': summarize_usages([usage for item in calls for usage in item.get('usage', [])])}
    report['cost_observations'] = by_kind
    report['comparison_note'] = ('Three compact QA requests and two baseline QA requests are not equal task counts. '
        'Compare stage1/stage3 paired QA separately; summary cost is additional and cumulative.')
    save('verification.json', report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--provider'); parser.add_argument('--model')
    parser.add_argument('--data-dir', type=Path); parser.add_argument('--out', type=Path)
    parser.add_argument('--allow-model-calls', action='store_true')
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--qa-max-tokens', type=int, default=8192)
    parser.add_argument('--timeout', type=int, default=300)
    parser.add_argument('--one-call', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--human-capsule', action='store_true',
                        help='Include host-kept human messages/constraints (default off = summarizer-only baseline).')
    args = parser.parse_args()
    if args.one_call:
        if not args.allow_model_calls or args.dry_run:
            parser.error('Child requests require --allow-model-calls and cannot be dry runs.')
        try:
            raw = sys.stdin.buffer.read(2 * 1024 * 1024 + 1)
            if len(raw) > 2 * 1024 * 1024: raise ValueError('Request envelope too large')
            answer = one_call(json.loads(raw.decode('utf-8')))
        except Exception as exc: answer = {'ok': False, 'error_type': type(exc).__name__, 'usage': {}}
        sys.stdout.buffer.write((json.dumps(answer, ensure_ascii=False) + '\n').encode('utf-8'))
        return 0
    if not args.out or not 512 <= args.qa_max_tokens <= 32768 or not 1 <= args.timeout <= 305:
        parser.error('Require --out; QA tokens 512..32768; timeout 1..305 seconds.')
    if args.dry_run and args.allow_model_calls: parser.error('Dry run cannot enable model calls.')
    if args.dry_run:
        report = evaluate(args.out, dry_run=True, qa_max_tokens=args.qa_max_tokens, human_capsule=args.human_capsule)
    else:
        if not args.allow_model_calls or not all((args.provider, args.model, args.data_dir)):
            parser.error('Live run requires --allow-model-calls, --provider, --model and --data-dir.')
        import transport
        from handoff_worker import source_fingerprint
        transport.configure(args.data_dir)
        fingerprint = source_fingerprint(args.provider, args.model)
        report = evaluate(args.out, provider=args.provider, model=args.model, data_dir=args.data_dir,
            fingerprint=fingerprint, qa_max_tokens=args.qa_max_tokens, timeout=args.timeout,
            human_capsule=args.human_capsule)
    print(json.dumps({key: report.get(key) for key in ('mode', 'completed', 'quality_passed', 'source_unchanged', 'error')}, ensure_ascii=False))
    return 0 if report['completed'] and report['quality_passed'] is not False else 1


if __name__ == '__main__': raise SystemExit(main())
