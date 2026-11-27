"""Actual full tools/commands behind a synthetic parent/child host, no model IO."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import threading

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from native_tools import NativeTools
from delegation_client import call


_OUTPUT_LOCK = threading.Lock()


def emit(kind, **values):
    # Concurrent delegation calls share stdout. print writes the JSON body and
    # newline separately; serialize the whole frame so the host never drops a
    # concatenated request and leaves its receipt waiter blocked indefinitely.
    with _OUTPUT_LOCK:
        print(json.dumps({'type': kind, **values}, ensure_ascii=False), flush=True)


def powershell_string(value):
    return "'" + str(value).replace("'", "''") + "'"


def main():
    request = json.load(sys.stdin)
    native = NativeTools(request)
    try:
        if request.get('delegation_depth'):
            package = request['messages'][0]['content']
            name = 'alpha' if 'MODULE:alpha' in package else 'beta'
            value = 2 if name == 'alpha' else 3
            native.write_file(name + '.py', 'VALUE = ' + str(value) + '\n')
            script = ('& ' + powershell_string(sys.executable) + ' -B -c '
                      + powershell_string('import ' + name + '; assert ' + name + '.VALUE == ' + str(value))
                      + '\nif ($LASTEXITCODE -ne 0) { throw "child test failed" }\n'
                      + "New-Item -ItemType Directory -Path 'work' -Force | Out-Null\n"
                      + "[IO.File]::WriteAllText((Join-Path $PWD 'work/test-result.txt'), 'child test passed')")
            checked = native.run_command(script, timeout=20)
            if checked['exit_code'] != 0:
                raise RuntimeError(json.dumps(checked))
            output = native.read_file('work/test-result.txt')['content']
            emit('result', text=json.dumps({'workspace': request['workspace'], 'module': name,
                                           'command_exit': checked['exit_code'], 'artifact': output}))
            return
        arguments = [({'task': 'Edit and test MODULE:' + name, 'max_steps': 4,
                       'timeout_seconds': 60, 'scope': [name + '.py']}, 'full-' + name)
                     for name in ('alpha', 'beta')]
        with ThreadPoolExecutor(2) as pool:
            children = list(pool.map(lambda item: call(request, emit, 'delegate_task', item[0], item[1], 1), arguments))
        assert native.read_file('alpha.py')['content'] == 'VALUE = 2\n'
        assert native.read_file('beta.py')['content'] == 'VALUE = 3\n'
        integration = native.run_command('& ' + powershell_string(sys.executable) + ' -B -c '
                                         + powershell_string('import alpha,beta; assert alpha.VALUE+beta.VALUE == 5'), timeout=20)
        if integration['exit_code'] != 0:
            raise RuntimeError(json.dumps(integration))
        emit('result', text=json.dumps({'workspace': request['workspace'], 'integration_exit': integration['exit_code'],
                                       'children': [row['result'] for row in children]}, ensure_ascii=False))
    except Exception as error:
        emit('error', text=str(error))
    finally:
        native.close()


if __name__ == '__main__':
    main()
