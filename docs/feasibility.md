# Feasibility Evidence and Risk Assessment

This document records what was measured, why the architecture is feasible,
what is still unverified, and how each known risk is mitigated.

---

## 1. Feasibility probe (measured 2026-12-27)

**Setup.** The probe ran against an **isolated temporary `virtual-path-sim`
instance on port 18090 with a separate temporary data directory**; the
original sim service on `:8090` was left untouched. It exercised the same
Scenario shape the backend adapter generates for the demo chain:

| Parameter | Value |
|---|---|
| Stations | 4 — `S1` mill, `S2` drill, `S3` deburr, `S4` inspect |
| Order quantity | 10 |
| Seed | 42 |
| Warm-up | 0 s |
| Detail | `standard` |
| Horizon | 7200 s |

**Results.**

| Check | Result |
|---|---|
| `POST /api/v1/validate` | `valid = true`, **0 violations** |
| `POST /api/v1/sim-runs` | `status = COMPLETED` in **135 ms** |
| `throughputUnits` | **8** |
| `scrapUnits` | **2**, both scrapped at **S4** (inspection) |
| `leadTimeAvgSec` | **507.11 s** |
| `leadTimeP95Sec` | **748.58 s** |
| Maximum utilisation | **0.093** at **S1** |
| Primary bottleneck | **S1** |
| Event log | **167 events / 24.9 KB** NDJSON |

Event breakdown (sums to 167):

| Event type | Count |
|---|---|
| `job.arrive` | 10 |
| `job.start` | 40 (10 jobs × 4 stations) |
| `job.finish` | 40 (includes the 2 scrapped at S4) |
| `machine.state` | 75 |
| `order.done` | 1 |
| `shift.change` | 1 |

**Derived feasibility figures (contract §4–§5):**

- NG rate = 2 / (8 + 2) = **0.20**. The report's "feasible" rule requires
  `ng_rate ≤ 0.15` and `throughput_units ≥ 0.5 × workpieces` (8 ≥ 5 holds,
  NG 0.20 does not), so the probe configuration produces the verdict
  **`CONDITIONAL` / 有条件可行** — by design, with findings and suggestions
  pointing at the NG rate and the bottleneck. This is the honest outcome of a
  20 % scrap rate on a 10-piece order; it also demonstrates that the
  feasibility gate is not cosmetic.
- The measured maximum utilisation (0.093 at S1) agrees with the template
  values in `app/process/templates.py`: `10 × mean(mill) / horizon = 10 ×
  66.67 s / 7200 s ≈ 0.093`.

**Gotchas confirmed by the probe (handled in the adapter):**

1. The sim run record's `aggregate` object has **no `bottlenecks` and no
   `eventCount`**; both must be read from `kpis[0]` (bottleneck ranking) and
   the event log (event count). `app/sim/adapter.py` does exactly that, with
   a fallback to highest utilisation for the bottleneck.
2. `warmup` **must be 0** for a 10-piece demo — any warm-up window discards
   the beginning of a short order from the KPIs. The adapter always emits
   `simulation.warmup = 0`.
3. The probe used a 7200 s horizon. The current adapter estimates the horizon
   automatically (`min(86400, ceil(max(3600, workpieces × (Σ mean cycle +
   travel) × 3) / 600) × 600)` → 4800 s for the 4-step, 10-piece demo) and
   reports the value it used in `meta.horizon_s`; the contract's example value
   (5400 s) is illustrative.

---

## 2. Why the architecture is feasible

