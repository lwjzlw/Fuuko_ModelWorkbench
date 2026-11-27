# 第三方组件与许可

本发行包含以下第三方组件。各组件的许可证原文随附在所列位置；以原文为准。

## 随源码仓库附带

### Python 文档解析依赖（`vendor\`）

| 组件 | 版本 | 许可 | 许可原文 |
|---|---|---|---|
| pypdf | 6.20.1 | BSD-3-Clause | `vendor\pypdf-6.20.1.dist-info` |
| openpyxl | 3.1.5 | MIT | `vendor\openpyxl-3.1.5.dist-info` |
| et_xmlfile | 2.0.0 | MIT | `vendor\et_xmlfile-2.0.0.dist-info` |
| defusedxml | 0.7.1 | PSF-2.0 | `vendor\defusedxml-0.7.1.dist-info` |

`vendor\ai_platform` 是同一作者的 AIPlatform 公共执行内核（文件、命令、网页、文档工具），按清单和哈希原样冻结，采用 MIT 许可。

### 前端（`static\vendor\` 与 `mobile_remote\web\vendor\`）

B 站扫码使用 `qrcode==8.2`（BSD），纯 Python 组件位于 `vendor/bilibili/qrcode`，许可证原文位于 `vendor/bilibili/qrcode-8.2.dist-info/LICENSE`。只用于本机二维码矩阵生成；无需 Pillow，不调用第三方二维码服务。

| 组件 | 许可 | 许可原文 |
|---|---|---|
| KaTeX（含字体） | MIT | `static\vendor\katex\LICENSE` |
| @xterm/xterm 6.0.0、@xterm/addon-fit 0.11.0 | MIT | `static\vendor\xterm\LICENSE-*` |

### 改编代码与样本

- `src\agent\repeat_call_reminder.py`、`src\agent\todo_list.py` 改编自 DeepSeek DSH（MIT），出处与许可见 `docs\third_party\dsh-guidance`。
- `skills\dsh-office-*` 与 `docs\third_party\dsh-office` 来自 DeepSeek DSH（MIT）。
- `skills\frontend-design` 来自 anthropics/skills（Apache-2.0，未修改），许可和来源见该目录的 `LICENSE.txt`、`SOURCE.md`。
- `dsh_bridge\fixtures` 是固定版本的兼容性样本，其中的上游代码和社区插件样本各自保留许可原文（MIT）。

## 按需构建或安装的可选组件（不随源码仓库附带；离线发行压缩包可能已预先包含）

- **桌面窗口程序（`desktop\bin\`）**：首次运行 `python start.py` 或 `desktop\Build.ps1` 时，从 Microsoft 官方 NuGet 下载固定版本的 **Microsoft.Web.WebView2 SDK** 并核对 SHA-256；SDK 与随附的许可原文见 `desktop\licenses\Microsoft.Web.WebView2-LICENSE.txt`（Microsoft BSD 式许可），运行时使用系统已安装的 WebView2 Runtime。
- **Office 编辑依赖（`vendor\office\`）**：通过 `python start.py --install-deps`（或 `vendor\README.md` 中的命令）隔离安装 `python-docx==1.2.0`（MIT）、`python-pptx==1.0.2`（MIT）、`typing_extensions==4.16.0`（PSF-2.0）、`Pillow==13.0.0`（MIT-CMU）和 `lxml==6.1.3`（BSD-3-Clause）。其中二进制发行包内含组件的致谢与再分发说明如下：
  - Pillow 内含的 FreeType 采用 FTL/GPLv2 双许可，按 FTL 致谢：*Portions of this software are copyright © The FreeType Project (www.freetype.org). All rights reserved.*
  - Pillow 内含的 libjpeg：*This software is based in part on the work of the Independent JPEG Group.*
  - lxml 静态链接的 libiconv 采用 LGPL-2.1。你可以用自行编译的 lxml 替换 `vendor\office` 中的版本；复现命令见 `vendor\README.md`。
- **内置终端依赖（`vendor\terminal\`）**：通过 `python start.py --install-deps` 安装 `pywinpty==3.1.2`（MIT；内含 winpty、OpenConsole/ConPTY（Microsoft，MIT）及若干 MIT/Apache-2.0 Rust crate）。
- **语义检索依赖（`vendor\semantic\`）**：运行 `python src/memory/setup_semantic_memory.py` 安装 `onnxruntime`、`tokenizers`、`numpy` 并下载 `paraphrase-multilingual-MiniLM-L12-v2`（Apache-2.0）。
- **其他外部工具**：各家 CLI、REAPER、TwelveTake、music21 均需自行安装，并遵守其各自许可。
- **网页视频运行时**：`scripts/setup_web_video.py` 可在工具服务目录隔离安装固定 `hyperframes@0.9.102`（HyperFrames 代码为 Apache-2.0），运行时及其 npm 依赖不随工作台源码打包。所带 GSAP 使用自己的 [标准许可](https://gsap.com/standard-license)，字体及其他依赖也各有条款；不能以 HyperFrames 的许可替代。工作台的 `web-video-creation` 为原创适配技能，复用已收录的 Anthropic `frontend-design`。
