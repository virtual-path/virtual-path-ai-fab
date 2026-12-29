# AI-Fab API Contract (v0.1, Stage A)

Source of truth for the frontend, the backend, and the docs. Base URL: `/api`
(Vite dev server proxies `/api` and `/files` to `http://localhost:8000`;
in Docker Compose nginx proxies both to `backend:8000`).

All request/response bodies are JSON (UTF-8). Errors use FastAPI's default
shape: `{"detail": "..."}` (or a 422 validation-error object). Generated files
are served read-only under `/files/...`.

## 1. Health

`GET /api/health`

```json
{
  "status": "ok",
  "service": "virtual-path-ai-fab",
  "version": "0.1.0",
  "llm": { "mode": "auto", "configured": false, "base_url": "", "model": "" },
  "sim_url": "http://localhost:8090"
}
```

## 2. Generate CAD — `POST /api/generate`

Request:

```json
{ "prompt": "方形法兰盘，中心孔30mm，四角4个M8安装孔", "task_id": null }
```

`task_id` is optional. When omitted a new task `tsk_<10 hex>` is created and
returned. Passing an existing `task_id` overwrites that task's CAD stage.

Response `200`:

```json
{
  "task_id": "tsk_ab12cd34ef",
  "prompt": "方形法兰盘，中心孔30mm，四角4个M8安装孔",
  "script": "from build123d import *\nPARAMS = {...}\n...",
  "stl_url": "/files/tsk_ab12cd34ef/final/part.stl",
  "step_url": "/files/tsk_ab12cd34ef/final/part.step",
  "drawing_dxf_url": "/files/tsk_ab12cd34ef/final/drawing.dxf",
  "drawing_svg_url": "/files/tsk_ab12cd34ef/final/drawing.svg",
  "drawing_error": null,
  "params": {
    "shape": "square_flange",
    "size_mm": 120.0,
    "thickness_mm": 12.0,
    "center_bore_d_mm": 30.0,
    "corner_hole_count": 4,
    "corner_hole": "M8",
    "corner_hole_d_mm": 8.4,
    "corner_hole_inset_mm": 15.0,
    "outer_corner_radius_mm": 6.0
  },
  "retries": 0,
  "source": "llm",
  "model": "deepseek-chat",
  "metrics": {
    "triangles": 1234,
    "bbox_mm": [120.0, 120.0, 12.0],
    "volume_mm3": 123456.7,
    "stl_bytes": 61704,
    "step_bytes": 54321
  },
  "attempts": [
    { "attempt_no": 1, "source": "llm", "ok": false, "error": "Traceback...", "duration_ms": 900 },
    { "attempt_no": 2, "source": "llm", "ok": true, "error": null, "duration_ms": 1100 }
  ]
}
```

Semantics:

- `retries` = number of corrective retries after the initial LLM attempt
  (`0` when the first script ran; `3` when 1 initial + 3 retries all failed and
  the cached fallback was used).
- `source`: `"llm"` (LLM-generated script that executed successfully) or
  `"fallback"` (one of the cached, pre-written build123d scripts; also used
  when no LLM is configured or `LLM_MODE=cache`, or after retries are exhausted).
- `model`: model name used, or `null` for fallback without an LLM call.
- `metrics.bbox_mm`: `[x, y, z]` bounding-box extents in millimetres.
- `drawing_dxf_url` / `drawing_svg_url`: URLs of the A4 engineering drawing
  (`/files/<task_id>/final/drawing.dxf` / `drawing.svg`), or `null` when the
  drawing could not be produced (see §11).
- `drawing_error`: short error message when drawing export failed; `null` on
  success or when no drawing was attempted. A drawing failure never fails the
  CAD generation (`source`, `stl_url`, `step_url` stay valid).
- `attempts[]`: one entry per try, newest last (max 4 entries = 1 initial + 3
  retries); a final fallback run is appended with `source: "fallback"`.

## 3. Process plan — `POST /api/process`

Request:

```json
{ "params": { "shape": "square_flange", "corner_hole_count": 4, "center_bore_d_mm": 30.0 },
  "task_id": "tsk_ab12cd34ef" }
```

`task_id` is optional; when present the plan is stored on the task.

Response `200`:

