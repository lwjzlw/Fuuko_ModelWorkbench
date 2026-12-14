"""Synthetic agy ACP server for ordering, steering and question tests."""
import json
import os
from pathlib import Path
import sys
import threading
import time

session, pending, turns = 'agy-synthetic', None, 0
lock = threading.Lock()
scenario = os.environ.get('MW_AGY_ACP_SCENARIO', 'success')


def out(value):
    with lock:
        print(json.dumps(dict(jsonrpc='2.0', **value)), flush=True)


def event(update):
    out({'method': 'session/update', 'params': {'sessionId': session, 'update': update}})


def result(identity, value):
    out({'id': identity, 'result': value})


def finish(identity, text):
    event({'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': text}})
    result(identity, {'stopReason': 'end_turn', 'usage': {'inputTokens': 12, 'outputTokens': 4}})


for line in sys.stdin:
    frame = json.loads(line)
    with Path(os.environ['MW_AGY_ACP_LOG']).open('a', encoding='utf-8') as log:
        log.write(json.dumps(frame) + '\n')
    method, identity, params = frame.get('method'), frame.get('id'), frame.get('params', {})
    if method == 'initialize':
        if scenario == 'slow_init': time.sleep(1.2)
        result(identity, {'protocolVersion': 1, 'agentCapabilities': {'sessionCapabilities': {'resume': {}},
            'promptCapabilities': {'image': scenario != 'image_capability_false'}}})
    elif method in ('session/new', 'session/resume'):
        if method == 'session/resume' and scenario in ('missing_session', 'resume_auth'):
            out({'id': identity, 'error': {'code': -32602 if scenario == 'missing_session' else -32000,
                'message': 'Unknown sessionId' if scenario == 'missing_session' else 'Authentication required'}})
            continue
        session = params.get('sessionId', session)
        result(identity, {'sessionId': session, 'models': {'availableModels': [
            {'modelId': name} for name in ('fixture-model', 'gemini-4-neon-high', 'gemini-4-neon-medium')]}})
    elif method in ('session/set_mode', 'session/set_model', 'session/set_config_option', 'session/close'):
        result(identity, {})
    elif method == 'session/prompt':
        turns += 1
        text = '\n'.join(block.get('text', '') for block in params['prompt'] if block.get('type') == 'text')
        if scenario == 'image_rejected':
            out({'id': identity, 'error': {'code': -32000, 'message': 'Selected upstream model rejected image input: image/png is unsupported here.'}})
        elif scenario == 'error' and turns > 1:
            out({'id': identity, 'error': {'code': -1, 'message': 'synthetic rejection'}})
        elif scenario in ('steer', 'error') and turns == 1:
            pending = identity
            event({'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': 'Working. '}})
        elif scenario in ('steer', 'error') and turns == 2:
            finish(identity, 'Follow-up: ' + text)
            finish(pending, ' Done.')
        elif scenario == 'question' and turns == 1:
            event({'sessionUpdate': 'tool_call_update', 'toolCallId': 'ask-1', 'name': 'ask_question',
                'status': 'pending', 'rawInput': {'questions': [{'question': 'Pick a color?', 'options': ['Blue', 'Green']}]}})
            result(identity, {'stopReason': 'end_turn'})
        elif scenario == 'queue' and turns == 1:
            event({'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': 'Working. '}})
            def delayed(i=identity):
                time.sleep(.15)
                finish(i, 'First turn.')
            threading.Thread(target=delayed, daemon=True).start()
        else:
            event({'sessionUpdate': 'tool_call', 'toolCallId': 'read-1', 'title': 'Read', 'status': 'in_progress'})
            event({'sessionUpdate': 'tool_call_update', 'toolCallId': 'read-1', 'status': 'completed', 'rawOutput': 'synthetic'})
            finish(identity, 'Answer: ' + text)
    elif method == 'session/cancel' and pending:
        result(pending, {'stopReason': 'cancelled'})
    else:
        out({'id': identity, 'error': {'code': -32601, 'message': 'Unknown method'}})
