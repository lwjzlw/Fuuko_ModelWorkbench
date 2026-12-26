"""Reviewed local work plugins. Settings cannot load arbitrary Python or commands."""
from __future__ import annotations
import copy
import importlib
import importlib.util
import json
import os
import re
from pathlib import Path
import shutil
import threading
import uuid

_LOCK = threading.RLock()
MAX_PLUGIN_RESULT_CHARS = 60000
_SENSITIVE_FIELD = re.compile(r'(?i)^(?:api[-_ ]?key|password|passwd|secret|(?:access|refresh|auth|id)[-_ ]?token|token|authorization|cookie|private[-_ ]?key)$')


def _redact(value):
    from native_tools import SECRET_PATTERN
    if isinstance(value,dict):
        return {SECRET_PATTERN.sub('[疑似凭据已隐藏]',str(key)):
                '[疑似凭据已隐藏]' if _SENSITIVE_FIELD.fullmatch(str(key)) else _redact(item)
                for key,item in value.items()}
    if isinstance(value,list):return [_redact(item) for item in value]
    if isinstance(value,str):return SECRET_PATTERN.sub('[疑似凭据已隐藏]',value)
    return value
CATALOG = [
    {'id':'project_team','name':'项目组协作','module':'plugin_team','modes':['full'],
     'description':'项目组分工、跨来源派发、成员沟通与成果验收，仅当前项目组可用。','source':'本机工作台'},
    {'id':'composition','name':'作曲谱面','module':'plugin_composition','modes':['read','full'],
     'description':'分阶段作曲，采纳后推进。主动比较本机与补充音源，按通用/单曲范围记录反馈。工具箱搜“作曲”查流程与写法。','source':'本机作曲工具'},
    {'id':'composition_write','name':'作曲导出（MIDI 与 REAPER）','module':'plugin_composition','modes':['full'],
     'description':'查看本机音色，把谱面导出为 MIDI 和 REAPER 工程。可按小节与声部试听，用两版 WAV 对照频谱。工具箱搜索“作曲”。','source':'本机作曲工具'},
    {'id':'composition_live','name':'TwelveTake · REAPER 实时编辑','module':'plugin_composition','modes':['full'],
     'description':'在 REAPER 动作列表运行 TwelveTake - MIDI Bridge.lua，工具箱搜“TwelveTake”。可精修单音、渐强、连奏与 CC，或查原生操作新增音符、编辑轨道自动化。','source':'本机 TwelveTake REAPER MCP'},
    {'id':'dsh','name':'DSH 兼容工具','module':'plugin_dsh','modes':['full'],
     'description':'列出、查看和调用已审阅登记的 DSH 纯工具插件。源码变化后需重新登记。','source':'本机已审阅 DSH 插件'},
    {'id':'document','name':'文档读取','module':'plugin_documents','modes':['read','full'],
     'description':'按页读取 PDF、按段读取 DOCX 和文本，可继续读取长文后面的内容。','source':'本机解析 · pypdf / openpyxl'},
    {'id':'spreadsheet','name':'表格分析','module':'plugin_documents','modes':['read','full'],
     'description':'查看 CSV、TSV、XLSX 的工作表和行列数据。公式仅返回已有缓存，不执行宏。','source':'本机解析 · openpyxl'},
    {'id':'office','name':'Office 结构查看','module':'plugin_office','modes':['read','full'],
     'description':'查看 DOCX 段落/表格、XLSX 单元格与公式、PPTX 幻灯片与形状的结构和序号，供编辑前定位。','source':'本机解析 · python-docx / openpyxl / python-pptx'},
    {'id':'office_write','name':'Office 编辑','module':'plugin_office','modes':['full'],
     'description':'新建或修改 Word/Excel/PowerPoint 文件；覆盖前备份、检测并发改动、原子替换。不执行宏、不重算公式。','source':'本机生成 · python-docx / openpyxl / python-pptx'},
    {'id':'git','name':'Git','module':'plugin_git','modes':['read','full'],
     'description':'查看仓库状态、提交历史和差异；这些专用工具不提交、不推送。','source':'本机 Git'},
    {'id':'web','name':'网页读取','module':'plugin_web','modes':['full'],
     'description':'读取公开 HTTPS 网页正文和链接，不使用浏览器登录资料。','source':'公开网页'},
    {'id':'research','name':'论文检索','module':'plugin_web','modes':['full'],
     'description':'通过 Crossref 检索论文标题、作者、DOI 和可用摘要；返回元数据，不代表全文。','source':'https://api.crossref.org'},
    {'id':'bilibili','name':'B 站阅读','module':'plugin_bilibili','modes':['full'],
     'description':'搜索视频、读字幕/评论，准备本地画面与音轨，按需离线转写；视频阅读技能指导结合时间点看图。部分内容需本机扫码登录。',
     'source':'https://api.bilibili.com'},
    {'id':'deepseek_web','name':'DeepSeek 搜索与抓取','module':'plugin_deepseek_web','modes':['full'],
     'description':'使用独立工具服务，兼容所有聊天模型。仅发送查询词或网址；Search / Fetch 按官方 API 请求计费。',
     'source':'https://api.deepseek.com'},
    {'id':'laozhang_image','name':'老张 API 生图','module':'plugin_laozhang_image','modes':['full'],
     'description':'用提示词生图、参考图编辑或遮罩局部重绘，保存 PNG 或原生动态 GIF 到项目。默认使用老张，也可指定 OpenAI 官方，按所选来源计费。',
     'source':'https://api.laozhang.ai'},
    {'id':'video_generation','name':'首尾帧视频生成','module':'plugin_video_generation','modes':['full'],
     'description':'上传提示词和图片到百炼（默认）或老张，按秒计费，保存无声 MP4。用任务号续查下载。',
     'source':'阿里云百炼 / 老张 API'},
    {'id':'web_video','name':'网页视频制作','module':'plugin_web_video','modes':['full'],
     'description':'用本地 HyperFrames 检查 HTML 动画、按时间预览和导出 MP4；视频制作技能结合构图、字体、镜头节奏和成片复核。',
     'source':'本机 HyperFrames / Chromium / FFmpeg'},
    {'id':'session','name':'会话整理','module':'plugin_session','modes':['full'],
     'description':'会话开头按工作项做逻辑归属并改标题；结尾把临时文件移到 work 下的批次目录并写清单，不删除。',
     'source':'本机工作台'},
    {'id':'preview','name':'网页预览','module':'plugin_preview','modes':['read','full'],
     'description':'用本机无界面 Edge/Chrome 渲染 HTML 或网址并截图，图片交回模型查看；仅支持图片输入的模型可用。',
     'source':'本机浏览器（临时配置，不用登录资料）'},
    {'id':'vision','name':'视觉','module':'plugin_vision','modes':['read','full'],
     'description':'看本地图片、视频抽帧联系表、音频波形/频谱图、媒体信息；完全访问模式还可截桌面或窗口。图片交回模型查看；仅支持图片输入的模型可用。',
     'source':'本机 ffmpeg / ffprobe'},
    {'id':'skills','name':'技能库','module':'skill_library','modes':['read','full'],
     'description':'检索内置、项目 .workbench/skills 和 .agents/skills、宿主登记的技能。按需读取 SKILL.md 和 references/ 文档。',
     'source':'本机受控目录'},
]


