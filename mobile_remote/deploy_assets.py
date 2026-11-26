"""Incremental static-only deployment on the existing personal server (sudo).

Stages and hashes are reviewed locally first. Existing assets are copied to a
dated backup; no old APKs or LocalChat assets are removed. No nginx config edits.
"""
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    stage = Path(__file__).resolve().parent
    web = Path('/var/www/mw-remote/web')
    expected = json.loads((stage / 'expected-deployed.json').read_text())
    for name, sha in expected.items():
        target = web / name
        if not target.is_file() or digest(target) != sha:
            raise SystemExit('Deployed asset changed: ' + name)
    release = json.loads((stage / 'web/release.json').read_text())
    apk = stage / 'web' / release['apk']
    if digest(apk) != release['sha256'] or apk.stat().st_size != release['size']:
        raise SystemExit('Staged APK does not match the release manifest')
    backup = Path('/var/backups') / ('mw-remote-settings-' + datetime.now().strftime('%Y%m%d-%H%M%S'))
    backup.mkdir(mode=0o700)
    shutil.copytree(web, backup / 'web')
    files = [p for p in (stage / 'web').rglob('*') if p.is_file()]
    # Publish prerequisites first, entry document next, release pointer last.
    files.sort(key=lambda p: (2 if p.name == 'release.json' else 1 if p.name == 'index.html' else 0, str(p)))
    hashes = {}
    for source in files:
        if source.is_symlink():
            raise SystemExit('Symlink in staged assets')
        rel = source.relative_to(stage / 'web')
        target = web / rel
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
        temp = target.with_name(target.name + '.mw-update.tmp')
        shutil.copyfile(source, temp)
        temp.chmod(0o644)
        os.replace(temp, target)
        hashes[str(rel)] = digest(target)
    # The original 1.0 shell opens links outside its origin in the system browser.
    # This APK-only public path permits that first upgrade without a native bridge.
    external_dir = Path('/var/www/download/public/mw-download')
    external_dir.mkdir(mode=0o755, parents=True, exist_ok=True)
    external = external_dir / apk.name
    if external.exists() and digest(external) != release['sha256']:
        shutil.copy2(external, backup / ('external-' + apk.name))
    temp = external.with_name(external.name + '.mw-update.tmp')
    shutil.copyfile(apk, temp); temp.chmod(0o644); os.replace(temp, external)
    evidence = {'backup': str(backup), 'web_sha256': hashes, 'external_apk_sha256': digest(external)}
    (backup / 'deployment.json').write_text(json.dumps(evidence, indent=2))
    print(json.dumps(evidence))


if __name__ == '__main__':
    main()
