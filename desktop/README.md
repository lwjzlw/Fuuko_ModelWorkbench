# 独立桌面宿主

正式入口：`bin/ModelWorkbench.Desktop-0.6.exe`（0.5 及无版本旧名仍被启动器/选择器识别），由上级 `Launch.pyw` 调用：

```text
ModelWorkbench.Desktop.exe --url http://127.0.0.1:端口/#token=本机临时会话令牌
```

WinForms + WebView2 原生窗口，1320 × 880，标题固定为 **Model Workbench · 模型工作台**。不启动 Edge 浏览器，不显示浏览器账户/同步界面，不复制任何浏览器 profile。专属运行数据在数据目录下的 `WebView2` 子目录：由 `Launch.pyw` 通过 `MODEL_WORKBENCH_DATA_DIR` 传入（来自 `local_settings.json` 的 `data_dir`），未设置时为 `%LOCALAPPDATA%\ModelWorkbench\WebView2`。环境显式关闭 Windows 主账户 SSO，并关闭密码自动保存和表单自动填充；宿主不更改系统账户、浏览器或同步设置。

初始地址仅允许无用户名/密码的 `http://127.0.0.1:<有效端口>`；窗口内导航限同一端口。外部 HTTP/HTTPS 地址交给系统默认浏览器。拒绝 file、javascript 和自定义协议；同源 `window.open`（界面「在新窗口打开」）在同一进程内另开一个工作台窗口，副窗口标题跟随页面标题（会话名），不记忆窗口大小，所有窗口关闭后进程退出。默认拒绝下载和网页权限请求。窗口标题、错误提示和验证回执不包含初始 URL 或会话 fragment。

此程序仅提供桌面显示层；模型 API、项目、工具与记忆仍由本机工作台服务处理。

## 构建与依赖

关闭桌面宿主窗口后，执行 `powershell.exe -NoProfile -ExecutionPolicy Bypass -File desktop/Build.ps1`。脚本使用系统已有的 .NET Framework 4.x x64 C# 编译器，不安装软件。现有系统实测为 .NET Framework 4.8，WebView2 Runtime 154.0.4258.62。

SDK 固定为 **Microsoft.Web.WebView2 1.0.3650.58**，直接从 Microsoft 官方 NuGet 包地址下载并核对固定 SHA256，仅解出 net462 的 Core/WinForms 托管 DLL、x64 WebView2Loader.dll 和 LICENSE。来源及所有发布文件摘要见 `dependency-manifest.json`；许可证见 `licenses/Microsoft.Web.WebView2-LICENSE.txt`。`vendor/1.0.3650.58/` 保留对应官方包以便重建。运行时采用本机已有的 Evergreen WebView2 Runtime，仅选择 Stable 通道。

官方资料：

- [固定版本 NuGet 包](https://www.nuget.org/packages/Microsoft.Web.WebView2/1.0.3650.58)
- [创建独立 WebView2 环境及数据目录](https://learn.microsoft.com/en-us/dotnet/api/microsoft.web.webview2.core.corewebview2environment.createasync?view=webview2-dotnet-1.0.3650.58)
- [WebView2 用户数据目录](https://learn.microsoft.com/en-us/microsoft-edge/webview2/concepts/user-data-folder)

## 验证

`bin/ModelWorkbench.Desktop.exe --self-test` 不显示可见窗口，不访问工作台 API 或模型。它创建隐藏的原生 WebView2 控件，载入内存中的合成静态 HTML，核对 DOM 文本，然后释放控件并确认该浏览器进程退出。安全回执写入 `verification.json`；SDK/运行时初始化、DOM 检查及进程退出均已通过。

本轮没有开启真实工作台可见窗口；实际界面验收由启动入口集成后完成。

## 原生选择器

`bin/ModelWorkbench.Picker.exe file` 或 `folder` 提供独立 WinForms 选择窗口，由服务端捕获 UTF-8 stdout。成功时仅输出所选路径；取消时为空；退出码 1 表示失败、2 表示参数无效。优先使用同会话、程序规范路径匹配的唯一工作台主窗口作为 owner；没有唯一主窗口时显示正常的 480×240 提示窗口。弹出的选择对话框会置顶并激活一次。文件夹选择禁用“新建文件夹”，不创建用户项目目录。重建仅选择器可运行 `desktop/Build-Picker.ps1`，不会覆盖正在运行的 WebView2 宿主或 SDK DLL。
