# HTTP 接口参考

配合 `SKILL.md` 使用。所有 `/api/*` 请求：

- 请求头 `X-Workbench-Token: <token>`；`Host` 必须是 `127.0.0.1:<端口>`（`localhost` 会被拒）；`Origin` 不带或为 `http://127.0.0.1:<端口>`。端口和令牌在 `<数据目录>\session.json`，每次后台启动都会换令牌。
- POST：`Content-Type: application/json`，1 字节到 1 MiB，一个 Content-Length；只有 `/api/attachments` 例外（原始字节）。
- GET 查询参数重复时取最后一个；工作项（organization）接口拒绝重复或未知参数，POST 不能带查询串。
- 错误：`{"error": "...", "code"?: "..."}`。版本冲突（revision）、忙、服务变更返回 409；参数错误 400；其他 500。
- `mw api GET|POST <路径> [JSON]` 会拒绝 `/api/` 以外的路径和 `/api/shutdown`。

下表 G=GET、P=POST。

## 项目、对话、任务

| 接口 | 字段与说明 |
|---|---|
| G `/api/bootstrap` | 版本、来源、项目、`data_path`、默认来源/模型 |
| G `/api/chats` | `project_id`；含已归档，不含子任务对话 |
| G `/api/chats/recent` | `limit` 1–100（默认 10）、`offset`、`archived` true/false、`q`（标题、项目名，以及会话里的输入和回复：≥3 字走全文索引，2 字只查最近 300 个对话；内容命中的条目带 `match:{message_id, role, excerpt}`）；辅助工作的对话不出现（搜索也不出现） |
| G `/api/chat` | `id`；`view=header` 不带消息。完整视图另有 `delegations`、`active_run_id` |
| G `/api/chat/links` | `chat_id` |
| G `/api/runs/active` | 正在运行的任务（不含子代理和辅助工作的对话；手机通知也用它） |
| G `/api/run` | `id`、`after`；返回 `{id,status,events[after:],next}`，status 为 running/complete/error/cancelled；只在内存里，后台重启后消失 |
| G `/api/drafts`、`/api/model-frequencies` | 草稿、各模型使用次数 |
| P `/api/projects` | `name` ≤200、`path`（已存在的绝对目录，不能是盘根或用户主目录）、`kind` regular/auxiliary、`parent_project_id`；同一路径返回已有项目 |
| P `/api/project/update` | `id` + `name`/`archived`/`kind`/`parent_project_id` |
| P `/api/chats` | `project_id`、`provider`、`model`、`title`、`auxiliary`（名称：建在该项目的辅助工作 `<项目>\work\aux\<名称>`，同名复用） |
| P `/api/chat/update` | `id` + `title`/`provider`+`model`/`archived`/`effort`/`project_id`；运行中不能换模型、归档或移动；移动只在主项目和它的辅助工作之间，带附件的对话不能移动 |
| P `/api/chat/continue` | `source_chat_id`、`provider`+`model`（同时给或都不给）、`title`、`project_id`；新建对话并只读关联原对话 |
| P `/api/chat/link`、`/api/chat/unlink` | `chat_id`、`source_chat_id` |
| P `/api/draft` | `project_id`、`chat_key`（`new` 或对话 id）、`text` ≤200000、`files` ≤32、`attachment_ids` ≤8；内容为空即删除草稿 |
| P `/api/send` | `chat_id`、`provider`、`model`、`mode` chat/read/full、`text` ≤50000、`attachment_ids` ≤8、`effort`、`cli_command{name,arguments}`；返回 `{run_id}`。一个对话同时一个任务，全局最多 3 个 |
| P `/api/cancel` | `run_id`；连同子任务一起取消 |
| P `/api/run/input` | `run_id`、`text` ≤20000、`attachment_ids`、`send_now`（布尔，仅支持的 CLI）、`input_id`（32 位十六进制，立即送出指定补充）、`expected_waiting`（回答提问时的比较条件）；最多 20 条待送达 |
| P `/api/attachments?project_id=&name=` | 原始字节 ≤10 MiB；图片、文本/代码、PDF、DOCX；返回附件 id |
| G `/api/attachment?id=` | 附件原始字节 |

## 来源、模型、推理强度、默认模型

