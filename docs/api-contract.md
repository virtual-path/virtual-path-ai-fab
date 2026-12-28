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
  "steps": [
    { "op": "mill",    "station": "S1", "name": "Face milling",      "description": "Face and contour milling of the blank (120 x 120 x 12 mm)." },
    { "op": "drill",   "station": "S2", "name": "Drilling",          "description": "Drill 5 holes: 1 x Ø30 mm centre bore, 4 x M8 (Ø8.4 mm) corner holes." },
    { "op": "deburr",  "station": "S3", "name": "Deburring",         "description": "Remove burrs from edges and hole rims." },
    { "op": "inspect", "station": "S4", "name": "Vision inspection", "description": "Vision inspection gate; NG parts are rejected at S4." }
  ],
  "summary": "Mill -> Drill -> Deburr -> Vision inspection (4 stations)",
  "rules": ["planar blank -> mill (S1)", "hole features (5) -> drill (S2)", "edges -> deburr (S3)", "final gate -> inspect (S4)"]
}
```

Rules are template-first: features in `params` map deterministically to
operations; the LLM is never required to produce `steps`. Strings in this
example are illustrative — the plan skips `drill` and renumbers stations
(`S1 mill, S2 deburr, S3 inspect`) when `params` has no hole features.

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
  "part": { "stl_url": "...", "step_url": "...", "params": { }, "metrics": { } },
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
