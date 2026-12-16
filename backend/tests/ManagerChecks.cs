using System;
using System.Collections.Generic;
using System.Linq;
using System.Windows;
using System.Windows.Controls;


using System.Windows.Threading;
using System.IO;
using System.Threading;
using KodiXRay;
class Mock : IServer {
    internal Snapshot Data = new Snapshot { Server="17", Engine="26", Running=true, Owner=true, Tmdb=true,
        Address="192.168.1.20:8787", Identity="3b088fb4a2fd0b10f68aa34ed2873a4ac6f3ee825d27be16507b76d42cb5f1be",
        Devices = new List<Device>{
            new Device {Id="1", Name="Living room TV",Address="192.168.1.42",Last=DateTime.UtcNow.AddSeconds(-20)},
            new Device {Id="2", Name="Bedroom",Address="192.168.1.57", Last=DateTime.UtcNow.AddHours(-2)}
        }
    };
    internal List<string> Calls = new List<string>();
    internal bool FailRead, FailUpdateCheck;
    internal string FailAction, LastInput, LatestVersion = "18";
    public Snapshot Read(){
        if (FailRead) throw new IOException();
        // The installed server returns a new snapshot, never a live reference.
        return new Snapshot{ Owner=Data.Owner, Running=Data.Running, StartAfterSetup=Data.StartAfterSetup,
            Tmdb=Data.Tmdb, Server=Data.Server, Engine=Data.Engine, Address=Data.Address, Identity=Data.Identity,
            Devices=Data.Devices.Select(d=>new Device{Id=d.Id,Name=d.Name,Address=d.Address,Last=d.Last}).ToList() };
    }
    public void Execute(string action,string input) {
        Calls.Add(action);
        if (action == FailAction) throw new IOException("private input: " + input);
        LastInput = input;
        if (action == "tmdb") Data.Tmdb = true;
        if(action=="start"){Data.Running=true;Data.StartAfterSetup=false;}
        if(action=="stop")Data.Running=false;
        if(action=="password")Data.Owner=true;
    }
    public string ReadLog(bool control){ return control ? "Installing" : "Server ready"; }
    public string Latest(){
        if (FailUpdateCheck) throw new IOException();
        return LatestVersion;
    }
    public void Rename(string id,string name){Data.Devices.Single(d=>d.Id==id).Name=name;}
    public void Remove(string id){Data.Devices.RemoveAll(d=>d.Id==id);}
}
class ManagerChecks {
    static FrameworkElement root;
    static Manager manager;
    static Mock fake;
    static void Check(bool ok,string what){ if(!ok) throw new Exception(what); }
    static void Pump(int duration=50){
        var stop=DateTime.UtcNow.AddMilliseconds(duration);
        do { Dispatcher.CurrentDispatcher.Invoke(()=>{},DispatcherPriority.ApplicationIdle);Thread.Sleep(5); }while(DateTime.UtcNow<stop);
    }
    static IEnumerable<DependencyObject> Tree(DependencyObject parent){
        foreach(object obj in LogicalTreeHelper.GetChildren(parent)){
            var item=obj as DependencyObject;
            if(item!=null) {yield return item;foreach(var child in Tree(item))yield return child;}
        }
    }
    static string Message(){
        return ((TextBlock)manager.Window.FindName("Message")).Text;
    }
    static void Fill(params string[] values){
        var fields = Tree(root).OfType<PasswordBox>().ToList();
        Check(fields.Count == values.Length, "field count");
        for (int i=0; i<values.Length; i++) fields[i].Password = values[i];
    }
    static void Click(string text){
        var button=Tree(root).OfType<Button>().First(x=>(string)x.Content==text);
        button.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        Pump(160);
    }
    static void Init(bool owner){
        fake=new Mock();
        if(!owner){fake.Data.Owner=false;fake.Data.StartAfterSetup=true;fake.Data.Running=false;fake.Data.Devices.Clear();}
        manager = new Manager(fake);
        root=(FrameworkElement)manager.Window.Content;
        manager.Start(null);
        root.Measure(new Size(830, 620));
        root.Arrange(new Rect(0, 0, 830, 620));
        root.UpdateLayout();
        Pump();
    }
    static void TestActions(){
        Init(true);
        fake.Data.Devices[0].Name = fake.Data.Devices[1].Name = "Kodi";
        fake.Data.Devices.Add(new Device{ Id="3", Name=new string('Z',60) });
        manager.Navigate("Overview");
        Pump();
        root.Measure(new Size(720,480));
        root.Arrange(new Rect(0,0,720,480));
        root.UpdateLayout();
        var names = Tree(root).OfType<TextBlock>().Where(x=>x.Text=="Kodi").ToList();
        Check(Tree(root).OfType<TextBlock>().Any(t=>t.Text=="192.168.1.42"), "device address");
        Check(names.Count == 2, "same name, two rows");
        var longName = Tree(root).OfType<TextBlock>().Single(x=>x.Text==new string('Z',60));
        Check(longName.ActualWidth > 0 && longName.TextTrimming==TextTrimming.CharacterEllipsis
            && (string)longName.ToolTip == longName.Text, "long name");
        Click("\uE70F");
        var editor = Tree(root).OfType<TextBox>().Single();
        editor.Text="  "; Click("Save");
        Check(fake.Data.Devices[0].Name=="Kodi" && Message().Contains("device name"),"blank name");
        Click("Cancel");
        Click("\uE70F");
        editor = Tree(root).OfType<TextBox>().Single();
        editor.Text="  Salon TV  "; Click("Save");
        Check(fake.Data.Devices[0].Name=="Salon TV" && fake.Data.Devices[1].Name=="Kodi", "rename by id");
        Check(!Tree(root).OfType<TextBox>().Any() && String.IsNullOrEmpty(Message()), "inline rename");
        Click("Remove"); Click("Cancel");
        Check(fake.Data.Devices.Count == 3, "cancel removal");
        Click("Remove"); Click("Remove device");
        Check(fake.Data.Devices.Select(d=>d.Id).SequenceEqual(new[]{"2","3"}), "remove by id");

        manager.Navigate("Access");
        Click("Reset password");
        Fill(" ", " "); Click("Reset password");
        Fill(new string('a',1025), new string('a',1025)); Click("Reset password");
        Check(fake.Calls.Count == 0, "invalid resets");
        fake.FailAction = "password";
        Fill("test-only", "test-only"); Click("Reset password");
        Check(Message().Contains("save") && !Message().Contains("test-only"), "reset failure");
        fake.FailAction = null;
        Click("Reset password"); Fill("test-only", "test-only"); Click("Reset password");
        Check(Message()=="Password reset." && fake.LastInput=="test-only" && fake.Data.Devices.Count==2, "reset");
        fake.Data.Tmdb=false;
        manager.Navigate("Overview"); Pump();
        manager.Navigate("Access");
        Click("Add key"); Fill("invalid"); Click("Save");
        Check(!fake.Data.Tmdb && Message().Contains("format"), "invalid key");
        Fill(" 123456789012 "); Click("Save");
        Check(fake.Data.Tmdb && fake.LastInput=="123456789012", "add key");
        Click("Change"); Fill("abcd01234567"); Click("Save");
        Check(fake.LastInput=="abcd01234567", "change key");

        manager.Navigate("Logs");
        Click("Installation"); Click("Refresh");
        Check(Tree(root).OfType<TextBox>().Single().Text=="Installing", "installation log");
        Click("Server");
        Check(Tree(root).OfType<TextBox>().Single().Text=="Server ready", "server log");
        manager.Navigate("Updates");
        fake.FailUpdateCheck=true; Click("Check for Updates");
        Check(Message().Contains("Try again"), "check failure");
        fake.FailUpdateCheck=false;
        fake.LatestVersion="17"; Click("Check for Updates");
        Check(Message().Contains("up to date"), "same release");
        fake.LatestVersion="18"; Click("Check for Updates");
        fake.FailAction="update"; Click("Install update");
        Check(Message().Contains("start the update"), "update failure");
        fake.FailAction=null; Click("Install update");
        Check(fake.Calls.Last()=="update" && !fake.Calls.Contains("stop"), "update launch");

        Init(false);
        fake.FailAction="start";
        Fill("test-only","test-only"); Click("Save and start server");
        Check(fake.Data.Owner && !fake.Data.Running && Message().Contains("Password saved"), "start failed");
        fake.FailAction=null; Click("Start server");
        Check(fake.Data.Running && fake.Calls.Count(a=>a=="password")==1, "retry start");
        manager.Window.Close();

        fake = new Mock{FailRead=true};
        manager = new Manager(fake);
        root = (FrameworkElement)manager.Window.Content;
        manager.Start(null);
        fake.FailRead=false; Click("Retry");
        Check(Tree(root).OfType<Button>().Any(x=>(string)x.Content=="Stop server"), "retry read");
        manager.Window.Close();
    }
    [STAThread] public static void Main(){
        var app=new Application{ShutdownMode=ShutdownMode.OnExplicitShutdown};
        SynchronizationContext.SetSynchronizationContext(new DispatcherSynchronizationContext());
        Init(true);
        var now=DateTime.UtcNow;
        Check(!new Device{Last=now.AddMinutes(-2)}.Active(now,true),"boundary");
        Check(new Device{Last=now.AddSeconds(-119)}.Active(now,true),"active");
        Check(!new Device{Last=now}.Active(now,false),"stopped");
        Click("Stop server");Click("Cancel");Check(fake.Data.Running,"cancel");
        Click("Stop server");Click("Stop server");Check(!fake.Data.Running,"stop");
        Click("Start server");Check(fake.Data.Running,"start");
        Click("Remove");Click("Remove device");Check(fake.Data.Devices.Count==1,"remove");
        manager.Navigate("Access");
        Click("Reset password");Click("Cancel");Click("Change");Click("Cancel");
        manager.Navigate("Updates");Click("Check for Updates");
        Click("Later");manager.Navigate("Logs");
        manager.Window.Close();Check(fake.Calls.SequenceEqual(new[]{"stop","start"}),"closing must not stop");
        Init(false);
        var fields=Tree(root).OfType<PasswordBox>().ToList();
        fields[0].Password="test password";fields[1].Password="wrong";
        Click("Save and start server");Check(fake.Calls.Count==0,"mismatch");
        fields[1].Password="test password";
        Click("Save and start server");Check(fake.Calls.SequenceEqual(new[]{"password","start"}),"first setup");
        manager.Window.Close();
        TestActions();
        var local = new WindowsServer(Environment.CurrentDirectory, Environment.CurrentDirectory);
        var grants = Directory.CreateDirectory("private/linked-devices").FullName;
        var markers = Directory.CreateDirectory("private/device-activity").FullName;
        string id = new string('2', 64);
        File.WriteAllText(Path.Combine(grants, id), "{\"version\":1,\"name\":\"Guest\"}");
        File.WriteAllText(Path.Combine(markers, id), "192.0.2.201");
        Check(local.ReadDevices().Single().Address == "192.0.2.201", "persisted peer");
        Check(local.ReadDevices().Single().Active(DateTime.UtcNow, true), "activity marker");
        var before = File.GetLastWriteTimeUtc(Path.Combine(markers,id));
        local.Rename(id, "Çalışma odası");
        var reloaded = new WindowsServer(Environment.CurrentDirectory, Environment.CurrentDirectory);
        Check(reloaded.ReadDevices().Single().Name=="Çalışma odası", "persistent rename");
        Check(File.GetLastWriteTimeUtc(Path.Combine(markers,id))==before, "rename preserves activity");
        local.Remove(id);
        try { local.Rename(id,"Revoked"); throw new Exception("restored a revoked device"); }
        catch(IOException) { }
        Check(local.ReadDevices().Count == 0 && !File.Exists(Path.Combine(markers,id)), "revocation");
        File.WriteAllText("server.log", "Server ready\nAuthorization: Bearer test");
        Check(!local.ReadLog(false).Contains("Bearer"), "log filter");
        // Real hidden child process, using an inert helper in the test folder.
        File.WriteAllText("server.ps1",
            "param($Action,[switch]$Quiet)\n" +
            "if(!$Quiet -or $Action -ne 'password' -or ![Console]::IsInputRedirected){exit 1}\n" +
            "$decoded = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String([Console]::In.ReadLine()))\n" +
            "if($decoded -cne 'mock-şifre' -or [Environment]::CommandLine.Contains($decoded)){exit 2}\n" +
            "[IO.File]::WriteAllText((Join-Path $PSScriptRoot 'called'), 'ok')", System.Text.Encoding.UTF8);
        local.Execute("password", "mock-şifre");
        Check(File.Exists("called"), "manager input");
        Console.WriteLine("PASS: actual WPF views, activity, stop/start, remove, check update, password validation, first start, window close.");
        app.Shutdown();
    }
}
