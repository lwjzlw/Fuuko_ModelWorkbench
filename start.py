"""First-run check, setup, headless backend start, and desktop launch for Model Workbench."""
from __future__ import annotations

import argparse
import ctypes
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

try:
    import winreg
except ImportError:  # pragma: no cover - Windows only
    winreg = None

ROOT = Path(__file__).resolve().parent
MIN_PYTHON = (3, 11)
REQUIRED_DESKTOP = (
    'ModelWorkbench.exe',
    'ModelWorkbench.Desktop-0.6.exe',
    'ModelWorkbench.Picker.exe',
    'WebView2Loader.dll',
    'Microsoft.Web.WebView2.Core.dll',
    'Microsoft.Web.WebView2.WinForms.dll',
)
DESKTOP_BUILD_SCRIPTS = ('Build.ps1', 'Build-Launcher.ps1', 'Build-Picker.ps1')
OFFICE_PACKAGES = (
    'python-docx==1.2.0',
    'python-pptx==1.0.2',
    'lxml==6.1.3',
    'typing_extensions==4.16.0',
    'pillow==13.0.0',
)
TERMINAL_PACKAGES = ('pywinpty==3.1.2',)


def _setup_streams():
    for stream in (sys.stdout, sys.stderr):
        try:
            if stream.isatty():
                stream.reconfigure(errors='replace')
            else:
                stream.reconfigure(encoding='utf-8', errors='replace')
        except (AttributeError, ValueError, OSError):
            pass


def _ensure_root_on_path(root: Path):
    text = str(root)
    if text not in sys.path:
        sys.path.insert(0, text)
    if (root / 'mw_paths.py').is_file():
        import mw_paths  # noqa: F401  (module folders under src/, since 0.6.46)


def _csc_path() -> Path:
    windir = os.environ.get('WINDIR') or r'C:\Windows'
    return Path(windir) / 'Microsoft.NET' / 'Framework64' / 'v4.0.30319' / 'csc.exe'


def _missing_desktop(root: Path) -> list[str]:
    bin_dir = root / 'desktop' / 'bin'
    return [name for name in REQUIRED_DESKTOP if not (bin_dir / name).is_file()]


def _office_installed(root: Path) -> bool:
    office_dir = root / 'vendor' / 'office'
    return (
        ((root / 'src' / 'plugins' / 'office_ops.py').is_file() or (root / 'office_ops.py').is_file())
        and (office_dir / 'docx').is_dir()
        and (office_dir / 'pptx').is_dir()
        and (office_dir / 'lxml').is_dir()
        and (office_dir / 'PIL').is_dir()
    )


def _terminal_installed(root: Path) -> bool:
    if (root / 'vendor' / 'terminal' / 'winpty').is_dir():
        return True
    try:
        return importlib.util.find_spec('winpty') is not None
    except ValueError:
        return False


def _semantic_installed(root: Path) -> bool:
    return (root / 'vendor' / 'semantic' / 'onnxruntime').is_dir()


def _resolve_data_dir(root: Path, data_dir=None) -> Path:
    if data_dir:
        return Path(data_dir)
    env_dir = os.environ.get('MW_DATA_DIR')
    if env_dir:
        return Path(env_dir)
    _ensure_root_on_path(root)
    import local_settings
    return Path(local_settings.data_dir(local_settings.load(root / 'local_settings.json')))


def _find_mw_on_path() -> str | None:
    """Locate mw on PATH directories without matching cwd's .\\mw.cmd."""
    raw_path = os.environ.get('PATH', '')
    exts = ('.cmd', '.exe', '.bat') if os.name == 'nt' else ('',)
    for entry in raw_path.split(os.pathsep):
        cleaned = entry.strip().strip('"')
        if not cleaned or cleaned == '.':
            continue
        folder = Path(cleaned)
        if not folder.is_dir():
            continue
        for ext in exts:
            candidate = folder / ('mw' + ext)
            if candidate.is_file():
                return str(candidate.resolve())
    return None


