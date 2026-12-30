// Right-rail AI chat transcript: welcome card, user bubbles, live assistant
// cards (stage timeline + streaming code + elapsed timer), result cards with
// quick actions, and static restored history. Purely presentational — all
// pipeline orchestration lives in App.
import { memo, useEffect, useRef, useState } from 'react';
import {
  fmtBboxDim,
  fmtDurationMs,
  fmtStageMs,
  sumAttemptMs,
  type ChatAssistantItem,
  type ChatCodeMode,
  type ChatItem,
  type ChatStage,
  type ChatUserItem,
} from '../chat';
import { EXAMPLE_PROMPTS } from '../constants';
import {
  canEditCad,
  drawingRevision,
  hasDrawingEntry,
  lineGateOf,
  qaPassed,
  type LineGate,
} from '../drawing';
import { copyText, fmtInt, fmtNum, fmtPct, formatMass, paramValueText } from '../format';
import { useElapsedSeconds } from '../hooks';
import type {
  GenerateResponse,
  ProcessResponse,
  ReportResponse,
  SimulateResponse,
} from '../types';
import DrawingPreviewModal, { pickDrawingUrls } from './DrawingPreview';
import { QaBadge, normalizeDrawingQA, truncateText } from './DrawingQa';
import { LineChoiceCard, QaBlockedCard } from './GateCards';
import InputImage from './InputImage';
import { TaskLogLinks } from './LogExport';
import { AssumptionsBlock, MaterialRow } from './MaterialNotes';
import {
  IconAlert,
  IconCheck,
  IconChevronRight,
  IconClock,
  IconCopy,
  IconCube,
  IconDrawing,
  IconRefresh,
  IconSettings,
  IconX,
} from './icons';
import { SourceBadge } from './KpiPanel';
import { opMeta } from './ProcessChain';

export interface ChatActions {
  /** Click on a welcome example chip — fills the composer prompt, never auto-runs. */
  onPickExample: (text: string) => void;
  onProcess: () => void;
  onSimulate: () => void;
  onReport: () => void;
  onOpenReport: (report: ReportResponse) => void;
  onViewPart: () => void;
  /** Open the CAD editor for a generation result (params + script). */
  onEditCad?: (gen: GenerateResponse) => void;
  /** Open the drawing editor for a generation result. */
  onEditDrawing?: (gen: GenerateResponse) => void;
  /** Choice card: confirm and run 工艺 → 仿真 → 报告. */
  onVerifyLine?: () => void;
  /** Choice card: skip line verification for now. */
  onSkipLine?: () => void;
  /** Blocked / failed card: regenerate the model from the current prompt. */
  onRegenerate?: () => void;
  /** Failed card: open Settings → 模型 to configure / switch the LLM. */
  onOpenModelSettings?: () => void;
}

export interface ChatPanelProps {
  items: ChatItem[];
  busy: boolean;
  hasProc: boolean;
  hasSim: boolean;
  actions: ChatActions;
  /** Last known task id in App state; fallback for failed generation items without one. */
  taskId?: string | null;
  /** Latest generation of the active task — drives the line-verification gate cards. */
  gen?: GenerateResponse | null;
  /** True while the user still has to choose 验证产线回放 / 暂不验证. */
  awaitingLineChoice?: boolean;
  /** True after the user confirmed line verification. */
  lineConfirmed?: boolean;
}

// --- Small helpers -----------------------------------------------------------

function pad2(n: number): string {
  return String(n).padStart(2, '0');
}

