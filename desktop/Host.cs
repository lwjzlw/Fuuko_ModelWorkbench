using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Runtime.InteropServices;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

internal static class Program
{
    internal const string Title = "Model Workbench · 模型工作台";
    // Launch.pyw passes the configured data dir; standalone runs fall back to %LOCALAPPDATA%\ModelWorkbench.
    internal static readonly string DataFolder = ResolveDataFolder();
    internal const string SdkVersion = "1.0.3650.58";
    private static int OpenWindows;
    internal static readonly string WindowStatePath = Path.Combine(Path.GetDirectoryName(DataFolder), "desktop_window.json");

    [STAThread]
    private static int Main(string[] args)
    {
        bool probe = args.Length == 1 && args[0] == "--self-test";
        bool windowProbe = args.Length == 2 && args[0] == "--window-state-test" && ValidWindowTestPath(args[1]);
        if (!windowProbe) ShellIdentity.SetProcess();
        Uri url = null;
        if (!probe && !windowProbe && (args.Length != 2 || args[0] != "--url" || !ValidateLocalUrl(args[1], out url)))
        {
            // Never include argv, URLs or session fragments in dialogs/logs.
            MessageBox.Show("请使用工作台启动入口打开此程序。", Title, MessageBoxButtons.OK, MessageBoxIcon.Information);
            return 2;
        }
        foreach (string name in new string[] { "WEBVIEW2_USER_DATA_FOLDER", "WEBVIEW2_BROWSER_EXECUTABLE_FOLDER",
            "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "WEBVIEW2_RELEASE_CHANNEL_PREFERENCE", "WEBVIEW2_RELEASE_CHANNELS",
            "WEBVIEW2_PIPE_FOR_SCRIPT_DEBUGGER", "WEBVIEW2_WAIT_FOR_SCRIPT_DEBUGGER" })
            Environment.SetEnvironmentVariable(name, null, EnvironmentVariableTarget.Process);
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        if (windowProbe)
        {
            Application.Run(new WindowStateTestForm(Path.GetFullPath(args[1])));
            return 0;
        }
        if (probe)
        {
            ApplicationContext context = new ApplicationContext();
            bool started = false;
            Application.Idle += async delegate {
                if (started) return;
                started = true;
                await Probe(context);
            };
            Application.Run(context);
            return Environment.ExitCode;
        }
        // The process lives while any workbench window is open ("open chat in new window").
        ApplicationContext app = new ApplicationContext();
        WorkbenchForm.WindowOpened = delegate { OpenWindows++; };
        WorkbenchForm.WindowClosed = delegate { if (--OpenWindows <= 0) app.ExitThread(); };
        new WorkbenchForm(url, false).Show();
        Application.Run(app);
        return Environment.ExitCode;
    }

    private static bool ValidWindowTestPath(string path)
    {
        try { return Path.IsPathRooted(path) && !String.Equals(Path.GetFullPath(path), WindowStatePath, StringComparison.OrdinalIgnoreCase); }
        catch (ArgumentException) { return false; }
    }

    internal static bool ValidateLocalUrl(string text, out Uri url)
    {
        if (!Uri.TryCreate(text, UriKind.Absolute, out url)) return false;
        return url.Scheme == "http" && url.Host == "127.0.0.1" && url.Port > 0 && url.Port <= 65535 && String.IsNullOrEmpty(url.UserInfo);
    }

