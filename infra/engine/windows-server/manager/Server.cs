using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.NetworkInformation;
using System.Net.Sockets;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Web.Script.Serialization;
using Microsoft.Win32;

namespace KodiXRay
{
    internal sealed class Device
    {
        internal string Id, Name, Address;
        internal DateTime? Last;
        internal bool Active(DateTime now, bool running)
        {
            return running && Last.HasValue && Last.Value <= now && now - Last.Value < TimeSpan.FromMinutes(2);
        }
        internal string Description(DateTime now, bool running)
        {
            if (Active(now, running)) return "Active";
            if (!Last.HasValue || Last.Value > now) return "No recent activity";
            TimeSpan age = now - Last.Value;
            if (age.TotalMinutes < 1) return "Last active just now";
            if (age.TotalHours < 1) return "Last active " + (int)age.TotalMinutes + "m ago";
            if (age.TotalDays < 1) return "Last active " + (int)age.TotalHours + "h ago";
            return "Last active " + Last.Value.ToLocalTime().ToString("d MMM yyyy");
        }
    }

    internal sealed class Snapshot
    {
        internal bool Owner, Running, StartAfterSetup, Tmdb;
        internal string Server, Engine, Address, Identity;
        internal List<Device> Devices = new List<Device>();
    }

    internal interface IServer
    {
        Snapshot Read();
        string ReadLog(bool control);
        string Latest();
        void Execute(string action, string input);
        void Rename(string id, string name);
        void Remove(string id);
    }

    internal sealed class WindowsServer : IServer
    {
        private readonly string app, data, folder;
        private static readonly Regex DeviceId = new Regex(@"\A[0-9a-f]{64}\z");
        private const string Uninstall = @"HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{5B7E0C4A-8F21-4D3B-9A6E-2C1F0D9E7A41}_is1";

        internal WindowsServer(string installation, string storage)
        {
            app = installation;
            data = storage;
            folder = Path.Combine(data, "private");
        }

        // Only read installed files. Refuse links before displaying elevated data.
        private static bool Exists(string path)
        {
            try
            {
                var attr = File.GetAttributes(path);
                if ((attr & FileAttributes.ReparsePoint) != 0) throw new IOException("Unexpected link.");
                return true;
            }
            catch (FileNotFoundException) { return false; }
            catch (DirectoryNotFoundException) { return false; }
        }

        private void CheckFolders()
        {
            if (!Exists(data) || !Exists(folder)) throw new IOException("Missing server data.");
        }

        private static string Address()
        {
            var addresses = NetworkInterface.GetAllNetworkInterfaces()
                .Where(n => n.OperationalStatus == OperationalStatus.Up && n.NetworkInterfaceType != NetworkInterfaceType.Loopback
                         && n.NetworkInterfaceType != NetworkInterfaceType.Tunnel)
                .Select(n => n.GetIPProperties())
                .OrderByDescending(p => p.GatewayAddresses.Any(g => g.Address.AddressFamily == AddressFamily.InterNetwork))
                .SelectMany(p => p.UnicastAddresses)
                .Where(a => a.Address.AddressFamily == AddressFamily.InterNetwork);
            foreach (var item in addresses)
            {
                byte[] b = item.Address.GetAddressBytes();
                if (b[0] == 10 || b[0] == 192 && b[1] == 168 || b[0] == 172 && b[1] >= 16 && b[1] <= 31)
                    return item.Address + ":8787";
            }
            return "";
        }

        // Query the TCP owner without connecting to the listener or waking the face engine.
        [DllImport("iphlpapi.dll")]
        private static extern uint GetExtendedTcpTable(IntPtr table, ref int size, bool sort,
                                                        int family, int type, uint reserved);

        private bool IsRunning()
        {
            string expected = Path.Combine(app, "xray-engine", "xray-engine.exe");
            const int ipv4 = 2, listenersWithPid = 3, rowSize = 24;
            int size = 0;
            GetExtendedTcpTable(IntPtr.Zero, ref size, false, ipv4, listenersWithPid, 0);
            if (size <= 0) throw new IOException();
            IntPtr table = IntPtr.Zero;
            try
            {
                for (int attempt = 0; ; attempt++)
                {
                    table = Marshal.AllocHGlobal(size);
                    uint status = GetExtendedTcpTable(table, ref size, false, ipv4, listenersWithPid, 0);
                    if (status == 0) break;
                    // A new listener may have appeared after the size query.
                    if (status != 122 || attempt == 3 || size <= 0) throw new IOException();
                    Marshal.FreeHGlobal(table);
                    table = IntPtr.Zero;
                }
                int rows = Marshal.ReadInt32(table);
                for (int i = 0; i < rows; i++)
                {
                    int offset = 4 + i * rowSize;
                    if (Marshal.ReadInt32(table, offset + 4) != 0 ||
                        Marshal.ReadByte(table, offset + 8) * 256 + Marshal.ReadByte(table, offset + 9) != 8787) continue;
                    try
                    {
                        using (var process = Process.GetProcessById(Marshal.ReadInt32(table, offset + 20)))
                            if (String.Equals(process.MainModule.FileName, expected, StringComparison.OrdinalIgnoreCase)) return true;
                    }
                    catch (ArgumentException) { } // Process exited between samples.
                    catch (InvalidOperationException) { }
                    catch (System.ComponentModel.Win32Exception) { }
                }
                return false;
            }
            finally { Marshal.FreeHGlobal(table); }
        }

