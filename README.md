# 模型工作台（Model Workbench）

by 风子 (Fuuko)

模型工作台（MW）是 Windows 上的多模型 AI 助手。你可以在一个窗口里切换 Codex、Claude Code、Kimi 或通过 API 接入的模型，让它们在你选定的文件夹里完成任务。

## 能做什么

- **跨模型组队**　把本机已登录的 AI 工具和 API 模型放进同一个项目组，分工协作、交叉复核。
- **许愿式交付**　你说想要的结果，AI 负责人拆分任务、同步后续要求，还能逐项验收。
- **跟踪改动**　成果更新后，MW 会自动标出哪些关联任务需要重新审核。
- **跨对话接续**　工作地图按事项串起对话、进度和成果，换个模型也能接着做。

## 怎么用

1. [下载 Windows 版 ZIP](https://github.com/lwjzlw/Fuuko_ModelWorkbench/releases/download/v0.6.63/ModelWorkbench-0.6.63.zip)，解压后双击 `desktop\bin\ModelWorkbench.exe`。升级时先退出旧版，解压到新目录。
2. 新建项目，选一个文件夹，再选模型或「项目组」。
3. 说出你想要的结果，过程中可以随时补充要求。

**首次配置**　请先准备 Python（推荐 3.14 x64）和可用的模型。也可以让本机 AI 助手打开解压目录，把下面这句话发给它。

> 请按 `skills/workbench-setup/SKILL.md` 检查环境，帮我启动工作台，接入可用的模型并验证能正常对话。

对话记录、记忆和配置保存在本机。使用在线模型时，请求会发给你选择的服务。

[配置技能](skills/workbench-setup/SKILL.md) · [手机遥控](mobile_remote/README.md) · [MIT 许可](LICENSE) · [第三方组件](NOTICE.md)

## 支持项目

如果这个项目帮到了你，欢迎[给风子投喂 🍙](https://afdian.com/a/fuuko)。
