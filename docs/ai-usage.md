# AI Usage, Prompt Strategy and Open-Source Components

This project uses AI in two completely separate places, and we keep them
explicit:

1. **At development time** — an AI coding agent drafted code and
   documentation, reviewed and verified by the human author.
2. **At run time** — a user-configured LLM writes `build123d` Python scripts
   from the part description. It does nothing else and never runs code itself.

---

## 1. AI tools used during development

| Tool | Model | What it was used for |
|---|---|---|
| OpenCode (AI coding agent) | DeepSeek V4.1 Flash | Drafting backend code, frontend code, tests, container definitions and documentation (including this file), under the direction of the human author |

- Every AI-drafted change was **reviewed by the human author**, who ran the
  tests and the feasibility probe, made the final design decisions, and is
  responsible for the submitted content.
- AI assistance during development is disclosed here plainly; the repository
  should not be described as "hand-written without AI".
- No secrets, API keys or private data were given to the coding agent; the
  repository contains no real keys.

---

## 2. Runtime LLM usage and safety

**What the LLM does.** Given a natural-language part description, the backend
asks an OpenAI-compatible chat model to reply with **one Python code block**
containing a `build123d` script. Nothing else is delegated to the LLM:

| Task | Who does it |
|---|---|
| Write the `build123d` script | LLM (optional) or a cached fallback script |
| Decide whether the script is acceptable | Static AST whitelist + sandboxed execution in the backend |
| Execute the script | Isolated child process (`python -I`), never the LLM |
| Plan the process (steps, stations) | Deterministic rules and templates (`app/process/`) — no LLM |
| Simulate | `virtual-path-sim` (pinned commit) or deterministic local fallback |
| Report verdict | Deterministic thresholds in `app/report/builder.py` |

**Which endpoint.** Any server implementing `POST {base_url}/chat/completions`
(OpenAI, DeepSeek, Zhipu GLM, Moonshot, DashScope, Ollama, vLLM, …). There is
no default provider and no bundled key. The user configures `LLM_MODE`,
`LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL` via `.env`, or at run time with
`PUT /api/settings/llm` (stored in the local SQLite `settings` table; DB
values override env values). A localhost endpoint (`localhost`, `127.0.0.1`,
`::1`, `host.docker.internal`, `0.0.0.0`) may be used without a key, which
covers Ollama/vLLM on the same machine.

**Call shape.** `POST {base_url}/chat/completions` with
`Authorization: Bearer <key>` (when a key is configured) and the JSON body
`{model, messages, temperature, max_tokens, stream: false}`. Defaults:
`temperature = 0.2` (`LLM_TEMPERATURE`), `max_tokens = 2500`
(`LLM_MAX_TOKENS`), per-call timeout 60 s (`LLM_TIMEOUT_S`), at most 3
corrective retries (`LLM_MAX_RETRIES`, clamped 0..5). Only plain chat
completions are used — no tools, no function calling, no streaming, no
provider-specific fields.

**What leaves the machine.** The system prompt, the user's part prompt, and
on retries the previous assistant reply plus the error text and previous
script are sent to the configured endpoint. Nothing else (no files, no
database rows, no settings, no keys other than the one used to authenticate
that endpoint).

**What the model never gets.** No tools, no shell, no network, no database
access, no access to other users' prompts, and no application secrets. Its
output is untrusted text that must pass the static AST whitelist and then run
in the sandbox described below.

**Sandbox (defense in depth).** Full details and honest limits are in
[`architecture.md`](architecture.md) §6. In short:

1. Static AST whitelist — imports only `build123d` and `math`; forbidden
   names (`eval`, `exec`, `compile`, `__import__`, `open`, `getattr`, `os`,
   `sys`, `subprocess`, `socket`, …) and attributes (`system`, `popen`,
   `remove`, `environ`, …); dunder attributes/names banned; script ≤ 20 KB.
