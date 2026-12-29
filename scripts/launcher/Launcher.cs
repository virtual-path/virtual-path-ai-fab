// Virtual Path AI-Fab - desktop client (WinForms + WebView2, .NET Framework 4.x, C# 5 syntax).
//
// Startup flow (like a design-software splash popup):
//   * double-click -> a small dark rounded loading popup appears (brand mark, engine status
//     rows, flowing progress bar, exit button),
//   * services start automatically in the background (bundled Temurin 17 JRE sim + embedded
//     Python FastAPI/build123d backend which also serves the web UI), CAD caches are warmed,
//   * when the UI is ready the main borderless window appears (custom title bar drawn by the
//     web UI: drag region, minimize, maximize/restore, close) and the popup closes,
//   * closing the main window stops every child process (backend, sim, WebView2).
//
// Optional LLM configuration: `config.env` next to this exe (LLM_MODE, LLM_BASE_URL, LLM_API_KEY,
// LLM_MODEL, ...). In-app settings (saved in data/aifab.sqlite3) also work.
using System;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Text;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace VirtualPathAiFab
{
    // =========================================================================
    // Small loading popup (design-software style splash)
    // =========================================================================
    public class SplashForm : Form
    {
        [DllImport("user32.dll")] private static extern uint GetDpiForWindow(IntPtr hwnd);
        [DllImport("user32.dll")] private static extern bool ReleaseCapture();
        [DllImport("user32.dll")] private static extern IntPtr SendMessage(IntPtr hWnd, int msg, IntPtr wParam, IntPtr lParam);
        [DllImport("dwmapi.dll")] private static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int value, int size);
        private const int WM_NCLBUTTONDOWN = 0x00A1;
        private const int HTCAPTION = 0x2;
        private const int DWMWA_WINDOW_CORNER_PREFERENCE = 33;

        private static readonly Color CAccent = Color.FromArgb(125, 211, 252);
        private static readonly Color CText = Color.FromArgb(236, 242, 252);
        private static readonly Color CMuted = Color.FromArgb(147, 167, 198);
        private static readonly Color COk = Color.FromArgb(74, 222, 128);
        private static readonly Color CWarn = Color.FromArgb(250, 204, 21);
        private static readonly Color CBad = Color.FromArgb(248, 113, 113);
        private static readonly Color CIdle = Color.FromArgb(148, 163, 184);
        private static readonly Color CBgA = Color.FromArgb(17, 35, 68);
        private static readonly Color CBgB = Color.FromArgb(8, 19, 40);

        private readonly Font fTitle = new Font("Microsoft YaHei UI", 15f, FontStyle.Bold);
        private readonly Font fSub = new Font("Microsoft YaHei UI", 8.5f);
        private readonly Font fRow = new Font("Microsoft YaHei UI", 9.5f);
        private readonly Font fRowBold = new Font("Microsoft YaHei UI", 9.5f, FontStyle.Bold);
        private readonly Font fSmall = new Font("Microsoft YaHei UI", 8.5f);

        private string simText = "启动中…";
        private Color simColor = CWarn;
        private string apiText = "等待中";
        private Color apiColor = CIdle;
        private string hintText = "正在启动本地服务并载入界面，请稍候…";
        private string errorText = null;
        private float animT;
        private readonly System.Windows.Forms.Timer timer;
        private readonly Button btnRetry;
        private readonly Button btnExit;

        public event EventHandler RetryClicked;
        public bool Failed { get { return errorText != null; } }

        public SplashForm()
        {
            Text = "Virtual Path AI-Fab 启动中";
            FormBorderStyle = FormBorderStyle.None;
            ShowInTaskbar = false;
            TopMost = true;
            StartPosition = FormStartPosition.Manual;
            BackColor = CBgB;
            DoubleBuffered = true;
            AutoScaleMode = AutoScaleMode.None;
            KeyPreview = true;
            try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch { }

            timer = new System.Windows.Forms.Timer();
            timer.Interval = 33;
            timer.Tick += delegate { animT += 0.033f; if (errorText == null) Invalidate(); };
            timer.Start();

            btnRetry = MakeButton("重试", Color.FromArgb(56, 189, 248), Color.FromArgb(8, 20, 38));
            btnRetry.Click += delegate { if (RetryClicked != null) RetryClicked(this, EventArgs.Empty); };
            btnRetry.Visible = false;
            Controls.Add(btnRetry);
            btnExit = MakeButton("退出", Color.FromArgb(26, 44, 78), Color.FromArgb(203, 213, 225));
            btnExit.Click += delegate { Close(); };
            Controls.Add(btnExit);
        }

        private Button MakeButton(string text, Color back, Color fore)
        {
            Button b = new Button();
            b.Text = text;
            b.FlatStyle = FlatStyle.Flat;
            b.FlatAppearance.BorderSize = 0;
            b.FlatAppearance.MouseOverBackColor = Color.FromArgb(Math.Min(255, back.R + 18), Math.Min(255, back.G + 18), Math.Min(255, back.B + 18));
            b.BackColor = back;
            b.ForeColor = fore;
            b.Font = new Font("Microsoft YaHei UI", 9f, FontStyle.Bold);
            b.Cursor = Cursors.Hand;
            b.TabStop = false;
            return b;
        }

        public void UpdateEngine(bool isSim, string text, Color color)
        {
            if (InvokeRequired) { try { BeginInvoke(new Action<bool, string, Color>(UpdateEngine), isSim, text, color); } catch { } return; }
            if (isSim) { simText = text; simColor = color; } else { apiText = text; apiColor = color; }
            Invalidate();
        }

        public void SetHint(string text)
        {
            if (InvokeRequired) { try { BeginInvoke(new Action<string>(SetHint), text); } catch { } return; }
            hintText = text;
            Invalidate();
        }

        public void ShowError(string message)
        {
            if (InvokeRequired) { try { BeginInvoke(new Action<string>(ShowError), message); } catch { } return; }
            errorText = message ?? "启动失败";
            btnRetry.Visible = true;
            btnExit.Visible = true;
            LayoutButtons();
            Invalidate();
        }

        public void ResetState()
        {
            if (InvokeRequired) { try { BeginInvoke(new Action(ResetState)); } catch { } return; }
            errorText = null;
            simText = "启动中…"; simColor = CWarn;
            apiText = "等待中"; apiColor = CIdle;
            hintText = "正在启动本地服务并载入界面，请稍候…";
            btnRetry.Visible = false;
            Invalidate();
        }

        public void UpdateProgress(float value01)
        {
            // Reserved for future determinate progress; the bar is animated while indeterminate.
            Invalidate();
        }

        protected override void OnHandleCreated(EventArgs e)
        {
            base.OnHandleCreated(e);
            try { int round = 2; DwmSetWindowAttribute(Handle, DWMWA_WINDOW_CORNER_PREFERENCE, ref round, sizeof(int)); } catch { }
            float k = K();
            Size = new Size((int)(472 * k), (int)(268 * k));
            Rectangle area = Screen.PrimaryScreen.WorkingArea;
            Location = new Point(area.X + (area.Width - Width) / 2, area.Y + (area.Height - Height) / 2);
            LayoutButtons();
        }

        private float K()
        {
            try { if (IsHandleCreated) { uint d = GetDpiForWindow(Handle); if (d >= 96) return d / 96f; } } catch { }
            return 1f;
        }

        private void LayoutButtons()
        {
            float k = K();
            int bw = (int)(80 * k), bh = (int)(30 * k);
            btnExit.Size = new Size(bw, bh);
            btnExit.Location = new Point(ClientSize.Width - bw - (int)(20 * k), ClientSize.Height - bh - (int)(16 * k));
            btnRetry.Size = new Size(bw, bh);
            btnRetry.Location = new Point(btnExit.Left - bw - (int)(8 * k), btnExit.Top);
        }

        protected override void OnKeyDown(KeyEventArgs e)
        {
            base.OnKeyDown(e);
            if (e.KeyCode == Keys.Escape) Close();
        }

        protected override void OnMouseDown(MouseEventArgs e)
        {
            base.OnMouseDown(e);
            if (e.Button == MouseButtons.Left)
            {
                // Allow dragging the borderless popup.
                try { ReleaseCapture(); SendMessage(Handle, WM_NCLBUTTONDOWN, (IntPtr)HTCAPTION, IntPtr.Zero); } catch { }
            }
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

        private static void DrawEmblemPoly(Graphics g, float ox, float oy, float scale, float[,] points, Color color)
        {
            int count = points.GetLength(0);
            PointF[] poly = new PointF[count];
            for (int i = 0; i < count; i++)
                poly[i] = new PointF(ox + points[i, 0] * scale, oy + points[i, 1] * scale);
            using (SolidBrush brush = new SolidBrush(color))
                g.FillPolygon(brush, poly);
        }

        private void DrawDot(Graphics g, float cx, float cy, float r, Color color)
        {
            using (SolidBrush glow = new SolidBrush(Color.FromArgb(46, color)))
                g.FillEllipse(glow, cx - r * 1.9f, cy - r * 1.9f, r * 3.8f, r * 3.8f);
            using (SolidBrush b = new SolidBrush(color))
                g.FillEllipse(b, cx - r, cy - r, r * 2f, r * 2f);
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            base.OnPaint(e);
            Graphics g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.TextRenderingHint = TextRenderingHint.ClearTypeGridFit;
            g.PixelOffsetMode = PixelOffsetMode.HighQuality;
            float k = K();
            float w = ClientSize.Width, h = ClientSize.Height;

            RectangleF card = new RectangleF(0.5f, 0.5f, w - 1f, h - 1f);
            using (GraphicsPath cardPath = RoundRect(card, 16f * k))
            {
                using (LinearGradientBrush bg = new LinearGradientBrush(new PointF(0, 0), new PointF(w, h), CBgA, CBgB))
                    g.FillPath(bg, cardPath);
                Region oldClip = g.Clip;
                g.SetClip(cardPath, CombineMode.Intersect);
                // Soft accent glows
                using (SolidBrush b1 = new SolidBrush(Color.FromArgb(34, 56, 189, 248)))
                    g.FillEllipse(b1, w - 240 * k, -120 * k, 320 * k, 300 * k);
                using (SolidBrush b2 = new SolidBrush(Color.FromArgb(26, 129, 140, 248)))
                    g.FillEllipse(b2, -140 * k, h - 150 * k, 300 * k, 260 * k);
                g.Clip = oldClip;
                using (Pen border = new Pen(Color.FromArgb(46, 255, 255, 255), 1f))
                    g.DrawPath(border, cardPath);
            }

            // Brand tile: isometric billet, AI spark and Virtual Path V band
            float tx = 30 * k, ty = 30 * k, ts = 46 * k;
            using (GraphicsPath tile = RoundRect(new RectangleF(tx, ty, ts, ts), 13 * k))
            using (SolidBrush tb = new SolidBrush(Color.FromArgb(10, 11, 13)))
            {
                g.FillPath(tb, tile);
            }
            float es = (ts - 10 * k) / 444f;
            float eox = tx + ts / 2f - 256f * es, eoy = ty + ts / 2f - 300f * es;
            DrawEmblemPoly(g, eox, eoy, es, new float[,] { { 256, 78 }, { 448.25f, 189 }, { 256, 300 }, { 63.75f, 189 } }, Color.FromArgb(214, 208, 195));
            DrawEmblemPoly(g, eox, eoy, es, new float[,] { { 63.75f, 189 }, { 256, 300 }, { 256, 522 }, { 63.75f, 411 } }, Color.FromArgb(242, 240, 233));
            DrawEmblemPoly(g, eox, eoy, es, new float[,] { { 448.25f, 189 }, { 448.25f, 411 }, { 256, 522 }, { 256, 300 } }, Color.FromArgb(161, 155, 143));
            DrawEmblemPoly(g, eox, eoy, es, new float[,] { { 256, 112 }, { 271, 178 }, { 337, 193 }, { 271, 208 }, { 256, 274 }, { 241, 208 }, { 175, 193 }, { 241, 178 } }, Color.FromArgb(10, 11, 13));
            using (SolidBrush nb = new SolidBrush(Color.FromArgb(10, 132, 255)))
                g.FillRectangle(nb, eox + 246.4f * es, eoy + 183.4f * es, 19.2f * es, 19.2f * es);
            DrawEmblemPoly(g, eox, eoy, es, new float[,] { { 96, 336 }, { 256, 462 }, { 416, 336 }, { 416, 378 }, { 256, 504 }, { 96, 378 } }, Color.FromArgb(10, 132, 255));

            // Title + subtitle
            using (SolidBrush tb = new SolidBrush(CText))
                g.DrawString("Virtual Path AI-Fab", fTitle, tb, tx + ts + 14 * k, ty + 1 * k);
            using (SolidBrush sb = new SolidBrush(CMuted))
                g.DrawString("一句话 → CAD 模型 → 工序 → 产线仿真 → 可行性报告", fSub, sb, tx + ts + 15 * k, ty + 30 * k);

            // Status rows
            float row1 = 104 * k, row2 = 130 * k;
            DrawRow(g, k, row1, "仿真引擎", simText, simColor);
            DrawRow(g, k, row2, "后端服务", apiText, apiColor);

            if (errorText != null)
            {
                using (SolidBrush eb = new SolidBrush(Color.FromArgb(252, 165, 165)))
                    g.DrawString("启动失败：" + errorText, fRow, eb, new RectangleF(30 * k, 162 * k, w - 60 * k, 54 * k));
                return;
            }

            // Progress bar (indeterminate flowing highlight)
            float px = 30 * k, py = 166 * k, pw = w - 60 * k, ph = 5 * k;
            using (GraphicsPath track = RoundRect(new RectangleF(px, py, pw, ph), ph / 2f))
            {
                using (SolidBrush tb = new SolidBrush(Color.FromArgb(28, 255, 255, 255)))
                    g.FillPath(tb, track);
                Region oldClip = g.Clip;
                g.SetClip(track, CombineMode.Intersect);
                float hl = pw * 0.34f;
                float phase = (animT * 0.42f) % 1f;
                float x0 = -hl + phase * (pw + hl);
                RectangleF seg = new RectangleF(x0, py, hl, ph);
                using (LinearGradientBrush hb = new LinearGradientBrush(new PointF(x0, 0), new PointF(x0 + hl, 0), Color.FromArgb(56, 189, 248), Color.FromArgb(129, 140, 248)))
                {
                    ColorBlend blend = new ColorBlend();
                    blend.Colors = new Color[] { Color.FromArgb(0, 56, 189, 248), Color.FromArgb(56, 189, 248), Color.FromArgb(129, 140, 248), Color.FromArgb(0, 129, 140, 248) };
                    blend.Positions = new float[] { 0f, 0.35f, 0.7f, 1f };
                    hb.InterpolationColors = blend;
                    g.FillRectangle(hb, seg);
                }
                g.Clip = oldClip;
            }

            using (SolidBrush hb = new SolidBrush(Color.FromArgb(142, 163, 196)))
                g.DrawString(hintText, fSmall, hb, px, 180 * k);
            using (SolidBrush fb = new SolidBrush(Color.FromArgb(104, 126, 160)))
                g.DrawString("首次启动约 5–15 秒 · 日志目录 data\\logs", fSmall, fb, px, 198 * k);
        }

        private void DrawRow(Graphics g, float k, float y, string caption, string text, Color color)
        {
            float x = 32 * k;
            DrawDot(g, x + 5 * k, y + 9 * k, 3.4f * k, color);
            using (SolidBrush cb = new SolidBrush(CMuted))
                g.DrawString(caption, fRow, cb, x + 20 * k, y);
            using (SolidBrush tb = new SolidBrush(color == CIdle ? CText : color))
                g.DrawString(text, fRowBold, tb, x + 108 * k, y);
        }
    }

    // =========================================================================
    // Main window (borderless + WebView2; title bar drawn by the web UI)
    // =========================================================================
    public class MainForm : Form
    {
        [DllImport("user32.dll")] private static extern uint GetDpiForWindow(IntPtr hwnd);
        [DllImport("user32.dll")] private static extern bool ReleaseCapture();
        [DllImport("user32.dll")] private static extern IntPtr SendMessage(IntPtr hWnd, int msg, IntPtr wParam, IntPtr lParam);
        [DllImport("user32.dll")] private static extern IntPtr MonitorFromWindow(IntPtr hwnd, uint flags);
        [DllImport("user32.dll")] private static extern bool GetMonitorInfo(IntPtr hMonitor, ref MONITORINFO lpmi);
        [DllImport("dwmapi.dll")] private static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int value, int size);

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

        private static readonly Color CBg = Color.FromArgb(11, 18, 32);
        private static readonly Color COk = Color.FromArgb(74, 222, 128);
        private static readonly Color CWarn = Color.FromArgb(250, 204, 21);
        private static readonly Color CMuted = Color.FromArgb(148, 163, 184);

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
        private SplashForm splash;
        private bool readyShown;

        public bool IsReadyShown { get { return readyShown; } }

        public MainForm()
        {
            root = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\');
            logDir = Path.Combine(root, "data", "logs");
            Directory.CreateDirectory(logDir);

            Text = "Virtual Path AI-Fab";
            // Borderless window: the web UI draws its own title bar (drag region, minimize,
            // maximize/restore, close via the WebView2 message bridge). Native resize edges,
            // Aero snap, shadow and rounded corners are kept via WS_THICKFRAME + DWM.
            FormBorderStyle = FormBorderStyle.None;
            BackColor = CBg;
            ForeColor = Color.FromArgb(229, 231, 235);
            Font = new Font("Microsoft YaHei UI", 10f);
            StartPosition = FormStartPosition.CenterScreen;
            AutoScaleMode = AutoScaleMode.None;
            try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch { }
            Size = new Size(1200, 760);
            MinimumSize = new Size(1000, 660);
        }

        public void AttachSplash(SplashForm form)
        {
            splash = form;
        }

        // ------------------------------------------------------------------ lifecycle

        public void BeginStart()
        {
            stopping = false;
            url = "";
            readyShown = false;
            if (splash != null) splash.ResetState();
            SetEngine(true, "启动中…", CWarn);
            SetEngine(false, "等待中", CMuted);
            Thread t = new Thread(new ThreadStart(StartServices));
            t.IsBackground = true;
            t.Start();
        }

        public void RestartFromSplash()
        {
            StopAll();
            if (webView != null)
            {
                try { webView.Dispose(); } catch { }
                try { Controls.Remove(webView); } catch { }
                webView = null;
            }
            BeginStart();
        }

        private void Ui(Action action)
        {
            if (IsDisposed) return;
            if (InvokeRequired) { try { BeginInvoke(action); } catch { } return; }
            action();
        }

        private void SetEngine(bool isSim, string text, Color color)
        {
            SplashForm s = splash;
            if (s != null && !s.IsDisposed) s.UpdateEngine(isSim, text, color);
        }

        private void SetHint(string text)
        {
            SplashForm s = splash;
            if (s != null && !s.IsDisposed) s.SetHint(text);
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
                if (simOk) SetEngine(true, "就绪 · 端口 " + simPort, COk);
                else SetEngine(true, "不可用（使用本地确定性回退）", CWarn);

                StartBackend(simOk ? "http://127.0.0.1:" + simPort : "http://127.0.0.1:9");

                if (!WaitHttp("http://127.0.0.1:" + backendPort + "/api/health", 120))
                {
                    throw new Exception("后端未在 120 秒内就绪（详见 data\\logs\\backend.log）");
                }
                if (stopping) return;
                url = "http://127.0.0.1:" + backendPort + "/";
                SetEngine(false, "就绪 · 端口 " + backendPort, COk);
                SetHint("正在载入界面…");
                Ui(delegate { LoadApp(); });
            }
            catch (Exception ex)
            {
                AppendLog("launcher.log", "startup failed: " + ex);
                if (!stopping) Ui(delegate { ShowStartupError(ex.Message); });
            }
        }

        private void ShowStartupError(string message)
        {
            SplashForm s = splash;
            if (s != null && !s.IsDisposed) s.ShowError(message);
        }

        // ------------------------------------------------------------------ borderless chrome

        protected override CreateParams CreateParams
        {
            get
            {
                CreateParams cp = base.CreateParams;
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

        // Guard against any premature visibility: the main window must stay hidden until the
        // web UI has finished navigating and ShowMainFromSplash() is called.
        protected override void SetVisibleCore(bool value)
        {
            if (value && !readyShown)
            {
                base.SetVisibleCore(false);
                return;
            }
            base.SetVisibleCore(value);
        }

        private void ShowMainFromSplash()
        {
            if (readyShown || stopping) return;
            readyShown = true;
            ApplyDpiSizing();
            // Close the top-most splash popup first, then reveal the main window.
            SplashForm s = splash;
            splash = null;
            if (s != null)
            {
                try { s.Close(); s.Dispose(); } catch { }
            }
            Show();
            WindowState = FormWindowState.Normal;
            Activate();
            BringToFront();
            AppendLog("launcher.log", "main window shown");
            NotifyWindowState();
        }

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

        private void HandleWebMessage(string message)
        {
            if (string.IsNullOrEmpty(message)) return;
            string msg = message.Trim().Trim('"');
            if (msg.StartsWith("win:")) AppendLog("launcher.log", "window message: " + msg);
            if (msg == "win:minimize") Ui(delegate { WindowState = FormWindowState.Minimized; });
            else if (msg == "win:toggleMax") Ui(delegate { ToggleMaximize(); });
            else if (msg == "win:close") Ui(delegate { Close(); });
            else if (msg == "win:drag") Ui(delegate { StartNativeDrag(); });
        }

        protected override void OnFormClosing(FormClosingEventArgs e)
        {
            StopAll();
            base.OnFormClosing(e);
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
                                webView.Visible = true;
                                webView.BringToFront();
                                ShowMainFromSplash();
                                webView.Focus();
                            });
                        }
                        else
                        {
                            Ui(delegate { ShowStartupError("界面加载失败（WebView2 导航错误 " + e.WebErrorStatus + "）"); });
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
                // Fallback: open the local UI in the default browser and explain in the splash popup.
                try { Process.Start(url); } catch { }
                Ui(delegate
                {
                    ShowStartupError("内嵌界面初始化失败（可能缺少 WebView2 运行时），已在系统浏览器中打开界面。\n" + ex.Message);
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
            psi.EnvironmentVariables["CAD_TIMEOUT_S"] = "45";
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
    // Application context: small splash popup first, main window when ready
    // =========================================================================
    public class AppContext : ApplicationContext
    {
        private readonly MainForm main;
        private readonly SplashForm splash;

        public AppContext(MainForm mainForm, SplashForm splashForm)
        {
            main = mainForm;
            splash = splashForm;
            main.AttachSplash(splash);
            // Create the (hidden) main window handle so background threads can marshal to it
            // before the message loop starts. IMPORTANT: do NOT assign `MainForm = main` here:
            // Application.Run(ApplicationContext) automatically shows context.MainForm when the
            // message loop starts, which would reveal the empty dark main window behind the
            // splash popup before WebView2 is ready. Closing is handled by the FormClosed events
            // below (and the main window guards its own visibility via SetVisibleCore).
            IntPtr unused = main.Handle;

            splash.RetryClicked += delegate { main.RestartFromSplash(); };
            splash.FormClosed += delegate
            {
                // Closing the splash = user aborted startup (or it closed after the main window appeared).
                if (!main.IsReadyShown)
                {
                    try { main.StopAll(); main.Dispose(); } catch { }
                    ExitThread();
                }
            };
            main.FormClosed += delegate { ExitThread(); };

            splash.Show();
            main.BeginStart();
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
            SplashForm splash = new SplashForm();
            Application.Run(new AppContext(main, splash));
        }
    }
}
