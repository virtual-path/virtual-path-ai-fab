// Engineering drawing preview modal (A4 landscape SVG sheet) + URL helpers
// shared by the chat result card and the generation record tab. Built on the
// shared Modal primitive (portal, Esc stack, scroll lock, focus restore).
// Artifacts are exported natively through the backend (`POST /api/export`)
// into `<data>/exports/<task_id>/` — no browser downloads or new windows.
import { drawingSvgUrl, fileUrl } from '../api/client';
import { formatMass, materialTooltip } from '../format';
import type { DrawingQA, MaterialInfo } from '../types';
import { DrawingQaDetails, QaBadge, normalizeDrawingQA, qaIdentityText, qaShaShort, truncateText } from './DrawingQa';
import { IconDrawing } from './icons';
import { normalizeAssumptions, normalizeMaterial } from './MaterialNotes';
import { ExportButton, Modal } from './ui';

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
  /** Part / task id shown in the modal header and used for native exports. */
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
  const svg = resolveFileUrl(svgUrl);
  const dxf = resolveFileUrl(dxfUrl);
  const pdf = resolveFileUrl(pdfUrl);
  const qaHref = resolveFileUrl(qaUrl);
  const mbdHref = resolveFileUrl(mbdUrl);
  const id = typeof taskId === 'string' && taskId.trim() ? taskId.trim() : '';
  const canExport = !!id;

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
  const modalClass = `drawing-modal${hasMeta ? ' has-meta' : ''}${qaPanel ? ' has-qa' : ''}`;

  // Placeholder error lines: drawing error + first QA error lines (blocked only).
  const missingErrorLines: string[] = [];
  if (blocked) {
    if (errText) missingErrorLines.push(errText);
    for (const line of qaNorm?.errorLines ?? []) {
      if (line && !missingErrorLines.includes(line)) missingErrorLines.push(line);
      if (missingErrorLines.length >= 2) break;
    }
  }

  const footer = (
    <>
      {hasMeta ? (
        <div className="drawing-meta">
          {mat || massText !== '—' ? (
            <span className="drawing-material" title={mat ? materialTooltip(mat) : '估算质量'}>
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
                <span className="drawing-sha" title={`模型 SHA-256：${qaNorm?.geometrySha256 ?? ''}`}>
                  模型 SHA-256 <span className="mono">{shaShort}</span>
                </span>
              ) : null}
              {qaHref && canExport ? (
                <ExportButton
                  className="drawing-meta-link"
                  taskId={id}
                  artifact="drawing_qa.json"
                  label="导出 QA"
                  ariaLabel="导出 QA 检验报告（JSON）"
                  title="导出 QA 检验报告（JSON）到导出文件夹"
                  icon={false}
                />
              ) : null}
              {mbdHref && canExport ? (
                <ExportButton
                  className="drawing-meta-link"
                  taskId={id}
                  artifact="mbd.json"
                  label="导出 MBD"
                  title="导出 MBD 语义模型（JSON）到导出文件夹"
                  icon={false}
                />
              ) : null}
            </span>
          ) : null}
        </div>
      ) : null}
      <span className="drawing-foot-info" title="A4 横向 · FRONT / TOP / RIGHT / ISO 视图 · 含尺寸与标题栏">
        A4 横向 · FRONT / TOP / RIGHT / ISO
      </span>
      {dxf && canExport ? (
        <ExportButton
          className="btn btn-sm drawing-foot-btn"
          taskId={id}
          artifact="drawing.dxf"
          label="导出 DXF"
          title="导出 DXF 工程图到导出文件夹"
        />
      ) : null}
      {svg && canExport ? (
        <ExportButton
          className="btn btn-sm drawing-foot-btn"
          taskId={id}
          artifact="drawing.svg"
          label="导出 SVG"
          title="导出 SVG 工程图到导出文件夹"
        />
      ) : null}
      {pdf && canExport ? (
        <ExportButton
          className="btn btn-sm drawing-foot-btn"
          taskId={id}
          artifact="drawing.pdf"
          label="导出 PDF"
          title="导出 PDF 工程图到导出文件夹"
        />
      ) : null}
      {qaHref && canExport ? (
        <ExportButton
          className="btn btn-sm drawing-foot-btn"
          taskId={id}
          artifact="drawing_qa.json"
          label="导出 QA 报告"
          title="导出 QA 检验报告（JSON）到导出文件夹"
        />
      ) : null}
      {mbdHref && canExport ? (
        <ExportButton
          className="btn btn-sm drawing-foot-btn"
          taskId={id}
          artifact="mbd.json"
          label="导出 MBD"
          title="导出 MBD 语义模型（JSON）到导出文件夹"
        />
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
      <button type="button" className="btn btn-sm btn-primary drawing-foot-btn" onClick={onClose}>
        关闭
      </button>
    </>
  );

  return (
    <Modal
      onClose={onClose}
      backdropClassName="drawing-backdrop"
      className={modalClass}
      ariaLabel="工程图预览"
      eyebrow="工程图 · A4 · 第一角画法"
      title="零件工程图"
      titleIcon={<IconDrawing size={18} />}
      headerClassName="drawing-head"
      closeLabel="关闭工程图"
      headerExtra={
        id ? (
          <span className="badge badge-slate mono drawing-task" title={`任务 ${id}`}>
            {id}
          </span>
        ) : null
      }
      footer={footer}
      footerClassName="drawing-foot"
    >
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
                ? 'QA 校验未通过，工程图已阻止发布。可展开上方 QA 检验详情，或导出检验报告查看原因。'
                : dxf
                  ? '该任务仅提供 DXF 工程图文件，可导出后在 CAD 软件中查看。'
                  : pdf
                    ? '该任务仅提供 PDF 工程图文件，可导出后查看。'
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
            {blocked && qaHref && canExport ? (
              <ExportButton
                className="btn btn-sm drawing-missing-link"
                taskId={id}
                artifact="drawing_qa.json"
                label="导出 QA 检验报告"
                title="导出 QA 检验报告（JSON）到导出文件夹"
              />
            ) : null}
          </div>
        )}
      </div>
    </Modal>
  );
}
