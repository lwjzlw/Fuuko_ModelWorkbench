"""Real worker loop with synthetic model/tool responses; no model or network IO."""
from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401
import worker
from native_tools import ToolError


class SyntheticTools:
    schemas = [{'name': 'read_file', 'description': 'synthetic fixture',
                'parameters': {'type': 'object', 'properties': {'path': {'type': 'string'}}}}]

    def __init__(self, request, emit):
        self.workspace = Path(request['workspace'])
        self.calls = []

    def project_instructions(self):
        return ''

    def call(self, name, arguments):
        self.calls.append((name, arguments))
        return {'path': arguments['path'], 'content': 'synthetic evidence'}

    def remember_receipt(self, name, output):
        pass


class TeamWorkerBudgetTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mw-team-worker-budget-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.base = {'provider': 'fixture', 'model': 'fixture-model', 'workspace': str(self.root),
                     'data_dir': str(self.root / 'data'), 'run_id': '1' * 32, 'project_id': 'fixture-project',
                     'mode': 'full', 'messages': [{'role': 'user', 'content': 'Complete the assigned work.'}],
                     'team_context': {'team_id': 'fixture-team', 'task_id': 'fixture-task'},
                     'delegation_depth': 1, 'delegation_enabled': False}

    def checked(self, **overrides):
        return worker.checked_request({**self.base, **overrides})

    def simulate(self, request, *, finish=3, incomplete_first=False, clock=None):
        events, seen = [], {'steps': [], 'notices': [], 'tool_instances': []}
        class Session:
            def __init__(self, **kwargs):
                seen['initial'] = kwargs

            def step(self, **kwargs):
                seen['steps'].append(kwargs)
                number = len(seen['steps'])
                if incomplete_first and number == 1:
                    return {'text': 'partial', 'calls': [], 'status': 'incomplete', 'stop_reason': 'max_tokens'}
                if number >= finish:
                    return {'text': 'VERIFIED_FINAL', 'calls': []}
                return {'text': '', 'calls': [{'id': 'read-' + str(number), 'name': 'read_file',
                                               'arguments': {'path': 'part-' + str(number)}}]}

            def resume_with_host_notice(self, notice):
                seen['notices'].append(notice)
                return True

        def tools(request, **kwargs):
            instance = SyntheticTools(request, **kwargs)
            seen['tool_instances'].append(instance)
            return instance

        error = None
        with patch.object(worker, 'emit', side_effect=lambda kind, **values: events.append({'type': kind, **values})), \
             patch.object(worker, 'global_rules', return_value=''), \
             patch.object(worker, 'cli_source', return_value=None), \
             patch.object(worker.transport, 'configure'):
            try:
                seen['exit_code'] = worker.run(request, session_factory=Session, tools_factory=tools,
                                               **({'clock': clock} if clock else {}))
            except ToolError as exc:
                error = exc
        seen['events'] = events
        return seen, error

    def test_team_missing_or_null_max_steps_has_no_default_limit(self):
        self.assertIsNone(self.checked()['max_steps'])
        self.assertIsNone(self.checked(max_steps=None)['max_steps'])
        self.assertEqual(self.checked()['timeout'], 0)

    def test_team_explicit_positive_budget_has_no_legacy_512_ceiling(self):
        self.assertEqual(self.checked(max_steps=1000)['max_steps'], 1000)
        for invalid in (0, -1, True, 1.5, '1000'):
            with self.subTest(invalid=invalid), self.assertRaises(ToolError):
                self.checked(max_steps=invalid)

    def test_ordinary_default_range_and_null_rejection_are_unchanged(self):
        self.assertEqual(self.checked(team_context=None)['max_steps'], 48)
        self.assertEqual(self.checked(team_context={})['max_steps'], 48)
        self.assertEqual(self.checked(team_context=None, max_steps=512)['max_steps'], 512)
        for invalid in (None, 0, -1, True, 513):
            with self.subTest(invalid=invalid), self.assertRaises(ToolError):
                self.checked(team_context=None, max_steps=invalid)

    def test_unbounded_team_loop_passes_old_48_400_and_512_limits(self):
        seen, error = self.simulate(self.checked(max_steps=None), finish=515)
        self.assertIsNone(error)
        self.assertEqual(seen['exit_code'], 0)
        self.assertEqual(len(seen['steps']), 515)
        self.assertEqual(len(seen['tool_instances'][0].calls), 514)
        results = [e for e in seen['events'] if e['type'] == 'result']
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]['steps'], 515)
        self.assertEqual(results[0]['text'], 'VERIFIED_FINAL')

    def test_explicit_team_limit_still_stops_without_false_final(self):
        seen, error = self.simulate(self.checked(max_steps=2), finish=3)
        self.assertEqual(error.code, 'step_limit')
        self.assertEqual(len(seen['steps']), 2)
        self.assertFalse(any(e['type'] == 'result' for e in seen['events']))

    def test_ordinary_limit_still_stops_at_same_step(self):
        seen, error = self.simulate(self.checked(team_context=None, delegation_depth=0, max_steps=2), finish=3)
        self.assertEqual(error.code, 'step_limit')
        self.assertEqual(len(seen['steps']), 2)
        self.assertFalse(any(e['type'] == 'result' for e in seen['events']))

    def test_unbounded_output_continuation_can_finish(self):
        seen, error = self.simulate(self.checked(max_steps=None), finish=2, incomplete_first=True)
        self.assertIsNone(error)
        self.assertEqual(len(seen['notices']), 1)
        self.assertEqual(len(seen['steps']), 2)
        self.assertTrue(any(e['type'] == 'status' and e.get('phase') == 'output_continuation' for e in seen['events']))
        self.assertFalse(any('user_notes' in step for step in seen['steps']))

    def test_unbounded_budget_can_continue_until_running_command_is_settled(self):
        live = [{'session_id': 'owned-command', 'call_id': 'launch', 'elapsed_seconds': 1}]
        # First apparent final is resumed because the host still owns a live
        # command; the second final is accepted after that command settles.
        with patch.object(worker, 'running_command_facts', side_effect=[live, []]):
            seen, error = self.simulate(self.checked(max_steps=None), finish=1)
        self.assertIsNone(error)
        self.assertEqual(len(seen['steps']), 2)
        self.assertEqual(len(seen['notices']), 1)
        self.assertTrue(any(e['type'] == 'status' and e.get('phase') == 'command_continuation' for e in seen['events']))

    def test_last_explicit_step_cannot_continue_past_user_budget(self):
        seen, error = self.simulate(self.checked(max_steps=1), finish=2, incomplete_first=True)
        self.assertIsNotNone(error)
        self.assertEqual(len(seen['steps']), 1)
        self.assertEqual(seen['notices'], [])
        self.assertFalse(any(e['type'] == 'result' for e in seen['events']))

    def test_unbounded_steps_still_respect_explicit_runtime(self):
        moments = iter([0, 0, 31])
        seen, error = self.simulate(self.checked(max_steps=None, timeout=30), finish=3,
                                    clock=lambda: next(moments, 31))
        self.assertEqual(error.code, 'task_timeout')
        self.assertLessEqual(len(seen['steps']), 1)
        self.assertFalse(any(e['type'] == 'result' for e in seen['events']))

    def test_team_skips_legacy_delegation_budget_context(self):
        for limit in (None, 2, 1000):
            request = self.checked(max_steps=limit)
            self.assertIsNone(worker.delegation_budget_context(request, 1))
            self.assertNotIn('delegation_step_budget', worker.initial_turn_note(request))
        legacy = self.checked(team_context=None, max_steps=2)
        self.assertEqual(worker.delegation_budget_context(legacy, 1)['remaining_including_current'], 2)

    def test_team_does_not_expose_legacy_delegation_even_if_flag_is_set(self):
        request = self.checked(delegation_depth=0, delegation_enabled=True, delegation_protocol_version=2)
        tools = SyntheticTools(request, emit=lambda *args, **kwargs: None)
        schemas, local = worker.session_schema_parts(request, tools, interactive=True)
        forbidden = {'delegate_task', 'delegation_read', 'delegation_review', 'delegation_revise'}
        self.assertFalse(forbidden & {s['name'] for s in schemas})
        self.assertFalse(forbidden & set(local))
        self.assertEqual(worker.parallel_delegations(request, lambda *args, **kwargs: None, [], {}, 1), {})
        ordinary = {**request, 'team_context': None, 'max_steps': 48}
        schemas, local = worker.session_schema_parts(ordinary, tools, interactive=True)
        self.assertTrue(forbidden <= set(local))


if __name__ == '__main__':
    unittest.main()
