"""Verify the deployed HTTPS remote; a model call requires explicit --model-smoke.

Evidence excludes credentials and existing conversation content. A synthetic smoke
chat is archived after success, never deleted. No mutations without that flag.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))
import remote_paths  # noqa: E402
import sys
import time
import urllib.error
import urllib.request
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import mw
from mobile_remote.publish_release import validate_release


def verify_release(get, here=Path(__file__).parent):
    status, raw, _ = get('release.json')
    assert status == 200 and len(raw) <= 65536, 'Release manifest unavailable or too large'
    release = validate_release(json.loads(raw))
    local = validate_release(json.loads((here / 'web/release.json').read_text(encoding='utf-8')))
    for key in ('version', 'version_code', 'web_version', 'apk', 'browser_apk', 'sha256', 'size'):
        assert release[key] == local[key], 'Published release differs from local manifest: ' + key
    local_apk = here / 'android/dist' / Path(release['apk']).name
    assert hashlib.sha256(local_apk.read_bytes()).hexdigest() == release['sha256'], 'Local release APK differs'
    checked = []
    for path in (release['apk'], release['browser_apk']):
        status, raw, _ = get(path)
        assert status == 200 and len(raw) == release['size'] and hashlib.sha256(raw).hexdigest() == release['sha256'], 'Published APK differs: ' + path
        checked.append(path)
    return {'version': release['version'], 'web_version': release['web_version'], 'status': 200,
            'bytes': release['size'], 'sha256': release['sha256'], 'checked_urls': checked}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--url', default='https://remote.example.invalid/mw/')
    parser.add_argument('--state-dir', type=Path, default=remote_paths.state_dir())
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--model-smoke', action='store_true')
    args = parser.parse_args()
    token = (args.state_dir / 'access-token.txt').read_text().strip()
    opener = urllib.request.build_opener(mw._NoRedirect())
    evidence = {'at': time.time(), 'url': args.url, 'checks': {}, 'model_smoke_requested': args.model_smoke}

    def get(path, auth=False, body=None, request_id=None):
        headers = {'Authorization': 'Bearer ' + token} if auth else {}
        payload = None
        if body is not None:
            headers.update({'Content-Type': 'application/json', 'X-Request-ID': request_id or uuid.uuid4().hex})
            payload = json.dumps(body, ensure_ascii=False).encode()
        request = urllib.request.Request(path if path.startswith('https://') else args.url + path, headers=headers, data=payload)
        try:
            with opener.open(request, timeout=155) as response:
                return response.status, response.read(), dict(response.headers)
        except urllib.error.HTTPError as e:
            return e.code, e.read(), dict(e.headers)

    def api(path, body=None, request_id=None):
        status, raw, _ = get(path, True, body, request_id)
        value = json.loads(raw)
        if status != 200:
            raise RuntimeError('Remote API failed: ' + str(status) + ' ' + str(value.get('code', 'unknown')))
        return value

    try:
        status, raw, _ = get('')
        assert status == 200 and 'MW 遥控'.encode() in raw
        evidence['checks']['public_shell'] = status
        status, _, _ = get('api/bootstrap')
        assert status == 401
        evidence['checks']['unauthenticated_denied'] = status
        boot = api('api/bootstrap')
        assert not any(set(p) & {'auth', 'headers', 'options', 'base_url', 'has_key'} for p in boot['providers'])
        evidence['checks']['bootstrap'] = {'version': boot['version'], 'providers': len(boot['providers']), 'projects': len(boot['projects']), 'sensitive_config_fields': False}
        recent = api('api/chats/recent?limit=2')
        evidence['checks']['existing_chat_list'] = len(recent['chats'])
        if recent['chats']:
            chat = api('api/chat?id=' + recent['chats'][0]['id'])
            evidence['checks']['existing_messages_read'] = len(chat['chat'].get('messages', []))
        status, _, _ = get('api/providers', True, {})
        assert status == 404
        evidence['checks']['settings_route_denied'] = status
        evidence['checks']['apk_download'] = verify_release(get)
        if args.model_smoke:
            provider = next(p for p in boot['providers'] if p['id'] == 'deepseek' and p['configured'])
            project = next(p for p in boot['projects'] if p['name'] == 'ModelWorkbench')
            chat = api('api/chats', {'project_id': project['id'], 'provider': provider['id'], 'model': 'deepseek-flash', 'title': '手机遥控连通测试'})['chat']
            evidence['smoke_chat_id'] = chat['id']
            body = {'chat_id': chat['id'], 'provider': provider['id'], 'model': 'deepseek-flash', 'mode': 'chat',
                    'text': '这是手机遥控链路连通测试。请仅回复 MW_REMOTE_OK，不调用工具。'}
            identity = uuid.uuid4().hex
            run = api('api/send', body, identity)
            duplicate = api('api/send', body, identity)
            assert run['run_id'] == duplicate['run_id']
            deadline = time.monotonic() + 180
            after = 0
            while time.monotonic() < deadline:
                update = api('api/run?id=' + run['run_id'] + '&after=' + str(after))
                after = update['next']
                if update['status'] != 'running':
                    assert update['status'] == 'complete', update['status']
                    break
                time.sleep(1)
            else:
                raise RuntimeError('Smoke timed out; check the retained smoke chat, no automatic resubmit.')
            saved = api('api/chat?id=' + chat['id'])['chat']
            users = [m for m in saved['messages'] if m['role'] == 'user']
            replies = [m for m in saved['messages'] if m['role'] == 'assistant']
            assert len(users) == 1 and replies[-1]['content'].strip() == 'MW_REMOTE_OK'
            local = mw.Client(mw.default_data_dir(), autostart=False)
            same = local.get('/api/chat', {'id': chat['id']})['chat']
            assert same['messages'] == saved['messages']
            local.post('/api/chat/update', {'id': chat['id'], 'archived': True})
            evidence['checks']['model_smoke'] = {'provider': 'deepseek', 'model': 'deepseek-flash', 'mode': 'chat',
                                               'result': 'MW_REMOTE_OK', 'user_messages': len(users), 'duplicate_prevented': True,
                                               'desktop_and_remote_equal': True, 'test_chat_archived': True}
        evidence['passed'] = True
    finally:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(evidence, indent=2, ensure_ascii=False), encoding='utf-8')
    print(json.dumps(evidence, ensure_ascii=True))


if __name__ == '__main__':
    main()
