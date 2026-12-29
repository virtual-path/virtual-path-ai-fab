# Virtual Path AI-Fab

**Natural language → LLM-generated build123d CAD script → STL/STEP + params JSON → process plan → discrete-event simulation → 3D production-line playback + feasibility report.**

Hackbridge × neXus AI Hackathon 2027 · Track `05 AI × Business · 产业落地`
Online prelim 2026-11-29 → submission 2027-01-21 · Guangzhou semi-final 2027-01-22..24

> “AI 生成的不只是模型，而是一条能跑的生产路径。”
> *AI generates more than a model — it generates a production path that actually runs.*

---

## Status (Stage A)

| Area | State |
|---|---|
| **Backend** (`backend/`, FastAPI + build123d + SQLite) | Implemented and tested: `generate → process → simulate → report`, LLM settings, sandboxed CAD runner, LLM retry loop, cached fallbacks, deterministic local simulation fallback; plus **2D engineering drawings** (DXF + SVG, A4 landscape: third-angle FRONT/TOP/RIGHT/ISO views, dimensions, title block — `backend/app/cad/drawing.py`), **part-family process routing with equipment** (prismatic → CNC machining center / radial drill / deburring bench / vision station; rotational → CNC lathe / boring unit / …; `family`, `family_label`, per-step `equipment`), 3 more cached standard parts (stepped shaft with keyway, heat sink, bearing block), a build123d-0.15-hardened LLM prompt + robust code extraction + tolerant hole-name feature extraction |
| **Frontend** (`frontend/`, React 19 + TypeScript + Vite + Three.js) | **Glassmorphism "industrial ChatGPT" desktop UI** on a soft pastel mesh background: light frosted-glass **sidebar** (navy monogram, 新任务, minimal `历史` list with status dot + time, 工程文件 import/export `.aifab.json`, 设置, status line), glass topbar with **custom window controls** (desktop host only: drag region, minimize, maximize/restore, close via the WebView2 bridge in `desktop.ts`), 3D viewport card + right rail with **对话 / KPI / 工序 / 记录** tabs, timeline, glass bottom **composer**, unified glass **Settings** modal (通用 / 模型 / 关于) and the feasibility report drawer. Tab **对话** (default) is an AI chat thread with live SSE-driven progress (stage timeline, streaming build123d code, retry notices, result cards, quick actions); while generating, the viewport plays a refined **isometric CAD wireframe draw-on animation** (`GENERATING PART`, glass HUD with a 5-segment progress bar and elapsed timer, floating streamed code). The standalone HTML report uses the same light design. Line playback renders realistic per-op machines (VMC enclosure, CNC lathe, radial drill, boring unit, deburring bench, vision gantry, band saw), a detailed conveyor, safety fence + floor stripes, raw-material and finished pallets, NG trays and three-tier stack lights, with workpieces reusing the loaded STL geometry; generate result cards & the 记录 tab expose a **工程图** preview modal (SVG on a white sheet) plus DXF/SVG downloads; example prompts expanded to 6 (flange, L-bracket, bushing, stepped shaft, heat sink, bearing block) |
| **Containers** (`deploy/sim.Dockerfile`, `backend/Dockerfile`, `frontend/Dockerfile`, `frontend/nginx.conf`, `docker-compose.yml`) | **Authored but NOT executed in the authoring environment** — the Docker daemon was not running there (CI only checks `docker compose config -q` syntax). Verify with `docker compose up --build` on a machine with Docker. |
| **Verified path** | Local development: Python 3.12 venv + Uvicorn on `:8000`, Vite dev server on `:5173`, `virtual-path-sim` on `:8090` (or the automatic local fallback). Exercised end-to-end against a real isolated sim and driven through headless Chrome (one-click demo finishes in ~8 s, 0 console errors) |
| **Verified LLM path (authoring probe)** | One live request to a Zhipu GLM endpoint via the OpenAI-compatible client produced a working flange script on the first attempt (no retries, STL exported); offline demonstrations use the cached fallback |

---

## Screenshots (real Vite + FastAPI + virtual-path-sim stack)

<img src="docs/screenshots/overview.png" width="860" alt="Glass desktop shell: light frosted sidebar with minimal history, custom window controls in the title bar, 3D viewport, AI chat rail and bottom composer">
<img src="docs/screenshots/chat-progress.png" width="860" alt="AI generation in progress: isometric CAD wireframe draw-on animation in the viewport + streaming code and stage timeline in the chat">
<img src="docs/screenshots/line-playback.png" width="860" alt="Realistic production-line playback: per-op machines (VMC, drill, deburring bench, vision gantry), conveyor, safety fence, raw-material / finished pallets and stack lights">
<img src="docs/screenshots/drawing.png" width="860" alt="Engineering drawing preview modal: A4 third-angle sheet with FRONT/TOP/RIGHT/ISO views, dimensions, title block and DXF/SVG downloads">
<img src="docs/screenshots/report.png" width="860" alt="Feasibility report drawer (glass): verdict, KPIs, findings, suggestions">
<img src="docs/screenshots/settings.png" width="860" alt="Glass Settings modal - model tab (LLM mode, base URL, model, API key)">
<img src="docs/screenshots/splash.png" width="520" alt="Small loading popup shown at startup (brand mark, engine status rows, flowing progress bar, exit button)">