    private static string ResolveDataFolder()
    {
        string root = Environment.GetEnvironmentVariable("MODEL_WORKBENCH_DATA_DIR");
        if (String.IsNullOrWhiteSpace(root) || !Path.IsPathRooted(root))
            root = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "ModelWorkbench");
        return Path.Combine(Path.GetFullPath(root).TrimEnd('\\'), "WebView2");
    }

    internal static async Task<CoreWebView2Environment> CreateEnvironment()
    {
        Directory.CreateDirectory(DataFolder);
        CoreWebView2EnvironmentOptions options = new CoreWebView2EnvironmentOptions();
        options.AllowSingleSignOnUsingOSPrimaryAccount = false;
        options.ReleaseChannels = CoreWebView2ReleaseChannels.Stable;
        options.AdditionalBrowserArguments = "--disable-sync --no-first-run";
        CoreWebView2Environment environment = await CoreWebView2Environment.CreateAsync(null, DataFolder, options);
        if (!String.Equals(Path.GetFullPath(environment.UserDataFolder).TrimEnd('\\'), DataFolder, StringComparison.OrdinalIgnoreCase))
            throw new InvalidOperationException("Unexpected WebView2 data folder.");
        return environment;
    }

    internal static void SetSettings(CoreWebView2 core)
    {
        core.Settings.IsStatusBarEnabled = false;
        // Native menu stays on but is trimmed to editing items (see TrimContextMenu); no reload/inspect/save.
        core.Settings.AreDefaultContextMenusEnabled = true;
        core.ContextMenuRequested += TrimContextMenu;
        core.Settings.AreDevToolsEnabled = false;
        core.Settings.AreBrowserAcceleratorKeysEnabled = false;
        core.Settings.AreHostObjectsAllowed = false;
        core.Settings.IsPasswordAutosaveEnabled = false;
        core.Settings.IsGeneralAutofillEnabled = false;
        core.DownloadStarting += delegate(object sender, CoreWebView2DownloadStartingEventArgs e) { e.Cancel = true; e.Handled = true; };
        core.PermissionRequested += delegate(object sender, CoreWebView2PermissionRequestedEventArgs e) { e.State = CoreWebView2PermissionState.Deny; };
        core.BasicAuthenticationRequested += delegate(object sender, CoreWebView2BasicAuthenticationRequestedEventArgs e) { e.Cancel = true; };
    }

    private static readonly HashSet<string> MenuItemsKept = new HashSet<string>(StringComparer.OrdinalIgnoreCase) {
        "copy", "cut", "paste", "pasteAndMatchStyle", "selectAll", "undo", "redo",
        "copyLinkLocation", "copyImage", "emoji", "spellcheck", "spellCheck" };

    internal static void TrimContextMenu(object sender, CoreWebView2ContextMenuRequestedEventArgs args)
    {
        IList<CoreWebView2ContextMenuItem> items = args.MenuItems;
        for (int index = items.Count - 1; index >= 0; index--)
        {
            CoreWebView2ContextMenuItem item = items[index];
            if (item.Kind != CoreWebView2ContextMenuItemKind.Separator && !MenuItemsKept.Contains(item.Name)) items.RemoveAt(index);
        }
        // Drop leading, trailing and repeated separators left by the filter.
        for (int index = items.Count - 1; index >= 0; index--)
        {
            bool separator = items[index].Kind == CoreWebView2ContextMenuItemKind.Separator;
            if (separator && (index == 0 || index == items.Count - 1 || items[index - 1].Kind == CoreWebView2ContextMenuItemKind.Separator))
                items.RemoveAt(index);
        }
        if (items.Count == 0) args.Handled = true;
    }

    private static async Task Probe(ApplicationContext context)
    {
        Dictionary<string, object> receipt = new Dictionary<string, object>();
        receipt["sdk_version"] = SdkVersion;
        receipt["user_data_folder"] = DataFolder;
        receipt["single_sign_on_enabled"] = false;
        receipt["edge_browser_profile_used"] = false;
        Form hidden = null;
        WebView2 view = null;
        int browserPid = 0;
        try
        {
            hidden = new Form();
            hidden.ShowInTaskbar = false;
            hidden.FormBorderStyle = FormBorderStyle.None;
            hidden.StartPosition = FormStartPosition.Manual;
            hidden.Location = new Point(-32000, -32000);
            hidden.Size = new Size(64, 64);
            view = new WebView2();
            view.Dock = DockStyle.Fill;
            hidden.Controls.Add(view);
            IntPtr windowHandle = hidden.Handle;
            IntPtr webHandle = view.Handle;
            CoreWebView2Environment environment = await CreateEnvironment();
            await view.EnsureCoreWebView2Async(environment);
            SetSettings(view.CoreWebView2);
            browserPid = (int)view.CoreWebView2.BrowserProcessId;
            TaskCompletionSource<bool> loaded = new TaskCompletionSource<bool>();
            view.CoreWebView2.NavigationCompleted += delegate(object sender, CoreWebView2NavigationCompletedEventArgs e) { loaded.TrySetResult(e.IsSuccess); };
            view.CoreWebView2.NavigateToString("<!doctype html><meta charset=utf-8><title>Local host test</title><p id=probe>MODEL_WORKBENCH_HOST_OK</p>");
            if (await Task.WhenAny(loaded.Task, Task.Delay(15000)) != loaded.Task || !await loaded.Task)
                throw new TimeoutException("Synthetic page did not load.");
            string result = await view.CoreWebView2.ExecuteScriptAsync("document.getElementById('probe').textContent");
            if (result != "\"MODEL_WORKBENCH_HOST_OK\"") throw new InvalidOperationException("Synthetic page check failed.");
            receipt["runtime_version"] = environment.BrowserVersionString;
            receipt["native_core_initialized"] = true;
            receipt["local_synthetic_page_verified"] = true;
            receipt["visible_window_opened"] = false;
            receipt["result"] = "passed";
            Environment.ExitCode = 0;
        }
        catch (Exception error)
        {
            receipt["result"] = "failed";
            receipt["error_type"] = error.GetType().Name;
            receipt["hresult"] = error.HResult.ToString("X8");
            Environment.ExitCode = 1;
        }
        finally
        {
            if (view != null) view.Dispose();
            if (hidden != null) hidden.Dispose();
        }
        {
            bool exited = browserPid == 0;
            for (int count = 0; !exited && count < 40; count++)
            {
                try { exited = Process.GetProcessById(browserPid).HasExited; }
                catch (ArgumentException) { exited = true; }
                if (!exited) await Task.Delay(100);
            }
            receipt["browser_process_exited"] = exited;
            if (!exited) Environment.ExitCode = 1;
            string output = Path.GetFullPath(Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "..", "verification.json"));
            File.WriteAllText(output, new JavaScriptSerializer().Serialize(receipt), new System.Text.UTF8Encoding(false));
            context.ExitThread();
        }
    }
}