```json
{
  "family": "prismatic",
  "family_label": "棱柱件 · 立式加工中心单元",
  "steps": [
    { "op": "mill",    "station": "S1", "name": "Face milling",      "description": "Face the blank and mill the outer contour.",
      "equipment": { "name": "CNC Machining Center", "model_id": "eq.cnc.mill@1.0.0" } },
    { "op": "drill",   "station": "S2", "name": "Drilling",          "description": "Drill 5 hole(s): 1 x Ø30 mm centre bore; 4 x Ø8.4 mm M8 corner holes.",
      "equipment": { "name": "Radial Drilling Machine", "model_id": "eq.drill.radial@1.0.0" } },
    { "op": "deburr",  "station": "S3", "name": "Deburring",         "description": "Deburr all edges and hole rims.",
      "equipment": { "name": "Deburring Bench", "model_id": "eq.deburr.bench@1.0.0" } },
    { "op": "inspect", "station": "S4", "name": "Vision inspection", "description": "Vision inspection gate; NG parts are rejected at S4.",
      "equipment": { "name": "Vision Inspection Station", "model_id": "eq.vision.inspect@1.0.0" } }
  ],
  "summary": "Face milling -> Drilling -> Deburring -> Vision inspection (4 stations)",
  "rules": ["blank geometry -> mill (S1)", "hole features (5) -> drill (S2)", "machined edges -> deburr (S3)", "final quality gate -> inspect (S4, NG scrap rate 8%)"]
}
```

Rules are template-first: features in `params` map deterministically to
operations; the LLM is never required to produce `steps`.

- `family` / `family_label`: process family derived from `params`.
  - `"prismatic"` / `"棱柱件 · 立式加工中心单元"`: flanges, brackets, plates,
    blocks, heat sinks, bearing blocks and anything unknown. Chain:
    `mill` → (`drill` when holes exist) → `deburr` → `inspect`. Without holes
    `drill` is skipped and stations are renumbered (`S1 mill, S2 deburr,
    S3 inspect`).
  - `"rotational"` / `"回转体 · 数控车削单元"`: shapes whose `shape` hints at a
    turned part (`bushing`, `sleeve`, `shaft`, `ring`, `cylinder`, `disc`,
    `disk`, `coupling`, `pin`, or 轴/套/环/柱 in the shape name, excluding
    轴承/bearing blocks) or whose params carry rotational keys
    (`outer_d_mm`, `outer_diameter_mm`, `od_mm`, `shaft_d_mm`, `mid_d_mm`,
    `end_d_mm`, `diameter_mm`, ...). Chain:
    `turn` → (`bore` when a bore/inner diameter exists, else `drill` when other
    holes exist) → `deburr` → `inspect`.
- `steps[].equipment`: `{ "name": <equipment_name>, "model_id": <model_id> }`
  describing the machine/station used by that step (`turn` = CNC Lathe
  `eq.cnc.lathe@1.5.0`, `bore` = CNC Boring Unit `eq.cnc.bore@1.0.0`; the
  existing `mill` / `drill` / `deburr` / `inspect` model ids and cycle-time
  distributions are unchanged).
- Feature detection (`params` → holes) tolerates naming variants: count keys
  such as `corner_hole_count`, `mount_hole_count`, `mounting_holes_count`,
  `hole_num`, `num_mounting_holes`; list values under keys containing `hole`
  (`mounting_holes: [...]`, `holes: [...]` → count = list length); diameter
  keys containing `hole` plus `diameter` / `dia` / `_d` (e.g.
  `mount_hole_diameter_mm`, `mounting_hole_dia`); and thread/spec keys such as
  `mounting_thread` or `mount_hole_spec: "M10"`.

## 4. Simulate — `POST /api/simulate`

Request:

```json
{ "steps": [ /* as returned by /api/process */ ], "workpieces": 10,
  "task_id": "tsk_ab12cd34ef", "seed": 42 }
```

`task_id` is optional (a new task is created if omitted so a report can still
be requested). `seed` defaults to `42`. `workpieces` is 1..100 (default 10).

Response `200`:

