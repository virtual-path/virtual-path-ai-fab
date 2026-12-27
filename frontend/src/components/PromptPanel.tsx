// Left panel: prompt + examples, workpiece count, action buttons with live
// pipeline status, process chain, generation attempt log + script, LLM strip.
import { useMemo, useState } from 'react';
import {
  DEMO_STAGE_INDEX,
  EXAMPLE_PROMPTS,
  STAGE_LABELS,
  STAGE_ORDER,
  STAGE_SHORT,
  STAGE_STATE_LABELS,
  type DemoState,
  type StageErrors,
  type StageStates,
} from '../constants';
import { copyText, fmtBytes, fmtCompact, fmtInt, paramValueText } from '../format';
import type {
  GenerateAttempt,
  GenerateResponse,
  HealthResponse,
  ProcessResponse,
  SimulateResponse,
} from '../types';
import ProcessChain from './ProcessChain';
import {
  IconAlert,
  IconBolt,
  IconCheck,
  IconChevronDown,
  IconChevronRight,
  IconCopy,
  IconCube,
  IconFileText,
  IconPlay,
  IconRoute,
  IconSettings,
  IconSparkles,
} from './icons';

export interface PromptPanelProps {
  prompt: string;
  onPromptChange: (value: string) => void;
  workpiecesText: string;
  onWorkpiecesChange: (value: string) => void;
  onWorkpiecesBlur: () => void;
  workpieces: number;
  gen: GenerateResponse | null;
  proc: ProcessResponse | null;
  sim: SimulateResponse | null;
  taskId: string | null;
  stageState: StageStates;
  stageErrors: StageErrors;
  demo: DemoState;
  health: HealthResponse | null;
  onGenerate: () => void;
  onProcess: () => void;
  onSimulate: () => void;
  onDemo: () => void;
  onReport: () => void;
  onOpenSettings: () => void;
}

// ---------------------------------------------------------------------------
// Generation log pieces
// ---------------------------------------------------------------------------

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