| Requirement | Evidence / reasoning |
|---|---|
| Real discrete-event simulation, not a mock | The pinned `virtual-path-sim` validated the demo Scenario with 0 violations and completed the 10-piece run in **135 ms** — fast enough for synchronous interactive use inside `POST /api/simulate` with a 20 s client timeout |
| Trace size suitable for browser playback | 167 events / 24.9 KB for 10 pieces: a single JSON response is trivial to transfer, parse and scrub in Three.js |
| NG demonstration without a vision stack | The `S4 inspect` station's `scrapRate` (default 0.08) produced 2 scrap events with `data.scrapped=true`, enough to show NG parts turning red in playback and to exercise the report verdict logic |
| CAD generation runs locally | `build123d` 0.15.0 (OpenCascade-based) is installed and working in the authoring environment on Python 3.12; the sandboxed runner exports both STL and STEP and computes metrics (triangles, bounding box, volume, byte sizes). The probe's KPI/utilization arithmetic is consistent with the station templates |
| LLM is optional, never on the critical path | Cached fallback scripts cover the demo prompt; `LLM_MODE=cache` and unconfigured `auto` skip the LLM entirely; the process planner and simulator never call an LLM |
| Sim outage does not break the demo | `app/sim/local_fallback.py` generates a seeded trace with the same event types and meta shape; the backend test suite exercises the fallback path by pointing `SIM_SERVICE_URL` at a dead port (`127.0.0.1:9`) |
| Zero-infrastructure persistence | SQLite via stdlib `sqlite3` (WAL) and local files; no external database, queue or object store needed for a single-node demo |
| Deployment is reproducible | `deploy/sim.Dockerfile` pins the sim to commit `1c2e14f03195c6396179e81326d4c51d18e6a774`; `frontend/package-lock.json` is committed for `npm ci`; `backend/requirements.txt` pins Python packages (see §4 for what remains unverified) |

---

## 3. Risks and mitigations

| Risk | Impact | Mitigation | Status |
|---|---|---|---|
| LLM returns invalid or non-runnable CAD code | No STL/STEP | Static AST whitelist rejects before execution; sandbox errors are fed back as traceback with the previous script for up to 3 retries; cached fallback scripts guarantee a runnable part; every attempt is stored in `attempts` | Implemented; offline path tested |
| LLM endpoint slow, rate-limited or down | Generation stalls | `LLM_TIMEOUT_S` (default 60 s) per call, at most 1 + 3 attempts, then cached fallback; `LLM_MODE=cache` forces offline mode for a live demo | Implemented |
| Live LLM behaviour differs from the offline path | Surprises on stage | Pre-run the exact demo prompt during pre-flight; the demo script's fallback table covers LLM failure | Operational |
| `virtual-path-sim` unreachable or rejects the scenario | No authoritative KPI | Automatic deterministic local fallback; `meta.source = "local-fallback"` + `fallback_reason`; UI badge; report states KPIs are illustrative and suggests starting sim | Implemented; offline tests cover it |
| Sim `aggregate` lacks bottleneck ranking / event count | Wrong or missing KPI | Adapter reads `kpis[0].bottlenecks[0].stationId` and counts normalised events; verified in the probe and covered by the live sim test | Verified |
| Non-zero warm-up empties a 10-piece run | Empty/meaningless KPIs | Adapter pins `warmup = 0` | Verified |
| Docker path never built here | Compose stack may fail on first run (missing OS lib for OCP wheels, `npm ci` lockfile, nginx upstream resolution, healthcheck assumption about bash in the JRE image, Maven needing network) | Dockerfiles written conservatively (pinned base images, `libgl1 libglib2.0-0 libxext6 libxrender1 libgomp1`, lockfile committed, bash `/dev/tcp` probe needing no curl/wget, git checkout verified with `git rev-parse`); **must be verified once with `docker compose up --build` on a host with Docker**; local dev path is the verified fallback | **Unverified** |
| Compose forwards only a subset of tuning env vars | Some tuning vars in `.env` have no effect in Compose | `LLM_MODE`, `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`, `LLM_TIMEOUT_S`, `LLM_MAX_RETRIES`, `CAD_TIMEOUT_S`, `SIM_TIMEOUT_S` are forwarded; `LLM_TEMPERATURE`, `LLM_MAX_TOKENS`, `CAD_MAX_SCRIPT_CHARS`, `CORS_ORIGINS` keep code defaults in Compose (documented in README/architecture); runtime LLM settings via `PUT /api/settings/llm` work (DB overrides) | Documented |
| Sandbox escape / resource abuse | Host compromise in a public deployment | Five layers (AST whitelist, `python -I` child, audit hook, restricted builtins, non-root container) for demo-grade defense-in-depth; service is unauthenticated and meant for local/private demo networks; Stage D calls for microVM/gVisor workers with no egress | Honest limitation documented |
| LLM API key leakage | Key theft | Key only in env or local SQLite; never returned by the API; never written to `attempts`; child process env rebuilt without secrets; `.env` git-ignored; compose does not mount `.env` | Implemented |
| 20 % NG rate makes the demo verdict "有条件可行" | Presenter surprise | Documented as the expected probe outcome; demo script and Q&A explain the threshold rule (`ng_rate ≤ 0.15`, `throughput ≥ 0.5 × workpieces`) | Documented |
| Demo prompt drift (e.g. a different part with fewer fallback keywords) | Cached fallback picks the flange by default | Keyword matcher covers 法兰/flange/中心孔/四角/m8/盘, 支架/bracket, 轴套/bushing/sleeve; default is the flange | Implemented |
| Port conflicts (8000, 8080, 8090, 5173) | Start-up failure | Check ports in the pre-flight checklist; `SIM_SERVICE_URL` is configurable | Operational |
| SQLite single-writer / volume loss | Lost tasks | WAL + 30 s busy timeout; data lives in `backend/data/` or the `aifab-data` volume; demo tasks are short-lived | Acceptable for Stage A |