function clockText(ts: number): string {
  const d = new Date(ts);
  if (Number.isNaN(d.getTime())) return '';
  return `${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
}

function shorten(text: string, max: number): string {
  return text.length > max ? `${text.slice(0, max)}…` : text;
}

// --- Live bits ---------------------------------------------------------------

function LiveTimer({ startedAt }: { startedAt: number }) {
  const seconds = useElapsedSeconds(startedAt);
  return (
    <span className="chat-live-time mono">
      <IconClock size={11} /> 已用时 {seconds.toFixed(1)} s
    </span>
  );
}

const CODE_TIPS = ['正在推理零件特征…', '正在编写 build123d 建模脚本…', '正在检查几何可行性…'];
const SKELETON_WIDTHS = [58, 84, 70, 92, 46, 66];

function LiveCodePanel({
  code,
  mode,
  cursor,
}: {
  code: string;
  mode: ChatCodeMode;
  cursor: boolean;
}) {
  const preRef = useRef<HTMLPreElement>(null);
  const hasCode = code.trim().length > 0;
  const fallback = mode === 'fallback';
  const [tip, setTip] = useState(0);

  useEffect(() => {
    if (hasCode) return;
    const id = window.setInterval(() => setTip((v) => v + 1), 1600);
    return () => window.clearInterval(id);
  }, [hasCode]);

  useEffect(() => {
    const el = preRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [code]);

  const tipText = fallback ? '正在载入缓存脚本' : CODE_TIPS[tip % CODE_TIPS.length];
  const stateText = hasCode ? '流式输出' : fallback ? '缓存兜底' : '推理中';

  return (
    <div className="chat-code" data-mode={hasCode ? 'stream' : fallback ? 'fallback' : 'skeleton'}>
      <div className="chat-code-head">
        <span className="chat-code-dots" aria-hidden="true">
          <i />
          <i />
          <i />
        </span>
        <span className="chat-code-file">build123d_script.py</span>
        <span className="chat-code-state">{stateText}</span>
      </div>
      {hasCode ? (
        <pre className="chat-code-body" ref={preRef}>
          {code}
          {cursor ? <span className="chat-cursor" aria-hidden="true" /> : null}
        </pre>
      ) : (
        <>
          <div className="chat-skel" aria-hidden="true">
            {SKELETON_WIDTHS.map((w, i) => (
              <i key={i} style={{ width: `${w}%` }} />
            ))}
          </div>
          <div className="chat-code-tip" role="status">
            <i className="chat-tip-dot" aria-hidden="true" />
            {tipText}
          </div>
        </>
      )}
    </div>
  );
}

// --- Stage timeline ----------------------------------------------------------

function StageIcon({ status }: { status: ChatStage['status'] }) {
  if (status === 'running') return <span className="spinner spinner-sm chat-stage-spin" />;
  if (status === 'done') {
    return (
      <span className="chat-stage-badge ok">
        <IconCheck size={11} />
      </span>
    );
  }
  if (status === 'error') {
    return (
      <span className="chat-stage-badge bad">
        <IconX size={11} />
      </span>
    );
  }
  return <i className="chat-stage-dot" aria-hidden="true" />;
}

function StageList({ stages }: { stages: ChatStage[] }) {
  if (stages.length === 0) return null;
  return (
    <ol className="chat-stages">
      {stages.map((s) => (
        <li key={s.id} className={`chat-stage is-${s.status}`}>
          <span className="chat-stage-icon">
            <StageIcon status={s.status} />
          </span>
          <div className="chat-stage-body">
            <div className="chat-stage-row">
              <span className="chat-stage-label">{s.label}</span>
              {s.status === 'error' ? (
                <span className="chat-stage-fail">
                  {s.attempt ? `尝试 #${s.attempt} 失败` : '失败'}
                </span>
              ) : null}
              {s.status === 'done' && typeof s.durationMs === 'number' ? (
                <span className="chat-stage-dur mono">{fmtStageMs(s.durationMs)}</span>
              ) : null}
            </div>
            {s.status === 'error' && s.error ? (
              <details className="chat-stage-details">
                <summary>查看错误信息</summary>
                <pre>{s.error}</pre>
              </details>
            ) : null}
          </div>
        </li>
      ))}
    </ol>
  );
}

// --- Result pieces -----------------------------------------------------------

function ScriptDetails({ script }: { script: string }) {
  const [copied, setCopied] = useState(false);
  const lines = script ? script.split('\n').length : 0;

  const copy = async () => {
    const ok = await copyText(script);
    if (ok) {
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    }
  };

  return (
    <details className="script chat-script">
      <summary title="展开 / 收起 build123d 脚本">
        <IconChevronRight size={13} className="chev" />
        <span>查看 build123d 脚本</span>
        <span className="muted">（{lines} 行）</span>
      </summary>
      <div className="script-body">
        <div className="script-tools">
          <button
            type="button"
            className="btn btn-sm btn-ghost"
            onClick={() => void copy()}
            title="复制 build123d 脚本"
          >
            {copied ? <IconCheck size={12} /> : <IconCopy size={12} />}
            {copied ? '已复制' : '复制脚本'}
          </button>
        </div>
        <pre className="code-block script-pre">{script || '# (空脚本)'}</pre>
      </div>
    </details>
  );
}

