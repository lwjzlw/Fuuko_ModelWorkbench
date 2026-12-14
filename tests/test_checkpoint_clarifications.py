"""Native question retention on the wire, in summaries and on public readback."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

import mw_paths  # noqa: F401
from context_checkpoint import _completed_receipts, build_checkpoint
from context_state import native_receipts, USER_NOTE_PREFIX
from native_tools import NativeTools
import providers
from runtime_compaction import RuntimeCompactor, material_for, validate_summary
from store import Store
from tool_projection import project
from tests.test_checkpoint_facts import PROTOCOLS, MID, build_trace, material, read
from tests.test_harness_checkpoint import text_of
from tests.test_runtime_compaction import answer


def ask(question='输出格式？', reply='第二项', choices=None):
    return ('ask_user', {'question': question, 'options': choices or ['CSV', 'JSON']},
            {'ok': True, 'result': {'answer': reply, 'from': 'user'}})


def reads(count):
    return [('read_file', {'path': str(i)}, read(path=str(i))) for i in range(count)]


class ClarificationCheckpointTests(unittest.TestCase):
    def test_multiple_pairs_survive_reads_and_do_not_become_follow_ups(self):
        calls = [ask(), *reads(30), ask('补充字段？', '添加单位'), *reads(80)]
        for protocol in PROTOCOLS:
            with self.subTest(protocol=protocol):
                note = USER_NOTE_PREFIX + '独立补充，保留原表。'
                trace = build_trace(protocol, calls, note=note)
                before = deepcopy(trace)
                wire = build_checkpoint([], trace, protocol)
                self.assertEqual(trace, before)
                self.assertEqual(len(wire), 2)
                self.assertEqual(text_of(wire[1]), note)
                packet = material(wire)
                self.assertIn('不是新授权', packet['clarifications']['notice'])
                first, second = packet['clarifications']['items']
                self.assertEqual(first, {'question': '输出格式？', 'options': ['CSV', 'JSON'],
                                         'answer': '第二项', 'evidence': {'message_id': MID, 'call_id': 'k0'}})
                self.assertEqual(second['answer'], '添加单位')
                self.assertEqual(second['evidence'], {'message_id': MID, 'call_id': 'k31'})
                self.assertEqual(packet['receipt_indexes'][0]['tool_count'], len(calls))
                self.assertLessEqual(len(json.dumps(wire[0], ensure_ascii=False)), 18000)

    def test_permission_tool_text_failed_and_untrusted_replies_are_not_promoted(self):
        name, args, result = ask()
        fake = [(name, {**args, 'interaction_kind': kind}, result) for kind in ('permission', 'plan_review')]
        fake += [(name, {**args, 'options': ['valid', 2]}, result),
                 (name, args, {'ok': False, 'error': result['result']}),
                 (name, args, {**result, 'evidence_saved': False}),
                 (name, args, {**result, 'truncated': True}),
                 (name, args, {'ok': True, 'result': {'answer': 'second', 'from': 'model'}}),
                 (name, args, {'ok': True, 'result': {'answer': ['second'], 'from': 'user'}}),
                 (name, args, {'ok': True, 'result': {'result': result}}),
                 ('read_file', args, result),
                 ('toolbox_call', {'tool': name}, {'ok': True, 'result': {'tool': name, 'result': result}})]
        for protocol in PROTOCOLS:
            with self.subTest(protocol=protocol):
                trace = build_trace(protocol, fake)
                self.assertNotIn('clarifications', material(build_checkpoint([], trace, protocol)))
                sources = material_for([], _completed_receipts(trace, protocol), [], '')[0]['sources']
                self.assertFalse(any(s['kind'] == 'clarification' for s in sources))
                self.assertFalse(any(s['evidence']['call_id'] == 'k0' for s in sources))
                missing = build_trace(protocol, [(name, args, {**result, '_no_evidence': True})])
                with self.assertRaises(ValueError):
                    build_checkpoint([], missing, protocol)

    def test_narrow_wire_budget_keeps_latest_correction_and_all_source_ids_recoverable(self):
        calls = [ask('题目' + str(i), '答复' + str(i), ['前', '后']) for i in range(45)]
        for protocol in PROTOCOLS:
            trace = build_trace(protocol, calls)
            for budget in (2000, 3500, 6000, 18000):
                with self.subTest(protocol=protocol, budget=budget):
                    wire = build_checkpoint([], trace, protocol, task_state='state' * 500, max_chars=budget)
                    self.assertLessEqual(len(json.dumps(wire[0], ensure_ascii=False)), budget)
                    packet = material(wire)
                    self.assertEqual(packet['receipt_indexes'][0]['tool_count'], len(calls))
                    if budget >= 3500:
                        section = packet['clarifications']
                        self.assertEqual(section['total'], len(calls))
                        rows = section['items']
                        self.assertEqual([q['answer'] for q in rows],
                                         ['答复' + str(i) for i in range(len(calls) - len(rows), len(calls))])

    def test_long_and_sensitive_fields_are_redacted_then_explicitly_excerpted(self):
        token = 'sk-' + 'X' * 32
        for protocol in PROTOCOLS:
            calls = [ask('格式' + token + '？' * 3500,
                         '开头 ' + token + ' ' + ('引号"和换行\n' * 1000) + ' 尾部', ['A', token])]
            trace = build_trace(protocol, calls)
            wire = build_checkpoint([], trace, protocol, max_chars=6000)
            row, = material(wire)['clarifications']['items']
            self.assertNotIn(token, json.dumps(wire))
            self.assertGreater(row['omitted_question_chars'], 0)
            self.assertGreater(row['omitted_answer_chars'], 0)
            self.assertTrue(row['answer'].startswith('开头'))
            self.assertTrue(row['answer'].endswith('尾部'))
            self.assertEqual(row['options'], ['A', '[疑似凭据已隐藏]'])
            self.assertLessEqual(len(json.dumps(wire[0], ensure_ascii=False)), 6000)
            summary, _ = material_for([], _completed_receipts(trace, protocol), [], '')
            pair = json.loads(summary['sources'][0]['text'])
            self.assertEqual(pair['options'], row['options'])
            self.assertTrue(pair['answer'].endswith('尾部'))
            self.assertNotIn(token, json.dumps(summary))


class ClarificationRecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='mw-question-checkpoint-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.data = self.root / 'data'
        self.project = self.root / 'project'
        self.project.mkdir()

    def test_archived_answer_requires_readback_and_question_metadata_is_opt_in(self):
        store = Store(self.data)
        pid = store.add_project('Fixture', self.project)['id']
        chat = store.create_chat(pid, 'fixture', 'model')['id']
        for protocol in PROTOCOLS:
            with self.subTest(protocol=protocol):
                mid = store.add_message(chat, 'assistant', 'Receipt', 'fixture', 'model')['id']
                tools = SimpleNamespace(store=store, chat_id=chat, provider='fixture', model='model',
                                        assistant_message_id=mid, invalidate_rule_visibility=lambda: None)
                name, args, payload = ask(reply='这是长答复。' * 4000)
                payload['evidence'] = {'message_id': mid, 'call_id': 'k0'}
                projected = project(tools, name, payload, 'k0')
                self.assertTrue(projected['truncated'])
                trace = build_trace(protocol, [(name, args, projected), *reads(80)], message_id=mid)
                store.save_tools(mid, native_receipts({'trace': trace, 'protocol': protocol}))
                row, = material(build_checkpoint([], trace, protocol))['clarifications']['items']
                self.assertTrue(row['answer_archived'])
                self.assertNotIn('answer', row)
                raw = store.get_history_evidence(chat, 'fixture', 'model', **row['evidence'])
                self.assertNotIn('question_context', raw)
                parts = []
                offset = 0
                while offset is not None:
                    page = store.get_history_evidence(chat, 'fixture', 'model', **row['evidence'],
                        include_question=True, expected_sha256=raw['source_sha256'], offset=offset)
                    self.assertEqual(json.loads(page['question_context']), args)
                    parts.append(page['content'])
                    offset = page['next_offset']
                self.assertEqual(json.loads(''.join(parts))['result'], payload['result'])
                with self.assertRaises(ValueError):
                    store.get_history_evidence(chat, 'fixture', 'other', **row['evidence'], include_question=True)

    def test_permission_context_is_not_returned_as_a_question(self):
        store = Store(self.data)
        pid = store.add_project('Fixture', self.project)['id']
        chat = store.create_chat(pid, 'fixture', 'model')['id']
        mid = store.add_message(chat, 'assistant', 'Receipt', 'fixture', 'model')['id']
        name, args, payload = ask()
        store.save_tools(mid, [{'name': name, 'call_id': kind, 'status': 'complete', 'result': payload,
                                'arguments': {**args, 'interaction_kind': kind}}
                               for kind in ('permission', 'plan_review', 'question')])
        for kind in ('permission', 'plan_review', 'question'):
            data = store.get_history_evidence(chat, 'fixture', 'model', mid, kind, include_question=True)
            self.assertEqual('question_context' in data, kind == 'question')
        # Exercise the real public tool projection without initializing unrelated
        # executors or plugins. A caller cannot request expansion across scopes.
        native = object.__new__(NativeTools)
        native.store, native.chat_id, native.provider, native.model = store, chat, 'fixture', 'model'
        native.readback_guard = None
        for delegated, request, allowed in ((False, {}, True), (True, {}, False),
                                            (False, {'team_context': {'role': 'coordinator'}}, False)):
            native.request, native.delegated = request, delegated
            self.assertEqual('question_context' in native.history_evidence(mid, 'question'), allowed)
            self.assertNotIn('question_context', native.history_evidence(mid, 'permission'))

    def test_compaction_never_substitutes_summary_for_an_exact_answer(self):
        self.addCleanup(setattr, providers, '_DATA', providers._DATA)
        providers.configure(self.data)
        providers.save_provider({'id': 'fixture', 'label': 'Synthetic', 'protocol': 'chat_completions',
            'base_url': 'http://127.0.0.1:9', 'model': 'model', 'models': ['model'], 'auth': {'mode': 'none'}})
        initial = [{'role': 'user', 'content': 'Choose the output file format.'}]
        for protocol in PROTOCOLS:
            with self.subTest(protocol=protocol):
                runner = Mock(side_effect=answer)
                compact = RuntimeCompactor({'data_dir': str(self.data), 'provider': 'fixture', 'model': 'model'},
                                           runner=runner)
                trace = build_trace(protocol, [ask(), *reads(80)])
                for budget in (18000, 2400):
                    baseline = material(build_checkpoint(initial, trace, protocol, max_chars=budget), 1)
                    result = compact(initial, trace, protocol, task_state='', max_chars=budget,
                                     binding={'protocol': protocol})
                    packet = material(result, 1)
                    self.assertEqual(packet['clarifications'], baseline['clarifications'])
                    self.assertLessEqual(len(json.dumps(result[1], ensure_ascii=False)), budget)
                    if budget == 18000:
                        self.assertIn('derived_semantic_summary', packet)
                self.assertEqual(runner.call_count, 1)
                sources = json.loads(runner.call_args.args[0]['model_input'])['sources']
                picked, = [s for s in sources if s['kind'] == 'clarification']
                self.assertIn('第二项', picked['text'])
                self.assertIn('输出格式', picked['text'])
                self.assertEqual(picked['evidence'], {'message_id': MID, 'call_id': 'k0'})
                summary = answer(runner.call_args.args[0])['derived_summary']
                summary['items'].append({'section': 'completed', 'verification': 'runtime_checked',
                    'text': 'Checked', 'sources': [{'source_id': picked['source_id'], 'quote': picked['text'][:12]}]})
                with self.assertRaisesRegex(ValueError, '实际工具来源'):
                    validate_summary(summary, sources)


if __name__ == '__main__':
    unittest.main()
