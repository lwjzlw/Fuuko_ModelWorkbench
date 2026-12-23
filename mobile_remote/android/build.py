"""Build MW 工作台 (remote and on-device workspaces) with the existing local Android SDK.

No Gradle, downloads, LocalChat files, production MW store, or API credentials.
Require the original remote signing pair so installed clients can upgrade in place.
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
import shutil
import subprocess
import tempfile
import zipfile
import xml.etree.ElementTree as ET

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parents[1]
LOCAL = PROJECT / 'mobile_local'
import sys  # noqa: E402
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(HERE.parent))
import remote_paths  # noqa: E402
from mobile_local.build import web_assets  # noqa: E402


# SHA-256 of the public signing certificate used by your own Android releases.
SIGNER_SHA256 = 'ANDROID_CERTIFICATE_SHA256'
PERMISSIONS = {'android.permission.INTERNET', 'android.permission.REQUEST_INSTALL_PACKAGES',
               'android.permission.POST_NOTIFICATIONS', 'android.permission.FOREGROUND_SERVICE',
               'android.permission.FOREGROUND_SERVICE_DATA_SYNC', 'com.termux.permission.RUN_COMMAND'}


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


def signing_key(path):
    key = path / 'mw-remote.p12'
    password_file = path / 'password.txt'
    if not key.is_file() or not password_file.is_file():
        raise RuntimeError('Missing signing files. Restore the original MW Remote signing pair.')
    secure_signing_dir(path)
    return key, password_file


def output_paths(version, work_dir, candidate):
    dist = HERE / 'dist'
    if work_dir.resolve().is_relative_to(dist.resolve()):
        raise ValueError('Keep Android build work outside dist.')
    if candidate:
        return work_dir / 'mw-remote-candidate.apk', work_dir / 'mw-remote-candidate.json'
    return dist / f'mw-remote-{version}.apk', dist / 'build.json'


def build_inputs():
    # Keep one mapping for both APKs. Never import or compile the Termux scripts.
    assets = {name: path for name, path in web_assets().items()
              if '__pycache__' not in path.parts and path.suffix not in ('.pyc', '.pyo')}
    handoff = HERE / 'handoff'
    for path in sorted(handoff.glob('*.js')):
        name = 'handoff/' + path.name
        if not path.resolve().is_relative_to(handoff) or name in assets:
            raise ValueError(f'Duplicate or external handoff script: {name}')
        assets[name] = path
    for name in ('handoff/desktop.js', 'handoff/phone.js', 'mobile_cli.py', 'phone_worker.py', 'setup.sh'):
        if name not in assets:
            raise ValueError(f'Missing workspace asset: {name}')
    sources = sorted((HERE / 'src').rglob('*.java')) + sorted((LOCAL / 'src').rglob('*.java'))
    files = [HERE / 'AndroidManifest.xml', HERE / 'build.py', LOCAL / 'build.py', *sources, *assets.values(),
             *(p for p in (HERE / 'res').rglob('*') if p.is_file())]
    hashes = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(files)}
    return sources, assets, hashes


def check_certificate(verification):
    digests = re.findall(r'^Signer #\d+ certificate SHA-256 digest: ([0-9a-f]{64})$', verification, re.M)
    if digests != [SIGNER_SHA256]:
        raise RuntimeError('Unexpected APK signer. Restore the original MW Remote signing pair.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sdk', type=Path, default=remote_paths.android_sdk())
    parser.add_argument('--jdk', type=Path, default=remote_paths.android_jdk())
    parser.add_argument('--signing-dir', type=Path, default=remote_paths.signing_dir())
    parser.add_argument('--work-dir', type=Path, default=PROJECT / 'work/mobile-viewer-20261116/android')
    parser.add_argument('--candidate', action='store_true',
                        help='Write the signed candidate and its receipt in --work-dir, outside dist.')
    args = parser.parse_args()
    sources, assets, hashes = build_inputs()
    version, version_code = manifest_version(HERE / 'AndroidManifest.xml')
    output, receipt = output_paths(version, args.work_dir.resolve(), args.candidate)
    if not args.candidate:
        require_new_apk(output)
    sdk, jdk = args.sdk.resolve(), args.jdk.resolve()
    tools = sdk / 'build-tools/34.0.0'
    android = sdk / 'platforms/android-34/android.jar'
    required = [android, jdk / 'bin/javac.exe', jdk / 'bin/java.exe', tools / 'aapt2.exe', tools / 'aapt.exe',
                tools / 'lib/d8.jar', tools / 'lib/apksigner.jar', tools / 'zipalign.exe']
    for path in required:
        if not path.is_file():
            raise RuntimeError(f'Missing build tool: {path}')
    env = dict(os.environ, JAVA_HOME=str(jdk))
    key, password = signing_key(args.signing_dir.resolve())
    args.work_dir.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix='build-', dir=args.work_dir.resolve()))
    generated, classes, dex = (work / name for name in ('generated', 'classes', 'dex'))
    for directory in (generated, classes, dex):
        directory.mkdir()
    asset_dir = work / 'assets'
    for name, path in assets.items():
        target = asset_dir / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
    compiled = work / 'resources.zip'
    unsigned = work / 'unsigned.apk'
    run([tools / 'aapt2.exe', 'compile', '--dir', HERE / 'res', '-o', compiled], env=env)
    run([tools / 'aapt2.exe', 'link', '-o', unsigned, '-I', android, '-A', asset_dir,
         '--manifest', HERE / 'AndroidManifest.xml', '--java', generated,
         '--min-sdk-version', '26', '--target-sdk-version', '34', compiled], env=env)
    compile_output = run([jdk / 'bin/javac.exe', '-J-Dfile.encoding=UTF-8', '-J-Duser.language=en',
                         '-encoding', 'UTF-8', '--release', '8', '-classpath', android,
                         '-d', classes, *sources, *sorted(generated.rglob('*.java'))], env=env)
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
    check_certificate(verification)
    run([tools / 'zipalign.exe', '-c', '-v', '4', signed], env=env)
    manifest = run([tools / 'aapt.exe', 'dump', 'badging', signed], env=env)
    if ("package: name='com.example.mwremote'" not in manifest or "application-label:'MW 工作台'" not in manifest
            or "launchable-activity: name='com.example.mwremote.MainActivity'" not in manifest
            or "application-debuggable" in manifest):
        raise RuntimeError('APK identity verification failed.')
    if f"versionCode='{version_code}'" not in manifest or f"versionName='{version}'" not in manifest:
        raise RuntimeError('APK version verification failed.')
    if "sdkVersion:'26'" not in manifest or "targetSdkVersion:'34'" not in manifest:
        raise RuntimeError('APK SDK verification failed.')
    permissions = [line for line in manifest.splitlines() if line.startswith('uses-permission:')]
    if sorted(permissions) != sorted(f"uses-permission: name='{name}'" for name in PERMISSIONS):
        raise RuntimeError('Unexpected APK permissions.')
    with zipfile.ZipFile(signed) as apk:
        if 'classes.dex' not in apk.namelist():
            raise RuntimeError('Missing Android classes.')
        for name, path in assets.items():
            if hashlib.sha256(apk.read('assets/' + name)).hexdigest() != hashes[path]:
                raise RuntimeError(f'Packaged asset mismatch: {name}')
    if build_inputs() != (sources, assets, hashes):
        raise RuntimeError('Inputs changed during the build. Rebuild after concurrent edits finish.')
    output.parent.mkdir(exist_ok=True)
    if args.candidate:
        signed.replace(output)
    else:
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
        'kind': 'candidate' if args.candidate else 'release',
        'permissions': sorted(PERMISSIONS),
        'sdk': str(sdk), 'jdk': str(jdk),
        'signing_key': str(key),
        'verification': verification.splitlines(),
        'source_base': 'project',
        'source_sha256': {p.relative_to(PROJECT).as_posix(): digest for p, digest in hashes.items()},
        'limitations': ['Not installed or tested on a physical Android device.'],
    }
    receipt.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    (work / 'apk-badging.txt').write_text(manifest + '\n', encoding='utf-8')
    (work / 'apk-signature.txt').write_text(verification + '\n', encoding='utf-8')
    print(json.dumps({'apk': str(output), 'bytes': metadata['bytes'], 'sha256': digest,
                      'work': str(work), 'receipt': str(receipt),
                      'signature_verified': True, 'alignment_verified': True}, ensure_ascii=False))


if __name__ == '__main__':
    main()
