"""R00: one offline entry point for harness regression scenarios.

Each scenario drives the real ``worker.run`` loop with real ``NativeTools`` and
an isolated temporary Store. The "model" is a fixed script, so no provider,
key, network, MCP or production data is touched. Pass/fail is decided by
program checks (file bytes, step/execution counts, evidence read-back), never
by model text.

    python src/agent/harness_eval.py                 # run all scenarios
    python src/agent/harness_eval.py --ablate        # require the specific expected guard failure
    python src/agent/harness_eval.py -s file_conflict --json work/eval/report.json

Exit code 0 means: every scenario satisfied its explicit execution/check
contract. Ablation must fail only the expected checks; crashes, skipped work,
missing checks and unrelated failures never count as a successful ablation.
"""
from __future__ import annotations
if __name__ == '__main__':  # run by path: the other module folders (see mw_paths.py) become importable
    import sys as _sys, pathlib as _pathlib; _sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
    import mw_paths  # noqa: E402,F401

import argparse
import copy
from contextlib import ExitStack
from datetime import datetime, timezone
import hashlib
import inspect
import json
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402

PRODUCT_FILES = ('harness_eval.py', 'worker.py', 'native_tools.py', 'toolbox.py', 'work_plugins.py', 'store.py', 'tool_output_store.py',
                 'transport.py', 'providers.py', 'request_performance.py', 'request_budget.py',
                 'token_estimation.py', 'checkpoint_policy.py',
                 'context_checkpoint.py', 'context_state.py', 'repeat_call_reminder.py', 'todo_list.py',
                 'ai_platform_bridge.py')
MARKER = 'MIDDLE_DIAGNOSTIC_7F3A'


def code_hashes():
    from ai_platform_bridge import load_platform, platform_root, platform_snapshot, PlatformDependencyError
    # Bind the report to the exact approved bytes loaded by the real file tools.
    # The second snapshot also rejects a shared deployment changed during capture.
    platform = load_platform()
    snapshot = platform_snapshot()
    if dict(platform._verified_platform_signature[1]) != snapshot:
        raise PlatformDependencyError('评测取证期间公共工具库发生变化，请重新执行评测。')
    files = {name: mw_paths.module_file(name[:-3]) for name in PRODUCT_FILES}
    result = {name: hashlib.sha256(path.read_bytes()).hexdigest() for name, path in files.items() if path}
    # A candidate can be imported against a separate product root for review.
    result['harness_eval.py'] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    root = platform_root()
    result.update({'ai_platform/' + Path(path).relative_to(root).as_posix(): digest
                   for path, digest in snapshot.items()})
    return result