        internal static string Fingerprint(string path)
        {
            if (!Exists(path)) return "";
            var match = Regex.Match(File.ReadAllText(path), @"-----BEGIN CERTIFICATE-----([A-Za-z0-9+/=\s]+)-----END CERTIFICATE-----");
            if (!match.Success) return "";
            using (var sha = SHA256.Create())
                return BitConverter.ToString(sha.ComputeHash(Convert.FromBase64String(match.Groups[1].Value)))
                    .Replace("-", "").ToLowerInvariant();
        }

        internal List<Device> ReadDevices()
        {
            CheckFolders();
            var devices = new List<Device>();
            string linked = Path.Combine(folder, "linked-devices");
            string activity = Path.Combine(folder, "device-activity");
            if (!Exists(linked)) return devices;
            bool hasActivity = Exists(activity);
            var json = new JavaScriptSerializer { MaxJsonLength = 2048, RecursionLimit = 5 };
            foreach (string file in Directory.EnumerateFiles(linked))
            {
                string id = Path.GetFileName(file);
                if (!DeviceId.IsMatch(id) || !Exists(file) || new FileInfo(file).Length > 2048) continue;
                try
                {
                    var item = json.Deserialize<Dictionary<string, object>>(File.ReadAllText(file));
                    if (item == null || !item.ContainsKey("version") || !Object.Equals(item["version"], 1)
                            || !item.ContainsKey("name") || !(item["name"] is string)) continue;
                    string name = Regex.Replace((string)item["name"], @"[\p{Cc}\p{Cf}]+", " ").Trim();
                    var device = new Device { Id = id, Name = name.Length == 0 ? "Kodi" : name };
                    string marker = Path.Combine(activity, id);
                    if (hasActivity && Exists(marker))
                    {
                        var stamp = File.GetLastWriteTimeUtc(marker);
                        if (stamp > DateTime.FromFileTimeUtc(0)) device.Last = stamp;
                        try
                        {
                            IPAddress peer;
                            using (var stream = new FileStream(marker, FileMode.Open, FileAccess.Read,
                                                               FileShare.ReadWrite | FileShare.Delete))
                            using (var reader = new StreamReader(stream))
                                if (stream.Length <= 64 && IPAddress.TryParse(reader.ReadToEnd(), out peer))
                                    device.Address = peer.ToString();
                        }
                        catch (IOException) { } // A live engine may be updating its timestamp.
                    }
                    devices.Add(device);
                }
                catch (FileNotFoundException) { }
                catch (ArgumentException) { }
                catch (InvalidOperationException) { }
            }
            return devices.OrderByDescending(v => v.Last).ThenBy(v => v.Name).ToList();
        }

        public Snapshot Read()
        {
            CheckFolders();
            var result = new Snapshot();
            result.Server = Convert.ToString(Registry.GetValue(Uninstall, "DisplayVersion", "")) ?? "";
            string release = Path.Combine(app, "xray-engine", "server-engine-release.txt");
            result.Engine = Exists(release) ? File.ReadAllText(release).Trim().Replace("engine-v", "") : "";
            result.Owner = Exists(Path.Combine(folder, "server-admin.json"));
            result.StartAfterSetup = Exists(Path.Combine(folder, "start-after-setup"));
            string tmdb = Path.Combine(folder, "tmdb.key");
            result.Tmdb = Exists(tmdb) && new FileInfo(tmdb).Length > 0;
            result.Running = IsRunning();
            result.Address = Address();
            result.Identity = Fingerprint(Path.Combine(folder, "server-identity.pem"));
            result.Devices = ReadDevices();
            return result;
        }

        public void Rename(string id, string name)
        {
            if (!DeviceId.IsMatch(id) || String.IsNullOrWhiteSpace(name) || name.Length > 60 ||
                Regex.IsMatch(name, @"[\p{Cc}\p{Cf}]")) throw new ArgumentException();
            CheckFolders();
            string linked = Path.Combine(folder, "linked-devices");
            string path = Path.Combine(linked, id);
            if (!Exists(linked) || !Exists(path) || new FileInfo(path).Length > 2048)
                throw new IOException("Missing or invalid device.");
            var json = new JavaScriptSerializer { MaxJsonLength = 2048, RecursionLimit = 5 };
            var item = json.Deserialize<Dictionary<string, object>>(File.ReadAllText(path));
            if (item == null || !item.ContainsKey("version") || !Object.Equals(item["version"], 1)
                || !item.ContainsKey("name") || !(item["name"] is string))
                throw new IOException("Invalid device record.");
            item["name"] = name.Trim();
            byte[] bytes = new UTF8Encoding(false, true).GetBytes(json.Serialize(item));
            if (bytes.Length > 2048) throw new IOException("Device record too long.");
            // Stage outside the grants directory. Replace requires an existing
            // destination so a simultaneous revocation cannot be undone.
            string temp = Path.Combine(folder, "rename-" + Guid.NewGuid().ToString("N") + ".tmp");
            try
            {
                using (var output = new FileStream(temp, FileMode.CreateNew, FileAccess.Write, FileShare.None))
                    output.Write(bytes, 0, bytes.Length);
                File.Replace(temp, path, null);
            }
            finally { File.Delete(temp); }
        }

