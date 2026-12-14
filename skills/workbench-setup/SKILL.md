---
name: workbench-setup
description: 由 AI 直接操作、首次启动、配置和排查模型工作台（ModelWorkbench）及其手机遥控：用 start.py 完成首次自检、桌面编译、隔离依赖安装和 mw 命令注册，再用 mw 命令与本机 HTTP 接口配置 API 来源与密钥、CLI 来源与权限、推理强度、默认模型、项目与辅助工作、发任务与监控、记忆、工具包/MCP/联网服务、额度、工作树与工作项、界面布局、规则与技能目录、风子工作台、手机遥控、发布打包、测试与故障处理。基本不需要人点界面。
---

# 操作和配置模型工作台（给 AI）

模型工作台是 Windows 本机的多模型 agent 工作台：Python 后台（`server.py`，只监听 127.0.0.1）＋ WebView2 窗口。你通过 **`start.py`**、**`mw` 命令** 和 **本机 HTTP 接口** 操作它，界面只是同一套接口的前端。

- `<程序目录>`：代码所在目录（含 `start.py`、`server.py`、`mw.py`、`Launch.pyw`）。
- `<数据目录>`：运行数据。`local_settings.json` 的 `data_dir`，默认 `%LOCALAPPDATA%\ModelWorkbench`；环境变量 `MW_DATA_DIR` 优先。
- 本技能在工作台 `<程序目录>\skills\workbench-setup` 和发布包里各一份，内容相同。

参考文件（需要逐项核对时再读）：

| 文件 | 内容 |
|---|---|
| `references/api.md` | 全部 HTTP 接口：路径、字段、限制、返回 |
| `references/sources-and-cli.md` | 来源字段与校验、各 CLI 的设置项与危险项、推理强度、额度适配 |
| `references/settings-reference.md` | `local_settings.json` 各键、数据目录里每个文件、生效时机 |
| `references/mobile-remote.md` | 手机遥控：架构、配置、构建、发布、排错 |

## 一、先守住的规则

