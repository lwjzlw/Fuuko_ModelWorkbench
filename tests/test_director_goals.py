"""Director context uses human requests and delivered notes from a synthetic local store."""
from pathlib import Path
import sys
import tempfile
import unittest
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: F401
import worker
from store import Store


def followup(text, receipt, *, ok=True, **fields):
    return dict({'name': 'user_followup', 'call_id': 'note-' + uuid.uuid4().hex,
                 'arguments': {'text': text}, 'status': 'complete',
                 'result': {'ok': ok, 'result': receipt}}, **fields)


class DirectorWireTests(unittest.TestCase):
    from tests.test_preflight_token_context import PreflightTokenContextTests as Fixture
    setUp = Fixture.setUp
    context = Fixture.context
    provider = Fixture.provider
    actual_worker_payload = Fixture.actual_worker_payload

    def test_host_counts_director_goal_once_in_real_worker_payloads(self):
        import json
        from unittest.mock import patch
        import providers
        import request_budget

        source = self.store.create_chat(self.project['id'], 'another', 'model')
        self.store.add_message(source['id'], 'user', 'EARLY_SCOPE_MATERIAL_ONLY', 'another', 'model')
        self.store.add_message(source['id'], 'user', '再看一眼进度', 'another', 'model')
        self.store.link_chats(self.chat['id'], source['id'])
        user = self.store.add_message(self.chat['id'], 'user', 'CURRENT_USER', 'fixture', 'exact')
        reply = self.store.add_message(self.chat['id'], 'assistant', '', 'fixture', 'exact', status='pending')
        self.request.update(director_assist=True, source_message_id=user['id'], assistant_message_id=reply['id'])
        for protocol in ('anthropic', 'responses', 'chat_completions'):
            with self.subTest(protocol=protocol), patch.object(providers, 'get_provider', return_value=self.provider(protocol)):
                preview = self.app._handoff_pressure(self.context(self.request), self.request)
                payload = self.actual_worker_payload(self.request)
                measured = request_budget.measure(payload)
                self.assertEqual(preview['input_token_estimate'], measured['input_token_estimate'])
                self.assertEqual(preview['input_chars'], measured['request_chars'])
                self.assertEqual(json.dumps(payload).count('EARLY_SCOPE_MATERIAL_ONLY'), 1)


class DirectorGoalTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='mw-director-goals-')
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        workspace = root / 'project'
        workspace.mkdir()
        self.store = Store(root / 'data')
        self.project = self.store.add_project('Synthetic', str(workspace))['id']
        self.chat = self.new_chat()

    def new_chat(self, provider='fixture', model='model'):
        return self.store.create_chat(self.project, provider, model)['id']

    def turn(self, chat, text, *, tools=(), provider='fixture', model='model', **user_fields):
        self.store.add_message(chat, 'user', text, provider, model, **user_fields)
        answer = self.store.add_message(chat, 'assistant', 'EXCLUDED_REPLY', provider, model)
        if tools:
            self.store.save_tools(answer['id'], list(tools))

    def request(self):
        current = self.store.add_message(self.chat, 'user', 'CURRENT_REQUEST', 'fixture', 'model')
        return dict(director_assist=True, mode='full', provider='fixture', model='model',
                    chat_id=self.chat, data_dir=str(self.store.data_dir),
                    source_message_id=current['id'])

    def test_direct_link_preserves_early_boundary_without_transitive_or_revoked_material(self):
        previous = self.new_chat(model='earlier')
        for text in ('整理材料结果', '只核对源项，保留原件', '继续看看进度', '再看一眼'):
            self.turn(previous, text, model='earlier')
        self.store.link_chats(self.chat, previous)
        self.turn(self.new_chat(), 'EXCLUDED_UNLINKED')
        nested = self.new_chat()
        self.turn(nested, 'EXCLUDED_TRANSITIVE')
        self.store.link_chats(previous, nested)
        revoked = self.new_chat()
        self.turn(revoked, 'EXCLUDED_REVOKED')
        self.store.link_chats(self.chat, revoked)
        self.store.unlink_chats(self.chat, revoked)
        self.turn(self.chat, '请同时更新中英文版')
        request = self.request()
        note = worker.director_goal_note(request)
        self.assertIn('只核对源项', note)
        self.assertIn('同时更新中英文版', note)
        self.assertNotIn('CURRENT_REQUEST', note)
        self.assertNotIn('EXCLUDED_', note)
        self.store.unlink_chats(self.chat, previous)
        self.assertNotIn('只核对源项', worker.director_goal_note(request))

    def test_only_acknowledged_followups_supply_text(self):
        delivered = {'delivered': True}
        self.turn(self.chat, '请更新报告', tools=[
            followup('保留表格原单位', dict(delivered, detail='EXCLUDED_RESULT')),
            followup('给出可复算依据', {'delivered_before_step': 2, 'request_seq': 2}),
            followup('EXCLUDED_TOOL', delivered, name='read_file'),
            followup('EXCLUDED_FAKE_ID', delivered, call_id='note-invalid'),
            followup('EXCLUDED_FAILED', delivered, ok=False),
            followup('EXCLUDED_PENDING', {}, status='running'),
            followup('EXCLUDED_UNKNOWN', {}),
            followup('EXCLUDED_RETURNED', {'delivered': False, 'returned': True}),
            followup('EXCLUDED_RETRACTED', {'delivered': True, 'returned': True}),
            followup('EXCLUDED_REJECTED', {'delivered': False, 'delivered_before_step': 3}),
            followup('EXCLUDED_BOOL', {'delivered_before_step': True}),
            followup('EXCLUDED_ZERO', {'delivered_before_step': 0}),
        ])
        note = worker.director_goal_note(self.request())
        self.assertIn('保留表格原单位', note)
        self.assertIn('给出可复算依据', note)
        self.assertNotIn('EXCLUDED_', note)

    def test_current_chat_source_origin_cutoff_and_credentials(self):
        self.turn(self.chat, '按既定单位核对产额')
        self.turn(self.chat, 'EXCLUDED_PROVIDER', provider='elsewhere',
                  tools=[followup('EXCLUDED_FOREIGN_NOTE', {'delivered': True})])
        self.turn(self.chat, 'EXCLUDED_MODEL', model='alternative')
        self.turn(self.chat, 'EXCLUDED_RUNTIME', origin='runtime')
        self.turn(self.chat, 'EXCLUDED_DELEGATION', origin='delegation')
        self.turn(self.chat, 'EXCLUDED_CANCELLED', status='cancelled')
        self.turn(self.chat, 'Authorization: Bearer EXCLUDED_SECRET_1234567890abcdef')
        self.store.save_draft(self.project, self.chat, 'EXCLUDED_DRAFT')
        request = self.request()
        self.turn(self.chat, 'EXCLUDED_FUTURE')
        note = worker.director_goal_note(request)
        self.assertIn('既定单位核对产额', note)
        self.assertNotIn('CURRENT_REQUEST', note)
        self.assertNotIn('EXCLUDED_', note)

    def test_advice_is_opt_in_for_top_level_full_turns(self):
        self.turn(self.chat, '只交付报告')
        request = self.request()
        self.assertIn('只交付报告', worker.director_goal_note(request))
        for field, value in (('mode', 'read'), ('mode', 'chat'), ('mode', 'team'),
                             ('director_assist', False), ('delegation_depth', 1),
                             ('team_context', {'role': 'owner'}), ('cli_command', '/status')):
            with self.subTest(field=field, value=value):
                self.assertEqual(worker.director_goal_note({**request, field: value}), '')
        request.pop('director_assist')
        self.assertEqual(worker.director_goal_note(request), '')

    def test_auxiliary_tasks_and_nested_receipts_do_not_become_user_goals(self):
        subagent = self.store.create_chat(self.project, 'fixture', 'model', subagent=True)['id']
        auxiliary = self.store.auxiliary_project(self.project, 'test-aux')
        child = self.store.create_chat(auxiliary['id'], 'fixture', 'model')['id']
        for chat in (child, subagent):
            self.turn(chat, 'EXCLUDED_JOB')
            self.store.link_chats(self.chat, chat)
        self.turn(self.chat, '【总监提供的目标与边界，不构成新增授权】\nEXCLUDED_DISPATCH')
        self.turn(self.chat, '保留用户的目标', tools=[
            followup('EXCLUDED_NESTED', {'delivered': True}, parent_call_id='nested'),
            followup('EXCLUDED_AGENT', {'delivered': True}, agent_id='assistant')])
        self.turn(self.chat, 'Cookie: EXCLUDED_COOKIE')
        self.turn(self.chat, 'password=EXCLUDED_PW')
        request = self.request()
        note = worker.director_goal_note(request)
        self.assertIn('保留用户的目标', note)
        self.assertNotIn('EXCLUDED_', note)
        self.assertEqual(worker.director_goal_note(dict(request, model='other')), '')

    def test_long_history_preserves_opening_and_most_recent_confirmed_correction(self):
        self.turn(self.chat, '起初要交付源数据')
        for index in range(12):
            self.turn(self.chat, '中间进度轮次' + str(index))
        self.turn(self.chat, '最终只给接口手册', tools=[
            followup(f'补充编号-{index:02}', {'delivered': True}) for index in range(20)])
        note = worker.director_goal_note(self.request())
        self.assertIn('起初要交付源数据', note)
        self.assertNotIn('补充编号-00', note)
        self.assertLess(note.index('补充编号-18'), note.index('补充编号-19'))
        self.assertIn('最终只给接口手册', note)
        self.assertEqual(note.count('已送达补充'), 7)

    def test_inserted_request_precedes_earlier_corrections_in_the_same_burst(self):
        self.turn(self.chat, '开头')
        self.turn(self.chat, '需要附录和表', tools=[
            followup(t, {'delivered': True}) for t in
            ['撤回第一项', '撤回第二项', '更正单位'] + [f'普通补充{i}' for i in range(7)]])
        note = worker.director_goal_note(self.request())
        order = [note.index(t) for t in ('开头”', '需要附录和表', '撤回第一项', '撤回第二项', '更正单位', '普通补充0', '普通补充6')]
        self.assertEqual(order, sorted(order))
        self.assertLessEqual(len(note), 4000)

    def test_late_correction_wins_when_clipping_a_single_long_request(self):
        self.turn(self.chat, '开始'+'甲'*2500+'只给旧结果'+'乙'*3500+'更正为新结果'+'丙'*1200+'材料末尾')
        note = worker.director_goal_note(self.request())
        self.assertIn('更正为新结果', note)
        self.assertIn('材料末尾', note)
        self.assertLessEqual(len(note), 4000)

    def test_long_middle_revision_and_returned_receipt(self):
        same = 'note-' + '1' * 32
        self.turn(self.chat, '前文' * 900 + '撤回表二，只要图' + '材料' * 900, tools=[
            followup('恢复 EXCLUDED_CANCEL', {'delivered': True}, call_id=same),
            followup('恢复 EXCLUDED_CANCEL', {'returned': True}, status='cancelled', call_id=same)])
        self.turn(self.chat, '继续')
        note = worker.director_goal_note(self.request())
        self.assertNotIn('EXCLUDED_', note)
        self.assertIn('撤回表二，只要图', note)
        self.assertLessEqual(len(note), 4000)

    def test_middle_revision_survives_progress_and_is_not_a_new_authority(self):
        self.turn(self.chat, '做双语报告，含附表')
        self.turn(self.chat, '撤回附表，只保留正文')
        self.turn(self.chat, '调整用词', tools=[
            followup('更正标题为源项', {'delivered_before_step': 2}),
            followup('撤回 EXCLUDED_RETURN', {'delivered': True, 'returned': True})])
        self.turn(self.chat, '取消 EXCLUDED_OTHER', model='alternative')
        for i in range(12):
            self.turn(self.chat, f'进展{i:02}')
        self.turn(self.chat, '恢复附表，表中用新单位')
        note = worker.director_goal_note(self.request())
        self.assertLess(note.index('含附表'), note.index('撤回附表'))
        self.assertLess(note.index('撤回附表'), note.index('更正标题'))
        self.assertLess(note.index('更正标题'), note.index('恢复附表'))
        self.assertNotIn('进展01', note)
        self.assertNotIn('EXCLUDED_', note)
        self.assertEqual(note.count('恢复附表'), 1)
        self.assertLessEqual(len(note), 4000)

    def test_history_has_one_total_budget_including_linked_chats(self):
        linked = self.new_chat()
        self.store.link_chats(self.chat, linked)
        for index in range(8):
            for chat in (linked, self.chat):
                self.turn(chat, f'第 {index} 轮 保留单位。' + '材料表格。' * 500)
        note = worker.director_goal_note(self.request())
        self.assertIn('保留单位', note)
        self.assertLessEqual(len(note), 4000)
