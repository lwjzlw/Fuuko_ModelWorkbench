"""Offline Kimi ACP fixture. It never contacts a network or invokes model tools."""
import json
import os
from pathlib import Path
import sys
import uuid

sys.stdin.reconfigure(encoding='utf-8')
sys.stdout.reconfigure(encoding='utf-8')
if '--version' in sys.argv:
    print('2.4.1'); raise SystemExit(0)
if sys.argv[1:] == ['provider', 'list']:
    print('fixture type=openai models=1 source=custom\n\nDefault model: fixture-model')
    raise SystemExit(0)
if sys.argv[1:] != ['acp']:
    raise SystemExit(2)
scenario = os.environ.get('MW_KIMI_TEST_SCENARIO', 'success')
log_path = Path(os.environ['MW_KIMI_TEST_LOG'])
session = 'fake-' + uuid.uuid4().hex
model = 'workbench' if os.environ.get('MW_KIMI_GATEWAY_TOKEN') else 'fixture-model'
pending = None
turns = 0


def out(body):
    print(json.dumps({'jsonrpc': '2.0', **body}, ensure_ascii=False), flush=True)


def result(identity, body):
    if scenario == 'large_init' and 'protocolVersion' in body:
        body['_meta'] = {'padding': 'x' * (5 * 1024 * 1024)}
    out({'id': identity, 'result': body})


def event(update):
    out({'method': 'session/update', 'params': {'sessionId': session, 'update': update}})


def config():
    return {'configOptions': [
        {'id': 'model', 'type': 'select', 'currentValue': model, 'options': [{'value': model, 'name': model}]},
        {'id': 'thinking', 'type': 'select', 'currentValue': 'high', 'options': [{'value': v, 'name': v} for v in ('off', 'high')]},
        {'id': 'mode', 'type': 'select', 'currentValue': 'default', 'options': [{'value': v, 'name': v} for v in ('default', 'plan', 'auto', 'yolo')]},
    ]}


def finished(identity, text='new answer'):
    event({'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': text}})
    result(identity, {'stopReason': 'end_turn'})