function ParamsSummary({ params }: { params: Record<string, unknown> | null | undefined }) {
  const entries = Object.entries(params ?? {});
  if (entries.length === 0) return null;
  return (
    <div className="chat-params" title="建模参数">
      {entries.map(([key, value]) => {
        const text = paramValueText(value);
        return (
          <span className="chat-param" key={key} title={`${key} = ${text}`}>
            <i>{key}</i>=<b className="mono">{shorten(text, 24)}</b>
          </span>
        );
      })}
    </div>
  );
}

function GenResult({
  gen,
  elapsedMs,
  busy,
  hasProc,
  actions,
  editable,
}: {
  gen: GenerateResponse;
  elapsedMs?: number;
  busy: boolean;
  hasProc: boolean;
  actions: ChatActions;
  /** Only the latest generation of the active task can be edited. */
  editable: boolean;
}) {
  const attemptsMs = sumAttemptMs(gen);
  const totalMs = attemptsMs > 0 ? attemptsMs : (elapsedMs ?? 0);
  const retries =
    typeof gen.retries === 'number' && Number.isFinite(gen.retries)
      ? Math.max(0, Math.round(gen.retries))
      : 0;
  const m = gen.metrics;
  const bbox = Array.isArray(m?.bbox_mm) && m.bbox_mm.length === 3 ? m.bbox_mm : null;
  const massText = formatMass(m?.mass_kg);
  const sourceText = gen.source === 'llm' ? 'LLM' : '兜底缓存';
  const [drawingOpen, setDrawingOpen] = useState(false);
  const { dxfUrl, svgUrl, pdfUrl, qaUrl, mbdUrl } = pickDrawingUrls(gen);
  const hasDrawing = !!(dxfUrl || svgUrl || pdfUrl);
  const drawingError =
    typeof gen.drawing_error === 'string' && gen.drawing_error.trim() ? gen.drawing_error.trim() : '';
  const qa = normalizeDrawingQA(gen.drawing_qa);
  const qaFirstError = qa?.firstError ?? '';
  // When the QA gate blocked publishing, keep the muted note and append the
  // first QA error (truncated); the full message stays in the title tooltip.
  const drawingNoteTitle = [drawingError, qaFirstError].filter(Boolean).join('\n');
  const showDrawingNote = !hasDrawing && (!!drawingError || !!qaFirstError);

  // Revision / edit note: shown once the task was edited through /edit (or carries a non-A revision).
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
  const editHistory = Array.isArray(gen.edit_history) ? gen.edit_history : [];
  const editNoteTitle = editHistory
    .map((e) => `${e.revision} · ${e.kind === 'cad' ? 'CAD' : e.kind === 'drawing' ? '图纸' : e.kind}${e.at ? ` · ${e.at}` : ''}`)
    .join('\n');
  const editQaLabel = qa?.label || (qa?.tone === 'warn' ? 'QA 有警告' : qa?.tone === 'ok' ? 'QA 通过' : '');
  const cadEditable = editable && canEditCad(gen);
  const drawingEditable = editable && hasDrawingEntry(gen);
  const paramCount = Object.keys(gen.params ?? {}).length;

  return (
    <>
      <div className="chat-chips" aria-label="生成结果摘要">
        <span className="chat-chip">
          <span className="chat-chip-k">耗时</span>
          <b>{totalMs > 0 ? fmtDurationMs(totalMs) : '—'}</b>
        </span>
        <span className="chat-chip">
          <span className="chat-chip-k">重试</span>
          <b>{retries}</b>
        </span>
        <span className="chat-chip">
          <span className="chat-chip-k">三角面</span>
          <b>{fmtInt(m?.triangles)}</b>
        </span>
        <span className="chat-chip">
          <span className="chat-chip-k">包围盒</span>
          <b>{bbox ? `${bbox.map((v) => fmtBboxDim(Number(v))).join(' × ')} mm` : '—'}</b>
        </span>
        {massText !== '—' ? (
          <span className="chat-chip" title="按材料密度与实体体积估算">
            <span className="chat-chip-k">重量</span>
            <b>约 {massText}</b>
          </span>
        ) : null}
        <span className="chat-chip">
          <span className="chat-chip-k">来源</span>
          <b>{sourceText}</b>
        </span>
      </div>

      <InputImage gen={gen} />
      <MaterialRow material={gen.material} massKg={m?.mass_kg} variant="chat" />
      <AssumptionsBlock assumptions={gen.assumptions} variant="chat" />

      {retries > 0 ? (
        <div className="chat-note">
          <IconRefresh size={12} /> 已自动修复并重试 {retries} 次
        </div>
      ) : null}

      {paramCount > 0 ? (
        <details className="script chat-script chat-params-details">
          <summary title="展开 / 收起建模参数">
            <IconChevronRight size={13} className="chev" />
            <span>参数</span>
            <span className="muted">（{paramCount} 项）</span>
          </summary>
          <div className="chat-params-body">
            <ParamsSummary params={gen.params} />
          </div>
        </details>
      ) : null}
      <ScriptDetails script={gen.script ?? ''} />

      {showEditNote ? (
        <div className="chat-edit-note" role="note" title={editNoteTitle || '当前修订版本'}>
          <span className="chat-edit-rev mono">版本 {revision}</span>
          <span className="chat-edit-text">{editKindText || '修订版本'}</span>
          {editQaLabel ? <span className="chat-edit-qa">· {editQaLabel}</span> : null}
          {editHistory.length > 0 ? (
            <span className="chat-edit-count">· 修订 {editHistory.length} 次</span>
          ) : null}
        </div>
      ) : null}

      {hasDrawing ? (
        <div className="chat-drawing" aria-label="工程图文件">
          <div className="chat-drawing-head">
            <span className="chat-drawing-k">
              <IconDrawing size={12} /> 工程图
            </span>
            <span className="chat-drawing-head-right">
              <QaBadge qa={gen.drawing_qa} />
              <span className="chat-drawing-sub">
                A4 · 第一角画法{showEditNote ? ` · 版本 ${revision}` : ''}
              </span>
            </span>
          </div>
          <div className="chat-drawing-row">
            <button
              type="button"
              className="chat-drawing-view"
              onClick={() => setDrawingOpen(true)}
              aria-haspopup="dialog"
              title="在应用内预览工程图"
            >
              <IconDrawing size={13} /> 查看工程图
            </button>
            {dxfUrl ? (
              <a
                className="chat-drawing-link"
                href={dxfUrl}
                download
                target="_blank"
                rel="noreferrer"
                title="下载 DXF 工程图文件"
              >
                下载 DXF ↗
              </a>
            ) : null}
            {svgUrl ? (
              <a
                className="chat-drawing-link"
                href={svgUrl}
                download
                target="_blank"
                rel="noreferrer"
                title="下载 SVG 工程图文件"
              >
                下载 SVG ↗
              </a>
            ) : null}
            {pdfUrl ? (
              <a
                className="chat-drawing-link"
                href={pdfUrl}
                download
                target="_blank"
                rel="noreferrer"
                title="下载 PDF 工程图文件"
              >
                下载 PDF ↗
              </a>
            ) : null}
          </div>
        </div>
      ) : null}
      {showDrawingNote ? (
        <div className="chat-drawing-note" title={drawingNoteTitle}>
          工程图未生成{qaFirstError ? ` · ${truncateText(qaFirstError, 64)}` : ''}
        </div>
      ) : null}

      <TaskLogLinks taskId={gen.task_id} variant="chat" />

      <div className="chat-actions">
        {!hasProc ? (
          <button
            type="button"
            className="chat-action"
            onClick={actions.onProcess}
            disabled={busy}
            title={busy ? '当前有任务运行中，请稍候' : '根据零件参数推导工艺路线'}
          >
            生成工序 ↗
          </button>
        ) : null}
        {cadEditable ? (
          <button
            type="button"
            className="chat-action ghost chat-edit-cad"
            onClick={() => actions.onEditCad?.(gen)}
            disabled={busy}
            title={busy ? '当前有任务运行中，请稍候' : '打开 CAD 编辑器修改参数/材料/建模脚本'}
          >
            <IconCube size={12} /> 编辑参数
          </button>
        ) : null}
        {drawingEditable ? (
          <button
            type="button"
            className="chat-action ghost chat-edit-drawing"
            onClick={() => actions.onEditDrawing?.(gen)}
            disabled={busy}
            title={busy ? '当前有任务运行中，请稍候' : '打开图纸编辑器修改标题栏/技术要求/粗糙度/形位公差'}
          >
            <IconDrawing size={12} /> 编辑图纸
          </button>
        ) : null}
        <button
          type="button"
          className="chat-action ghost"
          onClick={actions.onViewPart}
          title="切换到零件预览视图"
        >
          <IconCube size={12} /> 查看模型
        </button>
      </div>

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
          massKg={m?.mass_kg}
          assumptions={gen.assumptions}
          onEditDrawing={
            drawingEditable
              ? () => {
                  setDrawingOpen(false);
                  actions.onEditDrawing?.(gen);
                }
              : undefined
          }
          onClose={() => setDrawingOpen(false)}
        />
      ) : null}
    </>
  );
}

