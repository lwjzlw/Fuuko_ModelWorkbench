"""Single-submit DashScope Wan and LaoZhang H3 jobs. A task ID always selects the read-only resume path."""
from __future__ import annotations

import base64
import hashlib
import io
import http.client
import json
from pathlib import Path
import re
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

import local_settings
import providers
import plugin_laozhang_image as image
import plugin_vision
from ai_platform.contracts.tools import ToolError
from ai_platform.tools import web

MODEL = 'MiniMax-H3'
CREATE = 'https://api.laozhang.ai/hailuo/v2/video_generation'
QUERY = 'https://api.laozhang.ai/hailuo/v2/query/video_generation/'
RESOLUTIONS = ['768P', '2K']
RATIOS = ['adaptive', '21:9', '16:9', '4:3', '1:1', '3:4', '9:16']
POLL_SECONDS = 10
WAIT_SECONDS = 30 * 60
MAX_MP4 = 256 * 1024 * 1024
MAX_REPLY = 1024 * 1024
TASK_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,95}')
NETWORK_ERRORS = (OSError, http.client.HTTPException, ValueError, ToolError)
WAN = 'wan2.2-kf2v-flash'
WAN_I2V = 'wan2.7-i2v'
WAN_RESOLUTIONS = ['480P', '720P', '1080P']
DASHSCOPE = 'https://dashscope.aliyuncs.com/api/v1'
WAN_CREATE = DASHSCOPE + '/services/aigc/image2video/video-synthesis'
I2V_CREATE = DASHSCOPE + '/services/aigc/video-generation/video-synthesis'
WAN_QUERY = DASHSCOPE + '/tasks/'
SPECS = {'video_generation': [{
    'name': 'generate_video',
    'description': '首尾帧生成无声 MP4，按秒计费。默认阿里云百炼，另可选老张。超时只用原来源和 task_id 续查下载，勿重提。',
    'parameters': {'type': 'object', 'additionalProperties': False, 'properties': {
        'provider': {'type': 'string', 'enum': ['bailian', 'laozhang'], 'description': '默认 bailian（北京）。老张新建和续查均需明确选 laozhang。'},
        'model': {'type': 'string', 'enum': [WAN, WAN_I2V, MODEL], 'description': '百炼默认 wan2.2-kf2v-flash，可选 wan2.7-i2v。老张用 MiniMax-H3。'},
        'prompt': {'type': 'string', 'description': '新建必填，描述动作、机位和画面。万相 2.2 最多 800 字符。'},
        'first_frame': {'type': 'string', 'description': '项目内 PNG/JPEG/WebP，最多 10 MiB。百炼必填，宽高各 240–8000，图像不带透明通道。'},
        'last_frame': {'type': 'string', 'description': '项目内尾帧，限制同首帧。万相 2.2 必填，2.7 和老张可选。'},
        'duration': {'type': 'integer', 'minimum': 2, 'maximum': 15, 'description': '万相 2.2 固定 5 秒。2.7 为 2–15 秒，默认 2。老张 4–15 秒，默认 4。'},
        'resolution': {'type': 'string', 'enum': WAN_RESOLUTIONS + RESOLUTIONS, 'description': '万相 2.2 默认 480P，2.7 默认 720P，均可选 720P、1080P。老张 768P 或 2K。'},
        'ratio': {'type': 'string', 'enum': RATIOS, 'description': '百炼仅 adaptive，自动跟随首帧。老张有首帧默认 adaptive，纯文本默认 16:9。'},
        'save_to': {'type': 'string', 'description': '项目内新 .mp4，默认 generated-videos/<task_id>.mp4。续查时可指定。'},
        'wait': {'type': 'boolean', 'description': '默认每 10 秒查询，最多等 30 分钟。false 仅提交，或续查一次，成功即下载。'},
        'task_id': {'type': 'string', 'description': '仅续查。可另传 provider、wait、save_to，不填新建参数。'},
    }},
}]}


