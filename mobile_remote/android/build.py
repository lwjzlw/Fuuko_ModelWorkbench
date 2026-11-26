"""Build the independent MW Remote APK with the existing local Android SDK.

No Gradle, downloads, LocalChat files, production MW store, or API credentials.
The private signing key is generated once; subsequent builds reuse it so Android
can install updates without losing the app's own settings and cache.
"""
from __future__ import annotations

import argparse
import csv
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import tempfile
import zipfile
import xml.etree.ElementTree as ET

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parents[1]
import sys  # noqa: E402
sys.path.insert(0, str(HERE.parent))
import remote_paths  # noqa: E402


def manifest_version(path):
    """The packaged manifest is the single source of the release identity."""
    manifest = ET.parse(path).getroot()
    android = '{http://schemas.android.com/apk/res/android}'
    version = manifest.get(android + 'versionName', '')
    code = manifest.get(android + 'versionCode', '')
    if (manifest.get('package') != 'com.example.mwremote' or
            not re.fullmatch(r'\d+\.\d+\.\d+', version) or
            not re.fullmatch(r'[1-9]\d*', code) or int(code) > 2147483647):
        raise ValueError('Invalid APK package or version in AndroidManifest.xml.')
    return version, int(code)


def require_new_apk(output):
    if output.exists():
        raise FileExistsError('APK already exists; preserve it and increment versionName and '
                              'versionCode in AndroidManifest.xml before building a new release: ' + str(output))


def run(args, *, env=None, cwd=None):
    result = subprocess.run([str(a) for a in args], env=env, cwd=cwd,
                            text=True, encoding='utf-8', errors='replace',
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            check=False)
    if result.returncode:
        raise RuntimeError(f'{Path(str(args[0])).name} failed ({result.returncode}):\n{result.stdout}')
    return result.stdout.strip()


def secure_signing_dir(path):
    path.mkdir(parents=True, exist_ok=True)
    if os.name == 'nt':
        user = run(['whoami', '/user', '/fo', 'csv', '/nh'])
        sid = next(csv.reader(io.StringIO(user)))[1]
        if not sid.startswith('S-1-'):
            raise RuntimeError('Cannot identify the current Windows user SID.')
        run(['icacls', path, '/inheritance:r', '/grant:r',
             f'*{sid}:(OI)(CI)F', '*S-1-5-18:(OI)(CI)F', '*S-1-5-32-544:(OI)(CI)F'])
    else:
        path.chmod(0o700)


