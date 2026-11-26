"""Validated tool batches with ordered receipts and bounded parallel cleanup.

The host chooses eligible tools, deadlines, failure limits and evidence storage.
This module owns execution order: validate all IDs before I/O, finish an already
started read pair, persist each outcome, then announce it. No later pair queues.
"""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import json
from typing import Callable

from ai_platform.contracts.tools import ToolError


@dataclass(frozen=True)
class ToolBatchHooks:
    begin_batch: Callable
    before_group: Callable
    parallel_ready: Callable
    measure_group: Callable
    execute: Callable
    read_pair: Callable
    remember: Callable
    persist: Callable
    emit: Callable
    track_failure: Callable
    render: Callable
    record_readback: Callable
    evidence_message_id: str | None = None


def read_parallel_pair(read, calls, *, thread_name_prefix='agent-read'):
    """Return both outcomes before propagating an error through the caller."""
    def invoke(call):
        try:
            return read(call['name'], call.get('arguments')), None
        except BaseException as error:
            return None, error
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix=thread_name_prefix) as pool:
        futures = [pool.submit(invoke, call) for call in calls]
        return [future.result() for future in futures]


def track_failure(failures, name, arguments, unsuccessful, *, same_call_limit,
                  same_tool_limit, neutral_tools):
    """Count repeated failures using limits and neutral tools from the host."""
    if name in neutral_tools:
        return None
    if not unsuccessful:
        failures.clear()
        return None
    signature = name + '\0' + json.dumps(arguments, ensure_ascii=False, sort_keys=True, default=str)
    calls = failures.setdefault('calls', {})
    tools = failures.setdefault('tools', {})
    calls[signature] = calls.get(signature, 0) + 1
    tools[name] = tools.get(name, 0) + 1
    if calls[signature] >= same_call_limit:
        return '工具 ' + name + ' 用同样的参数连续失败 ' + str(same_call_limit) + ' 次，停止重复调用；保留已有结果。'
    if tools[name] >= same_tool_limit:
        return '工具 ' + name + ' 连续失败 ' + str(same_tool_limit) + ' 次，期间没有其他工具成功；为避免原地打转先停下，保留已有结果。'
    return None


def run_tool_batch(calls, *, hooks: ToolBatchHooks, parallel_eligible=False):
    if not isinstance(calls, list) or len(calls) > 64:
        raise ToolError('tool_calls', '单步工具调用列表无效或过多。')
    identities = set()
    for call in calls:
        if (not isinstance(call, dict) or not isinstance(call.get('id'), str)
                or not isinstance(call.get('name'), str) or call['id'] in identities):
            raise ToolError('tool_calls', '模型返回了无效或重复的工具调用 ID。')
        identities.add(call['id'])
    hooks.begin_batch()
    results, position = [], 0
    while position < len(calls):
        hooks.before_group()
        parallel = parallel_eligible and hooks.parallel_ready() and position + 1 < len(calls)
        batch = calls[position:position + (2 if parallel else 1)]
        with hooks.measure_group(batch) as metrics:
            for call in batch:
                hooks.emit('tool', name=call['name'], arguments=call.get('arguments'),
                           call_id=call['id'], status='running')
            outcomes = hooks.read_pair(batch) if parallel else [(None, None)]
            fatal = None
            for call, (output, caught) in zip(batch, outcomes):
                name, arguments = call['name'], call.get('arguments')
                try:
                    if parallel:
                        if caught is not None:
                            raise caught
                        hooks.remember(name, output)
                    else:
                        output = hooks.execute(call)
                    unsuccessful = isinstance(output, dict) and (output.get('timed_out') or output.get('exit_code', 0) != 0 or output.get('isError'))
                    payload = {'ok': not unsuccessful, 'result': output}
                except ToolError as error:
                    unsuccessful = True
                    payload = {'ok': False, 'error': {'code': error.code, 'message': error.message}}
                except BaseException as error:
                    if not parallel:
                        raise
                    if fatal is None:
                        fatal = error
                    unsuccessful = True
                    payload = {'ok': False, 'error': {
                        'code': 'cancelled' if isinstance(error, KeyboardInterrupt) else 'local_failure',
                        'message': '本次读取已中断或发生本地错误；原始异常未写入回执。'}}
                stop = hooks.track_failure(name, arguments, unsuccessful)
                if hooks.evidence_message_id:
                    payload['evidence'] = {'message_id': hooks.evidence_message_id, 'call_id': call['id']}
                save_error = None
                try:
                    hooks.persist(name, arguments, payload, call['id'])
                except BaseException as error:
                    save_error = error
                announced = payload
                if save_error is not None and 'evidence' in payload:
                    announced = {key: value for key, value in payload.items() if key != 'evidence'}
                    announced['evidence_saved'] = False
                delivery_error = None
                try:
                    hooks.emit('tool', name=name, arguments=arguments, result=announced,
                               call_id=call['id'], status='complete' if payload['ok'] else 'error')
                except BaseException as error:
                    delivery_error = error
                completion_error = save_error if save_error is not None else delivery_error
                if completion_error is not None:
                    if not parallel:
                        raise completion_error
                    if fatal is None:
                        fatal = completion_error
                rendered = hooks.render(payload)
                results.append({'id': call['id'], 'content': rendered})
                hooks.record_readback(name, rendered, metrics)
                if stop and fatal is None:
                    fatal = ToolError('tool_retry_limit', stop)
            if fatal is not None:
                raise fatal
            position += len(batch)
    return results
