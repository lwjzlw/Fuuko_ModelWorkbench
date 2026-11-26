"""WhisperX command and isolated process adapter; credentials stay host-owned."""
from __future__ import annotations

import codecs
import os
from pathlib import Path
import re
import subprocess

from . import process


def command(python, wav, out_dir, *, language='auto', diarize=True, token=''):
    args = [str(python), '-W', 'ignore', '-m', 'whisperx', str(wav),
            '--model', 'large-v3', '--device', 'cuda', '--compute_type', 'float16',
            '--output_dir', str(out_dir)]
    if diarize:
        args += ['--diarize', '--hf_token', token]
    if language != 'auto':
        args += ['--language', language]
    return args


def redact_command(command):
    """Capture the selected credential once, including command and worker output."""
    secrets = [command[i + 1] for i, part in enumerate(command[:-1]) if part == '--hf_token' and command[i + 1]]

    def redact(text):
        for secret in secrets:
            text = text.replace(secret, '<HF_TOKEN>')
        return text
    return redact


def run(command, *, out_dir, ffmpeg_dir, log=None, timeout=8 * 3600, redact=None,
        env=None, popen=None, clock=None, creationflags=None):
    """Run one transcription, enforcing timeout even when the child is silent."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    redact = redact_command(command) if redact is None else redact
    if log:
        log('$ ' + redact(subprocess.list2cmdline(command)))
    environment = dict(os.environ if env is None else env)
    environment['PATH'] = str(ffmpeg_dir) + os.pathsep + environment.get('PATH', '')
    progress = re.compile(r'\d+%\||it/s|s/it')
    pending, tail = '', ''
    decoder = codecs.getincrementaldecoder('utf-8')('replace')

    def line(text):
        nonlocal tail
        text = redact(text.strip())
        if text:
            tail = (tail + '\n' + text)[-2000:]
            if log and not progress.search(text):
                log(text[-500:])

    def output(chunk):
        nonlocal pending
        pending += decoder.decode(chunk)
        *lines, pending = re.split(r'[\r\n]+', pending)
        for text in lines:
            line(text)
        if len(pending) > 1024 * 1024:
            raise RuntimeError('WhisperX 输出行过长')

    try:
        code = process.run(command, env=environment, timeout=timeout, merge_stderr=True,
                           on_stdout=output, popen=popen, clock=clock, creationflags=creationflags)
    except process.ProcessTimeout:
        raise RuntimeError('转写超时（8 小时）') from None
    pending += decoder.decode(b'', final=True)
    if pending:
        line(pending)
    if code != 0:
        raise RuntimeError(f'WhisperX 失败（退出码 {code}），最后输出：{tail[-300:]}')
    return sorted(p for p in out_dir.iterdir() if p.is_file())