2. Isolated child process — `python -I`, rebuilt environment with no secrets
   (temp/home directories point inside the per-attempt output directory),
   timeout `CAD_TIMEOUT_S` (default 30 s; the desktop launcher passes 45 s).
3. CPython audit hook — blocks subprocess/network events and writes outside
   the output directory.
4. Restricted builtins plus an import whitelist that only allows
   `build123d` and `math`.
5. Non-root container user (`aifab`, uid 10001) in the Docker image.

**API key handling.** The key is stored only in the process environment or
the local SQLite database. It is never returned by the API (only
`has_api_key` and `api_key_hint: "****abcd"`), never written to the
`attempts` table or logs, never passed to the CAD child process, and never
committed (`.env` is git-ignored; `docker-compose.yml` interpolates only
`LLM_*` values and does not mount `.env`). Sending an empty `api_key` to
`PUT /api/settings/llm` clears the stored key.

**Fallback.** See §4.

---

## 3. Prompt strategy

The prompt is defined in `backend/app/llm/cad_generator.py` (`SYSTEM_PROMPT`).

**System prompt (rules given to the model):**

- Reply with **one Python code block only**, no prose.
- Only allowed imports: `from build123d import *` and `import math`.
- Define a top-level literal dict `PARAMS = {...}` with every driving
  dimension in millimetres and feature counts (plain numbers, strings and
  lists only).
- Define `def build_part():` returning a `build123d` Part/Solid/Compound and
  assign `part = build_part()` at module level.
- No file reads or exports, no printing results, no `os`/`sys`/`subprocess`/
  `socket`/`eval`/`exec`/`open`, no attributes starting with `__`.
- Prefer simple, robust builder-mode geometry (`BuildPart` / `BuildSketch` /
  `extrude`); avoid fillets or chamfers on complex edges unless clearly safe;
  at most 120 lines and under 8 seconds.
- All units are millimetres.
- A worked example: a 120 × 120 × 12 mm plate with a Ø30 mm centre bore and
  four Ø8.4 mm (M8) corner holes, including its `PARAMS` dict.

**User message:** `Design this part as a build123d script:\n<prompt>`.

**Output extraction.** The reply's fenced `python`/`py` code block is
extracted (the first block that mentions `build123d`, `PARAMS` or
`def build_part`; otherwise the first block; otherwise the whole reply is
treated as code). The extracted script then goes through the static check and
sandbox; the worker resolves `part` (or calls `build_part()`), reads the
`PARAMS` dict, exports STL/STEP itself and computes the metrics.

**Error feedback loop.** If the script is rejected by the static check, times
out, crashes, or fails to produce non-empty STL and STEP files, the failure
text is appended to the conversation with the previous script and the model
is asked for the complete corrected script:

```
The script failed. Fix it and return the COMPLETE corrected script in one ```python block.

Failure:
<last 2500 chars of the cleaned traceback / rejection message>

Previous script:
```python
<first 6000 chars of the previous script>
```

