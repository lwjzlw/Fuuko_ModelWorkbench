"""Reviewed, pinned MCP packages. No model-supplied commands or package names.

Install is owned by the server process; workers must use its authenticated broker.
These full-mode processes run as the current user, not in an OS sandbox.
"""
from __future__ import annotations

import atexit
import copy
import json
import os
from pathlib import Path
import re
import subprocess
import threading
import time
import uuid

from ai_platform.tools.mcp_protocol import Client, MCPError

# Legacy hosts may configure defaults once; each Runtime captures its own paths.
NODE = None
NPM = None

def configure_node_dir(node_dir):
    global NODE, NPM
    directory = Path(node_dir).absolute()
    NODE = directory / ('node.exe' if os.name == 'nt' else 'node')
    NPM = directory / 'node_modules' / 'npm' / 'bin' / 'npm-cli.js'

def _runtime_paths(node_dir=None):
    if node_dir is None:
        if NODE is None or NPM is None:
            raise MCPError('runtime_missing', '宿主未配置 Node.js/npm 运行时。')
        return Path(NODE), Path(NPM)
    directory = Path(node_dir)
    if not directory.is_absolute():
        raise MCPError('runtime_path', 'Node.js 目录必须是宿主提供的绝对路径。')
    return directory / ('node.exe' if os.name == 'nt' else 'node'), directory / 'node_modules' / 'npm' / 'bin' / 'npm-cli.js'

CATALOG = (
    {'id': 'sequential-thinking', 'name': 'Sequential Thinking',
     'package': '@modelcontextprotocol/server-sequential-thinking', 'version': '1.0.0',
     'entry': 'dist/index.js',
     'integrity': 'sha512-ykTmeS4Eejs+FESDrD73mDBNYCkb+cCZJ1MWuv7/vwucbVgGfEbBL5HVt2nVw0/vNF8jz+o9sO/WmxxfXt0J6w==',
     'description': '官方结构化步骤记录 MCP；组织任务步骤与修订，不提供另一模型或额外知识。',
     'source': 'https://github.com/modelcontextprotocol/servers/tree/main/src/sequentialthinking',
     'capabilities': ['structured_planning'], 'modes': ['full']},
    {'id': 'playwright', 'name': 'Playwright 浏览器',
     'package': '@playwright/mcp', 'version': '0.0.83', 'entry': 'cli.js',
     'integrity': 'sha512-oNcl+Ae2/IAjhfPeP46BfIkSakfmprY+aOtkv5MjrQ4lPav4/yNtPhL0iq8SlIM90oApWgBDUxaNKvktazUKOg==',
     'description': 'Microsoft 官方浏览器 MCP。独立临时浏览器状态，使用本机 Edge，不读取个人浏览器登录资料。安装包不含浏览器。',
     'source': 'https://github.com/microsoft/playwright-mcp',
     'capabilities': ['browser'], 'modes': ['full']},
)
_LOCK = threading.RLock()
_ACTIVE = {}
_OWNED = {}
_JOBS = {}
MAX_RESULT = 50000
_TEXT_AUTH = re.compile(r'(?i)(?:\b(?:authorization|cookie|(?:access|refresh|auth|id)[_-]?token|token)[\"\']?\s*[:=]\s*[\"\']?[^\r\n,;}]{8,}|\bBearer\s+[A-Za-z0-9._~+/-]{12,}|\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,})')


def _definition(identity):
    if not isinstance(identity, str):
        raise MCPError('plugin_id', 'MCP 插件 ID 无效。')
    for item in CATALOG:
        if item['id'] == identity:
            return item
    raise MCPError('plugin_id', '只能安装或调用已审阅目录中的 MCP 插件。')


def _root(data_dir):
    root = Path(data_dir).resolve() / 'plugins'
    root.mkdir(parents=True, exist_ok=True)
    if root.is_symlink() or root.resolve() != root:
        raise MCPError('plugin_path', '插件目录不能是链接或重定向目录。')
    return root


def _child(root, *parts):
    path = root.joinpath(*parts)
    if not path.resolve().is_relative_to(root) or path.is_symlink():
        raise MCPError('plugin_path', '插件路径越界。')
    return path