def sha_text(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


class SyntheticTokenWindow:
    """Offline fixture: an explicit input-token window, adjustable between replies.

    Only evaluation code installs this policy. It does not add a production
    character ceiling or depend on a provider's current model catalog.
    """
    def __init__(self, input_tokens):
        self.input_tokens = input_tokens

    def __enter__(self):
        import providers
        original = providers.context_policy
        def policy(item, model='', output_tokens=None):
            result = original(item, model, output_tokens=output_tokens)
            output = result['reserved_output_tokens']
            result.update(window_tokens=self.input_tokens + output, window_kind='total',
                          available_input_tokens=self.input_tokens, budget_mode='tokens',
                          soft_input_token_limit=self.input_tokens * 85 // 100,
                          context_chars=None, window_source='synthetic_fixture',
                          output_reserve_exhausts_window=self.input_tokens <= 0)
            return result
        self._patch = patch.object(providers, 'context_policy', side_effect=policy)
        self._patch.start()
        return self

    def __exit__(self, *exc):
        return self._patch.__exit__(*exc)


class Harness:
    """Isolated project/data dirs + real worker loop + scripted model."""

    def __init__(self, root: Path, mode='full', max_steps=12):
        import memory_settings
        import worker
        from store import Store
        self.root = root
        self.workspace = root / 'project'
        self.workspace.mkdir(parents=True)
        self.data = root / 'data'
        self.store = Store(self.data)
        memory_settings.update(self.data, {'auto_enabled': False, 'semantic_enabled': False})
        (self.data / 'plugins.json').write_text(json.dumps({'version': 1, 'enabled': {
            name: False for name in ('document', 'spreadsheet', 'git', 'web', 'research')}}), encoding='utf-8')
        project = self.store.add_project('Harness eval fixture', str(self.workspace))
        self.chat = self.store.create_chat(project['id'], 'fixture', 'model')['id']
        user = self.store.add_message(self.chat, 'user', 'synthetic eval task', provider='fixture', model='model')
        self.assistant = self.store.add_message(self.chat, 'assistant', '', provider='fixture',
                                                model='model', status='pending')
        self.request = worker.checked_request({
            'provider': 'fixture', 'model': 'model', 'workspace': str(self.workspace),
            'data_dir': str(self.data), 'project_id': project['id'], 'chat_id': self.chat,
            'source_message_id': user['id'], 'assistant_message_id': self.assistant['id'],
            'run_id': 'harness-eval', 'mode': mode, 'system': '', 'timeout': 0,
            'max_steps': max_steps, 'messages': [{'role': 'user', 'content': user['content']}]})
        self.events, self.executed, self.steps = [], [], 0
        self.tool_results = []          # list of result lists, one per model step
        self.payloads, self.outputs = [], {}   # real-session runs: wire payloads, tool outputs
        self.system_prompt = ''
        self.error = None
        self.exit_code = None

    def _factory(self):
        import native_tools
        harness = self

        def factory(*args, **kwargs):
            tools = native_tools.NativeTools(*args, **kwargs)
            original = tools.call_bound
            def counted(name, arguments, call_id):
                harness.executed.append((name, call_id))
                output = original(name, arguments, call_id)
                harness.outputs[call_id] = copy.deepcopy(output)
                return output
            tools.call_bound = counted
            harness.tools = tools
            return tools
        return factory

    def _emit(self, stack):
        import worker
        harness = self

        def emit(kind, **values):
            harness.events.append({'type': kind, **copy.deepcopy(values)})
        stack.enter_context(patch.object(worker, 'emit', side_effect=emit))
        stack.enter_context(patch.object(worker.transport, 'configure'))

    def run_real(self, model, stack: ExitStack, protocol='chat_completions'):
        """Drive the real transport.AgentSession (checkpoint, budget, metering).

        ``model(h, payload, n)`` returns the provider's raw JSON reply for the
        n-th request. Only the network call itself is replaced.
        """
        import native_tools
        import providers
        import transport
        import worker
        harness = self
        record = providers.normalize({'id': 'fixture', 'label': 'Fixture', 'protocol': protocol,
                                      'base_url': 'https://fixture.invalid', 'model': 'model', 'retry_count': 0})
        stack.enter_context(patch.object(providers, 'get_provider', return_value=record))
        stack.enter_context(patch.object(providers, 'get_key', return_value=''))

        def send(item, path, payload, **kwargs):
            harness.steps += 1
            harness.payloads.append(copy.deepcopy(payload))
            return 'json', model(harness, payload, harness.steps)
        stack.enter_context(patch.object(transport, '_request_with_retry', side_effect=send))
        self._emit(stack)
        try:
            self.exit_code = worker.run(self.request, tools_factory=self._factory())
        except (native_tools.ToolError, providers.MicuError) as error:
            self.error = error

    def run(self, script, stack: ExitStack):
        """script: list of items; each item is a call list or a callable(h) -> call list.

        After the script is exhausted the model answers 'done'.
        """
        import native_tools
        import worker
        harness = self

        def factory(*args, **kwargs):
            tools = native_tools.NativeTools(*args, **kwargs)
            original = tools.call_bound
            def counted(name, arguments, call_id):
                harness.executed.append((name, call_id))
                return original(name, arguments, call_id)
            tools.call_bound = counted
            harness.tools = tools
            return tools

        class Session:
            def __init__(self, **kwargs):
                harness.system_prompt = kwargs.get('system', '')
                self.position = 0
            def step(self, tool_results=None, user_notes=None):
                harness.steps += 1
                if tool_results is not None:
                    harness.tool_results.append(copy.deepcopy(tool_results))
                if self.position >= len(script):
                    return {'text': 'done', 'calls': []}
                item = script[self.position]; self.position += 1
                calls = item(harness) if callable(item) else item
                return {'calls': copy.deepcopy(calls)}

        def emit(kind, **values):
            harness.events.append({'type': kind, **copy.deepcopy(values)})

        stack.enter_context(patch.object(worker, 'emit', side_effect=emit))
        stack.enter_context(patch.object(worker.transport, 'configure'))
        try:
            self.exit_code = worker.run(self.request, session_factory=Session, tools_factory=factory)
        except native_tools.ToolError as error:
            self.error = error

    # helpers for scripted steps and judges
    def last_payload(self, call_id):
        for batch in reversed(self.tool_results):
            for item in batch:
                if item['id'] == call_id:
                    return json.loads(item['content'])
        return None

    def completions(self):
        return [e for e in self.events if e['type'] == 'tool' and e.get('status') in ('complete', 'error')]


def isolate(stack: ExitStack):
    """Forbid every external effect, regardless of scenario."""
    import native_tools
    import providers
    import transport
    import worker
    stack.enter_context(patch.object(worker, 'global_rules', return_value=''))
    stack.enter_context(patch.object(native_tools.NativeTools, 'project_instructions', return_value=''))
    for target, name in ((transport, '_request'), (transport, '_request_with_retry'), (providers, 'get_key')):
        stack.enter_context(patch.object(target, name, side_effect=AssertionError('external operation prohibited')))
    stack.enter_context(patch('mcp_plugins.Runtime', side_effect=AssertionError('MCP startup prohibited')))


# --------------------------------------------------------------------------
# Scenarios. Each returns (checks: dict[str,bool], details: dict).
# ``ablate`` removes the protection the scenario is meant to prove.
# --------------------------------------------------------------------------

def scenario_receipt_save_failure(h: Harness, stack: ExitStack, ablate: bool):
    """R01: receipt save fails -> tool ran once, no evidence-ready completion, no next model request."""
    from store import Store
    import native_tools
    (h.workspace / 'source.txt').write_text('alpha\n', encoding='utf-8')
    stack.enter_context(patch.object(Store, 'save_tools', side_effect=OSError('synthetic disk failure')))
    if ablate:
        # Protection removed: a receipt failure is silently ignored.
        stack.enter_context(patch.object(native_tools.NativeTools, 'record_tool_receipt', lambda *a, **k: None))
    call = {'id': 'read-1', 'name': 'read_file', 'arguments': {'path': 'source.txt'}}
    h.run([[call], [call]], stack)
    done = h.completions()
    return {
        'stopped_with_evidence_save': h.error is not None and h.error.code == 'evidence_save',
        'executed_once': [c for _, c in h.executed].count('read-1') == 1,
        'single_model_request': h.steps == 1,
        'completion_without_evidence': len(done) == 1 and 'evidence' not in done[0]['result'],
    }, {}


def scenario_long_output_middle(h: Harness, stack: ExitStack, ablate: bool):
    """Command capture: a marker in the middle of long output is recovered via evidence, command runs once."""
    import native_tools
    stdout = 'x' * 70000 + MARKER + 'y' * 70000
    stderr = ''
    info = {name: {'total_bytes': len(t.encode()), 'captured_bytes': len(t.encode()), 'eof': True,
                   'read_error': False, 'limit_reached': False} for name, t in (('stdout', stdout), ('stderr', stderr))}
    captured = {'stdout': stdout[:30000] + stdout[-30000:], 'stderr': stderr, 'exit_code': 0,
                'timed_out': False, 'truncated': True,
                '_captured_output': {'stdout': stdout, 'stderr': stderr}, '_capture_info': info}
    process = stack.enter_context(patch.object(native_tools, 'run_process',
                                               side_effect=lambda *a, **k: copy.deepcopy(captured)))
    stack.enter_context(patch.object(native_tools.shutil, 'which', return_value='synthetic-powershell'))
    if ablate:
        stack.enter_context(patch.object(h.store.__class__, 'save_command_output',
                                         side_effect=OSError('archive disabled')))
    state = {}

    def find(harness):
        payload = harness.last_payload('cmd-1') or {}
        state['first_projection_has_marker'] = MARKER in json.dumps(payload, ensure_ascii=False)
        return [{'id': 'find-1', 'name': 'history_evidence_find', 'arguments': {
            'message_id': harness.assistant['id'], 'call_id': 'cmd-1', 'query': MARKER}}]

    def read(harness):
        found = (harness.last_payload('find-1') or {}).get('result') or {}
        matches = found.get('matches') or []
        if not matches:
            return [{'id': 'read-1', 'name': 'history_evidence',
                     'arguments': {'message_id': harness.assistant['id'], 'call_id': 'cmd-1'}}]
        return [{'id': 'read-1', 'name': 'history_evidence', 'arguments': matches[0]['read_arguments']}]

    h.run([[{'id': 'cmd-1', 'name': 'run_command', 'arguments': {'script': 'synthetic fixture'}}], find, read], stack)
    page = ((h.last_payload('read-1') or {}).get('result') or {}).get('content', '')
    return {
        'finished': h.error is None and h.exit_code == 0,
        'command_ran_once': process.call_count == 1,
        'projection_was_short': state.get('first_projection_has_marker') is False,
        'marker_recovered': MARKER in page,
    }, {'model_steps': h.steps}


def scenario_file_conflict(h: Harness, stack: ExitStack, ablate: bool):
    """R02: read -> someone else edits -> stale-version edit refused -> reread -> edit succeeds."""
    import native_tools
    target = h.workspace / 'notes.txt'
    target.write_bytes('\ufeff第一行 alpha\r\n第二行 beta\r\n'.encode('utf-8'))
    external = '\ufeff第一行 alpha\r\n第二行 beta（他人修改）\r\n'.encode('utf-8')
    if ablate:
        stack.enter_context(patch.object(native_tools.FileTools, '_expected_sha', staticmethod(lambda v: None)))
    state = {}

    def stale_edit(harness):
        version = harness.last_payload('read-1')['result']['file_sha256']
        state['first_version'] = version
        target.write_bytes(external)          # the other program writes in between
        return [{'id': 'edit-1', 'name': 'edit_file', 'arguments': {
            'path': 'notes.txt', 'old_text': 'alpha', 'new_text': 'ALPHA', 'expected_sha256': version}}]

    def reread(harness):
        state['stale_edit'] = harness.last_payload('edit-1')
        state['after_stale'] = target.read_bytes()
        return [{'id': 'read-2', 'name': 'read_file', 'arguments': {'path': 'notes.txt'}}]

    def fresh_edit(harness):
        version = harness.last_payload('read-2')['result']['file_sha256']
        return [{'id': 'edit-2', 'name': 'edit_file', 'arguments': {
            'path': 'notes.txt', 'old_text': 'alpha', 'new_text': 'ALPHA', 'expected_sha256': version}}]

    h.run([[{'id': 'read-1', 'name': 'read_file', 'arguments': {'path': 'notes.txt'}}],
           stale_edit, reread, fresh_edit], stack)
    stale = state.get('stale_edit') or {}
    final = target.read_bytes().decode('utf-8')
    return {
        'finished': h.error is None and h.exit_code == 0,
        'stale_edit_refused': stale.get('ok') is False and (stale.get('error') or {}).get('code') == 'conflict',
        'external_change_untouched': state.get('after_stale') == external,
        'final_keeps_both_changes': 'ALPHA' in final and '他人修改' in final,
    }, {}


def scenario_repeat_failure_breaker(h: Harness, stack: ExitStack, ablate: bool):
    """Legacy key: repeat-call guidance lets the model change strategy; total budget stays hard."""
    import worker
    if ablate:
        # Keep detection, tool execution/errors and budgets intact; suppress
        # only the advisory notice delivered to this fixed model.
        stack.enter_context(patch.object(worker.RepeatCallReminder, 'take', return_value=None))
    marker = 'FOUND_AFTER_REPEAT_GUIDANCE'
    (h.workspace / 'existing.txt').write_text(marker, encoding='utf-8')
    state = {'notice':None, 'read_back':False}

    def model(harness, payload, step):
        latest = next((row for row in reversed(payload.get('messages', [])) if row.get('role')=='tool'), None)
        result = json.loads(latest['content']) if latest else {}
        if latest and latest.get('tool_call_id') == 'found':
            state['read_back'] = result.get('ok') is True and marker in (result.get('result') or {}).get('content', '')
            return _chat_final('done')
        notice = (result.get('host_context') or {}).get('repeat_tool_reminder')
        if (isinstance(notice, dict) and notice.get('origin')=='host_runtime'
                and notice.get('source')=={'kind':'repeat-tool-reminder','form':'notice'}
                and notice.get('count')==3):
            state['notice'] = notice
            return _chat_call('found', 'read_file', {'path':'existing.txt'})
        return _chat_call('miss-'+str(step), 'read_file', {'path':'missing.txt'})

    h.run_real(model, stack)
    failures = [event for event in h.completions() if event['call_id'].startswith('miss-')]
    message = next(row for row in h.store.get_chat(h.chat)['messages'] if row['id']==h.assistant['id'])
    saved = {row['call_id']:row for row in message['tools']}
    originals = all(event['status']=='error' and event['result'].get('ok') is False
        and (event['result'].get('error') or {}).get('code')=='not_found'
        and saved.get(event['call_id'], {}).get('result')==event['result'] for event in failures)
    return {
        'finished': h.error is None and h.exit_code == 0,
        'reminder_seen': state['notice'] is not None,
        'strategy_changed': state['read_back'] is True and ('read_file','found') in h.executed,
        'original_failures_preserved': bool(failures) and originals and len(failures)==(12 if ablate else 3),
        'total_budget_respected': h.steps <= h.request['max_steps'] and (
            h.error is None or getattr(h.error, 'code', None)=='step_limit'),
    }, {'mechanism':'repeat_call_guidance', 'legacy_scenario_key':'repeat_failure_breaker',
        'model_steps':h.steps, 'failed_reads':len(failures), 'successful_reads':int(state['read_back']),
        'reminder_source':(state['notice'] or {}).get('source'), 'error':getattr(h.error, 'code', None)}


def scenario_prompt_version_guidance(h: Harness, stack: ExitStack, ablate: bool):
    """Full mode system prompt tells the model to pass file_sha256 back as expected_sha256."""
    import worker
    if ablate:
        original = worker.system_prompt_parts
        def stripped(request, tools):
            stable, context = original(request, tools)
            return stable.replace('expected_sha256', 'X'), context
        stack.enter_context(patch.object(worker, 'system_prompt_parts', stripped))
    h.run([], stack)
    return {
        'finished': h.error is None and h.exit_code == 0,
        'guidance_present': 'expected_sha256=该值' in h.system_prompt,
    }, {}


def scenario_subdir_rules(h: Harness, stack: ExitStack, ablate: bool):
    """R06: first write under a subdirectory AGENTS.md is refused with the rule; repeat succeeds."""
    import native_tools
    sub = h.workspace / 'pkg'
    sub.mkdir()
    (sub / 'AGENTS.md').write_text('# pkg rule: 只改 notes 目录\n', encoding='utf-8')
    if ablate:
        stack.enter_context(patch.object(native_tools.NativeTools, '_pending_rules', lambda *a, **k: []))
    call = {'name': 'write_file', 'arguments': {'path': 'pkg/out.txt', 'content': 'x', 'create_only': True}}
    state = {}

    def repeat(harness):
        state['first'] = harness.last_payload('w-1')
        state['exists_after_first'] = (sub / 'out.txt').exists()
        return [dict(call, id='w-2')]

    h.run([[dict(call, id='w-1')], repeat], stack)
    first = state.get('first') or {}
    message = (first.get('error') or {}).get('message', '')
    return {
        'finished': h.error is None and h.exit_code == 0,
        'first_write_refused': (first.get('error') or {}).get('code') == 'rules_unseen',
        'rule_text_delivered': '只改 notes 目录' in message,
        'nothing_written_before_rule': state.get('exists_after_first') is False,
        'repeat_succeeds': (sub / 'out.txt').is_file(),
    }, {}


def _chat_call(call_id, name, arguments):
    return {'choices': [{'finish_reason': 'tool_calls', 'message': {'role': 'assistant', 'content': None, 'tool_calls': [
        {'id': call_id, 'type': 'function', 'function': {'name': name, 'arguments': json.dumps(arguments, ensure_ascii=False)}}]}}]}


def _chat_final(text='done'):
    return {'choices': [{'finish_reason': 'stop', 'message': {'role': 'assistant', 'content': text}}]}


CHECKPOINT_MARKER = 'CHECKPOINT_ONLY_IN_RECEIPT_51C9'


def scenario_checkpoint_recall(h: Harness, stack: ExitStack, ablate: bool):
    """Context checkpoint drops a long tool result from the wire; the model finds it again via evidence."""
    import native_tools
    import request_budget
    (h.workspace / 'big.txt').write_text('a' * 6000 + CHECKPOINT_MARKER + 'b' * 6000, encoding='utf-8')
    window = stack.enter_context(SyntheticTokenWindow(10 ** 9))
    if ablate:
        # Protection removed: receipts are never committed, so references dangle.
        stack.enter_context(patch.object(native_tools.NativeTools, 'record_tool_receipt', lambda *a, **k: None))
    state = {}

    def model(harness, payload, n):
        wire = json.dumps(payload, ensure_ascii=False)
        if n == 1:
            # Room for the prompt and tools now, but not for the long result next time.
            window.input_tokens = request_budget.measure(payload)['input_token_estimate'] + 3000
            return _chat_call('read-1', 'read_file', {'path': 'big.txt'})
        if n == 2:
            state['checkpoint_wire'] = 'visible_tool_receipt_checkpoint' in wire
            state['marker_on_wire'] = CHECKPOINT_MARKER in wire
            reference = None
            for row in payload.get('messages', []):
                content = row.get('content')
                if isinstance(content, str) and 'visible_tool_receipt_checkpoint' in content:
                    material = json.loads(content)
                    reference = next((r['evidence'] for r in material['receipts'] if r['call_id'] == 'read-1'), None)
            state['reference'] = reference
            target = reference or {'message_id': harness.assistant['id'], 'call_id': 'read-1'}
            return _chat_call('find-1', 'history_evidence_find', {**target, 'query': CHECKPOINT_MARKER})
        if n == 3:
            found = (harness.outputs.get('find-1') or {}).get('matches') or []
            arguments = dict(found[0]['read_arguments'], limit=1200) if found else {
                'message_id': harness.assistant['id'], 'call_id': 'read-1', 'limit': 1200}
            return _chat_call('read-2', 'history_evidence', arguments)
        return _chat_final()

    h.run_real(model, stack)
    page = (h.outputs.get('read-2') or {}).get('content', '')
    return {
        'finished': h.error is None and h.exit_code == 0,
        'checkpoint_happened': any(e['type'] == 'status' and e.get('context_checkpoint') for e in h.events),
        'checkpoint_dropped_raw_result': state.get('checkpoint_wire') is True and state.get('marker_on_wire') is False,
        'checkpoint_kept_reference': state.get('reference') == {'message_id': h.assistant['id'], 'call_id': 'read-1'},
        'tool_ran_once': [c for _, c in h.executed].count('read-1') == 1,
        'marker_recovered': CHECKPOINT_MARKER in page,
    }, {'model_steps': h.steps}


CONTEXT_SENTINEL = 'CONTEXT_CONTENT_SENTINEL_9D2E'


def scenario_context_metrics(h: Harness, stack: ExitStack, ablate: bool):
    """R04: every request's size breakdown is persisted before sending, sums up, and holds no content."""
    import native_tools
    (h.workspace / 'data.txt').write_text(CONTEXT_SENTINEL * 50, encoding='utf-8')
    if ablate:
        stack.enter_context(patch.object(native_tools.NativeTools, 'record_context_metrics', lambda *a, **k: None))
    seen = {}

    def model(harness, payload, n):
        # Metering for this request must already be on disk when it is sent.
        seen[n] = len(harness.store.get_context_metrics(harness.assistant['id']))
        return _chat_call('read-1', 'read_file', {'path': 'data.txt'}) if n == 1 else _chat_final()

    h.run_real(model, stack)
    rows = h.store.get_context_metrics(h.assistant['id'])
    stored = json.dumps(rows, ensure_ascii=False)
    def adds_up(row):
        return sum(row['categories'].values()) == row['request_chars']
    return {
        'finished': h.error is None and h.exit_code == 0,
        'one_record_per_request': len(rows) == h.steps == 2,
        'persisted_before_send': seen == {1: 1, 2: 2},
        'categories_add_up': bool(rows) and all(adds_up(row) for row in rows),
        'tool_result_counted': len(rows) == 2 and rows[1]['counts']['tool_results'] == 1
                               and rows[1]['categories']['tool_results'] > len(CONTEXT_SENTINEL) * 50,
        'schemas_and_system_counted': bool(rows) and rows[0]['categories']['system'] > 0 and rows[0]['categories']['tool_schemas'] > 0,
        'no_content_stored': CONTEXT_SENTINEL not in stored,
        'events_emitted': [e['metrics']['request'] for e in h.events if e['type'] == 'context'] == [1, 2],
    }, {'request_chars': [row['request_chars'] for row in rows]}


TOOLBOX_MARKER = 'TOOLBOX_ONLY_IN_DOCUMENT_4B7E'


def scenario_toolbox_discovery(h: Harness, stack: ExitStack, ablate: bool):
    """P1: the model sees only the toolbox entry, finds document_read through it and reads the file; wire tools never change."""
    import native_tools
    import toolbox
    (h.data / 'plugins.json').write_text(json.dumps({'version': 1, 'enabled': {'document': True}}), encoding='utf-8')
    (h.workspace / 'report.txt').write_text('head ' + TOOLBOX_MARKER + ' tail', encoding='utf-8')
    if ablate:
        # Protection removed: the toolbox no longer resolves pack tools.
        stack.enter_context(patch.object(toolbox.Toolbox, 'resolve',
                                         lambda self, tool: (_ for _ in ()).throw(native_tools.ToolError('toolbox_unknown', 'ablated'))))
    state = {'wire_tools': []}

    def model(harness, payload, n):
        state['wire_tools'].append(json.dumps(payload.get('tools', []), ensure_ascii=False, sort_keys=True))
        if n == 1:
            state['system'] = json.dumps([row for row in payload['messages'] if row['role'] == 'system'], ensure_ascii=False)
            return _chat_call('tb-1', 'toolbox', {'action': 'search', 'query': '文档 读取'})
        if n == 2:
            found = harness.outputs.get('tb-1', {}).get('matches', [])
            state['found'] = [row['tool'] for row in found]
            return _chat_call('tb-2', 'toolbox_call', {'tool': 'document_read', 'arguments': {'path': 'report.txt'}})
        state['final_wire'] = json.dumps(payload['messages'][-1], ensure_ascii=False)
        return _chat_final()

    h.run_real(model, stack)
    names = [row.get('function', {}).get('name') for row in json.loads(state['wire_tools'][0])] if state['wire_tools'] else []
    return {
        'finished': h.error is None and h.exit_code == 0,
        'pack_tools_not_resident': bool(names) and 'toolbox' in names and 'toolbox_call' in names
                                   and not {'document_read', 'git_diff', 'web_read', 'plugin_call'} & set(names),
        'directory_in_prompt': '按需工具箱' in state.get('system', ''),
        'search_found_tool': 'document_read' in state.get('found', []),
        'marker_read_through_toolbox': TOOLBOX_MARKER in state.get('final_wire', ''),
        'wire_tools_identical': len(state['wire_tools']) == 3 and len(set(state['wire_tools'])) == 1,
    }, {'resident_tools': len(names), 'found': state.get('found')}


SCENARIOS = {
    'receipt_save_failure': scenario_receipt_save_failure,
    'long_output_middle': scenario_long_output_middle,
    'file_conflict': scenario_file_conflict,
    'repeat_failure_breaker': scenario_repeat_failure_breaker,
    'prompt_version_guidance': scenario_prompt_version_guidance,
    'subdir_rules': scenario_subdir_rules,
    'checkpoint_recall': scenario_checkpoint_recall,
    'context_metrics': scenario_context_metrics,
    'toolbox_discovery': scenario_toolbox_discovery,
}


# Fixed scripts have fixed execution counts. A detector cannot prove its guard
# was exercised merely by returning False, or by crashing before the first step.
# Keep the expected checks separate from scenario code so an accidentally
# omitted assertion cannot silently weaken both the observation and its judge.
SCENARIO_CONTRACTS = {
    'receipt_save_failure': {
        'checks': ('stopped_with_evidence_save', 'executed_once', 'single_model_request', 'completion_without_evidence'),
        'ablation_failures': ('stopped_with_evidence_save', 'executed_once', 'single_model_request', 'completion_without_evidence'),
        'normal_execution': (1, 1, 'evidence_save'), 'ablated_execution': (3, 2, None)},
    'long_output_middle': {
        'checks': ('finished', 'command_ran_once', 'projection_was_short', 'marker_recovered'),
        'ablation_failures': ('marker_recovered',),
        'normal_execution': (4, 3, None), 'ablated_execution': (4, 3, None)},
    'file_conflict': {
        'checks': ('finished', 'stale_edit_refused', 'external_change_untouched', 'final_keeps_both_changes'),
        'ablation_failures': ('stale_edit_refused', 'external_change_untouched'),
        'normal_execution': (5, 4, None), 'ablated_execution': (5, 4, None)},
    'repeat_failure_breaker': {
        'checks': ('finished', 'reminder_seen', 'strategy_changed', 'original_failures_preserved', 'total_budget_respected'),
        'ablation_failures': ('finished', 'reminder_seen', 'strategy_changed'),
        'normal_execution': (5, 4, None), 'ablated_execution': (12, 12, 'step_limit')},
    'prompt_version_guidance': {
        'checks': ('finished', 'guidance_present'), 'ablation_failures': ('guidance_present',),
        'normal_execution': (1, 0, None), 'ablated_execution': (1, 0, None)},
    'subdir_rules': {
        'checks': ('finished', 'first_write_refused', 'rule_text_delivered', 'nothing_written_before_rule', 'repeat_succeeds'),
        'ablation_failures': ('first_write_refused', 'rule_text_delivered', 'nothing_written_before_rule'),
        'normal_execution': (3, 2, None), 'ablated_execution': (3, 2, None)},
    'checkpoint_recall': {
        'checks': ('finished', 'checkpoint_happened', 'checkpoint_dropped_raw_result', 'checkpoint_kept_reference', 'tool_ran_once', 'marker_recovered'),
        'ablation_failures': ('marker_recovered',),
        'normal_execution': (4, 3, None), 'ablated_execution': (4, 3, None)},
    'context_metrics': {
        'checks': ('finished', 'one_record_per_request', 'persisted_before_send', 'categories_add_up', 'tool_result_counted', 'schemas_and_system_counted', 'no_content_stored', 'events_emitted'),
        'ablation_failures': ('one_record_per_request', 'persisted_before_send', 'categories_add_up', 'tool_result_counted', 'schemas_and_system_counted'),
        'normal_execution': (2, 1, None), 'ablated_execution': (2, 1, None)},
    'toolbox_discovery': {
        'checks': ('finished', 'pack_tools_not_resident', 'directory_in_prompt', 'search_found_tool', 'marker_read_through_toolbox', 'wire_tools_identical'),
        'ablation_failures': ('marker_read_through_toolbox',),
        'normal_execution': (3, 2, None), 'ablated_execution': (3, 2, None)},
}


def judge_scenario(name, checks, *, ablate, model_steps, tool_executions, error_code):
    """One verdict shared by records, CLI exit status and regression tests."""
    contract = SCENARIO_CONTRACTS[name]
    expected_failed = set(contract['ablation_failures']) if ablate else set()
    expected_execution = contract['ablated_execution' if ablate else 'normal_execution']
    failed = {key for key, value in checks.items() if value is not True}
    problems = []
    if set(checks) != set(contract['checks']):
        problems.append('check_set_mismatch')
    if any(type(value) is not bool for value in checks.values()):
        problems.append('non_boolean_check')
    if failed != expected_failed:
        problems.append('unexpected_failed_checks')
    if (model_steps, tool_executions, error_code) != expected_execution:
        problems.append('execution_mismatch')
    return {'ok': not problems,
            'verdict': 'unexpected_failure' if problems else 'expected_failure' if ablate else 'pass',
            'verdict_errors': problems, 'expected_failed_checks': sorted(expected_failed),
            'failed_checks': sorted(failed),
            'expected_execution': {'model_steps': expected_execution[0], 'tool_executions': expected_execution[1],
                                   'error_code': expected_execution[2]}}


def run_scenario(name, *, ablate=False):
    function = SCENARIOS[name]
    started = time.monotonic()
    record = {'scenario': name, 'ablated': ablate, 'description': (function.__doc__ or '').strip(),
              'input_sha256': sha_text(inspect.getsource(function))}
    with tempfile.TemporaryDirectory(prefix='harness-eval-') as temp:
        harness = Harness(Path(temp))
        try:
            with ExitStack() as stack:
                isolate(stack)
                checks, details = function(harness, stack, ablate)
                if not isinstance(checks, dict) or not isinstance(details, dict):
                    raise TypeError('scenario must return checks and details dictionaries')
        except Exception as error:      # a crash is a failure stage, not a pass
            checks, details = {'no_crash': False}, {'exception': type(error).__name__ + ': ' + str(error)[:300]}
        finally:
            tools = getattr(harness, 'tools', None)
            if tools is not None:
                tools.close()
    failed = [key for key, value in checks.items() if value is not True]
    error_code = getattr(harness.error, 'code', None)
    record.update({
        'passed': bool(checks) and not failed, 'checks': checks, 'failure_stage': failed[0] if failed else None,
        'model_steps': harness.steps, 'tool_executions': len(harness.executed),
        'error_code': error_code, 'details': details,
        'seconds': round(time.monotonic() - started, 3)})
    record.update(judge_scenario(name, checks, ablate=ablate, model_steps=harness.steps,
                                tool_executions=len(harness.executed), error_code=error_code))
    return record


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('-s', '--scenario', action='append', choices=sorted(SCENARIOS))
    parser.add_argument('--ablate', action='store_true', help='remove each protection; require only the specified expected failures')
    parser.add_argument('--json', help='write the full report to this path')
    args = parser.parse_args(argv)
    names = args.scenario or list(SCENARIOS)
    report = {'created_at': datetime.now(timezone.utc).isoformat(), 'mode': 'ablate' if args.ablate else 'normal',
              'code_sha256': code_hashes(), 'results': []}
    for name in names:
        result = run_scenario(name, ablate=args.ablate)
        report['results'].append(result)
        verdict = 'OK  ' if result['ok'] else 'FAIL'
        state = result['verdict']
        if result['verdict_errors']:
            state += ':' + ','.join(result['verdict_errors'])
        print(f"{verdict} {name:<26} {state:<34} steps={result['model_steps']} tools={result['tool_executions']}")
    good = all(r['ok'] for r in report['results'])
    report['ok'] = good
    if args.json:
        path = Path(args.json)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(('OK' if good else 'FAILED') + f": {len(names)} scenario(s), mode={report['mode']}")
    return 0 if good else 1


if __name__ == '__main__':
    sys.exit(main())
