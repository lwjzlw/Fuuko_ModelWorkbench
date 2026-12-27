# mw：模型工作台命令行

`mw` 是模型工作台的命令行客户端，既可以由你自己直接用来做交互式终端对话、收发任务和查看记录，也可以由 Claude Code、Codex 等 AI 助手在任务里通过它调用工作台内置工具或切换模型。通过 `mw` 发起的对话同样会保留在工作台界面的侧栏中。

- **入口**：工作台根目录下的 `mw.cmd`（或 `python "<程序目录>\mw.py"`）。还没有把工作台加入 `PATH` 时，可以用 `python "<程序目录>\start.py" --install-cli` 注册到当前用户环境变量（新开终端生效）。
- **后台自动连接**：会话相关命令通过本机后台 HTTP API 通信；后台未运行时会自动在无窗口状态下启动（空闲约 3 分钟后自动退出），传 `--no-start` 可禁止自动启动。后台在代码更新重启期间，等待中的 `mw send`、`mw watch` 与交互会话会自动重连（最多等待 90 秒）并去重续接运行输出。
- **工具独立执行**：`mw tool` 系列命令直接在当前终端进程里运行，与工作台界面共用同一套工具定义、参数校验和插件开关，不创建新对话，也不额外消耗工作台模型配额（工具自身的联网/第三方服务按对应说明计费）。
- **帮助信息**：运行 `mw help` 查看命令总表，`mw help <命令>` 查看单个命令用法；当某条命令缺少必需参数（如 `mw send` 没写消息内容）时，会将该命令帮助写到 stdout，原因写到 stderr，并以退出码 `2` 结束。

## 费用与项目预算

```powershell
mw costs --project 我的项目
mw costs --provider 来源ID --model 型号 --json
mw costs --all --basis
```

