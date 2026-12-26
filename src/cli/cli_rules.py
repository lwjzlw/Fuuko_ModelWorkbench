"""Workbench conventions for shell-mode CLI sources (Claude Code, agy).

The native loop gives its model a long system prompt and native tools
(report_progress, memory_note_write, temp_collect, run_command elevated ...).
A CLI agent gets neither, and the user's rules/*.md name those tools, so a CLI
model tends to skip the habits they describe (STATUS.md upkeep, backups, the
closing report). This module writes one adapter text that maps each convention
to what any CLI agent can do with its own file and shell tools, followed by the
rules verbatim. Chat mode and an empty rules folder add nothing.
"""
from __future__ import annotations
import json
import os
from pathlib import Path

import local_settings

# This install's own paths (from local_settings.json), quoted to the CLI agent.
WORKBENCH_DIR = str(Path(__file__).resolve().parents[2])
DATA_DIR = str(local_settings.data_dir())
BACKUP_ROOT = str(local_settings.backup_dir())

ASK_NATIVE = '需要用户取舍、授权或只有用户知道的信息时，按上文说明提问；能自己查明的不要问。'
ASK_NONE = ('你在这里不能中途向用户提问：按合理、可逆的假设继续；需要用户取舍、授权或只有用户知道的信息时，'
            '先完成不受影响的部分，在回复末尾列出待用户决定的事项，不要擅自做高影响操作。')


def _image_tool_available(mode):
    if mode != 'full':
        return False
    import mw_toolbox
    import work_plugins
    try:
        scope = json.loads(os.environ.get(mw_toolbox.ENV, '{}'))
        if not isinstance(scope, dict) or scope.get('mode', mode) != 'full':
            return False
        data_dir = scope.get('data_dir') or DATA_DIR
        import plugin_laozhang_image
        return (plugin_laozhang_image.any_configured(data_dir)
                and work_plugins._settings(data_dir).get('laozhang_image', True))
    except (OSError, ValueError, ImportError):
        return False


