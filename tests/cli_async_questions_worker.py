"""Codex app-server fixture. Only the remote process is synthetic."""
import json
from collections import deque
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401
import cli_claude
import cli_codex
from cli_process import ProcessRecorder
from worker import Inbox

THREAD, TURN = 'async-fixture', 'turn-one'


def item(**fields):
    return {'method': 'item/completed', 'params': {'threadId': THREAD, 'turnId': TURN, 'item': fields}}


class Fixture:
    def __init__(self):
        self.answers = []
        self.events = deque([
            item(type='agentMessage', id='user-q', phase='commentary', delivery='async',
                 questions=[{'title': '希望怎样拆分？', 'options': ['独立发布', '同一仓库', '手机私有']},
                            {'title': '版本说明？', 'options': None}],
                 text='希望怎样拆分？\n\n- 独立发布\n- 同一仓库\n- 手机私有\n\n版本说明？'),
            # This notification must be processed before the user responds.
            item(type='agentMessage', id='progress', phase='commentary', text='继续处理其余工作。'),
        ])

    def receive(self):
        if self.events:
            return self.events.popleft()
        time.sleep(.03)
        return {'_idle': True}

    def send(self, packet):
        assert packet['method'] == 'turn/steer'
        params = packet['params']
        assert (params['threadId'], params['expectedTurnId']) == (THREAD, TURN)
        delivered = '\n'.join(entry['text'] for entry in params['input'] if entry['type'] == 'text')
        expected = ('同一仓库', '只发布桌面版，保留历史。')[len(self.answers)]
        assert expected in delivered
        self.answers.append(expected)
        self.events.append({'id': packet['id'], 'result': {'turnId': TURN}})
        if len(self.answers) == 2:
            self.events.append(item(type='agentMessage', id='final', phase='final_answer',
                                    text='收到两次回答，' + '，'.join(self.answers)))
            self.events.append({'method': 'turn/completed', 'params': {
                'threadId': THREAD, 'turn': {'id': TURN, 'status': 'completed'}}})


def main():
    request = json.load(sys.stdin)
    emit = ProcessRecorder(request, lambda kind, **fields: print(
        json.dumps({'type': kind, **fields}, ensure_ascii=False), flush=True))
    host = cli_claude._Host(emit, Inbox(request), request['mode'], {'approval': 'deny'})
    assert host.interactive
    state = cli_codex.Turn(emit, host)
    state.thread_id, state.turn_id = THREAD, TURN
    process = Fixture()
    rpc = cli_codex.RPC(process, state.notify, state.approval)
    answer, usage, turns = cli_codex.drive_turns(rpc, state, host, THREAD, '', 60)
    assert len(process.answers) == 2 and turns == 1
    emit('result', text=answer, usage=usage, steps=turns)


if __name__ == '__main__':
    main()
