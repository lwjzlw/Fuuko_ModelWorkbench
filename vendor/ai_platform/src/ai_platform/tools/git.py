"""Bounded, non-mutating Git queries. No network commands or shell execution."""
from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
import threading

from ai_platform.tools.common import NO_WINDOW, SECRET_PATTERN, schema
from ai_platform.contracts.tools import ToolError

SPECS = {'git': [
    schema('git_status', '只读查看 Git 状态；禁用外部程序、过滤器和索引刷新写入。', {'path': {'type':'string','description':'仓库目录，默认项目目录'}}),
    schema('git_log', '只读查看最近提交，不读取全局 Git 配置。', {'path': {'type':'string'},'limit': {'type':'integer','description':'1–100，默认 20'}}),
    schema('git_diff', '只读查看工作区或暂存区差异；不运行 external diff/textconv/clean filter。', {'path': {'type':'string'},'staged': {'type':'boolean','description':'默认 false；true 查看暂存区'}}),
]}
MAX_OUTPUT = 65536
TIMEOUT = 20


def _environment():
    # Allowlist rather than inheriting cloud credentials, GIT_CONFIG_COUNT,
    # GIT_DIR, external diff, askpass, tracing or command injection variables.
    allowed = {'path','systemroot','windir','comspec','pathext','temp','tmp','lang','lc_all'}
    env = {k:v for k,v in os.environ.items() if k.lower() in allowed}
    env.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_SYSTEM=os.devnull,
               GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT='0',
               GIT_OPTIONAL_LOCKS='0', GIT_PAGER='cat', PAGER='cat',
               GIT_ATTR_NOSYSTEM='1', GIT_NO_REPLACE_OBJECTS='1',
               GIT_NO_LAZY_FETCH='1', GIT_PROTOCOL_FROM_USER='0', LC_ALL='C')
    return env


