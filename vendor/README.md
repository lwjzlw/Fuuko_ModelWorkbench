# 本目录依赖

依赖仅安装到此项目目录，未修改全局 Python 环境：`pypdf==6.20.1`（PDF）、`openpyxl==3.1.5`（XLSX）、`et_xmlfile==2.0.0`（openpyxl 依赖）、`defusedxml==0.7.1`（XML 安全解析）。安装元数据、许可证和 RECORD 保留。

复现：`python -m pip install --no-deps --target vendor pypdf==6.20.1 openpyxl==3.1.5 et_xmlfile==2.0.0 defusedxml==0.7.1`

Office 编辑（`vendor\office`，2026-11-05）：`python-docx==1.2.0`（MIT）、`python-pptx==1.0.2`（MIT）、`lxml==6.1.3`（BSD）、`pillow==13.0.0`（MIT-CMU，pptx 插图需要）、`typing_extensions==4.16.0`（PSF）。openpyxl 沿用上面的 3.1.5。只由 `office_ops.py` 子进程加载，不进入工作台主进程。复现：`python -m pip install --no-deps --only-binary=:all: --target vendor\office python-docx==1.2.0 python-pptx==1.0.2 lxml==6.1.3 typing_extensions==4.16.0 pillow==13.0.0`

上传附件解析限制为 25 秒、512 MiB 进程内存、PDF 最多 200 页，结果为前 20000 字符并提示截断。工作插件另外支持指定 PDF 页段、DOCX/文本偏移和表格行列分页；单文件 20 MiB、25 秒/512 MiB、单次 JSON 40000 字符。均不包含 OCR、页面图像、版式或批注，不执行宏或重算公式。参见 [PDF 文字提取说明](https://pypdf.readthedocs.io/en/stable/user/extract-text.html)及 [openpyxl 只读模式](https://openpyxl.readthedocs.io/en/stable/optimized.html)。

内置终端使用 pywinpty 3.1.2 的 CPython 3.14 x64 Windows wheel，安装在 `vendor/terminal`，由独立子进程按需加载。终端页面使用 npm 发行的 `@xterm/xterm@6.0.0`、`@xterm/addon-fit@0.11.0`，文件与 MIT 许可放在 `static/vendor/xterm`，两个发行包均已校验 npm 发布的 SHA-512 integrity。[pywinpty](https://github.com/andfoy/pywinpty) · [xterm.js](https://xtermjs.org/docs/guides/using-addons/)
