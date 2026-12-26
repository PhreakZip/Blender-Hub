// BlenderHub.exe: opens the Blender Hub app. Compiled on this machine by install.py with the C# compiler that ships
// with Windows, so the repository carries no binary. It only starts app/server.py with the Python chosen by the
// installer (launcher.json, next to this file); if the app is already open, its window comes to the front.
//   (nothing)      open the app, and see to it that Windows lists it under "Installed apps"
//   --register     only the second part
//   --uninstall    what Windows starts from that list: asks, then install.py removes the app (--quiet: does not ask)
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Reflection;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Win32;

[assembly: AssemblyTitle("Blender Hub")]
[assembly: AssemblyProduct("Blender Hub")]
[assembly: AssemblyVersion("0.16.0.0")]

static class Program
{
    const string Apps = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\";
    static readonly string Here = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\');
    static readonly bool Pt = CultureInfo.CurrentUICulture.TwoLetterISOLanguageName == "pt";

    [STAThread]
    static int Main(string[] args)
    {
        var a = new List<string>(args);
        if (a.Contains("--uninstall")) return Uninstall(a.Contains("--quiet"));
        try { Register(); }
        catch (Exception) { if (a.Contains("--register")) return 1; }  // opening the app does not depend on it
        if (a.Contains("--register")) return 0;
        try
        {
            string python = Python(), server = Path.Combine(Here, "server.py");
            if (!File.Exists(python)) throw new FileNotFoundException("Python not found: " + python);
            if (!File.Exists(server)) throw new FileNotFoundException("File not found: " + server);
            Run(python, "\"" + server + "\" --open", Here);
            return 0;
        }
        catch (Exception e)
        {
            Say("Blender Hub could not open.\n\n" + e.Message + "\n\nTo repair it, run this in the Blender Hub folder:\npowershell -ExecutionPolicy Bypass -File install.ps1 -App",
                "O Blender Hub não abriu.\n\n" + e.Message + "\n\nPara consertar, rode isto na pasta do Blender Hub:\npowershell -ExecutionPolicy Bypass -File install.ps1 -App", MessageBoxIcon.Error);
            return 1;
        }
    }

    static string Python()
    {
        var cfg = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(File.ReadAllText(Path.Combine(Here, "launcher.json")));
        return Convert.ToString(cfg["python"]);
    }

    static Process Run(string exe, string args, string dir)
    {
        var p = new ProcessStartInfo(exe, args);
        p.UseShellExecute = false;
        p.CreateNoWindow = true;
        p.WorkingDirectory = dir;
        return Process.Start(p);
    }

    static DialogResult Say(string en, string pt, MessageBoxIcon icon, MessageBoxButtons buttons = MessageBoxButtons.OK)
    {
        return MessageBox.Show(Pt ? pt : en, "Blender Hub", buttons, icon);
    }

    static string KeyName()  // another name only for the tests
    {
        string k = Environment.GetEnvironmentVariable("BLENDER_HUB_UNINSTALL_KEY");
        return Apps + (string.IsNullOrEmpty(k) ? "BlenderHub" : k);
    }

    static bool Same(object path, string mine)
    {
        return string.Equals(Convert.ToString(path), mine, StringComparison.OrdinalIgnoreCase);
    }

    // The entry of this user in Settings > Apps > Installed apps. No administrator rights, nothing outside of it.
    static void Register()
    {
        string exe = Path.Combine(Here, "BlenderHub.exe"), root = Path.GetDirectoryName(Here);
        long size = 0;
        foreach (string f in Directory.GetFiles(Here, "*", SearchOption.AllDirectories)) size += new FileInfo(f).Length;
        var want = new Dictionary<string, object> {
            { "DisplayName", "Blender Hub" }, { "DisplayVersion", Assembly.GetExecutingAssembly().GetName().Version.ToString(3) }, { "Publisher", "PhreakZip" },
            { "DisplayIcon", exe }, { "InstallLocation", root }, { "UninstallString", "\"" + exe + "\" --uninstall" },
            { "QuietUninstallString", "\"" + exe + "\" --uninstall --quiet" }, { "URLInfoAbout", "https://github.com/PhreakZip/Blender-Hub" },
            { "NoModify", 1 }, { "NoRepair", 1 }, { "EstimatedSize", (int)(size / 1024) } };
        using (var k = Registry.CurrentUser.CreateSubKey(KeyName()))
        {
            foreach (var v in want) if (!v.Value.Equals(k.GetValue(v.Key))) k.SetValue(v.Key, v.Value);
            if (k.GetValue("InstallDate") == null) k.SetValue("InstallDate", DateTime.Now.ToString("yyyyMMdd"));
        }
    }

