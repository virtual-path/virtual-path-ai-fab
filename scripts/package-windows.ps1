#requires -Version 7.0
<#
.SYNOPSIS
  Build a self-contained Windows desktop package of Virtual Path AI-Fab.

.DESCRIPTION
  Produces a "double-click and go" Windows DESKTOP CLIENT folder (+ zip) that runs
  without installing Python, Node.js, Java or Docker on the target machine.
  Launching the exe opens one application window (dark splash); services start
  automatically and the built UI is embedded in the same window via WebView2
  (Edge runtime shipped with Windows 10/11) - no external browser, no start click.

    VirtualPath-AIFab/
      Virtual Path AI-Fab.exe      WinForms + WebView2 desktop app (auto-starts services, closes them on exit)
      Microsoft.Web.WebView2.*.dll / WebView2Loader.dll
      runtime/python/              embedded CPython 3.12 + bundled third-party site-packages (build123d, ...)
      runtime/java/                Eclipse Temurin 17 JRE (runs the pinned virtual-path-sim jar)
      sim/virtual-path-sim-0.1.0-SNAPSHOT.jar
      backend/app/                 FastAPI backend
      backend/web/                 built React frontend (served by the backend on the same origin)
      config.env.example           optional LLM settings (copy to config.env)
      使用说明.txt
      start-cli.bat                console fallback launcher (system browser, fixed ports)

  Inputs expected next to the repository:
    ../virtual-path-sim/target/virtual-path-sim-0.1.0-SNAPSHOT.jar   (or -SimJar)
    backend/.venv/Lib/site-packages                                  (Python 3.12 venv with requirements.txt)
    frontend/dist                                                    (run `npm run build` first)

  Build-time archives are cached in -CacheDir and downloaded when missing:
    python-3.12.3-embed-amd64.zip          https://www.python.org/ftp/python/3.12.3/
    temurin-jre17-win-x64.zip              Tsinghua Adoptium mirror (Temurin 17.0.21.1+2 JRE)
    microsoft.web.webview2.1.0.4129.50.nupkg   nuget.org (WebView2 SDK; runtime ships with Windows 10/11)

.EXAMPLE
  pwsh -File scripts/package-windows.ps1
  pwsh -File scripts/package-windows.ps1 -DestRoot 'D:\dist' -SkipZip
#>
[CmdletBinding()]
param(
    [string]$DestRoot = [Environment]::GetFolderPath('Desktop'),
    [string]$CacheDir = (Join-Path $env:TEMP 'aifab-pkg\cache'),
    [string]$SimJar = '',
    [string]$SimVersion = '0.1.0-SNAPSHOT',
    [switch]$SkipZip
)

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$appName = 'VirtualPath-AIFab'
$stage = Join-Path $DestRoot $appName
$zipPath = Join-Path $DestRoot ($appName + '-Windows-x64.zip')

$venvSp = Join-Path $repo 'backend\.venv\Lib\site-packages'
$distDir = Join-Path $repo 'frontend\dist'
if (-not $SimJar) {
    $SimJar = Join-Path (Split-Path -Parent $repo) ("virtual-path-sim\target\virtual-path-sim-{0}.jar" -f $SimVersion)
}
$pyZipName = 'python-3.12.3-embed-amd64.zip'
$jreZipName = 'temurin-jre17-win-x64.zip'
$pyUrl = 'https://www.python.org/ftp/python/3.12.3/python-3.12.3-embed-amd64.zip'
$jreUrl = 'https://mirrors.tuna.tsinghua.edu.cn/Adoptium/17/jre/x64/windows/OpenJDK17U-jre_x64_windows_hotspot_17.0.21.1_2.zip'
# WebView2 SDK (build-time only; the WebView2 *runtime* ships with Windows 10/11 Edge).
# Version matches the runtime on the authoring machine (151.0.4129.x).
$wvVersion = '1.0.4129.50'
$wvPkgName = "microsoft.web.webview2.$wvVersion.nupkg"
$wvUrl = "https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/$wvVersion/microsoft.web.webview2.$wvVersion.nupkg"

function Assert-Input([string]$path, [string]$hint) {
    if (-not (Test-Path $path)) { throw "Missing input: $path ($hint)" }
}

