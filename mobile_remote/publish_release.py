"""Generate the public release metadata from a verified local APK build receipt."""
from datetime import datetime, timezone
import argparse
import hashlib
import json
from pathlib import Path
import re

HERE = Path(__file__).resolve().parent


VERSION = r'\d+\.\d+\.\d+'


def validate_release(release):
    """Validate paths before a verifier follows an untrusted release pointer."""
    for key in ('version', 'web_version'):
        if not isinstance(release.get(key), str) or not re.fullmatch(VERSION, release[key]):
            raise ValueError('Invalid release version: ' + key)
    expected = 'mw-remote-' + release['version'] + '.apk'
    if (release.get('apk') != 'download/' + expected or
            release.get('browser_apk') != 'https://download.example.invalid/mw-download/' + expected):
        raise ValueError('Invalid APK download path')
    if (type(release.get('version_code')) is not int or release['version_code'] < 1 or
            type(release.get('size')) is not int or not 0 < release['size'] <= 64 * 1024 * 1024 or
            not isinstance(release.get('sha256'), str) or not re.fullmatch(r'[0-9a-f]{64}', release['sha256'])):
        raise ValueError('Invalid APK integrity metadata')
    return release


def build_release(build_path, app_path, notes_path):
    build = json.loads(build_path.read_text(encoding='utf-8'))
    apk = build_path.parent / build['apk']
    if (not re.fullmatch(r'mw-remote-' + VERSION + r'\.apk', build['apk']) or
            apk.resolve().parent != build_path.parent.resolve() or not apk.is_file()):
        raise ValueError('Invalid built APK path')
    raw = apk.read_bytes()
    if len(raw) != build['bytes'] or hashlib.sha256(raw).hexdigest() != build['sha256']:
        raise ValueError('APK changed since signing verification')
    match = re.search(r'''\bconst\s+WEB_VERSION\s*=\s*(['"])(\d+\.\d+\.\d+)\1\s*;''', app_path.read_text(encoding='utf-8'))
    if not match:
        raise ValueError('Cannot read WEB_VERSION from the actual app')
    web_version = match[2]
    notes = json.loads(notes_path.read_text(encoding='utf-8'))
    if notes.get('web_version') != web_version or notes.get('apk_version') != build['version']:
        raise ValueError('Release notes must describe the current web and APK versions')
    lines = notes.get('notes')
    if not isinstance(lines, list) or not 1 <= len(lines) <= 20 or any(not isinstance(s, str) or not 1 <= len(s.strip()) <= 500 for s in lines):
        raise ValueError('Release notes must contain 1 to 20 short text entries')
    release = {'version': build['version'], 'version_code': build['version_code'], 'web_version': web_version,
               'apk': 'download/' + apk.name, 'browser_apk': 'https://download.example.invalid/mw-download/' + apk.name,
               'sha256': build['sha256'], 'size': len(raw), 'published_at': datetime.now(timezone.utc).isoformat(),
               'notes': lines}
    return validate_release(release)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--build', type=Path, default=HERE / 'android/dist/build.json')
    parser.add_argument('--app', type=Path, default=HERE / 'web/app.js')
    parser.add_argument('--notes', type=Path, default=HERE / 'release-notes.json')
    parser.add_argument('--output', type=Path, default=HERE / 'web/release.json')
    args = parser.parse_args()
    release = build_release(args.build, args.app, args.notes)
    temporary = args.output.with_name(args.output.name + '.tmp')
    temporary.write_text(json.dumps(release, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(args.output)
    print(json.dumps(release, ensure_ascii=True))


if __name__ == '__main__':
    main()
