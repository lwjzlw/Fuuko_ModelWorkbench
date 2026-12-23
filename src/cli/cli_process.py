"""Persist public CLI progress without exposing native reasoning or private state."""
from __future__ import annotations

import threading

from store import Store


class ProcessRecorder:
    """Wrap the public adapter event sink; tool boundaries finish streamed notes.

    Adapters with explicit commentary phases may emit text/segment.final=False.
    Other adapters stream public text, then start a tool: that text is progress.
    The remaining draft belongs to the answer and is never guessed to be progress.
    A segment of kind 'thought' is the CLI's own reasoning summary: saved apart
    from public text (display only) and it never consumes the pending draft.
    """
    def __init__(self, request, emit):
        self.emit = emit
        self.message_id = request.get('assistant_message_id')
        self.data_dir = request.get('data_dir')
        self.store = None
        self.pending = ''
        self.seq = 0
        self.warned = False
        self.started_tools = set()
        self.lock = threading.RLock()

    def _save(self, text, step=None, origin=None, kind='text', elapsed_ms=None):
        if not text.strip() and not (kind == 'thought' and type(elapsed_ms) is int):
            return  # only a thought may be a bare duration (its text withheld by the CLI)
        self.seq += 1
        segment = {'seq': self.seq, 'step': step if type(step) is int and step >= 1 else self.seq,
                   'final': False, 'saved': False}
        if origin:
            segment.update(origin)
        if kind == 'thought':
            segment['kind'] = 'thought'
            if type(elapsed_ms) is int and elapsed_ms >= 0:
                segment['elapsed_ms'] = elapsed_ms
        try:
            if self.message_id and self.data_dir:
                if self.store is None:
                    self.store = Store(self.data_dir)
                self.store.save_process_segment(self.message_id, self.seq, segment['step'], text,
                                                kind=kind, elapsed_ms=segment.get('elapsed_ms'), origin=origin or None)
                segment['saved'] = True
        except Exception:
            pass  # A history failure must not replay a CLI task or hide its output.
        if not segment['saved'] and not self.warned:
            self.warned = True
            self.emit('status', text='部分 CLI 工作过程未能写入历史；当前显示仍保留。')
        self.emit('text', text=text, segment=segment, **(origin or {}))

    def __call__(self, kind, **values):
        with self.lock:
            if kind == 'delta':
                if values.get('reset'):
                    self.pending = ''
                elif isinstance(values.get('text'), str):
                    self.pending += values['text']
            elif kind == 'text':
                segment = values.get('segment')
                origin = {key: values[key] for key in ('parent_call_id', 'agent_id', 'agent_label') if values.get(key)}
                if isinstance(segment, dict) and segment.get('kind') == 'thought':
                    if not origin and self.pending.strip():
                        self._save(self.pending)  # text shown before this thought keeps its place
                        self.pending = ''
                    self._save(str(values.get('text', '')), segment.get('step'), origin, 'thought', segment.get('elapsed_ms'))
                    return
                if not origin:
                    self.pending = ''
                if isinstance(segment, dict) and segment.get('final') is False:
                    self._save(str(values.get('text', '')), segment.get('step'), origin)
                    return
            elif kind == 'tool' and values.get('status') in ('running', 'waiting'):
                identity = values.get('call_id')
                started = identity and identity in self.started_tools
                if identity:
                    self.started_tools.add(identity)
                if not started and not any(values.get(k) for k in ('parent_call_id', 'agent_id', 'agent_label')) and self.pending.strip():
                    self._save(self.pending)
                    self.pending = ''
            elif kind == 'error':
                if self.pending.strip():
                    self._save(self.pending)
                self.pending = ''
            elif kind == 'result':
                self.pending = ''
            self.emit(kind, **values)
