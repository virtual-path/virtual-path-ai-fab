# Architecture — Virtual Path AI-Fab

Stage A (submission scope). The binding API and playback contract is
[`api-contract.md`](api-contract.md); this document explains how the system
behind that contract is put together. Where the two disagree, the contract
wins.

---

## 1. Overview

AI-Fab turns one natural-language part description into a running,
simulated production path:

1. **CAD generation** — an LLM (any OpenAI-compatible `/chat/completions`
   endpoint) writes a `build123d` Python script; the backend validates and runs
   it in a sandboxed child process and exports `part.stl`, `part.step`,
   `PARAMS` and geometric metrics. Failures are fed back to the LLM (up to 3
   corrective retries); if that does not succeed, or no LLM is configured, a
   cached pre-written script is used.
2. **Process planning** — CAD parameters are mapped by rules and station
   templates (no LLM required) to an ordered chain of operations and stations:
   `mill (S1) → drill (S2) → deburr (S3) → inspect (S4)`.
3. **Discrete-event simulation** — the steps are converted into a
   `virtual-path-sim` Scenario v1 document (scenario id `scn_aifab_<chain hash>`,
   derived from the process chain — see §7), stored via
   the sim HTTP API and simulated synchronously for one seed and one work
   order. The backend normalises the KPI record and NDJSON event log into the
   contract shape (`kpi`, `trace`, `meta`). If the sim service is unreachable
   or rejects the scenario, a deterministic local generator produces a trace
   of the same shape and `meta.source` becomes `"local-fallback"`.
4. **Playback and reporting** — the React/Three.js frontend renders the STL
   part and replays the trace on a four-station line; `/api/report/{task_id}`
   condenses the stored task into a feasibility verdict (`可行` / `有条件可行`),
   findings, suggestions and a standalone printable HTML page.

Design principles:

- **Deterministic where it matters.** Process planning, station templates,
  the simulation engine (fixed seed) and the local fallback are deterministic;
  the LLM is the only non-deterministic component, and it is always wrapped in
  validation, retries and a deterministic fallback.
- **The LLM writes code, not actions.** It never gets tools, never touches the
  database or network, and its output only runs after three independent
  checks (see §6).
- **Reuse by contract, not by fork.** `virtual-path-sim` is consumed over HTTP
  at a pinned commit; no upstream code is copied or modified.
- **Fail visibly, never silently.** Every fallback is recorded in the response
  (`source`, `retries`, `attempts`, `meta.source`, `meta.fallback_reason`) and
  surfaced in the UI and the report.

---

## 2. Component diagram

```mermaid
flowchart LR
    subgraph Browser["Browser"]
        UI["React 19 + TypeScript UI<br/>Three.js WebGL 2.0 viewport &amp; playback"]
    end

    subgraph FE["frontend container / Vite dev server"]
        NGX["nginx :80 (compose) or Vite :5173<br/>SPA + proxy /api and /files"]
    end

    subgraph BE["backend — FastAPI (Python 3.12)"]
        API["routes/<br/>generate · process · simulate · report · settings"]
        GEN["llm/<br/>OpenAI-compatible client + retry loop"]
        CAD["cad/<br/>static_check → runner → worker (sandbox)"]
        FBK["cad/fallbacks.py<br/>cached build123d scripts"]
        PROC["process/<br/>rules + station templates"]
        SIMA["sim/adapter.py<br/>Scenario v1 builder + sim client"]
        LOC["sim/local_fallback.py<br/>deterministic trace generator"]
        REP["report/builder.py<br/>JSON + printable HTML"]
        DB[("SQLite<br/>tasks · attempts · settings")]
        FILES[["data/files/<task_id>/final/<br/>part.stl · part.step"]]
    end

    subgraph SIM["sim container — virtual-path-sim (Java 17, Spring Boot 3.3)"]
        SIMAPI["/api/v1<br/>scenarios · sim-runs · events"]
        SIMDATA[("sim-data volume<br/>scenarios · runs · NDJSON events")]
    end

    LLM["Any OpenAI-compatible<br/>/chat/completions endpoint<br/>(user-supplied key)"]

    UI --> NGX
    NGX --> API
    NGX --> FILES
    API --> DB
    API --> GEN
    API --> PROC
    API --> SIMA
    API --> REP
    GEN --> LLM
    GEN --> CAD
    GEN --> FBK
    GEN --> DB
    CAD --> FILES
    PROC --> SIMA
    SIMA -->|"HTTP /api/v1"| SIMAPI
    SIMA -.->|"on failure"| LOC
    SIMAPI --> SIMDATA
    REP --> DB
```

Text view of the same deployment (Docker Compose, §12):

```
browser ──▶ frontend (nginx :80 → host :8080)
              ├── /            → static SPA
              ├── /api/*       → backend:8000
              └── /files/*     → backend:8000
backend:8000 ──▶ sim:8090 (virtual-path-sim, internal)   [optional at runtime: local fallback]
backend:8000 ──▶ LLM endpoint (external, only when configured)
```

---

## 3. End-to-end request flow

A full demo run is four calls; each stage is persisted on the task so the
report can be rebuilt later.

| # | Call | Backend work | Persisted on task |
|---|---|---|---|
| 0 | `GET /api/health` | reads effective LLM config (env + DB) and sim URL | — |
| 1 | `POST /api/generate {prompt}` | create task `tsk_<10 hex>` (or reuse `task_id` and clear its `process`/`simulate` stages) → LLM/fallback script → static check → sandboxed run → copy STL/STEP to `final/` → record each attempt | `generate_json`, status `generated`, rows in `attempts` |
| 2 | `POST /api/process {params, task_id}` | `generate_process(params)` → ordered steps + rules + summary | `process_json`, status `processed` (clears stale `simulate`) |
| 3 | `POST /api/simulate {steps, workpieces, seed, task_id}` | normalise steps → build Scenario v1 → sim HTTP calls (or local fallback) → KPI/trace/meta | `simulate_json`, status `simulated` |
| 4 | `GET /api/report/{task_id}` | `build_report(task)` → verdict, findings, suggestions | none (derived on read) |

Notes:

- `task_id` is optional on `/api/process` and `/api/simulate`; `/api/simulate`
  creates a task when omitted so a report can still be requested afterwards.
- An unknown `task_id` on `/api/generate`, `/api/process` or `/api/simulate`
  returns `404`. Regenerating an existing task clears downstream stages so the
  report can never mix a new part with an old process plan or simulation.
- `GET /api/report/{task_id}` returns `409` when the task has no CAD
  generation result yet **or** no simulation result yet, and `404` for an
  unknown task.
- `/api/simulate` does not require `/api/process` to have been called: the
  steps sent in the request are echoed (normalised) and stored in
  `simulate_json`; the report prefers `simulation.steps` and falls back to
  `process.steps`.

### 3.1 Sim call sequence (inside `POST /api/simulate`)

```
normalize_steps(steps) ──▶ build_scenario(task_id, steps, workpieces, seed)
        │
        ▼
SimClient(settings.sim_url, timeout=SIM_TIMEOUT_S, trust_env=False)
  1. PUT  /api/v1/scenarios/{scenarioId}      (create or replace)
        └─ 404 → POST /api/v1/scenarios ; 409 → PUT again
  2. POST /api/v1/sim-runs  {"scenarioId", "seeds":[seed], "detail":"standard"}
        └─ synchronous 201; status must be COMPLETED
  3. GET  /api/v1/sim-runs/{runId}/events?seed=<seed>
          &types=job.arrive,job.start,job.finish,machine.state,order.done,shift.change
        │
        ▼
map_sim_result(record, events, steps, scenario, seed, workpieces)
  → kpi (from aggregate + kpis[0]), trace (normalised, sorted by t), meta{source:"sim", workpieces, …}
        │
  any SimUnavailable / httpx.HTTPError / ValueError / KeyError / TypeError
        ▼
simulate_local(task_id, steps, scenario, workpieces, seed, fallback_reason)
  → kpi, trace, meta{source:"local-fallback", run_id:null, fallback_reason}
```

The sim service validates the stored scenario again when a run is submitted
(`422 SCENARIO_INVALID` on error-severity violations); the adapter treats any
non-2xx response as `SimUnavailable` and falls back. The feasibility probe
(see [`feasibility.md`](feasibility.md)) additionally called
`POST /api/v1/validate` directly to confirm `valid=true` with zero violations.

---

## 4. Module responsibilities

### 4.1 Backend (`backend/app/`)

| Module | Responsibility |
|---|---|
| `main.py` | `create_app()`: ensures the data directories and DB exist, enables CORS from `CORS_ORIGINS` (no credentials), mounts the six routers under `/api` (generate, process, simulate, report, settings, tasks), serves `data/files` read-only at `/files`, exposes `GET /api/health` |
| `config.py` | `get_settings()` reads env vars on every call (no import-time caching). Defaults: `AIFAB_DATA_DIR=./data`, `SIM_SERVICE_URL=http://localhost:8090`, `SIM_TIMEOUT_S=20`, `CAD_TIMEOUT_S=30`, `CAD_MAX_SCRIPT_CHARS=20000`, `LLM_MODE=auto`, `LLM_TIMEOUT_S=60`, `LLM_MAX_RETRIES=3`, `LLM_TEMPERATURE=0.2`, `LLM_MAX_TOKENS=2500`, `CORS_ORIGINS=http://localhost:5173,http://localhost:8080`. `AIFAB_WEB_DIR` (default `<backend>/web`) is optional: when it contains `index.html`, `main.py` mounts it at `/` after all API routes and `/files`, so the desktop package serves UI + API from one origin. Data layout: `<data>/aifab.sqlite3`, `<data>/files`, `<data>/tmp` |
| `models.py` | Pydantic request models and validation limits: prompt 1..4000 chars (non-blank), `task_id` ≤ 64, `steps` 1..12, `workpieces` 1..100 (default 10), `seed` 0..2147483647 (default 42), `op` lower-cased, `base_url` must start with `http(s)://`, `mode` ∈ `auto|live|cache` |
| `storage.py` | SQLite persistence (stdlib `sqlite3`, WAL, 30 s busy timeout): `tasks`, `attempts`, `settings`; task status transitions `created → generated → processed → simulated`; stale downstream stages cleared on re-run; `list_tasks(limit)` (updated_at DESC, id DESC) and `delete_task(id)` (task + attempts in one transaction) for the history API |
| `routes/generate.py` | `POST /api/generate`: validate/reuse task, call `generate_cad`, persist the result. `POST /api/generate/stream`: same validation/task setup, then SSE (`task`, `stage`, `llm_delta`, `attempt`, `result` / `error`) produced by a daemon worker thread + queue with 10 s `: ping` heartbeats; the stage is persisted before `result` is emitted |
| `routes/process.py` | `POST /api/process`: call `generate_process(params)`, optionally attach to the task |
| `routes/simulate.py` | `POST /api/simulate`: call `simulate(...)`, persist the result |
| `routes/report.py` | `GET /api/report/{task_id}?format=json|html`: build report, map `ReportIncomplete → 409`, render HTML |
| `routes/settings.py` | `GET`/`PUT /api/settings/llm`: read effective config; upsert/delete DB overrides; never returns the key. `POST /api/settings/llm/test`: connectivity test through the compatibility ladder with optional unsaved overrides (nothing persisted) |
| `routes/tasks.py` | Task history: list summaries, get full task + report, delete task (`DELETE /api/tasks/{id}` also removes its diagnostics directory) |
| `llm/client.py` | OpenAI-compatible client: `normalize_base_url`/`completion_url` (host root, `/v1`, full `/chat/completions`), local/private LAN endpoints may skip the key, payload compatibility ladder (`max_tokens`→`max_completion_tokens`→no `temperature`→no token limit; only 400/422 param errors), tolerant non-stream + SSE parsing (content parts, legacy `text`, multi-line data, keepalives, usage-only chunks, JSON-error bodies, non-SSE fallbacks), reasoning-only diagnostics, redacted errors; `test_llm_connection` for the settings test endpoint |
| `llm/cad_generator.py` | build123d 0.15-hardened system prompt (material + mandatory `PARAMS.assumptions`, 3 runnable examples incl. a large 40-hole flange), code extraction, retry loop with error feedback, reasoning-only token-budget escalation (`max_tokens` → `min(8192, max(4096, budget×2))`), cached fallback selection, optional `on_event` SSE hook + optional `trace` diagnostics recorder; compact QA in `_build_response` |
| `cad/static_check.py` | Layer 1: AST whitelist over the generated script (`ScriptRejected` with a fixable message) |
| `cad/runner.py` | Orchestrates one attempt: static check → per-attempt out dir (+ `material.json`) → child process with minimal env/timeout → verify STL/STEP → publish `final/` (`part.stl/step`, `drawing.dxf/svg/pdf`, `drawing_qa.json`, `mbd.json`, stale files removed) → `CadRunResult` incl. drawing/QA/MBD URLs, compact QA input, worker stdout/stderr/exit code |
| `cad/worker.py` | Isolated child: re-check script, restricted builtins/imports, audit hook, execute script, resolve `part`, export STL/STEP (STEP timestamp pinned for deterministic hash), metrics incl. `mass_kg`, then trusted MBD pipeline (feature extraction → MBD → GB drawing + PDF → DFM → QA gate; writes `mbd.json`, `drawing_qa.json`; blocks/deletes drawing files when QA gate fails) |
| `cad/fallbacks.py` | Six cached build123d scripts (`square_flange`, `l_bracket`, `bushing`, `stepped_shaft`, `heat_sink`, `bearing_block`) with keyword matching; they run through the same sandbox + MBD/QA pipeline as LLM scripts (attempt tag `fb`) |
| `process/generator.py` | Rule-based `derive_features(params)` and `generate_process(params)` → `steps`, `summary`, `rules` |
| `process/templates.py` | Station templates per operation (cycle-time distribution, scrap rate, footprint, buffers, model id), `DEFAULT_NG_RATE = 0.08`, `STATION_SPACING_MM = 3200`, `TRAVEL_TIME_S = 5.0`, analytic distribution means |
| `sim/adapter.py` | `normalize_steps`, `estimate_horizon`, `build_scenario`, `SimClient`, KPI mapping, `simulate()` with fallback |
| `sim/kpi.py` | `normalize_event` (contract keys, `t` rounded to 4 decimals) and `compute_takt` |
| `sim/local_fallback.py` | Seeded deterministic trace + KPI generator with the same event shape |
| `report/builder.py` | `build_report` (verdict thresholds `NG_RATE_LIMIT = 0.15`, `THROUGHPUT_RATIO_LIMIT = 0.5`, findings, suggestions) and `render_report_html` (self-contained light-editorial HTML with print styles, all values HTML-escaped) |
| `materials.py` | 10 common machining materials (id, name, category, GB standard, density, heat treatment, hardness, surface treatment, aliases); `resolve_material(selected, prompt)` (selected > explicit grade in prompt > family word > default 45钢), `estimate_mass_kg` |
| `cad/brep_features.py` | OCC/nanocct B-rep recognition: planes (normal/area/centroid), merged cylinders (holes/bosses, axis, through/blind via point-in-solid probes), hole groups (single/grid/linear/polar, pitch/PCD/edge distances/ligament), cones/tori (chamfers/fillets), plate thickness, datum candidates A/B/C |
| `cad/mbd.py` | Semantic MBD model (`mbd_version`, `traceability` incl. `VP-<SHAPE>-<SHA4>`, revision, date, STEP SHA-256; `material`; `features`; `pmi` datums/dimensions/roughness/GD&T/notes/general notes/assumptions) + `validate_mbd` |
| `cad/dfm.py` | DFM review rules: hole edge distance (<1.5D warn, ligament ≤0.5 mm error), hole spacing (<2×max D warn, gap <0.5 mm error), deep holes (blind L/D>6, through L/D>8), slenderness >8, thin wall, tolerance capability <0.01 mm, material machinability + clamping/sequence info |
| `cad/qa.py` | 14-check QA gate over MBD + truthful drawing manifest + artifact facts + DFM; any fail → `publishable: false`, `blocked_reasons`; returns full report |
| `cad/drawing.py` | GB first-angle A4 composer (main view, true A—A section with hatching, left view, isometric, overall/thickness/hole-group/position dims, vector Ra ticks, vector GD&T frames, datums A/B/C, 6 technical requirements, Chinese title block, manifest); MBD-driven when `mbd` is passed; legacy PARAMS path kept for direct calls |
| `cad/pdf_export.py` | reportlab vector PDF renderer of the same sheet primitives (A4 landscape, STSong-Light CJK CID font + Helvetica ASCII) |
| `diagnostics.py` | `GenerationTrace` (JSONL flushed per event, redaction), `build_diagnostics` (schema `aifab.ai_log.v1`), `render_markdown`, `build_bundle`, `build_all_bundle`, diagnosis heuristics |
| `routes/diagnostics.py` | `GET /api/tasks/{id}/diagnostics[?download=1]`, `/diagnostics/report.md`, `/diagnostics/bundle.zip`, `GET /api/diagnostics/export.zip` |

