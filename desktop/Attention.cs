using System;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Text;
using System.Runtime.InteropServices;
using System.Windows.Forms;

// Unread-result hints for the desktop window: a numbered overlay badge on the taskbar button,
// a taskbar flash and a short Windows notification. Only counts while the window is in the background;
// activating the window clears everything.
internal sealed class AttentionNotifier : IDisposable
{
    private const int MaxTitle = 60, MaxBody = 200;
    private readonly Form form;
    private ITaskbarList3 taskbar;
    private bool taskbarFailed;
    private IntPtr badgeHandle = IntPtr.Zero;
    private NotifyIcon tray;
    private string pendingChat = "";
    private int count;

    internal event Action<string> NoticeClicked;

    internal AttentionNotifier(Form owner) { form = owner; }

    internal int Count { get { return count; } }

    internal static bool IsForeground(Form owner)
    {
        return owner.IsHandleCreated && GetForegroundWindow() == owner.Handle && owner.WindowState != FormWindowState.Minimized;
    }

    // Returns false when the window is already in front (nothing to signal).
    internal bool Signal(string kind, string title, string body, string chatId)
    {
        if (IsForeground(form)) return false;
        count++;
        pendingChat = chatId ?? "";
        SetBadge(count, kind == "error");
        Flash();
        if (!String.IsNullOrEmpty(body)) ShowNotice(title, body, kind);
        return true;
    }

    internal void Clear()
    {
        count = 0;
        pendingChat = "";
        SetBadge(0, false);
        if (tray != null) tray.Visible = false;
    }

    internal static string Clip(string text, int max)
    {
        text = (text ?? "").Replace("\r", " ").Replace("\n", " ").Trim();
        return text.Length > max ? text.Substring(0, max - 1) + "…" : text;
    }

    internal static string BadgeText(int value)
    {
        return value > 9 ? "9+" : value.ToString();
    }

    // Draws the round badge; caller owns the returned HICON.
    internal static IntPtr CreateBadge(int value, bool error, int size)
    {
        using (Bitmap bitmap = new Bitmap(size, size))
        using (Graphics g = Graphics.FromImage(bitmap))
        {
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.TextRenderingHint = TextRenderingHint.AntiAliasGridFit;
            g.Clear(Color.Transparent);
            // Win11 critical red for errors, a near-black badge (matches the default palette) for results.
            Color fill = error ? Color.FromArgb(196, 43, 28) : Color.FromArgb(31, 31, 31);
            using (SolidBrush brush = new SolidBrush(fill)) g.FillEllipse(brush, 0, 0, size - 1, size - 1);
            using (Pen ring = new Pen(Color.White, Math.Max(1f, size / 16f))) g.DrawEllipse(ring, 0.5f, 0.5f, size - 2, size - 2);
            string text = BadgeText(value);
            float fontSize = size * (text.Length > 1 ? 0.48f : 0.62f);
            using (Font font = new Font("Segoe UI", fontSize, FontStyle.Bold, GraphicsUnit.Pixel))
            using (StringFormat format = new StringFormat { Alignment = StringAlignment.Center, LineAlignment = StringAlignment.Center })
                g.DrawString(text, font, Brushes.White, new RectangleF(0, 0, size, size + size / 16f), format);
            return bitmap.GetHicon();
        }
    }

    private void SetBadge(int value, bool error)
    {
        if (taskbarFailed || !form.IsHandleCreated) return;
        try
        {
            if (taskbar == null)
            {
                taskbar = (ITaskbarList3)new TaskbarList();
                taskbar.HrInit();
            }
            IntPtr previous = badgeHandle;
            badgeHandle = value > 0 ? CreateBadge(value, error, Math.Max(16, SystemInformation.SmallIconSize.Width)) : IntPtr.Zero;
            taskbar.SetOverlayIcon(form.Handle, badgeHandle, value > 0 ? value + " 条新消息" : null);
            if (previous != IntPtr.Zero) DestroyIcon(previous);
        }
        catch
        {
            // Explorer may be restarting or the shell refuses the overlay; the notification still works.
            taskbarFailed = true;
        }
    }

