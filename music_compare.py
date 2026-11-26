"""Plot two render passes at the same time, frequency and level scales."""
from pathlib import Path
import shutil
import subprocess
import wave


def _duration(path):
    try:
        with wave.open(str(path), 'rb') as wav:
            if wav.getnchannels() not in (1, 2) or not wav.getframerate() or not wav.getnframes():
                raise ValueError('请选择有内容的单声道或立体声 PCM WAV。')
            # The header can outlive a cancelled render. FFmpeg may otherwise pad
            # a truncated last block with silence and return a successful image.
            wav.setpos(wav.getnframes() - 1)
            if len(wav.readframes(1)) != wav.getnchannels() * wav.getsampwidth():
                raise ValueError('WAV 数据不完整，最后一个采样帧缺失。')
            return wav.getnframes() / wav.getframerate()
    except (EOFError, wave.Error) as exc:
        raise ValueError('所选文件不能作为 PCM WAV 读取。') from exc


def compare(first, second, output):
    paths = [Path(first), Path(second)]
    output = Path(output)
    if output.suffix.lower() != '.png' or output.exists() or output.is_symlink():
        raise ValueError('out 需要是一个全新的 .png 文件。')
    if not output.parent.is_dir():
        raise ValueError('输出文件的上级目录不存在。')
    durations = [_duration(wav) for wav in paths]
    ffmpeg = shutil.which('ffmpeg')
    if not ffmpeg:
        raise ValueError('WAV 频谱对照需要可从 PATH 启动的 FFmpeg。')
    seconds = max(durations)
    cmd = [ffmpeg, '-nostdin', '-hide_banner', '-v', 'error']
    filters = []
    for index, path in enumerate(paths):
        cmd.extend(['-f', 'wav', '-protocol_whitelist', 'file,pipe', '-i', str(path.absolute())])
        # A common sampling rate and silent padding give both panels the same axes.
        filters.append(f'[{index}:a]aresample=24000,apad=whole_dur={seconds:.9f},'
                       f'atrim=duration={seconds:.9f},showspectrumpic=s=896x240:legend=1:'
                       f'fscale=log:scale=log:drange=80:limit=0:color=viridis[panel{index}]')
    filters.append('[panel0][panel1]vstack=inputs=2[out]')
    cmd.extend(['-filter_complex', ';'.join(filters), '-map', '[out]', '-frames:v', '1',
                '-c:v', 'png', '-f', 'image2pipe', 'pipe:1'])
    try:
        result = subprocess.run(cmd, capture_output=True, timeout=180,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except subprocess.TimeoutExpired as exc:
        raise ValueError('频谱对照超过 180 秒，先渲染要比较的小节。') from exc
    if result.returncode or not result.stdout.startswith(b'\x89PNG\r\n\x1a\n'):
        raise ValueError('FFmpeg 无法生成频谱对照图。' + result.stderr[-450:].decode('utf-8', 'replace'))
    with output.open('xb') as handle:
        try:
            handle.write(result.stdout)
        except OSError:
            handle.close()
            output.unlink()
            raise
    return {'png': str(output.absolute()), 'top': str(paths[0].absolute()), 'bottom': str(paths[1].absolute()),
            'source_seconds': durations, 'display_seconds': seconds, 'frequency_limit_hz': 12000,
            'display_range_db': 80, 'alignment': '各文件从零秒对齐，短版末尾补静音，仅影响图示。'}
