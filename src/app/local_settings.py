"""Machine-specific paths, kept out of shared releases.

Values come from local_settings.json beside this file. That file is never
shipped; without it every value falls back to a portable default, so a fresh
copy runs on another Windows machine without editing code.

Recognised keys (all optional):
  data_dir         runtime data: history, memory, encrypted keys, WebView2 cache
  node_dir         folder containing node.exe (for MCP extensions)
  codex_cli_path   optional absolute Codex native executable for MW only
  kimi_cli_backend native (default), or explicitly wsl for an old installation
  kimi_cli_path    native Kimi executable; default is kimi on PATH
  kimi_cli_home    native Kimi data directory; default is ~/.kimi-code
  kimi_wsl_distro  WSL distribution that holds the Kimi CLI login
  kimi_wsl_user    WSL account that holds the Kimi CLI login
  bailian_video_source  MW source ID for DashScope video (never a key)
  openai_image_source  MW source ID for explicit OpenAI image requests (never a key)
  tool_services_dir shared tool-service settings (default: <data_dir parent>/AIPlatform/ToolServices)
  backup_dir       where the CLI conventions tell agents to back files up
                   (default: Backups/Config on the data directory's drive)
  music21_python   Python with music21 for score analysis (or env FUUKO_MUSIC21_PYTHON)
  twelvetake_python Python with twelvetake-reaper-mcp for REAPER live editing
                   (or env FUUKO_TWELVETAKE_PYTHON)
  android_sdk / android_jdk / android_avd_home
                   Android SDK, JDK 17 and AVD folder for building/testing the phone APK
                   (or ANDROID_SDK_ROOT / JAVA_HOME / ANDROID_AVD_HOME; see mobile_remote/remote_paths.py)
  remote_ssh_host  SSH Host alias of the server that carries the phone remote's reverse tunnel
"""
import json
import os
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SETTINGS_FILE = ROOT / 'local_settings.json'


def load(path=None):
    """Return the settings dict; a missing or broken file means defaults."""
    try:
        value = json.loads(Path(path or SETTINGS_FILE).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _text(key, settings=None):
    value = (load() if settings is None else settings).get(key)
    return value.strip() if isinstance(value, str) else ''


def bailian_video_source(settings=None):
    return _text('bailian_video_source', settings)


def openai_image_source(settings=None):
    return _text('openai_image_source', settings)


def data_dir(settings=None):
    configured = _text('data_dir', settings)
    if configured:
        return Path(configured)
    base = os.environ.get('LOCALAPPDATA') or str(Path.home() / 'AppData' / 'Local')
    return Path(base) / 'ModelWorkbench'


def node_dir(settings=None):
    configured = _text('node_dir', settings)
    if configured:
        return Path(configured)
    found = shutil.which('node')
    return Path(found).parent if found else ROOT / 'node'


def tool_services_dir(runtime_data=None, settings=None):
    """Independent tool credentials shared by applications under one data root."""
    configured = _text('tool_services_dir', settings)
    return Path(configured) if configured else Path(runtime_data or data_dir(settings)).parent / 'AIPlatform' / 'ToolServices'


def kimi_wsl(settings=None):
    """(distro, user); empty strings mean WSL's own default distro/account."""
    return _text('kimi_wsl_distro', settings), _text('kimi_wsl_user', settings)


def kimi_backend(settings=None):
    """Never start WSL implicitly, including for old distro/user settings."""
    backend = _text('kimi_cli_backend', settings) or 'native'
    if backend not in ('native', 'wsl'):
        raise ValueError('unsupported Kimi CLI backend')
    return backend


def codex_cli_path(settings=None):
    return _text('codex_cli_path', settings)


def kimi_cli(settings=None):
    """Native executable and private data directory; no WSL fallback."""
    configured = _text('kimi_cli_path', settings)
    executable = configured or shutil.which('kimi') or 'kimi.exe'
    home = _text('kimi_cli_home', settings) or str(Path.home() / '.kimi-code')
    return Path(executable), Path(home)


def backup_dir(settings=None):
    configured = _text('backup_dir', settings)
    if configured:
        return Path(configured)
    return Path(data_dir(settings).anchor or Path.home().anchor) / 'Backups' / 'Config'


def interpreter(key, settings=None):
    """Configured absolute interpreter path (music21_python / twelvetake_python), or None."""
    configured = _text(key, settings)
    return Path(configured) if configured else None


def wsl_path(path):
    """Map a Windows drive path to its /mnt/<drive> form inside WSL."""
    text = str(Path(path).resolve())
    if len(text) < 2 or text[1] != ':':
        raise ValueError('WSL path mapping needs a drive-letter path')
    return '/mnt/' + text[0].lower() + text[2:].replace('\\', '/')