def _bailian_key(data_dir, *, check_only=False):
    identity = local_settings.bailian_video_source()
    if not identity or not data_dir:
        raise ToolError('credential', '未指定 MW 本机设置 bailian_video_source。')
    try:
        return providers.bailian_video_key(data_dir, identity, check_only=check_only)
    except (OSError, ValueError, providers.MicuError):
        raise ToolError('credential', '请核对百炼北京地域直连来源和当前用户密钥。') from None


def configured(data_dir):
    if image.configured(data_dir):
        return True
    try:
        return _bailian_key(data_dir, check_only=True)
    except ToolError:
        return False


def _wan_image(native, args, role):
    from PIL import Image
    mime, raw = image._read_upload(native, args[role], role)
    if mime not in image.REFERENCE_EXTENSIONS:
        raise ToolError('image_type', f'{role} 须为 PNG、JPEG 或 WebP 图片。')
    try:
        with Image.open(io.BytesIO(raw)) as im:
            width, height = im.size
            if not (240 <= width <= 8000 and 240 <= height <= 8000):
                raise ToolError('image_size', f'{role} 宽高须各为 240–8000 像素。')
            if args.get('model') == WAN_I2V and max(im.size) > 8 * min(im.size):
                raise ToolError('image_size', '万相 2.7 的宽高比须在 1:8 至 8:1 之间。')
            if 'A' in im.getbands() or 'transparency' in im.info:
                raise ToolError('image_type', f'{role} 含透明通道，请先合成纯色背景。')
            im.verify()
    except (OSError, ValueError, Image.DecompressionBombError, SyntaxError):
        raise ToolError('image_type', f'无法解码 {role}。') from None
    return f'data:{mime};base64,' + base64.b64encode(raw).decode('ascii')


def _wan_body(native, args):
    model = args.get('model', WAN)
    if model not in (WAN, WAN_I2V) or args.get('ratio', 'adaptive') != 'adaptive':
        raise ToolError('arguments', '百炼请选择万相模型，比例须为 adaptive，跟随首帧。')
    legacy = model == WAN
    duration = args.get('duration', 5 if legacy else 2)
    resolution = args.get('resolution', '480P' if legacy else '720P')
    if type(duration) is not int or not (duration == 5 if legacy else 2 <= duration <= 15):
        raise ToolError('arguments', '万相 2.2 固定 5 秒，2.7 为 2–15 整数秒。')
    if resolution not in (WAN_RESOLUTIONS if legacy else WAN_RESOLUTIONS[1:]):
        raise ToolError('arguments', '百炼支持 720P、1080P，万相 2.2 另支持 480P。')
    prompt = args.get('prompt', '').strip()
    limit = 800 if legacy else 5000
    if not prompt or len(prompt) > limit:
        raise ToolError('arguments', f'万相新建需要 1 到 {limit} 字符的 prompt。')
    if 'first_frame' not in args or (legacy and 'last_frame' not in args):
        raise ToolError('arguments', '万相 2.2 需要 first_frame 和 last_frame，2.7 至少需要首帧。')
    frames = {role: _wan_image(native, args, role) for role in ('first_frame', 'last_frame') if role in args}
    inputs = {'prompt': prompt}
    if legacy:
        inputs.update({role + '_url': url for role, url in frames.items()})
    else:
        inputs['media'] = [{'type': role, 'url': url} for role, url in frames.items()]
    return {'model': model, 'input': inputs, 'parameters': {'resolution': resolution, 'duration': duration,
            'prompt_extend': False, 'watermark': False}}


