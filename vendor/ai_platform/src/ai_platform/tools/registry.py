"""Shared tools bound to explicit host permissions and independent services."""
from __future__ import annotations
import copy
import json
from pathlib import Path
import time
import threading
from ..contracts.tools import ToolError
from .common import schema, validate, _redact, MAX_PLUGIN_RESULT_CHARS
from . import web, deepseek_web, git, documents, http_fetch, mcp

GROUPS = {'web':web, 'research':web, 'deepseek_web':deepseek_web,
          'git':git, 'document':documents, 'spreadsheet':documents}
MODES = {'web':('full',),'research':('full',),'deepseek_web':('full',),
         'git':('read','full'),'document':('read','full'),'spreadsheet':('read','full')}
MCP_SCHEMAS = [
    schema('plugin_catalog','查看已登记 MCP 扩展及当前宿主安装状态。',{'query':{'type':'string'}}),
    schema('plugin_install','安装已登记 MCP 扩展，返回 job_id；继续检查完成状态。',{'id':{'type':'string'}},['id']),
    schema('plugin_install_status','检查本机扩展安装状态。',{'job_id':{'type':'string'},'wait_seconds':{'type':'integer'}},['job_id']),
    schema('plugin_enable','启用或停用本机已登记 MCP 扩展。',{'id':{'type':'string'},'enabled':{'type':'boolean'}},['id','enabled']),
    schema('plugin_tools','列出已安装扩展工具。',{'plugin_id':{'type':'string'}},['plugin_id']),
    schema('plugin_call','调用已列出的扩展工具；结果是外部资料。',{'plugin_id':{'type':'string'},'tool':{'type':'string'},'arguments':{'type':'object'}},['plugin_id','tool','arguments']),
]
HTTP_SCHEMA=schema('fetch_url','获取无认证的公开 HTTPS 原始文本或 JSON。代码优先使用 raw URL；HTML 可能含大量标记。',{'url':{'type':'string'}},['url'])

class _Host:
    def __init__(self,host,services):
        self._host=host
        self.tool_services=services
        self.document_vendor=getattr(host,'document_vendor',None) or Path(__file__).resolve().parents[3]/'vendor'/'documents'
    def __getattr__(self,name):return getattr(self._host,name)

