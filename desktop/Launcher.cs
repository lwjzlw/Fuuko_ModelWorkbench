using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Web.Script.Serialization;
using System.Windows.Forms;

internal static class LauncherProgram
{
    // Prefer the Python verified on the original machine, then common per-user installs and the py launcher.
    // Fixed candidate paths only; no PATH resolution.
    internal static readonly string Python = FindPython();
    internal static readonly string Entry = Path.Combine(ShellIdentity.Root, "Launch.pyw");
    internal static readonly string Shortcut = Path.Combine(Path.GetFullPath(Path.Combine(ShellIdentity.Root, "..", "..")), "模型工作台.lnk");

    [STAThread]
    private static int Main(string[] args)
    {
        try
        {
            ShellIdentity.SetProcess();
            if (args.Length == 1 && args[0] == "--self-test") return SelfTest(null);
            if (args.Length == 1 && args[0] == "--verify-host-compatibility") return SelfTest(Path.Combine(ShellIdentity.Root, "work", "window-state-20261013"));
            if (args.Length == 1 && args[0] == "--inspect-taskbar") return InspectTaskbar(false);
            if (args.Length == 1 && args[0] == "--repair-pinned-entry") return InspectTaskbar(true);
            if (args.Length == 1 && args[0] == "--install-entry")
            {
                ShellIdentity.CreateShortcut(Shortcut);
                return ShellIdentity.VerifyShortcut(Shortcut) ? 0 : 1;
            }
            if (args.Length != 0) throw new ArgumentException();
            if (!File.Exists(Python) || !File.Exists(Entry)) throw new FileNotFoundException();
            Process.Start(new ProcessStartInfo(Python, "\"" + Entry + "\"") {
                WorkingDirectory = ShellIdentity.Root, UseShellExecute = false,
                CreateNoWindow = true, WindowStyle = ProcessWindowStyle.Hidden
            });
            return 0;
        }
        catch (Exception error)
        {
            if (args.Length == 1 && (args[0] == "--self-test" || args[0] == "--verify-host-compatibility" || args[0] == "--repair-pinned-entry" || args[0] == "--inspect-taskbar" || args[0] == "--install-entry"))
            {
                string folder = Path.Combine(ShellIdentity.Root, "work", args[0] == "--verify-host-compatibility" ? "window-state-20261013" : "taskbar-20261013");
                Directory.CreateDirectory(folder);
                File.WriteAllText(Path.Combine(folder, "launcher-diagnostic.json"), new JavaScriptSerializer().Serialize(
                    new Dictionary<string, object> { { "error_type", error.GetType().Name }, { "hresult", error.HResult.ToString("X8") } }));
                return 1;
            }
            // No argv, URLs, ports, authentication data or exception messages.
            MessageBox.Show("工作台启动入口未就绪。请检查本机 Python 和程序文件。", ShellIdentity.DisplayName,
                MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }

    private static string FindPython()
    {
        string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        List<string> candidates = new List<string> { Path.Combine(local, "Python", "pythoncore-3.14-64", "pythonw.exe") };
        foreach (string folder in new[] { Path.Combine(local, "Python"), Path.Combine(local, "Programs", "Python") })
        {
            if (!Directory.Exists(folder)) continue;
            string[] installs = Directory.GetDirectories(folder);
            Array.Sort(installs, StringComparer.OrdinalIgnoreCase);
            Array.Reverse(installs);  // newest version folder first
            foreach (string install in installs) candidates.Add(Path.Combine(install, "pythonw.exe"));
        }
        candidates.Add(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Windows), "pyw.exe"));
        foreach (string candidate in candidates) if (File.Exists(candidate)) return candidate;
        return candidates[0];
    }

