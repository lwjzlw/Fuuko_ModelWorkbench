---
name: workbench-tools
description: 在 CLI 任务中发现和调用本机模型工作台的专用工具，适用于使用工作台插件、读取文档或表格、查询技能或明确要求共用工作台工具时。
---

# 从终端使用工作台工具

要找技能，可用 `mw tool search 关键词 --json`，再按命中项的 `read.argv` 执行，将 `read.stdin` 的 JSON 作为标准输入。正文提到相对参考文件时，用相同技能 ID 和 `reference` 参数调用 `skill_read`。

在任务的项目目录运行 `mw tool search 关键词 --json`。用 `mw tool describe 工具名 --json` 取真实参数，用 `mw tool call 工具名 --json` 调用。参数对象可从 UTF-8 文件传入 `--input 文件`，或从标准输入传入 `--input -`。参数为空时可省略。查看工具包用 `mw tool list 包名`，检查开关及依赖用 `mw tool doctor 包名`。

例如在受限或需要结构化结果时读取表格，可用 `table_info` 查看工作表与行列数，再用 `table_read` 指定工作表与起止行列读取；或用 `document_read` 分页读取 PDF、DOCX 和长文本。

命令直接使用当前 CLI 的本机权限。用返回的参数和模式执行用户已授权的操作。插件所需的权限和依赖见命令回执。若终端未识别 `mw`，用 `python "<工作台安装目录>/mw.py" tool ...`，保持当前工作目录为所选项目。
