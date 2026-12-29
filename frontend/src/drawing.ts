// Engineering drawing helpers shared by App, the chat gate cards, the drawing
// stage and both editor modals: QA gate evaluation, view-region normalisation,
// revision / cache-busting accessors and entry-point availability checks.
// All helpers are defensive about older payloads that lack the newer fields.
import { drawingRevisionOf, drawingSvgUrl } from './api/client';
import { normalizeDrawingQA, type NormalizedDrawingQA } from './components/DrawingQa';
import type { DrawingViewInfo, GenerateResponse } from './types';

/** A4 landscape sheet size in mm (SVG user units, origin bottom-left for cells). */
export const SHEET_W = 297;
export const SHEET_H = 210;

/** Fallback labels for the canonical view ids when the server omits a label. */
export const VIEW_FALLBACK_LABELS: Record<string, string> = {
  main: '主视图',
  section: 'A—A 剖视',
  left: '左视图',
  iso: '轴测图',
};

export const LEGACY_QA_NOTICE = '旧任务缺少 QA 记录，请重新生成模型后再验证产线回放';
export const LEGACY_QA_NOTE = '缺少工程图 QA 记录，无法验证产线回放；可编辑或重新生成';
export const GATE_BLOCKED_MESSAGE =
  'CAD 与工程图尚未通过 QA 门禁，请先完成建模/工程图修正并通过 QA，再确认是否验证产线回放';
export const LINE_GATE_TITLE = '需先通过 CAD 与工程图 QA 并确认验证产线回放';

export type LineGateState = 'none' | 'legacy' | 'blocked' | 'passed';

export interface LineGate {
  state: LineGateState;
  passed: boolean;
  qa: NormalizedDrawingQA | null;
  /** Short human reason (blocked message / legacy notice / empty when passed). */
  reason: string;
  /** Error lines to list in the blocked card (first few, de-duplicated). */
  errors: string[];
}

// --- Small accessors ---------------------------------------------------------

/** Trimmed drawing_error text, or "" when absent. */
export function drawingErrorOf(gen: GenerateResponse | null | undefined): string {
  return typeof gen?.drawing_error === 'string' ? gen.drawing_error.trim() : '';
}

/** Raw drawing_svg_url path, or "" when the SVG is missing / blocked. */
export function drawingSvgPath(gen: GenerateResponse | null | undefined): string {
  return typeof gen?.drawing_svg_url === 'string' ? gen.drawing_svg_url.trim() : '';
}

export function hasDrawingSvg(gen: GenerateResponse | null | undefined): boolean {
  return drawingSvgPath(gen).length > 0;
}

/** Cache-busted SVG preview URL (revision + edit timestamp) or "". */
export function drawingPreviewUrl(gen: GenerateResponse | null | undefined): string {
  return gen ? drawingSvgUrl(gen) : '';
}

export function drawingRevision(gen: GenerateResponse | null | undefined): string {
  return drawingRevisionOf(gen);
}

/** True when the generation has an editable build123d script (CAD editor entry). */
export function canEditCad(gen: GenerateResponse | null | undefined): boolean {
  return typeof gen?.script === 'string' && gen.script.trim().length > 0;
}

/** True when the backend returned the structured drawing edit model. */
export function canEditDrawingModel(gen: GenerateResponse | null | undefined): boolean {
  return !!gen?.drawing_edit && typeof gen.drawing_edit === 'object';
}

/**
 * Drawing editor entry point: requires the structured edit model
 * (`drawing_edit`). Legacy tasks without it only get a read-only sheet preview
 * and no 编辑图纸 button (the editor modal itself explains this if opened).
 */
export function hasDrawingEntry(gen: GenerateResponse | null | undefined): boolean {
  return canEditDrawingModel(gen);
}

export function isLegacyGate(gen: GenerateResponse | null | undefined): boolean {
  return lineGateOf(gen).state === 'legacy';
}

// --- QA gate -----------------------------------------------------------------

/**
 * Line-verification gate: CAD + drawing must satisfy QA.
 * Passed only when QA explicitly says publishable, no drawing error is set and
 * the drawing SVG exists (a publishable QA without a sheet is inconsistent).
 */
export function qaPassed(gen: GenerateResponse | null | undefined): boolean {
  if (!gen) return false;
  if (!gen.drawing_qa || gen.drawing_qa.publishable !== true) return false;
  if (drawingErrorOf(gen)) return false;
  if (!hasDrawingSvg(gen)) return false;
  return true;
}