Keep the same rules: imports only build123d/math, literal PARAMS dict, build_part() and part = build_part().
```

The assistant reply is preserved (truncated to 8000 chars). If the reply had
no usable code block, the model is asked to return only the code block. A
transport/HTTP failure leaves the conversation unchanged and simply retries.
Tracebacks are cleaned before being stored or sent back: the output and script
paths are replaced with `<out>` and `<script>`, only the last 16 lines are
kept, and the text is capped at 4000 characters.

**Why this works across providers.** The instructions demand a single fenced
Python block, which every chat model can produce, and avoid JSON-mode, tool
calling or reasoning-trace features that differ between vendors. Temperature
0.2 keeps output stable; the task is small (one parametric part, usually well
under 120 lines).

---

## 4. Fallback behaviour

| Condition | Behaviour |
|---|---|
| `LLM_MODE=cache` | LLM is never called; a cached script is matched by prompt keywords |
| `LLM_MODE=auto` (default) and not configured (no `base_url` or `model`, or no key for a non-local endpoint) | Cached script; `source: "fallback"`, `model: null`, no LLM attempt recorded |
| `LLM_MODE=auto` with a configured endpoint, or `LLM_MODE=live` | LLM is called; every failure is retried with feedback up to `LLM_MAX_RETRIES` (default 3) times; if all attempts fail, the cached script runs and the response reports `source: "fallback"` with the full `attempts[]` list. A usable configuration (`base_url` + `model`, plus a key or a localhost endpoint) is still required before any call is made — `live` without one goes straight to the cached script |
| Cached script keyword match | `square_flange` (法兰 / flange / 中心孔 / 四角 / m8 / 盘), `l_bracket` (支架 / bracket / 立板 / l 型 / 安装板 …), `bushing` (轴套 / bushing / sleeve / 套筒 / 衬套 / 圆环 / 圆柱 …); highest keyword-hit count wins, the flange is the default |
| No sim service | Not an LLM feature: `app/sim/local_fallback.py` produces a deterministic trace with `meta.source = "local-fallback"` (see [`architecture.md`](architecture.md) §10) |

The cached scripts are original `build123d` code written for this project and
run through the exact same static check and sandbox as LLM-generated scripts
(attempt tag `fb`); there is no privileged code path.

---

## 5. Open-source libraries

Versions are pinned in `backend/requirements.txt` and
`frontend/package.json` / `package-lock.json`.

### Backend (Python 3.12)

| Library | Version | License | Purpose |
|---|---|---|---|
| build123d | 0.15.0 | Apache-2.0 | CAD-as-code on OpenCascade (OCP); builds the part and exports STL/STEP |
| FastAPI | 0.169.0 | MIT | HTTP API framework |
| Uvicorn | 0.58.0 | BSD-3-Clause | ASGI server (`uvicorn app.main:app`) |
| Pydantic | 2.14.4 | MIT | Request models and validation |
| httpx | 0.29.0 | BSD-3-Clause | HTTP client for OpenAI-compatible LLM endpoints and `virtual-path-sim` |
| jsonschema | 4.26.0 | MIT | Validates generated Scenario v1 documents against the JSON Schema in tests |
| pytest | 9.2.0 | MIT | Backend test runner (test dependency) |
| SQLite (Python stdlib `sqlite3`) | Python 3.12 stdlib | SQLite: public domain | Local persistence (tasks, attempts, settings) |

### Frontend

| Library | Version | License | Purpose |
|---|---|---|---|
| React | 19.3.1 | MIT | UI library |
| React DOM | 19.3.1 | MIT | DOM renderer |
| Three.js | 0.188.0 | MIT | WebGL 2.0 3D STL viewport and production-line playback (`STLLoader` and `OrbitControls` from `three/examples/jsm`) |
| TypeScript | ~5.9.3 | Apache-2.0 | Typed frontend (dev) |
| Vite | ^8.4.6 | MIT | Dev server and production build (dev) |
| @vitejs/plugin-react | ^6.4.0 | MIT | React plugin for Vite (dev) |
| @types/react | 19.3.4 | MIT | TypeScript types (dev) |
| @types/react-dom | 19.3.0 | MIT | TypeScript types (dev) |
| @types/three | 0.188.0 | MIT | TypeScript types (dev) |

### Reused service (not vendored)

| Component | Version / pin | License | Purpose |
|---|---|---|---|
| virtual-path-sim | `0.1.0-SNAPSHOT`, commit `1c2e14f03195c6396179e81326d4c51d18e6a774` | MIT | Discrete-event simulation engine, called over HTTP (`/api/v1/...`); built from source by `deploy/sim.Dockerfile`. Its Spring Boot 3.3 / Java 17 runtime dependencies are resolved by Maven inside that image build and are not redistributed in this repository |

### Container base images (pulled at build time, not redistributed here)

`python:3.12-slim`, `node:22-alpine`, `nginx:1.27-alpine`,
`maven:3.9-eclipse-temurin-17`, `eclipse-temurin:17-jre`.

### Provenance statement

- **No third-party source code was copied into this repository.** All
  backend, frontend, container, test and documentation files were written for
  this project (drafted with the AI coding agent and reviewed by the human
  author). Third-party libraries are used as unmodified dependencies.
- The single third-party *file* in the repository is
  `backend/tests/fixtures/scenario.v1.schema.json`, a byte-identical copy of
  the Scenario v1 JSON Schema from the MIT-licensed
  `virtual-path-sim/contracts/schemas/scenario.v1.schema.json` at the pinned
  commit; it is used only by `backend/tests/test_sim.py` to validate generated
  scenarios. The upstream repositories themselves are not vendored.
- The fallback scripts, the system prompt and all documentation are original
  work.

---

## 6. How to audit AI usage

1. **Every generated script is recorded.** Each attempt — LLM or fallback —
   is stored in the SQLite `attempts` table with `task_id`, `attempt_no`,
   `source` (`llm` / `fallback`), the exact `script`, the `error` (cleaned
   traceback / rejection message, or `NULL`), `ok`, `duration_ms` and
   `created_at`. Database location: `<AIFAB_DATA_DIR>/aifab.sqlite3`
   (default `backend/data/`; `/data` in the backend container).

   ```powershell
   # Example: list every CAD attempt for a task (Python stdlib sqlite3)
   py -3 -c "import sqlite3, json; c = sqlite3.connect(r'backend\data\aifab.sqlite3'); rows = c.execute('SELECT attempt_no, source, ok, duration_ms, length(script), substr(error,1,120) FROM attempts WHERE task_id = ? ORDER BY id', ('tsk_xxxxxxxxxx',)); [print(r) for r in rows]"
   ```

   The API also returns the `attempts[]` summary (`attempt_no`, `source`,
   `ok`, `error`, `duration_ms`) in every `POST /api/generate` response, and
   the frontend shows each attempt with `source`, `retries` and the script.

2. **Force offline mode** to verify that nothing depends on an LLM:
   `LLM_MODE=cache` (or leave `LLM_*` empty with the default `auto`) and run
   the tests (`backend/tests/` run with `LLM_MODE=cache` and
   `SIM_SERVICE_URL=http://127.0.0.1:9`).

