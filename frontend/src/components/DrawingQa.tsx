// Drawing QA (MBD / inspection gate) normalisation + shared UI: status badge,
// collapsible QA details panel and small text helpers used by the chat result
// card, the generation record tab and the drawing preview modal. Older tasks
// and backends omit `drawing_qa` entirely, in which case nothing is rendered.
import { formatDateTime } from '../format';
import type { DrawingQA } from '../types';
import { IconAlert, IconChevronRight } from './icons';

export type QaTone = 'ok' | 'warn' | 'fail' | 'idle';
export type QaSeverity = 'info' | 'warn' | 'error';

export interface NormalizedQaItem {
  ruleId: string;
  severity: QaSeverity;
  severityLabel: string;
  title: string;
  message: string;
  suggestion: string;
  targets: string[];
}

export interface NormalizedQaCheck {
  id: string;
  title: string;
  status: string;
  tone: QaTone;
  statusLabel: string;
  detail: string;
}

export interface NormalizedDrawingQA {
  /** Lower-cased status string ("" when the payload carries no status). */
  status: string;
  tone: QaTone;
  /** Badge text: "QA 通过" / "QA 有警告" / "QA 未通过". */
  label: string;
  /** Details summary text with counts, e.g. "QA 未通过：2 项错误". */
  summaryText: string;
  hasStatus: boolean;
  hasContent: boolean;
  drawingNumber: string;
  revision: string;
  generatedAt: string;
  geometrySha256: string;
  publishable: boolean | null;
  errors: string[];
  warnings: string[];
  /** Error lines: `errors` first, then failed checks and error-level DFM items. */
  errorLines: string[];
  firstError: string;
  dfm: NormalizedQaItem[];
  checks: NormalizedQaCheck[];
  counts: { error: number; warn: number; info: number };
  /** Badge tooltip: drawing number / revision / first error. */
  tooltip: string;
}

function cleanText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : '';
}

function cleanList(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  const out: string[] = [];
  for (const item of value) {
    const text = cleanText(item);
    if (text) out.push(text);
  }
  return out;
}

/** Collapse whitespace and clip to `max` characters (ellipsis included). */
export function truncateText(text: string, max: number): string {
  const clean = text.replace(/\s+/g, ' ').trim();
  if (clean.length <= max) return clean;
  return `${clean.slice(0, Math.max(1, max - 1))}…`;
}

function toneOfStatus(status: string): QaTone {
  switch (status) {
    case 'passed':
    case 'pass':
    case 'ok':
      return 'ok';
    case 'warnings':
    case 'warning':
    case 'warn':
      return 'warn';
    case 'failed':
    case 'fail':
    case 'error':
      return 'fail';
    default:
      return 'idle';
  }
}

function checkStatusLabel(status: string, tone: QaTone): string {
  if (tone === 'ok') return '通过';
  if (tone === 'warn') return '警告';
  if (tone === 'fail') return '未通过';
  return status || '—';
}

function severityOf(raw: unknown): QaSeverity {
  const value = cleanText(raw).toLowerCase();
  if (
    value === 'error' ||
    value === 'fail' ||
    value === 'failed' ||
    value === 'critical' ||
    value === 'blocker'
  ) {
    return 'error';
  }
  if (value === 'warn' || value === 'warning') return 'warn';
  return 'info';
}

/** Severity chip label: info → 提示, warn → 警告, error → 错误. */
export function qaSeverityLabel(severity: QaSeverity): string {
  if (severity === 'error') return '错误';
  if (severity === 'warn') return '警告';
  return '提示';
}

/** QA status badge label ("" for unknown/missing status). */
export function qaStatusLabel(status: string | null | undefined): string {
  switch (cleanText(status).toLowerCase()) {
    case 'passed':
      return 'QA 通过';
    case 'warnings':
      return 'QA 有警告';
    case 'failed':
      return 'QA 未通过';
    default:
      return '';
  }
}