---

## 4. What was verified vs. what is not yet verified

### Verified (2026-12-27, authoring environment)

- **Sim feasibility probe** (§1): isolated temporary `virtual-path-sim`
  instance on port 18090 with a separate data directory; validate → 0
  violations; synchronous 10-piece run COMPLETED in 135 ms; KPI values and
  167-event log as listed above.
- **Local development path (real stack)**: Python 3.12 virtual environment +
  Uvicorn on `:8000`, Vite dev server on `:5173` proxying `/api` and `/files`,
  and an isolated `virtual-path-sim` instance on `:18090`. Driven through
  headless Chrome: the "一键演示" (one-click demo) flow completed in **7.8 s**
  with status pills `服务在线 · 仿真 · 真实 sim · LLM · 离线兜底`, 8 good / 2
  NG at S4 (20 %), takt 86.7 s, bottleneck S1, verdict `有条件可行`, 167 trace
  events, and **0 console errors/warnings**. Screenshots are archived under
  `docs/screenshots/` and embedded in the README.
- **Deterministic demo outcome**: `scenarioId` is derived from the process
  chain (`scn_aifab_645e0401ac` for the flange chain) instead of the task id,
  so the sim's keyed RNG reproduces the same 8 good / 2 NG outcome, KPI values
  (takt 86.7 s, lead time 444.6 s, P95 767.3 s, max utilisation 14.3 %) and NG
  times (job_4 @ 335.94 s, job_8 @ 632.33 s at S4) on every demo run with
  seed 42 and 10 workpieces.
- **Backend pipeline and tests**: `backend/tests/` (pytest) covers the API
  contract, CAD runner/sandbox, LLM retry loop, process rules, simulation
  mapping, report verdict and the local fallback. Offline suite: **54 passed,
  1 skipped** (the opt-in live sim test); the live test
  (`AIFAB_TEST_SIM_URL`, against the isolated temp sim) also passed.
- **Live LLM path (single probe)**: one real request through the
  OpenAI-compatible client to a Zhipu GLM endpoint (`glm-4-flash`) generated a
  working build123d flange script on the **first attempt** (12.4 s, `retries: 0`,
  2,552 triangles, STL + STEP exported, `source: "llm"`). The retry/traceback
  loop and fallback transitions are covered by unit tests with a fake LLM
  client (failing script → fix → success; all attempts failing → cached
  fallback with `retries: 3`).
- **Frontend**: `npm run build` (`tsc -b && vite build`) completes with zero
  TypeScript errors/warnings; `playback.ts` was checked against the real
  167-event trace (finished/NG counters, station lamps, scrubbing).
- **CI**: GitHub Actions CI on the public repo passed (backend pytest on
  Ubuntu, frontend `npm ci && npm run build`, `docker compose config -q`).
