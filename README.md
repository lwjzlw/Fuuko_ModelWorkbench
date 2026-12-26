# 模型工作台（Model Workbench）

by 风子 (Fuuko)

模型工作台（MW）是 Windows 上的多模型 AI 助手。你可以在一个窗口里切换 Codex、Claude Code、Kimi 或通过 API 接入的模型，让它们在你选定的文件夹里完成任务。

## 能做什么

- **统一接入**　在一个窗口里使用多家 API 和本机已登录的 CLI。
- **提问与草稿**　直接勾选模型提供的多个选项，预览关联图片和文件。草稿会保留来源、模型及推理设置。长文可临时打开防误发。
- **工作树**　在「工作地图」里按事项串起多次对话，查看进度、成果和下一步。
- **长期记忆**　记住你的偏好和项目经验，在新对话里按需调取。
- **对话接续**　保留原对话，换个模型也能接着之前的要求做下去。
- **跨模型协作**　让不同模型分头执行、互相复核，省去来回复制和转述。
- **项目托管**　负责人拆分任务、分配成员，工作台记录进度、用量和交付结果。
- **费用与预算**　按来源和计费单位核对余额、预留、估算和账单，分开查看充值实付与项目消耗。见[项目组说明](docs/PROJECT_TEAM.md)。

## 怎么用

1. [下载 Windows 版 ZIP](https://github.com/lwjzlw/Fuuko_ModelWorkbench/releases/download/v0.7.11/ModelWorkbench-0.7.11.zip)，解压后双击 `desktop\bin\ModelWorkbench.exe`。升级时先退出旧版，解压到新目录。
2. 新建项目，选一个文件夹和模型。点模型旁的「直接对话」，可切换到「总监建议」或「项目托管」。
3. 说出你想要的结果，过程中可以随时补充要求。

**首次配置**　请先准备 Python（推荐 3.14 x64）和可用的模型。也可以让本机 AI 助手打开解压目录，把下面这句话发给它。

> 请按 `skills/workbench-setup/SKILL.md` 检查环境，帮我启动工作台，接入可用的模型并验证能正常对话。

对话记录、记忆和配置保存在本机。使用在线模型时，请求会发给你选择的服务。

用[命令行工具](docs/MW_CLI.md)查询项目费用、等待多项任务中的第一条结果，也可以在终端里继续已有对话。

## 在手机上使用

[Android 应用](https://github.com/lwjzlw/Fuuko_ModelWorkbench_Mobile)有自己的源码、版本和[下载页](https://github.com/lwjzlw/Fuuko_ModelWorkbench_Mobile/releases/latest)。桌面与手机可以分别升级，无需配套安装。希望从手机操作电脑时，再按[自建 Workstation 说明](mobile_remote/README.md)配置网关和网页。

[配置技能](skills/workbench-setup/SKILL.md) · [MIT 许可](LICENSE) · [第三方组件](NOTICE.md)

## 支持项目

如果这个项目帮到了你，欢迎[给风子投喂 🍙](https://afdian.com/a/fuuko)。
