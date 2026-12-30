// Bottom composer: auto-growing prompt textarea, reference-image upload /
// preview + vision-check chip, example popover, inline workpiece count, active
// seed chip, pipeline step buttons and the one-click demo button, plus compact
// live status / error lines.
// Collapsing folds it into a compact single-line bar. The collapse/expand
// toggle (.composer-toggle) is absolutely pinned to the composer's bottom-right
// corner in both states, so it never moves when the composer folds or unfolds.
import { useCallback, useEffect, useLayoutEffect, useRef, useState, type ChangeEvent } from 'react';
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
  VISION_STATUS_TEXT,
  attachmentGate,
  attachmentWarning,
  formatImageBytes,
  visionTooltip,
  type ImageAttachment,
} from '../vision';
import {
  IconAlert,
  IconArrowUpRight,
  IconBolt,
  IconCheck,
  IconChevronDown,
  IconCube,
  IconFileText,
  IconInfo,
  IconPlay,
  IconRefresh,
  IconRoute,
  IconX,
} from './icons';
import { IconChevronUp, IconImagePlus } from './workbenchIcons';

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
  /** True when the composer is folded into the compact single-line bar. */
  collapsed?: boolean;
  /** Flip the folded state (toggle button stays anchored in the bottom-right corner). */
  onToggleCollapsed?: () => void;
  /** Reference image attached to the next generation (with its vision-check state). */
  attachment?: ImageAttachment | null;
  /** Inline validation error for the last picked / dropped image. */
  imageError?: string | null;
  onPickImageFile?: (file: File) => void;
  onRemoveImage?: () => void;
  onRecheckVision?: () => void;
  onDismissImageError?: () => void;
  onOpenModelSettings?: () => void;
}

/** Textarea line-height in px (must match `.composer-input`). */
const LINE_H = 21;
const MAX_LINES = 4;