        public void Remove(string id)
        {
            if (!DeviceId.IsMatch(id)) throw new ArgumentException();
            CheckFolders();
            string linked = Path.Combine(folder, "linked-devices");
            if (!Exists(linked)) return;
            string path = Path.Combine(linked, id);
            if (Exists(path)) File.Delete(path);
            string activity = Path.Combine(folder, "device-activity");
            string marker = Path.Combine(activity, id);
            // Revocation succeeded. Marker cleanup must not change the result.
            try { if (Exists(activity) && Exists(marker)) File.Delete(marker); }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
        }

        internal static string Redact(string line)
        {
            if (Regex.IsMatch(line, @"(?i)bearer|xrd1_|password|secret|api[_ -]?key|token|authorization|cookie|[a-z]+://|[A-Za-z0-9_-]{32,}"))
                return "[Private details hidden]";
            return line;
        }

        public string ReadLog(bool control)
        {
            CheckFolders();
            string path = Path.Combine(data, control ? "control.log" : "server.log");
            if (!Exists(path)) return "No log entries yet.";
            var lines = new Queue<string>();
            using (var file = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
            {
                if (file.Length > 65536) file.Seek(-65536, SeekOrigin.End);
                using (var reader = new StreamReader(file, Encoding.UTF8, true))
                {
                    if (file.Position != 0) reader.ReadLine();
                    string line;
                    while ((line = reader.ReadLine()) != null)
                    {
                        lines.Enqueue(Redact(line));
                        if (lines.Count > 150) lines.Dequeue();
                    }
                }
            }
            return String.Join(Environment.NewLine, lines);
        }

        public string Latest()
        {
            // A bare Framework executable can default to TLS 1.0 on older hosts.
            if (ServicePointManager.SecurityProtocol != SecurityProtocolType.SystemDefault)
                ServicePointManager.SecurityProtocol = SecurityProtocolType.Tls12;
            var request = (HttpWebRequest)WebRequest.Create("https://api.github.com/repos/TheGed/kodi-xray/releases/latest");
            request.UserAgent = "Kodi-X-Ray-Server";
            request.Timeout = request.ReadWriteTimeout = 15000;
            using (var response = request.GetResponse())
            using (var reader = new StreamReader(response.GetResponseStream()))
            {
                var release = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(reader.ReadToEnd());
                var tag = Convert.ToString(release["tag_name"]);
                if (!Regex.IsMatch(tag, @"\Aserver-v[0-9]+(\.[0-9]+){0,2}\z")) throw new InvalidDataException();
                return tag.Substring(8);
            }
        }

        public void Execute(string action, string input)
        {
            if (action != "start" && action != "stop" && action != "update" && action != "password" && action != "tmdb")
                throw new ArgumentException();
            string script = Path.Combine(app, "server.ps1");
            if (!Exists(script)) throw new FileNotFoundException();
            var start = new ProcessStartInfo {
                FileName = Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe"),
                WorkingDirectory = app,
                Arguments = "-NoLogo -NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File \"" +
                            script + "\" " + action + " -Quiet",
                CreateNoWindow = true, UseShellExecute = false, WindowStyle = ProcessWindowStyle.Hidden,
                RedirectStandardInput = action == "password" || action == "tmdb"
            };
            if (action == "update")
                using (var current = Process.GetCurrentProcess()) start.Arguments += " -WaitForManagerPid " + current.Id;
            using (var process = Process.Start(start))
            {
                if (action == "update") return;
                if (start.RedirectStandardInput)
                {
                    byte[] bytes = Encoding.UTF8.GetBytes(input);
                    try
                    {
                        using (var inputStream = process.StandardInput.BaseStream)
                        {
                            byte[] encoded = Encoding.ASCII.GetBytes(Convert.ToBase64String(bytes) + "\n");
                            try { inputStream.Write(encoded, 0, encoded.Length); }
                            finally { Array.Clear(encoded, 0, encoded.Length); }
                        }
                    }
                    finally { Array.Clear(bytes, 0, bytes.Length); }
                }
                process.WaitForExit();
                if (process.ExitCode != 0) throw new IOException("Server operation failed.");
            }
        }
    }
}
