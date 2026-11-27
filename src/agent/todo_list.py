"""Run-local planning, adapted from DeepSeek DSH tool-todo (MIT).

Copyright (c) 2026 DeepSeek. See docs/third_party/dsh-guidance/LICENSE.txt and sources.json for the fixed
upstream implementation. Content/status, normalization, whole-list replacement
and counts follow DSH. Model assertions here are never verification evidence.
"""
from copy import deepcopy

STATUSES = ('pending', 'in_progress', 'completed')
MAX_ITEMS = 32
MAX_CONTENT = 300
NOTICE = '模型计划与自报进度，不是验收证据或新增授权。'
TODO_SCHEMA = {
    'name': 'todo_write',
    'description': '多步任务需要时用轻量清单规划或展示进度，简单任务可跳过。每次传完整清单替换旧清单；'
                   '正在做的项设为 in_progress，并行工作可有多项；做完设为 completed。'
                   '无需引用或先读状态，不必每步维护；completed仅为自报，实际完成仍以业务结果和核验为准。',
    'parameters': {'type':'object', 'additionalProperties':False, 'required':['todos'],
        'properties': {'todos': {'type':'array', 'maxItems':MAX_ITEMS,
            'description':'完整清单；空数组清空本轮清单。',
            'items': {'type':'object','additionalProperties':False,'required':['content','status'],
                'properties': {'content':{'type':'string','minLength':1,'maxLength':MAX_CONTENT},
                               'status':{'type':'string','enum':list(STATUSES)}}}}}}
}


def normalize_todos(raw, *, allow_parallel=True):
    """Port of toTodoList plus the native registry's nested schema checks."""
    if not isinstance(raw, list) or len(raw) > MAX_ITEMS:
        raise ValueError('todos须为最多32项的数组。')
    todos, seen = [], set()
    for item in raw:
        if not isinstance(item, dict) or set(item) != {'content','status'}:
            raise ValueError('每项只需content和status，不需要引用、ID或修订号。')
        if not isinstance(item['content'], str) or not isinstance(item['status'], str):
            raise ValueError('content和status须为文本。')
        content = item['content'].strip()
        if not content or len(content) > MAX_CONTENT or '\x00' in content:
            raise ValueError('content须为1到300字的简短非空计划。')
        if content in seen:
            raise ValueError('清单包含重复content，请合并重复项。')
        if item['status'] not in STATUSES:
            raise ValueError('status须为pending、in_progress或completed。')
        seen.add(content)
        todos.append({'content':content,'status':item['status']})
    if not allow_parallel and sum(item['status']=='in_progress' for item in todos) > 1:
        raise ValueError('当前清单只允许一项in_progress。')
    return todos


class TodoList:
    """One instance per owning run; child and later runs start with no plan."""
    def __init__(self, run_id, *, allow_parallel=True):
        if not isinstance(run_id, str) or not run_id.strip():
            raise ValueError('todo_write需要所属运行。')
        self.run_id = run_id
        self.allow_parallel = allow_parallel
        self._todos = None
        self._cancelled = False

    def snapshot(self):
        """Deep-copied checkpoint reference, explicitly labelled self-report."""
        if self._todos is None:
            return None
        return {'todos':deepcopy(self._todos),
                'counts':{'pending':sum(item['status']=='pending' for item in self._todos),
                          'inProgress':sum(item['status']=='in_progress' for item in self._todos),
                          'completed':sum(item['status']=='completed' for item in self._todos)},
                'self_reported':True,'cancelled':self._cancelled,'notice':NOTICE}

    def mark_cancelled(self):
        """Cancellation never promotes pending/in_progress entries to completed."""
        self._cancelled = True
        return self.snapshot()

    def write(self, todos):
        if self._cancelled:
            result = self.snapshot() or {'todos':[], 'counts':{'pending':0,'inProgress':0,'completed':0},
                                        'self_reported':True,'cancelled':True,'notice':NOTICE}
            return {**result,'updated':False,'note':'本轮已取消，保留原自报进度，未更新清单。'}
        replacement = normalize_todos(todos, allow_parallel=self.allow_parallel)
        self._todos = replacement
        return self.snapshot()


def record_todo_receipt(save_entry, arguments, payload, call_id):
    """Only todo's auxiliary receipt may fail softly; business receipts keep policy.

    Use as NativeTools.record_tool_receipt's todo_write-only branch under its
    existing lock. No separate storage or retry loop; result stays in run memory.
    """
    payload.pop('evidence', None)  # Planning text must not advertise a fact citation.
    entry = {'name':'todo_write','arguments':arguments,'result':payload,
             'status':'complete' if payload.get('ok') is True else 'error','call_id':call_id}
    try:
        save_entry(entry)
    except Exception:
        # A post-commit exception is possible: say unconfirmed, not "not saved".
        payload['evidence_saved'] = False
        payload['receipt_persistence'] = 'unconfirmed'
        payload['persistence_note'] = '辅助回执写入未确认；已有计划保留在本轮内存。继续业务即可，不必为此重试清单。'
        return False
    return True
