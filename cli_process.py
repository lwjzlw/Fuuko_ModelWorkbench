"""Persist public CLI progress without exposing native reasoning or private state."""
from __future__ import annotations

import threading

from store import Store, MAX_PROCESS_SEGMENT_CHARS, PROCESS_TRUNCATED_MARKER


class ProcessRecorder:
    """Wrap the public adapter event sink; tool boundaries finish streamed notes.

    Adapters with explicit commentary phases may emit text/segment.final=False.
    Other adapters stream public text, then start a tool: that text is progress.
    The remaining draft belongs to the answer and is never guessed to be progress.
    """
    def __init__(self, request, emit):
        self.emit = emit
        self.message_id = request.get('assistant_message_id')
        self.data_dir = request.get('data_dir')
        self.store = None
        self.pending = ''
        self.seq = 0
        self.warned = False
        self.lock = threading.RLock()

    def _save(self, text, step=None):
        if not text.strip():
            return
        self.seq += 1
        if len(text) > MAX_PROCESS_SEGMENT_CHARS:
            text = text[:MAX_PROCESS_SEGMENT_CHARS-len(PROCESS_TRUNCATED_MARKER)] + PROCESS_TRUNCATED_MARKER
        segment = {'seq': self.seq, 'step': step if type(step) is int and 1 <= step <= 1024 else min(self.seq, 1024),
                   'final': False, 'saved': False}
        try:
            if self.message_id and self.data_dir:
                if self.store is None:
                    self.store = Store(self.data_dir)
                self.store.save_process_segment(self.message_id, self.seq, segment['step'], text)
                segment['saved'] = True
        except Exception:
            pass  # A history failure must not replay a CLI task or hide its output.
        if not segment['saved'] and not self.warned:
            self.warned = True
            self.emit('status', text='部分 CLI 工作过程未能写入历史；当前显示仍保留。')
        self.emit('text', text=text, segment=segment)

    def __call__(self, kind, **values):
        with self.lock:
            if kind == 'delta':
                if values.get('reset'):
                    self.pending = ''
                elif isinstance(values.get('text'), str):
                    # Keep a bounded preview; _save adds the same visible marker as Store.
                    self.pending = (self.pending + values['text'])[:MAX_PROCESS_SEGMENT_CHARS+1]
            elif kind == 'text':
                segment = values.get('segment')
                self.pending = ''
                if isinstance(segment, dict) and segment.get('final') is False:
                    self._save(str(values.get('text', '')), segment.get('step'))
                    return
            elif kind == 'tool' and values.get('status') in ('running', 'waiting'):
                if not values.get('parent_call_id') and not values.get('agent_id') and self.pending.strip():
                    self._save(self.pending)
                    self.pending = ''
            elif kind == 'error':
                if self.pending.strip():
                    self._save(self.pending)
                self.pending = ''
            elif kind == 'result':
                self.pending = ''
            self.emit(kind, **values)
