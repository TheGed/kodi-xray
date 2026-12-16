using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Threading;
using System.Windows;

namespace KodiXRay
{
    internal static class Program
    {
        [DllImport("user32.dll")]
        private static extern bool SetForegroundWindow(IntPtr hwnd);

        [DllImport("user32.dll")]
        private static extern bool ShowWindowAsync(IntPtr hwnd, int command);

        [STAThread]
        private static void Main(string[] args)
        {
            bool first;
            using (var single = new Mutex(true, @"Global\KodiXRayManager", out first))
            {
                if (!first)
                {
                    using (var self = Process.GetCurrentProcess())
                    foreach (var other in Process.GetProcessesByName(self.ProcessName))
                    using (other)
                    {
                        if (other.Id == self.Id || other.SessionId != self.SessionId || other.MainWindowHandle == IntPtr.Zero)
                            continue;
                        ShowWindowAsync(other.MainWindowHandle, 9);
                        SetForegroundWindow(other.MainWindowHandle);
                        break;
                    }
                    return;
                }

                var application = new Application { ShutdownMode = ShutdownMode.OnMainWindowClose };
                var server = new WindowsServer(AppDomain.CurrentDomain.BaseDirectory,
                    Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData), "Kodi X-Ray Server"));
                var manager = new Manager(server);
                string notice = args.Length == 1 && args[0] == "--updated" ? "Update complete." :
                    args.Length == 1 && args[0] == "--update-failed" ? "Update failed. Check Logs and try again." : null;
                manager.Window.Loaded += delegate { manager.Start(notice); };
                application.Run(manager.Window);
            }
        }
    }
}