### 4.2 Frontend (`frontend/`)

React 19 + TypeScript + Vite, plain Three.js (WebGL 2.0, no React Three
Fiber, no WebGPU). Behaviour is specified in `docs/api-contract.md` §7:

- `Sidebar` (left, **light frosted glass**, collapsible 276 ↔ 68 px): brand
  (navy monogram tile + wordmark), navy 「新任务」 pill, minimal `历史` list
  from `GET /api/tasks` (prompt title + status dot + time; click restores,
  hover trash → `DELETE`, active row tinted with an accent bar), 「工程文件」
  ghost buttons (「导入工程」/「导出工程」 `.aifab.json`), 「设置」 and a compact
  service / LLM status line.
- `Composer` (bottom): auto-growing prompt textarea, 「示例 ▾」 popover, workpieces
  input, seed chip, 4-step progress dots, step buttons 「生成模型」「生成工序」
  「运行仿真」「生成报告」 and the primary 「一键演示」 (generate → process →
  simulate → report in sequence), plus compact progress/done/error lines.
- `Viewport3D` + `three/` (centre): `STLLoader` + `OrbitControls`, camera fitted
  to the bounding box, grid, lights and X/Y/Z size labels; switches to the
  four-station line for playback. Dark navy "studio" stage inside a
  frosted-glass card with a header chip and the `零件预览 / 产线回放` toggle.
- `RightRail` (`.panel-right`, frosted glass): segmented tabs **对话 / KPI / 工序 / 记录**
  (对话 default, renders `ChatPanel`) — `KpiPanel`
  (stats row 节拍/NG 率/瓶颈, 4 mini cards, station table, run metadata, sim
  source badge driven by `meta.source`), `ProcessChain` (numbered station cards
  + rules) and `GenerationLog` (task id, badges, metrics, attempts, params,
  script, LLM engine row).
- `Timeline` + `three/playback.ts`: scrubable timeline covering `0 .. max(t)`
  of `trace` (scrubbing works both ways). Playback is derived purely from
  trace events: `job.arrive` → job appears at its first station; `job.start`
  → processing at `stationId`; `job.finish` with `scrapped == false` → moves
  to the next station (or finished area after the last step); `job.finish`
  with `scrapped == true` → NG, turns red and stays at that station;
  `machine.state` → station lamp colour (`processing` blue, `idle` green,
  `starved` green-ish/yellow, `setup`/`blocked` yellow, `down` red), with a
  brief red flash on a scrapped `job.finish` at S4.
- `SettingsModal` (three tabs): 通用 (default workpieces + seed, persisted in
  `localStorage` via `prefs.ts`), 模型 (`LlmSettingsPanel` bound to
  `GET`/`PUT /api/settings/llm`: mode, base URL, model, API key, masked hint,
  clear key) and 关于 (version, sim URL, shortcuts, repo).
- `ReportPanel` drawer: verdict badge (`可行` / `有条件可行`), findings,
  suggestions, NG events, printable HTML link and JSON download/copy.
- Topbar (also the window title bar): sidebar toggle, task title, glass status
  pills (backend health `服务在线` / `后端未连接`, sim source, LLM state),
  「生成报告」 and — only inside the desktop WebView2 host — `.win-controls`
  (最小化 / 最大化↔还原 / 关闭窗口). `desktop.ts` (`useDesktopWindow`)
  detects `window.chrome.webview`, posts string commands `win:minimize |
  win:toggleMax | win:close | win:drag`, listens for `win:state:max |
  win:state:normal`, and turns topbar empty-space mousedown / double-click
  into drag / toggleMax (interactive children are excluded). In a normal
  browser the controls are hidden and no handlers fire.
- Project files (`project.ts`): `{ schema: "aifab.project/1.0", exported_at,
  task_id, prompt, workpieces, seed, generate, process, simulate, report }`;
  export downloads `aifab_<task_id>.aifab.json`, import restores the full
  client state (no backend call).
- **AI chat + live progress** (`chat.ts`, `hooks.ts`, `ChatPanel.tsx`, right
  rail tab 对话 — default): welcome card with example chips, user bubbles, and
  AI messages that keep their stage timeline (`理解零件需求 → 大模型编写
  build123d 脚本 · 尝试 #N → 静态白名单检查 → 沙箱执行并导出 STL / STEP →
  缓存脚本兜底`) with spinner/check/error states, durations, retry groups,
  expandable errors, a streaming code panel (`codeMode: stream | skeleton |
  fallback`, typing cursor, rotating status tips, elapsed timer) and result
  cards for generate / process / simulate / report with quick actions. Live
  generation consumes `POST /api/generate/stream` via `api.generateStream`
  (fetch ReadableStream + SSE parser, deltas buffered and flushed ~14 Hz); if
  SSE is unavailable it falls back to the synchronous endpoint with a timed
  stage animation. History restore / project import rebuild a static
  transcript.
- **Viewport AI overlay** (`Viewport3D` `genAnim` prop): while generating, the
  dark stage shows `.vp-ai-overlay` — a frosted dark-glass layer with a
  `GENERATING PART` eyebrow, an isometric CAD wireframe (SVG, gradient strokes
  drawn on in a continuous loop with a slow float/tilt), an ultra-thin conic
  sweep arc, floating streamed code lines and a slim glass HUD (stage label,
  5-segment progress bar, `步骤 n/5 · x.x s`, `AI 正在建模 · 流式输出 · n B`).
  Empty/loading overlays are hidden while it is active; `prefers-reduced-motion`
  shows a static wireframe. `Viewport3D` is memoized so streaming code updates
  never re-render the Three.js viewport.
- **Glass design system** (`styles.css`): fixed pastel mesh background
  (`#eef1f7` + cornflower / violet / teal / peach blobs); frosted surfaces
  `rgba(255,255,255,.58)` + `backdrop-filter: blur(22px) saturate(150%)`,
  white borders and layered inset shadows; dark navy glass for the viewport
  stage, code blocks, primary buttons and user bubbles. Raised text contrast
  tokens (`--muted #4f5d74`, `--faint #5b6880`). All interactive states keep
  readable contrast; no external images or fonts.
- **Engineering drawings UI** (`DrawingPreview.tsx`): generate result cards and the
  记录 tab show `查看工程图` (glass modal rendering `drawing.svg` on a white sheet via
  portal, footer `新窗口打开 SVG / 下载 DXF / 下载 SVG / 关闭`) plus DXF/SVG download
  links when the payload carries `drawing_dxf_url` / `drawing_svg_url`
  (`drawing_error` shows a muted note instead).
- **Process families & equipment** (`ProcessChain.tsx`, `ChatPanel.tsx`): `family`
  / `family_label` pill and per-step `equipment.name` chips (`CNC Lathe`,
  `CNC Machining Center`, `Radial Drilling Machine`, …); `opMeta()` covers
  `mill / drill / turn / bore / deburr / inspect / saw`.
- **Realistic line scene** (`three/scene.ts`): per-op detailed machines (VMC
  enclosure, CNC lathe, radial drill, boring unit, deburring bench, vision
  gantry, band saw, generic cabinet), bevelled conveyor with legs / rollers /
  animated chevrons, yellow safety fence and floor stripes, raw-material pallet
  (`原料区`) and finished pallet (`成品区`), per-station NG trays + red NG bin,
  control cabinet, three-tier stack lights with scrap flash (and an NG monitor
  on the inspect station). Workpieces reuse the loaded STL geometry (shared
  BufferGeometry, normalised to ≈0.82 units) or a bevelled blank; static parts
  are merged per material and the line camera fits the silhouette points.
- **Examples**: six prompts in `EXAMPLE_PROMPTS` (flange, L-bracket, bushing,
  stepped shaft with keyway, aluminium heat sink, bearing block).
- **Backend additions (this round)**: `cad/drawing.py` (`export_engineering_drawing`
  → A4 landscape DXF via ezdxf + vector SVG; `part.drawing_view` visible/hidden
  edges with `project_to_viewport` + orthographic wireframe fallbacks; views
  FRONT/TOP/RIGHT/ISO, dimensions, title block; worker writes it in try/except
  so a drawing failure never fails the CAD run); `cad/worker.py` result carries
  `drawing` / `drawing_error`, runner publishes `final/drawing.{dxf,svg}` and the
  generate payload gets `drawing_dxf_url / drawing_svg_url / drawing_error`;
  `process/templates.py` adds `turn` (`eq.cnc.lathe@1.5.0`) and `bore`
  (`eq.cnc.bore@1.0.0`) plus `equipment_name` labels (existing mill/drill/deburr/
  inspect numbers untouched); `process/generator.py` classifies `rotational`
  (`turn → bore|drill → deburr → inspect`) vs `prismatic` (`mill → drill? →
  deburr → inspect`); `sim/adapter.py` widens station spacing to
  `(wA + wB)/2 + max(clearance)` so 2600 mm machines pass `LAYOUT_CLEARANCE`;
  fallbacks add `stepped_shaft`, `heat_sink`, `bearing_block`; the LLM system
  prompt was rebuilt for build123d 0.15 (no `centered=`, `align=`, Locations,
  revolve/fillet/chamfer guidance) with robust `extract_code` and pitfall-aware
  retry feedback.

The Vite dev server proxies `/api` and `/files` to `http://localhost:8000`;
in Docker, nginx does the same against `http://backend:8000`.

### 4.3 Simulation service (`virtual-path-sim`, external, pinned)

- Java 17 + Spring Boot 3.3.13, MIT, built from
  `https://github.com/Virtual-Path/virtual-path-sim` at
  `1c2e14f03195c6396179e81326d4c51d18e6a774` by `deploy/sim.Dockerfile`.
- Endpoints used: `PUT/POST /api/v1/scenarios`, `POST /api/v1/sim-runs`,
  `GET /api/v1/sim-runs/{runId}/events`. Health: `GET /api/v1/health` →
  `{"status":"UP",...}`.
- Not used in Stage A: PLC scenario simulator, comparisons, snapshots,
  async runs.

### 4.4 Deployment files

| File | Purpose |
|---|---|
| `deploy/sim.Dockerfile` | Multi-stage build: `maven:3.9-eclipse-temurin-17` + git, clone, detached checkout of `SIM_COMMIT` (build fails if `HEAD` differs), `mvn -B -q -DskipTests package`; runtime `eclipse-temurin:17-jre`, `ENTRYPOINT ["java","-jar","/app/sim.jar"]` |
| `docker-compose.yml` | `sim`, `backend`, `frontend`; named volumes `sim-data`, `aifab-data`; sim healthcheck gates backend start |
| `backend/Dockerfile` | `python:3.12-slim` + OpenCascade runtime libs, pip install, non-root `aifab` (uid 10001), `AIFAB_DATA_DIR=/data`, uvicorn on 8000 |
| `frontend/Dockerfile` | `node:22-alpine` build (`npm ci`, `npm run build`) → `nginx:1.27-alpine` with `nginx.conf` and `dist/` |
| `frontend/nginx.conf` | `client_max_body_size 2m`; `/api/` and `/files/` proxied to `http://backend:8000` (`proxy_read_timeout 300s` on `/api/`); SPA `try_files $uri $uri/ /index.html` |

---

## 5. LLM retry state machine

`generate_cad()` in `app/llm/cad_generator.py`. `LLM_MAX_RETRIES` defaults to
3 (clamped to 0..5), so the loop runs at most `1 + LLM_MAX_RETRIES = 4` LLM
attempts, numbered 1..4.

