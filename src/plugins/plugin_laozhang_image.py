"""Generate one paid PNG or animated GIF with a local tool credential, independent of the chat provider."""
from __future__ import annotations

import base64
import binascii
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import re
import tempfile
import time
import urllib.error
import urllib.request
import uuid

from attachments import image_mime
import local_settings
import plugin_preview
import providers
from ai_platform_bridge import load_platform
load_platform()
from ai_platform.contracts.tools import ToolError
from ai_platform.tools import services, web

ENDPOINT = 'https://api.laozhang.ai/v1/images/generations'
EDIT_ENDPOINT = 'https://api.laozhang.ai/v1/images/edits'
OPENAI_ENDPOINT = 'https://api.openai.com/v1/images/generations'
OPENAI_EDIT_ENDPOINT = 'https://api.openai.com/v1/images/edits'
# MODELS is also used to filter LaoZhang quota records. Keep the two catalogs separate.
MODELS = ['gpt-image-2.6-flare', 'gpt-image-2.6-sunburst']
OPENAI_MODELS = [*MODELS, 'gpt-image-2', 'gpt-image-2-2026-04-21',
                 'gpt-image-2.5-flare', 'gpt-image-2.5-flare-2026-09-08',
                 'gpt-image-2.5-sunburst', 'gpt-image-2.5-sunburst-2026-09-08']
