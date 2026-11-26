# CLI 使用指南

本指南说明 ModelWorkbench（MW）中五类 CLI 的接入、设置与命令。按 2026-11-21 源码和本机 CLI 核对；当前计划只在 ROADMAP 排序，后续建设范围见 CLI 建设计划。CLI 执行工具与管理会话，MW 负责来源选择、界面、运行记录和适配。

## 在 CLI 里直接调用工作台专用工具

在项目终端运行 `mw tool search 关键词 --json`，用 `mw tool describe 工具名 --json` 看参数，再用 `mw tool call 工具名 --input 参数文件 --json` 执行。省略参数文件即传空对象。工作台的 CLI 聊天提示会介绍这个入口，独立终端也能使用。微信工具默认直读可用来源，指定 `freshness=cache` 可限定为纯数据库读取。[参数、权限及示例](MW_CLI.md#从其他-cli-直接调用工具)

若 CLI 已接入 `workbench_wechat` MCP，微信优先用它的同名工具。本机 agy 已登记此服务，避免普通命令所在独立桌面看不到客户端。[MCP 接入与桌面诊断](MW_CLI.md#通过-mcp-调用微信工具)

## 在 CLI 聊天中使用 MW 记忆

- `/mw-remember 标题 | 正文` 将输入的原文存为有效笔记，范围是当前项目、来源和精确模型。
- `/mw-notes 关键词` 在本机查找可见的有效笔记，显示摘要和 `笔记ID@版本`。这两步都不调用模型。
- `/mw-use 笔记ID@版本 任务` 把选定笔记的当前版本全文作为参考，连同任务交给所选 CLI。版本变化或笔记失效时，重新查找再使用。共享的项目或全局笔记以已有可见范围为准。

这三个命令可从 MW 的聊天框、CLI 设置的命令页或 `mw command -c <聊天ID> ...` 使用。日常消息由 CLI 自己续接。点名发送的笔记会进入该 CLI 会话的上下文，此后的续接可能继续包含它。对于已记录模型的绑定，切换精确模型会新建原生会话。部分早期导入的会话缺少模型信息，仍按该适配器的兼容规则处理。CLI 自己的自动记忆或手工指定的共享目录仍由其原生设置管理。用户消息历史保留原命令。内置原生终端里的斜杠命令由对应 CLI 解释。

## 查清子代理实际做了什么

在桌面聊天展开「工具调用」。原生协议提供子代理归属时，工具行会标出子代理，展开后可核对代理 ID、父调用和实际结果。审批卡也会标明已知来源。DSH headless 只发布父会话能看见的委派结果；需要确定子代理读到了什么，可给它一份独有输入，再核对子任务返回值。MW 原生委派可从父任务用 `delegation_read` 回读子工具的原始回执。逐家验证

## DSH 查旧会话和调用外部命令

要让 DSH 的模型查旧聊天，在 **CLI 设置** 打开「允许模型检索本项目的 DSH 历史」。新会话就可以按需使用原生历史查询工具。索引范围是当前 MW 资料目录、工作目录、API 来源和精确模型；默认关闭。以前保存在旧目录的绑定仍可按同模型续接。隔离实测

在 Windows 读表时，可选 MW 的 **只读** 模式，让 DSH 的 PowerShell 执行 `mw tool call table_read --input input.json --json`。两个普通工作目录都实测返回了随机单元格值。本机默认 `workspace-write` 对相同目录申请写权限时报 Win32 5，DSH 自带的 `read` 仍可读取项目文件。私有临时父目录也可能阻止受限 PowerShell 访问其子目录。两个目录的托管实测 · 原生沙箱排查

## 从桌面打开原生界面

在模型选择器选定来源和模型，打开 **CLI 设置 → 打开原生终端**。Claude Code、Codex、Kimi 和 agy 会在 MW 窗口内显示各自的交互终端。DSH 的按钮名为 **打开 DSH 原生界面**，打开随发行版提供的 Web 工作台。桌面里的聊天输入框继续使用下表列出的结构化命令。[DSH 官方配置说明](https://github.com/deepseek-ai/deepseek-harness/blob/master/apps/cli/reference/README.md)

原生界面在所选项目中新开独立会话，沿用所选模型和来源。这里的对话历史、工具输出和交互由 CLI 保管。要让一轮操作写进当前 MW 聊天记录，请用聊天输入框。Kimi 的终端强度通过其自带的模型菜单设置。Claude 已配置的单轮费用上限、Kimi 的自动拒绝审批依赖聊天适配器，相关设置启用时界面会指明可用入口。Claude 的备用模型设置也仅在聊天入口传递。

“结束并关闭”会停止此界面启动的进程树并回收临时网关。窗口意外断开且连续约五分钟没有收到心跳时，后台也会回收。Windows 桌面终端使用项目自带的 CPython 3.14 x64 依赖，其他 Windows Python 环境需要匹配的 pywinpty。实际验证见五类 CLI 对齐报告。

## 在项目里共用一份技能

把技能放到项目的 `.agents/skills/<技能名>/SKILL.md`，MW 原生工具即可通过 `skill_list` 的查询或分页列表找到它。较长的参考材料可以放到同一技能的 `references/` 下，正文用相对路径引用。模型可用 `skill_read` 按页读取 Markdown 或 TXT。原有 `.workbench/skills` 继续可用。

原生 CLI 各自发现技能。先在所选项目运行 `/skills` 核对名称；Claude、Codex、Kimi、agy 可从聊天运行 `/skill 技能名 要求`。DSH 可在设置里填写附加技能目录，再在消息中点名要求它使用相应技能。各家实测的项目目录和调用结果见验证报告。

从任一家能运行 `mw` 的终端，可用 `mw tool search 关键词 --json` 查 MW 的技能。搜索结果的 `skills[].read.argv` 是读取正文的实际命令，`stdin` 是所需的 JSON 参数。正文引用的资料，可向 `skill_read` 传同一 `id` 和 `reference`（例如 `references/check.md`）。这一路也能读取发布包自带的前端设计、网页预览、任务收尾、Word 和 Excel 读取技能。

## 2026-11-10 基线记录

作曲与 REAPER 共用本机命令。终端用 `fuuko-compose live --help` 查实时操作，用 `fuuko-compose guide --topic craft` 查编曲指导，`--topic preferences` 查通用/单曲偏好，`--topic instruments` 查本机与补充音源。默认分阶段交用户采纳后推进，明确反馈当轮按范围记录。支持技能发现的客户端也可找到 `reaper-composition`。[命令与示例](COMPOSITION.md)

| 项目 | 状态 |
|---|---|
| 本指南 | 已按注册表、五类适配器、来源解析与界面源码核对 |
| 集成回归 | Python 全量 2211 项（669.783 秒，2 条条件跳过；4 处旧搜索断言修正后 14 项定向复测通过），产品源码未再改动；37 个前端脚本最终全部通过；本批报告 |
| 真实模型/API 联调 | 全批次未调用真实模型生成；元数据/初始化、合成子进程与离线 API 回归已完成，实际组合任务待验收 |
| 生产加载与习惯设置 | 25个API引用保留；0.6.28（agy热修复）/ PID 16496 / stale=false（2026-11-10T11:13:00.899453+08:00），agy强度跟随模型，其他设置保留；现有窗口重开。见修复报告 |

安装可执行文件、发现模型、CLI 一轮结束、任务完成和用户验收是不同状态。尤其 Kimi 2.4.1 ACP 的部分失败也返回 `end_turn`，MW 的结果回执标为 `cli_terminal_only`，不能据此认定业务目标已达成。

## 选择接入方式

MW 0.6.39 补上了 CLI 的会话组织入口：有当前真人会话绑定的 full 任务会收到 `cli_session.py organize` 与 `closeout` 命令说明。先查询标题来源、`title_revision` 和正式工作项，再用 JSON 参数文件精炼标题或更新已有归属。2026-11-24 起不再按手工/未知来源锁住标题；修改已有标题仍须传查询到的 `title_revision`，过期版本会被拒绝。正式工作项更新使用 `item_id=formal_item.id`、`revision=formal_item.revision`，不要混用标题版本；CLI 兼容 `formal_item_id`、`formal_revision`、`formal_item_revision` 别名并在回执说明，互相冲突的值仍拒绝。收尾可实际登记 code/config/mixed/analysis/artifact，未关联原始工具回执的检查只标为声明。命令只在该任务内有效，不接受其他聊天 ID，不要求模型直接访问数据库或凭据；read/chat 和工作台委派子任务不开放。此前 CLI 只有文字约定与首句截取，不能据此前回复中的“分类”推定已经登记。

Claude Code 宿主现在按 `session_state` 等待本轮真正空闲后才关闭输入流：后台任务通知和定时唤醒仍需使用原有审批通道。后台任务本身有完成通知时，不为同一任务重复安排定时唤醒。实际用户的长任务体验与合成协议/安装版 CLI 核验分别记录在 本次修复报告。

模型选择器中，**外部 CLI** 使用 CLI 自己的本机登录；**CLI + 外部 API** 由所选 CLI 执行，模型请求经 MW 本机网关转给 API 来源。普通“工作台 API”使用 MW 自己的执行器，与这两类分开。

| CLI 类型 | MW 协议 / 运行接口 | 本机原生登录入口 | 可接入的 API 协议 | 交互边界 |
|---|---|---|---|---|
| Claude Code | `cli_claude` / 双向 stream-json | 支持，使用 Claude Code 自己的本机登录 | Anthropic | 审批、问题回答、运行中补充、图片、续接 |
| Antigravity（agy） | `cli_agy` / headless stream-json | 支持，由 agy 管理 | 当前不接外部 API | 可续接；不接运行中补充或图片，需要审批的操作由 headless 拒绝 |
| Codex | `cli_codex` / app-server RPC | 支持，由 Codex 管理 | **仅 OpenAI Responses** | 审批、问题回答、运行中 `turn/steer`、图片、续接 |
| DSH | `cli_dsh` / headless JSONL | 本适配器不提供此入口，使用 API 接入 | Chat Completions、Responses、Anthropic | 可续接；**不支持审批回答、运行中补充、图片**；需要审批升级时拒绝 |
| Kimi Code | `cli_kimi` / ACP stdio | 支持，由 Kimi 管理 | Chat Completions、Responses、Anthropic | 审批、选择问题、图片、续接；普通补充排到下一轮，**不是即时 steer** |

表中是 MW 的适配范围，不代表 CLI 终端的全部能力。图片仍要求模型和当前 CLI 版本支持。可执行文件被检测到不等于已登录，模型目录出现也不等于模型请求已验证。

原生模型目录按需读取：agy 用 `agy models`，Codex 用 app-server 的 `model/list`，Kimi 按本机实际配置目录读取模型表别名，再用 `provider list` 的公开文本核对数量和默认模型。列目录不启动模型对话。显式刷新失败时保留上次成功的目录并提示失败。

在模型选择器点「刷新」或运行 `mw models --refresh` 可核对最新选项。一个普通 API 的多个 CLI 引用共用一次查询结果。独立的 4Router Claude Code 来源按[公开目录](https://4router.net/api/pricing)的分组与 Anthropic 端点过滤，无需将 CLI 专用密钥用于目录请求；其他独立 CLI + API 来源保留手工登记的模型。上游移除的条目退出选择器，已有聊天和显式默认模型不会被改写。各来源最新一次实查见目录记录。

## 引用已有 API 来源

1. 打开“模型来源”，确认已有普通 API 来源的地址、认证和模型可用。
2. 选择“添加来源”，在“接口格式”中选 Claude Code、Codex、DSH 或 Kimi Code CLI；也可从“CLI 设置 → 新增接入”进入。
3. 在“API 接入方式”选已有来源。列表只显示该 CLI 支持的协议，关联后协议随来源确定，地址与密钥字段隐藏，不需要复制 Key。
4. 选择或填写该来源支持的精确模型名，保存后在模型选择器的“CLI + 外部 API”类别选用新来源。

引用关系保存为 `api_source_id`；密钥继续由原 API 来源管理。运行时，CLI 获得的只是本机网关当轮令牌，网关读取当前引用来源的认证、请求头和 User-Agent。也支持“单独填写 API 地址与密钥”，但不需要为了换 CLI 重复保存已有 Key。

**协议必须匹配，不自动转换。** 例如只有 Chat Completions 的来源不能直接给 Codex；要选它真正提供的 Responses 接口。DSH、Kimi 的三协议支持也要求上游实际兼容所选协议与模型的工具调用格式。

API 来源的模型目录与参数可被引用，但各 CLI 只使用已实现的参数映射；不要把普通 API 界面的所有参数视为会原样传入 CLI。思考、工具、权限、续接优先看对应 CLI 设置。DSH 会从来源读取输出/窗口预算与可识别的思考参数；Codex、Kimi、Claude 的思考强度由各自适配设置传递。

原生 Claude Code、Codex、Kimi 来源与 API 来源使用不同运行配置。API 模式不会通过修改全局 CLI 配置来替换本机登录。原生登录失效时，在对应 CLI 终端完成登录，再刷新模型目录。

## 设置入口与使用习惯

选择 CLI 来源后，点顶部 **CLI 设置**；模型选择器里的 CLI 来源卡片也提供入口。窗口内可切换来源，分“设置”和“/ 命令”两页。编辑已有 CLI + API 来源时，还可点“打开此来源的 CLI 设置”。

- **保存设置**：持久保存，下一轮生效；不改变正在运行的一轮。
- **填入 CLI 默认值**：只填入表单，还需要点保存。
- **按你的使用习惯**：立即保存本类型的习惯配置；支持时设 `effort=high`，agy 改为跟随所选模型、不额外叠加 effort；开启 `resume`，保留原有权限、审批、沙箱、工具和其他设置。
- **同类 CLI 来源共用设置**：例如两个 Codex API 来源和原生 Codex 共用 Codex 设置；来源、模型和每个聊天的会话绑定仍各自保存。
- **本对话开新 CLI 会话**：解除当前聊天续接绑定，下一轮新建 CLI 上下文；保留 MW 历史。运行中不能重置。

日常项目工作按普通 `full` 完整工具能力进行。`full` 不申请管理员权限，也不自动关闭沙箱或审批。应用习惯按钮不会将已有权限设置改成更宽松的值，也不会替换用户已经选择的设置。

MW 将当前全局规则与 CLI 工作约定传入，要求默认使用自然简体中文、先读项目入口，再按任务读取相关细则。关联对话以导出引用带入，`resume` 负责同一聊天续接。CLI 模型通过自己的终端调用 `mw tool search/describe/call`，按需发现并使用已启用的工作台工具。习惯按钮只调整上文列出的选项。

### Claude Code

| 设置 | 含义 |
|---|---|
| 完全访问权限模式 | 默认 `acceptEdits`；还可选 `default`、`auto`、`dontAsk`、`plan`。聊天/只读使用 `plan` |
| 需要审批的操作 | 默认逐次问；可配允许或拒绝。提问卡片出现后由用户回答 |
| 思考强度与续接 | CLI 默认或 `low/medium/high/xhigh/max`；续接默认开启 |
| 预先允许/禁用工具、可用工具集合 | “可用”决定工具集合，“预先允许”决定审批，两者作用不同 |
| Agent、附加目录、插件目录 | 选择 CLI agent 与项目可用范围；目录需要存在 |
| MCP 配置、仅加载该 MCP、设置来源 | 控制此类运行加载哪些配置；普通 JSON 设置中不要填写 API 密钥 |
| 单轮费用上限、备用模型 | 费用按 Claude Code 自己的口径限制；备用模型仍需当前 API 支持 |
| 不展开斜杠命令和技能 | 启用后会影响相应原生命令/技能使用 |

界面另有“跳过全部权限检查”危险项；习惯配置不会替用户开启。默认的 `acceptEdits` 与普通审批设置也应分别理解。

### Antigravity（agy）

默认完整访问模式为 `accept-edits`，另有 `auto` 和 `plan`。可设置思考强度、Agent、agy 项目、附加目录、终端沙箱、单轮时间上限、临时 settings、斜杠展开和续接。时间上限为 0 时等待 CLI 本轮结束。

**2026-11-10 修复**：`gemini-4-argon-medium` 等具体模型已包含强度档位，MW 不再同时追加全局 `--effort high`；不会自动剥后缀或改成别的模型。要用 high，在模型列表选择真实存在的 high 变体；不带档位的基础模型名仍可配合 effort，由 agy 校验是否支持。固定强度模型不能据后缀推导其他档位。`/effort high` 保存的是基础模型的附加参数，不覆盖当前具体模型。此前统一 high 的预设有误，现已更正为跟随模型。

账号不支持 `auto` 时，agy 会警告并退回 `default`；这是模式提示，不表示本轮失败。MW 会即时显示降级，失败时优先显示最终结果或结构化错误中的公开原因，不再把这条警告当成失败原因；CLI 没给原因时会明确说明。权限与沙箱选择保持原设置。早期模型参数修复。

**2026-11-22 修复**：本机完整模式从不受账号支持的 `auto` 改为 `accept-edits`。agy 1.5.12 存在“模型重试成功后，JSON 最终状态仍带入先前失败”的上游问题，[官方 1.5.13](https://github.com/google-antigravity/antigravity-cli/releases/tag/1.5.13) 已修复。MW 仍按真实终态报告失败，保留部分回答与会话；不会因回答看起来完整就改成成功，也不自动重跑可能已修改文件的任务。调查、安装状态和实测见本次报告。

agy 当前是单向 headless 接入，工具权限由 agy 管理，不能在 MW 回答审批或中途补充。界面保留危险的自动批准选项，习惯配置不启用它。需要交互能力时使用 agy 终端，不能把未响应的审批误判成 MW 已批准。

### Codex

| 设置 | 含义 |
|---|---|
| 执行范围 | 默认 `workspace-write`；`danger-full-access` 表示不提供系统沙箱，仍不等于管理员权限 |
| 审批方式 | 默认 `on-request`；另有 `untrusted`、`never`。`never` 表示不询问、拒绝超出范围操作 |
| 思考强度 | 默认 `high`。本机登录按精确模型的声明显示，部分模型还提供 `max` 和 `ultra`。API 引用独立判断 |
| 网页搜索 | 默认缓存搜索，可选实时或关闭 |
| 沙箱联网、附加可写目录 | 与网页搜索分别设置；联网默认关闭 |
| 续接、整轮等待上限 | 默认续接；上限 0 表示不限，可通过停止操作取消 |

运行中补充通过原生 `turn/steer` 交给当前轮次；审批和问题通过原生 RPC 回答。API 模式只使用 Responses。聊天/只读映射为 `read-only`。

### DSH

可在 CLI 设置里添加 DSH 原生技能目录。默认执行范围 `workspace-write`，支持续接、输出 token 上限、模型总窗口、请求重试次数和整轮等待上限。输出和窗口填写 0 时继承来源或模型能力表；重试默认 0。

DSH 当前没有单独的 `/effort` 设置：适配器从 API 来源的模型参数读取可识别的思考强度/预算。单次任务可从输入框选择强度，未指定时沿用来源参数。窗口和输出上限应与实际模型匹配。

headless 没有审批回答通道，因此不能在 MW 中等待用户授权后继续；超出已允许范围的操作拒绝。运行中补充和图片也未接入。不要用放宽执行范围来冒充实现了交互审批。

### Kimi Code

默认完全访问模式为 `default`（每次询问，仅只读自动）；可选 `yolo`（常规编辑和命令自动执行，高风险操作与提问仍询问）、`auto`（全部自动执行，不询问审批）或 `plan`（仅计划）。聊天/只读模式始终使用 `plan`。需要审批的操作默认“在工作台询问”，在完全访问模式下可改为“自动允许”（自动批准工具审批，Kimi 的选择问题和计划审阅仍转给用户）或“拒绝”。思考强度默认 `high`，仅采用当前 ACP 模型实际公布的值，不支持时保留 CLI 默认并提示。

在内置 Kimi 原生终端中，`full_mode` 为 `yolo` / `auto` / `plan` 时分别传递 `--yolo` / `--auto` / `--plan`；“自动允许/拒绝”选项仅由聊天 ACP 适配器执行。

续接默认开启。附加目录在新建原生会话时使用，目录或来源/模型改变会建立新会话。API 模型后备窗口默认 262144 token，仅在来源未声明窗口时使用；整轮等待上限 0 为不限时。

提问卡片、计划审阅或“在工作台询问”下的审批卡片即时显示，只接受列出的选项；任意自由文本不会被解释为授权。普通运行中补充在当前原生轮次结束后作为下一次 prompt 发送，并在发送后确认接收，不能即时打断原生思考或执行。

## `/` 命令如何执行

在“CLI 设置 → / 命令”查询当前类型的目录，或在聊天输入框单独输入一行 `/命令 参数`。命令消息不要同时带附件或本机路径引用；执行会话命令前先切换到该 CLI 来源。未知命令会明确拒绝，不会悄悄作为普通模型消息发送。

| 界面分类 | 实际动作 |
|---|---|
| 工作台操作（host） | MW 打开设置、切换模型、显示绑定、停止任务等；部分信息命令只运行本机 CLI 查询 |
| CLI 原生（native） | 适配器调用已登记的原生 RPC、命令或技能，可能调用模型和工具，沿用当前权限与预算 |
| 终端专用（terminal） | 从 CLI 设置打开内置原生界面，再在该界面执行 |
| 暂不支持（unsupported） | 当前接口没有映射；MW 不执行，也不转成普通提示 |

通用宿主命令包括 `/help`、`/model [精确模型名]`、`/settings`、`/permissions`、`/status`、`/resume`、`/new`、`/clear`、`/stop`。其中 `/resume` 显示本聊天绑定，并不接管未知外部会话；`/new` 新建聊天；`/clear` 仅解除 CLI 续接绑定，保留 MW 历史。

`/effort` 查看当前可选值，带参数时保存下一轮设置；DSH 没有该独立映射。`/plan` 只对声明 `full_mode=plan` 的 Claude、agy、Kimi 生效；Codex、DSH 会说明没有对应映射。`/config` 不带参数打开设置，Claude 的带参数形式交给原生 CLI。

| 类型 | 已登记的重要原生命令 | 终端/未支持范围 |
|---|---|---|
| Claude Code | `/output-style`、`/fast on\|off`、`/rename 名称`、`/skill 技能名 [要求]`；以及 `/compact`、`/context`、`/usage`、`/autocompact`、`/init`、`/review`、`/security-review`、`/simplify`、`/verify`、`/debug`、`/doctor`、`/deep-research`、`/recap`、`/insights`、重载插件/技能与 agent 列表等，完整列表看 `/help` | `/batch`、`/loop`、`/goal` 依赖长期后台会话，当前只能在原生终端使用；未登记的交互命令不承诺支持 |
| agy | `/skills`、`/skill 技能名 要求`、`/agy-help`、`/usage`、`/quota`、`/credits`；版本、模型、agents、MCP 和插件也可查询 | 压缩、审阅、登录等交互专用命令按目录显示终端说明 |
| Codex | `/skills` 查询当前项目技能，`/skill 名称 要求` 提交原生技能输入。`/compact` 使用 `thread/compact/start`，需已有绑定；`/review [要求]` 使用 `review/start` | 其余以当前目录为准，不把 Codex 终端所有命令映射为普通提示 |
| DSH | 可在设置中添加技能目录，聊天可按名称要求使用技能，由 DSH 调用原生 `skill` 工具。headless 没有登记斜杠命令 | 从 DSH 原生界面访问会话、工具、技能和模型设置 |
| Kimi Code | `/skills` 查看运行时目录，`/skill 名称 要求` 调用技能，`/fork` 从已有会话分叉。另有 `/usage`、`/mcp`、`/tasks`、`/kimi-help`、`/kimi-status` 等，实际以 ACP 公布为准 | `/compact` 的完成状态需在原生终端确认。登录和 provider 管理由 CLI 负责 |

`mw command -c <聊天ID> /help` 可从终端查看此来源的命令；`mw command -c <聊天ID> /skill <名称> <要求>` 使用同一分发和等待机制。独立原生界面从桌面打开。

Claude `/review` 映射为原生 `code-review` 技能；`/skill` 可调用已安装的技能/自定义命令，未安装或被禁用时由 CLI 报错。`/fast` 可能改变计费，习惯配置不会主动开启。不同 CLI 的同名命令可能一个是宿主查询、另一个是原生执行，应以目录标签为准。

## 从 `mw` 命令行使用

`mw` 是 MW 服务的客户端。它选择来源、发送任务、查看记录和回答问题；所选来源决定实际使用 MW 执行器还是某个外部 CLI。在项目根目录可以直接运行 `.\mw.cmd`，已加入 PATH 时可简写 `mw`。

```powershell
.\mw.cmd help
.\mw.cmd status
.\mw.cmd models --json
.\mw.cmd projects
.\mw.cmd chats --project "项目名称"
.\mw.cmd help send
```

发起任务时，用 `models --json` 返回的来源 ID 与精确模型名；例如命令结构为 `mw send --provider <来源ID> --model <模型ID> --project <项目> "任务要求"`。默认是普通 `full`，可显式传 `--mode full`。发到已有聊天用 `--chat <聊天ID>`，后台启动用 `--detach`。

| 命令/参数 | 用途 |
|---|---|
| `mw watch <run ID>` | 跟踪已启动任务；`--timeout` 只限制客户端等待，到时任务继续 |
| `mw input <run ID> "回答或补充"` | 回答问题或追加要求；仍受该 CLI 的 input 能力限制，DSH/agy 不支持，Kimi 普通补充排队 |
| `mw cancel <run ID>` | 请求停止任务 |
| `mw show <聊天ID> --tools` | 查看对话与工具记录 |
| `--on-ask prompt/exit/wait/auto` | 在终端回答、交给调用方、等待其他入口回答，或自动选择；非交互时 `auto` 按退出码 3 交接 |
| `--json` | stdout 输出 JSON Lines；进度在 stderr，适合脚本调用 |

`mw send` 发送普通任务文本；网页的 `/` 命令分发不是 `mw send` 的终端别名。查看 CLI 类型/设置等高级接口可用 `mw api GET /api/cli/catalog` 或 `mw api GET "/api/cli/options?provider=来源ID"`；不要把网页原生命令简单改成 `mw send "/compact"`。

## 恢复与排查

找不到 CLI 时，先在“CLI 设置”的可执行文件状态与“查看 → 版本”核对安装；信息查询会运行一次 CLI，但不等于启动模型任务。原生目录为空时，核对终端登录，再刷新模型。API 接入先核对协议、来源引用和精确模型名。

当前聊天需要重新建立上下文时用 `/clear` 或“本对话开新 CLI 会话”，不需要删除聊天历史。切换 API 来源后以新运行的实际绑定为准，不假定不同来源共享原生会话。外部 CLI 历史导入范围不同：Codex、DSH、Kimi 当前不提供自动枚举导入；已有 MW 绑定的续接另行支持。

源代码与运行服务可能不同步。若指南所述入口未出现，先核对 STATUS 的实际加载版本与生效记录；本指南不代替生产验收。问题报告保留来源类型、协议、CLI 版本、错误与运行 ID，不附 API Key 或私有登录文件。

## 核对入口

- 类型、协议、宿主命令与习惯配置：[cli_registry.py](../cli_registry.py)。
- 五类适配：[Claude Code](../cli_claude.py)、[agy](../cli_agy.py)、[Codex](../cli_codex.py)、[DSH](../cli_dsh.py)、[Kimi Code](../cli_kimi.py)。
- API 引用与界面：[providers.py](../providers.py)、[static/app.js](../static/app.js)、[static/index.html](../static/index.html)。
- 命令行与规则：[mw.py](../mw.py)、[cli_rules.py](../cli_rules.py)。
- 本指南核验与备份记录：CLI_GUIDE_REPORT.txt。


## 补充、过程与跨项目接续（0.6.43）

agy 执行中可点「补充」排队，或点「Send now」立即发送；已排队记录也可提前发送。界面分别显示等待送达、正在发送、已送达和未送达，提问提交后等待接收，避免重复回答。同一会话保留原生上下文。带 print 专用覆盖的 agy 配置保留原执行方式，界面按能力隐藏补充操作。

公开过程文字在工具开始或协议明确给出过程段时落盘，最终答复单独保存；补充及问答在实时界面和历史中都能查看。中途断开只保证已提交的记录，不提取私有推理，也不修补旧聊天缺失的过程。

「在新对话中接续」先选择目标项目（默认原项目），显示实际工作目录；新对话只读关联原聊天，后续调用使用目标目录。创建后仍由用户发送首条消息，原聊天和已有草稿保留。
