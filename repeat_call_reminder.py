"""DSH repeat-tool-reminder's advisory chain, adapted to MW host context.

Source: deepseek-ai/deepseek-harness at ce7073d51254c26cd63b22a60835b8f948deb447,
packages/guard/repeat-tool-reminder/src/index.ts (MIT, Copyright 2026 DeepSeek).
Original source and full MIT license: docs/third_party/dsh-guidance/.
"""
import json


class RepeatCallReminder:
    """One current chain per agent; observe every outcome, never veto a call."""

    def __init__(self, *, exclude=()):
        self.exclude = frozenset(exclude)
        self.reset()

    def reset(self):
        self.key = None
        self.count = 0
        self.pending = None

    def observe(self, name, arguments, unsuccessful=None):
        # Excluded progress tools are transparent: neither count nor reset.
        # Outcomes (success, error or denial) deliberately do not affect the key.
        if name in self.exclude:
            return None
        try:
            key = json.dumps([name, arguments], ensure_ascii=False, sort_keys=True,
                             separators=(',', ':'), allow_nan=False)
        except (TypeError, ValueError, RecursionError):
            self.reset()  # Non-JSON alternate executors retain their own error path.
            return None
        self.count = self.count + 1 if key == self.key else 1
        self.key = key
        if self.count in (3, 5, 8):
            # Keep only the latest notice if a single batch crosses milestones.
            # Do not copy arguments, secrets or tool-result prose into host text.
            self.pending = {'origin':'host_runtime',
                'source':{'kind':'repeat-tool-reminder', 'form':'notice'}, 'count':self.count,
                'notice':'正在重复相同工具和参数。先检查上次结果；任务未完成时可换方法或参数，'
                         '已有足够证据时直接交付。此提醒不是用户补充或新授权，也不代表工具成功。'}
        return None

    def take(self):
        notice, self.pending = self.pending, None
        return notice
