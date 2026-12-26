"""Exercise Codex usage with synthetic app-server event traces; no real accounts."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401
import cli_codex as cli


def tokens(n):
    return dict(inputTokens=n*12, cachedInputTokens=n*7, cacheWriteInputTokens=n,
                outputTokens=n*2, reasoningOutputTokens=n, totalTokens=n*14)


class CodexUsageTests(unittest.TestCase):
    def setUp(self):
        self.state = cli.Turn(lambda *a, **kw: None, None)
        self.state.thread_id = 'main'
        self.state.turn_id = 'new'

    def update(self, total, last=1, *, thread='main', turn='new'):
        snapshot = {}
        if total is not None:
            snapshot['total'] = tokens(total)
        if last is not None:
            snapshot['last'] = tokens(last)
        self.state.notify('thread/tokenUsage/updated',
                          dict(threadId=thread, turnId=turn, tokenUsage=snapshot))

    def check_usage(self, n):
        self.assertEqual(self.state.usage, dict(input_tokens=n*12, output_tokens=n*2,
                         input_tokens_details=dict(cached_tokens=n*7, cache_write_tokens=n),
                         output_tokens_details=dict(reasoning_tokens=n)))

    def test_fresh_turn_with_steer_replay_and_identical_requests(self):
        # Installed app-server sends 14,14,28 on steer, all with last=14.
        self.update(1)
        self.update(1)
        self.check_usage(1)
        self.update(2)
        self.update(1)
        self.check_usage(2)

    def test_resume_replays_old_turn_and_missing_intermediate_update(self):
        self.state.turn_id = None
        self.update(500, turn='previous')
        self.assertEqual(self.state.usage, {})
        self.state.command = 'compact'
        self.update(500, turn='previous')
        self.assertEqual(self.state.usage, {})
        self.state.command = ''
        self.state.notify('turn/started', {'threadId':'main', 'turn':{'id':'new'}})
        self.update(502, last=2)
        self.check_usage(2)
        self.update(505)
        self.update(500, turn='previous')
        self.state.children['child'] = {'agent_id':'other'}
        self.update(1000, thread='child')
        self.update(1500, thread='unrelated')
        self.check_usage(5)

    def test_queued_turn_gets_new_baseline(self):
        self.update(101)
        self.update(102)
        self.check_usage(2)
        self.state.finished_turns.add('new')
        self.state.turn_id = None
        self.state.reset_usage()
        self.update(102)
        self.state.turn_id = 'next'
        self.update(103, turn='next')
        self.update(103, turn='next')
        self.check_usage(1)

    def test_last_only_legacy_events_are_snapshots(self):
        self.update(None, 2)
        self.update(None, 2)
        self.check_usage(2)
        self.update(None, 3)
        self.check_usage(3)

    def test_total_without_last_never_charges_thread_history(self):
        self.update(9000, last=None)
        self.update(9000, last=None)
        self.assertEqual(self.state.usage, {})
        self.update(9001, last=None)
        self.check_usage(1)
        self.update(9001, last=None)
        self.state.done = True
        self.update(9002)
        self.check_usage(1)

    def test_missing_counts_remain_unknown_and_explicit_zeros_survive(self):
        self.state.notify('thread/tokenUsage/updated', dict(tokenUsage=dict(
            last=dict(outputTokens=4, reasoningOutputTokens=0), total=dict(outputTokens=31))))
        self.assertEqual(self.state.usage, {'output_tokens':4, 'output_tokens_details':{'reasoning_tokens':0}})
        self.state.reset_usage()
        self.state.notify('thread/tokenUsage/updated', dict(tokenUsage=dict(
            last=dict(inputTokens=23, cacheWriteInputTokens=0), total=dict(inputTokens=200))))
        self.assertEqual(self.state.usage, {'input_tokens':23, 'input_tokens_details':{'cache_write_tokens':0}})

    def test_malformed_notification_does_not_erase_usage(self):
        self.update(50)
        for payload in (None, [], {'total':None}, {'last': {'outputTokens': False, 'inputTokens': -1}}):
            self.state.notify('thread/tokenUsage/updated', dict(tokenUsage=payload))
        self.check_usage(1)


if __name__ == '__main__':
    unittest.main()
