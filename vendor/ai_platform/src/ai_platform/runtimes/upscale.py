"""NCNN and isolated Spandrel worker adapters; no model registry or app state."""
from __future__ import annotations

import codecs
import json
import re

from . import process


def run_ncnn(command, *, cwd, cancel_event, on_progress=None, start=0, span=100,
             timeout=1800, popen=None, clock=None, creationflags=None):
    tail = ''
    decoder = codecs.getincrementaldecoder('utf-8')('replace')

    def output(chunk):
        nonlocal tail
        tail = (tail + decoder.decode(chunk))[-6000:]
        matches = list(re.finditer(r'(\d+(?:\.\d+)?)%', tail))
        if matches and on_progress is not None:
            percent = min(100, float(matches[-1].group(1)))
            on_progress(float(start + span * percent / 100), '模型正在推理')

    try:
        code = process.run(command, cwd=cwd, cancel_event=cancel_event, timeout=timeout,
                           merge_stderr=True, on_stdout=output, popen=popen, clock=clock,
                           creationflags=creationflags)
    except process.ProcessTimeout:
        raise RuntimeError('推理超过 30 分钟，已停止本任务') from None
    tail = (tail + decoder.decode(b'', final=True))[-6000:]
    if code != 0:
        raise RuntimeError(f'引擎退出码 {code}：{tail[-2400:]}')
    return tail


def spandrel_command(python, worker, model, input_path, output_path, *, scale,
                     tile=256, device='auto'):
    return [str(python), str(worker), '--model', str(model), '--input', str(input_path),
            '--output', str(output_path), '--scale', str(scale), '--tile', str(tile), '--device', device]


def inspect_spandrel(python, worker, model, *, env, popen=None, timeout=120,
                     clock=None, creationflags=None):
    """Inspect in the existing worker with bounded output and pipe cleanup."""
    stdout, errors, captured = '', '', 0
    decoder = codecs.getincrementaldecoder('utf-8')('replace')
    error_decoder = codecs.getincrementaldecoder('utf-8')('replace')

    def output(chunk):
        nonlocal stdout, captured
        captured += len(chunk)
        if captured > 1024 * 1024:
            raise RuntimeError('模型检查输出过大')
        stdout += decoder.decode(chunk)

    def error(chunk):
        nonlocal errors
        errors = (errors + error_decoder.decode(chunk))[-1500:]

    try:
        code = process.run([str(python), str(worker), '--inspect', str(model)], env=env,
                           on_stdout=output, on_stderr=error, timeout=timeout,
                           popen=popen, clock=clock, creationflags=creationflags)
    except process.ProcessTimeout:
        raise RuntimeError('模型识别超时') from None
    stdout += decoder.decode(b'', final=True)
    errors = (errors + error_decoder.decode(b'', final=True))[-1500:]
    if code:
        raise RuntimeError('模型无法识别：' + errors)
    return json.loads(stdout.strip().splitlines()[-1])


def run_spandrel(command, *, env, cancel_event, on_progress, timeout=3600,
                 popen=None, clock=None, creationflags=None):
    pending, errors = '', ''
    metadata = None
    decoder = codecs.getincrementaldecoder('utf-8')('replace')
    error_decoder = codecs.getincrementaldecoder('utf-8')('replace')

    def consume(line):
        nonlocal metadata
        try:
            message = json.loads(line)
        except (ValueError, TypeError):
            return
        if not isinstance(message, dict):
            return
        if 'progress' in message and on_progress is not None:
            on_progress(message['progress'], message.get('message', '模型推理'))
        if 'result' in message:
            if not isinstance(message['result'], dict):
                raise RuntimeError('PyTorch 推理返回了无效结果')
            metadata = message['result']

    def stdout(chunk):
        nonlocal pending
        pending += decoder.decode(chunk)
        *lines, pending = pending.split('\n')
        for line in lines:
            consume(line)
        # A worker protocol line is bounded; a malformed infinite line must not
        # occupy unbounded memory or hide a later trustworthy terminal result.
        if len(pending) > 1024 * 1024:
            raise RuntimeError('PyTorch 推理输出行过长')

    def stderr(chunk):
        nonlocal errors
        errors = (errors + error_decoder.decode(chunk))[-6000:]

    try:
        code = process.run(command, env=env, cancel_event=cancel_event, timeout=timeout,
                           on_stdout=stdout, on_stderr=stderr, popen=popen, clock=clock,
                           creationflags=creationflags)
    except process.ProcessTimeout:
        raise RuntimeError('任务超时（1小时）') from None
    pending += decoder.decode(b'', final=True)
    errors = (errors + error_decoder.decode(b'', final=True))[-6000:]
    if code != 0:
        raise RuntimeError('PyTorch 推理失败：' + errors[-2000:])
    if pending.strip():
        consume(pending)
    if metadata is None:
        raise RuntimeError('PyTorch 推理未返回结果')
    return metadata
