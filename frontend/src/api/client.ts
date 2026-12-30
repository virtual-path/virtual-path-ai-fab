// Typed fetch wrappers for every endpoint in docs/api-contract.md.
import type {
  EditRequest,
  ExportFileRequest,
  ExportRequest,
  ExportResult,
  GenerateRequest,
  GenerateResponse,
  HealthResponse,
  LlmModelUpdate,
  LlmSettingsResponse,
  LlmSettingsUpdate,
  LlmTestRequest,
  LlmTestResponse,
  ProcessRequest,
  ProcessResponse,
  ReportResponse,
  SimulateRequest,
  SimulateResponse,
  TaskDeletedResponse,
  TaskDetail,
  TaskListResponse,
  VisionCheckRequest,
  VisionCheckResponse,
} from '../types';

const RAW_BASE = (import.meta.env.VITE_API_BASE ?? '').trim();
/** Same-origin by default; set VITE_API_BASE at build time to hit another host. */
export const API_BASE = RAW_BASE.replace(/\/+$/, '');

export class ApiError extends Error {
  readonly status: number;
  readonly detail: string;
  readonly isNetwork: boolean;
  readonly isTimeout: boolean;

  constructor(
    message: string,
    opts: { status?: number; detail?: string; isNetwork?: boolean; isTimeout?: boolean } = {},
  ) {
    super(message);
    this.name = 'ApiError';
    this.status = opts.status ?? 0;
    this.detail = opts.detail ?? message;
    this.isNetwork = opts.isNetwork ?? false;
    this.isTimeout = opts.isTimeout ?? false;
  }
}

/** Resolve an API path (or absolute URL) against the configured API base. */
export function apiUrl(path: string): string {
  if (/^https?:\/\//i.test(path)) return path;
  const suffix = path.startsWith('/') ? path : `/${path}`;
  return `${API_BASE}${suffix}`;
}

/** Generated artefacts (`stl_url`, `step_url`) are served from `/files/...`. */
export function fileUrl(path: string | null | undefined): string {
  if (!path) return '';
  return apiUrl(path);
}

/** Append a query parameter to an absolute/relative URL (keeps existing query strings). */
export function withQuery(url: string, query: string): string {
  if (!url) return '';
  return `${url}${url.includes('?') ? '&' : '?'}${query}`;
}

/** Drawing revision letter; legacy payloads without `revision` are revision "A". */
export function drawingRevisionOf(src: { revision?: unknown } | null | undefined): string {
  return typeof src?.revision === 'string' && src.revision.trim() ? src.revision.trim() : 'A';
}

/**
 * Cache-busted SVG preview URL for a generation: `/files/.../drawing.svg?rev=B&_=<edit.at>`.
 * Edits rewrite the same drawing.svg path, so the revision + edit timestamp keep
 * inline viewers from showing a stale cached sheet. Returns "" when no SVG exists.
 */
export function drawingSvgUrl(
  src:
    | {
        drawing_svg_url?: unknown;
        revision?: unknown;
        edit?: { at?: unknown } | null;
      }
    | null
    | undefined,
): string {
  const raw = typeof src?.drawing_svg_url === 'string' ? src.drawing_svg_url.trim() : '';
  if (!raw) return '';
  const rev = drawingRevisionOf(src);
  const at = typeof src?.edit?.at === 'string' ? src.edit.at.trim() : '';
  return withQuery(
    apiUrl(raw),
    `rev=${encodeURIComponent(rev)}&_=${encodeURIComponent(at)}`,
  );
}

function describeDetail(detail: unknown): string {
  if (typeof detail === 'string') return detail;
  if (Array.isArray(detail)) {
    return detail
      .map((item) => {
        if (item && typeof item === 'object') {
          const rec = item as { loc?: unknown; msg?: unknown };
          const loc = Array.isArray(rec.loc) ? rec.loc.join('.') : '';
          const msg = typeof rec.msg === 'string' ? rec.msg : JSON.stringify(item);
          return loc ? `${loc}: ${msg}` : msg;
        }
        return String(item);
      })
      .join('；');
  }
  if (detail && typeof detail === 'object') {
    // Structured error payloads: prefer the human message over raw JSON.
    const rec = detail as Record<string, unknown>;
    for (const key of ['detail', 'message', 'msg', 'error', 'reason']) {
      const v = rec[key];
      if (typeof v === 'string' && v.trim()) return v.trim();
      if (v && typeof v === 'object') {
        const nested = describeDetail(v);
        if (nested) return nested;
      }
    }
    try {
      return JSON.stringify(detail);
    } catch {
      return String(detail);
    }
  }
  return detail === null || detail === undefined ? '' : String(detail);
}

interface RequestOptions {
  method?: 'GET' | 'POST' | 'PUT' | 'DELETE';
  body?: unknown;
  timeoutMs?: number;
}

async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const { method = 'GET', body, timeoutMs = 20000 } = options;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);

  let response: Response;
  try {
    response = await fetch(apiUrl(path), {
      method,
      headers: {
        Accept: 'application/json',
        ...(body !== undefined ? { 'Content-Type': 'application/json' } : {}),
      },
      body: body !== undefined ? JSON.stringify(body) : undefined,
      signal: controller.signal,
    });
  } catch (err) {
    if (controller.signal.aborted) {
      throw new ApiError(`请求超时（${Math.round(timeoutMs / 1000)} 秒），请稍后重试`, {
        isTimeout: true,
        detail: `timeout after ${timeoutMs} ms: ${path}`,
      });
    }
    const raw = err instanceof Error ? err.message : String(err);
    throw new ApiError('无法连接后端服务，请确认后端已在 http://localhost:8000 启动', {
      isNetwork: true,
      detail: raw,
    });
  } finally {
    clearTimeout(timer);
  }

  let text = '';
  try {
    text = await response.text();
  } catch (err) {
    const raw = err instanceof Error ? err.message : String(err);
    throw new ApiError('读取后端响应失败，连接可能已中断', { isNetwork: true, detail: raw });
  }

  let payload: unknown = null;
  if (text) {
    try {
      payload = JSON.parse(text);
    } catch {
      payload = text;
    }
  }

  if (!response.ok) {
    let detail = '';
    if (payload && typeof payload === 'object' && 'detail' in payload) {
      detail = describeDetail((payload as { detail: unknown }).detail);
    } else if (typeof payload === 'string') {
      detail = payload.replace(/<[^>]+>/g, ' ').trim().slice(0, 240);
    }
    const message = detail || `请求失败（HTTP ${response.status} ${response.statusText}）`.trim();
    throw new ApiError(message, { status: response.status, detail });
  }

  if (payload === null && text) {
    throw new ApiError('后端返回了无法解析的响应', { status: response.status });
  }
  return payload as T;
}

