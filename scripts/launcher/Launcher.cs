// Virtual Path AI-Fab - desktop launcher (WinForms, .NET Framework 4.x, C# 5 syntax).
//
// Double-click experience:
//   * picks free localhost ports,
//   * starts the bundled virtual-path-sim (Java 17 + jar) if present,
//   * starts the bundled FastAPI backend (embedded Python 3.12 + build123d),
//     which also serves the built web UI on the same origin,
//   * waits for /api/health and opens the default browser,
//   * stops both child processes when the window is closed.
//
// Optional LLM configuration: a `config.env` file next to this exe with
// KEY=VALUE lines (LLM_MODE, LLM_BASE_URL, LLM_API_KEY, LLM_MODEL, ...).
using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Threading;
using System.Windows.Forms;

namespace VirtualPathAiFab
{
    public class MainForm : Form
    {
        private readonly string root;
        private readonly string logDir;
        private Process simProc;
        private Process backendProc;
        private int simPort;
        private int backendPort;
        private string url = "";
        private volatile bool stopping;
        private Label lblSim;
        private Label lblBackend;
        private TextBox txtUrl;
        private Button btnOpen;
        private Button btnRestart;
        private Button btnExit;
        private readonly object logLock = new object();

        private static readonly Color CText = Color.FromArgb(229, 231, 235);
        private static readonly Color CMuted = Color.FromArgb(148, 163, 184);
        private static readonly Color CAccent = Color.FromArgb(56, 189, 248);
        private static readonly Color COk = Color.FromArgb(74, 222, 128);
        private static readonly Color CWarn = Color.FromArgb(250, 204, 21);
        private static readonly Color CBad = Color.FromArgb(239, 68, 68);

        public MainForm()
        {
            root = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\');
            logDir = Path.Combine(root, "data", "logs");
            Directory.CreateDirectory(logDir);

            Text = "Virtual Path AI-Fab";
            ClientSize = new Size(600, 322);
            FormBorderStyle = FormBorderStyle.FixedSingle;
            MaximizeBox = false;
            StartPosition = FormStartPosition.CenterScreen;
            BackColor = Color.FromArgb(11, 18, 32);
            ForeColor = CText;
            Font = new Font("Microsoft YaHei UI", 9.5f);

            Label title = new Label();
            title.Text = "Virtual Path AI-Fab";
            title.Font = new Font("Microsoft YaHei UI", 17f, FontStyle.Bold);
            title.ForeColor = CAccent;
            title.AutoSize = true;
            title.Location = new Point(24, 16);
            Controls.Add(title);

            Label sub = new Label();
            sub.Text = "一句话 → CAD 模型 → 工序 → 仿真回放 → 可行性报告 · 完整体验在浏览器中打开";
            sub.ForeColor = CMuted;
            sub.AutoSize = true;
            sub.Location = new Point(27, 52);
            Controls.Add(sub);

            AddRow("仿真引擎 (virtual-path-sim)", 92, out lblSim);
            AddRow("后端服务 (FastAPI + build123d)", 122, out lblBackend);

            Label urlLabel = new Label();
            urlLabel.Text = "界面地址";
            urlLabel.ForeColor = CMuted;
            urlLabel.AutoSize = true;
            urlLabel.Location = new Point(26, 160);
            Controls.Add(urlLabel);

            txtUrl = new TextBox();
            txtUrl.ReadOnly = true;
            txtUrl.Location = new Point(150, 156);
            txtUrl.Width = 420;
            txtUrl.BackColor = Color.FromArgb(17, 26, 44);
            txtUrl.ForeColor = CText;
            txtUrl.BorderStyle = BorderStyle.FixedSingle;
            txtUrl.Font = new Font("Consolas", 10f);
            txtUrl.Text = "正在启动…";
            Controls.Add(txtUrl);

            btnOpen = MakeButton("打开界面", 150, 206, 130, CAccent, Color.FromArgb(8, 20, 38));
            btnOpen.Click += delegate { OpenBrowser(); };
            btnOpen.Enabled = false;
            Controls.Add(btnOpen);

            btnRestart = MakeButton("重启服务", 292, 206, 110, Color.FromArgb(30, 41, 59), CText);
            btnRestart.Click += delegate { Restart(); };
            btnRestart.Enabled = false;
            Controls.Add(btnRestart);

            btnExit = MakeButton("停止并退出", 414, 206, 150, Color.FromArgb(30, 41, 59), CText);
            btnExit.Click += delegate { Close(); };
            Controls.Add(btnExit);

            Label foot = new Label();
            foot.Text = "首次启动约 5–15 秒；关闭本窗口会同时停止本地服务。\n要接真实大模型：在页面右上角「LLM 设置」填入任意 OpenAI 兼容端点与 Key（仅保存在本机）。";
            foot.ForeColor = CMuted;
            foot.AutoSize = true;
            foot.Location = new Point(27, 258);
            Controls.Add(foot);
        }

