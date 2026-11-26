using System;
using System.IO;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.ComTypes;
using System.Text;

// Documented Shell properties only; never edits taskbar pin lists or Taskband.
internal static class ShellIdentity
{
    internal const string AppId = "LocalWorkbench.ModelWorkbench";
    internal const string DisplayName = "模型工作台";
    internal static readonly string Root = Path.GetFullPath(Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "..", ".."));
    internal static readonly string Launcher = Path.Combine(Root, "desktop", "bin", "ModelWorkbench.exe");
    internal static readonly string IconPath = Path.Combine(Root, "workbench.ico");
    private static readonly Guid PropertySet = new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3");

    [DllImport("shell32.dll", CharSet = CharSet.Unicode)]
    private static extern int SetCurrentProcessExplicitAppUserModelID(string value);
    [DllImport("shell32.dll")]
    private static extern int SHGetPropertyStoreForWindow(IntPtr window, ref Guid iid, out IPropertyStore store);
    [DllImport("ole32.dll")]
    private static extern int PropVariantClear(ref PropVariant value);
    [DllImport("shell32.dll", CharSet = CharSet.Unicode)]
    private static extern void SHChangeNotify(uint change, uint flags, [MarshalAs(UnmanagedType.LPWStr)] string first, IntPtr second);

    internal static void SetProcess() { Marshal.ThrowExceptionForHR(SetCurrentProcessExplicitAppUserModelID(AppId)); }

    private static IPropertyStore WindowStore(IntPtr handle)
    {
        Guid iid = typeof(IPropertyStore).GUID;
        IPropertyStore store;
        Marshal.ThrowExceptionForHR(SHGetPropertyStoreForWindow(handle, ref iid, out store));
        return store;
    }

    internal static void SetWindow(IntPtr handle)
    {
        IPropertyStore store = WindowStore(handle);
        try
        {
            Set(store, 2, "\"" + Launcher + "\"");
            Set(store, 3, IconPath + ",0");
            Set(store, 4, DisplayName);
            Set(store, 5, AppId);
            Marshal.ThrowExceptionForHR(store.Commit());
        }
        finally { Marshal.ReleaseComObject(store); }
    }

    internal static void ClearWindow(IntPtr handle)
    {
        IPropertyStore store = WindowStore(handle);
        try { foreach (uint id in new uint[] { 2, 3, 4, 5 }) Set(store, id, null); store.Commit(); }
        finally { Marshal.ReleaseComObject(store); }
    }

    internal static string ReadWindow(IntPtr handle, uint id)
    {
        IPropertyStore store = WindowStore(handle);
        try { return Get(store, id); }
        finally { Marshal.ReleaseComObject(store); }
    }

    internal static void CreateShortcut(string path)
    {
        IShellLinkW link = (IShellLinkW)new ShellLink();
        try
        {
            link.SetPath(Launcher);
            link.SetArguments("");
            link.SetWorkingDirectory(Root);
            link.SetDescription("打开模型工作台");
            link.SetIconLocation(IconPath, 0);
            link.SetShowCmd(1);
            IPropertyStore store = (IPropertyStore)link;
            Set(store, 5, AppId);
            Marshal.ThrowExceptionForHR(store.Commit());
            ((IPersistFile)link).Save(path, true);
        }
        finally { Marshal.ReleaseComObject(link); }
    }

    internal static bool VerifyShortcut(string path)
    {
        IShellLinkW link = (IShellLinkW)new ShellLink();
        try
        {
            ((IPersistFile)link).Load(path, 0);
            StringBuilder target = new StringBuilder(2048), arguments = new StringBuilder(2048);
            link.GetPath(target, target.Capacity, IntPtr.Zero, 4);
            link.GetArguments(arguments, arguments.Capacity);
            return String.Equals(target.ToString(), Launcher, StringComparison.OrdinalIgnoreCase)
                && arguments.Length == 0 && Get((IPropertyStore)link, 5) == AppId;
        }
        finally { Marshal.ReleaseComObject(link); }
    }

    internal static void RepairShortcutIdentity(string path)
    {
        IShellLinkW link = (IShellLinkW)new ShellLink();
        try
        {
            ((IPersistFile)link).Load(path, 2);
            StringBuilder target = new StringBuilder(2048), arguments = new StringBuilder(2048);
            link.GetPath(target, target.Capacity, IntPtr.Zero, 4);
            link.GetArguments(arguments, arguments.Capacity);
            if (!String.Equals(target.ToString(), Launcher, StringComparison.OrdinalIgnoreCase) || arguments.Length != 0)
                throw new InvalidOperationException("Only the stable workbench shortcut may be changed.");
            IPropertyStore store = (IPropertyStore)link;
            Set(store, 5, AppId);
            Marshal.ThrowExceptionForHR(store.Commit());
            ((IPersistFile)link).Save(path, true);
        }
        finally { Marshal.ReleaseComObject(link); }
        // Refresh this changed .lnk only. Do not replace the user's pin list.
        SHChangeNotify(0x00002000, 0x0005 | 0x1000, path, IntPtr.Zero);
    }

    private static void Set(IPropertyStore store, uint id, string text)
    {
        PropertyKey key = new PropertyKey { format = PropertySet, id = id };
        PropVariant value = new PropVariant();
        if (text != null) { value.type = 31; value.pointer = Marshal.StringToCoTaskMemUni(text); }
        try { Marshal.ThrowExceptionForHR(store.SetValue(ref key, ref value)); }
        finally { PropVariantClear(ref value); }
    }

    private static string Get(IPropertyStore store, uint id)
    {
        PropertyKey key = new PropertyKey { format = PropertySet, id = id };
        PropVariant value;
        Marshal.ThrowExceptionForHR(store.GetValue(ref key, out value));
        try { return value.type == 31 ? Marshal.PtrToStringUni(value.pointer) : null; }
        finally { PropVariantClear(ref value); }
    }

    [StructLayout(LayoutKind.Sequential, Pack = 4)]
    private struct PropertyKey { internal Guid format; internal uint id; }
    [StructLayout(LayoutKind.Explicit, Size = 24)]
    private struct PropVariant { [FieldOffset(0)] internal ushort type; [FieldOffset(8)] internal IntPtr pointer; }

    [ComImport, Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IPropertyStore
    {
        [PreserveSig] int GetCount(out uint count);
        [PreserveSig] int GetAt(uint index, out PropertyKey key);
        [PreserveSig] int GetValue(ref PropertyKey key, out PropVariant value);
        [PreserveSig] int SetValue(ref PropertyKey key, ref PropVariant value);
        [PreserveSig] int Commit();
    }

    [ComImport, Guid("00021401-0000-0000-C000-000000000046")]
    private class ShellLink { }
    [ComImport, Guid("000214F9-0000-0000-C000-000000000046"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IShellLinkW
    {
        void GetPath([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder file, int max, IntPtr findData, uint flags);
        void GetIDList(out IntPtr list);
        void SetIDList(IntPtr list);
        void GetDescription([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder text, int max);
        void SetDescription([MarshalAs(UnmanagedType.LPWStr)] string text);
        void GetWorkingDirectory([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder text, int max);
        void SetWorkingDirectory([MarshalAs(UnmanagedType.LPWStr)] string text);
        void GetArguments([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder text, int max);
        void SetArguments([MarshalAs(UnmanagedType.LPWStr)] string text);
        void GetHotkey(out short value);
        void SetHotkey(short value);
        void GetShowCmd(out int value);
        void SetShowCmd(int value);
        void GetIconLocation([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder text, int max, out int index);
        void SetIconLocation([MarshalAs(UnmanagedType.LPWStr)] string text, int index);
        void SetRelativePath([MarshalAs(UnmanagedType.LPWStr)] string path, uint reserved);
        void Resolve(IntPtr window, uint flags);
        void SetPath([MarshalAs(UnmanagedType.LPWStr)] string path);
    }
}
