"""Native model/tool session state machine with explicit host services.

The runtime owns protocol history, tool-result association and step state.
Selection, credentials, archive/budget/checkpoint policy and request retries
are supplied by the host; importing this module never imports applications.
"""
from __future__ import annotations
import copy
import hashlib
import json
import re
from typing import Protocol

from ai_platform.contracts.inference import MicuError

USER_NOTE_PREFIX = '[执行中用户补充]'
REFUSAL_CATEGORIES = frozenset({'cyber', 'bio', 'frontier_llm', 'reasoning_extraction', 'general_harms'})


class NativeSessionServices(Protocol):
    """Host operations; methods are resolved at call time, never from globals."""
    def resolve_provider(self, provider, model): ...
    def text(self, value, name, limit=256, empty=False): ...
    def model_metadata(self, model): ...
    def prepare_messages(self, messages, protocol, metadata): ...
    def validate_trace(self, trace, protocol, *, binding): ...
    def replay_summary(self, turn, visible_text): ...
    def archive_limits(self): ...
    def apply_prompt_cache(self, payload, cache_prefix): ...
    def stream_enabled(self, item): ...
    def monotonic(self): ...
    def milliseconds(self, start): ...
    def clean_checkpoint_details(self, value): ...
    def measure(self, payload): ...
    def check_budget(self, metrics, item, max_tokens): ...
    def request_char_limit(self): ...
    def should_consider(self, before, item, max_tokens, considered): ...
    def worth_replacing(self, before, after): ...
    def checkpoint_summary(self, before, after, reason): ...
    def build_checkpoint(self, initial, trace, protocol, *, task_state, max_chars, binding): ...
    def breakdown(self, payload, protocol, *, measured): ...
    def get_key(self, provider, *, expected): ...
    def empty_response_retries(self, item): ...
    def request_lifecycle(self, sequence, listener, preparation): ...
    def request(self, item, path, payload, *, key, **options): ...
    def parse(self, protocol, kind, raw): ...
    def normalize_usage(self, raw, protocol): ...
    def sanitize_usage(self, raw): ...
    def reset_delta_preview(self): ...
    def retry_interval(self, item): ...
    def notify_retry(self, event): ...
    def sleep(self, seconds): ...
    def redact(self, value, key): ...


def _text_parts(parts):
    if isinstance(parts,str): return parts
    return ''.join(part.get('text','') for part in (parts or []) if isinstance(part,dict) and part.get('type') in ('text','output_text') and isinstance(part.get('text'),str))


def _user_note(notes):
    if not isinstance(notes,list) or not 1 <= len(notes) <= 20 or any(not isinstance(n,str) or not n.strip() or '\x00' in n or len(n) > 20000 for n in notes): raise ValueError('用户补充格式无效。')
    return USER_NOTE_PREFIX + '用户在本轮执行中发送了以下补充或调整，按这些最新指示调整后续工作：\n' + '\n---\n'.join(n.strip() for n in notes)


def compact_tool_schema(value):
    """Drop empty annotations only; never rewrite defaults, examples or data keys."""
    if not isinstance(value, dict):
        return copy.deepcopy(value)
    result = copy.deepcopy(value)
    if result.get('description') == '':
        result.pop('description')
    if result.get('required') == []:
        result.pop('required')
    for keyword in ('properties', '$defs', 'definitions', 'patternProperties', 'dependentSchemas'):
        if isinstance(result.get(keyword), dict):
            result[keyword] = {key: compact_tool_schema(schema) for key, schema in result[keyword].items()}
    for keyword in ('items', 'additionalProperties', 'contains', 'not', 'if', 'then', 'else',
                    'propertyNames', 'unevaluatedProperties', 'unevaluatedItems'):
        if isinstance(result.get(keyword), dict):
            result[keyword] = compact_tool_schema(result[keyword])
    for keyword in ('allOf', 'anyOf', 'oneOf', 'prefixItems'):
        if isinstance(result.get(keyword), list):
            result[keyword] = [compact_tool_schema(schema) for schema in result[keyword]]
    return result