def _load_local_plugins():
    try:
        import local_plugins
    except ImportError:
        return [], {}, (), ()
    loaded, loaded_ids = [], set()
    for row in getattr(local_plugins, 'PLUGINS', ()):
        if importlib.util.find_spec(row['module']) is not None:
            loaded.append(copy.deepcopy(row))
            loaded_ids.add(row['id'])
    pack_info = {k: copy.deepcopy(v) for k, v in getattr(local_plugins, 'PACK_INFO', {}).items() if k in loaded_ids}
    routes = tuple((label, pid) for label, pid in getattr(local_plugins, 'ROUTES', ()) if pid in loaded_ids)
    cli_notes = tuple(getattr(local_plugins, 'CLI_NOTES', ())) if loaded_ids else ()
    return loaded, pack_info, routes, cli_notes


_OPTIONAL_PLUGINS, OPTIONAL_PACK_INFO, OPTIONAL_ROUTES, OPTIONAL_CLI_NOTES = _load_local_plugins()
CATALOG.extend(_OPTIONAL_PLUGINS)


def _settings(data_dir):
    path = Path(data_dir)/'plugins.json'
    if not path.exists(): return {}
    if path.stat().st_size > 16384: raise ValueError('插件设置文件过大。')
    try: value = json.loads(path.read_text(encoding='utf-8'))
    except (ValueError, UnicodeError): raise ValueError('插件设置文件格式无效。') from None
    if not isinstance(value,dict) or value.get('version')!=1 or not isinstance(value.get('enabled'),dict):
        raise ValueError('插件设置文件格式无效。')
    enabled = value['enabled']
    ids={item['id'] for item in CATALOG}
    if set(enabled)-ids or any(type(v) is not bool for v in enabled.values()):
        raise ValueError('插件设置包含未知插件或无效开关。')
    return enabled