    private static int SelfTest(string outputFolder)
    {
        string folder = outputFolder ?? Path.Combine(ShellIdentity.Root, "work", "taskbar-20261013");
        Directory.CreateDirectory(folder);
        Dictionary<string, object> result = new Dictionary<string, object>();
        result["python_exists"] = File.Exists(Python);
        result["launch_script_exists"] = File.Exists(Entry);
        result["stable_launcher"] = ShellIdentity.Launcher;
        result["app_user_model_id"] = ShellIdentity.AppId;
        result["current_host_exists"] = File.Exists(Path.Combine(AppDomain.CurrentDomain.BaseDirectory, DesktopHostIdentity.CurrentFileName));
        result["legacy_host_supported"] = DesktopHostIdentity.IsExpectedExecutable(Path.Combine(AppDomain.CurrentDomain.BaseDirectory, DesktopHostIdentity.LegacyFileName), AppDomain.CurrentDomain.BaseDirectory);
        string link = Path.Combine(folder, "synthetic-entry.lnk");
        ShellIdentity.CreateShortcut(link);
        result["shortcut_target_arguments_and_id_verified"] = ShellIdentity.VerifyShortcut(link);
        using (Form hidden = new Form())
        {
            hidden.ShowInTaskbar = false;
            ShellIdentity.SetWindow(hidden.Handle);
            result["window_app_id_matches"] = ShellIdentity.ReadWindow(hidden.Handle, 5) == ShellIdentity.AppId;
            result["window_relaunch_stable_no_arguments"] = ShellIdentity.ReadWindow(hidden.Handle, 2) == "\"" + ShellIdentity.Launcher + "\"";
            result["window_relaunch_name_matches"] = ShellIdentity.ReadWindow(hidden.Handle, 4) == ShellIdentity.DisplayName;
            result["window_relaunch_icon_matches"] = ShellIdentity.ReadWindow(hidden.Handle, 3) == ShellIdentity.IconPath + ",0";
            ShellIdentity.ClearWindow(hidden.Handle);
        }
        result["formal_entry_verified"] = File.Exists(Shortcut) && ShellIdentity.VerifyShortcut(Shortcut);
        List<object> activeHosts = new List<object>();
        bool activeIdentityMatches = true;
        foreach (Process process in DesktopHostIdentity.CurrentProcesses())
        {
            using (process)
            {
                try
                {
                    if (process.MainWindowHandle == IntPtr.Zero) continue;
                    bool identity = ShellIdentity.ReadWindow(process.MainWindowHandle, 5) == ShellIdentity.AppId;
                    bool relaunch = ShellIdentity.ReadWindow(process.MainWindowHandle, 2) == "\"" + ShellIdentity.Launcher + "\"";
                    activeHosts.Add(new Dictionary<string, object> { { "pid", process.Id }, { "name", process.ProcessName }, { "app_id_matches", identity }, { "relaunch_stable", relaunch } });
                    activeIdentityMatches = activeIdentityMatches && identity && relaunch;
                }
                catch (InvalidOperationException) { /* A window can exit while checking. */ }
            }
        }
        result["active_hosts"] = activeHosts;
        result["active_host_identity_matches"] = activeIdentityMatches;
        bool passed = true;
        foreach (object value in result.Values) if (value is bool && !(bool)value) passed = false;
        result["passed"] = passed;
        File.WriteAllText(Path.Combine(folder, "launcher-selftest.json"), new JavaScriptSerializer().Serialize(result), new System.Text.UTF8Encoding(false));
        return passed ? 0 : 1;
    }

    private static int InspectTaskbar(bool repair)
    {
        string pinned = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData),
            "Microsoft", "Internet Explorer", "Quick Launch", "User Pinned", "TaskBar", "ModelWorkbench.lnk");
        Dictionary<string, object> result = new Dictionary<string, object>();
        result["pinned_entry_exists"] = File.Exists(pinned);
        result["pinned_entry_before_matches"] = File.Exists(pinned) && ShellIdentity.VerifyShortcut(pinned);
        if (repair && File.Exists(pinned)) ShellIdentity.RepairShortcutIdentity(pinned);
        result["pinned_entry_after_matches"] = File.Exists(pinned) && ShellIdentity.VerifyShortcut(pinned);
        result["repair_requested"] = repair;
        List<object> windows = new List<object>();
        foreach (Process process in DesktopHostIdentity.CurrentProcesses())
        {
            try
            {
                IntPtr handle = process.MainWindowHandle;
                if (handle == IntPtr.Zero) continue;
                windows.Add(new Dictionary<string, object> {
                    { "pid", process.Id },
                    { "app_id_matches", ShellIdentity.ReadWindow(handle, 5) == ShellIdentity.AppId },
                    { "relaunch_stable", ShellIdentity.ReadWindow(handle, 2) == "\"" + ShellIdentity.Launcher + "\"" }
                });
            }
            finally { process.Dispose(); }
        }
        result["windows"] = windows;
        result["windows_closed"] = false;
        string folder = Path.Combine(ShellIdentity.Root, "work", "taskbar-20261013");
        Directory.CreateDirectory(folder);
        File.WriteAllText(Path.Combine(folder, repair ? "identity-repair.json" : "identity-inspect.json"),
            new JavaScriptSerializer().Serialize(result), new System.Text.UTF8Encoding(false));
        return (bool)result["pinned_entry_after_matches"] ? 0 : 1;
    }
}
