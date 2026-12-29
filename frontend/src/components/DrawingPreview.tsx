// Engineering drawing preview modal (A4 landscape SVG sheet) + URL helpers
// shared by the chat result card and the generation record tab. Rendered
// through a portal so a modal opened from inside a scrolling chat card is
// never clipped by the glass rail. Newer backends also attach PDF / QA report
// / MBD downloads and a structured QA gate result; older payloads lack them.
import { useEffect, useRef } from 'react';
import { createPortal } from 'react-dom';
import { drawingSvgUrl, fileUrl } from '../api/client';
import { formatMass, materialTooltip } from '../format';
import type { DrawingQA, MaterialInfo } from '../types';
import { DrawingQaDetails, QaBadge, normalizeDrawingQA, qaIdentityText, qaShaShort, truncateText } from './DrawingQa';
import { IconDownload, IconDrawing, IconX } from './icons';
import { normalizeAssumptions, normalizeMaterial } from './MaterialNotes';

export interface DrawingUrls {
  dxfUrl: string;
  svgUrl: string;
  /** PDF sheet (newer backends; empty when absent / blocked by the QA gate). */
  pdfUrl: string;
  /** QA / inspection report JSON (may exist even when publishing was blocked). */
  qaUrl: string;
  /** Semantic MBD model with PMI JSON (may exist even when publishing was blocked). */
  mbdUrl: string;
}

function resolveFileUrl(value: unknown): string {
  return typeof value === 'string' && value.trim() ? fileUrl(value.trim()) : '';
}

/**
 * Resolve the optional drawing URL fields defensively (older backends omit
 * them entirely; imported project files may carry unexpected shapes).
 */
export function pickDrawingUrls(
  src:
    | {
        drawing_dxf_url?: unknown;
        drawing_svg_url?: unknown;
        drawing_pdf_url?: unknown;
        drawing_qa_url?: unknown;
        mbd_url?: unknown;
        revision?: unknown;
        edit?: { at?: unknown } | null;
      }
    | null
    | undefined,
): DrawingUrls {
  return {
    dxfUrl: resolveFileUrl(src?.drawing_dxf_url),
    // Cache-busted with the revision + last edit timestamp so edits refresh the sheet.
    svgUrl: drawingSvgUrl(src),
    pdfUrl: resolveFileUrl(src?.drawing_pdf_url),
    qaUrl: resolveFileUrl(src?.drawing_qa_url),
    mbdUrl: resolveFileUrl(src?.mbd_url),
  };
}

export interface DrawingPreviewModalProps {
  /** SVG drawing path or resolved URL (served from /files/... like STL). */
  svgUrl?: string | null;
  /** DXF drawing path or resolved URL. */
  dxfUrl?: string | null;
  /** PDF drawing path or resolved URL (optional). */
  pdfUrl?: string | null;
  /** QA / inspection report JSON path or resolved URL (optional). */
  qaUrl?: string | null;
  /** Semantic MBD model JSON path or resolved URL (optional). */
  mbdUrl?: string | null;
  /** Structured QA gate payload (optional). */
  qa?: DrawingQA | null;
  /** Drawing export / QA gate error text (optional). */
  drawingError?: string | null;
  /** Part / task id shown in the modal header. */
  taskId?: string | null;
  /** Material shown in the modal meta line ("材料 … · 约 … kg"), optional. */
  material?: MaterialInfo | null;
  /** Estimated mass in kg, optional. */
  massKg?: number | null;
  /** Modeling assumptions rendered as a compact note in the meta line. */
  assumptions?: string[];
  /** When provided, shows an 编辑图纸 action in the footer (opens the drawing editor). */
  onEditDrawing?: (() => void) | null;
  onClose: () => void;
}