/** Full gate evaluation for UI cards, the stepper and mode-button guards. */
export function lineGateOf(gen: GenerateResponse | null | undefined): LineGate {
  if (!gen) {
    return { state: 'none', passed: false, qa: null, reason: '请先生成模型', errors: [] };
  }
  const qa = normalizeDrawingQA(gen.drawing_qa);
  const err = drawingErrorOf(gen);
  const hasSvg = hasDrawingSvg(gen);

  if (!gen.drawing_qa || typeof gen.drawing_qa.publishable !== 'boolean') {
    // Legacy task: no structured QA gate record — stay conservative.
    const legacyErrors: string[] = [];
    if (err) legacyErrors.push(err);
    for (const line of qa?.errorLines ?? []) {
      if (line && !legacyErrors.includes(line)) legacyErrors.push(line);
      if (legacyErrors.length >= 3) break;
    }
    return { state: 'legacy', passed: false, qa, reason: LEGACY_QA_NOTICE, errors: legacyErrors };
  }

  if (qaPassed(gen)) {
    return { state: 'passed', passed: true, qa, reason: '', errors: [] };
  }

  const errors: string[] = [];
  const push = (line: string): void => {
    const text = line.trim();
    if (text && !errors.includes(text)) errors.push(text);
  };
  if (err) push(err);
  for (const line of qa?.errorLines ?? []) push(line);
  if (!hasSvg) {
    if (!errors.some((line) => /svg|工程图|图纸/i.test(line))) {
      push('工程图 SVG 缺失（未生成或已被 QA 门禁阻止发布）');
    }
  }
  return {
    state: 'blocked',
    passed: false,
    qa,
    reason: errors[0] || GATE_BLOCKED_MESSAGE,
    errors: errors.slice(0, 6),
  };
}

/** Toast / notice text when a stage action is blocked by the QA gate. */
export function gateBlockedMessage(gen: GenerateResponse | null | undefined, gate?: LineGate): string {
  const g = gate ?? lineGateOf(gen);
  if (g.state === 'none') return '请先生成模型';
  if (g.state === 'legacy') return LEGACY_QA_NOTICE;
  if (g.state === 'passed') return '';
  return g.reason && g.reason !== GATE_BLOCKED_MESSAGE ? `${GATE_BLOCKED_MESSAGE}（${g.reason}）` : GATE_BLOCKED_MESSAGE;
}

// --- Drawing views -----------------------------------------------------------

export function viewFallbackLabel(id: string): string {
  const key = id.trim().toLowerCase();
  return VIEW_FALLBACK_LABELS[key] ?? (id.trim() || '视图');
}

function clamp(v: number, lo: number, hi: number): number {
  return Math.min(hi, Math.max(lo, v));
}

/** Defensive normalisation of `drawing_views` (drops malformed entries). */
export function normalizeDrawingViews(raw: unknown): DrawingViewInfo[] {
  if (!Array.isArray(raw)) return [];
  const out: DrawingViewInfo[] = [];
  const seen = new Set<string>();
  for (const item of raw) {
    if (out.length >= 8) break;
    if (!item || typeof item !== 'object') continue;
    const rec = item as Record<string, unknown>;
    const id = typeof rec.id === 'string' ? rec.id.trim() : '';
    if (!id || id.toLowerCase() === 'full' || seen.has(id)) continue;
    if (!Array.isArray(rec.cell) || rec.cell.length !== 4) continue;
    const nums = rec.cell.map((v) => Number(v));
    if (nums.some((n) => !Number.isFinite(n))) continue;
    const [rawX0, rawY0, rawX1, rawY1] = nums as [number, number, number, number];
    if (rawX1 <= rawX0 || rawY1 <= rawY0) continue;
    const x0 = clamp(rawX0, 0, SHEET_W);
    const x1 = clamp(rawX1, 0, SHEET_W);
    const y0 = clamp(rawY0, 0, SHEET_H);
    const y1 = clamp(rawY1, 0, SHEET_H);
    if (x1 - x0 < 1 || y1 - y0 < 1) continue;
    seen.add(id);
    const label =
      typeof rec.label === 'string' && rec.label.trim() ? rec.label.trim() : viewFallbackLabel(id);
    out.push({ id, label, cell: [x0, y0, x1, y1] });
  }
  return out;
}

/** Views for a generation: `drawing_views` first, then `drawing_edit.views`. */
export function resolveDrawingViews(gen: GenerateResponse | null | undefined): DrawingViewInfo[] {
  if (!gen) return [];
  const primary = normalizeDrawingViews(gen.drawing_views);
  if (primary.length > 0) return primary;
  return normalizeDrawingViews(gen.drawing_edit?.views);
}

/** Label for a view id ("full" → 整图, unknown ids pass through). */
export function drawingViewLabel(viewId: string, views: DrawingViewInfo[]): string {
  if (viewId === 'full') return '整图';
  const hit = views.find((v) => v.id === viewId);
  return hit ? hit.label : viewFallbackLabel(viewId);
}
