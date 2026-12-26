"""End-to-end synthetic question events; never start a model or use a real account."""
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401
import cli_agy_acp
import cli_claude
import cli_dsh
import cli_kimi
import cli_qoder
import question_cards


class Inbox:
    enabled = True

    def __init__(self, *answers):
        self.replies, self.queue, self.events = iter(answers), [], []

    def take(self):
        notes, self.queue = self.queue, []
        return notes

    def emit(self, kind, **values):
        self.events.append({'type': kind, **values})
        if values.get('status') == 'waiting':
            answer = next(self.replies)
            if callable(answer):
                answer = answer(values['arguments'])
            if isinstance(answer, dict):
                text, extra = question_cards.answer(values['arguments'], answer)
            else:
                text, extra = answer, {}
            self.queue.append({'kind': 'answer', 'id': 'a' + str(len(self.waiting)),
                               'question_id': values['call_id'], 'text': text, **extra})

    @property
    def waiting(self):
        return [e for e in self.events if e.get('status') == 'waiting']


def acp_client(adapter, inbox):
    client = adapter.__new__(adapter)
    client.emit, client.inbox, client.pending = inbox.emit, inbox, []
    client.mode, client.options = 'full', {'approval': 'ask'}
    client.process, client.deadline = SimpleNamespace(poll=lambda: None), time.monotonic() + 2
    client.awake, client.session, client.accept_updates = None, 'session', True
    client._elicitation_ids = set()
    return client