function Invoke-Robocopy([string]$src, [string]$dst, [string[]]$extra = @()) {
    New-Item -ItemType Directory -Force -Path $dst | Out-Null
    $roboArgs = @($src, $dst, '/E', '/NFL', '/NDL', '/NJH', '/NJS', '/NP', '/R:2', '/W:1') + $extra
    & robocopy @roboArgs | Out-Null
    if ($LASTEXITCODE -gt 7) { throw "robocopy failed ($LASTEXITCODE): $src -> $dst" }
    $global:LASTEXITCODE = 0
}

function Get-Cached([string]$name, [string]$url) {
    $path = Join-Path $CacheDir $name
    if (-not (Test-Path $path) -or (Get-Item $path).Length -lt 1MB) {
        Write-Host "Downloading $name ..."
        Invoke-WebRequest -Uri $url -OutFile $path -TimeoutSec 300 -UseBasicParsing
    }
    return $path
}

Write-Host "== Virtual Path AI-Fab Windows package =="
Assert-Input (Join-Path $repo 'backend\app\main.py') 'backend app'
Assert-Input $venvSp 'backend venv (pip install -r backend/requirements.txt)'
Assert-Input $SimJar 'virtual-path-sim jar (mvn package in the sim repo, or pass -SimJar)'
if (-not (Test-Path (Join-Path $distDir 'index.html'))) {
    throw "Missing frontend build: $distDir (run 'npm ci; npm run build' in frontend/)"
}
New-Item -ItemType Directory -Force -Path $CacheDir | Out-Null

Write-Host "[1/8] Preparing staging folder $stage"
if (Test-Path $stage) { Remove-Item -Recurse -Force $stage }
New-Item -ItemType Directory -Force -Path $stage, (Join-Path $stage 'runtime'), (Join-Path $stage 'backend'), (Join-Path $stage 'sim'), (Join-Path $stage 'data') | Out-Null

Write-Host "[2/8] Embedded Python runtime"
$pyZip = Get-Cached $pyZipName $pyUrl
Expand-Archive -Path $pyZip -DestinationPath (Join-Path $stage 'runtime\python') -Force
$pth = Join-Path $stage 'runtime\python\python312._pth'
@('python312.zip', '.', 'Lib\site-packages', 'import site') | Set-Content -Path $pth -Encoding ascii

$spDst = Join-Path $stage 'runtime\python\Lib\site-packages'
Write-Host "[3/8] Third-party site-packages (pruned: no pip/jedi/pytest/jsonschema, no __pycache__/tests)"
$excludeDirs = @('__pycache__', 'pip', 'jedi', 'parso', 'pytest', '_pytest', 'pluggy', 'iniconfig',
    'jsonschema', 'jsonschema_specifications', 'referencing', 'rpds', 'attr', 'attrs', 'setuptools', 'pkg_resources')
$excludeFiles = @('*.pyc', '*.pyo')
Invoke-Robocopy $venvSp $spDst (@('/XD') + $excludeDirs + @('/XF') + $excludeFiles)
# Drop *.dist-info of the packages that were pruned above.
Get-ChildItem $spDst -Directory -Filter '*.dist-info' | Where-Object {
    $_.Name -match '^(pip|jedi|parso|pytest|pluggy|iniconfig|jsonschema|referencing|rpds|attrs|setuptools)-'
} | Remove-Item -Recurse -Force
# Drop test suites of the large scientific packages.
$testParents = 'numpy|scipy|fontTools|ezdxf|PIL|pygments|anytree|svgpathtools|svgelements|ocpsvg|pygltflib|marshmallow|traitlets|prompt_toolkit|webcolors|dataclasses_json|typing_inspect|stack_data|executing|asttokens|pydantic|deprecated|wrapt|threejs_materials'
Get-ChildItem $spDst -Recurse -Directory -Filter 'tests' -ErrorAction SilentlyContinue | Where-Object {
    $_.FullName.Substring($spDst.Length) -match ("^\\($testParents)\\")
} | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue

Write-Host "[4/8] Temurin 17 JRE runtime"
$jreZip = Get-Cached $jreZipName $jreUrl
$tmpJre = Join-Path $stage 'runtime\_jre_tmp'
Expand-Archive -Path $jreZip -DestinationPath $tmpJre -Force
$inner = Get-ChildItem $tmpJre -Directory | Select-Object -First 1
if (-not $inner) { throw 'JRE archive has no top-level directory' }
Move-Item $inner.FullName (Join-Path $stage 'runtime\java')
Remove-Item -Recurse -Force $tmpJre

Write-Host "[5/8] Backend app + built frontend + sim jar"
Invoke-Robocopy (Join-Path $repo 'backend\app') (Join-Path $stage 'backend\app') @('/XD', '__pycache__', '/XF', '*.pyc')
Invoke-Robocopy $distDir (Join-Path $stage 'backend\web')
Copy-Item $SimJar (Join-Path $stage ("sim\virtual-path-sim-{0}.jar" -f $SimVersion)) -Force

Write-Host "[6/8] WebView2 SDK + desktop launcher (WinForms + embedded WebView2 window)"
$wvNupkg = Get-Cached $wvPkgName $wvUrl
Add-Type -AssemblyName System.IO.Compression.FileSystem
$wvZip = [System.IO.Compression.ZipFile]::OpenRead($wvNupkg)
try {
    $wanted = @{
        'lib/net462/Microsoft.Web.WebView2.Core.dll' = 'Microsoft.Web.WebView2.Core.dll'
        'lib/net462/Microsoft.Web.WebView2.WinForms.dll' = 'Microsoft.Web.WebView2.WinForms.dll'
        'runtimes/win-x64/native/WebView2Loader.dll' = 'WebView2Loader.dll'
    }
    foreach ($entry in $wvZip.Entries) {
        if ($wanted.ContainsKey($entry.FullName)) {
            [System.IO.Compression.ZipFileExtensions]::ExtractToFile($entry, (Join-Path $stage $wanted[$entry.FullName]), $true)
        }
    }
} finally {
    $wvZip.Dispose()
}
foreach ($dll in @('Microsoft.Web.WebView2.Core.dll', 'Microsoft.Web.WebView2.WinForms.dll', 'WebView2Loader.dll')) {
    Assert-Input (Join-Path $stage $dll) 'WebView2 SDK dll (check the NuGet package layout)'
}
$csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
Assert-Input $csc '.NET Framework 4.x C# compiler'
$manifest = Join-Path $PSScriptRoot 'launcher\app.manifest'
$appConfig = Join-Path $PSScriptRoot 'launcher\app.config'
Assert-Input $manifest 'DPI-aware application manifest'
Assert-Input $appConfig 'WinForms DPI config'
$exe = Join-Path $stage 'Virtual Path AI-Fab.exe'
& $csc /nologo /target:winexe /optimize+ /platform:x64 /codepage:65001 "/win32manifest:$manifest" "/out:$exe" /r:System.Windows.Forms.dll /r:System.Drawing.dll "/r:$(Join-Path $stage 'Microsoft.Web.WebView2.Core.dll')" "/r:$(Join-Path $stage 'Microsoft.Web.WebView2.WinForms.dll')" (Join-Path $PSScriptRoot 'launcher\Launcher.cs')
if ($LASTEXITCODE -ne 0) { throw 'csc failed' }
# .NET Framework reads "<exe>.config" next to the executable (WinForms PerMonitorV2 DPI mode).
Copy-Item $appConfig (Join-Path $stage 'Virtual Path AI-Fab.exe.config') -Force
# Cross-platform web splash page hosted by WebView2 (falls back to an embedded copy if absent).
$splashHtml = Join-Path $PSScriptRoot 'launcher\splash.html'
Assert-Input $splashHtml 'WebView2 HTML splash page'
Copy-Item $splashHtml (Join-Path $stage 'splash.html') -Force