def _body(native, args):
    prompt = args.get('prompt', '').strip()
    duration = args.get('duration', 4)
    resolution = args.get('resolution', '768P')
    ratio = args.get('ratio', 'adaptive' if 'first_frame' in args else '16:9')
    if not prompt or len(prompt) > 7000:
        raise ToolError('arguments', '新建视频需要 1 到 7000 字符的 prompt。已有任务请传 task_id。')
    if type(duration) is not int or not 4 <= duration <= 15:
        raise ToolError('arguments', 'duration 须为 4 到 15 的整数秒。')
    if args.get('model', MODEL) != MODEL or resolution not in RESOLUTIONS or ratio not in RATIOS:
        raise ToolError('arguments', '请核对 H3 模型名、分辨率或画面比例。')
    if 'first_frame' not in args and ('last_frame' in args or ratio == 'adaptive'):
        raise ToolError('arguments', 'last_frame 和 adaptive 均需要 first_frame。')
    content = [{'type': 'text', 'text': prompt}]
    for role in ('first_frame', 'last_frame'):
        if role not in args:
            continue
        mime, raw = image._read_upload(native, args[role], role)
        if mime not in image.REFERENCE_EXTENSIONS:
            raise ToolError('image_type', f'{role} 须为 PNG、JPEG 或 WebP 图片。')
        url = f'data:{mime};base64,' + base64.b64encode(raw).decode('ascii')
        content.append({'type': 'image_url', 'role': role, 'image_url': {'url': url}})
    return {'model': MODEL, 'content': content, 'resolution': resolution, 'duration': duration, 'ratio': ratio}


def _reason(detail):
    # Only fixed text from the documentation, never relay bodies, request IDs or signed URLs.
    text = str(detail).lower()
    if 'has no available channels for model minimax-h3' in text and 'under billing mode [pay-as-you-go]' in text:
        return ('has no available channels for model MiniMax-H3 under billing mode [pay-as-you-go]。'
                '当前按量模式下没有可用渠道，请核对分组和线路可用性。')
    if 'pay-per-request' in text or '按次计费' in text:
        return 'under billing mode [pay-per-request]。请核对令牌是否为按量计费。'
    if 'no available channels' in text or '无可用渠道' in text:
        return 'Current group ... has no available channels for model ... 请核对 default 分组和按量计费。'
    if 'quota' in text or '余额' in text or '额度' in text:
        return '请核对老张余额和令牌额度。'
    if 'cannot download media url' in text:
        return 'cannot download media URL'
    if 'video service is busy' in text:
        return 'The video service is busy. Please retry later.'
    if 'sensitive' in text or 'safety' in text or '审核' in text:
        return '素材或提示词未通过审核。'
    return '请核对老张调用记录、令牌分组和请求参数。'


def _wan_reason(detail):
    # Only documented codes / fixed descriptions may leave the plugin.
    if isinstance(detail, (bytes, str)):
        try:
            detail = json.loads(detail)
        except (ValueError, RecursionError):
            detail = {}
    if not isinstance(detail, dict):
        detail = {}
    code = detail.get('code')
    known = {
        'InvalidApiKey': '请核对百炼密钥及地域。',
        'AccessDenied': '请核对模型访问权限。',
        'Model.AccessDenied': '请核对模型访问权限。',
        'ModelNotFound': '请核对模型可用性及地域。',
        'Model.NotFound': '请核对模型可用性及地域。',
        'InvalidParameter': '请核对模型参数或图片。',
        'InvalidParameter.DataInspection': '请核对输入素材。',
        'DataInspectionFailed': '输入或输出内容未通过检查。',
        'Arrearage': '请核对百炼账户欠费状态。',
        'AllocationQuota.FreeTierOnly': '请核对模型免费额度和用完即停设置。',
        'Throttling.RateQuota': '已达调用频率限制。',
        'Throttling.AllocationQuota': '请核对模型调用额度。',
        'Forbidden': '请核对服务开通和授权状态。',
        'NoPermission': '请核对服务开通和授权状态。',
        'TaskNotExist': '任务不存在或已过期。',
    }
    if isinstance(code, str) and code in known:
        return code + '。' + known[code]
    return '请核对百炼模型开通状态、调用记录与项目权限。'