internal sealed class WorkbenchForm : Form
{
    private readonly Uri startUrl;
    private readonly WebView2 view;
    private readonly AttentionNotifier attention;
    private readonly bool secondary;
    private CaptionTheme caption;
    private bool ready;
    internal static Action WindowOpened;
    internal static Action WindowClosed;

    internal WorkbenchForm(Uri url, bool secondaryWindow)
    {
        startUrl = url;
        secondary = secondaryWindow;
        Text = Program.Title;
        Size = secondary ? new Size(1100, 820) : new Size(1320, 880);
        MinimumSize = new Size(WindowStateStore.MinWidth, WindowStateStore.MinHeight);
        StartPosition = secondary ? FormStartPosition.WindowsDefaultLocation : FormStartPosition.CenterScreen;
        AutoScaleMode = AutoScaleMode.Dpi;
        string icon = Path.GetFullPath(Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "..", "..", "workbench.ico"));
        if (File.Exists(icon)) Icon = new Icon(icon);
        view = new WebView2();
        view.Dock = DockStyle.Fill;
        Controls.Add(view);
        // Only the main window remembers size/position; extra chat windows never overwrite it.
        if (!secondary) new WindowStateController(this, Program.WindowStatePath);
        if (WindowOpened != null) WindowOpened();
        FormClosed += delegate { if (WindowClosed != null) WindowClosed(); };
        attention = new AttentionNotifier(this);
        attention.NoticeClicked += delegate(string chatId) { PostToPage("open-chat", chatId); };
        // Back in front: drop the badge and tell the page its unread hints were seen.
        Activated += delegate { if (attention.Count > 0) { attention.Clear(); PostToPage("activated", ""); } };
    }

    protected override void OnHandleCreated(EventArgs args)
    {
        base.OnHandleCreated(args);
        // Pinning and relaunch use the persistent launcher, never startUrl.
        ShellIdentity.SetWindow(Handle);
        if (caption != null) caption.Apply(Handle);
    }

    protected override void WndProc(ref Message message)
    {
        base.WndProc(ref message);
        // High contrast, system theme, or DWM composition changed.
        if ((message.Msg == 0x001A || message.Msg == 0x031A || message.Msg == 0x031E)
            && caption != null && IsHandleCreated && !Disposing)
            caption.Apply(Handle);
    }

    protected override void OnHandleDestroyed(EventArgs args)
    {
        try { ShellIdentity.ClearWindow(Handle); }
        catch { /* The HWND may already be gone during process shutdown. */ }
        base.OnHandleDestroyed(args);
    }

    protected override async void OnShown(EventArgs args)
    {
        base.OnShown(args);
        if (ready) return;
        ready = true;
        try
        {
            CoreWebView2Environment environment = await Program.CreateEnvironment();
            await view.EnsureCoreWebView2Async(environment);
            Program.SetSettings(view.CoreWebView2);
            view.CoreWebView2.NavigationStarting += NavigationStarting;
            view.CoreWebView2.NewWindowRequested += NewWindowRequested;
            view.CoreWebView2.WebMessageReceived += WebMessageReceived;
            if (secondary) view.CoreWebView2.DocumentTitleChanged += DocumentTitleChanged;
            view.CoreWebView2.Navigate(startUrl.AbsoluteUri);
        }
        catch (Exception error)
        {
            MessageBox.Show(this, "桌面页面初始化失败。请检查 WebView2 Runtime 和数据目录权限。\n诊断码：" + error.HResult.ToString("X8"),
                            Program.Title, MessageBoxButtons.OK, MessageBoxIcon.Error);
            Environment.ExitCode = 1;
            Close();
        }
    }

    private bool IsLocal(Uri target)
    {
        return target.Scheme == "http" && target.Host == "127.0.0.1" && target.Port == startUrl.Port && String.IsNullOrEmpty(target.UserInfo);
    }

    private void NavigationStarting(object sender, CoreWebView2NavigationStartingEventArgs args)
    {
        Uri target;
        if (!Uri.TryCreate(args.Uri, UriKind.Absolute, out target)) { args.Cancel = true; return; }
        if (IsLocal(target)) return;
        args.Cancel = true;
        OpenExternal(target);
    }

    private void NewWindowRequested(object sender, CoreWebView2NewWindowRequestedEventArgs args)
    {
        args.Handled = true;
        Uri target;
        if (!Uri.TryCreate(args.Uri, UriKind.Absolute, out target)) return;
        if (IsLocal(target)) new WorkbenchForm(target, true).Show();
        else OpenExternal(target);
    }

    // Extra chat windows show the page title (chat name); never a URL or token.
    private void DocumentTitleChanged(object sender, object args)
    {
        string title = view.CoreWebView2.DocumentTitle ?? "";
        if (title.Length == 0 || title.Length > 200 || title.IndexOf("token", StringComparison.OrdinalIgnoreCase) >= 0
            || title.IndexOf("127.0.0.1", StringComparison.Ordinal) >= 0) title = Program.Title;
        Text = title;
    }

    private void OpenExternal(Uri target)
    {
        if ((target.Scheme != "http" && target.Scheme != "https") || !String.IsNullOrEmpty(target.UserInfo)) return;
        try
        {
            UriBuilder safe = new UriBuilder(target);
            if (safe.Fragment.IndexOf("token=", StringComparison.OrdinalIgnoreCase) >= 0) safe.Fragment = "";
            Process.Start(new ProcessStartInfo(safe.Uri.AbsoluteUri) { UseShellExecute = true });
        }
        catch { MessageBox.Show(this, "无法使用系统默认浏览器打开链接。", Program.Title); }
    }

    // Both caption colours and attention notifications are restricted to this window's local origin.
    private void WebMessageReceived(object sender, CoreWebView2WebMessageReceivedEventArgs args)
    {
        Uri source;
        if (!Uri.TryCreate(args.Source, UriKind.Absolute, out source) || !IsLocal(source)) return;
        try
        {
            string json = args.WebMessageAsJson;
            if (json.StartsWith("\"", StringComparison.Ordinal))
            {
                CaptionTheme next = CaptionTheme.Parse(args.TryGetWebMessageAsString());
                if (next == null || next.Matches(caption)) return;
                caption = next;
                if (IsHandleCreated) caption.Apply(Handle);
                return;
            }
            Dictionary<string, object> message = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(json);
            if (message == null || Field(message, "type") != "attention") return;
            if (!attention.Signal(Field(message, "kind"), Field(message, "title"), Field(message, "body"), Field(message, "chat_id")))
                PostToPage("activated", "");
        }
        catch { /* Malformed message from the page; ignore. */ }
    }

    private static string Field(Dictionary<string, object> message, string key)
    {
        object value;
        return message.TryGetValue(key, out value) && value != null ? Convert.ToString(value) : "";
    }

    private void PostToPage(string type, string chatId)
    {
        try
        {
            if (view == null || view.CoreWebView2 == null) return;
            Dictionary<string, object> payload = new Dictionary<string, object>();
            payload["type"] = type;
            payload["chat_id"] = chatId ?? "";
            view.CoreWebView2.PostWebMessageAsJson(new JavaScriptSerializer().Serialize(payload));
        }
        catch { /* Page not ready yet. */ }
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing && attention != null) attention.Dispose();
        if (disposing && view != null) view.Dispose();
        base.Dispose(disposing);
    }
}