默认按当前目录查项目。费用按原始计费单位分别列出，未知金额留空。示例价格采用单次 10 万输入、1 万输出且无缓存的请求。实际开销还受缓存、计费档位和重试影响。`--basis` 会带上本地填写的价格依据，分享前应先检查。预算与回执的使用方法见[费用与预算](PROJECT_TEAM.md#费用与预算)。

## 同时等待多个任务

运行 `mw wait-any ID1 ID2 --timeout 300 --json`，将 ID1 和 ID2 换成运行编号。任一任务完成、报错或提问时就会返回，无需反复查看过程正文。使用 `--timeout 0` 可以只查一次。

## 本机来源设置

在工作台数据目录的 `muted-sources.json` 写入要静默的来源 ID 数组，例如 `["example-source"]`。引用它的 CLI 也会停用。从数组移除对应 ID 即可恢复，历史会话和来源配置会保留。

要为 MW 单独指定 Codex，可在程序根目录的 `local_settings.json` 设置 `codex_cli_path`，值为本机可执行文件的绝对路径。移除该字段即可恢复自动查找。

## 交互式会话

在终端直接运行 `mw`（或 `mw chat`）进入连续对话，实时显示过程说明、工具调用与最终答复，每轮结束打印耗时与模型名称：

```powershell
mw                                  # 按当前目录匹配项目并开始交互
mw -p 我的项目 --provider claude_cli # 指定项目与来源
mw -C                               # 接着当前项目最近的一条对话继续
```

交互模式常用参数：`-p` 指定项目（默认匹配当前工作目录），`--provider` / `-m` 指定来源与模型，`--mode` 选任务模式（`full` / `read` / `chat`），`-c <对话ID>` 或 `-C` 接着已有对话。

常用会话内 `/` 命令：

| 命令 | 作用 |
|---|---|
| `/new` | 开启一条新对话（自动用首条消息生成标题） |
| `/chats [N]` · `/resume 编号\|ID` | 列出最近对话并切回继续 |
| `/show [N]` | 显示当前对话最后 N 条消息 |
| `/project` · `/model` · `/models` · `/mode` · `/effort` | 查看或切换项目、模型、模式、推理强度 |
| `/title 新标题` | 修改当前对话标题 |
| `/cli /命令` | 向当前 CLI 来源的对话转发 CLI 原生 `/` 命令 |
| `/status` · `/clear` · `/exit` | 查看后台状态、清屏、退出会话 |

输入行尾加 `\` 可继续换行，或单独一行写 `"""` 开始和结束多行内容；要发送以 `/` 开头的普通文本，在前面多加一个 `/`（如 `//todo`）。模型提问时直接在终端输入编号或回答；`Ctrl+C` 停止当前轮次（再按一次直接退出等待），提示符处连续两次 `Ctrl+C` 或按 `Ctrl+D` 退出。

## 常用单次命令

```powershell
mw status                         # 后台运行状态、版本、当前任务、代码是否需重开生效
mw models [--provider ID] [--refresh]  # 查看可用来源与模型（* 表示默认，专用模型标为对话不可选）
mw projects                       # 列出项目 ID、名称与目录
mw chats [-p 项目]                 # 列出对话（默认按当前目录匹配项目）
mw show <chat_id> [-n 4] [--tools]

mw send "检查这个仓库的测试为什么失败"                     # 新建对话（默认 full 模式）
mw send -m <模型ID> --provider <来源ID> --mode read "总结 README"
mw send -C "接着刚才的做"                                # 发往当前项目最近的对话
mw send -c <chat_id> -f prompt.txt                       # 从 UTF-8 文件读取提示词（中文长文本推荐）
mw send -c <chat_id> --goal-file goal.md -f task.md      # 把可分享的目标和边界附在任务书前，不自动转发主对话
Get-Content p.txt -Encoding UTF8 | mw send -             # 加 - 从标准输入读取（PowerShell 5.1 管道注意编码）
mw send --json --timeout 600 "…"                         # 供脚本或 AI 调用的 JSON Lines 模式

mw send -d "…"                    # 仅发起任务，立即输出 run_id
mw watch <run_id> -c <chat_id>    # 持续跟踪到当前任务结束
mw input <run_id> "回答或补充"     # 回答模型提问，或在运行中追加指示
mw input <run_id> --send-now "立即调整的内容"             # 提前/立即送出补充（需对应 CLI 支持）
mw input <run_id> --send-now --input-id <补充ID>          # 将已排队的补充立刻送出
mw cancel <run_id>                # 停止运行中的任务
mw command -c <chat_id> /help     # 查看或执行该对话对应 CLI 的斜杠命令
mw api GET "/api/quota"           # 直接调用本机后台 HTTP 接口（禁止 /api/shutdown）
```

项目参数 `-p` 支持填项目 ID、名称或路径；未指定时，会自动匹配路径包含当前工作目录且最深的项目，否则归入「日常对话」。新对话若只指定 `--provider`，会优先选择该来源仍可用的默认模型或首个对话可用模型。

## 派工时附上总目标

先整理获准分享的目标、边界和验收条件，再为每位成员准备具体任务书。执行 `mw send -c <chat_id> --goal-file 目标.md -f 任务书.md`，对方会在同一条消息中看到两段内容。这个选项只用于已有会话，不能与 `-C` 同用。更新要求时主动传入新摘要。主会话的历史、工具输出和附件不会自动附加。

## 评价成员交回的版本

已启用总监建议且能确认派工归属时，成员完成后，`mw wait-any`、`mw watch` 或前台 `mw send` 会提醒总监查看交付物。JSON 输出可包含 `review_hint` 和 `message_id`。复用同一会话时按消息 ID 核对本次结果，必要时用 `mw send -c <chat_id> -f 评改意见.md` 继续修订。收到回复后仍要检查交付物。

## 模型提问与运行中补充

- **交互运行**：stdin 为终端且未传 `--json` 时，模型发起 `ask_user` 提问后会直接在命令行提示你输入选择或文本。
- **非交互 / 脚本运行**：默认遇到提问会输出 `{"type":"waiting","run_id","chat_id","question","options",...}` 并以退出码 `3` 返回（任务仍在后台等待）；调用方用 `mw input <run_id> "回答"` 回复后，再运行 `mw watch <run_id> -c <chat_id> --json` 接着等待。若希望不退出而是等待别处（如桌面界面）回答，传 `--on-ask wait`。
- **运行中补充说明**：`mw input <run_id> "内容"` 默认交给目标 CLI 按其能力排队或即时调整；支持即时送达的来源还可配合 `--send-now` 使用。提交回执仅表示消息已入队，适配器会按各自的交互协议报告 `input_ack` 事件（`mw watch` 默认显示补充、问答与确认状态）。

## 老张 API 生图密钥

在独立的 Windows 终端运行 `mw image-key`，按提示输入密钥，输入时不回显。只在需要更换时运行 `mw image-key --replace`。请勿把密钥写在命令行、聊天或工具参数中。此命令拒绝管道输入、JSON 模式和携带工作台工具上下文的终端。

命令只在本机用当前 Windows 用户的 DPAPI 加密并验证读回，不启动后台，不向供应商发请求。它使用独立工具服务目录的 `credentials/laozhang-image.dpapi`。若设置了 `tool_services_dir`，优先使用该目录。否则使用数据目录同级的 `AIPlatform/ToolServices`。共用此目录的应用会使用同一份凭据。

在「工作插件 → AI 工具库」启用老张 API 生图，下一轮完全访问任务可用。用 `mw tool doctor laozhang_image` 检查本地状态。配置成功不代表已验证在线鉴权或余额，实际生成图片会发送提示词并可能计费。

## 在终端调用工作台工具

在项目目录下执行 `mw tool`，可以直接调用工作台的专用工具（如文档/表格分页读取、搜索、Git 等）。默认使用当前目录和 `full` 工具集，传 `--mode read` 可限为项目内只读，均以调用方自身的用户权限运行。

```powershell
mw tool search 表格 --json
mw tool list spreadsheet --json
mw tool describe table_read --json
mw tool call git_status --json
'{"path":"data.xlsx","row_start":1,"row_count":20}' | mw tool call table_read --input - --json
```

在 Windows PowerShell 5.1 中传入中文参数时，建议使用 `--input <UTF-8 JSON 文件>` 以避免命令行或管道编码损失。若目标项目规则目录提示尚有未读规则（`rules_unseen`），按提示阅读对应规则文件后通过 `--seen-rule <路径> <SHA256>` 传入下一次调用即可。

## 在 CLI 聊天里管理 MW 笔记

对已有的外部 CLI 对话，可以直接从终端操作 MW 笔记（详见 [`CLI_GUIDE.md`](CLI_GUIDE.md)）：

```powershell
mw command -c <聊天ID> /mw-remember "交付格式 | 报告第一行先写结论。"
mw command -c <聊天ID> /mw-notes "交付格式"
mw command -c <聊天ID> /mw-use <笔记ID>@<版本> "按这个格式整理输出"
```

前两条完全在本机执行、不启动模型；只有 `/mw-use` 会把选定版本的笔记全文与任务一起交给该 CLI。

## 给脚本与 AI 助手的输出约定

| 流 | 内容 |
|---|---|
| `stdout` | 最终答复文本；加 `--json` 后输出 JSON Lines，末尾一行为 `{"type":"final", "status", "run_id", "chat_id", "content", "exit_code"}` |
| `stderr` | 面向人类阅读的进度与过程信息；启用 `--json` 或 `-q` 时保持静默 |

| 退出码 | 含义 |
|---|---|
| `0` | 执行成功 |
| `1` | 任务失败或接口返回错误（`--json` 时含 `{"type":"error", ...}`） |
| `2` | 用法错误或参数缺失 |
| `3` | 模型发起提问，正在等待回答（非交互模式下） |
| `4` | 后台服务不可用 |
| `124` | 达到 `--timeout` 上限（任务仍在后台继续运行） |
| `130` | 任务已停止或被 `Ctrl+C` 中断 |

在 Windows PowerShell 5.1 中使用 `2>&1` 合并输出流时，写往 stderr 的内容会被当作错误记录；自动化脚本建议直接加上 `--json` 并只解析 stdout。

## 使用注意

- 同一条对话同一时间只能运行一个任务，同时运行的全局任务数也有上限。
- 命令行发起任务默认使用与桌面一致的 `full` 模式（对所选项目有完全访问权限）；仅提问或只读检查请显式加 `--mode chat` 或 `--mode read`。
- `run_id` 仅代表该任务在当前后台生命周期内的运行引用；后台重启完成任务移交或结束后，可用 `mw show <chat_id>` 查看已持久化的会话记录。
