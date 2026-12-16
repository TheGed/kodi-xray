using System;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;

namespace KodiXRay
{
    internal sealed partial class Manager
    {
        private void Apply(string action, string input, string success)
        {
            bool first = action == "password" && !state.Owner;
            string failure = action == "tmdb" ? "Couldn’t save TMDb settings. Check the key and try again." :
                action == "password" ? "Couldn’t save the password. Check your input and try again." :
                "Couldn’t " + action + " the server. See Logs for details.";
            Run(delegate {
                server.Execute(action, input);
                if (first && state.StartAfterSetup) server.Execute("start", null);
            }, success, failure, first || action == "start" || action == "stop" ? "Overview" : "Access");
        }

        private async void Run(Action operation, string success, string failure, string target)
        {
            if (busy || closed) return;
            busy = true;
            generation++;
            Find<Grid>("Shell").IsEnabled = false;
            Notify("Working…");
            bool completed = false;
            try
            {
                await Task.Run(operation);
                completed = true;
            }
            catch { /* Never display raw commands, secret input or exception details. */ }
            if (closed) return;
            Snapshot current = null;
            try { current = await Task.Run(() => server.Read()); }
            catch { completed = false; }
            if (closed) return;
            busy = false;
            Find<Grid>("Shell").IsEnabled = true;
            if (current == null)
            {
                Start(null);
                Notify("Couldn’t read the current server status. Refresh and check Logs.", true);
                return;
            }
            if (!completed && !state.Owner && current.Owner)
                failure = "Password saved. Starting the server failed. Choose Start server to retry.";
            state = current;
            Navigate(target);
            Notify(completed ? success : failure, !completed);
        }

        private static Version VersionOf(string version)
        {
            if (!version.Contains(".")) version += ".0";
            return new Version(version);
        }

        private void Updates(string available)
        {
            body.Children.Clear();
            Heading("Updates", "The Windows installer includes the server and its face engine.");
            Section("Installed versions");
            var list = new StackPanel();
            list.Children.Add(Pair(Label("Kodi X-Ray Server", 16, White, true), Label(state.Server, 16, Accent)));
            list.Children.Add(new Border { BorderBrush = Color("#304554"), BorderThickness = new Thickness(0, 1, 0, 0),
                Margin = new Thickness(0, 16, 0, 16) });
            list.Children.Add(Pair(Label("External engine", 16, White, true), Label(state.Engine, 16, Accent)));
            body.Children.Add(Card(list));
            if (available == null)
            {
                Actions(ActionButton("Check for Updates", CheckUpdates, true));
                Hint("Checks the latest Windows release on GitHub.");
            }
            else
            {
                Section("Server " + available + " available");
                Hint("The window will close during installation and reopen afterwards. Your settings and linked devices will be kept.");
                Actions(ActionButton("Install update", InstallUpdate, true), ActionButton("Later", () => Navigate("Updates")));
            }
        }

        private async void CheckUpdates()
        {
            if (busy) return;
            int request = ++generation;
            Notify("Checking for updates…");
            body.IsEnabled = false;
            try
            {
                string release = await Task.Run(() => server.Latest());
                if (closed || generation != request) return;
                if (VersionOf(release) > VersionOf(state.Server))
                {
                    Notify(null);
                    Updates(release);
                }
                else Notify("Kodi X-Ray Server is up to date.");
            }
            catch { if (!closed && generation == request) Notify("Couldn’t check for updates. Try again later.", true); }
            finally { if (!closed && generation == request) body.IsEnabled = true; }
        }

        private void InstallUpdate()
        {
            try
            {
                server.Execute("update", null);
                window.Close();
            }
            catch { Notify("Couldn’t start the update. Check the installation and try again.", true); }
        }

        private void Logs()
        {
            Heading("Logs", "The latest 150 lines from this PC. Private details are filtered.");
            Actions(ActionButton("Server", () => { controlLog = false; Navigate("Logs"); }, !controlLog),
                    ActionButton("Installation", () => { controlLog = true; Navigate("Logs"); }, controlLog),
                    ActionButton("Refresh", () => Navigate("Logs")));
            var output = new TextBox {
                IsReadOnly = true, IsReadOnlyCaretVisible = true, TextWrapping = TextWrapping.Wrap,
                VerticalScrollBarVisibility = ScrollBarVisibility.Auto, Height = 306, FontFamily = new FontFamily("Consolas"),
                FontSize = 13, Padding = new Thickness(10), Foreground = Color("#D9EAF4"),
                BorderThickness = new Thickness(0), Background = Brushes.Transparent, CaretBrush = Brushes.White
            };
            try { output.Text = server.ReadLog(controlLog); }
            catch { output.Text = "Couldn’t read this log."; }
            body.Children.Add(Card(output, 5));
            output.Loaded += delegate { output.ScrollToEnd(); };
        }
    }
}