for line in sys.stdin:
    request = json.loads(line)
    with log_path.open('a', encoding='utf-8') as log:
        log.write(json.dumps(request, ensure_ascii=False) + '\n')
    method, identity, params = request.get('method'), request.get('id'), request.get('params', {})
    if method == 'initialize':
        result(identity, {'protocolVersion': 2 if scenario == 'version' else 1,
                          'agentCapabilities': {'loadSession': True, 'promptCapabilities': {'image': scenario != 'no_images'},
                                                'sessionCapabilities': {'resume': {}, 'fork': {}}}})
    elif method == 'session/new':
        commands = [] if scenario == 'missing_command' else [{'name': n} for n in ('help', 'status', 'usage', 'mcp', 'tasks', 'compact', 'skill:synthetic')]
        event({'sessionUpdate': 'available_commands_update', 'availableCommands': commands})
        result(identity, {'sessionId': session, **config()})
    elif method in ('session/resume', 'session/load'):
        session = params['sessionId']
        if scenario == 'missing_session':
            out({'id': identity, 'error': {'code': -32602, 'message': 'Unknown sessionId'}})
        else:
            event({'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': 'OLD HISTORY'}})
            event({'sessionUpdate': 'available_commands_update', 'availableCommands': [{'name': 'usage'}]})
            result(identity, config())
    elif method == 'session/fork':
        result(identity, {'sessionId': session if scenario == 'self_fork' else 'branched-session', **config()})
    elif method == 'session/set_config_option':
        result(identity, config())
    elif method == 'session/set_mode':
        result(identity, {})
    elif method == 'session/prompt':
        turns += 1
        text = '\n'.join(p.get('text', '') for p in params['prompt'])
        if scenario == 'rpc_error':
            out({'id': identity, 'error': {'code': -32000, 'message': 'Login required'}})
        elif scenario == 'exit':
            raise SystemExit(7)
        elif scenario == 'late_exit':
            finished(identity)
            raise SystemExit(7)
        elif scenario == 'empty':
            result(identity, {'stopReason': 'end_turn'})
        elif scenario == 'cancelled':
            result(identity, {'stopReason': 'cancelled'})
        elif scenario == 'malformed':
            print('invalid-json', flush=True)
        elif scenario == 'timeout':
            pending = identity
        elif scenario == 'long_turn' and turns == 1:
            # A long first turn: some output, then it only ends through session/cancel.
            event({'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': 'partial work'}})
            pending = identity
        elif scenario == 'long_turn':
            finished(identity, 'follow-up answer:' + text[-60:])
        elif scenario == 'progress_and_plan':
            event({'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': 'Public progress before reading.'}})
            event({'sessionUpdate': 'plan', 'entries': [
                {'content': 'Read the fixture', 'status': 'in_progress', 'priority': 'high'},
                {'content': 'Summarize the result', 'status': 'pending', 'priority': 'medium'},
            ]})
            event({'sessionUpdate': 'tool_call', 'toolCallId': '1:read', 'name': 'Read', 'status': 'in_progress', 'rawInput': {'path': 'synthetic.txt'}})
            event({'sessionUpdate': 'tool_call_update', 'toolCallId': '1:read', 'status': 'completed', 'rawOutput': 'synthetic evidence'})
            event({'sessionUpdate': 'plan', 'entries': [
                {'content': 'Read the fixture', 'status': 'completed', 'priority': 'high'},
                {'content': 'Summarize the result', 'status': 'completed', 'priority': 'medium'},
            ]})
            finished(identity, 'Only the final answer.')
        elif scenario in ('permission', 'permission_always', 'question', 'plan_review'):
            pending = identity
            if scenario == 'question':
                title = 'Pick blue'
                options = [{'optionId': 'q0_opt_0', 'name': 'Blue', 'kind': 'allow_once'},
                           {'optionId': 'q0_skip', 'name': 'Skip', 'kind': 'reject_once'}]
            elif scenario == 'plan_review':
                title = 'Review plan'
                options = [{'optionId': 'plan_approve', 'name': 'Approve', 'kind': 'allow_once'},
                           {'optionId': 'plan_revise', 'name': 'Revise', 'kind': 'reject_once'},
                           {'optionId': 'plan_reject_and_exit', 'name': 'Reject and Exit', 'kind': 'reject_once'}]
            elif scenario == 'permission_always':
                title = 'Synthetic write'
                options = [{'optionId': 'approve_once', 'name': 'Approve once', 'kind': 'allow_once'},
                           {'optionId': 'approve_always', 'name': 'Approve for this session', 'kind': 'allow_always'},
                           {'optionId': 'reject', 'name': 'Reject', 'kind': 'reject_once'}]
            else:
                title = 'Synthetic write'
                options = [{'optionId': 'approve_once', 'name': 'Approve once', 'kind': 'allow_once'},
                           {'optionId': 'reject', 'name': 'Reject', 'kind': 'reject_once'}]
            out({'id': 'permission-1', 'method': 'session/request_permission', 'params': {
                'sessionId': session, 'toolCall': {'title': title, 'rawInput': {'path': 'synthetic.txt'}},
                'options': options}})
        elif text.startswith('/'):
            finished(identity, 'CMD:' + text)
        else:
            event({'sessionUpdate': 'tool_call', 'toolCallId': '1:read', 'title': 'Read', 'kind': 'read', 'status': 'in_progress', 'rawInput': {'path': 'synthetic.txt'}})
            event({'sessionUpdate': 'tool_call_update', 'toolCallId': '1:read', 'status': 'completed', 'rawOutput': 'synthetic evidence'})
            finished(identity, 'new answer' if turns == 1 else '\nfollow-up answer')
    elif identity == 'permission-1' and 'result' in request:
        selected = request['result']['outcome']
        finished(pending, 'selection:' + str(selected.get('optionId', selected['outcome'])))
        pending = None
    elif method == 'session/cancel':
        if pending is not None:
            result(pending, {'stopReason': 'cancelled'}); pending = None
    elif method == 'session/close':
        result(identity, {})
    else:
        out({'id': identity, 'error': {'code': -32601, 'message': 'Method not found'}})
