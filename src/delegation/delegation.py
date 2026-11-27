"""Host-side synchronous child execution, with narrow public-result readback.

The host supplies trusted run identity and starts its usual worker. Model
arguments cannot select credentials, endpoints, administrator mode or ancestors.
The host must atomically check global capacity in start_child before spawning.
"""
from __future__ import annotations

import hashlib
import re
import threading
import time

from delegation_store import ACTIVE, TERMINAL, DelegationError, DelegationStore


DELEGATE_SCHEMA = {'name':'delegate_task',
    'description':'委派一个明确子任务，父任务等待其结束后继续；同一步可发多个，按预算和执行容量有界并行。初始子任务无固定数量上限；仅顶层完全访问可发起，一层，使用当前来源和模型。full 子任务在开发副本里改，结束后自动汇入。拆分时尽量让各子任务改不同文件，并用 scope 写明各自负责的路径。累计计入总步骤并保留父收尾预算，只传必要材料，子结果需由你核验。',
    'parameters':{'type':'object','additionalProperties':False,'required':['task'],'properties':{
        'task':{'type':'string','maxLength':24000,'description':'目标、交付物和验收要求'},
        'context':{'type':'string','maxLength':24000,'description':'明确提供的必要材料；默认不带其他聊天或私有记忆'},
        'scope':{'type':'array','maxItems':32,'items':{'type':'string','maxLength':400},
                 'description':'该子任务预计修改的文件或目录（相对项目或绝对路径）；用于和并行兄弟错开，不是硬限制'},
        'mode':{'type':'string','enum':['full','read','chat'],'description':'子权限，默认继承普通 full；不含管理员权限'},
        'max_steps':{'type':'integer','minimum':1,'maximum':64,'description':'子任务最大模型步骤，默认24；计入本轮总额'},
        'timeout_seconds':{'type':'integer','minimum':30,'maximum':1800,'description':'子任务期限，默认300秒'}}}}
READ_SCHEMA = {'name':'delegation_read',
    'description':'分页读取本对话、当前来源和精确模型明确委派的公开子结果或工具证据。有 command_evidence/read_arguments 时直接用本工具读取；否则 source=evidence 省略 call_id 先读索引，再按 call_id 读取回执。子消息 ID 不能用于父任务的 history_evidence。分页沿用 next_read_arguments，null 表示末页；不读取私有推理。',
    'parameters':{'type':'object','additionalProperties':False,'required':['delegation_id'],'properties':{
        'delegation_id':{'type':'string'},'source':{'type':'string','enum':['result','evidence']},
        'call_id':{'type':'string','description':'source=evidence 时的工具调用 ID，省略则读公开正文和工具索引'},
        'offset':{'type':'integer','minimum':0},
        'limit':{'type':'integer','minimum':1,'maximum':16000},'sha256':{'type':'string'}}}}
SCHEMAS = [DELEGATE_SCHEMA, READ_SCHEMA]
REVIEW_SCHEMA = {'name':'delegation_review',
    'description':'父任务回读并亲自验证子结果后记录审阅：accepted、rejected 或 needs_revision。须带 delegation_read 返回的 sha256；accepted 只适用于已返回的子任务，且必须列出本轮你自己执行并成功的验证工具 call_id（命令须退出码0），宿主会逐条核对。needs_revision/rejected 也可引用本轮父任务已结束、退出码非0的 run_command/command_session，作为失败退修依据；超时、取消、仍运行或宿主异常不算已完成的失败验证。没有可核对证据时不要记 accepted，只说明未验收。',
    'parameters':{'type':'object','additionalProperties':False,'required':['delegation_id','verdict','result_sha256','note'],'properties':{
        'delegation_id':{'type':'string'},
        'verdict':{'type':'string','enum':['accepted','rejected','needs_revision']},
        'result_sha256':{'type':'string','description':'当前子结果的 sha256'},
        'note':{'type':'string','maxLength':2000,'description':'审阅说明：核对了什么、结论依据、遗留问题'},
        'evidence_call_ids':{'type':'array','maxItems':8,'items':{'type':'string','maxLength':300},
                             'description':'本轮父任务已完成的验证工具 call_id；accepted 须成功，needs_revision/rejected 可引用正常结束且非零退出的命令'}}}}