def signing_key(path, jdk, env):
    secure_signing_dir(path)
    key = path / 'mw-remote.p12'
    password_file = path / 'password.txt'
    if key.exists() != password_file.exists():
        raise RuntimeError('Signing key and password file are incomplete; preserve both and repair manually.')
    if not key.exists():
        password = secrets.token_urlsafe(48)
        password_file.write_text(password + '\n', encoding='ascii')
        if os.name != 'nt':
            password_file.chmod(0o600)
        key_env = dict(env, MW_ANDROID_SIGN_PASSWORD=password)
        run([jdk / 'bin/keytool.exe', '-genkeypair', '-keystore', key,
             '-storetype', 'PKCS12', '-alias', 'mw-remote', '-keyalg', 'RSA',
             '-keysize', '3072', '-validity', '3650',
             '-dname', 'CN=MW Remote, O=Personal, C=CN',
             '-storepass:env', 'MW_ANDROID_SIGN_PASSWORD', '-noprompt'], env=key_env)
    return key, password_file


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sdk', type=Path, default=remote_paths.android_sdk())
    parser.add_argument('--jdk', type=Path, default=remote_paths.android_jdk())
    parser.add_argument('--signing-dir', type=Path, default=remote_paths.signing_dir())
    parser.add_argument('--work-dir', type=Path, default=PROJECT / 'work/mobile-viewer-20261116/android')
    args = parser.parse_args()
    version, version_code = manifest_version(HERE / 'AndroidManifest.xml')
    dist = HERE / 'dist'
    output = dist / f'mw-remote-{version}.apk'
    require_new_apk(output)
    sdk, jdk = args.sdk.resolve(), args.jdk.resolve()
    tools = sdk / 'build-tools/34.0.0'
    android = sdk / 'platforms/android-34/android.jar'
    required = [android, jdk / 'bin/javac.exe', tools / 'aapt2.exe',
                tools / 'lib/d8.jar', tools / 'lib/apksigner.jar', tools / 'zipalign.exe']
    for path in required:
        if not path.is_file():
            raise RuntimeError(f'Missing build tool: {path}')
    env = dict(os.environ, JAVA_HOME=str(jdk))
    key, password = signing_key(args.signing_dir.resolve(), jdk, env)
    args.work_dir.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix='build-', dir=args.work_dir.resolve()))
    generated, classes, dex = (work / name for name in ('generated', 'classes', 'dex'))
    for directory in (generated, classes, dex):
        directory.mkdir()
    compiled = work / 'resources.zip'
    unsigned = work / 'unsigned.apk'
    run([tools / 'aapt2.exe', 'compile', '--dir', HERE / 'res', '-o', compiled], env=env)
    run([tools / 'aapt2.exe', 'link', '-o', unsigned, '-I', android,
         '--manifest', HERE / 'AndroidManifest.xml', '--java', generated,
         '--min-sdk-version', '26', '--target-sdk-version', '34', compiled], env=env)
    sources = sorted((HERE / 'src').rglob('*.java')) + sorted(generated.rglob('*.java'))
    compile_output = run([jdk / 'bin/javac.exe', '-J-Dfile.encoding=UTF-8', '-J-Duser.language=en',
                         '-encoding', 'UTF-8', '--release', '8', '-classpath', android,
                         '-d', classes, *sources], env=env)
    (work / 'javac.txt').write_text(compile_output + '\n', encoding='utf-8')
    classes_jar = work / 'classes.jar'
    with zipfile.ZipFile(classes_jar, 'w', zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(classes.rglob('*.class')):
            archive.write(path, path.relative_to(classes).as_posix())
    run([jdk / 'bin/java.exe', '-cp', tools / 'lib/d8.jar', 'com.android.tools.r8.D8',
         '--lib', android, '--min-api', '26', '--output', dex, classes_jar], env=env)
    with zipfile.ZipFile(unsigned, 'a', zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(dex.glob('*.dex')):
            archive.write(path, path.name)
    aligned = work / 'aligned.apk'
    run([tools / 'zipalign.exe', '-p', '4', unsigned, aligned], env=env)
    signed = work / output.name
    signer = [jdk / 'bin/java.exe', '-jar', tools / 'lib/apksigner.jar']
    run([*signer, 'sign', '--ks', key, '--ks-key-alias', 'mw-remote',
         '--ks-pass', f'file:{password}', '--out', signed, aligned], env=env)
    verification = run([*signer, 'verify', '--verbose', '--print-certs', signed], env=env)
    run([tools / 'zipalign.exe', '-c', '-v', '4', signed], env=env)
    manifest = run([tools / 'aapt.exe', 'dump', 'badging', signed], env=env)
    if "package: name='com.example.mwremote'" not in manifest or "application-label:'MW 遥控'" not in manifest:
        raise RuntimeError('APK identity verification failed.')
    if f"versionCode='{version_code}'" not in manifest or f"versionName='{version}'" not in manifest:
        raise RuntimeError('APK version verification failed.')
    if "sdkVersion:'26'" not in manifest or "targetSdkVersion:'34'" not in manifest:
        raise RuntimeError('APK SDK verification failed.')
    permissions = [line for line in manifest.splitlines() if line.startswith('uses-permission:')]
    expected_permissions = {'android.permission.INTERNET', 'android.permission.REQUEST_INSTALL_PACKAGES',
                            'android.permission.POST_NOTIFICATIONS', 'android.permission.FOREGROUND_SERVICE',
                            'android.permission.FOREGROUND_SERVICE_DATA_SYNC'}
    if len(permissions) != len(expected_permissions) or any(f"uses-permission: name='{name}'" not in permissions for name in expected_permissions):
        raise RuntimeError('Unexpected APK permissions.')
    dist.mkdir(exist_ok=True)
    # Exclusive creation also protects a release created while compilation was running.
    with signed.open('rb') as source, output.open('xb') as destination:
        shutil.copyfileobj(source, destination)
    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    metadata = {
        'version': version, 'version_code': version_code, 'package': 'com.example.mwremote',
        'built_at': datetime.now(timezone.utc).isoformat(),
        'apk': output.name, 'bytes': output.stat().st_size, 'sha256': digest,
        'min_sdk': 26, 'target_sdk': 34,
        'start_url': 'https://remote.example.invalid/mw/',
        'permissions': sorted(expected_permissions),
        'sdk': str(sdk), 'jdk': str(jdk),
        'signing_key': str(key),
        'verification': verification.splitlines(),
        'source_sha256': {
            str(p.relative_to(HERE)).replace('\\', '/'): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted([HERE / 'AndroidManifest.xml', HERE / 'build.py', *sources,
                             *((HERE / 'res').rglob('*.xml'))])
            if p.is_relative_to(HERE)
        },
        'limitations': ['Not installed or tested on a physical Android device.'],
    }
    (dist / 'build.json').write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    (work / 'apk-badging.txt').write_text(manifest + '\n', encoding='utf-8')
    (work / 'apk-signature.txt').write_text(verification + '\n', encoding='utf-8')
    print(json.dumps({'apk': str(output), 'bytes': metadata['bytes'], 'sha256': digest,
                      'work': str(work), 'signature_verified': True, 'alignment_verified': True}, ensure_ascii=False))


if __name__ == '__main__':
    main()
