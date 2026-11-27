"""Upstream connection test for one exact source/model: one tiny request, no tools.

`run_probe` (host side) starts this file as a subprocess so a slow or hung
upstream never blocks the HTTP server thread or touches the server's transport
globals. `main` (child side) sends a single short prompt and reports latency,
returned model and a short reply preview. Nothing is written to chats, usage
statistics or model configuration.
"""
if __name__ == '__main__':  # run by path: the other module folders (see mw_paths.py) become importable
    import sys as _sys, pathlib as _pathlib; _sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
    import mw_paths  # noqa: E402,F401
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROMPT = '连接测试：只回复 OK'
MAX_TOKENS = 256          # small but enough for reasoning models to emit text
DEFAULT_TIMEOUT = 90
MAX_TIMEOUT = 300
_SECRET = re.compile(r'(?i)(bearer\s+)\S+|\b(sk|key|token)[-_][A-Za-z0-9_\-]{8,}')


def clean_error(text, limit=600):
    text = _SECRET.sub(lambda m: (m.group(1) or '') + '***', str(text or ''))
    text = ' '.join(text.split())
    return text[:limit] or '未知错误'


def checked(request):
    from store import _selection
    if not isinstance(request, dict) or set(request) - {'effort'} != {'data_dir', 'provider', 'model'}:
        raise ValueError('连接测试输入格式无效。')
    _selection(request['provider'], request['model'])
    if 'effort' in request:
        import reasoning_effort
        if not isinstance(request['effort'], str) or request['effort'] not in reasoning_effort.LEVELS:
            raise ValueError('推理强度无效。')
    directory = request['data_dir']
    if not isinstance(directory, str) or len(directory) > 4096 or '\x00' in directory or not Path(directory).is_absolute():
        raise ValueError('数据目录无效。')
    return request


def _cli_result(request, result, elapsed_ms):
    """Translate adapter variants into the same connection-test UI contract."""
    if not isinstance(result, dict):
        result = {'ok': False, 'error_type': 'ProbeOutput', 'error': 'CLI 测试没有返回可解析的结果。'}
    result = dict(result)
    ok = result.get('ok') is True
    fields = ('reply', 'text', 'detail') if ok else ('error', 'text', 'detail')
    message = next((result.get(key) for key in fields if isinstance(result.get(key), str) and result[key].strip()), '')
    # Legacy diagnostic fields may be unbounded; only expose the sanitized preview.
    result.pop('text', None)
    result.pop('detail', None)
    result.update(provider=request['provider'], model=request['model'], ok=ok,
                  **({'effort': request['effort']} if request.get('effort') else {}),
                  status=('incomplete' if result.get('status') == 'incomplete' else 'completed') if ok else 'failed',
                  reply=clean_error(message, 200) if ok and message else '',
                  error=clean_error(message) if not ok else '')
    if not ok:
        result.setdefault('error_type', 'CLIProbe')
    if type(result.get('latency_ms')) not in (int, float) or result['latency_ms'] < 0:
        result['latency_ms'] = elapsed_ms
    return result


