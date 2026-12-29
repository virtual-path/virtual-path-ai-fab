// AI chat transcript model + pure helpers shared by App, ChatPanel and the
// viewport overlay. Stage records are plain data so they can be replayed,
// restored statically from task history, or animated by timed fallbacks.
import { ApiError } from './api/client';
import type {
  GenerateAttempt,
  GenerateResponse,
  ProcessResponse,
  ReportResponse,
  SimulateResponse,
} from './types';

export type ChatStageStatus = 'pending' | 'running' | 'done' | 'error';

export interface ChatStage {
  id: string;
  key: string;
  label: string;
  status: ChatStageStatus;
  attempt?: number;
  durationMs?: number;
  error?: string;
  model?: string;
  triangles?: number | null;
}

export type ChatAssistantKind = 'generate' | 'process' | 'simulate' | 'report';
export type ChatCodeMode = 'none' | 'skeleton' | 'stream' | 'fallback';

export interface ChatUserItem {
  id: string;
  role: 'user';
  at: number;
  text: string;
  workpieces: number | null;
  seed: number | null;
}

export interface ChatAssistantItem {
  id: string;
  role: 'assistant';
  kind: ChatAssistantKind;
  at: number;
  live: boolean;
  startedAt: number;
  elapsedMs?: number;
  stages: ChatStage[];
  codeTail?: string;
  codeMode?: ChatCodeMode;
  error?: string | null;
  errorDetail?: string | null;
  /** Task id known for this generation run (kept on failure so its AI log can be exported). */
  taskId?: string | null;
  gen?: GenerateResponse | null;
  proc?: ProcessResponse | null;
  sim?: SimulateResponse | null;
  report?: ReportResponse | null;
}

export type ChatItem = ChatUserItem | ChatAssistantItem;

/** Result of a pipeline flow: `stale` means the op was superseded by reset/restore. */
export interface FlowOutcome<T> {
  res: T | null;
  errorMsg: string | null;
  stale: boolean;
  /** HTTP status of the failure (e.g. 409 when the backend QA gate rejects process/simulate). */
  errorStatus?: number;
}

/** HTTP status carried by an ApiError, or 0 for network / unknown errors. */
export function errorStatusOf(err: unknown): number {
  return err instanceof ApiError && typeof err.status === 'number' ? err.status : 0;
}

// --- Generate stage timeline -------------------------------------------------

export const GEN_STAGE_KEYS = ['understand', 'llm', 'validate', 'run', 'fallback'] as const;
export type GenStageKey = (typeof GEN_STAGE_KEYS)[number];

export const PROCESS_STEPS = ['解析特征', '匹配工位与节拍', '生成工序链'] as const;
export const SIMULATE_STEPS = ['构建 Scenario v1', '离散事件仿真推演', '汇总 KPI 与轨迹'] as const;
export const REPORT_STEPS = ['汇总阶段结果', '评估可行性与建议'] as const;

const GEN_STAGE_LABELS: Record<GenStageKey, string> = {
  understand: '理解零件需求',
  llm: '大模型编写 build123d 脚本',
  validate: '静态白名单检查',
  run: '沙箱执行并导出 STL / STEP',
  fallback: '缓存脚本兜底',
};

const STAGE_ORDER_INDEX: Record<string, number> = {
  understand: 0,
  llm: 1,
  validate: 2,
  run: 3,
  fallback: 4,
};

export function isGenStageKey(key: string): key is GenStageKey {
  return (GEN_STAGE_KEYS as readonly string[]).includes(key);
}

/** Human label for a generate stage row (unknown keys pass through as-is). */
export function genStageLabel(key: string, attempt: number): string {
  if (!isGenStageKey(key)) return key;
  if (key === 'llm') return `${GEN_STAGE_LABELS.llm} · 尝试 #${Math.max(1, attempt)}`;
  if ((key === 'validate' || key === 'run') && attempt > 1) {
    return `${GEN_STAGE_LABELS[key]} · 尝试 #${attempt}`;
  }
  return GEN_STAGE_LABELS[key];
}

function isAttemptScoped(key: string): boolean {
  return key === 'llm' || key === 'validate' || key === 'run';
}

export function stageEntryId(key: string, attempt: number): string {
  return isAttemptScoped(key) || attempt > 0 ? `${key}:${attempt}` : key;
}

/** Pending skeleton of the five canonical generate stages. */
export function initialGenStages(): ChatStage[] {
  return [
    { id: 'understand', key: 'understand', label: genStageLabel('understand', 0), status: 'pending' },
    { id: 'llm:1', key: 'llm', label: genStageLabel('llm', 1), status: 'pending', attempt: 1 },
    {
      id: 'validate:1',
      key: 'validate',
      label: genStageLabel('validate', 1),
      status: 'pending',
      attempt: 1,
    },
    { id: 'run:1', key: 'run', label: genStageLabel('run', 1), status: 'pending', attempt: 1 },
    { id: 'fallback', key: 'fallback', label: genStageLabel('fallback', 0), status: 'pending' },
  ];
}

