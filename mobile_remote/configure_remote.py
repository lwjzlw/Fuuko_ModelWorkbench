"""Point the phone remote (MW 遥控) of this release at your own server and app id.

The release ships with neutral placeholders:
    remote.example.invalid     public HTTPS host that serves the phone UI under /mw/ and proxies /mw/api/
    download.example.invalid   host whose /mw-download/ serves the APK to browsers (often your main domain)
    com.example.mwremote       Android application id (also the Java package)
    mw-remote-server           SSH Host alias (in ~/.ssh/config) of that server, for the reverse tunnel

Usage (run once, from anywhere):
    python mobile_remote/configure_remote.py --host remote.mydomain.com --app-id com.mydomain.mwremote \
        [--download-host mydomain.com] [--ssh-host myserver] [--check]

--check only lists what would change. The SSH host goes into the workbench local_settings.json
(remote_ssh_host); it is not written into code. Running it again after the placeholders are gone stops
without changing anything.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PLACEHOLDERS = {'host': 'remote.example.invalid', 'download_host': 'download.example.invalid',
                'app_id': 'com.example.mwremote'}
TEXT_SUFFIXES = {'.py', '.java', '.xml', '.json', '.js', '.cjs', '.html', '.md', '.conf', '.ps1', '.cmd', '.txt', '.webmanifest'}
HOST = re.compile(r'^(?=.{4,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$')
APP_ID = re.compile(r'^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*){1,7}$')
SSH_HOST = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$')


def targets():
    me = Path(__file__).resolve()  # never rewrite this script's own placeholder table
    files = [p for p in HERE.rglob('*') if p.is_file() and p.suffix.lower() in TEXT_SUFFIXES
             and '__pycache__' not in p.parts and p.resolve() != me]
    for directory in ('assets', 'src'):
        files += [p for p in (ROOT / 'mobile_local' / directory).rglob('*')
                  if p.is_file() and p.suffix in ('.py', '.sh', '.java')]
    tests = ROOT / 'tests'
    if tests.is_dir():
        files += [p for p in tests.iterdir() if p.is_file() and (p.name.startswith(('test_mobile_', 'mobile_')))]
    return sorted(set(files))


def main(argv=None):
    parser = argparse.ArgumentParser(description='Configure the phone remote for your server (rewrites placeholders).')
    parser.add_argument('--host', required=True, help='public HTTPS host of the phone UI, e.g. remote.mydomain.com')
    parser.add_argument('--download-host', help='host serving /mw-download/ (default: same as --host)')
    parser.add_argument('--app-id', required=True, help='Android application id, e.g. com.mydomain.mwremote')
    parser.add_argument('--signer-sha256', help='SHA256 of your public signing certificate, required for APK builds')
    parser.add_argument('--ssh-host', help='SSH Host alias of the server, saved as remote_ssh_host in local_settings.json')
    parser.add_argument('--check', action='store_true', help='only report what would change')
    args = parser.parse_args(argv)
    values = {'host': args.host.lower(), 'download_host': (args.download_host or args.host).lower(), 'app_id': args.app_id}
    for key, pattern in (('host', HOST), ('download_host', HOST), ('app_id', APP_ID)):
        if not pattern.match(values[key]) or values[key].endswith('.invalid'):
            parser.error(f'invalid {key}: {values[key]}')
    if args.ssh_host and not SSH_HOST.match(args.ssh_host):
        parser.error('invalid --ssh-host')
    if args.app_id in ('com.example.mwlocal', PLACEHOLDERS['app_id']):
        parser.error('choose your own application id, distinct from the local Java library')
    replacements = [(PLACEHOLDERS[k], values[k]) for k in ('app_id', 'host', 'download_host')]
    replacements.insert(1, (PLACEHOLDERS['app_id'].replace('.', '/'), values['app_id'].replace('.', '/')))
    # setup.sh creates the Ubuntu guest account "mw". It is unrelated to the developer's host login.
    guest_home = PurePosixPath('/home') / 'mw'
    replacements.append(('@TERMUX_GUEST_HOME@', str(guest_home)))
    if args.signer_sha256 is not None:
        signer = args.signer_sha256.replace(':', '').lower()
        if not re.fullmatch('[0-9a-f]{64}', signer):
            parser.error('invalid --signer-sha256')
        replacements.append(('ANDROID_CERTIFICATE_SHA256', signer))
    changed = []
    for path in targets():
        text = path.read_text(encoding='utf-8')
        new = text
        for old, value in replacements:
            new = new.replace(old, value)
        if new != text:
            changed.append((path, new))
    source = HERE / 'android' / 'src' / Path(*PLACEHOLDERS['app_id'].split('.'))
    destination = HERE / 'android' / 'src' / Path(*values['app_id'].split('.'))
    if not changed and not source.is_dir():
        print('Nothing to change: the placeholders are already replaced.')
        return 0
    for path, _ in changed:
        print('update', path.relative_to(ROOT).as_posix())
    if source.is_dir():
        print('move  ', source.relative_to(ROOT).as_posix(), '->', destination.relative_to(ROOT).as_posix())
    if args.ssh_host:
        print('local_settings.json: remote_ssh_host =', args.ssh_host)
    if args.check:
        return 0
    for path, new in changed:
        path.write_text(new, encoding='utf-8', newline='')
    if source.is_dir() and source != destination:
        if destination.exists():
            raise SystemExit('Target Java package folder already exists: ' + str(destination))
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(destination))
        for parent in list(source.parents)[:len(PLACEHOLDERS['app_id'].split('.')) - 1]:
            if parent.is_dir() and not any(parent.iterdir()):
                parent.rmdir()
    if args.ssh_host:
        settings_file = ROOT / 'local_settings.json'
        raw = settings_file.read_bytes() if settings_file.exists() else b''
        bom = raw.startswith(b'\xef\xbb\xbf')
        settings = json.loads(raw.decode('utf-8-sig')) if raw.strip() else {}
        settings['remote_ssh_host'] = args.ssh_host
        settings_file.write_bytes((b'\xef\xbb\xbf' if bom else b'') +
                                  (json.dumps(settings, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))
    print('Done. Next: build the APK (mobile_remote/android/build.py), publish (publish_release.py), deploy the web UI.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