function ProcessResult({
  proc,
  busy,
  hasProc,
  actions,
}: {
  proc: ProcessResponse;
  busy: boolean;
  hasProc: boolean;
  actions: ChatActions;
}) {
  const familyLabel = typeof proc.family_label === 'string' ? proc.family_label.trim() : '';
  const hasEquip = proc.steps.some(
    (step) => typeof step.equipment?.name === 'string' && step.equipment.name.trim().length > 0,
  );
  return (
    <>
      {familyLabel ? (
        <div className="chat-family-row">
          <span
            className="family-pill"
            title={proc.family ? `工艺族：${proc.family}` : '工艺族'}
          >
            {familyLabel}
          </span>
        </div>
      ) : null}
      <div className={`chat-stations${hasEquip ? ' has-equip' : ''}`}>
        {proc.steps.map((step, i) => {
          const meta = opMeta(step.op);
          const stationId = step.station || `S${i + 1}`;
          const equipName =
            typeof step.equipment?.name === 'string' ? step.equipment.name.trim() : '';
          const equipModel =
            typeof step.equipment?.model_id === 'string' ? step.equipment.model_id.trim() : '';
          const equipTitle = equipName
            ? equipModel && equipModel !== equipName
              ? `${equipName} · ${equipModel}`
              : equipName
            : '';
          const title = [
            `${stationId} ${meta.label}`,
            equipTitle,
            step.description || step.name,
          ]
            .filter(Boolean)
            .join(' · ');
          return (
            <div
              className={`chat-station${equipName ? ' has-equip' : ''}`}
              key={`${step.station}-${i}`}
              title={title}
            >
              <span className="chat-station-id mono">{stationId}</span>{' '}
              <span className="chat-station-op">{meta.label}</span>
              {equipName ? (
                <>
                  {' '}
                  <span className="chat-station-sep" aria-hidden="true">
                    ·
                  </span>{' '}
                  <span className="chat-station-equip">{equipName}</span>
                </>
              ) : null}
            </div>
          );
        })}
      </div>
      {proc.summary ? <div className="chat-summary">{proc.summary}</div> : null}
      <div className="chat-actions">
        <button
          type="button"
          className="chat-action"
          onClick={actions.onSimulate}
          disabled={busy || !hasProc}
          title={busy ? '当前有任务运行中，请稍候' : '按当前工件数运行产线仿真'}
        >
          运行仿真 ↗
        </button>
      </div>
    </>
  );
}