Write-Host "[7/8] Config template, README and CLI fallback"
@'
# Optional: copy this file to `config.env` (same folder) and fill in to use a real LLM.
# Any OpenAI-compatible /chat/completions endpoint works. Without a key the app uses cached scripts (fully offline).
# LLM_MODE: auto (call LLM when configured, else cache) | live | cache
LLM_MODE=auto
LLM_BASE_URL=
LLM_API_KEY=
LLM_MODEL=
# Examples:
#   Zhipu GLM     LLM_BASE_URL=https://open.bigmodel.cn/api/paas/v4   LLM_MODEL=glm-4-flash
#   DeepSeek      LLM_BASE_URL=https://api.deepseek.com/v1            LLM_MODEL=deepseek-chat
#   OpenAI        LLM_BASE_URL=https://api.openai.com/v1              LLM_MODEL=gpt-4o-mini
#   Ollama local  LLM_BASE_URL=http://localhost:11434/v1              LLM_MODEL=qwen2.5:7b
'@ | Set-Content -Path (Join-Path $stage 'config.env.example') -Encoding utf8BOM

$readme = @'
Virtual Path AI-Fab · Windows 便携版（解压即用，无需安装 Python / Node / Java / Docker）
================================================================================

【怎么用】
1. 把整个 VirtualPath-AIFab 文件夹解压到任意位置（不要在压缩包里直接双击）。
2. 双击「Virtual Path AI-Fab.exe」——先显示一个小型墨蓝磨砂玻璃启动弹窗（WebView2 加载的 HTML 启动页：品牌标、一条状态文字、流光进度条、退出；不再有冗长提示），不需要浏览器，也不需要点任何“启动”按钮。
   若 Windows 提示“已保护你的电脑”，点“更多信息 → 仍要运行”。
3. 启动弹窗在后台启动仿真引擎、后端并预热 CAD 引擎（约 5–15 秒）；就绪后同一窗口自动变为完整主界面。
4. 在底部输入框里确认零件描述，点击「一键演示」，约 8–25 秒完成：生成模型 → 工艺路线 → 产线仿真回放 → 可行性报告。
   也可以单步点：生成模型 / 生成工序 / 运行仿真 / 生成报告；时间轴可暂停、拖拽、调倍速。
5. 关闭应用窗口即停止所有本地服务并退出。

