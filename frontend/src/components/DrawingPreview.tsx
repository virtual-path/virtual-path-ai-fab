// Engineering drawing preview modal (A4 landscape SVG sheet) + URL helpers
// shared by the chat result card and the generation record tab. Rendered
// through a portal so a modal opened from inside a scrolling chat card is
// never clipped by the glass rail.
import { useEffect, useRef } from 'react';
import { createPortal } from 'react-dom';
import { fileUrl } from '../api/client';
import { IconDownload, IconDrawing, IconX } from './icons';

export interface DrawingUrls {
  dxfUrl: string;
  svgUrl: string;
}

/**
 * Resolve the optional drawing URL fields defensively (older backends omit
 * them entirely; imported project files may carry unexpected shapes).
 */
export function pickDrawingUrls(
  src: { drawing_dxf_url?: unknown; drawing_svg_url?: unknown } | null | undefined,
): DrawingUrls {
  const dxf =
    typeof src?.drawing_dxf_url === 'string' && src.drawing_dxf_url.trim()
      ? fileUrl(src.drawing_dxf_url.trim())
      : '';
  const svg =
    typeof src?.drawing_svg_url === 'string' && src.drawing_svg_url.trim()
      ? fileUrl(src.drawing_svg_url.trim())
      : '';
  return { dxfUrl: dxf, svgUrl: svg };
}

export interface DrawingPreviewModalProps {
  /** SVG drawing path or resolved URL (served from /files/... like STL). */
  svgUrl?: string | null;
  /** DXF drawing path or resolved URL. */
  dxfUrl?: string | null;
  /** Part / task id shown in the modal header. */
  taskId?: string | null;
  onClose: () => void;
}

export default function DrawingPreviewModal({
  svgUrl,
  dxfUrl,
  taskId,
  onClose,
}: DrawingPreviewModalProps) {
  const closeRef = useRef<HTMLButtonElement>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  const svg =
    typeof svgUrl === 'string' && svgUrl.trim() ? fileUrl(svgUrl.trim()) : '';
  const dxf =
    typeof dxfUrl === 'string' && dxfUrl.trim() ? fileUrl(dxfUrl.trim()) : '';
  const id = typeof taskId === 'string' && taskId.trim() ? taskId.trim() : '';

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
        className="modal drawing-modal"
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
            <div className="eyebrow">工程图 · A4 · 第三角投影</div>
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
              <b>SVG 预览不可用</b>
              <span>
                {dxf
                  ? '该任务仅提供 DXF 工程图文件，可下载后使用 CAD 软件查看。'
                  : '该任务未提供可预览的工程图文件。'}
              </span>
            </div>
          )}
        </div>

        <div className="modal-footer drawing-foot">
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
