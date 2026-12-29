// Center 3D viewport card: header (title, info chip, mode toggle) + dark navy
// stage hosting the Three.js canvas and HTML overlays (empty / loading / error,
// legend, hint). Three.js objects never enter React state — they live inside
// the FabScene controller; `hostRef` is the stage element used for sizing.
import { memo, useEffect, useRef, useState } from 'react';
import { fileUrl } from '../api/client';
import { fmtInt } from '../format';
import { useElapsedSeconds } from '../hooks';
import {
  LAMP_COLORS,
  LAMP_LABELS,
  MACHINE_STATES,
  type PlaybackCounts,
  type PlaybackPlan,
} from '../three/playback';
import { FabScene, type ViewMode } from '../three/scene';
import { IconAlert, IconCube, IconFactory, IconRefresh } from './icons';

interface PartInfo {
  triangles: number;
  bbox: [number, number, number];
}

/**
 * Live "AI is building" state for the stage overlay. Derived from the live
 * generate chat item in App; `startedAt` is an epoch-ms timestamp so the
 * overlay can tick its own elapsed timer without re-rendering App at 10 Hz.
 */
export interface GenAnimState {
  active: boolean;
  /** Current stage label, e.g. "大模型编写 build123d 脚本 · 尝试 #1". */
  label: string;
  step: number;
  total: number;
  /** Last ~5 lines of streamed script ("" until the first delta arrives). */
  codeTail: string;
  startedAt: number;
  /** True while the cache-fallback stage (or the sync fallback timer) is active. */
  fallback: boolean;
}

export interface Viewport3DProps {
  mode: ViewMode;
  onModeChange: (mode: ViewMode) => void;
  canShowLine: boolean;
  /** Raw stl_url from /api/generate (e.g. "/files/tsk_x/final/part.stl") or "". */
  stlUrl: string;
  /** Increments for every generated part so the URL cache-buster changes. */
  partRevision: number;
  plan: PlaybackPlan | null;
  getTime: () => number;
  lineCounts: PlaybackCounts | null;
  /** Active AI generation overlay state, or null when idle. */
  genAnim: GenAnimState | null;
}

const PART_STATUS_SWATCHES: { label: string; color: string }[] = [
  { label: '在制', color: '#a9c2e0' },
  { label: '成品', color: '#2fd6a5' },
  { label: 'NG', color: '#f05d5d' },
];

const OVERLAY_SKELETON_WIDTHS = [58, 86, 44, 74, 62];

