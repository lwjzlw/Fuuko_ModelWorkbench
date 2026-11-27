"""Discover and call the installed TwelveTake server through MW's bounded stdio client."""
from contextlib import closing
import json
import os
from pathlib import Path
import re

from mcp_protocol import Client, MCPError
from music_live import _paths


def _catalog(client):
    rows = {}
    cursor = None
    seen_cursors = set()
    while True:
        page = client.request('tools/list', {'cursor':cursor} if cursor else {})
        for row in page['tools']:
            rows[row['name']] = row
        cursor = page.get('nextCursor')
        if not cursor:
            return rows
        if cursor in seen_cursors or len(seen_cursors) >= 64:
            raise ValueError('原生工具目录的分页无效。')
        seen_cursors.add(cursor)


def _invoke(client, name, args, *, show_upstream_error=False):
    try:
        reply = client.request('tools/call', {'name':name, 'arguments':args})
    except MCPError as exc:
        raise ValueError(f'原生工具 {name} 的执行结果未确认。请先读取 REAPER 状态。{exc}') from exc
    payload = reply.get('structuredContent')
    if payload is None:
        content = reply.get('content', [])
        message = content[0].get('text','') if content else ''
        try:
            payload = json.loads(message)
        except ValueError:
            payload = message
    if reply.get('isError') or (isinstance(payload, dict) and payload.get('ok') is False):
        reason = str(payload.get('error') if isinstance(payload, dict) else payload)
        if any(word in reason.lower() for word in ('timed out','timeout','no response')):
            raise ValueError(f'原生工具 {name} 响应超时，执行结果未确认。请先读取 REAPER 状态。')
        if show_upstream_error:
            raise ValueError(f'原生工具 {name} 返回错误。{reason[:1000]}')
        raise ValueError(f'原生工具 {name} 返回错误。请检查本机连接、目标和该工具的参数。')
    return payload


def _host_arguments(native, client, row, arguments):
    """Resolve explicit file targets and the live project in the current MW context."""
    if native.mode != 'full':
        raise ValueError('实时操作需要完全访问模式。')
    write = row.get('annotations', {}).get('readOnlyHint') is not True
    if native.dev_copy and write:
        # Raw tools dispatch against the foreground tab, with no atomic project guard.
        raise ValueError('开发副本模式中，原生写入无法绑定工程副本。请使用精修工具，或在普通项目的完全访问模式操作活动 REAPER。')
    summary = _invoke(client, 'get_project_summary', {})
    if summary.get('project_path'):
        project = native.path(summary['project_path'], write=write)
        if project != Path(summary['project_path']).resolve():
            raise ValueError('当前活动工程指向原件。请在 REAPER 中打开任务副本里的工程。')
        if write:
            native.require_visible_write_rules(project)
    result = dict(arguments)
    for key in {'path','file_path','output_path'} & result.keys():
        output = key == 'output_path'
        path = native.path(result[key], write=output)
        if output:
            native.require_visible_write_rules(path)
        result[key] = str(path)
    return result


def run(tool=None, arguments=None, query='', offset=0, limit=20, *, native=None):
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 64:
        raise ValueError('分页起点 offset 从 0 开始，limit 可取 1–64。')
    if tool is not None and not re.fullmatch(r'[a-zA-Z0-9_.:-]{1,128}',tool):
        raise ValueError('请从原生工具目录选择工具名。')
    if (tool and (query or offset or limit != 20)) or (arguments is not None and not tool):
        raise ValueError('搜索使用 query、offset 或 limit。查看参数或执行请指定 tool。')
    if arguments is not None and (not isinstance(arguments, dict) or
            len(json.dumps(arguments,ensure_ascii=False,allow_nan=False)) > 50000):
        raise ValueError('调用参数 arguments 需要不超过 50000 字符的 JSON 对象。')
    python, bridge = _paths()
    if not python.is_file():
        raise ValueError('未找到已安装的 TwelveTake，请用 fuuko-compose live status 查看配置。')
    env = {k:v for k,v in os.environ.items() if k.upper() in (
        'SYSTEMROOT','WINDIR','HOMEDRIVE','HOMEPATH','USERPROFILE','HOME','APPDATA','LOCALAPPDATA','TEMP','TMP','PATH')}
    env['REAPER_BRIDGE_DIR'] = str(bridge)
    workspace = native.workspace if native is not None else Path.cwd()
    command = [str(python), '-I','-B','-X','utf8','-m','reaper_mcp_server']
    with closing(Client(command, workspace, env)) as client:
        rows = _catalog(client)
        if tool is None:
            words = query.casefold().split()
            names = sorted(name for name in rows if all(word in name.casefold() for word in words))
            page = names[offset:offset+limit]
            return {'total':len(names), 'offset':offset, 'next_offset':offset+limit if offset+limit<len(names) else None,
                    'tools':[{'name':name, 'summary':(rows[name].get('description') or '').strip().split('\n')[0][:160]}
                             for name in page]}
        if tool not in rows:
            raise ValueError(f'未找到 TwelveTake 原生工具 {tool}。可先传 query 搜索。')
        row = rows[tool]
        if arguments is None:
            return {key:row[key] for key in ('name','description','inputSchema','annotations') if key in row}
        schema = row['inputSchema']
        missing = set(schema.get('required',[])) - arguments.keys()
        unknown = arguments.keys() - schema.get('properties',{}).keys()
        if missing or unknown:
            raise ValueError(f'原生工具 {tool} 参数不符。缺少 {sorted(missing)}，未知 {sorted(unknown)}。请先查看工具参数。')
        if native is not None:
            arguments = _host_arguments(native,client,row,arguments)
        result = _invoke(client,tool,arguments,show_upstream_error=native is None)
        rendered = json.dumps(result, ensure_ascii=False, allow_nan=False)
        if len(rendered) > 48000:
            return {'tool':tool,'truncated':True,'characters':len(rendered),'preview':rendered[:12000],
                    'note':'结果较长。可用只读工具按轨道、片段或字段查看细节。'}
        return {'tool':tool,'result':result}