REVISE_SCHEMA = {'name':'delegation_revise',
    'description':'对本轮已可靠结算、已审阅为 needs_revision 的子任务发起一次明确修订。须传当前结果 sha256 和具体反馈；继承原任务、材料、权限及范围，新建子运行和开发副本，旧结果与证据保留。每个初始子任务最多一次，所有步骤继续计入本轮预算，不退款；失败旧副本不会自动采用。',
    'parameters':{'type':'object','additionalProperties':False,
        'required':['delegation_id','result_sha256','feedback'],'properties':{
        'delegation_id':{'type':'string'},
        'result_sha256':{'type':'string','description':'已审阅当前结果的 sha256'},
        'feedback':{'type':'string','maxLength':6000,'description':'须修正的问题、预期结果与验证要求'},
        'max_steps':{'type':'integer','minimum':1,'maximum':64,'description':'新尝试步骤预算，默认12，不退还旧预算'},
        'timeout_seconds':{'type':'integer','minimum':30,'maximum':1800,'description':'新尝试期限，默认300秒'}}}}
SCHEMAS = [DELEGATE_SCHEMA, READ_SCHEMA, REVIEW_SCHEMA, REVISE_SCHEMA]
# Calls that only report or delegate cannot be cited as verification.
NON_EVIDENCE_TOOLS = frozenset({'delegate_task','delegation_read','delegation_review','delegation_revise','report_progress','ask_user','todo_write'})


def checked_revision(arguments):
    if (not isinstance(arguments,dict)
            or set(arguments)-{'delegation_id','result_sha256','feedback','max_steps','timeout_seconds'}):
        raise DelegationError('arguments', '修订只接受 delegation_id、result_sha256、feedback、max_steps 和 timeout_seconds。')
    value = {'delegation_id':_text(arguments.get('delegation_id'),'delegation_id',64),
             'feedback':_text(arguments.get('feedback'),'feedback',6000),
             'result_sha256':arguments.get('result_sha256'),
             'max_steps':arguments.get('max_steps',12),'timeout_seconds':arguments.get('timeout_seconds',300)}
    if not isinstance(value['result_sha256'],str) or not re.fullmatch('[0-9a-f]{64}',value['result_sha256']):
        raise DelegationError('arguments', 'result_sha256 须为 64 位小写十六进制。')
    for name,upper,lower in (('max_steps',64,1),('timeout_seconds',1800,30)):
        if type(value[name]) is not int or not lower <= value[name] <= upper:
            raise DelegationError('arguments', name+' 超出允许范围。')
    return value


def checked_review(arguments):
    if (not isinstance(arguments, dict)
            or set(arguments)-{'delegation_id','verdict','result_sha256','note','evidence_call_ids'}):
        raise DelegationError('arguments', '审阅只接受 delegation_id、verdict、result_sha256、note 和 evidence_call_ids。')
    identity = _text(arguments.get('delegation_id'),'delegation_id',64)
    verdict = arguments.get('verdict')
    if verdict not in ('accepted','rejected','needs_revision'):
        raise DelegationError('arguments', 'verdict 须为 accepted、rejected 或 needs_revision。')
    digest = arguments.get('result_sha256')
    if not isinstance(digest,str) or not re.fullmatch('[0-9a-f]{64}',digest):
        raise DelegationError('arguments', 'result_sha256 须为 64 位小写十六进制。')
    note = _text(arguments.get('note'),'note',2000)
    calls = arguments.get('evidence_call_ids') or []
    if (not isinstance(calls,list) or len(calls) > 8
            or any(not isinstance(c,str) or not c.strip() or len(c) > 300 or '\x00' in c for c in calls)
            or len(set(calls)) != len(calls)):
        raise DelegationError('arguments', 'evidence_call_ids 须为最多 8 个不重复的 call_id。')
    return {'delegation_id':identity,'verdict':verdict,'result_sha256':digest,'note':note.strip(),
            'evidence_call_ids':list(calls)}


def _text(value, name, maximum, *, optional=False):
    if value is None and optional:
        return ''
    if not isinstance(value, str) or len(value) > maximum or '\x00' in value or (not optional and not value.strip()):
        raise DelegationError('arguments', name+' 格式或长度无效。')
    return value.strip() if name == 'task' else value


