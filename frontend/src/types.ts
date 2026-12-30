// Shared API contract types — mirrors docs/api-contract.md (v0.1, Stage A).

export type LlmMode = 'auto' | 'live' | 'cache';

export interface LlmStatus {
  mode: LlmMode;
  configured: boolean;
  base_url: string;
  model: string;
}

export interface HealthResponse {
  status: string;
  service: string;
  version: string;
  llm: LlmStatus;
  sim_url: string;
}

// --- Generate CAD -----------------------------------------------------------

/** Material actually used for the part (selected, detected from the prompt, or defaulted). */
export interface MaterialInfo {
  id: string;
  name: string;
  category?: string;
  standard?: string;
  density_g_cm3?: number;
  heat_treatment?: string;
  hardness?: string;
  surface_treatment?: string;
  /** How the material was chosen: selected by the user, detected, or defaulted. */
  source?: 'selected' | 'detected' | 'default' | string;
}

export interface GenerateRequest {
  prompt: string;
  task_id?: string | null;
  /** Material id (e.g. "45", "6061"); null / empty lets the backend auto-detect. */
  material?: string | null;
  /** Reference image as a `data:image/(png|jpeg|webp);base64,...` URL (optional). */
  image_data_url?: string | null;
  /** Original reference image file name (optional, display only). */
  image_name?: string | null;
}

/** POST /api/vision/check — probe whether the configured LLM accepts image input (nothing persisted). */
export interface VisionCheckRequest {
  base_url?: string;
  model?: string;
  api_key?: string;
}

export interface VisionCheckResponse {
  /** true = passed a real image-input probe; false = rejected/failed; null = could not verify. */
  supported: boolean | null;
  configured: boolean;
  /** LLM mode at probe time ("auto" | "live" | "cache" | …). */
  mode: string;
  model: string | null;
  /** Human explanation when unsupported / unverifiable. */
  reason: string | null;
  latency_ms: number | null;
  cached?: boolean;
}

/** Metadata of the reference image stored with a generation (optional, newer backends). */
export interface GenerateInputImageMeta {
  name?: string;
  mime?: string;
  width?: number;
  height?: number;
  bytes?: number;
  sha256?: string;
}

export type GenerateSource = 'llm' | 'fallback';

export interface GenerateAttempt {
  attempt_no: number;
  source: string;
  ok: boolean;
  error: string | null;
  duration_ms: number;
}

export interface GenerateMetrics {
  triangles: number;
  bbox_mm: [number, number, number];
  volume_mm3: number;
  stl_bytes: number;
  step_bytes: number;
  /** Estimated part mass in kg (optional; older tasks omit it). */
  mass_kg?: number | null;
}

export interface DrawingQAItem {
  rule_id?: string;
  /** "info" | "warn" | "error" (unknown values are tolerated). */
  severity?: string;
  title?: string;
  message: string;
  suggestion?: string;
  targets?: string[];
}

export interface DrawingQACheck {
  id?: string;
  title?: string;
  /** "pass" | "warn" | "fail" (unknown values are tolerated). */
  status?: string;
  detail?: string;
}

/** QA / inspection gate report attached to a generated engineering drawing (optional). */
export interface DrawingQA {
  /** "passed" | "warnings" | "failed" (unknown values are tolerated). */
  status?: 'passed' | 'warnings' | 'failed' | string;
  drawing_number?: string | null;
  revision?: string | null;
  generated_at?: string | null;
  geometry_sha256?: string | null;
  errors?: string[];
  warnings?: string[];
  /** DFM findings: either a bare list or `{ items, summary }` depending on backend version. */
  dfm?: DrawingQAItem[] | { items?: DrawingQAItem[]; summary?: Record<string, number> } | null;
  checks?: DrawingQACheck[];
  summary?: Record<string, number> | null;
  publishable?: boolean;
}

/** One named view region on the A4 landscape sheet (sheet mm, origin bottom-left). */
export interface DrawingViewInfo {
  id: string;
  label: string;
  /** [x0, y0, x1, y1] in sheet mm with origin at the bottom-left (sheet 297 × 210). */
  cell: [number, number, number, number];
}

/** Editable title block fields of the engineering drawing. */
export interface DrawingTitleBlock {
  part_name?: string;
  drawing_number?: string;
  revision?: string;
  material?: string;
  scale?: string;
  quantity?: number;
  mass_kg?: number | null;
  date?: string;
  projection?: string;
  unit?: string;
  designer?: string;
  reviewer?: string;
  approver?: string;
}

/** Structured editable drawing model returned by newer backends (`drawing_edit`). */
export interface DrawingEditModel {
  title_block: DrawingTitleBlock;
  tech_requirements: string[];
  general_notes: {
    roughness?: string;
    linear_tolerance?: string;
    geometric_tolerance?: string;
  };
  roughness: { id: string; value: string; target?: string; label?: string }[];
  gdt: { id: string; characteristic?: string; tolerance_text?: string; datums?: string[] }[];
  views: DrawingViewInfo[];
}