```json
{
  "task_id": "tsk_ab12cd34ef",
  "steps": [ /* echoed */ ],
  "kpi": {
    "cycle_time": 86.74,
    "ng_rate": 0.2,
    "bottleneck": "S1",
    "throughput_units": 8,
    "scrap_units": 2,
    "lead_time_s": 444.6,
    "lead_time_p95_s": 767.29,
    "on_time_rate": 1.0,
    "max_utilization": 0.1428,
    "stations": [
      { "station_id": "S1", "utilization": 0.1428, "completed_units": 10, "scrap_units": 0, "oee": 0.1389, "processing_s": 685.56 }
    ]
  },
  "trace": [
    { "t": 0, "type": "shift.change", "entityId": "shift_1", "entityType": "shift", "data": { "state": "on" } },
    { "t": 0, "type": "machine.state", "entityId": "S1", "entityType": "machine", "state": "starved" },
    { "t": 0, "type": "job.arrive", "entityId": "job_1", "entityType": "job", "orderId": "wo_1", "productId": "p_part", "stationId": "S1", "data": { "unit": 1 } },
    { "t": 5.2, "type": "job.start", "entityId": "job_1", "entityType": "job", "orderId": "wo_1", "productId": "p_part", "stationId": "S1", "data": { "visit": 1 } },
    { "t": 70.4, "type": "job.finish", "entityId": "job_1", "entityType": "job", "orderId": "wo_1", "productId": "p_part", "stationId": "S1", "data": { "scrapped": false, "cycleTime": 65.2 } },
    { "t": 335.94, "type": "job.finish", "entityId": "job_4", "entityType": "job", "orderId": "wo_1", "productId": "p_part", "stationId": "S4", "data": { "scrapped": true, "cycleTime": 8.0 } },
    { "t": 753.98, "type": "order.done", "entityId": "wo_1", "entityType": "order", "orderId": "wo_1", "productId": "p_part", "data": { "produced": 8, "scrap": 2 } }
  ],
  "meta": {
    "source": "sim",
    "scenario_id": "scn_aifab_645e0401ac",
    "run_id": "run_03ff78da4f8d1d2b",
    "event_count": 167,
    "seeds": [42],
    "horizon_s": 4800,
    "workpieces": 10,
    "fallback_reason": null
  }
}
```

KPI definitions:

| Field | Definition |
|---|---|
| `cycle_time` | Takt time in seconds: `(last good completion - first good completion) / (throughput_units - 1)` computed from `job.finish` events at the last station; falls back to `lead_time_s / station_count` when fewer than 2 good units finish. |
| `ng_rate` | `scrap_units / (throughput_units + scrap_units)` (0 when nothing was processed). |
| `bottleneck` | Primary bottleneck station id (from sim `kpis[0].bottlenecks[0].stationId`; highest utilisation on fallback). |
| `throughput_units` / `scrap_units` | Good units that finished the last station / units scrapped (NG). |
| `lead_time_s` / `lead_time_p95_s` | Mean / P95 order-to-completion lead time of good units. |
| `on_time_rate` | Fraction of completed orders whose last unit was disposed at or before `dueAt` (1.0 when no order has a due date; the generated scenario sets none). |
| `max_utilization` | Highest station utilisation. |
| `stations[]` | Per-station utilisation, completed/scrap units, OEE, processing seconds. |

`meta.source` is `"sim"` when the real `virtual-path-sim` service answered, or
`"local-fallback"` when a deterministic local trace generator was used
(`meta.fallback_reason` explains why). `meta.scenario_id` is derived from the
step chain (`scn_aifab_<sha1(chain|salt)[:10]>`), not from the task id, so the
sim's deterministic RNG reproduces the same NG pattern for the same chain and
seed (the demo flange chain `S1:mill|S2:drill|S3:deburr|S4:inspect` →
`scn_aifab_645e0401ac`, i.e. 8 good / 2 NG in 10 pieces with seed 42).
`meta.workpieces` echoes the requested order quantity. The `trace` shape is identical in both
cases: `job.arrive`, `job.start`, `job.finish` (`data.scrapped` flags NG),
`machine.state` (`state` in `idle|setup|processing|blocked|starved|down`),
`order.done`, `shift.change`. Events are sorted by `t`.

NG demo comes from `S4 inspect` scrap rate only (no Vision dependency).

## 5. Report — `GET /api/report/{task_id}`

`?format=json` (default) returns:

```json
{
  "task_id": "tsk_ab12cd34ef",
  "generated_at": "2026-12-28T08:00:00+00:00",
  "prompt": "方形法兰盘，中心孔30mm，四角4个M8安装孔",
  "part": { "stl_url": "...", "step_url": "...", "drawing_dxf_url": ".../final/drawing.dxf", "drawing_svg_url": ".../final/drawing.svg", "params": { }, "metrics": { } },
  "generation": { "source": "llm", "retries": 1, "model": "deepseek-chat" },
  "process": { "steps": [ ], "summary": "..." },
  "simulation": {
    "kpi": { },
    "meta": { },
    "trace_event_count": 167,
    "ng_events": [ { "t": 139.4, "job_id": "job_1", "station": "S4" } ]
  },
  "verdict": "FEASIBLE",
  "verdict_label": "可行",
  "findings": ["..."],
  "suggestions": ["..."]
}
```

- `verdict`: `"FEASIBLE"` when a simulation exists and `ng_rate <= 0.15` and
  `throughput_units >= 0.5 * meta.workpieces`; otherwise `"CONDITIONAL"`
  (`verdict_label`: `可行` / `有条件可行`).
