# mw：模型工作台命令行

`mw` 是工作台的终端入口。Claude Code、Codex 或用户都可以用它把任务交给工作台里配置好的模型，对话会出现在侧栏。原生 API 任务沿用工作台的工具、规则和记忆。选外部 CLI 时由该 CLI 管理原生工具和会话，MW 提供项目、访问模式、共享工具及按需选取的笔记。

- 入口：`<程序目录>\mw.cmd`，或 `python <程序目录>\mw.py`。
- 会话命令经本地后台 HTTP API 运行。`mw tool` 在调用方进程中执行，与工作台使用同一套工具箱、参数校验及插件开关。
- 需要后台的命令会在后台未运行时无窗口启动，空闲约 3 分钟后自动退出。`--no-start` 可关闭自动启动。
- 已加入当前用户的 PATH，新开的终端里在任意目录都能直接运行 `mw`。
- 帮助：直接运行 `mw` 或 `mw help` 列出全部命令，`mw help <命令>` 显示某个命令的用法。某个命令缺参数时（比如 `mw send` 没写消息），会把这个命令的完整帮助输出到 stdout，原因写到 stderr，退出码 2。

## 从其他 CLI 直接调用工具

在任务目录内，PowerShell、cmd 和 Git Bash 均可用 `mw tool`。工作台托管任务沿用其项目、数据目录及模式。独立终端默认使用当前目录及 full 工具集，要限制为项目内只读可传 `--mode read`。工具在调用方自身的系统权限下运行。调用不创建聊天，也不消耗工作台模型配额；联网工具自身的计费仍以对应工具说明为准。

```powershell
mw tool search 微信 --json
mw tool list wechat --json
mw tool describe wechat_export --json
mw tool call wechat_status --json
'{"chat":"联系人备注","start":"2026-11-20","end":"2026-11-20","freshness":"cache"}' | mw tool call wechat_export --input - --json
```

`--input 文件` 读取 UTF-8 JSON 参数，适合 Windows PowerShell 5.1 的中文输入。`--json` 对每次工具操作向 stdout 写一个 JSON 对象。成功调用含 `pack`、`tool` 和 `result`；工具拒绝调用时返回非零退出码。写入受项目规则约束的目录时，按 `rules_unseen` 提示读完对应版本，使用 `--seen-rule 路径 SHA256` 将已读版本传给下一次调用。独立命令没有正在运行的工作台聊天身份；会话元数据沿用其任务内入口。

`wechat_export` 默认先读本地数据库或工作台快照。历史日期已被快照覆盖时，查看消息无需打开微信窗口。缺少可读记录或快照已过期时，才转到已登录微信，按需要翻页。`freshness=cache` 可限定为已有文件。

指定 `out_dir` 导出含图片的消息时，工具先找可读图片和已核验的原图缓存。缺图时会尝试由微信查看器另存，按消息的文件摘要核对。已有微信另存的图片可通过 `image_dir` 指定。只想利用现有图片可传 `"fetch_images":false`。窗口读到的预览图会单独标明，`image_recovery.remaining` 表示数据库消息中仍缺原图的条数。

### 通过 MCP 调用微信工具

部分 CLI 的普通命令位于独立 Windows 桌面，即使微信正常显示也枚举不到窗口。此时 `wechat_history_desktop` 会说明执行环境；`wechat_status.result.client_environment` 可查看所在桌面。agy 1.5.13 实测普通命令在 `exebox-*`，本地 MCP 服务在 `WinSta0/Default`。关闭终端沙箱的参数也不保证改变其桌面。

在支持 stdio MCP 的 CLI 中登记下列服务，直接调用同名的三个微信工具。将 `command` 换为本机 Python 的绝对路径；保留 CLI 自身的工具授权机制。服务通过标准输入输出通信，没有监听端口或通用命令执行接口，沿用工作台工具的参数校验、插件开关及访问模式。工作台任务继承 `MW_TOOL_CONTEXT` 中的项目和模式；独立 CLI 默认使用启动目录和 full 模式，可通过参数 `--workspace`、`--mode read` 明确限制。只读模式不开放微信工具。

```json
{
  "mcpServers": {
    "workbench_wechat": {
      "command": "C:/path/to/python.exe",
      "args": ["-X", "utf8", "-B", "<程序目录>/mw_wechat_mcp.py"],
      "timeoutSeconds": 600,
      "enabledTools": ["wechat_status", "wechat_sessions", "wechat_export"],
      "tools": {
        "wechat_status": {"eager": true},
        "wechat_sessions": {"eager": true},
        "wechat_export": {"eager": true}
      }
    }
  }
}
```