/** One entry of the revision history maintained by the backend edit endpoint. */
export interface EditHistoryEntry {
  revision: string;
  kind: 'cad' | 'drawing' | string;
  at: string;
  changes?: Record<string, unknown>;
}

/** POST /api/tasks/{task_id}/edit request body. */
export interface EditRequest {
  kind: 'cad' | 'drawing';
  /** kind = "cad": partial PARAMS overrides (rejects shape changes). */
  params?: Record<string, unknown>;
  /** kind = "cad": material id / name override. */
  material?: string;
  /** kind = "cad": full build123d script override (advanced). */
  script?: string;
  /** kind = "drawing": partial drawing edits; omitted sections stay unchanged. */
  drawing?: {
    title_block?: Partial<DrawingTitleBlock>;
    tech_requirements?: string[];
    general_notes?: Record<string, string>;
    roughness?: { id: string; value: string }[];
    gdt?: { id: string; tolerance_text: string }[];
  };
}

export interface GenerateResponse {
  task_id: string;
  prompt: string;
  script: string;
  stl_url: string;
  step_url: string;
  params: Record<string, unknown>;
  retries: number;
  source: GenerateSource | string;
  model: string | null;
  metrics: GenerateMetrics;
  attempts: GenerateAttempt[];
  /** Engineering drawing files served from /files/... (optional, newer backends). */
  drawing_dxf_url?: string | null;
  drawing_svg_url?: string | null;
  /** Set when drawing export failed (or the QA gate blocked publishing). */
  drawing_error?: string | null;
  /** PDF drawing download `/files/<task>/final/drawing.pdf` (optional, newer backends). */
  drawing_pdf_url?: string | null;
  /** QA / inspection report JSON download (optional). */
  drawing_qa_url?: string | null;
  /** Semantic MBD model with PMI JSON download (optional). */
  mbd_url?: string | null;
  /** Structured QA gate result; when blocked, the drawing URLs above may be null. */
  drawing_qa?: DrawingQA | null;
  /** Material resolved for this generation (optional; older backends omit it). */
  material?: MaterialInfo | null;
  /** Short Chinese notes on missing / ambiguous / contradictory specs (empty for fallback runs). */
  assumptions?: string[];
  /** Drawing revision letter ("A", "B", …) bumped by every successful edit (optional; legacy = A). */
  revision?: string;
  /** Revision history recorded by the edit endpoint (optional). */
  edit_history?: EditHistoryEntry[];
  /** Most recent edit entry, or null for the initial revision (optional). */
  edit?: EditHistoryEntry | null;
  /** Named view regions on the drawing sheet (optional; legacy tasks only get 整图). */
  drawing_views?: DrawingViewInfo[];
  /** Structured editable drawing model (optional; legacy tasks cannot edit drawings). */
  drawing_edit?: DrawingEditModel | null;
  /** Stored reference image preview `/files/<task>/final/input.png` (optional). */
  input_image_url?: string | null;
  /** Metadata of the reference image used for this generation (optional). */
  input_image?: GenerateInputImageMeta | null;
}

// --- Process plan -----------------------------------------------------------

export interface ProcessEquipment {
  name?: string;
  model_id?: string;
}

export interface ProcessStep {
  op: string;
  station: string;
  name: string;
  description: string;
  equipment?: ProcessEquipment | null;
}

export interface ProcessRequest {
  params: Record<string, unknown>;
  task_id?: string | null;
}

export interface ProcessResponse {
  steps: ProcessStep[];
  summary: string;
  rules: string[];
  /** Part family driving the route, e.g. "rotational" | "prismatic". */
  family?: string;
  /** Human label, e.g. "回转体 · 数控车削单元". */
  family_label?: string;
}

// --- Simulate ---------------------------------------------------------------

export interface SimulateRequest {
  steps: ProcessStep[];
  workpieces: number;
  task_id?: string | null;
  seed?: number;
}

export type MachineState = 'idle' | 'setup' | 'processing' | 'blocked' | 'starved' | 'down';

export interface TraceEvent {
  t: number;
  type: string;
  entityId: string;
  entityType: string;
  data?: Record<string, unknown> | null;
  state?: string | null;
  stationId?: string | null;
  orderId?: string | null;
  productId?: string | null;
}

export interface StationKpi {
  station_id: string;
  utilization: number;
  completed_units: number;
  scrap_units: number;
  oee: number;
  processing_s: number;
}

export interface Kpi {
  cycle_time: number;
  ng_rate: number;
  bottleneck: string;
  throughput_units: number;
  scrap_units: number;
  lead_time_s: number;
  lead_time_p95_s: number;
  on_time_rate: number;
  max_utilization: number;
  stations: StationKpi[];
}

export type SimSource = 'sim' | 'local-fallback' | (string & {});

