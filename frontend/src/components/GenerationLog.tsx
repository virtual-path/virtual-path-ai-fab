// Generation record: task id, source badges, mesh metrics, attempts (expandable
// errors), modeling params and the build123d script (copyable) for /api/generate.
import { useMemo, useState } from 'react';
import {
  canEditCad,
  drawingRevision,
  hasDrawingEntry,
} from '../drawing';
import { copyText, fmtBytes, fmtCompact, fmtInt, paramValueText } from '../format';
import type { GenerateAttempt, GenerateResponse } from '../types';
import DrawingPreviewModal, { pickDrawingUrls } from './DrawingPreview';
import { DrawingQaDetails, QaBadge, normalizeDrawingQA, qaIdentityText, truncateText } from './DrawingQa';
import InputImage from './InputImage';
import { TaskLogLinks } from './LogExport';
import { AssumptionsBlock, MaterialRow } from './MaterialNotes';
import {
  IconCheck,
  IconChevronDown,
  IconChevronRight,
  IconCopy,
  IconCube,
  IconDownload,
  IconDrawing,
} from './icons';

export interface GenerationLogProps {
  gen: GenerateResponse;
  /** Open the CAD editor for this generation (params + script). */
  onEditCad?: (gen: GenerateResponse) => void;
  /** Open the drawing editor for this generation. */
  onEditDrawing?: (gen: GenerateResponse) => void;
}

function AttemptRow({ attempt }: { attempt: GenerateAttempt }) {
  const [expanded, setExpanded] = useState(false);
  const err = attempt.error ?? '';
  const hasErr = err.trim().length > 0;
  const sourceLabel =
    attempt.source === 'llm' ? 'llm' : attempt.source === 'fallback' ? 'fallback' : attempt.source || '—';
  return (
    <div className={`attempt ${attempt.ok ? 'ok' : 'bad'}`}>
      <div className="attempt-head">
        <span className="attempt-no mono">#{attempt.attempt_no}</span>
        <span className={`badge ${attempt.ok ? 'badge-green' : 'badge-red'}`}>
          {attempt.ok ? '成功' : '失败'}
        </span>
        <span className="badge badge-slate">{sourceLabel}</span>
        <span className="mono muted attempt-ms">{fmtInt(attempt.duration_ms)} ms</span>
        {hasErr ? (
          <button
            type="button"
            className="link-btn attempt-toggle"
            onClick={() => setExpanded((v) => !v)}
            aria-expanded={expanded}
            title={expanded ? '收起错误详情' : '展开错误详情'}
          >
            {expanded ? '收起' : '展开'}
            <IconChevronDown size={12} className={expanded ? 'rot180' : ''} />
          </button>
        ) : null}
      </div>
      {hasErr ? (
        expanded ? (
          <pre className="code-block attempt-pre">{err}</pre>
        ) : (
          <div className="err-preview">{err}</div>
        )
      ) : null}
    </div>
  );
}