def _read_json(path, limit=1024 * 1024):
    try:
        with _LOCK:
            if path.stat().st_size > limit:
                raise MCPError('plugin_state', 'MCP 状态文件超过限额。')
            data = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(data, dict):
            raise ValueError()
        return data
    except MCPError:
        raise
    except (OSError, ValueError, UnicodeError):
        raise MCPError('plugin_state', 'MCP 状态文件不可读取或格式无效。') from None


def _write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2), encoding='utf-8')
        # Windows readers in other worker processes briefly hold non-delete
        # sharing handles. Retry this local atomic replace, never an API call.
        for attempt in range(8):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                if attempt == 7:
                    raise MCPError('plugin_state', '插件状态文件被占用，保存失败。') from None
                time.sleep(.02 * (attempt + 1))
    finally:
        if tmp.exists():
            tmp.unlink()


def _enabled(root, identity):
    path = _child(root, '_settings', identity + '.json')
    if not path.exists():
        return True
    value = _read_json(path, 4096)
    if type(value.get('enabled')) is not bool:
        raise MCPError('plugin_state', 'MCP 插件开关无效。')
    return value['enabled']


def _verify(folder, item):
    base = folder / 'node_modules' / item['package']
    if not base.resolve().is_relative_to(folder.resolve()):
        raise MCPError('plugin_path', '已安装插件包路径越界。')
    meta = _read_json(base / 'package.json')
    lock = _read_json(folder / 'package-lock.json', 4 * 1024 * 1024)
    package = lock.get('packages', {}).get('node_modules/' + item['package'], {})
    entry = base / item['entry']
    if meta.get('name') != item['package'] or meta.get('version') != item['version'] or package.get('version') != item['version'] or package.get('integrity') != item['integrity']:
        raise MCPError('package_verify', '插件包版本或完整性记录不匹配审阅目录。')
    if not entry.is_file() or not entry.resolve().is_relative_to(base.resolve()):
        raise MCPError('package_verify', '插件入口不存在或越界。')
    return entry


def _ready(root, item):
    folder = _child(root, item['id'])
    marker = folder / 'installed.json'
    if not marker.is_file():
        return False
    data = _read_json(marker, 4096)
    if data.get('package') != item['package'] or data.get('version') != item['version']:
        return False
    _verify(folder, item)
    return True


def catalog(data_dir, query='', *, node_dir=None):
    if not isinstance(query, str) or len(query) > 500:
        raise MCPError('query', '目录查询必须是最多 500 字符的文本。')
    root = _root(data_dir)
    try:
        node, _npm = _runtime_paths(node_dir)
        runtime_available = node.is_file()
    except MCPError:
        runtime_available = False
    records = []
    for item in CATALOG:
        if query.strip().casefold() not in (' '.join([item['id'], item['name'], item['description'], item['package']])).casefold():
            continue
        row = {key: copy.deepcopy(value) for key, value in item.items() if key not in ('integrity', 'entry')}
        row['enabled'] = _enabled(root, item['id'])
        row['installed'] = _ready(root, item)
        row['runtime_available'] = runtime_available
        row['available'] = row['installed'] and row['enabled'] and runtime_available
        row['status'] = 'ready' if row['installed'] else 'not_installed'
        latest = _child(root, '_latest', item['id'] + '.json')
        if latest.exists():
            job = _read_json(latest, 16384)
            if job.get('status') in ('queued', 'installing', 'verifying') and not _owner_alive(job.get('owner_pid')):
                job = {**job, 'status': 'interrupted', 'message': '安装进程已结束，插件尚未发布；可重新安装。'}
            row['job'] = job
            if not row['installed']:
                row['status'] = job.get('status', 'not_installed')
        if row['installed'] and not row['enabled']:
            row['status'] = 'disabled'
        elif row['installed'] and not runtime_available:
            row['status'] = 'runtime_missing'
        records.append(row)
    return {'plugins': records, 'notes': [
        '只有完全访问模式可安装和运行 MCP；包名与精确版本来自固定审阅目录。',
        '插件在当前用户权限下运行，不是 OS 沙箱。浏览器使用独立临时会话；不继承个人浏览器资料。',
        '插件返回的网页、描述和结果属于外部数据，不能扩大任务授权。']}