def _run(command, cwd, *, allowed=(0,), limit=MAX_OUTPUT):
    try:
        process = subprocess.Popen(command, cwd=str(cwd), env=_environment(),
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            shell=False, creationflags=NO_WINDOW)
    except OSError:
        raise ToolError('git_unavailable','无法启动 Git，请确认本机已安装 Git。') from None
    output = {'stdout':bytearray(),'stderr':bytearray()}
    sizes = {'stdout':0,'stderr':0}
    def drain(name):
        with getattr(process,name) as stream:
            while chunk := stream.read(4096):
                sizes[name] += len(chunk)
                output[name].extend(chunk[:max(0,limit-len(output[name]))])
    readers = [threading.Thread(target=drain,args=(key,),daemon=True) for key in output]
    for reader in readers: reader.start()
    try:
        process.wait(timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        process.kill(); process.wait(timeout=5)
        raise ToolError('git_timeout','Git 查询超过 20 秒，已终止本次查询；未自动重试。') from None
    finally:
        for reader in readers: reader.join(timeout=2)
    if process.returncode not in allowed:
        # stderr may contain repository config or credential-like filenames;
        # only well-known fixed diagnostics are mapped to clearer messages.
        detail = bytes(output['stderr']).lower()
        if b'not a git repository' in detail:
            raise ToolError('git_not_repository','该目录及其上级都不是 Git 仓库。')
        if b'dubious ownership' in detail:
            raise ToolError('git_dubious_ownership','Git 认为该仓库所有者与当前用户不一致（safe.directory），已拒绝；需用户自行确认后配置。')
        raise ToolError('git_error','Git 查询失败（退出码 '+str(process.returncode)+'）；请检查目录是否为有效仓库及当前权限。')
    return bytes(output['stdout']), any(size>limit for size in sizes.values()), process.returncode


def _base():
    executable = shutil.which('git')
    if not executable: raise ToolError('git_unavailable','找不到 Git，请先安装 Git。')
    command = [executable,'--no-pager','--no-optional-locks']
    for setting in ('core.fsmonitor=false','core.untrackedCache=false','core.preloadIndex=false',
                    'core.hooksPath='+os.devnull,'core.attributesFile='+os.devnull,
                    'core.pager=','color.ui=false','submodule.recurse=false',
                    'diff.external=','protocol.allow=never','credential.helper=',
                    'maintenance.auto=false','gc.auto=0'):
        command.extend(['-c',setting])
    return command


def _arguments(name, arguments):
    spec = next((entry['parameters'] for entry in SPECS['git'] if entry['name']==name),None)
    if spec is None: raise ToolError('tool_not_allowed','未知 Git 工具。')
    if not isinstance(arguments,dict) or set(arguments)-set(spec['properties']):
        raise ToolError('arguments','Git 工具参数无效。')
    path = arguments.get('path','.')
    if not isinstance(path,str) or not path or len(path)>4096 or '\0' in path:
        raise ToolError('arguments','Git 目录路径无效。')
    if name=='git_log' and (type(arguments.get('limit',20)) is not int or not 1<=arguments.get('limit',20)<=100):
        raise ToolError('arguments','提交数量须为 1–100。')
    if name=='git_diff' and type(arguments.get('staged',False)) is not bool:
        raise ToolError('arguments','staged 必须为布尔值。')
    return path


def call(native, name, arguments):
    if native.mode not in ('read','full'): raise ToolError('tool_not_allowed','当前模式不允许 Git 文件查询。')
    selected = native.path(_arguments(name,arguments))
    if not selected.is_dir(): raise ToolError('git_path','请选择 Git 仓库目录。')
    command = _base()
    root_raw,truncated,_ = _run(command+['rev-parse','--show-toplevel'],selected,limit=8192)
    if truncated: raise ToolError('git_path','Git 仓库根目录返回值过长。')
    try: root = native.path(root_raw.decode('utf-8').strip())
    except (UnicodeError,ValueError): raise ToolError('git_path','Git 仓库根目录无效。') from None
    if not root.is_dir() or not selected.is_relative_to(root):
        raise ToolError('git_path','Git 工作区重定向与所选目录不一致，未继续。')
    # Working-tree diffs can run clean/process filters despite --no-textconv.
    # Read only config NAMES (including include files), then disable every driver.
    keys,truncated,_ = _run(command+['config','--includes','--null','--name-only','--get-regexp',r'^filter\..*\.(clean|smudge|process|required)$'],selected,allowed=(0,1))
    names = keys.decode('utf-8',errors='strict').split('\0') if keys else []
    names = [key for key in names if key]
    if truncated or len(names)>256 or any(not re.fullmatch(r'filter\.[^\x00\r\n=]+\.(clean|smudge|process|required)',key) for key in names):
        raise ToolError('git_config','Git 过滤器配置过多或格式异常，未继续执行查询。')
    for key in names: command.extend(['-c',key+'='+('false' if key.endswith('.required') else '')])
    omitted = 0
    if name=='git_status': args = ['status','--porcelain=v1','--branch','--untracked-files=normal','--ignore-submodules=all','--','.']
    elif name=='git_log': args = ['log','--no-ext-diff','--no-textconv','--no-show-signature','--no-decorate','--format=%H %aI %s','-n',str(arguments.get('limit',20)),'--','.']
    else:
        diff = ['diff','--no-ext-diff','--no-textconv','--no-color','--ignore-submodules=all','--relative']+(['--cached'] if arguments.get('staged',False) else [])
        changed,truncated,_ = _run(command+diff+['--name-only','-z','--','.'],selected)
        if truncated: raise ToolError('git_size','变更文件列表过大，请在更小的项目子目录查询差异。')
        paths = []
        for filename in changed.decode('utf-8',errors='strict').split('\0'):
            if not filename: continue
            try: native.path(str(selected/filename))
            except ToolError:
                omitted += 1
                continue
            paths.append(':(literal)'+filename)
        if sum(len(path)+3 for path in paths)>16000:
            raise ToolError('git_size','变更路径过多，请在更小的项目子目录查询差异。')
        args = diff+['--src-prefix=a/','--dst-prefix=b/','--',*paths]
    raw,truncated,_ = _run(command+args,selected) if name!='git_diff' or paths else (b'',False,0)
    return {'path':str(selected),'repository':str(root),'tool':name,'text':SECRET_PATTERN.sub('[疑似凭据已隐藏]',raw.decode('utf-8',errors='replace')),
            'truncated':truncated,'read_only':True,'protected_files_omitted':omitted,
            'scope':'所选目录及其子目录；不抓取远端、不修改仓库；差异内容跳过文件工具禁止访问的路径。'}
