# 独立桌面窗口程序

`desktop/` 目录下包含 Model Workbench 的 Windows 原生桌面外壳、启动器与文件选择器源码（C# + WinForms + WebView2），编出的可执行文件位于 `desktop/bin/`：

- **`ModelWorkbench.exe`**（由 `Build-Launcher.ps1` 编译）：双击启动入口，负责无窗口拉起后台并通过 `Launch.pyw` 打开桌面窗口。
- **`ModelWorkbench.Desktop-0.6.exe`**（由 `Build.ps1` 编译）：1320 × 880 的 WebView2 原生桌面窗口，直接承载工作台前端界面。
- **`ModelWorkbench.Picker.exe`**（由 `Build-Picker.ps1` 编译）：原生 WinForms 文件/文件夹选择器，由服务端调用并在 stdout 输出选中的 UTF-8 路径（选择文件夹时禁用「新建文件夹」，不意外建目录）。

```text
ModelWorkbench.Desktop-0.6.exe --url http://127.0.0.1:<端口>/#token=<本机临时会话令牌>
```

此程序只承担桌面显示与原生窗口交互，所有模型 API、项目、工具与记忆逻辑仍由本地 Python 后台提供。

在输入框旁点盾牌可临时开启防误发。此时按 Enter 换行，按 Ctrl + Enter 主动发送，点发送按钮时需要确认。草稿会分别保存各会话的模型和来源配置。原来源不可用时，请先重新选择。

模型提出多选题时，可以先查看题目对应的图片或文件，再勾选并提交。项目费用和预算见[项目组说明](../docs/PROJECT_TEAM.md)。

## 隐私与安全边界

- **独立运行环境**：桌面窗口使用系统自带的 Evergreen WebView2 Runtime（Stable 通道），专属缓存与状态存放在工作台数据目录的 `WebView2` 子目录下（默认 `%LOCALAPPDATA%\ModelWorkbench\WebView2`），不启动外部 Edge 浏览器，不读取或同步任何浏览器个人资料。
- **关闭同步与自动填充**：显式禁用 Windows 主账户 SSO、密码保存与表单自动填充，不修改系统的浏览器或账户设置。
- **导航隔离**：初始地址和窗口内导航严格限定为无用户名/密码的 `http://127.0.0.1:<当前端口>`；同源 `window.open`（「在新窗口打开」）在同一进程内以副窗口打开，外部 HTTP/HTTPS 链接交给系统默认浏览器；拒绝 `file:`、`javascript:` 等协议，默认拒绝下载与敏感网页权限请求。窗口标题与错误输出不泄露初始会话 fragment。

## 自行编译

在工作台根目录运行 `python start.py` 时，若尚未编译桌面程序，会自动调用构建脚本；你也可以在关闭桌面窗口后手工编译：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File desktop/Build.ps1
powershell.exe -NoProfile -ExecutionPolicy Bypass -File desktop/Build-Launcher.ps1
powershell.exe -NoProfile -ExecutionPolicy Bypass -File desktop/Build-Picker.ps1
```

构建要求 Windows x64 与系统自带的 .NET Framework 4.8 C# 编译器（`csc.exe`）。首次运行 `Build.ps1` 会从 Microsoft 官方 NuGet 下载固定版本的 **Microsoft.Web.WebView2 SDK（1.0.3650.58）** 并校验 SHA-256，提取出所需 DLL 后缓存到 `desktop/vendor/`；SDK 许可见 [`licenses/Microsoft.Web.WebView2-LICENSE.txt`](licenses/Microsoft.Web.WebView2-LICENSE.txt)。

## 无窗口自检

安装并编译完成后，可运行以下命令检查系统 WebView2 Runtime 与桌面宿主是否可正常初始化并干净退出（不显示可见窗口、不连接后台或模型）：

```powershell
desktop\bin\ModelWorkbench.Desktop-0.6.exe --self-test
```
