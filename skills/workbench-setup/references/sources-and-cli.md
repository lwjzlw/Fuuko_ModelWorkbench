# 来源、CLI、推理强度、额度

配合 `SKILL.md` 使用。所有修改都走接口（`POST /api/providers`、`/api/cli/options` 等），不手改 `providers.json` 或 `cli-settings\*.json`。

## 来源记录（providers.json）

格式 `{"schema_version":1,"providers":[…]}`。经 `POST /api/providers` 写入：不带 `id` 新建，带 `id` 与原记录合并（未知 `id` 报错，不会新建）。

| 字段 | 规则 |
|---|---|
| `id` | `[a-z][a-z0-9_-]{0,63}`；新建时自动生成 `source_<12位十六进制>` |
| `label`、`vendor`、`group` | 显示名、厂商、令牌分组 |
| `protocol` | API：`anthropic`、`chat_completions`、`responses`；CLI 经 API：`cli_claude`、`cli_codex`、`cli_dsh`、`cli_kimi` |
| `base_url` | 只写根域名时补 `/v1`；带路径时按完整前缀用（如 Google `/v1beta/openai`、OpenRouter `/api/v1`） |
| `model`、`models` | 默认模型；模型目录（一般由 `GET /api/models?refresh=1` 写入，≤10000 条，id 不重复） |
| `auth.mode` | `none`；`bearer`（Authorization: Bearer）；`anthropic`（x-api-key）；`both`；`custom`（`header` 默认 `X-API-Key` + `prefix`）；`kimi_cli`（只能配 `chat_completions` + Kimi Code 官方地址，用本机 Kimi CLI 登录，不收密钥） |
| `headers` | ≤20 个；名字不能含 key/token/auth/cookie/host；值 ≤2000 个可打印 ASCII |
| `user_agent` | ≤512 个可打印 ASCII，默认 `ModelWorkbench/2.0` |
| `timeout_seconds` | 0（不限时，默认）或 1–600 |
| `max_output_tokens` | 0（自动 = 32000）或 1024–131072 |
| `context_chars` | 0（不用字符预算；窗口未知时按 128K token 长上下文假定）或 20000–1000000（窗口未知时改按此字符预算） |
| `context_window_tokens` | 0（按型号查官方窗口表，查不到按 128K 假定，选择器标「窗口未登记」）或 1024–10000000 |
| `retry_count` / `retry_interval_seconds` | 0–10（默认 3）/ 1–300 秒（默认 5）；网络错误、408/429/5xx 时整次重发，不重复执行工具 |
| `prompt_cache` | `off`、`anthropic_5m`、`anthropic_1h`；非 off 只用于 `anthropic` 协议 |
| `options` | 只允许 `thinking`、`reasoning`、`reasoning_effort`、`temperature`、`top_p`、`include`、`output_config`（仅 anthropic，且只能是 `{"effort":"low…max"}`）、`service_tier`（仅 `responses`/`chat_completions`，支持 `auto`/`default`/`flex`/`priority`/`ultrafast`，含经本机网关的 CLI）；JSON ≤10000 字符 |
| `model_overrides` | 以精确模型名为键，值只含 `options`、`max_output_tokens`、`context_chars`、`context_window_tokens`（范围同上） |
| `quota_estimate` | `{"monthly_usd":0–100000,"reset_day":1–28}`，用于本地估算余额；0 关闭 |
| `api_source_id` | 仅 CLI 经 API 的来源：指向另一个普通 API 来源（不能链式引用，不能带密钥）；地址、鉴权、模型等沿用被引用的来源 |
| `cli_api_protocol` | 默认 claude→anthropic、codex→responses、其余 chat_completions；Claude Code 只接 anthropic，Codex 只接 responses，DSH/Kimi 三种都接 |