    // Another copy of the hub has its own app: only what belongs to this folder goes.
    static void Unregister()
    {
        using (var k = Registry.CurrentUser.OpenSubKey(KeyName()))
            if (k == null || !Same(k.GetValue("InstallLocation"), Path.GetDirectoryName(Here))) return;
        Registry.CurrentUser.DeleteSubKeyTree(KeyName(), false);
    }

    static void RemoveIcon()
    {
        string desk = Environment.GetEnvironmentVariable("BLENDER_HUB_DESKTOP");  // only for the tests
        string icon = Path.Combine(desk ?? Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory), "Blender Hub.lnk");
        if (!File.Exists(icon)) return;
        dynamic shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell"));
        if (Same(shell.CreateShortcut(icon).WorkingDirectory, Here)) File.Delete(icon);
    }

    static int Uninstall(bool quiet)
    {
        if (!quiet && Say("Remove the Blender Hub app?\n\nYour models, their history and every .blend file stay. The agents go on working: from now on each job opens a Blender window, as it did without the app (unless you chose to work without windows).",
                          "Remover o aplicativo Blender Hub?\n\nSeus modelos, o histórico e todos os arquivos .blend ficam guardados. Os agentes continuam trabalhando: a partir de agora cada trabalho abre uma janela do Blender, como era sem o aplicativo (a não ser que você tenha escolhido trabalhar sem janelas).",
                          MessageBoxIcon.Question, MessageBoxButtons.YesNo) != DialogResult.Yes) return 1602;  // cancelled by the user
        try  // a running .exe cannot be deleted, but it can be renamed. First of all: if it is in use, the app stays as it is
        {
            string tmp = Path.Combine(Here, "BlenderHub.tmp");
            File.Delete(tmp);
            File.Move(Path.Combine(Here, "BlenderHub.exe"), tmp);
        }
        catch (Exception)
        {
            if (!quiet) Say("Blender Hub is still in use. Close it and uninstall it again.", "O Blender Hub ainda está em uso. Feche-o e desinstale de novo.", MessageBoxIcon.Warning);
            return 1;
        }
        try
        {
            string python = Python(), script = Path.Combine(Path.GetDirectoryName(Here), "install.py");
            if (!File.Exists(python) || !File.Exists(script)) throw new FileNotFoundException(python);
            // install.py waits for the end of this process to delete its file: when it ends first, it did not work
            if (Run(python, "\"" + script + "\" --app --uninstall --after " + Process.GetCurrentProcess().Id + (quiet ? "" : " --tell"), Path.GetTempPath()).WaitForExit(1000))
                throw new InvalidOperationException(python);
            Unregister();  // here, not in install.py: a Python from the Microsoft Store sees a private copy of the registry
            return 0;
        }
        catch (Exception)  // Python or install.py is gone: all of it from here (the next installation deletes BlenderHub.tmp)
        {
            try
            {
                File.Delete(Path.Combine(Here, "launcher.json"));
                RemoveIcon();
                Unregister();
            }
            catch (Exception e) { if (!quiet) Say(e.Message, e.Message, MessageBoxIcon.Error); return 1; }
            string back = "\npowershell -ExecutionPolicy Bypass -File \"" + Path.Combine(Path.GetDirectoryName(Here), "install.ps1") + "\" -ClaudeDesktop -FollowApp -NoApp";
            if (!quiet) Say("Blender Hub was removed.\n\nThe hub itself goes on working from this folder: delete it only if no agent uses it any more.\n" + Path.GetDirectoryName(Here)
                                + "\n\nIf you chose to work without windows (-Background), run this, with the name of your client:" + back,
                            "O Blender Hub foi removido.\n\nO hub em si continua funcionando nesta pasta: só a apague se nenhum agente o usa mais.\n" + Path.GetDirectoryName(Here)
                                + "\n\nSe você escolheu trabalhar sem janelas (-Background), rode isto, com o nome do seu cliente:" + back, MessageBoxIcon.Information);
            return 0;
        }
    }
}