- **密钥不进命令行、文件、日志和聊天。** `mw api POST` 的 JSON 写在命令行参数里，会进进程列表和历史，**不能用来传密钥**。传密钥用下面“安全写入密钥”的 Python 写法，从环境变量或隐藏输入读取。`providers.json` 里不允许 `key`/`api_key`/`token`/`secret` 字段。
- **不直接改数据库和数据文件。** `<数据目录>` 里的 SQLite 和 JSON 只经接口或 `mw` 改；`local_settings.json`、`skill_roots.json` 这类没有接口的才手改，改前先复制备份。
- **改前查现状，改后读回核对。** 每次修改后用对应的 GET 接口确认结果。
- **危险项与环境改动先问用户：** 跳过权限检查（`skip_permissions`）、`approval=allow`、`full_mode=auto`/`yolo`、`danger-full-access`、对外发布或上传、删除来源或数据；把 `<程序目录>` 写入当前用户 `PATH`（`start.py --install-cli`）前也先问用户。
- **不结束 python 进程，不在工作台任务里重启工作台。** 后台会在窗口关闭且空闲约 3 分钟后自己退出；需要重启时请用户关窗再开（见第六节）。
- **`rules\` 下的规则由用户维护**，改前先说明并取得同意。
- **在 Git Bash 里**给 `mw api` 的 `/api/...` 路径加 `MSYS_NO_PATHCONV=1`，否则路径会被改写。

## 二、首次启动（新下载 / 还没有 `mw` 命令）

新用户刚克隆仓库或下载源码包时，`mw` 还不在 `PATH` 里；源码仓库也不附带预编译的 `desktop\bin`、Office 编辑依赖（`vendor\office`）和内置终端依赖（`vendor\terminal`）。**不要假定终端里能直接运行 `mw`。**

- **`mw` 不可用时的替代写法**：在把 `<程序目录>` 加入 `PATH` 之前（或刚加入但当前终端还没重开），下文所有 `mw <子命令>` 都可以直接改写为：
  ```powershell
  python "<程序目录>\mw.py" <子命令>
  ```
  参数、JSON 输出与退出码和 `mw` 完全一致。

### 收到「帮我启动并接入模型」时

- 先区分发行 ZIP、源码和已有安装。Windows 10/11 x64 发行 ZIP 附带桌面程序、Office 编辑和终端依赖，需要另装 Python 3.14 x64。用 `python -c "import sys,struct; print(sys.executable,sys.version,8*struct.calcsize('P'))"` 核对实际解释器。缺少时检查已安装的其他解释器。源码支持 Python 3.11 以上，换了 Python 次版本请按 [隔离依赖说明](../../vendor/README.md) 准备匹配的二进制依赖。按需检查 WebView2 Runtime 和 .NET Framework 4.8。
- 升级时先查旧后台是否有运行中的任务，核对数据目录并提醒备份。保留原数据，在单独的目录使用新程序，不复制旧插件或覆盖旧安装。按需核对快捷方式和 PATH，启动后用 `python mw.py status --no-start --json` 将实际后台版本与 `workbench.json` 比对。若仍复用旧后台，等任务和后台正常结束后再打开。
- 优先复用已有模型来源或已登录的 CLI。没有可用来源时，只询问用户想接入的服务和必要选择。按下文配置并确认连接，用户要求验证对话时用所选模型完成一次简短问答，回报实际使用的模型和结果。手机遥控、语音转写、网页视频等只在需要时配置，参见 [遥控指南](references/mobile-remote.md)、[视频阅读](../../docs/BILIBILI.md) 和 [网页视频制作](../../docs/WEB_VIDEO.md)。

### 首次准备流程

1. **先做只读自检**（一次看清 Python、AIPlatform 完整性、桌面组件、可选依赖、`mw` 是否在 PATH、后台状态）：
   ```powershell
   python "<程序目录>\start.py" --check --json
   ```
2. **先启动后台就能用接口配置**：即使还没编译桌面窗口程序，也可以先无窗口启动后台并开始配置来源/项目/设置：
   ```powershell
   python "<程序目录>\start.py" --serve --json
   ```
3. **补齐桌面窗口程序和可选依赖**（按需要执行）：
   - 只编译桌面窗口（不装第三方 Python 轮子；需本机 .NET 4.8 `csc.exe` 与联网下载 WebView2 SDK）：
     ```powershell
     python "<程序目录>\start.py" --setup --skip-deps
     ```
   - 补装 Office 编辑（DOCX/XLSX/PPTX）与内置交互终端依赖（隔离安装到 `<程序目录>\vendor\office` 和 `vendor\terminal`，不修改全局 Python）：
     ```powershell
     python "<程序目录>\start.py" --install-deps
     ```
   - 若用户需要语义记忆检索（可选）：`python "<程序目录>\src\memory\setup_semantic_memory.py"`。
4. **注册 `mw` 命令到当前用户 PATH**（先征求用户同意；无需管理员权限）：
   ```powershell
   python "<程序目录>\start.py" --install-cli
   ```
   写入注册表 `HKCU\Environment\Path` 并通知新终端生效；**当前已打开的终端继续使用 `python "<程序目录>\mw.py"`**。
5. **打开桌面窗口给用户**：
   ```powershell
   python "<程序目录>\start.py"
   ```
   （未编译时会先自动编译 `desktop\bin`，再打开界面；用户之后也可以直接双击 `start.cmd` 或 `desktop\bin\ModelWorkbench.exe`。）

## 三、连上工作台

```powershell
python "<程序目录>\mw.py" status --json       # 没运行会自动启动；加 --no-start 只查询
python "<程序目录>\mw.py" api GET /api/bootstrap
python "<程序目录>\mw.py" api POST /api/default-model '{"provider":"…","model":"…"}'
```

- 终端里已经能直接用 `mw` 时，可把 `python "<程序目录>\mw.py"` 简写为 `mw`。全局参数：`--json`（JSON Lines，最后一行 `{"type":"final"}`）、`-q`、`--data-dir`、`--no-start`。
- 退出码：0 成功，1 失败，2 用法错误，**3 模型在等回答**，4 后台不可用，124 超时，130 取消。
- 直接 HTTP：端口和令牌在 `<数据目录>\session.json`（`port`、`token`，每次重启都变）。请求头 `X-Workbench-Token: <token>`，`Host` 必须是 `127.0.0.1:<端口>`，POST 为 JSON（≤1 MiB）。错误返回 `{"error": …}`。
- 批量操作或要传密钥时用 Python 客户端（自动读 session.json、必要时启动后台）：

```python
import sys; sys.path.insert(0, r"<程序目录>")
import mw
c = mw.Client(mw.default_data_dir())          # autostart=True
boot = c.get('/api/bootstrap')
c.post('/api/chat/update', {'id': chat_id, 'title': '新标题'})
```

## 四、一次看清现状

| 想知道 | 用 |
|---|---|
| 版本、后台是否在跑、代码是否已过期（需重开） | `GET /api/ping` → `version`、`busy`、`stale` |
| 来源、项目、默认模型 | `GET /api/bootstrap`；`mw models [--provider ID] [--refresh]` |
| 某来源某模型可选的推理强度 | `GET /api/effort?provider=&model=` |
| CLI 设置、能力、可用命令 | `GET /api/cli/options?provider=ID` |
| 工具包、MCP 扩展、联网服务 | `GET /api/plugins`、`GET /api/extensions`、`GET /api/tool-services` |
| 记忆后台整理状态 | `GET /api/memory/status` |
| 额度（只读缓存，不会去查上游） | `GET /api/quota` |
| 正在运行的任务 | `GET /api/runs/active` |
| 工作树 | `GET /api/work-graph[?project_id=]` |

## 五、常用操作

### 模型来源（API）

- **新建**：不带 `id` 的 `POST /api/providers`（自动生成 `source_<12位十六进制>`）；**修改**：带 `id`，只传要改的字段（与原记录合并）。字段和取值范围见 `references/sources-and-cli.md`。
- **安全写入密钥**（新建或换密钥都可以；`key` 放在请求体顶层，不放进记录）：

```python
import os, sys; sys.path.insert(0, r"<程序目录>")
import mw
key = os.environ.pop('NEW_PROVIDER_KEY')       # 由用户在自己的终端里设置；或 getpass.getpass()
c = mw.Client(mw.default_data_dir())
row = c.post('/api/providers', {'label': '我的网关', 'protocol': 'anthropic', 'base_url': 'https://api.example.com',
                                'model': 'claude-sonnet-x', 'auth': {'mode': 'bearer'}, 'key': key})['provider']