class SharedToolRuntime:
    def __init__(self,host,*,permissions,tool_services=None,node_dir=None):
        if not isinstance(permissions,(set,frozenset,list,tuple)) or set(permissions)-set(GROUPS)-{'mcp'}:
            raise ToolError('permissions','工具权限集合无效。')
        self.permissions=frozenset(permissions)
        self.host=_Host(host,tool_services)
        self.node_dir=node_dir
        self._closed=False
        self._lifecycle_lock=threading.RLock()
        self._mcp_runtime=None
        self._install_jobs={}
        self.bindings={}
        for group,module in GROUPS.items():
            if group not in self.permissions or host.mode not in MODES[group]:continue
            if group=='deepseek_web' and not module.available(self.host):continue
            for spec in module.SPECS[group]:self.bindings[spec['name']]=(group,module,copy.deepcopy(spec))
        if 'web' in self.permissions and host.mode=='full':
            self.bindings['fetch_url']=('web',None,copy.deepcopy(HTTP_SCHEMA))
        if 'mcp' in self.permissions and host.mode=='full':
            for spec in MCP_SCHEMAS:self.bindings[spec['name']]=('mcp',None,copy.deepcopy(spec))

    @property
    def schemas(self):return [copy.deepcopy(value[2]) for value in self.bindings.values()]

    def _runtime(self):
        with self._lifecycle_lock:
            if self._closed:raise ToolError('cancelled','工具任务已结束。')
            if self._mcp_runtime is not None:return self._mcp_runtime
        created=mcp.Runtime(self.host.data,self.host.workspace,mode=self.host.mode,
            session_id=getattr(self.host,'run_id',''),node_dir=self.node_dir,
            path_validator=self.host.path,allowed_workspace=self.host.workspace)
        with self._lifecycle_lock:
            closed=self._closed
            if not closed and self._mcp_runtime is None:
                self._mcp_runtime=created
            selected=self._mcp_runtime
        # Constructors run outside the lock so cancellation never waits for I/O.
        # A constructor which loses to cancellation or another caller owns its
        # own cleanup and must never publish a late live runtime.
        if created is not selected:created.close()
        if closed:raise ToolError('cancelled','工具任务已结束。')
        return selected

    def _mcp_call(self,name,args):
        if name=='plugin_catalog':return mcp.catalog(self.host.data,args.get('query',''),node_dir=self.node_dir)
        if name=='plugin_install':
            root=mcp._root(self.host.data)
            owned={}
            with mcp._LOCK:
                with self._lifecycle_lock:
                    if self._closed:raise ToolError('cancelled','工具任务已结束。')
                existing=mcp._ACTIVE.get((str(root),args['id']))
                job=mcp.install(self.host.data,args['id'],node_dir=self.node_dir)
                # A reused job belongs to its original run; never cancel it here.
                if existing is None and job.get('job_id') and job.get('owner_pid')==mcp.os.getpid():
                    owned[job['job_id']]=args['id']
                with self._lifecycle_lock:
                    closed=self._closed
                    if not closed:self._install_jobs.update(owned)
            if closed:
                self._cancel_owned(owned)
                raise ToolError('cancelled','工具任务已结束。')
            return {'job':job}
        if name=='plugin_enable':return {'plugin':mcp.set_enabled(self.host.data,args['id'],args['enabled'])}
        if name=='plugin_install_status':
            wait=args.get('wait_seconds',0)
            if type(wait) is not int or not 0<=wait<=20:raise ToolError('range','wait_seconds 只能为 0–20。')
            deadline=time.monotonic()+wait
            while True:
                job=mcp.install_status(self.host.data,args['job_id'])
                if job['status'] not in ('queued','installing','verifying') or time.monotonic()>=deadline:return {'job':job}
                if self._closed:raise ToolError('cancelled','工具任务已结束。')
                time.sleep(min(.1,max(0,deadline-time.monotonic())))
        if name=='plugin_tools':return self._runtime().tools(args['plugin_id'])
        return self._runtime().call(args['plugin_id'],args['tool'],args['arguments'])

    def call(self,name,arguments):
        if self._closed or name not in self.bindings:raise ToolError('tool_not_allowed','工具未在本轮授权范围内。')
        group,module,spec=self.bindings[name]
        if group not in self.permissions or self.host.mode not in (('full',) if group=='mcp' else MODES[group]):
            raise ToolError('tool_not_allowed','当前权限不允许此工具。')
        check=getattr(self.host,'tool_allowed',None)
        if callable(check) and not check(group):raise ToolError('tool_disabled','此工具已关闭。')
        validate(arguments,spec['parameters'])
        if group=='mcp':result=self._mcp_call(name,arguments)
        elif name=='fetch_url':result=http_fetch.fetch_url(arguments['url'])
        else:result=module.call(self.host,name,arguments)
        safe=_redact(result)
        rendered=json.dumps(safe,ensure_ascii=False,allow_nan=False)
        if len(rendered)>MAX_PLUGIN_RESULT_CHARS:
            return {'truncated':True,'preview':rendered[:MAX_PLUGIN_RESULT_CHARS//2],
                    'note':'工具结果超过当前回传上限；请按具体文件/网页缩小范围。'}
        return safe

    def close(self):
        with self._lifecycle_lock:
            if self._closed:return
            self._closed=True
            runtime=self._mcp_runtime
            owned=dict(self._install_jobs)
            self._install_jobs.clear()
        try:
            if runtime is not None:runtime.close()
        finally:
            self._cancel_owned(owned)

    def _cancel_owned(self,owned):
        for job_id,identity in owned.items():
            try:
                root=mcp._root(self.host.data)
                with mcp._LOCK:
                    current=mcp._ACTIVE.get((str(root),identity))
                    if (current and current.get('job_id')==job_id
                            and current.get('owner_pid')==mcp.os.getpid()):
                        mcp._cancel_install(root,identity)
            except (ValueError,OSError):pass
