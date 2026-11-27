"""Install the pinned, local HyperFrames CLI; never install a browser or start Studio."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401
import local_settings  # noqa: E402
from plugin_web_video import VERSION, _runtime_verified  # noqa: E402

PACKAGE = 'hyperframes'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true', help='Inspect only, with no network or installation')
    parser.add_argument('--runtime-dir', type=Path)
    args = parser.parse_args(argv)
    configured = local_settings.load().get('hyperframes_runtime_dir')
    runtime = (args.runtime_dir or (Path(configured) if configured else
        local_settings.tool_services_dir(local_settings.data_dir())/'runtimes'/('hyperframes-'+VERSION))).resolve()
    node = local_settings.node_dir()/('node.exe' if sys.platform == 'win32' else 'node')
    if not node.is_file():
        raise RuntimeError('需要已有 Node.js 22 或更新版本；本脚本不安装系统软件。')
    node_version = subprocess.run([str(node), '--version'], capture_output=True, text=True, check=True, timeout=10).stdout.strip()
    if int(node_version.lstrip('v').split('.')[0]) < 22:
        raise RuntimeError('需要 Node.js 22 或更新版本。')
    package = runtime/'node_modules'/PACKAGE/'package.json'
    ready = _runtime_verified(runtime)
    if package.is_file() and not ready:
        raise RuntimeError('目标目录的版本、入口或锁文件不符合固定运行时要求；保留原环境，请选择新的 runtime-dir。')
    if not ready and not args.check:
        if runtime.exists() and any(runtime.iterdir()):
            raise RuntimeError('目标目录非空且未就绪；保留现场，请选择新目录。')
        # Invoke npm through Node, avoiding batch-shell interpretation of paths.
        npm_cli = node.parent/'node_modules/npm/bin/npm-cli.js'
        if not npm_cli.is_file():
            raise RuntimeError('找不到随 Node 提供的 npm-cli.js；未安装。')
        runtime.mkdir(parents=True, exist_ok=True)
        (runtime/'package.json').write_text(json.dumps({
            'name': 'modelworkbench-hyperframes-runtime', 'version': '1.0.0', 'private': True}, indent=2), encoding='utf-8')
        subprocess.run([str(node), str(npm_cli), 'install', '--prefix', str(runtime), '--save-exact',
            '--ignore-scripts', '--no-audit', '--no-fund', PACKAGE+'@'+VERSION],
            check=True, timeout=300, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        ready = _runtime_verified(runtime)
        if not ready:
            raise RuntimeError('安装结果与固定版本不一致；保留现场。')
    from plugin_preview import find_browser
    from plugin_vision import find_ffmpeg
    result = {'runtime_dir': str(runtime), 'package': PACKAGE, 'version': VERSION,
              'installed': ready, 'node': node_version, 'browser_available': bool(find_browser()),
              'ffmpeg_available': bool(find_ffmpeg()), 'ffprobe_available': bool(find_ffmpeg('ffprobe')),
              'render_verified': False}
    print(json.dumps(result, ensure_ascii=False))
    return 0 if ready and all(result[k] for k in ('browser_available', 'ffmpeg_available', 'ffprobe_available')) else 1


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(1)