export default function GenerationLog({ gen, onEditCad, onEditDrawing }: GenerationLogProps) {
  const [copiedScript, setCopiedScript] = useState(false);
  const [copiedTask, setCopiedTask] = useState(false);
  const [drawingOpen, setDrawingOpen] = useState(false);

  const isLlm = gen.source === 'llm';
  const revision = drawingRevision(gen);
  const editEntry = gen.edit && typeof gen.edit === 'object' ? gen.edit : null;
  const editKindText =
    editEntry?.kind === 'cad'
      ? '已更新参数/脚本并重新建模'
      : editEntry?.kind === 'drawing'
        ? '已更新工程图并重跑 QA'
        : '';
  const revTrim = typeof gen.revision === 'string' ? gen.revision.trim() : '';
  const showEditNote = !!editKindText || (revTrim !== '' && revTrim !== 'A');
  const cadEditable = canEditCad(gen);
  const drawingEditable = hasDrawingEntry(gen);
  const editHistory = Array.isArray(gen.edit_history) ? gen.edit_history : [];
  const editNoteTitle = editHistory
    .map((e) => `${e.revision} · ${e.kind === 'cad' ? 'CAD' : e.kind === 'drawing' ? '图纸' : e.kind}${e.at ? ` · ${e.at}` : ''}`)
    .join('\n');
  const scriptLines = useMemo(() => (gen.script ? gen.script.split('\n').length : 0), [gen.script]);
  const metrics = gen.metrics;
  const bbox = Array.isArray(metrics?.bbox_mm) && metrics.bbox_mm.length === 3 ? metrics.bbox_mm : null;
  const paramEntries = useMemo(() => Object.entries(gen.params ?? {}), [gen.params]);
  const { dxfUrl, svgUrl, pdfUrl, qaUrl, mbdUrl } = pickDrawingUrls(gen);
  const hasDrawing = !!(dxfUrl || svgUrl || pdfUrl);
  const qa = normalizeDrawingQA(gen.drawing_qa);
  const qaIdText = qaIdentityText(qa);
  const hasQaBadge = !!qa && qa.hasStatus;
  // The block also appears when only QA / MBD artefacts exist (blocked drawing).
  const hasDrawingBlock = hasDrawing || !!qaUrl || !!mbdUrl || !!qaIdText || hasQaBadge;
  const drawingError =
    typeof gen.drawing_error === 'string' && gen.drawing_error.trim() ? gen.drawing_error.trim() : '';

  const onCopyScript = async () => {
    const ok = await copyText(gen.script ?? '');
    if (ok) {
      setCopiedScript(true);
      window.setTimeout(() => setCopiedScript(false), 1800);
    }
  };
  const onCopyTask = async () => {
    const ok = await copyText(gen.task_id);
    if (ok) {
      setCopiedTask(true);
      window.setTimeout(() => setCopiedTask(false), 1800);
    }
  };

  return (
    <div className="gen-log">
      <div className="task-line">
        <span className="muted">任务</span>
        <span className="mono task-id">{gen.task_id}</span>
        <button
          type="button"
          className="icon-btn"
          onClick={onCopyTask}
          title="复制任务编号"
          aria-label="复制任务编号"
        >
          {copiedTask ? <IconCheck size={13} /> : <IconCopy size={13} />}
        </button>
      </div>

      <div className="badges">
        <span
          className={`badge ${isLlm ? 'badge-cyan' : 'badge-amber'}`}
          title={
            isLlm
              ? '由 LLM 生成 build123d 脚本并成功执行'
              : '使用预置兜底脚本（未调用 LLM、配置为 cache 或重试耗尽）'
          }
        >
          <span className="badge-dot" />
          {isLlm ? 'LLM 生成' : '兜底缓存'}
        </span>
        <span className="badge badge-slate" title="首次尝试之后的纠错重试次数">
          重试 {fmtInt(gen.retries)}
        </span>
        <span className="badge badge-violet" title={gen.model ? `模型：${gen.model}` : '未调用 LLM'}>
          {gen.model ?? '未调用 LLM'}
        </span>
        {showEditNote ? (
          <span className="badge badge-slate gen-rev-badge" title={editNoteTitle || '当前修订版本'}>
            版本 {revision}
          </span>
        ) : null}
      </div>

      {showEditNote ? (
        <div className="gen-edit-note" role="note" title={editNoteTitle || '当前修订版本'}>
          <b className="mono">版本 {revision}</b> · {editKindText || '修订版本'}
          {editHistory.length > 0 ? ` · 修订 ${editHistory.length} 次` : ''}
        </div>
      ) : null}

      {editHistory.length > 0 ? (
        <details className="script gen-edit-history">
          <summary title="展开 / 收起修订记录">
            <IconChevronRight size={13} className="chev" />
            <span>修订记录</span>
            <span className="muted">（{editHistory.length} 次）</span>
          </summary>
          <ul className="gen-edit-list">
            {editHistory.map((e, i) => (
              <li key={`${e.revision}-${i}`}>
                <b className="mono">版本 {e.revision}</b>
                <span>{e.kind === 'cad' ? 'CAD 参数/脚本' : e.kind === 'drawing' ? '工程图' : e.kind}</span>
                {e.at ? <span className="mono muted">{e.at}</span> : null}
              </li>
            ))}
          </ul>
        </details>
      ) : null}

      <InputImage gen={gen} className="gen-input-image" />

      <TaskLogLinks taskId={gen.task_id} variant="gen" />

      <MaterialRow material={gen.material} massKg={metrics?.mass_kg} variant="gen" />
      <AssumptionsBlock assumptions={gen.assumptions} variant="gen" />

      <div className="kv-grid">
        <div className="kv">
          <div className="k">三角面</div>
          <div className="v mono">{fmtInt(metrics?.triangles)}</div>
        </div>
        <div className="kv">
          <div className="k">体积</div>
          <div className="v mono">{fmtCompact((metrics?.volume_mm3 ?? NaN) / 1000, 1)} cm³</div>
        </div>
        <div className="kv kv-span">
          <div className="k">STL / STEP</div>
          <div className="v mono">
            {fmtBytes(metrics?.stl_bytes)} / {fmtBytes(metrics?.step_bytes)}
          </div>
        </div>
        <div className="kv kv-span">
          <div className="k">包围盒（X × Y × Z）</div>
          <div className="v mono">
            {bbox ? `${bbox.map((v) => Number(v).toFixed(1)).join(' × ')} mm` : '—'}
          </div>
        </div>
      </div>

      {hasDrawingBlock ? (
        <div className="gen-drawing">
          <div className="gen-drawing-head">
            <div className="sub-label">工程图</div>
            <QaBadge qa={gen.drawing_qa} />
          </div>
          {qaIdText ? (
            <div className="gen-drawing-no" title="图纸编号与版本">
              {qaIdText}
            </div>
          ) : null}
          <div className="gen-drawing-row">
            <button
              type="button"
              className="drawing-btn primary"
              onClick={() => setDrawingOpen(true)}
              aria-haspopup="dialog"
              title="在应用内预览工程图"
            >
              <IconDrawing size={13} /> 预览工程图
            </button>
            {dxfUrl ? (
              <a
                className="drawing-btn"
                href={dxfUrl}
                download
                target="_blank"
                rel="noreferrer"
                title="下载 DXF 工程图文件"
              >
                <IconDownload size={12} /> 下载 DXF
              </a>
            ) : null}
            {svgUrl ? (
              <a
                className="drawing-btn"
                href={svgUrl}
                download
                target="_blank"
                rel="noreferrer"
                title="下载 SVG 工程图文件"
              >
                <IconDownload size={12} /> 下载 SVG
              </a>
            ) : null}
            {pdfUrl ? (
              <a
                className="drawing-btn"
                href={pdfUrl}
                download
                target="_blank"
                rel="noreferrer"
                title="下载 PDF 工程图文件"
              >
                <IconDownload size={12} /> 下载 PDF
              </a>
            ) : null}
            {qaUrl ? (
              <a
                className="drawing-btn"
                href={qaUrl}
                download
                target="_blank"
                rel="noreferrer"
                title="下载 QA 检验报告（JSON）"
              >
                <IconDownload size={12} /> 检验报告
              </a>
            ) : null}
            {mbdUrl ? (
              <a
                className="drawing-btn"
                href={mbdUrl}
                download
                target="_blank"
                rel="noreferrer"
                title="下载 MBD 语义模型（JSON）"
              >
                <IconDownload size={12} /> MBD
              </a>
            ) : null}
          </div>
        </div>
      ) : null}
      {!hasDrawing && drawingError ? (
        <div className="gen-drawing-note" title={drawingError}>
          工程图未生成
          {qa?.firstError ? ` · ${truncateText(qa.firstError, 72)}` : ''}
        </div>
      ) : null}

      {qa && qa.hasContent ? <DrawingQaDetails qa={qa} drawingError={drawingError} /> : null}

      {cadEditable || drawingEditable ? (
        <div className="gen-edit-row" aria-label="编辑入口">
          {cadEditable ? (
            <button
              type="button"
              className="drawing-btn gen-edit-btn gen-edit-cad"
              onClick={() => onEditCad?.(gen)}
              title="打开 CAD 编辑器修改参数/材料/建模脚本"
            >
              <IconCube size={12} /> 编辑参数
            </button>
          ) : null}
          {drawingEditable ? (
            <button
              type="button"
              className="drawing-btn gen-edit-btn gen-edit-drawing"
              onClick={() => onEditDrawing?.(gen)}
              title="打开图纸编辑器修改标题栏/技术要求/粗糙度/形位公差"
            >
              <IconDrawing size={12} /> 编辑图纸
            </button>
          ) : null}
        </div>
      ) : null}

      {gen.attempts && gen.attempts.length > 0 ? (
        <details className="script gen-attempts">
          <summary title="展开 / 收起生成尝试">
            <IconChevronRight size={13} className="chev" />
            <span>生成尝试</span>
            <span className="muted">（{gen.attempts.length} 次）</span>
          </summary>
          <div className="attempts gen-attempts-body">
            {gen.attempts.map((a, i) => (
              <AttemptRow key={`${a.attempt_no}-${i}`} attempt={a} />
            ))}
          </div>
        </details>
      ) : null}

      {paramEntries.length > 0 ? (
        <details className="script">
          <summary title="展开 / 收起建模参数">
            <IconChevronRight size={13} className="chev" />
            <span>建模参数</span>
            <span className="muted">（{paramEntries.length} 项）</span>
          </summary>
          <div className="params-grid">
            {paramEntries.map(([key, value]) => (
              <div className="param-item" key={key}>
                <span className="param-key">{key}</span>
                <span className="param-val mono">{paramValueText(value)}</span>
              </div>
            ))}
          </div>
        </details>
      ) : null}

      <details className="script">
        <summary title="展开 / 收起 build123d 脚本">
          <IconChevronRight size={13} className="chev" />
          <span>build123d 脚本</span>
          <span className="muted">（{scriptLines} 行）</span>
        </summary>
        <div className="script-body">
          <div className="script-tools">
            <button
              type="button"
              className="btn btn-sm btn-ghost"
              onClick={() => void onCopyScript()}
              title="复制 build123d 脚本"
            >
              {copiedScript ? <IconCheck size={12} /> : <IconCopy size={12} />}
              {copiedScript ? '已复制' : '复制脚本'}
            </button>
          </div>
          <pre className="code-block script-pre">{gen.script || '# (空脚本)'}</pre>
        </div>
      </details>

      {drawingOpen ? (
        <DrawingPreviewModal
          svgUrl={svgUrl}
          dxfUrl={dxfUrl}
          pdfUrl={pdfUrl}
          qaUrl={qaUrl}
          mbdUrl={mbdUrl}
          qa={gen.drawing_qa}
          drawingError={drawingError}
          taskId={gen.task_id}
          material={gen.material}
          massKg={metrics?.mass_kg}
          assumptions={gen.assumptions}
          onEditDrawing={
            drawingEditable
              ? () => {
                  setDrawingOpen(false);
                  onEditDrawing?.(gen);
                }
              : undefined
          }
          onClose={() => setDrawingOpen(false)}
        />
      ) : null}
    </div>
  );
}