/** "图号 QA-0001 · 版本 A" — whichever parts exist, or "" when neither. */
export function qaIdentityText(qa: NormalizedDrawingQA | null | undefined): string {
  if (!qa) return '';
  const parts: string[] = [];
  if (qa.drawingNumber) parts.push(`图号 ${qa.drawingNumber}`);
  if (qa.revision) parts.push(`版本 ${qa.revision}`);
  return parts.join(' · ');
}

/** Short SHA-256 for inline display (first 12 chars + ellipsis when longer). */
export function qaShaShort(qa: NormalizedDrawingQA | null | undefined): string {
  const sha = qa?.geometrySha256 ?? '';
  if (!sha) return '';
  return sha.length > 12 ? `${sha.slice(0, 12)}…` : sha;
}

/** Defensive normalisation of the optional `drawing_qa` payload (null when unusable). */
export function normalizeDrawingQA(raw: DrawingQA | null | undefined): NormalizedDrawingQA | null {
  if (!raw || typeof raw !== 'object') return null;

  const status = cleanText(raw.status).toLowerCase();
  const hasStatus = status !== '';
  const errors = cleanList(raw.errors);
  const warnings = cleanList(raw.warnings);
  const drawingNumber = cleanText(raw.drawing_number);
  const revision = cleanText(raw.revision);
  const generatedAt = cleanText(raw.generated_at);
  const geometrySha256 = cleanText(raw.geometry_sha256);
  const publishable = typeof raw.publishable === 'boolean' ? raw.publishable : null;

  // `dfm` may be a bare array or `{ items, summary }` depending on backend version.
  const dfmRaw = raw.dfm;
  let dfmSource: unknown[] = [];
  if (Array.isArray(dfmRaw)) {
    dfmSource = dfmRaw;
  } else if (dfmRaw && typeof dfmRaw === 'object' && Array.isArray(dfmRaw.items)) {
    dfmSource = dfmRaw.items;
  }
  const dfm: NormalizedQaItem[] = [];
  for (const entry of dfmSource) {
    if (!entry || typeof entry !== 'object') continue;
    const item = entry as Record<string, unknown>;
    const message = cleanText(item.message);
    const title = cleanText(item.title);
    if (!message && !title) continue;
    const severity = severityOf(item.severity);
    dfm.push({
      ruleId: cleanText(item.rule_id),
      severity,
      severityLabel: qaSeverityLabel(severity),
      title,
      message: message || title,
      suggestion: cleanText(item.suggestion),
      targets: cleanList(item.targets),
    });
  }

  const checks: NormalizedQaCheck[] = [];
  if (Array.isArray(raw.checks)) {
    for (const entry of raw.checks) {
      if (!entry || typeof entry !== 'object') continue;
      const check = entry as Record<string, unknown>;
      const title = cleanText(check.title);
      const id = cleanText(check.id);
      if (!title && !id) continue;
      const checkStatus = cleanText(check.status).toLowerCase();
      const tone = toneOfStatus(checkStatus);
      checks.push({
        id,
        title,
        status: checkStatus,
        tone,
        statusLabel: checkStatusLabel(checkStatus, tone),
        detail: cleanText(check.detail),
      });
    }
  }

  let dfmError = 0;
  let dfmWarn = 0;
  let dfmInfo = 0;
  for (const item of dfm) {
    if (item.severity === 'error') dfmError += 1;
    else if (item.severity === 'warn') dfmWarn += 1;
    else dfmInfo += 1;
  }
  const failedChecks = checks.filter((c) => c.tone === 'fail');
  const warnChecks = checks.filter((c) => c.tone === 'warn');

  // Prefer the explicit error/warning lists; fall back to checks / DFM items.
  const errorCount = errors.length > 0 ? errors.length : Math.max(failedChecks.length, dfmError);
  const warnCount = warnings.length > 0 ? warnings.length : Math.max(warnChecks.length, dfmWarn);
  const counts = { error: errorCount, warn: warnCount, info: dfmInfo };

  const errorLines: string[] = [...errors];
  const pushLine = (line: string): void => {
    if (line && !errorLines.includes(line)) errorLines.push(line);
  };
  for (const check of failedChecks) pushLine(check.detail || check.title);
  for (const item of dfm) {
    if (item.severity === 'error') pushLine(item.message);
  }
  const firstError = errorLines[0] ?? '';

  let tone: QaTone = hasStatus ? toneOfStatus(status) : 'idle';
  if (!hasStatus) {
    if (errorCount > 0 || publishable === false) tone = 'fail';
    else if (warnCount > 0) tone = 'warn';
  }

  let label = '';
  if (hasStatus) {
    label = qaStatusLabel(status) || `QA ${truncateText(cleanText(raw.status), 18)}`;
  }

  let summaryText: string;
  if (tone === 'ok') {
    summaryText = 'QA 检验通过';
  } else if (tone === 'warn') {
    summaryText = warnCount > 0 ? `QA 检验：${warnCount} 项警告` : 'QA 检验：存在警告';
  } else if (tone === 'fail') {
    summaryText = errorCount > 0 ? `QA 未通过：${errorCount} 项错误` : 'QA 未通过';
    if (warnCount > 0) summaryText += ` · ${warnCount} 项警告`;
  } else {
    summaryText = 'QA 检验结果';
  }

  const tooltipParts: string[] = [];
  if (drawingNumber) tooltipParts.push(`图号：${drawingNumber}`);
  if (revision) tooltipParts.push(`版本：${revision}`);
  if (firstError) tooltipParts.push(`错误：${truncateText(firstError, 90)}`);
  else if (warnings.length > 0) tooltipParts.push(`警告：${truncateText(warnings[0], 90)}`);
  const tooltip = tooltipParts.join('\n') || summaryText;

  const hasContent =
    hasStatus ||
    errors.length > 0 ||
    warnings.length > 0 ||
    dfm.length > 0 ||
    checks.length > 0 ||
    !!drawingNumber ||
    !!revision ||
    !!generatedAt ||
    !!geometrySha256 ||
    publishable !== null;

  return {
    status,
    tone,
    label,
    summaryText,
    hasStatus,
    hasContent,
    drawingNumber,
    revision,
    generatedAt,
    geometrySha256,
    publishable,
    errors,
    warnings,
    errorLines,
    firstError,
    dfm,
    checks,
    counts,
    tooltip,
  };
}