print(row['id'], row['has_key'], row['configured'])   # 只回显这些，不回显密钥
```

  密钥只在 `<数据目录>\credentials\<id>.dpapi`（Windows DPAPI 加密）。拿不到用户的密钥时，先建好不含密钥的来源，再请用户运行上面的脚本或在界面填写。
- **模型目录**：`GET /api/models?provider=ID&refresh=1`（会请求上游 `/v1/models`）。
- **真实测一次**：`POST /api/model/test {"provider":"ID","model":"M"}`；带 `"effort":"high"` 还会记录该档位是否被接受。
- **删除**：`POST /api/providers/delete {"id":"ID"}`。内置 CLI 外壳、被其他 CLI 来源引用（`api_source_id`）的、正在运行任务的不能删。会删掉条目和密钥，不含密钥的设置记入 `<数据目录>\removed_providers.json`；用过它的对话保留，需要换来源才能继续。
- **默认模型**：`POST /api/default-model {"provider","model"}`；两个都传空串恢复自动。

### CLI 来源（Claude Code / Codex / agy / Kimi Code / DSH）

1. CLI 自己装好、在它自己的终端里登录。内置外壳来源 `claude_cli`、`codex_cli`、`agy_cli`、`kimi_cli` 只在检测到可执行文件时出现。
2. 读设置：`GET /api/cli/options?provider=ID` → `schema`、`values`、`defaults`。
3. 改设置：**先读再改，发送完整的 `values`**——`POST /api/cli/options {"provider":"ID","values":{…完整…}}`；漏掉的键会被重置成默认值。下一轮任务生效，同一类 CLI 的所有来源共用一份设置。
4. 推荐基础档：`POST /api/cli/profile {"provider":"ID","apply":true}`（只开续接和 `effort=high`，不放宽权限）。
5. 让 CLI 经已登记的 API 来源调用模型：新建来源，`protocol` 选 `cli_claude`/`cli_codex`/`cli_dsh`/`cli_kimi`，`api_source_id` 指向那个 API 来源；密钥沿用原来源。协议必须匹配：Codex 只接 Responses，Claude Code 只接 Anthropic，DSH、Kimi 三种都接。
6. 危险项清单见 `references/sources-and-cli.md`，都要用户明确同意。

### 推理强度

- 可选档位：`GET /api/effort?provider=&model=`（`mode`：`level` 档位 / `variant` 切换同系列模型 / `none` 不可调；`options[].status`：verified、declared、unverified、doubtful）。
- 对话默认档：`POST /api/chat/update {"id":…, "effort":"high"}`（`""` 表示跟随来源默认）；发消息时可临时指定：`mw send --effort max …`。
- 想把某档位标成已实测：`POST /api/model/test {"provider","model","effort"}`。

### 项目、对话、辅助工作

- 新建项目：`mw project-add 名称 "<项目目录的绝对路径>"`（路径须已存在，不能是盘根或用户主目录）。
- 新建对话：`mw new -p 项目 --provider ID -m 模型 -t 标题`。
- **你自己发起的测试、对比、探测对话一律建在辅助工作里**：`mw new -p 项目 --aux 来源对比 …`，或 `POST /api/chats` 带 `"auxiliary":"名称"`（同名复用，目录 `<项目>\work\aux\<名称>`）。辅助工作的对话不进“最近”列表。建错的：`POST /api/chat/update {"id","project_id":"<辅助项目id>"}`（只能在主项目和它的辅助工作之间移动，带附件的不能移）。
- 改标题、换模型、归档：`POST /api/chat/update {"id", "title"|"provider"+"model"|"archived"}`（运行中不能换模型或归档）。

### 发任务、看进度、回答提问

```powershell
mw send -p 项目 --provider ID -m 模型 "要做的事"        # 新对话；-c CHAT 发到已有对话，-C 发到最近对话
mw send -c CHAT -d "…"                                    # 只启动，输出 run ID
mw watch RUN --timeout 600                                # 等结果；退出码 3 = 模型在提问
mw input RUN "回答或补充"                                 # 支持“立即发送”的 CLI 加 --send-now
mw cancel RUN
mw show CHAT -n 5 --tools
```

一个对话同时只跑一个任务，全局最多 3 个。

### 记忆

- 设置：`POST /api/memory/settings`（`auto_enabled`、`semantic_enabled`、`idle_seconds` 30–3600、`daily_calls` 1–100）。后台整理会花该对话来源的额度。
- 常驻重点（三段 global/project/model）：`GET /api/memories?project_id&provider&model`；写入 `POST /api/memory {"project_id","provider","model","scope","text"}`。
- 长期条目：`GET /api/long-memory?…&status=all`；新增 `POST /api/long-memory/note`；状态 `POST /api/long-memory/transition {"id","action":"accept|retract|mark_stale|restore","expected_revision"}`。
- 本机语义检索：`python src/memory/setup_semantic_memory.py`（不装也能用，退回关键词）。

### 工具包、MCP 扩展、联网服务

- 工具包开关：`POST /api/plugins {"id":"web","enabled":false}`；关闭立即生效，开启下一轮生效。
- MCP 扩展：`POST /api/extensions {"action":"install","id":"playwright"}` → 用返回的 job 查 `GET /api/extensions/job?id=`；`{"action":"enable","id","enabled"}`。需要 `local_settings.json` 的 `node_dir`。
- 联网服务（DeepSeek 搜索/抓取）：`POST /api/tool-services {"id":"deepseek","enabled":true,"expected_revision":<GET 得到的 revision>}`；它的密钥字段 `api_key` 同样只用安全写法。
- 调用工作台工具：`mw tool search 关键词` → `mw tool describe 名称` → `mw tool call 名称 --input args.json`。

### 额度

- 读缓存：`GET /api/quota`。刷新：`POST /api/quota {"action":"refresh","ids":[…]}`（≤64 个；不带 ids 会查**所有**来源，包括收起的）。收起卡片：`{"action":"collapse","key":"host|域名","collapsed":true}`。
- `status=unsupported` 表示该来源没有可查余额的接口，不是故障。

### 工作树（工作地图）与工作项

- 读：`GET /api/work-graph`；节点 `GET /api/work-node?id=`。
- 改：`POST /api/work-node`（`path` 如 `"工作台/界面/工作地图"`，最多 6 层）、`/update`、`/move`、`/merge`、`/accept`、`/reopen`、`/plan`；都要带最新的 `revision`。
- 固定位置（拖动结果）：`POST /api/work-node/pin {"id","dx","dy"}` / `{"id","clear":true}`；全部恢复 `POST /api/work-graph/unpin {}`。
- 单独打开工作地图：页面地址 `#view=map`（界面上工作地图顶栏的“在新标签页单独打开”）。
- CLI 任务收尾用会话桥 `cli_session.py organize/closeout`（宿主提供时），不要直接写这些表。

