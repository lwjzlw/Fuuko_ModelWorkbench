"""Local, pinned HyperFrames CLI adapter; no alternate renderer or cloud calls."""
from __future__ import annotations

import hashlib
from functools import lru_cache
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
import uuid

import local_settings

VERSION = '0.9.102'
INTEGRITY = 'sha512-kd9hs1rrKnUdRraWhXioabMXN8B340cqHfWx8aT2vfaXX1QusH4YyltSi5feEpoGvziolviVlCbY3jgd0L08pQ=='
MAX_LOG = 1024 * 1024
MAX_VIDEO = 512 * 1024 * 1024


def _spec(name, description, properties, required=()):
    return {'name': name, 'description': description,
            'parameters': {'type': 'object', 'properties': properties,
                           'required': list(required), 'additionalProperties': False}}


PROJECT = {'type': 'string', 'description': '已存在的本地 HyperFrames 项目目录，须有 index.html；项目代码会在本机执行。'}
SPECS = {'web_video': [
    _spec('hyperframes_status', '检查固定版本 HyperFrames、本机 Node/浏览器/FFmpeg 是否就绪；不安装、不渲染。', {}),
    _spec('hyperframes_check', '用本机 HyperFrames 检查项目结构、布局、动画与对比度；返回诊断，不等于审美验收。', {'project': PROJECT}, ('project',)),
    _spec('hyperframes_snapshot', '按时间点生成网页视频的 PNG；返回本地 saved，须实际看图后评价。每次使用新目录。',
          {'project': PROJECT, 'timestamps': {'type': 'array', 'items': {'type': 'number'}, 'description': '1–16 个秒数，默认 [0]。'},
           'out_dir': {'type': 'string', 'description': '可选输出父目录；其中建立新的唯一子目录，不覆盖旧图。'}}, ('project',)),
    _spec('hyperframes_render', '用官方 HyperFrames 本地逐帧导出 MP4，保留网页源码；拒绝覆盖已有文件，导出后核验媒体信息。',
          {'project': PROJECT, 'save_to': {'type': 'string', 'description': '可选新 .mp4 路径，不得已存在。'},
           'fps': {'type': 'integer', 'description': '默认30，范围1–60。'},
           'quality': {'type': 'string', 'enum': ['draft', 'looks', 'delivery'], 'description': '默认draft用于检查；交付可选delivery。'},
           'max_duration': {'type': 'number', 'description': '接受的项目时长上限（非截取长度），默认60秒，最多120秒。'}}, ('project',)),
]}


def _error(code, message):
    from native_tools import ToolError
    return ToolError(code, message)


def _read_json(path, limit=4 * 1024 * 1024):
    with Path(path).open('rb') as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError('oversize JSON')
    return json.loads(raw)


def _runtime_verified(runtime: Path) -> bool:
    runtime = Path(runtime)
    package = runtime / 'node_modules' / 'hyperframes'
    entry = package / 'bin' / 'hyperframes.mjs'
    try:
        meta = _read_json(package / 'package.json')
        lock = _read_json(runtime / 'package-lock.json')
        pinned = lock.get('packages', {}).get('node_modules/hyperframes', {})
        return (meta.get('name') == 'hyperframes' and meta.get('version') == VERSION
                and pinned.get('version') == VERSION and pinned.get('integrity') == INTEGRITY
                and entry.is_file() and entry.resolve().is_relative_to(runtime.resolve()))
    except (OSError, ValueError, TypeError, AttributeError):
        return False


def _configuration(native):
    from plugin_preview import find_browser
    from plugin_vision import find_ffmpeg
    configured = local_settings.load().get('hyperframes_runtime_dir')
    runtime = Path(configured) if isinstance(configured, str) and configured.strip() else local_settings.tool_services_dir(native.data) / 'runtimes' / ('hyperframes-' + VERSION)
    node = local_settings.node_dir() / ('node.exe' if os.name == 'nt' else 'node')
    entry = runtime / 'node_modules' / 'hyperframes' / 'bin' / 'hyperframes.mjs'
    return {'runtime': runtime, 'entry': entry, 'node': node, 'browser': find_browser(),
            'ffmpeg': find_ffmpeg('ffmpeg'), 'ffprobe': find_ffmpeg('ffprobe'), 'verified': _runtime_verified(runtime)}


def _ready(config):
    return config['verified'] and config['node'].is_file() and all(config[k] for k in ('browser', 'ffmpeg', 'ffprobe'))


