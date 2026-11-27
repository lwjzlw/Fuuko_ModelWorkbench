"""On-demand access to TwelveTake's REAPER MCP server and its guarded MIDI actions."""
from __future__ import annotations
if __name__ == '__main__':  # run by path: the other module folders (see mw_paths.py) become importable
    import sys as _sys, pathlib as _pathlib; _sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
    import mw_paths  # noqa: E402,F401

import asyncio
import hashlib
import importlib.metadata
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys


VERSION = '1.11.0'
ACTION = 'TwelveTake - MIDI Bridge.lua'
_HERE = Path(__file__).resolve()


def _paths():
    import music_compose
    cfg = music_compose.profile()
    default = Path(cfg['resource_dir']) / 'Scripts' / 'mcp_bridge_data' if cfg else None
    bridge = os.environ.get('REAPER_BRIDGE_DIR') or default
    if not bridge or not Path(bridge).is_absolute():
        raise ValueError('需要本机 REAPER 配置或绝对路径 REAPER_BRIDGE_DIR。')
    import local_settings
    configured = os.environ.get('FUUKO_TWELVETAKE_PYTHON') or local_settings.interpreter('twelvetake_python')
    if not configured:
        raise ValueError('请在独立 Python 中安装 twelvetake-reaper-mcp 后，在 local_settings.json 设置 twelvetake_python'
                         '（或环境变量 FUUKO_TWELVETAKE_PYTHON）为该解释器的绝对路径。')
    python = Path(configured)
    if not python.is_absolute():
        raise ValueError('twelvetake_python / FUUKO_TWELVETAKE_PYTHON 需要解释器绝对路径。')
    return python, Path(bridge)


