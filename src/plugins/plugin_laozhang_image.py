"""Generate one paid PNG with a local tool credential, independent of the chat provider."""
from __future__ import annotations

import base64
import binascii
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import tempfile
import time
import urllib.error
import urllib.request
import uuid

import local_settings
import plugin_preview
from ai_platform_bridge import load_platform
load_platform()
from ai_platform.contracts.tools import ToolError
from ai_platform.tools import services, web

ENDPOINT = 'https://api.laozhang.ai/v1/images/generations'
MODELS = ['gpt-image-2.6-flare', 'gpt-image-2.6-sunburst']
MAX_PNG = 40 * 1024 * 1024
MAX_JSON = 4 * ((MAX_PNG + 2) // 3) + 1024 * 1024
SPECS = {'laozhang_image': [{
    'name': 'laozhang_generate_image',
    'description': '老张 API 文生图。向服务发送提示词并生成一张 PNG，返回项目内 saved 路径和实际尺寸。费用按令牌分组结算。',
    'parameters': {'type': 'object', 'additionalProperties': False, 'required': ['prompt'], 'properties': {
        'prompt': {'type': 'string', 'description': '画面内容、风格、构图或需要嵌入图片的文字。'},
        'model': {'type': 'string', 'enum': MODELS, 'description': '默认使用 Flare。'},
        'size': {'type': 'string', 'description': '默认 1024x1024。也可用 1536x1024、1024x1536、2048x2048、3840x2160 或符合要求的自定义宽高。'},
        'quality': {'type': 'string', 'enum': ['low', 'medium', 'high'], 'description': '默认 medium。'},
        'transparent': {'type': 'boolean', 'description': '是否要求透明背景，默认 false。'},
        'save_to': {'type': 'string', 'description': '可选，项目内新的 .png 路径；默认存入 generated-images/。'},
    }},
}]}


def _credential_path(data_dir):
    return services._safe_path(local_settings.tool_services_dir(data_dir).absolute() / 'credentials' / 'laozhang-image.dpapi')


def configured(data_dir):
    try:
        return _credential_path(data_dir).is_file()
    except (OSError, ToolError):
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


def _read_http(opener, request, limit, timeout):
    try:
        with opener.open(request, timeout=timeout) as response:
            raw = response.read(limit + 1)
        if len(raw) > limit:
            raise ToolError('image_size', '图像服务回包过大，请查看供应商调用记录。')
        return raw
    except urllib.error.HTTPError as error:
        status = error.code
        error.close()
        raise ToolError('image_http', f'图像服务返回 HTTP {status}。可在老张 API 调用记录核对请求。') from None
    except (OSError, http.client.HTTPException, ValueError):
        raise ToolError('image_network', '图像请求中断或超时，重试前请先核对老张 API 调用记录。') from None


def _generate(payload, key):
    request = urllib.request.Request(ENDPOINT, data=json.dumps(payload, ensure_ascii=False).encode('utf-8'),
                                     headers={'Content-Type': 'application/json', 'Authorization': 'Bearer ' + key,
                                              'Accept': 'application/json', 'User-Agent': 'ModelWorkbench/2.0'})
    # No retries or redirects on the authenticated paid request.
    raw = _read_http(urllib.request.build_opener(web._NoRedirect()), request, MAX_JSON, 300)
    try:
        images = json.loads(raw).get('data')
        if not isinstance(images, list) or len(images) != 1 or not isinstance(images[0], dict):
            raise ValueError()
        item = images[0]
        encoded = item.get('b64_json')
        if encoded:
            if not isinstance(encoded, str):
                raise ValueError()
            encoded = ''.join(encoded.split()).removeprefix('data:image/png;base64,')
            image = base64.b64decode(encoded + '=' * (-len(encoded) % 4), validate=True)
        elif isinstance(item.get('url'), str) and item['url']:
            # The CDN only sees an unauthenticated download, with DNS and redirects
            # checked by the same public HTTPS reader that MW uses for webpages.
            url, host = web._target(item.get('url'))
            deadline = time.monotonic() + 60
            opener = web._opener(web._addresses(host, deadline), deadline)
            image = _read_http(opener, urllib.request.Request(url, headers={'Accept': 'image/png'}), MAX_PNG, 60)
        else:
            raise ValueError()
    except (AttributeError, ValueError, binascii.Error):
        raise ToolError('image_response', '图像服务未返回可解析的单张图片。请核对供应商调用记录。') from None
    if len(image) > MAX_PNG or not plugin_preview.valid_png(image):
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
    size = arguments.get('size', '1024x1024')
    if not re.fullmatch(r'[1-9][0-9]{0,3}x[1-9][0-9]{0,3}', size):
        raise ToolError('arguments', 'size 应写成宽x高，例如 1536x1024。')
    width, height = map(int, size.split('x'))
    if (width % 16 or height % 16 or max(width, height) > 3840 or max(width, height) > 3 * min(width, height)
            or not 655360 <= width * height <= 8294400):
        raise ToolError('arguments', '尺寸须为 16 的倍数，单边 ≤3840，宽高比 ≤3:1，总像素 655360–8294400。')
    model = arguments.get('model', MODELS[0])
    payload = {'model': model, 'prompt': prompt, 'size': size, 'quality': arguments.get('quality', 'medium'),
               'output_format': 'png', 'n': 1}
    if arguments.get('transparent'):
        payload['background'] = 'transparent'
    requested = arguments.get('save_to', 'generated-images/' + uuid.uuid4().hex + '.png')
    target = native.path(requested, write=True)
    if target.suffix.lower() != '.png' or not target.is_relative_to(native.workspace):
        raise ToolError('path', 'save_to 须为当前项目内的新 PNG 路径。')
    if target.exists():
        raise ToolError('image_exists', '目标文件已存在，请换一个新路径。')
    key = _key(native.data)
    target.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(prefix='.mw-image-', suffix='.png', dir=target.parent, delete=False)
    staged = Path(handle.name)
    try:
        with handle:
            image = _generate(payload, key)
            handle.write(image)
        try:
            _publish(staged, target)
        except OSError:
            # A competing writer or a rename failure must not discard a
            # complete paid image. The staging file is already a valid PNG.
            target = staged
    finally:
        if target != staged:
            staged.unlink(missing_ok=True)
    result = {'saved': str(target), 'mime': 'image/png', 'model': model, 'bytes': len(image),
              'sha256': hashlib.sha256(image).hexdigest(),
              'width': int.from_bytes(image[16:20], 'big'), 'height': int.from_bytes(image[20:24], 'big')}
    if target == staged:
        result['note'] = '目标路径在生成期间无法写入。完整 PNG 已保存在同目录的 saved 路径。'
    if not native.toolbox_only and plugin_preview.image_capable(native.model):
        native.queue_image('image/png', base64.b64encode(image).decode('ascii'), target.name)
    return result
