"""Machine paths for the phone bridge and the Android build, read from the workbench's local_settings.json.

Nothing here is tied to one computer:
  state dir         MW_REMOTE_STATE, else <workbench data dir's parent>/ModelWorkbenchRemote (same rule as gateway.py)
  android_sdk       local_settings "android_sdk", else ANDROID_SDK_ROOT / ANDROID_HOME
  android_jdk       local_settings "android_jdk", else JAVA_HOME
  android_avd_home  local_settings "android_avd_home", else ANDROID_AVD_HOME, else <android_sdk>/../avd
  ssh host          local_settings "remote_ssh_host", else MW_REMOTE_SSH_HOST, else "mw-remote-server"
                    (a Host alias in ~/.ssh/config that points at the reverse-proxy server)

`python remote_paths.py state-dir|android-sdk|android-jdk|android-avd-home|ssh-host` prints one value
(scripts such as Stop-MWRemote.ps1 use it).
"""
from __future__ import annotations

import os
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import local_settings  # noqa: E402

DEFAULT_SSH_HOST = 'mw-remote-server'


def _setting(key):
    value = local_settings.load().get(key)
    return value.strip() if isinstance(value, str) else ''


def state_dir():
    """Gateway token, request journal, supervisor heartbeat and stop request live here."""
    configured = os.environ.get('MW_REMOTE_STATE', '').strip()
    if configured:
        return Path(configured)
    data = os.environ.get('MW_DATA_DIR', '').strip()
    return Path(data or local_settings.data_dir()).parent / 'ModelWorkbenchRemote'


def android_sdk():
    value = _setting('android_sdk') or os.environ.get('ANDROID_SDK_ROOT', '') or os.environ.get('ANDROID_HOME', '')
    return Path(value) if value.strip() else None


def android_jdk():
    value = _setting('android_jdk') or os.environ.get('JAVA_HOME', '')
    return Path(value) if value.strip() else None


def android_avd_home():
    value = _setting('android_avd_home') or os.environ.get('ANDROID_AVD_HOME', '')
    if value.strip():
        return Path(value)
    sdk = android_sdk()
    return sdk.parent / 'avd' if sdk else None


def signing_dir():
    """The APK signing key is created once here and reused, so updates install over the old app."""
    return state_dir() / 'android-signing'


def ssh_host():
    return _setting('remote_ssh_host') or os.environ.get('MW_REMOTE_SSH_HOST', '').strip() or DEFAULT_SSH_HOST


def require(path, what):
    """A configured tool path, or a clear stop explaining which setting to fill in."""
    if path is None:
        raise SystemExit(f'{what} is not configured: set it in the workbench local_settings.json '
                         '(android_sdk / android_jdk / android_avd_home) or the matching environment variable.')
    return path


if __name__ == '__main__':
    values = {'state-dir': state_dir, 'android-sdk': android_sdk, 'android-jdk': android_jdk,
              'android-avd-home': android_avd_home, 'ssh-host': ssh_host, 'signing-dir': signing_dir}
    if len(sys.argv) != 2 or sys.argv[1] not in values:
        raise SystemExit('usage: remote_paths.py ' + '|'.join(values))
    value = values[sys.argv[1]]()
    if value is None:
        raise SystemExit(1)
    print(value)