def check_environment(root: Path = ROOT, data_dir=None) -> dict:
    """Inspect Python, AIPlatform integrity, desktop binaries, optional deps, mw CLI, and backend."""
    root = Path(root).resolve()
    resolved_data = _resolve_data_dir(root, data_dir)
    _ensure_root_on_path(root)

    ver = sys.version_info
    py_info = {
        'executable': sys.executable,
        'version': f'{ver.major}.{ver.minor}.{ver.micro}',
        'arch': 'x64' if sys.maxsize > 2**32 else 'x86',
        'ok': (ver[:2] >= MIN_PYTHON),
        'recommended_314': (ver[:2] == (3, 14)),
    }

    import ai_platform_bridge
    try:
        ai_platform_bridge.platform_snapshot(root)
        platform_info = {'ok': True, 'error': None}
    except Exception as exc:
        platform_info = {'ok': False, 'error': str(exc)}

    missing_desktop = _missing_desktop(root)
    desktop_info = {
        'built': not missing_desktop,
        'missing': missing_desktop,
        'csc_available': _csc_path().is_file(),
    }

    deps_info = {
        'office': _office_installed(root),
        'terminal': _terminal_installed(root),
        'semantic': _semantic_installed(root),
    }

    mw_which = _find_mw_on_path()
    matches_root = False
    if mw_which:
        try:
            matches_root = Path(mw_which).resolve().parent == root
        except OSError:
            matches_root = False
    cli_info = {
        'mw_on_path': bool(mw_which),
        'mw_resolved': mw_which,
        'matches_this_root': matches_root,
        'fallback': f'python "{root / "mw.py"}"',
    }

    import mw
    client = mw.Client(resolved_data, autostart=False)
    _session, ping = client._probe()
    backend_info = {
        'running': bool(ping),
        'version': ping.get('version') if ping else None,
        'stale': ping.get('stale') if ping else None,
        'busy': ping.get('busy') if ping else None,
    }

    return {
        'ok': py_info['ok'] and platform_info['ok'],
        'root': str(root),
        'data_dir': str(resolved_data),
        'python': py_info,
        'platform': platform_info,
        'desktop': desktop_info,
        'deps': deps_info,
        'cli': cli_info,
        'backend': backend_info,
    }


def build_desktop(root: Path = ROOT, *, force: bool = False) -> dict:
    """Compile the Windows desktop host, launcher, and picker into desktop/bin."""
    root = Path(root).resolve()
    missing = _missing_desktop(root)
    if not missing and not force:
        return {'built': True, 'skipped': True, 'ran_scripts': []}
    if not _csc_path().is_file():
        raise RuntimeError(
            '找不到 .NET Framework x64 C# 编译器（csc.exe），无法编译桌面程序。'
            '请确认系统已启用 .NET Framework 4.8，或先使用 --serve 无窗口启动后台。'
        )
    ran = []
    for script in DESKTOP_BUILD_SCRIPTS:
        script_path = root / 'desktop' / script
        if not script_path.is_file():
            raise RuntimeError(f'缺少构建脚本：{script_path}')
        proc = subprocess.run(
            ['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(script_path)],
            cwd=str(root),
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
        )
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or '').strip()[-800:]
            raise RuntimeError(f'编译 {script} 失败（退出码 {proc.returncode}）：{detail}')
        ran.append(script)
    remaining = _missing_desktop(root)
    if remaining:
        raise RuntimeError('桌面编译后仍缺少文件：' + ', '.join(remaining))
    return {'built': True, 'skipped': False, 'ran_scripts': ran}


def _pip_install_target(target: Path, packages: tuple[str, ...], label: str):
    target.mkdir(parents=True, exist_ok=True)
    cmd = [
        sys.executable, '-m', 'pip', 'install',
        '--disable-pip-version-check',
        '--no-deps',
        '--only-binary=:all:',
        '--no-compile',
        '--target', str(target),
        *packages,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', errors='replace')
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or '').strip()[-800:]
        raise RuntimeError(f'安装 {label} 依赖失败（退出码 {proc.returncode}）：{detail}')


def install_deps(root: Path = ROOT, *, force: bool = False) -> dict:
    """Install optional Office editing and ConPTY terminal packages into local vendor/ subfolders."""
    root = Path(root).resolve()
    actions = {}
    if force or not _office_installed(root):
        _pip_install_target(root / 'vendor' / 'office', OFFICE_PACKAGES, 'Office 编辑 (vendor/office)')
        actions['office'] = 'installed'
    else:
        actions['office'] = 'skipped'
    if force or not _terminal_installed(root):
        _pip_install_target(root / 'vendor' / 'terminal', TERMINAL_PACKAGES, '内置终端 (vendor/terminal)')
        actions['terminal'] = 'installed'
    else:
        actions['terminal'] = 'skipped'
    return actions