    private void Flash()
    {
        if (!form.IsHandleCreated) return;
        FLASHWINFO info = new FLASHWINFO();
        info.cbSize = (uint)Marshal.SizeOf(typeof(FLASHWINFO));
        info.hwnd = form.Handle;
        info.dwFlags = FlashTray | FlashUntilForeground;
        info.uCount = 3;
        FlashWindowEx(ref info);
    }

    private void ShowNotice(string title, string body, string kind)
    {
        try
        {
            if (tray == null)
            {
                tray = new NotifyIcon();
                tray.Icon = form.Icon ?? SystemIcons.Application;
                tray.Text = "模型工作台";
                tray.BalloonTipClicked += delegate { OpenFromNotice(); };
                tray.MouseClick += delegate { OpenFromNotice(); };
            }
            tray.Visible = true;
            ToolTipIcon icon = kind == "error" ? ToolTipIcon.Error : ToolTipIcon.Info;
            tray.ShowBalloonTip(6000, Clip(String.IsNullOrEmpty(title) ? "模型工作台" : title, MaxTitle), Clip(body, MaxBody), icon);
        }
        catch { /* Notifications disabled or the shell is unavailable. */ }
    }

    private void OpenFromNotice()
    {
        string chat = pendingChat;
        if (form.WindowState == FormWindowState.Minimized) form.WindowState = FormWindowState.Normal;
        form.Show();
        form.Activate();
        SetForegroundWindow(form.Handle);
        Action<string> handler = NoticeClicked;
        if (handler != null && !String.IsNullOrEmpty(chat)) handler(chat);
    }

    public void Dispose()
    {
        if (tray != null) { tray.Visible = false; tray.Dispose(); tray = null; }
        if (badgeHandle != IntPtr.Zero) { DestroyIcon(badgeHandle); badgeHandle = IntPtr.Zero; }
        if (taskbar != null) { try { Marshal.ReleaseComObject(taskbar); } catch { } taskbar = null; }
    }

    private const uint FlashTray = 0x2, FlashUntilForeground = 0xC;

    [StructLayout(LayoutKind.Sequential)]
    private struct FLASHWINFO
    {
        public uint cbSize;
        public IntPtr hwnd;
        public uint dwFlags;
        public uint uCount;
        public uint dwTimeout;
    }

    [DllImport("user32.dll")] private static extern bool FlashWindowEx(ref FLASHWINFO info);
    [DllImport("user32.dll")] private static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] private static extern bool SetForegroundWindow(IntPtr hwnd);
    [DllImport("user32.dll")] private static extern bool DestroyIcon(IntPtr icon);

    [ComImport, Guid("ea1afb91-9e28-4b86-90e9-9e9f8a5eefaf"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface ITaskbarList3
    {
        void HrInit();
        void AddTab(IntPtr hwnd);
        void DeleteTab(IntPtr hwnd);
        void ActivateTab(IntPtr hwnd);
        void SetActiveAlt(IntPtr hwnd);
        void MarkFullscreenWindow(IntPtr hwnd, [MarshalAs(UnmanagedType.Bool)] bool fullscreen);
        void SetProgressValue(IntPtr hwnd, ulong completed, ulong total);
        void SetProgressState(IntPtr hwnd, int flags);
        void RegisterTab(IntPtr tab, IntPtr main);
        void UnregisterTab(IntPtr tab);
        void SetTabOrder(IntPtr tab, IntPtr insertBefore);
        void SetTabActive(IntPtr tab, IntPtr main, uint reserved);
        void ThumbBarAddButtons(IntPtr hwnd, uint buttonCount, IntPtr buttons);
        void ThumbBarUpdateButtons(IntPtr hwnd, uint buttonCount, IntPtr buttons);
        void ThumbBarSetImageList(IntPtr hwnd, IntPtr imageList);
        void SetOverlayIcon(IntPtr hwnd, IntPtr icon, [MarshalAs(UnmanagedType.LPWStr)] string description);
    }

    [ComImport, Guid("56fdf344-fd6d-11d0-958a-006097c9a090"), ClassInterface(ClassInterfaceType.None)]
    private class TaskbarList { }
}