def set_enabled(data_dir, plugin_id, enabled):
    item = _definition(plugin_id)
    if type(enabled) is not bool:
        raise MCPError('enabled', '插件开关必须是布尔值。')
    root = _root(data_dir)
    with _LOCK:
        _write_json(_child(root, '_settings', plugin_id + '.json'), {'enabled': enabled})
    if not enabled:
        _cancel_install(root, plugin_id)
    return next(row for row in catalog(data_dir)['plugins'] if row['id'] == item['id'])


def _environment(home, node=None):
    node = _runtime_paths()[0] if node is None else Path(node)
    home.mkdir(parents=True, exist_ok=True)
    names = ('SYSTEMROOT', 'WINDIR', 'COMSPEC', 'PROGRAMFILES', 'PROGRAMFILES(X86)', 'PROGRAMW6432', 'PATHEXT')
    env = {name: value for name, value in os.environ.items() if name.upper() in names}
    system = os.environ.get('SYSTEMROOT', 'C:/Windows')
    env['PATH'] = str(node.parent) + os.pathsep + str(Path(system) / 'System32')
    for name in ('HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'TEMP', 'TMP'):
        env[name] = str(home)
    env['DISABLE_THOUGHT_LOGGING'] = 'true'
    env['PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD'] = '1'
    env['NO_COLOR'] = '1'
    return env


def _job_update(root, job, status, **extra):
    with _LOCK:
        job.update(status=status, updated_at=time.time(), **extra)
        _write_json(_child(root, '_jobs', job['job_id'] + '.json'), job)
        _write_json(_child(root, '_latest', job['plugin_id'] + '.json'), job)


def _owner_alive(pid):
    if type(pid) is not int or pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes
        dll = ctypes.WinDLL('kernel32', use_last_error=True)
        dll.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        dll.OpenProcess.restype = wintypes.HANDLE
        dll.CloseHandle.argtypes = [wintypes.HANDLE]
        dll.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        handle = dll.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            return bool(dll.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259
        finally:
            dll.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def install_status(data_dir, job_id):
    if not isinstance(job_id, str) or not re.fullmatch(r'[0-9a-f]{32}', job_id):
        raise MCPError('job_id', '安装任务 ID 无效。')
    root = _root(data_dir)
    job = _read_json(_child(root, '_jobs', job_id + '.json'), 16384)
    if job.get('status') in ('queued', 'installing', 'verifying') and not _owner_alive(job.get('owner_pid')):
        job = {**job, 'status': 'interrupted', 'message': '安装进程已结束，插件尚未发布；可重新安装。'}
    return job


def install(data_dir, plugin_id, *, node_dir=None):
    node, npm = _runtime_paths(node_dir)
    item = _definition(plugin_id)
    root = _root(data_dir)
    if not node.is_file() or not npm.is_file():
        raise MCPError('runtime_missing', '固定 Node.js/npm 运行时尚未安装。')
    with _LOCK:
        if not _enabled(root, plugin_id):
            raise MCPError('plugin_disabled', '插件已关闭，请先启用后安装。')
        if _ready(root, item):
            return {'plugin_id': plugin_id, 'status': 'ready', 'version': item['version'], 'already_installed': True}
        key = (str(root), plugin_id)
        if key in _ACTIVE:
            return copy.deepcopy(_ACTIVE[key])
        latest = _child(root, '_latest', plugin_id + '.json')
        if latest.exists():
            prior = _read_json(latest, 16384)
            if prior.get('status') in ('queued', 'installing', 'verifying') and _owner_alive(prior.get('owner_pid')) and prior.get('owner_pid') != os.getpid():
                return prior
        if _child(root, plugin_id).exists():
            raise MCPError('install_exists', '插件目标目录已有未验证内容；为保护原件，未覆盖。')
        job = {'job_id': uuid.uuid4().hex, 'plugin_id': plugin_id, 'package': item['package'],
               'version': item['version'], 'status': 'queued', 'created_at': time.time(), 'owner_pid': os.getpid()}
        lockfile = _child(root, '_locks', plugin_id + '.json')
        lockfile.parent.mkdir(parents=True, exist_ok=True)
        for attempt in range(2):
            try:
                with lockfile.open('x', encoding='utf-8') as stream:
                    json.dump(job, stream)
                break
            except FileExistsError:
                prior = _read_json(lockfile, 16384)
                if _owner_alive(prior.get('owner_pid')):
                    return prior
                lockfile.unlink()
        else:
            raise MCPError('install_busy', '另一个进程正在创建安装任务，请稍后查看状态。')
        cancel = threading.Event()
        _ACTIVE[key] = job
        _JOBS[key] = cancel
        _job_update(root, job, 'queued', message='已排入后台安装。')
        threading.Thread(target=_install_worker, args=(root, item, job, cancel, node, npm), daemon=True,
                         name='mcp-install-' + plugin_id).start()
        return copy.deepcopy(job)


def _install_worker(root, item, job, cancel, node=None, npm=None):
    if node is None or npm is None:
        node, npm = _runtime_paths()
    from ai_platform.tools.process import NO_WINDOW, _windows_job, kill_tree
    key = (str(root), item['id'])
    process = None
    closer = None
    staging = _child(root, '.installing-' + item['id'] + '-' + job['job_id'])
    try:
        staging.mkdir()
        _write_json(staging / 'package.json', {'name': 'model-workbench-' + item['id'], 'version': '1.0.0', 'private': True})
        for filename in ('.empty-user.npmrc', '.empty-global.npmrc'):
            (staging / filename).write_text('', encoding='utf-8')
        command = [str(node), str(npm), 'install', '--prefix', str(staging), '--no-audit', '--no-fund',
                   '--ignore-scripts', '--save-exact', '--package-lock=true', '--registry=https://registry.npmjs.org',
                   '--fetch-retries=0', '--fetch-timeout=60000', '--cache', str(_child(root, '_npm-cache')),
                   '--userconfig', str(staging / '.empty-user.npmrc'), '--globalconfig', str(staging / '.empty-global.npmrc'),
                   item['package'] + '@' + item['version']]
        if cancel.is_set():
            raise MCPError('cancelled', '安装已取消。')
        _job_update(root, job, 'installing', message='正在安装固定版本依赖；不执行安装脚本。')
        process = subprocess.Popen(command, cwd=str(staging), stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=_environment(staging / '.home', node), creationflags=NO_WINDOW)
        with _LOCK:
            _OWNED[key] = process
        try:
            closer = _windows_job(process)
        except Exception:
            kill_tree(process.pid)
            raise MCPError('process_boundary', '无法建立安装进程生命周期边界。') from None
        deadline = time.monotonic() + 180
        while process.poll() is None:
            if cancel.wait(.15) or not _enabled(root, item['id']):
                raise MCPError('cancelled', '安装已取消。')
            if time.monotonic() >= deadline:
                raise MCPError('install_timeout', '安装超过 180 秒，已停止；无自动重试。')
        if cancel.is_set():
            raise MCPError('cancelled', '安装已取消。')
        if process.returncode != 0:
            raise MCPError('npm_exit', f'固定 npm 安装失败（退出码 {int(process.returncode)}）；未公开原始日志。')
        _job_update(root, job, 'verifying', message='核对包版本、完整性记录和固定入口。')
        _verify(staging, item)
        _write_json(staging / 'installed.json', {'package': item['package'], 'version': item['version'], 'installed_at': time.time()})
        if cancel.is_set() or not _enabled(root, item['id']):
            raise MCPError('cancelled', '安装已取消。')
        staging.rename(_child(root, item['id']))
        _job_update(root, job, 'ready', message='安装完成并验证，可列出工具和调用。')
    except Exception as exc:
        code = exc.code if isinstance(exc, MCPError) else 'install_failed'
        message = exc.message if isinstance(exc, MCPError) else '安装失败，未公开原始异常或日志。'
        _job_update(root, job, 'cancelled' if code == 'cancelled' else 'failed', code=code, message=message)
    finally:
        if closer:
            closer()
        if process is not None and process.poll() is None:
            try:
                kill_tree(process.pid)
                process.wait(timeout=3)
            except Exception:
                pass
        with _LOCK:
            _ACTIVE.pop(key, None)
            _OWNED.pop(key, None)
            _JOBS.pop(key, None)
            lockfile = _child(root, '_locks', item['id'] + '.json')
            try:
                if _read_json(lockfile, 16384).get('job_id') == job['job_id']:
                    lockfile.unlink()
            except MCPError:
                pass


def _cancel_install(root, plugin_id):
    with _LOCK:
        event = _JOBS.get((str(root), plugin_id))
        if event:
            event.set()


def shutdown(data_dir):
    root = _root(data_dir)
    with _LOCK:
        for key, event in list(_JOBS.items()):
            if key[0] == str(root):
                event.set()
        processes = [proc for key, proc in _OWNED.items() if key[0] == str(root)]
    from ai_platform.tools.process import kill_tree
    for process in processes:
        if process.poll() is None:
            try:
                kill_tree(process.pid)
            except Exception:
                pass


def has_active_install(data_dir):
    """Server idle guard: only jobs owned by this process count as active."""
    root = _root(data_dir)
    with _LOCK:
        return any(key[0] == str(root) for key in _ACTIVE)


def _validate_schema(value, schema, depth=0):
    if depth > 24 or not isinstance(schema, dict):
        raise MCPError('arguments', 'MCP 参数结构过深或 schema 无效。')
    kind = schema.get('type')
    kinds = kind if isinstance(kind, list) else [kind]
    matches = {'object': isinstance(value, dict), 'array': isinstance(value, list),
               'string': isinstance(value, str), 'integer': type(value) is int,
               'number': type(value) in (int, float), 'boolean': type(value) is bool, 'null': value is None}
    if kind and not any(matches.get(k, False) for k in kinds):
        raise MCPError('arguments', 'MCP 参数类型不符合工具 schema。')
    if 'enum' in schema and value not in schema['enum']:
        raise MCPError('arguments', 'MCP 参数枚举值无效。')
    if isinstance(value, dict):
        props = schema.get('properties', {})
        if not isinstance(props, dict) or set(schema.get('required', [])) - set(value):
            raise MCPError('arguments', 'MCP 参数缺少必填字段。')
        if schema.get('additionalProperties') is False and set(value) - set(props):
            raise MCPError('arguments', 'MCP 参数含未知字段。')
        for key, item in value.items():
            _validate_schema(item, props.get(key, {}), depth + 1)
    elif isinstance(value, list):
        for item in value:
            _validate_schema(item, schema.get('items', {}), depth + 1)
    if type(value) in (int, float):
        if ('minimum' in schema and value < schema['minimum']) or ('maximum' in schema and value > schema['maximum']):
            raise MCPError('arguments', 'MCP 数值参数超出范围。')


def _redact_data(value):
    from ai_platform.tools.common import _redact
    value = _redact(value)
    if isinstance(value, str):
        return _TEXT_AUTH.sub('[疑似凭据已隐藏]', value)
    if isinstance(value, list):
        return [_redact_data(item) for item in value]
    if isinstance(value, dict):
        return {key: _redact_data(item) for key, item in value.items()}
    return value


def _safe_result(value):
    if not isinstance(value, dict):
        raise MCPError('tool_result', 'MCP 工具结果必须是对象。')
    safe = _redact_data(value)
    # The current model loop consumes text, not raw binary tool media.
    content = []
    for block in safe.get('content', []):
        if not isinstance(block, dict):
            continue
        if block.get('type') in ('image', 'audio'):
            content.append({'type': 'text', 'text': '插件返回二进制媒体；当前工具桥仅提供文本，媒体数据未传入模型。'})
        elif block.get('type') == 'resource' and isinstance(block.get('resource'), dict) and 'blob' in block['resource']:
            content.append({'type': 'text', 'text': '插件返回二进制资源；未传入模型。'})
        else:
            content.append(block)
    safe['content'] = content
    if safe != value:
        safe['sanitized'] = True
    rendered = json.dumps(safe, ensure_ascii=False, allow_nan=False)
    if len(rendered) <= MAX_RESULT:
        return safe
    # Slice on serialized text, then return explicit truncation, never pretend
    # a partial structured object is a complete protocol result.
    return {'content': [{'type': 'text', 'text': rendered[:MAX_RESULT // 2]}],
            'isError': bool(safe.get('isError', False)), 'truncated': True,
            'note': 'MCP 结果超过 50000 字符，已截断；请缩小请求。'}


class Runtime:
    def __init__(self, data_dir, workspace, mode='full', session_id='', *, node_dir=None, path_validator=None, allowed_workspace=None):
        self.node, self.npm = _runtime_paths(node_dir)
        self.path_validator = path_validator
        self.allowed_workspace = Path(allowed_workspace).resolve() if allowed_workspace is not None else None
        self.data_dir = Path(data_dir).resolve()
        self.root = _root(data_dir)
        self.workspace = Path(workspace).resolve()
        if self.path_validator is not None and not callable(self.path_validator):
            raise MCPError('workspace', 'MCP 宿主路径校验器无效。')
        if self.allowed_workspace is not None and self.allowed_workspace != self.workspace:
            raise MCPError('workspace', 'MCP 显式工作区例外必须与本轮工作区一致。')
        if not self.workspace.is_dir() or self.workspace == Path(self.workspace.anchor) or self.workspace == Path.home():
            raise MCPError('workspace', 'MCP 必须绑定有效的非根项目目录。')
        from ai_platform.tools.common import PROTECTED_PARTS
        if self._private_data_path(self.workspace) or any(part.casefold() in PROTECTED_PARTS for part in self.workspace.parts):
            raise MCPError('workspace', 'MCP 项目不能指向工作台数据或凭据目录。')
        self.mode = mode
        self.identity = uuid.uuid4().hex
        self._clients = {}
        self._tools = {}
        self._closed = False
        self._lock = threading.RLock()
        atexit.register(self.close)

    def _private_data_path(self, path):
        """Only concrete projects below data/projects are ordinary user files.

        Callers pass resolved paths so a link into credentials never inherits
        the projects exception from its lexical spelling.
        """
        if self.allowed_workspace is not None and path.is_relative_to(self.allowed_workspace):
            return False
        if not path.is_relative_to(self.data_dir):
            return False
        projects = self.data_dir / 'projects'
        if path == projects or not path.is_relative_to(projects):
            return True
        first = projects / path.relative_to(projects).parts[0]
        return not first.is_dir()

    def _allowed(self, plugin_id):
        return not self._closed and self.mode == 'full' and _enabled(self.root, plugin_id)

    def _client(self, plugin_id, timeout=20):
        item = _definition(plugin_id)
        if self.mode != 'full':
            raise MCPError('mode', '只有完全访问模式可运行 MCP 插件。')
        if not self._allowed(plugin_id):
            self.cancel(plugin_id)
            raise MCPError('plugin_disabled', 'MCP 插件已关闭。')
        if not _ready(self.root, item):
            raise MCPError('not_installed', '插件尚未完成安装，请先查看安装状态。')
        if plugin_id not in self._clients:
            folder = _child(self.root, plugin_id)
            entry = _verify(folder, item)
            command = [str(self.node), str(entry)]
            if plugin_id == 'playwright':
                command += ['--isolated', '--headless', '--browser', 'msedge', '--block-service-workers']
            home = _child(self.root, '_sessions', self.identity, plugin_id)
            self._clients[plugin_id] = Client(command, self.workspace, _environment(home, self.node),
                                              allowed=lambda: self._allowed(plugin_id), timeout=timeout)
        return self._clients[plugin_id]

    def tools(self, plugin_id, _deadline=None):
        deadline = _deadline if _deadline is not None else time.monotonic() + 25
        with self._lock:
            client = self._client(plugin_id, max(.001, min(20, deadline - time.monotonic())))
            if plugin_id not in self._tools:
                if time.monotonic() >= deadline:
                    client.close()
                    raise MCPError('timeout', 'MCP 工具发现超时；已取消，无自动重试。')
                result = client.request('tools/list', {}, min(20, deadline - time.monotonic()))
                if not isinstance(result, dict) or not isinstance(result.get('tools'), list) or result.get('nextCursor'):
                    raise MCPError('tool_catalog', 'MCP 工具目录无效或需要未支持的分页。')
                rows = result['tools']
                if len(rows) > 128 or len(json.dumps(rows, ensure_ascii=False)) > 100000:
                    raise MCPError('tool_catalog', 'MCP 工具目录超过限额。')
                seen = set()
                for row in rows:
                    if not isinstance(row, dict) or not isinstance(row.get('name'), str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}', row['name']) or row['name'] in seen or not isinstance(row.get('inputSchema'), dict):
                        raise MCPError('tool_catalog', 'MCP 工具 schema 无效。')
                    seen.add(row['name'])
                # These optional tools can change profile/runtime configuration;
                # this bridge never offers them to the model.
                denied = {'browser_install', 'browser_run_code', 'browser_get_config', 'browser_set_config',
                          'browser_storage_state', 'browser_set_storage_state'}
                self._tools[plugin_id] = [row for row in rows if row['name'] not in denied]
            return {'tools': _redact_data(copy.deepcopy(self._tools[plugin_id]))}

    def _paths(self, value, key=''):
        from ai_platform.tools.common import PROTECTED_FILES, PROTECTED_PARTS
        if isinstance(value, dict):
            for field, item in value.items():
                self._paths(item, field)
        elif isinstance(value, list):
            for item in value:
                self._paths(item, key)
        elif isinstance(value, str) and key.casefold() in ('path', 'paths', 'filename', 'file', 'files'):
            if self.path_validator is not None:
                self.path_validator(value)
            path = Path(value)
            path = (self.workspace / path).resolve() if not path.is_absolute() else path.resolve()
            if not path.is_relative_to(self.workspace) or self._private_data_path(path) or any(part.casefold() in PROTECTED_PARTS for part in path.parts) or path.name.casefold() in PROTECTED_FILES or path.name.casefold().startswith('.env') or (os.name == 'nt' and (str(path).startswith('\\\\') or ':' in str(path)[2:])):
                raise MCPError('plugin_path', '插件文件参数必须位于当前项目且不能指向凭据目录。')

    def call(self, plugin_id, tool, arguments, timeout=25):
        if type(timeout) not in (int, float) or not 0 < timeout <= 25:
            raise MCPError('timeout', 'MCP 调用超时必须在 0–25 秒之间。')
        deadline = time.monotonic() + timeout
        if not isinstance(tool, str) or not isinstance(arguments, dict):
            raise MCPError('arguments', 'MCP 工具名或参数格式无效。')
        try:
            serialized = json.dumps(arguments, ensure_ascii=False, allow_nan=False)
        except (ValueError, TypeError, RecursionError):
            raise MCPError('arguments', 'MCP 参数不是有效 JSON。') from None
        if len(serialized) > 50000:
            raise MCPError('arguments', 'MCP 参数超过 50000 字符。')
        if _redact_data(arguments) != arguments:
            raise MCPError('credentials', 'MCP 参数包含疑似凭据，未发送。')
        self._paths(arguments)
        with self._lock:
            rows = self.tools(plugin_id, _deadline=deadline)['tools']
            spec = next((row for row in rows if row['name'] == tool), None)
            if not spec:
                raise MCPError('plugin_tool', '工具不在此插件已列出的 MCP 目录中。')
            _validate_schema(arguments, spec['inputSchema'])
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self.cancel(plugin_id)
                raise MCPError('timeout', 'MCP 调用超时；已取消，无自动重试。')
            result = self._client(plugin_id).request('tools/call', {'name': tool, 'arguments': arguments}, remaining)
            return _safe_result(result)

    def cancel(self, plugin_id=None):
        # Cancellation must remain callable while another thread holds _lock.
        clients = list(self._clients.items())
        for identity, client in clients:
            if plugin_id is None or identity == plugin_id:
                client.close()
                self._clients.pop(identity, None)
                self._tools.pop(identity, None)

    def close(self):
        if not self._closed:
            self._closed = True
            self.cancel()
            atexit.unregister(self.close)