/** Compact QA status badge; renders nothing when the payload has no status. */
export function QaBadge({ qa, className }: { qa?: DrawingQA | null; className?: string }) {
  const normalized = normalizeDrawingQA(qa);
  if (!normalized || !normalized.hasStatus) return null;
  return (
    <span
      className={`qa-badge is-${normalized.tone}${className ? ` ${className}` : ''}`}
      title={normalized.tooltip}
      data-qa-status={normalized.status}
    >
      <i className="qa-badge-dot" aria-hidden="true" />
      {normalized.label}
    </span>
  );
}

export interface DrawingQaDetailsProps {
  qa: NormalizedDrawingQA;
  drawingError?: string | null;
}

/**
 * Collapsible QA inspection panel for the drawing preview modal: errors,
 * warnings, DFM findings (severity chips + suggestion), optional checks list
 * and the drawing metadata rows. The body scrolls inside a capped height so
 * the sheet view and footer keep their space.
 */
export function DrawingQaDetails({ qa, drawingError }: DrawingQaDetailsProps) {
  const blocked = qa.tone === 'fail' || qa.publishable === false;
  const errText = cleanText(drawingError);
  const rows: { label: string; value: string; mono?: boolean; wide?: boolean }[] = [];
  if (qa.drawingNumber) rows.push({ label: '图号', value: qa.drawingNumber, mono: true });
  if (qa.revision) rows.push({ label: '版本', value: qa.revision, mono: true });
  if (qa.generatedAt) rows.push({ label: '生成日期', value: formatDateTime(qa.generatedAt) });
  if (qa.publishable !== null) {
    rows.push({ label: '发布状态', value: qa.publishable ? '可发布' : '已阻止发布' });
  }
  if (qa.geometrySha256) {
    rows.push({ label: '模型 SHA-256', value: qa.geometrySha256, mono: true, wide: true });
  }

  return (
    <details className={`drawing-qa is-${qa.tone}`} data-qa-status={qa.status || undefined}>
      <summary title="展开 / 收起 QA 检验详情">
        <IconChevronRight size={13} className="chev" />
        <span className="drawing-qa-title">{qa.summaryText}</span>{' '}
        {qa.counts.info > 0 ? (
          <span className="qa-count is-info">提示 {qa.counts.info}</span>
        ) : null}
      </summary>
      <div className="drawing-qa-body">
        {blocked && (errText || qa.firstError) ? (
          <div className="drawing-qa-blocked" role="note">
            <IconAlert size={12} />
            <span>
              {errText
                ? `工程图未发布：${truncateText(errText, 160)}`
                : `工程图已阻止发布：${truncateText(qa.firstError, 160)}`}
            </span>
          </div>
        ) : null}

        {qa.errors.length > 0 ? (
          <div className="drawing-qa-section">
            <div className="drawing-qa-h is-fail">错误（{qa.errors.length}）</div>
            <ul className="drawing-qa-errs">
              {qa.errors.map((err, i) => (
                <li key={i}>{err}</li>
              ))}
            </ul>
          </div>
        ) : null}

        {qa.warnings.length > 0 ? (
          <div className="drawing-qa-section">
            <div className="drawing-qa-h is-warn">警告（{qa.warnings.length}）</div>
            <ul className="drawing-qa-warns">
              {qa.warnings.map((warn, i) => (
                <li key={i}>{warn}</li>
              ))}
            </ul>
          </div>
        ) : null}

        {qa.dfm.length > 0 ? (
          <div className="drawing-qa-section">
            <div className="drawing-qa-h">DFM 检查（{qa.dfm.length}）</div>
            <ul className="drawing-qa-dfm">
              {qa.dfm.map((item, i) => (
                <li key={i} className={`qa-dfm-item is-${item.severity}`}>
                  <span className={`qa-sev is-${item.severity}`}>{item.severityLabel}</span>
                  <div className="qa-dfm-main">
                    <div className="qa-dfm-msg">
                      {item.title && item.title !== item.message ? <b>{item.title}：</b> : null}
                      {item.message}
                    </div>
                    {item.suggestion ? (
                      <div className="qa-dfm-sug">建议：{item.suggestion}</div>
                    ) : null}
                    {item.targets.length > 0 ? (
                      <div className="qa-dfm-targets mono">{item.targets.join(' · ')}</div>
                    ) : null}
                  </div>
                </li>
              ))}
            </ul>
          </div>
        ) : null}

        {qa.checks.length > 0 ? (
          <div className="drawing-qa-section">
            <div className="drawing-qa-h">检查项（{qa.checks.length}）</div>
            <ul className="drawing-qa-checks">
              {qa.checks.map((check, i) => (
                <li key={i} className={`qa-check is-${check.tone}`}>
                  <span className="qa-check-badge">{check.statusLabel}</span>
                  <span className="qa-check-title">
                    {check.title || check.id || `检查 ${i + 1}`}
                  </span>
                  {check.detail ? <span className="qa-check-detail">{check.detail}</span> : null}
                </li>
              ))}
            </ul>
          </div>
        ) : null}

        {rows.length > 0 ? (
          <dl className="drawing-qa-rows">
            {rows.map((row) => (
              <div key={row.label} className={`qa-row${row.wide ? ' is-wide' : ''}`}>
                <dt>{row.label}</dt>
                <dd className={row.mono ? 'mono' : undefined} title={row.value}>
                  {row.value}
                </dd>
              </div>
            ))}
          </dl>
        ) : null}
      </div>
    </details>
  );
}