```
            ┌─────────────────────────────────────────────┐
            │ load_llm_config(): DB override > env > def. │
            └──────────────────────┬──────────────────────┘
                                   ▼
                  use_llm = (mode != "cache") and configured()
                    │ no                                    │ yes
                    ▼                                       ▼
          ┌───────────────────┐                 ┌──────────────────────────┐
          │ CACHED FALLBACK   │                 │ attempt_no = 1           │
          │ (llm_attempts = 0)│                 │ chat_completion(...)     │
          └─────────┬─────────┘                 └────────────┬─────────────┘
                    │                                        ▼
                    │                       ┌──────────────────────────────────┐
                    │                       │ LLMError? ──yes──▶ record attempt │
                    │                       │  (ok=false, script=null)          │
                    │                       │  next attempt, same conversation  │
                    │                       └────────────────┬─────────────────┘
                    │                                        │ no
                    │                                        ▼
                    │                       extract_code(content) → script
                    │                                        ▼
                    │                       run_cad_script(script, tag="a<n>")
                    │                       (static check → sandbox → STL/STEP)
                    │                         │ ok                    │ fail
                    │                         ▼                       ▼
                    │               ┌──────────────────┐   record attempt (ok=false,
                    │               │ RETURN source=   │   script, error)
                    │               │ "llm",           │   attempts left?
                    │               │ retries=n-1      │     ├─ yes: append assistant
                    │               │ model=<model>    │     │   reply + fix message
                    │               └──────────────────┘     │   (error + previous script)
                    │                                        └─ no ──┐
                    ▼◀───────────────────────────────────────────────┘
          ┌──────────────────────────────────────────────────────────────┐
          │ CACHED FALLBACK: match_fallback(prompt) → run_cad_script(...,│
          │ tag="fb") → append attempt{source:"fallback"}                │
          │ RETURN source="fallback", retries=<llm attempts made>,      │
          │        model=<last model called or null>                    │
          │ (a failing fallback script → HTTP 500; does not happen in CI)│
          └──────────────────────────────────────────────────────────────┘
```

Feedback construction on a failed attempt:

- LLM returned a reply **and** a script could be extracted: append the
  assistant reply (truncated to 8000 chars) and a user message containing the
  failure text (last 2500 chars) and the previous script (first 6000 chars),
  asking for the complete corrected script in one `python` block.
- LLM returned a reply without a usable code block: append the reply and ask
  for only the code block.
- Transport/HTTP failure (`LLMError`): no conversation change; the next
  iteration simply calls the model again.

Response fields (see contract §2):

- `source`: `"llm"` if an LLM script ran successfully, `"fallback"` if a
  cached script was used.
- `retries`: per the contract, the number of corrective retries after the
  initial attempt — `0` when the first script ran, `3` when one initial + three
  retries all failed and the cached fallback was used.
- `attempts[]`: one entry per try, oldest first:
  `{attempt_no, source, ok, error, duration_ms}`; a final fallback run is
  appended with `source: "fallback"` (attempt numbers continue sequentially).
- `model`: the model name reported by the endpoint, or `null` when no LLM call
  was made.

---

## 6. CAD execution sandbox

The LLM's output is treated as hostile input. Four in-process layers plus the
container boundary apply; a script must pass all of them before STL/STEP files
are published.