def _wan_task(reply, task_id):
    output = reply.get('output')
    if not isinstance(output, dict) or output.get('task_id') != task_id:
        raise ToolError('video_response', f'百炼返回的任务号不符，请用 task_id={task_id} 续查，勿重提。')
    state = output.get('task_status')
    if state in ('FAILED', 'CANCELED', 'CANCELLED', 'UNKNOWN'):
        raise ToolError('video_failed', f'百炼 task_id={task_id} {state}。{_wan_reason(output)}')
    status = {'PENDING': 'queued', 'RUNNING': 'running', 'SUCCEEDED': 'succeeded'}.get(state) if isinstance(state, str) else None
    usage = reply.get('usage')
    if not isinstance(usage, dict):
        usage = {}
    level = usage.get('SR')
    resolution = f'{level}P' if level in (480, 720, 1080, '480', '720', '1080') else level
    return {'id': task_id, 'model': output.get('model') or reply.get('model'),
            'status': status, 'content': {'url': output.get('video_url')},
            'usage': usage, 'resolution': resolution, 'ratio': 'adaptive',
            'duration': usage.get('video_duration', usage.get('output_video_duration', usage.get('duration')))}


def _api(provider, key, *, body=None, task_id=None, timeout=60):
    if (body is None) == (task_id is None):
        raise ValueError('请选择创建或查询。')
    wan = provider == 'bailian'
    if wan:
        url = (WAN_CREATE if body['model'] == WAN else I2V_CREATE) if body is not None else WAN_QUERY + task_id
        label, reason = '百炼', _wan_reason
    else:
        url = CREATE if body is not None else QUERY + task_id
        label, reason = 'H3', _reason
    data = json.dumps(body, ensure_ascii=False).encode('utf8') if body is not None else None
    req = urllib.request.Request(url, data=data, headers={'Authorization': 'Bearer ' + key,
        'Content-Type': 'application/json', 'Accept': 'application/json', 'User-Agent': 'ModelWorkbench/2.0'})
    if wan and body is not None:
        req.add_header('X-DashScope-Async', 'enable')
    # No redirects or automatic retries. An interrupted POST may already have been billed.
    action = '创建结果未确认，请查调用记录，切勿重提。' if body is not None else f'请用 task_id={task_id} 续查，勿重提。'
    try:
        with urllib.request.build_opener(web._NoRedirect()).open(req, timeout=timeout) as resp:
            raw = resp.read(MAX_REPLY + 1)
        if len(raw) > MAX_REPLY:
            raise ValueError()
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise ValueError()
    except urllib.error.HTTPError as error:
        with error:
            try:
                detail = error.read(8192).decode('utf8', 'replace')
            except NETWORK_ERRORS:
                detail = ''
        raise ToolError('video_http', f'{label} HTTP {error.code}。{reason(detail)} {action}') from None
    except NETWORK_ERRORS + (RecursionError,) as error:
        if task_id is not None and isinstance(getattr(error, 'reason', error), TimeoutError):
            raise ToolError('video_query_timeout', action) from None
        raise ToolError('video_network', label + ' 请求中断、超时或响应无效。' + action) from None
    if result.get('error') or (wan and result.get('code')):
        raise ToolError('video_response', reason(result.get('error') or result) + ' ' + action)
    return result


class _RedirectAsError(urllib.request.HTTPRedirectHandler):
    # Observe Location before the shared opener refuses redirects. Validate each new hop independently.
    handler_order = 100

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, msg, headers, fp)


def _download(url, path):
    """Only unauthenticated, DNS-checked HTTPS hops. Never pass an external URL to FFmpeg."""
    deadline = time.monotonic() + 300
    for _ in range(4):
        url, host = web._target(url)
        opener = web._opener(web._addresses(host, deadline), deadline)
        opener.add_handler(_RedirectAsError())
        req = urllib.request.Request(url, headers={'Accept': 'video/mp4', 'User-Agent': 'ModelWorkbench/2.0'})
        try:
            resp = opener.open(req, timeout=max(1, deadline - time.monotonic()))
        except urllib.error.HTTPError as error:
            with error:
                if error.code not in (301, 302, 303, 307, 308) or not error.headers.get('Location'):
                    raise
                url = urllib.parse.urljoin(url, error.headers['Location'])
            continue
        with resp, path.open('xb') as out:
            length = resp.headers.get('Content-Length')
            if length and not 0 < int(length) <= MAX_MP4:
                raise ValueError()
            while chunk := resp.read(1024 * 1024):
                if out.tell() + len(chunk) > MAX_MP4 or time.monotonic() > deadline:
                    raise ValueError()
                out.write(chunk)
            if length and out.tell() != int(length):
                raise ValueError()
        with path.open('rb') as stream:
            if stream.read(8)[4:] != b'ftyp':
                raise ValueError()
        return
    raise ValueError()


