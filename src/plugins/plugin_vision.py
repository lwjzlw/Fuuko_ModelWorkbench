"""视觉工具包（toolbox pack ``vision``）：让支持图片输入的模型“看”网页以外的东西。

- view_image：看本地图片（PNG/JPEG 直接附；WebP/GIF/BMP/TIFF/AVIF 等经 ffmpeg 转 PNG），大图按长边缩放。
- video_frames：视频按时间均匀或指定时刻抽帧，拼成一张带时间标签的联系表。
- audio_view：音频（或视频音轨）的波形图和频谱图，配合音乐节拍/混音检查。
- media_info：ffprobe 摘要（时长、分辨率、帧率、编码、声道），不附图。
- screen_capture：截取整个桌面或指定标题的窗口（仅完全访问模式），用于检查本地应用界面。

图片统一转成各家接口都接受的 PNG/JPEG，随本批工具结果附给模型。ffmpeg 不在 PATH 时
（winget 安装后需重开工作台才进 PATH）会直接查找 winget 的安装目录。
"""
from __future__ import annotations

import base64
import glob
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_IMAGES_PER_STEP = 4
TIMEOUT_SECONDS = 120
PASSTHROUGH = {b'\x89PNG\r\n\x1a\n': 'image/png', b'\xff\xd8\xff': 'image/jpeg'}
LABEL_FONT = r'C:\Windows\Fonts\arial.ttf'

_PATH = {'type': 'string', 'description': '文件路径（项目内相对或绝对）'}
_SAVE = {'type': 'string', 'description': '可选：把生成的图另存为该 .png 路径（仅完全访问模式）'}
SPECS = {'vision': [
    {'name': 'view_image',
     'description': ('查看本地图片：PNG/JPEG 原样附上，其他格式（WebP/GIF/BMP/TIFF/AVIF/ICO 等）转 PNG；'
                     '长边超过 max_side 时等比缩小。图片随本批工具结果附给你。SVG/HTML 请用 page_screenshot。'),
     'parameters': {'type': 'object', 'properties': {
         'path': _PATH,
         'max_side': {'type': 'integer', 'description': '长边上限像素，默认 1568，范围 256–4096'},
         'save_to': _SAVE}, 'required': ['path'], 'additionalProperties': False}},
    {'name': 'video_frames',
     'description': ('视频抽帧拼成一张联系表（每格左下角标时间）：默认在 start–end 区间均匀取 count 帧；'
                     '或用 timestamps 指定时刻。用于检查剪辑、转场、字幕、动画节奏。同时返回时长/分辨率等信息。'),
     'parameters': {'type': 'object', 'properties': {
         'path': _PATH,
         'count': {'type': 'integer', 'description': '均匀抽取的帧数，默认 9，范围 1–16'},
         'start': {'type': 'number', 'description': '区间起点秒，默认 0'},
         'end': {'type': 'number', 'description': '区间终点秒，默认视频结尾'},
         'timestamps': {'type': 'array', 'items': {'type': 'number'}, 'description': '指定时刻（秒），最多 16 个；给出时忽略 count/start/end'},
         'columns': {'type': 'integer', 'description': '每行格数，默认自动（约成方形）'},
         'tile_width': {'type': 'integer', 'description': '每格宽度像素，默认 480，范围 160–1280'},
         'save_to': _SAVE}, 'required': ['path'], 'additionalProperties': False}},
    {'name': 'audio_view',
     'description': ('音频或视频音轨的波形图 + 频谱图（可只要一种），用于检查响度起伏、静音段、削波、节拍位置和频段分布。'),
     'parameters': {'type': 'object', 'properties': {
         'path': _PATH,
         'mode': {'type': 'string', 'enum': ['both', 'waveform', 'spectrum'], 'description': '默认 both'},
         'start': {'type': 'number', 'description': '起点秒，默认 0'},
         'duration': {'type': 'number', 'description': '时长秒，默认到结尾'},
         'width': {'type': 'integer', 'description': '图宽像素，默认 1200，范围 400–2400'},
         'save_to': _SAVE}, 'required': ['path'], 'additionalProperties': False}},
    {'name': 'media_info',
     'description': '用 ffprobe 读取音视频/图片的时长、容器、各流编码、分辨率、帧率、采样率和声道；不附图。',
     'parameters': {'type': 'object', 'properties': {'path': _PATH}, 'required': ['path'], 'additionalProperties': False}},
    {'name': 'screen_capture',
     'description': ('截取整个桌面（含所有显示器）或标题完全匹配的窗口，按长边缩放后附给你；用于检查本地应用界面。'
                     '仅完全访问模式。截图可能包含屏幕上的个人信息，只在任务需要时使用。'),
     'parameters': {'type': 'object', 'properties': {
         'window_title': {'type': 'string', 'description': '可选：窗口标题（完全匹配）；省略则截整个桌面'},
         'max_side': {'type': 'integer', 'description': '长边上限像素，默认 1920，范围 256–4096'},
         'save_to': _SAVE}, 'additionalProperties': False}},
]}


