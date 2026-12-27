"""Receive a sealed mobile session on the paired PC. No model calls or background polling."""
import base64
import hashlib
import hmac
import json
import re
import urllib.error
import urllib.request

LIMIT = 32 * 1024**2 + 28


def _base():
    """Same DNS-only binding as the public Android app. Never infer an endpoint from SSH."""
    from mobile_remote.remote_paths import _setting
    value = _setting('remote_inbox_host')
    if not value:
        raise ValueError('尚未启用暂存。请在 local_settings.json 设置 remote_inbox_host，或在电脑在线时直接迁移。')
    labels = value.lower().split('.')
    if (not value.isascii() or len(value) > 253 or len(labels) < 2
            or not re.fullmatch('[a-z]{2,63}', labels[-1])
            or labels[-1] in ('invalid', 'localhost', 'example')
            or value.lower() == 'appassets.androidplatform.net'
            or any(label.startswith('xn--') or not re.fullmatch('[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label)
                   for label in labels)):
        raise ValueError('remote_inbox_host 只填写与手机绑定的域名，不含协议、端口、路径或账号。')
    return 'https://' + value.lower() + '/mw/inbox/'


def _secret():
    from mobile_remote.remote_paths import state_dir
    _base()
    try:
        token = (state_dir()/'access-token.txt').read_bytes().strip()
    except OSError:
        raise ValueError('请先启动 Workstation 网关并完成手机配对。') from None
    if len(token) < 32:
        raise ValueError('请先完成手机连接配对。')
    return token


def derive(token, purpose):
    return hmac.digest(token, b'mw-session-1/' + purpose, 'sha256')


def auth(token):
    return base64.b64encode(derive(token, b'mailbox')).decode('ascii')


def verifier():
    return hashlib.sha256(auth(_secret()).encode()).hexdigest()


def check_id(key):
    if not isinstance(key, str) or not re.fullmatch('[0-9a-f]{64}', key):
        raise ValueError('无效的接续编号。')
    return key


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _request(token, path, method='GET'):
    req = urllib.request.Request(_base() + path, method=method, headers={
        'Authorization': 'Bearer ' + auth(token), 'Cache-Control': 'no-store'})
    try:
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=45) as r:
            data = r.read(LIMIT + 1)
            if r.status != 200 or len(data) > LIMIT:
                raise ValueError('暂存内容大小异常。')
            return data
    except urllib.error.HTTPError as e:
        e.close()
        raise ValueError({401:'请核对手机配对与站点设置。',404:'会话已领取、过期或站点尚未启用暂存。'}.get(
            e.code, '自建站点暂时不可用。')) from None
    except OSError:
        raise ValueError('无法连接自建站点，请稍后重试。') from None


def list_staged():
    items = json.loads(_request(_secret(), 'list'))['items']
    return {'ok': True, 'items': [
        {'id': check_id(i['id']), 'created': int(i['created']), 'size': int(i['size'])} for i in items]}


def unseal(token, key, data):
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.exceptions import InvalidTag
    except ImportError:
        raise ValueError('领取暂存包需要 cryptography。请在运行 MW 的 Python 环境执行 python -m pip install -r mobile_remote/requirements.txt 后重试。') from None
    aad = check_id(key).encode()
    try:
        raw = AESGCM(derive(token, b'content')).decrypt(data[:12], data[12:], aad)
        packet = json.loads(raw)
        if packet.get('id') == key and packet.get('origin') == 'mobile' and packet.get('version') == 1:
            return packet
    except (ValueError, AttributeError, InvalidTag):
        pass
    raise ValueError('会话包校验失败，请检查配对并从手机重新暂存。')


def fetch_staged(key):
    token = _secret()
    return unseal(token, key, _request(token, check_id(key)))


def acknowledge(key):
    if json.loads(_request(_secret(), check_id(key), 'DELETE')).get('ok') is not True:
        raise ValueError('暂存包尚未移除。')


def write_verifier():
    from mobile_remote.remote_paths import state_dir
    _base()
    value = verifier()
    path = state_dir() / 'inbox-verifier.sha256'
    try:
        with path.open('x', encoding='ascii') as handle:
            handle.write(value + '\n')
    except FileExistsError:
        raise ValueError('校验文件已存在。需要更新时先备份并移开旧文件。') from None
    except OSError:
        raise ValueError('无法写入网关状态目录。') from None


if __name__ == '__main__':
    import sys
    if sys.argv[1:] != ['--write-verifier']:
        raise SystemExit('python -m mobile_remote.inbox --write-verifier')
    try:
        write_verifier()
    except ValueError as error:
        raise SystemExit(str(error)) from None
    print('已在网关状态目录生成 inbox-verifier.sha256。只将此校验文件安全传给暂存服务。')