@lru_cache(maxsize=8)
def _node_version(path, modified):
    del modified  # Included in the cache key so replacing Node invalidates it.
    env = {key: value for key, value in os.environ.items() if key.upper() not in ('NODE_OPTIONS', 'NODE_PATH')}
    try:
        result = subprocess.run([path, '--version'], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, timeout=3, env=env, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        version = result.stdout.decode('ascii', 'replace').strip()
        match = re.fullmatch(r'v(\d+)\.\d+\.\d+', version)
        return version if match else None, bool(result.returncode == 0 and match and int(match[1]) >= 22)
    except (OSError, subprocess.TimeoutExpired):
        return None, False


def _environment(config, scratch):
    env = dict(os.environ)
    # Fixed local operations have no use for cloud keys or Node injection hooks.
    for key in list(env):
        upper = key.upper()
        if upper in ('NODE_OPTIONS', 'NODE_PATH', 'HYPERFRAMES_PLUGIN_CWD') or any(x in upper for x in ('API_KEY', 'ACCESS_TOKEN', 'AUTH_TOKEN')):
            env.pop(key, None)
    env.update(HYPERFRAMES_NO_TELEMETRY='1', HYPERFRAMES_NO_AUTO_INSTALL='1',
               HYPERFRAMES_NO_UPDATE_CHECK='1', HYPERFRAMES_NO_OPTIONAL_INSTALL='1',
               HYPERFRAMES_NO_ORPHAN_CLEANUP='1', HYPERFRAMES_SKIP_SKILLS='1',
               HYPERFRAMES_NO_CAPTURE_DOTENV='1', HYPERFRAMES_BROWSER_PATH=str(config['browser']),
               HYPERFRAMES_FFMPEG_PATH=str(config['ffmpeg']), HYPERFRAMES_FFPROBE_PATH=str(config['ffprobe']),
               HYPERFRAMES_CONFIG_DIR=str(scratch / 'config'), CI='1', NO_COLOR='1')
    return env


def _cancelled(native):
    return (bool(getattr(native, '_commands_closing', False))
            or bool(getattr(native, 'run_id', None)) and (Path(native.data) / 'run-inbox' / native.run_id / 'cancel').is_file())


def _run(native, config, command, project, timeout):
    """Own the process tree before Node starts; never kill by process name."""
    if os.name != 'nt':
        raise _error('hyperframes_platform', '当前适配器的进程树管理仅在 Windows 实现。')
    from windows_job import WindowsJob
    process, job = None, None
    with tempfile.TemporaryDirectory(prefix='mw-hyperframes-call-', ignore_cleanup_errors=True) as folder:
        scratch = Path(folder)
        with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
            try:
                if _cancelled(native):
                    raise _error('cancelled', '本轮已取消。')
                job = WindowsJob()
                # CLI startup loads .env from cwd. All commands receive an
                # absolute project argument, so keep startup in our empty dir.
                process = subprocess.Popen([str(config['node']), str(config['entry']), *command], cwd=str(scratch),
                    env=_environment(config, scratch), stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
                    creationflags=subprocess.CREATE_NO_WINDOW | 0x00000004)
                job.attach_and_resume(process.pid)
                deadline = time.monotonic() + timeout
                while process.poll() is None:
                    if _cancelled(native):
                        raise _error('cancelled', '本轮已取消；仅结束本次 HyperFrames 进程树。')
                    if time.monotonic() >= deadline:
                        raise _error('hyperframes_timeout', 'HyperFrames 超过本次时限，已结束本次进程树。')
                    if max(os.fstat(stdout.fileno()).st_size, os.fstat(stderr.fileno()).st_size) > MAX_LOG:
                        raise _error('hyperframes_output', 'HyperFrames 诊断输出超过上限，已停止。')
                    time.sleep(.05)
                stdout.seek(0); stderr.seek(0)
                raw, errors = stdout.read(MAX_LOG + 1), stderr.read(MAX_LOG + 1)
                if len(raw) > MAX_LOG or len(errors) > MAX_LOG:
                    raise _error('hyperframes_output', 'HyperFrames 诊断输出超过上限。')
                return process.returncode, raw, hashlib.sha256(errors).hexdigest()
            except OSError:
                raise _error('hyperframes_process', '无法启动本机 HyperFrames 或建立进程树边界。') from None
            finally:
                if job is not None:
                    job.close()
                if process is not None:
                    if process.poll() is None:
                        process.kill()
                    process.wait(timeout=5)
                # Job termination is asynchronous for descendants; their cwd
                # handles can outlive the launcher's exit briefly on Windows.
                cleanup_until = time.monotonic() + 1
                while scratch.exists():
                    shutil.rmtree(scratch, ignore_errors=True)
                    if not scratch.exists() or time.monotonic() >= cleanup_until:
                        break
                    time.sleep(.05)


def _payload(raw):
    try:
        value = json.loads(raw)
        if not isinstance(value, dict) or len(json.dumps(value, ensure_ascii=False)) > 50000:
            raise ValueError()
        return value
    except (ValueError, UnicodeError):
        raise _error('hyperframes_result', 'HyperFrames 未返回有界的有效 JSON 诊断。') from None


def _project(native, args):
    value = args.get('project')
    if not isinstance(value, str) or not value.strip():
        raise _error('arguments', 'project 须为已存在的本地项目目录。')
    path = native.path(value, write=True)
    if not path.is_dir() or not native.path(str(path / 'index.html')).is_file():
        raise _error('hyperframes_project', '项目目录需要已有 index.html；本工具不自动创建或下载模板。')
    return path


def _number(value, low, high):
    return type(value) in (int, float) and math.isfinite(value) and low <= value <= high


def _new_directory(native, project, parent=None):
    parent = str(project / 'work' / 'hyperframes') if parent is None else parent
    if not isinstance(parent, str) or not parent.strip():
        raise _error('arguments', 'out_dir 须为本地输出父目录。')
    root = native.path(parent, write=True)
    target = native.path(str(root / uuid.uuid4().hex), write=True)
    target.mkdir(parents=True, exist_ok=False)
    return target


def _file_receipt(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        while block := stream.read(1024 * 1024):
            digest.update(block)
    return {'saved': str(path), 'bytes': path.stat().st_size, 'sha256': digest.hexdigest()}


def call(native, name, args):
    if native.mode != 'full':
        raise _error('mode', '网页视频执行仅在完全访问模式提供。')
    config = _configuration(native)
    node_version, node_compatible = _node_version(str(config['node']), config['node'].stat().st_mtime_ns) if config['node'].is_file() else (None, False)
    if name == 'hyperframes_status':
        return {'ready': bool(_ready(config) and node_compatible), 'version': VERSION, 'runtime': str(config['runtime']),
                'package_verified': config['verified'], 'node_available': config['node'].is_file(),
                'node_version': node_version, 'node_compatible': node_compatible,
                'browser_available': bool(config['browser']), 'ffmpeg_available': bool(config['ffmpeg']),
                'ffprobe_available': bool(config['ffprobe']), 'render_verified': False,
                'integrity_scope': 'package metadata and lockfile',
                'note': '检查固定包、Node版本与本机工具存在；不安装、不下载浏览器、不代表已成功渲染。'}
    if name not in ('hyperframes_check', 'hyperframes_snapshot', 'hyperframes_render'):
        raise _error('hyperframes_tool', '未知网页视频工具。')
    if not _ready(config) or not node_compatible:
        raise _error('hyperframes_unavailable', '固定 HyperFrames 0.9.102、Node 22以上或浏览器/FFmpeg 未就绪；未自动安装。')
    project = _project(native, args)
    if name == 'hyperframes_check':
        code, raw, stderr_hash = _run(native, config, ['check', str(project), '--json', '--no-cache'], project, 120)
        data = _payload(raw)
        return {'source_project': str(project), 'ok': code == 0 and data.get('ok') is True,
                'exit_code': code, 'diagnostics': data, 'stderr_sha256': stderr_hash,
                'note': '结构/浏览器检查结果；视觉审美仍需实际查看关键帧。'}
    if name == 'hyperframes_snapshot':
        stamps = args.get('timestamps', [0])
        if not isinstance(stamps, list) or not 1 <= len(stamps) <= 16 or not all(_number(x, 0, 86400) for x in stamps):
            raise _error('arguments', 'timestamps 须为1–16个有效秒数。')
        out = _new_directory(native, project, args.get('out_dir'))
        code, raw, stderr_hash = _run(native, config, ['snapshot', str(project), '--at', ','.join(map(str, stamps)),
            '--no-end', '--output', str(out), '--json'], project, 120)
        if code:
            raise _error('hyperframes_snapshot', 'HyperFrames 截图失败；已有素材未改动，诊断指纹 ' + stderr_hash[:12])
        data = _payload(raw)
        frames = []
        for item in data.get('frames', []):
            if not isinstance(item, dict) or not isinstance(item.get('path'), str):
                raise _error('hyperframes_result', '截图回执的文件结构无效。')
            path = Path(item['path'])
            if not path.is_absolute():
                path = project / path
            path = native.path(str(path))
            if not path.resolve().is_relative_to(out.resolve()) or not path.is_file() or not 8 <= path.stat().st_size <= 32 * 1024 * 1024:
                raise _error('hyperframes_result', '截图未出现在本次新建目录内，或大小无效。')
            with path.open('rb') as stream:
                if stream.read(8) != b'\x89PNG\r\n\x1a\n':
                    raise _error('hyperframes_result', '截图不是 PNG。')
            frames.append({**_file_receipt(path), 'time': item.get('time')})
        if len(frames) != len(stamps):
            raise _error('hyperframes_result', '实际截图数量与请求不一致，未作为完整结果交付。')
        return {'source_project': str(project), 'output_dir': str(out), 'frames': frames,
                'note': '用图像工具实际打开 saved 文件后再评价；生成成功不等于已看图。'}
    fps, quality, maximum = args.get('fps', 30), args.get('quality', 'draft'), args.get('max_duration', 60)
    if type(fps) is not int or not 1 <= fps <= 60 or quality not in ('draft', 'looks', 'delivery') or not _number(maximum, 1, 120):
        raise _error('arguments', 'fps范围1–60；quality为draft/looks/delivery；max_duration范围1–120秒。')
    save_to = args.get('save_to')
    if save_to is not None:
        if not isinstance(save_to, str) or Path(save_to).suffix.lower() != '.mp4':
            raise _error('arguments', 'save_to 须为新的 .mp4 文件路径。')
        target = native.path(save_to, write=True)
        if target.exists():
            raise _error('hyperframes_exists', '输出文件已存在；请使用新的 save_to，未覆盖。')
    else:
        target = _new_directory(native, project) / 'video.mp4'
    code, raw, _ = _run(native, config, ['info', str(project), '--json'], project, 30)
    info = _payload(raw)
    duration = info.get('duration')
    if code or not _number(duration, .001, maximum):
        raise _error('hyperframes_duration', '项目时长无效或超过 max_duration；未开始渲染。')
    staging = _new_directory(native, project, str(target.parent))
    encoded = staging / 'render.mp4'
    code, raw, stderr_hash = _run(native, config, ['render', str(project), '--output', str(encoded), '--fps', str(fps),
        '--quality', quality, '--workers', '1', '--strict', '--no-best-effort', '--no-wait', '--json'], project, 600)
    if code or not encoded.is_file() or not 32 <= encoded.stat().st_size <= MAX_VIDEO:
        raise _error('hyperframes_render', 'HyperFrames 未生成有效大小的 MP4；诊断指纹 ' + stderr_hash[:12])
    from plugin_vision import _probe
    try:
        media = _probe(encoded)
    except ValueError:
        raise _error('hyperframes_media', '导出文件无法读取媒体信息，未交付。') from None
    videos = [x for x in media['streams'] if x.get('codec_type') == 'video']
    if (not videos or not _number(media.get('duration'), .001, maximum + 1)
            or abs(media['duration'] - duration) > max(.2, 2 / fps)
            or not _number(videos[0].get('fps'), 1, 60) or abs(videos[0]['fps'] - fps) > .01):
        raise _error('hyperframes_media', '导出视频的实际时长、帧率或视频流与请求不符，未交付。')
    target.parent.mkdir(parents=True, exist_ok=True)
    created = False
    try:
        with target.open('xb') as output, encoded.open('rb') as source:
            created = True
            shutil.copyfileobj(source, output)
            output.flush(); os.fsync(output.fileno())
    except OSError as error:
        if created:
            target.unlink(missing_ok=True)
        raise _error('hyperframes_write', '新输出文件无法写入或已被创建；未覆盖旧文件。') from None
    encoded.unlink(); staging.rmdir()
    return {**_file_receipt(target), 'source_project': str(project), 'quality': quality,
            'media': media, 'verified': True, 'note': '已核对视频流和时长；请用 video_frames 抽帧并实际查看，再判断画面质量。'}
