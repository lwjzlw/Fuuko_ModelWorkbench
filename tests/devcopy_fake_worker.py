"""Stand-in worker for F1 host tests: writes through NativeTools, no model IO.

Top level: optionally delegate two full children, then write PARENT.txt.
Child: write the file named in its task package.
"""
import json
from pathlib import Path
import sys
import threading

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from native_tools import NativeTools  # noqa: E402

_OUTPUT_LOCK = threading.Lock()


def emit(kind, **values):
    # The two delegated calls emit from different threads. print() writes its
    # JSON body and newline separately, so guard the complete protocol frame.
    with _OUTPUT_LOCK:
        print(json.dumps({'type': kind, **values}, ensure_ascii=False), flush=True)


def write(request, name, text):
    tools = NativeTools(request)
    try:
        # Aim at the ORIGINAL project path on purpose: the copy must absorb it.
        origin = (request.get('dev_copy') or {}).get('shared_root') or request['workspace']
        target = str(Path(origin) / name)
        if Path(target).exists():
            before = tools.read_file(target)
            return tools.write_file(target, text, expected_sha256=before['file_sha256'])
        return tools.write_file(target, text, create_only=True)
    finally:
        tools.close()


def main():
    request = json.load(sys.stdin)
    if request.get('delegation_depth'):
        package = request['messages'][0]['content']
        if 'WRITE_AT:' in package:
            # Absolute original path: the (possibly narrowed) copy must absorb it.
            target = package.split('WRITE_AT:', 1)[1].split()[0]
            tools = NativeTools(request)
            try:
                result = tools.write_file(target, 'child at ' + Path(target).name + '\n')
            finally:
                tools.close()
            emit('result', text=json.dumps({'workspace': request['workspace'], 'path': result['path']}))
            return
        name = package.split('WRITE:', 1)[1].split()[0]
        result = write(request, name, 'child ' + name + '\n')
        emit('result', text=json.dumps({'workspace': request['workspace'], 'path': result['path']}))
        return
    command = request['messages'][-1]['content']
    if command == 'DELEGATE_NARROW':
        from delegation_client import call
        target = str(Path(request['workspace']) / 'sub' / 'x.txt')
        result = call(request, emit, 'delegate_task', {'task': 'WRITE_AT:' + target, 'max_steps': 3,
                      'timeout_seconds': 60, 'scope': ['sub/x.txt']}, 'n1', 1)
        emit('result', text=json.dumps({'children': [result['result']]}, ensure_ascii=False))
        return
    if command == 'DELEGATE_TWO':
        from concurrent.futures import ThreadPoolExecutor
        from delegation_client import call
        calls = [({'task': 'WRITE:a.txt', 'max_steps': 3, 'timeout_seconds': 60, 'scope': ['a.txt']}, 'c1'),
                 ({'task': 'WRITE:b.txt', 'max_steps': 3, 'timeout_seconds': 60, 'scope': ['b.txt']}, 'c2')]
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda item: call(request, emit, 'delegate_task', item[0], item[1], 1), calls))
        emit('result', text=json.dumps({'children': [r['result'] for r in results]}, ensure_ascii=False))
        return
    if command.startswith('WRITE:'):
        name, text = command[6:].split('|', 1)
        result = write(request, name, text)
        emit('result', text=json.dumps({'workspace': request['workspace'], 'path': result['path']}))
        return
    emit('error', text='unknown fixture command')


if __name__ == '__main__':
    main()
