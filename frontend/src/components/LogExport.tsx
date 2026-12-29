// AI generation log export links (ZIP bundle + Markdown report) shared by the
// chat result card, the failed-generation card and the generation record tab.
// Plain <a download> links: the backend export endpoints are unauthenticated GETs.
import { diagnosticsUrls } from '../api/client';

export const LOG_EXPORT_TITLE =
  '下载完整生成日志（LLM 原始回复、提示词、每次尝试脚本与报错、CAD 日志、QA/DFM）';
export const LOG_REPORT_TITLE = '下载 Markdown 格式的 AI 生成日志报告';

export type LogExportVariant = 'chat' | 'error' | 'gen';

const LABELS: Record<LogExportVariant, { bundle: string; report: string }> = {
  chat: { bundle: '导出 AI 日志', report: '日志报告' },
  error: { bundle: '导出 AI 日志', report: '日志报告' },
  gen: { bundle: 'AI 日志 (ZIP)', report: '日志报告 (MD)' },
};

const ROW_CLASS: Record<LogExportVariant, string> = {
  chat: 'chat-export',
  error: 'chat-error-export',
  gen: 'gen-log-export',
};

export interface TaskLogLinksProps {
  taskId?: string | null;
  /** chat = result card footer, error = failed-generation card, gen = record tab. */
  variant?: LogExportVariant;
}

/** Per-task AI log download links; renders nothing when no task id is known. */
export function TaskLogLinks({ taskId, variant = 'chat' }: TaskLogLinksProps) {
  const id = typeof taskId === 'string' ? taskId.trim() : '';
  if (!id) return null;
  const urls = diagnosticsUrls(id);
  const labels = LABELS[variant];
  const linkClass =
    variant === 'gen' ? 'drawing-btn log-export-btn' : 'chat-drawing-link chat-log-link';
  return (
    <div className={ROW_CLASS[variant]} aria-label="AI 生成日志导出">
      <a
        className={linkClass}
        href={urls.bundle}
        download
        target="_blank"
        rel="noreferrer"
        title={LOG_EXPORT_TITLE}
      >
        {labels.bundle}
      </a>
      <a
        className={linkClass}
        href={urls.report}
        download
        target="_blank"
        rel="noreferrer"
        title={LOG_REPORT_TITLE}
      >
        {labels.report}
      </a>
    </div>
  );
}
