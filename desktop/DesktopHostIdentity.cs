using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;

internal static class DesktopHostIdentity
{
    // Build.ps1 reads this default. The legacy entry remains valid for an open old host.
    internal const string CurrentFileName = "ModelWorkbench.Desktop-0.6.exe";
    internal const string PreviousFileName = "ModelWorkbench.Desktop-0.5.exe";
    internal const string LegacyFileName = "ModelWorkbench.Desktop.exe";
    internal static readonly string[] FileNames = { CurrentFileName, PreviousFileName, LegacyFileName };

    internal static bool IsExpectedExecutable(string path, string directory)
    {
        try
        {
            string full = Path.GetFullPath(path);
            foreach (string name in FileNames)
                if (String.Equals(full, Path.GetFullPath(Path.Combine(directory, name)), StringComparison.OrdinalIgnoreCase)) return true;
        }
        catch (ArgumentException) { }
        catch (NotSupportedException) { }
        return false;
    }

    internal static List<Process> CurrentProcesses()
    {
        List<Process> result = new List<Process>();
        string directory = AppDomain.CurrentDomain.BaseDirectory;
        int session;
        using (Process own = Process.GetCurrentProcess()) session = own.SessionId;
        foreach (string name in FileNames)
        {
            foreach (Process candidate in Process.GetProcessesByName(Path.GetFileNameWithoutExtension(name)))
            {
                bool accepted = false;
                try { accepted = candidate.SessionId == session && IsExpectedExecutable(candidate.MainModule.FileName, directory); }
                catch { /* A host can exit during enumeration. */ }
                if (accepted) result.Add(candidate); else candidate.Dispose();
            }
        }
        return result;
    }
}