function GenerationLog({ gen }: { gen: GenerateResponse }) {
  const [copiedScript, setCopiedScript] = useState(false);
  const [copiedTask, setCopiedTask] = useState(false);

  const isLlm = gen.source === 'llm';
  const scriptLines = useMemo(() => (gen.script ? gen.script.split('\n').length : 0), [gen.script]);
  const metrics = gen.metrics;
  const bbox = Array.isArray(metrics?.bbox_mm) && metrics.bbox_mm.length === 3 ? metrics.bbox_mm : null;
  const paramEntries = useMemo(() => Object.entries(gen.params ?? {}), [gen.params]);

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
      </div>

      <div className="kv-grid">
        <div className="kv">
          <div className="k">三角面</div>
          <div className="v">{fmtInt(metrics?.triangles)}</div>
        </div>
        <div className="kv">
          <div className="k">体积</div>
          <div className="v">{fmtCompact((metrics?.volume_mm3 ?? NaN) / 1000, 1)} cm³</div>
        </div>
        <div className="kv">
          <div className="k">STL / STEP</div>
          <div className="v">
            {fmtBytes(metrics?.stl_bytes)} / {fmtBytes(metrics?.step_bytes)}
          </div>
        </div>
        <div className="kv kv-span">
          <div className="k">包围盒（X × Y × Z）</div>
          <div className="v">
            {bbox ? `${bbox.map((v) => Number(v).toFixed(1)).join(' × ')} mm` : '—'}
          </div>
        </div>
      </div>

      {gen.attempts && gen.attempts.length > 0 ? (
        <div className="attempts">
          <div className="sub-label">生成尝试（{gen.attempts.length}）</div>
          {gen.attempts.map((a, i) => (
            <AttemptRow key={`${a.attempt_no}-${i}`} attempt={a} />
          ))}
        </div>
      ) : null}

      {paramEntries.length > 0 ? (
        <details className="script">
          <summary>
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
        <summary>
          <IconChevronRight size={13} className="chev" />
          <span>build123d 脚本</span>
          <span className="muted">（{scriptLines} 行 · 点击展开）</span>
        </summary>
        <div className="script-body">
          <div className="script-tools">
            <button type="button" className="btn btn-sm btn-ghost" onClick={onCopyScript}>
              {copiedScript ? <IconCheck size={12} /> : <IconCopy size={12} />}
              {copiedScript ? '已复制' : '复制脚本'}
            </button>
          </div>
          <pre className="code-block script-pre">{gen.script || '# (空脚本)'}</pre>
        </div>
      </details>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Panel
// ---------------------------------------------------------------------------

export default function PromptPanel({
  prompt,
  onPromptChange,
  workpiecesText,
  onWorkpiecesChange,
  onWorkpiecesBlur,
  workpieces,
  gen,
  proc,
  sim,
  taskId,
  stageState,
  stageErrors,
  demo,
  health,
  onGenerate,
  onProcess,
  onSimulate,
  onDemo,
  onReport,
  onOpenSettings,
}: PromptPanelProps) {
  const anyBusy = STAGE_ORDER.some((s) => stageState[s] === 'running');
  const reportReady = !!sim && !!(sim.task_id || taskId);
  const promptOk = prompt.trim().length > 0;
  const llm = health?.llm ?? null;

  const errorStages = STAGE_ORDER.filter((s) => stageState[s] === 'error' && !!stageErrors[s]);
  const workpiecesInvalid = (() => {
    const n = Number(workpiecesText);
    return !Number.isFinite(n) || n < 1 || n > 100 || !Number.isInteger(n);
  })();

  return (
    <div className="panel-scroll">
      {/* Prompt ----------------------------------------------------------- */}
      <section className="section">
        <div className="section-title">零件描述</div>
        <textarea
          id="prompt-input"
          className="textarea"
          rows={3}
          value={prompt}
          spellCheck={false}
          placeholder="用一句话描述零件，例如：方形法兰盘，中心孔30mm，四角4个M8安装孔"
          onChange={(e) => onPromptChange(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
              e.preventDefault();
              if (!anyBusy && promptOk) onGenerate();
            }
          }}
          aria-label="零件描述"
        />
        <div className="prompt-foot">
          <span className="muted">Ctrl + Enter 快速生成</span>
          <span className="muted mono">{prompt.length} 字</span>
        </div>

        <div className="sub-label">示例零件（点击填入）</div>
        <div className="chips">
          {EXAMPLE_PROMPTS.map((example, i) => (
            <button
              key={example}
              type="button"
              className={`chip ${prompt.trim() === example ? 'active' : ''}`}
              onClick={() => onPromptChange(example)}
              title={example}
              aria-pressed={prompt.trim() === example}
            >
              <span className="chip-idx mono">{i + 1}</span>
              <span>{example}</span>
            </button>
          ))}
        </div>
      </section>

      {/* Workpieces + actions --------------------------------------------- */}
      <section className="section">
        <div className="section-title">生产参数</div>
        <div className="field-row">
          <label className="field-label-inline" htmlFor="workpieces-input">
            工件数量
          </label>
          <input
            id="workpieces-input"
            className={`input num-input ${workpiecesInvalid ? 'is-invalid' : ''}`}
            type="number"
            min={1}
            max={100}
            step={1}
            inputMode="numeric"
            value={workpiecesText}
            onChange={(e) => onWorkpiecesChange(e.target.value)}
            onBlur={onWorkpiecesBlur}
            aria-label="工件数量（1 到 100）"
          />
          <span className="muted">件（1–100）</span>
          <span className="seed-tag" title="仿真随机种子固定为 42">
            种子 <span className="mono">42</span>
          </span>
        </div>
        {workpiecesInvalid ? (
          <div className="field-help warn-text">
            请输入 1–100 的整数，当前将按 {workpieces} 件执行。
          </div>
        ) : null}

        <div className="actions">
          <button
            type="button"
            className="btn btn-primary"
            onClick={onGenerate}
            disabled={anyBusy || !promptOk}
            title={!promptOk ? '请先输入零件描述' : '调用 LLM 生成 build123d 脚本并导出 STL / STEP（Ctrl+Enter）'}
          >
            {stageState.generate === 'running' ? <span className="spinner" /> : <IconCube size={15} />}
            生成模型
          </button>
          <button
            type="button"
            className="btn"
            onClick={onProcess}
            disabled={anyBusy || !gen}
            title={gen ? '根据零件特征与参数生成工艺路线' : '请先生成模型'}
          >
            {stageState.process === 'running' ? <span className="spinner" /> : <IconRoute size={15} />}
            生成工序
          </button>
          <button
            type="button"
            className="btn"
            onClick={onSimulate}
            disabled={anyBusy || !proc}
            title={proc ? `运行 ${workpieces} 件工件的产线仿真` : '请先生成工序'}
          >
            {stageState.simulate === 'running' ? <span className="spinner" /> : <IconPlay size={15} />}
            运行仿真
          </button>
          <button
            type="button"
            className="btn"
            onClick={onReport}
            disabled={anyBusy || !reportReady}
            title={reportReady ? '生成可行性报告（JSON）并打开报告面板' : '请先运行仿真'}
          >
            {stageState.report === 'running' ? <span className="spinner" /> : <IconFileText size={15} />}
            生成报告
          </button>
          <button
            type="button"
            className="btn btn-demo btn-span"
            onClick={onDemo}
            disabled={anyBusy || !promptOk}
            title="一键依次执行：生成模型 → 生成工序 → 运行仿真 → 生成报告"
          >
            {demo.active ? <span className="spinner" /> : <IconBolt size={16} />}
            {demo.active ? '演示进行中…' : '一键演示'}
          </button>
        </div>

        {/* Step status */}
        <div className="stepper" role="list" aria-label="流程状态">
          {STAGE_ORDER.map((stage, i) => {
            const st = stageState[stage];
            return (
              <div
                key={stage}
                role="listitem"
                className={`step-pill step-${st}`}
                title={`${i + 1}. ${STAGE_LABELS[stage]}：${STAGE_STATE_LABELS[st]}`}
                aria-label={`${STAGE_LABELS[stage]}：${STAGE_STATE_LABELS[st]}`}
              >
                <span className="step-dot" />
                <span className="step-text">
                  {i + 1}. {STAGE_SHORT[stage]}
                </span>
              </div>
            );
          })}
        </div>

        {demo.active && demo.stage ? (
          <div className="alert alert-info demo-alert">
            <span className="spinner" />
            <div>
              <b>一键演示进行中</b> · {STAGE_LABELS[demo.stage]}（{DEMO_STAGE_INDEX[demo.stage]}/4）…
            </div>
          </div>
        ) : null}
        {demo.done ? (
          <div className="alert alert-ok">
            <IconCheck size={14} />
            <div>
              <b>一键演示完成</b> · 模型、工序、仿真与报告均已就绪
            </div>
          </div>
        ) : null}
        {demo.error ? (
          <div className="alert alert-error">
            <IconAlert size={14} />
            <div>
              <b>演示中断：</b>
              {demo.error}
            </div>
          </div>
        ) : (
          errorStages.map((stage) => (
            <div className="alert alert-error" key={stage}>
              <IconAlert size={14} />
              <div>
                <b>{STAGE_LABELS[stage]}失败：</b>
                {stageErrors[stage]}
              </div>
            </div>
          ))
        )}
      </section>

      {/* Process chain ---------------------------------------------------- */}
      <section className="section">
        <div className="section-title">工艺路线</div>
        {proc ? (
          <ProcessChain proc={proc} />
        ) : (
          <div className="placeholder">
            尚未生成工序。{gen ? '点击「生成工序」按零件特征推导工位与工艺。' : '先生成模型，再生成工序。'}
          </div>
        )}
      </section>

      {/* Generation log --------------------------------------------------- */}
      <section className="section">
        <div className="section-title">生成记录</div>
        {gen ? (
          <GenerationLog gen={gen} />
        ) : (
          <div className="placeholder">
            尚未生成模型。点击「生成模型」或「一键演示」后，这里会显示来源、重试次数、每次尝试与 build123d 脚本。
          </div>
        )}
      </section>

      {/* LLM strip -------------------------------------------------------- */}
      <section className="section">
        <div className="section-title">LLM 引擎</div>
        <div className="llm-strip">
          <div className="llm-strip-main">
            <div className="llm-strip-title">
              <IconSparkles size={13} /> 文本 → build123d
            </div>
            <div className="llm-strip-val">
              {llm ? (
                <>
                  <span className={`badge ${llm.configured ? 'badge-green' : 'badge-amber'}`}>
                    {llm.mode}
                  </span>
                  <span className="mono llm-model" title={llm.base_url || undefined}>
                    {llm.model || (llm.mode === 'cache' ? '离线兜底' : '未指定模型')}
                  </span>
                  <span className={`llm-flag ${llm.configured ? 'ok' : 'warn'}`}>
                    {llm.configured ? '已配置 Key' : '未配置 Key'}
                  </span>
                </>
              ) : (
                <span className="muted">后端未连接，无法读取 LLM 配置</span>
              )}
            </div>
          </div>
          <button type="button" className="btn btn-sm btn-ghost" onClick={onOpenSettings}>
            <IconSettings size={13} /> 设置
          </button>
        </div>
      </section>
    </div>
  );
}