export interface SimMeta {
  source: SimSource;
  scenario_id: string;
  run_id: string;
  event_count: number;
  seeds: number[];
  horizon_s: number;
  fallback_reason: string | null;
  /** Workpiece count used for the run (persisted by newer backends). */
  workpieces?: number;
}

export interface SimulateResponse {
  task_id: string;
  steps: ProcessStep[];
  kpi: Kpi;
  trace: TraceEvent[];
  meta: SimMeta;
}

// --- Report -----------------------------------------------------------------

export interface NgEvent {
  t: number;
  job_id: string;
  station: string;
}

export interface ReportResponse {
  task_id: string;
  generated_at: string;
  prompt: string;
  part: {
    stl_url: string;
    step_url: string;
    params: Record<string, unknown>;
    metrics: Partial<GenerateMetrics>;
  };
  generation: { source: string; retries: number; model: string | null };
  process: { steps: ProcessStep[]; summary: string };
  simulation: {
    kpi: Kpi;
    meta: SimMeta;
    trace_event_count: number;
    ng_events: NgEvent[];
  };
  verdict: 'FEASIBLE' | 'CONDITIONAL' | (string & {});
  verdict_label: string;
  findings: string[];
  suggestions: string[];
}

// --- LLM settings -----------------------------------------------------------

export interface SavedLlmModel {
  id: string;
  name: string;
  base_url: string;
  model: string;
  has_api_key: boolean;
  api_key_hint: string | null;
  active: boolean;
  created_at?: string | null;
  updated_at?: string | null;
  last_used_at?: string | null;
}

export interface LlmSettingsResponse {
  mode: LlmMode;
  base_url: string;
  model: string;
  has_api_key: boolean;
  api_key_hint: string | null;
  source: string;
  configured?: boolean;
  /** Saved-model list + active profile id (round 7; present on API responses). */
  active_model_id?: string | null;
  saved_models?: SavedLlmModel[];
}

export interface LlmSettingsUpdate {
  mode?: LlmMode;
  base_url?: string;
  api_key?: string;
  model?: string;
}

/** PUT /api/settings/llm/models/{id} — edit a saved model (omitted api_key keeps the stored key). */
export interface LlmModelUpdate {
  name?: string;
  base_url?: string;
  model?: string;
  api_key?: string;
}

/** GET /api/settings/llm/models. */
export interface LlmModelsResponse {
  models: SavedLlmModel[];
  active_model_id: string | null;
  count: number;
}

/** POST /api/settings/llm/test — probe an endpoint without persisting anything. */
export interface LlmTestRequest {
  base_url?: string;
  model?: string;
  api_key?: string;
  /** Saved profile to probe: its stored endpoint/model/key are used when form fields are empty. */
  model_id?: string;
}

export interface LlmTestResponse {
  ok: boolean;
  model: string | null;
  latency_ms: number | null;
  reply: string | null;
  error: string | null;
}

// --- Task history -----------------------------------------------------------

export type TaskStatus = 'created' | 'generated' | 'processed' | 'simulated' | (string & {});

export interface TaskSummary {
  id: string;
  prompt: string;
  status: TaskStatus;
  created_at: string;
  updated_at: string;
  has_generate: boolean;
  has_process: boolean;
  has_simulate: boolean;
  workpieces: number | null;
  source: 'llm' | 'fallback' | null;
  sim_source: 'sim' | 'local-fallback' | null;
  verdict: 'FEASIBLE' | 'CONDITIONAL' | null;
  verdict_label: string | null;
  cycle_time: number | null;
  ng_rate: number | null;
  bottleneck: string | null;
  throughput_units: number | null;
  scrap_units: number | null;
}

export interface TaskListResponse {
  tasks: TaskSummary[];
}

export interface TaskDetail {
  id: string;
  prompt: string;
  status: TaskStatus;
  created_at: string;
  updated_at: string;
  generate: GenerateResponse | null;
  process: ProcessResponse | null;
  simulate: SimulateResponse | null;
  report: ReportResponse | null;
}

export interface TaskDeletedResponse {
  deleted: boolean;
  id: string;
}


// --- Native exports (POST /api/export, POST /api/export/file) -----------------
// All exports are written by the backend into <data>/exports (no browser
// download, no save dialog); the desktop host opens the folder on request.

export type ExportArtifact =
  | 'drawing.dxf'
  | 'drawing.svg'
  | 'drawing.pdf'
  | 'drawing_qa.json'
  | 'mbd.json'
  | 'report.html'
  | 'report.json'
  | 'ai_log.json'
  | 'ai_log.md'
  | 'ai_log.zip'
  | 'ai_log_all.zip';

export interface ExportRequest {
  task_id?: string | null;
  artifact: ExportArtifact;
}

export interface ExportFileRequest {
  filename: string;
  content: string;
}

export interface ExportResult {
  ok: boolean;
  artifact: string;
  filename: string;
  /** Absolute path of the written file. */
  path: string;
  /** Absolute path of the folder containing the file. */
  folder: string;
  size?: number;
}