- `format=html` returns a standalone printable HTML page (`text/html`).
- `404 {"detail": ...}` for unknown task id; `409 {"detail": ...}` when the
  task is incomplete: it has no CAD generation result yet, or no simulation
  result yet (`detail` names the missing stage).

## 6. LLM settings — `GET /api/settings/llm`, `PUT /api/settings/llm`

The app works with any OpenAI-compatible `/chat/completions` endpoint (OpenAI,
DeepSeek, Zhipu GLM, Moonshot, DashScope, Ollama, vLLM, ...). Users can fill
in their own key/base URL/model. Keys are stored only in the local SQLite DB
(or read from env vars) and are **never returned** by the API.

`GET` response:

```json
{ "mode": "auto", "base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat",
  "has_api_key": true, "api_key_hint": "****abcd", "source": "env", "configured": true }
```

`configured` is `true` when `mode != "cache"`, `base_url` and `model` are set,
and either an API key is present or the endpoint is local (`localhost`,
`127.0.0.1`, `host.docker.internal`).

`PUT` request (all fields optional):

```json
{ "mode": "auto", "base_url": "https://api.deepseek.com/v1", "api_key": "sk-...", "model": "deepseek-chat" }
```

`mode` ∈ `auto | live | cache`.
`auto`: call the LLM when `base_url`, `model` and a key (or a localhost
endpoint) are configured, else use the cached fallback.
`live`: always attempt the LLM first (falls back to cache on failure).
`cache`: never call the LLM.
Send `"api_key": ""` to clear the stored key. Response is the same shape as
`GET`, with `source: "db"`, `"env"` or `"default"`.

## 7. Frontend playback notes

- Station order and labels come from `steps[]` (`station`, `name`, `op`).
- Timeline range is `0 .. max(t)` over `trace`; scrubbing must work both ways.
- Job position derivation from trace:
  - `job.arrive` -> job appears at its first station.
  - `job.start` -> job is being processed at `stationId` (machine lamp blue).
  - `job.finish` with `data.scrapped == false` -> if `stationId` is the last
    step, the job leaves to the finished area; otherwise the job travels from
    the finished station to the next station, arriving when the next
    `job.start` for that job occurs.
  - `job.finish` with `data.scrapped == true` -> NG: job turns red at that
    station and never moves again (S4 inspection rejects it).
  - `machine.state` -> station lamp: `processing` blue, `idle` green,
    `starved` green-ish/yellow, `setup` yellow, `blocked` yellow, `down` red;
    a scrapped `job.finish` at S4 flashes the lamp red briefly.
- Part viewport: load `stl_url` with `STLLoader` + `OrbitControls`, fit camera
  to the bounding box, add grid + lights + simple X/Y/Z size labels.

## 8. Tasks history — `GET /api/tasks`, `GET /api/tasks/{task_id}`, `DELETE /api/tasks/{task_id}`

### `GET /api/tasks?limit=30`

Returns the most recently updated tasks. `limit` is an optional integer in
`1..100` (default `30`); values outside that range (or non-integers) are
rejected with `422`. Ordering is `updated_at` descending, then `id` descending
(deterministic, including ties).

Response `200`:

```json
{
  "tasks": [
    {
      "id": "tsk_ab12cd34ef",
      "prompt": "方形法兰盘，中心孔30mm，四角4个M8安装孔",
      "status": "simulated",
      "created_at": "2026-12-28T10:00:00+00:00",
      "updated_at": "2026-12-28T10:00:09+00:00",
      "has_generate": true,
      "has_process": true,
      "has_simulate": true,
      "workpieces": 10,
      "source": "llm",
      "sim_source": "sim",
      "verdict": "CONDITIONAL",
      "verdict_label": "有条件可行",
      "cycle_time": 86.74,
      "ng_rate": 0.2,
      "bottleneck": "S1",
      "throughput_units": 8,
      "scrap_units": 2
    }
  ]
}
```

Field rules:

- `status`: the task's persisted status (`created`, `generated`, `processed` or
  `simulated`).
- `has_generate` / `has_process` / `has_simulate`: whether that stage payload is
  stored on the task.
- `workpieces`: `simulate.meta.workpieces` when present, else `null`.
- `source`: `generate.source` (`"llm"` or `"fallback"`), or `null`.
- `sim_source`: `simulate.meta.source` (`"sim"` or `"local-fallback"`), or `null`.
- `verdict` / `verdict_label`: computed like the report (`FEASIBLE` / `可行` or
  `CONDITIONAL` / `有条件可行`) when both `generate` and `simulate` exist; else `null`.
