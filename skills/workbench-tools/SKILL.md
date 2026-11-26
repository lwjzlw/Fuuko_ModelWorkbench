---
name: workbench-tools
description: 在 CLI 任务中发现和调用本机模型工作台的专用工具，适用于查询微信聊天记录、使用工作台插件或明确要求共用工作台工具时。
---

# 从终端使用工作台工具

若当前 CLI 已提供 `workbench_wechat` MCP，读取微信时优先直接调用它的 `wechat_status`、`wechat_sessions`、`wechat_export`；参数与工作台工具一致。MCP 服务由 CLI 正式加载，终端中的 `mw tool` 则继承命令执行环境。`wechat_history_desktop` 表示命令所在桌面看不到微信，不能据此断言用户把微信最小化；改用已配置的 MCP 或 CLI 正式支持的交互桌面执行机制。不要通过切换桌面或修改安全策略规避隔离。

要找技能，可用 `mw tool search 关键词 --json`，再按命中项的 `read.argv` 执行，将 `read.stdin` 的 JSON 作为标准输入。正文提到相对参考文件时，用相同技能 ID 和 `reference` 参数调用 `skill_read`。

在任务的项目目录运行 `mw tool search 关键词 --json`。用 `mw tool describe 工具名 --json` 取真实参数，用 `mw tool call 工具名 --json` 调用。参数对象可从 UTF-8 文件传入 `--input 文件`，或从标准输入传入 `--input -`。参数为空时可省略。查看工具包用 `mw tool list 包名`，检查开关及依赖用 `mw tool doctor 包名`。

例如读取微信，用 `wechat_export` 的 `chat` 传联系人或会话 ID，`start`、`end` 单独传日期。默认先读本地数据库或快照，缺记录或快照过旧时才读取已登录的客户端。传 `"freshness":"cache"` 可限定全程读取已有文件。导出图片时给 `out_dir`，工具优先使用已缓存的图片，缺图才尝试从客户端另存。用 `result.source` 和 `result.image_recovery` 核实消息来源及缺图数。

命令直接使用当前 CLI 的本机权限。用返回的参数和模式执行用户已授权的操作。插件所需的权限和依赖见命令回执。若终端未识别 `mw`，用 `python "<工作台安装目录>/mw.py" tool ...`，保持当前工作目录为所选项目。