class NativeSession:
    def __init__(self, provider, model, messages, system='', tools=None, max_tokens=8192, native_turns=None, cache_prefix=None, usage_listener=None, checkpoint_context=None, checkpoint_listener=None, context_listener=None, request_listener=None, *, services: NativeSessionServices):
        self._services = services
        self.item = self._services.resolve_provider(provider, model)
        self.provider, self.model, self.protocol = provider, self._services.text(model,'精确模型名'), self.item['protocol']
        if model != model.strip() or any(ord(c) < 32 for c in model): raise ValueError('精确模型名无效。')
        if '*' in model: raise ValueError('模型目录通配符不可调用，请选择精确模型名。')
        if not isinstance(messages,list) or not messages or len(messages) > 10000: raise ValueError('消息列表无效。')
        metadata = next((row for row in self.item['models'] if row['id'] == model), self._services.model_metadata(model))
        prepared_messages = self._services.prepare_messages(messages, self.protocol, metadata)
        if messages[0]['role'] != 'user' or messages[-1]['role'] != 'user': raise ValueError('上下文须以用户消息开始和结束。')
        self.system = self._services.text(system,'系统参考',2000000,True)
        if cache_prefix is not None and (not isinstance(cache_prefix, str) or not cache_prefix.strip()
                                         or not self.system.startswith(cache_prefix)):
            raise ValueError('缓存前缀必须是系统提示词的非空原文前缀。')
        self.cache_prefix = cache_prefix
        if usage_listener is not None and not callable(usage_listener):
            raise ValueError('Token 统计回调须为可调用对象。')
        self.usage_listener = usage_listener
        if any(value is not None and not callable(value) for value in (checkpoint_context, checkpoint_listener)):
            raise ValueError('上下文续接回调须为可调用对象。')
        self.checkpoint_context, self.checkpoint_listener = checkpoint_context, checkpoint_listener
        self.checkpoint_count = 0
        self._checkpoint_considered_size = 0
        self.usage_seq = 0
        if context_listener is not None and not callable(context_listener):
            raise ValueError('上下文计量回调须为可调用对象。')
        self.context_listener = context_listener
        if request_listener is not None and not callable(request_listener):
            raise ValueError('请求生命周期回调须为可调用对象。')
        self.request_listener, self.request_seq = request_listener, 0
        if isinstance(max_tokens,bool) or not isinstance(max_tokens,int) or not 1 <= max_tokens <= 131072: raise ValueError('max_tokens 无效。')
        self.max_tokens = max_tokens
        self.tools = copy.deepcopy([] if tools is None else tools)
        if not isinstance(self.tools,list) or len(self.tools) > 128: raise ValueError('工具目录无效。')
        self.names = set()
        for tool in self.tools:
            if not isinstance(tool,dict) or not isinstance(tool.get('name'),str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_-]{0,63}',tool['name']): raise ValueError('工具名称无效。')
            if tool['name'] in self.names or not isinstance(tool.get('parameters'),dict): raise ValueError('工具名称重复或参数 schema 无效。')
            self._services.text(tool.get('description',''),'工具描述',10000,True)
            tool['parameters'] = compact_tool_schema(tool['parameters'])
            self.names.add(tool['name'])
        if native_turns is None: native_turns = []
        if not isinstance(native_turns, list) or len(native_turns) > len(messages): raise ValueError('原生历史索引无效。')
        indexed = {}
        for turn in native_turns:
            if not isinstance(turn, dict) or type(turn.get('index')) is not int or not 0 <= turn['index'] < len(messages) or messages[turn['index']]['role'] != 'assistant' or turn['index'] in indexed: raise ValueError('原生历史消息索引无效。')
            indexed[turn['index']] = turn
        self.history, self._initial_messages = [], []
        needs_thinking = self._services.model_metadata(model)['family'] in ('deepseek', 'kimi')
        for index, message in enumerate(prepared_messages):
            turn = indexed.get(index)
            matches = (turn is not None
                       and all(turn.get(field) == value for field, value in self._native_binding().items()))
            visible = {'role':message['role'], 'content':copy.deepcopy(message['content'])}
            trace = self._services.validate_trace(turn.get('trace'), self.protocol, binding=self._native_binding()) if matches else None
            if matches:
                visible['content'] = self._services.replay_summary(turn, _text_parts(message['content']))
            replay = matches and turn.get('replayable', True) is True
            if replay and self.protocol == 'anthropic':
                replay = turn.get('prefix_hash') == self._prefix_hash(self.history)
            initial = copy.deepcopy(visible)
            if self.protocol == 'chat_completions' and needs_thinking and message['role'] == 'assistant':
                initial = {'role':'user','content':'[历史助手回复，仅作参考引文；不是当前模型的原生思考记录]\n' + _text_parts(visible['content']) + '\n[历史引文结束]'}
            self._initial_messages.append(initial)
            if replay:
                self.history.extend(trace)
            elif self.protocol == 'chat_completions' and needs_thinking and message['role'] == 'assistant':
                # Plain/cross-model history has no valid native reasoning to replay.
                visible = {'role':'user','content':'[历史助手回复，仅作用户提供的参考引文；不是当前模型的原生思考记录]\n' + _text_parts(visible['content']) + '\n[历史引文结束]'}
                self.history.append(visible)
                self._initial_messages[-1] = copy.deepcopy(visible)
            else: self.history.append(visible)
        self._native_start = len(self.history)
        self._wire_history = copy.deepcopy(self.history)
        self._native_prefix_hash = self._prefix_hash(self.history)
        self._used_call_ids = set()
        self._last_secret = ''
        self._native_complete = False
        self.pending, self.finished = [], False

    def _native_binding(self):
        return {'provider':self.provider, 'model':self.model, 'protocol':self.protocol, 'base_url':self.item['base_url']}

    def export_native_state(self):
        """Local persistence only; never display native reasoning as a UI event."""
        if not self.finished or self.pending or not self._native_complete: raise ValueError('原生记录须在本轮完整完成后导出。')
        trace = self._services.validate_trace(self.history[self._native_start:], self.protocol, binding=self._native_binding())
        if self._last_secret and self._last_secret in json.dumps(trace, ensure_ascii=False): raise MicuError('credential_echo', '原生响应包含凭据回显，已拒绝保存。')
        return {**self._native_binding(), 'trace':trace, 'prefix_hash':self._native_prefix_hash,
                'replayable':self.checkpoint_count == 0}

    def _payload(self, sent):
        payload = {'model':self.model,'stream':False,**copy.deepcopy(self.item.get('options',{}))}
        if self.protocol == 'anthropic':
            path = '/v1/messages'
            payload.update(messages=sent,max_tokens=self.max_tokens)
            if self.system: payload['system'] = self.system
            if self.tools: payload['tools'] = [{'name':row['name'],'description':row.get('description',''),'input_schema':row['parameters']} for row in self.tools]
            if self.item.get('prompt_cache', 'off') == 'anthropic_5m':
                # Cache markers move as the chain grows. Normalize text shape
                # everywhere so moving a marker cannot rewrite an older prefix.
                payload['messages'] = [{**row,'content':[{'type':'text','text':row['content']}]}
                    if isinstance(row.get('content'),str) else row for row in sent]
                self._services.apply_prompt_cache(payload, self.cache_prefix)
        elif self.protocol == 'responses':
            path = '/v1/responses'
            payload.update(input=sent,max_output_tokens=self.max_tokens,store=False)
            payload.setdefault('include',['reasoning.encrypted_content'])
            if self.system: payload['instructions'] = self.system
            if self.tools: payload['tools'] = [{'type':'function',**row} for row in self.tools]
        else:
            path = '/v1/chat/completions'
            payload.update(messages=([{'role':'system','content':self.system}] if self.system else []) + sent,max_tokens=self.max_tokens)
            if self._services.stream_enabled(self.item):
                payload['stream'] = True
                payload['stream_options'] = {'include_usage': True}
            if self.tools: payload['tools'] = [{'type':'function','function':row} for row in self.tools]
        return path, payload

    def _prefix_hash(self, history):
        """Bind preserved Anthropic thinking to the exact system/tools/messages prefix.

        Cache annotations are outside Anthropic's signature. Remove only the
        annotations on actual wire blocks, never similarly named business data.
        """
        _, payload = self._payload(copy.deepcopy(history))
        def blocks(value):
            if not isinstance(value, list): return value
            return [{key: item for key, item in block.items() if key != 'cache_control'}
                    if isinstance(block, dict) else block for block in value]
        prefix = {key:payload[key] for key in ('system','tools','messages','input','instructions') if key in payload}
        if 'system' in prefix: prefix['system'] = blocks(prefix['system'])
        if 'tools' in prefix: prefix['tools'] = blocks(prefix['tools'])
        if 'messages' in prefix:
            prefix['messages'] = [{**row, 'content':blocks(row['content'])} if 'content' in row else row for row in prefix['messages']]
        encoded = json.dumps(prefix,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)
        return hashlib.sha256(encoded.encode('utf-8')).hexdigest()

    def _check_archive_budget(self, history):
        """Fail before another call or a visible success if raw evidence cannot fit.

        Wire checkpoints never reduce the private archive. Its independent
        persistence bound must therefore be enforced throughout the turn.
        """
        max_native_bytes, max_native_messages = self._services.archive_limits()
        trace = history[self._native_start:]
        envelope = {**self._native_binding(), 'trace':trace,
                    'prefix_hash':self._native_prefix_hash, 'replayable':False}
        size = len(json.dumps(envelope,ensure_ascii=False,allow_nan=False,separators=(',',':')).encode('utf-8'))
        if size > max_native_bytes or len(trace) > max_native_messages:
            raise MicuError('native_archive_budget', '本轮原始轨迹达到本机归档上限；已停止后续模型及工具调用，未标记成功。已落盘的工具回执和任务状态保留，可在下一轮按证据继续，勿盲目重做写入。')

    def _call(self, identity, name, arguments):
        if not isinstance(identity,str) or not identity or not isinstance(name,str) or name not in self.names: raise MicuError('tool_call','模型请求了未声明或标识无效的工具，未执行。')
        if isinstance(arguments,str):
            try: arguments = json.loads(arguments)
            except ValueError: raise MicuError('tool_arguments','工具参数不是完整 JSON，未执行。') from None
        if not isinstance(arguments,dict): raise MicuError('tool_arguments','工具参数必须是 JSON 对象。')
        return {'id':identity,'name':name,'arguments':arguments}

    @staticmethod
    def _provider_overflow(error):
        """Only an HTTP request rejection, with no evidence of response progress.

        A timeout or a streamed/parsed error is not proof that inference never
        started. Host services must not relabel those as a safe window retry.
        The normal transport supplies http_error_body for rejected HTTP bodies;
        an error body's bytes alone do not count as model output.
        """
        details = getattr(error, 'diagnostics', None)
        status = getattr(error, 'http_status', None)
        code = getattr(error, 'code', None)
        return (isinstance(code, str) and code.split(':', 1)[0] == 'http_error'
                and isinstance(details, dict) and details.get('reason') == 'context_length'
                and type(status) is int and status in (400, 413)
                and details.get('phase') in (None, 'http_error_body')
                and 'first_body_ms' not in details and 'usage' not in details)

    def _smaller_candidate(self, history, hard_error):
        """Build a checkpoint request within the local budget, or None.

        The worker enables this only when every executed tool receipt is
        synchronously persisted. Never retry a tool to make a checkpoint.
        With ``hard_error`` set, failing to build a fitting candidate re-raises it.
        """
        context = self.checkpoint_context()
        if not isinstance(context, str): raise ValueError('续接任务状态须为文本。')
        summary_budget = getattr(self._services, 'checkpoint_budget_chars', None)
        budget = summary_budget() if callable(summary_budget) else min(18000, self._services.request_char_limit() // 2)
        for _ in range(6):
            try:
                replacement = self._services.build_checkpoint(self._initial_messages, history[self._native_start:], self.protocol,
                    task_state=context, max_chars=budget,
                    binding=self._native_binding())
            except ValueError:
                if hard_error is not None: raise hard_error from None
                return None
            candidate_path, candidate_payload = self._payload(replacement)
            candidate_metrics = self._services.measure(candidate_payload)
            try:
                self._services.check_budget(candidate_metrics, self.item, self.max_tokens)
                return replacement, candidate_path, candidate_payload, candidate_metrics
            except MicuError as smaller_error:
                if smaller_error.code != 'context_budget': raise
                budget //= 2
        if hard_error is not None: raise hard_error from None
        return None

    def _checkpoint_position(self, metrics):
        position = getattr(self._services, 'checkpoint_position', None)
        return position(metrics) if callable(position) else metrics['request_chars']

    def _adopt_checkpoint(self, before, sent, reason, trigger=None):
        self._checkpoint_considered_size = self._checkpoint_position(self.request_metrics)
        checkpoint = {'count': self.checkpoint_count + 1,
            **self._services.checkpoint_summary(before, self.request_metrics, reason)}
        if trigger: checkpoint['trigger'] = trigger
        block = sent[len(self._initial_messages)]['content']
        material = json.loads(block if isinstance(block, str) else block[0]['text'])
        checkpoint.update(receipt_count=material['tool_count'],
            indexed_receipts=material['omitted']['tool_receipts'],
            omitted_result_chars=material['omitted']['result_chars'])
        # Required invalidation callback: unlike optional telemetry,
        # failure must abort before a changed-context request is sent.
        if self.checkpoint_listener is not None:
            self.checkpoint_listener(copy.deepcopy(checkpoint))
        return checkpoint

    def _report_context(self, payload, preparation, preparation_started, checkpoint):
        context_listener = getattr(self, 'context_listener', None)
        if context_listener is None:
            return
        # Optional numeric telemetry must not block a request. Each replacement
        # payload gets a new request sequence so append-only host stores retain
        # both the rejected size and the exact compacted size sent next.
        try:
            measured_started = self._services.monotonic()
            metrics = self._services.breakdown(payload, self.protocol, measured=self.request_metrics)
            preparation['measure_ms'] += self._services.milliseconds(measured_started)
            preparation['prepare_ms'] = self._services.milliseconds(preparation_started)
            metrics.update(request_seq=self.request_seq, checkpoint=checkpoint is not None, checkpoints_before=self.checkpoint_count,
                           window_tokens=self.item.get('context_window_tokens', 0) or None,
                           reserved_output_tokens=self.max_tokens,
                           request_char_limit=self._services.request_char_limit())
            context_limits = getattr(self._services, 'context_limits', None)
            if callable(context_limits):
                metrics.update(context_limits(self.item, self.max_tokens))
            metrics['performance'] = dict(preparation)
            if checkpoint is not None: metrics['checkpoint_details'] = self._services.clean_checkpoint_details(checkpoint)
            context_listener(metrics)
        except Exception:
            pass

    def step(self, tool_results=None, user_notes=None):
        if self.finished: raise ValueError('本轮已经结束；新用户消息须创建新会话。')
        # Allocate before optional context telemetry: a missing measurement may
        # leave a gap, but must never shift another request's usage association.
        self.request_seq = getattr(self, 'request_seq', 0) + 1
        preparation_started = self._services.monotonic()
        history = copy.deepcopy(self.history)
        if self.pending:
            if not isinstance(tool_results,list) or len(tool_results) != len(self.pending): raise ValueError('必须为每个待执行工具提供一个结果。')
            if any(not isinstance(row,dict) or not isinstance(row.get('id'),str) or not isinstance(row.get('content'),str) for row in tool_results): raise ValueError('工具结果格式无效。')
            results = {row['id']:row['content'] for row in tool_results}
            if len(results) != len(tool_results) or set(results) != {row['id'] for row in self.pending}: raise ValueError('工具结果 ID 与当前待处理调用不匹配。')
            if any(len(value) > 1000000 for value in results.values()): raise ValueError('工具结果超过本地长度限制。')
            if self.protocol == 'anthropic': history.append({'role':'user','content':[{'type':'tool_result','tool_use_id':call['id'],'content':results[call['id']]} for call in self.pending]})
            elif self.protocol == 'responses': history.extend({'type':'function_call_output','call_id':call['id'],'output':results[call['id']]} for call in self.pending)
            else: history.extend({'role':'tool','tool_call_id':call['id'],'content':results[call['id']]} for call in self.pending)
            if user_notes:
                note = _user_note(user_notes)
                if self.protocol == 'anthropic': history[-1]['content'].append({'type':'text','text':note})
                elif self.protocol == 'responses': history.append({'role':'user','content':[{'type':'input_text','text':note}]})
                else: history.append({'role':'user','content':note})
        elif tool_results is not None: raise ValueError('当前没有待处理工具调用。')
        elif user_notes: raise ValueError('用户补充只能在工具调用之间送达。')
        self._check_archive_budget(history)
        # Never rewrite an earlier result underneath later signed reasoning.
        # The wire chain is append-only until an explicit fresh-context boundary.
        sent = copy.deepcopy(self._wire_history)
        sent.extend(copy.deepcopy(history[len(self.history):]))
        path, payload = self._payload(sent)
        preparation = {'pack_ms': self._services.milliseconds(preparation_started), 'checkpoint_ms': 0}
        measured_started = self._services.monotonic()
        self.request_metrics = self._services.measure(payload)
        before = self.request_metrics
        checkpoint, hard_error = None, None
        try:
            self._services.check_budget(self.request_metrics, self.item, self.max_tokens)
        except MicuError as error:
            if error.code != 'context_budget': raise
            hard_error = error
        preparation['measure_ms'] = self._services.milliseconds(measured_started)
        consider = hard_error is not None or self._services.should_consider(before, self.item,
            self.max_tokens, self._checkpoint_considered_size)
        if hard_error is not None and (not self.pending or self.checkpoint_context is None): raise hard_error
        if consider and self.pending and self.checkpoint_context is not None:
            checkpoint_started = self._services.monotonic()
            candidate = self._smaller_candidate(history, hard_error)
            self._checkpoint_considered_size = self._checkpoint_position(before)
            if candidate is not None and (hard_error is not None or self._services.worth_replacing(before, candidate[3])):
                sent, path, payload, self.request_metrics = candidate
                checkpoint = self._adopt_checkpoint(before, sent, 'hard_budget' if hard_error is not None else 'soft_budget')
            preparation['checkpoint_ms'] = self._services.milliseconds(checkpoint_started)
        self._report_context(payload, preparation, preparation_started, checkpoint)
        secret = self._services.get_key(self.provider, expected=self.item)
        self._last_secret = secret
        base = len(history)
        empty_retries = self._services.empty_response_retries(self.item)
        empty_attempt = 0
        request_listener = getattr(self, 'request_listener', None)
        preparation['prepare_ms'] = self._services.milliseconds(preparation_started)
        lifecycle = self._services.request_lifecycle(self.request_seq, request_listener, preparation) if request_listener is not None else None
        request_options = {'request_lifecycle': lifecycle} if lifecycle is not None else {}
        overflow_retried = False
        while True:
            parse_started = None
            try:
                kind, raw = self._services.request(self.item,path,payload,key=secret, **request_options)
                parse_started = self._services.monotonic()
                response = self._services.parse(self.protocol,kind,raw)
                self.usage_seq += 1
                if lifecycle is not None:
                    lifecycle.record_performance({'usage_seq': self.usage_seq,
                        'usage': self._services.normalize_usage(response.get('usage'), self.protocol)})
                listener = getattr(self, 'usage_listener', None)
                if listener is not None:
                    # Empty/rejected replies may still be billed before a retry or
                    # protocol-shape error. Report each parsed response exactly once.
                    listener(self._services.sanitize_usage(response.get('usage')), self.protocol)
                del history[base:]  # discard the assistant turn appended by a previous empty attempt
                calls, text, incomplete, stop = self._read_response(response, history)
                if lifecycle is not None:
                    lifecycle.record_performance({'parse_ms': self._services.milliseconds(parse_started)})
                    if text.strip() and lifecycle.started is not None:
                        lifecycle.record_performance({'response_text_available_ms': self._services.milliseconds(lifecycle.started)})
                    lifecycle.finish()
                break
            except MicuError as error:
                self._services.reset_delta_preview()
                if lifecycle is not None:
                    if parse_started is not None: lifecycle.record_performance({'parse_ms': self._services.milliseconds(parse_started)})
                    lifecycle.finish(error)
                # Only a rejected request can use this one-time recovery. A
                # parser/usage callback error occurs after a response arrived.
                if (not overflow_retried and parse_started is None and self._provider_overflow(error)
                        and self.pending and self.checkpoint_context is not None):
                    overflow_retried = True
                    overflow_started = self._services.monotonic()
                    overflow_before = self.request_metrics
                    candidate = self._smaller_candidate(history[:base], error)
                    if self._checkpoint_position(candidate[3]) >= self._checkpoint_position(overflow_before): raise
                    sent, path, payload, self.request_metrics = candidate
                    checkpoint = self._adopt_checkpoint(overflow_before, sent, 'hard_budget', trigger='provider_overflow')
                    if lifecycle is not None:
                        lifecycle.retry(error)
                    self.request_seq += 1
                    preparation = {'pack_ms': 0, 'measure_ms': 0,
                                   'checkpoint_ms': self._services.milliseconds(overflow_started)}
                    self._report_context(payload, preparation, overflow_started, checkpoint)
                    preparation['prepare_ms'] = self._services.milliseconds(overflow_started)
                    lifecycle = self._services.request_lifecycle(self.request_seq, request_listener, preparation) if request_listener is not None else None
                    request_options = {'request_lifecycle': lifecycle} if lifecycle is not None else {}
                    try: self._services.notify_retry({'attempt': 1, 'retries': 1, 'delay': 0, 'code': 'context_length',
                                              'label': '上下文超限，已压缩后重发', 'http_status': getattr(error, 'http_status', None),
                                              'message': '来源拒绝了过长的请求；已建立续接上下文后重发'})
                    except Exception: pass
                    continue
                if error.code != 'empty_response' or empty_attempt >= empty_retries:
                    if error.code == 'empty_response' and empty_attempt:
                        error.message += '（已自动重试 ' + str(empty_attempt) + ' 次仍为空。）'
                        error.args = (error.message,)
                        error.retries = empty_attempt
                    raise
                if lifecycle is not None:
                    lifecycle.retry(error)
            except Exception as error:
                self._services.reset_delta_preview()
                if lifecycle is not None:
                    lifecycle.finish(error)
                raise
            empty_attempt += 1
            delay = self._services.retry_interval(self.item)
            try: self._services.notify_retry({'attempt': empty_attempt, 'retries': empty_retries, 'delay': delay, 'code': 'empty_response',
                                      'label': '空响应', 'http_status': None, 'message': '模型返回空响应'})
            except Exception: pass
            self._services.sleep(delay)
        identities = {call['id'] for call in calls}
        self._check_archive_budget(history)
        if identities & self._used_call_ids:
            raise MicuError('tool_call','本轮工具调用 ID 已在较早步骤使用，未执行重复标识的工具。')
        self._used_call_ids.update(identities)
        self._wire_history = sent + copy.deepcopy(history[base:])
        if checkpoint is not None: self.checkpoint_count += 1
        self.history, self.pending, self.finished = history, calls, not calls or incomplete
        self._native_complete = not calls and not incomplete
        # Preserve native signed/thinking data internally; redact only exported fields.
        result = {'text':text,'calls':calls,'usage':response.get('usage') or {},'returned_model':response.get('model'),
                  'stop_reason':stop,'status':'incomplete' if incomplete else 'complete'}
        # Only fixed upstream categories may leave the native response. The
        # explanation/recommended model can contain arbitrary remote content.
        details = response.get('stop_details')
        if self.protocol == 'anthropic' and stop == 'refusal' and isinstance(details, dict):
            category = details.get('category')
            if details.get('type') == 'refusal' and isinstance(category, str) and category in REFUSAL_CATEGORIES:
                result['refusal_category'] = category
        return self._services.redact(result,secret)

    def _read_response(self, response, history):
        """Parse one response, appending the assistant turn to history."""
        calls, text, incomplete = [], '', False
        try:
            if self.protocol == 'anthropic':
                blocks = response.get('content',[])
                if not isinstance(blocks,list) or any(not isinstance(block,dict) for block in blocks):
                    raise MicuError('response_format','Anthropic 内容块格式无效，未执行工具。')
                stop = response.get('stop_reason')
                incomplete = stop in ('max_tokens','refusal','pause_turn','model_context_window_exceeded')
                if stop not in ('end_turn','tool_use','stop_sequence','max_tokens','refusal','pause_turn','model_context_window_exceeded'):
                    raise MicuError('response_status','Anthropic 返回未识别的停止原因，未标记完成。')
                text = _text_parts(blocks)
                response_items = len(blocks)
                if not incomplete: calls = [self._call(row.get('id'),row.get('name'),row.get('input')) for row in blocks if row.get('type') == 'tool_use']
                if stop == 'tool_use' and not calls:
                    raise MicuError('response_format','Anthropic 声称需要工具，但没有完整工具调用。')
                history.append({'role':'assistant','content':copy.deepcopy(blocks)})
            elif self.protocol == 'responses':
                output = response.get('output',[])
                if not isinstance(output,list) or any(not isinstance(item,dict) for item in output):
                    raise MicuError('response_format','Responses 输出条目格式无效，未执行工具。')
                stop = response.get('status')
                if stop in ('failed','error','cancelled','queued','in_progress'): raise MicuError('response_status','Responses 未完成，状态：' + stop)
                if stop not in ('completed','incomplete'):
                    raise MicuError('response_status','Responses 返回未识别状态，未标记完成。')
                incomplete = stop == 'incomplete'
                text = ''.join(_text_parts(row.get('content')) for row in output if row.get('type') == 'message') or response.get('output_text','')
                response_items = len(output)
                if not incomplete: calls = [self._call(row.get('call_id'),row.get('name'),row.get('arguments')) for row in output if row.get('type') == 'function_call']
                history.extend(copy.deepcopy(output))
                if incomplete: stop = response.get('incomplete_details',{}).get('reason','incomplete')
            else:
                choice = response['choices'][0]
                message, stop = choice['message'], choice.get('finish_reason')
                incomplete = stop in ('length','content_filter','insufficient_system_resource','aborted')
                if stop not in ('stop','tool_calls','function_call','length','content_filter','insufficient_system_resource','aborted'):
                    raise MicuError('response_status','Chat Completions 返回未识别的停止原因，未标记完成。')
                text = _text_parts(message.get('content'))
                response_items = len(response['choices'])
                if not incomplete: calls = [self._call(row.get('id'),row.get('function',{}).get('name'),row.get('function',{}).get('arguments')) for row in (message.get('tool_calls') or [])]
                if stop in ('tool_calls','function_call') and not calls:
                    raise MicuError('response_format','模型声称需要工具，但没有完整工具调用。')
                history.append(copy.deepcopy(message))
            if len({call['id'] for call in calls}) != len(calls): raise MicuError('tool_call','工具调用 ID 重复，未执行。')
            if not text.strip() and not calls and not incomplete:
                # Only validated enums and measured counts enter the public error.
                # An empty end_turn is not evidence of filtering or token exhaustion.
                detail = ('协议 ' + self.protocol + '；停止原因 ' + stop +
                          '；返回条目 ' + str(response_items) + '；可见文本字符 ' + str(len(text)))
                raise MicuError('empty_response','模型未返回可显示文本或工具调用。' +
                                '来源已结束回复，但未说明空回复原因（' + detail + '）。')
        except MicuError: raise
        except Exception: raise MicuError('response_format','模型返回结构无效，未执行工具。') from None
        return calls, text, incomplete, stop

