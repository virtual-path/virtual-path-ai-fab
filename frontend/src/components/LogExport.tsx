// AI generation log export buttons (ZIP bundle + Markdown report) shared by the
// chat result card, the failed-generation card and the generation record tab.
// Native exports through POST /api/export into <data>/exports/<task_id>/ —
// no browser download links.
import { ExportButton } from './ui';

export const LOG_EXPORT_TITLE =
  '导出完整生成日志（LLM 原始回复、提示词、每次尝试脚本与报错、CAD 日志、QA/DFM）到导出文件夹';
export const LOG_REPORT_TITLE = '导出 Markdown 格式的 AI 生成日志报告到导出文件夹';

type LogExportVariant = 'chat' | 'error' | 'gen';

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

/** Per-task AI log export buttons; renders nothing when no task id is known. */
export function TaskLogLinks({ taskId, variant = 'chat' }: TaskLogLinksProps) {
  const id = typeof taskId === 'string' ? taskId.trim() : '';
  if (!id) return null;
  const labels = LABELS[variant];
  const btnClass = variant === 'gen' ? 'drawing-btn log-export-btn' : 'chat-drawing-link chat-log-link';
  return (
    <div className={ROW_CLASS[variant]} aria-label="AI 生成日志导出">
      <ExportButton
        className={btnClass}
        taskId={id}
        artifact="ai_log.zip"
        label={labels.bundle}
        title={LOG_EXPORT_TITLE}
        icon={false}
        busyLabel="导出中…"
      />
      <ExportButton
        className={btnClass}
        taskId={id}
        artifact="ai_log.md"
        label={labels.report}
        title={LOG_REPORT_TITLE}
        icon={false}
        busyLabel="导出中…"
      />
    </div>
  );
}
