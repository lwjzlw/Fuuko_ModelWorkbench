"""MW entries for composing scores, rendering them and editing a live REAPER project."""
from pathlib import Path
import re

import music_compose
from music_scene_examples import SCENES


def _spec(name, description, properties=None, required=()):
    return {'name': name, 'description': description, 'parameters': {
        'type': 'object', 'properties': properties or {}, 'required': list(required),
        'additionalProperties': False}}


_SCORE = {'type': 'object', 'description': '完整的 JSON 谱面对象。先调用 music_score_example 取格式样本，再修改各声部。'}
_TRACK = {'type':'integer','minimum':0,'description':'轨道索引，从 0 开始。'}
_ITEM = {'type':'integer','minimum':0,'description':'该轨的片段索引，从 0 开始。'}
_CONTROLLER = {'type':'integer','minimum':0,'maximum':127,'description':'控制器编号，例如 CC11 表情、CC64 踏板。'}
_CHANNEL = {'type':'integer','minimum':0,'maximum':15,'description':'MIDI 通道，从 0 开始。'}
SPECS = {
    'composition': [
        _spec('music_score_example', '取可编辑谱面。scene 可选乐句、舞曲或长段落动机再现等场景，expressive=true 可取八小节问答。',
              {'expressive': {'type': 'boolean', 'description': '使用八小节问答谱例。'},
               'scene': {'type': 'string', 'enum':list(SCENES), 'description':'场景谱例，与 expressive=true 二选一。'}}),
        _spec('music_score_review', '编曲审听参考，检查各段的力度、重复、音域与换气，标出声部重叠与跨段衔接的复听位置。',
              {'score': _SCORE, 'start_section': {'type': 'integer', 'description': '从第几段开始，默认 1。'},
               'limit': {'type': 'integer', 'description': '每页段数，1 到 8。'}}, ('score',)),
        _spec('music_score_theory', '用 music21 审阅和声与调性候选，逐小节比较谱面和弦标记与实际发声的音。',
              {'score': _SCORE, 'start_bar': {'type': 'integer', 'description': '起始小节，从 1 开始。'},
               'limit': {'type': 'integer', 'minimum': 1, 'maximum': 16, 'description': '本页查看的小节数，默认 8。'}}, ('score',)),
        _spec('music_score_guide', '作曲默认分阶段采纳后推进，明确要求一次完成时例外。craft 查流程与写法，instruments 查模板外音源与补充候选，preferences 查通用/单曲偏好并当轮记反馈，schema 查谱面。',
              {'topic': {'type':'string', 'enum':['schema','craft','instruments','preferences'], 'description':'默认 schema。preferences 返回个人库索引、偏好与参考曲记录，附可直接编辑的文件路径。'}}),
        _spec('music_score_validate', '校验 MIDI 编曲谱面的结构和音符参数，不生成文件。',
              {'score': _SCORE}, ('score',)),
    ],
    'composition_write': [
        _spec('music_reaper_doctor', '只读检查本机 REAPER 配置、音源与工程模板。'),
        _spec('music_score_render', '用本机 REAPER 渲染全曲、选轨或局部小节，返回 WAV、电平和时长。每次写入新试听目录。',
              {'bundle': {'type':'string', 'description':'由 music_score_build 生成、含原始谱面与未改动工程的目录。'},
               'tracks': {'type':'array', 'items':{'type':'string','enum':list(music_compose.ROLES)}, 'description':'所选乐器共同渲染为一份 WAV。单轨只传一个名称。'},
               'bars': {'type':'array','minItems':2,'maxItems':2,'items':{'type':'integer','minimum':1},'description':'起止小节均含，单小节可传 [4,4]。'}}, ('bundle',)),
        _spec('music_audio_compare', '绘制两份 WAV 的频谱对照图，时间、频率与色标一致。用于比较编曲版本或分轨试听。',
              {'first':{'type':'string','description':'上图 WAV 路径。'},
               'second':{'type':'string','description':'下图 WAV 路径。'},
               'out':{'type':'string','description':'要新建的 PNG 路径。'}}, ('first','second','out')),
        _spec('music_score_build', '作曲导出工具，将 MIDI 编曲谱面导出到全新目录，默认生成 REAPER 工程。',
              {'score': _SCORE, 'out_dir': {'type': 'string', 'description': '尚不存在的输出目录；相对路径以当前项目为准。'},
               'reaper': {'type': 'boolean', 'description': '默认 true：导出 MIDI 和本机模板工程。false：不需要 REAPER，仅导出 MIDI 包。'}},
              ('score', 'out_dir')),
    ],
    'composition_live': [
        _spec('music_live_inspect', 'TwelveTake 查看连接、活动工程、音符或 MIDI CC 表情与踏板点。',
              {'action': {'type':'string','enum':['status','project','notes'],
                          'description':'status 查桥和启动方法。默认列工程；给轨道索引列片段，同时给片段索引读音符。也可显式选 project 或 notes。'},
               'track_index': _TRACK, 'item_index': _ITEM, 'controller':_CONTROLLER,
               'channel':{**_CHANNEL,'description':'读取 CC 时使用的 MIDI 通道，默认 0。'},
               'offset': {'type':'integer','minimum':0,'description':'分页起点，默认 0。'},
               'limit': {'type':'integer','minimum':1,'maximum':128,'description':'分页数量，默认 64。'}}),
        _spec('music_live_edit', 'TwelveTake 精修 MIDI 音符和 CC。先用 music_live_inspect 读取片段、工程标识和 revision。修改在 REAPER 中可撤销。',
              {'operation': {'type':'string','enum':['set','velocity','ramp','legato','cc'],'description':'set 更新单音，velocity 改力度，ramp 做渐变，legato 做连奏，cc 插入或更新一个控制器点。'},
               'project': {'type':'string','description':'inspect 返回的工程标识，文件路径或未保存标签 ID。'},
               'track_index': _TRACK, 'item_index': _ITEM,
               'revision': {'type':'string','description':'inspect 刚返回的此片段版本。'},
               'note_index': {'type':'integer','minimum':0,'description':'set 或 velocity 的音符索引，从 0 开始。'},
               'pitch': {'type':'integer','minimum':0,'maximum':127,'description':'set 的新 MIDI 音高，C4 为 60。'},
               'velocity': {'type':'integer','minimum':1,'maximum':127,'description':'set 或 velocity 的新力度。'},
               'start_beat': {'type':'number','description':'set 的新起音拍位，或 ramp/legato 的范围起点。素材内四分音符单位。'},
               'end_beat': {'type':'number','description':'set 的新结束拍位，或 ramp/legato 纳入的最晚起音拍位。素材内四分音符单位。'},
               'pitch_low': {'type':'integer','minimum':0,'maximum':127,'description':'ramp/legato 可选的最低 MIDI 音高，含该音。'},
               'pitch_high': {'type':'integer','minimum':0,'maximum':127,'description':'ramp/legato 可选的最高 MIDI 音高，含该音。'},
               'channel': {**_CHANNEL, 'description':'ramp/legato 可按通道筛选，cc 的通道默认 0。'},
               'controller':_CONTROLLER,
               'beat':{'type':'number','description':'cc 点的位置，以素材起点为 0，单位为四分音符。'},
               'value':{'type':'integer','minimum':0,'maximum':127,'description':'cc 点的值，0–127。'},
               'start_velocity': {'type':'integer','minimum':1,'maximum':127,'description':'ramp 的起始力度。'},
               'end_velocity': {'type':'integer','minimum':1,'maximum':127,'description':'ramp 的结束力度。'},
               'max_gap_beats': {'type':'number','description':'legato 允许连接的最大间隔，四分音符单位。'}},
              ('operation','project','track_index','item_index','revision')),
        _spec('music_live_native','搜索或调用 TwelveTake 原生工具，例如新增 MIDI 音符、轨道自动化和混音。列目录或搜索只给 query，给 tool 查看即时 schema；显式给 arguments 才在活动 REAPER 执行。原生操作没有片段 revision 校验。',
              {'query':{'type':'string','description':'按上游工具名匹配英文词，例如 midi、envelope、track。'},
               'offset':{'type':'integer','minimum':0,'description':'搜索起点，从 0 开始。'},
               'limit':{'type':'integer','minimum':1,'maximum':64,'description':'搜索返回项数，默认 20。'},
               'tool':{'type':'string','description':'从实时目录选择的上游工具名，例如 add_midi_note。'},
               'arguments':{'type':'object','description':'执行该操作需要的 JSON 参数，零参数操作用 {}。'}}),
    ],
}