// Keep Windows in charge of the non-client area, including resize, snap and caption buttons.
internal sealed class CaptionTheme
{
    private const int DarkMode = 20, BorderColor = 34, CaptionColor = 35, TextColor = 36;
    private const int SystemDefault = -1;
    private int background, foreground, dark;
    private bool applying;

    [DllImport("dwmapi.dll", ExactSpelling = true)]
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    private static extern int DwmSetWindowAttribute(IntPtr hwnd, int attribute, ref int value, int bytes);

    private static double Channel(byte c)
    {
        return c <= 10 ? c / 3294.6 : Math.Pow((c / 255.0 + 0.055) / 1.055, 2.4);
    }

    private static double Luminance(Color color)
    {
        return 0.2126 * Channel(color.R) + 0.7152 * Channel(color.G) + 0.0722 * Channel(color.B);
    }

    internal static CaptionTheme Parse(string value)
    {
        if (value == null || value.Length != 26 ||
            !Regex.IsMatch(value, @"\Amw-caption:#[a-fA-F0-9]{6}:#[a-fA-F0-9]{6}\z")) return null;
        Color bg = ColorTranslator.FromHtml(value.Substring(11, 7));
        Color fg = ColorTranslator.FromHtml(value.Substring(19, 7));
        double a = Luminance(bg) + 0.05, b = Luminance(fg) + 0.05;
        bool isDark = a < 0.229;
        if (Math.Max(a, b) / Math.Min(a, b) < 4.5) fg = isDark ? Color.White : Color.Black;
        return new CaptionTheme { background = ColorTranslator.ToWin32(bg),
            foreground = ColorTranslator.ToWin32(fg), dark = isDark ? 1 : 0 };
    }