| 接口 | 字段与说明 |
|---|---|
| G `/api/models` | `provider`、`refresh=1`（向上游拉目录并写回 providers.json） |
| G `/api/effort` | `provider`、`model` → `{executor, default, default_label, mode: level/variant/none, current, options:[{value,label,status,model?}], note}` |
| P `/api/providers` | 不带 `id` 新建，带 `id` 与原记录合并；字段见 `sources-and-cli.md`；密钥放顶层 `key`（DPAPI 另存，不回显） |
| P `/api/providers/delete` | 只接受 `{id}`；内置、被 CLI 来源引用、正在运行任务的拒绝；删除条目和密钥，不含密钥的记录进 `removed_providers.json` |
| P `/api/default-model` | `provider`、`model`（都为空串恢复自动） |
| P `/api/model/test` | `provider`、`model`、`effort`?；子进程里真实调用一次，记录该档位是否被接受 |

## CLI

| 接口 | 字段与说明 |
|---|---|
| G `/api/cli/options` | `provider`、`chat_id`? → schema、values、defaults、commands、profile、能力标志；不会启动 CLI |
| P `/api/cli/options` | `provider`、`values`（**完整**；缺的键重置为默认）；下一轮生效 |
| P `/api/cli/profile` | `provider`、`apply:true` 才保存（续接开、effort=high，不改权限） |
| G `/api/cli/catalog`、`/api/cli/commands?provider=` | CLI 目录、可用斜杠命令 |
| P `/api/cli/command` | `provider`、`chat_id`、`command`、`arguments`、`project_id`、`model`；`/effort <档>` 保存档位，`/plan` 切到规划模式 |
| P `/api/cli/info` | `provider`、`what`（该 CLI 支持的查询项）、`chat_id`、`project_id` |
| P `/api/cli/terminal` | `action:start`（`provider`、`model`、`project_id`、`effort`、`cols`、`rows`）或 `poll/input/resize/close`（`id`、`after`、`text`）；最多 4 个终端 |
| G `/api/cli/conversations` | `provider`；P `/api/cli/import` 导入 CLI 自己的会话；P `/api/cli/reset-session` 重置某对话的续接 |

## 额度

| 接口 | 字段与说明 |
|---|---|
| G `/api/quota` | 只读缓存：`{accounts:[{ids,members,result,probe_ids,host,adapter}], updated_at, revision, refreshing, collapsed}` |
| P `/api/quota` | `{"action":"refresh","ids":[…≤64]}`（不带 ids 查所有来源，含收起的）或 `{"action":"collapse","key":"host|…或account|…","collapsed":bool}` |

## 记忆

| 接口 | 字段与说明 |
|---|---|
| G `/api/memories`、`/api/memory/history` | `project_id`、`provider`、`model`（+`scope`） |
| P `/api/memory` | `project_id`、`provider`、`model`、`scope` global/project/model、`text` ≤100000、`append` |
| P `/api/memory/restore` | `revision_id` |
| G `/api/long-memory` | `project_id`、`provider`、`model`、`q`、`limit`、`archived`、`status` candidate/active/superseded/stale/retracted/all |
| G `/api/long-memory/item`、`/revisions` | + `id` |
| P `/api/long-memory/note` | + `scope`、`title` ≤200、`content` ≤12000、`reason`、`note_id`、`metadata`、`expected_revision`；像密钥的内容会被拒 |
| P `/api/long-memory/transition` | + `id`、`action` accept/retract/mark_stale/restore、`expected_revision` |
| P `/api/long-memory/restore`、`/archive` | + `id`、`revision_id` / `archived` |
| G `/api/memory/status`；P `/api/memory/run` | 后台整理状态 / 立即整理 |
| P `/api/memory/settings` | `auto_enabled`、`semantic_enabled`、`idle_seconds` 30–3600、`daily_calls` 1–100（部分更新） |

## 接续与子任务

| 接口 | 字段与说明 |
|---|---|
| G `/api/handoff`、`/item`、`/job` | `chat_id`、`provider`、`model`（+`id`） |
| P `/api/handoff/settings` | 只接受 `{auto_enabled}` |
| P `/api/handoff/start` | 只接受 `{chat_id, provider, model}` |
| P `/api/handoff/cancel`、`/install`、`/revoke`、`/reject` | 绑定字段 + `id`；运行中拒绝安装/撤销/拒绝 |
| G `/api/delegations` | `chat_id` |

## 工作树（工作地图）