function overlayLineClass(line: string): string {
  return /^\s*(#|@|from\s|import\s|def\s|class\s|return\b)/.test(line)
    ? 'vp-ai-line is-accent'
    : 'vp-ai-line';
}

/** Pure CSS/SVG "AI is building" stage overlay (no Three.js changes). */
function ViewportAiOverlay({ anim }: { anim: GenAnimState }) {
  const elapsed = useElapsedSeconds(anim.startedAt);
  const lines = anim.codeTail
    .split('\n')
    .map((line) => line.trimEnd())
    .filter((line) => line.trim().length > 0);

  return (
    <div className="vp-ai-overlay" role="status" aria-live="polite" aria-label="AI 正在生成零件">
      <div className="vp-ai-grid" aria-hidden="true" />
      <div className="vp-ai-scan" aria-hidden="true" />

      <div className="vp-ai-code" aria-hidden="true">
        {lines.length > 0
          ? lines.map((line, i) => (
              <div key={i} className={overlayLineClass(line)}>
                {line}
              </div>
            ))
          : OVERLAY_SKELETON_WIDTHS.map((w, i) => (
              <i key={i} className="vp-ai-skel" style={{ width: `${w}%` }} />
            ))}
      </div>

      <div className="vp-ai-orbit" aria-hidden="true">
        <span className="vp-ai-glow" />
        <span className="vp-ai-ring r1" />
        <span className="vp-ai-ring r2" />
        <span className="vp-ai-ring r3" />
        <span className="vp-ai-core">AI</span>
      </div>

      <div className="vp-ai-hud">
        <div className="vp-ai-status">
          <span className="vp-ai-pulse" aria-hidden="true" />
          <span className="vp-ai-label">{anim.label}</span>
          <span className="vp-ai-step mono">
            步骤 {anim.step}/{anim.total}
          </span>
        </div>
        <div className="vp-ai-bar" aria-hidden="true">
          <i />
        </div>
        <div className="vp-ai-meta">
          <span>
            已用时 <b className="mono">{elapsed.toFixed(1)} s</b>
          </span>
          <span className="vp-ai-engine">{anim.fallback ? '缓存脚本兜底' : 'AI 建模引擎'}</span>
        </div>
      </div>
    </div>
  );
}

function Viewport3D({
  mode,
  onModeChange,
  canShowLine,
  stlUrl,
  partRevision,
  plan,
  getTime,
  lineCounts,
  genAnim,
}: Viewport3DProps) {
  const hostRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const controllerRef = useRef<FabScene | null>(null);
  const getTimeRef = useRef(getTime);
  getTimeRef.current = getTime;

  const [webglError, setWebglError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [partError, setPartError] = useState<string | null>(null);
  const [partInfo, setPartInfo] = useState<PartInfo | null>(null);
  const [retryTick, setRetryTick] = useState(0);

  // Create the Three.js scene once per mount; dispose everything on unmount.
  useEffect(() => {
    const canvas = canvasRef.current;
    const host = hostRef.current;
    if (!canvas || !host) return;

    let ctrl: FabScene;
    try {
      ctrl = new FabScene(canvas, host, {
        getTime: () => getTimeRef.current(),
        callbacks: {
          onPartLoaded: (info) => {
            setPartInfo({ triangles: info.triangles, bbox: info.bbox });
            setLoading(false);
            setPartError(null);
          },
          onPartError: (message) => {
            setPartInfo(null);
            setLoading(false);
            setPartError(message);
          },
        },
      });
    } catch (err) {
      setWebglError(err instanceof Error ? err.message : 'WebGL 上下文创建失败');
      return;
    }
    controllerRef.current = ctrl;
    return () => {
      controllerRef.current = null;
      ctrl.dispose();
    };
  }, []);

  useEffect(() => {
    controllerRef.current?.setMode(mode);
  }, [mode]);

  useEffect(() => {
    controllerRef.current?.setPlaybackPlan(plan);
  }, [plan]);

  const resolvedStlUrl = stlUrl ? fileUrl(stlUrl) : '';

  useEffect(() => {
    const ctrl = controllerRef.current;
    if (!ctrl) return;
    if (!resolvedStlUrl) {
      ctrl.clearPart();
      setPartInfo(null);
      setPartError(null);
      setLoading(false);
      return;
    }
    setLoading(true);
    setPartError(null);
    setPartInfo(null);
    const sep = resolvedStlUrl.includes('?') ? '&' : '?';
    const url = `${resolvedStlUrl}${sep}v=${partRevision}-${retryTick}`;
    void ctrl.loadPart(url);
  }, [resolvedStlUrl, partRevision, retryTick]);

  const hasPlanContent = !!plan && plan.stations.length > 0 && plan.jobs.length > 0;
  const genActive = !!genAnim && genAnim.active;

  return (
    <div className="viewport-card">
      <div className="viewport-head">
        <div className="vp-head-left">
          {mode === 'part' ? (
            <div className="vp-chip">
              <IconCube size={14} />
              {resolvedStlUrl && partInfo && !loading && !partError ? (
                <span>
                  <span className="mono">{partInfo.bbox.map((v) => v.toFixed(1)).join(' × ')} mm</span>
                  <span className="vp-chip-sep">·</span>
                  <span className="mono">{fmtInt(partInfo.triangles)}</span> 三角面
                </span>
              ) : (
                <span>零件预览</span>
              )}
            </div>
          ) : (
            <div className="vp-chip">
              <IconFactory size={14} />
              {lineCounts && hasPlanContent ? (
                <span className="vp-live">
                  <span>
                    已上线 <b className="mono">{lineCounts.arrived}</b>
                    <span className="vp-dim">/{lineCounts.total}</span>
                  </span>
                  <span className="vp-live-ok">
                    完成 <b className="mono">{lineCounts.finished}</b>
                  </span>
                  <span className={lineCounts.scrapped > 0 ? 'vp-live-ng' : 'vp-live-ng dim'}>
                    NG <b className="mono">{lineCounts.scrapped}</b>
                  </span>
                </span>
              ) : (
                <span>产线回放</span>
              )}
            </div>
          )}
        </div>

        <div className="mode-toggle" role="tablist" aria-label="视图模式">
          <button
            type="button"
            role="tab"
            aria-selected={mode === 'part'}
            className={mode === 'part' ? 'active' : ''}
            onClick={() => onModeChange('part')}
          >
            <IconCube size={14} /> 零件预览
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={mode === 'line'}
            className={mode === 'line' ? 'active' : ''}
            onClick={() => onModeChange('line')}
            disabled={!canShowLine}
            title={canShowLine ? '查看产线数字孪生回放' : '运行仿真后可查看产线回放'}
          >
            <IconFactory size={14} /> 产线回放
          </button>
        </div>
      </div>

      <div className="viewport" ref={hostRef}>
        <canvas ref={canvasRef} className="viewport-canvas" aria-label="三维视图" />

        {genActive && genAnim ? <ViewportAiOverlay anim={genAnim} /> : null}

        {webglError ? (
          <div className="vp-overlay">
            <div className="vp-overlay-card">
              <div className="vp-icon-bad">
                <IconAlert size={22} />
              </div>
              <div className="vp-empty-title">无法初始化 WebGL</div>
              <div className="vp-empty-text">
                {webglError}
                <br />
                请使用支持 WebGL2 的浏览器并开启硬件加速
              </div>
            </div>
          </div>
        ) : (
          <>
            {mode === 'part' && !resolvedStlUrl && !genActive && (
              <div className="vp-overlay">
                <div className="vp-empty">
                  <div className="vp-empty-icon">
                    <IconCube size={28} />
                  </div>
                  <div className="vp-empty-title">等待生成零件</div>
                  <div className="vp-empty-text">
                    在下方描述零件，点击「生成模型」或「一键演示」
                    <br />
                    LLM 生成 build123d 脚本并渲染 STL
                  </div>
                </div>
              </div>
            )}

            {mode === 'part' && resolvedStlUrl && loading && !genActive && (
              <div className="vp-overlay">
                <div className="vp-empty">
                  <div className="vp-spinner-lg" />
                  <div className="vp-empty-title">正在加载 STL 模型…</div>
                  <div className="vp-empty-text mono">{stlUrl}</div>
                </div>
              </div>
            )}

            {mode === 'part' && resolvedStlUrl && !loading && partError && (
              <div className="vp-overlay">
                <div className="vp-overlay-card">
                  <div className="vp-icon-bad">
                    <IconAlert size={22} />
                  </div>
                  <div className="vp-empty-title">模型加载失败</div>
                  <div className="vp-empty-text">{partError}</div>
                  <button
                    type="button"
                    className="btn btn-sm pill-light"
                    onClick={() => setRetryTick((v) => v + 1)}
                  >
                    <IconRefresh size={13} /> 重新加载
                  </button>
                </div>
              </div>
            )}

            {mode === 'line' && plan && !hasPlanContent && (
              <div className="vp-inline-warn">
                <IconAlert size={14} />
                {plan.stations.length === 0
                  ? '工序数据为空，无法绘制产线'
                  : '轨迹中没有工件事件，无法回放工件流转'}
              </div>
            )}

            {mode === 'line' && plan && (
              <div className="legend" aria-label="图例">
                <span className="legend-title">工位状态</span>
                {MACHINE_STATES.map((s) => (
                  <span key={s} className="legend-item">
                    <i style={{ background: LAMP_COLORS[s], color: LAMP_COLORS[s] }} />
                    {LAMP_LABELS[s]}
                  </span>
                ))}
                <span className="legend-sep" />
                <span className="legend-title">工件</span>
                {PART_STATUS_SWATCHES.map((p) => (
                  <span key={p.label} className="legend-item">
                    <i className="sq" style={{ background: p.color }} />
                    {p.label}
                  </span>
                ))}
              </div>
            )}

            <div className="viewport-hint">拖拽旋转 · 滚轮缩放 · 右键平移</div>
          </>
        )}
      </div>
    </div>
  );
}

// Memoized so chat streaming / panel updates only re-render the viewport when
// one of its own props (including the derived genAnim) actually changes.
export default memo(Viewport3D);