def _save(url, target, ffmpeg):
    with tempfile.TemporaryDirectory(dir=target.parent, prefix='.mw-video-') as folder:
        raw = Path(folder) / 'input.mp4'
        staged = raw.with_name('video.mp4')
        _download(url, raw)
        done = plugin_vision._run([ffmpeg, '-nostdin', '-v', 'error', '-xerror', '-protocol_whitelist', 'file',
            '-f', 'mov', '-i', str(raw), '-map', '0:v:0', '-c:v', 'copy', '-an', '-map_metadata', '-1',
            '-map_chapters', '-1', '-movflags', '+faststart', '-n', str(staged)], '提取视频流')
        if done.returncode:
            raise ValueError()
        meta = plugin_vision._probe(staged)
        video, = meta['streams']
        if video.get('codec_type') != 'video' or not meta['duration'] or not video.get('width') or not video.get('height'):
            raise ValueError()
        with staged.open('rb') as handle:
            digest = hashlib.file_digest(handle, 'sha256').hexdigest()
        result = {'saved': str(target), 'mime': 'video/mp4', 'bytes': staged.stat().st_size, 'sha256': digest,
                  'width': video['width'], 'height': video['height'], 'actual_duration': meta['duration']}
        image._publish(staged, target)  # same volume, fail rather than overwrite a concurrent writer
        return result


def _receipt(provider, task_id, task, defaults):
    wan = provider == 'bailian'
    usage = task.get('usage')
    if not isinstance(usage, dict):
        usage = {}
    model = defaults.get('model')
    if not wan:
        model = MODEL
    elif not model and task.get('model') in (WAN, WAN_I2V):
        model = task['model']
    result = {'provider': provider, 'model': model, 'task_id': task_id, 'status': task['status'],
              'usage': {}, 'saved': None}
    if not model:
        result['model_note'] = '百炼续查未提供模型名，请以同一 task_id 的创建回执为准。'
    duration = task.get('duration') or defaults.get('duration')
    resolution = task.get('resolution') or defaults.get('resolution')
    ratio = task.get('ratio') or defaults.get('ratio')
    result['duration'] = duration if type(duration) in (int, float) and 2 <= duration <= 15 else None
    result['resolution'] = resolution if resolution in (WAN_RESOLUTIONS if wan else RESOLUTIONS) else None
    result['ratio'] = ratio if ratio in RATIOS else None
    fields = (('video_duration', 'output_video_duration', 'input_video_duration', 'duration', 'video_count', 'SR')
              if wan else ('total_seconds', 'input_seconds', 'output_seconds', 'input_image_count'))
    for field in fields:
        value = usage.get(field)
        if type(value) in (int, float) and 0 <= value < 10**9:
            result['usage'][field] = value
    return result


def _target(native, name):
    path = native.path(name, write=True)
    if not path.is_relative_to(native.workspace) or path.suffix.lower() != '.mp4':
        raise ToolError('path', 'save_to 须为项目内新 .mp4 文件。')
    if path.exists():
        raise ToolError('video_exists', '目标已存在，请另选 MP4 路径。已有任务请用 task_id 续查。')
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _meter_wan(native,result):
    # Never retry a completed provider request because accounting is unavailable.
    if result.get('provider')!='bailian' or not getattr(native,'data',None):
        return
    try:
        if not (Path(native.data)/'economy.sqlite3').is_file():
            return
        from economy import Economy
        amount=Economy(native.data).video_charge(local_settings.bailian_video_source(),result)
        if amount is not None:
            result['estimated_list_cny']=amount
    except Exception:
        result['billing_note']='本机未能核对估价，请查账单，勿重复生成。'