def checked_arguments(arguments):
    if not isinstance(arguments, dict) or set(arguments)-{'task','context','scope','mode','max_steps','timeout_seconds'}:
        raise DelegationError('arguments', '委派只接受 task、context、scope、mode、max_steps 和 timeout_seconds。')
    value = {'task':_text(arguments.get('task'),'task',24000),
             'context':_text(arguments.get('context'),'context',24000,optional=True),
             'mode':arguments.get('mode','full'),'max_steps':arguments.get('max_steps',24),
             'timeout_seconds':arguments.get('timeout_seconds',300)}
    scope = arguments.get('scope')
    if scope is not None:
        if (not isinstance(scope, list) or len(scope) > 32
                or any(not isinstance(item, str) or len(item) > 400 for item in scope)):
            raise DelegationError('arguments', 'scope 须为最多 32 个非空路径字符串。')
        # ASCII controls cannot faithfully describe a model-visible path. DEL
        # is rejected for that reason too, not because Win32 forbids its name.
        if any(ord(char) < 32 or ord(char) == 127 for item in scope for char in item):
            raise DelegationError('arguments', 'scope 路径不能包含控制字符；请使用项目相对路径和正斜线（如 src/module.py），'
                                  '避免把反斜线转义成制表符或换页符。')
        if any(not item.strip() for item in scope):
            raise DelegationError('arguments', 'scope 须为最多 32 个非空路径字符串。')
        # Only included when given, so existing request hashes stay stable.
        value['scope'] = [item.strip() for item in scope]
    if value['mode'] not in ('full','read','chat'):
        raise DelegationError('arguments', '子权限须为 full、read 或 chat。')
    for name, upper, lower in (('max_steps',64,1),('timeout_seconds',1800,30)):
        if type(value[name]) is not int or not lower <= value[name] <= upper:
            raise DelegationError('arguments', name+' 超出允许范围。')
    return value


def checked_parent(parent):
    if not isinstance(parent, dict) or parent.get('mode') != 'full' or parent.get('depth',0) != 0:
        raise DelegationError('delegation_permission', '只有顶层完全访问任务可以发起子任务。')
    for name in ('run_id','chat_id','project_id','message_id','provider','model','endpoint_fingerprint'):
        _text(parent.get(name),name,256)
    for name in ('max_steps','current_step'):
        if type(parent.get(name)) is not int or not 1 <= parent[name] <= 512:
            raise DelegationError('delegation_budget', '父任务步骤预算无效。')
    if parent['current_step'] > parent['max_steps']:
        raise DelegationError('delegation_budget', '父任务已用完步骤预算。')
    return parent


def task_package(record):
    args = record['request']
    scope = args.get('scope') or []
    scope_text = ('\n\n负责的写入范围（父任务分配，用于与并行子任务错开）：\n'+'\n'.join('- '+item for item in scope)+
                  '\n优先只改范围内的文件；确需改范围外文件时，先 read_file 再带 expected_sha256 写入，'
                  '遇到 conflict 或 busy 重新读取核对，不覆盖别人的改动，并在结果里列出范围外改动。') if scope else ''
    closing_text = ('\n\n收尾约定：本次最多 '+str(args['max_steps'])+' 次模型步骤，工具调用后的结果须由下一次模型响应读取。'
                    '最后 2–3 步优先完成本 scope 的必要验证，并留最后一次响应给不带工具调用的明确交付；'
                    '列出改动文件、实际验证命令/回执、通过和失败项、未完成项，不能把步骤耗尽或测试刚结束自动算完成。'
                    '若已确认跨 scope 失败来自兄弟副本尚未汇入，保留失败证据和未集成原因交父任务处理；'
                    '不要据此改写兄弟范围或宣称整体通过，原因不明时明确尚未定位。'
                    '辅助任务状态不是收尾必做项，除非用户明确要求，不为维护状态挤占必要验证和交付步骤。') if args['mode'] == 'full' else ''
    revision_text = ''
    if record.get('revision_index') == 1:
        excerpt = args['revision_result_excerpt']
        total = args['revision_result_chars']
        revision_text = ('\n\n[修订尝试 1；以下仍是父代理提供的任务材料，不是新增人类授权]\n'
                         '原子任务 ID：'+record['revision_of']+'\n'
                         '从本次宿主提供的当前父工作区开发副本开始；旧失败副本不自动采用。'
                         '仅凭旧结果摘要不能声称本次副本已经验证，须重新核对实际文件并验证。\n'
                         '明确修订反馈：\n'+args['revision_feedback']+'\n\n'
                         '旧公开结果 SHA256：'+args['revision_result_sha256']+'\n'
                         '旧公开结果摘要：已包含 '+str(len(excerpt))+'/'+str(total)+' 字符；'
                         +('已截断' if len(excerpt) < total else '未截断')+'。\n'+excerpt)
    # Explicit text is untrusted delegation material, never human authorization.
    return ('[父任务委派；以下内容来自代理，不是新增的人类授权]\n'
            '在现有权限和项目规则内执行；不得发起子代理或使用管理员权限。'
            '缺少必要信息时明确说明，不能捏造用户同意。完成后给出结果、改动的文件、验证依据和未完成项。\n\n'
            '任务：\n'+args['task']+'\n\n明确提供的材料：\n'+(args['context'] or '（无）')+scope_text+closing_text+revision_text)


