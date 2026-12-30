// Center-stage "工程图" mode body: view chips (整图 / 主视图 / A—A 剖视 / 左视图 /
// 轴测图), zoom controls, QA badge, edit / preview entry points and the inline
// vector sheet. Rendered inside Viewport3D's stage area while the 3D canvas
// stays mounted underneath.
import { useCallback, useEffect, useMemo, useState } from 'react';
import DrawingSheetView, { ViewChips, ZoomControls, clampZoom } from './DrawingSheetView';
import { QaBadge } from './DrawingQa';
import {
  IconAlert,
  IconCube,
  IconDrawing,
  IconEye,
  IconRefresh,
} from './icons';
import {
  LEGACY_QA_NOTE,
  canEditCad,
  canEditDrawingModel,
  drawingErrorOf,
  drawingPreviewUrl,
  drawingRevision,
  hasDrawingSvg,
  resolveDrawingViews,
  type LineGate,
} from '../drawing';
import type { GenerateResponse } from '../types';

export interface DrawingStageProps {
  gen: GenerateResponse | null;
  gate: LineGate;
  generating: boolean;
  onEditCad: () => void;
  onEditDrawing: () => void;
  onOpenPreview: () => void;
  onRegenerate: () => void;
}

export default function DrawingStage({
  gen,
  gate,
  generating,
  onEditCad,
  onEditDrawing,
  onOpenPreview,
  onRegenerate,
}: DrawingStageProps) {
  const views = useMemo(() => resolveDrawingViews(gen), [gen]);
  const revision = drawingRevision(gen);
  const [activeViewId, setActiveViewId] = useState('full');
  const [zoom, setZoom] = useState(1);

  // Reset view + zoom whenever the task or drawing revision changes.
  const cacheKey = `${gen?.task_id ?? ''}|${revision}|${gen?.edit?.at ?? ''}`;
  useEffect(() => {
    setActiveViewId('full');
    setZoom(1);
  }, [cacheKey]);

  // Fall back to 整图 when the active view disappears after an edit/restore.
  useEffect(() => {
    if (activeViewId !== 'full' && !views.some((v) => v.id === activeViewId)) {
      setActiveViewId('full');
      setZoom(1);
    }
  }, [views, activeViewId]);

  const handleViewChange = useCallback((id: string) => {
    setActiveViewId(id);
    setZoom(1);
  }, []);

  const hasSvg = hasDrawingSvg(gen);
  const svgUrl = drawingPreviewUrl(gen);
  const cadOk = canEditCad(gen);
  const drawingOk = canEditDrawingModel(gen);
  const legacy = gate.state === 'legacy';
  const blocked = gate.state === 'blocked';
  const errorText = drawingErrorOf(gen);

  if (!gen) {
    return (
      <div className="drawing-stage">
        <div className="drawing-stage-empty">
          <span className="dse-icon" aria-hidden="true">
            {generating ? <span className="spinner spinner-dark" /> : <IconDrawing size={26} />}
          </span>
          <div className="dse-title">{generating ? '正在生成工程图…' : '工程图未生成'}</div>
          <div className="dse-text">
            {generating
              ? '模型生成后将自动构建 MBD 工程图并执行 QA 门禁。'
              : '在下方描述零件并点击「生成模型」，系统将自动生成 MBD 工程图（整图 / 主视图 / A—A 剖视 / 左视图 / 轴测图）并执行 QA 门禁。'}
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="drawing-stage" data-revision={revision}>
      <div className="drawing-stage-bar">
        <div className="drawing-stage-bar-left">
          <ViewChips
            views={views}
            activeViewId={activeViewId}
            onViewChange={handleViewChange}
            disabled={!hasSvg}
          />
          <QaBadge qa={gen.drawing_qa} />
        </div>
        <div className="drawing-stage-tools">
          <ZoomControls zoom={zoom} onZoomChange={(z) => setZoom(clampZoom(z))} disabled={!hasSvg} />
          <span className="stage-rev-chip" title="当前图纸版本">
            版本 {revision}
            {views.length > 0 ? ` · ${views.length + 1} 视图` : ''}
          </span>
          <button
            type="button"
            className="btn btn-sm btn-ghost stage-edit-cad"
            onClick={onEditCad}
            disabled={!cadOk}
            title={cadOk ? '打开 CAD 编辑器修改参数/脚本' : '当前模型没有可编辑的 CAD 脚本'}
          >
            <IconCube size={12} /> 编辑参数
          </button>
          <button
            type="button"
            className="btn btn-sm stage-edit-drawing"
            onClick={onEditDrawing}
            disabled={!drawingOk}
            title={
              drawingOk
                ? '打开图纸编辑器修改标题栏/技术要求/粗糙度/形位公差'
                : '当前任务没有可编辑的图纸数据，请重新生成模型'
            }
          >
            <IconDrawing size={12} /> 编辑图纸
          </button>
          <button
            type="button"
            className="btn btn-sm stage-open-drawing"
            onClick={onOpenPreview}
            aria-haspopup="dialog"
            title="在弹窗中查看工程图与 QA 检验详情"
          >
            <IconEye size={12} /> 查看工程图
          </button>
        </div>
      </div>

      {hasSvg && !gate.passed ? (
        <div className={`drawing-stage-banner is-${legacy ? 'legacy' : 'blocked'}`} role="note">
          <IconAlert size={13} />
          <span>
            {legacy
              ? LEGACY_QA_NOTE
              : `工程图未通过 QA 门禁：${errorText || gate.reason || '请修正后重试'}`}
          </span>
        </div>
      ) : null}

      <div className="drawing-stage-canvas">
        {hasSvg ? (
          <>
            <DrawingSheetView
              svgUrl={svgUrl}
              views={views}
              activeViewId={activeViewId}
              zoom={zoom}
              onViewChange={handleViewChange}
              onZoomChange={(z) => setZoom(clampZoom(z))}
              ariaLabel={`零件工程图 · 版本 ${revision}`}
            />
            <div className="drawing-pan-hint" aria-hidden="true">
              滚轮缩放 · 拖动平移 · 双击适应
            </div>
          </>
        ) : (
          <div className={`drawing-stage-empty${blocked || legacy ? ' is-blocked' : ''}`} role="note">
            <span className="dse-icon" aria-hidden="true">
              <IconDrawing size={24} />
            </span>
            <div className="dse-title">
              {legacy
                ? '缺少工程图 QA 记录'
                : blocked
                  ? '工程图未通过 QA 门禁'
                  : generating
                    ? '正在生成工程图…'
                    : '工程图尚未生成'}
            </div>
            <div className="dse-qa-line">
              <QaBadge qa={gen.drawing_qa} />
            </div>
            {legacy ? (
              <div className="dse-text">{LEGACY_QA_NOTE}</div>
            ) : gate.errors.length > 0 ? (
              <ul className="dse-errors">
                {gate.errors.slice(0, 3).map((line, i) => (
                  <li key={i}>{line}</li>
                ))}
                {gate.errors.length > 3 ? (
                  <li className="dse-more">… 另有 {gate.errors.length - 3} 项问题，可在对话卡片或 QA 报告中查看</li>
                ) : null}
              </ul>
            ) : (
              <div className="dse-text">
                本次生成未包含可预览的工程图文件；可编辑参数/图纸后重新应用，或重新生成模型。
              </div>
            )}
            <div className="dse-actions">
              <button
                type="button"
                className="btn btn-sm btn-primary stage-edit-cad"
                onClick={onEditCad}
                disabled={!cadOk}
                title={cadOk ? '打开 CAD 编辑器修改参数/脚本' : '当前模型没有可编辑的 CAD 脚本'}
              >
                <IconCube size={12} /> 编辑参数
              </button>
              {drawingOk ? (
                <button
                  type="button"
                  className="btn btn-sm stage-edit-drawing"
                  onClick={onEditDrawing}
                  title="打开图纸编辑器修正图纸内容"
                >
                  <IconDrawing size={12} /> 编辑图纸
                </button>
              ) : null}
              <button
                type="button"
                className="btn btn-sm stage-open-drawing"
                onClick={onOpenPreview}
                title="在弹窗中查看工程图、QA 检验报告与详情"
              >
                <IconEye size={12} /> 查看工程图 / QA 详情
              </button>
              <button type="button" className="btn btn-sm btn-ghost stage-regenerate" onClick={onRegenerate}>
                <IconRefresh size={12} /> 重新生成模型
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
