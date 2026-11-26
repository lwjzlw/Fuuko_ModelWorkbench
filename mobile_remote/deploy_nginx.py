"""Run with sudo on the existing personal server AFTER staging our public assets.

Only adds the MW include to the chat virtual host. Refuses unexpected source drift;
backs up original nginx bytes, tests configuration and restores on failure.
"""
import hashlib
from pathlib import Path
import shutil
import subprocess
import sys
import time


def main():
    stage = Path(__file__).resolve().parent
    site = Path('/etc/nginx/sites-enabled/download.example.invalid').resolve()
    expected = sys.argv[1]
    original = site.read_bytes()
    if hashlib.sha256(original).hexdigest() != expected:
        raise SystemExit('Nginx configuration changed; inspect again before deployment.')
    snippet = Path('/etc/nginx/snippets/mw-remote.conf')
    web = Path('/var/www/mw-remote/web')
    if snippet.exists() or web.exists():
        raise SystemExit('MW remote already deployed; use reviewed incremental update.')
    backup = Path('/var/backups/mw-remote-' + time.strftime('%Y%m%d-%H%M%S'))
    backup.mkdir(mode=0o700)
    (backup / 'download.example.invalid').write_bytes(original)
    marker = '    server_name remote.example.invalid;'
    text = original.decode()
    if text.count(marker) != 1:
        raise SystemExit('Expected one chat virtual host.')
    changed = text.replace(marker, marker + '\n\n    include /etc/nginx/snippets/mw-remote.conf;')
    web.parent.mkdir(parents=True, mode=0o755, exist_ok=True)
    shutil.copytree(stage / 'web', web)
    for p in [web.parent, web, *web.rglob('*')]:
        p.chmod(0o755 if p.is_dir() else 0o644)
    shutil.copyfile(stage / 'nginx.conf', snippet)
    snippet.chmod(0o644)
    site.write_text(changed)
    try:
        subprocess.run(['nginx', '-t'], check=True)
        subprocess.run(['systemctl', 'reload', 'nginx'], check=True)
    except Exception:
        site.write_bytes(original)
        # Keep our unused assets/snippet for inspection; original config no longer includes it.
        subprocess.run(['nginx', '-t'], check=False)
        subprocess.run(['systemctl', 'reload', 'nginx'], check=False)
        raise
    print('backup=' + str(backup))
    print('nginx_sha256=' + hashlib.sha256(site.read_bytes()).hexdigest())


if __name__ == '__main__':
    main()
