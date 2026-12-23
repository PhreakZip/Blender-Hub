// BlenderHub.exe: opens the Blender Hub app. Compiled on this machine by install.py with the C# compiler that ships
// with Windows, so the repository carries no binary. It only starts app/server.py with the Python chosen by the
// installer (launcher.json, next to this file); if the app is already open, its window comes to the front.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Web.Script.Serialization;
using System.Windows.Forms;

[assembly: AssemblyTitle("Blender Hub")]
[assembly: AssemblyProduct("Blender Hub")]
[assembly: AssemblyVersion("0.15.0.0")]

static class Program
{
    [STAThread]
    static int Main()
    {
        string here = AppDomain.CurrentDomain.BaseDirectory;
        try
        {
            var cfg = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(File.ReadAllText(Path.Combine(here, "launcher.json")));
            string python = Convert.ToString(cfg["python"]);
            string server = Path.Combine(here, "server.py");
            if (!File.Exists(python)) throw new FileNotFoundException("Python not found: " + python);
            if (!File.Exists(server)) throw new FileNotFoundException("File not found: " + server);
            var p = new ProcessStartInfo(python, "\"" + server + "\" --open");
            p.UseShellExecute = false;
            p.CreateNoWindow = true;
            p.WorkingDirectory = here;
            Process.Start(p);
            return 0;
        }
        catch (Exception e)
        {
            MessageBox.Show("Blender Hub could not open.\n\n" + e.Message + "\n\nTo repair it, run this in the Blender Hub folder:\npowershell -ExecutionPolicy Bypass -File install.ps1 -App", "Blender Hub", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}