function SimResult({
  sim,
  busy,
  hasSim,
  actions,
}: {
  sim: SimulateResponse;
  busy: boolean;
  hasSim: boolean;
  actions: ChatActions;
}) {
  const k = sim.kpi;
  return (
    <>
      <div className="chat-badges">
        <SourceBadge sim={sim} />
      </div>
      <div className="chat-stats">
        <div className="chat-stat">
          <div className="chat-stat-k">节拍</div>
          <div className="chat-stat-v">
            {fmtNum(k.cycle_time, 1)}
            <span className="u"> s</span>
          </div>
        </div>
        <div className="chat-stat">
          <div className="chat-stat-k">NG 率</div>
          <div className="chat-stat-v">{fmtPct(k.ng_rate, 1)}</div>
        </div>
        <div className="chat-stat">
          <div className="chat-stat-k">瓶颈</div>
          <div className="chat-stat-v">{k.bottleneck || '—'}</div>
        </div>
      </div>
      <div className="chat-actions">
        <button
          type="button"
          className="chat-action"
          onClick={actions.onReport}
          disabled={busy || !hasSim}
          title={busy ? '当前有任务运行中，请稍候' : '生成可行性报告并打开报告面板'}
        >
          查看报告 ↗
        </button>
      </div>
    </>
  );
}

