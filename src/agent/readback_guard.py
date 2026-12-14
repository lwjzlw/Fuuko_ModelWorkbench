"""Per-run guard against checkpoint/readback thrash (2026-12-06).

A wire checkpoint keeps only bounded excerpts of earlier tool results,
including earlier history_evidence readbacks. A model that answers every
checkpoint by reading the same receipts back in full refills the window,
triggers the next checkpoint and never advances. Seen with GPT-6.2 under the
150K-character fallback: one turn made 71 checkpoints and 424 readbacks
(4.4M characters) until the raw archive limit stopped it.

The guard counts successful readbacks of one visible location per run. A
different offset (pagination) is a different location; limit and
expected_sha256 are not part of it. The second complete read carries a
notice. Unless advisory, later ones are refused without returning the body; this
applies to repeating one evidence search. The worker ends the run when
refusals keep recurring across model steps. Failed reads are not counted.
"""
from __future__ import annotations

import threading
import hashlib
import json

FULL_READS = 2           # complete readbacks of one location per run
FIND_REPEATS = 2         # identical evidence searches per run
REFUSED_STEPS_LIMIT = 3  # model steps containing refusals before the run stops

READ_NOTICE = ('本轮第 2 次完整回读同一位置。回读正文在下次上下文检查点同样只保留摘录；'
               '同一位置每轮最多完整回读 2 次。需要保留的结论请写进 todo_write（检查点会保留计划），'
               '之后用 history_evidence_find 按关键词取片段，不要再次全文回读。')

ADAPTIVE_NOTICE = ('同一位置已完整回读 2 次。再次需要时优先用 history_evidence_find 定位片段，'
                   '必要结论可写进 todo_write。本次之后该位置的重复回读会被拦截，收到新用户输入后重新计数。')
ADVISORY_NOTICE = '正在重复回读同一位置，可按关键词定位片段或沿用已有证据。本轮只提醒，不因重复回读拒绝返回。'

STOP_MESSAGE = ('模型反复回读历史回执（本轮已拒绝 {refusals} 次重复回读，'
                '涉及 {steps} 个步骤）；为避免空转和计费，已停止本轮，未标记成功。已保存的工具回执保留，'
                '可在下一轮按证据继续。若该模型的上下文窗口未登记，可在来源设置里填写，或换用更大窗口的模型。')


def _text(value):
    return value if isinstance(value, str) else ''


def _offset(value):
    return value if type(value) is int else 0


def location(kind, arguments):
    """Stable identity of one readback target; never includes limit or content hashes."""
    arguments = arguments if isinstance(arguments, dict) else {}
    key = (kind, _text(arguments.get('source_chat_id')), _text(arguments.get('message_id')),
           _text(arguments.get('call_id')), _text(arguments.get('handoff_id')),
           _text(arguments.get('source_id')), _offset(arguments.get('offset')))
    if kind == 'find':
        key += (' '.join(_text(arguments.get('query')).split()).casefold(),)
    return key


def _target(arguments):
    arguments = arguments if isinstance(arguments, dict) else {}
    parts = []
    for name in ('source_chat_id', 'message_id', 'call_id', 'handoff_id', 'source_id'):
        value = _text(arguments.get(name))
        if value:
            parts.append(name + '=' + value[:80])
    offset = _offset(arguments.get('offset'))
    if offset:
        parts.append('offset=' + str(offset))
    return ', '.join(parts) or '当前对话'


class ReadbackProgress:
    """Count refusals without new evidence. Do not retain result bodies."""
    def __init__(self, guard, policy):
        self.guard = guard
        self.adaptive = policy == 'adaptive'
        self.steps = 0
        self.seen = set()

    def new_input(self):
        if self.adaptive:
            self.steps = 0
            self.seen.clear()
            reset = getattr(self.guard, 'new_input', None)
            if callable(reset):
                reset()

    def observe(self, name, arguments, payload):
        if not self.adaptive or not isinstance(payload, dict) or payload.get('ok') is not True:
            return
        if name == 'ask_user':
            self.new_input()
            return
        if not self.steps or name in ('report_progress', 'todo_write', 'toolbox', 'user_followup'):
            return
        result = payload.get('result')
        if isinstance(result, dict) and (result.get('running') or result.get('ok') is False):
            return
        # The same successful operation interleaved with refusals cannot keep
        # extending a loop. Ignore volatile metrics and tool-call IDs.
        digest = result.get('file_sha256') or result.get('source_sha256') if isinstance(result, dict) else None
        key = json.dumps([name, arguments, digest], sort_keys=True, ensure_ascii=True, default=str)
        key = hashlib.sha256(key.encode('ascii')).digest()
        if key not in self.seen:
            self.seen.add(key)
            self.steps = 0

    def refused(self):
        self.steps += 1
        return self.steps >= REFUSED_STEPS_LIMIT


class ReadbackGuard:
    """Thread-safe counters for one worker run; no history content is retained."""

    def __init__(self, policy='classic'):
        self.policy = policy
        self._lock = threading.Lock()
        self._counts = {}
        self.refusals = 0

    def new_input(self):
        if self.policy == 'adaptive':
            with self._lock:
                self._counts.clear()

    def notice(self, kind, count):
        if self.policy == 'advisory':
            return ADVISORY_NOTICE if count >= 2 else ''
        if kind == 'read' and count == FULL_READS:
            return ADAPTIVE_NOTICE if self.policy == 'adaptive' else READ_NOTICE
        return ''

    def admit(self, kind, arguments):
        """Count one successful readback of ``kind`` ('read' or 'find').

        Returns ``(count, refusal_message)``. A refusal message means the
        caller must not return the body; ``refusals`` has been incremented.
        """
        if kind not in ('read', 'find'):
            raise ValueError('readback kind must be read or find')
        key = location(kind, arguments)
        with self._lock:
            count = self._counts.get(key, 0) + 1
            self._counts[key] = count
            allowed = FULL_READS if kind == 'read' else FIND_REPEATS
            if self.policy == 'advisory' or count <= allowed:
                return count, None
            self.refusals += 1
        target = _target(arguments)
        if kind == 'read':
            message = ('本轮已第 ' + str(count) + ' 次完整回读同一位置（' + target + '）。反复回读大段内容可能造成'
                       '压缩循环，本次未返回正文。请改为：'
                       '用 history_evidence_find 按关键词只取需要的片段；把已确认的结论写进 todo_write；'
                       '依据检查点摘录和已有结论继续推进或直接答复，确有缺口时说明缺什么。')
        else:
            message = ('本轮已第 ' + str(count) + ' 次用相同关键词检索同一位置（' + target + '），'
                       '本次未重复返回。请换更具体的关键词或位置，或依据已有结果继续推进、直接答复。')
        return count, message