        private void AddRow(string caption, int y, out Label status)
        {
            Label cap = new Label();
            cap.Text = caption;
            cap.ForeColor = CMuted;
            cap.AutoSize = true;
            cap.Location = new Point(26, y);
            Controls.Add(cap);
            Label st = new Label();
            st.Text = "等待中";
            st.ForeColor = CWarn;
            st.AutoSize = true;
            st.Location = new Point(300, y);
            Controls.Add(st);
            status = st;
        }

        private Button MakeButton(string text, int x, int y, int w, Color back, Color fore)
        {
            Button b = new Button();
            b.Text = text;
            b.Location = new Point(x, y);
            b.Size = new Size(w, 36);
            b.FlatStyle = FlatStyle.Flat;
            b.FlatAppearance.BorderSize = 0;
            b.BackColor = back;
            b.ForeColor = fore;
            b.Font = new Font("Microsoft YaHei UI", 10f, FontStyle.Bold);
            b.Cursor = Cursors.Hand;
            return b;
        }

        protected override void OnShown(EventArgs e)
        {
            base.OnShown(e);
            StartAll();
        }

        protected override void OnFormClosing(FormClosingEventArgs e)
        {
            StopAll();
            base.OnFormClosing(e);
        }

        private void Restart()
        {
            StopAll();
            StartAll();
        }

        private void StartAll()
        {
            stopping = false;
            url = "";
            btnOpen.Enabled = false;
            btnRestart.Enabled = false;
            txtUrl.Text = "正在启动…";
            SetStatus(lblSim, "启动中…", CWarn);
            SetStatus(lblBackend, "等待中", CMuted);
            Thread t = new Thread(new ThreadStart(StartProcesses));
            t.IsBackground = true;
            t.Start();
        }

        private void Ui(Action action)
        {
            if (InvokeRequired) { BeginInvoke(action); return; }
            action();
        }

        private void SetStatus(Label label, string text, Color color)
        {
            Ui(delegate { label.Text = text; label.ForeColor = color; });
        }

        private static int PickFreePort()
        {
            TcpListener listener = new TcpListener(IPAddress.Loopback, 0);
            listener.Start();
            int port = ((IPEndPoint)listener.LocalEndpoint).Port;
            listener.Stop();
            return port;
        }

        private void StartProcesses()
        {
            try
            {
                Directory.CreateDirectory(Path.Combine(root, "data"));
                simPort = PickFreePort();
                backendPort = PickFreePort();

                bool simOk = false;
                try { simOk = StartSim(); }
                catch (Exception ex) { AppendLog("launcher.log", "sim start error: " + ex); }
                if (simOk) SetStatus(lblSim, "就绪 · 端口 " + simPort, COk);
                else SetStatus(lblSim, "不可用（将使用本地确定性回退）", CWarn);

                StartBackend(simOk ? "http://127.0.0.1:" + simPort : "http://127.0.0.1:9");

                if (!WaitHttp("http://127.0.0.1:" + backendPort + "/api/health", 120))
                {
                    throw new Exception("backend not ready within 120 s (see data\\logs\\backend.log)");
                }
                if (stopping) return;
                url = "http://127.0.0.1:" + backendPort + "/";
                SetStatus(lblBackend, "就绪 · 端口 " + backendPort, COk);
                Ui(delegate
                {
                    txtUrl.Text = url;
                    btnOpen.Enabled = true;
                    btnRestart.Enabled = true;
                    OpenBrowser();
                });
            }
            catch (Exception ex)
            {
                AppendLog("launcher.log", "startup failed: " + ex);
                SetStatus(lblBackend, "启动失败，详见 data\\logs\\launcher.log", CBad);
                Ui(delegate
                {
                    txtUrl.Text = "启动失败（查看 data\\logs\\backend.log）";
                    btnRestart.Enabled = true;
                });
            }
        }