【界面说明】
- 整个界面运行在桌面窗口内（Windows 10/11 自带的 WebView2 / Edge 内核），不打开浏览器标签页。
- 窗口为无边框设计：顶部空白处按住可拖动窗口、双击最大化/还原；右上角是自绘的最小化 / 最大化 / 关闭按钮；窗口边缘可拖拽缩放，支持圆角与阴影。
- 整体是统一的透明玻璃质感：柔和渐变背景 + 浅色磨砂玻璃侧栏与卡片；左侧栏包含新任务、历史（点击任意一条恢复该次任务，悬停条目可删除）、工程文件（导出 / 导入 .aifab.json）、设置。
- 中间：3D 视口（零件预览 / 产线回放）与底部回放时间轴。
- 右侧：对话 / KPI / 工序 / 记录 四个标签页。「对话」像聊天一样实时显示 AI 的生成过程：思考 → 大模型流式写脚本 → 静态检查 → 沙箱执行导出 → （失败自动重试）→ 结果卡片；随后继续显示工序、仿真与可行性结论。
- 生成过程中，3D 视口会播放「GENERATING PART」动画（等距 CAD 线框逐线绘制、极细扫描弧、实时滚动的代码、五段进度与计时），生成完成后自动切换到 STL 预览。
- 示例菜单包含 6 种零件：方形法兰盘、L 型支架、轴套、阶梯轴、铝制散热器、轴承座；也可以直接输入自己的需求（建议写清外形尺寸、孔的位置与数量、材料）。输入框旁可选择常用加工材料（自动识别 / 45钢 / 40Cr / Q235B / 6061 / 7075 铝 / 304 / 316L 不锈钢 / H62 黄铜 / QT500 球铁 / 20CrMnTi）；描述缺少尺寸或有歧义时，结果卡片会显示「建模假设」，不会悄悄编造。
- 自动按零件类型选择不同工艺与设备（回转体走「数控车削单元」：CNC Lathe / CNC Boring Unit；棱柱体走「立式加工中心单元」：CNC Machining Center / Radial Drilling Machine / Deburring Bench / Vision Inspection Station）。
- 工程图（MBD / QA 门禁）：在对话结果卡片或「记录」页点击「查看工程图」，可预览 GB 第一角画法 A4 工程图：主视图 + A—A 剖视 + 左视图 + 轴测图，总体长宽高/板厚、孔组（数量×直径/螺纹 + 孔距/边距/分度圆）、表面粗糙度 Ra、同轴度/圆跳动/平面度/垂直度/位置度、基准 A/B/C、6 条技术要求、中文标题栏（图号/版本/材料/比例/重量/日期/几何 SHA-256）。可原生导出 DXF（AutoCAD / LibreCAD / QCAD / FreeCAD / SolidWorks 等）、SVG、PDF、检验报告（drawing_qa.json）与 MBD 模型（mbd.json）；弹窗内可展开 QA 检查与 DFM 可制造性提示。若自动 QA 门禁未通过，工程图会被拦截发布并在界面提示原因（同时保留 QA 报告与 MBD 供排查）。
- 产线回放为写实工业场景：不同工序对应不同机床模型（加工中心、数控车床、摇臂钻、镗床、去毛刺台、视觉检测门架等）、输送线、安全围栏、原料区 / 成品区、三色堆叠灯与真实零件网格。
- 模型兼容：不只豆包——任意 OpenAI 兼容服务（DeepSeek / 智谱 GLM / 通义千问 / Kimi / 硅基流动 / 豆包 / OpenAI / Ollama 本地等）。设置 → 模型里可一键填充服务商预设并点「测试连接」验证；Base URL 可填 `.../v1` 或完整 `.../chat/completions`，本地 Ollama/vLLM 可免 Key。
- AI 生成日志全导出（排查生成 bug）：结果卡片/失败卡片、记录页提供「导出 AI 日志（ZIP）/ 日志报告（MD）」，设置 → 关于提供「导出全部 AI 日志（ZIP）」。内容包含提示词、每轮发给模型的消息、流式分片、原始回复、脚本、静态检查与沙箱报错栈、worker 输出、重试/兜底与 QA/MBD 结果；API Key 全程脱敏，不会出现在导出文件中。
- 工程工作台：中间区域可在「零件预览（3D）/ 工程图 / 产线回放」间切换；工程图模式支持「整图 / 主视图 / A—A 剖视图 / 左视图 / 轴测图」视图切换与缩放。
- 编辑 CAD 与图纸：点「编辑参数」可修改尺寸/孔参数与材料，或切到「脚本（高级）」直接编辑 build123d 脚本；点「编辑图纸」可修改零件名称、设计/审核/批准、数量、日期、技术要求、默认注释、粗糙度 Ra 与形位公差。修改会在沙箱中重新建模/重绘并重跑 MBD 与 QA 门禁，成功自动升版（A→B→C…），失败保留旧版本并说明原因。
- 产线回放门禁与确认：一键演示停在「CAD 与工程图 QA 通过」之后，弹出“是否验证产线回放？”选择卡；点「验证产线回放」才执行 工艺 → 仿真 → 回放 → 报告，点「暂不验证」不会调用产线接口；QA 未通过会阻止进入产线验证。
- 设置（左下角）：通用（默认工件数量、仿真种子）、外观（主题 / 强调色 / 3D 画质 / 显示开关）、模型（LLM 模式 / Base URL / 模型 / API Key + 已保存的模型列表：每次保存都会自动记住，可一键切回之前的模型、编辑名称/地址/模型/Key 或删除）、关于。
- 原生导出（不弹浏览器下载 / 不弹文件夹选择）：聊天结果卡、失败卡、记录页、工程图预览弹窗、报告抽屉、设置 → 关于以及侧栏「导出工程」里的导出按钮，都会把文件直接保存到程序目录下的 data\exports\<任务号>\（工程文件与全部日志压缩包保存在 data\exports\ 根目录）；底部提示「已导出：文件名」与保存路径，点击提示上的「打开导出文件夹」（或 设置 → 关于 → 打开导出文件夹）即可在资源管理器中打开 data\exports。
- 不要删除窗口目录里的 runtime、sim、backend 文件夹；data 目录是运行数据（SQLite、生成的 STL/STEP、日志），可随时删除重置。
- 如系统是精简版 Windows 且缺少 WebView2 运行时，应用会提示并自动回退到系统浏览器打开同一界面。
- 界面已适配 125% / 150% 等高分屏缩放，文字与 3D 画面按原生像素渲染。