def _norm_win_path(entry: str) -> str:
    cleaned = entry.strip().strip('"')
    if not cleaned:
        return ''
    return os.path.normcase(os.path.normpath(cleaned))


def install_cli_path(root: Path = ROOT) -> dict:
    """Add program root to current user's HKCU\\Environment Path (no admin needed)."""
    if os.name != 'nt' or winreg is None:
        raise RuntimeError('仅支持在 Windows 上自动写入用户 PATH。')
    root_str = str(Path(root).resolve())
    norm_target = _norm_win_path(root_str)
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, 'Environment', 0, winreg.KEY_READ | winreg.KEY_WRITE) as key:
        try:
            existing, value_type = winreg.QueryValueEx(key, 'Path')
        except FileNotFoundError:
            existing, value_type = '', winreg.REG_EXPAND_SZ
        parts = [p for p in str(existing).split(';') if p.strip()]
        seen = {_norm_win_path(p) for p in parts}
        seen.update(_norm_win_path(os.path.expandvars(p)) for p in parts)
        if norm_target in seen:
            return {'added': False, 'already_present': True, 'path_entry': root_str}
        parts.append(root_str)
        updated = ';'.join(parts)
        reg_type = value_type if value_type in (winreg.REG_EXPAND_SZ, winreg.REG_SZ) else winreg.REG_EXPAND_SZ
        winreg.SetValueEx(key, 'Path', 0, reg_type, updated)
    try:
        res = ctypes.c_ulong()
        ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, 'Environment', 0x0002, 5000, ctypes.byref(res))
    except Exception:
        pass
    return {'added': True, 'already_present': False, 'path_entry': root_str}


def ensure_backend(root: Path = ROOT, data_dir=None) -> dict:
    """Start or reuse the headless backend without opening the desktop window."""
    root = Path(root).resolve()
    resolved_data = _resolve_data_dir(root, data_dir)
    _ensure_root_on_path(root)
    import mw
    client = mw.Client(resolved_data, autostart=True)
    ping = client.connect()
    return {
        'running': True,
        'data_dir': str(resolved_data),
        'version': ping.get('version'),
        'stale': ping.get('stale'),
        'busy': ping.get('busy'),
    }


def launch_gui(root: Path = ROOT, data_dir=None) -> None:
    """Launch the WebView2 desktop window via Launch.pyw."""
    root = Path(root).resolve()
    entry = root / 'Launch.pyw'
    if not entry.is_file():
        raise RuntimeError(f'缺少启动入口：{entry}')
    pythonw = Path(sys.executable).with_name('pythonw.exe')
    exe = pythonw if pythonw.is_file() else Path(sys.executable)
    cmd = [str(exe), str(entry)]
    if data_dir:
        cmd.extend(['--data-dir', str(data_dir)])
    flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    subprocess.Popen(
        cmd,
        cwd=str(root),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
    )


def _format_check(info: dict) -> str:
    py = info['python']
    plat = info['platform']
    desk = info['desktop']
    deps = info['deps']
    cli = info['cli']
    bk = info['backend']
    lines = [
        f"程序目录: {info['root']}",
        f"数据目录: {info['data_dir']}",
        f"Python: {py['version']} ({py['arch']}) -> {'OK' if py['ok'] else '需要 3.11+'}",
        f"AIPlatform 校验: {'OK' if plat['ok'] else '失败 - ' + (plat['error'] or '')}",
        f"桌面窗口组件: {'已就绪' if desk['built'] else '未编译 (缺少 ' + ', '.join(desk['missing']) + ')'}",
        f"可选依赖: Office编辑={'已装' if deps['office'] else '未装'}, "
        f"内置终端={'已装' if deps['terminal'] else '未装'}, "
        f"语义检索={'已装' if deps['semantic'] else '未装'}",
        f"mw 命令: {'已在 PATH (' + str(cli['mw_resolved']) + ')' if cli['mw_on_path'] else '未加入 PATH (可用 ' + cli['fallback'] + ')'}",
        f"工作台后台: {'运行中 (' + str(bk['version']) + ')' if bk['running'] else '未运行'}",
    ]
    return '\n'.join(lines)


