# 模型工作台（Model Workbench）

by 风子 (Fuuko)

在 Windows 本机运行的多模型 AI 工作台。把多家模型 API 和你电脑里已经装好的 AI 命令行工具（Claude Code、Codex、Antigravity / agy、Kimi Code、Qoder、DSH）收进同一个本地窗口里，直接在你指定的项目目录中读代码、改文件、跑命令、处理文档。

对话记录、记忆、工作地图和加密后的密钥保存在你自己的电脑上，后台默认只监听本机 `127.0.0.1`。对话请求会发给你选用的模型来源，联网工具也会访问对应服务。

## 能做什么

- **统一调度多个来源**：接任意 Anthropic / OpenAI Chat Completions / Responses 接口，也直接接入本机已登录的各家 CLI，或让 CLI 复用工作台里登记的 API 来源。
- **项目组协作**　从「模型选择 → 项目组」选用自动配置、预设或历史组合。负责人按需分工、核对成果并交付。可以让思考强度随任务调整，也可以按岗位指定模型。修改组合后点「仅用于本聊天」，即可在当前对话试用。
- **项目工具**　为不同项目选择工作目录。使用内置文件、PowerShell、Git、网页抓取、文档表格、MCP 扩展等工具。
- **长期记忆与工作地图**：跨会话记住常驻重点和可检索经验，用按工作内容生长的工作地图把对话、结果和下一步串起来。
- **阅读 B 站视频**：搜索视频和 UP 主，读取分 P、带时间点的字幕和评论；需要时下载媒体、抽帧检查，或调用已配置的本地语音转写。支持在工作台内扫码登录。
- **用网页制作视频**：用 HTML/CSS/JavaScript 编排画面，结合设计技能调整排版和节奏，通过可选的本机 HyperFrames 检查、截图与导出 MP4，同时保留可编辑源项目。
- **可选扩展**：支持接入[风子工作台](https://github.com/lwjzlw/Fuuko_Workbench)作为标签页，支持手机遥控、交互式命令行 `mw`、语义记忆检索和作曲/REAPER 插件。

## 开始使用

环境要求：Windows 10/11 x64、Python 3.11 以上、WebView2 Runtime 与 .NET Framework 4.8。推荐安装 **Python 3.14 x64** 并加入 PATH；发行 ZIP 中的 Office 编辑和内置终端依赖按这个 Python 版本准备。Windows 11 通常已具备桌面窗口所需的系统组件。

1. 从 [GitHub Releases](https://github.com/lwjzlw/Fuuko_ModelWorkbench/releases) 下载 **`ModelWorkbench-0.6.63.zip`** 并解压，双击 `desktop\bin\ModelWorkbench.exe` 打开。ZIP 包含桌面窗口及常用文档、终端依赖，**不包含 Python 本体**。如果直接克隆源码仓库，在根目录运行：
   ```powershell
   python start.py
   ```
   也可以直接双击 `start.cmd`。源码首次启动会自动下载构建依赖并编译桌面窗口程序；需要 Office 编辑和内置终端时，运行 `python start.py --install-deps`。使用其他 Python 版本时，也请按 [隔离依赖说明](vendor/README.md) 准备兼容依赖。
2. 打开后在界面里添加一个模型来源（填入 API 地址、模型和密钥），或直接选用电脑里已经登录的 CLI。
3. 新建一个项目并指向你要工作的目录，就可以开始对话。

升级时，先等任务结束，退出旧版并确认旧后台已停止。将新版本解压到单独的目录，更新快捷方式和 PATH 中的旧路径。若自定义了数据目录，请先备份并核对原来的 `local_settings.json`，不要整目录覆盖或混入旧插件。启动后可在新目录运行 `python mw.py status --no-start --json`，确认后台版本为 `0.6.63`。

运行数据（历史、记忆、加密密钥、窗口缓存）默认放在 `%LOCALAPPDATA%\ModelWorkbench`，密钥使用 Windows DPAPI 加密保存，不写进程序目录。

B 站搜索和字幕阅读不需要额外模型服务。抽帧和音频处理需要 FFmpeg/ffprobe；无字幕时的本地转写还需要现有 AudioWorkbench 环境与缓存的语音模型。网页视频制作需要 Node.js 22+、Chrome/Edge、FFmpeg/ffprobe，并运行 `python scripts/setup_web_video.py` 安装 HyperFrames。FFmpeg/ffprobe 应加入 PATH；这些可选运行时与语音模型不随 ZIP 附带，具体准备方法见下方说明。

## 把详细配置交给 AI

安装检查、批量添加和测通模型来源、调节推理强度、设置各家 CLI 权限、把 `mw` 注册进命令行、安装 Word/Excel/PPT 编辑与内置终端依赖、配置本机参数、接入风子工作台、搭建手机遥控等细节，都可以交给 AI 按操作手册协助完成。

仓库自带写给 AI 看的操作手册：[`skills/workbench-setup/SKILL.md`](skills/workbench-setup/SKILL.md)

- **已经打开了工作台**：直接在对话里对模型说「按 `workbench-setup` 技能帮我配置……」。
- **刚下载下来，手头有 Claude Code / Codex / Kimi / agy 等 AI 助手**：在工作台目录里让它读 `skills/workbench-setup/SKILL.md` 并帮你启动与配置。即使你还没编译桌面程序、还没配置 `mw` 命令，AI 也会按技能里的首次启动步骤用 `start.py` 和 `mw.py` 完成准备。

AI 助手会先只读检查现状，不把密钥写进命令行或配置文件，在放宽权限或部署外部服务前也会先征求你的同意。

## 更多说明

- [接入与使用外部 CLI（Claude Code / Codex / agy / Kimi / Qoder / DSH）](docs/CLI_GUIDE.md)
- [`mw` 命令行与交互式对话](docs/MW_CLI.md)
- [工作地图、工作项与会话整理](docs/ORGANIZATION.md)
- [B 站搜索、视频阅读与扫码登录](docs/BILIBILI.md)
- [网页视频制作与 HyperFrames 配置](docs/WEB_VIDEO.md)
- [作曲与 REAPER 实时编辑（可选）](docs/COMPOSITION.md)
- [DSH 插件兼容说明（实验性）](docs/DSH_COMPATIBILITY.md)
- [手机遥控自建部署（可选）](mobile_remote/README.md)
- [桌面窗口程序](desktop/README.md) · [隔离依赖说明](vendor/README.md)

## 许可

代码用 [MIT](LICENSE) 协议开源，第三方组件与许可说明见 [NOTICE.md](NOTICE.md)。

## 支持项目

如果这个项目帮到了你，欢迎[给风子投喂 🍙](https://afdian.com/a/fuuko)。