        private bool StartSim()
        {
            string java = Path.Combine(root, "runtime", "java", "bin", "java.exe");
            string jar = Path.Combine(root, "sim", "virtual-path-sim-0.1.0-SNAPSHOT.jar");
            if (!File.Exists(java) || !File.Exists(jar)) return false;

            string simData = Path.Combine(root, "data", "sim");
            string sdir = Path.Combine(simData, "scenarios");
            string rdir = Path.Combine(simData, "runs");
            string pdir = Path.Combine(simData, "snapshots");
            Directory.CreateDirectory(sdir);
            Directory.CreateDirectory(rdir);
            Directory.CreateDirectory(pdir);

            ProcessStartInfo psi = new ProcessStartInfo();
            psi.FileName = java;
            psi.Arguments = "-jar \"" + jar + "\" --server.port=" + simPort
                + " --sim.storage.scenario-dir=\"" + sdir + "\""
                + " --sim.storage.run-dir=\"" + rdir + "\""
                + " --sim.storage.snapshot-dir=\"" + pdir + "\"";
            psi.WorkingDirectory = Path.Combine(root, "sim");
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            psi.RedirectStandardOutput = true;
            psi.RedirectStandardError = true;
            psi.StandardOutputEncoding = Encoding.UTF8;
            psi.StandardErrorEncoding = Encoding.UTF8;
            psi.EnvironmentVariables["SIM_PORT"] = simPort.ToString();
            psi.EnvironmentVariables["SIM_SCENARIO_DIR"] = sdir;
            psi.EnvironmentVariables["SIM_RUN_DIR"] = rdir;
            psi.EnvironmentVariables["SIM_SNAPSHOT_DIR"] = pdir;

            Process p = new Process();
            p.StartInfo = psi;
            p.OutputDataReceived += delegate(object s, DataReceivedEventArgs a) { if (a.Data != null) AppendLog("sim.log", a.Data); };
            p.ErrorDataReceived += delegate(object s, DataReceivedEventArgs a) { if (a.Data != null) AppendLog("sim.log", a.Data); };
            p.Start();
            p.BeginOutputReadLine();
            p.BeginErrorReadLine();
            simProc = p;

            if (WaitHttp("http://127.0.0.1:" + simPort + "/api/v1/health", 60)) return true;
            KillProc(simProc);
            simProc = null;
            return false;
        }

        private void StartBackend(string simUrl)
        {
            string python = Path.Combine(root, "runtime", "python", "python.exe");
            ProcessStartInfo psi = new ProcessStartInfo();
            psi.FileName = python;
            psi.Arguments = "-s -m uvicorn app.main:app --host 127.0.0.1 --port " + backendPort;
            psi.WorkingDirectory = Path.Combine(root, "backend");
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            psi.RedirectStandardOutput = true;
            psi.RedirectStandardError = true;
            psi.StandardOutputEncoding = Encoding.UTF8;
            psi.StandardErrorEncoding = Encoding.UTF8;
            psi.EnvironmentVariables["AIFAB_DATA_DIR"] = Path.Combine(root, "data");
            psi.EnvironmentVariables["AIFAB_WEB_DIR"] = Path.Combine(root, "backend", "web");
            psi.EnvironmentVariables["SIM_SERVICE_URL"] = simUrl;
            psi.EnvironmentVariables["SIM_TIMEOUT_S"] = "4";
            psi.EnvironmentVariables["CAD_TIMEOUT_S"] = "15";
            psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
            psi.EnvironmentVariables["PYTHONDONTWRITEBYTECODE"] = "1";
            ApplyConfigEnv(psi);

            Process p = new Process();
            p.StartInfo = psi;
            p.OutputDataReceived += delegate(object s, DataReceivedEventArgs a) { if (a.Data != null) AppendLog("backend.log", a.Data); };
            p.ErrorDataReceived += delegate(object s, DataReceivedEventArgs a) { if (a.Data != null) AppendLog("backend.log", a.Data); };
            p.Start();
            p.BeginOutputReadLine();
            p.BeginErrorReadLine();
            backendProc = p;
        }