class OtherCliQuestions(unittest.TestCase):
    adapters = (cli_kimi._Acp, cli_qoder._Acp, cli_agy_acp.Acp)

    def test_acp_clicks_choose_visible_label_over_another_rows_opaque_id(self):
        for adapter in self.adapters:
            with self.subTest(adapter=adapter):
                inbox = Inbox(lambda args: args['options'][1])
                client = acp_client(adapter, inbox)
                sent = []
                client.send = sent.append
                client._event({'method': 'session/request_permission', 'id': 'request', 'params': {
                    'sessionId': 'session', 'toolCall': {'title': 'Edit', 'toolCallId': 'edit-id',
                                                        'rawInput': {'path': 'example.txt'}},
                    'options': [{'optionId': 'Reject', 'name': 'Allow', 'kind': 'allow_once'},
                                {'optionId': 'reject_once', 'name': ' Reject ', 'kind': 'reject_once'}]}})
                self.assertEqual(sent[0]['result']['outcome'], {'outcome': 'selected', 'optionId': 'reject_once'})
                card, = inbox.waiting
                self.assertEqual(card['name'], 'ask_user')
                self.assertEqual(card['parent_call_id'], 'edit-id')
                self.assertEqual(card['arguments']['interaction_kind'], 'permission')
                self.assertIn('Edit\n', card['arguments']['question'])
                self.assertEqual(card['arguments']['options'], ['Allow', 'Reject'])
                self.assertEqual(inbox.events[-1]['status'], 'complete')

    def test_acp_no_hidden_permission_shortcuts_and_no_ambiguous_choices(self):
        for adapter in self.adapters:
            with self.subTest(adapter=adapter):
                inbox = Inbox('opaque-allow')
                client = acp_client(adapter, inbox)
                option = {'optionId': 'opaque-allow', 'name': 'Allow', 'kind': 'allow_once'}
                self.assertEqual(client._permission({'options': [option]})['outcome'], {'outcome': 'cancelled'})
                self.assertEqual(client._permission({'options': [option, dict(option, name=' Allow ', optionId='other')]})
                                 ['outcome'], {'outcome': 'cancelled'})
                self.assertEqual(len(inbox.waiting), 1)

    def test_kimi_numbered_choices_preserve_long_names_and_the_seventh_choice(self):
        inbox = Inbox(lambda args: args['options'][1], '选项 7')
        client = acp_client(cli_kimi._Acp, inbox)
        client.options['approval'] = 'allow'
        names = ['长' * 210 + str(index) for index in range(7)]
        options = [{'optionId': f'q0_opt_{i}', 'name': name, 'kind': 'allow_once'} for i, name in enumerate(names)]
        for selected in (1, 6):
            result = client._permission({'toolCall': {'title': '怎么拆分？'}, 'options': options})
            self.assertEqual(result['outcome']['optionId'], f'q0_opt_{selected}')
        arguments = inbox.waiting[0]['arguments']
        self.assertEqual(len(arguments['options']), 7)
        self.assertFalse(arguments['allow_custom'])
        self.assertIn('怎么拆分？', arguments['question'])
        for name in names:
            self.assertIn(name, arguments['question'])
        self.assertEqual(arguments.get('interaction_kind', 'question'), 'question')

    def test_kimi_native_skip_and_strict_single_option(self):
        inbox = Inbox({'skipped': True}, {'selections': ['Blue']})
        client = acp_client(cli_kimi._Acp, inbox)
        options = [{'optionId': 'q0_opt_0', 'name': 'Blue', 'kind': 'allow_once'},
                   {'optionId': 'q0_skip', 'name': 'Skip', 'kind': 'reject_once'}]
        for option in ('q0_skip', 'q0_opt_0'):
            tool = {'title': 'AskUserQuestion', 'content': [{'type': 'content',
                    'content': {'type': 'text', 'text': 'Which color?'}}]}
            self.assertEqual(client._permission({'options': options, 'toolCall': tool})['outcome']['optionId'], option)
            args = inbox.waiting[-1]['arguments']
            self.assertEqual(args['options'], ['Blue'])
            self.assertIn('Which color?', args['question'])
            self.assertFalse(args['required'] or args['multi_select'] or args['allow_custom'])
            with self.assertRaises(ValueError):
                question_cards.answer(args, {'custom': 'anything'})

    def test_kimi_elicitation_native_form_preserves_arrays_required_and_omits_skipped(self):
        self.assertNotIn('elicitation', cli_kimi._client_capabilities(False))
        self.assertEqual(cli_kimi._client_capabilities(True)['elicitation'], {'form': {}})
        inbox = Inbox({'selections': ['Blue, cyan', 'Gold']}, {'selections': ['PDF']}, {'skipped': True})
        client = acp_client(cli_kimi._Acp, inbox)
        client.tools = {'0:ask': {'initial_title': 'AskUserQuestion', 'input': {'questions': [
            {'question': 'Which colors?\nChoose all.'}, {'question': 'Format?'}, {'question': 'Extra?'}]}}}
        sent = []
        client.send = sent.append
        event = {'id': 4, 'method': 'elicitation/create', 'params': {
            'mode': 'form', 'sessionId': 'session', 'toolCallId': '0:ask', 'message': 'ignored',
            'requestedSchema': {'type': 'object', 'required': ['q0', 'q1'], 'properties': {
                'q0': {'type': 'array', 'title': 'Colors', 'minItems': 1, 'items': {'anyOf': [
                    {'const': 'Blue, cyan', 'description': 'a.png'}, {'const': 'Gold'}]}},
                'q1': {'type': 'string', 'oneOf': [{'const': 'PDF'}, {'const': 'PNG'}]},
                'q2': {'type': 'string', 'enum': ['Add', 'Cancel']}}}}}
        client._event(event)
        client._event(event)
        self.assertEqual(sent, [{'jsonrpc': '2.0', 'id': 4, 'result': {
            'action': 'accept', 'content': {'q0': ['Blue, cyan', 'Gold'], 'q1': 'PDF'}}}])
        colors, fmt, extra = [e['arguments'] for e in inbox.waiting]
        self.assertIn('Which colors?\nChoose all.', colors['question'])
        self.assertTrue(colors['multi_select'] and colors['required'] and not colors['allow_custom'])
        self.assertEqual(colors['option_details'][0]['description'], 'a.png')
        self.assertTrue(fmt['required'] and not fmt['multi_select'])
        self.assertFalse(extra['required'])
        self.assertEqual([e['ids'] for e in inbox.events if e['type'] == 'input_ack'], [['a1'], ['a2'], ['a3']])

    def test_kimi_unknown_or_secret_form_does_not_open_a_card(self):
        inbox = Inbox()
        client = acp_client(cli_kimi._Acp, inbox)
        sent = []
        client.send = sent.append
        client._event({'id': 5, 'method': 'elicitation/create', 'params': {
            'mode': 'form', 'sessionId': 'session', 'message': 'Choices?\nPassword?',
            'requestedSchema': {'type': 'object', 'properties': {
                'q0': {'type': 'string', 'enum': ['A', 'B']},
                'q1': {'type': 'string', 'format': 'password'}}}}})
        self.assertIn('error', sent[0])
        self.assertEqual(inbox.waiting, [])

    def test_agy_grouped_and_concurrent_question_calls_keep_each_choice_and_answer(self):
        inbox = Inbox('分别发布', '保留历史', '公开')
        client = acp_client(cli_agy_acp.Acp, inbox)
        client.steering, client.pending_questions, client.tools = {}, {}, {}
        client.question_calls, client.answered_questions = set(), set()
        client.text, client.next_id = [], 0
        prompts = []
        client.send = prompts.append

        def event(call, questions):
            return {'method': 'session/update', 'params': {'sessionId': 'session', 'update': {
                'sessionUpdate': 'tool_call_update', 'name': 'ask_question', 'status': 'pending',
                'toolCallId': call, 'rawInput': {'questions': questions}}}}

        first = event('first', [{'question': '怎样发布？', 'options': ['分别发布', '合并发布']},
                                {'question': '如何处理旧版？'}])
        second = event('second', [{'question': '可见性？', 'options': [
            {'label': '公开', 'description': '任何人可见'}, {'label': '私有'}]}])
        end = {'result': {'stopReason': 'end_turn'}}
        events = iter([first, first, second, dict(end, id=1), second, dict(end, id=2)])
        client._receive = lambda: next(events)
        self.assertEqual(client.prompts('test'), 2)
        self.assertEqual([e['parent_call_id'] for e in inbox.waiting], ['first', 'first', 'second'])
        self.assertEqual(len({e['call_id'] for e in inbox.waiting}), 3)
        self.assertEqual([e['arguments']['options'] for e in inbox.waiting],
                         [['分别发布', '合并发布'], [], ['公开', '私有']])
        self.assertEqual(inbox.waiting[-1]['arguments']['option_details'][0]['description'], '任何人可见')
        self.assertEqual(prompts[-1]['params']['prompt'][0]['text'], '1. 分别发布\n\n2. 保留历史\n\n3. 公开')
        self.assertEqual([e['ids'] for e in inbox.events if e['type'] == 'input_ack'], [['a1', 'a2', 'a3']])

    def test_agy_no_disabled_inbox_wait(self):
        client = acp_client(cli_agy_acp.Acp, Inbox())
        client.inbox.enabled = False
        with self.assertRaises(cli_kimi.KimiError):
            client.answer_question('no-input', {'question': 'Pick one?'})
        self.assertEqual(client.inbox.waiting, [])

    def test_agy_explicit_multiselect_and_file_hints(self):
        inbox = Inbox({'selections': ['A', 'C']})
        client = acp_client(cli_agy_acp.Acp, inbox)
        note = client.answer_question('agt-1', {'question': 'Which?', 'multi_select': True,
                                                'options': ['A', 'B', 'C'], 'files': ['work/list.csv']})
        self.assertEqual(note['text'], 'A, C')
        self.assertEqual(inbox.waiting[0]['arguments']['attachments'], [{'path': 'work/list.csv'}])

    def test_claude_control_request_uses_a_fresh_card_per_question(self):
        inbox = Inbox('两个仓库', '保留原版本')
        host = cli_claude._Host(inbox.emit, inbox, 'full', {'approval': 'allow'}, alive=lambda: False)
        response = host.handle({'request_id': 'cc1', 'request': {'subtype': 'can_use_tool',
            'tool_name': 'AskUserQuestion', 'tool_use_id': 'choose', 'input': {'questions': [
                {'header': '划分', 'question': '怎么拆？', 'options': [{'label': '两个仓库', 'description': '独立发布'}]},
                {'question': '其他要求？'}]}}})
        self.assertEqual(response['response']['response']['updatedInput']['answers'],
                         {'怎么拆？': '两个仓库', '其他要求？': '保留原版本'})
        self.assertEqual(len({event['call_id'] for event in inbox.waiting}), 2)
        self.assertEqual(inbox.waiting[0]['arguments']['option_details'][0]['description'], '独立发布')

    def test_claude_multi_option_previews_free_text_and_duplicate_control(self):
        inbox = Inbox({'selections': ['Blue, cyan', 'Yellow'], 'custom': 'Pearl'},
                      {'custom': 'PNG'}, {'skipped': True})
        host = cli_claude._Host(inbox.emit, inbox, 'full', {'approval': 'allow'}, alive=lambda: False)
        payload = {'questions': [
            {'header': '图片', 'question': 'Which colors?', 'multiSelect': True,
             'attachments': ['files/reference.png', {'path': 'files/info.txt', 'url': 'forged'}],
             'options': [{'label': 'Blue, cyan', 'description': 'A', 'preview': 'a.png'},
                         {'label': 'Green', 'attachments': ['b.png']}, {'label': 'Yellow'}]},
            {'question': 'Format?', 'multiSelect': False, 'options': [{'label': 'PDF'}, {'label': 'JPG'}]},
            {'question': 'Comments?', 'required': False}], 'metadata': {'source': 'fixture'}}
        event = {'request_id': 'cc-42', 'request': {'subtype': 'can_use_tool',
                 'tool_name': 'AskUserQuestion', 'input': payload}}
        result = host.handle(event)['response']['response']
        self.assertEqual(result, {'behavior': 'allow', 'updatedInput': {**payload, 'answers': {
            'Which colors?': 'Blue, cyan, Yellow, Pearl', 'Format?': 'PNG', 'Comments?': ''}}})
        self.assertIsNone(host.handle(event))
        self.assertEqual([e['ids'] for e in inbox.events if e['type'] == 'input_ack'], [['a1'], ['a2'], ['a3']])
        first, second, third = (e['arguments'] for e in inbox.waiting)
        self.assertTrue(first['multi_select'] and first['allow_custom'] and first['required'])
        self.assertEqual(first['attachments'], [{'path': 'files/reference.png'}, {'path': 'files/info.txt'}])
        self.assertEqual(first['option_details'], [{'description': 'A', 'preview': 'a.png'},
                                                   {'attachments': [{'path': 'b.png'}]}, {}])
        self.assertFalse(second['multi_select'])
        self.assertFalse(third['required'])
        self.assertTrue(inbox.events[-1]['result']['result']['skipped'])

    def test_claude_rejects_duplicate_titles_and_secret_before_any_user_input(self):
        inbox = Inbox()
        host = cli_claude._Host(inbox.emit, inbox, 'full', {}, alive=lambda: False)
        for other in ({'question': 'First?'}, {'question': 'Private', 'isSecret': True}):
            self.assertEqual(host._questions({'questions': [{'question': 'First?'}, other]})['behavior'], 'deny')
        self.assertEqual(inbox.waiting, [])

    def test_dsh_interactive_question_returns_bound_answer_to_bridge(self):
        inbox = Inbox('两个独立仓库')
        bridge = MagicMock()
        bridge.receive.side_effect = [{'type': 'session', 'sessionId': 's1'},
            {'type': 'mw_ask', 'id': 'q1', 'parent': 'tool1', 'question': '怎么拆？', 'options': ['两个独立仓库', '一个仓库']},
            {'type': 'mw_decided', 'id': 'q1', 'inputId': 'a1', 'answered': True, 'text': '两个独立仓库'},
            {'type': 'final', 'text': 'done'}, None]
        bridge.process.wait.return_value = 0
        provider = {'id': 'fixture', 'protocol': 'cli_dsh', 'cli_api_protocol': 'chat_completions',
                    'base_url': 'https://fixture.invalid'}
        with tempfile.TemporaryDirectory() as folder, patch.object(cli_dsh, 'Gateway') as gateway, \
                patch.object(cli_dsh, 'interactive_available', return_value=True), \
                patch.object(cli_dsh, 'find_dsh', return_value=['node', 'fixture.js']), \
                patch.object(cli_dsh.common, 'source_key', return_value='fixture'), \
                patch.object(cli_dsh.common, 'JsonProcess', return_value=bridge):
            gateway.return_value.__enter__.return_value = SimpleNamespace(url='http://127.0.0.1:1', token='fixture')
            request = {'workspace': folder, 'data_dir': folder, 'chat_id': 'test', 'model': 'test', 'mode': 'full',
                       'messages': [{'role': 'user', 'content': 'synthetic task'}]}
            self.assertEqual(cli_dsh.run(request, inbox.emit, provider, inbox=inbox), 0, inbox.events)
        self.assertEqual(inbox.waiting[0]['arguments']['options'], ['两个独立仓库', '一个仓库'])
        self.assertEqual(bridge.send.call_args.args[0], {'kind': 'answer', 'id': 'a1',
                                                        'question_id': 'q1', 'text': '两个独立仓库'})
        self.assertEqual([e['ids'] for e in inbox.events if e['type'] == 'input_ack'], [['a1']])


if __name__ == '__main__':
    unittest.main()
