# 模型工作台（Model Workbench）

by 风子 (Fuuko)

在 Windows 本机运行的多模型 AI 工作台。把多家模型 API 和你电脑里已经装好的 AI 命令行工具（Claude Code、Codex、Antigravity / agy、Kimi Code、DSH）收进同一个本地窗口里，直接在你指定的项目目录中读代码、改文件、跑命令、处理文档。

所有对话记录、记忆、工作地图和加密后的密钥都留在你自己的电脑上，后台只监听本机 `127.0.0.1`。

## 能做什么

- **统一调度多个来源**：接任意 Anthropic / OpenAI Chat Completions / Responses 接口，也直接接入本机已登录的各家 CLI，或让 CLI 复用工作台里登记的 API 来源。
- **带工具在项目里干活**：按项目区分工作目录与只读/问答/完全访问模式，内置文件、PowerShell、Git、网页抓取、文档表格、MCP 扩展等工具。
- **长期记忆与工作地图**：跨会话记住常驻重点和可检索经验，用按工作内容生长的工作地图把对话、结果和下一步串起来。
- **可选扩展**：支持接入[风子工作台](https://github.com/lwjzlw/Fuuko_Workbench)作为标签页，支持手机遥控、交互式命令行 `mw`、语义记忆检索和作曲/REAPER 插件。

## 开始使用

环境要求：Windows 10/11 x64、Python 3.11 以上（推荐 3.14 x64），系统自带的 WebView2 Runtime 与 .NET Framework 4.8（Windows 11 默认自带）。

1. 从 [GitHub Releases](https://github.com/lwjzlw/Fuuko_ModelWorkbench/releases) 下载打包好的压缩包并解压，双击 `desktop\bin\ModelWorkbench.exe` 即可打开；如果直接克隆源码仓库，在根目录运行：
   ```powershell
   python start.py
   ```
   也可以直接双击 `start.cmd`。源码首次启动会自动编译桌面窗口程序，编译完成后直接打开界面。
2. 打开后在界面里添加一个模型来源（填入 API 地址、模型和密钥），或直接选用电脑里已经登录的 CLI。
3. 新建一个项目并指向你要工作的目录，就可以开始对话。

运行数据（历史、记忆、加密密钥、窗口缓存）默认放在 `%LOCALAPPDATA%\ModelWorkbench`，密钥使用 Windows DPAPI 加密保存，不写进程序目录。

## 把详细配置交给 AI

安装检查、批量添加和测通模型来源、调节推理强度、设置各家 CLI 权限、把 `mw` 注册进命令行、安装 Word/Excel/PPT 编辑与内置终端依赖、配置本机参数、接入风子工作台、搭建手机遥控等细节，都不需要自己翻长文档对照配置。

仓库自带写给 AI 看的操作手册：[`skills/workbench-setup/SKILL.md`](skills/workbench-setup/SKILL.md)

- **已经打开了工作台**：直接在对话里对模型说「按 `workbench-setup` 技能帮我配置……」。
- **刚下载下来，手头有 Claude Code / Codex / Kimi / agy 等 AI 助手**：在工作台目录里让它读 `skills/workbench-setup/SKILL.md` 并帮你启动与配置。即使你还没编译桌面程序、还没配置 `mw` 命令，AI 也会按技能里的首次启动步骤用 `start.py` 和 `mw.py` 完成准备。

AI 助手会先只读检查现状，不把密钥写进命令行或配置文件，在放宽权限或部署外部服务前也会先征求你的同意。

## 更多说明

- [接入与使用外部 CLI（Claude Code / Codex / agy / Kimi / DSH）](docs/CLI_GUIDE.md)
- [`mw` 命令行与交互式对话](docs/MW_CLI.md)
- [工作地图、工作项与会话整理](docs/ORGANIZATION.md)
- [作曲与 REAPER 实时编辑（可选）](docs/COMPOSITION.md)
- [DSH 插件兼容说明（实验性）](docs/DSH_COMPATIBILITY.md)
- [手机遥控自建部署（可选）](mobile_remote/README.md)
- [桌面窗口程序](desktop/README.md) · [隔离依赖说明](vendor/README.md)

## 许可

代码用 [MIT](LICENSE) 协议开源，第三方组件与许可说明见 [NOTICE.md](NOTICE.md)。

## 支持项目

如果这个项目帮到了你，欢迎[给风子投喂 🍙](https://afdian.com/a/fuuko)。投喂随意，项目照常开源。