def call(native, name, arguments):
    provider = arguments.get('provider', 'bailian')
    if name != 'generate_video' or provider not in ('bailian', 'laozhang'):
        raise ToolError('arguments', '请使用百炼或老张视频工具。')
    wan = provider == 'bailian'
    wait = arguments.get('wait', True)
    resume = 'task_id' in arguments
    task_id = arguments.get('task_id')
    if resume:
        if not isinstance(task_id, str) or not TASK_ID.fullmatch(task_id):
            raise ToolError('arguments', 'task_id 无效，未提交新任务。')
        if set(arguments) - {'task_id', 'provider', 'wait', 'save_to'}:
            raise ToolError('arguments', '续查只填 task_id，可另传 wait、save_to、provider。')
    body = None if resume else (_wan_body if wan else _body)(native, arguments)
    ffmpeg = plugin_vision.find_ffmpeg()
    if not ffmpeg or not plugin_vision.find_ffmpeg('ffprobe'):
        raise ToolError('video_tools', '保存无声 MP4 需要本机 FFmpeg 和 ffprobe，未发起请求。')
    target = _target(native, arguments['save_to']) if 'save_to' in arguments else None
    key = _bailian_key(native.data) if wan else image._key(native.data)
    defaults = {}
    if not resume:
        reply = _api(provider, key, body=body)
        created = reply.get('output') if wan else reply
        task_id = created.get('task_id') if isinstance(created, dict) else None
        if type(task_id) is int:
            task_id = str(task_id)
        if not isinstance(task_id, str) or not TASK_ID.fullmatch(task_id) or key in task_id:
            raise ToolError('video_response', '创建响应缺少有效 task_id，是否扣费未确认。请查对应服务的调用记录，切勿重提。')
        if wan:
            defaults = {**body['parameters'], 'model': body['model'], 'ratio': 'adaptive'}
            if created.get('task_status') in ('FAILED', 'CANCELED', 'CANCELLED', 'UNKNOWN'):
                _wan_task(reply, task_id)
        else:
            defaults = {k: body[k] for k in ('duration', 'resolution', 'ratio')}
        del body
    result = _receipt(provider, task_id, {'status': 'unknown' if resume else 'submitted'}, defaults)
    if wan and not resume:
        _meter_wan(native,result)
    if not wait and not resume:
        result['note'] = '已提交。请保留 task_id，10 秒后用它续查，勿重提。'
        return result

    deadline = time.monotonic() + WAIT_SECONDS
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return {**result, 'timed_out': True, 'note': '等待超时，任务未确认失败。只用 task_id 续查，勿重提。'}
        try:
            reply = _api(provider, key, task_id=task_id, timeout=min(60, remaining))
        except ToolError as error:
            if error.code != 'video_query_timeout':
                raise
            return {**result, 'timed_out': True, 'note': '本次查询超时，任务未确认失败。请用原来源和 task_id 续查，勿重提。'}
        task = _wan_task(reply, task_id) if wan else reply.get('task')
        if (not isinstance(task, dict) or str(task.get('id', task_id)) != task_id
                or (not wan and task.get('model', MODEL) != MODEL)
                or task.get('status') not in ('queued', 'running', 'failed', 'succeeded')):
            raise ToolError('video_response', f'查询结果无法核对，请用 task_id={task_id} 续查，勿重提。')
        result = _receipt(provider, task_id, task, defaults)
        if task['status'] == 'failed':
            raise ToolError('video_failed', f'task_id={task_id} 已失败。{_reason(task.get("error"))} 请查调用记录核实退款。')
        if task['status'] == 'succeeded':
            _meter_wan(native,result)
            try:
                content = task.get('content')
                if not isinstance(content, dict) or not content.get('url'):
                    raise ValueError()
                target = target or _target(native, f'generated-videos/{task_id}.mp4')
                return {**result, **_save(content['url'], target, ffmpeg)}
            except NETWORK_ERRORS:
                raise ToolError('video_download', f'task_id={task_id} 已成功，下载、校验或保存未完成。'
                                '请检查网络、FFmpeg 和目标路径，用同一 task_id 续查下载，切勿重提。') from None
        if not wait:
            return {**result, 'note': '尚未完成，请在 10 秒后用同一 task_id 续查。'}
        time.sleep(min(POLL_SECONDS, max(0, deadline - time.monotonic())))