- `cycle_time`, `ng_rate`, `bottleneck`, `throughput_units`, `scrap_units`: taken
  from `simulate.kpi`; all `null` when no simulation is stored.
- Tasks without `generate` or `simulate` (including tasks with no stages yet) are
  still listed: the missing fields are `null` and never cause an error.

### `GET /api/tasks/{task_id}`

Response `200` (stage payloads abridged here; the real response returns them in
full):

```json
{
  "id": "tsk_ab12cd34ef",
  "prompt": "方形法兰盘，中心孔30mm，四角4个M8安装孔",
  "status": "simulated",
  "created_at": "2026-12-28T10:00:00+00:00",
  "updated_at": "2026-12-28T10:00:09+00:00",
  "generate": { "task_id": "tsk_ab12cd34ef", "stl_url": "/files/tsk_ab12cd34ef/final/part.stl", "source": "llm" },
  "process": { "steps": [], "summary": "...", "rules": [] },
  "simulate": { "task_id": "tsk_ab12cd34ef", "steps": [], "kpi": {}, "trace": [], "meta": {} },
  "report": { "task_id": "tsk_ab12cd34ef", "verdict": "CONDITIONAL", "verdict_label": "有条件可行", "part": {}, "findings": [], "suggestions": [] }
}
```

- `generate` / `process` / `simulate`: the exact payload stored by the respective
  stage endpoint, or `null` when that stage has not been run.
- `report`: the full `ReportResponse` (same shape as `GET /api/report/{task_id}`)
  when both `generate` and `simulate` are stored, otherwise `null`. This endpoint
  never returns `409`.
- `404 {"detail": "task not found: <task_id>"}` for unknown ids.

### `DELETE /api/tasks/{task_id}`

Deletes the task row and its `attempts` rows in one transaction. No auth (local
app). Generated files under `/files/<task_id>/` are left in place.

Response `200`:

```json
{ "deleted": true, "id": "tsk_ab12cd34ef" }
```

- `404 {"detail": "task not found: <task_id>"}` for unknown ids (including
  deleting the same id twice).

## 9. Project file (`.aifab.json`) — frontend-only, for reference

Export and import happen entirely in the browser (download / file picker);
there is **no backend endpoint** for this. Shape:

```json
{
  "schema": "aifab.project/1.0",
  "exported_at": "2026-12-28T10:05:00+00:00",
  "task_id": "tsk_ab12cd34ef",
  "prompt": "方形法兰盘，中心孔30mm，四角4个M8安装孔",
  "workpieces": 10,
  "seed": 42,
  "generate": null,
  "process": null,
  "simulate": null,
  "report": null
}
```

- `schema`: always `"aifab.project/1.0"`.
- `exported_at`: ISO-8601 timestamp of the export.
- `task_id`: id of the task the project was exported from, or `null` for an
  unsaved/offline project.
- `prompt`, `workpieces`, `seed`: the current UI inputs.
- `generate` / `process` / `simulate` / `report`: the last stage payloads
  (`GenerateResponse | null`, `ProcessResponse | null`, `SimulateResponse | null`,
  `ReportResponse | null`).
- Importing a project restores the task state locally (prompt, inputs, stage
  results, report and playback) without calling the backend.

## 10. Streaming generation — `POST /api/generate/stream`

Same request body and validation as `POST /api/generate`:

```json
{ "prompt": "方形法兰盘，中心孔30mm，四角4个M8安装孔", "task_id": null }
```

Request validation and task setup happen **before** the stream starts, so bad
input still gets a normal JSON response:

- Blank/missing prompt (or any `GenerateRequest` violation): `422` validation
  error object (`application/json`).
- Unknown `task_id`: `404 {"detail": "task not found: <task_id>"}`.
- Existing `task_id`: its prompt is updated and its `process`/`simulate` stages
  are cleared (same as the sync route).
- Omitted `task_id`: a new `tsk_<10 hex>` task is created before the stream
  begins.

Response `200`:

- `Content-Type: text/event-stream; charset=utf-8`
- `Cache-Control: no-cache`
- `X-Accel-Buffering: no`

The generation runs in a background daemon thread; each frame is

```
event: <event-name>\ndata: <compact JSON, UTF-8, non-ASCII kept verbatim>\n\n
```

`data` is a single line of compact JSON (`ensure_ascii=False`, separators
`,` and `:`). Every frame is terminated by an empty line. While the worker is
busy and no event has arrived for 10 seconds the server sends an SSE comment
heartbeat, which clients must ignore:

```
: ping

```

### Events

| `event` | `data` keys | when |
|---|---|---|
| `task` | `task_id: str` | Always the first frame. |
| `stage` | `stage: "understand"`, `status: "start"` | Start of prompt/config understanding. |
| `stage` | `stage`, `status: "done"`, `duration_ms: int` | Understanding finished. |
| `stage` | `stage: "llm"`, `status: "start"`, `attempt: int` | Before each LLM call (`attempt` starts at 1). |
| `stage` | `stage: "llm"`, `status: "done"`, `attempt: int`, `duration_ms: int`, `model: str` | LLM call returned content. |
| `stage` | `stage: "llm"`, `status: "error"`, `attempt: int`, `duration_ms: int`, `error: str` | LLM call raised `LLMError`; `error` is the safe LLM error message (e.g. `LLM HTTP 401: ...`). |
| `llm_delta` | `attempt: int`, `text: str` | Each non-empty piece of `choices[0].delta.content` while an LLM attempt streams. Reasoning fields are never forwarded. |
| `stage` | `stage: "validate"`, `status: "start"`, `attempt: int` | Before the static AST check of the extracted script. |
| `stage` | `stage: "validate"`, `status: "done"`, `attempt: int`, `duration_ms: int` | Static check passed; the sandbox run follows. |
| `stage` | `stage: "validate"`, `status: "error"`, `attempt: int`, `duration_ms: int`, `error: str` | Static check rejected the script (`ScriptRejected`). No `run` stage is emitted for this attempt and the sandbox is not started. |
| `stage` | `stage: "run"`, `status: "start"`, `attempt: int` | Before `run_cad_script` (isolated worker). |
| `stage` | `stage: "run"`, `status: "done"`, `attempt: int`, `duration_ms: int`, `triangles: int\|null` | Sandbox run succeeded. |
| `stage` | `stage: "run"`, `status: "error"`, `attempt: int`, `duration_ms: int`, `error: str` | Sandbox run failed (traceback / timeout / missing output). |
| `attempt` | `attempt_no: int`, `source: "llm"`, `ok: bool`, `error: str\|null`, `duration_ms: int` | After every LLM attempt ends (success or failure). On success this is the last event before `result`. |
| `stage` | `stage: "fallback"`, `status: "start"` | Before running the cached fallback script (no LLM configured, `LLM_MODE=cache`, or all LLM attempts failed). |
| `stage` | `stage: "fallback"`, `status: "done"`, `duration_ms: int`, `triangles: int\|null` | Fallback script ran successfully. |
| `stage` | `stage: "fallback"`, `status: "error"`, `duration_ms: int`, `triangles: int\|null`, `error: str` | Fallback script failed (`error` key only present on error). |
| `attempt` | `attempt_no: int`, `source: "fallback"`, `ok: bool`, `error: str\|null`, `duration_ms: int` | After the fallback run. |
| `result` | same keys as the `POST /api/generate` response: `task_id`, `prompt`, `script`, `stl_url`, `step_url`, `drawing_dxf_url`, `drawing_svg_url`, `drawing_error`, `params`, `retries`, `source`, `model`, `metrics`, `attempts` | Last frame on success. The `generate` stage has already been saved on the task (`status: "generated"`) before this frame is sent. |
| `error` | `detail: str` | Last frame when generation raised (e.g. fallback CAD failed). `detail` is `"CAD generation failed: <reason>"`. Nothing is saved to the task's `generate` stage. |

Notes:

- Event names forwarded from the generator are `stage`, `llm_delta` and
  `attempt`; `task`, `result` and `error` are added by the HTTP endpoint.
- `stage` data always contains `stage` and `status`, plus the extra keys listed
  above for that event (`attempt` is present on every `llm`/`validate`/`run`
  stage; it is omitted on `understand` and `fallback`).
- `attempt` event payloads are identical to the entries in the final
  `attempts[]` array (`attempt_no`, `source`, `ok`, `error`, `duration_ms`).
  For LLM attempts `duration_ms` covers LLM call + validate + run; for the
  fallback it is the fallback script's run time. `attempt.error` for an LLM
  call failure is `"LLM call failed: <message>"` (the `stage` `llm` error
  event carries just `<message>`).
- After a failed attempt 1..N the next `stage` `llm` `start` with
  `attempt = N + 1` follows; a successful attempt ends the LLM loop and goes
  straight to `result` (no `fallback` events). If every attempt fails the
  `fallback` events follow the last `attempt` event.
- `duration_ms` values are integer milliseconds measured with a monotonic
  clock (always `>= 0`). On a `fallback` error, `triangles` is `null`.