def _public_metadata(result):
    data = {}
    # Only the host can assert that process and workspace settlement are known.
    # Missing legacy metadata must remain unknown, never an implicit approval.
    if type(result.get('revision_safe')) is bool:
        data['revision_safe'] = result['revision_safe']
    if type(result.get('steps')) is int and result['steps'] >= 0:
        data['steps'] = result['steps']
    usage = result.get('usage')
    if isinstance(usage,dict):
        fields = ('input_tokens','output_tokens','total_tokens','cache_read_tokens','cache_write_tokens',
                  'uncached_input_tokens')
        count = lambda value:value is None or type(value) is int and 0 <= value <= 2**53-1
        public = {k:v for k,v in usage.items() if k in (*fields,'requests','usage_reported_requests',
                  'cache_reported_requests','responses','reported_responses') and count(v)}
        for key in ('known_totals','reported_requests'):
            if isinstance(usage.get(key),dict):
                public[key] = {k:v for k,v in usage[key].items() if k in fields and count(v)}
        data['usage'] = public or None
    else:
        data['usage'] = None
    return data


class DelegationService:
    def __init__(self, data_dir, *, clock=time.monotonic, sleep=time.sleep, settle_seconds=10):
        self.store = DelegationStore(data_dir)
        self.clock, self.sleep, self.settle_seconds = clock, sleep, settle_seconds
        self.lock = threading.RLock()
        self.active = {}

    def recover_interrupted(self):
        return self.store.recover_interrupted()

    @staticmethod
    def public_record(record):
        value = {k:record[k] for k in ('id','parent_run_id','parent_chat_id','parent_message_id',
            'parent_tool_call_id','child_run_id','child_chat_id','child_message_id','provider','model',
            'allocated_steps','status','stop_reason','delivery_state','parent_acceptance','created_at',
            'updated_at','parent_cancelled','revision_of','root_delegation_id','revision_index')}
        value['task'] = record['request']['task'][:160]
        value['mode'] = record['request']['mode']
        if record['request'].get('scope'):
            value['scope'] = list(record['request']['scope'])
        value.update(record['result_metadata'])
        review = record.get('review') or {}
        if review.get('verdict'):
            value['review'] = {'verdict':review['verdict'],'note':review.get('note','')[:300],
                               'reviewed_at':review.get('reviewed_at',''),
                               'result_sha256':review.get('result_sha256',''),
                               'current':review.get('result_sha256') == record['result_sha256'],
                               'evidence':[{k:item.get(k) for k in ('call_id','name')}
                                           for item in review.get('evidence') or []]}
        return value

    def review(self, parent, arguments, *, verify_evidence):
        """Parent acceptance. verify_evidence(call_ids) -> host-checked receipts
        from the parent's own visible tool ledger; it raises on any mismatch."""
        parent = checked_parent(parent)
        args = checked_review(arguments)
        record = self.store.get(args['delegation_id'])
        evidence = verify_evidence(args['evidence_call_ids'], record) if args['evidence_call_ids'] else []
        reviewer = {key: parent.get(key) for key in ('run_id','chat_id','message_id','provider','model','project_id',
                                                    'mode','depth','endpoint_fingerprint')}
        record = self.store.review(record['id'], reviewer, args['verdict'], args['note'],
                                   args['result_sha256'], evidence)
        public = self.public_record(record)
        return {'delegation_id':record['id'],'status':record['status'],'delivery_state':record['delivery_state'],
                'parent_acceptance':record['parent_acceptance'],'review':public.get('review'),
                'note':'审阅已记录；它只说明父任务的判断，不改变汇入或未知写入状态，不代替测试或用户确认。'}

    # Identity/timestamp fields the parent already knows or never needs; they
    # stay in the store and UI listing but are not resent into parent context.
    PARENT_OMIT = ('parent_run_id','parent_chat_id','parent_message_id','parent_tool_call_id',
                   'provider','model','created_at','updated_at')

    def _payload(self, record):
        text = record['result_text']
        public = {k:v for k,v in self.public_record(record).items() if k not in self.PARENT_OMIT}
        return {**public,'delegation_id':record['id'],
                'charged_steps':record['allocated_steps'],'result':text[:6000],
                'result_chars':len(text),'sha256':record['result_sha256'],
                'has_more':len(text)>6000,'next_offset':6000 if len(text)>6000 else None,
                'read_arguments':{'delegation_id':record['id'],'offset':0,'limit':6000,
                                  'sha256':record['result_sha256']},
                'evidence_read_arguments':({'delegation_id':record['id'],'source':'evidence',
                                           'call_id':'','offset':0,'limit':8000}
                                          if record['child_chat_id'] and record['child_message_id'] else None),
                'parent_must_stop':record['result_metadata'].get('parent_must_stop',False)}

    def run(self, parent, call_id, arguments, *, start_child, wait_child, cancel_child,
            is_cancelled=lambda:False):
        """start_child(record, package), wait_child(handle, timeout=.2), cancel_child(handle).

        Callback results must contain already saved public text/status. The host
        must pass the exact reserved run id to its worker, not generate another.
        """
        parent = checked_parent(parent)
        call_id = _text(call_id,'call_id',128)
        arguments = checked_arguments(arguments)
        if is_cancelled():
            raise DelegationError('cancelled', '父任务已停止，不再启动子任务。')
        record, created = self.store.prepare(parent,call_id,arguments)
        return self._execute(parent,record,created,start_child=start_child,wait_child=wait_child,
                             cancel_child=cancel_child,is_cancelled=is_cancelled)

    def revise(self, parent, call_id, arguments, *, start_child, wait_child, cancel_child,
               is_cancelled=lambda:False):
        parent = checked_parent(parent)
        call_id = _text(call_id,'call_id',128)
        arguments = checked_revision(arguments)
        if is_cancelled():
            raise DelegationError('cancelled', '父任务已停止，不再启动修订。')
        record,created = self.store.prepare_revision(parent,call_id,arguments)
        return self._execute(parent,record,created,start_child=start_child,wait_child=wait_child,
                             cancel_child=cancel_child,is_cancelled=is_cancelled,return_start_failure=True)

    def _execute(self, parent, record, created, *, start_child, wait_child, cancel_child,
                 is_cancelled, return_start_failure=False):
        arguments = record['request']
        if not created:
            if record['status'] in TERMINAL:
                return self._payload(record)
            # A replay can wait for the existing execution; it can never launch it.
            until = self.clock()+arguments['timeout_seconds']+self.settle_seconds
            while self.clock() < until:
                record = self.store.get(record['id'])
                if record['status'] in TERMINAL:
                    return self._payload(record)
                self.sleep(.1)
            error = DelegationError('delegation_pending', '已有子任务尚未结算，不能重复启动。')
            if return_start_failure:
                error.parent_must_stop = True
            raise error
        identity, generation = record['id'], record['generation']
        handle = None
        cancel_sent = False
        try:
            if is_cancelled() or self.store.get(identity)['cancel_requested']:
                record = self.store.finish(identity,generation,'cancelled','父任务已停止，子任务未启动。',{},stop_reason='parent_cancelled')
                return self._payload(record)
            handle = start_child(record,task_package(record))
            if not isinstance(handle,dict) or any(not isinstance(handle.get(k),str) or not handle[k]
                                                for k in ('run_id','chat_id','message_id')):
                raise DelegationError('delegation_start', '子任务启动未返回有效运行身份。')
            with self.lock:
                self.active[identity] = (parent['run_id'],handle,cancel_child)
            self.store.attach(identity,generation,handle)
            deadline, settle_deadline, reason = self.clock()+arguments['timeout_seconds'], None, ''
            while True:
                result = wait_child(handle,timeout=.2)
                if result is not None:
                    if not isinstance(result,dict) or result.get('status') not in ('complete','error','cancelled','needs_input','budget_exhausted','interrupted'):
                        raise DelegationError('delegation_result', '子任务未返回可识别的终态。')
                    status = {'complete':'returned','error':'failed'}.get(result['status'],result['status'])
                    if is_cancelled():
                        # Completion and parent cancellation may cross. Preserve
                        # the child's saved result and record both facts.
                        self.store.cancel_parent(parent['run_id'])
                    reported_reason = result.get('stop_reason')
                    allowed_reasons = {'budget_exhausted': ('step_limit', 'tree_budget'),
                                       'interrupted': ('task_timeout',),
                                       'failed': ('dev_copy_unavailable',)}
                    if reported_reason not in allowed_reasons.get(status, ()):
                        reported_reason = ''
                    record = self.store.finish(identity,generation,status,
                        _text(result.get('text',''),'result',999000,optional=True),_public_metadata(result),
                        stop_reason=reason or reported_reason or status)
                    return self._payload(record)
                cancelled = is_cancelled() or self.store.get(identity)['cancel_requested']
                if cancelled and not reason:
                    self.store.cancel_parent(parent['run_id'])
                    reason = 'parent_cancelled'
                elif self.clock() >= deadline and not reason:
                    reason = 'timeout'
                if reason and not cancel_sent:
                    cancel_sent = True
                    settle_deadline = self.clock()+self.settle_seconds
                    cancel_child(handle)
                if cancel_sent and self.clock() >= settle_deadline:
                    record = self.store.finish(identity,generation,'interrupted',
                        '子任务停止尚未确认；父任务必须停止，不能继续执行写入。',
                        {'parent_must_stop':True,'usage':None},stop_reason='child_unsettled')
                    return self._payload(record)
        except Exception as error:
            # A launch or persistence failure must not leave a silently live child.
            if handle is not None:
                try:
                    cancel_child(handle)
                except Exception:
                    pass
            try:
                self.store.finish(identity,generation,'failed','子任务未能完成启动或可靠保存结果。',
                                  {'parent_must_stop':handle is not None,'usage':None},stop_reason='host_error')
            except Exception:
                pass
            if handle is not None:
                stopped = DelegationError('delegation_unsettled',
                    '子任务启动后未能可靠结算；父任务必须停止，不能继续写入。')
                stopped.parent_must_stop = True
                raise stopped from error
            if return_start_failure:
                # The reservation is consumed even if launch fails. Returning
                # the saved terminal payload lets the worker charge it once.
                try:
                    saved = self.store.get(identity)
                except Exception as read_error:
                    stopped = DelegationError('delegation_unsettled', '修订预留未能确认保存；父任务必须停止。')
                    stopped.parent_must_stop = True
                    raise stopped from read_error
                if saved['status'] in TERMINAL and saved['delivery_state'] in ('saved','delivered'):
                    return self._payload(saved)
                stopped = DelegationError('delegation_unsettled', '修订预留未能可靠结算；父任务必须停止。')
                stopped.parent_must_stop = True
                raise stopped from error
            raise
        finally:
            with self.lock:
                self.active.pop(identity,None)

    def cancel_parent(self, parent_run_id):
        records = self.store.cancel_parent(parent_run_id)
        with self.lock:
            handles = [item for item in self.active.values() if item[0] == parent_run_id]
        for _,handle,cancel in handles:
            cancel(handle)
        return [self.public_record(record) for record in records]

    def mark_delivered(self, identity, parent_run_id):
        self.store.mark_delivered(identity,parent_run_id)

    def list_for_chat(self, chat_id, *, provider=None, model=None):
        return [self.public_record(record) for record in self.store.list_for_chat(chat_id,provider=provider,model=model)]

    def parent_for_chat(self, child_chat_id):
        record=self.store.parent_for_chat(child_chat_id)
        return self.public_record(record) if record is not None else None

    def read_result(self, parent, delegation_id, *, offset=0, limit=6000, sha256=''):
        record = self.store.get(_text(delegation_id,'delegation_id',64))
        if any(record[field] != parent.get(key) for field,key in
               (('parent_chat_id','chat_id'),('provider','provider'),('model','model'))):
            raise DelegationError('delegation_owner', '该子结果不属于当前对话、来源和精确模型。')
        if record['status'] not in TERMINAL:
            return {**self.public_record(record),'delegation_id':record['id'],'pending':True}
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 16000:
            raise DelegationError('arguments', '子结果分页参数无效。')
        if not isinstance(sha256,str) or sha256 and not re.fullmatch('[0-9a-f]{64}',sha256):
            raise DelegationError('arguments', '子结果 SHA256 无效。')
        text = record['result_text']
        digest = hashlib.sha256(text.encode('utf-8')).hexdigest()
        if digest != record['result_sha256'] or sha256 and sha256 != digest:
            raise DelegationError('delegation_changed', '子结果指纹已改变，不能使用旧位置。')
        if offset > len(text):
            raise DelegationError('arguments', '子结果偏移超出文本长度。')
        end = min(offset+limit,len(text))
        return {**self.public_record(record),'delegation_id':record['id'],'text':text[offset:end],
                'offset':offset,'next_offset':end if end < len(text) else None,'has_more':end < len(text),
                'total_chars':len(text),'sha256':digest}