3. **Check that secrets never leave the API:**
   `GET /api/settings/llm` and `PUT /api/settings/llm` return only `mode`,
   `base_url`, `model`, `has_api_key`, `api_key_hint`, `source` and
   `configured`; the raw key is never in a response. Search the repository for
   key-shaped strings before submitting, and confirm `.env` is untracked
   (`.gitignore`).

4. **Inspect what was sent to the LLM.** The conversation is built in
   `backend/app/llm/cad_generator.py`: the fixed `SYSTEM_PROMPT`, the user
   message with the prompt, and on retries the previous assistant reply plus
   the error text and previous script. `backend/app/llm/client.py` shows the
   exact HTTP payload.

5. **Run the tests.** `cd backend; .venv\Scripts\python -m pytest` runs the
   offline suite. `tests/test_sim_live.py` runs an opt-in round trip against a
   real sim when `AIFAB_TEST_SIM_URL` is set.

---

## Round-2 additions (2026-12-29)

- **MBD-driven drawing + QA gate + DFM**: the LLM still only writes the
  build123d script + descriptive `PARAMS` (including `material` and
  `assumptions`); all PMI is derived deterministically from the real
  OpenCASCADE B-rep inside the trusted CAD worker (`brep_features.py`,
  `mbd.py`, `dfm.py`, `qa.py`, `drawing.py`, `pdf_export.py`). No LLM is
  involved in dimensions, tolerances, roughness, datum selection or QA. The QA
  gate (14 checks) blocks publishing drawing files when mandatory annotations,
  bindings, title block, weight/hash consistency or artifact checks fail;
  DFM checks report hole edge/spacing/deep-hole/slenderness/tolerance issues
  and material/clamping hints (warnings never block; DFM errors do).
