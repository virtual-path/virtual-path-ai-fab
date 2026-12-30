// Native export button: asks the backend to write a task artifact or a
// client-generated text file into `<data>/exports/...` and reports the outcome
// through the global `aifab:export-result` event consumed by App's toast host.
// It never creates <a download>, Blob URLs, window.open or folder pickers.
import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import { api } from '../../api/client';
import { errorMessage } from '../../format';
import type { ExportArtifact, ExportResult } from '../../types';
import { IconExport } from '../workbenchIcons';

/** Window event emitted after every export attempt (success or failure). */
export const EXPORT_RESULT_EVENT = 'aifab:export-result';

export interface ExportFeedbackDetail {
  ok: boolean;
  result?: ExportResult;
  error?: string;
  /** Label of the triggering action, used for error messages. */
  label?: string;
}

/** Dispatch an export outcome to the App-level toast host. */
export function emitExportResult(detail: ExportFeedbackDetail): void {
  if (typeof window === 'undefined') return;
  window.dispatchEvent(new CustomEvent<ExportFeedbackDetail>(EXPORT_RESULT_EVENT, { detail }));
}

export interface ExportFileSpec {
  filename: string;
  content: string;
}

export interface ExportButtonProps {
  /** Task id for backend artifacts (`/api/export`). */
  taskId?: string | null;
  /** Backend artifact name (`drawing.dxf`, `report.html`, `ai_log.zip` …). */
  artifact?: ExportArtifact;
  /** Client-generated text file (`/api/export/file`), static or built on click. */
  file?: ExportFileSpec | (() => ExportFileSpec | Promise<ExportFileSpec>);
  /** Visible label. */
  label: string;
  /** Busy label (default `导出中…`). */
  busyLabel?: string;
  /** Extra class names appended after `.export-btn`. */
  className?: string;
  /** Visual flavour hook (`export-btn--<variant>`), layout is driven by className. */
  variant?: 'default' | 'primary' | 'ghost';
  /** Leading icon; defaults to the export tray glyph; `false` hides it. */
  icon?: ReactNode | false;
  disabled?: boolean;
  title?: string;
  ariaLabel?: string;
  /** Optional explicit callback in addition to the global feedback event. */
  onResult?: (detail: ExportFeedbackDetail) => void;
}

export default function ExportButton({
  taskId,
  artifact,
  file,
  label,
  busyLabel = '导出中…',
  className,
  variant = 'default',
  icon,
  disabled = false,
  title,
  ariaLabel,
  onResult,
}: ExportButtonProps) {
  const [busy, setBusy] = useState(false);
  const aliveRef = useRef(true);
  const busyRef = useRef(false);

  useEffect(() => {
    aliveRef.current = true;
    return () => {
      aliveRef.current = false;
    };
  }, []);

  const run = useCallback(async () => {
    if (busyRef.current || disabled) return;
    busyRef.current = true;
    setBusy(true);
    let detail: ExportFeedbackDetail;
    try {
      let res: ExportResult;
      if (file) {
        const spec = typeof file === 'function' ? await file() : file;
        res = await api.exportTextFile({ filename: spec.filename, content: spec.content });
      } else if (artifact) {
        res = await api.exportTaskArtifact({ task_id: taskId ?? null, artifact });
      } else {
        throw new Error('缺少导出目标');
      }
      detail = { ok: true, result: res, label };
    } catch (err) {
      detail = { ok: false, error: errorMessage(err), label };
    }
    busyRef.current = false;
    if (aliveRef.current) setBusy(false);
    emitExportResult(detail);
    onResult?.(detail);
  }, [artifact, disabled, file, label, onResult, taskId]);

  const leading =
    icon === false ? null : (icon ?? <IconExport size={13} />);

  return (
    <button
      type="button"
      className={`export-btn export-btn--${variant}${busy ? ' is-busy' : ''}${className ? ` ${className}` : ''}`}
      onClick={() => void run()}
      disabled={disabled || busy}
      aria-busy={busy || undefined}
      aria-label={ariaLabel ?? title ?? label}
      title={title ?? label}
    >
      {busy ? <span className="spinner spinner-sm" aria-hidden="true" /> : leading}
      <span>{busy ? busyLabel : label}</span>
    </button>
  );
}
