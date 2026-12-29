import tempfile
import unittest
from unittest.mock import patch

import mw_paths
from team_budget import TeamBudget, TeamBudgetError


def route(identity='route', currency='USD', subscription=False):
    return {'route_id': identity, 'provider': 'p', 'model': 'm', 'source_kind': 'cli' if subscription else 'api',
            'protocol': 'responses', 'access_channel': 'native_login' if subscription else 'api',
            'account_pool': 'pool', 'config_fingerprint': 'version-1',
            'price': None if subscription else {'currency': currency, 'input_per_million': 2,
                    'cached_input_per_million': 1, 'output_per_million': 10}}


def event(step=1, **extra):
    return {'type': 'usage', 'step': step, 'protocol': 'responses',
            'raw': {'input_tokens': 1000, 'input_tokens_details': {'cached_tokens': 400, 'cache_write_tokens': 0},
                    'output_tokens': 100, 'output_tokens_details': {'reasoning_tokens': 90}}, **extra}


class TeamBudgetTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.budget = TeamBudget(self.temp.name)

    def test_start_idempotent_and_rebinding_rejected(self):
        self.assertTrue(self.budget.start('t', 'r', route(), {}, 'director')['started'])
        self.assertFalse(self.budget.start('t', 'r', route(), {}, 'director')['started'])
        with self.assertRaises(TeamBudgetError):
            self.budget.start('t', 'r', route('other'), {}, 'director')
        self.assertEqual(self.budget.snapshot('t')['run_count'], 1)

    def test_cache_and_reasoning_not_counted_twice_and_events_deduplicated(self):
        self.budget.start('t', 'r', route(), {}, 'director')
        self.budget.observe('t', 'r', event(), steps=1)
        self.budget.observe('t', 'r', event(), steps=1)
        self.budget.observe('t', 'r', steps=1, status='completed')
        cash = self.budget.snapshot('t')['cash'][0]
        self.assertAlmostEqual(cash['estimated'], .0026)
        self.assertIsNone(cash['confirmed'])
        self.assertEqual(cash['priced_requests'], 1)
        self.assertEqual(self.budget.snapshot('t')['steps'], 1)

    def test_actual_cost_replaces_estimate_for_same_request(self):
        self.budget.start('t', 'r', route())
        self.budget.observe('t', 'r', event())
        self.budget.observe('t', 'r', event(confirmed_cost={'amount': .003, 'currency': 'USD'}))
        cash = self.budget.snapshot('t')['cash'][0]
        self.assertEqual(cash['confirmed'], .003)
        self.assertIsNone(cash['estimated'])

    def test_all_team_roles_and_cumulative_steps_share_budget(self):
        for run, role in (('d', 'director'), ('e', 'executor'), ('v', 'reviewer')):
            self.budget.start('t', run, route(), {}, role)
            self.budget.observe('t', run, event(), steps=2)
            self.budget.observe('t', run, steps=1)
        result = self.budget.check('t', {'max_steps': 6})
        self.assertTrue(result['stop'])
        self.assertEqual(result['cost']['known_steps'], 6)
        self.assertFalse(self.budget.check('t', {})['stop'])

    def test_currencies_never_mixed(self):
        for run, currency in (('usd', 'USD'), ('cny', 'CNY')):
            self.budget.start('t', run, route(currency=currency))
            self.budget.observe('t', run, event())
        result = self.budget.check('t', {'max_cash': .004, 'cash_currency': 'CNY'})
        self.assertFalse(result['stop'])
        self.assertEqual(len(result['cost']['cash']), 2)
        self.assertTrue(result['warnings'])

    def test_unknown_price_and_usage_are_not_zero(self):
        unknown = route(); unknown['price'] = None
        self.budget.start('t', 'r', unknown)
        self.budget.observe('t', 'r', event(), steps=1)
        snapshot = self.budget.snapshot('t')
        self.assertEqual(snapshot['cash'], [])
        self.assertEqual(snapshot['unknown_requests'], 1)
        self.assertTrue(self.budget.check('t', {'max_cash': 1})['warnings'])
        self.assertFalse(self.budget.check('t', {'max_cash': 1})['stop'])
        self.budget.start('t', 'priced', route())
        self.budget.observe('t', 'priced', event(), steps=1)
        self.assertFalse(self.budget.snapshot('t')['cash'][0]['complete'])
        self.assertIsNone(self.budget.snapshot('t')['cash'][0]['amount'])

    def test_missing_cache_split_leaves_partial_estimate_and_no_invented_tariff(self):
        self.budget.start('t', 'r', route())
        self.budget.observe('t', 'r', {'event_id': 'x', 'protocol': 'responses',
                            'raw': {'input_tokens': 1000, 'output_tokens': 100}})
        cash = self.budget.snapshot('t')['cash'][0]
        self.assertEqual(cash['estimated'], .001)
        self.assertFalse(cash['complete'])
        self.assertIsNone(cash['amount'])
        self.assertEqual(cash['unknown_requests'], 1)

    def test_unknown_cost_holds_only_dispatch_and_can_be_cleared(self):
        settings = {'pause_on_unknown_cost': True}
        self.budget.start('t', 'r', route(), role='coordinator')
        self.assertFalse(self.budget.check('t', settings)['dispatch_paused'])
        partial = event(raw={'input_tokens': 1000, 'output_tokens': 100})
        self.budget.observe('t', 'r', partial)
        self.assertFalse(self.budget.check('t', {})['dispatch_paused'])
        hold = self.budget.check('t', settings)
        self.assertTrue(hold['dispatch_paused'])
        self.assertFalse(hold['stop'], 'the watcher must not cancel running work')
        self.assertEqual(hold['cost']['metered_unknown_requests'], 1)
        self.assertEqual(hold['cost']['metered_runs_without_usage'], 0)
        self.assertIn(hold['dispatch_pause_reason'], hold['warnings'])
        self.assertTrue(self.budget.check('t', {**settings, 'max_cash': 0})['stop'])
        self.budget.observe('t', 'r', event(confirmed_cost={'currency': 'CNY', 'amount': 0}))
        self.assertFalse(self.budget.check('t', settings)['dispatch_paused'])

    def test_missing_metered_usage_counts_only_after_settlement(self):
        settings = {'pause_on_unknown_cost': True}
        self.budget.start('t', 'sub', route(subscription=True))
        self.budget.observe('t', 'sub', status='complete')
        self.budget.start('t', 'local', {**route(), 'price': None, 'billing_kind': 'unknown'})
        self.budget.observe('t', 'local', event(), status='complete')
        self.budget.start('t', 'new', route())
        self.budget.start('t', 'missing', route())
        self.assertFalse(self.budget.check('t', settings)['dispatch_paused'])
        self.budget.observe('t', 'missing', status='complete')
        hold = TeamBudget(self.temp.name).snapshot('t', settings)
        self.assertTrue(hold['dispatch_paused'])
        self.assertEqual(hold['metered_runs_without_usage'], 1)
        self.assertEqual(hold['metered_unknown_requests'], 0)
        self.assertEqual(hold['runs_without_usage'], 3)
        self.assertEqual(hold['active_runs'], 1)
        self.budget.observe('t', 'missing', event())
        self.assertFalse(self.budget.check('t', settings)['dispatch_paused'])

    def test_missing_business_attempt_keeps_confirmed_preflight_and_pauses_dispatch(self):
        self.budget.start('t', 'r', {**route(), 'price': {'currency': 'USD', 'per_request': 2}})
        paid = dict(type='compaction_usage', stage='preflight', event_id='preflight:job', raw={},
                    confirmed_cost={'amount': .25, 'currency': 'USD'})
        gap = dict(type='usage', event_id='unreported:1:1', raw={}, usage_missing=True)
        for receipt in [paid, gap] * 2:
            self.budget.observe('t', 'r', receipt)
        self.budget.observe('t', 'r', status='error')
        snapshot = self.budget.snapshot('t', {'pause_on_unknown_cost': True})
        self.assertTrue(snapshot['dispatch_paused'])
        self.assertEqual(snapshot['metered_unknown_requests'], 1)
        self.assertEqual(snapshot['cash'][0]['known_total'], .25)
        self.assertIsNone(snapshot['cash'][0]['amount'])
        self.assertIsNone(self.budget.evaluation_metrics('t','r')['cash_amount'])
        self.assertEqual(snapshot['runs'][0]['usage']['requests'], 2)

    def test_subscription_is_separate_and_cli_steps_unknown(self):
        self.budget.start('t', 'r', route(subscription=True))
        self.budget.observe('t', 'r', event(), status='completed')
        snapshot = self.budget.snapshot('t')
        self.assertIsNone(snapshot['steps'])
        self.assertEqual(snapshot['cash'], [])
        self.assertIsNone(snapshot['subscriptions'][0]['cash_attribution'])
        self.assertIsNone(snapshot['subscriptions'][0]['remaining'])
        self.assertTrue(self.budget.check('t', {'max_steps': 10})['warnings'])

    def test_wall_time_survives_reopen_and_resume_includes_pause(self):
        with patch('team_budget.time.time', return_value=100):
            self.budget.start('t', 'r1', route())
        with patch('team_budget.time.time', return_value=110):
            self.budget.observe('t', 'r1', status='completed')
        reopened = TeamBudget(self.temp.name)
        with patch('team_budget.time.time', return_value=200):
            self.assertEqual(reopened.snapshot('t')['wall_seconds'], 10)
            reopened.start('t', 'r2', route())
            result = reopened.check('t', {'max_runtime': 50})
        self.assertTrue(result['stop'])
        self.assertEqual(result['cost']['wall_seconds'], 100)
        self.assertTrue(result['cost']['wall_includes_pauses'])

    def test_usage_full_snapshot_replaces_prior_events_and_compaction_is_separate(self):
        self.budget.start('t', 'r', route())
        self.budget.observe('t', 'r', event(), steps=1)
        self.budget.observe('t', 'r', {**event(), 'type': 'compaction_usage'})
        self.assertEqual(self.budget.snapshot('t')['runs'][0]['usage']['requests'], 2)
        self.assertEqual(self.budget.snapshot('t')['known_steps'], 2)
        self.budget.observe('t', 'r', [event()])
        self.assertEqual(self.budget.snapshot('t')['runs'][0]['usage']['requests'], 1)

    def test_terminal_status_does_not_reopen_and_zero_cash_explicitly_blocks_metered(self):
        self.budget.start('t', 'r', route())
        self.budget.observe('t', 'r', status='failed')
        self.budget.observe('t', 'r', status='running')
        self.assertEqual(self.budget.snapshot('t')['active_runs'], 0)
        self.assertTrue(self.budget.check('t', {'max_cash': 0})['stop'])


if __name__ == '__main__':
    unittest.main()