本机 agy 已登记在 `~/.gemini/config/mcp_config.json`，下一轮启动 CLI 即加载，已有会话可继续；无需重启 MW。其他 CLI 的配置路径及工具授权方式按其自身文档设置，不自动复制配置。MCP 工具缓存优先和缺图回退行为与 `mw tool` 相同。[agy MCP 配置说明](https://antigravity.google/docs/mcp?tab=cli)

## 在 CLI 聊天里使用 MW 的笔记

已有 CLI 聊天可直接执行以下命令。搜索结果包含笔记 ID 和版本，以实际返回值替换示例占位符。

```powershell
mw command -c <聊天ID> /mw-remember "交付格式 | 报告的第一行写结论。"
mw command -c <聊天ID> /mw-notes "交付格式"
mw command -c <聊天ID> /mw-use <笔记ID>@<版本> "按这个格式概括测试结果"
```

保存和搜索均在本机完成。手动保存的笔记属于当前项目、来源和精确模型，搜索也可以找到对它可见的共享笔记。只有第三条会启动模型并把选定版本的全文交给该 CLI。笔记进入其原生会话后，后续续接仍可能读到它。桌面聊天框和 CLI 设置的命令页支持同一语法，每条命令单行输入。

## 输出约定（给 agent 用）

| 位置 | 内容 |
|---|---|
| stdout | 最终答复；加 `--json` 时是 JSON Lines：先逐行输出事件，最后一行是 `{"type":"final", "status", "run_id", "chat_id", "content", "exit_code"}` |
| stderr | 人读的进度（工具调用、状态、过程文字）；用 `--json` 或 `-q` 时为空 |

| 退出码 | 含义 |
|---|---|
| 0 | 完成 |
| 1 | 本轮失败或接口报错（`--json` 时输出 `{"type":"error", ...}`） |
| 2 | 用法错误或缺参数（同时输出该命令的帮助） |
| 3 | 模型调用了 ask_user，正在等回答（非交互时） |
| 4 | 后台不可用 |
| 124 | 到了 `--timeout`；任务还在后台继续跑 |
| 130 | 已停止 / 被 Ctrl+C 中断 |

在 Windows PowerShell 5.1 里用 `2>&1` 时，原生命令写到 stderr 的内容会变成错误记录。agent 调用时建议一律加 `--json`。

## 常用命令

```powershell
mw status                         # 后台是否运行、版本、是否有任务、代码是否过期
mw models                         # 来源和模型，* 为默认
mw projects                       # 项目 ID、名称、路径
mw chats [-p 项目]                 # 对话列表；默认按当前目录匹配项目
mw show <chat_id> [-n 4] [--tools]

mw send "检查这个仓库的测试为什么失败"                     # 新建对话，默认 full 模式
mw send -m deepseek-flash --provider deepseek --mode read "总结 README"
mw send -C "接着刚才的做"                                # 发到当前项目最近的对话
mw send -c <chat_id> -f prompt.txt                       # 从 UTF-8 文件读消息
Get-Content p.txt | mw send -                            # 写 - 才从标准输入读（PS 5.1 管道可能丢中文，优先 -f）；不写消息则显示帮助
mw send --json --timeout 600 "…"                         # agent 推荐写法

mw send -d "…"                    # 只启动，立即输出 run_id
mw watch <run_id> -c <chat_id>    # 接着看，直到结束
mw input <run_id> "回答或补充"     # 回答 ask_user，或在运行中补充指示
mw cancel <run_id>
mw command -c <chat_id> /help     # 列出此聊天的 CLI 命令
mw command -c <chat_id> /skill <技能名> <要求>
mw api GET "/api/quota"           # 直接调后台接口（不允许 /api/shutdown）
```

项目（`-p`）可以写 ID、名称或路径。不写时，取路径包含当前目录的项目里路径最长的那个；都不包含就用「日常对话」项目。来源和模型：命令行指定的优先，其次是对话原来用的，最后是工作台默认模型。新对话只指定 `--provider` 时优先选该来源目录里仍可用的默认模型，再选可用于对话的首项。用 `mw models --provider 来源ID` 查看目录，加 `--refresh` 可重读上游；图片、视频等专用条目标为「对话不可选」。

## 模型提问（ask_user）

- 在终端里交互运行时（stdin 是终端，且没加 `--json`），直接在终端提示你回答，可以输入选项编号。
- 非交互运行时（agent 调用），输出 `{"type":"waiting","run_id","chat_id","question","options",...}`，以退出码 3 结束。任务仍在后台等待，调用方用 `mw input <run_id> "回答"` 回复，再用 `mw watch <run_id> -c <chat_id> --json` 接着看。
- `--on-ask wait` 表示不退出，一直等别处（比如界面或另一条 `mw input`）回答。

## 注意

- 任务在后台执行；`run_id` 只在后台本次运行期间有效。后台重启后用 `mw show <chat_id>` 看已保存的内容。
- 同一对话同一时间只能有一个任务在跑，全局同时运行的任务数也有上限，超出时 `send` 会报错（退出码 1）。
- 默认模式和界面一样是 full：被调用的模型对项目目录有完全访问权限。只想问答或只读时，加 `--mode chat` 或 `--mode read`。
- 在工作台里的模型也可以调用 `mw`，这相当于跨模型委派，但这样跑出来的结果不经过 delegate_task 的预算和验收流程。


## 运行中补充与 Send now（0.6.43）

`mw input <run_id> "补充内容"` 提交普通补充；agy 在当前原生轮次结束后处理。`mw input <run_id> --send-now "立即调整的内容"` 在 agy 当前任务内发送，不终止正在执行的工具。已经排队的补充可用 `mw input <run_id> --send-now --input-id <补充ID>` 提前发送（一起送出当前等待的补充）。不支持该能力的来源明确报错。

提交回执只说明已入队或正在发送；`input_ack` 才表示 CLI 已确认。`mw watch` 会区分补充、回答及确认，JSON 默认也包含确认事件。提问显示问题与选项，回答留在历史；尚未送达的补充会标明；当前打开的聊天会退回输入框，已切走的聊天可从历史中的未送达回执取回。CLI 公开过程按段保存，可在工作台的「工作过程」中查看；没有原生公开输出的部分不会补造，也不会读取私有推理字段。

agy 使用本机 ACP 接口；有 `project/settings/disable_slash_commands` 专用覆盖时保留原 print 路径和设置，该配置下暂不开放补充/Send now。Kimi 普通补充继续等待当前原生轮次结束，Codex 保持原生 steering，Claude Code 沿用其输入协议。
