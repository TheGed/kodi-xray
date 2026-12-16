using System;
using System.Diagnostics;
using System.Linq;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Interop;
using System.Windows.Input;
using System.Windows.Markup;
using System.Windows.Media;
using System.Windows.Threading;

namespace KodiXRay
{
    internal sealed partial class Manager
    {
        private readonly IServer server;
        private readonly Window window;
        private readonly StackPanel body;
        private readonly DispatcherTimer timer = new DispatcherTimer();
        private Snapshot state;
        private string page, lastView;
        private bool busy, refreshing, closed, controlLog;
        private int generation;
        private Action cancelEdit;
        private const string Muted = "#B6C9D8", Accent = "#8FD8ED", Mint = "#8EDACC", White = "#EEF6FC";

        private static Brush Color(string value)
        {
            var brush = (SolidColorBrush)new BrushConverter().ConvertFromString(value);
            brush.Freeze();
            return brush;
        }

        internal Manager(IServer backend)
        {
            server = backend;
            using (var stream = Assembly.GetExecutingAssembly().GetManifestResourceStream("Manager.xaml"))
                window = (Window)XamlReader.Load(stream);
            body = Find<StackPanel>("Body");
            foreach (RadioButton tab in Find<StackPanel>("Menu").Children)
            {
                tab.Checked += delegate(object sender, RoutedEventArgs e) { Navigate(((RadioButton)sender).Name); };
                tab.Click += delegate(object sender, RoutedEventArgs e) {
                    var name = ((RadioButton)sender).Name;
                    if (page != name) Navigate(name);
                };
            }
            window.SourceInitialized += delegate {
                int dark = 1;
                var handle = new WindowInteropHelper(window).Handle;
                if (DwmSetWindowAttribute(handle, 20, ref dark, sizeof(int)) != 0)
                    DwmSetWindowAttribute(handle, 19, ref dark, sizeof(int));
            };
            window.Closed += delegate { closed = true; timer.Stop(); };
            timer.Interval = TimeSpan.FromSeconds(5);
            timer.Tick += delegate { Refresh(); };
        }

        [DllImport("dwmapi.dll")]
        private static extern int DwmSetWindowAttribute(IntPtr hwnd, int attribute, ref int value, int size);

        internal Window Window { get { return window; } }
        private T Find<T>(string id) where T : FrameworkElement { return (T)window.FindName(id); }

        internal void Start(string notice)
        {
            try
            {
                state = server.Read();
                Find<TextBlock>("Versions").Text = "Server " + state.Server + "    ·    Engine " + state.Engine;
                Navigate(state.Owner ? "Overview" : "Setup");
                if (!String.IsNullOrEmpty(notice)) Notify(notice, notice.Contains("failed"));
                timer.Start();
            }
            catch
            {
                Find<Border>("Sidebar").Visibility = Visibility.Collapsed;
                body.Children.Clear();
                Heading("Server unavailable", "Couldn’t read the installed server. Check the installation and try again.");
                body.Children.Add(Left(ActionButton("Retry", () => Start(null), true)));
            }
        }

        private async void Refresh()
        {
            if (closed || busy || refreshing || cancelEdit != null || page != "Overview") return;
            int request = generation;
            refreshing = true;
            try
            {
                var latest = await Task.Run(() => server.Read());
                if (closed || busy || request != generation) return;
                state = latest;
                if (!state.Owner) Navigate("Setup");
                else if (ViewKey() != lastView) Overview();
            }
            catch { if (!closed && request == generation) Notify("Couldn’t refresh the server status.", true); }
            finally { refreshing = false; }
        }

        private string ViewKey()
        {
            var now = DateTime.UtcNow;
            return state.Running + "|" + state.Address + "|" + String.Join("|", state.Devices.Select(
                d => d.Id + d.Name + d.Address + d.Description(now, state.Running)));
        }

        private void Notify(string message, bool error = false)
        {
            var banner = Find<Border>("Banner");
            banner.Visibility = String.IsNullOrEmpty(message) ? Visibility.Collapsed : Visibility.Visible;
            banner.Background = Color(error ? "#522F38" : "#234552");
            Find<TextBlock>("Message").Text = message;
        }