function ReportResult({ report, actions }: { report: ReportResponse; actions: ChatActions }) {
  const feasible = report.verdict === 'FEASIBLE';
  const verdictText = report.verdict_label || (feasible ? '可行' : '有条件可行');
  const finding = Array.isArray(report.findings) && report.findings.length > 0 ? report.findings[0] : '';
  return (
    <>
      <div className="chat-verdict-row">
        <span className={`chat-verdict ${feasible ? 'ok' : 'warn'}`}>
          <i aria-hidden="true" />
          {verdictText}
        </span>
      </div>
      {finding ? (
        <div className="chat-finding" title={finding}>
          {finding}
        </div>
      ) : null}
      <div className="chat-actions">
        <button
          type="button"
          className="chat-action"
          onClick={() => actions.onOpenReport(report)}
          title="打开可行性报告面板"
        >
          打开报告面板 ↗
        </button>
      </div>
    </>
  );
}

// --- Message rows ------------------------------------------------------------

function UserMessage({ item }: { item: ChatUserItem }) {
  const meta = [
    typeof item.workpieces === 'number' ? `工件 ${item.workpieces}` : null,
    typeof item.seed === 'number' ? `种子 ${item.seed}` : null,
    clockText(item.at) || null,
  ]
    .filter((part): part is string => !!part)
    .join(' · ');
  return (
    <div className="chat-msg user">
      <div className="chat-user-bubble">{item.text}</div>
      {meta ? <div className="chat-user-meta">{meta}</div> : null}
    </div>
  );
}

function WelcomeMessage({ actions }: { actions: ChatActions }) {
  return (
    <div className="chat-msg ai chat-welcome">
      <div className="chat-avatar" aria-hidden="true">
        AI
      </div>
      <div className="chat-body">
        <div className="chat-card">
          <div className="chat-head">
            <span className="chat-name">AI-Fab 助手</span>
          </div>
          <div className="chat-welcome-text">
            描述零件，我会生成 CAD 与 MBD 工程图并执行 QA 门禁；通过后由你确认是否验证产线回放（工序 → 仿真 → 报告）。
          </div>
          <div className="chat-suggests" aria-label="示例零件">
            {EXAMPLE_PROMPTS.map((example) => (
              <button
                key={example}
                type="button"
                className="chat-suggest"
                onClick={() => actions.onPickExample(example)}
                title={example}
              >
                {example}
              </button>
            ))}
          </div>
          <div className="chat-hint">点击底部「一键演示」或「生成模型」开始</div>
        </div>
      </div>
    </div>
  );
}

const LIVE_TEXT: Record<ChatAssistantItem['kind'], string> = {
  generate: '正在生成…',
  process: '正在推导工序…',
  simulate: '正在运行仿真…',
  report: '正在生成报告…',
};

const FAIL_TEXT: Record<ChatAssistantItem['kind'], string> = {
  generate: '生成模型失败',
  process: '生成工序失败',
  simulate: '运行仿真失败',
  report: '生成报告失败',
};

function resultTitle(item: ChatAssistantItem): string | null {
  if (item.gen) {
    return item.gen.source === 'llm'
      ? `建模完成 · 由 ${item.gen.model || 'LLM'} 生成`
      : '建模完成 · 兜底缓存脚本';
  }
  if (item.proc) return `工序路线已生成 · ${item.proc.steps.length} 道工序`;
  if (item.sim) return '仿真推演完成';
  if (item.report) return '可行性报告已生成';
  return null;
}