        private void ApplyConfigEnv(ProcessStartInfo psi)
        {
            string[] allowed = new string[] {
                "LLM_MODE", "LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL",
                "LLM_TIMEOUT_S", "LLM_MAX_RETRIES", "LLM_TEMPERATURE", "LLM_MAX_TOKENS"
            };
            psi.EnvironmentVariables["LLM_MODE"] = "auto";
            string cfg = Path.Combine(root, "config.env");
            if (!File.Exists(cfg)) return;
            try
            {
                string[] lines = File.ReadAllLines(cfg, Encoding.UTF8);
                foreach (string raw in lines)
                {
                    string line = raw.Trim();
                    if (line.Length == 0 || line.StartsWith("#") || line.IndexOf('=') < 0) continue;
                    int idx = line.IndexOf('=');
                    string key = line.Substring(0, idx).Trim();
                    string val = line.Substring(idx + 1).Trim();
                    if (val.Length >= 2 && ((val[0] == '"' && val[val.Length - 1] == '"') || (val[0] == '\'' && val[val.Length - 1] == '\'')))
                    {
                        val = val.Substring(1, val.Length - 2);
                    }
                    bool ok = false;
                    for (int i = 0; i < allowed.Length; i++) { if (allowed[i] == key) { ok = true; break; } }
                    if (ok) psi.EnvironmentVariables[key] = val;
                }
            }
            catch (Exception ex)
            {
                AppendLog("launcher.log", "config.env parse error: " + ex.Message);
            }
        }

        private static bool WaitHttp(string url, int timeoutSeconds)
        {
            DateTime deadline = DateTime.UtcNow.AddSeconds(timeoutSeconds);
            while (DateTime.UtcNow < deadline)
            {
                try
                {
                    HttpWebRequest req = (HttpWebRequest)WebRequest.Create(url);
                    req.Timeout = 2000;
                    req.ReadWriteTimeout = 2000;
                    req.Proxy = null;
                    using (HttpWebResponse resp = (HttpWebResponse)req.GetResponse())
                    {
                        if ((int)resp.StatusCode == 200) return true;
                    }
                }
                catch { }
                Thread.Sleep(300);
            }
            return false;
        }

        private void OpenBrowser()
        {
            if (url.Length == 0) return;
            try { Process.Start(url); }
            catch (Exception ex) { AppendLog("launcher.log", "open browser failed: " + ex.Message); }
        }

        private void AppendLog(string file, string line)
        {
            try
            {
                lock (logLock)
                {
                    string path = Path.Combine(logDir, file);
                    FileInfo fi = new FileInfo(path);
                    if (fi.Exists && fi.Length > 2097152) fi.Delete();
                    File.AppendAllText(path, DateTime.Now.ToString("HH:mm:ss") + " " + line + Environment.NewLine, Encoding.UTF8);
                }
            }
            catch { }
        }

        private static void KillProc(Process p)
        {
            if (p == null) return;
            try
            {
                if (!p.HasExited)
                {
                    p.Kill();
                    p.WaitForExit(3000);
                }
            }
            catch { }
            try { p.Dispose(); } catch { }
        }

        private void StopAll()
        {
            stopping = true;
            Process b = backendProc;
            Process s = simProc;
            backendProc = null;
            simProc = null;
            KillProc(b);
            KillProc(s);
        }
    }

    static class Program
    {
        [STAThread]
        static void Main()
        {
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new MainForm());
        }
    }
}
