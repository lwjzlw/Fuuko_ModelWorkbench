# 隔离依赖说明（`vendor\`）

Model Workbench 将随项目分发的纯 Python 依赖和按需安装的二进制依赖都隔离在项目自身的 `vendor\` 目录下，**不会修改你电脑上的全局 Python 环境**。

## 随源码附带的文档解析依赖

`vendor\` 目录默认包含基础 PDF / Excel 读取与安全 XML 解析所需的纯 Python 依赖：

- `pypdf==6.20.1`
- `openpyxl==3.1.5`
- `et_xmlfile==2.0.0`
- `defusedxml==0.7.1`

如需单独复现这一组依赖：

```powershell
python -m pip install --no-deps --target vendor pypdf==6.20.1 openpyxl==3.1.5 et_xmlfile==2.0.0 defusedxml==0.7.1
```

## 按需安装的可选依赖

离线发布的完整压缩包已预置适用于 **Python 3.14 x64** 的以下组件；如果你从源码仓库克隆运行，或使用其他 Python 版本，可随时在项目根目录执行：

```powershell
python start.py --install-deps
```

它会把下列组件隔离安装到对应子目录：

- **Office 文档编辑依赖（`vendor\office`）**：由独立子进程按需加载，支持在任务中编辑 DOCX 与 PPTX，包含 `python-docx==1.2.0`（MIT）、`python-pptx==1.0.2`（MIT）、`lxml==6.1.3`（BSD-3-Clause）、`pillow==13.0.0`（MIT-CMU）和 `typing_extensions==4.16.0`（PSF-2.0）。复现安装命令：
  ```powershell
  python -m pip install --no-deps --only-binary=:all: --target vendor\office python-docx==1.2.0 python-pptx==1.0.2 lxml==6.1.3 typing_extensions==4.16.0 pillow==13.0.0
  ```
- **内置原生终端依赖（`vendor\terminal`）**：`pywinpty==3.1.2`（MIT，用于承载外部 CLI 的交互终端子进程）。终端前端界面使用 `@xterm/xterm@6.0.0` 与 `@xterm/addon-fit@0.11.0`，已静态包含在 `static/vendor/xterm/` 下。

## 文档解析限制

- **对话上传附件**：单次解析限时 25 秒、内存上限 512 MiB，PDF 最多读取 200 页，返回前 20,000 字符（超出时附截断提示）。
- **工作台文档与表格插件**：支持指定 PDF 页段、DOCX/文本字符偏移和表格行列分页读取；单文件上限 20 MiB、单次 25 秒 / 512 MiB、单次返回 JSON 上限 40,000 字符。
- 以上读取均不执行 OCR 识别、不渲染页面图像或视觉版式、不解析批注，也不运行宏或重算 Excel 公式。参见 [pypdf 文字提取说明](https://pypdf.readthedocs.io/en/stable/user/extract-text.html) 与 [openpyxl 只读模式说明](https://openpyxl.readthedocs.io/en/stable/optimized.html)。
