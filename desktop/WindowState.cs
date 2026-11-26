using System;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.Text;
using System.Web.Script.Serialization;
using System.Windows.Forms;

internal sealed class DesktopWindowState
{
    public int version { get; set; }
    public int x { get; set; }
    public int y { get; set; }
    public int width { get; set; }
    public int height { get; set; }
    public bool maximized { get; set; }

    internal Rectangle Bounds { get { return new Rectangle(x, y, width, height); } }
    internal static DesktopWindowState From(Rectangle bounds, bool maximized)
    {
        return new DesktopWindowState { version = 1, x = bounds.X, y = bounds.Y,
            width = bounds.Width, height = bounds.Height, maximized = maximized };
    }
}

internal static class WindowStateStore
{
    internal static DesktopWindowState Read(string path)
    {
        try
        {
            FileInfo file = new FileInfo(path);
            if (!file.Exists || file.Length > 4096) return null;
            JavaScriptSerializer serializer = new JavaScriptSerializer();
            serializer.MaxJsonLength = 4096;
            Dictionary<string, object> data = serializer.DeserializeObject(File.ReadAllText(path, Encoding.UTF8)) as Dictionary<string, object>;
            object version, x, y, width, height, maximized;
            if (data == null || !data.TryGetValue("version", out version) || !(version is int) ||
                !data.TryGetValue("x", out x) || !(x is int) || !data.TryGetValue("y", out y) || !(y is int) ||
                !data.TryGetValue("width", out width) || !(width is int) || !data.TryGetValue("height", out height) || !(height is int) ||
                !data.TryGetValue("maximized", out maximized) || !(maximized is bool)) return null;
            DesktopWindowState value = new DesktopWindowState { version = (int)version, x = (int)x, y = (int)y,
                width = (int)width, height = (int)height, maximized = (bool)maximized };
            return Valid(value) ? value : null;
        }
        catch (Exception error)
        {
            if (error is IOException || error is UnauthorizedAccessException || error is ArgumentException || error is InvalidOperationException || error is FormatException || error is OverflowException || error is System.Security.SecurityException) return null;
            throw;
        }
    }

    internal static bool Valid(DesktopWindowState value)
    {
        return value != null && value.version == 1 && value.width >= 100 && value.height >= 100 &&
            value.width <= 32768 && value.height <= 32768 && Math.Abs((long)value.x) <= 131072 && Math.Abs((long)value.y) <= 131072;
    }

    internal static DesktopWindowState Capture(DesktopWindowState previous, FormWindowState state, Rectangle bounds, Rectangle restore)
    {
        if (state == FormWindowState.Minimized) return previous;
        Rectangle normal = state == FormWindowState.Normal ? bounds : restore;
        if (normal.Width < 100 || normal.Height < 100 || normal.X <= -32000 || normal.Y <= -32000) return previous;
        DesktopWindowState next = DesktopWindowState.From(normal, state == FormWindowState.Maximized);
        return Valid(next) ? next : previous;
    }

    // Select by largest visible area, then fit the complete normal window inside it.
    // Narrow enough for a side column; the page itself lays out down to 360 CSS px.
    internal const int MinWidth = 380, MinHeight = 420;

    internal static DesktopWindowState Fit(DesktopWindowState saved, Rectangle[] areas, int fallback, Size minimum)
    {
        if (areas == null || areas.Length == 0) throw new ArgumentException("No display working area.");
        fallback = Math.Max(0, Math.Min(fallback, areas.Length - 1));
        bool valid = Valid(saved);
        Rectangle desired = valid ? saved.Bounds : new Rectangle(0, 0, 1320, 880);
        int selected = fallback;
        long best = 0;
        if (valid)
        {
            for (int i = 0; i < areas.Length; i++)
            {
                Rectangle visible = Rectangle.Intersect(desired, areas[i]);
                long area = (long)Math.Max(0, visible.Width) * Math.Max(0, visible.Height);
                if (area > best) { selected = i; best = area; }
            }
        }
        Rectangle work = areas[selected];
        int width = Math.Min(work.Width, Math.Max(Math.Min(minimum.Width, work.Width), desired.Width));
        int height = Math.Min(work.Height, Math.Max(Math.Min(minimum.Height, work.Height), desired.Height));
        int x = valid && best > 0 ? Math.Max(work.Left, Math.Min(desired.X, work.Right - width)) : work.Left + (work.Width - width) / 2;
        int y = valid && best > 0 ? Math.Max(work.Top, Math.Min(desired.Y, work.Bottom - height)) : work.Top + (work.Height - height) / 2;
        return DesktopWindowState.From(new Rectangle(x, y, width, height), valid && saved.maximized);
    }

