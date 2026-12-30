// Project file (.aifab.json) serialization and validation. Export goes through
// the backend (`POST /api/export/file`) into `<data>/exports/` — no browser
// download / Blob URL / save dialog.
import { clampWorkpieces } from './format';
import type {
  GenerateResponse,
  ProcessResponse,
  ReportResponse,
  SimulateResponse,
} from './types';

export const PROJECT_SCHEMA = 'aifab.project/1.0';

export interface ProjectFile {
  schema: typeof PROJECT_SCHEMA;
  exported_at: string;
  task_id: string | null;
  prompt: string;
  workpieces: number;
  seed: number;
  generate: GenerateResponse | null;
  process: ProcessResponse | null;
  simulate: SimulateResponse | null;
  report: ReportResponse | null;
}

export interface ProjectInput {
  taskId: string | null;
  prompt: string;
  workpieces: number;
  seed: number;
  gen: GenerateResponse | null;
  proc: ProcessResponse | null;
  sim: SimulateResponse | null;
  report: ReportResponse | null;
}

export interface ProjectFallback {
  workpieces: number;
  seed: number;
}

export function buildProjectFile(input: ProjectInput): ProjectFile {
  return {
    schema: PROJECT_SCHEMA,
    exported_at: new Date().toISOString(),
    task_id: input.taskId,
    prompt: input.prompt,
    workpieces: input.workpieces,
    seed: input.seed,
    generate: input.gen,
    process: input.proc,
    simulate: input.sim,
    report: input.report,
  };
}

/** Two-digit zero padded number. */
function p2(n: number): string {
  return String(n).padStart(2, '0');
}

/**
 * Export file name for the current project: `virtual-path-project-<stamp>.aifab.json`
 * (stamp = local `YYYYMMDD-HHMMSS`; safe characters only, written by the backend).
 */
export function projectExportName(date: Date = new Date()): string {
  const d = Number.isNaN(date.getTime()) ? new Date() : date;
  const stamp = `${d.getFullYear()}${p2(d.getMonth() + 1)}${p2(d.getDate())}-${p2(d.getHours())}${p2(d.getMinutes())}${p2(d.getSeconds())}`;
  return `virtual-path-project-${stamp}.aifab.json`;
}

// ---------------------------------------------------------------------------
// Parsing / defensive normalization
// ---------------------------------------------------------------------------

function isRecord(v: unknown): v is Record<string, unknown> {
  return !!v && typeof v === 'object' && !Array.isArray(v);
}

function asGenerate(v: unknown): GenerateResponse | null {
  if (!isRecord(v) || typeof v.task_id !== 'string') return null;
  return {
    ...(v as unknown as GenerateResponse),
    attempts: Array.isArray(v.attempts) ? (v.attempts as GenerateResponse['attempts']) : [],
    params: isRecord(v.params) ? (v.params as Record<string, unknown>) : {},
  };
}

function asProcess(v: unknown): ProcessResponse | null {
  if (!isRecord(v) || !Array.isArray(v.steps)) return null;
  return {
    ...(v as unknown as ProcessResponse),
    steps: v.steps as ProcessResponse['steps'],
    summary: typeof v.summary === 'string' ? v.summary : '',
    rules: Array.isArray(v.rules) ? (v.rules as string[]) : [],
  };
}

function asSimulate(v: unknown): SimulateResponse | null {
  if (!isRecord(v) || !isRecord(v.kpi)) return null;
  const rawMeta = isRecord(v.meta) ? v.meta : {};
  const seeds = Array.isArray(rawMeta.seeds)
    ? rawMeta.seeds.filter((s): s is number => typeof s === 'number' && Number.isFinite(s))
    : [];
  const meta: SimulateResponse['meta'] = {
    source: typeof rawMeta.source === 'string' ? rawMeta.source : 'local-fallback',
    scenario_id: typeof rawMeta.scenario_id === 'string' ? rawMeta.scenario_id : '',
    run_id: typeof rawMeta.run_id === 'string' ? rawMeta.run_id : '',
    event_count: typeof rawMeta.event_count === 'number' ? rawMeta.event_count : 0,
    seeds,
    horizon_s: typeof rawMeta.horizon_s === 'number' ? rawMeta.horizon_s : 0,
    fallback_reason: typeof rawMeta.fallback_reason === 'string' ? rawMeta.fallback_reason : null,
  };
  if (typeof rawMeta.workpieces === 'number' && Number.isFinite(rawMeta.workpieces)) {
    meta.workpieces = rawMeta.workpieces;
  }
  return {
    ...(v as unknown as SimulateResponse),
    task_id: typeof v.task_id === 'string' ? v.task_id : '',
    steps: Array.isArray(v.steps) ? (v.steps as SimulateResponse['steps']) : [],
    trace: Array.isArray(v.trace) ? (v.trace as SimulateResponse['trace']) : [],
    kpi: v.kpi as unknown as SimulateResponse['kpi'],
    meta,
  };
}

function asReport(v: unknown): ReportResponse | null {
  if (!isRecord(v) || typeof v.verdict !== 'string') return null;
  if (!isRecord(v.simulation) || !isRecord(v.simulation.kpi)) return null;
  const simRaw = v.simulation;
  return {
    ...(v as unknown as ReportResponse),
    verdict_label: typeof v.verdict_label === 'string' ? v.verdict_label : '',
    findings: Array.isArray(v.findings) ? (v.findings as string[]) : [],
    suggestions: Array.isArray(v.suggestions) ? (v.suggestions as string[]) : [],
    simulation: {
      ...(simRaw as unknown as ReportResponse['simulation']),
      kpi: simRaw.kpi as unknown as ReportResponse['simulation']['kpi'],
      ng_events: Array.isArray(simRaw.ng_events)
        ? (simRaw.ng_events as ReportResponse['simulation']['ng_events'])
        : [],
    },
  };
}

/**
 * Parse raw `.aifab.json` text. Returns null unless `schema` is
 * "aifab.project/1.0" and `prompt` is a string; absent/invalid optional
 * artefacts are dropped instead of failing the whole file.
 */
export function parseProjectFile(text: string, fallback: ProjectFallback): ProjectFile | null {
  let data: unknown;
  try {
    data = JSON.parse(text);
  } catch {
    return null;
  }
  if (!isRecord(data)) return null;
  if (data.schema !== PROJECT_SCHEMA) return null;
  if (typeof data.prompt !== 'string') return null;

  const workpieces =
    typeof data.workpieces === 'number' && Number.isFinite(data.workpieces)
      ? clampWorkpieces(data.workpieces)
      : clampWorkpieces(fallback.workpieces);
  const seed =
    typeof data.seed === 'number' && Number.isFinite(data.seed) && data.seed >= 0
      ? Math.round(data.seed)
      : Math.max(0, Math.round(fallback.seed));
  const taskId = typeof data.task_id === 'string' && data.task_id.trim() !== '' ? data.task_id : null;

  return {
    schema: PROJECT_SCHEMA,
    exported_at: typeof data.exported_at === 'string' ? data.exported_at : '',
    task_id: taskId,
    prompt: data.prompt,
    workpieces,
    seed,
    generate: asGenerate(data.generate),
    process: asProcess(data.process),
    simulate: asSimulate(data.simulate),
    report: asReport(data.report),
  };
}