def catalog(data_dir, *, tool_services=None):
    with _LOCK: enabled=_settings(data_dir)
    result=[]
    for item in CATALOG:
        record={k:copy.deepcopy(v) for k,v in item.items() if k!='module'}
        record['enabled']=enabled.get(item['id'],True)
        record['available']=True; record['tools']=[]
        try:
            module=importlib.import_module(item['module'])
            record['tools']=[s['name'] for s in module.SPECS[item['id']]]
            if item['id']=='laozhang_image' and not module.any_configured(data_dir):
                record['available']=False
                record['status']='尚未配置本机生图凭据'
            if item['id']=='video_generation' and not module.configured(data_dir):
                record['available']=False
                record['status']='尚未配置百炼视频来源或老张凭据'
            if item['id']=='deepseek_web':
                import local_settings
                from ai_platform.tools.services import ToolServiceStore
                service=(tool_services or ToolServiceStore(local_settings.tool_services_dir(data_dir))).snapshot('deepseek')
                record['available']=service['enabled'] and service['configured']
                record['status']='可用' if record['available'] else '工具服务已关闭' if not service['enabled'] else '工具服务未配置密钥'
            if item['id']=='git' and not shutil.which('git'):
                record['available']=False
                record['status']='未找到本机 Git'
        except (ImportError,AttributeError,KeyError):
            record['available']=False
            record['status']='插件组件尚未安装完整'
        record.setdefault('status','可用' if record['enabled'] else '已关闭')
        result.append(record)
    return {'plugins':result,'notes':['开关控制专用工具；完全访问模式仍保留已有文件与命令能力。','纯聊天不调用工作插件。关闭后会在后续工具调用前检查；重新开启在下一轮任务提供工具。']}


def set_enabled(data_dir,identity,enabled):
    if identity not in {row['id'] for row in CATALOG} or type(enabled) is not bool:
        raise ValueError('插件或开关无效。')
    root=Path(data_dir); root.mkdir(parents=True,exist_ok=True)
    with _LOCK:
        values=_settings(root); values[identity]=enabled
        path=root/'plugins.json'; temporary=root/('plugins-'+uuid.uuid4().hex+'.tmp')
        try:
            temporary.write_text(json.dumps({'version':1,'enabled':values},ensure_ascii=False,indent=2),encoding='utf-8')
            os.replace(temporary,path)
        finally:
            if temporary.exists():temporary.unlink()
    return catalog(root)


def validate(arguments,spec):
    from native_tools import ToolError
    if not isinstance(arguments,dict):raise ToolError('arguments','工具参数必须是对象。')
    if set(arguments)-set(spec['properties']) or set(spec.get('required',[]))-set(arguments):
        raise ToolError('arguments','工具参数缺少必填字段或含未知字段。')
    for key,value in arguments.items():
        field=spec['properties'][key];type_name=field.get('type')
        good={'string':isinstance(value,str),'integer':type(value) is int,
              'boolean':type(value) is bool,'number':type(value) in (int,float),
              'array':isinstance(value,list),'object':isinstance(value,dict)}.get(type_name,False)
        if not good or ('enum' in field and value not in field['enum']):
            raise ToolError('arguments','工具参数类型或取值无效：'+key)
    if len(json.dumps(arguments,ensure_ascii=False))>50000:
        raise ToolError('arguments','工具参数过长。')


class PluginRuntime:
    def __init__(self,native):
        self.native=native
        # Do not add newly enabled tools in the middle of a model turn; check
        # disabling again on each call, before any I/O or external request.
        self.bindings={}
        for row in catalog(native.data,tool_services=getattr(native,'tool_services',None))['plugins']:
            if not row['enabled'] or not row['available'] or native.mode not in row['modes']:continue
            definition=next(p for p in CATALOG if p['id']==row['id'])
            module=importlib.import_module(definition['module'])
            if hasattr(module, 'available') and not module.available(native):continue
            for spec in module.SPECS[row['id']]:
                self.bindings[spec['name']]=(row['id'],module,copy.deepcopy(spec))

    @property
    def schemas(self):return [copy.deepcopy(row[2]) for row in self.bindings.values()]

    def call(self,name,arguments):
        from native_tools import ToolError,SECRET_PATTERN
        if name not in self.bindings:raise ToolError('plugin_tool','插件工具不在本轮可用列表中。')
        identity,module,spec=self.bindings[name]
        if not _settings(self.native.data).get(identity,True):
            raise ToolError('plugin_disabled','此工作插件已关闭，未执行。')
        validate(arguments,spec['parameters'])
        result=module.call(self.native,name,arguments)
        rendered=json.dumps(result,ensure_ascii=False,allow_nan=False)
        if len(rendered)>MAX_PLUGIN_RESULT_CHARS:raise ToolError('plugin_result','插件结果过长，请缩小读取范围。')
        # Never expose obvious credential strings from imported files/web pages.
        safe=_redact(result)
        if safe!=result:
            return {'content':safe,'redacted':True,
                    'note':'结果含疑似凭据，已隐藏；请勿将此片段写入记忆。'}
        return result