        internal void Navigate(string target)
        {
            if (busy) return;
            if (state != null && !state.Owner) target = "Setup";
            bool first = target == "Setup";
            Find<Border>("Sidebar").Visibility = first ? Visibility.Collapsed : Visibility.Visible;
            var main = Find<DockPanel>("Main");
            main.Margin = new Thickness(first ? 0 : 28, 0, 0, 0);
            main.MaxWidth = first ? 498 : Double.PositiveInfinity;
            if (!first)
            {
                var selected = Find<RadioButton>(target == "Password" || target == "Tmdb" ? "Access" : target);
                if (selected.IsChecked != true) { selected.IsChecked = true; return; }
            }
            generation++;
            cancelEdit = null;
            page = target;
            body.IsEnabled = true;
            Find<ScrollViewer>("Scroller").ScrollToTop();
            body.Children.Clear();
            Notify(null);
            switch (page)
            {
                case "Overview": Overview(); Refresh(); break;
                case "Setup": case "Password": case "Tmdb": Credentials(); break;
                case "Access": Access(); break;
                case "Updates": Updates(null); break;
                case "Logs": Logs(); break;
            }
        }

        private static TextBlock Label(string text, double size = 15, string color = White, bool bold = false)
        {
            return new TextBlock { Text = text, FontSize = size, Foreground = Color(color),
                FontWeight = bold ? FontWeights.SemiBold : FontWeights.Normal, VerticalAlignment = VerticalAlignment.Center };
        }

        private static Button ActionButton(string label, Action action, bool primary = false)
        {
            var button = new Button { Content = label };
            if (primary)
            {
                button.Background = Color("#0B7293");
                button.BorderBrush = Color("#239EC3");
            }
            button.Click += delegate { action(); };
            return button;
        }

        private static T Left<T>(T control) where T : FrameworkElement
        {
            control.HorizontalAlignment = HorizontalAlignment.Left;
            return control;
        }

        private static DockPanel Pair(UIElement left, FrameworkElement right = null)
        {
            var panel = new DockPanel();
            if (right != null)
            {
                right.VerticalAlignment = VerticalAlignment.Center;
                right.Margin = new Thickness(12, 0, 0, 0);
                DockPanel.SetDock(right, Dock.Right);
                panel.Children.Add(right);
            }
            panel.Children.Add(left);
            return panel;
        }

        private static StackPanel TitleDetail(string title, string detail, double size)
        {
            var stack = new StackPanel();
            stack.Children.Add(Label(title, size, White, true));
            if (!String.IsNullOrEmpty(detail))
            {
                var description = Label(detail, size > 20 ? 15 : 14, Muted);
                description.Margin = new Thickness(0, 5, 0, 0);
                stack.Children.Add(description);
            }
            return stack;
        }

        private void Heading(string title, string detail, Button action = null)
        {
            var head = Pair(TitleDetail(title, detail, 28), action);
            head.Margin = new Thickness(0, 22, 0, 0);
            body.Children.Add(head);
        }

        private void Section(string title, FrameworkElement right = null)
        {
            var line = Pair(Label(title, 16, Accent, true), right);
            line.Margin = page == "Overview" ? new Thickness(0, 24, 0, 12) : new Thickness(0, 16, 0, 8);
            body.Children.Add(line);
        }

        private static Border Card(UIElement child, int padding = 20)
        {
            return new Border { Child = child, Background = Color("#192C3B"), CornerRadius = new CornerRadius(9),
                                Padding = new Thickness(padding), MinHeight = padding == 0 ? 0 : 72 };
        }

        private void Hint(string text)
        {
            var hint = Label(text, 13, "#A6BFD0");
            hint.Margin = new Thickness(0, 12, 0, 0);
            body.Children.Add(hint);
        }

        private static StackPanel Badge(string text, bool active)
        {
            string color = active ? Mint : Muted;
            var badge = new StackPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
            badge.Children.Add(new System.Windows.Shapes.Ellipse { Width = 8, Height = 8,
                Fill = Color(active ? "#70DAC3" : "#7E97AB"), Margin = new Thickness(0, 0, 9, 0) });
            badge.Children.Add(Label(text, 14, color));
            return badge;
        }

