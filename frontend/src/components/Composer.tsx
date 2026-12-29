// Bottom composer: auto-growing prompt textarea, example popover, inline
// workpiece count, active seed chip, pipeline step buttons and the one-click
// demo button, plus compact live status / error lines.
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import {
  DEMO_STAGE_INDEX,
  EXAMPLE_PROMPTS,
  MATERIAL_OPTIONS,
  STAGE_LABELS,
  STAGE_ORDER,
  STAGE_STATE_LABELS,
  type DemoState,
  type StageErrors,
  type StageStates,
} from '../constants';
import type { GenerateResponse, ProcessResponse, SimulateResponse } from '../types';
import {
  IconAlert,
  IconArrowUpRight,
  IconBolt,
  IconCheck,
  IconChevronDown,
  IconCube,
  IconFileText,
  IconPlay,
  IconRoute,
} from './icons';

export interface ComposerProps {
  prompt: string;
  onPromptChange: (value: string) => void;
  workpiecesText: string;
  onWorkpiecesChange: (value: string) => void;
  onWorkpiecesBlur: () => void;
  workpieces: number;
  seed: number;
  /** Selected material id from MATERIAL_OPTIONS; '' = auto-detect. */
  materialId: string;
  onMaterialChange: (value: string) => void;
  gen: GenerateResponse | null;
  proc: ProcessResponse | null;
  sim: SimulateResponse | null;
  stageState: StageStates;
  stageErrors: StageErrors;
  demo: DemoState;
  onGenerate: () => void;
  onProcess: () => void;
  onSimulate: () => void;
  onReport: () => void;
  onDemo: () => void;
}

/** Textarea line-height in px (must match `.composer-input`). */
const LINE_H = 21;
const MAX_LINES = 4;