- **Materials**: 10 common machining materials (GB standards, density, heat
  treatment/hardness, surface treatment) selectable in the UI or auto-detected
  from the prompt; default 45钢. Weight = volume × density (rounded 3 dp).
- **LLM provider compatibility**: any OpenAI-compatible endpoint; URL
  normalization, local/private no-key endpoints, payload compatibility ladder
  (400/422 only), tolerant response/SSE parsing, redacted errors,
  `POST /api/settings/llm/test`, and reasoning-only token-budget escalation.
  New tests: `backend/tests/test_llm_client.py` (107 tests, mocked transports;
  no real keys/network).
- **AI generation diagnostics export**: full per-task trace (`trace.jsonl`)
  and JSON / Markdown / ZIP exports plus all-task ZIP; API keys are scrubbed
  from trace, diagnostics JSON, Markdown and every ZIP entry; only
  `has_api_key` + masked hint are ever present. New tests:
  `backend/tests/test_diagnostics.py` (18 tests).
- **New third-party libraries**: `reportlab==5.2.0` (vector PDF drawing export
  using the built-in `STSong-Light` Chinese CID font) and explicit
  `ezdxf==1.4.5` (DXF export + audit) — both listed in
  `backend/requirements.txt`; licenses: reportlab BSD-3-Clause, ezdxf MIT.
- **Desktop launcher**: startup fixed so only the small loading popup is shown
  until WebView2 has finished navigating; the main window is guarded against
  premature visibility.
- **Verification snapshot**: backend pytest suite (all tests) — see the
  repository's final test log; frontend `npm run build` + headless Chrome
  mock suites + real packaged desktop E2E (materials, GB drawing modal with QA
  panel, PDF/MBD/QA downloads, AI log export, settings presets/connection test,
  live Doubao generation with reasoning-only recovery). The honest limits of
  the sandbox and of the MBD/DXF/PDF outputs are unchanged and documented in
  `docs/architecture.md` §15.8.

---

## Round-3 additions (2026-12-30)

- **Editable CAD & drawings**: `POST /api/tasks/{task_id}/edit` (CAD PARAMS AST
  patch / material / script replacement; drawing title-block, technical
  requirements, general notes, roughness and GD&T overrides). All edits rerun
  the trusted worker/MBD/drawing/PDF/QA pipeline transactionally, bump the
  revision (A→B→…), append `edit_history`, and leave the previous revision
  untouched on 422/QA failure. No LLM is involved in edits — the rule engine
  and QA gate remain authoritative.
- **View metadata**: `drawing_views` (truthful manifest cells) and
  `drawing_edit` (editable drawing model) are exposed in generate/edit
  responses.
- **Line-validation gate**: `/api/process` and `/api/simulate` with `task_id`
  reject tasks whose CAD + drawing QA is not `publishable`; the UI's 一键演示
  pauses after CAD + drawing QA with a `是否验证产线回放` choice card; line
  playback/report only run after explicit confirmation.
- **Tests**: `backend/tests/test_edit.py` (9 tests); full backend suite `493
  passed, 1 skipped`; frontend `npm run build` clean; integrated browser E2E
  55/55 on the real backend; packaged desktop E2E 23/23 with 0 console errors.
- **Brand assets** (`docs/brand/`, `frontend/public/favicon.*`, launcher
  emblem) were added in the shared tree and are included unchanged.

---

## Round-5 additions (2026-12-30)

- **Theme & palette**: Law-Firm inspired palette applied across the app (deep ink/navy +
  metallic steel-blue + silver/ice/white), light/dark themes switchable in Settings →
  外观 (persisted, first-paint applied), plus 3D render quality (4 levels), outline edges,
  auto-rotate, grid and reduce-motion prefs; 3D part preview upgraded to a PBR studio
  (PMREM environment, ACES, crease-smoothed STL, edges, shadows) with light/dark palettes;
  line scene themed light/dark. Implements theme/quality requirements per user request;
  no model/LLM used at runtime for styling.