PROVIDER_MODELS = {'laozhang': MODELS, 'openai': OPENAI_MODELS}
MAX_REFERENCES = 4
MAX_REFERENCE_BYTES = 10 * 1024 * 1024
MASK_WIRE_LIMIT = 4_000_000  # LaoZhang official route requires mask < 4 MB.
REFERENCE_EXTENSIONS = {'image/png': 'png', 'image/jpeg': 'jpg', 'image/webp': 'webp'}
MAX_PNG = 40 * 1024 * 1024
MAX_JSON = 4 * ((MAX_PNG + 2) // 3) + 1024 * 1024
SPECS = {'laozhang_image': [{
    'name': 'laozhang_generate_image',
    'description': '文生图、参考图编辑或 mask 局部重绘。上传提示词和所选图片到老张 API（默认）或 OpenAI 官方，按所选来源计费。返回 PNG 或原生动态 GIF 的 saved 路径、尺寸和动画信息。',
    'parameters': {'type': 'object', 'additionalProperties': False, 'required': ['prompt'], 'properties': {
        'prompt': {'type': 'string', 'description': '画面内容、风格、构图或需要嵌入图片的文字。'},
        'reference_images': {'type': 'array', 'items': {'type': 'string'}, 'maxItems': MAX_REFERENCES,
                             'description': '按顺序上传的项目内图片路径，最多 4 张 PNG/JPEG/WebP，每张 ≤10 MiB。省略或空数组用文生图。'},
        'mask': {'type': 'string', 'description': '项目内带透明通道的 PNG，≤10 MiB。须与 reference_images 第一张同尺寸，全透明处允许重画，遮罩外仍可能变化。'},
        'provider': {'type': 'string', 'enum': list(PROVIDER_MODELS),
                     'description': '默认 laozhang。openai 使用 MW 指定的官方 API 来源，赠送额度用完可能扣付费余额。失败不会切换来源。'},
        'model': {'type': 'string', 'enum': OPENAI_MODELS,
                  'description': '默认 gpt-image-2.6-flare。老张仅支持 2.6 的 flare 和 sunburst，其余限 openai。'},
        'output_format': {'type': 'string', 'enum': ['png', 'gif'], 'description': '默认 png。gif 仅限 2.6，不能与 mask 或透明背景同用。'},
        'frame_count': {'type': 'integer', 'minimum': 2, 'maximum': 16, 'description': '仅 GIF，2–16 帧，默认 9。'},
        'frame_duration_ms': {'type': 'integer', 'minimum': 20, 'maximum': 2000, 'description': '仅 GIF，每帧 20–2000 毫秒，默认 200，编码按 10 毫秒取整。'},
        'size': {'type': 'string', 'description': '宽x高，如 1536x1024。GIF 每帧宽高为 16 的倍数，默认 auto。PNG 默认 1024x1024，带 mask 时优先用合法首图尺寸，否则 auto。'},
        'quality': {'type': 'string', 'enum': ['low', 'medium', 'high'], 'description': '默认 medium。'},
        'transparent': {'type': 'boolean', 'description': '是否要求透明背景，默认 false。'},
        'save_to': {'type': 'string', 'description': '项目内新文件，扩展名与输出一致（.png 或 .gif），默认存入 generated-images/。'},
    }},
}]}


def _credential_path(data_dir):
    return services._safe_path(local_settings.tool_services_dir(data_dir).absolute() / 'credentials' / 'laozhang-image.dpapi')


def configured(data_dir):
    try:
        return _credential_path(data_dir).is_file()
    except (OSError, ToolError):
        return False


def _openai_key(data_dir, *, check_only=False):
    identity = local_settings.openai_image_source()
    if not data_dir or not identity:
        raise ToolError('credential', '未在 MW 本机设置中指定 openai_image_source。')
    try:
        return providers.openai_image_key(data_dir, identity, check_only=check_only)
    except ValueError:
        raise ToolError('credential', '请核对 MW 的 OpenAI 官方直连来源、Bearer 鉴权及组织或项目请求头。') from None
    except (OSError, providers.MicuError):
        raise ToolError('credential', '无法读取 MW 官方来源的密钥，请核对当前用户及来源配置。') from None


def any_configured(data_dir):
    if configured(data_dir):
        return True
    try:
        return _openai_key(data_dir, check_only=True)
    except ToolError:
        return False


def save_key(data_dir, key, *, replace=False):
    """Interactive local setup only. No request, tool arguments or plaintext files."""
    if not isinstance(key, str) or not re.fullmatch(r'[!-~]{1,4096}', key):
        raise ValueError('请提供 1 到 4096 个可见 ASCII 字符的生图密钥，不含空格。')
    path = _credential_path(data_dir)
    if path.exists() and not replace:
        raise ValueError('已有生图凭据。如需更换，请显式加 --replace。')
    raw = key.encode('ascii')
    encrypted = services._crypt(raw, True)
    if services._crypt(encrypted, False) != raw:
        raise ValueError('无法验证本机加密结果，未保存。')
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    stream = temporary.open('xb')
    try:
        with stream:
            stream.write(encrypted)
        services._safe_path(path)
        if replace:
            os.replace(temporary, path)
        else:
            # DPAPI is Windows only. On Windows rename refuses an existing destination.
            os.rename(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _key(data_dir):
    try:
        with _credential_path(data_dir).open('rb') as stream:
            key = services._crypt(stream.read(65537), False).decode('ascii')
        if not re.fullmatch(r'[!-~]{1,4096}', key):
            raise ValueError()
        return key
    except (OSError, ValueError, ToolError):
        raise ToolError('credential', '老张生图凭据未配置或当前用户无法读取。') from None


def _read_upload(native, value, label):
    path = native.path(value)
    if not path.is_relative_to(native.workspace) or not path.is_file():
        raise ToolError('path', f'{label}须为当前项目内的普通文件。')
    with path.open('rb') as stream:
        raw = stream.read(MAX_REFERENCE_BYTES + 1)
    if len(raw) > MAX_REFERENCE_BYTES:
        raise ToolError('image_size', f'{label}超过 10 MiB。')
    return image_mime(raw), raw


def _references(native, paths):
    if not isinstance(paths, list) or len(paths) > MAX_REFERENCES:
        raise ToolError('arguments', f'reference_images 应为路径数组，最多 {MAX_REFERENCES} 张。')
    images = []
    for index, value in enumerate(paths, 1):
        mime, raw = _read_upload(native, value, f'第 {index} 张参考图')
        if mime not in REFERENCE_EXTENSIONS:
            raise ToolError('image_type', f'第 {index} 张参考图的文件头不是 PNG、JPEG 或 WebP。')
        images.append((mime, raw))
    return images


def _mask_upload(native, value, references):
    """Check exactly the bytes to be sent. Do not resize a mask to hide mismatches."""
    if not references:
        raise ToolError('arguments', '使用 mask 时必须在 reference_images 中提供至少一张参考图。')
    mime, raw = _read_upload(native, value, 'mask 遮罩')
    if mime != 'image/png' or not plugin_preview.valid_png(raw):
        raise ToolError('image_type', 'mask 遮罩须为完整的 PNG 图片。')
    try:
        from PIL import Image, ImageOps
    except ImportError:
        raise ToolError('dependency', '校验 mask 需要 Pillow，当前 Python 环境未安装。') from None
    try:
        with Image.open(io.BytesIO(raw), formats=['PNG']) as mask:
            if mask.mode not in ('RGBA', 'LA'):
                raise ToolError('image_alpha', 'mask 须有透明通道，请导出 RGBA 或灰度带 Alpha 的 PNG。')
            if mask.is_animated or mask.getexif().get(274, 1) != 1:
                raise ToolError('image_type', 'mask 须为单帧 PNG，请先应用旋转或翻转方向。')
            size = mask.size
            alpha = mask.getchannel('A')
            if alpha.getextrema()[0] != 0:
                raise ToolError('image_alpha', 'mask 没有完全透明的像素，请把允许重画的区域设为全透明。')
            # The official route documents a narrower wire limit than the project
            # upload limit. Keep the exact alpha plane if color/metadata must go.
            if len(raw) >= MASK_WIRE_LIMIT:
                compact = Image.new('LA', size)
                compact.putalpha(alpha)
                stream = io.BytesIO()
                compact.save(stream, 'PNG', optimize=True)
                raw = stream.getvalue()
                if len(raw) >= MASK_WIRE_LIMIT:
                    raise ToolError('image_size', 'mask 无损压缩后仍不小于 4 MB，请简化遮罩。')
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise ToolError('image_type', '无法解码 mask PNG，请检查文件完整性和像素尺寸。') from None

    first_mime, first_raw = references[0]
    try:
        with Image.open(io.BytesIO(first_raw), formats=['PNG', 'JPEG', 'WEBP']) as first:
            first.load()
            # The provider requires a matching format for the first image and mask.
            if first_mime != 'image/png' or first.getexif().get(274, 1) != 1:
                first = ImageOps.exif_transpose(first)
                stream = io.BytesIO()
                first.convert('RGBA').save(stream, 'PNG')
                if stream.tell() > MAX_REFERENCE_BYTES:
                    raise ToolError('image_size', '首张参考图转为 PNG 后超过 10 MiB。')
                references[0] = ('image/png', stream.getvalue())
            if first.size != size:
                raise ToolError('image_size', f'mask 尺寸 {size[0]}×{size[1]} 与第一张参考图 '
                                f'{first.width}×{first.height} 不一致，请按第一张图的尺寸制作遮罩。')
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise ToolError('image_type', '无法解码第一张参考图，无法核对 mask 尺寸。') from None
    return raw, size


def _valid_size(width, height):
    return (width % 16 == height % 16 == 0 and max(width, height) <= 3840
            and max(width, height) <= 3 * min(width, height) and 655360 <= width * height <= 8294400)


def _multipart(payload, images, mask=None):
    boundary = uuid.uuid4().hex
    parts = []
    for field, value in payload.items():
        parts.append((f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"\r\n\r\n'
                      f'{value}\r\n').encode('utf-8'))
    # Only synthetic filenames go on the wire. Keep the original bytes and order.
    for index, (mime, raw) in enumerate(images, 1):
        filename = f'reference-{index}.{REFERENCE_EXTENSIONS[mime]}'
        parts.append((f'--{boundary}\r\nContent-Disposition: form-data; name="image[]"; filename="{filename}"\r\n'
                      f'Content-Type: {mime}\r\n\r\n').encode('ascii'))
        parts.extend((raw, b'\r\n'))
    if mask is not None:
        parts.append((f'--{boundary}\r\nContent-Disposition: form-data; name="mask"; filename="mask.png"\r\n'
                      'Content-Type: image/png\r\n\r\n').encode('ascii'))
        parts.extend((mask, b'\r\n'))
    parts.append(f'--{boundary}--\r\n'.encode('ascii'))
    return b''.join(parts), f'multipart/form-data; boundary={boundary}'


def _edit_error(status, detail):
    # The provider may echo a bearer token or request data. Only return fixed labels.
    prefix = f'老张带图编辑返回 HTTP {status}。'
    try:
        parsed = json.loads(detail)
        if isinstance(parsed, dict):
            detail = str(parsed.get('error') or parsed)
    except (ValueError, RecursionError):
        pass  # Plain text or a truncated error body.
    text = detail.lower().replace('_', ' ').replace('-', ' ')
    if status in (401, 403):
        reason = '请核对鉴权和模型权限。'
    elif status in (402, 429):
        reason = '请核对余额、额度和请求频率。'
    elif 'mask' in text or '遮罩' in text or '蒙版' in text:
        reason = '服务拒绝了遮罩，请核对模型支持、PNG 透明通道、文件大小及首图尺寸。'
    elif 'model not found' in text or '模型不存在' in text:
        reason = '未找到指定模型，请核对模型和分组。'
    elif status in (413, 415) or re.search(r'unsupported (?:file|media|image format)|图片格式|文件格式', text):
        reason = '请核对参考图格式和上传大小。'
    elif status in (405, 501) or re.search(
            r'(?:unsupported|not support|不支持)\s*(?:the |/v1/)?(?:endpoint|image edits?|image editing|images/edits|'
            r'image input|image to image|edit images?|带图|图生图|图片编辑|图像编辑|参考图)|'
            r'(?:images/edits|image edits?|image editing|image input|带图编辑|图生图|图片编辑|图像编辑)'
            r'\s*(?:is |are )?(?:not supported|unsupported|not implemented|不支持|未开放)', text):
        return ToolError('image_edit_unsupported', prefix + '当前接口或模型不支持带图编辑。')
    elif status == 404:
        return ToolError('image_edit_unavailable', prefix + '未找到编辑接口或模型，当前服务可能不支持带图编辑。')
    elif status in (400, 422):
        reason = '服务拒绝了编辑参数或图片，请核对格式、大小和模型要求。'
    else:
        reason = '服务未完成编辑，请核对老张 API 调用记录。'
    return ToolError('image_http' if status >= 400 else 'image_response', prefix + reason)


def _openai_error(status, detail):
    # Never return arbitrary error text, request IDs, prompts or key fragments.
    text = detail.lower()
    if 'must be verified' in text or 'verify your organization' in text or 'organization_verification' in text:
        reason = 'Your organization must be verified. 请先在 OpenAI 平台完成组织验证。'
    elif 'insufficient_quota' in text or 'exceeded your current quota' in text:
        reason = 'insufficient_quota，请核对该组织的 API 额度。'
    elif 'billing_hard_limit_reached' in text or 'billing hard limit' in text:
        reason = 'Billing hard limit has been reached. 请检查组织账单上限。'
    elif 'model_not_found' in text or 'does not have access to model' in text:
        reason = '模型不存在或该项目没有模型访问权限。'
    elif 'content_policy_violation' in text or 'safety system' in text:
        reason = '请求未通过图像安全检查。'
    elif status in (401, 403):
        reason = '请核对官方来源密钥、组织验证和项目的图像接口权限。'
    elif status == 429:
        reason = '请核对官方 API 额度和速率限制。'
    elif 'mask' in text:
        reason = '请核对 mask 格式、透明通道和首图尺寸。'
    elif status in (400, 413, 415, 422):
        reason = '请核对模型、图片及请求参数。'
    else:
        reason = '请查看 OpenAI 项目的调用记录。'
    return ToolError('image_http' if status >= 400 else 'image_response', f'OpenAI 官方生图返回 HTTP {status}。' + reason)


def _gif_parameters(arguments):
    if arguments.get('model', MODELS[0]) not in MODELS:
        raise ToolError('arguments', 'GIF 仅支持 GPT Image 2.6 Flare 或 Sunburst。')
    if 'mask' in arguments or arguments.get('transparent'):
        raise ToolError('arguments', 'GIF 不能与 mask 或 transparent=true 同用。')
    frames = arguments.get('frame_count', 9)
    delay = arguments.get('frame_duration_ms', 200)
    if type(frames) is not int or not 2 <= frames <= 16:
        raise ToolError('arguments', 'frame_count 须为 2–16 的整数。')
    if type(delay) is not int or not 20 <= delay <= 2000:
        raise ToolError('arguments', 'frame_duration_ms 须为 20–2000 的整数。')
    try:
        from PIL import Image, GifImagePlugin  # noqa: F401  Check before a paid request.
    except ImportError:
        raise ToolError('image_type', 'GIF 校验需要本机安装 Pillow。') from None
    return {'frame_count': frames, 'frame_duration_ms': delay}


def _gif_info(raw):
    """Read actual canvas and timing, including delta frames, before publishing any bytes."""
    from PIL import Image
    if not raw.startswith((b'GIF87a', b'GIF89a')) or not raw.endswith(b';'):
        raise ToolError('image_response', '服务未返回完整 GIF，可能不支持动图。未保存或重试。')
    try:
        delays = []
        with Image.open(io.BytesIO(raw), formats=['GIF']) as animation:
            width, height = animation.size
            if not 0 < width * height <= 8294400:
                raise ValueError()
            for index in range(17):
                try:
                    animation.seek(index)
                except EOFError:
                    break
                if index >= 16 or animation.size != (width, height):
                    raise ValueError()
                animation.load()
                delays.append(animation.info.get('duration', 0))
        if len(delays) < 2:
            raise ValueError()
    except (OSError, ValueError, EOFError, SyntaxError, IndexError, Image.DecompressionBombError):
        raise ToolError('image_response', '未收到可解码的多帧 GIF，请核对来源支持和调用记录。') from None
    return {'width': width, 'height': height, 'frame_count': len(delays),
            'frame_duration_ms': delays[0] if len(set(delays)) == 1 else None,
            'frame_durations_ms': delays, 'total_duration_ms': sum(delays)}


def _gif_error(status, detail, official):
    # Classify known failures without echoing API keys, private URLs or prompts.
    text = detail.lower()
    label = 'OpenAI 官方' if official else '老张'
    prefix = f'{label} GIF 返回 HTTP {status}。'
    if 'gif' in text and any(word in text for word in ('access', 'preview', 'permission', 'enabled', 'allowlist')):
        reason = '请核对所选模型的 GIF 预览权限。'
    elif 'pixel' in text or 'size limit' in text:
        reason = '请核对 GIF 每帧尺寸、帧数和总像素限制。'
    elif any(word in text for word in ('gif', 'output_format', 'frame_count', 'frame_duration_ms')):
        reason = '接口拒绝 GIF 或动画参数，请核对来源支持、模型和帧参数。'
    elif official:
        return _openai_error(status, detail)
    elif status in (401, 403, 402, 429):
        reason = '请核对老张令牌权限、余额和额度。'
    else:
        reason = '请核对老张接口是否支持 GIF 及其调用记录。'
    return ToolError('image_http' if status >= 400 else 'image_response', prefix + reason)


def _read_http(opener, request, limit, timeout, *, gif=False):
    official = request.full_url in (OPENAI_ENDPOINT, OPENAI_EDIT_ENDPOINT) and request.get_method() == 'POST'
    try:
        with opener.open(request, timeout=timeout) as response:
            raw = response.read(limit + 1)
        if len(raw) > limit:
            raise ToolError('image_size', '图像服务回包过大，请查看供应商调用记录。')
        return raw
    except urllib.error.HTTPError as error:
        status = error.code
        with error:
            if gif or official or (request.full_url == EDIT_ENDPOINT and request.get_method() == 'POST'):
                try:
                    detail = error.read(8192).decode('utf-8', 'replace')
                except (OSError, http.client.HTTPException, ValueError):
                    detail = ''
                if gif:
                    raise _gif_error(status, detail, official) from None
                raise (_openai_error if official else _edit_error)(status, detail) from None
        raise ToolError('image_http', f'图像服务返回 HTTP {status}。可在老张 API 调用记录核对请求。') from None
    except (OSError, http.client.HTTPException, ValueError):
        service = 'OpenAI 官方' if official else '老张 API'
        raise ToolError('image_network', f'图像请求中断或超时，重试前请先核对{service}调用记录。') from None


def _generate(payload, key, references, mask=None, *, provider='laozhang'):
    if references:
        data, content_type = _multipart(payload, references, mask)
    else:
        data, content_type = json.dumps(payload, ensure_ascii=False).encode('utf-8'), 'application/json'
    endpoint = EDIT_ENDPOINT if references else ENDPOINT
    if provider == 'openai':
        endpoint = OPENAI_EDIT_ENDPOINT if references else OPENAI_ENDPOINT
    request = urllib.request.Request(endpoint, data=data,
                                     headers={'Content-Type': content_type, 'Authorization': 'Bearer ' + key,
                                              'Accept': 'application/json', 'User-Agent': 'ModelWorkbench/2.0'})
    # No retries or redirects on the authenticated paid request.
    gif = payload['output_format'] == 'gif'
    mime = 'image/gif' if gif else 'image/png'
    raw = _read_http(urllib.request.build_opener(web._NoRedirect()), request, MAX_JSON, 300, gif=gif)
    try:
        response = json.loads(raw)
        if gif and response.get('error'):
            raise _gif_error(200, raw[:8192].decode('utf-8', 'replace'), provider == 'openai')
        if provider == 'openai' and response.get('error'):
            raise _openai_error(200, raw[:8192].decode('utf-8', 'replace'))
        if references and response.get('error'):
            raise _edit_error(200, raw[:8192].decode('utf-8', 'replace'))
        images = response.get('data')
        if not isinstance(images, list) or len(images) != 1 or not isinstance(images[0], dict):
            raise ValueError()
        item = images[0]
        encoded = item.get('b64_json')
        if encoded:
            if not isinstance(encoded, str):
                raise ValueError()
            encoded = ''.join(encoded.split()).removeprefix(f'data:{mime};base64,')
            image = base64.b64decode(encoded + '=' * (-len(encoded) % 4), validate=True)
        elif isinstance(item.get('url'), str) and item['url']:
            # The CDN only sees an unauthenticated download, with DNS and redirects
            # checked by the same public HTTPS reader that MW uses for webpages.
            url, host = web._target(item.get('url'))
            deadline = time.monotonic() + 60
            opener = web._opener(web._addresses(host, deadline), deadline)
            image = _read_http(opener, urllib.request.Request(url, headers={'Accept': mime}), MAX_PNG, 60)
        else:
            raise ValueError()
    except (AttributeError, ValueError, binascii.Error):
        raise ToolError('image_response', '图像服务未返回可解析的单张图片。请核对供应商调用记录。') from None
    if len(image) > MAX_PNG:
        raise ToolError('image_size', '图像文件超过 40 MiB，请核对供应商调用记录。')
    if not gif and not plugin_preview.valid_png(image):
        raise ToolError('image_response', '图像服务未返回完整的 PNG。请核对供应商调用记录。')
    return image


def _publish(staged, target):
    if os.name == 'nt':
        staged.rename(target)  # Windows rename fails if the target already exists.
    else:
        os.link(staged, target)


def call(native, name, arguments):
    if name != 'laozhang_generate_image':
        raise ToolError('plugin_tool', '未知生图工具。')
    prompt = arguments['prompt'].strip()
    if not prompt:
        raise ToolError('arguments', 'prompt 不能为空。')
    output_format = arguments.get('output_format', 'png')
    if output_format not in ('png', 'gif'):
        raise ToolError('arguments', 'output_format 仅支持 png 或 gif。')
    gif = output_format == 'gif'
    if not gif and ('frame_count' in arguments or 'frame_duration_ms' in arguments):
        raise ToolError('arguments', '帧数和帧时长仅适用于 output_format=gif。')
    animation = _gif_parameters(arguments) if gif else {}
    size = arguments.get('size', 'auto' if gif else '1024x1024')
    if size != 'auto' or not (gif or 'mask' in arguments):
        if not re.fullmatch(r'[1-9][0-9]{0,3}x[1-9][0-9]{0,3}', size):
            raise ToolError('arguments', 'size 应写成宽x高，例如 1536x1024。')
        width, height = map(int, size.split('x'))
        if gif and (width % 16 or height % 16 or width * height > 8294400):
            raise ToolError('arguments', 'GIF 每帧宽高须为 16 的倍数且不超过 8294400 像素，或使用 auto。')
        if not gif and not _valid_size(width, height):
            raise ToolError('arguments', '尺寸须为 16 的倍数，单边 ≤3840，宽高比 ≤3:1，总像素 655360–8294400。')
    provider = arguments.get('provider', 'laozhang')
    if provider not in PROVIDER_MODELS:
        raise ToolError('arguments', 'provider 须为 laozhang 或 openai。')
    models = PROVIDER_MODELS[provider]
    model = arguments.get('model', models[0])
    if model not in models:
        raise ToolError('arguments', f'{provider} 不支持所选图像模型。')
    payload = {'model': model, 'prompt': prompt, 'size': size, 'quality': arguments.get('quality', 'medium'),
               'output_format': output_format, 'n': 1, **animation}
    if arguments.get('transparent'):
        payload['background'] = 'transparent'
    suffix = '.' + output_format
    requested = arguments.get('save_to', 'generated-images/' + uuid.uuid4().hex + suffix)
    target = native.path(requested, write=True)
    if target.suffix.lower() != suffix or not target.is_relative_to(native.workspace):
        raise ToolError('path', f'save_to 须为项目内新的 {suffix} 路径，扩展名须匹配 output_format。')
    if target.exists():
        raise ToolError('image_exists', '目标文件已存在，请换一个新路径。')
    references = _references(native, arguments.get('reference_images', []))
    mask = None
    if 'mask' in arguments:
        mask, (width, height) = _mask_upload(native, arguments['mask'], references)
        if 'size' not in arguments:
            payload['size'] = f'{width}x{height}' if _valid_size(width, height) else 'auto'
    key = _openai_key(native.data) if provider == 'openai' else _key(native.data)
    target.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(prefix='.mw-image-', suffix=suffix, dir=target.parent, delete=False)
    staged = Path(handle.name)
    try:
        with handle:
            image = _generate(payload, key, references, mask, provider=provider)
            info = _gif_info(image) if gif else {
                'width': int.from_bytes(image[16:20], 'big'), 'height': int.from_bytes(image[20:24], 'big')}
            handle.write(image)
        try:
            _publish(staged, target)
        except OSError:
            # A competing writer or a rename failure must not discard a
            # complete paid image. The staging file is already a valid image.
            target = staged
    finally:
        if target != staged:
            staged.unlink(missing_ok=True)
    result = {'saved': str(target), 'mime': 'image/' + output_format, 'model': model, 'bytes': len(image),
              'sha256': hashlib.sha256(image).hexdigest(), **info}
    if gif and (info['frame_count'] != animation['frame_count'] or any(
            abs(ms - animation['frame_duration_ms']) > 5 for ms in info['frame_durations_ms'])):
        result['warning'] = '实际帧数或帧时长与请求不一致，已保留服务返回的原始 GIF。'
    if provider == 'openai' or gif:
        result['provider'] = provider
    if target == staged:
        result['note'] = '目标路径在生成期间无法写入。完整文件已保存在同目录的 saved 路径。'
    if not gif and not native.toolbox_only and plugin_preview.image_capable(native.model):
        native.queue_image('image/png', base64.b64encode(image).decode('ascii'), target.name)
    return result