// --- SSE: POST /api/generate/stream ------------------------------------------

export type GenerateStreamHandler = (event: string, data: unknown) => void;

export interface GenerateStreamOptions {
  onEvent: GenerateStreamHandler;
  signal?: AbortSignal;
}

interface SseFrame {
  event: string;
  data: string;
}

/**
 * Parse one SSE frame (`event:` / `data:` lines, comments ignored). Returns null
 * when the frame carries no data (e.g. a keep-alive comment block).
 */
function parseSseFrame(raw: string): SseFrame | null {
  let event = 'message';
  const dataLines: string[] = [];
  for (const line of raw.split('\n')) {
    if (!line || line.startsWith(':')) continue;
    const idx = line.indexOf(':');
    const field = idx >= 0 ? line.slice(0, idx) : line;
    let value = idx >= 0 ? line.slice(idx + 1) : '';
    if (value.startsWith(' ')) value = value.slice(1);
    if (field === 'event') event = value || 'message';
    else if (field === 'data') dataLines.push(value);
  }
  if (dataLines.length === 0) return null;
  return { event, data: dataLines.join('\n') };
}

function emitSseFrame(frame: SseFrame, onEvent: GenerateStreamHandler): void {
  let payload: unknown = frame.data;
  try {
    payload = JSON.parse(frame.data);
  } catch {
    payload = frame.data;
  }
  onEvent(frame.event, payload);
}

/**
 * POST /api/generate/stream — streams `task` / `stage` / `llm_delta` /
 * `attempt` / `result` / `error` events as text/event-stream. Resolves when
 * the stream closes; throws on non-2xx, network failure or an interrupted body.
 */
