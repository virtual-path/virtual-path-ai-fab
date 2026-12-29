// Virtual Path AI-Fab - desktop client (WinForms + WebView2, .NET Framework 4.x, C# 5 syntax).
//
// Double-click experience:
//   * the application window opens immediately (dark splash),
//   * services start automatically (no buttons to click):
//       - bundled virtual-path-sim (Temurin 17 JRE + pinned jar), if present,
//       - bundled FastAPI backend (embedded Python 3.12 + build123d), which also serves the web UI,
//   * the built UI is loaded INSIDE the same window via WebView2 (Edge Chromium runtime,
//     preinstalled on Windows 10/11) - no external browser, no manual start step,
//   * closing the window stops both child processes.
//
// Optional LLM configuration: a `config.env` file next to this exe with
// KEY=VALUE lines (LLM_MODE, LLM_BASE_URL, LLM_API_KEY, LLM_MODEL, ...).
// In-app LLM settings (saved in data/aifab.sqlite3) also work.
using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace VirtualPathAiFab
{
    public class MainForm : Form
    {
        private readonly string root;
        private readonly string logDir;

        [DllImport("user32.dll")]
        private static extern uint GetDpiForWindow(IntPtr hwnd);
        [DllImport("user32.dll")]
        private static extern bool ReleaseCapture();
        [DllImport("user32.dll")]
        private static extern IntPtr SendMessage(IntPtr hWnd, int msg, IntPtr wParam, IntPtr lParam);
        [DllImport("user32.dll")]
        private static extern IntPtr MonitorFromWindow(IntPtr hwnd, uint flags);
        [DllImport("user32.dll")]
        private static extern bool GetMonitorInfo(IntPtr hMonitor, ref MONITORINFO lpmi);
        [DllImport("dwmapi.dll")]
        private static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int value, int size);

        [StructLayout(LayoutKind.Sequential)]
        private struct POINT { public int X; public int Y; }
        [StructLayout(LayoutKind.Sequential)]
        private struct RECT { public int Left; public int Top; public int Right; public int Bottom; }
        [StructLayout(LayoutKind.Sequential)]
        private struct MINMAXINFO
        {
            public POINT ptReserved;
            public POINT ptMaxSize;
            public POINT ptMaxPosition;
            public POINT ptMinTrackSize;
            public POINT ptMaxTrackSize;
        }
        [StructLayout(LayoutKind.Sequential)]
        private struct MONITORINFO
        {
            public int cbSize;
            public RECT rcMonitor;
            public RECT rcWork;
            public int dwFlags;
        }

        private const int WM_NCCALCSIZE = 0x0083;
        private const int WM_GETMINMAXINFO = 0x0024;
        private const int WM_NCLBUTTONDOWN = 0x00A1;
        private const int HTCAPTION = 0x2;
        private const int DWMWA_WINDOW_CORNER_PREFERENCE = 33;

        private Button btnSplashExit;
        private Process simProc;
        private Process backendProc;
        private int simPort;
        private int backendPort;
        private string url = "";
        private volatile bool stopping;
        private readonly object logLock = new object();

        // Splash / status UI
        private Panel splash;
        private Panel splashBox;
        private Label lblSim;
        private Label lblBackend;
        private Label lblHint;
        private Label lblError;
        private Button btnRetry;

        // Embedded app UI
        private WebView2 webView;

        private static readonly Color CBg = Color.FromArgb(11, 18, 32);
        private static readonly Color CPanel = Color.FromArgb(17, 26, 44);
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
            // Borderless window: the web UI draws its own title bar (drag region, minimize,
            // maximize/restore, close via the WebView2 message bridge). Native resize edges,
            // Aero snap, shadow and rounded corners are kept via WS_THICKFRAME + DWM (see below).
            FormBorderStyle = FormBorderStyle.None;
            KeyPreview = true;
            BackColor = CBg;
            ForeColor = CText;
            Font = new Font("Microsoft YaHei UI", 10f);
            StartPosition = FormStartPosition.CenterScreen;
            // DPI is handled explicitly in ApplyDpiSizing() (physical-pixel window size),
            // so WinForms must not bitmap-scale the form.
            AutoScaleMode = AutoScaleMode.None;
            try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch { }
            Size = new Size(1200, 760);
            MinimumSize = new Size(1000, 660);

            BuildSplash();
        }

        // ------------------------------------------------------------------ splash

        private void BuildSplash()
        {
            splash = new Panel();
            splash.Dock = DockStyle.Fill;
            splash.BackColor = CBg;

            splashBox = new Panel();
            splashBox.Size = new Size(560, 330);
            splashBox.BackColor = CBg;
            splash.Resize += delegate { CenterSplashBox(); };
            Controls.Add(splash);
            splash.Controls.Add(splashBox);

            Label title = new Label();
            title.Text = "Virtual Path AI-Fab";
            title.Font = new Font("Microsoft YaHei UI", 24f, FontStyle.Bold);
            title.ForeColor = CAccent;
            title.AutoSize = true;
            title.Location = new Point(0, 0);
            splashBox.Controls.Add(title);

            Label sub = new Label();
            sub.Text = "一句话 → CAD 模型 → 工序 → 仿真回放 → 可行性报告";
            sub.ForeColor = CMuted;
            sub.AutoSize = true;
            sub.Location = new Point(4, 54);
            splashBox.Controls.Add(sub);

            Panel line = new Panel();
            line.BackColor = Color.FromArgb(31, 42, 58);
            line.Location = new Point(4, 92);
            line.Size = new Size(540, 1);
            splashBox.Controls.Add(line);

            AddRow("仿真引擎 (virtual-path-sim)", 118, out lblSim);
            AddRow("后端服务 (FastAPI + build123d)", 152, out lblBackend);

            lblHint = new Label();
            lblHint.Text = "正在启动本地引擎并载入界面，请稍候…（首次约 5–15 秒）";
            lblHint.ForeColor = CText;
            lblHint.AutoSize = true;
            lblHint.Location = new Point(4, 206);
            splashBox.Controls.Add(lblHint);

            Label foot = new Label();
            foot.Text = "服务随本窗口自动启动；关闭窗口即停止并退出。\n日志目录：data\\logs";
            foot.ForeColor = Color.FromArgb(100, 116, 139);
            foot.AutoSize = true;
            foot.Location = new Point(4, 236);
            splashBox.Controls.Add(foot);

            lblError = new Label();
            lblError.ForeColor = CBad;
            lblError.AutoSize = false;
            lblError.Location = new Point(4, 286);
            lblError.Size = new Size(540, 0);
            lblError.Visible = false;
            splashBox.Controls.Add(lblError);

            btnRetry = new Button();
            btnRetry.Text = "重试";
            btnRetry.Location = new Point(4, 286);
            btnRetry.Size = new Size(120, 34);
            btnRetry.FlatStyle = FlatStyle.Flat;
            btnRetry.FlatAppearance.BorderSize = 0;
            btnRetry.BackColor = CAccent;
            btnRetry.ForeColor = Color.FromArgb(8, 20, 38);
            btnRetry.Font = new Font("Microsoft YaHei UI", 10f, FontStyle.Bold);
            btnRetry.Cursor = Cursors.Hand;
            btnRetry.Visible = false;
            btnRetry.Click += delegate { Restart(); };
            splashBox.Controls.Add(btnRetry);

            // Borderless window during startup: give the user a way to exit (Esc also works).
            btnSplashExit = new Button();
            btnSplashExit.Text = "退出";
            btnSplashExit.Size = new Size(72, 30);
            btnSplashExit.FlatStyle = FlatStyle.Flat;
            btnSplashExit.FlatAppearance.BorderSize = 0;
            btnSplashExit.FlatAppearance.MouseOverBackColor = Color.FromArgb(26, 40, 64);
            btnSplashExit.BackColor = CBg;
            btnSplashExit.ForeColor = CMuted;
            btnSplashExit.Font = new Font("Microsoft YaHei UI", 9.5f);
            btnSplashExit.Cursor = Cursors.Hand;
            btnSplashExit.TabStop = false;
            btnSplashExit.Click += delegate { Close(); };
            splash.Controls.Add(btnSplashExit);
            btnSplashExit.BringToFront();
        }

        private void AddRow(string caption, int y, out Label status)
        {
            Label cap = new Label();
            cap.Text = caption;
            cap.ForeColor = CMuted;
            cap.AutoSize = true;
            cap.Location = new Point(4, y);
            splashBox.Controls.Add(cap);
            Label st = new Label();
            st.Text = "等待中";
            st.ForeColor = CWarn;
            st.AutoSize = true;
            st.Location = new Point(320, y);
            splashBox.Controls.Add(st);
            status = st;
        }

        private void CenterSplashBox()
        {
            if (splash == null || splashBox == null) return;
            int x = Math.Max(0, (splash.ClientSize.Width - splashBox.Width) / 2);
            int y = Math.Max(0, (splash.ClientSize.Height - splashBox.Height) / 2 - 20);
            splashBox.Location = new Point(x, y);
            if (btnSplashExit != null)
            {
                btnSplashExit.Location = new Point(Math.Max(0, splash.ClientSize.Width - btnSplashExit.Width - 12), Math.Max(0, splash.ClientSize.Height - btnSplashExit.Height - 10));
            }
        }

        private void ShowSplash()
        {
            splash.Visible = true;
            CenterSplashBox();
            splash.BringToFront();
            if (webView != null) webView.Visible = false;
            lblError.Visible = false;
            btnRetry.Visible = false;
            lblHint.Visible = true;
            lblHint.Text = "正在启动本地引擎并载入界面，请稍候…（首次约 5–15 秒）";
        }

        private void ShowError(string message)
        {
            splash.Visible = true;
            splash.BringToFront();
            if (webView != null) webView.Visible = false;
            float k = DpiK();
            lblHint.Visible = false;
            lblError.Text = "启动失败：" + message;
            lblError.Height = (int)(74 * k);
            lblError.Visible = true;
            btnRetry.Location = new Point((int)(4 * k), (int)(366 * k));
            btnRetry.Visible = true;
        }

        // ------------------------------------------------------------------ lifecycle

        protected override void OnShown(EventArgs e)
        {
            base.OnShown(e);
            ApplyDpiSizing();
            CenterSplashBox();
            BeginStart();
        }

        /// <summary>Window size in physical pixels for the current monitor DPI (crisp 125%/150% scaling).</summary>
        private void ApplyDpiSizing()
        {
            float scale = DpiK();
            Rectangle area = Screen.FromControl(this).WorkingArea;
            int w = Math.Min((int)(1440 * scale), (int)(area.Width * 0.94));
            int h = Math.Min((int)(900 * scale), (int)(area.Height * 0.94));
            int minW = (int)(1000 * scale);
            int minH = (int)(660 * scale);
            MinimumSize = new Size(minW, minH);
            Size = new Size(Math.Max(minW, w), Math.Max(minH, h));
            Location = new Point(area.X + (area.Width - Width) / 2, area.Y + (area.Height - Height) / 2);
            AppendLog("launcher.log", "dpi sizing: scale=" + scale.ToString("0.##") + " window=" + Width + "x" + Height + " physical, workingArea=" + area.Width + "x" + area.Height);
        }

        private float DpiK()
        {
            // GetDpiForWindow returns the real monitor DPI under PerMonitorV2; Control.DeviceDpi
            // can still report 96 in .NET Framework WinForms without full DPI config support.
            try
            {
                if (IsHandleCreated)
                {
                    uint dpi = GetDpiForWindow(Handle);
                    if (dpi >= 96) return Math.Max(1f, dpi / 96f);
                }
            }
            catch { }
            try { return Math.Max(1f, DeviceDpi / 96f); } catch { return 1f; }
        }

        // ------------------------------------------------------- borderless window chrome

        protected override CreateParams CreateParams
        {
            get
            {
                CreateParams cp = base.CreateParams;
                // Borderless, but keep native maximise/minimise animation, resize edges, Aero snap and DWM shadow.
                cp.Style |= 0x00020000 | 0x00010000 | 0x00040000; // WS_MINIMIZEBOX | WS_MAXIMIZEBOX | WS_THICKFRAME
                cp.ClassStyle |= 0x00020000; // CS_DROPSHADOW
                return cp;
            }
        }

        protected override void OnHandleCreated(EventArgs e)
        {
            base.OnHandleCreated(e);
            try
            {
                int round = 2; // DWMWCP_ROUND (Windows 11); ignored on Windows 10
                DwmSetWindowAttribute(Handle, DWMWA_WINDOW_CORNER_PREFERENCE, ref round, sizeof(int));
            }
            catch { }
        }

        protected override void WndProc(ref Message m)
        {
            if (m.Msg == WM_NCCALCSIZE && m.WParam != IntPtr.Zero)
            {
                // Client area = whole window rect (no native frame); resize hit-testing still works
                // because DefWindowProc sees WS_THICKFRAME.
                m.Result = IntPtr.Zero;
                return;
            }
            if (m.Msg == WM_GETMINMAXINFO)
            {
                try
                {
                    MINMAXINFO mmi = (MINMAXINFO)Marshal.PtrToStructure(m.LParam, typeof(MINMAXINFO));
                    IntPtr monitor = MonitorFromWindow(Handle, 2); // MONITOR_DEFAULTTONEAREST
                    if (monitor != IntPtr.Zero)
                    {
                        MONITORINFO mi = new MONITORINFO();
                        mi.cbSize = Marshal.SizeOf(typeof(MONITORINFO));
                        if (GetMonitorInfo(monitor, ref mi))
                        {
                            // Maximised borderless windows cover exactly the monitor work area (taskbar stays visible).
                            mmi.ptMaxPosition.X = mi.rcWork.Left - mi.rcMonitor.Left;
                            mmi.ptMaxPosition.Y = mi.rcWork.Top - mi.rcMonitor.Top;
                            mmi.ptMaxSize.X = mi.rcWork.Right - mi.rcWork.Left;
                            mmi.ptMaxSize.Y = mi.rcWork.Bottom - mi.rcWork.Top;
                            mmi.ptMaxTrackSize.X = mmi.ptMaxSize.X;
                            mmi.ptMaxTrackSize.Y = mmi.ptMaxSize.Y;
                        }
                    }
                    if (MinimumSize.Width > 0 && MinimumSize.Height > 0)
                    {
                        mmi.ptMinTrackSize.X = MinimumSize.Width;
                        mmi.ptMinTrackSize.Y = MinimumSize.Height;
                    }
                    Marshal.StructureToPtr(mmi, m.LParam, true);
                }
                catch { }
                m.Result = IntPtr.Zero;
                return;
            }
            base.WndProc(ref m);
        }

        protected override void OnResize(EventArgs e)
        {
            base.OnResize(e);
            NotifyWindowState();
        }

        protected override void OnKeyDown(KeyEventArgs e)
        {
            base.OnKeyDown(e);
            if (e.KeyCode == Keys.Escape && (webView == null || !webView.Visible))
            {
                Close();
            }
        }

        /// <summary>Push the maximise state to the web title bar (it swaps the maximise/restore icon).</summary>
        private void NotifyWindowState()
        {
            try
            {
                WebView2 wv = webView;
                if (wv != null && wv.CoreWebView2 != null)
                {
                    wv.CoreWebView2.PostWebMessageAsString(WindowState == FormWindowState.Maximized ? "win:state:max" : "win:state:normal");
                }
            }
            catch { }
        }

        private void ToggleMaximize()
        {
            if (WindowState == FormWindowState.Maximized)
            {
                WindowState = FormWindowState.Normal;
            }
            else
            {
                // Make sure the restored bounds are sane if the window was maximised from a tiny size.
                if (WindowState == FormWindowState.Minimized) WindowState = FormWindowState.Normal;
                WindowState = FormWindowState.Maximized;
            }
            NotifyWindowState();
        }

        private void StartNativeDrag()
        {
            try
            {
                ReleaseCapture();
                SendMessage(Handle, WM_NCLBUTTONDOWN, (IntPtr)HTCAPTION, IntPtr.Zero);
            }
            catch { }
        }

        /// <summary>Handles messages posted by the web UI title bar: win:minimize / win:toggleMax / win:close / win:drag.</summary>
        private void HandleWebMessage(string message)
        {
            if (string.IsNullOrEmpty(message)) return;
            string msg = message.Trim().Trim('"');
            if (msg.StartsWith("win:")) AppendLog("launcher.log", "window message: " + msg);
            if (msg == "win:minimize")
            {
                Ui(delegate { WindowState = FormWindowState.Minimized; });
            }
            else if (msg == "win:toggleMax")
            {
                Ui(delegate { ToggleMaximize(); });
            }
            else if (msg == "win:close")
            {
                Ui(delegate { Close(); });
            }
            else if (msg == "win:drag")
            {
                Ui(delegate { StartNativeDrag(); });
            }
        }

        protected override void OnFormClosing(FormClosingEventArgs e)
        {
            StopAll();
            base.OnFormClosing(e);
        }

        private void Restart()
        {
            StopAll();
            if (webView != null) { try { webView.Dispose(); } catch { } try { Controls.Remove(webView); } catch { } webView = null; }
            BeginStart();
        }

        private void BeginStart()
        {
            stopping = false;
            url = "";
            ShowSplash();
            SetStatus(lblSim, "启动中…", CWarn);
            SetStatus(lblBackend, "等待中", CMuted);
            Thread t = new Thread(new ThreadStart(StartServices));
            t.IsBackground = true;
            t.Start();
        }

        private void Ui(Action action)
        {
            if (IsDisposed) return;
            if (InvokeRequired) { try { BeginInvoke(action); } catch { } return; }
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

        private void StartServices()
        {
            try
            {
                Directory.CreateDirectory(Path.Combine(root, "data"));
                // Warm the OpenCascade / build123d import in parallel with service startup so the
                // first "生成模型" click on a cold machine does not hit the CAD timeout.
                Thread warm = new Thread(new ThreadStart(WarmCadCache));
                warm.IsBackground = true;
                warm.Start();
                simPort = PickFreePort();
                backendPort = PickFreePort();

                bool simOk = false;
                try { simOk = StartSim(); }
                catch (Exception ex) { AppendLog("launcher.log", "sim start error: " + ex); }
                if (stopping) return;
                if (simOk) SetStatus(lblSim, "就绪 · 端口 " + simPort, COk);
                else SetStatus(lblSim, "不可用（使用本地确定性回退）", CWarn);

                StartBackend(simOk ? "http://127.0.0.1:" + simPort : "http://127.0.0.1:9");

                if (!WaitHttp("http://127.0.0.1:" + backendPort + "/api/health", 120))
                {
                    throw new Exception("后端未在 120 秒内就绪（详见 data\\logs\\backend.log）");
                }
                if (stopping) return;
                url = "http://127.0.0.1:" + backendPort + "/";
                SetStatus(lblBackend, "就绪 · 端口 " + backendPort, COk);
                SetHint("正在载入界面…");
                Ui(delegate { LoadApp(); });
            }
            catch (Exception ex)
            {
                AppendLog("launcher.log", "startup failed: " + ex);
                if (!stopping) Ui(delegate { ShowError(ex.Message); });
            }
        }

        private void SetHint(string text)
        {
            Ui(delegate { lblHint.Visible = true; lblHint.Text = text; });
        }

        // ------------------------------------------------------------------ WebView2

        private async void LoadApp()
        {
            if (stopping || url.Length == 0) return;
            try
            {
                if (webView == null)
                {
                    string userData = Path.Combine(root, "data", "webview2");
                    Directory.CreateDirectory(userData);
                    CoreWebView2Environment env = await CoreWebView2Environment.CreateAsync(null, userData);

                    webView = new WebView2();
                    webView.Dock = DockStyle.Fill;
                    webView.DefaultBackgroundColor = Color.FromArgb(238, 241, 247); // light glass UI: avoid a dark flash
                    webView.Visible = false;
                    Controls.Add(webView);
                    webView.SendToBack();

                    await webView.EnsureCoreWebView2Async(env);
                    CoreWebView2 core = webView.CoreWebView2;
                    core.Settings.IsStatusBarEnabled = false;
                    core.Settings.AreDefaultContextMenusEnabled = false;
                    core.Settings.IsZoomControlEnabled = false;
                    core.Settings.AreDevToolsEnabled = false;
                    core.Settings.IsPasswordAutosaveEnabled = false;
                    core.Settings.IsGeneralAutofillEnabled = false;
                    core.Settings.AreBrowserAcceleratorKeysEnabled = true;
                    webView.ZoomFactor = 1.0;

                    // Custom title bar bridge: the web UI posts "win:minimize" / "win:toggleMax" / "win:close" / "win:drag".
                    core.WebMessageReceived += delegate(object s, CoreWebView2WebMessageReceivedEventArgs e)
                    {
                        string message = null;
                        try { message = e.TryGetWebMessageAsString(); } catch { }
                        if (message == null)
                        {
                            try { message = e.WebMessageAsJson; } catch { }
                        }
                        HandleWebMessage(message);
                    };

                    // Links that ask for a new window (e.g. the printable HTML report) open in the system browser.
                    core.NewWindowRequested += delegate(object s, CoreWebView2NewWindowRequestedEventArgs e)
                    {
                        e.Handled = true;
                        try { Process.Start(e.Uri); } catch { }
                    };
                    core.NavigationCompleted += delegate(object s, CoreWebView2NavigationCompletedEventArgs e)
                    {
                        AppendLog("launcher.log", "webview navigation completed success=" + e.IsSuccess + " url=" + url);
                        if (e.IsSuccess)
                        {
                            Ui(delegate
                            {
                                splash.Visible = false;
                                webView.Visible = true;
                                webView.BringToFront();
                                webView.Focus();
                                NotifyWindowState();
                            });
                        }
                        else
                        {
                            Ui(delegate { ShowError("界面加载失败（WebView2 导航错误 " + e.WebErrorStatus + "）"); });
                        }
                    };
                }
                webView.CoreWebView2.Navigate(url);
            }
            catch (Exception ex)
            {
                AppendLog("launcher.log", "webview2 init failed: " + ex);
                if (webView != null)
                {
                    try { Controls.Remove(webView); webView.Dispose(); } catch { }
                    webView = null;
                }
                // Fallback: open the local UI in the default browser and explain in the window.
                try { Process.Start(url); } catch { }
                Ui(delegate
                {
                    float k = DpiK();
                    lblError.Height = (int)(74 * k);
                    lblError.Text = "内嵌界面初始化失败（可能缺少 WebView2 运行时），已在系统浏览器中打开界面。\n" + ex.Message;
                    lblHint.Visible = false;
                    lblError.Visible = true;
                    btnRetry.Location = new Point((int)(4 * k), (int)(366 * k));
                    btnRetry.Visible = true;
                });
            }
        }

        // ------------------------------------------------------------------ services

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
            psi.EnvironmentVariables["CAD_TIMEOUT_S"] = "25";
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

        /// <summary>Best-effort: pre-import build123d once so OS caches are warm for the first worker run.</summary>
        private void WarmCadCache()
        {
            try
            {
                string python = Path.Combine(root, "runtime", "python", "python.exe");
                if (!File.Exists(python)) return;
                string home = Path.Combine(root, "data", "tmp", "warmup");
                Directory.CreateDirectory(home);
                ProcessStartInfo psi = new ProcessStartInfo();
                psi.FileName = python;
                psi.Arguments = "-I -c \"import build123d\"";
                psi.WorkingDirectory = home;
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                psi.RedirectStandardOutput = true;
                psi.RedirectStandardError = true;
                psi.EnvironmentVariables["TEMP"] = home;
                psi.EnvironmentVariables["TMP"] = home;
                psi.EnvironmentVariables["USERPROFILE"] = home;
                psi.EnvironmentVariables["HOME"] = home;
                Process p = Process.Start(psi);
                if (p != null)
                {
                    p.WaitForExit(90000);
                    AppendLog("launcher.log", "cad cache warmup exit=" + p.ExitCode);
                    try { p.Dispose(); } catch { }
                }
            }
            catch (Exception ex) { AppendLog("launcher.log", "cad cache warmup failed: " + ex.Message); }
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
        [DllImport("user32.dll")]
        private static extern bool SetProcessDpiAwarenessContext(IntPtr value);

        [STAThread]
        static void Main()
        {
            // DPI awareness is declared in app.manifest (+ exe.config); this is a runtime fallback
            // (PER_MONITOR_AWARE_V2 = -4) so the UI is never bitmap-stretched on scaled displays.
            try { SetProcessDpiAwarenessContext(new IntPtr(-4)); } catch { }
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new MainForm());
        }
    }
}