- 不允许的字段：`key`、`api_key`、`token`、`secret`（密钥走请求体顶层的 `key`，见 SKILL.md 的安全写法）。密钥 ≤8192 个可打印 ASCII、无空白。
- 返回里只有 `has_key`、`configured`，不会回显密钥。
- 内置只读来源：`agy_cli`、`claude_cli`、`codex_cli`、`kimi_cli`（检测到 CLI 才出现，用 CLI 自己的登录）。DSH 没有内置项，只能经 API 接入。
- 删除：`POST /api/providers/delete {"id"}`，规则见 `api.md`。

## CLI 设置（cli-settings\<类型>.json）

同一类 CLI 的所有来源共用一份设置。`POST /api/cli/options` 的 `values` 从默认值开始校验：**没发送的键会被重置**，所以先 GET，改动后整份发回。类型：`bool` 必须是真布尔；`select` 必须是选项之一；`int` 在范围内；`text` 为 `[A-Za-z0-9_@.][A-Za-z0-9 _@.:/\-]{0,119}`；`json` 是 ≤8000 字符、能解析成对象的字符串；`lines` 最多 8 行（目录项必须是已存在的绝对目录）。只读/聊天模式下所有 CLI 都被强制为只读或规划，权限项只在完全访问模式起作用。

### Claude Code（claude）

| 键 | 取值（默认） | 作用 |
|---|---|---|
| `full_mode` | acceptEdits / default / auto / dontAsk / plan（acceptEdits） | `--permission-mode` |
| `approval` | ask / allow / deny（ask） | 工作台怎么答复权限请求 |
| `effort` | '' / low / medium / high / xhigh / max（''） | `--effort` |
| `allowed_tools` / `disallowed_tools` / `tools` | 行 | 对应命令行参数 |
| `agent` / `agents` | 文本 / JSON | `--agent` / `--agents` |
| `add_dirs` / `plugin_dirs` | 目录行 | `--add-dir` / `--plugin-dir` |
| `settings` / `mcp_config` | JSON | `--settings` / `--mcp-config` |
| `disable_slash_commands`、`strict_mcp_config` | 布尔（false） | |
| `resume` | 布尔（true） | 续接同一 CLI 会话 |
| `max_budget_usd` | 0–10000（0） | |
| `fallback_model` | 文本 | |
| `setting_sources` | '' / project,local / user,project,local / project | |
| `skip_permissions` | 布尔（false）**危险** | 跳过全部权限检查 |

### Codex（codex）

| 键 | 取值（默认） | 作用 |
|---|---|---|
| `sandbox` | workspace-write / danger-full-access（workspace-write） | 沙箱 |
| `approval` | on-request / untrusted / never（on-request） | 审批策略 |
| `effort` | '' / none / minimal / low / medium / high / xhigh / max / ultra（high） | 每轮强度 |
| `web_search` | cached / live / disabled（cached） | |
| `network_access` | 布尔（false） | 沙箱内联网 |
| `add_dirs` | 目录行 | 可写目录 |
| `resume`、`timeout` | 布尔（true）、0–86400（0） | |

### Kimi Code（kimi）

设置文件格式不同：`{"version":1,"options":{…}}`，文件损坏时报错而不是回退默认。

| 键 | 取值（默认） | 作用 |
|---|---|---|
| `full_mode` | default / yolo / auto / plan（default） | ACP 模式 |
| `approval` | ask / allow / deny（ask） | |
| `effort` | '' / off / on / low / medium / high / max（high） | 模型支持思考时才生效 |
| `supplement` | now / queue（now） | 运行中补充：now 立即打断当前轮次重发，queue 排到下一轮 |
| `resume`、`add_dirs` | 布尔（true）、目录行 | |
| `api_context_tokens` | 4096–10000000（262144） | 来源未给窗口时的上下文后备 |
| `timeout_seconds` | 0–86400（0） | |

### Antigravity（agy）