### 界面

`POST /api/ui-layout`（`sidebar_width` 200–520、`dock_width` 320–1200、`sidebar_collapsed`、`sidebar_view`），`POST /api/theme`（`mode` mono/system/custom 必填，整体替换）。

### 本机设置、规则、技能目录

- `<程序目录>\local_settings.json` 没有接口：备份 → 读取（可能带 BOM，用 `utf-8-sig`）→ 只改需要的键 → 写回（保留 BOM）→ 请用户重开工作台。键表见 `references/settings-reference.md`。
- 规则：`<程序目录>\rules\*.md`（单个 ≤32 KB，合计 ≤48 KB，非聊天模式每轮注入）。
- 技能根目录：内置 `<程序目录>\skills`、项目 `.workbench\skills` 与 `.agents\skills`、登记文件 `<数据目录>\skill_roots.json`（`{"version":1,"roots":[{"id","path"}]}`，最多 8 个）。每个技能一层：`<根>\<名字>\SKILL.md`。

### 风子工作台

`workbench.json` 是宿主说明文件（`id`=`model`）。登记：把工作台上一级目录加入风子的扫描目录，或在风子里导入它；同 id 旧条目要明确替换。风子会运行 `Launch.pyw --serve --runtime-file <风子数据目录>\runtime.json`，标签页地址形如 `http://127.0.0.1:<端口>/t/<令牌>/`。