async function generateStream(req: GenerateRequest, opts: GenerateStreamOptions): Promise<void> {
  const { onEvent, signal } = opts;
  let response: Response;
  try {
    response = await fetch(apiUrl('/api/generate/stream'), {
      method: 'POST',
      headers: {
        Accept: 'text/event-stream',
        'Content-Type': 'application/json',
      },
      body: JSON.stringify(req),
      signal,
    });
  } catch (err) {
    if (signal?.aborted) {
      throw new ApiError('生成请求已取消', { detail: 'aborted' });
    }
    const raw = err instanceof Error ? err.message : String(err);
    throw new ApiError('无法连接后端服务，请确认后端已在 http://localhost:8000 启动', {
      isNetwork: true,
      detail: raw,
    });
  }

  if (!response.ok) {
    let detail = '';
    try {
      const text = await response.text();
      if (text) {
        try {
          const parsed = JSON.parse(text) as { detail?: unknown };
          detail = describeDetail(parsed && parsed.detail !== undefined ? parsed.detail : text);
        } catch {
          detail = text.replace(/<[^>]+>/g, ' ').trim().slice(0, 240);
        }
      }
    } catch {
      // Body could not be read; fall back to the status line below.
    }
    const message = detail || `请求失败（HTTP ${response.status} ${response.statusText}）`.trim();
    throw new ApiError(message, { status: response.status, detail });
  }

  const body = response.body;
  if (!body) {
    throw new ApiError('后端未返回事件流', { status: response.status });
  }

  const reader = body.getReader();
  const decoder = new TextDecoder('utf-8');
  let buffer = '';

  const drain = (flush: boolean): void => {
    // Normalize CRLF / lone CR so frames can be split on a blank line.
    buffer = buffer.replace(/\r\n/g, '\n').replace(/\r/g, '\n');
    let sep = buffer.indexOf('\n\n');
    while (sep >= 0) {
      const rawFrame = buffer.slice(0, sep);
      buffer = buffer.slice(sep + 2);
      const frame = parseSseFrame(rawFrame);
      if (frame) emitSseFrame(frame, onEvent);
      sep = buffer.indexOf('\n\n');
    }
    if (flush) {
      const tail = buffer.trim();
      buffer = '';
      if (tail) {
        const frame = parseSseFrame(tail);
        if (frame) emitSseFrame(frame, onEvent);
      }
    }
  };

  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      drain(false);
    }
    buffer += decoder.decode();
    drain(true);
  } catch (err) {
    if (signal?.aborted) {
      throw new ApiError('生成请求已取消', { detail: 'aborted' });
    }
    const raw = err instanceof Error ? err.message : String(err);
    throw new ApiError('事件流读取中断', { isNetwork: true, detail: raw });
  } finally {
    try {
      reader.releaseLock();
    } catch {
      // Reader already released.
    }
  }
}