| 键 | 取值（默认） | 作用 |
|---|---|---|
| `full_mode` | accept-edits / auto / plan（accept-edits） | `--mode` |
| `effort` | '' / low / medium / high / xhigh / max（''） | 模型 id 已带档位时不传 |
| `agent`、`project` | 文本 | `project` 会强制走打印模式 |
| `add_dirs` | 目录行 | |
| `sandbox`、`disable_slash_commands` | 布尔（false） | 后者强制打印模式 |
| `print_timeout` | 0–86400（0） | |
| `settings` | JSON | 强制打印模式 |
| `resume` | 布尔（true） | |
| `skip_permissions` | 布尔（false）**危险** | |

`project`、`settings`、`disable_slash_commands` 都为空时走交互（ACP）通道，才支持运行中补充和图片。

### DSH（dsh）

`sandbox` workspace-write / danger-full-access、`resume`（true）、`session_history`（false）、`skill_dirs`、`max_tokens` 0–131072（0 跟随来源）、`context_window`、`retry_count` 0–10、`timeout`。DSH 无人值守、不支持审批。

### 危险项（都只在完全访问模式起作用，改之前必须用户明确同意）

| CLI | 放宽权限的设置 |
|---|---|
| Claude Code | `skip_permissions`；`approval=allow`（自动同意所有权限请求）；`full_mode=auto`；放宽的 `allowed_tools`/`settings` |
| Codex | `sandbox=danger-full-access`；`network_access=true`（没有自动同意的审批值） |
| Kimi Code | `full_mode=auto`（全部自动，含高风险）与 `yolo`；`approval=allow` |
| agy | `skip_permissions`；`full_mode=auto`；`settings` 里的 permissions.allow |
| DSH | `sandbox=danger-full-access` |

### 能力标志（来源记录与 `GET /api/cli/options` 里都有）

| CLI | 运行中补充 | 图片 | 立即发送 | 插话（steer） |
|---|---|---|---|---|
| Claude Code | 是 | 是 | 否 | — |
| Codex | 是 | 是 | — | 是 |
| Kimi Code | 是 | 是 | `supplement=now` 时是（`send_now_mode=interrupt`） | 否 |
| agy | 仅交互通道 | 仅交互通道 | 仅交互通道 | — |
| DSH | 否 | 否 | — | 否 |

## 推理强度

- 档位全集：`none minimal low medium high xhigh max ultra`，`''` 表示跟随默认。
- 候选：anthropic/claude 为 low–max；responses/codex 全部 8 档；chat_completions/dsh 为 none–max；kimi 为 none/low/medium/high/max；agy 按同系列模型变体切换（`mode=variant`）。
- 实测记录：`<数据目录>\effort_catalog.json`，状态 verified（接受过）、declared（CLI 声明、未测）、unverified（未测）、doubtful（常规档位全被拒而其他档位“通过”，疑似被中转忽略）；被拒的档位不再出现。`POST /api/model/test` 带 `effort` 或真实任务成功都会写入（后者记为 actual_use）。
- 怎么传：anthropic `output_config.effort`；responses `reasoning.effort`；chat_completions `reasoning_effort`（none 还会关闭思考）；Claude Code/Codex/Kimi 本轮覆盖 CLI 的 `effort` 设置（Kimi 的 none→off）；DSH 覆盖其配置；agy 换同系列模型。
- 对话保存的档位在 `chats.effort`；换模型后无效的档位自动清空。

## 额度适配

| 来源 | 适配器 |
|---|---|
| CLI 且没有 API 地址 | agy、codex、kimi_code，其余 `cli`（如 Claude：只能在网页查看，状态 unsupported） |
| `auth.mode=kimi_cli` | kimi_code（订阅窗口） |
| `*.deepseek.com` | deepseek（余额） |
| openai.com | openai |
| 回环地址 | local（不查） |
| 其他 | relay（尝试常见中转的余额/用量接口；没有接口时为 unsupported） |

- 结果缓存在 `<数据目录>\quota-cache.json`（30 分钟或窗口重置后算旧缓存），收起的卡片在 `quota-prefs.json`。
- 一次刷新最多 8 个并行；同一来源正在查时不会再查一遍。
- 状态：ok、unauthorized（401/403）、error、unsupported（不是故障：没有可查的接口）。