| 接口 | 字段与说明 |
|---|---|
| G `/api/work-graph` | `project_id`?；节点带 `state`、`attention`、`progress`、`chats`、`latest`、`pin` |
| G `/api/work-node`、`/api/work-node/for-chat` | `id` / `chat_id` |
| P `/api/work-node` | `path`（"A/B/C"，≤6 层，每层 ≤100 字）或 `title` + `parent_id` |
| P `/api/work-node/update` | `id`、`revision` + `title`/`note`/`state` open/active/waiting/blocked/done/`next_action`/`waiting_on`/`result`/`archived` |
| P `/api/work-node/move`、`/merge` | `id`、`revision`、`parent_id`（null 为最上层）/ `into` |
| P `/api/work-node/accept`、`/reopen` | `id`、`revision`（+`result`） |
| P `/api/work-node/plan` | `id`、`revision`、`steps:[{title,status pending/active/done/blocked}]` ≤40 |
| P `/api/work-node/refile`、`/chat` | `closeout_id` + `node_id` 或 `path` / `chat_id`、`node_id` |
| P `/api/work-node/pin` | `{id, dx, dy}`（相对父节点，±100000）或 `{id, clear:true}`；不改 revision |
| P `/api/work-graph/unpin` | `{}`：全部恢复自动位置（界面的「整理」按钮） |
| P `/api/work-node/remove` | `id`、`revision`、`keep_children`?：默认连同下级一起删除（一起恢复）；true 时下级先上移一层（重名则 409），只删这一项。返回 `moved_children`、`removed_below` |
| P `/api/work-node/restore` | `id`、`revision`、`children`?（remove 返回的 `moved_children`，挪回它下面）；上一层已删或原位置重名时拒绝 |
| G `/api/work-graph/removed` | 最近删除的节点（不含被合并的、上一层也删了的），带 `path`、`descendants`、`removed_at` |
| P `/api/work-graph/import`、`/import-status` | `{}` / `project_id`（读 `<项目>\status\work_items.json`） |

## 工作项（旧版组织）与工作线

| 接口 | 字段与说明 |
|---|---|
| G `/api/organization` | `project_id` |
| G `/api/work-items` | `project_id`、`q`、`limit` 1–100、`offset`、`state` triage/active/waiting/blocked/done、`archived` |
| G `/api/work-items/unclassified`、`/api/work-item`、`/api/work-item/for-chat` | 未归类对话 / `id` / `chat_id` |
| P `/api/work-items` | `project_id`、`title` 必填；`kind`、`workstream`、`state`、`next_action`、`waiting_on`、`result`、`archived`；done 要有 result |
| P `/api/work-item/update`、`/chat`、`/evidence`、`/undo` | 都带 `id`、`revision`；revision 过期返回 409 |
| G `/api/work-tree`、`/api/work-inbox`、`/api/work-goal`；P `/api/workstream`、`/api/work-goal/*` | 按项目的工作线（旧结构） |

## 工具包、扩展、联网服务

| 接口 | 字段与说明 |
|---|---|
| G/P `/api/plugins` | P：`{id, enabled}`；关闭立即生效，开启下一轮生效 |
| G `/api/extensions?q=`、`/api/extensions/job?id=` | MCP 扩展目录与安装进度 |
| P `/api/extensions` | `{action:"install", id}` → `{job}`；`{action:"enable", id, enabled}` |
| G/P `/api/tool-services` | P：`{id:"deepseek", enabled?, api_key?, expected_revision}`（revision 必填，取自 GET） |

技能没有 HTTP 接口：内置与登记的技能经工具箱的 `skill_list`/`skill_read` 读取。

## 界面、文件、其他

| 接口 | 字段与说明 |
|---|---|
| G/P `/api/ui-layout` | `sidebar_width` 200–520、`dock_width` 320–1200（整数，越界会被夹住）、`sidebar_collapsed`、`sidebar_view` projects/recent；部分更新 |
| G/P `/api/theme` | `mode` mono/system/custom（必填）、`accent`/`background` `#rrggbb`、`invert`；整体替换 |
| P `/api/open` | `path` 或 `attachment_id`、`project_id`、`action` open/folder：在电脑上打开文件或文件夹（会弹窗，非用户要求不用） |
| P `/api/pick` | 弹出文件/文件夹选择框并等待用户，最长 300 秒：**AI 不要调用** |
| G `/api/ping` | `ok`、`version`、`pid`、`stale`、`busy` |
| P `/api/shutdown` | 关闭后台（`mw api` 拒绝调用）。`{handover:true}`（启动器替换过期后台时用）：普通运行中的对话任务留给下一个后台接管，子任务、开发副本和准备中的任务仍会停止；不带时停止全部任务。AI 不要在工作台任务里调用 |

风子工作台的路径 `/t/<令牌>/`：页面、`GET api/health`、`POST api/shutdown`（需要 `X-WB-Control`，有任务时返回 409）。