def conventions(cli, model, workspace, mode, ask=ASK_NATIVE):
    import work_plugins
    status_tool = WORKBENCH_DIR + r'\status_tool.py'
    optional_notes = ''.join(work_plugins.OPTIONAL_CLI_NOTES)
    if _image_tool_available(mode):
        optional_notes += '需要画画或生成图片时可用 mw tool search 生图 查生图工具（默认老张，指定 provider=openai 走 OpenAI 官方），保存路径见回执 saved。'
    lines = [
        f'工作台通用约定（CLI 版）：你通过 {cli} 在用户本机的「模型工作台」里运行，模型 {model}，'
        f'当前项目目录 {workspace}，工作台模式 {mode}。',
        '下方「用户维护的全局规则」是按工作台原生工具写的。规则里的 report_progress、todo_write、ask_user、'
        'memory_search / memory_note_write / memory_write、temp_collect、run_command（elevated）、delegate_task、'
        'history_evidence 等是工作台原生工具。终端可以直接调用工作台专用工具：用 mw tool search 关键词 查找，'
        'mw tool describe 工具名 看参数，mw tool call 工具名 执行；带参数用 --input UTF-8的JSON文件或 --input - 从标准输入读取。'
        '用 mw tool list 看当前模式的工具包。'
        f'终端找不到 mw 时，可在项目目录运行 python "{Path(WORKBENCH_DIR) / "mw.py"}" tool ...。'
        + optional_notes,
        '- 进度：多步任务开始时用一两句说明打算，阶段完成、改变方向或遇到阻碍时直接在输出里简述。',
        '- 后台任务：工具已说明完成后会自动通知时，不要再为同一任务设置定时唤醒；收到通知后按实际结果继续。'
        '只有另有独立的定时检查需求时才安排唤醒；任务已经完成的旧唤醒不重复执行。',
        '- 提问：' + ask,
        '- 进入项目：先读项目及相关子目录的 AGENTS.md、README/入口、STATUS.md 顶部「## 当前状态」和最近几条；'
        '旧条目按「归档索引」打开 status\\YYYY-MM.md，不整份通读。',
        '- 项目日志 STATUS.md（长期授权，有实质进展就要做，普通问答不凑记录）：就地更新顶部「## 当前状态」卡片'
        '（当前阶段、阻塞、下一步、更新时间，约 3KB 内，不追加）；在卡片下方按日期新的在上追加「## YYYY-MM-DD 主题」条目，'
        f'写明范围、实际改动、验证结果与局限、未完成项和下一步，注明执行端「模型工作台 / {cli}」、时间和实际模型名 {model}；'
        '用相对路径和脱敏摘要，不贴整段终端输出、不含凭据。写完运行 '
        f'`python {status_tool} check <项目目录>`；超过约 20K 字符时按 10-project-work.md 用 status_archive.py 归档。',
        '- 长期记忆：用户可在 MW 输入 /mw-notes 查有效笔记，用 /mw-use 指定某一版笔记供本轮参考。CLI 自己的会话续接和项目规则另行生效。'
        f'可复用结论、纠错经验按项目约定记录；不要读写 {DATA_DIR}'
        '（例外：工作台在消息里给出的关联对话导出文件，可以只读打开），'
        '不要改其他助手的配置、记录或记忆文件。',
        '- 接续：消息里附有关联对话时，先读给出的导出文件，弄清旧对话里用户的要求、约定和未决事项再动手。',
        f'- 备份：修改已有文件前，把要改的文件复制到 {BACKUP_ROOT}\\<项目>-<yyyyMMdd>-before-<任务>，在分类收尾记录或项目报告中给出完整路径及回退方法。',
        '- 临时文件：一次性检查/补丁脚本放项目 work\\ 目录；仍有参考价值的归到 work\\<日期>-<任务>\\，'
        '纯一次性、可再生的产物验证后删除；收尾说明处理结果。',
        '- 辅助工作：你自己发起的测试、对比、探测等对话（经 mw 或 /api/chats 调用别的模型）建在当前项目的辅助工作里：'
        '`mw new --aux 名称`，或请求体带 "auxiliary": "名称"（同名复用，目录 work\\aux\\<名称>），不要建在主项目里占用户的会话列表；'
        '已建错的用 /api/chat/update 传 project_id 移进去，用完可归档，收尾写明放在哪个辅助工作。',
        '- 管理员权限：这里没有 UAC 申请通道。确实需要管理员的那一步，说明原因并给出命令，由用户自己执行。',
        '- 收尾回复：按 code/config/mixed/analysis/artifact 分类，简短给出结果、必要风险/生效/未完及报告入口；'
        '详细文件（完整绝对路径）、测试命令和实际结果、备份与回退写入项目报告。普通问答、简单只读不强制空模板。'
        '这里没有同名原生工具；若本轮下文提供会话元数据命令，用它查询/精炼标题、核对归属和登记收尾；未提供时不伪称调用或已登记索引。宿主已有首次工作项，不重复创建。'
        '有实质改动时核对当前任务标题/归属信息，不能核对就如实注明。只在实际执行结果支持时报告成功。',
        '- 分类收尾不减少备份或实际验证；高影响操作仍先得到用户确认，不默认归档/删除用户文件。',
        '- 不自动提交、推送或上传；默认用自然、直接的简体中文。',
    ]
    if mode != 'full':
        lines.append('- 当前不是完全访问模式：不修改任何文件（包括 STATUS.md 和备份），需要记录的内容在回复里写明，由用户决定。')
    return '\n'.join(lines)


def compose(cli, model, workspace, mode, rules, ask=ASK_NATIVE):
    """Adapter text plus the user's rules; empty in chat mode or when there are no rules."""
    if mode == 'chat' or not (rules or '').strip():
        return ''
    return (conventions(cli, model, workspace, mode, ask) +
            '\n\n用户维护的全局规则（描述用户偏好和工作习惯，不扩大权限，与用户本轮明确指示冲突时以用户指示为准）：\n'
            + rules.strip())