def find_ffmpeg(name='ffmpeg'):
    found = shutil.which(name)
    if found:
        return found
    # A fresh winget install only reaches PATH of processes started later.
    local = os.environ.get('LOCALAPPDATA', '')
    patterns = [os.path.join(local, 'Microsoft', 'WinGet', 'Packages', 'Gyan.FFmpeg*', '*', 'bin', name + '.exe'),
                os.path.join(local, 'Microsoft', 'WinGet', 'Links', name + '.exe')] if local else []
    patterns += [os.path.join('D:\\', 'Tools', 'ffmpeg', 'bin', name + '.exe'),
                 os.path.join('C:\\', 'ffmpeg', 'bin', name + '.exe')]
    for pattern in patterns:
        hits = sorted(glob.glob(pattern))
        if hits:
            return hits[-1]
    return None


def available(native):
    from plugin_preview import image_capable
    return hasattr(native, 'queue_image') and image_capable(getattr(native, 'model', ''))


def call(native, name, arguments):
    from native_tools import ToolError
    handler = {'view_image': view_image, 'video_frames': video_frames, 'audio_view': audio_view,
               'media_info': media_info, 'screen_capture': screen_capture}.get(name)
    if handler is None:
        raise ToolError('plugin_tool', '未知视觉工具。')
    try:
        return handler(native, arguments)
    except ValueError as error:
        raise ToolError('validation', str(error)) from None


# ---------- helpers ----------

def _int(arguments, key, default, low, high):
    value = arguments.get(key, default)
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f'{key} 须是 {low}–{high} 之间的整数。')
    return value


def _seconds(value, key):
    if value is None:
        return None
    if type(value) not in (int, float) or value != value or not 0 <= value <= 86400 * 2:
        raise ValueError(f'{key} 须是 0 以上的秒数。')
    return float(value)


def _source(native, arguments):
    value = arguments.get('path')
    if not isinstance(value, str) or not value.strip():
        raise ValueError('path 不能为空。')
    path = native.path(value.strip())
    if not path.is_file():
        raise ValueError('找不到文件：' + str(path))
    return path


def _save_target(native, arguments):
    save_to = arguments.get('save_to')
    if save_to is None:
        return None
    if not isinstance(save_to, str) or not save_to.lower().endswith('.png'):
        raise ValueError('save_to 须是 .png 文件路径。')
    return native.path(save_to, write=True)


def _room(native):
    if len(getattr(native, '_pending_images', [])) >= MAX_IMAGES_PER_STEP:
        raise ValueError(f'每步最多附 {MAX_IMAGES_PER_STEP} 张图；先看完这批再继续。')


def _tool(name='ffmpeg'):
    found = find_ffmpeg(name)
    if not found:
        raise ValueError(f'本机没有找到 {name}。可用 winget install Gyan.FFmpeg 安装（用户级，不需要管理员）。')
    return found


