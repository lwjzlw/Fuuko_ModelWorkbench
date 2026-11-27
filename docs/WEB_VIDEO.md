# 用网页制作视频

工作台可以用 HTML/CSS/JavaScript 编排动画，通过本机 HyperFrames 导出 MP4，并保留文字、样式、时间轴与素材，方便继续修改。

在完全访问模式的聊天中可以说：“用网页做一段 15 秒中文产品介绍，横屏，先看效果再导出。”内置 `web-video-creation` 技能会结合 Anthropic 的 `frontend-design`，根据题材安排字体、构图、视觉层级和节奏，再通过截图检查与成片复核完善效果。

## 准备运行环境

网页视频工具适用于 Windows，需要：

- **Node.js 22 或以上**，并能在命令行使用 `node` 和 `npm`。
- 已安装的 **Chrome 或 Edge**。
- **FFmpeg 与 ffprobe**，安装后加入 PATH。
- 工作台使用的 Python，用于运行安装脚本。

在工作台根目录检查环境并安装隔离的 HyperFrames 运行时：

```powershell
python scripts/setup_web_video.py --check
python scripts/setup_web_video.py
```

安装器使用固定 npm 包 `hyperframes@0.9.102`，依赖保存在工具服务目录的 `runtimes/hyperframes-0.9.102`，不会安装到全局 npm。安装需要联网获取 npm 包，不下载浏览器、不启动 Studio，也不修改系统 Node。

**HyperFrames 运行时、Node.js、浏览器和 FFmpeg 不随工作台源码或发行 ZIP 附带。** 如需指定安装位置，可用 `--runtime-dir` 选择新目录，并在本机设置中将 `hyperframes_runtime_dir` 指向它。已有但版本不匹配的目录不会被直接覆盖。

## 制作与检查

先明确视频用途、画幅、时长和文字内容，再创建包含 `index.html` 的本地 HyperFrames 项目。技能使用可按时间定位的动画时间轴，避免仅靠等待网页播放来猜测截图位置。

制作流程是：检查项目 → 查看关键时间点截图 → 导出草稿 → 检查成片 → 导出交付文件。查看截图时应关注文字是否清晰、边缘是否裁切、转场是否突兀；成片还要核对时长、尺寸、帧率与关键画面。有声音时需要试听，交付时注明有无音轨。

工具会运行项目中的网页代码，请使用自己编写或已检查的工程。远程图片、字体等素材可能触发联网；使用项目内的素材和字体，更便于重复导出和移交。

## 四个工具

| 工具 | 作用 |
|---|---|
| `hyperframes_status` | 检查 HyperFrames、Node、浏览器和 FFmpeg 是否就绪 |
| `hyperframes_check` | 检查项目结构、布局与动画诊断 |
| `hyperframes_snapshot` | 按时间点输出 PNG，供实际查看 |
| `hyperframes_render` | 导出 MP4，并核对视频流、时长和帧率 |

原生模型和独立 `mw tool` CLI 共用这些工具。`project` 指向包含 `index.html` 的工程目录；导出路径应使用新文件名，工具拒绝覆盖已有成片。尚未注册 `mw` 时，可在工作台根目录用 `python mw.py` 代替。

```powershell
mw tool search 网页视频
mw tool describe hyperframes_render
'{"project":"videos/demo","timestamps":[0,2,5]}' | mw tool call hyperframes_snapshot --input - --json
'{"project":"videos/demo","save_to":"work/demo-draft.mp4","quality":"draft","fps":30}' | mw tool call hyperframes_render --input - --json
```

截图一次可取 1–16 个时间点。导出质量默认 `draft`，另有 `looks` 与 `delivery`；帧率支持 1–60。项目时长默认最多 60 秒，可通过 `max_duration` 提高到 120 秒；这是允许处理的项目时长上限，不会自动截短作品。单次导出最多运行 10 分钟，输出最多 512 MiB；较长作品适合分段制作。

`hyperframes_status` 通过表示依赖就绪，不等于项目已成功导出。具体时间轴结构和完整用法见 [网页视频制作技能](../skills/web-video-creation/SKILL.md)。现有 Remotion/React 项目可继续使用其原有引擎，这四个工具只处理 HyperFrames 项目。

## 来源与许可

- [HyperFrames](https://github.com/heygen-com/hyperframes) 提供 HTML 到视频的本地渲染引擎，代码采用 Apache-2.0。
- [Anthropic frontend-design](https://github.com/anthropics/skills/tree/main/skills/frontend-design) 提供设计指导，采用 Apache-2.0；工作台保留其许可与来源信息。
- 工作台的 `web-video-creation` 是结合本机工具编写的适配技能，包含设计、时间轴、截图与成片检查流程。

HyperFrames 所带 GSAP 使用单独的 [标准许可](https://gsap.com/standard-license)。复制其 JavaScript 到项目时应保留版权头和许可链接；字体、图片、音频及其他依赖也应按各自条款使用。完整组件说明见 [NOTICE.md](../NOTICE.md)。