def _validate_base(info: dict):
    if not info['python']['ok']:
        raise RuntimeError(f"当前 Python 版本 {info['python']['version']} 过低，需要 Python 3.11 以上（推荐 3.14 x64）。")
    if not info['platform']['ok']:
        raise RuntimeError('AIPlatform 核心依赖校验失败：' + (info['platform']['error'] or '文件缺失或被修改'))


def main(argv=None) -> int:
    _setup_streams()
    parser = argparse.ArgumentParser(description='模型工作台首次启动与环境准备')
    parser.add_argument('--check', action='store_true', help='只检查环境、依赖、桌面组件和 mw 命令状态')
    parser.add_argument('--serve', action='store_true', help='仅启动或连接后台，不打开桌面窗口')
    parser.add_argument('--setup', action='store_true', help='编译缺失的桌面组件并安装可选依赖，不打开窗口')
    parser.add_argument('--install-deps', action='store_true', help='安装 Office 编辑与内置终端依赖到 vendor/ 目录')
    parser.add_argument('--install-cli', action='store_true', help='将程序目录加入当前用户 PATH（注册 mw 命令）')
    parser.add_argument('--skip-desktop', action='store_true', help='跳过桌面程序编译')
    parser.add_argument('--skip-deps', action='store_true', help='在 --setup 时跳过可选依赖安装')
    parser.add_argument('--force', action='store_true', help='强制重新编译桌面程序或重装依赖')
    parser.add_argument('--no-launch', action='store_true', help='完成准备后不打开桌面窗口')
    parser.add_argument('--data-dir', help='指定运行数据目录')
    parser.add_argument('--json', action='store_true', help='输出 JSON 格式结果')
    args = parser.parse_args(argv)

    result = {'ok': True, 'actions': {}}
    try:
        info = check_environment(ROOT, args.data_dir)
        result['check'] = info

        if args.check and not any((args.serve, args.setup, args.install_deps, args.install_cli)):
            result['ok'] = info['ok']
            if args.json:
                print(json.dumps(result, ensure_ascii=False))
            else:
                print(_format_check(info))
            return 0 if info['ok'] else 1

        _validate_base(info)

        if args.install_deps:
            result['actions']['deps'] = install_deps(ROOT, force=args.force)
        if args.install_cli:
            result['actions']['cli_path'] = install_cli_path(ROOT)

        if args.setup:
            if not args.skip_desktop:
                result['actions']['desktop'] = build_desktop(ROOT, force=args.force)
            if not args.skip_deps and not args.install_deps:
                result['actions']['deps'] = install_deps(ROOT, force=args.force)
        elif args.serve:
            result['actions']['backend'] = ensure_backend(ROOT, args.data_dir)
        elif not (args.install_deps or args.install_cli):
            # Default interactive / double-click flow: compile desktop if missing, then open GUI.
            if not args.skip_desktop:
                result['actions']['desktop'] = build_desktop(ROOT, force=args.force)
            if not args.no_launch:
                launch_gui(ROOT, args.data_dir)
                result['actions']['gui'] = 'launched'

        result['check'] = check_environment(ROOT, args.data_dir)
        if args.json:
            print(json.dumps(result, ensure_ascii=False))
        else:
            print(_format_check(result['check']))
            if result['actions']:
                print('已执行:', json.dumps(result['actions'], ensure_ascii=False))
            chk = result['check']
            if not chk['deps']['office'] or not chk['deps']['terminal']:
                print('提示: 如需 Word/Excel/PPT 编辑或内置交互终端，可运行: python start.py --install-deps')
            if not chk['cli']['mw_on_path']:
                print('提示: 如需在任意终端直接使用 mw 命令，可运行: python start.py --install-cli')
        return 0
    except Exception as exc:
        result['ok'] = False
        result['error'] = str(exc)
        if args.json:
            print(json.dumps(result, ensure_ascii=False))
        else:
            print(f'启动准备失败: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