| Layer | Where | What it does |
|---|---|---|
| **1. Static AST whitelist** | `cad/static_check.py` (runs in the API process *and* is re-run in the worker) | Script ≤ `CAD_MAX_SCRIPT_CHARS` (default 20 000). Imports limited to `build123d` and `math` (relative imports rejected). Attribute access starting with `__` rejected. Forbidden names (`eval`, `exec`, `compile`, `__import__`, `open`, `input`, `breakpoint`, `exit`, `quit`, `help`, `globals`, `locals`, `vars`, `getattr`, `setattr`, `delattr`, `memoryview`, `type`, `super`, `os`, `sys`, `subprocess`, `socket`, `pathlib`, `shutil`, `importlib`, `ctypes`, `builtins`, `pickle`, `marshal`, `io`, `inspect`, `threading`, `multiprocessing`, `signal`, `resource`, `tempfile`, `webbrowser`, `http`, `urllib`, `requests`, `httpx`, …) and forbidden attributes (`system`, `popen`, `spawn`, `fork`, `remove`, `unlink`, `rename`, `environ`, `chmod`, `kill`, …) rejected |
| **2. Isolated child process** | `cad/runner.py` | `sys.executable -I cad/worker.py <script> <out_dir> <result.json>`, cwd = per-attempt output directory, timeout `CAD_TIMEOUT_S` (default 30 s, minimum 1 s; the desktop launcher passes 45 s; covers a cold OpenCascade import, complex generated parts and drawing export). Environment is rebuilt from scratch: `PATH`, `PYTHONIOENCODING`, `PYTHONDONTWRITEBYTECODE`, `TEMP`/`TMP` pointing at the output dir, `HOME`/`USERPROFILE`/`APPDATA`/`LOCALAPPDATA` pointing at `<out_dir>/home` (build123d's import chain needs a resolvable home; the real user profile stays out of reach), plus Windows OS basics (`SYSTEMROOT`, `WINDIR`, `COMSPEC`, `HOMEDRIVE`, `HOMEPATH`) — **no API keys or application secrets**. The script source is written to `data/tmp/` and deleted in a `finally` block |
| **3. Runtime audit hook** | `cad/worker.py` (`sys.addaudithook`) | Blocks `subprocess.*`, `os.system`, `os.exec*`, `os.spawn*`, `os.fork`, `os.posix_spawn`, `os.kill`, `os.startfile`, `socket.*`, `urllib.*`, `http.client.*`, `ftplib`, `smtplib`, `poplib`, `imaplib`, `webbrowser`, `pty`, `telnetlib`; blocks file opens for writing and `os.remove/unlink/rename/rmdir/mkdir/chmod/truncate` outside the attempt output directory (and temp dir) |
| **4. Restricted builtins + import whitelist** | `cad/worker.py` | The script's `__builtins__` contains only an allow-list of safe builtins plus a handful of exception types; `__import__` is replaced by a wrapper that only permits `build123d` and `math`. `build123d` is imported *before* restrictions are installed; the script itself may only use `from build123d import *` and `import math` |
| **5. Container (Docker path)** | `backend/Dockerfile` | Backend runs as unprivileged user `aifab` (uid 10001); only `/data` is writable; no Docker socket, no privileged mode |

Script obligations enforced by the worker: it must define `part` (a
`build123d` `Shape`, or an object with `bounding_box` and `volume`) or a
callable `build_part()` returning one, and may define a literal `PARAMS` dict.
The worker itself exports `part.stl` and `part.step` and computes metrics:
`triangles`, `bbox_mm` `[X, Y, Z]`, `volume_mm3`, `stl_bytes`, `step_bytes`.
Errors are returned as a cleaned traceback (last 16 lines, ≤ 4000 chars, paths
replaced by `<out>` / `<script>`) and become the feedback text for the next
retry.

Per-attempt directories: `data/files/<task_id>/<tag>/` with `tag` = `a1`,
`a2`, … for LLM attempts and `fb` for the fallback; on success the files are
copied to `data/files/<task_id>/final/part.{stl,step}`, which is what
`stl_url` / `step_url` point to. Failed attempt directories are deleted.

**Honest limitation.** These layers are defense-in-depth appropriate for a
hackathon demo with a user-supplied prompt and a user-supplied LLM. They are
not a hostile multi-tenant sandbox: CPython audit hooks and AST filters are
not a formal security boundary, and the container has normal network access.
For any public deployment, run untrusted script execution in a dedicated
microVM / gVisor / Firecracker worker with seccomp, no egress, read-only root
filesystem and strict resource limits.

---

## 7. CAD parameters → process rules

`app/process/generator.py` is deterministic and never calls an LLM.

### 7.1 Feature extraction (`derive_features`)

| Feature | Recognised `params` keys | Hole group produced |
|---|---|---|
| Centre bore | first positive value among `center_bore_d_mm`, `centre_bore_d_mm`, `center_bore_mm`, `center_hole_d_mm`, `centre_hole_d_mm`, `bore_d_mm`, `inner_d_mm`, `inner_diameter_mm` | `1 × Ø<d> mm centre bore` |
| Corner holes | `corner_hole_count` (> 0), optional `corner_hole_d_mm`, label from `corner_hole` | `<n> × Ø<d> mm <label> corner holes` |
| Generic hole group | `hole_count` (> 0), optional `hole_d_mm` | `<n> × Ø<d> mm mounting holes` |
| Explicit hole list | `holes` (non-empty list) | `len(holes) × holes` |
| Single hole | `hole_d_mm` when no other group matched | `1 × Ø<d> mm hole` |

Unknown keys are ignored; booleans and non-positive numbers are not treated as
dimensions.

### 7.2 Operation mapping

| Order | Condition | `op` | Station | Template name | Rule string recorded |
|---|---|---|---|---|---|
| 1 | always | `mill` | `S1` | Face milling | `blank geometry -> mill (S1)` |
| 2 | `total_holes > 0` | `drill` | next (`S2` in the 4-step chain) | Drilling | `hole features (<N>) -> drill (S2)` |
| 2′ | `total_holes == 0` | — (skipped) | — | — | `no hole features -> drill skipped` |
| 3 | always | `deburr` | next (`S3`, or `S2` when drill is skipped) | Deburring | `machined edges -> deburr (S3)` |
| 4 | always | `inspect` | next (`S4`, or `S3` when drill is skipped) | Vision inspection | `final quality gate -> inspect (S4, NG scrap rate 8%)` |

- Station ids are assigned sequentially (`S1`, `S2`, …) in the order steps are
  added; the `inspect` step is always last and is the only station that
  produces NG parts.
- `summary` = step names joined with ` -> ` plus `(<n> stations)`.
- The demo prompt's params give: `shape=square_flange`, `size_mm=120`,
  `thickness_mm=12`, `center_bore_d_mm=30`, `corner_hole_count=4`,
  `corner_hole=M8`, `corner_hole_d_mm=8.4`, `corner_hole_inset_mm=15`,
  `outer_corner_radius_mm=6` → 1 centre bore + 4 corner holes = **5 holes** →
  `mill S1 → drill S2 → deburr S3 → inspect S4`.
- An LLM description pass is *not* part of the plan; the response's `steps`
  come entirely from `generate_process`.

---

## 8. Process steps → Scenario v1 mapping

`build_scenario()` in `app/sim/adapter.py` turns the normalised steps into a
`virtual-path-sim` Scenario v1 document. Inputs are sanitised first:
`normalize_steps` lower-cases `op` and replaces invalid or duplicate station
ids with `S<index>`.

| Scenario v1 field | Value produced by the adapter |
|---|---|
| `schemaVersion` | `"1.0"` |
| `scenarioId` | `scn_aifab_<10 hex>` = first 10 hex chars of `sha1("<station>:<op>|...|<salt>")` over the normalised step chain (`SCENARIO_ID_SALT = 1`). Derived from the chain, **not** the task id: the sim keys its deterministic RNG streams by `scenarioId`, so the 4-station flange chain reproduces the same 8 good / 2 NG-at-S4 outcome with seed 42 and `scrapRate 0.08` on every run (`scn_aifab_645e0401ac`) |
| `name` / `description` | `AI-Fab cell for <task_id>` / `Generated by virtual-path-ai-fab: mill(S1) -> drill(S2) -> …` |
| `units` | `{length: "mm", time: "s", upAxis: "Y"}` |
| `zones` | one zone `zone_1` ("AI-Fab Cell") with one line `line_1` ("Line 1") |
| `zones[0].lines[0].stations[]` | one station per step: `id` = `station`, `name` = `"<station> <step name>"`, `modelId` and `process` from the op template (table below), `transform.pos` = `[i × 3200, 0, 0]` mm, `footprint` = `[2400, 1800]` mm with `clearance` 800 mm, `buffer.in/out.capacity` = 4 |
| `products[]` | one product `p_part` ("AI-Fab workpiece"), `route` = station ids in step order, `bom: ["mat_blank"]` |
| `orders[]` | one work order `wo_1` (`productId: "p_part"`, `qty` = `workpieces`, `releaseAt: 0`) |
| `shifts[]` | one shift `shift_1` from `0` to `horizon` |
| `connections[]` | chain `S1→S2→S3→S4` (over the actual station ids), `type: "conveyor"`, `travelTime: 5.0` s |
| `simulation.horizon` | `estimate_horizon()`: `min(86400, ceil(max(3600, workpieces × (Σ mean cycle time + 5 s × (n − 1)) × 3) / 600) × 600)` seconds — 4800 s for the default 4-step, 10-piece demo |
| `simulation.warmup` | **0** — a 10-piece order inside a warm-up window would be discarded from the KPIs |
| `simulation.seeds` | `[seed]` (request `seed`, default 42) |
| `simulation.detail` | `"standard"` |
| `metadata` | `author: "virtual-path-ai-fab"` |

Station templates (`app/process/templates.py`):

| `op` | Template name | `modelId` | `cycleTime` | `scrapRate` |
|---|---|---|---|---|
| `mill` | Face milling | `eq.cnc.mill@1.0.0` | triangular, min 55 s / mode 65 s / max 80 s | 0.0 |
| `drill` | Drilling | `eq.drill.radial@1.0.0` | triangular, min 35 s / mode 42 s / max 55 s | 0.0 |
| `deburr` | Deburring | `eq.deburr.bench@1.0.0` | constant 12 s | 0.0 |
| `inspect` | Vision inspection | `eq.vision.inspect@1.0.0` | constant 8 s | **0.08** (`DEFAULT_NG_RATE`; overridable 0..0.5) |
| any other | General machining | `eq.generic.station@1.0.0` | constant 15 s | 0.0 |

Notes:

- The NG demo is driven **only** by the `inspect` station's `scrapRate`
  (default 0.08). Every other station template has `scrapRate` 0.0, so the
  only red parts in playback are S4 inspection rejects; with `seed=42` and 10
  pieces the feasibility probe observed both scraps at S4.
- `/api/simulate` does not expose an NG-rate parameter; the template default
  applies.
- **Sim payload gotchas handled by the adapter:** the sim run record's
  `aggregate` object has no bottleneck ranking and no event count, so
  `bottleneck` is read from `kpis[0].bottlenecks[0].stationId` (falling back
  to the highest-utilisation station) and `event_count` is the number of
  normalised events; `throughputUnits`, `scrapUnits`, lead times,
  `maximumUtilization` and `stations` are taken from `aggregate` with
  `kpis[0]` as fallback.

---

## 9. KPI definitions and trace shape

From `docs/api-contract.md` §4 (binding) and the implementation in
`app/sim/adapter.py` / `app/sim/kpi.py`:

| Field | Definition | Implementation detail |
|---|---|---|
| `cycle_time` | Takt time in seconds: `(last good completion − first good completion) / (throughput_units − 1)` computed from `job.finish` events at the last station; falls back to `lead_time_s / station_count` when fewer than 2 good units finish | `compute_takt`: requires `throughput_units ≥ 2` and at least two non-scrapped `job.finish` events at the last station; rounded to 2 decimals |
| `ng_rate` | `scrap_units / (throughput_units + scrap_units)`; `0` when nothing was processed | rounded to 4 decimals |
| `bottleneck` | Primary bottleneck station id | `kpis[0].bottlenecks[0].stationId`; fallback: station with the highest utilisation; last resort: first step's station |
| `throughput_units` | Good units that finished the last station | `aggregate.throughputUnits` (fallback `kpis[0]`) |
| `scrap_units` | Units scrapped (NG) | `aggregate.scrapUnits` (fallback `kpis[0]`) |
| `lead_time_s` | Mean order-to-completion lead time of good units | `aggregate.leadTimeAvgSec`, rounded to 2 decimals |
| `lead_time_p95_s` | P95 order-to-completion lead time of good units | `aggregate.leadTimeP95Sec`, rounded to 2 decimals |
| `on_time_rate` | Share of orders completed on time (part of the response object) | `aggregate.onTimeRate`, rounded to 4 decimals |
| `max_utilization` | Highest station utilisation | `aggregate.maximumUtilization`, rounded to 4 decimals |
| `stations[]` | Per-station metrics | `{station_id, utilization (4 dp), completed_units, scrap_units, oee (4 dp), processing_s (2 dp)}` from `aggregate.stations` (fallback `kpis[0].stations`) |

`trace[]`: normalised to `{t, type, entityId, entityType, state, orderId,
productId, stationId, data}` (only keys present in the source event are kept),
`t` rounded to 4 decimals, sorted ascending by `t` with a stable sort so
equal-timestamp events keep the sim's log order. Event types requested and
emitted: `job.arrive`, `job.start`, `job.finish` (`data.scrapped` marks NG,
`data.cycleTime` is the station cycle), `machine.state` (`state` ∈ `idle`,
`setup`, `processing`, `blocked`, `starved`, `down`), `order.done`,
`shift.change`.

`meta`:

| Field | Meaning |
|---|---|
| `source` | `"sim"` when `virtual-path-sim` answered and produced a COMPLETED run; `"local-fallback"` otherwise |
| `scenario_id` | `scn_aifab_<10 hex>` chain hash (see the Scenario v1 mapping table) |
| `run_id` | sim run id (`run_<16 hex>`), or `null` for `local-fallback` |
| `event_count` | number of events in `trace` |
| `seeds` | `[seed]` |
| `horizon_s` | Scenario horizon used |
| `workpieces` | Planned order quantity from the request (the order's `qty`), stored so the report verdict does not have to infer it from `throughput + scrap` |
| `fallback_reason` | `null` for `sim`; `"<ExceptionType>: <message>"` (≤ 300 chars) for `local-fallback` |

Report thresholds (`app/report/builder.py`): `FEASIBLE` / `可行` when a
simulation exists and `ng_rate ≤ 0.15` and `throughput_units ≥ 0.5 ×
meta.workpieces` (falling back to `throughput_units + scrap_units` if
`meta.workpieces` is absent); otherwise `CONDITIONAL` / `有条件可行`. The
probe configuration (`workpieces=10`, `seed=42`, S4 `scrapRate=0.08`) yields 8
good + 2 scrapped → NG rate 0.20 → `CONDITIONAL`, with findings and
suggestions that name the NG rate and the bottleneck. Findings also state
whether the simulation came from
`virtual-path-sim` ("authoritative discrete-event simulation") or from the
local fallback ("KPIs are illustrative, not authoritative DES results").

---

## 10. Fallback design

| Failure | Detection | Fallback | Visible signal |
|---|---|---|---|
| No LLM configured; `LLM_MODE=cache`; or no key for a non-local endpoint | `load_llm_config().configured()` | Cached build123d script chosen by prompt keywords (`square_flange`, `l_bracket`, `bushing`; default flange) | `source: "fallback"`, `model: null`, attempt entry with `source: "fallback"` |
| LLM HTTP/timeout/transport error, or generated script rejected by static check, sandbox, or CAD kernel | `LLMError` or `CadRunResult.ok == false` | Retry with feedback; after all attempts, the cached script | `attempts[]` shows each failure and its `error`; final `source: "fallback"`, `retries` |
| `virtual-path-sim` unreachable, times out (`SIM_TIMEOUT_S`, default 20 s), returns HTTP ≥ 400 / non-`COMPLETED`, invalid JSON, or an unexpected payload shape | `SimUnavailable`, `httpx.HTTPError`, `ValueError`, `KeyError`, `TypeError` in `adapter.simulate()` | `sim.local_fallback.simulate_local()` | `meta.source: "local-fallback"`, `meta.fallback_reason`, `meta.run_id: null`; report adds a finding and a suggestion to start the sim |
| Sim record missing fields | `_map_kpi` fallbacks | `aggregate` ↔ `kpis[0]` cross-fallback; bottleneck from `bottlenecks[0]` or max utilisation | — |

Local fallback generator (`sim/local_fallback.py`):

- RNG seeded with `seed × 7919 + 17`; constant distributions use their exact
  value, all others use `mean × U(0.9, 1.1)` (min 0.5 s, rounded to 3
  decimals).
- Jobs are processed in FIFO order; a unit can be scrapped only at the last
  `inspect` step, with probability equal to that step's `scrapRate` (0.08);
  scrapped jobs never reach later stations.
- Emits the same six event types: `shift.change` at `t=0`, `machine.state`
  `starved` per station at `t=0`, `job.arrive` for every unit at `t=0`,
  `job.start` + `machine.state: processing`, `job.finish` + `machine.state`
  (`starved`, or `idle` for the last unit), and `order.done` at the last
  disposal time.
- KPIs: utilisation = processing time / horizon (capped at 1.0), OEE =
  utilisation, bottleneck = highest utilisation, `on_time_rate = 1.0`; takt
  time uses the same `compute_takt` helper.
- Output shape is identical to the sim path, so the frontend needs no special
  case beyond the source badge.

The report generator adds explicit text when the local fallback was used, so
a fallback result can never be mistaken for an authoritative sim run.

---

## 11. Persistence and data layout

SQLite database: `<AIFAB_DATA_DIR>/aifab.sqlite3` (default `backend/data/`),
stdlib `sqlite3`, `journal_mode=WAL`, busy timeout 30 s, one short-lived
connection per operation.

```sql
CREATE TABLE tasks (
    id            TEXT PRIMARY KEY,          -- tsk_<10 hex>
    prompt        TEXT NOT NULL DEFAULT '',
    status        TEXT NOT NULL DEFAULT 'created',  -- created|generated|processed|simulated
    generate_json TEXT,                      -- full /api/generate payload
    process_json  TEXT,                      -- full /api/process payload
    simulate_json TEXT,                      -- full /api/simulate payload
    created_at    TEXT NOT NULL,             -- ISO-8601 UTC
    updated_at    TEXT NOT NULL
);

CREATE TABLE attempts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id     TEXT NOT NULL,
    kind        TEXT NOT NULL,               -- 'cad'
    attempt_no  INTEGER NOT NULL,            -- 1..n, sequential across LLM and fallback
    source      TEXT,                        -- 'llm' | 'fallback'
    script      TEXT,                        -- the exact script that was run (null on LLM transport failure)
    error       TEXT,                        -- cleaned traceback / rejection message
    ok          INTEGER NOT NULL DEFAULT 0,
    duration_ms INTEGER,
    created_at  TEXT NOT NULL
);
CREATE INDEX idx_attempts_task ON attempts(task_id, id);

CREATE TABLE settings (
    key        TEXT PRIMARY KEY,             -- llm_mode | llm_base_url | llm_model | llm_api_key
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
```

- `attempts` is the audit trail: every script tried (generated or fallback) is
  stored with its error and duration. Rows are append-only; regenerating an
  existing task adds new attempts without deleting older ones.
- `settings` holds only runtime overrides; `GET /api/settings/llm` reports
  `source` as `db` when any override row exists, `env` when env vars are set,
  else `default`. The API key is returned only as `has_api_key` and
  `api_key_hint` (`****` + last 4 characters).

Data directory:

```
<AIFAB_DATA_DIR>/                 (local: backend/data ; compose: /data volume aifab-data)
├── aifab.sqlite3                 SQLite database (WAL files alongside)
├── files/                        mounted read-only at /files
│   └── <task_id>/
│       ├── a1/ a2/ … fb/         per-attempt sandbox output (result.json, part.stl, part.step, sandbox home/)
│       └── final/
│           ├── part.stl          stl_url = /files/<task_id>/final/part.stl
│           └── part.step         step_url = /files/<task_id>/final/part.step
└── tmp/                          scratch directory for generated scripts (deleted after each run, never served)
```

---

## 12. Deployment topology

### 12.1 Docker Compose (authored; **not executed** in the authoring environment)

| Service | Build | Ports | Volumes | Environment | Depends on |
|---|---|---|---|---|---|
| `sim` | context `.`, dockerfile `deploy/sim.Dockerfile`, args `SIM_REPO`, `SIM_COMMIT=1c2e14f0…`, `SIM_VERSION=0.1.0-SNAPSHOT` | `8090` internal (not published) | `sim-data:/data` | `SIM_PORT=8090`, `SIM_SCENARIO_DIR=/data/scenarios`, `SIM_RUN_DIR=/data/runs`, `SIM_SNAPSHOT_DIR=/data/snapshots` | — |
| `backend` | `./backend` | `8000:8000` | `aifab-data:/data` | `AIFAB_DATA_DIR=/data`, `SIM_SERVICE_URL=http://sim:8090`, `CORS_ORIGINS=http://localhost:8080`, `LLM_MODE`, `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`, `LLM_TIMEOUT_S`, `LLM_MAX_RETRIES`, `CAD_TIMEOUT_S`, `SIM_TIMEOUT_S` (interpolated from `.env` with defaults) | `sim` (condition `service_healthy`) |
| `frontend` | `./frontend` | `8080:80` | — | — | `backend` |

- Named volumes: `sim-data` (sim scenarios/runs/events), `aifab-data`
  (SQLite DB, generated STL/STEP files).
- `sim` healthcheck: `bash -c 'exec 3<>/dev/tcp/127.0.0.1/8090 && printf "GET /api/v1/health HTTP/1.0\r\nHost: localhost\r\n\r\n" >&3 && grep -q UP <&3'`
  — interval 5 s, timeout 3 s, retries 20, start period 20 s. It needs no
  `curl`/`wget` in the JRE image because bash's `/dev/tcp` is enough.
- No `env_file:` is used (the `.env` file may be absent). Compose interpolates
  the listed `LLM_*`, `CAD_TIMEOUT_S` and `SIM_TIMEOUT_S` variables from `.env`
  in the repository root. The remaining tuning variables
  (`LLM_TEMPERATURE`, `LLM_MAX_TOKENS`, `CAD_MAX_SCRIPT_CHARS`,
  `CORS_ORIGINS`) use their code defaults inside Compose; they can be added to
  the `environment:` block if needed.
- `frontend/nginx.conf` is installed as `/etc/nginx/conf.d/default.conf`; it
  resolves `backend` via Docker's embedded DNS at nginx start (the `backend`
  container is created first because of `depends_on`).
- `deploy/sim.Dockerfile` needs network access at build time (git clone,
  Maven Central, base images), as do the backend (PyPI) and frontend (npm)
  builds. Pre-build the images before an offline demo.
- `frontend/Dockerfile` uses `npm ci`, which requires
  `frontend/package-lock.json` to be committed.

**Verification status:** these files were authored on a machine without a
running Docker daemon and have not been built or run. See
[`feasibility.md`](feasibility.md) for the exact list of unverified items.

### 12.2 Local development (verified path)

```
Vite dev server :5173 ──/api, /files──▶ Uvicorn :8000 ──HTTP──▶ virtual-path-sim :8090
        (browser)                         │  SQLite + files in backend/data/
                                          └──(sim unreachable)──▶ local fallback
```

- Backend: `py -3.12 -m venv .venv`, install `requirements.txt`, run
  `uvicorn app.main:app --port 8000` from `backend/`.
- Frontend: `npm install`, `npm run dev` from `frontend/` (Vite proxies `/api`
  and `/files` to `http://localhost:8000`).
- Sim: `java -jar ../virtual-path-sim/target/virtual-path-sim-0.1.0-SNAPSHOT.jar`
  (port 8090) from a sibling checkout at the pinned commit, or
  `docker compose up -d --build sim` once Docker is available.

---

## 13. Security notes

- **Secrets.** The LLM API key lives only in the environment (`.env`,
  git-ignored) or in the local SQLite `settings` table. It is never returned by
  the API, never logged, never written into the `attempts` table, and never
  passed to the CAD child process (its environment is rebuilt from scratch).
  `PUT /api/settings/llm` with `"api_key": ""` deletes the stored key. The
  compose file forwards only `LLM_*` values from `.env`; it does not mount
  `.env` into containers.
- **LLM data flow.** Prompts and the generated-script conversation (including
  tracebacks and the previous script on retries) are sent to whatever
  endpoint the user configures. No prompt content is sent anywhere else.
- **Untrusted generated code.** See §6 for the layers and their honest limits.
  The backend container runs as non-root `aifab`; the child process inherits
  that user. Generated files are published only after both STL and STEP exist
  and are non-empty.
- **File serving.** `/files` is a static mount of `<data>/files`; anything
  under it is downloadable by URL (final artefacts and the per-attempt
  directories). Task ids are random 10-hex suffixes and there is no
  authentication, so the service is meant for a local or private demo network.
- **CORS.** Restricted to `CORS_ORIGINS` (default
  `http://localhost:5173,http://localhost:8080`), credentials disabled.
- **HTML report.** Every value interpolated into the HTML report is escaped
  with `html.escape`; the page loads no external resources.
- **No authentication anywhere.** The API, the settings endpoint and the
  sandbox are unauthenticated in Stage A. Do not expose them to the public
  internet. The sim service is not published by Compose and has no auth of its
  own; keep it on the internal network.
- **Containers.** Backend non-root; sim and nginx use their image defaults;
  no privileged mode, no Docker socket, no host mounts. Default Docker bridge
  networking leaves outbound internet access open, which is what allows the
  backend to reach an external LLM endpoint — the CAD worker relies on the
  Python-level restrictions plus this network model.
- **Prompt length and script limits.** Prompt ≤ 4000 chars, generated script
  ≤ 20 000 chars, execution ≤ 30 s, `steps` ≤ 12, `workpieces` ≤ 100, seed
  range validated by Pydantic.

---

## 14. Stage B–D roadmap

Stage A is the submission scope described above. The following stages are
**not implemented**; they are listed to show the intended growth path and the
boundaries of the current design.

**Stage B — pilot hardening**

- Build and run the Compose stack in CI on a host with Docker; add image
  scanning and pinned base-image digests.
- Authentication/authorization for `PUT /api/settings/llm` and the API;
  per-client rate limits; retention/cleanup of tasks, attempts and generated
  files.
- Use more of the pinned sim API: snapshots and `POST /api/v1/comparisons` to
  compare two seeds or two process variants side by side; optionally the async
  `?async=true` run mode for larger orders.
- Live-LLM regression suite (recorded prompts/endpoints) in addition to the
  offline fallback tests.
- Optional LLM pass to polish step descriptions (never required to produce
  `steps`).

**Stage C — suite integration**

- Multi-product and multi-order Scenario mapping (routes, shifts, breaks,
  due dates) and lot/batch sizes.
- Integrate `virtual-path-vision` (Windows/WPF or an edge service) as a real
  inspection data source feeding the S4 gate instead of a simulated
  `scrapRate`.
- Control-logic handshake using the sim's PLC scenario simulator
  (`/api/v1/plc/scenarios/run`) — still simulation, not hardware I/O.
- Publish KPI/feasibility results to `virtual-path-mes` and accept BOM/routing
  context from it; align with the suite's Scenario/SimEvent/FeasibilityReport
  contracts.

**Stage D — production**

- Multi-tenant execution: microVM/gVisor workers with seccomp, no egress,
  read-only root filesystem and CPU/memory limits for every generated script.
- Queue-based orchestration, PostgreSQL, object storage, OIDC, structured
  logging, metrics and tracing.
- Local / domestic-GPU model serving behind the same OpenAI-compatible
  interface (no change to the application contract).
- CAM toolpaths and G-code export from the validated CAD model; hardware PLC
  integration for the four-station cell.

---

## 15. Round-2 architecture: MBD-driven drawing, DFM, QA gate, materials, multi-provider LLM, diagnostics

This section supersedes older round-1 descriptions above where they differ
(engineering drawing is now GB first-angle + MBD/QA/PDF; LLM client and
diagnostics are expanded).

### 15.1 MBD pipeline (inside the isolated CAD worker)

```
generated script (PARAMS) ──► worker exports STL + STEP (STEP timestamp pinned)
        │                         │ sha256(part.step) → geometry_sha256
        ▼                         ▼
 extract_brep_features(part) ──► build_mbd(..., material, params, metrics, sha)
        │   (OCC/nanocct)              │ traceability / features / pmi (datums, dims,
        │                              │ roughness, GD&T, tech notes, assumptions)
        ▼                              ▼
 export_engineering_drawing(part, mbd=mbd, pdf=True)  ──► drawing.dxf / .svg / .pdf
        │   GB first-angle composer consumes MBD PMI and records a truthful manifest
        ▼
 review_dfm(mbd) ──► run_qa_gate(mbd, manifest, artifacts, dfm) ──► drawing_qa.json
        │                                 │
        │ publishable=true                │ publishable=false (any fail, DFM error or
        ▼                                 ▼ artifact failure): DELETE drawing.*
 worker payload: drawing + drawing_qa     worker payload: drawing_error + drawing_qa(failed)
                                          (mbd.json + drawing_qa.json kept)
```

- **Truthful manifest**: the composer records what it actually drew (views with
  cells/on-sheet bboxes, dimension/roughness/GD&T/datum entries with sheet-mm
  anchors and MBD target IDs, tech-requirement lines, title block fields).
  QA validates *that manifest* against the MBD model; tests inject tampered
  manifests to prove the gate blocks publishing.
- **14 QA checks** (`qa.QA_CHECK_IDS`): `MBD-STRUCTURE`, `VIEWS-PRESENT`,
  `OVERALL-DIMS`, `THICKNESS-DIM`, `HOLE-CALLOUTS`, `ROUGHNESS-BOUND`,
  `GDT-BOUND`, `DATUMS-VALID`, `TECH-REQUIREMENTS`, `TITLE-BLOCK`, `ARTIFACTS`,
  `DFM-SEVERITY`, `MODEL-HASH`, `WEIGHT-CONSISTENCY`.
- **Response additions**: `drawing_pdf_url`, `drawing_qa_url`, `mbd_url`,
  `drawing_qa` (compact: warnings ≤6, DFM items ≤10, check detail ≤200 chars;
  full report at `final/drawing_qa.json`). Legacy/mocked runs → `null`, never a
  synthetic pass.
- **Artifacts**: `final/{part.stl, part.step, drawing.dxf, drawing.svg,
  drawing.pdf, drawing_qa.json, mbd.json}` (see `docs/api-contract.md` §11).
- **Determinism**: STEP header timestamp is pinned inside the worker, so the
  same geometry yields identical STEP bytes, SHA-256, drawing number
  `VP-<SHAPE>-<SHA4>` and MBD JSON across runs.
- **Current honest limits**: true section view is generated for the main
  plane (A—A) and left/iso views are projections; arbitrary multi-cut sections,
  full semantic GD&T stack-up and enterprise tolerance/roughness standards are
  roadmap items. DFM errors block publishing; DFM warnings are shown in QA/UI.

### 15.2 Materials and assumptions

- `app/materials.py` holds 10 common machining materials with GB standards,
  densities, heat treatment/hardness and surface treatment; the request may
  pick one by id/name (`material` field) or leave it empty for prompt detection
  (`selected` > explicit grade > family word > default 45钢).
- `metrics.mass_kg = round(volume_mm3 × density_g_cm3 / 1e6, 3)` is computed in
  the worker and kept identical in pipeline/report/QA.
- The LLM system prompt (now ~7.2 KB, 3 runnable examples) requires
  `PARAMS["material"]` and `PARAMS["assumptions"]` (short Chinese sentences for
  missing/ambiguous/assumed specs, e.g. large flange with Ø300 bore + 40×M8 on
  PCD 376). The response lifts `assumptions` to the top level; the UI shows
  `建模假设` in chat/record/modal. Cached fallback runs return `[]`.

### 15.3 Multi-provider LLM compatibility

- URL normalization, local/private endpoint no-key support, payload
  compatibility ladder (only 400/422 param errors), tolerant non-stream/SSE
  parsing for reasoning models and assorted gateways, redacted errors, and
  `POST /api/settings/llm/test` (uses saved config or unsaved form overrides;
  nothing persisted). Detail: `docs/api-contract.md` §6.
- Reasoning-only empty-content failures (observed intermittently with Doubao
  `doubao-seed-2.2-turbo`) now produce an explicit error and the next attempt
  automatically escalates `max_tokens` (2500 → 5000 → ... → 8192 cap) instead
  of burning identical attempts. Recorded as `token_budget` trace events.

### 15.4 AI generation diagnostics export

- `GenerationTrace` writes `<data>/diagnostics/<task_id>/trace.jsonl`
  (flushed per event; optional `trace` param on `generate_cad`, created by both
  generate routes, closed in `finally`; a failed run still leaves a trace with
  `run_error`). Events: `run_start`, `stage`, `llm_request` (full messages +
  effective max_tokens), `llm_delta` (every streamed chunk), `llm_response`
  (full raw content), `llm_error`, `extract`, `validate`, `cad_run` (full error
  ≤8k, stdout/stderr ≤20k each, exit code, params/metrics/drawing/QA fields),
  `retry_feedback`, `token_budget`, `fallback`, `run_done`, `run_error`.
- Collector builds `aifab.ai_log.v1` (app/task/llm snapshot/generation/process/
  simulate_summary/events/attempts merged with DB attempts/final/artifacts/
  diagnosis hints) and Markdown/ZIP bundles; `/api/diagnostics/export.zip`
  bundles the latest 50 tasks. API keys are scrubbed everywhere (recorder
  `add_secret`, collector global scrub, safe endpoint URL), Authorization
  headers are never stored. Legacy tasks without trace are reconstructed from
  DB attempts + saved payload (`trace_available: false`).
- `DELETE /api/tasks/{id}` also removes the diagnostics directory. Regenerating
  an existing task starts a fresh trace (previous traces are not archived).

### 15.5 Frontend (round-2 additions)

- Composer material picker (`#material-select`, 11 options including 自动识别),
  sent as `material` in every generate request (single-step, 一键演示, retries);
  restored from `gen.material.id` when loading history/projects, reset on 新任务.
- `MaterialNotes.tsx` (`MaterialRow`, `AssumptionsBlock`) shared by chat result
  card / record tab / drawing modal; `formatMass` (kg/g), material tooltip.
- `DrawingQa.tsx` (`QaBadge`, `DrawingQaDetails`) renders QA status, errors,
  warnings, DFM items with severity chips/suggestions/targets and 14 checks;
  `DrawingPreview.tsx` adds QA badge, 图号/版本, SHA-256 pill, collapsible QA
  panel, PDF/QA/MBD links, blocked placeholder with first QA errors; the old
  third-angle labels changed to `第一角画法`.
- `LlmSettingsPanel.tsx`: 8 provider presets (DeepSeek, 智谱 GLM, 通义千问,
  Kimi, 硅基流动, 豆包·火山方舟, OpenAI, Ollama 本地) + `测试连接` calling the new
  test endpoint with unsaved values (never saves, key untouched, stale-response
  guard).
- AI log export links: `LogExport.tsx` (`导出 AI 日志` ZIP + `日志报告` MD) in
  chat success card, failed-generation error card (when a task id is known:
  SSE `task` event / reused task / error payload task_id), record tab
  (`AI 日志 (ZIP)` / `日志报告 (MD)`), and Settings→关于 `导出全部 AI 日志 (ZIP)`
  (`.diag-export-link`).

### 15.6 Desktop launcher startup fix

- Root cause of the earlier "blank dark window, no loading popup": assigning
  `ApplicationContext.MainForm = main` before the UI was ready made WinForms
  auto-show the main form when the message loop started. The startup context no
  longer assigns `MainForm` up front; `MainForm.SetVisibleCore` blocks any
  premature visibility until `ShowMainFromSplash()`; the `SplashForm` is
  top-most (590×335, brand mark, engine rows, animated progress bar,
  exit/retry). Verified timeline: splash only for ~10 s while bundled sim +
  backend + WebView2 start, then main window 1800×1125 (dpr 1.25) appears and
  the splash closes; closing the window stops all children.

### 15.7 Data layout additions

```
<AIFAB_DATA_DIR>/
├── diagnostics/<task_id>/trace.jsonl     # raw AI generation trace (JSONL, flushed)
└── files/<task_id>/
    ├── final/{part.stl, part.step, drawing.dxf, drawing.svg, drawing.pdf,
    │           drawing_qa.json, mbd.json}
    └── <attempt-tag>/{part.stl, part.step, drawing.*, drawing_qa.json, mbd.json,
                       material.json, result.json}
```

### 15.8 Roadmap gaps (not claimed as done)

- Automatic multi-section views / broken-out sections for arbitrary parts;
  A—A main section + projections only.
- Full GD&T semantic binding across every tolerance type and tolerance
  stack-up analysis; current frames are generated from deterministic rules.
- Enterprise standard library (materials/tolerances/roughness/processes) and
  human sign-off workflow; QA gate + DFM are automated checks, not a substitute
  for a process engineer's approval.
- Diagnostics traces are kept only for the latest generation of each task.

---

## 16. Round-3: editable CAD & drawing, view workbench, revisioned edits and the line-validation gate

### 16.1 Edit pipeline (`backend/app/edits.py`, `routes/edit.py`)

`POST /api/tasks/{task_id}/edit` accepts `EditRequest {kind: "cad"|"drawing", params?, material?, script?, drawing?}`:

- **CAD params edit**: AST source surgery rewrites only the top-level literal
  `PARAMS = {...}` dict in the task's current script (UTF-8 byte→char offsets,
  pretty Python literal supporting `True/False/None`/unicode, rest of script
  preserved). Unknown keys, `shape`, non-JSON values (`NaN`/`Inf`), combined
  `params+script` or an empty change → 422. `material` (id/name/alias; blank =
  re-detect from prompt) is resolved via `app.materials.resolve_material` and
  written into `PARAMS["material"]`.
