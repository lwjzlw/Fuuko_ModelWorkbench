"""Isolated faster-whisper worker. Offline cached model only; no token loading."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sysconfig
import wave

_DLL_HANDLES = []


def _prepare_cuda_dlls():
    """Use CUDA DLLs already bundled inside this worker's Python environment."""
    if os.name != 'nt':
        return
    packages = Path(sysconfig.get_path('purelib'))
    candidates = [packages/'torch'/'lib', packages/'nvidia'/'cublas'/'bin',
                  packages/'nvidia'/'cudnn'/'bin', packages/'nvidia'/'cuda_runtime'/'bin']
    existing = [folder for folder in candidates if folder.is_dir()]
    if existing:
        os.environ['PATH'] = os.pathsep.join(map(str, existing)) + os.pathsep + os.environ.get('PATH', '')
    for folder in existing:
        # Retain handles: closing/GC removes the DLL directory before lazy
        # cuBLAS/cuDNN loading during the first inference call.
        _DLL_HANDLES.append(os.add_dll_directory(str(folder)))


def _pcm_audio(path):
    # Input is our FFmpeg-produced WAV, not arbitrary media. Passing the PCM
    # ndarray also avoids a second PyAV decode (older PyAV builds cannot accept
    # the metadata_errors option used by faster-whisper 1.2.x).
    import numpy as np
    with wave.open(str(path), 'rb') as audio:
        if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate(), audio.getcomptype()) != (1, 2, 16000, 'NONE'):
            raise ValueError('invalid PCM')
        frames = audio.getnframes()
        if not 0 < frames <= 301 * 16000:
            raise ValueError('invalid PCM duration')
        data = audio.readframes(frames)
        if len(data) != frames * 2:
            raise ValueError('truncated PCM')
    return np.frombuffer(data, dtype='<i2').astype(np.float32) / 32768.0


def model_path():
    cache = os.environ.get('HF_HUB_CACHE') or os.environ.get('HUGGINGFACE_HUB_CACHE')
    hub = Path(cache) if cache else Path(os.environ.get('HF_HOME') or Path.home()/'.cache'/'huggingface')/'hub'
    root = hub/'models--Systran--faster-whisper-large-v3'
    snapshots = root/'snapshots'
    candidates = []
    try:
        revision = (root/'refs'/'main').read_text(encoding='utf-8').strip()
        if len(revision) == 40 and all(c in '0123456789abcdef' for c in revision):
            candidates.append(snapshots/revision)
    except OSError:
        pass
    if snapshots.is_dir():
        candidates.extend(sorted(snapshots.iterdir(), reverse=True))
    required = ('model.bin', 'config.json', 'tokenizer.json', 'preprocessor_config.json')
    for candidate in candidates:
        if candidate.is_dir() and all((candidate/name).is_file() for name in required):
            return candidate
    return None


def execute(audio, language):
    os.environ.update(HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1',
                      HF_HUB_DISABLE_IMPLICIT_TOKEN='1', HF_HUB_DISABLE_TELEMETRY='1')
    cached = model_path()
    if cached is None:
        return {'ok': False, 'error': 'model_unavailable'}
    try:
        _prepare_cuda_dlls()
        import ctranslate2
        from faster_whisper import WhisperModel
    except Exception:
        return {'ok': False, 'error': 'dependency_unavailable'}
    try:
        device = 'cuda' if ctranslate2.get_cuda_device_count() else 'cpu'
        model = WhisperModel(str(cached), device=device,
            compute_type='float16' if device == 'cuda' else 'int8', local_files_only=True)
        iterator, info = model.transcribe(_pcm_audio(audio), language=None if language == 'auto' else language,
            beam_size=5, vad_filter=True, condition_on_previous_text=False)
        segments = [{'start': float(s.start), 'end': float(s.end), 'text': s.text} for s in iterator]
        return {'ok': True, 'segments': segments, 'language': info.language, 'device': device}
    except Exception:
        return {'ok': False, 'error': 'transcription_failed'}


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('--audio', required=True)
    parser.add_argument('--output', required=True)
    parser.add_argument('--language', default='zh')
    args = parser.parse_args(argv)
    result = execute(Path(args.audio), args.language)
    output = Path(args.output)
    output.write_text(json.dumps(result, ensure_ascii=False, allow_nan=False), encoding='utf-8')
    return 0 if result['ok'] else 2


if __name__ == '__main__':
    raise SystemExit(main())
