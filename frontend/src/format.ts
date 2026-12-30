// Formatting + small browser helpers shared by the UI components.
import { ApiError } from './api/client';
import type { MaterialInfo } from './types';

export function fmtNum(v: number | null | undefined, digits = 1): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return '—';
  return v.toFixed(digits);
}

export function fmtInt(v: number | null | undefined): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return '—';
  return Math.round(v).toLocaleString('en-US');
}

/** 0.093 -> "9.3%" */
export function fmtPct(v: number | null | undefined, digits = 1): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return '—';
  return `${(v * 100).toFixed(digits)}%`;
}

/** Simulation seconds -> "mm:ss.s" (minutes may exceed 99). */
export function fmtSimTime(sec: number): string {
  const safe = Math.max(0, Number.isFinite(sec) ? sec : 0);
  const totalTenths = Math.round(safe * 10);
  const minutes = Math.floor(totalTenths / 600);
  const remTenths = totalTenths % 600;
  const whole = Math.floor(remTenths / 10);
  const tenth = remTenths % 10;
  return `${String(minutes).padStart(2, '0')}:${String(whole).padStart(2, '0')}.${tenth}`;
}

/** 1234.5 -> "1,234.5" */
export function fmtCompact(v: number | null | undefined, digits = 1): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return '—';
  return v.toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

export function fmtBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || !Number.isFinite(bytes)) return '—';
  if (bytes < 1024) return `${Math.round(bytes)} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

/** ISO timestamp -> local "YYYY-MM-DD HH:mm:ss" (falls back to the raw string). */
export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

/** ISO timestamp -> short label: "HH:mm" for today, "MM-DD" otherwise ("" when invalid). */
export function formatShortTime(iso: string | null | undefined, now: Date = new Date()): string {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  const pad = (n: number) => String(n).padStart(2, '0');
  const sameDay =
    d.getFullYear() === now.getFullYear() &&
    d.getMonth() === now.getMonth() &&
    d.getDate() === now.getDate();
  return sameDay ? `${pad(d.getHours())}:${pad(d.getMinutes())}` : `${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

export function errorMessage(err: unknown): string {
  if (err instanceof ApiError) return err.message;
  if (err instanceof Error) return err.message;
  if (typeof err === 'string') return err.trim() || '未知错误';
  // Plain-object rejections: never surface "[object Object]" in the UI.
  if (err && typeof err === 'object') {
    const rec = err as Record<string, unknown>;
    for (const key of ['detail', 'message', 'msg', 'error', 'reason']) {
      const v = rec[key];
      if (typeof v === 'string' && v.trim()) return v.trim();
    }
  }
  return '未知错误';
}

export function isAbortOrNetwork(err: unknown): boolean {
  return err instanceof ApiError && (err.isNetwork || err.isTimeout);
}

/** Clamp workpiece count to the contract range 1..100 (10 when not a number). */
export function clampWorkpieces(raw: string | number): number {
  const n = typeof raw === 'number' ? raw : Number(raw);
  if (!Number.isFinite(n)) return 10;
  return Math.min(100, Math.max(1, Math.round(n)));
}

export async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // fall through to the legacy path
  }
  try {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.setAttribute('readonly', '');
    ta.style.position = 'fixed';
    ta.style.top = '-1000px';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand('copy');
    document.body.removeChild(ta);
    return ok;
  } catch {
    return false;
  }
}

/**
 * Estimated part mass in kg -> compact label: "0.83 kg", "14.2 kg", "1,234 kg";
 * tiny parts (< 0.01 kg) switch to grams so the value stays readable.
 */
export function formatMass(kg: number | null | undefined): string {
  if (typeof kg !== 'number' || !Number.isFinite(kg) || kg <= 0) return '—';
  if (kg < 0.01) {
    const g = kg * 1000;
    return `${g >= 1 ? g.toFixed(1) : g.toFixed(2)} g`;
  }
  if (kg < 0.1) return `${kg.toFixed(3)} kg`;
  if (kg < 10) return `${kg.toFixed(2)} kg`;
  if (kg < 100) return `${kg.toFixed(1)} kg`;
  return `${Math.round(kg).toLocaleString('en-US')} kg`;
}

/** Short Chinese tag describing how the material was chosen. */
export function materialSourceLabel(source: MaterialInfo['source'] | null | undefined): string {
  switch (source) {
    case 'selected':
      return '已选';
    case 'detected':
      return '自动识别';
    case 'default':
      return '默认';
    default:
      return typeof source === 'string' ? source.trim() : '';
  }
}

/** Multi-line tooltip with the material spec sheet (only fields that are present). */
export function materialTooltip(material: MaterialInfo | null | undefined): string {
  if (!material || typeof material !== 'object') return '';
  const rows: string[] = [];
  const push = (label: string, value: unknown): void => {
    if (typeof value === 'string' && value.trim()) rows.push(`${label}：${value.trim()}`);
  };
  push('材料', material.name);
  push('类别', material.category);
  push('标准', material.standard);
  if (typeof material.density_g_cm3 === 'number' && Number.isFinite(material.density_g_cm3)) {
    rows.push(`密度：${Number(material.density_g_cm3.toFixed(3))} g/cm³`);
  }
  push('热处理', material.heat_treatment);
  push('硬度', material.hardness);
  push('表面处理', material.surface_treatment);
  const src = materialSourceLabel(material.source);
  if (src) rows.push(`来源：${src}`);
  return rows.join('\n');
}

/** Render an unknown params value as a short human-readable string. */
export function paramValueText(v: unknown): string {
  if (v === null || v === undefined) return '—';
  if (typeof v === 'number') return Number.isInteger(v) ? String(v) : String(Number(v.toFixed(2)));
  if (typeof v === 'string') return v;
  if (typeof v === 'boolean') return v ? '是' : '否';
  try {
    return JSON.stringify(v);
  } catch {
    return String(v);
  }
}
