# Virtual Path AI-Fab

**Natural language → LLM-generated build123d CAD script → STL/STEP + MBD-driven GB engineering drawing (DXF/SVG/PDF + QA gate + DFM review) → process plan → discrete-event simulation → 3D production-line playback + feasibility report.**

Hackbridge × neXus AI Hackathon 2027 · Track `05 AI × Business · 产业落地`
Online prelim 2026-11-29 → submission 2027-01-21 · Guangzhou semi-final 2027-01-22..24

> “AI 生成的不只是模型，而是一条能跑的生产路径。”
> *AI generates more than a model — it generates a production path that actually runs.*

---

## Status (Stage A)

| Area | State |
|---|---|
| **Backend** (`backend/`, FastAPI + build123d/OpenCASCADE + SQLite) | Implemented and tested: `generate → process → simulate → report`, **MBD-driven GB engineering drawing** (`cad/brep_features.py` B-rep feature recognition → `cad/mbd.py` semantic MBD/PMI bound to real faces/axes → `cad/drawing.py` first-angle sheet with main view, true A—A section, left view, isometric, overall/thickness/hole-group/position dims, Ra roughness, vector GD&T + datums A/B/C, 6 technical requirements, Chinese title block, manifest → `cad/dfm.py` manufacturability review → `cad/qa.py` 14-check QA gate that blocks publishing on failure → `cad/pdf_export.py` vector PDF); **10 common machining materials** (`materials.py`: 45钢, 40Cr, Q235B, 6061/7075 铝合金, 304/316L 不锈钢, H62 黄铜, QT500-7 球铁, 20CrMnTi) with auto-detection, density/weight, heat treatment/surface notes; LLM prompt hardened for build123d 0.15 with mandatory `PARAMS.assumptions`; **any OpenAI-compatible LLM** (URL normalization, payload compatibility ladder, tolerant SSE/response parsing for reasoning models, reasoning-only token-budget escalation, `POST /api/settings/llm/test`); **AI generation diagnostics export** (per-task trace JSONL → diagnostics JSON / Markdown report / ZIP bundle + all-task ZIP, API keys redacted); part-family process routing with equipment (prismatic machining center vs rotational CNC lathe cell); 6 cached standard parts; sandboxed CAD runner; plus **round-3 editing/revisions**: `POST /api/tasks/{task_id}/edit` (CAD PARAMS/script/material edits and drawing title-block/tech-requirement/general-note/roughness/GD&T edits, transactional — a failed validation/CAD/QA leaves the published revision untouched, success bumps `revision` A→B→… and appends `edit_history`), `drawing_views`/`drawing_edit` metadata in generate/edit payloads, and the **line-validation gate** (`/api/process` & `/api/simulate` return 409 when the task's CAD + drawing QA is not publishable); plus **round-5**: **image-guided generation** (`image_input.py`, `llm/vision.py`, `routes/vision.py`, `POST /api/vision/check` real multimodal probe with 600 s cache; mandatory preflight before image generation; canonical PNG stored as `final/input.png` + `input_image` metadata), **strict model-failure policy** (configured-LLM failure → clear model error, never a cached fallback; offline cache only for matched cached examples; unmatched prompts error instead of default flange), Ark/Doubao `thinking: disabled` + 4096 default tokens, QA/DFM feedback retry for geometry blockers, wide-part plate-thickness dimension fix, timeouts 60 s backend / 90 s desktop |
| **Frontend** (`frontend/`, React 19 + TypeScript + Vite + Three.js) | **Glassmorphism "industrial ChatGPT" desktop UI**: light frosted sidebar (新任务, `历史`, 工程文件 `.aifab.json`, 设置, status), custom borderless window controls via the WebView2 bridge, 3D viewport + 对话 / KPI / 工序 / 记录 tabs, timeline, glass composer, unified settings modal (通用 / 模型 / 关于) and feasibility report drawer. Streaming AI chat (SSE stage timeline, live build123d code, retry/fallback/result cards, isometric wireframe draw-on overlay); **material selector** (自动识别 + 10 materials) with material/weight/assumptions cards; **工程图 preview modal** (GB first-angle sheet, QA badge + collapsible QA/DFM details, 图号/版本/SHA-256, DXF/SVG/PDF/QA report/MBD downloads); **AI log export** links in chat result/error cards, record tab and Settings→关于; LLM settings with 8 provider presets + 测试连接; realistic per-op line scene (VMC, CNC lathe, radial drill, boring unit, deburring bench, vision gantry, band saw, conveyor, safety fence, pallets, stack lights, real STL workpieces); 6 example prompts. **Verified 2026-12-29**: backend `483 passed, 1 skipped`; frontend mock suites 82/82 + 149/149 + 171/171 checks with 0 console errors; packaged desktop E2E 50/50 (cache heat-sink flow: QA passed + DXF/SVG/PDF/MBD/QA + AI log ZIP/MD; live Doubao bearing block: `source=llm`, retries 1, 58.2 s, 4 建模假设, QA 1 DFM warning / 0 errors, 0 console errors); **round-3 engineering workbench**: stage modes `零件预览 / 工程图 / 产线回放` with a 5-step workflow stepper, inline SVG drawing stage with view chips (`整图 / 主视图 / A—A 剖视 / 左视图 / 轴测图`) and zoom/fit, **CAD editor** (PARAMS form + material + build123d script tab) and **Drawing editor** (live preview + title block / technical requirements / general notes / roughness / GD&T), QA-gated `是否验证产线回放` choice card (`验证产线回放 / 暂不验证 / 编辑参数 / 编辑图纸`), blocked card and 409 resync — `一键演示` stops after CAD + drawing QA and never auto-runs process/simulate; verified 2026-12-30: backend `493 passed, 1 skipped`; integrated browser E2E 55/55; packaged desktop E2E 23/23 (0 console errors); **round-5**: Law-Firm-inspired palette with **light/dark themes** (Settings → 外观 live switch, persisted), 3D render quality (low/medium/high/ultra), outline edges, auto-rotate, grid, reduce-motion prefs; PBR 3D studio part preview & themed line scene (`three/studio.ts`, `partGeometry.ts`); image upload / drag-drop / paste with vision-check chips and generation gating, cache-mode notice, full error-detail cards, drawing wheel-zoom + drag-pan; splash now rendered by WebView2 HTML page (`scripts/launcher/splash.html`) instead of WinForms painting. Verified 2026-12-30: backend `607 passed, 1 skipped`; frontend mock 83/83; 3D studio 35/35; real-backend browser E2E 30/30; live Doubao GPU-shroud prompt 70.3 s with QA 14/14 passed |
| **Containers** (`deploy/sim.Dockerfile`, `backend/Dockerfile`, `frontend/Dockerfile`, `frontend/nginx.conf`, `docker-compose.yml`) | **Authored but NOT executed in the authoring environment** — the Docker daemon was not running there (CI only checks `docker compose config -q` syntax). Verify with `docker compose up --build` on a machine with Docker. |
| **Verified path** | Local development: Python 3.12 venv + Uvicorn on `:8000`, Vite dev server on `:5173`, `virtual-path-sim` on `:8090` (or the automatic local fallback). Exercised end-to-end against a real isolated sim and driven through headless Chrome (one-click demo finishes in ~8 s, 0 console errors) |
| **Verified LLM paths** | Live OpenAI-compatible streaming against Doubao (`doubao-seed-2.2-turbo`): stepped shaft, bearing block, and the exact user prompt `生成一个高端显卡外壳` (round 5: 70.3 s, `source=llm`, retries 2 with DFM feedback repair, `graphics_card_shell` 320×90×227.5 mm, 226k triangles, 5 assumptions, QA passed 14/14, DXF/SVG/PDF/MBD generated; Ark `thinking: disabled` avoids 42–114 s reasoning-only empty responses); mock-provider matrix in `test_llm_client.py`/`test_vision.py` (compat ladder, reasoning/content-list chunks, multi-line SSE, multimodal image messages, vision probe classification, thinking-disabled fallback, QA feedback retry); offline demos use the 6 cached examples only |

### Round-2 hardening (production-oriented, honest scope)

- **MBD-driven drawing**: B-rep recognition (OCC faces/cylinders/sections), semantic PMI bound to feature IDs, truthful annotation manifest, GB first-angle sheet with A—A section, Ra roughness, vector GD&T + datums, 技术要求, Chinese title block, 图号/版本/几何 SHA-256.
- **QA gate + DFM**: 14 mandatory checks (views, overall/thickness dims, hole callouts + locating dims, roughness/GD&T/datum binding, tech notes, title block, artifacts, model hash, weight) block publishing on failure (`drawing_error`, no drawing files, QA + MBD JSON kept); DFM warns on hole edge distance < 1.5D, spacing < 2D, deep holes, slender shafts, tight tolerances and suggests clamping/sequence.
- **Materials + assumptions**: 10 common machining materials (auto-detect or select), mass from volume × density, material-aware technical requirements; missing/ambiguous specs are listed in `建模假设`.
- **All OpenAI-compatible providers**: Doubao, DeepSeek, Zhipu GLM, Qwen/DashScope, Kimi, SiliconFlow, OpenAI, Ollama/local; URL normalization, payload compat ladder, tolerant SSE/reasoning parsing, reasoning-only token-budget escalation, in-app 测试连接.
- **AI generation logs**: full trace (messages, stream deltas, raw replies, scripts, validation, worker stdout/stderr/tracebacks, retries, token-budget events, final QA/MBD) exported as JSON / Markdown / ZIP per task or all tasks, keys redacted.
- **Not claimed**: automatic multi-section views for arbitrary parts, full GD&T semantic stack-up, enterprise standard library or human sign-off workflow — these remain roadmap items (see `docs/architecture.md`).

---

### Round-3: engineering workbench — editable CAD & drawing, view switching, gated line verification

- **CAD editing**: parametric PARAMS patch (AST rewrite of the literal `PARAMS` dict, unknown keys/`shape` rejected, material override) or full build123d script replacement (static whitelist + sandbox); each successful edit re-runs STL/STEP → MBD/PMI → GB drawing/PDF → DFM/QA, bumps the revision (`A→B→C…`), records `edit_history`, clears stale process/simulate; CAD edits regenerate drawings from defaults and may change the geometry hash / drawing number.
- **Drawing editing**: title-block fields (零件名称/设计/审核/批准/数量/日期), technical-requirement lines, general notes (其余 Ra / 未注尺寸公差 / 未注几何公差), individual Ra values and GD&T tolerance values (`T-01…`, `R-01…`), merged across consecutive edits; geometry, STL/STEP bytes, SHA-256 and drawing number stay identical; all overrides flow through MBD → drawn sheet → manifest → QA gate.
- **Transactional safety**: failed edits return 422 with the validation/QA message and keep the previous `final/` artifacts, payload and revision; the UI keeps the editor open showing the error.
- **View switching**: `drawing_views` (truthful manifest cells, origin bottom-left, mm on 297×210) lets the UI render per-view vector crops (整图/主视图/A—A 剖视/左视图/轴测图) with zoom/fit in the center workbench and inside the Drawing editor.
- **Line gate & user choice**: after CAD + drawing QA the flow pauses with a choice card; `验证产线回放` runs 工艺→仿真→回放→报告, `暂不验证` stops, editors can fix issues; backend rejects process/simulate with 409 for tasks without publishable QA. QA-failed generations show a blocked card with edit/QA-report actions and disable line playback.
- **Not claimed**: interactive drag-and-drop annotation placement on the vector sheet (editing is form/metadata driven with deterministic re-render + QA), free-form 3D feature modeling by direct manipulation, automatic multi-section views, enterprise standard library / human sign-off workflow.

### Round-5: Law-Firm palette & dark/light themes, 3D studio, image→CAD with vision preflight, strict model-failure policy, WebView2 HTML splash

- **Palette & themes**: deep ink/navy + metallic steel-blue gradient + silver/ice/white (Law-Firm reference). Light = cool porcelain/silver frosted glass; Dark = deep ink/navy glass with steel-blue glows. `html[data-theme]` + `.app[data-theme]` drive every surface (sidebar, stage, chat cards, modals, editors, report, timeline, fullscreen overlays) and the 3D viewport via `theme` prop; default light, switchable live in **Settings → 外观** and persisted in localStorage.
- **Appearance & view settings**: 4 3D quality levels (流畅/标准/高/极致 → pixel ratio / shadow maps / PBR env), 显示轮廓边线, 自动旋转零件预览, 显示网格地面, 减少动效, reset defaults. 3D part preview: PBR metallic studio (PMREM `RoomEnvironment`, ACES tone mapping, crease-smoothed STL normals, `EdgesGeometry` outline, soft ground shadow, turntable ring/grid, reset-view button); line scene switches light/dark palettes; disposal leaves 0 geometries/textures. 2D drawing view adds wheel zoom (1×–4×), drag pan, double-click fit.
- **Image-guided generation + vision preflight**: upload button / window drag-drop overlay / clipboard paste → `POST /api/vision/check` real probe (red-PNG multimodal request; cached 10 min; cache mode still probed). Only `supported === true` (and configured, mode ≠ cache) enables generation; all generate flows send `image_data_url`/`image_name`; backend preprocesses (PNG/JPEG/WebP ≤ 8 MB → canonical PNG ≤ 1280 px), enforces the same preflight before task/stream creation (422 with clear copy on cache/unconfigured/unsupported/invalid image), stores `final/input.png`, returns `input_image_url`/`input_image`, keeps image metadata in edits/report/diagnostics (no base64 in trace/log bundles). Result/record cards show the reference thumbnail.
- **Strict model failure policy**: when an LLM is configured/attempted and fails (auth/quota/network/reasoning-only/truncated/static/worker), the API returns a clear `模型调用失败，未生成模型…` error (fail-fast 401/403/404/unconfigured) and **never** substitutes an unrelated cached model. Offline cache fallback requires no LLM attempted AND a keyword-matched cached example (`match_fallback_with_score > 0`); unmatched cache prompts error with the supported-examples message; the UI shows `.llm-cache-notice` + full error detail with 重试/配置模型 actions.
- **LLM reliability**: Ark/Doubao automatically get `thinking: {"type":"disabled"}` (with one retry without it if a provider rejects the field), default `LLM_MAX_TOKENS` 4096 (reasoning-only escalation to 8192), and **QA/DFM feedback retry** for geometry blockers (`DFM-SEVERITY`, hole spacing/edge, deep-hole, slenderness, wall, tolerance) while annotation/template failures are fixed by the drawing engine (wide shells now place the mandatory thickness dimension at the left of the lower view). Default backend `CAD_TIMEOUT_S` 60 s, desktop launcher 90 s.
- **WebView2 HTML splash**: WinForms-painted SplashForm removed. The same borderless window starts at 540×300×DPI hosting `splash.html` (inline CSS/JS, Law-Firm navy glass, bolt SVG, single status line, shimmer bar, exit; error panel/retry/log hint only on failure), starts services in parallel, then resizes to the main window and navigates to the React app. Fullscreen OS bridge (`win:fullscreen:enter/exit`, 2560×1440 ↔ 1800×1125) and robust port retries (distinct ports, 3 sim attempts, early process-exit detection) are preserved. Cross-platform note: the splash is now portable web tech; the Windows package keeps a thin WinForms host for window/process/WebView2 management and bundled Windows runtimes (macOS/Linux run the same FastAPI+React app via browser/Docker; a full cross-platform desktop shell is roadmap).

## Screenshots (real Vite + FastAPI + virtual-path-sim stack)

<img src="docs/screenshots/overview.png" width="860" alt="Light theme workbench (Law-Firm cool porcelain/silver frosted glass): bolt brand sidebar, workflow stepper, 3D studio viewport, AI chat rail and composer with 参考图 upload and cache-mode notice">
<img src="docs/screenshots/drawing.png" width="860" alt="Dark theme engineering drawing workbench: deep ink/navy frosted glass, GB first-angle sheet with view chips, zoom/pan hint, QA badge, and the QA-gated 是否验证产线回放 choice card">
<img src="docs/screenshots/part-light.png" width="860" alt="3D part preview in light theme: porcelain studio backdrop, metallic PBR part with navy outline edges, soft ground shadow, grid/turntable ring and axis labels">
<img src="docs/screenshots/part-dark.png" width="860" alt="3D part preview in dark theme: deep ink/navy studio with steel-blue rim lights, PBR metallic part, soft glow edges and grid">
<img src="docs/screenshots/line-playback.png" width="860" alt="Dark theme production-line playback with per-op machines, conveyor, fence, pallets and stack lights; playback timeline appears only in line mode">
<img src="docs/screenshots/fullscreen-line.png" width="860" alt="OS fullscreen dark line playback (webview window covers the full 2560×1440 monitor): floating stage mode switcher, 退出全屏 button, in-scene timeline bar and machine scene with no ambient chrome">
<img src="docs/screenshots/settings-appearance.png" width="860" alt="Settings → 外观 (dark theme): light/dark theme cards, 3D render quality options (流畅/标准/高/极致), and display switches (轮廓边线/自动旋转/网格地面/减少动效)">
<img src="docs/screenshots/image-vision.png" width="860" alt="Dark theme composer with a reference image (gpu-ref.png 96×64): real vision preflight (视觉支持 ✓ · 模型 doubao-seed-2-2-turbo-261215 · auto) shown on the attachment chip before generation">
<img src="docs/screenshots/splash.png" width="520" alt="WebView2 HTML splash page (540×300): deep ink/navy frosted glass, steel-blue bolt tile, wordmark, single status line, shimmer progress bar and exit button (no verbose hints)">

> Captured on 2026-12-30 from the real packaged desktop app / dev stack and headless Chrome: light & dark themes, GB MBD drawing workbench with view chips and gated line choice, PBR 3D studio part preview, themed production line (timeline only in line mode), Settings → 外观 configuration, image attachment + vision check block, and the WebView2 HTML splash. Default demo (flange, 10 workpieces, seed 42) still yields 8 good / 2 NG at S4, takt 86.7 s, bottleneck S1, verdict `有条件可行` when run against the bundled sim; real Doubao `生成一个高端显卡外壳` now produces a full part + QA-passed drawing in ~70 s. History, project files and settings are stored locally (SQLite / localStorage).

---

## The closed loop

```
 user prompt  "方形法兰盘，中心孔30mm，四角4个M8安装孔"
      │
      ▼
 POST /api/generate ──▶ [ LLM writes build123d script ] ──▶ [ static AST check ] ──▶ [ sandboxed child process ]
                              ▲                                    │ fail                     │ ok
                              └──── error / traceback, ≤ 3 retries ┘                          ▼
                                 (all attempts failed / no key / cache mode → cached fallback script)
                                                                                     STL + STEP + PARAMS
                                                                                               │
 PARAMS ──▶ POST /api/process ──▶ rule/template-first plan:  mill S1 → drill S2 → deburr S3 → inspect S4
                                                                                               │
 steps + workpieces + seed ──▶ POST /api/simulate ──▶ Scenario v1 ──▶ virtual-path-sim (HTTP, pinned commit)
                                                                              │  scenario upsert → sim-runs (validates) → NDJSON events
                                                                              ▼  (unreachable → deterministic local fallback)
                                                                     KPI (takt, NG rate, bottleneck, …) + trace
                                                                                               │
 Three.js STL preview + production-line playback (workpiece flow, S4 inspection, NG in red)
      │
      ▼
 GET /api/report/{task_id} ──▶ feasibility verdict (可行 / 有条件可行) + findings + suggestions + printable HTML
```

**Demo prompt:** `方形法兰盘，中心孔30mm，四角4个M8安装孔`

**Expected flow:** LLM (or cached fallback) produces a build123d script + material/assumptions → STL appears in the viewport with X/Y/Z dimensions and mass → MBD pipeline recognizes B-rep features and produces the GB drawing (QA-gated: DXF/SVG/PDF + `drawing_qa.json` + `mbd.json`) → process plan 铣削 → 钻孔 → 去毛刺 → 视觉检测 (S1–S4) → simulate 10 pieces (seed 42) → KPIs (节拍、NG 率、瓶颈) + event trace → timeline playback shows workpieces moving, S4 inspection triggering and NG parts turning red → report verdict (now with material/weight/QA summary). Closing line: **“AI 生成的不只是模型，而是一条能跑的生产路径。”**

**Try your own requirements:** pick a material in the composer (自动识别 or any of 10 common machining materials), type a free-form description with explicit sizes/features (e.g. `6061 铝板电机安装底板：外形 160×90×12mm，四角各 1 个 Ø9mm 通孔，孔中心距相邻两边各 14mm`), or use 示例. Missing/ambiguous dimensions are recorded in `建模假设` and shown in the result card. For **any generation bug**, use `导出 AI 日志` / `AI 日志 (ZIP)` in the chat card / 记录 tab (or Settings→关于→导出全部 AI 日志) to get prompts, full LLM raw replies, every attempt script + traceback, worker stdout/stderr, QA/DFM and environment with the API key redacted.

---

## Repository layout

```
virtual-path-ai-fab/
├── backend/
│   ├── app/
│   │   ├── main.py                 # FastAPI app factory, CORS, /api routers, /files static mount, /api/health
│   │   ├── config.py               # env-driven Settings (LLM_*, SIM_*, CAD_*, AIFAB_DATA_DIR, CORS_ORIGINS)
│   │   ├── models.py               # Pydantic request models
│   │   ├── storage.py              # SQLite (stdlib sqlite3): tasks, attempts, settings
│   │   ├── routes/                 # generate.py, edit.py, process.py, simulate.py, report.py, settings.py, tasks.py, diagnostics.py
│   │   ├── diagnostics.py          # AI generation trace recorder, diagnostics JSON/Markdown/ZIP collector, key redaction
│   │   ├── edits.py                # transactional CAD/drawing edit pipeline, PARAMS AST rewrite, revision bump, QA gate helper
│   │   ├── materials.py            # 10 common machining materials (density/heat treatment/surface), prompt detection
│   │   ├── cad/                    # static_check.py, runner.py, worker.py, fallbacks.py, brep_features.py, mbd.py, dfm.py, qa.py, drawing.py, pdf_export.py
│   │   ├── image_input.py          # reference image validation / canonical PNG preprocessing / publishing
│   │   ├── llm/                    # client.py (compat ladder, SSE parser, thinking-disabled for Ark/Doubao, connection test), cad_generator.py (retry loop, strict model-failure policy, QA feedback retry, trace, token escalation), vision.py (real multimodal probe + cache)
│   │   ├── process/                # generator.py (rules), templates.py (station templates, S4 NG rate 0.08)
│   │   ├── sim/                    # adapter.py (Scenario v1 + sim client), kpi.py, local_fallback.py
│   │   └── report/                 # builder.py (JSON report + standalone printable HTML)
│   ├── tests/                      # pytest suite
│   ├── requirements.txt            # pinned Python dependencies
│   ├── Dockerfile
│   └── .dockerignore
├── frontend/
│   ├── src/                        # React 19 + TypeScript UI; Three.js STL viewport + line playback
│   ├── nginx.conf                  # SPA fallback + /api/ and /files/ reverse proxy to backend:8000
│   ├── Dockerfile
│   ├── .dockerignore
│   ├── package.json
│   ├── package-lock.json           # required by `npm ci` in the Docker build
│   ├── vite.config.ts              # dev server proxies /api and /files to http://localhost:8000
│   └── tsconfig*.json
├── deploy/
│   └── sim.Dockerfile              # multi-stage build of virtual-path-sim at the pinned commit
├── docs/
│   ├── api-contract.md             # binding API + playback contract (source of truth)
│   ├── architecture.md             # components, flows, retry state machine, sandbox, Scenario mapping, schema
│   ├── prior-art.md                # Virtual Path suite provenance, commit pins, honest disclosure
│   ├── ai-usage.md                 # AI tools, prompts, runtime safety, OSS libraries, audit trail
│   ├── demo-script.md              # 3-minute live demo script (简体中文)
│   └── feasibility.md              # probe evidence, risks, what was verified vs not
├── docker-compose.yml              # sim + backend + frontend (3 services)
├── .env.example                    # environment template (copy to .env; never commit keys)
├── .gitignore
├── LICENSE                         # MIT
└── README.md
```

---

## Quick start

### Prerequisites

- **Python 3.12** (build123d 0.15.0 requires Python ≥ 3.12)
- **Node.js 22** + npm (frontend; the container uses `node:22-alpine`)
- **Java 17** (only for running `virtual-path-sim` outside Docker; optional thanks to the automatic local fallback)
- **Docker + Docker Compose v2** (optional; only for the container path)

### Environment file

```powershell
Copy-Item .env.example .env
```

With **no LLM settings** the app runs fully offline: generation uses the cached fallback scripts, so the demo works without any API key. To let the LLM write scripts live, fill `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL` in `.env` (any OpenAI-compatible `/chat/completions` endpoint: OpenAI, DeepSeek, Zhipu GLM, Moonshot, DashScope, Ollama, vLLM, …), or configure it at runtime:

```powershell
Invoke-RestMethod -Method Put -Uri http://localhost:8000/api/settings/llm -ContentType 'application/json' -Body '{"base_url":"https://api.deepseek.com/v1","api_key":"sk-...","model":"deepseek-chat","mode":"auto"}'
```

`LLM_MODE`: `auto` (call the LLM when `base_url` + `model` + a key or a localhost endpoint are configured, else cache) · `live` (always try the LLM first) · `cache` (never call the LLM). The key is stored only in env or the local SQLite DB, is never returned by the API (`has_api_key`, `api_key_hint: "****abcd"`), and `.env` is git-ignored.

### Path A — Docker Compose (authored, NOT verified in the authoring environment)

> **Honesty note:** the Docker daemon was not running in the environment where these files were written, so the images and Compose stack were **never built or executed there**. Treat the commands below as the intended deployment path and run them once on a machine with a working Docker daemon before relying on them.

```powershell
Copy-Item .env.example .env      # optional: fill LLM_* or leave empty for the offline demo
docker compose up --build        # first build clones virtual-path-sim at the pinned commit and compiles it with Maven
```

| Service | Image / build | Published port | Notes |
|---|---|---|---|
| `sim` | `deploy/sim.Dockerfile` (built from `virtual-path-sim` @ `1c2e14f03195c6396179e81326d4c51d18e6a774`) | internal `8090` only | healthcheck `GET /api/v1/health` → `UP`; `backend` waits for `service_healthy`; volume `sim-data:/data` |
| `backend` | `backend/Dockerfile` (`python:3.12-slim`, non-root user `aifab`, uid 10001) | `8000` | volume `aifab-data:/data`; env `SIM_SERVICE_URL=http://sim:8090`; `LLM_*` interpolated from `.env` in the repo root (no `env_file:` — the `.env` file may be absent) |
| `frontend` | `frontend/Dockerfile` (`node:22-alpine` build → `nginx:1.27-alpine`) | `8080 → 80` | nginx serves the SPA and proxies `/api/` and `/files/` to `backend:8000` |

Open <http://localhost:8080>. API directly at <http://localhost:8000/api/health>.

Compose forwards `LLM_MODE`, `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`, `LLM_TIMEOUT_S`, `LLM_MAX_RETRIES`, `CAD_TIMEOUT_S`, `SIM_TIMEOUT_S` from `.env`; the remaining tuning variables in `.env.example` (`LLM_TEMPERATURE`, `LLM_MAX_TOKENS`, `CAD_MAX_SCRIPT_CHARS`, `CORS_ORIGINS`) apply to local runs (or add them to `docker-compose.yml` if needed). LLM settings can also be configured at runtime via `PUT /api/settings/llm` (the DB overrides env).

### Path B — Local development (the verified path)

Run the three processes in three terminals from the repository root.

**1. Simulation service (optional — without it the backend uses the deterministic local fallback)**

Either from a sibling checkout of `virtual-path-sim` built with `mvn package` (pinned commit `1c2e14f`):

```powershell
java -jar ..\virtual-path-sim\target\virtual-path-sim-0.1.0-SNAPSHOT.jar   # http://localhost:8090
```

or with Docker (once a Docker daemon is available):

```powershell
docker compose up -d --build sim
```

**2. Backend — Windows (PowerShell):**

```powershell
cd backend
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python -m uvicorn app.main:app --port 8000
```

**2b. Backend — macOS / Linux:**

```bash
cd backend
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m uvicorn app.main:app --port 8000
```

**3. Frontend:**

```powershell
cd frontend
npm install
npm run dev        # http://localhost:5173 — Vite proxies /api and /files to http://localhost:8000
```

Open <http://localhost:5173>. The backend serves generated files under `backend/data/files/<task_id>/final/part.stl|.step` (or `AIFAB_DATA_DIR`), and its SQLite DB is `aifab.sqlite3` in the same data directory.

**Sanity checks**

```powershell
Invoke-RestMethod http://localhost:8000/api/health
Invoke-RestMethod http://localhost:8090/api/v1/health     # {"status":"UP",...} when sim is running
```

If `virtual-path-sim` is unreachable, `POST /api/simulate` still succeeds: `meta.source` becomes `"local-fallback"`, `meta.fallback_reason` says why, and the trace has the same shape (the UI shows the fallback badge).

### Path C — Windows desktop package (for sharing with non-developers, nothing to install)

`scripts/package-windows.ps1` builds a self-contained **VirtualPath-AIFab** folder plus `VirtualPath-AIFab-Windows-x64.zip` (≈ 284 MB zip / ≈ 630 MB unzipped (5817 files)) — a real Windows desktop client: **double-click → the app window opens and services start automatically; the UI is embedded in the window (no browser, no “start” button)**. The receiving machine needs no Python, Node, Java or Docker (Windows 10/11 with the built-in WebView2/Edge runtime).

| Inside the package | What it is |
|---|---|
| `Virtual Path AI-Fab.exe` | Desktop app (`scripts/launcher/Launcher.cs`, WinForms + `WebView2`): shows a small dark rounded **loading popup** (brand mark, engine status rows, flowing progress bar, exit / retry) while it picks free localhost ports, **auto-starts** the bundled sim (Java) and backend (Python) and warms the CAD cache; when the UI is ready the main borderless window appears and the popup closes. Closing the main window stops every child process (services + WebView2). Declares **PerMonitorV2 DPI awareness** (`app.manifest` + `exe.config`, with a `SetProcessDpiAwarenessContext` fallback) and sizes the window in physical pixels from `GetDpiForWindow`, so text, CSS and the WebGL canvas stay sharp at 125 % / 150 % display scaling. The window is **borderless**: the web UI draws its own title bar (drag region, minimize, maximize/restore, close via the WebView2 message bridge `win:minimize / win:toggleMax / win:close / win:drag`), while native resize edges, Aero Snap, DWM shadow and Windows 11 rounded corners are kept (`WS_THICKFRAME` + `WM_NCCALCSIZE` / `WM_GETMINMAXINFO` + DWM corner preference). If the WebView2 runtime is missing on a stripped-down OS it falls back to the system browser and says so |
| `Microsoft.Web.WebView2.*.dll`, `WebView2Loader.dll` | WebView2 SDK assemblies (nuget `Microsoft.Web.WebView2` 1.0.4129.50, copied next to the exe) |
| `runtime/python/` | Embedded CPython 3.12 + pruned `site-packages` (build123d 0.15.0, FastAPI, Uvicorn, …) |
| `runtime/java/` | Eclipse Temurin 17 JRE (runs the pinned sim jar) |
| `sim/virtual-path-sim-0.1.0-SNAPSHOT.jar` | The pinned `virtual-path-sim` build (upstream unmodified) |
| `backend/app/`, `backend/web/` | FastAPI backend + built React frontend served from one origin (`AIFAB_WEB_DIR` points at the `web` folder; API routes and `/files` take precedence over the static catch-all) |
| `config.env.example` | Optional `LLM_*` settings (copy to `config.env`); alternatively use the in-app 「设置 → 模型」 |
| `start-cli.bat` | Console fallback launcher (system browser, fixed ports: sim 18091, UI 18001) |
| `使用说明.txt` | Chinese end-user guide |

Rebuild it (needs `backend/.venv`, the built `frontend/dist`, and `../virtual-path-sim/target/virtual-path-sim-0.1.0-SNAPSHOT.jar`; runtime archives — Python embeddable, Temurin JRE, WebView2 SDK — are downloaded into a cache on first run):

```powershell
pwsh -File scripts/package-windows.ps1            # writes the folder + zip to the Desktop (or use -DestRoot <dir>)
```

Verified on 2026-12-30 (round 5): launching the packaged `Virtual Path AI-Fab.exe` shows the **WebView2 HTML splash** (`splash.html`, 540×300 CSS / 675×375 physical at 125% DPI, bolt wordmark, single status line `正在启动…`, shimmer bar, 退出, no verbose hints) for ~9–13 s while the bundled sim + backend start; the **same window** then resizes to 1800×1125 and navigates to the React app (`main window shown`), with no blank dark flash. Packaged E2E (on a clean zip-extracted copy, so a concurrently running user instance was not disturbed) passed **29/29 checks** with 0 console errors: light/dark theme switch in Settings → 外观 (html/app/3D viewport props update, persisted across reload), 3D quality ultra + grid toggle, offline cache notice + 去配置, dark drawing workbench with view chips and zoom/drag pan, 一键演示 stopped at choice card, explicit 验证产线回放 ran real bundled sim (source=sim, 8 good), timeline visible only in line mode, **OS fullscreen covered the full monitor 2560×1440 and restored 1800×1125**, right-side rail/composer collapse anchors stayed fixed, real Doubao `POST /api/vision/check` returned `supported: true` for a dropped reference PNG (`doubao-seed-2-2-turbo-261215 · auto`), restoring `auto` mode before close, and closing left **0** child processes. Live Doubao prompt `生成一个高端显卡外壳`: **70.3 s**, `source=llm`, retries 2 (attempt 1 blocked by DFM hole-edge → QA feedback retry; attempt 2 transient network error; attempt 3 success), shape `graphics_card_shell` 320×90×227.5 mm, 226,108 triangles, 5 assumptions, QA **14/14 passed**, DXF/SVG/PDF/MBD + 4 views generated. Backend full suite `607 passed, 1 skipped`; real-backend browser E2E 30/30 (themes, appearance settings, cache notice, dark drawing pan/zoom, real sim line, image-drop vision block without LLM); frontend mock 83/83 and 3D studio 35/35. The `.exe` is an unsigned self-compiled binary (SmartScreen may ask for “更多信息 → 仍要运行”); the zip contains no API keys or user data (5817 files, 283.9 MiB; in-app LLM settings live only in the local `data/aifab.sqlite3`, the authoring package folder keeps the user's Doubao settings in `auto` mode with no tasks).

---

## API overview

Base URL `/api`; all bodies are JSON (UTF-8); errors use `{"detail": "..."}`. The **binding contract** is [`docs/api-contract.md`](docs/api-contract.md) — this table is only a map.

| Method & path | Purpose | Contract |
|---|---|---|
| `GET /api/health` | Liveness + effective LLM mode/configured + sim URL | §1 |
| `POST /api/generate` | Prompt (+ optional `material`, `image_data_url`/`image_name` for image-guided generation with **vision preflight**) → build123d script → sandboxed run → STL/STEP, GB drawing DXF/SVG/PDF + `drawing_qa` + MBD JSON, `material`, `assumptions`, `input_image_url`/`input_image`, `params`, `metrics`, `attempts`, `revision`, `edit_history`, `edit`, `drawing_views`, `drawing_edit`; strict model-failure errors (no silent fallback) | §2, §11 |
| `POST /api/vision/check` | Real multimodal probe of the configured/override LLM: `{supported, configured, mode, model, reason, latency_ms, cached}` (10-min cache; nothing persisted; key never echoed) | §6 |
| `POST /api/tasks/{task_id}/edit` | Edit CAD (`params` PARAMS patch / `material` / full `script`) or drawing (`title_block` / `tech_requirements` / `general_notes` / `roughness` / `gdt` overrides) → transactional re-run of MBD/drawing/QA, revision bump, history; 422 on validation/QA failure keeps old version | §13 |
| `POST /api/generate/stream` | Same request body as `/api/generate`, streamed as SSE: `task`, `stage`, `llm_delta` (streamed LLM tokens), `attempt`, `result` / `error` | §10 |
| `POST /api/process` | CAD `params` → ordered `steps` + `rules`; rule/template-first, LLM never required. With `task_id`, gated: CAD + drawing QA must be `publishable=true`, else 409 | §3, §13 |
| `POST /api/simulate` | `steps` + `workpieces` (1..100, default 10) + `seed` (default 42) → `kpi`, `trace`, `meta.source` (`sim` / `local-fallback`) | §4; with `task_id` the same CAD + drawing QA gate applies (409 otherwise) |
| `GET /api/report/{task_id}` | Feasibility report (`?format=json` default, `?format=html` standalone printable page); `404` unknown task, `409` when CAD or simulation is missing | §5 |
| `GET /api/settings/llm`, `PUT /api/settings/llm`, `POST /api/settings/llm/test` | Runtime LLM config (`mode`, `base_url`, `model`, `api_key`; key never returned) + connection test with unsaved overrides | §6 |
| `GET /api/tasks`, `GET /api/tasks/{task_id}`, `DELETE /api/tasks/{task_id}` | Task history: newest-first summaries (verdict, KPI, sources, workpieces), full task payload + computed report, delete task (+ attempts) | §8 |
| `GET /api/tasks/{task_id}/diagnostics`, `…/report.md`, `…/bundle.zip`, `GET /api/diagnostics/export.zip` | Complete AI generation logs for debugging (JSON / Markdown / ZIP / all tasks; API key redacted) | §12 |
| `GET /files/{task_id}/final/{part.stl,part.step,drawing.dxf,drawing.svg,drawing.pdf,drawing_qa.json,mbd.json}` | Generated artefacts, served read-only from the data directory | header |

KPI fields returned by `/api/simulate`: `cycle_time`, `ng_rate`, `bottleneck`, `throughput_units`, `scrap_units`, `lead_time_s`, `lead_time_p95_s`, `on_time_rate`, `max_utilization`, `stations[]`. Trace events: `job.arrive`, `job.start`, `job.finish` (`data.scrapped` marks NG), `machine.state`, `order.done`, `shift.change`, sorted by `t`. Project files (`.aifab.json`, §9) are exported and imported entirely in the frontend (no backend endpoint).

---

## Design decisions

1. **Bring your own LLM, any OpenAI-compatible endpoint.** No vendor lock-in and no key shipped with the repo. The user supplies `base_url` / `api_key` / `model` via `.env` or `PUT /api/settings/llm`. With no key, `LLM_MODE=cache` behaviour is automatic and the cached build123d scripts drive the demo offline.
2. **The LLM writes a script, never executes code unsandboxed.** Generated Python is limited to `from build123d import *` / `import math`, must define a literal `PARAMS` dict plus `build_part()`/`part`, and passes a static AST whitelist (bans dunder attributes, `open`, `eval`, `exec`, `__import__`, `os`, `sys`, `subprocess`, `socket`, …; 20 KB limit) before it runs in an isolated child process (`python -I`, minimal env without secrets, temp working dir, 30 s default timeout (45 s in the desktop launcher; covers a cold OpenCascade start, complex LLM parts and drawing export)) with a runtime audit hook (blocks subprocess/network/dangerous `os` events and writes outside the output directory) and restricted builtins with an import whitelist. In Docker the backend runs as non-root user `aifab` (uid 10001). **Honest note:** this is defense-in-depth for a demo, not a hardened multi-tenant sandbox.
3. **Process planning is template-first, not LLM-first.** Features in `params` map deterministically to operations and stations (`mill → drill → deburr → inspect`), so a plan always exists and the simulation always has valid steps.
4. **`virtual-path-sim` is reused as an HTTP service at a pinned commit** (`1c2e14f03195c6396179e81326d4c51d18e6a774`), built from source by `deploy/sim.Dockerfile`. The upstream repo is not modified and not vendored; the adapter only calls `/api/v1/scenarios`, `/api/v1/sim-runs` and `/api/v1/sim-runs/{runId}/events`.
5. **The NG demo is driven only by the simulation's S4 inspection scrap rate** (`scrapRate`, default `0.08`). A `job.finish` event with `data.scrapped=true` at S4 is rendered red in playback and stops at that station. `virtual-path-vision` is **not** integrated (it is a Windows WPF/.NET application, outside the Linux container path); the S4 “vision inspection” is a simulation gate.
6. **Every external dependency has a deterministic fallback.** Cached CAD scripts for the LLM; a deterministic local trace + KPI generator (seeded, same event shape, `meta.source = "local-fallback"` + reason) for the sim. The UI badges the fallback state instead of hiding it.
7. **SQLite for everything local** (stdlib `sqlite3`, WAL): tasks with per-stage JSON payloads, every generation attempt (script + error + duration), and runtime LLM settings. Generated STL/STEP files live on disk under the data directory and are served under `/files`.

---

## Scope and non-goals

**In scope (Stage A):** one part, one process chain, one cell/line with four stations (S1–S4), a single work order of 1..100 workpieces, one seed, 3D STL preview, timeline playback, feasibility report.

**Out of scope (explicit non-goals):**

- Not a full MES (no scheduling, inventory, users, multi-order dispatching)
- No real PLC handshake or hardware I/O (the sim's PLC simulator is not used here)
- No multi-part assembly or multi-product routing
- No domestic-GPU adaptation or local model serving
- No CAM toolpaths or G-code generation
- No `virtual-path-vision` integration; NG is simulation-only (S4 `scrapRate`)
- No authentication / multi-tenancy; do not expose the LLM settings endpoint or the CAD sandbox to untrusted users

---

## Documentation

| Document | What it covers |
|---|---|
| [`docs/api-contract.md`](docs/api-contract.md) | Binding API + playback contract (source of truth; not modified by the docs work) |
| [`docs/architecture.md`](docs/architecture.md) | Component diagram, request flow, module responsibilities, LLM retry state machine, sandbox layers, params → process rules, Scenario v1 mapping, KPI definitions, fallbacks, persistence schema, deployment topology, security notes, Stage B–D roadmap |
| [`docs/prior-art.md`](docs/prior-art.md) | The Virtual Path suite (links, licenses, commit pins), what is new in this submission, honest timeline disclosure, why this is not just another Text-to-CAD |
| [`docs/ai-usage.md`](docs/ai-usage.md) | AI coding tools, runtime LLM usage and safety, prompt strategy, fallbacks, open-source libraries and licenses, how to audit |
| [`docs/demo-script.md`](docs/demo-script.md) | 3-minute live demo script (简体中文): shot-by-shot timeline, pre-flight checklist, fallback switches, Q&A |
| [`docs/feasibility.md`](docs/feasibility.md) | Feasibility probe evidence (2026-12-27), architecture rationale, risks and mitigations, verified vs not-yet-verified |

---

## License and attribution

This repository is released under the **MIT License** (see [`LICENSE`](LICENSE)).

- `virtual-path-sim` (MIT, © Virtual Path Sim Contributors) is reused as an unmodified HTTP service built from <https://github.com/Virtual-Path/virtual-path-sim> at commit `1c2e14f03195c6396179e81326d4c51d18e6a774`.
- The other repositories of the Virtual Path suite (`virtual-path-core`, `virtual-path-vision`, `virtual-path-mes`) are pre-existing projects by the same authors; they are **not** imported, linked or modified by this submission (see [`docs/prior-art.md`](docs/prior-art.md)).
- All third-party libraries keep their own licenses; see the library table in [`docs/ai-usage.md`](docs/ai-usage.md).

---

## 中文摘要

**Virtual Path AI-Fab** 是 Hackbridge × neXus AI Hackathon 2027 赛道 `05 AI × Business · 产业落地` 的参赛项目。

输入一句自然语言（例如“方形法兰盘，中心孔30mm，四角4个M8安装孔”），系统让大模型生成 build123d 建模脚本，经静态白名单检查与隔离子进程沙箱执行后导出 STL/STEP 与参数；再由规则/模板优先的工艺规划得到四工位工序链（铣平面 S1 → 钻孔 S2 → 去毛刺 S3 → 视觉检测 S4）；随后把工序映射为 Scenario v1，调用固定提交的离散事件仿真服务 `virtual-path-sim`，得到节拍、NG 率、瓶颈等 KPI 与事件轨迹，并在 Three.js 中回放产线（S4 检测触发、NG 品变红）；最后生成“可行 / 有条件可行”的可行性报告（JSON 与可打印 HTML）。收尾语：**“AI 生成的不只是模型，而是一条能跑的生产路径。”**

**当前状态（Stage A）：** 后端流水线已实现并测试；前端演示界面已完成；Docker/Compose 容器定义已编写，但**编写环境未运行 Docker 守护进程，尚未实际构建/运行验证**，请在具备 Docker 的机器上执行 `docker compose up --build` 验证；已验证的是本地开发路径（Python 3.12 + Uvicorn、Vite、`virtual-path-sim` jar 或本地确定性回退）。

**关键设计：** 任意 OpenAI 兼容 `/chat/completions` 接口、用户自填密钥（仅存本地 SQLite 或环境变量，永不回显、不入库提交）；无密钥时自动使用缓存脚本离线演示；LLM 失败时把 traceback 反馈给模型，最多重试 3 次；仿真服务不可达时自动使用确定性的本地回退轨迹并明确标注；NG 仅来自仿真 S4 检测工位的 `scrapRate`（默认 0.08），未集成 `virtual-path-vision`。

**范围边界：** 单零件、单工艺链、单产线 4 工位；不是完整 MES；不做真实 PLC 握手、多零件装配、国产 GPU 适配与 CAM 刀路。

**诚实披露：** 在线初赛于 2026-11-29 开始，而 `virtual-path-sim` 创建于 2026-12-25/26（初赛开始之后），套件内其他仓库在初赛期间也有提交。四个 Virtual Path 仓库相对本次提交属于既有基础设施，**本次竞赛的全部新增代码都在新仓库 `virtual-path-ai-fab` 中**，未修改任何旧仓库，复用仅通过固定提交的 sim HTTP API 进行。详见 [`docs/prior-art.md`](docs/prior-art.md)。

更多内容见 [`docs/architecture.md`](docs/architecture.md)、[`docs/ai-usage.md`](docs/ai-usage.md)、[`docs/demo-script.md`](docs/demo-script.md)、[`docs/feasibility.md`](docs/feasibility.md)。