export const api = {
  /** GET /api/health — short timeout so the status pill reacts quickly. */
  health: (timeoutMs = 5000) => request<HealthResponse>('/api/health', { timeoutMs }),

  /** POST /api/generate — LLM + build123d may take minutes when retries occur. */
  generate: (req: GenerateRequest) =>
    request<GenerateResponse>('/api/generate', { method: 'POST', body: req, timeoutMs: 240000 }),

  /** POST /api/generate/stream — SSE variant of `generate` (progress events + result). */
  generateStream: (req: GenerateRequest, opts: GenerateStreamOptions) => generateStream(req, opts),

  /**
   * POST /api/vision/check — probe whether the configured LLM accepts image input.
   * Empty fields fall back to the saved LLM config; nothing is persisted.
   * `supported === null` means the capability could not be verified (reason explains).
   */
  checkVision: (req: VisionCheckRequest = {}, timeoutMs = 20000) =>
    request<VisionCheckResponse>('/api/vision/check', { method: 'POST', body: req, timeoutMs }),

  /**
   * POST /api/export — ask the backend to write a task artifact (drawing, QA,
   * MBD report, AI log …) into `<data>/exports/<task_id>/<filename>`.
   * No browser download / picker is involved. 404/409/422 come back as ApiError.
   */
  exportTaskArtifact: (req: ExportRequest, timeoutMs = 30000) =>
    request<ExportResult>('/api/export', { method: 'POST', body: req, timeoutMs }),

  /**
   * POST /api/export/file — ask the backend to write a client-generated text
   * file (e.g. the `.aifab.json` project) into `<data>/exports/<filename>`.
   */
  exportTextFile: (req: ExportFileRequest, timeoutMs = 30000) =>
    request<ExportResult>('/api/export/file', { method: 'POST', body: req, timeoutMs }),

  /**
   * POST /api/tasks/{task_id}/edit — transactional CAD / drawing edit. Returns a
   * complete refreshed GenerateResponse (new revision, drawing URLs, QA, edit
   * history, …). Validation / CAD / QA failures return 422 and keep the previous
   * revision intact; gate conflicts return 409.
   */
  editTask: (taskId: string, req: EditRequest, timeoutMs = 200000) =>
    request<GenerateResponse>(`/api/tasks/${encodeURIComponent(taskId)}/edit`, {
      method: 'POST',
      body: req,
      timeoutMs,
    }),

  /** POST /api/process — template-first, fast. */
  process: (req: ProcessRequest) =>
    request<ProcessResponse>('/api/process', { method: 'POST', body: req, timeoutMs: 30000 }),

  /** POST /api/simulate — real sim or deterministic local fallback. */
  simulate: (req: SimulateRequest) =>
    request<SimulateResponse>('/api/simulate', { method: 'POST', body: req, timeoutMs: 90000 }),

  /** GET /api/report/{task_id} (JSON). */
  report: (taskId: string) =>
    request<ReportResponse>(`/api/report/${encodeURIComponent(taskId)}`, { timeoutMs: 20000 }),

  /** GET /api/settings/llm. */
  getLlmSettings: (timeoutMs = 8000) =>
    request<LlmSettingsResponse>('/api/settings/llm', { timeoutMs }),

  /** PUT /api/settings/llm. */
  putLlmSettings: (req: LlmSettingsUpdate) =>
    request<LlmSettingsResponse>('/api/settings/llm', { method: 'PUT', body: req, timeoutMs: 12000 }),

  /** PUT /api/settings/llm/models/{id} — edit a saved model (name / base_url / model / api_key). */
  updateLlmModel: (modelId: string, req: LlmModelUpdate) =>
    request<LlmSettingsResponse>(`/api/settings/llm/models/${encodeURIComponent(modelId)}`, {
      method: 'PUT',
      body: req,
      timeoutMs: 12000,
    }),

  /** DELETE /api/settings/llm/models/{id} — delete a saved model (active marker cleared if needed). */
  deleteLlmModel: (modelId: string) =>
    request<LlmSettingsResponse>(`/api/settings/llm/models/${encodeURIComponent(modelId)}`, {
      method: 'DELETE',
      timeoutMs: 12000,
    }),

  /** POST /api/settings/llm/models/{id}/activate — switch the effective config to a saved model. */
  activateLlmModel: (modelId: string) =>
    request<LlmSettingsResponse>(`/api/settings/llm/models/${encodeURIComponent(modelId)}/activate`, {
      method: 'POST',
      timeoutMs: 12000,
    }),

  /** POST /api/settings/llm/test — probe the endpoint (empty fields fall back to saved config; never persists). */
  testLlmSettings: (req: LlmTestRequest, timeoutMs = 35000) =>
    request<LlmTestResponse>('/api/settings/llm/test', { method: 'POST', body: req, timeoutMs }),

  /** GET /api/tasks?limit=30 — newest-updated first. */
  listTasks: (limit = 30, timeoutMs = 8000) => {
    const safe = Math.min(100, Math.max(1, Math.round(Number.isFinite(limit) ? limit : 30)));
    return request<TaskListResponse>(`/api/tasks?limit=${safe}`, { timeoutMs });
  },

  /** GET /api/tasks/{task_id} — full artefacts for one task (404 unknown). */
  getTask: (id: string, timeoutMs = 15000) =>
    request<TaskDetail>(`/api/tasks/${encodeURIComponent(id)}`, { timeoutMs }),

  /** DELETE /api/tasks/{task_id}. */
  deleteTask: (id: string, timeoutMs = 8000) =>
    request<TaskDeletedResponse>(`/api/tasks/${encodeURIComponent(id)}`, {
      method: 'DELETE',
      timeoutMs,
    }),
};
