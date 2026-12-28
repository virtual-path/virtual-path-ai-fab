// Typed fetch wrappers for every endpoint in docs/api-contract.md.
import type {
  GenerateRequest,
  GenerateResponse,
  HealthResponse,
  LlmSettingsResponse,
  LlmSettingsUpdate,
  ProcessRequest,
  ProcessResponse,
  ReportResponse,
  SimulateRequest,
  SimulateResponse,
  TaskDeletedResponse,
  TaskDetail,
  TaskListResponse,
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

export function reportUrl(taskId: string, format: 'json' | 'html' = 'json'): string {
  const base = apiUrl(`/api/report/${encodeURIComponent(taskId)}`);
  return format === 'html' ? `${base}?format=html` : base;
}

/** Absolute URL for sharing / copying (uses the current page origin for relative bases). */
export function absoluteUrl(path: string): string {
  const url = apiUrl(path);
  if (/^https?:\/\//i.test(url)) return url;
  try {
    return new URL(url, window.location.origin).toString();
  } catch {
    return url;
  }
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
  if (detail && typeof detail === 'object') return JSON.stringify(detail);
  return '';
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

export const api = {
  /** GET /api/health — short timeout so the status pill reacts quickly. */
  health: (timeoutMs = 5000) => request<HealthResponse>('/api/health', { timeoutMs }),

  /** POST /api/generate — LLM + build123d may take minutes when retries occur. */
  generate: (req: GenerateRequest) =>
    request<GenerateResponse>('/api/generate', { method: 'POST', body: req, timeoutMs: 240000 }),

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