> Captured on 2026-12-29 from the real packaged desktop app (WebView2, 125% display scaling, `dpr=1.25`) and the dev stack: demo prompt, 10 workpieces, seed 42; live LLM streaming via an OpenAI-compatible endpoint and cached-fallback mode both verified: 8 good / 2 NG at S4, takt 86.7 s, bottleneck S1, verdict `有条件可行`. Generation is a visible process — `POST /api/generate/stream` pushes SSE stage events and LLM token deltas; the viewport plays an isometric wireframe draw-on animation and the 对话 tab shows the live stage timeline, streaming build123d code and result cards; every part also exports a 2D **engineering drawing** (DXF + SVG) and the process plan switches equipment by part family (machining center vs CNC lathe cell). History, project files and settings are stored locally (SQLite / localStorage).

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

**Expected flow:** LLM (or cached fallback) produces a build123d script → STL appears in the viewport with X/Y/Z dimensions → process plan 铣平面 → 钻孔 → 去毛刺 → 视觉检测 (S1–S4) → simulate 10 pieces (seed 42) → KPIs (节拍、NG 率、瓶颈) + event trace → timeline playback shows workpieces moving, S4 inspection triggering and NG parts turning red → report verdict. Closing line: **“AI 生成的不只是模型，而是一条能跑的生产路径。”**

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
│   │   ├── routes/                 # generate.py, process.py, simulate.py, report.py, settings.py
│   │   ├── cad/                    # static_check.py (AST whitelist), runner.py, worker.py (isolated child), fallbacks.py
│   │   ├── llm/                    # client.py (OpenAI-compatible /chat/completions + runtime settings), cad_generator.py (retry loop)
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

`scripts/package-windows.ps1` builds a self-contained **VirtualPath-AIFab** folder plus `VirtualPath-AIFab-Windows-x64.zip` (≈ 282 MB zip / ≈ 624 MB unzipped) — a real Windows desktop client: **double-click → the app window opens and services start automatically; the UI is embedded in the window (no browser, no “start” button)**. The receiving machine needs no Python, Node, Java or Docker (Windows 10/11 with the built-in WebView2/Edge runtime).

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

Verified on 2026-12-28: launching the packaged `Virtual Path AI-Fab.exe` opened the app window, **started sim + backend automatically** (free ports), loaded the UI inside the WebView2 viewport (1424×861) with zero console errors, ran the one-click demo with a live LLM (`source: llm`, Doubao) against the bundled sim in **14.0 s** (cached-script mode: 7.4 s) — 8 good / 2 NG at S4, takt 86.7 s, 167 events — and closing the window terminated the backend, sim and WebView2 processes. The `.exe` is an unsigned self-compiled binary, so Windows SmartScreen may ask for “更多信息 → 仍要运行”; the zip contains no API keys (in-app LLM settings live only in the local `data/aifab.sqlite3`).

---

## API overview

Base URL `/api`; all bodies are JSON (UTF-8); errors use `{"detail": "..."}`. The **binding contract** is [`docs/api-contract.md`](docs/api-contract.md) — this table is only a map.

| Method & path | Purpose | Contract |
|---|---|---|
| `GET /api/health` | Liveness + effective LLM mode/configured + sim URL | §1 |
| `POST /api/generate` | Prompt → build123d script → sandboxed run → STL/STEP + `params` + `metrics` + `attempts` (`source`: `llm` / `fallback`, `retries` 0..3) | §2 |
| `POST /api/generate/stream` | Same request body as `/api/generate`, streamed as SSE: `task`, `stage`, `llm_delta` (streamed LLM tokens), `attempt`, `result` / `error` | §10 |
| `POST /api/process` | CAD `params` → ordered `steps` (mill S1, drill S2, deburr S3, inspect S4) + `rules`; rule/template-first, LLM never required | §3 |
| `POST /api/simulate` | `steps` + `workpieces` (1..100, default 10) + `seed` (default 42) → `kpi`, `trace`, `meta.source` (`sim` / `local-fallback`) | §4 |
| `GET /api/report/{task_id}` | Feasibility report (`?format=json` default, `?format=html` standalone printable page); `404` unknown task, `409` when CAD or simulation is missing | §5 |
| `GET /api/settings/llm`, `PUT /api/settings/llm` | Runtime LLM config (`mode`, `base_url`, `model`, `api_key`); key never returned | §6 |
| `GET /api/tasks`, `GET /api/tasks/{task_id}`, `DELETE /api/tasks/{task_id}` | Task history: newest-first summaries (verdict, KPI, sources, workpieces), full task payload + computed report, delete task (+ attempts) | §8 |
| `GET /files/{task_id}/final/part.stl`, `part.step` | Generated artefacts, served read-only from the data directory | header |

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