- **Windows desktop client** (`scripts/package-windows.ps1` → Desktop folder
  + `VirtualPath-AIFab-Windows-x64.zip`, 281.6 MB zip / 624.4 MB folder):
  `Virtual Path AI-Fab.exe` is a WinForms + **WebView2** desktop app that opens
  its own window, **auto-starts** the bundled Temurin 17 JRE sim and
  embedded-Python backend on free ports, and renders the UI inside the same
  window (verified viewport 1424×861, no browser). Driven over the WebView2
  debugging port: one-click demo with the live Doubao LLM finished in
  **14.0 s** (`source: llm`, real sim, 8 good / 2 NG at S4, takt 86.7 s, 167
  events, 0 console errors; cached-script mode 7.4 s), and closing the window
  terminated the backend, sim and WebView2 processes. The `start-cli.bat`
  console fallback (fixed ports 18091 / 18001) was verified as well.
- **CAD toolchain**: build123d 0.15.0 installed on Python 3.12; the sandboxed
  worker exports STL and STEP and computes metrics.
- **Provenance**: all four Virtual Path repositories are public, their working
  trees were clean on 2026-12-27, and none was modified by this project.

### Not yet verified

- **Docker / Compose path.** The Docker daemon was **not running** in the
  authoring environment. `deploy/sim.Dockerfile`, `backend/Dockerfile`,
  `frontend/Dockerfile`, `frontend/nginx.conf` and `docker-compose.yml` were
  authored and reviewed against the facts, and the YAML parses cleanly, but
  the stack was **never built or executed** (CI's `compose-config` job only
  runs `docker compose config -q`, which validates syntax without building
  images). Specifically unverified until `docker compose up --build` runs on a
  host with Docker:
  - cloning `virtual-path-sim` and building `virtual-path-sim-0.1.0-SNAPSHOT.jar`
    with Maven inside `maven:3.9-eclipse-temurin-17` (and that the default
    branch history still contains the pinned commit at build time);
  - the `sim` healthcheck (`bash` `/dev/tcp` probe with `grep -q UP`) inside
    `eclipse-temurin:17-jre`;
  - `pip install -r requirements.txt` and loading the OpenCascade (`OCP`)
    wheels in `python:3.12-slim` with only
    `libgl1 libglib2.0-0 libxext6 libxrender1 libgomp1` added;
  - `npm ci` + `npm run build` in `node:22-alpine`, and nginx serving the SPA
    with `/api/` and `/files/` proxied to `backend:8000`;
  - non-root `aifab` (uid 10001) user creation and write access to the
    `aifab-data` volume;
  - container-to-container networking (`SIM_SERVICE_URL=http://sim:8090`,
    `CORS_ORIGINS=http://localhost:8080`).
- **Other LLM providers / real-failure retries.** Only one provider/model
  (Zhipu `glm-4-flash`) was probed live, and it succeeded on the first try.
  DeepSeek, OpenAI, Ollama and other OpenAI-compatible endpoints were not
  called here; the retry-after-traceback path was exercised only with a fake
  LLM client. Behaviour depends on the user's endpoint, model and key.
- **`virtual-path-vision` integration.** Not integrated and out of scope (a
  Windows WPF/.NET application); NG is driven only by the simulated S4
  `scrapRate`.
- **Multi-tenant hardening.** Not attempted (see §3).

### How to close the gaps

```powershell
# On a machine with a running Docker daemon:
docker compose build            # builds sim (git + Maven), backend (pip + OCP libs), frontend (npm ci + vite)
docker compose up -d
Invoke-RestMethod http://localhost:8000/api/health
Invoke-RestMethod http://localhost:8080/api/health      # through nginx
# Then run the demo prompt end-to-end at http://localhost:8080 and compare KPIs with §1.

# Optional live sim round-trip test against a throwaway sim instance:
$env:AIFAB_TEST_SIM_URL = "http://localhost:18090"
cd backend; .venv\Scripts\python -m pytest tests/test_sim_live.py
```