def _run(request):
    python, bridge = _paths()
    if not python.is_file():
        raise ValueError(f'请在独立 Python 中安装 twelvetake-reaper-mcp=={VERSION} 和 mcp==1.30.0，并设置 FUUKO_TWELVETAKE_PYTHON。')
    if not bridge.is_dir():
        raise ValueError(f'请在 REAPER Actions 搜索并运行 {ACTION}。')
    try:
        result = subprocess.run([str(python), '-I', '-B', '-X', 'utf8', str(_HERE), '--worker'],
                                input=json.dumps(request), capture_output=True, encoding='utf-8', timeout=45,
                                env={**os.environ, 'REAPER_BRIDGE_DIR':str(bridge), 'REAPER_FILE_TIMEOUT':'4'},
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except subprocess.TimeoutExpired as exc:
        raise ValueError('TwelveTake 响应超时。请在 REAPER 检查当前片段并重新读取音符。') from exc
    if result.returncode:
        raise ValueError('本机 TwelveTake 进程异常退出。' + result.stderr.strip()[-650:])
    message = json.loads(result.stdout)
    if 'error' in message:
        detail = message['error']
        folded = detail.lower()
        if 'changed. inspect' in folded:
            raise ValueError('工程、活动素材或 MIDI 已变化，请重新读取音符。')
        if 'fuukomidibridge' in folded or 'timeout' in folded or 'timed out' in folded:
            raise ValueError(f'实时桥尚未响应，请在 REAPER 动作列表运行 {ACTION}。')
        raise ValueError('实时 MIDI 操作未完成。' + detail)
    return message


def status():
    try:
        python, bridge = _paths()
    except ValueError as exc:
        return {'installed':False, 'connected':False, 'action':ACTION, 'detail':str(exc)}
    state = {'installed':python.is_file() and (bridge.parent / ACTION).is_file()
                        and (bridge.parent / 'reaper_mcp_bridge.lua').is_file(),
             'connected':False, 'action':ACTION, 'python':str(python), 'bridge_dir':str(bridge),
             'upstream_mcp':{'command':str(python),'args':['-I','-m','reaper_mcp_server'],
                             'env':{'REAPER_BRIDGE_DIR':str(bridge)}}}
    try:
        state.update(_run({'op':'status'}), connected=True)
    except (OSError, ValueError) as exc:
        state['detail'] = str(exc)
    return state


def _integer(value, name, low=0, high=None):
    if type(value) is not int or value < low or (high is not None and value > high):
        allowed = f'{low} 至 {high}' if high is not None else f'大于或等于 {low}'
        raise ValueError(f'参数 {name} 需要{allowed}的整数。')
    return value


def inspect(track_index=None, item_index=None, *, offset=0, limit=64, controller=None, channel=None):
    if item_index is not None and track_index is None:
        raise ValueError('item_index 需要 track_index。')
    for name, value in [('track_index', track_index), ('item_index', item_index)]:
        if value is not None:
            _integer(value,name)
    filters = {}
    if controller is not None or channel is not None:
        if item_index is None:
            raise ValueError('读取控制器需要指定轨道和 MIDI 片段。')
        filters = {'controller':_integer(controller,'controller',0,127),'channel':_integer(channel,'channel',0,15)}
    return _run({'op':'inspect', 'track':track_index, 'item':item_index,
                 'filters':filters,'offset':_integer(offset,'offset'), 'limit':_integer(limit,'limit',1,128)})


def edit(operation, project, track_index, item_index, *, revision, note_index=None, velocity=None,
         start_beat=None, end_beat=None, start_velocity=None, end_velocity=None, max_gap_beats=None,
         pitch=None, pitch_low=None, pitch_high=None, channel=None, controller=None, beat=None, value=None):
    if not isinstance(project,str) or not (Path(project).is_absolute() or
            re.fullmatch(r'reaper-unsaved:\{[0-9a-fA-F-]{36}\}',project)):
        raise ValueError('目标工程需要使用 inspect 返回的工程路径或未保存标签标识。')
    if not isinstance(revision,str) or not re.fullmatch('[0-9a-f]{64}',revision):
        raise ValueError('请使用 inspect 返回的 MIDI 版本 revision。')
    values = {name:value for name,value in [('note_index',note_index), ('velocity',velocity), ('start_beat',start_beat),
              ('end_beat',end_beat), ('start_velocity',start_velocity), ('end_velocity',end_velocity),
              ('max_gap_beats',max_gap_beats),('pitch',pitch),('pitch_low',pitch_low),('pitch_high',pitch_high),
              ('channel',channel),('controller',controller),('beat',beat),('value',value)] if value is not None}
    fields = {'velocity':{'note_index','velocity'}, 'ramp':{'start_beat','end_beat','start_velocity','end_velocity'},
              'legato':{'start_beat','end_beat','max_gap_beats'},'cc':{'controller','channel','beat','value'}}
    if operation == 'legato':
        values.setdefault('max_gap_beats',0.25)
    if operation == 'set':
        if note_index is None or len(values)<2 or values.keys()-{'note_index','pitch','velocity','start_beat','end_beat'}:
            raise ValueError('修改单音需要 note_index 及 pitch、velocity、start_beat、end_beat 中至少一项。')
    else:
        optional = {'pitch_low','pitch_high','channel'} if operation in ('ramp','legato') else set()
        if operation not in fields or set(values)-optional != fields[operation]:
            raise ValueError(f'操作 {operation} 的必要参数为 {sorted(fields.get(operation, set()))}')
    for name,value in values.items():
        if 'velocity' in name:
            _integer(value,name,1,127)
        elif name == 'note_index':
            _integer(value,name)
        elif name.startswith('pitch') or name in ('channel','controller','value'):
            _integer(value,name,0,15 if name=='channel' else 127)
        elif type(value) not in (int,float) or not math.isfinite(value) or (name == 'max_gap_beats' and value < 0):
            raise ValueError(f'参数 {name} 需要有效的拍位。')
    if pitch_low is not None and pitch_high is not None and pitch_low>pitch_high:
        raise ValueError('最低音高应小于或等于最高音高。')
    if start_beat is not None and end_beat is not None and end_beat <= start_beat:
        raise ValueError('结束拍位应晚于开始拍位。')
    return _run({'op':'edit','operation':operation,'project':project,'revision':revision,'values':values,
                 'track':_integer(track_index,'track_index'),'item':_integer(item_index,'item_index')})


def _register_methods():
    """Expose the guarded project and item operations through the pinned stdio process."""
    import reaper_mcp_server as upstream

    @upstream.mcp.tool()
    async def fuuko_bridge_status() -> dict:
        return await upstream.reaper_call('FuukoMidiBridge')

    @upstream.mcp.tool()
    async def fuuko_items(track: int) -> dict:
        return await upstream.reaper_batch(('FuukoProjectIdentity',),('GetTrackItems',track))

    @upstream.mcp.tool()
    async def fuuko_project() -> dict:
        return await upstream.reaper_batch(('FuukoProjectIdentity',),('GetProjectSummary',))

    @upstream.mcp.tool()
    async def fuuko_midi(track: int, item: int, operation: str, values: dict, project: str = '', state: str = '',
                         offset: int = 0, limit: int = 64) -> dict:
        check = ('FuukoMidiTarget', track, item)
        read = ('GetMIDINotes',track,item)
        if operation == 'inspect_cc':
            return await upstream.reaper_batch(check,('FuukoReadCC',track,item,values['controller'],values['channel'],offset,limit))
        if operation == 'inspect':
            reply = await upstream.reaper_batch(check,read)
            if reply.get('ok'):
                notes = reply['results'][1]['notes']
                reply['results'][1]['notes'] = notes[offset:offset+limit]
            return reply
        if not project or not state:
            return {'ok':False,'error':'A project identifier and revision are required.'}
        if operation == 'cc':
            token = upstream.undo_label.set('TwelveTake MIDI CC ' + str(values['controller']))
            try:
                result = await upstream.reaper_batch((*check,project,state),('FuukoSetCC',track,item,values),check)
                if not result.get('ok'):
                    return result
                _, change, target = result['results']
                return {'ok':True,'target':target,'point':change['point'],'changed_count':change['changed_count']}
            finally:
                upstream.undo_label.reset(token)
        if operation == 'velocity':
            write = ('SetMIDINoteVelocity',track,item,values['note_index'],values['velocity'])
        elif operation == 'set':
            write = ('FuukoSetMidiNote',track,item,values)
        else:
            bounds = {key:val for key,val in values.items() if key in ('start_beat','end_beat','pitch_low','pitch_high','channel')}
            if operation == 'ramp':
                write = ('RampMIDINoteVelocities',track,item,values['start_velocity'],values['end_velocity'],bounds)
            elif operation == 'legato':
                write = ('LegatoMIDINotes',track,item,'connect','chordal',values['max_gap_beats'],1.0,bounds)
            else:
                return {'ok':False,'error':'Unknown MIDI operation.'}
        token = upstream.undo_label.set('TwelveTake MIDI ' + operation)
        try:
            # The target check, edit and readback run in the same REAPER dispatch cycle.
            reply = await upstream.reaper_batch((*check,project,state),read,write,check,read)
            if not reply.get('ok'):
                return reply
            _, before, changed, after, current = reply['results']
            if len(before['notes']) != len(current['notes']):
                return {'ok':False,'error':'Note count changed during the edit; inspect again.'}
            if operation == 'set':
                old = before['notes'][values['note_index']]
                new = current['notes'][changed['note_index']]
                changes = [new] if old != new else []
                note_index = changed['note_index']
            else:
                changes = [new for old,new in zip(before['notes'],current['notes']) if old != new]
                note_index = values.get('note_index')
            return {'ok':True, 'target':after,'note_index':note_index,'changed_count':len(changes),
                    'changed_notes':changes[:limit],'truncated':len(changes)>limit}
        finally:
            upstream.undo_label.reset(token)
    upstream.mcp.run()


def _revision(target):
    return hashlib.sha256(json.dumps([target['project'],target['state']], ensure_ascii=False).encode()).hexdigest()


def _page(rows, offset, limit):
    return {'total':len(rows),'offset':offset,'next_offset':offset+limit if offset+limit < len(rows) else None}


async def _request(request):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    if importlib.metadata.version('twelvetake-reaper-mcp') != VERSION:
        raise ValueError(f'需要 TwelveTake {VERSION}。')
    params = StdioServerParameters(command=sys.executable, args=['-I','-B','-X','utf8',str(_HERE),'--stdio'],
                                   env={name:os.environ[name] for name in ('REAPER_BRIDGE_DIR','REAPER_FILE_TIMEOUT')})
    with open(os.devnull,'w') as log:
        async with stdio_client(params,errlog=log) as (reader,writer), ClientSession(reader,writer) as session:
            await session.initialize()
            async def call(name, args):
                answer = await session.call_tool(name,args)
                if answer.isError:
                    raise ValueError(answer.content[0].text)
                data = answer.structuredContent or json.loads(answer.content[0].text)
                if not data.get('ok'):
                    raise ValueError(data.get('error') or f'{name} failed')
                return data
            # Leave the task-group contexts normally so user-facing validation errors stay intact.
            try:
                return await _operate(request,call)
            except ValueError as exc:
                return {'error':str(exc)}


async def _operate(req, call):
    await call('fuuko_bridge_status',{})
    if req['op'] == 'status':
        return {'version':VERSION}
    track, item = req['track'], req['item']
    offset, limit = req.get('offset',0), req.get('limit',64)
    if track is None:
        identity, summary = (await call('fuuko_project',{}))['results']
        project = identity['project']
        rows = summary['tracks']
        return {'project':project,'tempo':summary['tempo'],'tracks':[
            {'index':row['index'],'name':row['name']} for row in rows[offset:offset+limit]], **_page(rows,offset,limit)}
    if item is None:
        # Fetch the project and the indexed track in a single host cycle.
        meta = await call('fuuko_items',{'track':track})
        project, listing = meta['results']
        rows = listing['items']
        return {'project':project['project'], 'track_index':track, 'items':rows[offset:offset+limit], **_page(rows,offset,limit)}
    cc_edit = req.get('operation') == 'cc'
    filters = req.get('filters',{}) or ({k:req['values'][k] for k in ('controller','channel')} if cc_edit else {})
    args = {'track':track,'item':item,'values':filters,'operation':'inspect_cc' if filters else 'inspect',
            'offset':offset,'limit':limit}
    target, content = (await call('fuuko_midi',args))['results']
    if req['op'] == 'edit':
        if Path(req['project']) != Path(target['project']) or _revision(target) != req['revision']:
            raise ValueError('Project, take or MIDI notes changed. Inspect the item again.')
        values = req['values']
        if req['operation'] in ('velocity','set') and values['note_index'] >= target['note_count']:
            raise ValueError('note_index 超出片段音符数量。')
        args.update(operation=req['operation'],values=values,project=target['project'],state=target['state'])
        data = await call('fuuko_midi',args)
        target = data['target']
        fields = ('changed_count','point') if cc_edit else ('changed_count','changed_notes','truncated','note_index')
        return {'project':target['project'],'track_index':track,'item_index':item,'revision':_revision(target),
                **{key:data[key] for key in fields}}
    if filters:
        return {'project':target['project'],'track_index':track,'item_index':item,'take_name':target['take_name'],
                'revision':_revision(target),**filters,'points':content['points'] or [],'total_points':content['total'],
                **_page(range(content['total']),offset,limit)}
    return {'project':target['project'], 'track_index':track, 'item_index':item, 'take_name':target['take_name'],
            'revision':_revision(target),'notes':content['notes'], **_page(range(target['note_count']),offset,limit)}


if __name__ == '__main__':
    if sys.argv[1:] == ['--stdio']:
        _register_methods()
    elif sys.argv[1:] == ['--worker']:
        try:
            result = asyncio.run(_request(json.load(sys.stdin)))
        except Exception as exc:
            result = {'error':f'TwelveTake: {exc}. 在 REAPER Actions 运行 {ACTION}。'}
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