        private void EditName(Grid row, Device item, TextBlock name, Button pencil, Button remove)
        {
            if (cancelEdit != null) cancelEdit();
            generation++;
            Notify(null);
            foreach (UIElement child in row.Children) child.Visibility = Visibility.Collapsed;
            var input = new TextBox {
                Text = item.Name, MaxLength = 60, FontSize = 16, Foreground = Color(White),
                CaretBrush = Brushes.White, Background = Color("#101F2C"), Padding = new Thickness(10, 0, 10, 0),
                VerticalContentAlignment = VerticalAlignment.Center, BorderThickness = new Thickness(0)
            };
            AutomationProperties.SetName(input, "Device name");
            var border = new Border { Child = input, CornerRadius = new CornerRadius(6),
                Background = Color("#101F2C"), BorderBrush = Color("#54CDEB"), BorderThickness = new Thickness(1),
                Height = 40, Padding = new Thickness(3) };
            var editor = new DockPanel();
            Grid.SetColumnSpan(editor, 3);
            Action cancel = delegate {
                row.Children.Remove(editor);
                foreach (UIElement child in row.Children) child.Visibility = Visibility.Visible;
                cancelEdit = null;
                Notify(null);
                pencil.Focus();
            };
            cancelEdit = cancel;
            Action save = async delegate {
                if (busy) return;
                string value = input.Text.Trim();
                if (value.Length == 0 || value.Length > 60 || Regex.IsMatch(value, @"[\p{Cc}\p{Cf}]"))
                {
                    Notify("Enter a device name of 1 to 60 characters.", true);
                    input.Focus();
                    return;
                }
                if (value == item.Name) { cancel(); return; }
                busy = true;
                editor.IsEnabled = false;
                Find<Grid>("Shell").IsEnabled = false;
                try
                {
                    await Task.Run(() => server.Rename(item.Id, value));
                    if (closed) return;
                    item.Name = value;
                    name.Text = value;
                    name.ToolTip = value;
                    AutomationProperties.SetName(pencil, "Rename " + value);
                    AutomationProperties.SetName(remove, "Remove " + value);
                    lastView = ViewKey();
                    cancel();
                }
                catch { if (!closed) Notify("Couldn’t save the device name.", true); }
                finally
                {
                    busy = false;
                    editor.IsEnabled = true;
                    Find<Grid>("Shell").IsEnabled = true;
                    if (!closed && cancelEdit == null) pencil.Focus();
                }
            };
            var saveButton = ActionButton("Save", save, true);
            var cancelButton = ActionButton("Cancel", cancel);
            foreach (var button in new[]{cancelButton, saveButton})
            {
                button.Margin = new Thickness(8, 0, 0, 0);
                DockPanel.SetDock(button, Dock.Right);
                editor.Children.Add(button);
            }
            editor.Children.Add(border);
            editor.PreviewKeyDown += delegate(object sender, KeyEventArgs e) {
                if (e.Key == Key.Escape) { e.Handled = true; cancel(); }
                else if (e.Key == Key.Enter && input.IsKeyboardFocused) { e.Handled = true; save(); }
            };
            row.Children.Add(editor);
            input.Focus();
            input.SelectAll();
        }