- Validation of the request, task creation and clearing of downstream stages
  happen synchronously before the first frame, so a `404`/`422` is never
  delivered as an SSE frame.

### Error handling and disconnects

- Worker exception (for example the fallback CAD script failing, which raises
  `RuntimeError`): the stream ends with

  ```
  event: error
  data: {"detail":"CAD generation failed: fallback CAD script failed: ..."}
  ```

  Because the HTTP `200` and headers were already sent, the error is carried
  in this frame, not in the status code.
- Client disconnect: the server stops producing frames; the worker thread is a
  daemon and may still finish generation in the background (the task can still
  end up `generated`). Clients should simply reconnect/regenerate if needed.

### Example stream

Cache mode (no LLM configured), abridged `result` payload:

```
event: task
data: {"task_id":"tsk_ab12cd34ef"}

event: stage
data: {"stage":"understand","status":"start"}

event: stage
data: {"stage":"understand","status":"done","duration_ms":1}

event: stage
data: {"stage":"fallback","status":"start"}

event: stage
data: {"stage":"fallback","status":"done","duration_ms":4120,"triangles":1234}

event: attempt
data: {"attempt_no":1,"source":"fallback","ok":true,"error":null,"duration_ms":4118}

event: result
data: {"task_id":"tsk_ab12cd34ef","prompt":"方形法兰盘，中心孔30mm，四角4个M8安装孔","script":"from build123d import *\n...","stl_url":"/files/tsk_ab12cd34ef/final/part.stl","step_url":"/files/tsk_ab12cd34ef/final/part.step","drawing_dxf_url":"/files/tsk_ab12cd34ef/final/drawing.dxf","drawing_svg_url":"/files/tsk_ab12cd34ef/final/drawing.svg","drawing_error":null,"params":{},"retries":0,"source":"fallback","model":null,"metrics":{},"attempts":[{"attempt_no":1,"source":"fallback","ok":true,"error":null,"duration_ms":4118}]}
```

LLM mode with one corrective retry (abridged):

```
event: task
data: {"task_id":"tsk_ab12cd34ef"}

event: stage
data: {"stage":"understand","status":"start"}

event: stage
data: {"stage":"understand","status":"done","duration_ms":1}

event: stage
data: {"stage":"llm","status":"start","attempt":1}

event: llm_delta
data: {"attempt":1,"text":"from build123d import *\n"}

event: stage
data: {"stage":"llm","status":"done","attempt":1,"duration_ms":850,"model":"deepseek-chat"}

event: stage
data: {"stage":"validate","status":"start","attempt":1}

event: stage
data: {"stage":"validate","status":"done","attempt":1,"duration_ms":0}

event: stage
data: {"stage":"run","status":"start","attempt":1}

event: stage
data: {"stage":"run","status":"error","attempt":1,"duration_ms":2100,"error":"Traceback ... ZeroDivisionError ..."}

event: attempt
data: {"attempt_no":1,"source":"llm","ok":false,"error":"Traceback ... ZeroDivisionError ...","duration_ms":2960}

event: stage
data: {"stage":"llm","status":"start","attempt":2}

event: llm_delta
data: {"attempt":2,"text":"from build123d import *\n"}

event: stage
data: {"stage":"llm","status":"done","attempt":2,"duration_ms":900,"model":"deepseek-chat"}

event: stage
data: {"stage":"validate","status":"start","attempt":2}

event: stage
data: {"stage":"validate","status":"done","attempt":2,"duration_ms":0}

event: stage
data: {"stage":"run","status":"start","attempt":2}

event: stage
data: {"stage":"run","status":"done","attempt":2,"duration_ms":4300,"triangles":1234}

event: attempt
data: {"attempt_no":2,"source":"llm","ok":true,"error":null,"duration_ms":5210}

event: result
data: {"task_id":"tsk_ab12cd34ef","prompt":"...","script":"...","stl_url":"/files/tsk_ab12cd34ef/final/part.stl","step_url":"/files/tsk_ab12cd34ef/final/part.step","params":{},"retries":1,"source":"llm","model":"deepseek-chat","metrics":{},"attempts":[{"attempt_no":1,"source":"llm","ok":false,"error":"Traceback ... ZeroDivisionError ...","duration_ms":2960},{"attempt_no":2,"source":"llm","ok":true,"error":null,"duration_ms":5210}]}
```

## 11. Engineering drawing export

Every CAD run that produces STL/STEP also exports a 2D engineering drawing
(`POST /api/generate` and `POST /api/generate/stream`; generated by the trusted
`backend/app/cad/drawing.py` inside the CAD worker after the STL/STEP export).

