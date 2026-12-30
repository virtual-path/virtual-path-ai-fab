// Chat gate cards rendered after the latest generation result:
//  - LineChoiceCard: CAD + drawing passed QA → explicit "验证产线回放 / 暂不验证" choice.
//  - QaBlockedCard: QA blocked (or legacy task without QA record) → line playback blocked.
import { useState } from 'react';
import {
  LEGACY_QA_NOTE,
  canEditCad,
  canEditDrawingModel,
  drawingRevision,
  drawingErrorOf,
  type LineGate,
} from '../drawing';
import type { GenerateResponse } from '../types';
import DrawingPreviewModal, { pickDrawingUrls } from './DrawingPreview';
import { QaBadge, normalizeDrawingQA, qaIdentityText } from './DrawingQa';
import { IconAlert, IconCheck, IconCube, IconDrawing, IconPlay, IconRefresh } from './icons';
import { ExportButton } from './ui';

// --- Choice card (QA passed) -------------------------------------------------

export interface LineChoiceCardProps {
  gen: GenerateResponse;
  disabled?: boolean;
  onVerify: () => void;
  onSkip: () => void;
  onEditCad: () => void;
  onEditDrawing: () => void;
}

export function LineChoiceCard({
  gen,
  disabled,
  onVerify,
  onSkip,
  onEditCad,
  onEditDrawing,
}: LineChoiceCardProps) {
  const qa = normalizeDrawingQA(gen.drawing_qa);
  const revision = drawingRevision(gen);
  const qaLabel =
    qa?.label || (qa?.tone === 'warn' ? 'QA 有警告' : qa?.tone === 'fail' ? 'QA 未通过' : 'QA 通过');
  const counts = qa?.counts ?? { error: 0, warn: 0, info: 0 };
  const identity = qaIdentityText(qa) || `图号 — · 版本 ${revision}`;
  const cadOk = canEditCad(gen);
  const drawingOk = canEditDrawingModel(gen);

  return (
    <div className="chat-msg ai gate-row">
      <div className="chat-avatar" aria-hidden="true">
        AI
      </div>
      <div className="chat-body">
        <div className="chat-card line-choice-card" role="group" aria-label="产线验证选择">
          <div className="line-choice-head">
            <span className="chat-name">AI-Fab</span>
            <span className="line-choice-head-right">
              <QaBadge qa={gen.drawing_qa} />
              <span className="line-choice-rev mono">版本 {revision}</span>
            </span>
          </div>

          <div className="line-choice-title">
            <span className="line-choice-icon" aria-hidden="true">
              <IconCheck size={14} />
            </span>
            <span>CAD 与工程图已满足要求</span>
          </div>

          <div className="line-choice-summary" aria-label="QA 摘要">
            <span className="lc-sum lc-sum-qa">
              <b>{qaLabel}</b>
            </span>
            <span className="lc-sum">
              DFM 错误 <b className="mono">{counts.error}</b> · 警告{' '}
              <b className="mono">{counts.warn}</b>
              {counts.info > 0 ? (
                <>
                  {' '}
                  · 提示 <b className="mono">{counts.info}</b>
                </>
              ) : null}
            </span>
            <span className="lc-sum lc-sum-id" title="图纸编号与版本">
              {identity}
            </span>
          </div>

          <div className="line-choice-question">是否验证产线回放？</div>
          <div className="line-choice-hint">
            确认后将依次执行 生成工序 → 运行仿真 → 可行性报告；选「暂不验证」不会调用工序/仿真接口，之后仍可随时验证。
          </div>

          <div className="line-choice-actions">
            <button
              type="button"
              className="btn btn-primary btn-sm line-verify-btn"
              onClick={onVerify}
              disabled={disabled}
              title="确认验证：生成工序 → 运行仿真 → 可行性报告"
            >
              <IconPlay size={12} /> 验证产线回放
            </button>
            <button
              type="button"
              className="btn btn-sm line-skip-btn"
              onClick={onSkip}
              disabled={disabled}
              title="暂不验证：不运行工序/仿真，保留当前 CAD 与工程图"
            >
              暂不验证
            </button>
            <button
              type="button"
              className="btn btn-sm btn-ghost line-edit-cad-btn"
              onClick={onEditCad}
              disabled={disabled || !cadOk}
              title={cadOk ? '打开 CAD 编辑器修改参数/脚本' : '当前模型没有可编辑的 CAD 脚本'}
            >
              <IconCube size={12} /> 编辑参数
            </button>
            <button
              type="button"
              className="btn btn-sm btn-ghost line-edit-drawing-btn"
              onClick={onEditDrawing}
              disabled={disabled || !drawingOk}
              title={
                drawingOk
                  ? '打开图纸编辑器修改标题栏/技术要求/粗糙度/形位公差'
                  : '当前任务没有可编辑的图纸数据，请重新生成模型'
              }
            >
              <IconDrawing size={12} /> 编辑图纸
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}

// --- Blocked card (QA failed / legacy task) ----------------------------------

export interface QaBlockedCardProps {
  gen: GenerateResponse;
  gate: LineGate;
  disabled?: boolean;
  onEditCad: () => void;
  onEditDrawing: () => void;
  onRegenerate: () => void;
}

export function QaBlockedCard({
  gen,
  gate,
  disabled,
  onEditCad,
  onEditDrawing,
  onRegenerate,
}: QaBlockedCardProps) {
  const [previewOpen, setPreviewOpen] = useState(false);
  const legacy = gate.state === 'legacy';
  const qa = gate.qa ?? normalizeDrawingQA(gen.drawing_qa);
  const revision = drawingRevision(gen);
  const cadOk = canEditCad(gen);
  const drawingOk = canEditDrawingModel(gen);
  const { dxfUrl, svgUrl, pdfUrl, qaUrl, mbdUrl } = pickDrawingUrls(gen);
  const drawingError = drawingErrorOf(gen);
  const shownErrors = gate.errors.slice(0, 4);
  const moreErrors = Math.max(0, gate.errors.length - shownErrors.length);
  const warnCount = qa?.warnings.length ?? 0;
  const canOpenQa = !!qaUrl || !!qa?.hasContent;

  return (
    <div className="chat-msg ai gate-row">
      <div className="chat-avatar" aria-hidden="true">
        AI
      </div>
      <div className="chat-body">
        <div
          className={`chat-card qa-blocked-card${legacy ? ' is-legacy' : ''}`}
          role="group"
          aria-label={legacy ? '缺少 QA 记录' : '未通过 QA 门禁'}
        >
          <div className="qa-blocked-head">
            <span className="chat-name">AI-Fab</span>
            <span className="qa-blocked-head-right">
              <QaBadge qa={gen.drawing_qa} />
              <span className="qa-blocked-rev mono">版本 {revision}</span>
            </span>
          </div>

          <div className="qa-blocked-title">
            <span className="qa-blocked-icon" aria-hidden="true">
              <IconAlert size={14} />
            </span>
            <span>
              {legacy ? '旧任务缺少 QA 记录' : '未通过 QA 门禁，产线回放已阻止'}
            </span>
          </div>

          {legacy ? (
            <div className="qa-blocked-note">{LEGACY_QA_NOTE}</div>
          ) : (
            <>
              {shownErrors.length > 0 ? (
                <ul className="qa-blocked-list">
                  {shownErrors.map((line, i) => (
                    <li key={i}>{line}</li>
                  ))}
                  {moreErrors > 0 ? <li className="qa-blocked-more">… 另有 {moreErrors} 项问题</li> : null}
                </ul>
              ) : (
                <div className="qa-blocked-note">
                  QA 门禁结果未标记为可发布；请修正 CAD 参数或工程图后重试。
                </div>
              )}
              {warnCount > 0 ? (
                <div className="qa-blocked-warn-note">另有 {warnCount} 项 QA / DFM 警告已记录。</div>
              ) : null}
              {drawingError && !shownErrors.includes(drawingError) ? (
                <div className="qa-blocked-note">{drawingError}</div>
              ) : null}
            </>
          )}

          <div className="qa-blocked-actions">
            <button
              type="button"
              className={`btn btn-sm qa-blocked-edit-cad${cadOk ? ' btn-primary' : ''}`}
              onClick={onEditCad}
              disabled={disabled || !cadOk}
              title={cadOk ? '打开 CAD 编辑器修改参数/脚本' : '当前模型没有可编辑的 CAD 脚本'}
            >
              <IconCube size={12} /> 编辑参数
            </button>
            {drawingOk ? (
              <button
                type="button"
                className="btn btn-sm qa-blocked-edit-drawing"
                onClick={onEditDrawing}
                disabled={disabled}
                title="打开图纸编辑器修正标题栏/技术要求/粗糙度/形位公差"
              >
                <IconDrawing size={12} /> 编辑图纸
              </button>
            ) : null}
            {canOpenQa && qaUrl ? (
              <ExportButton
                className="btn btn-sm qa-blocked-qa-link"
                taskId={gen.task_id}
                artifact="drawing_qa.json"
                label="导出 QA 检验报告"
                title="导出 QA 检验报告（JSON）到导出文件夹"
                icon={false}
              />
            ) : canOpenQa ? (
              <button
                type="button"
                className="btn btn-sm qa-blocked-qa-link"
                onClick={() => setPreviewOpen(true)}
                aria-haspopup="dialog"
                title="查看 QA 检验详情"
              >
                查看 QA 检验报告
              </button>
            ) : null}
            <button
              type="button"
              className={`btn btn-sm qa-blocked-regenerate${legacy || !cadOk ? ' btn-primary' : ' btn-ghost'}`}
              onClick={onRegenerate}
              disabled={disabled}
              title="按当前零件描述重新生成模型与工程图"
            >
              <IconRefresh size={12} /> 重新生成模型
            </button>
          </div>
        </div>
      </div>

      {previewOpen ? (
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
          massKg={gen.metrics?.mass_kg}
          assumptions={gen.assumptions}
          onEditDrawing={() => {
            setPreviewOpen(false);
            onEditDrawing();
          }}
          onClose={() => setPreviewOpen(false)}
        />
      ) : null}
    </div>
  );
}