def _run(command, what):
    try:
        done = subprocess.run(command, capture_output=True, timeout=TIMEOUT_SECONDS,
                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except subprocess.TimeoutExpired:
        raise ValueError(f'{what}超过 {TIMEOUT_SECONDS} 秒未完成。') from None
    return done


def _err(done):
    lines = [line for line in done.stderr.decode('utf-8', 'replace').splitlines()
             if line.strip() and 'Fontconfig' not in line]
    return ('：' + ' / '.join(lines[-3:])[-400:]) if lines else ''


def _render(inputs, graph, what, *, extra=()):
    """Run ffmpeg once into a PNG (JPEG if the PNG is too large); return (bytes, mime)."""
    ffmpeg = _tool()
    scratch = Path(tempfile.mkdtemp(prefix='mwb-vision-'))
    # All public vision inputs are local files. Do not let a downloaded
    # container/playlist trigger an implicit network fetch inside FFmpeg.
    local_inputs = []
    for argument in inputs:
        if argument == '-i':
            local_inputs.extend(['-protocol_whitelist', 'file,pipe'])
        local_inputs.append(argument)
    try:
        for suffix, codec, mime in (('png', [], 'image/png'), ('jpg', ['-q:v', '3'], 'image/jpeg')):
            output = scratch / ('out.' + suffix)
            command = [ffmpeg, '-hide_banner', '-nostdin', '-v', 'error', '-y', *local_inputs]
            if graph:
                command += ['-filter_complex', graph] if ';' in graph or graph.startswith('[') else ['-vf', graph]
            command += [*extra, '-frames:v', '1', *codec, str(output)]
            done = _run(command, what)
            if not output.is_file() or output.stat().st_size == 0:
                raise ValueError(what + '失败' + _err(done))
            raw = output.read_bytes()
            if len(raw) <= MAX_IMAGE_BYTES:
                return raw, mime
        raise ValueError(what + '结果超过 5 MiB；请调小尺寸。')
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _deliver(native, raw, mime, label, save_to, extra):
    saved = None
    if save_to is not None:
        if mime != 'image/png':
            raise ValueError('图片过大只能以 JPEG 附上，无法按 .png 另存；请调小尺寸后再存。')
        save_to.parent.mkdir(parents=True, exist_ok=True)
        save_to.write_bytes(raw)
        saved = str(save_to)
    native.queue_image(mime, base64.b64encode(raw).decode('ascii'), label[:200])
    return {**extra, 'mime': mime, 'bytes': len(raw), 'sha256': hashlib.sha256(raw).hexdigest(),
            'saved': saved, 'note': '图片已附在本批工具结果之后，下一步即可看到。'}


def _fit(max_side):
    return (f"scale='if(gt(iw,ih),min({max_side},iw),-2)':'if(gt(iw,ih),-2,min({max_side},ih))'"
            ':flags=lanczos')


def _probe(path):
    ffprobe = _tool('ffprobe')
    done = _run([ffprobe, '-v', 'error', '-of', 'json', '-show_entries',
                 'format=duration,format_name,bit_rate:stream=index,codec_type,codec_name,width,height,'
                 'r_frame_rate,avg_frame_rate,sample_rate,channels,channel_layout,duration,nb_frames',
                 '-protocol_whitelist', 'file,pipe', str(path)], '读取媒体信息')
    if done.returncode != 0:
        raise ValueError('无法识别的媒体文件' + _err(done))
    try:
        data = json.loads(done.stdout.decode('utf-8', 'replace') or '{}')
    except ValueError:
        raise ValueError('ffprobe 输出无法解析。') from None
    fmt = data.get('format') or {}
    def number(value):
        try: return round(float(value), 3)
        except (TypeError, ValueError): return None
    streams = []
    for row in data.get('streams') or []:
        item = {key: row[key] for key in ('index', 'codec_type', 'codec_name', 'width', 'height',
                                          'sample_rate', 'channels', 'channel_layout', 'nb_frames') if key in row}
        rate = row.get('avg_frame_rate') or row.get('r_frame_rate')
        if row.get('codec_type') == 'video' and isinstance(rate, str) and '/' in rate:
            top, _, bottom = rate.partition('/')
            try: item['fps'] = round(float(top) / float(bottom), 3) if float(bottom) else None
            except ValueError: pass
        streams.append(item)
    return {'duration': number(fmt.get('duration')), 'format': fmt.get('format_name'),
            'bit_rate': fmt.get('bit_rate'), 'streams': streams}


def _stamp(seconds):
    minutes, rest = divmod(seconds, 60)
    return f'{int(minutes):02d}:{rest:04.1f}'


# ---------- tools ----------

def view_image(native, arguments):
    path = _source(native, arguments)
    max_side = _int(arguments, 'max_side', 1568, 256, 4096)
    save_to = _save_target(native, arguments)
    _room(native)
    if path.suffix.lower() in ('.svg', '.svgz', '.html', '.htm'):
        raise ValueError('SVG/HTML 请用 page_screenshot 渲染后查看。')
    head = path.read_bytes()[:16] if path.stat().st_size else b''
    mime = next((kind for magic, kind in PASSTHROUGH.items() if head.startswith(magic)), None)
    dims = None
    if find_ffmpeg('ffprobe'):
        info = _probe(path)
        video = next((s for s in info['streams'] if s.get('codec_type') == 'video'), None)
        if video is None:
            raise ValueError('这个文件里没有图像。')
        dims = (video.get('width') or 0, video.get('height') or 0)
    size = path.stat().st_size
    if mime and size <= MAX_IMAGE_BYTES and (dims is None or max(dims) <= max_side):
        raw = path.read_bytes()
        converted = False
    else:
        raw, mime = _render(['-i', str(path)], _fit(max_side), '图片转换')
        converted = True
    return _deliver(native, raw, mime, f'view_image {path.name}', save_to,
                    {'path': str(path), 'source_size': list(dims) if dims else None, 'converted': converted})


def video_frames(native, arguments):
    path = _source(native, arguments)
    tile = _int(arguments, 'tile_width', 480, 160, 1280)
    save_to = _save_target(native, arguments)
    _room(native)
    info = _probe(path)
    if not any(s.get('codec_type') == 'video' for s in info['streams']):
        raise ValueError('这个文件没有视频流；音频请用 audio_view。')
    duration = info['duration'] or 0.0
    stamps = arguments.get('timestamps')
    if stamps is not None:
        if not isinstance(stamps, list) or not 1 <= len(stamps) <= 16:
            raise ValueError('timestamps 须是 1–16 个秒数。')
        stamps = [_seconds(value, 'timestamps') for value in stamps]
    else:
        count = _int(arguments, 'count', 9, 1, 16)
        start = _seconds(arguments.get('start'), 'start') or 0.0
        end = _seconds(arguments.get('end'), 'end')
        end = duration if end is None else min(end, duration) if duration else end
        if not end or end <= start:
            raise ValueError('无法确定抽帧区间：视频时长未知或 end ≤ start；请给出 timestamps。')
        step = (end - start) / count
        stamps = [round(start + step * (index + 0.5), 3) for index in range(count)]
    if duration:
        stamps = [min(value, max(duration - 0.05, 0.0)) for value in stamps]
    count = len(stamps)
    columns = arguments.get('columns')
    if columns is None:
        columns = max(1, min(count, round(count ** 0.5 + 0.49)))
    elif type(columns) is not int or not 1 <= columns <= 16:
        raise ValueError('columns 须是 1–16 之间的整数。')
    inputs = []
    for value in stamps:
        inputs += ['-ss', f'{value:.3f}', '-i', str(path)]
    def graph(labels):
        parts = []
        for index, value in enumerate(stamps):
            chain = f'[{index}:v:0]scale={tile}:-2,setsar=1,format=rgb24'
            if labels:
                text = _stamp(value).replace(':', r'\:')
                font = LABEL_FONT.replace('\\', '/').replace(':', r'\:')
                chain += (f",drawtext=fontfile='{font}':text='{text}':x=6:y=h-th-6:fontsize=18"
                          ':fontcolor=white:box=1:boxcolor=black@0.6:boxborderw=4')
            parts.append(chain + f'[v{index}]')
        if count == 1:
            return ';'.join(parts) + ';[v0]null'
        layout = '|'.join(('+'.join(['w0'] * (index % columns)) or '0') + '_' +
                          ('+'.join(['h0'] * (index // columns)) or '0') for index in range(count))
        return ';'.join(parts) + ';' + ''.join(f'[v{index}]' for index in range(count)) + \
            f'xstack=inputs={count}:layout={layout}:fill=black'
    labels = os.path.isfile(LABEL_FONT)
    try:
        raw, mime = _render(inputs, graph(labels), '视频抽帧')
    except ValueError:
        if not labels:
            raise
        raw, mime = _render(inputs, graph(False), '视频抽帧')
        labels = False
    return _deliver(native, raw, mime, f'video_frames {path.name} ×{count}', save_to,
                    {'path': str(path), 'timestamps': stamps, 'columns': columns, 'labeled': labels,
                     'order': '从左到右、从上到下', 'media': info})


def audio_view(native, arguments):
    path = _source(native, arguments)
    mode = arguments.get('mode', 'both')
    if mode not in ('both', 'waveform', 'spectrum'):
        raise ValueError('mode 只能是 both、waveform 或 spectrum。')
    width = _int(arguments, 'width', 1200, 400, 2400)
    start = _seconds(arguments.get('start'), 'start')
    duration = _seconds(arguments.get('duration'), 'duration')
    save_to = _save_target(native, arguments)
    _room(native)
    info = _probe(path)
    if not any(s.get('codec_type') == 'audio' for s in info['streams']):
        raise ValueError('这个文件没有音频流。')
    inputs = (['-ss', f'{start:.3f}'] if start else []) + (['-t', f'{duration:.3f}'] if duration else []) + ['-i', str(path)]
    wave = f'showwavespic=s={width}x240:split_channels=1:colors=0x3fa7ff|0xff9f3f'
    spectrum = f'showspectrumpic=s={width}x320:legend=1,scale={width}:-2'
    if mode == 'waveform':
        graph = f'[0:a:0]{wave}'
    elif mode == 'spectrum':
        graph = f'[0:a:0]{spectrum}'
    else:
        graph = f'[0:a:0]asplit=2[a1][a2];[a1]{wave}[w];[a2]{spectrum}[s];[w][s]vstack=inputs=2'
    raw, mime = _render(inputs, graph, '音频可视化')
    return _deliver(native, raw, mime, f'audio_view {path.name} {mode}', save_to,
                    {'path': str(path), 'mode': mode, 'start': start or 0.0, 'duration': duration,
                     'layout': '上：波形（每声道一行），下：频谱（横轴时间，纵轴频率，带刻度）' if mode == 'both' else mode,
                     'media': info})


def media_info(native, arguments):
    path = _source(native, arguments)
    return {'path': str(path), 'bytes': path.stat().st_size, **_probe(path)}


def screen_capture(native, arguments):
    if getattr(native, 'mode', '') != 'full':
        raise ValueError('屏幕截图仅在完全访问模式可用。')
    title = arguments.get('window_title')
    if title is not None and (not isinstance(title, str) or not title.strip() or len(title) > 256 or '\x00' in title):
        raise ValueError('window_title 无效。')
    max_side = _int(arguments, 'max_side', 1920, 256, 4096)
    save_to = _save_target(native, arguments)
    _room(native)
    source = 'title=' + title if title else 'desktop'
    try:
        raw, mime = _render(['-f', 'gdigrab', '-framerate', '1', '-draw_mouse', '0', '-i', source],
                            _fit(max_side), '屏幕截图')
    except ValueError as error:
        if title:
            raise ValueError(f'没有截到标题为“{title}”的窗口（需完全匹配且未最小化）。{error}') from None
        raise
    return _deliver(native, raw, mime, f'screen_capture {title or "desktop"}', save_to,
                    {'source': title or 'desktop', 'max_side': max_side})
