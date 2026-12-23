"""Public timeline projection. All inputs here are synthetic."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401
from codex_desktop_history import contains_client_id, history


def text(value):
    return {'type': 'text', 'text': value, 'text_elements': ['private-span']}


def user(key, content, client_id=None):
    return {'type': 'userMessage', 'id': key, 'content': [text(content)], 'clientId': client_id}


def agent(key, content, phase='final_answer', **extra):
    return {'type': 'agentMessage', 'id': key, 'text': content, 'phase': phase, **extra}


def queued(key, content, client_id):
    return {'id': key, 'input': [text(content)], 'clientUserMessageId': client_id,
            'responsesapiClientMetadata': {'key': 'private-transport'}}


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.items = {
            'first': [user('1', '甲'), agent('2', '正在整理', phase='commentary'), agent('3', '乙')],
            'second': [user('1', '丙', 'submitted'), agent('2', '丁')],
        }
        self.pending = [queued('q1', '下一步', 'open'), queued('q2', '后一步', 'other')]
        self.calls = []

    def rpc(self, method, **params):
        self.calls.append((method, params))
        self.assertEqual(params['threadId'], 'test')
        self.assertGreater(params['limit'], 0)
        if method == 'thread/queue/list':
            rows = self.pending
        elif method == 'thread/turns/list':
            self.assertEqual(params['sortDirection'], 'desc')
            self.assertEqual(params['itemsView'], 'notLoaded')
            rows = [{'id': name, 'startedAt': 1710000000, 'status': 'interrupted',
                     'items': [], 'metadata': {'data': ['private-metadata']}}
                    for name in reversed(self.items)]
        elif method == 'thread/items/list':
            self.assertEqual(params['sortDirection'], 'asc')
            self.assertTrue(params['deferImages'])
            self.assertEqual(params['deferOutput'], {'commandExecution': True, 'mcpToolCall': True})
            turn = params['turnId']
            rows = [{'turnId': turn, 'item': item, 'startedAtMs': 1710000000123 if i else None}
                    for i, item in enumerate(self.items[turn])]
        else:
            self.fail('history may only issue the three read requests')
        # Server may return fewer rows than requested. Force opaque pagination.
        index = int(params.get('cursor', 'page0')[4:])
        return {'data': rows[index:index+1], 'nextCursor': f'page{index+1}' if len(rows) > index+1 else None}

    def test_ascending_history_queue_and_dates(self):
        result = history(self.rpc, 'test', 2)
        self.assertFalse(result['has_more'])
        self.assertEqual(result['queue_count'], 2)
        msgs = result['messages']
        self.assertEqual([m['content'] for m in msgs], ['甲', '正在整理', '乙', '丙', '丁', '下一步', '后一步'])
        self.assertEqual(len({m['id'] for m in msgs}), len(msgs))
        self.assertEqual(msgs[0]['created_at'], '2024-03-09T16:00:00+00:00')
        self.assertEqual(msgs[1]['created_at'], '2024-03-09T16:00:00.123000+00:00')
        self.assertEqual(msgs[1]['phase'], 'commentary')
        self.assertEqual(msgs[3]['client_id'], 'submitted')
        self.assertEqual(msgs[-1]['client_id'], 'other')
        self.assertEqual(msgs[-1]['status'], 'queued')
        self.assertEqual(msgs[-1]['created_at'], '')
        self.assertNotIn('private-', json.dumps(result))

    def test_limits_turns_instead_of_individual_messages(self):
        result = history(self.rpc, 'test', 1)
        self.assertTrue(result['has_more'])
        self.assertEqual([m['content'] for m in result['messages']], ['丙', '丁', '下一步', '后一步'])
        self.assertFalse(any(p.get('turnId') == 'first' for _, p in self.calls))
        for invalid in (0, 101, True, '2', None):
            with self.assertRaises(ValueError):
                history(self.rpc, 'test', invalid)

    def test_only_public_text(self):
        self.pending = []
        self.items = {'t': [
            {'type': 'userMessage', 'id': '1', 'content': [
                text('hello'), {'type': 'localImage', 'path': 'private-path'},
                {'type': 'skill', 'text': 'private-skill'}, text('world')]},
            {'type': 'reasoning', 'text': 'private-summary'},
            {'type': 'functionCallOutput', 'output': 'private-output'},
            {'type': 'commandExecution', 'command': 'private-command'},
            {'type': 'hookPrompt', 'text': 'private-prompt'},
            {'type': 'mcpToolCall', 'arguments': 'private-args'},
            {'type': 'subAgentActivity', 'text': 'private-agent'},
            agent('2', 'private-analysis', phase='analysis'),
            agent('3', 'private-response', moderation={'moderated': True}),
            agent('4', 'private-hidden', moderation={'moderated': False, 'display': {'mode': 'hide'}}),
            agent('5', 'public', phase=None, memoryCitation={'entries': ['private-memory']}),
            agent('6', 'partial', phase='partial_answer'),
        ]}
        result = history(self.rpc, 'test')
        self.assertEqual([m['content'] for m in result['messages']], ['hello\nworld', 'public', 'partial'])
        self.assertNotIn('private-', json.dumps(result))

    def test_queue_to_history_race_and_duplicate_pages(self):
        self.pending += [queued('q3', '丙', 'submitted'), self.pending[0]]
        self.items['second'].append(self.items['second'][-1])
        result = history(self.rpc, 'test')
        self.assertEqual(result['queue_count'], 2)
        self.assertEqual([m['content'] for m in result['messages']].count('丙'), 1)
        self.assertEqual([m['content'] for m in result['messages']].count('丁'), 1)

    def test_lookup_by_client_id_not_submission_id_or_message_text(self):
        self.assertTrue(contains_client_id(self.rpc, 'test', 'other'))
        self.assertEqual({method for method, _ in self.calls}, {'thread/queue/list'})
        self.assertTrue(contains_client_id(self.rpc, 'test', 'submitted'))
        self.items['first'].append({'type': 'reasoning', 'clientId': 'ignored'})
        for absent in ('q1', '甲', '1', 'ignored', None, ''):
            self.assertFalse(contains_client_id(self.rpc, 'test', absent))

    def test_queue_only_and_empty_threads(self):
        self.items = {}
        self.assertEqual(history(self.rpc, 'test')['queue_count'], 2)
        self.pending = []
        self.assertEqual(history(self.rpc, 'test'), {'messages': [], 'has_more': False, 'queue_count': 0})

    def test_legacy_turn_summaries_after_specific_capability_error(self):
        def legacy(method, **params):
            if method == 'thread/items/list':
                raise RuntimeError('thread/items/list is not supported yet')
            if params.get('itemsView') == 'summary':
                return {'data': [{'id': 't', 'items': [
                    user('1', '旧问题', 'old'), {'type': 'reasoning', 'text': 'private-thinking'},
                    agent('2', '旧答复')]}]}
            return self.rpc(method, **params)

        self.pending = []
        result = history(legacy, 'test')
        self.assertEqual([m['content'] for m in result['messages']], ['旧问题', '旧答复'])
        self.assertTrue(contains_client_id(legacy, 'test', 'old'))
        self.assertNotIn('private-', json.dumps(result))

    def test_ambiguous_or_invalid_reads_do_not_report_absence(self):
        def offline(method, **params):
            if method == 'thread/items/list':
                raise RuntimeError('server closed')
            return self.rpc(method, **params)

        with self.assertRaisesRegex(RuntimeError, 'server closed'):
            history(offline, 'test')
        with self.assertRaises(TimeoutError):
            contains_client_id(Mock(side_effect=TimeoutError), 'test', 'x')
        with self.assertRaises(ValueError):
            contains_client_id(Mock(return_value={}), 'test', 'x')
        with self.assertRaises(ValueError):
            history(Mock(return_value={'data': [], 'nextCursor': 'loop'}), 'test')


if __name__ == '__main__':
    unittest.main()