【默认演示内容（离线、确定性）】
提示词：方形法兰盘，中心孔30mm，四角4个M8安装孔；工件 10 件；种子 42。
结果：良品 8 件、S4 视觉工位检出 NG 2 件（NG 率 20%）、节拍约 86.7 s、瓶颈 S1、结论“有条件可行”。
没有任何密钥时使用内置的 build123d 缓存脚本（页面显示“兜底缓存”“未调用 LLM”）。

【想接真实大模型？】
方式 A：点击左下角「设置 → 模型」，填 Base URL / 模型名称 / API Key 并保存（只存在本机 data 目录的 SQLite，不会回显）。
方式 B：把 config.env.example 复制为 config.env，填 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL 后重启本程序。
支持任意 OpenAI 兼容端点：智谱 GLM、DeepSeek、OpenAI、Moonshot、通义千问、Ollama、vLLM 等。
LLM 生成的 build123d 脚本会先过白名单检查，再在隔离子进程里执行（后台默认 60 秒超时，桌面版 90 秒，含 MBD/工程图/PDF 导出）；失败最多重试 3 次。**配置了模型但调用失败时会直接报“模型调用失败”并显示最近错误（可去设置检查 Key/额度/地址/模型），不再静默改用缓存零件**；只有离线缓存/未配置 LLM 且需求命中 6 个内置示例之一时才使用对应缓存。豆包/火山方舟模型自动关闭思考模式（thinking disabled，更稳更快）；默认输出预算 8192 token，复杂总成（如 V8 发动机）回复被截断时自动升到 16384 并提示 build123d 常见写法（Vector.length、Plane 定向、extrude 位置）；若几何触发 DFM/QA 门禁，会把错误回喂模型重试修正，但建模耗时已超 CAD 超时 40% 时不再盲目重试，直接返回带 QA 拦截提示的可视模型（可继续编辑）。
- 外观与显示：设置 → 外观可切换浅色/深色主题、4 种强调色（钢蓝 / 冰青 / 紫晶 / 琥珀，深浅主题自动配色）与「恢复默认外观」、3D 渲染质量（流畅/标准/高/极致）、显示轮廓边线、自动旋转、网格地面、减少动效；3D 零件预览为金属 PBR 影棚效果，产线场景同样支持双主题。
- 图片生成：输入区可上传/拖拽/粘贴参考图，生成前自动检查当前模型是否支持视觉（`POST /api/vision/check`）；支持才允许带图生成，不支持/缓存模式会明确阻止并提示原因。

【常见问题】
- 加载弹窗一直停留：查看 data\logs\backend.log 或 launcher.log；点「重试」；首次运行杀毒软件扫描可能多等几秒。
- 提示“内嵌界面初始化失败”：精简版 Windows 可能缺少 WebView2 运行时，应用会自动回退到系统浏览器打开同一界面；安装 Microsoft Edge WebView2 Runtime 后点「重试」即可恢复窗口内显示。
- 启动失败：查看 data\logs\backend.log 或 launcher.log；点「重试」重新启动服务。
- 杀毒软件误报：应用是未签名的自编译桌面包（.NET WinForms + WebView2）；选择允许即可，或用备用 start-cli.bat。
- 端口被占用：应用会自动挑选空闲端口，无需手动配置。
- 网络：默认演示完全离线可用；只有在你配置了在线 LLM 或点击「打开 HTML 报告」时才会用到浏览器/网络。
- 体积：运行时自带 Python 3.12 + build123d(OpenCascade) + Temurin JRE 17 + 仿真 jar + WebView2 SDK，约 620 MB，属正常。

【备用启动（命令行）】
双击 start-cli.bat：以固定端口启动（sim 18091 / 界面 18001）并打开浏览器；弹出的两个最小化窗口即服务，关闭它们即停止。

【目录说明】
  Virtual Path AI-Fab.exe   桌面应用本体（WinForms + 内嵌 WebView2 窗口 + 自动启动服务）
  Microsoft.Web.WebView2.*.dll / WebView2Loader.dll   内嵌窗口所需 SDK 组件
  start-cli.bat             命令行备用启动（浏览器方式，仅在排障时使用）
  config.env.example        LLM 配置模板
  runtime\python            Python 3.12 嵌入式运行时 + 依赖（build123d 0.15.0 等）
  runtime\java              Eclipse Temurin 17 JRE（Apache-2.0 / GPLv2+CE）
  sim\                      virtual-path-sim（Virtual-Path 套件，MIT，固定提交 1c2e14f）
  backend\app               编排后端（FastAPI）；backend\web 为构建后的前端
  data\                     运行时数据（SQLite、生成的 STL/STEP、日志）——可随时删除重置

