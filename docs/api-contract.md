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
{ "prompt": "方形法兰盘，中心孔30mm，四角4个M8安装孔", "task_id": null, "material": "6061" }
```

- `task_id` is optional. When omitted a new task `tsk_<10 hex>` is created and
  returned. Passing an existing `task_id` overwrites that task's CAD stage.
- `material` is optional (`null`/empty = auto-detect from the prompt, default
  `45钢`). It accepts one of the common machining material ids or names:

| id | name | standard | density (g/cm³) | heat treatment / hardness | surface |
|---|---|---|---|---|---|
| `45` | 45钢 | GB/T 699-2015 | 7.85 | 调质 · 217–255 HBW | 发黑处理（防锈） |
| `40cr` | 40Cr | GB/T 3077-2015 | 7.85 | 调质 · 241–286 HBW | 发黑处理 |
| `q235` | Q235B | GB/T 700-2006 | 7.85 | 不热处理 | 喷漆/防锈 |
| `6061` | 6061-T6 铝合金 | GB/T 3191-2019 | 2.70 | T6 供货（固溶+人工时效） | 阳极氧化（本色或黑色） |
| `7075` | 7075-T6 铝合金 | GB/T 3880.3-2012 | 2.81 | T6 供货 | 阳极氧化/硬质氧化 |
| `304` | 304 不锈钢 | GB/T 1220-2007 | 7.93 | 固溶处理 | 本色/酸洗钝化 |
| `316l` | 316L 不锈钢 | GB/T 1220-2007 | 7.98 | 固溶处理 | 本色/酸洗钝化 |
| `h62` | H62 黄铜 | GB/T 5231-2012 | 8.50 | 退火态 | 本色抛光/镀镍 |
| `qt500` | QT500-7 球墨铸铁 | GB/T 1348-2019 | 7.10 | 去应力退火 · 170–241 HBW | 喷漆/防锈 |
| `20crmnti` | 20CrMnTi | GB/T 3077-2015 | 7.85 | 渗碳淬火 · 58–62 HRC | 发黑/磨削 |

  `selected` always wins over the prompt; explicit grades in the prompt beat
  generic words (`304 不锈钢` → `304`, `铝制散热器` → `6061`, `40Cr 阶梯轴` →
  `40cr`); bare `45` is never matched inside dimensions such as `45mm`.

Response `200` (additive fields since round 2):

```json
{
  "task_id": "tsk_ab12cd34ef",
  "prompt": "方形法兰盘，中心孔30mm，四角4个M8安装孔",
  "script": "from build123d import *\nPARAMS = {...}\n...",
  "stl_url": "/files/tsk_ab12cd34ef/final/part.stl",
  "step_url": "/files/tsk_ab12cd34ef/final/part.step",
  "drawing_dxf_url": "/files/tsk_ab12cd34ef/final/drawing.dxf",
  "drawing_svg_url": "/files/tsk_ab12cd34ef/final/drawing.svg",
  "drawing_pdf_url": "/files/tsk_ab12cd34ef/final/drawing.pdf",
  "drawing_qa_url": "/files/tsk_ab12cd34ef/final/drawing_qa.json",
  "mbd_url": "/files/tsk_ab12cd34ef/final/mbd.json",
  "drawing_error": null,
  "drawing_qa": {
    "status": "warnings",
    "publishable": true,
    "drawing_number": "VP-SQUARE_FLANGE-984E",
    "revision": "A",
    "generated_at": "2026-12-29",
    "geometry_sha256": "<64 hex chars>",
    "errors": [],
    "warnings": ["首条 DFM 警告…（最多 6 条）"],
    "summary": { "pass": 14, "warn": 0, "fail": 0 },
    "dfm": {
      "items": [
        { "rule_id": "DATUM_CLAMPING", "severity": "info", "title": "装夹与加工顺序提示",
          "message": "…", "suggestion": "…", "targets": ["F-PLANE-01"] }
      ],
      "summary": { "error": 0, "warn": 0, "info": 2 }
    },
    "checks": [
      { "id": "MBD-STRUCTURE", "title": "MBD 结构完整性", "status": "pass", "detail": "…" }
    ]
  },
  "material": {
    "id": "45", "name": "45钢", "category": "优质碳素结构钢", "standard": "GB/T 699-2015",
    "density_g_cm3": 7.85, "heat_treatment": "调质处理", "hardness": "HBW 217-255",
    "surface_treatment": "发黑处理（防锈）", "source": "default"
  },
  "assumptions": [],
  "params": {
    "shape": "square_flange",
    "size_mm": 120.0,
    "thickness_mm": 12.0,
    "center_bore_d_mm": 30.0,
    "corner_hole_count": 4,
    "corner_hole": "M8",
    "corner_hole_d_mm": 8.4,
    "corner_hole_inset_mm": 15.0,
    "outer_corner_radius_mm": 6.0,
    "material": "45钢"
  },
  "retries": 0,
  "source": "llm",
  "model": "deepseek-chat",
  "metrics": {
    "triangles": 1234,
    "bbox_mm": [120.0, 120.0, 12.0],
    "volume_mm3": 123456.7,
    "mass_kg": 0.969,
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
- `material`: resolved material spec + `source` (`selected` | `detected` |
  `default`). Never `null`; legacy payloads without it default to 45钢 on read.
- `assumptions`: up to 12 short Chinese sentences taken from
  `PARAMS["assumptions"]` (≤ 300 chars each) — the LLM is instructed to record
  every missing/ambiguous/assumed spec here (e.g. missing outer size, ambiguous
  hole layout, omitted material) instead of silently inventing dimensions.
  Cached fallback runs return `[]`.
- `metrics.bbox_mm`: `[x, y, z]` bounding-box extents from the real solid.
- `metrics.mass_kg`: `round(volume_mm3 × density_g_cm3 / 1e6, 3)` in kg (same
  formula in worker/runner/pipeline), or `null` if volume is unavailable.
- `drawing_dxf_url` / `drawing_svg_url` / `drawing_pdf_url`: URLs of the A4 GB
  engineering drawing (`/files/<task_id>/final/drawing.{dxf,svg,pdf}`), or
  `null` when the drawing was not produced or was blocked by the QA gate (§11).
- `drawing_qa_url` / `mbd_url`: `/files/<task_id>/final/drawing_qa.json` and
  `/files/<task_id>/final/mbd.json` when the MBD/QA pipeline ran (even when the
  QA gate blocked publishing of drawing files), else `null`.
- `drawing_qa`: compact QA summary for the UI (warnings capped at 6, DFM items
  capped at 10 sorted error→warn→info, check `detail` ≤ 200 chars; full report is
  `drawing_qa.json`). `null` for legacy/mocked runs without QA — never a
  synthetic pass. On QA block: `status: "failed"`, `publishable: false`,
  `errors` filled; `drawing_error` starts with `"QA 门禁未通过，已阻止发布："`.
- `drawing_error`: short error message when drawing export/MBD pipeline failed
  or was blocked by QA; `null` on success. A drawing failure never fails the
  CAD generation (`source`, `stl_url`, `step_url`, `params`, `metrics` stay valid).
- `attempts[]`: one entry per LLM try, newest last (max 4 LLM entries = 1
  initial + 3 retries); a final fallback run is appended with `source: "fallback"`.

LLM provider compatibility (see §6): any OpenAI-compatible endpoint; the client
normalizes base URLs (`.../v1` or a full `.../chat/completions`), retries with a
compatibility payload ladder when a provider rejects `max_tokens` /
`temperature` (400/422 only, max 3 variants), parses string/list/legacy
`choices[0].text` content, ignores `reasoning_content` (and reports a clear
"only reasoning_content was returned" error), tolerates SSE keepalives/usage
chunks/multi-line data, and automatically escalates the token budget for the next
attempt when an attempt failed with reasoning-only/empty content
(`min(8192, max(4096, budget×2))`) or was cut off (`finish_reason="length"` / EOF
SyntaxError → `min(16384, max(8192, budget×2))`, `reason="truncated_reply"`, round 6).

### Image-guided generation, vision preflight & strict model-failure policy (round 5, additive)

Request fields (optional):

```json
{
  "prompt": "参考图片中的零件，生成一个 3 风扇显卡外壳",
  "task_id": null,
  "material": null,
  "image_data_url": "data:image/png;base64,iVBORw0KGgo...",
  "image_name": "gpu.png"
}
```

- `image_data_url`: only `data:image/(png|jpeg|webp);base64,...`; original bytes ≤ 8 MB;
  Pillow-verified and normalized to a canonical PNG (EXIF orientation applied, alpha
  flattened on white, max side ≤ 1280 px, decompression-bomb guard); whitespace-only =
  text-only. Invalid input → `422` with a clear Chinese `detail` (no task is created).
- **Vision preflight** (synchronous in both `/api/generate` and `/api/generate/stream`
  before task creation / before SSE starts → normal JSON `422`):
  - `cache` mode → `422` (`按图片生成需要调用支持视觉的 LLM：当前为离线缓存模式，请在「设置 → 模型」切换为自动/实时并配置视觉模型（如 Qwen-VL / GLM-4V / GPT-4o / 豆包视觉）`).
  - incomplete LLM config → `422` (`当前 LLM 未配置完整…`).
  - `POST /api/vision/check` probe result not `supported: true` → `422`
    (`当前模型 <model> 未通过视觉能力检查，无法根据图片生成：<reason>…`).
  - Passed preflight records a `vision_check` trace event.
- **Multimodal request**: the first user message becomes an OpenAI-style content list
  `[{type:"text", …image-inference instructions + prompt + material…}, {type:"image_url", image_url:{url: image_data_url}}]`;
  retries keep this content list + text fix messages. The LLM must infer geometry from the
  image, honour explicit text numbers, and put every inferred/assumed value in
  `PARAMS["assumptions"]`. No cached fallback is allowed for image runs; failures raise
  `按图片生成失败：LLM 多次尝试未能生成可用脚本…未使用离线缓存兜底` (500 / SSE error).
- **Response additions** (sync, SSE `result`, saved payload, edits preserved):
  - `input_image_url`: `"/files/<task_id>/final/input.png"` or `null`.
  - `input_image`: `{name, mime: "image/png", width, height, bytes, sha256}` or `null`.
  - Text-only generations set both `null` and remove a stale `final/input.png`;
    failed image runs keep the reference only in `diagnostics/<task>/input.png`.
- **Strict LLM-failure policy (text-only)**: when `use_llm` is true (auto with configured
  LLM, or live) and all attempts fail (HTTP/auth/quota/timeout/network/empty response/static
  reject/worker failure), **no cached fallback is run**; the API raises/streams
  `模型调用失败，未生成模型：当前模型 <model> 无法完成本次生成（已尝试 N 次）。请检查「设置 → 模型」中的 API Key、余额/配额、Base URL、模型名称与网络，或更换支持所需能力的模型。\n最近错误：<last error>`
  (sync `500 {"detail": "CAD generation failed: …"}`; SSE `event: error`). Config/auth errors
  (`LLM is not configured`, HTTP 401/403/404) fail fast after the first attempt. Cached
  fallback is used only when no LLM was attempted (explicit `cache` mode, or `auto` with
  incomplete config) **and** the prompt matches one of the 6 cached example parts
  (`match_fallback_with_score(prompt) > 0`); unmatched prompts return
  `离线缓存兜底无法匹配当前需求：仅支持 6 个内置示例零件（方形法兰盘、L 型支架、轴套、阶梯轴、铝制散热器、轴承座）…`
  (never silently default to `square_flange`).
- **Reasoning-model handling**: for Volcengine Ark / Doubao endpoints/models
  (`volces.com`, `volcengineapi.com`, `ark.cn`, model contains `doubao`/`seed-`) the client
  sends `"thinking": {"type": "disabled"}` by default (streaming, non-streaming, vision probe
  and connection test); providers rejecting that parameter with 400/422 mentioning
  `thinking` are retried once without it. Default `LLM_MAX_TOKENS` is 8192 (round 6; 4096 in
  round 5): thinking is disabled so the budget is all script output, and complex assemblies
  need >4096 tokens. Truncated replies (`finish_reason="length"` or EOF-style `SyntaxError`)
  escalate `max_tokens` to 8192 then 16384 (`token_budget`, `reason="truncated_reply"`);
  reasoning-only empty-content failures escalate `min(8192, max(4096, budget×2))`. See §15.
  Trace `llm_request` records `thinking: "disabled"|"default"` / `thinking_disabled`.
- **QA-gate feedback retry**: when the CAD solid builds but QA blocks publishing because of a
  geometry/DFM failure marker (`DFM-SEVERITY`, `HOLE_SPACING`, `HOLE_EDGE_DISTANCE`,
  `DEEP_HOLE`, `SLENDERNESS`, `THIN_WALL`, `TOLERANCE_CAPABILITY`), the model receives the
  QA/DFM error details + previous script and the loop consumes a retry to fix the geometry.
  Annotation/template failures (e.g. `THICKNESS-DIM`, title block, callouts) are not sent to
  the LLM (the drawing engine fixes them); on the last attempt a blocked run returns the CAD
  result with `drawing_qa.publishable=false`, `drawing_error` and no drawing URLs so the user
  can still inspect/edit it. Trace records `retry_feedback` with `reason: "qa_gate_blocked"`.
- **Timeouts**: backend default `CAD_TIMEOUT_S` is 60 s (desktop launcher passes 90 s);
  `.env.example` reflects `CAD_TIMEOUT_S=60`, `LLM_MAX_TOKENS=8192`.

### Revision, edit and drawing-view fields (round 3, additive)

Normal generate / SSE `result` / saved task payloads also include:

- `"revision": "A"` — drawing revision letter (Excel-style bump on each
  successful edit: `A → B → … → Z → AA → AB …`).
- `"edit_history": []` — one entry per successful edit:
  `{"revision": "B", "kind": "cad"|"drawing", "at": "<ISO-8601 UTC>", "changes": {...}}`.
- `"edit": null` (or the latest history entry).
- `"drawing_views": [{"id": "main", "label": "主视图", "cell": [x0, y0, x1, y1]}, ...]`
  — the truthful view cells on the A4 sheet in mm (origin bottom-left, 297×210)
  from the drawing manifest (`main`, `section` = `A—A 剖视图`, `left` = `左视图`,
  `iso` = `轴测图`); `[]` when the drawing was blocked/not produced. Used by the
  UI to render per-view crops of the SVG.
- `"drawing_edit": {` compact editable drawing model built from the drawn sheet
  + MBD — `title_block` (`part_name`, `drawing_number`, `revision`, `material`,
  `scale`, `quantity`, `mass_kg`, `date`, `projection: "first_angle"`,
  `unit: "mm"`, `designer`, `reviewer`, `approver`), `tech_requirements`
  (actually drawn lines), `general_notes` (`roughness`, `linear_tolerance`,
  `geometric_tolerance`), `roughness` (`[{id: "R-01", value: "Ra1.6", target, label?}]`),
  `gdt` (`[{id: "T-01", characteristic, tolerance_text, datums}]`), `views`
  (same as `drawing_views`) `}` or `null` when no drawing. The UI editors read
  and patch these fields through §13.

## 3. Process plan — `POST /api/process`

Request:

```json
{ "params": { "shape": "square_flange", "corner_hole_count": 4, "center_bore_d_mm": 30.0 },
  "task_id": "tsk_ab12cd34ef" }
```

`task_id` is optional; when present the plan is stored on the task and the
request is **gated by the CAD + drawing QA requirement**: the task must have
a generate payload with no `drawing_error` and `drawing_qa.publishable == true`.
Otherwise the endpoint returns `409 {"detail": "CAD 与工程图尚未通过 QA 门禁，请先完成建模/工程图修正并通过 QA，再确认是否验证产线回放"}`.
Stateless calls without `task_id` are not gated.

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
When `task_id` is present, the same CAD + drawing QA gate as `/api/process`
applies: a task whose generate payload is missing `drawing_qa`, has
`publishable != true`, or has a non-empty `drawing_error` returns `409` with
the same detail string. Stateless calls without `task_id` stay allowed.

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
  "generated_at": "2026-12-29T08:00:00+00:00",
  "prompt": "方形法兰盘，中心孔30mm，四角4个M8安装孔",
  "part": {
    "stl_url": "...", "step_url": "...",
    "drawing_dxf_url": ".../final/drawing.dxf", "drawing_svg_url": ".../final/drawing.svg",
    "drawing_pdf_url": ".../final/drawing.pdf", "drawing_qa_url": ".../final/drawing_qa.json",
    "mbd_url": ".../final/mbd.json",
    "revision": "A",
    "edit_history_count": 0,
    "input_image_url": null,
    "material": { "id": "45", "name": "45钢", "standard": "GB/T 699-2015", "source": "default" },
    "mass_kg": 0.969,
    "assumptions": [],
    "drawing_qa": {
      "status": "warnings", "publishable": true, "drawing_number": "VP-SQUARE_FLANGE-984E",
      "revision": "A", "generated_at": "2026-12-29", "geometry_sha256": "<64 hex>",
      "summary": { "pass": 14, "warn": 0, "fail": 0 },
      "dfm": { "error": 0, "warn": 0, "info": 2 }, "errors": []
    },
    "params": { }, "metrics": { }
  },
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

- `part.input_image_url` (round 5) carries the reference image link for image-guided
  generations; the HTML report shows a small `参考图` chip when present.
- `part.revision` / `part.edit_history_count` were added in round 3 (latest
  drawing revision and number of successful edits); HTML shows `版本 X` /
  `已编辑 N 次` chips and adds a finding when the part was edited.
- `part.material` / `part.mass_kg` / `part.assumptions` were added in round 2;
  legacy payloads default to 45钢 and derive mass from `volume_mm3`.
- `part.drawing_pdf_url`, `part.drawing_qa_url`, `part.mbd_url` and
  `part.drawing_qa` (compact summary: `status`, `publishable`, `drawing_number`,
  `revision`, `generated_at`, `geometry_sha256`, `summary`, `dfm` counts
  `{error,warn,info}`, `errors[:6]`) are `null` for legacy tasks.
- A finding line is added when QA data exists (`Engineering drawing QA gate
  passed with warnings (...): 14 passed / 0 warning(s) / 0 failed checks; DFM 0
  error / 1 warn / 2 info.`); a blocking suggestion is appended when
  `publishable` is `false`.
- `verdict`: `"FEASIBLE"` when a simulation exists and `ng_rate <= 0.15` and
  `throughput_units >= 0.5 * meta.workpieces`; otherwise `"CONDITIONAL"`
  (`verdict_label`: `可行` / `有条件可行`).
- `format=html` returns a standalone printable HTML page (`text/html`). The
  drawing link line now includes DXF / SVG / PDF / QA 报告 JSON / MBD JSON plus
  a QA status line (图号 · 版本 · SHA-256 · 检查统计 · DFM 统计) when present.
- `404 {"detail": ...}` for unknown task id; `409 {"detail": ...}` when the
  task is incomplete: it has no CAD generation result yet, or no simulation
  result yet (`detail` names the missing stage).

## 6. LLM settings — `GET /api/settings/llm`, `PUT /api/settings/llm`, `POST /api/settings/llm/test`

The app works with any OpenAI-compatible `/chat/completions` endpoint (OpenAI,
DeepSeek incl. reasoning models, Zhipu GLM, Moonshot/Kimi, DashScope/Qwen
compatible mode, SiliconFlow, Doubao/Volcengine Ark, OpenRouter, Ollama, vLLM,
LM Studio, gateways, ...). Users can fill in their own key/base URL/model. Keys
are stored only in the local SQLite DB (or read from env vars) and are **never
returned** by the API (only `has_api_key` + `api_key_hint`), never written to
attempts/traces/logs and never passed to the CAD child process.

`GET` response:

```json
{ "mode": "auto", "base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat",
  "has_api_key": true, "api_key_hint": "****abcd", "source": "env", "configured": true }
```

`configured` is `true` when `mode != "cache"`, `base_url` and `model` are set,
and either an API key is present or the endpoint is local/private (`localhost`,
`127.0.0.1`, `::1`, `host.docker.internal`, `0.0.0.0`, private LAN ranges
`10/8`, `172.16/12`, `192.168/16`, IPv6 ULA/link-local).

Round 7 (additive): `GET`/`PUT` responses also carry `active_model_id` and
`saved_models` (the saved-model profiles, keys never echoed). See §16.

`PUT` request (all fields optional):

```json
{ "mode": "auto", "base_url": "https://api.deepseek.com/v1", "api_key": "sk-...", "model": "deepseek-chat" }
```

`mode` ∈ `auto | live | cache`.
`auto`: call the LLM when `base_url`, `model` and a key (or a local/private
endpoint) are configured, else use the cached fallback.
`live`: always attempt the LLM first (falls back to cache on failure).
`cache`: never call the LLM.
Send `"api_key": ""` to clear the stored key. Response is the same shape as
`GET`, with `source: "db"`, `"env"` or `"default"`.

### `POST /api/settings/llm/test`

Tests connectivity using the saved config and/or unsaved form overrides —
nothing is persisted.

Request (all fields optional; empty/missing = use saved value, empty `api_key`
reuses the saved key):

```json
{ "base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat", "api_key": "sk-..." }
```

Round 7: an optional `"model_id": "llm_ab12cd34ef"` probes that saved model profile
instead — its stored `base_url` / `model` / key are used as the base for the probe
(a keyless profile probes with an empty key, never the active profile's key), and
non-empty form fields still override them. Nothing is persisted or activated.

Response `200` (provider/network errors are returned as `ok: false`, not HTTP errors):

```json
{ "ok": true, "model": "deepseek-chat", "latency_ms": 412, "reply": "OK", "error": null }
```

It sends a tiny non-streaming request (`"Reply with exactly: OK"`, temperature
0, small token budget) through the same compatibility ladder; the API key is
redacted from any error.

### Provider compatibility rules (`backend/app/llm/client.py`)

- **Endpoint URL**: `base_url` may be a host root, `.../v1`, trailing slash, or
  a full `.../chat/completions` endpoint (never double-appended; query string
  preserved). Stored/displayed `base_url` stays as entered (stripped).
- **Payload ladder** (400/422 only when the provider message mentions the
  parameter; never for 401/403/404/429/5xx): (1) `temperature` + `max_tokens`;
  (2) `temperature` + `max_completion_tokens`; (3) `max_completion_tokens` without
  `temperature`; (4) no temperature and no token-limit field. At most 3 retries.
- **Responses**: `message.content` as string or list of text parts, legacy
  `choices[0].text`, 200-level `{error: {...}}` bodies; `reasoning_content` is
  ignored for content (empty-content errors explicitly mention reasoning-only).
- **Streaming**: blank-line-delimited SSE events with multi-line `data:`
  joining, BOM/CRLF, `data:` without space, comments/keepalives, `event: error`,
  JSON error chunks, usage-only chunks with empty `choices`, missing `delta`,
  whole `message.content` fallback, legacy `text`, `[DONE]`, and gateways that
  ignore `stream: true`; non-SSE/non-JSON bodies raise a short redacted error.
- **Token-budget escalation**: when an LLM attempt fails with reasoning-only /
  empty content, the next attempt runs with `max_tokens = min(8192,
  max(4096, budget × 2))`. A truncated reply (`finish_reason == "length"` or an
  EOF-style `SyntaxError`) escalates to `min(16384, max(8192, budget × 2))` instead
  (`token_budget` event with `reason: "truncated_reply"`; persisted for the rest of
  the run; `llm_response` events record `finish_reason`). Default `LLM_MAX_TOKENS`
  is 8192 (round 6).
- All error strings are sanitized (key redacted, body truncated to ~300 chars).

### `POST /api/vision/check`

Request (optional body; same override semantics as `/api/settings/llm/test` — empty fields
fall back to saved config, empty `api_key` reuses the saved key, nothing persisted):

```json
{ "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "model": "qwen-vl-plus", "api_key": "sk-..." }
```

Response `200` (probe failures are reported as `supported: null/false`, not HTTP errors):

```json
{ "supported": true, "configured": true, "mode": "auto", "model": "qwen-vl-plus",
  "reason": null, "latency_ms": 820, "cached": false }
```

- Sends one real multimodal completion through the same OpenAI-compatible client (32×32 pure
  red PNG data URL; prompt `What is the dominant color of this image? Reply with one English
  word.`, `max_tokens=256`, reasoning-only retry with budget 1024). Reply containing `red`
  (case-insensitive) or `红` → `supported: true`; HTTP 400/422 mentioning
  image/vision/multimodal/content/unsupported, or a 200 reply that fails to recognise
  red → `supported: false` with `reason`; auth/rate-limit/5xx/timeout/network → `supported:
  null` with reason (`configured` reflects base_url+model+(key or local endpoint) independent
  of `mode`; mode cache still probes when config is complete).
- In-memory cache TTL 600 s keyed by normalized base_url + model + sha256(api_key);
  only definitive true/false results cached (`cached: true`); `PUT /api/settings/llm`
  clears the cache. API key never appears in responses or reasons.
- The provider request also gets `thinking: {"type":"disabled"}` for Ark/Doubao endpoints
  (see §2 image section).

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
| `result` | same keys as the `POST /api/generate` response (`task_id`, `prompt`, `script`, `stl_url`, `step_url`, `drawing_dxf_url`, `drawing_svg_url`, `drawing_pdf_url`, `drawing_qa_url`, `mbd_url`, `drawing_error`, `drawing_qa`, `material`, `assumptions`, `params`, `retries`, `source`, `model`, `metrics`, `attempts`) | Last frame on success. The `generate` stage has already been saved on the task (`status: "generated"`) before this frame is sent. |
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

## 11. MBD-driven engineering drawing, DFM review and QA gate

Every CAD run that produces STL/STEP also runs the trusted MBD pipeline inside
the CAD worker (`backend/app/cad/{brep_features,mbd,dfm,qa,drawing,pdf_export}.py`),
after the STL/STEP export and before the worker result is written. The LLM only
produces geometry + descriptive `PARAMS`; all PMI and checks are derived
deterministically from the real OpenCASCADE B-rep.

### Pipeline

1. **B-rep feature recognition** (`brep_features.extract_brep_features(part)`):
   planar faces (outward normal/area/centroid/bbox), cylindrical faces merged
   per geometric cylinder → `hole` / `boss` (radius, axis, axial span,
   through/blind via point-in-solid probes), hole groups (`single | grid |
   linear | polar | other`, pitch/PCD/angle step, edge distances, ligament),
   conical/toroidal faces → chamfers/fillets, parallel-plane plate thickness,
   datum candidates A/B/C (A = largest planar face / axis cylinder, B/C =
   perpendicular planes or second axis).
2. **Semantic MBD model** (`mbd.build_mbd`): `traceability` (drawing number
   `VP-<SHAPE>-<SHA4>`, revision `A`, generated date, 3D model SHA-256 of the
   STEP file — the worker pins the STEP header timestamp so identical geometry
   yields byte-identical STEP/hash — task id, origin shape, family, units,
   first-angle projection, mass/volume/bbox), resolved material, normalized
   `features`, and `pmi` (datums bound to features, overall/thickness/hole
   group/hole position dimensions with edge/pitch/PCD locating info, roughness
   per face/group, GD&T frames with datum references, 6 material/family-aware
   technical-requirement notes, general notes, assumptions).
3. **Drawing composer** (`drawing.export_engineering_drawing(..., mbd=mbd, pdf=True)`):
   consumes MBD as the annotation source (hole groups/callouts/locating dims,
   thickness, datums, GD&T, roughness, tech requirements, title block
   identity), keeps the GB first-angle sheet layout, and records a **manifest**
   of what was actually drawn (sheet/scale/projection/frame, views with cells
   and on-sheet geometry, dimensions/roughness/GD&T/datums with real MBD
   targets and sheet-mm anchor coordinates, tech-requirement lines, title-block
   fields, general notes). This manifest feeds the QA gate (it is not shipped
   in responses).
4. **DFM review** (`dfm.review_dfm(mbd)`): items `{rule_id, severity, title,
   message, suggestion, targets}` + summary — `HOLE_EDGE_DISTANCE` (center to
   edge < 1.5D → warn; ligament ≤ 0.5 mm → error), `HOLE_SPACING` (< 2×max(D)
   → warn; gap < 0.5 mm → error; coaxial steps skipped), `DEEP_HOLE` (blind
   depth/D > 6 or through length/D > 8 → warn), `SLENDERNESS` (length/max
   diameter > 8 → warn), `THIN_WALL`, `TOLERANCE_CAPABILITY` (GD&T tolerance
   < 0.01 mm → warn), `MATERIAL_MACHINABILITY` (info) and `DATUM_CLAMPING`
   (info: datum/clamping + machining-sequence hint).
5. **QA gate** (`qa.run_qa_gate(mbd, manifest, artifacts, dfm)`): 14 checks —
   `MBD-STRUCTURE`, `VIEWS-PRESENT`, `OVERALL-DIMS`, `THICKNESS-DIM`,
   `HOLE-CALLOUTS`, `ROUGHNESS-BOUND`, `GDT-BOUND`, `DATUMS-VALID`,
   `TECH-REQUIREMENTS`, `TITLE-BLOCK`, `ARTIFACTS`, `DFM-SEVERITY` (DFM error
   blocks), `MODEL-HASH`, `WEIGHT-CONSISTENCY` (mass = volume × density ±1%).
   Any `fail` → `publishable: false`; DFM warnings/info do not block.
6. **PDF export** (`pdf_export.export_sheet_pdf`): the same sheet primitives
   are rendered to A4 landscape vector PDF with reportlab (Chinese CID font
   `STSong-Light`, Helvetica for ASCII), matching the SVG linework/colours.

### Files

| File | URL | Notes |
|---|---|---|
| `drawing.dxf` | `/files/<task_id>/final/drawing.dxf` | DXF R2010 (AC1024), mm (`$INSUNITS = 4`), layers OUTLINE/HIDDEN/CENTER/DIM/TEXT/BORDER/HATCH, CJK text style. |
| `drawing.svg` | `/files/<task_id>/final/drawing.svg` | Clean vector sheet (`297mm × 210mm`, `viewBox="0 0 297 210"`, white background). Previewed in the drawing modal. |
| `drawing.pdf` | `/files/<task_id>/final/drawing.pdf` | Vector PDF rendered from the same primitives (reportlab + `STSong-Light`). |
| `drawing_qa.json` | `/files/<task_id>/final/drawing_qa.json` | Full QA report: `status`, `checks[14]`, `errors`, `warnings`, `dfm{items,summary}`, `gate{publishable,blocked_reasons}`, `summary{pass,warn,fail}`, `generated_at`. |
| `mbd.json` | `/files/<task_id>/final/mbd.json` | Full semantic MBD model (`mbd_version`, `traceability`, `material`, `features`, `feature_index`, `pmi`). |

Raw attempt output stays under `/files/<task_id>/<tag>/` next to `part.stl`,
`part.step` (plus `material.json`). On a QA block or MBD/drawing crash the
drawing files (`drawing.dxf/svg/pdf`) are **removed and not published**, while
`mbd.json` + `drawing_qa.json` (failed/degraded report) are still published for
diagnosis and traceability.

### Sheet content (GB, first-angle / 第一角画法)

- **Sheet**: A4 landscape 297 × 210 mm, 5 mm trim border, 10 mm drawing frame,
  projection symbol + `第一角画法`, one uniform auto-fit scale label.
- **Views**: 主视图 (plan for prismatic parts / axial elevation for rotational
  parts), 剖视图 A—A (true BRep section with 45° hatching; cutting-plane marks),
  左视图 aligned in Z (end view with concentric circles/PCD for rotational
  parts), 轴测图 (isometric top-right). Linework from OCC hidden-line removal
  (`drawing_view` with fallbacks); hidden edges dashed; centerlines dash-dot.
- **Dimensions & callouts**: overall 长/宽/高 with general tolerance class
  (`GB/T 1804-m`, e.g. `120 ±0.3`), plate/thickness dims, MBD hole-group
  callouts (`4×M8-6H 安装孔`, `Ø30 通孔`, `12×Ø6.8 通孔（分布圆 Ø160）`) with
  locating lines (`孔距 90×90`, `边距 15`, `分度圆 Ø376 均布`, `距左端面 60`),
  stepped-shaft segment lengths/diameters and keyway hints from params, fin
  arrays. B-rep-detected holes are annotated even when `PARAMS` uses unknown
  keys.
- **Surface roughness**: vector GB tick symbols bound to real faces/groups
  (`Ra1.6` journals/bores, `Ra3.2` main faces/hole walls, `Ra6.3` shoulders/
  sides) + top-right `其余 Ra12.5`.
- **GD&T & datums**: vector feature-control frames (coaxiality ◎, circular
  runout ↗, flatness ▱, parallelism ∥, perpendicularity ⊥, position ⌖, ...)
  bound to features/datums (`↗ 0.02 | A-B`, `◎ Ø0.025 | A-B` for rotational;
  `▱ 0.05`, `∥ 0.05 | A`, `⊥ 0.05 | A`, `⌖ Ø0.2 | A | B | C` for prismatic),
  boxed datum letters A/B/C with leaders.
- **技术要求**: 6 numbered Chinese lines adapted to material & family
  (material/standard/heat treatment/hardness, un-noted fillets R2 / chamfers
  C1 / deburr, GB/T 1804-m + GB/T 1184-K, surface treatment, clamping/datum
  rule, cleaning & rust-proof packaging + approximate weight).
- **Title block**: 零件名称 (Chinese name for known shapes + raw shape),
  图号/版本 from MBD traceability, 材料 + standard, 比例, 数量, 重量 (kg),
  单位 mm, 投影 + symbol, 设计/绘图 `Virtual Path AI-Fab`, 审核/批准 `—`, 日期,
  页次 `共 1 张 第 1 张`, footer `AI 生成工程图 · 仅供设计参考`.

### Response fields

- `drawing_dxf_url`, `drawing_svg_url`, `drawing_pdf_url`: `/files/<task_id>/final/drawing.{dxf,svg,pdf}`
  when published, else `null` (including QA-blocked runs).
- `drawing_qa_url`, `mbd_url`: `/files/<task_id>/final/drawing_qa.json` and
  `/files/<task_id>/final/mbd.json` when those files exist (also on QA block).
- `drawing_qa`: compact QA summary (`status`, `publishable`, `drawing_number`,
  `revision`, `generated_at`, `geometry_sha256`, `errors`, `warnings[:6]`,
  `summary{pass,warn,fail}`, `dfm{items[:10],summary}`, `checks[14]` with
  detail ≤ 200 chars) or `null` for legacy runs. Full report: `drawing_qa.json`.
- `drawing_error`: `null` on success; `"QA 门禁未通过，已阻止发布：<errors>"` on a
  QA block; `"MBD/drawing pipeline failed: ..."` on a pipeline crash.

### Failure semantics

Drawing/MBD/QA is best-effort and never fails the CAD run:

- **QA block** (any of the 14 checks fails, DFM error, tampered/missing
  annotations, PDF/DXF artifact failure, weight/hash/title-block mismatch):
  drawing files are deleted, `publishable: false`, `drawing_error` explains the
  block, `drawing_qa` is `failed`, `mbd.json` + `drawing_qa.json` are kept.
- **Pipeline crash** (B-rep/MBD/drawing/PDF exception): drawing files are
  removed, `drawing_error = "MBD/drawing pipeline failed: <Type>: <msg>"`, a
  degraded failed QA report is written when possible, CAD still returns `200`
  with STL/STEP/params/metrics.
- **Runner**: copies only existing files to `final/`, removes stale copies from
  earlier runs of the same task, enriches QA identity fields from `mbd.json`.
- Drawing/MBD modules are trusted code imported before the worker audit hook;
  all writes stay inside the worker output directory.

## 12. AI generation diagnostics export

Every `/api/generate` and `/api/generate/stream` run records a full diagnostic
trace for debugging generation bugs (independent of the SSE stream), stored at
`<data>/diagnostics/<task_id>/trace.jsonl` (one JSON object per line, flushed
immediately). The trace is redacted (API key scrubbed everywhere, endpoint
query secrets masked) and never fails generation if writing fails.

### Endpoints

| Endpoint | Response |
|---|---|
| `GET /api/tasks/{task_id}/diagnostics` | `application/json`, schema `aifab.ai_log.v1`. `?download=1` adds `Content-Disposition: attachment; filename="aifab-ai-log-<task_id>.json"`. |
| `GET /api/tasks/{task_id}/diagnostics/report.md` | `text/markdown; charset=utf-8`, attachment `aifab-ai-log-<task_id>.md` — human-readable report (概要 / 时间线 / 尝试详情 with full raw replies & scripts & tracebacks / LLM 配置已脱敏 / 环境 / 工程图·QA·DFM / 原始事件摘要). |
| `GET /api/tasks/{task_id}/diagnostics/bundle.zip` | `application/zip`, attachment `aifab-ai-log-<task_id>.zip` — `README.txt`, `meta.json`, `diagnostics.json`, `report.md`, `events.jsonl`, `attempts/attempt-NN/{script.py, raw_reply.txt, error.txt, validation_error.txt, messages.json, worker_stdout.txt, worker_stderr.txt}` (non-empty only), `final/{drawing_qa.json, mbd.json, dfm.json}` when present. No STL/STEP/SVG/PDF/DXF binaries. |
| `GET /api/diagnostics/export.zip` | `application/zip`, attachment `aifab-ai-logs-all-<YYYYMMDD>.zip` — most recent 50 tasks under `tasks/<task_id>/…`, plus root `index.json` and `README.txt`. |

Unknown task on the three task endpoints → `404 {"detail": "task not found"}`.
Deleting a task (`DELETE /api/tasks/{task_id}`) also removes its diagnostics
directory.

### `aifab.ai_log.v1` document

Top-level keys: `schema`, `exported_at`, `app` (`name`, `version`, `python`,
`platform`, `build123d`, `reportlab`, `ezdxf`), `task` (`id`, `prompt`,
`status`, `created_at`, `updated_at`, `material_requested`, `has_generate`,
`has_process`, `has_simulate`), `llm` (runtime snapshot: `mode`, `base_url`,
`endpoint`, `model`, `has_api_key`, `api_key_hint`, `source`, `temperature`,
`max_tokens`, `llm_timeout_s`, `llm_max_retries`, `cad_timeout_s`,
`cad_max_script_chars` — no key), `generation` (saved generate payload, full),
`process` (saved process payload or `null`), `simulate_summary` (`kpi` + `meta`
or `null`), `trace_available` (bool), `events[]` (all trace records),
`attempts[]` (merged DB attempts + trace details: `attempt_no`, `source`, `ok`,
`error`, `duration_ms`, `script`, `raw_reply`, `raw_reply_chars`, `messages`,
`validation_error`, `stdout`, `stderr`, `worker_exit_code`, `params`, `metrics`,
`processed`, trace extras such as `model`, `first_token_ms`, `delta_count`,
`partial_content*`, `retry_feedback`, `case_id`), `final` (`source`, `model`,
`retries`, `params`, `metrics`, `material`, `assumptions`, `drawing_dxf_url`,
`drawing_svg_url`, `drawing_pdf_url`, `drawing_error`, `drawing_qa_url`,
`mbd_url`, `drawing_qa`, `mbd`, `dfm`, `script_chars`), `artifacts[]`
(`{name, size}` for `final/` files), `diagnosis` (`likely_cause`, `hints[]` —
heuristics for `llm_not_configured`, `llm_auth_failed`, `llm_not_found`,
`llm_rate_limited`, `llm_timeout`, `llm_response_shape`, `llm_network_error`,
`llm_provider_error`, `llm_bad_request`, `static_reject`, `script_too_long`,
`worker_timeout`, `worker_no_result`, `worker_env_error`, `worker_no_output`,
`centered_kwarg`, `script_syntax_error`, `script_name_error`,
`script_attribute_error`, `script_runtime_error`, `fallback_failed`,
`drawing_qa_failed`, `drawing_failed`, `no_obvious_failure`, `unknown`).

Trace event types (`events[]` / `events.jsonl`; every line has `seq`, `t_ms`,
`ts`, `type`): `run_start` (prompt, material_requested, runtime snapshot),
`stage`, `llm_request` (attempt_no, model, endpoint, **full messages**,
message_chars, stream, max_tokens), `llm_delta` (attempt_no, `text` — every
streamed chunk), `llm_response` (attempt_no, model_returned, duration_ms,
first_token_ms, delta_count, content_chars, **full raw content**), `llm_error`
(full error, partial_content when available), `extract`, `validate`, `cad_run`
(ok, duration_ms, full error ≤ 8000 chars, stdout/stderr ≤ 20000 chars each,
worker_exit_code, params, metrics, drawing/QA/MBD fields), `retry_feedback`
(message sent to the model for the next attempt), `token_budget` (next
attempt_no, `from`, `to`, `reason: "reasoning_only"`), `fallback`,
`run_done`, `run_error`, plus `vision_check` (`supported`, `configured`, `mode`, `model`,
`reason`, `latency_ms`, `cached`) for image preflight. Image data URLs are replaced by
`<image:image/png, N KB>` in traced `llm_request.messages`; diagnostics JSON/Markdown/ZIP
never embed base64 or the raw key. Text-only/mocked LLM calls with strict failure end in
`run_error` without any `fallback` events.

Legacy tasks (no `trace.jsonl`) still work: `trace_available: false`,
attempts reconstructed from the DB `attempts` table + saved generate payload,
`raw_reply`/`messages` are `null`, and the Markdown report notes that the
original stream/replies were not recorded. Regenerating an existing task
starts a fresh trace for the latest generation.

## 13. CAD / drawing editing, revisions and the line-validation gate

### `POST /api/tasks/{task_id}/edit`

Request (`EditRequest`, all fields except `kind` optional):

```json
// kind="cad": parametric PARAMS patch and/or material and/or full script replacement
{ "kind": "cad", "params": { "size_mm": 160.0 }, "material": "6061" }
{ "kind": "cad", "script": "from build123d import *\nPARAMS = {...}\n..." }

// kind="drawing": annotation/title-block overrides only (geometry unchanged)
{ "kind": "drawing", "drawing": {
    "title_block": { "part_name": "电机安装底板", "designer": "张工", "reviewer": "李工",
                     "approver": "王工", "quantity": 2, "date": "2026-12-30" },
    "tech_requirements": ["材料：6061-T6 铝合金（GB/T 3191-2019）；…", "…", "…", "…"],
    "general_notes": { "roughness": "其余 Ra6.3", "linear_tolerance": "GB/T 1804-m",
                       "geometric_tolerance": "GB/T 1184-K" },
    "roughness": [ { "id": "R-01", "value": "Ra1.6" } ],
    "gdt": [ { "id": "T-01", "tolerance_text": "0.02" } ]
} }
```

Response `200`: a complete updated generate payload (all §2 / §11 fields,
`drawing_dxf_url`, `drawing_svg_url`, `drawing_pdf_url`, `drawing_qa_url`,
`mbd_url`, compact `drawing_qa`, `material`, `assumptions`, `metrics`,
`attempts`, plus `revision`, `edit`, `edit_history`, `drawing_views`,
`drawing_edit`) and an appended attempt `{"source": "edit", "ok": true, ...}`.
`source` / `model` / `retries` stay those of the underlying script.

#### `kind="cad"`

- **`params`**: partial patch of *existing top-level keys* of the script's
  literal `PARAMS = {...}` dict. The server rewrites only that dict literal via
  AST source surgery (UTF-8 byte offsets, Python literals incl. `True/False/None`,
  rest of the script preserved); unknown keys, `shape` edits, non-JSON values
  (`NaN`/`Inf`), nested params+script or empty changes → `422`. If `PARAMS` is
  not a literal dict → `422` (`请使用脚本编辑`).
- **`material`**: material id/name/alias (`45`, `6061`, …); empty string
  re-detects from the prompt. Resolution: `material` field → `params.material`
  → prompt; the resolved name is written into `PARAMS["material"]` and used for
  MBD/drawing/QA/mass. Source of material in the response is resolved again
  (`selected`/`detected`/`default`).
- **`script`**: full replacement build123d script (advanced code edit); runs the
  static AST whitelist first and then the sandbox; `params`/`material`/`shape`
  from the new script drive MBD/drawing/QA.
- Each CAD edit re-runs the full sandbox pipeline (STL/STEP + MBD/PMI + GB
  drawing + PDF + DFM + QA gate) and bumps the revision. CAD edits regenerate
  drawing customizations from defaults (custom title/tech/annotations are not
  carried across geometry edits).
- `edit.changes` summary: `{"params_changed": {"size_mm": [120.0, 160.0]}, "material": ["45钢", "6061-T6 铝合金"], "script_edited": false}`.

#### `kind="drawing"`

- Geometry, material, STL/STEP bytes, geometry SHA-256 and drawing number stay
  identical; only drawing metadata/annotations change and the drawing, PDF, MBD
  and QA report are re-exported from the same part.
- Override schema (validated against the task's current `drawing_edit`):
  - `title_block`: only `part_name`, `designer`, `reviewer`, `approver`
    (non-empty strings ≤ 60), `quantity` (int 1..999), `date` (`YYYY-MM-DD`,
    real date ≥ 2000 and ≤ today; also updates MBD `traceability.generated_at`).
    `drawing_number`, `material`, `scale`, `mass`, `revision`, `projection`,
    `unit` are read-only.
  - `tech_requirements`: 1..10 non-empty lines ≤ 300 chars replacing
    `mbd.pmi.notes`. The QA check requires ≥ 4 lines including the material
    name, `GB/T 1804`, `GB/T 1184`, and `去毛刺` or `不得有划伤`; otherwise the
    edit is rejected by the QA gate.
  - `general_notes`: keys `roughness` (`其余 Ra…`), `linear_tolerance`,
    `geometric_tolerance` (non-empty ≤ 60).
  - `roughness`: `[{id, value}]` matched to `drawing_edit.roughness` ids
    (`R-01…`); values limited to `Ra0.4, Ra0.8, Ra1.6, Ra3.2, Ra6.3, Ra12.5, Ra25`.
  - `gdt`: `[{id, tolerance_text}]` matched to `drawing_edit.gdt` ids (`T-01…`);
    format positive number ≥ 0.001 (`0.05`) or `Ø<positive>` for
    `position`/`concentricity` (`Ø0.2`).
- The request patch is merged onto the current drawing overrides, so repeated
  drawing edits accumulate. A new revision is assigned and `edit.changes`
  lists only actual differences (`{"title_block": {"designer": ["Virtual Path AI-Fab", "张工"]}, "tech_requirements_changed": true, "general_notes": {...}, "roughness": {"R-01": ["Ra3.2", "Ra1.6"]}, "gdt": {...}}`).

#### Transactional semantics & errors

- Every edit runs into a fresh attempt directory (`files/<task>/e<n>/`) with
  `publish=False`; only when the worker succeeds, the QA gate is `publishable`
  and all artifacts exist are they copied into `final/` and the task's generate
  payload updated (revision/history bumped, prompt unchanged, `process` and
  `simulate` stages cleared). Any failure removes the attempt dir and leaves
  the previous `final/` artifacts, task payload and revision untouched.
- Errors: `404 {"detail": "task not found"}`; `409 {"detail": "任务还没有可编辑的 CAD 结果"}` when
  the task has no generate payload/script; `422 {"detail": "<Chinese message>"}`
  for validation/static rejects/CAD errors/QA gate failures (e.g.
  `工程图 QA 门禁未通过，编辑未生效：HOLE-CALLOUTS…`, or
  `脚本校验未通过（ScriptRejected）：…`); Pydantic request shape errors use
  FastAPI's standard 422 `detail` list.
- After an edit, old `process`/`simulate` results are cleared and the line
  validation gate must be passed again (re-confirm line playback).
- Round-5 image fields (`input_image_url`, `input_image`) are preserved across CAD/drawing
  edits; `final/input.png` is left untouched by edits and removed only by a new text-only
  generation of the same task.

### Line-validation gate (CAD + drawing must satisfy requirements)

- `POST /api/process` and `POST /api/simulate` with a `task_id` require the
  task's generate payload to have `drawing_error` empty/null and
  `drawing_qa.publishable == true` (all 14 QA checks + DFM severity/media
  artifacts passed). Otherwise → `409 {"detail": "CAD 与工程图尚未通过 QA 门禁，请先完成建模/工程图修正并通过 QA，再确认是否验证产线回放"}`.
  Tasks without a generate payload or without `drawing_qa` (legacy) also 409.
- The user explicitly confirms “是否验证产线回放” in the UI after generation:
  `一键演示` stops after CAD + drawing QA; the choice card (“验证产线回放” /
  “暂不验证” / “编辑参数” / “编辑图纸”) drives whether `/api/process` →
  `/api/simulate` → report and line playback run. Stateless API calls without
  `task_id` remain allowed.

## 14. Native export-to-folder API (round 6)

The desktop/app UI no longer uses browser downloads or folder pickers. Export actions call these
endpoints; the backend writes files into a fixed local folder and returns absolute paths.

### `POST /api/export`

```json
{ "task_id": "tsk_ab12cd34ef", "artifact": "drawing.dxf" }
```

`artifact` is one of `drawing.dxf`, `drawing.svg`, `drawing.pdf`, `drawing_qa.json`, `mbd.json`,
`report.html`, `report.json`, `ai_log.json`, `ai_log.md`, `ai_log.zip`, `ai_log_all.zip`.
`task_id` is required for task artifacts (`422` `导出 <artifact> 需要提供 task_id`); for
`ai_log_all.zip` it is ignored.

Response `200`:

```json
{ "ok": true, "artifact": "drawing.dxf", "filename": "drawing.dxf",
  "path": "C:\\...\\data\\exports\\tsk_ab12cd34ef\\drawing.dxf",
  "folder": "C:\\...\\data\\exports\\tsk_ab12cd34ef", "size": 96117 }
```

- Task artifacts are written to `<AIFAB_DATA_DIR>/exports/<task_id>/<filename>` (overwrite,
  atomic replace); `ai_log_all.zip` writes `<exports>/ai_log_all_<YYYYMMDD>.zip`; `folder` is
  the absolute directory containing the saved file.
- `drawing.dxf/svg/pdf`: copies `final/<artifact>`; missing/empty or QA-blocked returns `409`
  `{"detail": "该任务没有可导出的工程图（尚未生成或 QA 门禁未通过）"}`.
- `drawing_qa.json` / `mbd.json`: copies `final/<artifact>`; missing returns `409`
  `该任务没有可导出的 <artifact> 文件`.
- `report.html` / `report.json`: `build_report(task)` / `render_report_html(report)`; incomplete
  task (no generate or no simulate) returns `409` with the `ReportIncomplete` message.
- `ai_log.json` / `ai_log.md` / `ai_log.zip`: generated via the §12 diagnostics functions
  (redaction / no raw base64 preserved); `ai_log_all.zip` returns the all-tasks bundle.
- Unknown task returns `404 {"detail":"task not found"}`; invalid artifact returns Pydantic `422`;
  path traversal / unknown ids are checked before any filesystem path is built; nothing is
  written outside `<data>/exports`.

### `POST /api/export/file`

```json
{ "filename": "virtual-path-project-20261230.aifab.json", "content": "{...}" }
```

Writes UTF-8 `content` (max 10,000,000 characters) to `<data>/exports/<filename>` and returns the
same response shape with `"artifact": "file"` and normalized `filename`. Filename validation
returns `422 {"detail": "文件名非法：…"}` for empty/blank, >120 chars, `..`, `/`, `\`,
Windows-invalid characters `<>:"|?*`, control characters, trailing dot/space, or reserved
device names (`CON`, `PRN`, `AUX`, `NUL`, `COM1-9`, `LPT1-9`). Unicode filenames are allowed.

The desktop launcher handles the `win:open:exports` bridge message by opening
`<package>/data/exports` in Explorer; exports are not served over `/files` or any GET route.
Existing `GET /api/report/{id}` and `/api/tasks/{id}/diagnostics*` remain for backward
compatibility.

## 15. Round-6 LLM robustness, DFM and QA notes (additive)

### Completion budget, truncation and finish_reason

- `LLM_MAX_TOKENS` default is now **8192** (round 5 was 4096): Ark/Doubao thinking is
  disabled, so the completion budget is entirely script output, and complex assemblies
  (e.g. a V8 engine, ~9,000 chars of Python) exceeded 4096 tokens.
- `ChatResult` carries `finish_reason` from the provider (`stop`, `length`, ...). Every
  `llm_response` trace event records `finish_reason`.
- When an attempt fails with a truncated reply — `finish_reason == "length"` or an
  EOF-style `SyntaxError` (`'(' was never closed`, `unterminated ...`,
  `expected an indented block ...`) when a gateway omits the stop reason — the next attempt
  gets a larger completion budget: `min(16384, max(8192, budget x 2))`, persisted for the
  rest of the run. Recorded as a `token_budget` trace event with
  `{"from", "to", "attempt_no", "reason": "truncated_reply"}`. Reasoning-only empty-content
  failures keep their original escalation (`min(8192, max(4096, budget x 2))`,
  `reason: "reasoning_only"`).
- Retry feedback (`_fix_message`) and the system prompt now teach the build123d 0.15 pitfalls
  seen in real failed runs: `Vector.length` is lowercase (no `.Length`), there is no
  `Vector.rotation_to()` (use `Plane(origin=mid, z_dir=d) * Cylinder(...)`), `extrude(...)`
  belongs to `BuildPart` (call it after the `BuildSketch` block, never inside it), and
  `BuildSketch` exposes `.sketch` (no `.part`).
- Worker compatibility aliases (additive, isolated worker process, script text is never
  rewritten): `Vector.Length` -> `Vector.length` and `Vector.rotation_to(other)` -> the
  shortest-arc `Rotation` pointing local +Z at `other`.

### QA-feedback retry guard and best blocked build recovery

- QA-feedback retries re-run the whole CAD worker. When the blocked build already consumed
  >= 40% of the CAD timeout (`max(15 s, 0.4 x cad_timeout_s)`; 36 s with the desktop's 90 s,
  24 s with the 60 s default), the retry is skipped and the blocked build is returned
  gracefully (`drawing_qa.publishable=false`, `drawing_error`, `mbd_url`, no drawing URLs).
  Trace: `qa_retry_skipped` `{attempt_no, reason: "build_too_slow", build_ms, cad_timeout_ms}`.
- If a QA-feedback retry is attempted and every later attempt fails harder (e.g. CAD
  timeout / syntax error), the earlier built QA-blocked build is returned as the same
  graceful blocked result instead of raising `模型调用失败，未生成模型`; its attempts entry
  is marked `ok: true` and `retries = attempts - 1`.

### DFM HOLE_SPACING axial-overlap fix

- `HOLE_SPACING` now only compares parallel holes whose axial extents
  (`axial_min`/`axial_max` along each hole's own axis from `axis_point`) overlap. Coaxial
  holes and holes drilled at different axial stations (e.g. the front and rear cover holes
  of a V8 engine sitting on nearly the same line) are ignored, eliminating false-positive
  `DFM-SEVERITY: HOLE_SPACING` blocks. Missing extents keep the previous conservative
  axis-only behaviour. Tests: `backend/tests/test_dfm.py`
  (`test_hole_spacing_ignores_parallel_holes_at_different_axial_stations`,
  `test_axial_overlap_helper_handles_opposite_axis_directions`).

## 16. Saved LLM model profiles (round 7, additive)

Every configuration saved through `PUT /api/settings/llm` is remembered as a saved model
profile, so the user can switch back to a previously used model with one click and edit
(name / Base URL / model / API key) or delete it. The effective configuration still lives
in `settings` (`llm_mode`, `llm_base_url`, `llm_model`, `llm_api_key`,
`llm_active_model_id`); profiles live in the `llm_models` table
(`id, name, base_url, model, api_key, created_at, updated_at, last_used_at`).

### `GET /api/settings/llm` — extended view (never includes keys)

```json
{ "mode": "auto", "base_url": "https://ark.cn-beijing.volces.com/api/plan/v3",
  "model": "doubao-seed-2.2-turbo", "has_api_key": true, "api_key_hint": "****1168",
  "source": "db", "configured": true, "active_model_id": "llm_ab12cd34ef",
  "saved_models": [
    { "id": "llm_ab12cd34ef", "name": "豆包 Doubao · doubao-seed-2.2-turbo",
      "base_url": "https://ark.cn-beijing.volces.com/api/plan/v3",
      "model": "doubao-seed-2.2-turbo", "has_api_key": true, "api_key_hint": "****1168",
      "active": true, "created_at": "…", "updated_at": "…", "last_used_at": "…" }
  ] }
```

- Saved cards expose only `has_api_key` and `api_key_hint` (`****` + last 4 chars); the raw
  key is never in any response, trace or log bundle. Cards are ordered most-recently-used
  first.
- Default profile name: `<provider> · <model>` (e.g. `豆包 Doubao · doubao-seed-2.2-turbo`,
  `DeepSeek · deepseek-chat`, `本地模型 · qwen2.5`), editable up to 80 chars.
- **Upgrade seeding**: if no saved models exist yet but the effective config has
  `base_url` + `model` (e.g. the user's existing Doubao settings or env config), the first
  settings read (GET or PUT response path) creates one profile with the current endpoint,
  model and key and marks it active — repeated reads never duplicate it.
- **Auto-save on `PUT /api/settings/llm`**: after applying `mode`/`base_url`/`model`/
  `api_key`, the effective config is matched against saved profiles by endpoint + model
  (the active profile first, otherwise the most recent match): a match is updated to mirror
  the effective key (including clearing it), gets a fresh `last_used_at` and becomes
  active; otherwise a new profile is created with the default name and becomes active.
  An empty endpoint/model clears `active_model_id` but keeps the saved profiles. A mode-only
  PUT keeps the same profile and key.
- `PUT /api/settings/llm/models/{model_id}` (edit) — body
  `{"name"?, "base_url"?, "model"?, "api_key"?}`:
  - only present fields change; `base_url` must start with `http://`/`https://` (trailing
    slash stripped), `model` must be non-empty, `name` is trimmed (empty → default
    `<provider> · <model>` name), `api_key` omitted/`null` keeps the stored key, a
    non-empty string replaces it, `""` clears it.
  - editing the **active** profile immediately syncs `llm_base_url`/`llm_model`/
    `llm_api_key` in the effective settings (and clears the vision-probe cache); editing a
    non-active profile never changes the active configuration.
  - unknown id → `404 {"detail":"saved model not found"}`; validation errors → `422`.
  - response: the full extended settings view (same shape as `GET /api/settings/llm`).
- `POST /api/settings/llm/models/{model_id}/activate` (select) — applies the profile's
  exact `base_url` / `model` / key to the effective settings (an empty profile key is
  written as `""` so it does not inherit an unrelated env key), marks it active, refreshes
  `last_used_at`, switches `mode: "cache"` → `"auto"` (so selecting a model actually uses
  it) while keeping `auto`/`live`, clears the vision-probe cache. `404` unknown id.
- `DELETE /api/settings/llm/models/{model_id}` — removes the profile; if it was active the
  `active_model_id` marker is cleared while the effective settings keep working. `404`
  unknown id; response is the extended settings view.
- `GET /api/settings/llm/models` — `{"models": [...], "active_model_id": "…"|null, "count": n}`
  (seeds/fixes the active marker first, like the settings GET).
- Tests: `backend/tests/test_llm_models.py` (11 tests: fresh install, auto-save, key
  rotation/clearing mirrors, switch/activate + cache→auto, non-active vs active edits,
  validation/404, delete + active clearing, upgrade seeding, test endpoint with a profile
  key, key hygiene).
