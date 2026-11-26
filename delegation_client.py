"""Worker-side bound stdio requests. No desktop API token is exposed."""
import hashlib
import json
import time
from pathlib import Path
from native_tools import ToolError

from delegation import DELEGATE_SCHEMA, READ_SCHEMA, REVIEW_SCHEMA, REVISE_SCHEMA

ACTIONS = {'delegation_revise': 'revise', 'delegate_task': 'run', 'delegation_read': 'read', 'delegation_review': 'review'}

# Only fixed host error identities may cross the stdio envelope. Unknown codes
# are not copied into model-visible diagnostics (they may contain arbitrary data).
ERROR_CODES = frozenset({
    'arguments', 'cancelled', 'delegation_denied', 'delegation_failed',
    'delegation_permission', 'delegation_budget', 'delegation_pending',
    'delegation_start', 'delegation_result', 'delegation_unsettled',
    'delegation_owner', 'delegation_changed', 'delegation_missing',
    'delegation_conflict', 'delegation_limit', 'delegation_capacity',
    'delegation_state', 'delegation_delivery', 'review_verdict',
    'review_state', 'review_evidence', 'delegation_revision_limit',
    'delegation_revision_state', 'delegation_revision_review',
})
ERROR_HINTS = {
    'delegation_limit': '本轮新子任务名额已用完，不要更换参数或 call_id 重派发；回读已有结果，按原分工修订或报告缺口。',
    'delegation_budget': '不要原样重试；可减少 max_steps，或按原分工报告预算缺口，不扩大授权。',
    'delegation_pending': '已有执行尚未结算；等待其结算或回读已有结果，不新建重复任务。',
    'delegation_capacity': '宿主暂时没有执行容量；等待已有任务结算，不连续重复派发。',
    'delegation_changed': '先回读最新结果和 SHA256，再按当前版本提交操作。',
    'delegation_conflict': '原 call_id 已绑定另一份任务或来源，不复用它替换既有任务。',
    'review_evidence': '先完成原分工要求的父验证，并引用本轮已保存的真实验证回执。',
    'delegation_revision_limit': '该子任务修订次数已用完；回读已有结果，按原分工报告缺口。',
    'delegation_revision_state': '先回读子任务当前状态和结果，确认它已结算并可修订。',
    'delegation_revision_review': '先完成当前子结果的复核并记录真实证据，再按原分工修订。',
}


def error_fields(error):
    """Host-side envelope fields; legacy plain ValueErrors remain validation errors."""
    code = getattr(error, 'code', 'arguments')
    if not isinstance(code, str) or code not in ERROR_CODES:
        code = 'delegation_failed'
    return {'error': str(error)[:500], 'error_code': code}


def response_error(value):
    code = value.get('error_code')
    if not isinstance(code, str) or code not in ERROR_CODES:
        code = 'delegation_failed'
    text = value.get('error')
    text = text[:500] if isinstance(text, str) else '委派宿主返回了无效错误说明。'
    if code in ERROR_HINTS:
        text += ' ' + ERROR_HINTS[code]
    return ToolError(code, text)


def reply_path(request, call_id, action):
    key = hashlib.sha256((action + ':' + call_id).encode('utf-8')).hexdigest()
    return Path(request['data_dir']) / 'run-inbox' / request['run_id'] / 'delegation' / (key + '.json')