【开源与致谢】
build123d (Apache-2.0) · FastAPI (MIT) · Uvicorn (BSD) · Three.js (MIT) · React (MIT) · Vite (MIT)
· virtual-path-sim (MIT, https://github.com/Virtual-Path/virtual-path-sim) · Eclipse Temurin (GPLv2+CE) · Python (PSF)
更多信息：https://github.com/Virtual-Path/virtual-path-ai-fab
'@
Set-Content -Path (Join-Path $stage '使用说明.txt') -Value $readme -Encoding utf8BOM

$bat = @'
@echo off
chcp 65001 >nul
setlocal EnableExtensions
set "ROOT=%~dp0"
set "ROOT=%ROOT:~0,-1%"
set "PORT_SIM=18091"
set "PORT_API=18001"
set "JAVA=%ROOT%\runtime\java\bin\java.exe"
set "PY=%ROOT%\runtime\python\python.exe"
set "JARDIR=%ROOT%\sim"
echo Starting Virtual Path AI-Fab (CLI fallback) ...
if not exist "%ROOT%\data\sim\scenarios" mkdir "%ROOT%\data\sim\scenarios"
if not exist "%ROOT%\data\sim\runs" mkdir "%ROOT%\data\sim\runs"
if not exist "%ROOT%\data\sim\snapshots" mkdir "%ROOT%\data\sim\snapshots"
if not exist "%JAVA%" goto nosim
if not exist "%JARDIR%\virtual-path-sim-0.1.0-SNAPSHOT.jar" goto nosim
start "aifab-sim" /min "%JAVA%" -jar "%JARDIR%\virtual-path-sim-0.1.0-SNAPSHOT.jar" --server.port=%PORT_SIM% --sim.storage.scenario-dir="%ROOT%\data\sim\scenarios" --sim.storage.run-dir="%ROOT%\data\sim\runs" --sim.storage.snapshot-dir="%ROOT%\data\sim\snapshots"
ping -n 6 127.0.0.1 >nul
:nosim
set "AIFAB_DATA_DIR=%ROOT%\data"
set "AIFAB_WEB_DIR=%ROOT%\backend\web"
set "SIM_SERVICE_URL=http://127.0.0.1:%PORT_SIM%"
set "SIM_TIMEOUT_S=5"
set "LLM_MODE=auto"
set "PYTHONIOENCODING=utf-8"
set "PYTHONDONTWRITEBYTECODE=1"
pushd "%ROOT%\backend"
start "aifab-backend" /min "%PY%" -s -m uvicorn app.main:app --host 127.0.0.1 --port %PORT_API%
popd
ping -n 8 127.0.0.1 >nul
start "" "http://127.0.0.1:%PORT_API%/"
echo Opened http://127.0.0.1:%PORT_API%/  (close the aifab-sim / aifab-backend windows to stop)
pause
'@
Set-Content -Path (Join-Path $stage 'start-cli.bat') -Value ($bat -replace "`r?`n", "`r`n") -Encoding ascii

Write-Host "[8/8] Summary + zip"
$sizeMb = [Math]::Round(((Get-ChildItem $stage -Recurse -File | Measure-Object Length -Sum).Sum / 1MB), 1)
$files = (Get-ChildItem $stage -Recurse -File | Measure-Object).Count
Write-Host ("  folder: {0}  ({1} MB, {2} files)" -f $stage, $sizeMb, $files)
if (-not $SkipZip) {
    if (Test-Path $zipPath) { Remove-Item $zipPath -Force }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [System.IO.Compression.ZipFile]::CreateFromDirectory($stage, $zipPath, [System.IO.Compression.CompressionLevel]::Optimal, $true)
    Write-Host ("  zip:    {0}  ({1} MB)" -f $zipPath, [Math]::Round((Get-Item $zipPath).Length / 1MB, 1))
}
Write-Host "Done."