function AssistantMessage({
  item,
  busy,
  hasProc,
  hasSim,
  actions,
  fallbackTaskId,
  editable,
}: {
  item: ChatAssistantItem;
  busy: boolean;
  hasProc: boolean;
  hasSim: boolean;
  actions: ChatActions;
  fallbackTaskId?: string | null;
  editable?: boolean;
}) {
  const live = item.live;
  const failed = !live && !!item.error;
  const kind = item.kind;
  // Failed generation cards offer the AI log export when a task id is known
  // (SSE `task` event, reused task, or App state as a last resort).
  const failedLogTaskId =
    failed && kind === 'generate'
      ? item.taskId !== undefined
        ? item.taskId
        : (fallbackTaskId ?? null)
      : null;
  const title = live || failed ? null : resultTitle(item);
  const llmRunning = item.stages.some((s) => s.key === 'llm' && s.status === 'running');
  const showLiveCode = live && kind === 'generate';
  const tail = item.codeTail ?? '';
  const codeMode: ChatCodeMode =
    item.codeMode === 'fallback'
      ? 'fallback'
      : item.codeMode === 'stream' && tail.trim().length > 0
        ? 'stream'
        : 'skeleton';

  return (
    <div className={`chat-msg ai${live ? ' live' : ''}${failed ? ' is-error' : ''}`}>
      <div className="chat-avatar" aria-hidden="true">
        AI
      </div>
      <div className="chat-body">
        <div className={`chat-card${live ? ' is-live' : ''}${failed ? ' is-error' : ''}`}>
          <div className="chat-head">
            {live ? (
              <>
                <span className="chat-headline">
                  <b>AI-Fab</b> {LIVE_TEXT[kind]}
                </span>
                <span className="chat-live-dots" aria-hidden="true">
                  <i />
                  <i />
                  <i />
                </span>
              </>
            ) : (
              <>
                <span className="chat-name">AI-Fab</span>
                {failed ? <span className="chat-fail-tag">失败</span> : null}
                <span className="chat-time mono">{clockText(item.at)}</span>
              </>
            )}
          </div>

          {title ? <div className="chat-title">{title}</div> : null}
          {failed ? <div className="chat-title is-error">{FAIL_TEXT[kind]}</div> : null}

          {failed ? (
            <div className="chat-error" role="alert">
              <div className="chat-error-msg">
                <IconAlert size={13} />
                <span>{item.error}</span>
              </div>
              {item.errorDetail ? (
                <details className="chat-err-detail">
                  <summary>查看详细错误</summary>
                  <pre>{item.errorDetail}</pre>
                </details>
              ) : null}
              {actions.onRegenerate || actions.onOpenModelSettings ? (
                <div className="chat-error-actions">
                  {kind === 'generate' && actions.onRegenerate ? (
                    <button
                      type="button"
                      className="chat-error-btn is-primary"
                      onClick={actions.onRegenerate}
                      disabled={busy}
                      title={busy ? '当前有任务运行中，请稍候' : '使用当前描述重新生成模型'}
                    >
                      <IconRefresh size={12} /> 重试
                    </button>
                  ) : null}
                  {actions.onOpenModelSettings ? (
                    <button
                      type="button"
                      className="chat-error-btn"
                      onClick={actions.onOpenModelSettings}
                      title="打开 设置 → 模型，配置 LLM 或切换为自动/实时模式"
                    >
                      <IconSettings size={12} /> 配置模型
                    </button>
                  ) : null}
                </div>
              ) : null}
              <TaskLogLinks taskId={failedLogTaskId} variant="error" />
            </div>
          ) : null}

          {item.stages.length > 0 ? <StageList stages={item.stages} /> : null}

          {showLiveCode ? (
            <LiveCodePanel code={tail} mode={codeMode} cursor={live && llmRunning} />
          ) : null}

          {live ? (
            <div className="chat-live-meta">
              <LiveTimer startedAt={item.startedAt} />
              <span className="chat-live-engine">
                {kind === 'generate' ? 'AI 正在建模' : 'AI-Fab 流水线'}
              </span>
            </div>
          ) : null}

          {!live && !failed && item.gen ? (
            <GenResult
              gen={item.gen}
              elapsedMs={item.elapsedMs}
              busy={busy}
              hasProc={hasProc}
              actions={actions}
              editable={editable !== false}
            />
          ) : null}
          {!live && !failed && item.proc ? (
            <ProcessResult proc={item.proc} busy={busy} hasProc={hasProc} actions={actions} />
          ) : null}
          {!live && !failed && item.sim ? (
            <SimResult sim={item.sim} busy={busy} hasSim={hasSim} actions={actions} />
          ) : null}
          {!live && !failed && item.report ? (
            <ReportResult report={item.report} actions={actions} />
          ) : null}
        </div>
      </div>
    </div>
  );
}