### Files

| File | URL | Notes |
|---|---|---|
| `drawing.dxf` | `/files/<task_id>/final/drawing.dxf` | DXF R2010 (AC1024), model units mm (`$INSUNITS = 4`), opens in AutoCAD / LibreCAD / QCAD / FreeCAD / SolidWorks / Inkscape. |
| `drawing.svg` | `/files/<task_id>/final/drawing.svg` | Clean vector sheet (`width="297mm" height="210mm" viewBox="0 0 297 210"`, white background), UTF-8, opens in browsers / Inkscape / Illustrator. |

The raw worker output stays under `/files/<task_id>/<tag>/drawing.{dxf,svg}`
(next to `part.stl`, `part.step`); successful runs are copied to `final/` and
returned in the generate payload as `drawing_dxf_url` / `drawing_svg_url`.

### Sheet content

- **Sheet**: A4 landscape, 297 × 210 mm, model units mm. Outer trim border at a
  5 mm margin, drawing frame at 10 mm.
- **Views**: four orthographic/axonometric views with one uniform auto-fit
  scale across all views (picked from a nice scale list such as `5:1`, `2:1`,
  `1:1`, `1:2`, `1:2.5`, `1:5`, `1:10`, ...):
  - `FRONT` — look from -Y, up +Z (placed bottom-left; overall width X and
    height Z dimensions);
  - `TOP` — look from +Z, up +Y, placed **above** FRONT aligned in X (overall
    depth Y dimension);
  - `RIGHT` — look from +X, up +Z, placed **right** of FRONT aligned in Z
    (third-angle layout);
  - `ISO` — isometric-style view from direction (1, -1, 0.8), top-right.
  Each view is labelled and clipped to its own cell.
- **Linework**: visible/outline edges solid; hidden edges dashed. Linework is
  computed with build123d 0.15 hidden-line removal (`Shape.drawing_view`, the
  successor of `project_to_viewport`); if HLR fails for a view, that view falls
  back to an orthographic wireframe projection of `part.edges()`.
- **Dimensions**: overall dimensions from the real bounding box
  (`part.bounding_box().size`): X on FRONT (below), Z on FRONT (left), Y on TOP
  (left). Extension lines, dimension line, filled arrow heads and text (one
  decimal, e.g. `120.0`).
- **Title block** (bottom-right): `VIRTUAL PATH AI-FAB · ENGINEERING DRAWING`,
  part name (`params.shape`, fallback `part`), `PROJECTION: THIRD ANGLE`,
  `UNITS: mm`, `SCALE: <auto>`, `SHEET: A4`, `DATE: YYYY-MM-DD`, and the note
  `Generated by virtual-path-ai-fab`.
- **DXF layers**: `OUTLINE` (colour 7, 0.50 mm, continuous), `HIDDEN` (colour
  8, 0.25 mm, dashed linetype `AIFAB_DASHED`), `DIM` (colour 8, 0.18 mm),
  `TEXT` (colour 7, 0.18 mm, style `AIFAB`), `BORDER` (colour 7, 0.50 mm).
  Entities: `LWPOLYLINE` for linework, `LINE` for frame/dimensions, `SOLID`
  for arrow heads, `TEXT` for labels/dimensions/title block.

### Response fields

- `drawing_dxf_url`: `"/files/<task_id>/final/drawing.dxf"` when the drawing
  was produced, else `null`.
- `drawing_svg_url`: `"/files/<task_id>/final/drawing.svg"` when produced, else
  `null`.
- `drawing_error`: `null` on success; a short error string when drawing export
  failed.

The report JSON exposes the same URLs under `report.part.drawing_dxf_url` /
`report.part.drawing_svg_url`, and the HTML report renders a small
`工程图 · Engineering drawing` DXF / SVG link line when they are present.

### Failure semantics

Drawing export is best-effort and never fails the CAD run:

- If the drawing exporter raises (or the drawing module cannot be imported),
  the worker still writes STL/STEP and records `drawing_error` in its result
  JSON (partial `drawing.dxf` / `drawing.svg` files are removed).
- The runner copies only the drawing files that exist; missing files yield
  `drawing_dxf_url: null` / `drawing_svg_url: null` (stale drawing files from an
  earlier run of the same task are removed) and `/api/generate` still returns
  `200` with `source`, `stl_url`, `step_url`, `params`, `metrics`, `attempts`.
- Drawing files are written only inside the worker's output directory, which
  is permitted by the worker audit hook; the drawing module is trusted code
  imported before the sandbox executes the generated script.