- **CAD script edit**: replaces the script and runs the static AST whitelist
  before the sandbox; `PARAMS` of the new script drives MBD/drawing/QA.
- **Drawing edit**: overrides validated against the task's current
  `drawing_edit` (title block `part_name/designer/reviewer/approver/quantity/date`;
  `tech_requirements` 1..10 lines; `general_notes` `roughness/linear_tolerance/
  geometric_tolerance`; `roughness` values by `R-xx` id from the Ra whitelist;
  `gdt` `tolerance_text` by `T-xx` id, plain positive ≥ 0.001 or `Ø<positive>`
  for position/concentricity), merged onto previous drawing overrides, and
  applied to the MBD model via `mbd.apply_drawing_overrides` before
  `validate_mbd`/drawing/PDF/QA so `mbd.json`, the drawn sheet, the truthful
  manifest, `drawing_qa.json` and `drawing_edit` all agree. Geometry, STL/STEP
  bytes, geometry SHA-256 and drawing number stay untouched.
- **Transactional execution**: every edit runs in a fresh attempt directory
  (`files/<task>/e<n>/`) with `run_cad_script(..., edit_overrides=..., publish=False)`;
  runner `_publish_from_out_dir` copies artifacts to `final/` only after the
  worker succeeded, QA is `publishable=true` and all files exist. Any failure
  returns 422 and leaves previous artifacts/task payload/revision/history
  intact. Success updates `task.generate_json`, appends `edit_history`
  (`{revision, kind, at, changes}`), bumps `revision` (A→B→…→Z→AA…), appends an
  attempt `{source: "edit", ok: true}`, clears `process`/`simulate` stages, and
  returns the full updated generate payload.