export default function DrawingPreviewModal({
  svgUrl,
  dxfUrl,
  pdfUrl,
  qaUrl,
  mbdUrl,
  qa,
  drawingError,
  taskId,
  material,
  massKg,
  assumptions,
  onEditDrawing,
  onClose,
}: DrawingPreviewModalProps) {
  const closeRef = useRef<HTMLButtonElement>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  const svg = resolveFileUrl(svgUrl);
  const dxf = resolveFileUrl(dxfUrl);
  const pdf = resolveFileUrl(pdfUrl);
  const qaHref = resolveFileUrl(qaUrl);
  const mbdHref = resolveFileUrl(mbdUrl);
  const id = typeof taskId === 'string' && taskId.trim() ? taskId.trim() : '';

  const mat = normalizeMaterial(material);
  const massText = formatMass(massKg);
  const notes = normalizeAssumptions(assumptions);
  // Inline summary: drop trailing sentence punctuation so "；" does not double up.
  const notesSummary = notes.map((note) => note.replace(/[。；;.\s]+$/u, '')).join('；');

  const qaNorm = normalizeDrawingQA(qa);
  const qaBadge = !!qaNorm && qaNorm.hasStatus;
  const qaPanel = !!qaNorm && qaNorm.hasContent;
  const qaIdText = qaIdentityText(qaNorm);
  const shaShort = qaShaShort(qaNorm);
  const errText = typeof drawingError === 'string' ? drawingError.trim() : '';
  const blocked = !!qaNorm && (qaNorm.tone === 'fail' || qaNorm.publishable === false);
  const hasQaMeta = qaBadge || !!qaIdText || !!shaShort || !!qaHref || !!mbdHref;
  const hasMeta = !!mat || massText !== '—' || notes.length > 0 || hasQaMeta;

  // Placeholder error lines: drawing error + first QA error lines (blocked only).
  const missingErrorLines: string[] = [];
  if (blocked) {
    if (errText) missingErrorLines.push(errText);
    for (const line of qaNorm?.errorLines ?? []) {
      if (line && !missingErrorLines.includes(line)) missingErrorLines.push(line);
      if (missingErrorLines.length >= 2) break;
    }
  }

  // Esc to close + lock body scroll while the modal is mounted. Focus moves
  // to the close button so keyboard users land inside the dialog and focus is
  // restored to the trigger when it closes.
  useEffect(() => {
    const prevOverflow = document.body.style.overflow;
    const prevFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    document.body.style.overflow = 'hidden';

    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        onCloseRef.current();
      }
    };
    window.addEventListener('keydown', onKey);
    closeRef.current?.focus();

    return () => {
      document.body.style.overflow = prevOverflow;
      window.removeEventListener('keydown', onKey);
      if (prevFocus && document.contains(prevFocus)) prevFocus.focus();
    };
  }, []);

  if (typeof document === 'undefined') return null;

  return createPortal(
    <div
      className="modal-backdrop drawing-backdrop"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div
        className={`modal drawing-modal${hasMeta ? ' has-meta' : ''}${qaPanel ? ' has-qa' : ''}`}
        role="dialog"
        aria-modal="true"
        aria-label="工程图预览"
        onKeyDown={(e) => {
          // Keep Space inside the dialog from reaching the app-wide playback shortcut.
          if (e.key === ' ') e.stopPropagation();
        }}
      >
        <div className="modal-header drawing-head">
          <div className="modal-title-wrap">
            <div className="eyebrow">工程图 · A4 · 第一角画法</div>
            <div className="modal-title">
              <IconDrawing size={18} /> 零件工程图
            </div>
          </div>
          {id ? (
            <span className="badge badge-slate mono drawing-task" title={`任务 ${id}`}>
              {id}
            </span>
          ) : null}
          <button
            ref={closeRef}
            type="button"
            className="icon-btn modal-close"
            onClick={onClose}
            aria-label="关闭工程图"
            title="关闭工程图"
          >
            <IconX size={16} />
          </button>
        </div>

        {qaNorm && qaPanel ? <DrawingQaDetails qa={qaNorm} drawingError={errText} /> : null}

        <div className="drawing-body">
          {svg ? (
            <div className="drawing-sheet">
              <img className="drawing-sheet-img" src={svg} alt="工程图" draggable={false} />
            </div>
          ) : (
            <div className="drawing-missing" role="note">
              <span className="drawing-missing-icon" aria-hidden="true">
                <IconDrawing size={22} />
              </span>
              <b>{blocked ? '工程图未通过 QA 检查' : 'SVG 预览不可用'}</b>
              <span>
                {blocked
                  ? 'QA 校验未通过，工程图已阻止发布。可展开上方 QA 检验详情或下载检验报告查看原因。'
                  : dxf
                    ? '该任务仅提供 DXF 工程图文件，可下载后使用 CAD 软件查看。'
                    : pdf
                      ? '该任务仅提供 PDF 工程图文件，可下载后查看。'
                      : '该任务未提供可预览的工程图文件。'}
              </span>
              {missingErrorLines.length > 0 ? (
                <div className="drawing-missing-errors">
                  {missingErrorLines.map((line, i) => (
                    <span className="drawing-missing-err" key={i}>
                      {truncateText(line, 180)}
                    </span>
                  ))}
                </div>
              ) : null}
              {blocked && qaHref ? (
                <a
                  className="btn btn-sm drawing-missing-link"
                  href={qaHref}
                  download
                  target="_blank"
                  rel="noreferrer"
                  title="下载 QA 检验报告（JSON）"
                >
                  <IconDownload size={13} /> 查看 QA 检验报告
                </a>
              ) : null}
            </div>
          )}
        </div>

        <div className="modal-footer drawing-foot">
          {hasMeta ? (
            <div className="drawing-meta">
              {mat || massText !== '—' ? (
                <span
                  className="drawing-material"
                  title={mat ? materialTooltip(mat) : '估算质量'}
                >
                  {mat ? (
                    <>
                      材料 <b>{mat.name}</b>
                    </>
                  ) : null}
                  {massText !== '—' ? (
                    <>
                      {mat ? ' · ' : ''}约 <b className="mono">{massText}</b>
                    </>
                  ) : null}
                </span>
              ) : null}{' '}
              {notes.length > 0 ? (
                <span
                  className="drawing-assumptions"
                  title={notes.map((note, i) => `${i + 1}. ${note}`).join('\n')}
                >
                  建模假设（{notes.length}）：{notesSummary}
                </span>
              ) : null}{' '}
              {hasQaMeta ? (
                <span className="drawing-qa-meta">
                  <QaBadge qa={qa} />
                  {qaIdText ? (
                    <span className="drawing-qa-id" title="图纸编号与版本">
                      {qaIdText}
                    </span>
                  ) : null}
                  {shaShort ? (
                    <span
                      className="drawing-sha"
                      title={`模型 SHA-256：${qaNorm?.geometrySha256 ?? ''}`}
                    >
                      模型 SHA-256 <span className="mono">{shaShort}</span>
                    </span>
                  ) : null}
                  {qaHref ? (
                    <a
                      className="drawing-meta-link"
                      href={qaHref}
                      download
                      target="_blank"
                      rel="noreferrer"
                      title="下载 QA 检验报告（JSON）"
                    >
                      检验报告
                    </a>
                  ) : null}
                  {mbdHref ? (
                    <a
                      className="drawing-meta-link"
                      href={mbdHref}
                      download
                      target="_blank"
                      rel="noreferrer"
                      title="下载 MBD 语义模型（JSON）"
                    >
                      MBD
                    </a>
                  ) : null}
                </span>
              ) : null}
            </div>
          ) : null}
          <span className="drawing-foot-info" title="A4 横向 · FRONT / TOP / RIGHT / ISO 视图 · 含尺寸与标题栏">
            A4 横向 · FRONT / TOP / RIGHT / ISO
          </span>
          {svg ? (
            <a
              className="btn btn-sm drawing-foot-btn"
              href={svg}
              target="_blank"
              rel="noreferrer"
              title="在新窗口打开 SVG 工程图"
            >
              新窗口打开 SVG ↗
            </a>
          ) : null}
          {dxf ? (
            <a
              className="btn btn-sm drawing-foot-btn"
              href={dxf}
              download
              target="_blank"
              rel="noreferrer"
              title="下载 DXF 工程图文件"
            >
              <IconDownload size={13} /> 下载 DXF
            </a>
          ) : null}
          {svg ? (
            <a
              className="btn btn-sm drawing-foot-btn"
              href={svg}
              download
              target="_blank"
              rel="noreferrer"
              title="下载 SVG 工程图文件"
            >
              <IconDownload size={13} /> 下载 SVG
            </a>
          ) : null}
          {pdf ? (
            <a
              className="btn btn-sm drawing-foot-btn"
              href={pdf}
              download
              target="_blank"
              rel="noreferrer"
              title="下载 PDF 工程图文件"
            >
              <IconDownload size={13} /> 下载 PDF
            </a>
          ) : null}
          {qaHref ? (
            <a
              className="btn btn-sm drawing-foot-btn"
              href={qaHref}
              download
              target="_blank"
              rel="noreferrer"
              title="下载 QA 检验报告（JSON）"
            >
              <IconDownload size={13} /> 检验报告
            </a>
          ) : null}
          {mbdHref ? (
            <a
              className="btn btn-sm drawing-foot-btn"
              href={mbdHref}
              download
              target="_blank"
              rel="noreferrer"
              title="下载 MBD 语义模型（JSON）"
            >
              <IconDownload size={13} /> MBD
            </a>
          ) : null}
          {onEditDrawing ? (
            <button
              type="button"
              className="btn btn-sm drawing-foot-btn drawing-edit-btn"
              onClick={onEditDrawing}
              title="编辑图纸：标题栏 / 技术要求 / 粗糙度 / 形位公差"
            >
              <IconDrawing size={13} /> 编辑图纸
            </button>
          ) : null}
          <button
            type="button"
            className="btn btn-sm btn-primary drawing-foot-btn"
            onClick={onClose}
          >
            关闭
          </button>
        </div>
      </div>
    </div>,
    document.body,
  );
}