const ChatMessage = memo(function ChatMessage({
  item,
  busy,
  hasProc,
  hasSim,
  actions,
  fallbackTaskId,
  editable,
}: {
  item: ChatItem;
  busy: boolean;
  hasProc: boolean;
  hasSim: boolean;
  actions: ChatActions;
  fallbackTaskId?: string | null;
  editable?: boolean;
}) {
  if (item.role === 'user') return <UserMessage item={item} />;
  return (
    <AssistantMessage
      item={item}
      busy={busy}
      hasProc={hasProc}
      hasSim={hasSim}
      actions={actions}
      fallbackTaskId={fallbackTaskId}
      editable={editable}
    />
  );
});

// --- Scroll container --------------------------------------------------------

export default function ChatPanel({
  items,
  busy,
  hasProc,
  hasSim,
  actions,
  taskId,
  gen,
  awaitingLineChoice,
}: ChatPanelProps) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const stickRef = useRef(true);
  const prevLenRef = useRef(0);

  // Gate cards: hidden while any stage runs so the choice only appears once
  // generation + drawing QA have settled.
  const gate: LineGate | null = gen ? lineGateOf(gen) : null;
  const showChoice = !!gen && !!gate && gate.passed && !!awaitingLineChoice && !busy;
  const showBlocked = !!gen && !!gate && (gate.state === 'blocked' || gate.state === 'legacy') && !busy;
  const gatePassed = !!gen && qaPassed(gen);

  // Follow new content only when the reader is near the bottom (or a new
  // message was just appended); scrolling up pauses auto-scroll.
  useEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    if (items.length > prevLenRef.current) stickRef.current = true;
    prevLenRef.current = items.length;
    if (stickRef.current) el.scrollTop = el.scrollHeight;
  }, [items]);

  // Reveal the gate card whenever it appears / changes (new result, edit, choice re-opened).
  useEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    if (showChoice || showBlocked) {
      stickRef.current = true;
      el.scrollTop = el.scrollHeight;
    }
  }, [
    showChoice,
    showBlocked,
    awaitingLineChoice,
    gen?.task_id,
    gen?.revision,
    gen?.edit?.at,
    gatePassed,
  ]);

  const handleScroll = () => {
    const el = scrollRef.current;
    if (!el) return;
    stickRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 72;
  };

  // Only the latest completed generation is editable (edits always target the current task state).
  let latestGenItemId: string | null = null;
  for (const item of items) {
    if (item.role === 'assistant' && item.kind === 'generate' && item.gen && !item.live) {
      latestGenItemId = item.id;
    }
  }

  return (
    <div
      className="panel-scroll rail-body chat-panel"
      role="tabpanel"
      id="rail-panel-chat"
      aria-labelledby="rail-tab-chat"
      ref={scrollRef}
      onScroll={handleScroll}
    >
      {items.length === 0 ? <WelcomeMessage actions={actions} /> : null}
      {items.map((item) => (
        <ChatMessage
          key={item.id}
          item={item}
          busy={busy}
          hasProc={hasProc}
          hasSim={hasSim}
          actions={actions}
          fallbackTaskId={taskId}
          editable={item.id === latestGenItemId}
        />
      ))}

      {showChoice && gen ? (
        <LineChoiceCard
          gen={gen}
          disabled={busy}
          onVerify={() => actions.onVerifyLine?.()}
          onSkip={() => actions.onSkipLine?.()}
          onEditCad={() => actions.onEditCad?.(gen)}
          onEditDrawing={() => actions.onEditDrawing?.(gen)}
        />
      ) : null}

      {showBlocked && gen && gate ? (
        <QaBlockedCard
          gen={gen}
          gate={gate}
          disabled={busy}
          onEditCad={() => actions.onEditCad?.(gen)}
          onEditDrawing={() => actions.onEditDrawing?.(gen)}
          onRegenerate={() => actions.onRegenerate?.()}
        />
      ) : null}
    </div>
  );
}
