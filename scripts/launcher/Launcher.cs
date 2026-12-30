// Virtual Path AI-Fab - desktop client (WinForms host + WebView2, .NET Framework 4.x, C# 5 syntax).
//
// Startup flow:
//   * double-click -> the single borderless window starts small as a WebView2-hosted HTML splash
//     (splash.html, deep-ink Law-Firm glass, minimal status line + shimmer), while services start
//     automatically in the background (bundled Temurin 17 JRE sim + embedded Python FastAPI/build123d
//     backend which also serves the web UI) and CAD caches are warmed,
//   * when the backend is healthy the same WebView2 navigates to the local web UI; once it has loaded
//     the window grows into the main borderless app window (custom title bar drawn by the web UI:
//     drag region, minimize, maximize/restore, close, scene fullscreen via win:* messages),
//   * closing the window stops every child process (backend, sim, WebView2).
//
// Optional LLM configuration: `config.env` next to this exe (LLM_MODE, LLM_BASE_URL, LLM_API_KEY,
// LLM_MODEL, ...). In-app settings (saved in data/aifab.sqlite3) also work.
using System;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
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
    // =========================================================================
    // Main window (borderless + WebView2; title bar drawn by the web UI)
    // =========================================================================
    public class MainForm : Form
    {
        [DllImport("user32.dll")] private static extern uint GetDpiForWindow(IntPtr hwnd);
        [DllImport("user32.dll")] private static extern bool ReleaseCapture();
        [DllImport("user32.dll")] private static extern IntPtr SendMessage(IntPtr hWnd, int msg, IntPtr wParam, IntPtr lParam);
        [DllImport("user32.dll")] private static extern bool SetWindowPos(IntPtr hWnd, IntPtr hWndInsertAfter, int x, int y, int cx, int cy, uint flags);
        [DllImport("user32.dll")] private static extern IntPtr MonitorFromWindow(IntPtr hwnd, uint flags);
        [DllImport("user32.dll")] private static extern bool GetMonitorInfo(IntPtr hMonitor, ref MONITORINFO lpmi);
        [DllImport("dwmapi.dll")] private static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int value, int size);
        [DllImport("user32.dll")] private static extern int GetWindowLong(IntPtr hWnd, int nIndex);
        [DllImport("user32.dll")] private static extern int SetWindowLong(IntPtr hWnd, int nIndex, int dwNewLong);
        [DllImport("user32.dll", EntryPoint = "GetWindowLongPtr")] private static extern IntPtr GetWindowLongPtr(IntPtr hWnd, int nIndex);
        [DllImport("user32.dll", EntryPoint = "SetWindowLongPtr")] private static extern IntPtr SetWindowLongPtr(IntPtr hWnd, int nIndex, IntPtr dwNewLong);
        [DllImport("user32.dll")] private static extern bool SetWindowPos(IntPtr hWnd, IntPtr hWndInsertAfter, int X, int Y, int cx, int cy, int uFlags);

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
        private const int GWL_EXSTYLE = -20;
        private const int GWLP_HWNDPARENT = -8;
        private const int WS_EX_APPWINDOW = 0x00040000;
        private const int SWP_NOSIZE = 0x0001;
        private const int SWP_NOMOVE = 0x0002;
        private const int SWP_NOZORDER = 0x0004;
        private const int SWP_NOACTIVATE = 0x0010;
        private const int SWP_FRAMECHANGED = 0x0020;

        private static readonly Color CSplashBg = Color.FromArgb(6, 19, 31);       // deep ink #06131F (splash)
        private static readonly Color CAppBg = Color.FromArgb(238, 241, 247);      // light glass app UI

        private readonly string root;
        private readonly string logDir;
        private readonly object logLock = new object();
        private Process simProc;
        private Process backendProc;
        private int simPort;
        private int backendPort;
        private string url = "";
        private volatile bool stopping;
        private WebView2 webView;
        private bool readyShown; // main app window finalized & shown

        // Web splash / startup phase state (single window: small WebView2 splash -> main app window).
        private bool splashMode = true;   // window is configured as the small splash popup
        private bool splashHtmlReady;     // splash HTML (or fallback) navigated -> window may be shown
        private bool splashDocReady;      // splash HTML currently loaded -> window.vpSplash is callable
        private bool webViewBroken;       // WebView2 init failed -> native fallback / system browser
        private bool webViewInitPending;
        private bool servicesReady;       // backend healthy -> app navigation may start
        private bool externalOpened;
        private bool dwmRounded;
        // Navigation tracking: kind intended for the next NavigationStarting ("splash" | "app" | "")
        // plus the active navigation's id/kind, so superseded or web-initiated navigations are ignored.
        private string intendedNavKind = "";
        private string activeNavKind = "";
        private ulong activeNavId;
        private bool hasActiveNav;
        private string splashHtml;        // cached splash.html (or embedded fallback)
        private string splashStatusText = "正在启动…";
        private string splashStatusState = "starting";
        private string splashErrorText;
        private bool nativeDialogActive;
        private IntPtr splashParkingOwner; // hidden owner WinForms assigns for ShowInTaskbar=false

        // OS-level fullscreen (in-app "场景全屏"): borderless window sized to the full monitor
        // bounds in Normal state, restoring the previous bounds/window state on exit.
        private bool isFullscreen;
        private bool preFullscreenWasMaximized;
        private Rectangle preFullscreenBounds;
        private FormWindowState preFullscreenState;
        private bool preFullscreenTopMost;

        public bool IsReadyShown { get { return readyShown; } }

        public MainForm()
        {
            root = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\');
            logDir = Path.Combine(root, "data", "logs");
            Directory.CreateDirectory(logDir);

            Text = "Virtual Path AI-Fab";
            // Borderless window hosting WebView2 for the whole lifetime: first the HTML splash popup
            // (small, top-most, no taskbar, non-resizable), later the main app window (resizable
            // WS_THICKFRAME + DWM rounded corners, custom title bar drawn by the web UI).
            FormBorderStyle = FormBorderStyle.None;
            BackColor = CSplashBg;
            ForeColor = Color.FromArgb(229, 231, 235);
            Font = new Font("Microsoft YaHei UI", 10f);
            StartPosition = FormStartPosition.Manual;
            AutoScaleMode = AutoScaleMode.None;
            try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch { }
            DoubleBuffered = true;
            ShowInTaskbar = false;
            TopMost = true;
            Size = new Size(540, 300);
            MinimumSize = Size.Empty;
        }

        // ------------------------------------------------------------------ lifecycle (web splash)

        // Called once from AppContext before the message loop starts. The window stays hidden until
        // the WebView2 splash HTML has finished navigating (SetVisibleCore guard below).
        public void BeginStartup()
        {
            AppendLog("launcher.log", "launcher startup (web splash)");
            EnterSplashWindow();
            BeginStart();
            InitWebViewAndSplashAsync();
        }

        public void BeginStart()
        {
            stopping = false;
            url = "";
            readyShown = false;
            servicesReady = false;
            externalOpened = false;
            intendedNavKind = "";
            activeNavKind = "";
            hasActiveNav = false;
            splashErrorText = null;
            SetSplashStatus("正在启动…", "starting");
            Thread t = new Thread(new ThreadStart(StartServices));
            t.IsBackground = true;
            t.Start();
        }

        // Retry: stop every child process, reset the window to the small splash popup, reload the
        // splash HTML fresh and start services again.
        public void RestartFromSplash()
        {
            if (IsDisposed) return;
            AppendLog("launcher.log", "restart from splash (splash:retry)");
            StopAll();
            servicesReady = false;
            externalOpened = false;
            splashErrorText = null;
            intendedNavKind = "";
            activeNavKind = "";
            hasActiveNav = false;
            splashDocReady = false;
            EnterSplashWindow();
            BeginStart();
            if (webView != null && !webViewBroken && webView.CoreWebView2 != null)
            {
                ShowSplashHtml();
            }
            else
            {
                webViewBroken = false;
                InitWebViewAndSplashAsync();
            }
        }

        // splash:exit -> stop services and close the (host) window; the app exits cleanly.
        private void ExitSplash()
        {
            AppendLog("launcher.log", "splash exit requested");
            StopAll();
            try
            {
                if (Visible) Close();
                else Application.Exit();
            }
            catch { try { Application.Exit(); } catch { } }
        }

        private void Ui(Action action)
        {
            if (IsDisposed) return;
            if (InvokeRequired) { try { BeginInvoke(action); } catch { } return; }
            action();
        }

        // Configure the single window as the small splash popup: 540x300 * DPI, centered on the
        // working area, top-most, hidden from the taskbar, non-resizable, rounded.
        private void EnterSplashWindow()
        {
            splashMode = true;
            readyShown = false;
            isFullscreen = false;
            try { UpdateStyles(); } catch { } // CreateParams drops WS_THICKFRAME / min / max boxes
            try { TopMost = true; } catch { }
            ApplyTaskbarMode(false); // hide from taskbar / Alt+Tab without recreating the window handle
            Text = "Virtual Path AI-Fab";
            if (WindowState != FormWindowState.Normal) WindowState = FormWindowState.Normal;
            ApplySplashSizing();
        }

        private void ApplySplashSizing()
        {
            float k = DpiK();
            int sw = (int)(540 * k), sh = (int)(300 * k);
            Rectangle area;
            try { area = Screen.FromControl(this).WorkingArea; } catch { area = Screen.PrimaryScreen.WorkingArea; }
            BackColor = CSplashBg;
            MinimumSize = Size.Empty;
            MaximumSize = Size.Empty;
            Bounds = new Rectangle(area.X + (area.Width - sw) / 2, area.Y + (area.Height - sh) / 2, sw, sh);
            ApplySplashRegion();
            AppendLog("launcher.log", "splash sizing: scale=" + k.ToString("0.##") + " window=" + Width + "x" + Height + " workingArea=" + area.Width + "x" + area.Height);
        }

        // Windows 11 rounds the physical window through DWM (anti-aliased). On Windows 10 the DWM
        // attribute is unsupported, so the splash phase falls back to a rounded window region; the
        // main app window is always rectangular again (region removed).
        private void ApplySplashRegion()
        {
            try
            {
                if (!splashMode || dwmRounded)
                {
                    System.Drawing.Region old = this.Region;
                    if (old != null)
                    {
                        this.Region = null;
                        try { old.Dispose(); } catch { }
                    }
                    return;
                }
                RectangleF r = new RectangleF(0, 0, Width, Height);
                using (GraphicsPath gp = RoundRect(r, 10f * DpiK()))
                {
                    System.Drawing.Region old = this.Region;
                    this.Region = new Region(gp);
                    if (old != null) { try { old.Dispose(); } catch { } }
                }
            }
            catch { }
        }

        // WinForms' Form.ShowInTaskbar recreates the window handle when changed at runtime (which
        // would also destroy/recreate the hosted WebView2 control). Toggle taskbar presence natively:
        // WS_EX_APPWINDOW forces the taskbar button; clearing it and restoring the hidden owner that
        // WinForms assigned for ShowInTaskbar=false hides the splash popup from taskbar and Alt+Tab.
        private void ApplyTaskbarMode(bool showInTaskbar)
        {
            try
            {
                if (!IsHandleCreated) return;
                int ex = GetWindowLong(Handle, GWL_EXSTYLE);
                int next = showInTaskbar ? (ex | WS_EX_APPWINDOW) : (ex & ~WS_EX_APPWINDOW);
                if (next != ex) SetWindowLong(Handle, GWL_EXSTYLE, next);
                IntPtr owner = showInTaskbar ? IntPtr.Zero : splashParkingOwner;
                if (GetWindowLongPtr(Handle, GWLP_HWNDPARENT) != owner) SetWindowLongPtr(Handle, GWLP_HWNDPARENT, owner);
                SetWindowPos(Handle, IntPtr.Zero, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED);
            }
            catch { }
        }

        private static GraphicsPath RoundRect(RectangleF r, float radius)
        {
            GraphicsPath path = new GraphicsPath();
            float d = radius * 2f;
            if (d > r.Width) d = r.Width;
            if (d > r.Height) d = r.Height;
            path.AddArc(r.X, r.Y, d, d, 180, 90);
            path.AddArc(r.Right - d, r.Y, d, d, 270, 90);
            path.AddArc(r.Right - d, r.Bottom - d, d, d, 0, 90);
            path.AddArc(r.X, r.Bottom - d, d, d, 90, 90);
            path.CloseFigure();
            return path;
        }

        private static int PickFreePort()
        {
            return PickFreePortExcept(0);
        }

        private static int PickFreePortExcept(int excluded)
        {
            // Ask the OS for an ephemeral port. Reserved/excluded ranges (Hyper-V, WinNAT, ...)
            // make bind fail with SocketException; in that case just ask again a few times.
            for (int attempt = 0; attempt < 32; attempt++)
            {
                TcpListener listener = null;
                try
                {
                    listener = new TcpListener(IPAddress.Loopback, 0);
                    listener.Start();
                    int port = ((IPEndPoint)listener.LocalEndpoint).Port;
                    try { listener.Stop(); } catch { }
                    if (port != excluded) return port;
                }
                catch (SocketException)
                {
                    try { if (listener != null) listener.Stop(); } catch { }
                }
                Thread.Sleep(10);
            }

            // Deterministic fallback: scan the dynamic range from a rotating start offset.
            int offset = (Environment.TickCount & 0x7FFFFFFF) % 16384;
            for (int i = 0; i < 16384; i++)
            {
                int port = 49152 + ((offset + i) % 16384);
                if (port == excluded) continue;
                TcpListener probe = null;
                try
                {
                    probe = new TcpListener(IPAddress.Loopback, port);
                    probe.Start();
                    try { probe.Stop(); } catch { }
                    return port;
                }
                catch (SocketException)
                {
                    try { if (probe != null) probe.Stop(); } catch { }
                }
            }
            throw new InvalidOperationException("无法找到空闲的本地端口");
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
                backendPort = PickFreePort();
                simPort = PickFreePortExcept(backendPort);
                AppendLog("launcher.log", "ports initial: sim=" + simPort + " backend=" + backendPort);

                // The sim may lose a port race to another process between probing and the JVM
                // binding it: retry on a fresh port (never the backend port), 3 attempts total.
                bool simOk = false;
                int simAttempts = 0;
                for (int attempt = 1; attempt <= 3; attempt++)
                {
                    if (attempt > 1)
                    {
                        simPort = PickFreePortExcept(backendPort);
                        AppendLog("launcher.log", "sim retry attempt " + attempt + " port=" + simPort);
                    }
                    simAttempts = attempt;
                    try { simOk = StartSim(); }
                    catch (Exception ex)
                    {
                        simOk = false;
                        AppendLog("launcher.log", "sim start error attempt=" + attempt + " port=" + simPort + ": " + ex.Message);
                    }
                    if (simOk) break;
                    if (stopping) return;
                    AppendLog("launcher.log", "sim attempt " + attempt + " failed port=" + simPort);
                }
                if (stopping) return;
                AppendLog("launcher.log", "sim final port=" + simPort + " ready=" + simOk + " attempts=" + simAttempts);

                // The backend port can also lose a race to another process between probing and
                // uvicorn binding it: fail fast (process exit is detected by WaitHttp) and retry
                // on a fresh port distinct from the sim port, 3 attempts total.
                string simUrl = simOk ? "http://127.0.0.1:" + simPort : "http://127.0.0.1:9";
                bool backendOk = false;
                for (int bAttempt = 1; bAttempt <= 3; bAttempt++)
                {
                    StartBackend(simUrl);
                    if (stopping) return;
                    Process backendWatch = backendProc;
                    if (WaitHttp("http://127.0.0.1:" + backendPort + "/api/health", 120, backendWatch))
                    {
                        backendOk = true;
                        break;
                    }
                    if (stopping) return;
                    bool exited = ProcessHasExited(backendWatch);
                    int code = -1;
                    try { if (exited) code = backendWatch.ExitCode; } catch { }
                    AppendLog("launcher.log", "backend attempt " + bAttempt + " failed port=" + backendPort + " exited=" + exited + " exitCode=" + code);
                    KillProc(backendWatch);
                    if (backendProc == backendWatch) backendProc = null;
                    if (bAttempt >= 3)
                    {
                        if (exited) throw new Exception("后端进程启动失败（退出码 " + code + "，端口 " + backendPort + "，详见 data\\logs\\backend.log）");
                        throw new Exception("后端未在 120 秒内就绪（详见 data\\logs\\backend.log）");
                    }
                    backendPort = PickFreePortExcept(simPort);
                    AppendLog("launcher.log", "backend retry attempt " + (bAttempt + 1) + " port=" + backendPort);
                    SetSplashStatus("正在启动…", "starting");
                }
                if (!backendOk || stopping) return;
                url = "http://127.0.0.1:" + backendPort + "/";
                AppendLog("launcher.log", "backend ready url=" + url);
                SetSplashStatus("即将就绪", "ready");
                Ui(delegate { OnServicesReady(); });
            }
            catch (Exception ex)
            {
                AppendLog("launcher.log", "startup failed: " + ex);
                if (!stopping) Ui(delegate { ShowStartupError(ex.Message); });
            }
        }

        private void ShowStartupError(string message)
        {
            if (InvokeRequired) { try { BeginInvoke(new Action<string>(ShowStartupError), message); } catch { } return; }
            if (stopping) return;
            if (string.IsNullOrEmpty(message)) message = "启动失败";
            AppendLog("launcher.log", "show startup error: " + message);
            splashErrorText = message;
            splashStatusText = "启动失败";
            splashStatusState = "error";
            if (webViewBroken)
            {
                ShowNativeErrorDialog(message);
                return;
            }
            if (!splashMode || readyShown) EnterSplashWindow();
            if (splashDocReady)
            {
                ExecSplashScript("window.vpSplash && window.vpSplash.setError(" + JsString(message) + ");");
                return;
            }
            // Splash HTML not ready yet: the pending error is pushed by OnSplashHtmlReady. If no
            // splash navigation is in flight (e.g. WebView2 still starting up), request one.
            if (webView != null && webView.CoreWebView2 != null && !hasActiveNav && intendedNavKind.Length == 0) ShowSplashHtml();
        }

        // ------------------------------------------------------------------ borderless chrome

        protected override CreateParams CreateParams
        {
            get
            {
                CreateParams cp = base.CreateParams;
                if (splashMode)
                {
                    // Small splash popup: no thick frame, no min/max boxes (not resizable, cannot be
                    // maximized through Aero Snap / Win+Up while the splash is showing).
                    cp.Style &= ~(0x00020000 | 0x00010000 | 0x00040000); // ~(MINIMIZEBOX | MAXIMIZEBOX | THICKFRAME)
                }
                else
                {
                    cp.Style |= 0x00020000 | 0x00010000 | 0x00040000; // WS_MINIMIZEBOX | WS_MAXIMIZEBOX | WS_THICKFRAME
                }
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
                int hr = DwmSetWindowAttribute(Handle, DWMWA_WINDOW_CORNER_PREFERENCE, ref round, sizeof(int));
                dwmRounded = (hr == 0);
            }
            catch { }
            try
            {
                // WinForms owns the splash window through a hidden parking window while
                // ShowInTaskbar=false; remember it so ApplyTaskbarMode(false) can hide the taskbar
                // button again without recreating the handle.
                if (splashMode) splashParkingOwner = GetWindowLongPtr(Handle, GWLP_HWNDPARENT);
            }
            catch { }
        }

        protected override void WndProc(ref Message m)
        {
            if (m.Msg == WM_NCCALCSIZE && m.WParam != IntPtr.Zero)
            {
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
                            // Normal/maximized windows stay inside the working area (taskbar visible);
                            // in scene fullscreen the tracking limit must cover the whole monitor.
                            int left = isFullscreen ? mi.rcMonitor.Left : mi.rcWork.Left;
                            int top = isFullscreen ? mi.rcMonitor.Top : mi.rcWork.Top;
                            int right = isFullscreen ? mi.rcMonitor.Right : mi.rcWork.Right;
                            int bottom = isFullscreen ? mi.rcMonitor.Bottom : mi.rcWork.Bottom;
                            mmi.ptMaxPosition.X = left - mi.rcMonitor.Left;
                            mmi.ptMaxPosition.Y = top - mi.rcMonitor.Top;
                            mmi.ptMaxSize.X = right - left;
                            mmi.ptMaxSize.Y = bottom - top;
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

        private float DpiK()
        {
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

        // Guard against any premature visibility: the window stays hidden until the WebView2 splash
        // HTML has finished navigating (or the main app window is ready). The splash itself paints
        // inside the same window, so there is never a blank dark window in front of it.
        protected override void SetVisibleCore(bool value)
        {
            if (value && !readyShown && !splashHtmlReady)
            {
                base.SetVisibleCore(false);
                return;
            }
            base.SetVisibleCore(value);
        }

        // App phase: the same window stops being the small top-most splash popup and becomes the
        // main borderless app window (DPI-sized, taskbar entry, resizable, not top-most). Only called
        // after the app URL navigation completed successfully.
        private void FinalizeMainWindow()
        {
            if (readyShown || stopping) return;
            readyShown = true;
            splashMode = false;
            splashDocReady = false;
            intendedNavKind = "";
            activeNavKind = "";
            hasActiveNav = false;
            try { UpdateStyles(); } catch { } // CreateParams restores WS_THICKFRAME / min / max boxes
            try { TopMost = false; } catch { }
            BackColor = CAppBg;
            ApplyDpiSizing();
            ApplySplashRegion(); // removes the Windows 10 rounded splash region
            if (!Visible) Show();
            WindowState = FormWindowState.Normal;
            ApplyTaskbarMode(true); // real taskbar button + Alt+Tab entry, window handle preserved
            WebView2 wv = webView;
            if (wv != null)
            {
                wv.Visible = true;
                wv.BringToFront();
                try { wv.Focus(); } catch { }
            }
            Activate();
            BringToFront();
            AppendLog("launcher.log", "main window shown");
            NotifyWindowState();
        }

        private void NotifyWindowState()
        {
            if (splashMode) return; // window state messages only apply to the app UI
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
            if (isFullscreen)
            {
                // A maximize/restore request while fullscreen exits fullscreen instead of stacking states.
                ExitFullscreen();
                return;
            }
            if (WindowState == FormWindowState.Maximized)
            {
                WindowState = FormWindowState.Normal;
            }
            else
            {
                if (WindowState == FormWindowState.Minimized) WindowState = FormWindowState.Normal;
                WindowState = FormWindowState.Maximized;
            }
            NotifyWindowState();
        }

        // ------------------------------------------------------------------ fullscreen

        private void EnterFullscreen()
        {
            if (isFullscreen || !readyShown || splashMode) return;

            // Snapshot the pre-fullscreen window state (a minimized window re-enters as Normal).
            preFullscreenWasMaximized = (WindowState == FormWindowState.Maximized);
            if (WindowState == FormWindowState.Minimized) WindowState = FormWindowState.Normal;
            preFullscreenState = WindowState;
            preFullscreenBounds = Rectangle.Empty;
            if (!preFullscreenWasMaximized)
            {
                preFullscreenBounds = Bounds;
            }
            else
            {
                Rectangle rb = RestoreBounds;
                if (rb.Width > 0 && rb.Height > 0) preFullscreenBounds = rb;
            }

            preFullscreenTopMost = TopMost;
            isFullscreen = true;
            if (WindowState == FormWindowState.Maximized)
            {
                // Leave Maximized first: in Normal state Bounds can be set to the full monitor
                // rectangle (including the taskbar area) without being clamped to the work area.
                WindowState = FormWindowState.Normal;
            }
            Rectangle monitorBounds = Screen.FromControl(this).Bounds; // full monitor, taskbar included
            try { TopMost = true; } catch { }
            Bounds = monitorBounds;
            // WinForms can clamp a borderless form's Bounds to the working area (leaving the taskbar
            // visible); position the native window explicitly to cover the whole monitor.
            try
            {
                SetWindowPos(Handle, new IntPtr(-1), monitorBounds.X, monitorBounds.Y, monitorBounds.Width, monitorBounds.Height, 0x0040);
            }
            catch { }
            try { BringToFront(); Activate(); } catch { }
            NotifyWindowState();
            AppendLog("launcher.log", "fullscreen enter bounds=" + Width + "x" + Height + " maximizedBefore=" + preFullscreenWasMaximized);
        }

        private void ExitFullscreen()
        {
            if (!isFullscreen) return;
            isFullscreen = false;
            try
            {
                if (WindowState != FormWindowState.Normal) WindowState = FormWindowState.Normal;
                if (preFullscreenWasMaximized)
                {
                    // Put the original restore bounds back first so a later "restore down" from
                    // maximized returns to them instead of the full-monitor rectangle.
                    if (preFullscreenBounds.Width > 0 && preFullscreenBounds.Height > 0) RestoreNormalBounds(preFullscreenBounds);
                    // Back to maximized; WM_GETMINMAXINFO sizes it to the current monitor work area.
                    WindowState = FormWindowState.Maximized;
                }
                else
                {
                    RestoreNormalBounds(preFullscreenBounds);
                }
            }
            catch { }
            try { TopMost = preFullscreenTopMost; } catch { }
            try { Activate(); } catch { }
            NotifyWindowState();
            AppendLog("launcher.log", "fullscreen exit bounds=" + Width + "x" + Height + " wasMaximized=" + preFullscreenWasMaximized + " stateBefore=" + preFullscreenState);
        }

        private void RestoreNormalBounds(Rectangle saved)
        {
            Rectangle work;
            try { work = (saved.Width > 0 && saved.Height > 0) ? Screen.FromRectangle(saved).WorkingArea : Screen.FromControl(this).WorkingArea; }
            catch { work = Screen.PrimaryScreen.WorkingArea; }

            bool usable = saved.Width > 0 && saved.Height > 0;
            if (usable)
            {
                Rectangle visible = Rectangle.Intersect(saved, work);
                usable = visible.Width >= 80 && visible.Height >= 40;
            }
            if (!usable)
            {
                // Saved rect is empty or off-screen (e.g. the monitor was disconnected): fall back
                // to a sane normal size centered on the current screen's working area.
                Rectangle area;
                try { area = Screen.FromControl(this).WorkingArea; } catch { area = Screen.PrimaryScreen.WorkingArea; }
                int w = Math.Min(Math.Max(MinimumSize.Width, 1200), area.Width);
                int h = Math.Min(Math.Max(MinimumSize.Height, 760), area.Height);
                if (w < 1) w = area.Width;
                if (h < 1) h = area.Height;
                Bounds = new Rectangle(area.X + (area.Width - w) / 2, area.Y + (area.Height - h) / 2, w, h);
                return;
            }

            // Clamp into the working area of the screen that holds most of the saved rectangle.
            int width = Math.Min(saved.Width, work.Width);
            int height = Math.Min(saved.Height, work.Height);
            int x = saved.Left;
            int y = saved.Top;
            if (x + width > work.Right) x = work.Right - width;
            if (x < work.Left) x = work.Left;
            if (y + height > work.Bottom) y = work.Bottom - height;
            if (y < work.Top) y = work.Top;
            Bounds = new Rectangle(x, y, width, height);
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

        private void HandleWebMessage(string message)
        {
            if (string.IsNullOrEmpty(message)) return;
            string msg = message.Trim().Trim('"');

            // Splash-phase bridge (splash.html): "splash:retry" / "splash:exit".
            if (msg.StartsWith("splash:"))
            {
                AppendLog("launcher.log", "splash message: " + msg);
                if (readyShown && !splashMode) return; // app UI active: ignore stray splash messages
                if (msg == "splash:retry") Ui(delegate { RestartFromSplash(); });
                else if (msg == "splash:exit") Ui(delegate { ExitSplash(); });
                return;
            }

            // App-phase bridge: "win:minimize" / "win:toggleMax" / "win:close" / "win:drag" /
            // "win:fullscreen:enter" / "win:fullscreen:exit". Logged always, acted on only once the
            // main app window is active.
            if (msg.StartsWith("win:")) AppendLog("launcher.log", "window message: " + msg);
            if (splashMode || !readyShown) return;
            if (msg == "win:minimize")
            {
                Ui(delegate
                {
                    // Leave fullscreen first so restoring from the taskbar returns to the saved size/state.
                    if (isFullscreen) ExitFullscreen();
                    WindowState = FormWindowState.Minimized;
                });
            }
            else if (msg == "win:toggleMax") Ui(delegate { ToggleMaximize(); });
            else if (msg == "win:close") Ui(delegate { Close(); });
            else if (msg == "win:drag") Ui(delegate { if (!isFullscreen) StartNativeDrag(); });
            else if (msg == "win:fullscreen:enter") Ui(delegate { EnterFullscreen(); });
            else if (msg == "win:fullscreen:exit") Ui(delegate { ExitFullscreen(); });
        }

        protected override void OnFormClosing(FormClosingEventArgs e)
        {
            StopAll();
            base.OnFormClosing(e);
        }

        // ------------------------------------------------------------------ splash bridge (host -> HTML)

        // Pushes the single short status line to splash.html. Safe to call from any thread and at
        // any time: until the splash document is loaded (splashDocReady) the value is only stored
        // and PushSplashState() delivers it once NavigationCompleted fires.
        private void SetSplashStatus(string text, string state)
        {
            if (InvokeRequired) { try { BeginInvoke(new Action<string, string>(SetSplashStatus), text, state); } catch { } return; }
            if (text == null) text = "";
            if (string.IsNullOrEmpty(state)) state = "starting";
            splashStatusText = text;
            splashStatusState = state;
            if (splashDocReady && splashErrorText == null)
            {
                ExecSplashScript("window.vpSplash && window.vpSplash.setStatus(" + JsString(text) + "," + JsString(state) + ");");
            }
        }

        private void PushSplashState()
        {
            // Called on the UI thread right after the splash HTML finished navigating.
            if (splashErrorText != null)
            {
                ExecSplashScript("window.vpSplash && window.vpSplash.setError(" + JsString(splashErrorText) + ");");
            }
            else
            {
                ExecSplashScript("window.vpSplash && window.vpSplash.setStatus(" + JsString(splashStatusText) + "," + JsString(splashStatusState) + ");");
            }
        }

        private void ExecSplashScript(string js)
        {
            try
            {
                WebView2 wv = webView;
                if (wv == null || wv.CoreWebView2 == null) return;
                wv.CoreWebView2.ExecuteScriptAsync(js).ContinueWith(delegate(Task<string> t)
                {
                    // Observe faults: navigation can cancel queued script calls, which is harmless.
                    try { if (t.IsFaulted && t.Exception != null) { } }
                    catch { }
                });
            }
            catch { }
        }

        // Safe JS string literal (JSON escaping + <, >, U+2028/U+2029) for ExecuteScriptAsync.
        private static string JsString(string value)
        {
            if (value == null) return "null";
            StringBuilder sb = new StringBuilder(value.Length + 16);
            sb.Append('"');
            for (int i = 0; i < value.Length; i++)
            {
                char c = value[i];
                switch (c)
                {
                    case '\\': sb.Append("\\\\"); break;
                    case '"': sb.Append("\\\""); break;
                    case '\n': sb.Append("\\n"); break;
                    case '\r': sb.Append("\\r"); break;
                    case '\t': sb.Append("\\t"); break;
                    case '\b': sb.Append("\\b"); break;
                    case '\f': sb.Append("\\f"); break;
                    default:
                        if (c < ' ' || c == '<' || c == '>' || c == '\u2028' || c == '\u2029')
                            sb.Append("\\u").Append(((int)c).ToString("x4"));
                        else
                            sb.Append(c);
                        break;
                }
            }
            sb.Append('"');
            return sb.ToString();
        }

        // Reads splash.html next to the exe (UTF-8). If it is missing or invalid, falls back to the
        // embedded minimal page below so the app never breaks even when splash.html was not copied.
        private string LoadSplashHtml()
        {
            if (splashHtml != null) return splashHtml;
            try
            {
                string path = Path.Combine(root, "splash.html");
                if (File.Exists(path))
                {
                    string html = File.ReadAllText(path, Encoding.UTF8);
                    if (html != null && html.IndexOf("vpSplash", StringComparison.Ordinal) >= 0)
                    {
                        splashHtml = html;
                        AppendLog("launcher.log", "splash html loaded path=" + path + " chars=" + html.Length);
                        return splashHtml;
                    }
                    AppendLog("launcher.log", "splash.html lacks the vpSplash API; using embedded fallback");
                }
                else
                {
                    AppendLog("launcher.log", "splash.html not found at " + path + "; using embedded fallback");
                }
            }
            catch (Exception ex)
            {
                AppendLog("launcher.log", "splash.html read failed: " + ex.Message + "; using embedded fallback");
            }
            splashHtml = FallbackSplashHtml;
            return splashHtml;
        }

        // Minimal self-contained fallback splash (same vpSplash API + splash:retry / splash:exit).
        private const string FallbackSplashHtml = @"<!DOCTYPE html>
<html lang=""zh-CN""><head><meta charset=""utf-8""><title>Virtual Path AI-Fab</title>
<style>
html,body{margin:0;height:100%;overflow:hidden;background:#06131F;color:#EDF3F8;font-family:'Segoe UI','Microsoft YaHei UI','PingFang SC',Arial,sans-serif;-webkit-user-select:none;user-select:none}
#wrap{position:relative;box-sizing:border-box;height:100%;padding:34px 36px 14px;display:flex;flex-direction:column;background:radial-gradient(120% 130% at 80% 0%,rgba(84,169,220,.36),rgba(84,169,220,0) 55%),linear-gradient(135deg,#06131F 0%,#0B2843 52%,#123B5C 100%)}
#brand{display:flex;align-items:center;gap:16px;height:44px}
#tile{width:44px;height:44px;border-radius:12px;background:linear-gradient(135deg,#54A9DC,#2F86C4 32%,#1F6FB2 66%,#123B5C);display:flex;align-items:center;justify-content:center;box-shadow:0 6px 16px rgba(2,9,17,.35)}
#title{margin:0;font-size:21px;font-weight:700;color:#F4F7FA;white-space:nowrap}
#title span{color:#67BBE9}
#spacer{flex:1}
#status{display:flex;align-items:center;gap:11px;height:20px;margin-bottom:14px;font-size:13px;color:#EDF3F8}
#dot{width:7px;height:7px;border-radius:50%;background:#54A9DC;box-shadow:0 0 8px rgba(84,169,220,.6)}
body[data-state='loading'] #dot{background:#67BBE9}body[data-state='ready'] #dot{background:#DCE6EF}body[data-state='error'] #dot{background:#EEA4AE}body[data-state='error'] #status{color:#FAD2D6}
#err{display:none;box-sizing:border-box;min-height:92px;padding:12px 16px 12px 19px;border-radius:10px;border:1px solid rgba(238,164,174,.42);background:rgba(6,19,31,.55);overflow:hidden}
#errorText{margin:0;color:#F4F7FA;font-size:12.5px;line-height:1.46;word-break:break-word;overflow-wrap:anywhere;display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:4;overflow:hidden}
#hint{display:none;margin:7px 0 0 4px;font-size:11px;color:rgba(220,230,239,.62)}
body[data-state='error'] #err{display:block}body[data-state='error'] #hint{display:block}
#bar{height:4px;border-radius:999px;background:rgba(220,230,239,.16);overflow:hidden;position:relative}
#bar i{position:absolute;left:0;top:0;height:100%;width:36%;border-radius:999px;background:linear-gradient(90deg,rgba(31,111,178,0),rgba(47,134,196,.55) 16%,#54A9DC 42%,#67BBE9 66%,rgba(255,255,255,.84) 80%,rgba(103,187,233,0));animation:sh 2.94s linear infinite}
body[data-state='error'] #bar{display:none}
@keyframes sh{0%{transform:translateX(-105%)}100%{transform:translateX(283%)}}
#foot{display:flex;align-items:center;justify-content:space-between;height:30px;margin-top:22px}
body[data-state='error'] #foot{margin-top:14px}
#ver{font-size:11px;color:rgba(220,230,239,.55);padding-left:2px}
#acts{display:flex;gap:8px}
button{display:inline-flex;align-items:center;justify-content:center;box-sizing:border-box;height:30px;min-width:84px;padding:0 18px;border-radius:9px;font-family:inherit;font-size:12.5px;line-height:1;cursor:pointer;white-space:nowrap}
#retry{display:none;border:1px solid rgba(170,222,247,.78);background:linear-gradient(180deg,#3C99D3,#2F86C4 58%,#1F6FB2);color:#F4F7FA;font-weight:700}
body[data-state='error'] #retry{display:inline-flex}
#exit{border:1px solid rgba(220,230,239,.34);background:rgba(18,46,72,.66);color:#DCE6EF}
#exit:hover{background:rgba(26,62,94,.82);color:#F4F7FA}
</style></head>
<body data-state=""starting""><div id=""wrap"">
<div id=""brand""><div id=""tile""><svg viewBox=""0 0 44 44"" width=""44"" height=""44"" aria-hidden=""true""><polygon points=""24.64,6.6 12.32,24.2 20.24,24.2 18.04,37.4 32.12,18.92 23.76,18.92 26.4,6.6"" fill=""#F4F7FA""/></svg></div><h1 id=""title"">Virtual Path <span>AI-Fab</span></h1></div>
<div id=""spacer""></div>
<div id=""status""><span id=""dot""></span><span id=""statusText"" aria-live=""polite"">正在启动…</span></div>
<div id=""err""><p id=""errorText""></p></div>
<div id=""hint"">日志目录：data\logs</div>
<div id=""bar""><i></i></div>
<div id=""foot""><span id=""ver"">v0.1.0</span><div id=""acts""><button id=""retry"" type=""button"">重试</button><button id=""exit"" type=""button"">退出</button></div></div>
</div>
<script>
(function(){
var STATES={starting:1,loading:1,ready:1,error:1},state='starting';
var stEl=document.getElementById('statusText'),erEl=document.getElementById('errorText');
function send(m){try{if(window.chrome&&window.chrome.webview&&window.chrome.webview.postMessage)window.chrome.webview.postMessage(m);}catch(e){}}
function apply(s){state=STATES[s]?s:'starting';document.body.setAttribute('data-state',state);}
function setStatus(t,s){apply(s);var msg=(t===undefined||t===null||t==='')?(state==='error'?'启动失败':'正在启动…'):String(t);stEl.textContent=msg;if(state==='error'){if(!erEl.textContent)erEl.textContent=msg;}else{erEl.textContent='';}}
function setError(m){apply('error');stEl.textContent='启动失败';erEl.textContent=(m===undefined||m===null||m==='')?'启动失败':String(m);}
function reset(){apply('starting');stEl.textContent='正在启动…';erEl.textContent='';}
document.getElementById('retry').addEventListener('click',function(){send('splash:retry');});
document.getElementById('exit').addEventListener('click',function(){send('splash:exit');});
document.addEventListener('keydown',function(e){if(e.repeat)return;if(e.key==='Escape'||e.key==='Esc'||e.keyCode===27){e.preventDefault();send('splash:exit');}else if(state==='error'&&(e.key==='Enter'||e.keyCode===13)){e.preventDefault();send('splash:retry');}});
window.vpSplash={setStatus:setStatus,setError:setError,reset:reset};
reset();
})();
</script></body></html>";

        // Native fallback when splash.html cannot be shown (WebView2 runtime missing or splash
        // navigation failed). Retry restarts everything; Cancel exits cleanly.
        private void ShowNativeErrorDialog(string message)
        {
            if (nativeDialogActive) return; // never stack fallback dialogs (modal loops pump messages)
            nativeDialogActive = true;
            try
            {
                // Make sure the (small) host window is visible as the dialog owner.
                if (!Visible && (splashHtmlReady || splashMode))
                {
                    if (splashMode) { splashHtmlReady = true; }
                    try { if (splashMode) TopMost = true; if (!Visible) Show(); } catch { }
                }
                DialogResult r = MessageBox.Show(this, (message ?? "启动失败") + "\n\n点击“重试”重新启动本地服务，点击“取消”退出。", "Virtual Path AI-Fab 启动失败", MessageBoxButtons.RetryCancel, MessageBoxIcon.Error);
                if (r == DialogResult.Retry)
                {
                    RestartFromSplash();
                }
                else
                {
                    StopAll();
                    try { if (Visible) Close(); else Application.Exit(); } catch { try { Application.Exit(); } catch { } }
                }
            }
            catch { }
            finally { nativeDialogActive = false; }
        }

        // Called on the UI thread once the backend answers /api/health (url is set).
        private void OnServicesReady()
        {
            if (stopping) return;
            servicesReady = true;
            if (webViewBroken)
            {
                if (OpenExternalApp()) ShowExternalBrowserNotice();
                else ShowNativeErrorDialog("本地服务已就绪，但无法在系统浏览器中打开界面：" + url);
                return;
            }
            if (webView == null || webView.CoreWebView2 == null) return; // WebView2 still initializing
            if (!splashDocReady) return; // splash HTML still loading; OnSplashHtmlReady continues
            NavigateApp();
        }

        private bool OpenExternalApp()
        {
            if (url.Length == 0 || externalOpened) return false;
            try
            {
                Process.Start(url);
                externalOpened = true;
                AppendLog("launcher.log", "opened local UI in default browser: " + url);
                return true;
            }
            catch (Exception ex)
            {
                AppendLog("launcher.log", "open default browser failed: " + ex.Message);
                return false;
            }
        }

        private void ShowExternalBrowserNotice()
        {
            try
            {
                MessageBox.Show(this, "本地服务已就绪，已在系统浏览器中打开界面。\n关闭本窗口将停止本地服务并退出程序。", "Virtual Path AI-Fab", MessageBoxButtons.OK, MessageBoxIcon.Information);
            }
            catch { }
        }

        // WebView2 could not be initialized / shown: keep the small window alive as the session
        // anchor and open the local UI in the system browser once the backend is healthy.
        private void OnWebViewUnavailable(Exception ex)
        {
            if (stopping || IsDisposed) return;
            AppendLog("launcher.log", "webview2 unavailable; using system browser fallback");
            try
            {
                splashHtmlReady = true; // allow SetVisibleCore to reveal the small anchor window
                TopMost = true;
                Text = "Virtual Path AI-Fab（系统浏览器模式）";
                if (!Visible) Show();
                ApplyTaskbarMode(true); // show the anchor window in the taskbar so it can be closed
                Activate();
                BringToFront();
            }
            catch { }
            if (splashErrorText != null)
            {
                // Startup already failed while WebView2 was initializing: native error dialog.
                ShowNativeErrorDialog(splashErrorText);
                return;
            }
            try
            {
                string detail = ex != null ? ("\n\n" + ex.Message) : "";
                MessageBox.Show(this, "内嵌界面初始化失败（可能缺少 WebView2 运行时）。\n本地服务就绪后将在系统浏览器中打开界面；关闭本窗口将退出程序。" + detail, "Virtual Path AI-Fab", MessageBoxButtons.OK, MessageBoxIcon.Warning);
            }
            catch { }
            if (servicesReady || url.Length > 0)
            {
                if (OpenExternalApp()) ShowExternalBrowserNotice();
            }
        }

        // ------------------------------------------------------------------ WebView2 (splash + app share one control)

        private async void InitWebViewAndSplashAsync()
        {
            if (webViewInitPending) return;
            webViewInitPending = true;
            try
            {
                if (webView != null && webView.CoreWebView2 == null)
                {
                    // A previous initialization did not complete: recreate the control cleanly.
                    try { Controls.Remove(webView); webView.Dispose(); } catch { }
                    webView = null;
                }
                if (webView == null)
                {
                    string userData = Path.Combine(root, "data", "webview2");
                    Directory.CreateDirectory(userData);
                    CoreWebView2Environment env = await CoreWebView2Environment.CreateAsync(null, userData);

                    WebView2 wv = new WebView2();
                    wv.Dock = DockStyle.Fill;
                    wv.DefaultBackgroundColor = CSplashBg; // deep ink: blends with splash.html's first paint
                    wv.Visible = true;
                    Controls.Add(wv);
                    webView = wv;

                    await wv.EnsureCoreWebView2Async(env);
                    CoreWebView2 core = wv.CoreWebView2;
                    core.Settings.IsStatusBarEnabled = false;
                    core.Settings.AreDefaultContextMenusEnabled = false;
                    core.Settings.IsZoomControlEnabled = false;
                    core.Settings.AreDevToolsEnabled = false;
                    core.Settings.IsPasswordAutosaveEnabled = false;
                    core.Settings.IsGeneralAutofillEnabled = false;
                    core.Settings.AreBrowserAcceleratorKeysEnabled = true;
                    wv.ZoomFactor = 1.0;

                    // Message bridge: splash phase posts "splash:retry" / "splash:exit"; the app phase
                    // posts "win:minimize" / "win:toggleMax" / "win:close" / "win:drag" /
                    // "win:fullscreen:enter" / "win:fullscreen:exit".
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
                    core.NavigationStarting += OnWebNavigationStarting;
                    core.NavigationCompleted += OnWebNavigationCompleted;
                }
                if (stopping) return;
                ShowSplashHtml();
            }
            catch (Exception ex)
            {
                AppendLog("launcher.log", "webview2 init failed: " + ex);
                webViewBroken = true;
                if (webView != null)
                {
                    try { Controls.Remove(webView); webView.Dispose(); } catch { }
                    webView = null;
                }
                intendedNavKind = "";
                activeNavKind = "";
                hasActiveNav = false;
                splashDocReady = false;
                Exception captured = ex;
                try { BeginInvoke(new Action<Exception>(OnWebViewUnavailable), captured); }
                catch { OnWebViewUnavailable(captured); }
            }
            finally
            {
                webViewInitPending = false;
            }
        }

        // Loads the splash page into the WebView2 (file content or embedded fallback via NavigateToString).
        private void ShowSplashHtml()
        {
            if (stopping) return;
            WebView2 wv = webView;
            if (wv == null || wv.CoreWebView2 == null || webViewBroken) return;
            try
            {
                wv.DefaultBackgroundColor = CSplashBg;
                wv.Visible = true;
                splashDocReady = false;
                intendedNavKind = "splash";
                wv.CoreWebView2.NavigateToString(LoadSplashHtml());
                AppendLog("launcher.log", "splash html navigating");
            }
            catch (Exception ex)
            {
                AppendLog("launcher.log", "splash html navigate failed: " + ex.Message);
                intendedNavKind = "";
                OnSplashHtmlFailed("启动界面加载失败（" + ex.Message + "）");
            }
        }

        private void ShowSplashWindow()
        {
            try
            {
                WebView2 wv = webView;
                if (splashMode) { try { TopMost = true; } catch { } }
                if (wv != null)
                {
                    wv.Visible = true;
                    wv.BringToFront();
                }
                if (!Visible) Show();
                if (WindowState != FormWindowState.Normal) WindowState = FormWindowState.Normal;
                Activate();
                BringToFront();
                if (wv != null) { try { wv.Focus(); } catch { } }
                AppendLog("launcher.log", "splash window shown bounds=" + Width + "x" + Height + " topmost=" + TopMost);
            }
            catch (Exception ex)
            {
                AppendLog("launcher.log", "splash window show failed: " + ex.Message);
            }
        }

        private void OnSplashHtmlReady()
        {
            if (stopping) return;
            splashDocReady = true;
            splashHtmlReady = true;
            ShowSplashWindow();
            if (splashErrorText == null && servicesReady && url.Length > 0)
            {
                NavigateApp(); // services became ready before the splash HTML finished painting
                return;
            }
            PushSplashState();
        }

        private void OnSplashHtmlFailed(string message)
        {
            if (stopping) return;
            AppendLog("launcher.log", "splash html navigation failed: " + message);
            splashErrorText = message;
            splashStatusText = "启动失败";
            splashStatusState = "error";
            splashHtmlReady = true; // let the window show as owner of the native fallback dialog
            try
            {
                if (splashMode) { try { TopMost = true; } catch { } }
                if (!Visible) Show();
            }
            catch { }
            ShowNativeErrorDialog(message);
        }

        private void OnWebNavigationStarting(object sender, CoreWebView2NavigationStartingEventArgs e)
        {
            // Redirects belong to the active launcher-initiated navigation; everything else claims
            // the intended kind (only non-empty for NavigateToString / app Navigate started here).
            string kind;
            if (e.IsRedirected && hasActiveNav)
            {
                kind = activeNavKind;
            }
            else
            {
                kind = intendedNavKind ?? "";
                intendedNavKind = "";
            }
            activeNavKind = kind;
            activeNavId = e.NavigationId;
            hasActiveNav = true;
            AppendLog("launcher.log", "webview navigation starting id=" + e.NavigationId + " kind=" + (kind.Length > 0 ? kind : "other") + (e.IsRedirected ? " redirect=true" : ""));
        }

        private void OnWebNavigationCompleted(object sender, CoreWebView2NavigationCompletedEventArgs e)
        {
            bool current = hasActiveNav && e.NavigationId == activeNavId;
            if (!e.IsSuccess && e.WebErrorStatus == CoreWebView2WebErrorStatus.OperationCanceled)
            {
                // A superseded navigation (e.g. a second click on retry). If it was the active one,
                // release it; a newer launcher navigation claims the slot via NavigationStarting.
                if (current) { hasActiveNav = false; activeNavKind = ""; }
                AppendLog("launcher.log", "webview navigation cancelled id=" + e.NavigationId + " current=" + current);
                return;
            }
            if (!current)
            {
                AppendLog("launcher.log", "webview navigation completed (stale/other) success=" + e.IsSuccess + " id=" + e.NavigationId);
                return;
            }
            string kind = activeNavKind;
            hasActiveNav = false;
            activeNavKind = "";
            if (kind == "splash")
            {
                AppendLog("launcher.log", "splash html navigation completed success=" + e.IsSuccess);
                if (e.IsSuccess) Ui(delegate { OnSplashHtmlReady(); });
                else Ui(delegate { OnSplashHtmlFailed("启动界面加载失败（WebView2 导航错误 " + e.WebErrorStatus + "）"); });
            }
            else if (kind == "app")
            {
                AppendLog("launcher.log", "webview navigation completed success=" + e.IsSuccess + " url=" + url);
                if (e.IsSuccess) Ui(delegate { FinalizeMainWindow(); });
                else Ui(delegate { EnterSplashError("界面加载失败（WebView2 导航错误 " + e.WebErrorStatus + "）"); });
            }
            else
            {
                AppendLog("launcher.log", "webview navigation completed (web-initiated) success=" + e.IsSuccess + " id=" + e.NavigationId);
            }
        }

        // Navigates the same WebView2 from the splash HTML to the local web UI. The window stays in
        // its small splash size/top-most state until the app page has actually loaded.
        private void NavigateApp()
        {
            if (stopping || url.Length == 0) return;
            WebView2 wv = webView;
            if (wv == null || webViewBroken || wv.CoreWebView2 == null)
            {
                if (webViewBroken && OpenExternalApp()) ShowExternalBrowserNotice();
                return;
            }
            try
            {
                SetSplashStatus("正在载入界面…", "loading");
                splashDocReady = false;
                intendedNavKind = "app";
                wv.DefaultBackgroundColor = CAppBg; // light glass app UI
                wv.Visible = true;
                wv.BringToFront();
                wv.CoreWebView2.Navigate(url);
                AppendLog("launcher.log", "app navigation started url=" + url);
            }
            catch (Exception ex)
            {
                AppendLog("launcher.log", "app navigation start failed: " + ex.Message);
                EnterSplashError("界面加载失败（" + ex.Message + "）");
            }
        }

        // App navigation failed: return the same window to the small splash popup and show the error
        // panel in splash.html (retry / exit) instead of a blank main window.
        private void EnterSplashError(string message)
        {
            if (stopping) return;
            if (string.IsNullOrEmpty(message)) message = "启动失败";
            AppendLog("launcher.log", "entering splash error state: " + message);
            if (!splashMode || readyShown) EnterSplashWindow();
            splashErrorText = message;
            splashStatusText = "启动失败";
            splashStatusState = "error";
            WebView2 wv = webView;
            if (webViewBroken || wv == null || wv.CoreWebView2 == null)
            {
                splashHtmlReady = true;
                try { if (!Visible) Show(); } catch { }
                ShowNativeErrorDialog(message);
                return;
            }
            ShowSplashHtml(); // fresh splash HTML; OnSplashHtmlReady pushes setError(message)
        }

        // ------------------------------------------------------------------ services

        private bool StartSim()
        {
            string java = Path.Combine(root, "runtime", "java", "bin", "java.exe");
            string jar = Path.Combine(root, "sim", "virtual-path-sim-0.1.0-SNAPSHOT.jar");
            if (!File.Exists(java) || !File.Exists(jar))
            {
                AppendLog("launcher.log", "sim start skipped: bundled runtime/sim jar missing");
                return false;
            }

            int port = simPort; // set by StartServices before every attempt (fresh port on retries)
            string simData = Path.Combine(root, "data", "sim");
            string sdir = Path.Combine(simData, "scenarios");
            string rdir = Path.Combine(simData, "runs");
            string pdir = Path.Combine(simData, "snapshots");
            Directory.CreateDirectory(sdir);
            Directory.CreateDirectory(rdir);
            Directory.CreateDirectory(pdir);

            ProcessStartInfo psi = new ProcessStartInfo();
            psi.FileName = java;
            psi.Arguments = "-jar \"" + jar + "\" --server.port=" + port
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
            psi.EnvironmentVariables["SIM_PORT"] = port.ToString();
            psi.EnvironmentVariables["SIM_SCENARIO_DIR"] = sdir;
            psi.EnvironmentVariables["SIM_RUN_DIR"] = rdir;
            psi.EnvironmentVariables["SIM_SNAPSHOT_DIR"] = pdir;

            Process p = new Process();
            p.StartInfo = psi;
            p.OutputDataReceived += delegate(object s, DataReceivedEventArgs a) { if (a.Data != null) AppendLog("sim.log", a.Data); };
            p.ErrorDataReceived += delegate(object s, DataReceivedEventArgs a) { if (a.Data != null) AppendLog("sim.log", a.Data); };
            try
            {
                p.Start();
                p.BeginOutputReadLine();
                p.BeginErrorReadLine();
            }
            catch (Exception ex)
            {
                AppendLog("launcher.log", "sim process start failed port=" + port + ": " + ex.Message);
                KillProc(p);
                simProc = null;
                return false;
            }
            simProc = p;
            AppendLog("launcher.log", "sim process started port=" + port + " pid=" + p.Id);
            if (stopping)
            {
                KillProc(p);
                if (simProc == p) simProc = null;
                return false;
            }

            // WaitHttp stops immediately if the JVM exits before becoming healthy (e.g. bind conflict).
            if (WaitHttp("http://127.0.0.1:" + port + "/api/v1/health", 60, p)) return true;

            if (ProcessHasExited(p))
            {
                int exitCode = -1;
                try { exitCode = p.ExitCode; } catch { }
                AppendLog("launcher.log", "sim exited before healthy port=" + port + " exitCode=" + exitCode);
            }
            else
            {
                AppendLog("launcher.log", "sim health timeout port=" + port + " after 60s");
            }
            KillProc(p);
            if (simProc == p) simProc = null;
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
            psi.EnvironmentVariables["CAD_TIMEOUT_S"] = "90";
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
            if (stopping)
            {
                KillProc(p);
                if (backendProc == p) backendProc = null;
            }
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

        private static bool ProcessHasExited(Process p)
        {
            if (p == null) return false;
            try { return p.HasExited; }
            catch { return false; }
        }

        // Polls an HTTP endpoint until it answers 200. When "watch" is supplied, polling stops
        // immediately as soon as that process exits (fail fast instead of waiting out the whole
        // timeout on a crashed / failed-to-bind service).
        private static bool WaitHttp(string url, int timeoutSeconds, Process watch = null)
        {
            DateTime deadline = DateTime.UtcNow.AddSeconds(timeoutSeconds);
            while (DateTime.UtcNow < deadline)
            {
                if (ProcessHasExited(watch)) return false;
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
                if (ProcessHasExited(watch)) return false;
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

        public void StopAll()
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

    // =========================================================================
    // Application context: one window (WebView2 HTML splash -> main app window)
    // =========================================================================
    public class AppContext : ApplicationContext
    {
        private readonly MainForm main;

        public AppContext(MainForm mainForm)
        {
            main = mainForm;
            // Create the (hidden) window handle so background threads can marshal to it before the
            // message loop starts. IMPORTANT: do NOT assign `MainForm = main` here:
            // Application.Run(ApplicationContext) automatically shows context.MainForm when the
            // message loop starts, which would reveal the window before the WebView2 splash HTML has
            // painted. MainForm guards visibility via SetVisibleCore and shows itself once ready.
            IntPtr unused = main.Handle;
            main.FormClosed += delegate { ExitThread(); };
            main.BeginStartup();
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
            MainForm main = new MainForm();
            Application.Run(new AppContext(main));
        }
    }
}