    internal bool Matches(CaptionTheme other)
    {
        return other != null && other.background == background && other.foreground == foreground;
    }

    private static bool Set(IntPtr hwnd, int attribute, int value)
    {
        return DwmSetWindowAttribute(hwnd, attribute, ref value, sizeof(int)) >= 0;
    }

    internal void Apply(IntPtr hwnd)
    {
        // DWMWA_CAPTION_COLOR and DWMWA_TEXT_COLOR require Windows 11 build 22000.
        if (applying || Environment.OSVersion.Version.Build < 22000) return;
        applying = true;
        try
        {
            if (!SystemInformation.HighContrast)
            {
                Set(hwnd, DarkMode, dark);
                if (Set(hwnd, CaptionColor, background) && Set(hwnd, TextColor, foreground))
                {
                    Set(hwnd, BorderColor, background);
                    return;
                }
            }
            // Never leave a custom fill with an unreadable system foreground.
            Set(hwnd, DarkMode, 0);
            Set(hwnd, CaptionColor, SystemDefault);
            Set(hwnd, TextColor, SystemDefault);
            Set(hwnd, BorderColor, SystemDefault);
        }
        catch (DllNotFoundException) { }
        catch (EntryPointNotFoundException) { }
        finally { applying = false; }
    }
}

internal sealed class WindowStateTestForm : Form
{
    internal WindowStateTestForm(string path)
    {
        Text = "窗口状态验收 · 独立测试";
        Size = new Size(1320, 880);
        AutoScaleMode = AutoScaleMode.Dpi;
        Label instructions = new Label();
        instructions.Dock = DockStyle.Fill;
        instructions.Padding = new Padding(36);
        instructions.Font = new Font("Microsoft YaHei UI", 14);
        instructions.Text = "窗口状态验收\n\n此窗口只测试大小、位置与最大化恢复。\n不会加载工作台、读取草稿或连接模型。\n\n请最大化后正常关闭，再重新打开。";
        Controls.Add(instructions);
        new WindowStateController(this, path);
        FormClosed += delegate {
            Dictionary<string, object> result = new Dictionary<string, object>();
            result["isolated_test"] = true;
            result["state_file_saved"] = WindowStateStore.Read(path) != null;
            result["state"] = WindowStateStore.Read(path);
            File.WriteAllText(path + ".exit.json", new JavaScriptSerializer().Serialize(result), new System.Text.UTF8Encoding(false));
        };
    }
}