- **Response additions** (normal generate + edit): `revision` ("A" initially),
  `edit_history` (`[]`), `edit` (latest entry or null), `drawing_views`
  (`[{id, label, cell:[x0,y0,x1,y1]}]` sheet mm origin bottom-left from the
  truthful manifest), `drawing_edit` (`title_block`, `tech_requirements`,
  `general_notes`, `roughness`, `gdt`, `views`) or null/[] when no drawing.
- Worker reads optional `edit_overrides.json` (revision + drawing overrides);
  MBD traceability carries editable `designer/reviewer/approver/quantity` and
  `drawing.py` consumes MBD notes/title-block fields instead of hardcoded values.
  Report adds `part.revision` / `part.edit_history_count`.

### 16.2 Line-validation gate

- `POST /api/process` and `POST /api/simulate` with a `task_id` require the
  task's saved generate payload to have an empty `drawing_error` and
  `drawing_qa.publishable == true`; otherwise `409 {"detail": "CAD 与工程图尚未通过 QA 门禁，请先完成建模/工程图修正并通过 QA，再确认是否验证产线回放"}`.
  Stateless API calls without `task_id` keep working (no gating). Helper
  `edits.drawing_gate_block_reason(task)` shared by both routes.
- The UI enforces the user's explicit choice: `一键演示` now ends at CAD +
  drawing QA and shows the choice card `是否验证产线回放`; `生成工序` /
  `运行仿真` / line mode / report are guarded until `验证产线回放` is clicked
  (or the task is restored with an existing simulation). After any successful
  edit the confirmation resets and backend clears stale process/simulate.
  A 409 response triggers `resyncAfterGateReject` (re-fetch task, drop
  confirmation, return to the drawing stage).

### 16.3 Frontend workbench (round 3)

- `App.tsx` stage modes `part | drawing | line` passed to `Viewport3D` as an
  opt-in extended header (`stageMode`, `onStageModeChange`, `stepper`,
  `drawingBody`, `lineGate*`); legacy two-mode behaviour and `.vp-ai-overlay`
  are preserved. `WorkflowStepper.tsx` renders 5 steps (`模型 / 工程图 QA /
  确认验证 / 产线回放 / 报告`).
- `DrawingSheetView.tsx`: fetches the GB SVG (cache-busted by `revision` and
  `edit.at`), inlines it as `<svg>` and switches `viewBox` per view cell
  (`cell → vb = [x0-pad, 210-y1-pad, w+2pad, h+2pad]`, pad 7 mm) with zoom/fit;
  exported `ViewChips` / `ZoomControls`; legacy tasks without `drawing_views`
  show only `整图`.
- `DrawingStage.tsx`: drawing mode body (view chips, zoom, QA badge, 编辑参数/
  编辑图纸/查看工程图, blocked/empty placeholder, banner).
- `GateCards.tsx`: `LineChoiceCard` (`验证产线回放 / 暂不验证 / 编辑参数 / 编辑图纸`)
  and `QaBlockedCard` (QA errors, edit actions, QA report link, regenerate;
  legacy variant for old tasks without QA).
- `CadEditor.tsx`: params tab (material select, typed fields per `gen.params`
  with originals & dirty indicators, `shape` read-only, JSON validation for
  arrays/objects) and script tab (`build123d` source textarea); POST
  `/edit {kind:"cad", ...}`; errors stay in modal; success updates via
  `onApplied(newGen)`.
- `DrawingEditor.tsx`: two-pane modal with `DrawingSheetView` preview + view
  chips on the left and editable title block / technical requirements list /
  general notes / roughness selects / GD&T tolerance inputs on the right; only
  changed values are submitted (`{kind:"drawing", drawing:{...}}`); QA/422
  errors stay in `.drawing-edit-error`; server-side field validation mirrors
  backend rules.
- `drawing.ts` helpers (`qaPassed`, `lineGateOf`, `resolveDrawingViews`,
  `drawingPreviewUrl`, `canEditCad`, `canEditDrawingModel`/`hasDrawingEntry`);
  `api.editTask`, `drawingSvgUrl`, `drawingRevisionOf`.
- CSS is append-only; screenshots: `docs/screenshots/drawing.png` (workbench),
  `cad-editor.png`, `drawing-editor.png`, refreshed `line-playback.png` and
  `splash.png`. Brand assets (`docs/brand/`, `frontend/public/favicon.*`,
  launcher emblem + README logo header) are included.

### 16.4 Verification snapshot (2026-12-30)

- Backend full suite: `493 passed, 1 skipped` (includes new
  `test_edit.py`: 9 tests covering revision sequence, param/script edits,
  drawing edits, transactional rejections, gate 409/200; `RESULT_KEYS` updated).
- Backend API probe (`api_round3_probe.py`, cache mode + real sim): 41/41
  checks (generate shape/views/edit model, process/sim gate, CAD params +
  material edit, script edit invalid/valid, drawing edit round-trip, SVG/MBD
  reflection, 8 rejection cases, blocked-task 409 gate, stateless still 200).
- Integrated browser E2E (real backend + real sim): 55/55 checks, 0 console
  errors; packaged desktop E2E: 23/23 checks (WebView2/CDP at dpr 1.25), clean
  close with 0 leftover processes.
- Honest limits: editing is form/metadata-driven with deterministic re-render
  (no drag-and-drop annotation placement on the vector sheet); CAD edits reset
  drawing customizations; multi-section views / full GD&T stack-up / enterprise
  standard library and sign-off workflow remain roadmap items.

---

## 18. Round-5: Law-firm palette & light/dark themes, 3D studio, image-guided generation with vision preflight, strict LLM-failure policy, and WebView2 HTML splash

### 18.1 Theme system & appearance settings

- **Palette** (reference: Law-Firm brand book): Deep Ink `#06131F`, Ink `#071A2F`,
  Navy `#0B2843`, NavyLight `#123B5C`, Path Blue `#1F6FB2`, Steel `#2F86C4`, Sky
  `#54A9DC`, Ice `#67BBE9`, Silver `#DCE6EF`, Mist `#EDF3F8`, Porcelain `#F4F7FA`,
  White `#FFFFFF`.
  - Light: porcelain/silver-blue gradient background, frosted white glass panels,
    navy ink text, steel-blue accents.
  - Dark: deep ink/navy gradient with steel-blue glows, frosted navy glass panels,
    ice/steel text & accents.
- **Mechanism**: CSS custom properties + `:root[data-theme='dark']` / `[data-theme='dark']`
  overrides; `document.documentElement.dataset.theme` and `.app[data-theme]` applied in a
  first-paint `useLayoutEffect` (portal modals themed through `html[data-theme]`).
- **Prefs** (`frontend/src/prefs.ts`, tolerant of old stored prefs):
  `theme` (`light` default | `dark`), `renderQuality` (`low|medium|high|ultra`, default
  `high`), `showEdges` (true), `autoRotate` (false), `showGrid` (true), `reduceMotion`
  (false) + previous `sidebarCollapsed|railCollapsed|composerCollapsed|defaultWorkpieces|seed`.
- **Settings → 外观** (`#settings-tab-appearance`): light/dark preview cards (apply
  immediately, persisted), 4 render-quality options, 4 switches (edges / auto-rotate / grid
  / reduce motion), reset-to-defaults.
- **Viewport3D contract**: optional props `theme`, `renderQuality`, `showEdges`,
  `autoRotate`, `showGrid`, `reduceMotion` are passed from App prefs and forwarded live to
  `FabScene` setters.

### 18.2 3D studio (`three/studio.ts`, `three/partGeometry.ts`, `scene.ts`, `Viewport3D.tsx`)

- **Part preview**: sRGB gradient studio backdrop per theme, glossy floor disc, fading
  grid/turntable ring, additive light pool, real directional shadow (PCF) + AO blob;
  `MeshPhysicalMaterial` (steel: metalness 0.30–0.40, roughness 0.28–0.31, clearcoat
  0.20–0.30) with PMREM `RoomEnvironment`, ACES tone mapping, per-theme exposure; STL
  crease-aware smoothing (`smoothCreaseNormals`, 36°) + `EdgesGeometry` outline (26°)
  overlay toggled by `showEdges`; `autoRotate` gentle spin pausing on drag; `resetView`
  button; `showGrid=false` swaps to shadow-catcher/hero shot; `reduceMotion` (or
  `prefers-reduced-motion`) disables auto-rotate/overlays/chevron animations.
- **Quality mapping**:

  | quality | pixel ratio (dpr 1 / 1.25 / 2) | part shadow map | line shadow map | part env / material |
  |---|---|---|---|---|
  | low | 1 / 1 / 1 | off | off | env off, metalness 0.16/rough 0.40 |
  | medium | 1 / 1.25 / 1.25 | 512 | 1024 | env on, 0.36/0.31/clearcoat 0.20 |
  | high | 1 / 1.25 / 2 | 1024 | 2048 | env on, 0.38/0.30/clearcoat 0.26 |
  | ultra | 1.5 / 1.875 / 2.5 | 2048 | 2048 | env on, 0.40/0.28/clearcoat 0.30 |

  Quality changes apply live without reloading geometry (pixel ratio, shadow targets,
  material params, accent sprites; DPR re-evaluated on resize).
- **Line scene**: theme palettes (`LINE_THEME`) — dark navy/steel factory studio; light
  porcelain studio floor with silver/steel machines, fog and grates adapted; theme switch
  rebuilds line runtime (dispose old, camera preserved); `showGrid` hides deck/far grids;
  `reduceMotion` freezes decorative chevrons/pulses (timeline-driven job motion untouched).
- **Disposal**: unmount → 0 geometries/textures; part↔line switching stable; draw calls
  ≈15 (part) / ≈275 (line).

### 18.3 Image upload → CAD with mandatory vision preflight

- **Frontend**: composer upload button / full-window drag-drop overlay / clipboard paste
  → validates PNG/JPEG/WebP ≤ 8 MB → reads data URL & dimensions → automatically calls
  `POST /api/vision/check`. Attachment chip shows thumbnail/name/size + vision status
  (`视觉支持 ✓` / `不支持图片输入` / `无法确认视觉能力` / 检查中), recheck and remove; cache
  mode with complete endpoint is probed too but generation requires auto/live. Generation
  (`生成模型`, `一键演示`, retries, SSE & sync) is blocked with a clear notice unless
  `supported === true`, configured and mode ≠ cache; attached image fields
  (`image_data_url`, `image_name`) are sent with the request. Success clears the composer
  attachment and shows the stored reference (`.chat-input-image` / `.gen-input-image`);
  failure keeps attachment for retry. History tasks show stored `input_image_url` read-only.
- **Backend files**: `app/image_input.py` (data-URL/base64 validation, Pillow verify,
  EXIF, alpha flattening, ≤8 MB / ≤48 MP / ≤1280 px canonical PNG, safe name; publish to
  `final/input.png`, stale cleanup, diagnostics copy), `app/llm/vision.py` (real red-PNG
  multimodal probe via `chat_completion`, classification, TTL 600 s cache keyed by
  base_url+model+sha256(key), `clear_vision_cache`, reasoning-only retry), `routes/vision.py`
  (`POST /api/vision/check`, overrides not persisted), `routes/generate.py` (sync preflight
  before task creation/stream → JSON 422), `llm/cad_generator.py` (multimodal initial user
  message, image metadata, no-fallback image errors, input image persistence / response
  fields `input_image_url`, `input_image`), `edits.py` (preserve image fields & file),
  `report/builder.py` (`part.input_image_url` + HTML chip), `diagnostics.py` (trace
  `vision_check`, messages sanitized with `<image:image/png, N KB>`, no raw base64 in
  JSON/MD/ZIP).
- **Preflight error copy** (422): cache mode / incomplete config / probe not supported —
  see `docs/api-contract.md` §2.
- **Vision probe caveat**: gateway that silently strips images could cause a false positive
  if a text-only model guesses the test colour; probe result cached up to 10 min.

### 18.4 Strict LLM failure policy, thinking suppression, QA-gate feedback retry

- **Strict no-fallback**: when the LLM is configured/attempted (auto+configured or live)
  and all attempts fail, `generate_cad` raises a clear model-error message (fail-fast on
  missing config / 401 / 403 / 404); cached fallback is only used when no LLM was attempted
  (explicit `cache`, or `auto` without complete config) **and** the prompt matches one of the
  6 cached example parts (`match_fallback_with_score > 0`). Unmatched cache prompts raise
  "离线缓存兜底无法匹配当前需求…仅支持 6 个内置示例…". This fixes the earlier silent
  default-flange bug (`生成一个高端显卡外壳`).
- **Ark/Doubao thinking suppression** (`client.py`): endpoints `volces.com` /
  `volcengineapi.com` / `ark.cn` or models containing `doubao`/`seed-` send
  `"thinking": {"type": "disabled"}` in streaming, non-streaming, vision probe and
  connection test; a 400/422 mentioning `thinking` retries once without it; generic
  providers keep unchanged payloads. `LLM_MAX_TOKENS` default raised 2500 → **4096**;
  reasoning-only escalation `min(8192, max(4096, budget×2))` remains; trace records
  `thinking: "disabled"|"default"`. Rationale: live Doubao previously spent 42–114 s on
  reasoning with empty content / truncated script; `thinking disabled` returns content
  directly and cut successful generation to well under the old times.
- **QA-gate feedback retry** (`cad_generator.py`): when a run built a solid but QA blocked
  publishing due to a **geometry/DFM** failure marker (`DFM-SEVERITY`, `HOLE_SPACING`,
  `HOLE_EDGE_DISTANCE`, `DEEP_HOLE`, `SLENDERNESS`, `THIN_WALL`,
  `TOLERANCE_CAPABILITY`), the QA/DFM errors + previous script are fed back to the LLM and a
  retry is consumed (`retry_feedback.reason = "qa_gate_blocked"`). Annotation/template
  failures (e.g. `THICKNESS-DIM`, title block, callouts) are **not** sent to the LLM
  (`_qa_gate_retryable` returns False) — the drawing engine must fix them. On the last
  attempt a blocked run returns the CAD result with `drawing_qa.publishable=false`,
  `drawing_error`, `mbd_url` and no drawing URLs so the user can inspect/edit it.