def call(native, name, arguments):
    if name == 'music_score_example':
        return music_compose.example(expressive=arguments.get('expressive', False), scene=arguments.get('scene'))
    if name == 'music_score_review':
        from music_review import review
        return review(arguments['score'], start_section=arguments.get('start_section', 1),
                      limit=arguments.get('limit', 8))
    if name == 'music_score_theory':
        from music_theory import analyze
        return analyze(arguments['score'], start_bar=arguments.get('start_bar', 1),
                       limit=arguments.get('limit', 8))
    if name == 'music_score_guide':
        return music_compose.guide(topic=arguments.get('topic', 'schema'))
    if name == 'music_score_validate':
        return music_compose.validate(arguments['score'])
    if name == 'music_reaper_doctor':
        return music_compose.doctor()
    if name == 'music_live_inspect':
        import music_live
        options = dict(arguments)
        action = options.pop('action', 'notes' if 'item_index' in options else 'project')
        if action == 'status':
            if options:
                raise ValueError('检查连接时只传 action=status。')
            return music_live.status()
        if action == 'notes' and not {'track_index','item_index'} <= options.keys():
            raise ValueError('读取片段音符需要 track_index 和 item_index。')
        if action == 'project' and 'item_index' in options:
            raise ValueError('读取片段音符请使用 action=notes。')
        if 'controller' in options:
            options.setdefault('channel',0)
        result = music_live.inspect(**options)
        if result.get('project'):
            _live_project(native,result['project'])
        return result
    if name == 'music_live_edit':
        import music_live
        values = dict(arguments)
        values['project'] = _live_project(native,values['project'],write=True)
        if values['operation'] == 'cc':
            values.setdefault('channel',0)
        return music_live.edit(**values)
    if name == 'music_live_native':
        import music_live_native
        return music_live_native.run(native=native, **arguments)
    if name == 'music_audio_compare':
        from music_compare import compare
        first = native.path(arguments['first'])
        second = native.path(arguments['second'])
        target = native.path(arguments['out'], write=True)
        native.require_visible_write_rules(target)
        return compare(first, second, target)
    if name == 'music_score_build':
        target = native.path(arguments['out_dir'], write=True)
        native.require_visible_write_rules(target)
        return music_compose.build(arguments['score'], target, reaper=arguments.get('reaper', True))
    if name == 'music_score_render':
        from pathlib import Path
        import music_render
        target = native.path(arguments['bundle'], write=True)
        native.require_visible_write_rules(target)
        for name in ('manifest.json', 'score.json', 'song.rpp'):
            native.path(str(target / name))
        cfg = music_compose.profile()
        if not cfg:
            raise ValueError('本机没有配置 REAPER 模板，先用 music_reaper_doctor 检查。')
        return music_render.render(target, Path(cfg['reaper_exe']), tracks=arguments.get('tracks'), bars=arguments.get('bars'))
    raise ValueError('未知作曲工具。')


def _live_project(native, project, *, write=False):
    if re.fullmatch(r'reaper-unsaved:\{[a-fA-F0-9-]{36}\}', project):
        return project
    target = native.path(project, write=write)
    if native.dev_copy and Path(project).is_absolute() and Path(project).resolve() != target:
        raise ValueError('当前活动工程指向原件。请在 REAPER 中打开任务副本里的工程。')
    if write:
        native.require_visible_write_rules(target)
    return str(target)
