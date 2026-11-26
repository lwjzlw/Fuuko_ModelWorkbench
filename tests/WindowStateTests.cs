using System;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.Web.Script.Serialization;
using System.Windows.Forms;

internal static class WindowStateTests
{
    private static readonly List<string> checks = new List<string>();
    private static void Check(bool value, string name) { if (!value) throw new Exception(name); checks.Add(name); }
    private static void RunHiddenForm(string path, Action<Form> action)
    {
        using (Form form = new Form())
        {
            form.Text = "Hidden window-state lifecycle test";
            form.ShowInTaskbar = false;
            form.Opacity = 0;
            form.AutoScaleMode = AutoScaleMode.Dpi;
            new WindowStateController(form, path);
            Exception failure = null;
            form.Shown += delegate {
                form.BeginInvoke(new Action(delegate {
                    try { action(form); } catch (Exception error) { failure = error; }
                    form.BeginInvoke(new Action(form.Close));
                }));
            };
            Application.Run(form);
            if (failure != null) throw failure;
        }
    }
    [STAThread]
    private static int Main(string[] args)
    {
        string directory = Path.GetFullPath(args[0]);
        Directory.CreateDirectory(directory);
        string path = Path.Combine(directory, "synthetic-window.json");
        Dictionary<string, object> receipt = new Dictionary<string, object>();
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        try
        {
            Rectangle main = new Rectangle(0, 0, 1920, 1040);
            Rectangle left = new Rectangle(-1920, 0, 1920, 1040);
            Rectangle small = new Rectangle(0, 0, 800, 560);
            Size minimum = new Size(900, 600);
            Rectangle normal = new Rectangle(140, 80, 1100, 720);
            DesktopWindowState value = DesktopWindowState.From(normal, false);
            Check(WindowStateStore.Read(Path.Combine(directory, "missing.json")) == null, "missing file fallback");
            Check(WindowStateStore.Write(path, value) && WindowStateStore.Read(path).Bounds == normal, "normal bounds round trip");
            value.maximized = true;
            Check(WindowStateStore.Write(path, value) && WindowStateStore.Read(path).maximized, "atomic replacement and maximized round trip");
            Check(Directory.GetFiles(directory, "*.tmp").Length == 0, "no incomplete state temporary files");
            DesktopWindowState max = WindowStateStore.Capture(value, FormWindowState.Maximized, main, normal);
            Check(max.maximized && max.Bounds == normal, "maximized stores normal restore bounds");
            DesktopWindowState minimized = WindowStateStore.Capture(max, FormWindowState.Minimized, new Rectangle(-32000, -32000, 160, 32), normal);
            Check(minimized.maximized && minimized.Bounds == normal, "minimized after maximized preserves prior state");
            DesktopWindowState restored = WindowStateStore.Capture(max, FormWindowState.Normal, normal, main);
            Check(!restored.maximized && restored.Bounds == normal, "returning to normal replaces maximized state");
            Check(!WindowStateStore.Capture(restored, FormWindowState.Minimized, Rectangle.Empty, Rectangle.Empty).maximized, "minimized after normal remains normal");
            Check(WindowStateStore.Fit(value, new Rectangle[] { main, left }, 0, minimum).Bounds == normal, "valid on screen geometry retained");
            Rectangle secondary = new Rectangle(-1700, 90, 1100, 750);
            Check(WindowStateStore.Fit(DesktopWindowState.From(secondary, false), new Rectangle[] { main, left }, 0, minimum).Bounds == secondary, "negative coordinate secondary monitor retained");
            DesktopWindowState offscreen = WindowStateStore.Fit(DesktopWindowState.From(new Rectangle(7000, 4000, 1100, 720), true), new Rectangle[] { main }, 0, minimum);
            Check(main.Contains(offscreen.Bounds) && offscreen.maximized, "detached monitor falls back visibly and retains maximize preference");
            DesktopWindowState partial = WindowStateStore.Fit(DesktopWindowState.From(new Rectangle(1800, 900, 1400, 900), false), new Rectangle[] { main }, 0, minimum);
            Check(main.Contains(partial.Bounds), "partial offscreen bounds clamped");
            Check(small.Contains(WindowStateStore.Fit(value, new Rectangle[] { small }, 0, minimum).Bounds), "small display fits below normal minimum size");
            foreach (string invalid in new string[] { "not json", "{", "{\"version\":999}", "{\"version\":1,\"x\":0,\"y\":0,\"width\":-10,\"height\":800}", "{\"version\":1,\"x\":99999999999999,\"width\":1000,\"height\":800}", new String('x', 5000) })
            {
                File.WriteAllText(path, invalid);
                Check(WindowStateStore.Read(path) == null, "malformed or invalid state fallback " + checks.Count);
            }
            Check(main.Contains(WindowStateStore.Fit(null, new Rectangle[] { main }, 0, minimum).Bounds), "default centered geometry visible");
            Check(WindowStateStore.Write(path, restored), "valid write recovers corrupt file");
            File.SetAttributes(path, FileAttributes.ReadOnly);
            try { Check(!WindowStateStore.Write(path, max) && !WindowStateStore.Read(path).maximized, "failed write preserves previous valid state"); }
            finally { File.SetAttributes(path, FileAttributes.Normal); }
            string lifecycle = Path.Combine(directory, "lifecycle-window.json");
            WindowStateStore.Write(lifecycle, DesktopWindowState.From(normal, false));
            Rectangle actualNormal = Rectangle.Empty;
            RunHiddenForm(lifecycle, delegate(Form form) {
                Check(form.WindowState == FormWindowState.Normal, "native lifecycle restores normal state");
                actualNormal = form.Bounds;
                form.WindowState = FormWindowState.Maximized;
            });
            Check(WindowStateStore.Read(lifecycle).maximized && WindowStateStore.Read(lifecycle).Bounds == actualNormal,
                "native maximized close persists original normal bounds");
            RunHiddenForm(lifecycle, delegate(Form form) {
                Check(form.WindowState == FormWindowState.Maximized, "native new window reopens maximized");
                form.WindowState = FormWindowState.Normal;
                Check(form.Bounds == actualNormal, "native restore returns original normal bounds");
            });
            Check(!WindowStateStore.Read(lifecycle).maximized && WindowStateStore.Read(lifecycle).Bounds == actualNormal,
                "native normal close persists restored dimensions");
            RunHiddenForm(lifecycle, delegate(Form form) { form.WindowState = FormWindowState.Minimized; });
            Check(!WindowStateStore.Read(lifecycle).maximized && WindowStateStore.Read(lifecycle).Bounds == actualNormal,
                "native minimized close retains normal state");
            WindowStateStore.Write(lifecycle, DesktopWindowState.From(actualNormal, true));
            RunHiddenForm(lifecycle, delegate(Form form) { form.WindowState = FormWindowState.Minimized; });
            Check(WindowStateStore.Read(lifecycle).maximized && WindowStateStore.Read(lifecycle).Bounds == actualNormal,
                "native minimized close retains maximized preference");
            receipt["passed"] = true;
        }
        catch (Exception error) { receipt["passed"] = false; receipt["failure"] = error.Message; Environment.ExitCode = 1; }
        receipt["checks"] = checks;
        receipt["production_state_used"] = false;
        File.WriteAllText(Path.Combine(directory, "unit-receipt.json"), new JavaScriptSerializer().Serialize(receipt));
        Console.WriteLine(new JavaScriptSerializer().Serialize(receipt));
        return Environment.ExitCode;
    }
}