/** Pending mini-stage list for process / simulate / report flows. */
export function miniStages(keys: readonly string[]): ChatStage[] {
  return keys.map((k) => ({ id: k, key: k, label: k, status: 'pending' as const }));
}

/**
 * Insert or update one stage row. The list stays in chronological (event
 * arrival) order: new rows are placed at the "frontier" right before the
 * first still-pending canonical placeholder that comes later in the pipeline,
 * so failed attempts stay above the retry that follows them. Pending
 * placeholders of older attempts are dropped when a new attempt starts.
 */
export function upsertStage(
  stages: ChatStage[],
  key: string,
  attempt: number,
  status: ChatStageStatus,
  patch: Partial<ChatStage> = {},
): ChatStage[] {
  const id = stageEntryId(key, attempt);
  let base = stages;
  if (isAttemptScoped(key) && attempt > 1) {
    base = stages.filter(
      (s) => !(s.key === key && s.status === 'pending' && (s.attempt ?? 0) < attempt),
    );
  }
  const idx = base.findIndex((s) => s.id === id);
  if (idx >= 0) {
    const next = base.slice();
    const merged: ChatStage = { ...base[idx], ...patch, status };
    next[idx] = merged;
    return next;
  }
  const entry: ChatStage = {
    ...patch,
    id,
    key,
    label: patch.label ?? genStageLabel(key, attempt),
    status,
  };
  if (attempt > 0) entry.attempt = attempt;

  const myOrder = STAGE_ORDER_INDEX[key];
  if (myOrder !== undefined) {
    const frontier = base.findIndex((s) => {
      if (s.status !== 'pending') return false;
      const ord = STAGE_ORDER_INDEX[s.key];
      return ord !== undefined && ord > myOrder;
    });
    if (frontier >= 0) return [...base.slice(0, frontier), entry, ...base.slice(frontier)];
  }
  return [...base, entry];
}

/** Apply one SSE `stage` payload to a stage list (defensive about bad shapes). */
export function applyGenerateStageEvent(stages: ChatStage[], raw: unknown): ChatStage[] {
  if (!raw || typeof raw !== 'object') return stages;
  const ev = raw as Record<string, unknown>;
  const key = typeof ev.stage === 'string' ? ev.stage : '';
  if (!isGenStageKey(key)) return stages;

  const scoped = isAttemptScoped(key);
  const rawAttempt =
    typeof ev.attempt === 'number' && Number.isFinite(ev.attempt) ? Math.round(ev.attempt) : 1;
  const attempt = scoped ? Math.max(1, rawAttempt) : 0;

  let status: ChatStageStatus;
  if (ev.status === 'error') status = 'error';
  else if (ev.status === 'done') status = 'done';
  else if (ev.status === 'pending') status = 'pending';
  else status = 'running';

  const patch: Partial<ChatStage> = {};
  if (typeof ev.duration_ms === 'number' && Number.isFinite(ev.duration_ms)) {
    patch.durationMs = Math.max(0, ev.duration_ms);
  }
  if (typeof ev.model === 'string' && ev.model.trim()) patch.model = ev.model;
  if (typeof ev.triangles === 'number' && Number.isFinite(ev.triangles)) {
    patch.triangles = ev.triangles;
  }
  if (status === 'error') {
    patch.error = typeof ev.error === 'string' && ev.error.trim() ? ev.error : '阶段执行失败';
  } else {
    // A restarted/retried stage clears any stale error text on that row.
    patch.error = undefined;
  }
  return upsertStage(stages, key, attempt, status, patch);
}

/**
 * Freeze stages when a flow finishes: drop untouched placeholders, close any
 * still-running row, and hide a never-used cache fallback row on LLM success.
 */
export function finalizeStages(
  stages: ChatStage[],
  ok: boolean,
  gen?: GenerateResponse | null,
): ChatStage[] {
  let next = stages.filter((s) => s.status !== 'pending');
  if (gen && gen.source === 'llm') {
    next = next.filter((s) => !(s.key === 'fallback' && s.status === 'running'));
  }
  return next.map((s) => {
    if (s.status !== 'running') return s;
    return { ...s, status: ok ? ('done' as const) : ('error' as const) };
  });
}

// --- Static transcript rebuild (history / imported project) -----------------

export interface RestoredChatInput {
  prompt: string;
  workpieces: number;
  seed: number;
  at: number;
  gen: GenerateResponse | null;
  proc: ProcessResponse | null;
  sim: SimulateResponse | null;
  report: ReportResponse | null;
}

