using System;
using System.Collections.Generic;
using System.Drawing;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Windows.Forms;
using System.Web.Script.Serialization;

internal static class Picker
{
    [DllImport("user32.dll")]
    private static extern bool SetForegroundWindow(IntPtr window);
    [DllImport("user32.dll")]
    private static extern IntPtr GetLastActivePopup(IntPtr window);
    [DllImport("user32.dll")]
    private static extern bool SetWindowPos(IntPtr window, IntPtr after, int x, int y, int width, int height, uint flags);
    [DllImport("user32.dll")]
    private static extern bool IsWindow(IntPtr window);

    private sealed class ExistingWindow : IWin32Window
    {
        private readonly IntPtr handle;
        internal ExistingWindow(IntPtr value) { handle = value; }
        public IntPtr Handle { get { return handle; } }
    }

    private static IWin32Window FindWorkbenchOwner()
    {
        int session = Process.GetCurrentProcess().SessionId;
        IntPtr found = IntPtr.Zero;
        int count = 0;
        foreach (Process candidate in DesktopHostIdentity.CurrentProcesses())
        {
            using (candidate)
            {
                try
                {
                    if (candidate.SessionId != session || candidate.MainWindowHandle == IntPtr.Zero) continue;
                    if (!IsWindow(candidate.MainWindowHandle)) continue;
                    found = candidate.MainWindowHandle;
                    count++;
                }
                catch { /* A process may exit while enumerating; use a visible fallback. */ }
            }
        }
        return count == 1 ? new ExistingWindow(found) : null;
    }

    [STAThread]
    private static int Main(string[] args)
    {
        if (args.Length == 1 && args[0] == "--self-test") return SelfTest();
        if (args.Length != 1 || (args[0] != "file" && args[0] != "folder")) return 2;
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        Form owner = null;
        System.Windows.Forms.Timer foreground = null;
        string selected = "";
        try
        {
            IWin32Window dialogOwner = FindWorkbenchOwner();
            if (dialogOwner == null)
            {
                owner = new Form();
                owner.Text = "Model Workbench · 选择文件或文件夹";
                owner.StartPosition = FormStartPosition.CenterScreen;
                owner.Size = new Size(480, 240);
                owner.ShowInTaskbar = true;
                owner.TopMost = true;
                Label instruction = new Label();
                instruction.Text = args[0] == "folder" ? "请选择文件夹" : "请选择文件";
                instruction.TextAlign = ContentAlignment.MiddleCenter;
                instruction.Dock = DockStyle.Fill;
                owner.Controls.Add(instruction);
                owner.Show();
                owner.BringToFront();
                owner.Activate();
                dialogOwner = owner;
            }
            SetForegroundWindow(dialogOwner.Handle);

            // Common dialogs inherit this owner. Reassert the owned dialog once
            // it exists, without moving/resizing it or creating a console window.
            foreground = new System.Windows.Forms.Timer();
            foreground.Interval = 150;
            int attempts = 0;
            foreground.Tick += delegate {
                if (!IsWindow(dialogOwner.Handle)) { foreground.Stop(); return; }
                IntPtr popup = GetLastActivePopup(dialogOwner.Handle);
                if (popup != IntPtr.Zero && popup != dialogOwner.Handle)
                {
                    SetWindowPos(popup, new IntPtr(-1), 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0040);
                    SetForegroundWindow(popup);
                    foreground.Stop();
                }
                else if (++attempts >= 20) foreground.Stop();
            };
            foreground.Start();

            if (args[0] == "folder")
            {
                using (FolderBrowserDialog dialog = new FolderBrowserDialog())
                {
                    dialog.Description = "选择项目文件夹";
                    dialog.ShowNewFolderButton = false;
                    dialog.RootFolder = Environment.SpecialFolder.MyComputer;
                    if (dialog.ShowDialog(dialogOwner) == DialogResult.OK) selected = dialog.SelectedPath;
                }
            }
            else
            {
                using (OpenFileDialog dialog = new OpenFileDialog())
                {
                    dialog.Title = "选择文件";
                    dialog.CheckFileExists = true;
                    dialog.CheckPathExists = true;
                    dialog.Multiselect = false;
                    dialog.RestoreDirectory = true;
                    dialog.Filter = "所有文件 (*.*)|*.*";
                    if (dialog.ShowDialog(dialogOwner) == DialogResult.OK) selected = dialog.FileName;
                }
            }
            // WinExe receives the server's redirected standard output pipe.
            // No paths are printed on errors/cancel, and no config is consulted.
            using (StreamWriter output = new StreamWriter(Console.OpenStandardOutput(), new UTF8Encoding(false)))
            {
                if (!String.IsNullOrEmpty(selected)) output.WriteLine(selected);
                output.Flush();
            }
            return 0;
        }
        catch
        {
            return 1;
        }
        finally
        {
            if (foreground != null) foreground.Dispose();
            if (owner != null) owner.Dispose();
        }
    }

    private static int SelfTest()
    {
        string directory = AppDomain.CurrentDomain.BaseDirectory;
        Dictionary<string, object> result = new Dictionary<string, object>();
        result["legacy_host_accepted"] = DesktopHostIdentity.IsExpectedExecutable(Path.Combine(directory, DesktopHostIdentity.LegacyFileName), directory);
        result["current_host_accepted"] = DesktopHostIdentity.IsExpectedExecutable(Path.Combine(directory, DesktopHostIdentity.CurrentFileName), directory);
        result["other_directory_rejected"] = !DesktopHostIdentity.IsExpectedExecutable(Path.Combine(Path.GetTempPath(), DesktopHostIdentity.CurrentFileName), directory);
        result["unknown_version_rejected"] = !DesktopHostIdentity.IsExpectedExecutable(Path.Combine(directory, "ModelWorkbench.Desktop-999.exe"), directory);
        result["same_prefix_rejected"] = !DesktopHostIdentity.IsExpectedExecutable(Path.Combine(directory, "ModelWorkbench.Desktop-0.5.exe.other.exe"), directory);
        int windows = 0;
        foreach (Process process in DesktopHostIdentity.CurrentProcesses())
        {
            using (process) { try { if (process.MainWindowHandle != IntPtr.Zero && IsWindow(process.MainWindowHandle)) windows++; } catch { } }
        }
        result["recognized_windows"] = windows;
        result["owner_selection_matches_unique_window"] = (FindWorkbenchOwner() != null) == (windows == 1);
        result["visible_dialog_opened"] = false;
        bool passed = (bool)result["legacy_host_accepted"] && (bool)result["current_host_accepted"] &&
            (bool)result["other_directory_rejected"] && (bool)result["unknown_version_rejected"] &&
            (bool)result["same_prefix_rejected"] && (bool)result["owner_selection_matches_unique_window"];
        result["passed"] = passed;
        using (StreamWriter output = new StreamWriter(Console.OpenStandardOutput(), new UTF8Encoding(false)))
        { output.Write(new JavaScriptSerializer().Serialize(result)); }
        return passed ? 0 : 1;
    }
}