        private void Overview()
        {
            lastView = ViewKey();
            body.Children.Clear();
            Heading(state.Running ? "Server running" : "Server stopped",
                state.Running ? "Starts automatically with Windows." : "Start the server to accept Kodi requests.",
                state.Running ? ActionButton("Stop server", () => Confirm("Stop the server?",
                    "Kodi devices will disconnect. Startup stays off until you start the server again.",
                    "Stop server", () => Apply("stop", null, "Server stopped."))) :
                    ActionButton("Start server", () => Apply("start", null, "Server started."), true));
            Section("Server address");
            if (String.IsNullOrEmpty(state.Address))
                body.Children.Add(Card(Label("Connect this PC to a home network to see its address.", 15, Muted)));
            else
                body.Children.Add(Card(Pair(Label(state.Address, 19, White, true),
                                           ActionButton("Copy address", () => Copy(state.Address), true)), 16));
            DateTime now = DateTime.UtcNow;
            int active = state.Devices.Count(d => d.Active(now, state.Running));
            Section("Kodi devices", Badge(active + " active · " + state.Devices.Count + " linked", active > 0));
            if (state.Devices.Count == 0)
            {
                body.Children.Add(Card(TitleDetail("No devices linked", "In Kodi X-Ray, choose External engine and enter the server address.", 16)));
            }
            else
            {
                var devices = new StackPanel();
                foreach (Device entry in state.Devices)
                {
                    var item = entry;
                    bool recent = item.Active(now, state.Running);
                    var status = Badge(item.Description(now, state.Running), recent);
                    if (item.Last.HasValue) status.ToolTip = item.Last.Value.ToLocalTime().ToString("F");
                    var icon = new System.Windows.Shapes.Path {
                        Data = Geometry.Parse("M2,3 L22,3 Q24,3 24,5 V16 Q24,18 22,18 H2 Q0,18 0,16 V5 Q0,3 2,3 M12,18 V22 M6,22 H18"),
                        Width = 23, Height = 25, Stretch = Stretch.Uniform, Stroke = Color(Accent), StrokeThickness = 1.6,
                        VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(0, 0, 16, 0)
                    };
                    var name = Label(item.Name, 16, White, true);
                    name.TextWrapping = TextWrapping.NoWrap;
                    name.TextTrimming = TextTrimming.CharacterEllipsis;
                    name.ToolTip = item.Name;
                    var identity = new DockPanel();
                    identity.Children.Add(icon);
                    var row = new Grid();
                    var pencil = new Button {
                        Content = "\uE70F", FontFamily = new FontFamily("Segoe MDL2 Assets"),
                        ToolTip = "Rename device", FontSize = 15, FontWeight = FontWeights.Normal,
                        Width = 32, Height = 34, MinHeight = 34, Padding = new Thickness(0),
                        Margin = new Thickness(4, 0, 8, 0), Foreground = Color(Accent),
                        Background = Brushes.Transparent, BorderBrush = Brushes.Transparent
                    };
                    AutomationProperties.SetName(pencil, "Rename " + item.Name);
                    var caption = new Grid { HorizontalAlignment = HorizontalAlignment.Left };
                    caption.ColumnDefinitions.Add(new ColumnDefinition());
                    caption.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
                    Grid.SetColumn(pencil, 1);
                    caption.Children.Add(name);
                    caption.Children.Add(pencil);
                    var details = new StackPanel { VerticalAlignment = VerticalAlignment.Center };
                    details.Children.Add(caption);
                    if (!String.IsNullOrEmpty(item.Address))
                    {
                        var address = Label(item.Address, 14, Muted);
                        address.TextWrapping = TextWrapping.NoWrap;
                        address.TextTrimming = TextTrimming.CharacterEllipsis;
                        address.ToolTip = item.Address;
                        address.Margin = new Thickness(0, -4, 0, 0);
                        details.Children.Add(address);
                    }
                    identity.Children.Add(details);
                    row.ColumnDefinitions.Add(new ColumnDefinition());
                    row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(176) });
                    row.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
                    var remove = ActionButton("Remove", () => Confirm("Remove this device?",
                        item.Name + " will need approval to connect again.", "Remove device",
                        () => Run(() => server.Remove(item.Id), "Device removed.", "Couldn’t remove this device.", "Overview")));
                    pencil.Click += delegate { EditName(row, item, name, pencil, remove); };
                    AutomationProperties.SetName(remove, "Remove " + item.Name);
                    Grid.SetColumn(status, 1);
                    Grid.SetColumn(remove, 2);
                    row.Children.Add(identity);
                    row.Children.Add(status);
                    row.Children.Add(remove);
                    devices.Children.Add(new Border { Child = row, MinHeight = 74, Padding = new Thickness(18, 10, 18, 10),
                        BorderBrush = Color("#304554"), BorderThickness = new Thickness(0, devices.Children.Count == 0 ? 0 : 1, 0, 0) });
                }
                body.Children.Add(Card(devices, 0));
                Hint("Active means Kodi contacted this server in the last two minutes.");
            }
            Hint("Closing this window leaves the server " + (state.Running ? "running." : "stopped."));
        }

        private void Copy(string text)
        {
            try { Clipboard.SetText(text); Notify("Copied."); }
            catch (ExternalException) { Notify("Clipboard unavailable. Try again.", true); }
        }

        private void Confirm(string title, string detail, string yes, Action accept)
        {
            string back = page;
            cancelEdit = null;
            page = "Confirm";
            generation++;
            body.Children.Clear();
            Notify(null);
            Heading(title, detail);
            Actions(ActionButton(yes, accept, true), ActionButton("Cancel", () => Navigate(back)));
            Find<ScrollViewer>("Scroller").ScrollToTop();
        }

        private void Actions(params Button[] buttons)
        {
            var actions = new WrapPanel { Margin = new Thickness(0, 22, 0, 0) };
            foreach (Button button in buttons)
            {
                button.Margin = new Thickness(0, 0, 10, 8);
                actions.Children.Add(button);
            }
            body.Children.Add(actions);
        }

        private void Access()
        {
            Heading("Access", "Manage the password and TMDb settings for this server.");
            Section("Server password");
            body.Children.Add(Card(Pair(TitleDetail("Password set", "Approved devices stay linked after a reset.", 16),
                ActionButton("Reset password", () => Navigate("Password"))), 15));
            Section("TMDb");
            body.Children.Add(Card(Pair(TitleDetail(state.Tmdb ? "API key or token saved" : "API key or token required",
                "Used to look up cast lists and photos.", 16), ActionButton(state.Tmdb ? "Change" : "Add key", () => Navigate("Tmdb"))), 15));
            Section("Server identity");
            if (String.IsNullOrEmpty(state.Identity)) Hint("Start the server to see its certificate fingerprint.");
            else
            {
                var fingerprint = Label(state.Identity.Insert(32, Environment.NewLine), 14, White);
                fingerprint.FontFamily = new FontFamily("Consolas");
                body.Children.Add(Card(Pair(fingerprint, ActionButton("Copy", () => Copy(state.Identity))), 15));
                Hint("Compare this SHA-256 fingerprint with the one shown in Kodi.");
            }
        }

        private PasswordBox Field(string text)
        {
            body.Children.Add(Label(text));
            var box = new PasswordBox();
            AutomationProperties.SetName(box, text);
            body.Children.Add(box);
            return box;
        }

        private void Credentials()
        {
            bool first = page == "Setup";
            bool tmdb = page == "Tmdb";
            Heading(tmdb ? "TMDb" : first ? "Set up your server" : "Reset password",
                tmdb ? "Enter your TMDb API key or Read Access Token. The server restarts if it’s running." :
                first ? "Choose a server password to approve Kodi devices on your home network." :
                "This signs out browser sessions. Your Kodi devices stay linked.");
            body.Children.Add(new Border { Height = 24 });
            var password = Field(tmdb ? "API key or token" : first ? "Server password" : "New server password");
            PasswordBox repeat = tmdb ? null : Field("Confirm password");
            var save = ActionButton(tmdb ? "Save" : first ? (state.StartAfterSetup ? "Save and start server" : "Save password") :
                "Reset password", delegate {
                    string value = password.Password;
                    if (tmdb) value = value.Trim();
                    if (String.IsNullOrWhiteSpace(value) || Encoding.UTF8.GetByteCount(value) > 1024)
                    { Notify(tmdb ? "Enter a TMDb API key or token." : "Enter a password of up to 1024 UTF-8 bytes.", true); return; }
                    if (tmdb && !Regex.IsMatch(value, @"\A[A-Za-z0-9_.=-]{12,1024}\z"))
                    { Notify("Check the format of your TMDb key or token.", true); return; }
                    if (!tmdb && value != repeat.Password)
                    { Notify("The passwords don’t match. Try again.", true); return; }
                    password.Clear();
                    if (repeat != null) repeat.Clear();
                    Apply(tmdb ? "tmdb" : "password", value, tmdb ? "TMDb settings saved." : first ? "Password saved." : "Password reset.");
                }, true);
            save.IsDefault = true;
            if (first) Actions(save);
            else Actions(save, ActionButton("Cancel", () => Navigate("Access")));
            if (first) Hint("You can change the password later in Access.");
            password.Focus();
        }
    }
}