def reply_fingerprint(request, call_id, action, arguments):
    """Bind a receipt to raw canonical arguments AND the original host request.

    Do not include current step: replaying a completed call later is valid.
    Do not normalize task text or apply defaults: that could hide a changed
    invocation. Only JSON object key order is immaterial.
    """
    binding = {key: request.get(key) for key in (
        'run_id', 'chat_id', 'project_id', 'assistant_message_id',
        'source_message_id', 'provider', 'model', 'source_fingerprint', 'mode')}
    binding['delegation_depth'] = request.get('delegation_depth', 0)
    value = {'binding': binding, 'call_id': call_id, 'action': action, 'arguments': arguments}
    try:
        raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
    except (TypeError, ValueError):
        raise ToolError('arguments', '委派参数或来源绑定不是有效 JSON，未派发。') from None
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def call(request, emit, name, arguments, call_id, step):
    if request.get('mode') != 'full' or request.get('delegation_depth', 0) != 0 or not request.get('delegation_enabled'):
        raise ToolError('delegation_denied', '仅宿主绑定的完全访问父任务可使用子代理。')
    action = ACTIONS.get(name)
    if action is None:
        raise ToolError('delegation_denied', '未知的委派操作。')
    target = reply_path(request, call_id, action)
    expected = reply_fingerprint(request, call_id, action, arguments)
    version = request.get('delegation_protocol_version')
    if version is not None and (type(version) is not int or version not in (0, 1, 2)):
        raise ToolError('delegation_denied', '委派宿主协议版本不受支持，未派发。')
    bound_protocol = version == 2
    cancel = target.parent.parent / 'cancel'
    if cancel.exists():
        raise RuntimeError('父任务已取消，正在结算子任务。')
    # An old host has no receipt fingerprints. Its first fresh call remains
    # usable, but only this worker's observed argument/source binding can make
    # a later receipt known. Never adopt an unknown pre-existing legacy reply.
    if not bound_protocol:
        try:
            previous_value = json.loads(target.read_text(encoding='utf-8'))
        except FileNotFoundError:
            previous_value = {}
        previous_result = previous_value.get('result')
        if (previous_value.get('parent_must_stop') or
                isinstance(previous_result, dict) and previous_result.get('parent_must_stop')):
            raise RuntimeError('子任务未可靠结算，父任务停止以免并发写入。')
        bindings = request.setdefault('_delegation_call_bindings', {})
        identity = action + ':' + call_id
        previous = bindings.get(identity)
        if (previous is not None and previous != expected) or (target.exists() and previous != expected):
            raise ToolError('delegation_conflict', '旧版委派回执参数或来源绑定未知或已变化，未采用旧结果或重新派发。')
        bindings[identity] = expected
        # Legacy never enables the new quota cache or the success fast path.
        try:
            emit('delegation_request', action=action, arguments=arguments, call_id=call_id, step=step)
        except Exception:
            if previous is None:
                bindings.pop(identity, None)
            raise
    # V2 immutable, fully bound replies remain readable even after all new-task
    # slots are used, without a second host request just to read such a receipt.
    elif not target.exists():
        if (action == 'run' and request.get('_delegation_limit_run') == request.get('run_id')
                and request.get('_delegation_limit_binding') == reply_fingerprint(request, '', 'run', {})):
            raise response_error({'error_code': 'delegation_limit', 'error': '宿主已确认本轮新子任务名额用完。'})
        emit('delegation_request', action=action, arguments=arguments, call_id=call_id, step=step)
    while True:
        if cancel.exists():
            raise RuntimeError('父任务已取消，正在结算子任务。')
        try:
            value = json.loads(target.read_text(encoding='utf-8'))
        except FileNotFoundError:
            time.sleep(.1)
            continue
        if value.get('call_id') != call_id or value.get('action') != action:
            raise RuntimeError('委派响应绑定不匹配。')
        if value.get('parent_must_stop'):
            raise RuntimeError('子任务未可靠结算，父任务停止以免并发写入。')
        if bound_protocol and value.get('request_sha256') != expected:
            raise ToolError('delegation_conflict',
                '委派回执缺少或不匹配本次参数及来源绑定；未采用旧结果或继续重派发。'
                '同一 call_id 不可改作另一任务；旧版无绑定回执须先由宿主核对。')
        if value.get('error'):
            error = response_error(value)
            if bound_protocol and action == 'run' and error.code == 'delegation_limit':
                request['_delegation_limit_run'] = request.get('run_id')
                request['_delegation_limit_binding'] = reply_fingerprint(request, '', 'run', {})
            raise error
        result = value['result']
        if result.get('parent_must_stop'):
            raise RuntimeError('子任务终止尚未确认，父任务停止以免并发写入。')
        if name in ('delegate_task', 'delegation_revise'):
            result['isError'] = result.get('status') != 'returned'
        return result
