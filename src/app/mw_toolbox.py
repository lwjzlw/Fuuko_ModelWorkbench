"""Run the Workbench toolbox in the invoking CLI process and its OS sandbox."""
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import re
import sys
import uuid


ENV = 'MW_TOOL_CONTEXT'
MAX_INPUT = 200_000  # up to four UTF-8 bytes per Workbench argument character


def context_value(request, options=None):
    scope = {k: request[k] for k in ('mode', 'workspace', 'workspace_mode', 'data_dir', 'project_id', 'delegation_depth', 'dev_copy', 'team_context', 'team_bridge')
             if k in request}
    scope.setdefault('mode', 'full')
    if scope['mode'] == 'full' and options and (options.get('full_mode') == 'plan' or options.get('sandbox') == 'read-only'):
        scope['mode'] = 'read'
    return json.dumps(scope, ensure_ascii=False)


def command_path(current):
    """Make the bundled mw command available in child shells without changing the user's PATH."""
    directory = str(Path(__file__).resolve().parents[2])
    entries = current.split(os.pathsep) if current else []
    if os.path.normcase(directory) not in {os.path.normcase(p.rstrip('\\/')) for p in entries}:
        entries.append(directory)
    return os.pathsep.join(entries)


@contextmanager
def task_environment(request, options=None):
    previous = os.environ.get(ENV)
    previous_path = os.environ.get('PATH')
    os.environ[ENV] = context_value(request, options)
    os.environ['PATH'] = command_path(previous_path)
    try:
        yield
    finally:
        if previous_path is None:
            os.environ.pop('PATH', None)
        else:
            os.environ['PATH'] = previous_path
        if previous is None:
            os.environ.pop(ENV, None)
        else:
            os.environ[ENV] = previous


def configure(parser):
    parser.add_argument('action', choices=('list', 'search', 'describe', 'doctor', 'call'))
    parser.add_argument('name', nargs='?', help='search 的关键词、describe/call 的工具名或 list/doctor 的包名')
    parser.add_argument('--workspace', help='独立 CLI 的工作目录，默认当前目录')
    parser.add_argument('--mode', choices=('read', 'full'), help='工具模式；工作台任务沿用当前模式，独立 CLI 默认 full')
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--args', help='call 的 JSON 对象；Windows 终端也可用 --input')
    group.add_argument('--input', help='call 的 UTF-8 JSON 参数文件，- 表示标准输入')
    parser.add_argument('--seen-rule', nargs=2, action='append', metavar=('PATH', 'SHA256'),
                        help='写工具提示 rules_unseen 时，完整读完该版本的 AGENTS.md 后传回其路径和摘要')


def _arguments(args, native):
    if args.input is None:
        raw = args.args if args.args is not None else '{}'
    else:
        if args.input == '-':
            raw = sys.stdin.buffer.read(MAX_INPUT + 1)
        else:
            path = native.path(str(Path(args.input).absolute()))
            if not path.is_file():
                raise ValueError('--input 需要普通 JSON 文件。')
            with path.open('rb') as stream:
                raw = stream.read(MAX_INPUT + 1)
        if len(raw) > MAX_INPUT:
            raise ValueError('工具参数过长。')
        raw = raw.decode('utf-8-sig')
    if len(raw) > MAX_INPUT:
        raise ValueError('工具参数过长。')
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError('工具参数必须是 JSON 对象。')
    return value


def _request(args, data):
    raw = os.environ.get(ENV)
    scope = json.loads(raw) if raw is not None else {}
    if not isinstance(scope, dict) or (raw is not None and (
            scope.get('mode') not in ('chat', 'read', 'full') or not scope.get('workspace') or not scope.get('data_dir'))):
        raise ValueError('当前工作台工具上下文无效。')
    ceiling = scope.get('mode', 'full')
    mode = args.mode or ceiling
    if ceiling == 'chat' or (ceiling == 'read' and mode == 'full'):
        raise ValueError('当前工作台模式不允许此工具访问。')
    workspace = Path(args.workspace or scope.get('workspace') or Path.cwd()).absolute()
    if raw is not None:
        if workspace.resolve() != Path(scope['workspace']).resolve():
            raise ValueError('此调用已绑定工作台任务的项目目录。')
        if args.data_dir and Path(data).resolve() != Path(scope['data_dir']).resolve():
            raise ValueError('此调用已绑定当前工作台数据目录。')
        data = scope['data_dir']
    if mode == 'read':
        # The selected workspace already is the isolated copy. Reads stay
        # rooted in that directory and cannot write back or redirect to the origin.
        scope.pop('dev_copy', None)
    return {**scope, 'data_dir': str(data), 'workspace': str(workspace), 'mode': mode,
            'project_id': scope.get('project_id', ''), 'run_id': 'cli-' + uuid.uuid4().hex,
            'provider': 'local-cli', 'model': 'toolbox', 'messages': []}


def execute(args, data_dir):
    from native_tools import NativeTools
    request = _request(args, data_dir)
    with closing(NativeTools(request, toolbox_only=True)) as native:
        if args.action == 'call':
            arguments = _arguments(args, native)
            for filename, digest in args.seen_rule or ():
                path = Path(filename)
                if path.name.lower() != 'agents.md' or not path.is_absolute() or not re.fullmatch('[0-9a-f]{64}', digest):
                    raise ValueError('--seen-rule 需要绝对 AGENTS.md 路径及对应版本的 SHA-256。')
                native._set_rule_seen(str(path.resolve()), digest)
            result = native.call('toolbox_call', {'tool': args.name, 'arguments': arguments})
            images = native.take_images()
            if images:
                payload = result.get('result', {})
                if not payload.get('saved'):
                    result['images'] = images
                payload['note'] = '可读取 saved 中的图片。' if payload.get('saved') else '图像在 images 数组中，以 Base64 编码。'
            return result
        options = {'action': args.action}
        if args.action == 'list' and args.name:
            options = {'action': 'describe', 'pack': args.name}
        elif args.name:
            key = {'doctor': 'pack', 'search': 'query', 'describe': 'tool'}[args.action]
            options[key] = args.name
        result = native.call('toolbox', options)
        if args.action == 'search':
            for skill in result.get('skills', []):
                skill['read'].update(argv=['mw', 'tool', 'call', 'skill_read', '--input', '-', '--json'],
                                     stdin={'id': skill['skill']})
        elif args.action == 'describe':
            result['call'] = {'argv': ['mw', 'tool', 'call', args.name, '--input', '-', '--json'],
                              'stdin': '按 parameters 提供 JSON 对象；无参数时可省略 --input -'}
        elif args.action == 'list' and not args.name:
            result['note'] = 'mw tool list 包名 查看工具，mw tool describe 工具名 查看参数。'
        return result
