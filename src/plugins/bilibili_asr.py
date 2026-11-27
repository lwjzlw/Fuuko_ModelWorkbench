"""Optional, bounded local ASR using the existing AudioWorkbench environment."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile
import urllib.parse
import wave

import local_settings
from ai_platform_bridge import load_platform
load_platform()
from ai_platform.control.resources import OperationLock, ResourceBusy, resource_lease

MODEL = 'Systran/faster-whisper-large-v3'
WORKER = Path(__file__).resolve().parents[2] / 'scripts' / 'bilibili_asr_worker.py'
MAX_RESULT = 55000
TIMEOUT = 180


def _error(code, message):
    from native_tools import ToolError
    return ToolError(code, message)


def _data_roots(native):
    services = local_settings.tool_services_dir(native.data)
    return list(dict.fromkeys((services.parent.parent, Path(native.data).parent)))


def find_python(native):
    configured = local_settings.load().get('bilibili_asr_python')
    if isinstance(configured, str) and configured.strip():
        return Path(configured.strip())
    for root in _data_roots(native):
        for relative in ('whisperx/venv-wx/Scripts/python.exe', 'whisperx/venv-wx/bin/python'):
            candidate = root / 'AudioWorkbench' / relative
            if candidate.is_file():
                return candidate
    return None


def _gpu_lock(native):
    # Same filename and resource root as AudioWorkbench.audio_core. Respect its
    # shared override; otherwise derive the relocatable shared application root.
    root = os.environ.get('AI_PLATFORM_RESOURCE_DIR')
    folder = Path(root) if root else local_settings.tool_services_dir(native.data).parent / 'locks'
    return OperationLock(folder / 'gpu-operation.lock')


def _number(args, name, default, low, high):
    value = args.get(name, default)
    if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
        raise _error('arguments', name + ' 超出允许范围。')
    return float(value)


def _worker_env():
    env = dict(os.environ)
    # The worker never needs cloud credentials. In particular do not let HF
    # discover or use an inherited token while resolving its offline model.
    for key in list(env):
        if key.upper() in {'HF_TOKEN', 'HUGGING_FACE_HUB_TOKEN', 'HUGGINGFACE_TOKEN'}:
            del env[key]
    env.update(HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1', HF_HUB_DISABLE_IMPLICIT_TOKEN='1',
               HF_HUB_DISABLE_TELEMETRY='1', PYTHONUTF8='1', PYTHONIOENCODING='utf-8')
    return env


def _run(command, *, timeout, env=None):
    try:
        completed = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=timeout, env=env,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), check=False)
    except subprocess.TimeoutExpired:
        raise _error('bilibili_asr_timeout', '本地转写超过时限；已结束本次子进程，音频仍保留，可缩短duration后重试。') from None
    except OSError:
        raise _error('bilibili_asr_process', '本地音频处理程序无法启动；请检查解释器和FFmpeg配置。') from None
    return completed.returncode


def _read_result(path):
    try:
        with Path(path).open('rb') as handle:
            raw = handle.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise ValueError()
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise ValueError()
    except (OSError, ValueError, UnicodeError):
        raise _error('bilibili_asr_result', '本地转写未生成有效结果；已保留下载音频。') from None
    if result.get('ok') is not True:
        code = result.get('error')
        messages = {
            'model_unavailable': '本机没有完整large-v3离线模型缓存；未下载模型。',
            'dependency_unavailable': '配置的Python缺少可用的faster-whisper/CTranslate2；未安装依赖。',
            'transcription_failed': '本地模型转写失败；请检查GPU/运行库，下载音频仍保留。',
        }
        raise _error('bilibili_asr_unavailable', messages.get(code, '本地转写未完成；下载音频仍保留。'))
    return result


def _wav_duration(path, requested):
    """Verify the decoded bytes before claiming a time range was listened to."""
    try:
        with wave.open(str(path), 'rb') as audio:
            if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate(), audio.getcomptype()) != (1, 2, 16000, 'NONE'):
                raise ValueError()
            frames = audio.getnframes()
            actual = frames / 16000
            if not 0 < actual <= 301 or len(audio.readframes(frames)) != frames * 2:
                raise ValueError()
            if abs(actual-requested) > 0.5:
                raise ValueError()
    except (OSError, EOFError, ValueError, wave.Error):
        raise _error('bilibili_asr_audio', '裁剪音频的PCM格式或实际时长不符；未转写或声称已覆盖请求范围，原音频仍保留。') from None
    return actual


def _format_result(raw, media, start, end, total, *, end_of_part=False):
    rows = raw.get('segments')
    if not isinstance(rows, list):
        raise _error('bilibili_asr_result', '本地转写段落结构无效。')
    source = str(media.get('source_url') or '')
    parsed = urllib.parse.urlsplit(source)
    if parsed.scheme != 'https' or parsed.hostname not in ('www.bilibili.com', 'bilibili.com'):
        raise _error('bilibili_asr_result', '媒体来源链接无效。')
    segments = []
    for row in rows:
        if not isinstance(row, dict):
            raise _error('bilibili_asr_result', '本地转写段落无效。')
        a, b, text = row.get('start'), row.get('end'), row.get('text')
        if (type(a) not in (int,float) or type(b) not in (int,float)
                or not math.isfinite(a) or not math.isfinite(b)
                or not 0 <= a <= min(b, end-start) or b > end-start+1
                or not isinstance(text, str)):
            raise _error('bilibili_asr_result', '本地转写时间戳或正文无效。')
        query = urllib.parse.parse_qsl(parsed.query)
        query = [(k, v) for k, v in query if k != 't'] + [('t', str(int(start+a)))]
        timestamp_url = urllib.parse.urlunsplit(parsed._replace(query=urllib.parse.urlencode(query), fragment=''))
        segments.append({'start': round(start+a,3), 'end': round(min(end,start+b),3),
                         'text': text, 'timestamp_url': timestamp_url})
    end_of_part = end_of_part or end >= total
    result = {'status': 'ok' if segments else 'no_speech_detected', 'source_kind': 'local_asr',
              'model': MODEL, 'language': raw.get('language'), 'device': raw.get('device'),
              'bvid': media.get('bvid'), 'cid': media.get('cid'), 'part': media.get('part'),
              'source_url': source, 'audio_path': str(media['path']), 'segments': segments,
              'coverage': {'start': start, 'end': end, 'part_duration': total,
                           'whole_part': start == 0 and end_of_part, 'end_of_part': end_of_part},
              'next_start': None if end_of_part else end,
              'note': '仅本次时间范围的本地语音识别，未经人工校对；不是平台字幕或画面证据。分段边缘可能截断词句，必要时重读相邻时间。'}
    if end_of_part and end < total:
        result['note'] += '已到所选分P末尾，coverage.end按实际解码音频计；part_duration为媒体元数据时长。'
    if len(json.dumps(result, ensure_ascii=False, allow_nan=False)) > MAX_RESULT:
        raise _error('bilibili_asr_size', '本次转写正文超过输出上限；请减小duration重试，未静默丢弃段落。')
    return result


def transcribe(native, args):
    start = _number(args, 'start', 0, 0, 864000)
    duration = _number(args, 'duration', 120, 1, 300)
    language = args.get('language', 'zh')
    if not isinstance(language, str) or not re.fullmatch(r'auto|[a-z]{2,3}', language):
        raise _error('arguments', 'language须为auto或语言代码（如zh、en）。')
    python = find_python(native)
    if python is None or not python.is_file() or not WORKER.is_file():
        raise _error('bilibili_asr_unavailable', '没有可用的本地ASR解释器；可在local_settings设置bilibili_asr_python，未自动安装。')
    from plugin_vision import find_ffmpeg
    ffmpeg = find_ffmpeg('ffmpeg')
    if not ffmpeg:
        raise _error('bilibili_asr_unavailable', '本地ASR需要FFmpeg裁剪音频；当前未找到。')
    try:
        with resource_lease(_gpu_lock(native), timeout=0):
            import bilibili_media
            request = {'video': args['video'], 'kind': 'audio'}
            if 'part' in args:
                request['part'] = args['part']
            media = bilibili_media.fetch(native, request)
            total = media.get('duration')
            if type(total) not in (int,float) or not math.isfinite(total) or total <= 0:
                raise _error('bilibili_asr_media', '音频缺少可信分P时长，未开始转写。')
            if start >= total:
                raise _error('arguments', 'start必须小于所选分P时长。')
            audio = Path(media['path'])
            if not audio.is_file():
                raise _error('bilibili_asr_media', '下载的音频文件不可用。')
            end = min(float(total), start+duration)
            end_of_part = end >= total
            # Only these newly created process files are disposable. The media
            # fetch cache and its provenance are never removed by this bridge.
            with tempfile.TemporaryDirectory(prefix='mw-bilibili-asr-') as work:
                wav, output = Path(work)/'clip.wav', Path(work)/'result.json'
                command = [str(ffmpeg), '-nostdin', '-hide_banner', '-loglevel', 'error',
                    '-ss', str(start), '-protocol_whitelist', 'file,pipe', '-i', str(audio), '-t', str(end-start),
                    '-vn', '-ac', '1', '-ar', '16000', '-c:a', 'pcm_s16le', '-y', str(wav)]
                if _run(command, timeout=45) or not wav.is_file():
                    raise _error('bilibili_asr_audio', '本地音频裁剪失败；原下载音频仍保留。')
                actual = _wav_duration(wav, end-start)
                end = min(end, start+actual)
                command = [str(python), str(WORKER), '--audio', str(wav), '--output', str(output),
                           '--language', language]
                _run(command, timeout=TIMEOUT, env=_worker_env())
                return _format_result(_read_result(output), media, start, end, float(total), end_of_part=end_of_part)
    except ResourceBusy:
        raise _error('bilibili_asr_busy', '共享GPU正被其他本地任务使用；未打断任务，请稍后再试。') from None