export default function Composer({
  prompt,
  onPromptChange,
  workpiecesText,
  onWorkpiecesChange,
  onWorkpiecesBlur,
  workpieces,
  seed,
  materialId,
  onMaterialChange,
  gen,
  proc,
  sim,
  stageState,
  stageErrors,
  demo,
  onGenerate,
  onProcess,
  onSimulate,
  onReport,
  onDemo,
}: ComposerProps) {
  const taRef = useRef<HTMLTextAreaElement>(null);
  const exampleWrapRef = useRef<HTMLDivElement>(null);
  const [examplesOpen, setExamplesOpen] = useState(false);

  const promptOk = prompt.trim().length > 0;
  const anyBusy = STAGE_ORDER.some((s) => stageState[s] === 'running');

  const wpRaw = Number(workpiecesText);
  const wpInvalid =
    workpiecesText.trim() === '' ||
    !Number.isFinite(wpRaw) ||
    wpRaw < 1 ||
    wpRaw > 100 ||
    !Number.isInteger(wpRaw);

  const resize = useCallback(() => {
    const el = taRef.current;
    if (!el) return;
    const maxH = LINE_H * MAX_LINES + 4;
    const minH = LINE_H + 4;
    el.style.height = 'auto';
    const next = Math.min(maxH, Math.max(minH, el.scrollHeight));
    el.style.height = `${next}px`;
    el.style.overflowY = el.scrollHeight > maxH ? 'auto' : 'hidden';
  }, []);

  useLayoutEffect(() => {
    resize();
  }, [prompt, resize]);

  useEffect(() => {
    window.addEventListener('resize', resize);
    return () => window.removeEventListener('resize', resize);
  }, [resize]);

  // Close the example popover on outside click / Escape.
  useEffect(() => {
    if (!examplesOpen) return;
    const onDown = (e: MouseEvent) => {
      if (!exampleWrapRef.current?.contains(e.target as Node | null)) setExamplesOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setExamplesOpen(false);
    };
    document.addEventListener('mousedown', onDown);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDown);
      document.removeEventListener('keydown', onKey);
    };
  }, [examplesOpen]);

  const chooseExample = (example: string) => {
    onPromptChange(example);
    setExamplesOpen(false);
    window.requestAnimationFrame(() => taRef.current?.focus());
  };

  // Restored tasks may carry a material id outside the preset list; keep it
  // selectable instead of letting the native select fall back to "auto".
  const knownMaterial = MATERIAL_OPTIONS.some((opt) => opt.id === materialId);
  const unknownMaterial = materialId !== '' && !knownMaterial;

  const errorStages = STAGE_ORDER.filter((s) => stageState[s] === 'error' && !!stageErrors[s]);
  const demoStage = demo.active && demo.stage ? demo.stage : null;
  const showDone = demo.done && !demo.active;
  const showStageErrors = !demo.error && errorStages.length > 0;
  const hasStatus = !!demoStage || showDone || !!demo.error || showStageErrors;

  return (
    <div className="composer-wrap">
      <div className="composer" role="group" aria-label="任务输入">
        <textarea
          id="prompt-input"
          ref={taRef}
          className="composer-input"
          rows={1}
          value={prompt}
          spellCheck={false}
          placeholder="描述要生产的零件，例如：方形法兰盘，中心孔30mm，四角4个M8安装孔"
          aria-label="零件描述"
          title="Ctrl + Enter 生成模型"
          onChange={(e) => onPromptChange(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
              e.preventDefault();
              if (!anyBusy && promptOk) onGenerate();
            }
          }}
        />

        <div className="composer-bar">
          <div className="composer-left">
            <div className="example-wrap" ref={exampleWrapRef}>
              <button
                type="button"
                className="c-pill example-btn"
                onClick={() => setExamplesOpen((o) => !o)}
                aria-expanded={examplesOpen}
                aria-haspopup="menu"
                title="选择示例零件"
              >
                示例 <IconChevronDown size={13} />
              </button>
              {examplesOpen ? (
                <div className="example-menu" role="menu" aria-label="示例零件">
                  {EXAMPLE_PROMPTS.map((example, i) => (
                    <button
                      key={example}
                      type="button"
                      role="menuitem"
                      className={`example-item ${prompt.trim() === example ? 'active' : ''}`}
                      onClick={() => chooseExample(example)}
                      title={example}
                    >
                      <span className="example-idx mono">{String(i + 1).padStart(2, '0')}</span>
                      <span className="example-text">{example}</span>
                    </button>
                  ))}
                </div>
              ) : null}
            </div>

            <label
              className={`c-wp ${wpInvalid ? 'is-invalid' : ''}`}
              htmlFor="workpieces-input"
              title={wpInvalid ? '工件数量需为 1–100 的整数' : '工件数量（1–100）'}
            >
              <span className="c-wp-label">工件</span>
              <input
                id="workpieces-input"
                className="c-wp-input"
                type="number"
                min={1}
                max={100}
                step={1}
                inputMode="numeric"
                value={workpiecesText}
                onChange={(e) => onWorkpiecesChange(e.target.value)}
                onBlur={onWorkpiecesBlur}
                aria-label="工件数量（1 到 100）"
                aria-invalid={wpInvalid}
              />
              <span className="c-wp-unit">件</span>
            </label>

            <span className="c-seed" title="可在设置中修改">
              种子 <b className="mono">{seed}</b>
            </span>

            <span className="c-select-wrap">
              <select
                id="material-select"
                className={`c-pill c-select${materialId ? ' is-set' : ''}`}
                value={materialId}
                onChange={(e) => onMaterialChange(e.target.value)}
                aria-label="材料"
                title="选择加工材料（自动识别：从描述中识别，缺省 45 钢）"
              >
                {MATERIAL_OPTIONS.map((opt) => (
                  <option key={opt.id || 'auto'} value={opt.id}>
                    {opt.id ? `材料 · ${opt.name}` : '材料 · 自动'}
                  </option>
                ))}
                {unknownMaterial ? (
                  <option value={materialId}>{`材料 · ${materialId}`}</option>
                ) : null}
              </select>
              <IconChevronDown size={12} className="c-select-chev" />
            </span>

            <div className="c-dots" role="group" aria-label="流程进度">
              {STAGE_ORDER.map((stage) => (
                <i
                  key={stage}
                  className={`c-dot dot-${stageState[stage]}`}
                  title={`${STAGE_LABELS[stage]}：${STAGE_STATE_LABELS[stageState[stage]]}`}
                />
              ))}
            </div>
          </div>

          <div className="composer-right">
            <button
              type="button"
              className="c-step"
              onClick={onGenerate}
              disabled={anyBusy || !promptOk}
              title={
                !promptOk
                  ? '请先输入零件描述'
                  : '调用 LLM 生成 build123d 脚本并导出 STL / STEP（Ctrl+Enter）'
              }
            >
              {stageState.generate === 'running' ? (
                <span className="spinner spinner-sm" />
              ) : (
                <IconCube size={14} />
              )}
              <span>生成模型</span>
            </button>
            <button
              type="button"
              className="c-step"
              onClick={onProcess}
              disabled={anyBusy || !gen}
              title={
                gen
                  ? '根据零件参数生成工艺路线（需先通过 CAD 与工程图 QA 并确认验证产线回放）'
                  : '请先生成模型'
              }
            >
              {stageState.process === 'running' ? (
                <span className="spinner spinner-sm" />
              ) : (
                <IconRoute size={14} />
              )}
              <span>生成工序</span>
            </button>
            <button
              type="button"
              className="c-step"
              onClick={onSimulate}
              disabled={anyBusy || !proc}
              title={
                proc
                  ? `按 ${workpieces} 件工件运行产线仿真（需已确认验证产线回放）`
                  : '请先生成工序'
              }
            >
              {stageState.simulate === 'running' ? (
                <span className="spinner spinner-sm" />
              ) : (
                <IconPlay size={14} />
              )}
              <span>运行仿真</span>
            </button>
            <button
              type="button"
              className="c-step"
              onClick={onReport}
              disabled={anyBusy || !sim}
              title={sim ? '生成可行性报告并打开报告面板' : '请先运行仿真'}
            >
              {stageState.report === 'running' ? (
                <span className="spinner spinner-sm" />
              ) : (
                <IconFileText size={14} />
              )}
              <span>生成报告</span>
            </button>
            <button
              type="button"
              className="btn btn-demo btn-demo-sm"
              onClick={onDemo}
              disabled={anyBusy || !promptOk}
              title="一键演示：生成模型与工程图 → 通过 QA 后确认是否验证产线回放 → 生成工序 → 运行仿真 → 生成报告"
            >
              {demo.active ? <span className="spinner" /> : <IconBolt size={15} />}
              <span>{demo.active ? '演示进行中…' : '一键演示'}</span>
              {!demo.active ? <IconArrowUpRight size={14} /> : null}
            </button>
          </div>
        </div>

        {hasStatus ? (
          <div className="composer-status">
            {demoStage ? (
              <div className="c-status-row" role="status">
                <span className="spinner spinner-dark spinner-sm" />
                <span>
                  演示进行中 · {STAGE_LABELS[demoStage]}（{DEMO_STAGE_INDEX[demoStage]}/4）
                </span>
              </div>
            ) : null}

            {showDone ? (
              <div className="c-done" role="status">
                <IconCheck size={13} /> 一键演示完成
              </div>
            ) : null}

            {demo.error ? (
              <div className="c-alert c-alert-error" role="alert">
                <IconAlert size={13} />
                <span>
                  <b>演示中断：</b>
                  {demo.error}
                </span>
              </div>
            ) : (
              errorStages.map((stage) => (
                <div className="c-alert c-alert-error" key={stage} role="alert">
                  <IconAlert size={13} />
                  <span>
                    <b>{STAGE_LABELS[stage]}失败：</b>
                    {stageErrors[stage]}
                  </span>
                </div>
              ))
            )}
          </div>
        ) : null}
      </div>
    </div>
  );
}