### 手机遥控

见 `references/mobile-remote.md`：网关 `mobile_remote\gateway.py` 与隧道 `supervisor.py`、`Start/Stop-MWRemote.ps1`、`remote_paths.py`、APK 构建、网页发布。**任何对外部署都要先得到用户同意。**

### 发布打包（只在开发目录里有 `release\`）

```powershell
python -B release\make_release.py            # 加 --skip-build 不重新编译桌面程序
```

- 产物在 `dist\ModelWorkbench-<版本>\`、同名 `.zip` 和 `.receipt.json`（回执不随包发布）。不会上传任何东西。
- 每个顶层文件都要在 `ROOT_FILES`/`ROOT_DIRS`/`ROOT_EXCLUDED` 里归类，否则构建停止。
- 隐私扫描失败时不出 zip，回执 `scan_findings` 只写“文件: 规则”。个人标记在 `release\private_markers.txt`；手机遥控里的个人域名、应用 ID、服务器别名按 `release\mobile_rewrites.json` 换成占位符，发布包里由 `mobile_remote\configure_remote.py` 换回使用者自己的值。这两个文件不随包发布。
- `vendor\ai_platform` 按清单逐字节校验，别用会改换行符的工具处理。

### 测试

```powershell
python -m unittest discover -s tests -p "test_*.py"
node tests\<名字>.cjs              # 浏览器用例，需要 Playwright 和 Edge
```

只用临时数据目录。从 CLI 会话里跑测试前先清掉 `MW_SESSION_BRIDGE_TOKEN`、`MW_SESSION_BRIDGE_URL`、`MW_TOOL_CONTEXT`。不要同时跑 Python 全套和浏览器全套。

## 六、生效时机与重启

| 改了什么 | 何时生效 |
|---|---|
| 来源、默认模型、CLI 设置、工具包开关、记忆设置、规则、技能 | 下一轮任务（工具包关闭立即生效） |
| `static\` 前端文件 | 重新载入页面或重开窗口 |
| `worker.py`、`transport.py`、`native_tools.py`、`providers.py` 等任务侧模块 | 下一轮任务 |
| `server.py` 及只由后台加载的模块（`ui_layout`、`default_model`、`work_graph` 的接口层等）、`local_settings.json` | 关窗再开（启动器会替换代码已过期的后台；`/api/ping` 的 `stale` 为 true 表示需要） |
| 手机网关 `mobile_remote\gateway.py` | `Stop-MWRemote.ps1` 后 `Start-MWRemote.ps1` |

- 重启会让内存里的运行事件丢失、令牌更换；有任务在跑时不要重启。
- 后台把语法错误的任务侧模块自动换回上次能用的版本（坏的存到 `<数据目录>\backups\worker-broken\`），改代码后看一眼那里。

## 七、常见问题

- **首次刚下载，终端里没有 `mw` 命令**：用 `python "<程序目录>\mw.py" …` 代替 `mw …`；先跑 `python "<程序目录>\start.py" --check --json` 看缺什么。确认用户同意后可运行 `python "<程序目录>\start.py" --install-cli` 写入当前用户 `PATH`（新终端生效）。
- **窗口打不开、缺少桌面组件或白屏**：确认 WebView2 Runtime、Python 3.11+ x64（推荐 3.14）；如果 `desktop\bin` 缺失（源码仓库），先运行 `python "<程序目录>\start.py" --setup --skip-deps` 编译桌面程序；只配置后台时可用 `python "<程序目录>\start.py" --serve --json`；确认数据目录可写。
- **提示缺少 Office 或内置终端依赖**：源码仓库不含二进制轮子，运行 `python "<程序目录>\start.py" --install-deps`（隔离装进 `vendor\office` 和 `vendor\terminal`）。
- **“公共能力库缺失或版本不兼容”**：发布包里的 `vendor\ai_platform` 被改动，重新解压。
- **来源 401/403**：核对协议、地址前缀、精确模型 ID，再请用户重新写入密钥；不要换来源绕过。
- **CLI 找不到或没有模型**：先在它自己的终端确认已安装、已登录，再 `GET /api/cli/options` 看可执行文件状态，`/api/models?provider=…&refresh=1`。
- **改了 CLI 设置后别的选项“丢了”**：保存时没发送完整 `values`，从 `defaults` 和原值补全后重新保存。
- **额度全是旧缓存**：显式 `POST /api/quota {"action":"refresh"}`；`unsupported` 不是故障。
- **记忆没被用上**：`GET /api/long-memory?status=all` 看是否“暂缓生效”或“已撤回”；来源对话被归档或原文改动，由它提炼的条目会退出召回。
- **风子里打不开**：确认风子在 `127.0.0.1:17800` 运行、登记的是这份 `workbench.json`、风子数据目录下的 `runtime.json` 在启动后出现。
- **手机连不上**：见 `references/mobile-remote.md` 的排错表。
