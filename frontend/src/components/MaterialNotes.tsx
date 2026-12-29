// Material chip + modeling-assumptions list shared by the chat result card,
// the generation record tab and the drawing preview modal. Tolerates older
// payloads where `material` / `assumptions` / `metrics.mass_kg` are absent.
import { formatMass, materialSourceLabel, materialTooltip } from '../format';
import type { MaterialInfo } from '../types';
import { IconInfo } from './icons';

/** Defensive normalisation: drop empty / malformed material payloads. */
export function normalizeMaterial(raw: MaterialInfo | null | undefined): MaterialInfo | null {
  if (!raw || typeof raw !== 'object') return null;
  const name = typeof raw.name === 'string' ? raw.name.trim() : '';
  const id = typeof raw.id === 'string' ? raw.id.trim() : '';
  if (!name && !id) return null;
  return { ...raw, id, name: name || id };
}

/** Defensive normalisation of LLM assumptions (non-empty trimmed strings only). */
export function normalizeAssumptions(raw: unknown): string[] {
  if (!Array.isArray(raw)) return [];
  const out: string[] = [];
  for (const item of raw) {
    if (typeof item === 'string') {
      const text = item.trim();
      if (text) out.push(text);
    }
  }
  return out;
}

export interface MaterialRowProps {
  material?: MaterialInfo | null;
  massKg?: number | null;
  /** Prefix for the root class: "chat" -> .chat-material, "gen" -> .gen-material. */
  variant?: 'chat' | 'gen';
}

/**
 * Material + estimated mass row, e.g. "材料 6061-T6 铝合金 · 约 0.83 kg 已选".
 * Renders nothing when neither a valid material nor a mass is available.
 */
export function MaterialRow({ material, massKg, variant = 'chat' }: MaterialRowProps) {
  const m = normalizeMaterial(material);
  const massText = formatMass(massKg);
  const hasMass = massText !== '—';
  if (!m && !hasMass) return null;
  const source = m ? materialSourceLabel(m.source) : '';
  return (
    <div
      className={`${variant}-material`}
      title={m ? materialTooltip(m) : '估算质量'}
      aria-label="加工材料与估算质量"
    >
      {/* Explicit spaces keep textContent / screen readers readable; flex gap
          handles the visual spacing (whitespace-only items are ignored). */}
      <span className="mat-tag">材料</span>{' '}
      {m ? <b className="mat-name">{m.name}</b> : null}
      {hasMass ? (
        <>
          {m ? (
            <>
              {' '}
              <span className="mat-sep" aria-hidden="true">
                ·
              </span>{' '}
            </>
          ) : (
            ' '
          )}
          <span className="mat-mass">
            约 <b className="mono">{massText}</b>
          </span>
        </>
      ) : null}
      {source ? (
        <>
          {' '}
          <span className="mat-src">{source}</span>
        </>
      ) : null}
    </div>
  );
}

export interface AssumptionsBlockProps {
  assumptions?: unknown;
  /** Prefix for the root class: "chat" -> .chat-assumptions, "gen" -> .gen-assumptions. */
  variant?: 'chat' | 'gen';
}

/**
 * Modeling assumptions written by the LLM. Compact, always-visible list; the
 * CSS caps its height so long lists scroll instead of pushing drawing actions away.
 */
export function AssumptionsBlock({ assumptions, variant = 'chat' }: AssumptionsBlockProps) {
  const list = normalizeAssumptions(assumptions);
  if (list.length === 0) return null;
  return (
    <div className={`${variant}-assumptions`} role="note" aria-label="建模假设">
      <div className="assumptions-head">
        <IconInfo size={12} />
        <span>建模假设</span>{' '}
        <span className="assumptions-count mono">{list.length}</span>
      </div>
      <ul className="assumptions-list">
        {list.map((text, i) => (
          <li key={i}>{text}</li>
        ))}
      </ul>
    </div>
  );
}