- **Drawing engine fix**: `_mbd_thickness_dim` now places the mandatory plate-thickness
  dimension on the left side of the lower view when a wide prismatic shell leaves no room
  on the right (previously silently skipped → `THICKNESS-DIM` failure for e.g. GPU
  shroud shells).
- **Timeouts**: backend `CAD_TIMEOUT_S` default 30→**60 s**, desktop launcher passes
  **90 s** (`.env.example` 60); the user's log showed a 45 s timeout under heavy load.
- **UX**: offline/cache notice `.llm-cache-notice` with "去配置"; failed generation shows
  full backend `detail` (wrapping, expandable) in chat card + composer + toast, with
  重试/配置模型 actions; empty legacy failed history tasks show a contextual card.

### 18.5 WebView2 HTML splash (replacing WinForms-painted splash)

- `scripts/launcher/Launcher.cs`: `SplashForm` removed. `MainForm` hosts WebView2 from
  startup in **splash mode**: 540×300×DPI centered, borderless rounded, `TopMost`,
  no taskbar, non-resizable. WebView2 loads `root/splash.html` via `NavigateToString`
  (embedded fallback HTML if the file is missing). Services start in parallel; status is
  pushed via `ExecuteScriptAsync(window.vpSplash.setStatus(text, state))` / `setError(msg)`;
  splash buttons post `splash:retry` / `splash:exit`; Esc exits.
- When the backend is healthy and the splash HTML is ready, the same window navigates to
  the app URL while still small (`DefaultBackgroundColor` switched to light); on
  `NavigationCompleted` success `FinalizeMainWindow()` switches to app mode (restores
  resizable window styles without recreating the handle, clears TopMost, switches
  taskbar presence via `WS_EX_APPWINDOW` + owner manipulation — `Form.ShowInTaskbar`
  runtime change would recreate the HWND and WebView2), applies DPI sizing (1800×1125 at
  125%) and logs `main window shown`. App-navigation failure returns to splash HTML with
  `setError` + Retry/Exit. WebView2-init failure falls back to opening the local URL in the
  system browser + native notice. `AppContext` now only owns the MainForm lifetime.
- `scripts/launcher/splash.html` is a portable web asset (inline CSS/JS, system fonts,
  Law-Firm navy/steel glass, bolt SVG, shimmer bar, minimal status; error panel/retry/log
  hint only on failure). Packaging copies it next to the exe (`package-windows.ps1`).
  Cross-platform note: the Windows package still uses a thin WinForms host for window /
  process / fullscreen management (embedded Windows Python/JRE/WebView2 runtimes), but the
  splash UI itself is now plain web technology reusable by Electron/Tauri/pywebview
  wrappers; macOS/Linux currently run the same FastAPI+React app via browser/Docker.
- Preserved: fullscreen bridge (`win:fullscreen:enter/exit`, monitor-sized 2560×1440 at
  125% and restore, maximized-before handling), port picking (`PickFreePortExcept`,
  sim retry ×3 with fresh ports, fast process-exit detection instead of 60 s waits),
  `CAD_TIMEOUT_S=90`, warmup thread, `win:*` window controls.

### 18.6 Verification snapshot (2026-12-30, round 5)

- Live Doubao test of the exact failed prompt `生成一个高端显卡外壳` (thinking disabled +
  QA feedback retry + thickness-dim fix): **70.3 s**, `source=llm`, retries=2 (attempt 1
  blocked by DFM hole edge → feedback retry; attempt 2 transient ConnectError; attempt 3
  success), shape `graphics_card_shell` 320×90×227.5 mm, 226,108 triangles, 5 assumptions,
  QA **passed 14/14**, DXF/SVG/PDF/MBD + 4 views generated. No fallback flange.
- Frontend mock regressions: round-5 UI 83/83 (themes, appearance settings, vision/image
  flow, errors, cache notice, drawing pan/zoom, dark modals, 1000×660); 3D studio 35/35
  (both themes, 4 qualities, toggles, DPR mapping, lifecycle/disposal); earlier round-4
  mock 108/108 and round-3 171/171 suites remain covered by integration QA.
- Backend full suite & packaged desktop E2E counts are recorded in README's verification
  snapshot (run after integration).
- Honest caveats: WinForms remains the Windows host (not a cross-platform desktop shell
  yet); image vision probe costs one tiny LLM call per 10 min per config; ultra 3D quality
  supersamples (heaviest); DFM gate may legitimately block complex LLM geometry (feedback
  retry tries to repair, otherwise user edits script/parameters).

## 19. Round-6: native export-to-folder, UI design system & theme tokens, LLM robustness for complex assemblies, cleanup

### 19.1 Native export-to-folder (no browser downloads, no folder pickers)

- **Backend** (`backend/app/exports.py`, `backend/app/routes/exports.py`):
  - `POST /api/export` `{task_id?, artifact}` with `artifact` in `drawing.dxf|svg|pdf`,
    `drawing_qa.json`, `mbd.json`, `report.html|json`, `ai_log.json|md|zip`, `ai_log_all.zip`.
    Task artifacts are written atomically (temp + `os.replace`) to
    `<AIFAB_DATA_DIR>/exports/<task_id>/<filename>`; `ai_log_all.zip` writes
    `<exports>/ai_log_all_<YYYYMMDD>.zip`; the response is
    `{ok, artifact, filename, path, folder, size}` with absolute resolved paths.
  - `POST /api/export/file` `{filename, content}` writes UTF-8 text (frontend-generated project
    `.aifab.json`, <= 10,000,000 chars) to `<exports>/<filename>`; filename validation rejects
    empty/blank, >120 chars, `..`, path separators, Windows-invalid chars, control chars,
    trailing dot/space and reserved device names (`CON`, `PRN`, `AUX`, `NUL`, `COM1-9`,
    `LPT1-9`) with `422 {"detail": "文件名非法：…"}`.
  - Status codes: missing/empty drawing or QA/MBD file `409` (drawing message
    `该任务没有可导出的工程图（尚未生成或 QA 门禁未通过）`), unknown task `404`, incomplete report
    `409` with the `ReportIncomplete` message, bogus artifact Pydantic `422`. Nothing is
    written outside `<data>/exports`; exports are not served over `/files` or any GET route.
  - Existing `GET /api/report/{id}` and diagnostics download routes stay for backward
    compatibility. Contract: `docs/api-contract.md` §14. Tests: `backend/tests/test_exports.py`
    (10 tests, real cache-mode flange task + diagnostics/redaction/zip content checks).
- **Desktop launcher** (`scripts/launcher/Launcher.cs`): handles the new WebView2 bridge
  message `win:open:exports` by creating and opening `<package>/data/exports` in Explorer
  (`OpenExportsFolder`, logged). The embedded fallback splash page was reduced to a minimal
  dark page (the real glass splash lives only in `scripts/launcher/splash.html`), shrinking
  the exe from 64,000 to 56,832 bytes.
- **Frontend**: every export action is a shared `ExportButton` (`POST /api/export` or
  `/api/export/file`, busy state, never `<a download>`, Blob, `window.open` or a folder
  picker) that emits `aifab:export-result`. `App.tsx` turns it into a toast
  `已导出：<filename>` + saved absolute path (`.toast-detail`, tooltip) and, only inside the
  desktop host, an `打开导出文件夹` action posting `win:open:exports`; failures show
  `导出失败：<detail>`. Replaced: chat-card drawing + log exports, failure-card log exports,
  record-tab drawing/QA/MBD/log exports, drawing preview modal meta + footer buttons, QA
  blocked card, report drawer (`report.html`/`report.json`), Settings → 关于
  (`ai_log_all.zip` + `打开导出文件夹`, disabled with a hint in plain browsers), project
  export (`virtual-path-project-<timestamp>.aifab.json`). External repo links became copyable
  text + 复制地址; the reference-image preview is an in-app Modal. Static + runtime audit
  finds zero `a[download]`, `target="_blank"`, `/files` anchors, `window.open` or
  `URL.createObjectURL` usages.

### 19.2 Frontend design system, unified theme tokens and custom themes

- **Shared primitives** (`frontend/src/components/ui/`): `Modal` (portal, backdrop click,
  topmost-only Esc, reference-counted body scroll lock, focus restore, close-or-dialog
  initial focus, `role=dialog aria-modal`, header/footer slots), `ExportButton`,
  `Disclosure`, `IconButton`, `SwitchRow`, `OptionCard`. `Modal` replaces duplicated
  portal/Esc/scroll-lock/focus code in SettingsModal, DrawingPreview, CadEditor,
  DrawingEditor, ReportPanel and the InputImage preview; `ExportButton` is reused across all
  export surfaces; `Disclosure` replaces raw `<details>` in chat params/attempts and record
  sections; `SwitchRow`/`OptionCard` drive the appearance settings.
- **Theme registry** (`frontend/src/theme.ts`): `LAW_FIRM` base palette, `THEMES`
  (`light`/`dark` semantic token mirrors: bg/ink/muted/faint, glass, borders, ok/warn/bad/
  info, chart colors), `ACCENTS` (`steel` default / `ice` / `violet` / `amber`, each with
  light+dark `base/strong/ink/soft/line/focus/grad*`), and
  `applyThemeToDocument(theme, { accent, overrides })` which sets `data-theme` and writes
  validated CSS variables onto `<html>`. CSS remains the single runtime styling source:
  `styles.css` starts with a `/* ==== THEME TOKENS ==== */` block (`:root` light,
  `:root[data-theme='dark']` dark) and `--blue*`/gradients derive from the accent tokens, so
  switching accent recolors buttons, focus rings, gradients and export buttons immediately in
  both themes. `prefs.accent` is persisted (default `steel`). Custom themes: add a
  `THEMES`/CSS entry or pass `{ overrides: { token: color } }` — only whitelisted semantic
  token names and safe color literals (`#hex`, `rgb()/rgba()`, `hsl()/hsla()`) are accepted,
  everything else is ignored. `three/studio.ts` reads its 14 Law-Firm brand colors from
  `theme.ts` (same numeric values). Settings → 外观 gains the 4 accent cards + reset
  (`恢复默认外观`).
- **Clarity & responsive pass**: 173 sub-11px font sizes raised (10.5/11px), unified font
  stack + antialiasing + `text-rendering: optimizeLegibility`, contrast kept >= 4.5 for
  muted/faint text in both themes, SVG `shape-rendering="geometricPrecision"`, focus rings
  visible; responsive matrix 1440x900 / 1280x720 / 1100x800 / 1000x660 in light + dark
  (empty, line, drawing, record, settings all 4 tabs, drawing preview, CAD editor, drawing
  editor, report drawer) with no horizontal overflow; modals keep their footer visible and
  scroll internally at 1000x660.
- **Cleanup**: untouched user brand rollback preserved; removed 6 unreferenced old
  `docs/screenshots/*.png` (~2.9 MB); frontend dead exports removed (`downloadProjectFile`/
  `projectFileName`, `reportUrl`/`diagnosticsUrls`/`allDiagnosticsExportUrl`/`absoluteUrl`,
  `isAbortOrNetwork`, `STAGE_SHORT`, `isLegacyGate`/`drawingViewLabel`, `IconSliders`,
  `THEME_MODES`, `scenePaletteHex`); ~255 lines (~7 KB) of dead/duplicate CSS removed while
  adding the accent-token block and new primitive styles; `tsc --noUnusedLocals
  --noUnusedParameters` clean. Build output: `dist/index.html` 0.78 kB,
  `assets/index-DX62LIld.css` 187.53 kB (gzip 33.16 kB),
  `assets/index-DlSdHZ2Y.js` 1,192.91 kB (gzip 329.64 kB).

### 19.3 LLM robustness for complex assemblies (the V8-engine log)

The exported log `tsk_29614bf843` (`生成完整V8发动机`) failed with 4 attempts: two
truncated scripts at exactly 4096 tokens (`'(' was never closed`, `expected an indented
block`), one `RuntimeError: extrude doesn't apply to ['BuildPart']`, and one
`AttributeError: 'Vector' object has no attribute 'Length'`.

- **Budget & truncation**: default `LLM_MAX_TOKENS` 8192; `ChatResult.finish_reason`
  (`client.py`) flows into `llm_response` trace events; truncated replies
  (`finish_reason == "length"` or EOF-style SyntaxError) escalate the next attempt to
  `min(16384, max(8192, budget x 2))` (`token_budget`, `reason="truncated_reply"`), persisted
  for the rest of the run.
- **build123d 0.15 pitfalls**: system prompt and `_fix_message` now state `Vector.length`
  (lowercase, no `.Length`, no `rotation_to()`), `Plane(origin=mid, z_dir=d) * Cylinder(...)`
  for point-to-point tubes, `extrude` inside `BuildPart` after the `BuildSketch` block, and
  `BuildSketch.sketch` (no `.part`). The worker installs additive CadQuery-style aliases
  (`Vector.Length`, `Vector.rotation_to`) inside its isolated process only.
- **QA feedback guard**: `_qa_retry_affordable` skips QA-feedback retries when the blocked
  build already used >= 40% of `cad_timeout_s` (`max(15 s, 0.4 x cad_timeout_s)`), returning
  the blocked build gracefully (`qa_retry_skipped`, `reason="build_too_slow"`); a
  `best_blocked` snapshot is returned if a later QA retry fails harder (timeout/syntax).
- **DFM**: `HOLE_SPACING` requires axial overlap of the two holes' `axial_min/axial_max`
  extents (projected onto a common axis direction), so parallel holes at different axial
  stations (e.g. front/rear cover holes) are no longer falsely flagged as overlapping.
- **Live verification** (snapshot of the user's packaged DB, isolated backend port 8123,
  `CAD_TIMEOUT_S=90`, Doubao `doubao-seed-2.2-turbo` thinking-disabled): the exact prompt
  `生成完整V8发动机` returned `source=llm`, `task tsk_41f67fe26e`, retries 3 (attempts 1-2
  runtime script errors fed back; attempt 3 timed out at 90 s; attempt 4 built in 3.7 s),
  shape `V8_engine_assembly`, 4 modelling assumptions, 1,108 triangles, 41.60e6 mm3,
  326.6 kg, bbox 540x370x505 mm, **QA 14/14 passed**, DXF/SVG/PDF/MBD + 4 views generated
  in 181.2 s total, and native exports verified (`drawing.dxf` 108,274 B, `drawing.pdf`
  11,114 B, `drawing_qa.json` 4,392 B, `ai_log.zip` 372,041 B written under
  `data/exports/tsk_41f67fe26e`, `report.json` 409 until simulation). No fallback part; mode
  stayed `auto`.