- **Image-guided CAD + vision preflight**: new `image_input.py`, `llm/vision.py`,
  `routes/vision.py`; real red-PNG multimodal probe (cached TTL 600 s) and mandatory
  preflight before image generation; reference PNG published to `final/input.png`;
  frontend upload/drag/paste + status chips; strict blocking when model has no vision or
  cache mode.
- **LLM reliability policy**: strict no-fallback on configured-LLM failures (model error
  surfaced), cache fallback only for matched cached examples; Ark/Doubao `thinking:
  {"type":"disabled"}` default; `LLM_MAX_TOKENS` 4096; QA-gate feedback retry for
  geometry/DFM blockers; drawing thickness fallback; `CAD_TIMEOUT_S` 60 s backend / 90 s
  desktop. `backend/tests/test_vision.py` adds 79 tests (preprocessing, probe/caching,
  image pipeline, strict policy, thinking, QA feedback); `test_llm_client.py` grows to 136.
- **WebView2 HTML splash**: WinForms-painted SplashForm removed; `splash.html` web page
  hosted by WebView2 in the same startup window (Law-Firm glass, minimal hints, error
  retry), `AppContext` simplified; preserved fullscreen bridge and robust port retries.
- **Verification**: live Doubao GPU-shroud prompt succeeded (70.3 s, graphics_card_shell,
  QA passed 14/14); frontend mock suite 83/83; 3D suite 35/35.


---

## Round-6 additions (2026-12-30)

- **Native export-to-folder**: new `backend/app/exports.py` + `routes/exports.py`
  (`POST /api/export`, `POST /api/export/file`) write every artifact into the fixed local
  folder `<AIFAB_DATA_DIR>/exports/<task_id>/` (or the exports root) with atomic
  `os.replace`, absolute `path`/`folder` responses, filename validation and a 10 MB content
  cap; `backend/tests/test_exports.py` adds 10 tests. The frontend `ExportButton` posts to
  these endpoints and shows a toast (`已导出：<filename>` + saved path); the desktop
  launcher opens `data\exports` on the `win:open:exports` bridge message. No browser
  download links (`a[download]`, Blob, `window.open`, folder pickers) remain; no model/LLM
  is involved at runtime for exports.
- **UI design system & theme registry**: new shared primitives
  `frontend/src/components/ui/{Modal,ExportButton,Disclosure,IconButton,SwitchRow,OptionCard}`
  reused across settings, drawing preview, CAD/drawing editors, report drawer, image preview,
  chat/record/log exports; new `frontend/src/theme.ts` semantic token registry (Law-Firm
  base palette, light/dark `THEMES`, 4 `ACCENTS`, validated `overrides` for future custom
  themes) mirrored by the single `/* ==== THEME TOKENS ==== */` block in `styles.css`.
- **LLM robustness for complex assemblies** (from exported log `tsk_29614bf843`,
  `生成完整V8发动机`): default `LLM_MAX_TOKENS` 8192; `ChatResult.finish_reason` recorded in
  `llm_response`; truncated replies (`finish_reason="length"` or EOF-style `SyntaxError`)
  escalate `max_tokens` to 8192 then 16384 (`token_budget`, `reason="truncated_reply"`);
  system prompt/retry feedback teach build123d 0.15 pitfalls (`Vector.length`, no
  `rotation_to()`, `Plane(origin=mid, z_dir=d) * Cylinder(...)`, `extrude` in `BuildPart`
  after `BuildSketch`, `BuildSketch.sketch`); the isolated CAD worker installs additive
  `Vector.Length` / `Vector.rotation_to()` aliases; QA-feedback retries are skipped when the
  blocked build used >= 40% of the CAD timeout (`qa_retry_skipped`) and a `best_blocked`
  build is returned if a later retry fails harder; DFM `HOLE_SPACING` now requires axial
  overlap of the two holes (`axial_min`/`axial_max`). New/updated tests in
  `test_llm_client.py`, `test_llm_retry.py`, `test_dfm.py`, `test_cad_runner.py`.