    internal static bool Write(string path, DesktopWindowState state)
    {
        if (!Valid(state)) return false;
        string temporary = null;
        try
        {
            string full = Path.GetFullPath(path);
            Directory.CreateDirectory(Path.GetDirectoryName(full));
            temporary = full + "." + Guid.NewGuid().ToString("N") + ".tmp";
            byte[] bytes = new UTF8Encoding(false).GetBytes(new JavaScriptSerializer().Serialize(state));
            using (FileStream stream = new FileStream(temporary, FileMode.CreateNew, FileAccess.Write, FileShare.None))
            { stream.Write(bytes, 0, bytes.Length); stream.Flush(true); }
            // Same-directory rename/replace leaves either the previous or complete new JSON.
            if (File.Exists(full)) File.Replace(temporary, full, null);
            else
            {
                try { File.Move(temporary, full); }
                catch (IOException) { if (File.Exists(full)) File.Replace(temporary, full, null); else throw; }
            }
            return true;
        }
        catch (Exception error)
        {
            if (error is IOException || error is UnauthorizedAccessException || error is ArgumentException || error is System.Security.SecurityException) return false;
            throw;
        }
        finally
        {
            if (temporary != null && File.Exists(temporary))
            { try { File.Delete(temporary); } catch (IOException) { } catch (UnauthorizedAccessException) { } }
        }
    }
}

// Shared by the real host and an isolated synthetic window; no WebView data is involved.
internal sealed class WindowStateController
{
    private readonly Form form;
    private readonly string path;
    private DesktopWindowState last;
    private bool tracking;

    internal WindowStateController(Form target, string statePath)
    {
        form = target; path = statePath;
        form.StartPosition = FormStartPosition.Manual;
        form.Load += Restore;
        form.Resize += Capture;
        form.LocationChanged += Capture;
        form.FormClosing += delegate { Capture(null, EventArgs.Empty); };
        form.FormClosed += delegate { if (last != null) WindowStateStore.Write(path, last); };
    }

    private void Restore(object sender, EventArgs args)
    {
        Screen[] screens = Screen.AllScreens;
        Rectangle[] areas = new Rectangle[screens.Length];
        int fallback = 0;
        Screen preferred = Screen.FromPoint(Cursor.Position);
        for (int i = 0; i < screens.Length; i++)
        { areas[i] = screens[i].WorkingArea; if (screens[i].DeviceName == preferred.DeviceName) fallback = i; }
        last = WindowStateStore.Fit(WindowStateStore.Read(path), areas, fallback, new Size(WindowStateStore.MinWidth, WindowStateStore.MinHeight));
        Rectangle bounds = last.Bounds;
        form.MinimumSize = new Size(Math.Min(WindowStateStore.MinWidth, bounds.Width), Math.Min(WindowStateStore.MinHeight, bounds.Height));
        form.Bounds = bounds;
        form.WindowState = last.maximized ? FormWindowState.Maximized : FormWindowState.Normal;
        tracking = true;
    }

    private void Capture(object sender, EventArgs args)
    {
        // A minimized window has icon coordinates and must not become the next startup state.
        if (!tracking) return;
        last = WindowStateStore.Capture(last, form.WindowState, form.Bounds, form.RestoreBounds);
    }
}