### 19.4 Verification snapshot (round 6, 2026-12-30)

- Backend full suite (no parallel load): **630 passed, 1 skipped** in 343 s (`pytest tests -q`), including the
  10 export tests, 4 truncation-escalation tests, QA affordability/best-blocked-recovery tests, DFM
  axial-overlap tests and a real-worker `Vector.Length`/`rotation_to` test. `tsc --noUnusedLocals
  --noUnusedParameters` clean; `npm run build` = `index.html` 0.78 kB, `index-DX62LIld.css` 187.53 kB,
  `index-DlSdHZ2Y.js` 1,192.91 kB.
- Real-backend browser E2E on the production build (cache mode, 69 checks, 0 console errors): native
  exports from chat / drawing preview modal / record tab / About / project export with files verified in
  `exports/`, zero anchor-download/`window.open`/`createObjectURL` calls, theme + accent (violet
  light/dark) live + persisted + reset, Modal `role=dialog`/scroll-lock/Esc/close, 1000x660 light+dark
  overflow and footer checks, image-drop vision gate.
- Frontend mock QA 99/99 (exports, Modal, themes/accent, responsive matrix, desktop host mock posting
  `win:open:exports`); 3D studio 35/35 and earlier suites unchanged.
- Packaged desktop E2E (clean zip-extracted copy, three runs, 54 checks; every check passed across the
  runs): WebView2 HTML splash (`splash.html`, 540x300 CSS / 675x375 window, `vpSplash` object) → same
  window 1800x1125 with the new bundle assets; launcher log `splash html loaded … splash.html` + `main
  window shown`; cache notice; dark + amber accent; 一键演示 flange; chat `导出 DXF` toast with
  desktop-only `打开导出文件夹` → launcher log `window message: win:open:exports` + `open exports folder:
  …\data\exports` (Explorer opened); preview modal `导出 PDF`; record `导出 MBD` + `ai_log.zip`; About
  `ai_log_all_20261230.zip` + enabled `打开导出文件夹`; bundled sim (`source=sim`, steps >= 3, timeline
  only in line mode); OS fullscreen 2560x1440 ↔ 1800x1125; real Doubao vision probe `ok`; 0 console
  errors; zero download primitives; close left 0 child processes. Harness-side single misses: one CDP
  attach after the 10 s splash window and one transient Ark `ConnectError` in the live vision probe
  (immediate direct re-probe returned `supported: true`).
- Live Doubao `生成完整V8发动机`: see §19.3 (181.2 s, `source=llm`, retries 3, QA 14/14 passed, native
  exports verified).
- Known limitations (honest): the drawing hole-callout stack is finite — a very large assembly with many
  hole groups can still exhaust the callout block area so `HOLE-CALLOUTS` legitimately blocks the drawing
  (the 3D model, MBD and QA report are still returned); generated V8-class assemblies can take 60-90 s
  per CAD run (desktop timeout 90 s); project import still uses the native file-open dialog; WinForms
  remains the thin Windows host (not a cross-platform desktop shell yet).

## 20. Round-7: startup anti-squeeze boot guard and saved LLM model profiles

### 20.1 Startup "UI squeezed for a moment" fix

- **Root cause**: the launcher navigates the same WebView2 from `splash.html` to the React app
  while the window is still the small splash popup (540x300 CSS px at any DPI scale) and only
  resizes the window to the main 1800x1125 physical (1440x900 CSS at 125% DPI) in
  `FinalizeMainWindow()` after the app navigation completes. React's first paint therefore
  happened at 540x300 CSS, and the browser surface kept showing that layout in the top-left
  corner of the already-enlarged window for one or more frames (the screenshot the user
  reported: full-size window with sidebar + composer squeezed into a small box and empty
  space everywhere else).
- **Fix** (`frontend/index.html`, inline before the module script — runs before first paint):
  - When the page runs inside the desktop host (`window.chrome.webview.postMessage` exists)
    and `window.innerWidth < 900` (i.e. it is still in the splash-sized window), add
    `vp-booting` to `<html>`; `html.vp-booting #root { visibility: hidden; }` keeps the React
    root hidden during those frames while the normal page background (`html` #edf3f8 light /
    #06131f dark, same family as the launcher `CAppBg`) shows.
  - The first `resize` that reaches `innerWidth >= 900` CSS px (the main window is 1440 CSS at
    125%, 1200 at 150%, 900 at 200% DPI) removes `vp-booting` after two
    `requestAnimationFrame` callbacks, so the reveal happens only once the reflow at the
    main size has painted.
  - A 1.5 s fallback timer guarantees the UI can never stay hidden if no resize arrives
    (e.g. a 250% display scale where the main window is narrower than 900 CSS px, or a
    launcher error).
  - Plain browsers (Vite dev server, preview, browser QA) and direct loads/reloads in the
    desktop host at the main window width never get `vp-booting` — zero behaviour change
    there.
- **Verification** (headless Chrome with an injected WebView2 host object, see README
  verification snapshot): at 540x300 with the desktop host the root is `visibility: hidden`
  and `html.vp-booting` is set while the app has already mounted; resizing to 1440x900 removes
  the class and the app fills 1440 px with no horizontal overflow; a direct reload at
  1440x900 never hides; a 540x300 reload without any resize is revealed by the 1.5 s
  fallback; a plain browser at 540x300 is never hidden.

### 20.2 Saved LLM model profiles (Settings -> 模型)

- **Data** (`backend/app/storage.py`): new table `llm_models (id TEXT PK, name, base_url,
  model, api_key, created_at, updated_at, last_used_at)` + helpers `list_llm_models`,
  `get_llm_model`, `create_llm_model`, `update_llm_model`, `delete_llm_model`. Profiles are
  created by `init_db` on existing databases (no migration step needed). The effective
  configuration still lives in `settings` (`llm_mode`, `llm_base_url`, `llm_model`,
  `llm_api_key`) plus `llm_active_model_id`.
- **Logic** (`backend/app/llm/profiles.py`):
  - `default_model_name(model, base_url)` -> `<provider> · <model>` (豆包 Doubao, DeepSeek,
    通义千问, 智谱 GLM, Kimi, 硅基流动, OpenRouter, OpenAI, 本地模型, Ollama, or the host).
  - `ensure_saved_models(db, cfg)` — seeds the first profile from the currently effective
    config after an upgrade (e.g. existing Doubao settings in `settings` or env) and repairs
    a missing/stale active marker; idempotent.
  - `upsert_current_model(db, cfg)` — called by `PUT /api/settings/llm`: matches the
    effective endpoint + model (active profile first, else most recent match), mirrors the
    effective key (including clearing it), refreshes `last_used_at`, marks it active; creates
    a new profile when there is no match; clears the active marker when endpoint/model are
    empty.
  - `activate_model(db, id)` — writes the profile's exact base_url/model/key to `settings`
    (an empty key is written as `""` so a keyless local profile cannot inherit an unrelated
    env key), sets `llm_active_model_id`, touches `last_used_at`, switches `cache` -> `auto`
    while keeping `auto`/`live`.
  - `update_model(db, id, fields)` — edits `name`/`base_url`/`model`/`api_key` (omitted key
    keeps, non-empty replaces, `""` clears, empty name falls back to the default label);
    when the edited profile is active the effective settings are synced immediately.
  - `delete_model(db, id)` — deletes the row and clears `llm_active_model_id` if it pointed
    at it (effective settings keep working).
  - `saved_models_fields(db, cfg_base, cfg_model)` — read-only `{active_model_id,
    saved_models}` block attached to every LLM settings view (`client.llm_settings_view`),
    so `/api/health` and diagnostics keep selecting only the fields they need. Views expose
    `has_api_key` + `api_key_hint` only — the raw key never leaves SQLite.
- **Routes** (`backend/app/routes/settings.py`, schemas in `app/models.py`):
  `GET /api/settings/llm` (extended + seeds), `PUT /api/settings/llm` (auto-saves the
  profile), `POST /api/settings/llm/test` (optional `model_id` probes that profile's
  endpoint/model/key without activating it; keyless profiles probe with an empty key),
  `GET /api/settings/llm/models`, `PUT /api/settings/llm/models/{id}` (edit, 404/422),
  `DELETE /api/settings/llm/models/{id}` (404), `POST /api/settings/llm/models/{id}/activate`
  (404). Endpoint/key changes clear the vision-probe cache. Contract: `docs/api-contract.md`
  §16. Tests: `backend/tests/test_llm_models.py` (11 tests).
- **UI** (`frontend/src/components/LlmSettingsPanel.tsx`, `styles.css`, `types.ts`,
  `api/client.ts`, new `IconPencil`):
  - "已保存的模型" section at the top of the 模型 tab: count badge, empty state, and one card
    per profile (`data-model-id`, `data-active`, `data-editing`) with a radio/check marker,
    editable name, `当前使用` / `编辑中` badges, `model`, host+path of the Base URL, key hint
    (`Key ****1234` / `无 Key（本地/免密）`), and actions: `使用` (inactive only; one-click
    switch + toast + `onSaved`), `编辑`, `删除` (inline two-step `确认删除` / `取消`).
  - `编辑` switches the form into edit mode: banner naming the profile (notes whether it is
    the active one), a `配置名称` field (max 80 chars), Base URL / 模型名称 / API Key
    prefilled (key input always blank, placeholder shows the saved hint "留空保持不变" or
    "该模型未保存 Key"), the global 调用模式 radios hidden (mode is global), presets still
    usable to fill URL/model, key clear action for that profile, footer `测试连接` (passes
    `model_id` so a blank key tests the profile's stored key) + `取消编辑` + `保存修改`.
  - Normal mode keeps the previous behaviour and selectors (`保存并刷新状态`, `取消`,
    `.llm-presets`, `#settings-tab-model`, mode radios) and adds the saved list above.
  - Saving settings now also auto-remembers the model; after saving/activating/deleting the
    panel refreshes from `GET /api/settings/llm` and calls `onSaved()` so the app status
    pills update. Loading an edit never echoes the key; API key input is cleared after every
    save.
  - Styling uses the existing theme tokens (`--glass-bg*`, `--hairline*`, `--accent*`,
    `--ok*`, `--bad*`, `--ink*`, `--muted`), so light/dark themes and accent presets apply;
    at <= 760px card actions wrap below the info column. Verified at 1000x660 in both themes
    (no horizontal overflow, footer visible, body scrolls internally).

### 20.3 Verification snapshot (round 7, 2026-12-30)

- Backend full suite (no parallel load): **641 passed, 1 skipped** in 350.6 s, including
  `tests/test_llm_models.py` (11 tests) and the de-flaked
  `test_exports.py::test_export_report_json_and_html` (compares report content with
  `generated_at` normalised instead of assuming two exports land in the same second).
  Saved-model recency ordering uses microsecond timestamps (`storage.llm_now()`) plus
  `rowid DESC` as the last tie-break, so two saves/switches within the same second keep a
  deterministic "most recently used first" order; the new test file was run 5 times in a
  row (11/11 each) to confirm.
- Real-backend browser E2E (`ui_round7` on the production build, fresh data dir, cache env,
  31 checks, 0 console errors): boot guard at 540x300 with an injected desktop host
  (`vp-booting`, root `visibility: hidden`) -> resize 1440x900 -> revealed, `.app` width
  1440, no overflow; direct reload at 1440x900 never hides; 540x300 without resize revealed
  by the 1.5 s fallback; plain browser at 540x300 never hidden; saved-model flow: empty
  state -> save Doubao (active card, name, `Key ****1168`, form reset to non-edit) -> save
  DeepSeek via preset (2 cards, second active) -> `使用` back to Doubao (form + API + badge)
  -> edit non-active (`备用 DeepSeek`, `deepseek-reasoner`; active untouched) -> edit active
  key (`****4321`, applied immediately, input cleared) -> inline confirm/cancel delete ->
  reload persistence -> 1000x660 light and dark (no horizontal overflow, modal + footer
  inside viewport, body scrolls internally); raw keys never in DOM/API responses.
- Packaged-desktop E2E (`desktop_round7` on a clean zip-extracted copy of the round-7
  package with a snapshot of the user's DB: Doubao settings in `auto`, 1 task, no
  `llm_models` table yet; 21 checks, 0 console errors): WebView2 HTML splash
  (540x300 CSS / 675x375 window) -> same-window 1800x1125; a `requestAnimationFrame` probe
  installed via `Page.addScriptToEvaluateOnNewDocument` during the splash recorded
  `#root` never visible while `innerWidth < 900` (`widths [540, 1000, 1440]`,
  `sawSqueezed=false`), guard released after the resize, `.app` = 1440 CSS px, no
  overflow; new bundle assets served; existing Doubao config seeded as the active saved
  model (`豆包 Doubao · doubao-seed-2.2-turbo`, `****1168`, raw key never in the DOM); 编辑
  prefilled edit mode (当前使用中 banner, blank key + `****1168` placeholder, mode radios
  hidden, 保存修改) and 取消编辑 restores; saving `本地模型 · qwen2.5:7b` adds a second card;
  `使用` switches back (auto mode, `****1168`); 确认删除 removes the temporary model;
  一键演示 + native `导出 DXF` toast with `打开导出文件夹` + file in `data/exports/` still
  work with zero download primitives; clean close.
- Build: `dist/index.html` 2.33 kB (gzip 1.15 kB, inline boot guard), `index-1SuiYoe_.css`
  190.10 kB (gzip 33.50 kB), `index-BaeexVko.js` 1,200.38 kB (gzip 331.58 kB); `tsc
  --noUnusedLocals --noUnusedParameters` clean. Package: 5,824 files (630.3 MB), zip
  297,684,780 bytes / 283.9 MiB / 5,825 entries, zero data files, zero `.pyc`.
- Honest caveats: the boot guard relies on the desktop host object and the 900 CSS-px
  main-window width (main window is 1440/1200/900 CSS px at 125/150/200% DPI; beyond 200%
  the 1.5 s fallback reveals the correctly laid-out compact UI); profiles store API keys
  in local SQLite (same trust boundary as the settings table); `live` mode keeps its
  global meaning when switching models.