def probe(request, chat=None):
    request = checked(request)
    if chat is None:
        import providers
        providers.configure(request['data_dir'])
        try:
            item = providers.get_provider(request['provider'])
        except ValueError:
            item = None
        if providers.is_cli(item):
            started = time.monotonic()
            effort = request.get('effort', '')
            if effort and item.get('protocol') == 'cli_agy':
                raise ValueError('agy 的推理强度由模型变体决定，请直接测试对应变体。')
            if item.get('protocol') != 'cli_agy':
                # Keys of these sources are only ever used by the real CLI.
                import cli_registry
                adapter = cli_registry.module(item)
                result = (adapter.probe(item, request['model'], request['data_dir'], effort=effort) if effort
                          else adapter.probe(item, request['model'], request['data_dir']))
            else:
                # Shell-mode source: list models through the CLI; never send a conversation.
                import cli_agy
                result = cli_agy.probe(request['model'])
            return _cli_result(request, result, int((time.monotonic() - started) * 1000))
    if chat is None:
        import transport
        transport.configure(request['data_dir'])
        chat = transport.chat
    started = time.monotonic()
    extra = {'effort': request['effort']} if request.get('effort') else {}
    result = chat(request['provider'], request['model'], [{'role': 'user', 'content': PROMPT}], '',
                  max_tokens=MAX_TOKENS, retry_count=0, **extra)
    latency = int((time.monotonic() - started) * 1000)
    text = result.get('text') if isinstance(result.get('text'), str) else ''
    return {'ok': True, 'provider': request['provider'], 'model': request['model'], **extra,
            'returned_model': str(result.get('returned_model') or '')[:256],
            'status': 'incomplete' if result.get('status') == 'incomplete' else 'completed',
            'stop_reason': str(result.get('stop_reason') or '')[:64],
            'reply': ' '.join(text.split())[:200], 'latency_ms': latency,
            'usage': result.get('usage') if isinstance(result.get('usage'), dict) else {}}


def main():
    try:
        raw = sys.stdin.buffer.read(64 * 1024 + 1)
        if len(raw) > 64 * 1024: raise ValueError('输入过长。')
        print(json.dumps(probe(json.loads(raw.decode('utf-8'))), ensure_ascii=False))
        return 0
    except Exception as exc:
        print(json.dumps({'ok': False, 'error': clean_error(exc), 'error_type': type(exc).__name__}, ensure_ascii=False))
        return 1


def timeout_for(provider_item):
    seconds = provider_item.get('timeout_seconds') if isinstance(provider_item, dict) else None
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or seconds <= 0:
        return DEFAULT_TIMEOUT
    return int(min(MAX_TIMEOUT, seconds + 15))


def _stop_probe_tree(process):
    """Stop only this probe and its CLI/tool descendants, before reaping its PID."""
    if os.name == 'nt':
        try:
            subprocess.run(['taskkill.exe', '/PID', str(process.pid), '/T', '/F'], timeout=10,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        except (OSError, subprocess.TimeoutExpired):
            pass
    else:
        # The probe owns a fresh session; its CLI children inherit this group.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    if process.poll() is None:
        process.kill()


def run_probe(data_dir, provider, model, *, timeout=DEFAULT_TIMEOUT, script=None, effort=''):
    """Host side: run one probe in a child process and always return a dict."""
    env = os.environ.copy(); env['PYTHONIOENCODING'] = 'utf-8'; env['PYTHONUTF8'] = '1'
    started = time.monotonic()
    process = subprocess.Popen([sys.executable, '-B', str(script or Path(__file__))], cwd=str(ROOT),
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               text=True, encoding='utf-8', env=env,
                               start_new_session=os.name != 'nt',
                               creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    try:
        payload = {'data_dir': str(data_dir), 'provider': provider, 'model': model}
        if effort:
            payload['effort'] = effort
        stdout, _ = process.communicate(json.dumps(payload, ensure_ascii=False), timeout=timeout)
    except subprocess.TimeoutExpired:
        _stop_probe_tree(process)
        try: process.communicate(timeout=5)
        except subprocess.TimeoutExpired: pass
        return {'ok': False, 'provider': provider, 'model': model, 'error_type': 'Timeout',
                'error': f'{timeout} 秒内上游没有返回。', 'latency_ms': int((time.monotonic() - started) * 1000)}
    try:
        result = json.loads(stdout.strip().splitlines()[-1]) if stdout.strip() else None
    except ValueError:
        result = None
    if not isinstance(result, dict):
        return {'ok': False, 'provider': provider, 'model': model, 'error_type': 'ProbeOutput',
                'error': '测试进程没有返回可解析的结果。'}
    result.setdefault('provider', provider); result.setdefault('model', model)
    result.setdefault('latency_ms', int((time.monotonic() - started) * 1000))
    return result


if __name__ == '__main__':
    raise SystemExit(main())