- **Cleanup**: removed 6 unreferenced old `docs/screenshots/*.png` (~2.9 MB); deleted unused
  frontend exports (Blob project download helpers, `reportUrl`/`diagnosticsUrls`/
  `allDiagnosticsExportUrl`/`absoluteUrl`, misc helpers/icons) and ~255 lines (~7 KB) of
  dead/duplicate CSS; trimmed the launcher's embedded fallback splash page to a minimal
  page (real glass splash stays in `splash.html`). `tsc --noUnusedLocals
  --noUnusedParameters` passes; `npm run build` emits `index-DX62LIld.css` 187.53 kB and
  `index-DlSdHZ2Y.js` 1,192.91 kB.
- **Verification**: live Doubao `生成完整V8发动机` succeeded (181.2 s, `source=llm`,
  retries 3, `V8_engine_assembly`, QA 14/14 passed, DXF/SVG/PDF/MBD; exports verified);
  real-backend browser E2E 69/69 (0 console errors); frontend mock 99/99; backend suite
  result in README verification snapshot. AI coding agents (OpenCode) were used to draft
  code and docs for this round; every change was reviewed and verified by the test suites
  and live QA above.

---

## Round-7 additions (2026-12-30)

- **Startup anti-squeeze guard**: `frontend/index.html` now contains a small inline boot
  guard (no external code, no LLM): inside the desktop WebView2 host with
  `innerWidth < 900` it hides `#root` (`html.vp-booting`) while the page still lives in the
  splash-sized window, turns the guard off on the first resize to the main window width
  (after two `requestAnimationFrame`s) and has a 1.5 s fallback so the UI can never stay
  hidden. Plain browsers and direct main-size loads are untouched.
- **Saved LLM model profiles**: new `backend/app/llm/profiles.py`, `llm_models` table in
  `app/storage.py`, profile routes in `app/routes/settings.py`, request schema
  `LLMModelUpdate` + `LLMTestRequest.model_id` in `app/models.py`, and
  `backend/tests/test_llm_models.py` (11 tests). Saving settings auto-remembers the model;
  existing configs are seeded on first settings read; profiles can be activated (one-click
  switch, `cache` -> `auto`), edited (name / Base URL / model / API key; active edits apply
  immediately) and deleted; keys stay in SQLite and views expose only `has_api_key` /
  `api_key_hint`. Contract: `docs/api-contract.md` §16.
- **Settings -> 模型 UI**: `frontend/src/components/LlmSettingsPanel.tsx` gains the
  "已保存的模型" list (使用 / 编辑 / 删除 with inline confirmation, 当前使用 & 编辑中 badges,
  key hints), an edit mode with 配置名称, key-kept-when-blank placeholder, hidden global
  mode radios, 测试连接 using the edited profile's stored key (`model_id`), 取消编辑 /
  保存修改; styles in `styles.css` use the existing theme tokens (light/dark, accent
  presets); types + API client updated (`SavedLlmModel`, `LlmModelUpdate`,
  `updateLlmModel`/`deleteLlmModel`/`activateLlmModel`), new `IconPencil`.
- **Also fixed**: `backend/tests/test_exports.py::test_export_report_json_and_html` no
  longer depends on two report exports landing in the same wall-clock second (compares the
  content with `generated_at` normalised).
- **Verification**: real-backend browser E2E 31/31 (boot guard at 540x300 -> 1440x900,
  fallback timer, plain browser untouched; saved-model save/use/edit/delete/persist, keys
  never rendered; 1000x660 light + dark no overflow), browser suite result & packaged
  desktop E2E recorded in README's verification snapshot. AI coding agents (OpenCode) were
  used to draft this round's code and docs; every change was reviewed and verified by the
  tests and QA above.
