# 本机设置与数据文件

配合 `SKILL.md` 使用。`<程序目录>` 是代码目录，`<数据目录>` 是运行数据目录（`local_settings.json` 的 `data_dir`，默认 `%LOCALAPPDATA%\ModelWorkbench`；`mw` 先认环境变量 `MW_DATA_DIR`）。

## local_settings.json（`<程序目录>`，本机专用，不随程序分享）

没有接口，手改：先备份；文件可能带 UTF-8 BOM，用 `utf-8-sig` 读、写回时保留 BOM；只改需要的键；改完请用户重开工作台。发布包里有 `local_settings.example.json`。

| 键 | 作用 | 不填时 |
|---|---|---|
| `data_dir` | 运行数据目录。迁移时先完全退出工作台，整体复制目录，再改这个键 | `%LOCALAPPDATA%\ModelWorkbench` |
| `node_dir` | 含 `node.exe` 的目录（MCP 扩展、DSH） | PATH 上的 node |
| `tool_services_dir` | 共享联网服务（DeepSeek 搜索/抓取）的配置目录 | `<数据目录的上一级>\AIPlatform\ToolServices` |
| `backup_dir` | CLI 工作约定里“改动前备份到哪里” | 数据目录所在盘的 `\Backups\Config` |
| `music21_python` | 装有 music21 的独立 Python（谱面分析） | 环境变量 `FUUKO_MUSIC21_PYTHON`；都没有时提示安装 |
| `twelvetake_python` | 装有 twelvetake-reaper-mcp 的独立 Python（REAPER 实时编辑） | 环境变量 `FUUKO_TWELVETAKE_PYTHON` |
| `kimi_cli_backend` | `native`（默认）；旧安装可设 `wsl` | `native` |
| `kimi_cli_path` / `kimi_cli_home` | Kimi CLI 可执行文件 / 私有数据目录 | PATH 上的 `kimi` / `~\.kimi-code` |
| `kimi_wsl_distro` / `kimi_wsl_user` | 旧 WSL 方式下 Kimi 登录所在的发行版和账户 | WSL 默认值 |
| `android_sdk` / `android_jdk` / `android_avd_home` | 构建与测试手机 APK 的 Android SDK、JDK 17、模拟器目录 | `ANDROID_SDK_ROOT`、`JAVA_HOME`、`ANDROID_AVD_HOME` |
| `remote_ssh_host` | 手机遥控反向隧道所用服务器的 SSH Host 别名 | `mw-remote-server` |

## 数据目录里的文件

| 路径 | 内容 | 怎么改 |
|---|---|---|
| `session.json` | 当前后台的端口、令牌、pid、版本 | 后台自动写；只读取 |
| `server.lock` | 单实例锁 | 自动 |
| `workbench.sqlite3` | 项目、对话、消息、记忆、草稿、工作项、工作树（含拖动位置 `work_layout`）、收尾记录 | 只经接口或 `mw`；备份要先退出工作台，或用 SQLite backup API |
| `delegations.sqlite3` | 子任务 | 自动 |
| `providers.json` | 来源配置（不含密钥） | `POST /api/providers`、`/api/providers/delete`、`/api/models?refresh=1` |
| `credentials\<来源id>.dpapi` | DPAPI 加密的密钥 | 只经 `POST /api/providers` 的 `key` |
| `removed_providers.json` | 删除来源时留下的不含密钥的记录（最近 50 条） | 删除时自动写 |
| `settings.json` | `default_provider`、`default_model` 等（其他键保留） | `POST /api/default-model` |
| `effort_catalog.json` | 推理强度档位实测结果 | `POST /api/model/test`、真实任务自动记录 |
| `memory_settings.json` | 后台整理、语义检索设置 | `POST /api/memory/settings` |
| `auto_handoff_settings.json` | 接近上下文上限时自动接续 | `POST /api/handoff/settings {auto_enabled}` |
| `plugins.json` | 工具包开关（缺省为开） | `POST /api/plugins` |
| `plugins\` | MCP 扩展的安装、设置、任务 | `POST /api/extensions` |
| `quota-cache.json` / `quota-prefs.json` | 额度结果缓存 / 收起的卡片 | `POST /api/quota` |
| `cli-settings\<类型>.json` | 各类 CLI 的设置 | `POST /api/cli/options`、`/api/cli/profile` |
| `cli-sessions\<类型>\<对话>.json` | CLI 续接信息 | 自动；`POST /api/cli/reset-session` 重置 |
| `cli-home\…`、`cli-homes\…` | CLI 私有目录 | 自动，不手改 |
| `skill_roots.json` | 额外技能根目录 `{"version":1,"roots":[{"id","path"}]}`，最多 8 个，≤16 KB | 手写（id 为 `[a-z0-9][a-z0-9_-]{0,31}`，路径须是绝对路径，不能是盘根、用户主目录、UNC 或 .ssh/.claude 等受保护目录） |
| `ui_layout.json` / `ui_theme.json` / `desktop_window.json` | 界面布局、配色、窗口位置 | `POST /api/ui-layout`、`/api/theme`；窗口位置自动 |
| `attachments\`、`run-inbox\`、`backups\`、`WebView2\` | 附件副本、运行中补充、文件工具覆盖前的备份与损坏模块的备份、桌面浏览器缓存 | 不手改 |
| `models\…` | 本机语义检索模型 | `setup_semantic_memory.py` |

数据目录之外：`<数据目录>-workspaces\日常对话`（默认项目目录）、`<数据目录>-devcopies\`（开发副本）、`<数据目录的上一级>\AIPlatform\ToolServices\`（联网服务配置与加密密钥）、`<数据目录的上一级>\ModelWorkbenchRemote\`（手机遥控状态，见 `mobile-remote.md`）。

## memory_settings.json

| 键 | 默认 | 说明 |
|---|---|---|
| `auto_enabled` | `true` | 空闲时用该对话的 API 模型整理记忆（花该来源的额度） |
| `semantic_enabled` | `true` | 本机语义检索（不花 API 额度） |
| `idle_seconds` | 90 | 30–3600 |
| `daily_calls` | 12 | 1–100（失败也计次） |

外部 CLI 对话不参与整理。

## 后台进程与生效

- `server.py`：每个数据目录一个长驻进程；窗口关闭、没有接口调用且空闲约 180 秒后退出。
- 每次 `POST /api/send` 起一个新的 `worker.py`；接续、记忆整理、模型测试也各自起子进程。所以任务侧模块（worker、transport、providers、native_tools、toolbox、各 CLI 适配器、插件等）下一轮就生效。
- 只由后台加载的模块（server、ui_layout、ui_theme、default_model、cli_terminal、dsh_web_gateway 等）和 `local_settings.json` 需要关窗重开；`/api/ping` 的 `stale: true` 表示后台加载的代码已过期，启动器下次打开窗口时会替换它（有任务时先询问）。
- `static\` 前端每次请求都从磁盘读（no-store），重新载入页面即可；新增文件名需要改后台的白名单并重启。
- 每次读取都重新读的配置：providers.json、settings.json、memory_settings.json、auto_handoff_settings.json、plugins.json、cli-settings。例外：quota-cache.json 每个数据目录只读一次；`data_dir` 在后台启动时确定；`node_dir` 在加载扩展模块时确定。
- 修改任务侧代码后若出现语法错误，后台会换回上次能启动的版本，坏的副本放在 `<数据目录>\backups\worker-broken\`。
