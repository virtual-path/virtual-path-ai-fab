# Prior Art, Provenance and What Is New

Virtual Path AI-Fab is a new submission built by the Virtual Path team on top
of the team's own pre-existing open-source suite. This document records
exactly what existed before the submission, what was reused and how, and what
is new here.

---

## 1. The existing Virtual Path suite

All four repositories are public under
[github.com/Virtual-Path](https://github.com/Virtual-Path). Their working
trees were clean on **2026-12-27**, and **none of them was modified by this
project**.

| Repository | License | GitHub repo created | First commit | Latest commit (full SHA) | How AI-Fab uses it |
|---|---|---|---|---|---|
| [virtual-path-core](https://github.com/Virtual-Path/virtual-path-core) | MIT | 2024-11-19 | `aa58932` (2024-11-19) | `281f1bc8b33d4c87709753ec2cc9a22cb0b5b8c0` (2026-12-27, PR #61) | **Reference only** — not imported, not linked, not modified |
| [virtual-path-vision](https://github.com/Virtual-Path/virtual-path-vision) | GPL-3.0 | 2025-02-01 | `52122cb` (2025-02-01) | `bf916ea554d0f1617dd679a8262f02ef096a39ed` (2026-12-27) | **Reference only** — not integrated (Windows WPF/.NET app, outside the Linux container path) |
| [virtual-path-mes](https://github.com/Virtual-Path/virtual-path-mes) | MIT | 2026-05-02 | `56d17ef` (2026-04-05) | `513ca8c7c06f4d3a713b86043ce5fe6811fe4cf5` (2026-12-26) | Reference for the OpenAI-compatible LLM provider pattern; no code copied, not modified |
| [virtual-path-sim](https://github.com/Virtual-Path/virtual-path-sim) | MIT | 2026-12-26 | `47cdd7b` (2026-12-25) | **Pinned:** `1c2e14f03195c6396179e81326d4c51d18e6a774` (2026-12-26, PR #2) | **Reused as an HTTP service** (`/api/v1/...`); built from source at the pinned commit by `deploy/sim.Dockerfile`; not modified, not vendored |

**Pinned simulation engine.** `virtual-path-sim` is consumed at commit
`1c2e14f03195c6396179e81326d4c51d18e6a774` (MIT). `deploy/sim.Dockerfile`
clones the upstream repository at build time, checks out that commit in
detached-HEAD mode, verifies that `git rev-parse HEAD` equals the pinned SHA,
builds the jar with Maven (`-DskipTests package`) and copies only the jar into
the runtime image. The upstream repository has newer commits (2026-12-27);
they are intentionally **not** picked up so the demo and the feasibility probe
remain reproducible.

---

## 2. Honest disclosure: dates and timeline

**The hackathon's online preliminary round opened on 2026-11-29, and
`virtual-path-sim` was created on 2026-12-25/26 — after the preliminary round
had already opened.** The other repositories in the suite also received
commits during the preliminary period (latest commits dated 2026-12-26 and
2026-12-27). We therefore do **not** claim that everything was open-sourced
before the event.

What we do state, and what can be verified from the public repositories and
this one:

1. All four Virtual Path suite repositories (`virtual-path-core`,
   `virtual-path-vision`, `virtual-path-mes`, `virtual-path-sim`) are
   **pre-existing base infrastructure relative to this submission**. They are
   the team's own long-running projects (the earliest dates from 2024-11-19),
   and `virtual-path-sim` itself was authored by the same team during the
   preliminary period as a general-purpose discrete-event simulation engine
   for the suite — it is not code written inside this project.
2. **All new competition code lives in the new repository
   `virtual-path-ai-fab`** (this repository), which was created for this
   submission. Its backend, frontend, container definitions, tests and
   documentation are the deliverable.
3. **No old repository was modified.** No commits, branches, pull requests or
   working-tree changes were made to `virtual-path-core`,
   `virtual-path-vision`, `virtual-path-mes` or `virtual-path-sim` by this
   project; all four working trees were clean on 2026-12-27.
4. **Reuse is via the pinned sim HTTP API only.** The only runtime coupling to
   any suite repo is `virtual-path-ai-fab` calling `virtual-path-sim`'s HTTP
   API (`/api/v1/scenarios`, `/api/v1/sim-runs`, `/api/v1/sim-runs/{runId}/events`)
   at commit `1c2e14f03195c6396179e81326d4c51d18e6a774`. There is no code
   import, no shared database, no vendored source. `virtual-path-core` and
   `virtual-path-vision` are not used at runtime; `virtual-path-mes` only
   served as a design reference for calling OpenAI-compatible LLM endpoints.
5. **The new work is what is being judged.** The simulation kernel is a
   general-purpose DES engine that existed before this project's code; the
   contribution of AI-Fab is the closed loop that connects natural-language
   requirements to it and to the user: CAD generation with a sandboxed
   execution and retry loop, rule-based process planning, Scenario mapping,
   KPI normalisation, 3D playback and the feasibility report.

The preliminary-round rules on pre-existing code and open-source reuse are
applied as stated by the organisers; this document gives them the facts they
need to judge the submission.

---

## 3. What is new in this submission

Everything below was written for `virtual-path-ai-fab` (with AI-agent
drafting reviewed by the human author — see [`ai-usage.md`](ai-usage.md)):

**Backend (`backend/`, FastAPI, Python 3.12)**

- `POST /api/generate`: LLM → `build123d` script generation for any
  OpenAI-compatible `/chat/completions` endpoint, with code-block extraction,
  error/traceback feedback and up to 3 corrective retries, plus three cached
  fallback part scripts (square flange, L-bracket, bushing) for offline and
  failure cases.
- Sandboxed CAD execution: static AST whitelist (imports limited to
  `build123d` and `math`, forbidden names/attributes, dunder ban, 20 KB
  limit), isolated child process (`python -I`, minimal environment without
  secrets, per-attempt output directory, 10 s timeout), CPython audit hook
  (blocks subprocess/network/dangerous `os` events and writes outside the
  output directory), restricted builtins with an import whitelist, and a
  non-root container user.
- `POST /api/process`: deterministic rule/template-first mapping from CAD
  parameters to four machining/inspection operations and stations.
- `POST /api/simulate`: process steps → `virtual-path-sim` Scenario v1
  (stations, templates, route, order, shift, conveyor connections, simulation
  settings with `warmup = 0`), synchronous run via the pinned HTTP API,
  KPI/event normalisation to the AI-Fab contract, and a deterministic local
  fallback trace generator when the sim service is unavailable.
- `GET /api/report/{task_id}`: feasibility verdict (`可行` / `有条件可行`) with
  findings and suggestions, as JSON and as a standalone printable HTML page.
- `GET`/`PUT /api/settings/llm`: runtime LLM configuration (mode, base URL,
  model, key) stored in local SQLite with DB-over-env precedence; the key is
  never returned.
- SQLite persistence (stdlib `sqlite3`, WAL) for tasks, a per-attempt audit
  trail (each script + error + duration) and settings; static `/files` mount
  for generated STL/STEP artefacts.

**Frontend (`frontend/`, React 19 + TypeScript + Vite + Three.js)**

- Prompt and generation panel (script, source, retries, attempts), 3D STL
  viewport (`STLLoader` + `OrbitControls`, fitted camera, lights, grid, X/Y/Z
  dimensions), process steps panel, KPI cards, scrubable timeline with
  production-line playback driven purely by trace events (workpiece flow,
  machine lamps, S4 inspection, NG parts turning red), report view/print link,
  and LLM settings panel.

**Delivery**

- Containerisation for the whole stack: `deploy/sim.Dockerfile` (builds the
  pinned sim commit from source), `backend/Dockerfile`, `frontend/Dockerfile`,
  `frontend/nginx.conf`, `docker-compose.yml` (three services, two named
  volumes, health-gated start-up). *(Authored but not executed in the authoring
  environment — see [`feasibility.md`](feasibility.md).)*
- Backend test suite (`backend/tests/`, pytest), API contract
  (`docs/api-contract.md`), and this documentation set.

---

## 4. Why this is not just another Text-to-CAD

Text-to-CAD tools stop at geometry: a prompt goes in, a mesh or B-rep comes
out. AI-Fab uses Text-to-CAD as its **first step** and then closes the
manufacturing loop:

| Stage | Typical Text-to-CAD | Virtual Path AI-Fab |
|---|---|---|
| Output | Mesh / CAD file | Parameterised build123d script + STL + STEP + `PARAMS` + geometric metrics |
| Failure handling | Regenerate and hope | Script must pass AST whitelist → sandboxed run → export check; traceback is fed back to the LLM for up to 3 corrective retries; every attempt is logged for audit; deterministic cached fallback |
| Process | Not addressed | Deterministic CAD-feature → operation → station plan (`mill → drill → deburr → inspect`) with station templates |
| Validation | Not addressed | Real discrete-event simulation of the four-station line (`virtual-path-sim`, pinned commit): throughput, scrap, lead time, utilisation, bottleneck, event log |
| Visualisation | Static 3D model | Model **plus** 3D production-line playback from the event trace: workpiece flow, machine states, S4 inspection, NG parts turning red |
| Decision | None | Feasibility verdict with findings and suggestions, printable HTML report, offline-repeatable |
| Operations | — | Runs with no API key (cached scripts) and with no sim service (deterministic local fallback, clearly labelled); LLM key is user-supplied and never leaves the local environment except to the configured endpoint |

The differentiator is the **closed loop from a sentence to a runnable,
simulated and explainable production path** — and the honesty of that loop:
every non-authoritative result (fallback script, local simulation, illustrative
KPIs) is labelled in the API response, the UI and the report.