const IMAGE_ACCEPT = 'image/png,image/jpeg,image/webp';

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
  collapsed = false,
  onToggleCollapsed,
  attachment = null,
  imageError = null,
  onPickImageFile,
  onRemoveImage,
  onRecheckVision,
  onDismissImageError,
  onOpenModelSettings,
}: ComposerProps) {
  const taRef = useRef<HTMLTextAreaElement>(null);
  const exampleWrapRef = useRef<HTMLDivElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const [examplesOpen, setExamplesOpen] = useState(false);

  const promptOk = prompt.trim().length > 0;
  const anyBusy = STAGE_ORDER.some((s) => stageState[s] === 'running');

  // Vision gate: while the probe runs, generate actions wait (disabled).
  const visionChecking = !!attachment && (attachment.status === 'checking' || attachment.status === 'idle');
  const visionWarning = attachment && !visionChecking ? attachmentWarning(attachment) : '';
  const gate = attachmentGate(attachment);
  const stripWarning =
    attachment && !visionChecking
      ? visionWarning || (gate.ok ? '' : gate.message)
      : '';
  const canOpenSettings =
    !!attachment &&
    (attachment.status === 'unsupported' || attachment.status === 'unknown' || attachment.status === 'error');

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
  }, [prompt, resize, collapsed]);

  useEffect(() => {
    window.addEventListener('resize', resize);
    return () => window.removeEventListener('resize', resize);
  }, [resize]);

  // Close the example popover on outside click / Escape; collapse also closes it.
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

  useEffect(() => {
    if (collapsed) setExamplesOpen(false);
  }, [collapsed]);

  const chooseExample = (example: string) => {
    onPromptChange(example);
    setExamplesOpen(false);
    window.requestAnimationFrame(() => taRef.current?.focus());
  };

  const openFilePicker = () => fileRef.current?.click();
  const handleFileChange = (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files && e.target.files[0];
    // Reset so picking the same file again still fires onChange.
    e.target.value = '';
    if (file) onPickImageFile?.(file);
  };

  // Restored tasks may carry a material id outside the preset list; keep it
  // selectable instead of letting the native select fall back to "auto".
  const knownMaterial = MATERIAL_OPTIONS.some((opt) => opt.id === materialId);
  const unknownMaterial = materialId !== '' && !knownMaterial;

  const errorStages = STAGE_ORDER.filter((s) => stageState[s] === 'error' && !!stageErrors[s]);
  const firstErrorStage = errorStages.length > 0 ? errorStages[0] : null;
  const demoStage = demo.active && demo.stage ? demo.stage : null;
  const showDone = demo.done && !demo.active;
  const showStageErrors = !demo.error && errorStages.length > 0;
  const hasStatus = !!demoStage || showDone || !!demo.error || showStageErrors;

  // Compact status summary shown inside the folded bar.
  const miniStatus = demoStage
    ? `演示中 · ${STAGE_LABELS[demoStage]}（${DEMO_STAGE_INDEX[demoStage]}/4）`
    : showDone
      ? '一键演示完成'
      : demo.error
        ? '演示中断'
        : firstErrorStage
          ? `${STAGE_LABELS[firstErrorStage]}失败`
          : '';
  const miniStatusError = !demoStage && !showDone && (!!demo.error || !!firstErrorStage);
  const miniStatusTitle = demo.error
    ? demo.error
    : firstErrorStage
      ? `${STAGE_LABELS[firstErrorStage]}失败：${stageErrors[firstErrorStage]}`
      : undefined;

  const generateTitle = visionChecking
    ? '正在检查模型视觉能力，请稍候…'
    : !promptOk
      ? '请先输入零件描述'
      : attachment
        ? '按参考图与文字描述生成零件（Ctrl+Enter）'
        : '调用 LLM 生成 build123d 脚本并导出 STL / STEP（Ctrl+Enter）';
  const demoTitle = visionChecking
    ? '正在检查模型视觉能力，请稍候…'
    : '一键演示：生成模型与工程图 → 通过 QA 后确认是否验证产线回放 → 生成工序 → 运行仿真 → 生成报告';

  const fileInput = onPickImageFile ? (
    <input
      ref={fileRef}
      type="file"
      className="composer-file-input"
      accept={IMAGE_ACCEPT}
      tabIndex={-1}
      aria-hidden="true"
      onChange={handleFileChange}
    />
  ) : null;

  const toggleButton = onToggleCollapsed ? (
    <button
      type="button"
      className="composer-toggle"
      onClick={onToggleCollapsed}
      aria-label={collapsed ? '展开输入区' : '收起输入区'}
      aria-expanded={!collapsed}
      aria-controls="composer-panel"
      title={collapsed ? '展开输入区' : '收起输入区'}
    >
      {collapsed ? <IconChevronUp size={16} /> : <IconChevronDown size={16} />}
    </button>
  ) : null;

  // --- Folded: compact single-line bar ---------------------------------------
  if (collapsed) {
    return (
      <div className="composer-wrap is-mini">
        <div
          className="composer composer-mini"
          id="composer-panel"
          role="group"
          aria-label="任务输入（已收起）"
        >
          <div className="composer-mini-main">
            {attachment ? (
              <span
                className={`composer-mini-thumb is-${attachment.status}`}
                title={`${attachment.name} · ${VISION_STATUS_TEXT[attachment.status]}`}
              >
                <img src={attachment.dataUrl} alt="参考图" />
              </span>
            ) : null}
            <span className="composer-mini-prompt" title={prompt}>
              {prompt.trim() || '描述要生产的零件…'}
            </span>
            <span className="composer-mini-meta" title="工件数量与仿真种子">
              工件 <b className="mono">{workpieces}</b> 件 · 种子 <b className="mono">{seed}</b>
            </span>
            {miniStatus ? (
              <span
                className={`composer-mini-status${miniStatusError ? ' is-error' : ''}`}
                role="status"
                title={miniStatusTitle}
              >
                {miniStatusError ? <IconAlert size={12} /> : null}
                {miniStatus}
              </span>
            ) : null}
            {imageError ? (
              <span className="composer-mini-status is-error" role="alert" title={imageError}>
                <IconAlert size={12} />
                图片无效
              </span>
            ) : null}
          </div>
          <div className="composer-mini-actions">
            {onPickImageFile ? (
              <button
                type="button"
                className="composer-add-image composer-add-image-mini"
                onClick={openFilePicker}
                aria-label="上传参考图片"
                title="上传参考图片（也可拖拽到窗口或 Ctrl+V 粘贴）"
              >
                <IconImagePlus size={15} />
              </button>
            ) : null}
            <button
              type="button"
              className="c-step"
              onClick={onGenerate}
              disabled={anyBusy || !promptOk || visionChecking}
              title={generateTitle}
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
              className="btn btn-demo btn-demo-sm"
              onClick={onDemo}
              disabled={anyBusy || !promptOk || visionChecking}
              title={demoTitle}
            >
              {demo.active ? <span className="spinner" /> : <IconBolt size={15} />}
              <span>{demo.active ? '演示中…' : '一键演示'}</span>
            </button>
          </div>
          {fileInput}
          {toggleButton}
        </div>
      </div>
    );
  }

  // --- Expanded: full composer ------------------------------------------------
  const visionStatus = attachment ? attachment.status : null;
  return (
    <div className="composer-wrap">
      <div className="composer" id="composer-panel" role="group" aria-label="任务输入">
        {toggleButton}
        {fileInput}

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
              if (!anyBusy && promptOk && !visionChecking) onGenerate();
            }
          }}
        />

        {imageError ? (
          <div className="image-error" role="alert">
            <IconAlert size={13} />
            <span>{imageError}</span>
            {onDismissImageError ? (
              <button
                type="button"
                className="image-error-close"
                onClick={onDismissImageError}
                aria-label="关闭图片提示"
                title="关闭"
              >
                <IconX size={12} />
              </button>
            ) : null}
          </div>
        ) : null}

        {attachment && visionStatus ? (
          <div className={`image-attachment is-${visionStatus}`} aria-label="参考图片与视觉检查">
            <div className="image-attach-main">
              <span className="image-thumb">
                <img src={attachment.dataUrl} alt="参考图片预览" />
              </span>
              <div className="image-meta">
                <div className="image-name-row">
                  <span className="image-name" title={attachment.name}>
                    {attachment.name}
                  </span>
                  <span className="image-facts mono">
                    {formatImageBytes(attachment.bytes)}
                    {attachment.width && attachment.height
                      ? ` · ${attachment.width}×${attachment.height}`
                      : ''}
                  </span>
                </div>
                <div className="image-status-row">
                  <span
                    className={`vision-chip is-${visionStatus}`}
                    data-status={visionStatus}
                    title={visionTooltip(attachment)}
                  >
                    {visionStatus === 'checking' || visionStatus === 'idle' ? (
                      <span className="spinner spinner-sm" />
                    ) : visionStatus === 'ok' ? (
                      <IconCheck size={12} />
                    ) : visionStatus === 'unsupported' ? (
                      <IconAlert size={12} />
                    ) : (
                      <IconInfo size={12} />
                    )}
                    <span>{VISION_STATUS_TEXT[visionStatus]}</span>
                  </span>
                  <span
                    className="image-mode-note"
                    title={
                      attachment.vision?.model
                        ? `视觉检查模型：${attachment.vision.model}`
                        : '尚未通过视觉能力检查'
                    }
                  >
                    {attachment.vision?.model
                      ? `模型 ${attachment.vision.model}${attachment.vision.mode ? ` · ${attachment.vision.mode}` : ''}`
                      : '按图生成前需通过视觉检查'}
                  </span>
                </div>
              </div>
              <div className="image-attach-actions">
                {onRecheckVision ? (
                  <button
                    type="button"
                    className="icon-btn vision-recheck"
                    onClick={onRecheckVision}
                    disabled={visionChecking}
                    aria-label="重新检查视觉能力"
                    title="重新检查当前模型的视觉能力"
                  >
                    <IconRefresh size={14} />
                  </button>
                ) : null}
                {onRemoveImage ? (
                  <button
                    type="button"
                    className="icon-btn image-remove"
                    onClick={onRemoveImage}
                    aria-label="移除参考图片"
                    title="移除参考图片"
                  >
                    <IconX size={14} />
                  </button>
                ) : null}
              </div>
            </div>
            {stripWarning ? (
              <div className="image-warning" role="alert">
                <IconAlert size={13} />
                <span>{stripWarning}</span>
                {canOpenSettings && onOpenModelSettings ? (
                  <button
                    type="button"
                    className="image-settings-link"
                    onClick={onOpenModelSettings}
                    title="打开 设置 → 模型，配置支持视觉的模型"
                  >
                    去设置 → 模型
                  </button>
                ) : null}
              </div>
            ) : null}
          </div>
        ) : null}

        <div className="composer-bar">
          <div className="composer-left">
            {onPickImageFile ? (
              <button
                type="button"
                className="c-pill composer-add-image"
                onClick={openFilePicker}
                aria-label="上传参考图片"
                title="上传参考图片（也可拖拽到窗口或 Ctrl+V 粘贴）"
              >
                <IconImagePlus size={14} />
                <span>参考图</span>
              </button>
            ) : null}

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
              disabled={anyBusy || !promptOk || visionChecking}
              title={generateTitle}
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
              disabled={anyBusy || !promptOk || visionChecking}
              title={demoTitle}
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