/** Rebuild a static, animation-free transcript from restored pipeline payloads. */
export function buildRestoredChat(
  input: RestoredChatInput,
  nextId: (prefix: string) => string,
): ChatItem[] {
  const items: ChatItem[] = [];
  const text = (input.prompt || input.gen?.prompt || '').trim();
  if (text) {
    items.push({
      id: nextId('user'),
      role: 'user',
      at: input.at,
      text,
      workpieces: input.workpieces,
      seed: input.seed,
    });
  }
  const base = {
    at: input.at,
    live: false,
    startedAt: input.at,
    stages: [] as ChatStage[],
    codeMode: 'none' as const,
  };
  if (input.gen) {
    items.push({
      ...base,
      id: nextId('gen'),
      role: 'assistant',
      kind: 'generate',
      taskId: input.gen.task_id || null,
      gen: input.gen,
      elapsedMs: sumAttemptMs(input.gen),
    });
  }
  if (input.proc) {
    items.push({ ...base, id: nextId('proc'), role: 'assistant', kind: 'process', proc: input.proc });
  }
  if (input.sim) {
    items.push({ ...base, id: nextId('sim'), role: 'assistant', kind: 'simulate', sim: input.sim });
  }
  if (input.report) {
    items.push({
      ...base,
      id: nextId('rep'),
      role: 'assistant',
      kind: 'report',
      report: input.report,
    });
  }
  return items;
}

// --- Formatting / error helpers ----------------------------------------------

/** Stage-run duration: "0.3 s" (>= 100 ms) or "42 ms". */
export function fmtStageMs(ms: number): string {
  if (!Number.isFinite(ms) || ms < 0) return '—';
  if (ms < 100) return `${Math.round(ms)} ms`;
  return `${(ms / 1000).toFixed(1)} s`;
}

/** Human duration: "12.4 s" (>= 100 ms) or "40 ms" for very short runs. */
export function fmtDurationMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || !Number.isFinite(ms) || ms <= 0) return '—';
  if (ms < 100) return `${Math.round(ms)} ms`;
  return `${(ms / 1000).toFixed(1)} s`;
}

export function sumAttemptMs(gen: GenerateResponse | null | undefined): number {
  const attempts: GenerateAttempt[] = Array.isArray(gen?.attempts) ? gen.attempts : [];
  return attempts.reduce((acc, a) => {
    const ms = a && typeof a.duration_ms === 'number' && Number.isFinite(a.duration_ms) ? a.duration_ms : 0;
    return acc + Math.max(0, ms);
  }, 0);
}

/** Bounding-box dimension: up to one decimal, no trailing ".0" (120, 12.5). */
export function fmtBboxDim(v: number): string {
  if (!Number.isFinite(v)) return '—';
  const r = Math.round(v * 10) / 10;
  return Number.isInteger(r) ? String(r) : r.toFixed(1);
}

/** Last `maxLines` non-empty lines of streamed code, each clipped to `maxChars`. */
export function lastCodeLines(code: string, maxLines: number, maxChars = 120): string {
  const lines = code.replace(/\r\n/g, '\n').split('\n');
  while (lines.length > 0 && lines[lines.length - 1].trim() === '') lines.pop();
  return lines
    .slice(-maxLines)
    .map((line) => (line.length > maxChars ? `${line.slice(0, maxChars)}…` : line))
    .join('\n');
}

/** First non-empty line of an error text, clipped for card summaries. */
export function shortError(text: string, max = 200): string {
  const first = text.split(/\r?\n/).find((line) => line.trim().length > 0) ?? text;
  const clean = first.trim();
  if (!clean) return '未知错误';
  return clean.length > max ? `${clean.slice(0, max)}…` : clean;
}

/** Extra error payload (raw network detail / stack) for a collapsible block. */
export function errorDetailOf(err: unknown): string | null {
  if (err instanceof ApiError) {
    const detail = (err.detail || '').trim();
    return detail && detail !== err.message ? detail : null;
  }
  if (err instanceof Error) {
    const stack = (err.stack || '').trim();
    return stack && stack !== err.message ? stack : null;
  }
  if (typeof err === 'string' && err.trim()) return err.trim();
  return null;
}

/**
 * Run an API call but wait at least `minMs` before reporting success, so the
 * quick mini-stage animation stays readable around very fast endpoints.
 * Errors are returned immediately.
 */
export async function timedCall<T>(
  call: () => Promise<T>,
  minMs: number,
): Promise<{ ok: true; value: T } | { ok: false; error: unknown }> {
  const started = performance.now();
  try {
    const value = await call();
    const remain = minMs - (performance.now() - started);
    if (remain > 0) {
      await new Promise<void>((resolve) => {
        window.setTimeout(resolve, remain);
      });
    }
    return { ok: true, value };
  } catch (error) {
    return { ok: false, error };
  }
}
