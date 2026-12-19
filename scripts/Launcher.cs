// Windows 便携入口。所有依赖从当前目录解析，不写系统 PATH。
using System;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;

class Launcher {
    [STAThread]
    static int Main(string[] args) {
        string root = AppDomain.CurrentDomain.BaseDirectory;
        bool check = Array.IndexOf(args, "--self-check") >= 0;
        var start = new ProcessStartInfo();
        start.FileName = Path.Combine(root, "runtime", "python", "tools", "pythonw.exe");
        start.WorkingDirectory = root;
        start.UseShellExecute = false;
        start.CreateNoWindow = true;
        start.Arguments = "-B questpanel/main.py" + (check ? " --self-check" : "");
        foreach (var arg in args) {
            if (System.Text.RegularExpressions.Regex.IsMatch(arg, @"^--serial=[a-zA-Z0-9._:-]+$"))
                start.Arguments += " " + arg;
        }
        start.EnvironmentVariables["PYTHONNOUSERSITE"] = "1";
        start.EnvironmentVariables["PYTHONPATH"] = Path.Combine(root, "runtime", "packages");
        start.EnvironmentVariables["QUESTPANEL_ADB"] = Path.Combine(root,"runtime","platform-tools","adb.exe");
        try {
            using (var proc = Process.Start(start)) {
                proc.WaitForExit();
                if (proc.ExitCode != 0 && !check)
                    MessageBox.Show("启动异常，请检查便携包是否已完整解压。", "QuestPanel");
                return proc.ExitCode;
            }
        } catch (Exception e) {
            if (!check) MessageBox.Show(e.Message, "QuestPanel");
            return 1;
        }
    }
}
