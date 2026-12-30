// Center 3D viewport card: header (title, info chip, mode toggle) + themed
// stage hosting the Three.js canvas and HTML overlays (empty / loading / error,
// legend, hint, reset-view). Light/dark themes, render quality and display
// toggles (`theme`, `renderQuality`, `showEdges`, `autoRotate`, `showGrid`,
// `reduceMotion`) are forwarded live to the FabScene controller; Three.js
// objects never enter React state — they live inside FabScene and `hostRef`
// is the stage element used for sizing.
import { memo, useEffect, useRef, useState, type ReactNode } from 'react';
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
import {
  FabScene,
  type RenderQuality,
  type SceneTheme,
  type ViewMode,
} from '../three/scene';
import {
  IconAlert,
  IconCube,
  IconDrawing,
  IconFactory,
  IconRefresh,
} from './icons';
import { IconMaximize, IconMinimize } from './workbenchIcons';

/** Center workbench modes: 3D part preview, engineering drawing, line playback. */
export type StageMode = 'part' | 'drawing' | 'line';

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
  /** Total characters streamed so far (drives the "流式输出 · 1.1 KB" caption). */
  codeChars?: number;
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
  /** Optional 3-mode header (零件预览 / 工程图 / 产线回放); legacy 2-mode toggle when omitted. */
  stageMode?: StageMode;
  onStageModeChange?: (mode: StageMode) => void;
  /** Tooltip for the 产线回放 mode button (gate explanation). */
  lineGateTitle?: string;
  /** Gate state of the 产线回放 mode button: ok = viewable, confirm/blocked = guarded. */
  lineGateState?: 'ok' | 'confirm' | 'blocked';
  /** Compact workflow stepper rendered above the header. */
  stepper?: ReactNode;
  /** Revision label shown in the header chip while in drawing mode. */
  drawingLabel?: string;
  /** Drawing stage body rendered inside the stage while stageMode === 'drawing'. */
  drawingBody?: ReactNode;
  /** Pending text shown in line mode before simulate data exists. */
  linePendingText?: string;
  /** True while the scene stage is in (app-level / native / desktop) fullscreen. */
  fullscreen?: boolean;
  /** Enter or leave scene fullscreen (button lives at the stage header's top-right). */
  onToggleFullscreen?: () => void;
  /** UI + 3D scene theme (default 'light'). */
  theme?: SceneTheme;
  /** Viewport render quality preset (default 'high'). */
  renderQuality?: RenderQuality;
  /** Part preview feature-edge outline (default true). */
  showEdges?: boolean;
  /** Gentle part preview auto-rotation while idle (default false). */
  autoRotate?: boolean;
  /** Floor / grid visibility in part preview and line playback (default true). */
  showGrid?: boolean;
  /** Reduce decorative motion: auto-rotate, glow pulses, chevrons, label bob (default false). */
  reduceMotion?: boolean;
}

// --- Theme-aware overlay chrome (kept inline so the viewport reads correctly
//     in both themes regardless of the surrounding app stylesheet) -----------
interface VpUiTheme {
  overlayBg: string;
  title: string;
  text: string;
  iconColor: string;
  iconBg: string;
  iconBorder: string;
  spinnerTrack: string;
  spinnerHead: string;
  badColor: string;
  badBg: string;
  badBorder: string;
  legendBg: string;
  legendBorder: string;
  legendShadow: string;
  legendText: string;
  legendTitle: string;
  legendSep: string;
  hint: string;
  btnBg: string;
  btnBorder: string;
  btnText: string;
  btnShadow: string;
}

/** Fallback stage background behind the canvas (matches the WebGL backdrop). */
const VP_STAGE_BG: Record<SceneTheme, string> = {
  dark: 'radial-gradient(120% 95% at 50% 0%, #123b5c 0%, #071a2f 54%, #06131f 100%)',
  light: 'radial-gradient(120% 95% at 50% 0%, #f7fafc 0%, #e6eff7 54%, #d4e4f0 100%)',
};

const VP_UI: Record<SceneTheme, VpUiTheme> = {
  light: {
    overlayBg: 'radial-gradient(90% 80% at 50% 45%, rgba(244, 247, 250, 0.34), rgba(212, 228, 240, 0.66))',
    title: '#0b2843',
    text: 'rgba(11, 40, 67, 0.72)',
    iconColor: '#1f6fb2',
    iconBg: 'rgba(31, 111, 178, 0.10)',
    iconBorder: 'rgba(31, 111, 178, 0.26)',
    spinnerTrack: 'rgba(11, 40, 67, 0.14)',
    spinnerHead: '#1f6fb2',
    badColor: '#b42318',
    badBg: 'rgba(220, 38, 38, 0.10)',
    badBorder: 'rgba(180, 35, 24, 0.28)',
    legendBg: 'rgba(244, 247, 250, 0.82)',
    legendBorder: 'rgba(11, 40, 67, 0.12)',
    legendShadow:
      '0 12px 26px -18px rgba(11, 40, 67, 0.5), inset 0 1px 0 rgba(255, 255, 255, 0.85)',
    legendText: 'rgba(11, 40, 67, 0.86)',
    legendTitle: 'rgba(11, 40, 67, 0.52)',
    legendSep: 'rgba(11, 40, 67, 0.18)',
    hint: 'rgba(11, 40, 67, 0.5)',
    btnBg: 'rgba(255, 255, 255, 0.72)',
    btnBorder: 'rgba(11, 40, 67, 0.16)',
    btnText: '#0b2843',
    btnShadow:
      '0 10px 20px -14px rgba(11, 40, 67, 0.55), inset 0 1px 0 rgba(255, 255, 255, 0.9)',
  },
  dark: {
    overlayBg: 'radial-gradient(90% 80% at 50% 45%, rgba(18, 59, 92, 0.32), rgba(6, 19, 31, 0.74))',
    title: '#f4f7fa',
    text: 'rgba(214, 230, 243, 0.74)',
    iconColor: '#67bbe9',
    iconBg: 'rgba(84, 169, 220, 0.12)',
    iconBorder: 'rgba(103, 187, 233, 0.26)',
    spinnerTrack: 'rgba(255, 255, 255, 0.14)',
    spinnerHead: '#54a9dc',
    badColor: '#fca5a5',
    badBg: 'rgba(239, 68, 68, 0.14)',
    badBorder: 'rgba(239, 68, 68, 0.32)',
    legendBg: 'rgba(6, 19, 31, 0.68)',
    legendBorder: 'rgba(103, 187, 233, 0.18)',
    legendShadow: '0 12px 26px -18px rgba(0, 0, 0, 0.75), inset 0 1px 0 rgba(255, 255, 255, 0.06)',
    legendText: 'rgba(226, 238, 248, 0.88)',
    legendTitle: 'rgba(164, 196, 224, 0.62)',
    legendSep: 'rgba(164, 196, 224, 0.22)',
    hint: 'rgba(196, 216, 236, 0.54)',
    btnBg: 'rgba(11, 40, 67, 0.62)',
    btnBorder: 'rgba(103, 187, 233, 0.24)',
    btnText: '#e6f1fa',
    btnShadow: '0 10px 20px -14px rgba(0, 0, 0, 0.75), inset 0 1px 0 rgba(255, 255, 255, 0.08)',
  },
};

/** Compact reset-view glyph (camera orbit arrow). */
function IconResetView() {
  return (
    <svg
      width="15"
      height="15"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      <path d="M3 12a9 9 0 1 0 3-6.7" />
      <path d="M3 4v5h5" />
    </svg>
  );
}

const PART_STATUS_SWATCHES: { label: string; color: string }[] = [
  { label: '在制', color: '#a9c2e0' },
  { label: '成品', color: '#2fd6a5' },
  { label: 'NG', color: '#f05d5d' },
];

const OVERLAY_SKELETON_WIDTHS = [62, 88, 46];

function overlayLineClass(line: string): string {
  return /^\s*(#|@|from\s|import\s|def\s|class\s|return\b)/.test(line)
    ? 'vp-ai-line is-accent'
    : 'vp-ai-line';
}

function formatCodeSize(chars: number): string {
  if (chars >= 1024 * 1024) return `${(chars / (1024 * 1024)).toFixed(2)} MB`;
  if (chars >= 1024) return `${(chars / 1024).toFixed(1)} KB`;
  return `${chars} B`;
}

// --- Isometric CAD wireframe (pure SVG geometry, computed once) --------------
// Orthographic isometric projection: x/y map to the 30° floor axes, z lifts up.
const ISO_K = Math.sqrt(3) / 2; // cos 30°
const ISO_RX = Math.sqrt(1.5); // circle of radius r -> projected ellipse rx
const ISO_RY = Math.SQRT1_2; // circle of radius r -> projected ellipse ry
const WIRE_CX = 120;
const WIRE_CY = 98;
const PLATE_H = 58; // half edge of the rounded square flange plate
const PLATE_R = 15; // plate corner radius
const PLATE_T = 11; // plate thickness (z drop of the bottom rim)
const FLOAT_H = 50; // floating offset outline (raised section above the plate)
const FLOAT_R = 13;
const FLOAT_Z = 34;
const BORE_R = 27; // centre bore
const HOLE_R = 8.5; // four corner mounting holes
const HOLE_POS: ReadonlyArray<readonly [number, number]> = [
  [-40, -40],
  [40, -40],
  [-40, 40],
  [40, 40],
];

function iso(x: number, y: number, z = 0): [number, number] {
  return [WIRE_CX + (x - y) * ISO_K, WIRE_CY + (x + y) * 0.5 - z];
}

function n2(v: number): string {
  return v.toFixed(2);
}

/** Rounded-square plate outline in isometric projection (all corner arcs sweep 0). */
function plateOutline(h: number, r: number, z: number): string {
  const rx = n2(r * ISO_RX);
  const ry = n2(r * ISO_RY);
  const at = (x: number, y: number) => {
    const [px, py] = iso(x, y, z);
    return `${n2(px)} ${n2(py)}`;
  };
  return [
    `M ${at(h - r, -h)}`,
    `L ${at(-h + r, -h)}`,
    `A ${rx} ${ry} 0 0 0 ${at(-h, -h + r)}`,
    `L ${at(-h, h - r)}`,
    `A ${rx} ${ry} 0 0 0 ${at(-h + r, h)}`,
    `L ${at(h - r, h)}`,
    `A ${rx} ${ry} 0 0 0 ${at(h, h - r)}`,
    `L ${at(h, -h + r)}`,
    `A ${rx} ${ry} 0 0 0 ${at(h - r, -h)}`,
    'Z',
  ].join(' ');
}

const TOP_OUTLINE = plateOutline(PLATE_H, PLATE_R, 0);
const BOTTOM_OUTLINE = plateOutline(PLATE_H, PLATE_R, -PLATE_T);
const FLOAT_OUTLINE = plateOutline(FLOAT_H, FLOAT_R, FLOAT_Z);

/** Vertical silhouette edges where the plate wall turns away from the camera. */
const SIDE_EDGES: string[] = (() => {
  const d = PLATE_R * Math.SQRT1_2;
  const pts: Array<[number, number]> = [
    [-PLATE_H + PLATE_R - d, PLATE_H - PLATE_R + d],
    [PLATE_H - PLATE_R + d, -PLATE_H + PLATE_R - d],
    [PLATE_H - PLATE_R + d, PLATE_H - PLATE_R + d],
  ];
  return pts.map(([x, y]) => {
    const [x0, y0] = iso(x, y, 0);
    return `M ${n2(x0)} ${n2(y0)} L ${n2(x0)} ${n2(y0 + PLATE_T)}`;
  });
})();

const BORE_Y = iso(0, 0, 0)[1];
const BORE_RX = n2(BORE_R * ISO_RX);
const BORE_RY = n2(BORE_R * ISO_RY);
const HOLE_RX = n2(HOLE_R * ISO_RX);
const HOLE_RY = n2(HOLE_R * ISO_RY);
const BORE_SIDES = [-1, 1]
  .map((s) => {
    const x = WIRE_CX + s * BORE_R * ISO_RX;
    return `M ${n2(x)} ${n2(BORE_Y)} L ${n2(x)} ${n2(BORE_Y + PLATE_T)}`;
  })
  .join(' ');
const AXIS_LINE = `M ${WIRE_CX - 64} ${n2(BORE_Y)} H ${WIRE_CX + 64}`;
const HOLES = HOLE_POS.map(([x, y]) => {
  const [cx, top] = iso(x, y, 0);
  return { cx: n2(cx), top: n2(top), bottom: n2(top + PLATE_T) };
});

/**
 * Centre hero of the generation overlay: an isometric flange wireframe drawn
 * with thin gradient strokes that continuously draws itself on (stroke-dash
 * loop), floats gently and tilts very slowly. Static under reduced motion.
 */
function WireframeHero({ reduceMotion = false }: { reduceMotion?: boolean }) {
  const still = reduceMotion ? { animation: 'none' as const } : undefined;
  const draw = (delay: string) =>
    reduceMotion ? { animation: 'none' as const } : { animationDelay: delay };
  return (
    <div className="vp-ai-orbit" aria-hidden="true" style={still}>
      <span className="vp-ai-glow" style={still} />
      <span className="vp-ai-sweep" style={reduceMotion ? { display: 'none' } : undefined} />
      <div className="vp-ai-wire" style={still}>
        <svg
          className="vp-ai-wire-svg"
          viewBox="0 0 240 176"
          fill="none"
          aria-hidden="true"
          focusable="false"
          style={still}
        >
          <defs>
            <linearGradient
              id="vpAiStroke"
              x1="24"
              y1="24"
              x2="216"
              y2="164"
              gradientUnits="userSpaceOnUse"
            >
              <stop offset="0" stopColor="#7dd3fc" />
              <stop offset="0.55" stopColor="#a5b4fc" />
              <stop offset="1" stopColor="#e0e7ff" />
            </linearGradient>
            <linearGradient
              id="vpAiStrokeSoft"
              x1="30"
              y1="10"
              x2="210"
              y2="168"
              gradientUnits="userSpaceOnUse"
            >
              <stop offset="0" stopColor="#93c5fd" stopOpacity="0.7" />
              <stop offset="1" stopColor="#c4b5fd" stopOpacity="0.42" />
            </linearGradient>
          </defs>

          {/* floating offset outline (raised section) */}
          <path
            className="vp-ai-wire-float"
            d={FLOAT_OUTLINE}
            stroke="url(#vpAiStrokeSoft)"
            strokeWidth="1"
            style={still}
          />

          {/* datum centerline through the bore */}
          <path
            className="vp-ai-wire-axis"
            d={AXIS_LINE}
            stroke="rgba(191, 219, 254, 0.42)"
            strokeWidth="0.8"
            style={still}
          />

          {/* hidden bottom rim */}
          <path
            className="vp-ai-draw vp-ai-stroke-soft"
            style={draw('0.18s')}
            pathLength={1}
            d={BOTTOM_OUTLINE}
            stroke="url(#vpAiStroke)"
            strokeWidth="1"
            strokeLinejoin="round"
          />

          {/* silhouette verticals */}
          {SIDE_EDGES.map((d, i) => (
            <path
              key={i}
              className="vp-ai-draw vp-ai-stroke-soft"
              style={draw(`${0.26 + i * 0.05}s`)}
              pathLength={1}
              d={d}
              stroke="url(#vpAiStroke)"
              strokeWidth="1.1"
              strokeLinecap="round"
            />
          ))}

          {/* top face outline */}
          <path
            className="vp-ai-draw vp-ai-stroke-main"
            pathLength={1}
            d={TOP_OUTLINE}
            stroke="url(#vpAiStroke)"
            strokeWidth="1.6"
            strokeLinejoin="round"
            style={still}
          />

          {/* centre bore: top rim, bottom rim and inner wall */}
          <ellipse
            className="vp-ai-draw vp-ai-stroke-main"
            style={draw('0.16s')}
            pathLength={1}
            cx={WIRE_CX}
            cy={n2(BORE_Y)}
            rx={BORE_RX}
            ry={BORE_RY}
            stroke="url(#vpAiStroke)"
            strokeWidth="1.35"
          />
          <ellipse
            className="vp-ai-draw vp-ai-stroke-soft"
            style={draw('0.3s')}
            pathLength={1}
            cx={WIRE_CX}
            cy={n2(BORE_Y + PLATE_T)}
            rx={BORE_RX}
            ry={BORE_RY}
            stroke="url(#vpAiStroke)"
            strokeWidth="1"
          />
          <path
            className="vp-ai-draw vp-ai-stroke-main"
            style={draw('0.22s')}
            pathLength={1}
            d={BORE_SIDES}
            stroke="url(#vpAiStroke)"
            strokeWidth="1.2"
            strokeLinecap="round"
          />

          {/* four corner mounting holes */}
          {HOLES.map((h, i) => (
            <g key={i}>
              <ellipse
                className="vp-ai-draw vp-ai-stroke-hole"
                style={draw(`${0.34 + i * 0.05}s`)}
                pathLength={1}
                cx={h.cx}
                cy={h.top}
                rx={HOLE_RX}
                ry={HOLE_RY}
                stroke="url(#vpAiStroke)"
                strokeWidth="1.2"
              />
              <ellipse
                className="vp-ai-hole-rim"
                style={still}
                cx={h.cx}
                cy={h.bottom}
                rx={HOLE_RX}
                ry={HOLE_RY}
                stroke="url(#vpAiStrokeSoft)"
                strokeWidth="0.9"
              />
            </g>
          ))}
        </svg>
      </div>
    </div>
  );
}

/** Pure CSS/SVG "AI is building" stage overlay (no Three.js changes). */
function ViewportAiOverlay({
  anim,
  reduceMotion = false,
}: {
  anim: GenAnimState;
  reduceMotion?: boolean;
}) {
  const elapsed = useElapsedSeconds(anim.startedAt);
  const lines = anim.codeTail
    .split('\n')
    .map((line) => line.trimEnd())
    .filter((line) => line.trim().length > 0);

  const total = Math.max(1, Math.round(anim.total) || 1);
  const step = Math.min(total, Math.max(1, Math.round(anim.step) || 1));
  const codeChars = Math.max(0, Math.round(anim.codeChars ?? 0));
  const streamMeta =
    codeChars > 0 ? `流式输出 · ${formatCodeSize(codeChars)}` : '等待脚本流…';
  const still = reduceMotion ? { animation: 'none' as const } : undefined;

  return (
    <div
      className="vp-ai-overlay"
      role="status"
      aria-live="polite"
      aria-label="AI 正在生成零件"
      style={reduceMotion ? { animation: 'none' } : undefined}
    >
      <div className="vp-ai-grid" aria-hidden="true" />
      <div
        className="vp-ai-scan"
        aria-hidden="true"
        style={reduceMotion ? { display: 'none' } : undefined}
      />

      <div className="vp-ai-eyebrow" aria-hidden="true">
        GENERATING PART
      </div>

      <div className="vp-ai-code" aria-hidden="true">
        {lines.length > 0
          ? lines.map((line, i) => (
              <div key={i} className={overlayLineClass(line)}>
                {line}
              </div>
            ))
          : OVERLAY_SKELETON_WIDTHS.map((w, i) => (
              <i key={i} className="vp-ai-skel" style={{ width: `${w}%`, ...still }} />
            ))}
      </div>

      <WireframeHero reduceMotion={reduceMotion} />

      <div className="vp-ai-dock">
        <div className="vp-ai-hud">
          <span className="vp-ai-pulse" aria-hidden="true" style={still} />
          <span className="vp-ai-label">{anim.label}</span>
          <div className="vp-ai-bar" aria-hidden="true">
            {Array.from({ length: total }, (_, i) => {
              const idx = i + 1;
              const cls = idx < step ? 'is-done' : idx === step ? 'is-current' : '';
              return <i key={i} className={cls} style={still} />;
            })}
          </div>
          <span className="vp-ai-step mono">
            步骤 {step}/{total} · {elapsed.toFixed(1)} s
          </span>
        </div>
        <div className="vp-ai-meta">
          <span>{anim.fallback ? '缓存脚本兜底' : 'AI 正在建模'}</span>
          <span className="vp-ai-meta-sep" aria-hidden="true">
            ·
          </span>
          <span>{streamMeta}</span>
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
  stageMode,
  onStageModeChange,
  lineGateTitle,
  lineGateState = 'ok',
  stepper,
  drawingLabel,
  drawingBody,
  linePendingText,
  fullscreen = false,
  onToggleFullscreen,
  theme = 'light',
  renderQuality = 'high',
  showEdges = true,
  autoRotate = false,
  showGrid = true,
  reduceMotion = false,
}: Viewport3DProps) {
  const hostRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const controllerRef = useRef<FabScene | null>(null);
  const getTimeRef = useRef(getTime);
  getTimeRef.current = getTime;
  // Latest 3D options for the one-time scene construction (kept current by the
  // setter effects below, so later prop changes apply live without rebuilding).
  const sceneOptsRef = useRef({
    theme,
    renderQuality,
    showEdges,
    autoRotate,
    showGrid,
    reduceMotion,
  });
  sceneOptsRef.current = { theme, renderQuality, showEdges, autoRotate, showGrid, reduceMotion };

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
        ...sceneOptsRef.current,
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

  // Live 3D display preferences (theme, quality, overlay options, motion).
  useEffect(() => {
    controllerRef.current?.setTheme(theme);
  }, [theme]);

  useEffect(() => {
    controllerRef.current?.setRenderQuality(renderQuality);
  }, [renderQuality]);

  useEffect(() => {
    controllerRef.current?.setShowEdges(showEdges);
  }, [showEdges]);

  useEffect(() => {
    controllerRef.current?.setAutoRotate(autoRotate);
  }, [autoRotate]);

  useEffect(() => {
    controllerRef.current?.setShowGrid(showGrid);
  }, [showGrid]);

  useEffect(() => {
    controllerRef.current?.setReduceMotion(reduceMotion);
  }, [reduceMotion]);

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
  const threeMode = !!stageMode && !!onStageModeChange;
  const mode3: StageMode = stageMode ?? (mode === 'line' ? 'line' : 'part');
  const showDrawing = threeMode && mode3 === 'drawing';
  const ui = VP_UI[theme];
  const stageBg = VP_STAGE_BG[theme];
  const showReset =
    !showDrawing &&
    !webglError &&
    !genActive &&
    (mode3 === 'part'
      ? !!resolvedStlUrl && !loading && !partError
      : mode3 === 'line' && !!plan && hasPlanContent);
  const glassFilter = 'blur(12px) saturate(130%)';
  const overlayStyle = { background: ui.overlayBg };
  const emptyIconStyle = {
    color: ui.iconColor,
    background: ui.iconBg,
    borderColor: ui.iconBorder,
  };
  const emptyTitleStyle = { color: ui.title };
  const emptyTextStyle = { color: ui.text };
  const badIconStyle = { color: ui.badColor, background: ui.badBg, borderColor: ui.badBorder };
  const spinnerStyle = { borderColor: ui.spinnerTrack, borderTopColor: ui.spinnerHead };
  const handleResetView = () => controllerRef.current?.resetView();

  return (
    <div
      className="viewport-card"
      data-vp-theme={theme}
      data-reduce-motion={reduceMotion ? 'true' : undefined}
    >
      {stepper}
      <div className="viewport-head">
        <div className="vp-head-left">
          {mode3 === 'part' ? (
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
          ) : mode3 === 'drawing' ? (
            <div className="vp-chip vp-chip-drawing">
              <IconDrawing size={14} />
              <span>
                工程图
                {drawingLabel ? (
                  <>
                    <span className="vp-chip-sep">·</span>
                    {drawingLabel}
                  </>
                ) : null}
              </span>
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

        <div className="vp-head-right">
        {threeMode ? (
          <div className="mode-toggle stage-mode-toggle" role="tablist" aria-label="视图模式">
            <button
              type="button"
              role="tab"
              aria-selected={mode3 === 'part'}
              className={`stage-mode-btn${mode3 === 'part' ? ' active' : ''}`}
              data-mode="part"
              onClick={() => onStageModeChange?.('part')}
              title="三维零件预览"
            >
              <IconCube size={14} /> 零件预览
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={mode3 === 'drawing'}
              className={`stage-mode-btn${mode3 === 'drawing' ? ' active' : ''}`}
              data-mode="drawing"
              onClick={() => onStageModeChange?.('drawing')}
              title="工程图（整图 / 主视图 / A—A 剖视 / 左视图 / 轴测图）"
            >
              <IconDrawing size={14} /> 工程图
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={mode3 === 'line'}
              aria-disabled={lineGateState !== 'ok'}
              data-mode="line"
              data-gate={lineGateState}
              className={`stage-mode-btn${mode3 === 'line' ? ' active' : ''}${lineGateState !== 'ok' ? ' is-gated' : ''}`}
              onClick={() => onStageModeChange?.('line')}
              title={
                lineGateTitle ??
                (canShowLine ? '查看产线数字孪生回放' : '需先通过 CAD 与工程图 QA 并确认验证产线回放')
              }
            >
              <IconFactory size={14} /> 产线回放
            </button>
          </div>
        ) : (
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
        )}

          {onToggleFullscreen ? (
            <>
              <button
                type="button"
                className={`icon-btn scene-fullscreen-btn${fullscreen ? ' is-active' : ''}`}
                onClick={onToggleFullscreen}
                aria-label={fullscreen ? '退出全屏' : '全屏显示场景'}
                aria-pressed={fullscreen}
                aria-controls="scene-center"
                title={fullscreen ? '退出全屏（Esc）' : '全屏显示场景（Esc 退出）'}
              >
                {fullscreen ? <IconMinimize size={15} /> : <IconMaximize size={15} />}
              </button>
              {fullscreen ? (
                <button
                  type="button"
                  className="scene-fullscreen-exit"
                  onClick={onToggleFullscreen}
                  aria-label="退出全屏"
                  title="退出全屏（Esc）"
                >
                  <IconMinimize size={14} />
                  <span>退出全屏</span>
                </button>
              ) : null}
            </>
          ) : null}
        </div>
      </div>

      <div
        className={`viewport${showDrawing ? ' is-drawing' : ''}`}
        ref={hostRef}
        data-vp-theme={theme}
        style={showDrawing ? undefined : { background: stageBg }}
      >
        <canvas ref={canvasRef} className="viewport-canvas" aria-label="三维视图" />

        {!showDrawing && genActive && genAnim ? (
          <ViewportAiOverlay anim={genAnim} reduceMotion={reduceMotion} />
        ) : null}

        {showDrawing ? (
          drawingBody
        ) : webglError ? (
          <div className="vp-overlay" style={overlayStyle}>
            <div className="vp-overlay-card">
              <div className="vp-icon-bad" style={badIconStyle}>
                <IconAlert size={22} />
              </div>
              <div className="vp-empty-title" style={emptyTitleStyle}>
                无法初始化 WebGL
              </div>
              <div className="vp-empty-text" style={emptyTextStyle}>
                {webglError}
                <br />
                请使用支持 WebGL2 的浏览器并开启硬件加速
              </div>
            </div>
          </div>
        ) : (
          <>
            {mode3 === 'line' && threeMode && !plan && !genActive && (
              <div className="vp-overlay line-pending-overlay" style={overlayStyle}>
                <div className="vp-empty">
                  <div className="vp-empty-icon" style={emptyIconStyle}>
                    <IconFactory size={28} />
                  </div>
                  <div className="vp-empty-title" style={emptyTitleStyle}>
                    正在准备产线回放
                  </div>
                  <div className="vp-empty-text" style={emptyTextStyle}>
                    {linePendingText ||
                      '确认验证后，将依次生成工序并运行仿真，完成后自动开始产线回放。'}
                  </div>
                </div>
              </div>
            )}

            {mode === 'part' && !resolvedStlUrl && !genActive && (
              <div className="vp-overlay" style={overlayStyle}>
                <div className="vp-empty">
                  <div className="vp-empty-icon" style={emptyIconStyle}>
                    <IconCube size={28} />
                  </div>
                  <div className="vp-empty-title" style={emptyTitleStyle}>
                    等待生成零件
                  </div>
                  <div className="vp-empty-text" style={emptyTextStyle}>
                    在下方描述零件，点击「生成模型」或「一键演示」
                    <br />
                    LLM 生成 build123d 脚本并渲染 STL
                  </div>
                </div>
              </div>
            )}

            {mode === 'part' && resolvedStlUrl && loading && !genActive && (
              <div className="vp-overlay" style={overlayStyle}>
                <div className="vp-empty">
                  <div className="vp-spinner-lg" style={spinnerStyle} />
                  <div className="vp-empty-title" style={emptyTitleStyle}>
                    正在加载 STL 模型…
                  </div>
                  <div className="vp-empty-text mono" style={emptyTextStyle}>
                    {stlUrl}
                  </div>
                </div>
              </div>
            )}

            {mode === 'part' && resolvedStlUrl && !loading && partError && (
              <div className="vp-overlay" style={overlayStyle}>
                <div className="vp-overlay-card">
                  <div className="vp-icon-bad" style={badIconStyle}>
                    <IconAlert size={22} />
                  </div>
                  <div className="vp-empty-title" style={emptyTitleStyle}>
                    模型加载失败
                  </div>
                  <div className="vp-empty-text" style={emptyTextStyle}>
                    {partError}
                  </div>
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

            {mode === 'line' && plan && !hasPlanContent && !genActive && (
              <div className="vp-inline-warn">
                <IconAlert size={14} />
                {plan.stations.length === 0
                  ? '工序数据为空，无法绘制产线'
                  : '轨迹中没有工件事件，无法回放工件流转'}
              </div>
            )}

            {mode === 'line' && plan && !genActive && (
              <div
                className="legend"
                aria-label="图例"
                style={{
                  background: ui.legendBg,
                  borderColor: ui.legendBorder,
                  boxShadow: ui.legendShadow,
                  color: ui.legendText,
                  WebkitBackdropFilter: glassFilter,
                  backdropFilter: glassFilter,
                }}
              >
                <span className="legend-title" style={{ color: ui.legendTitle }}>
                  工位状态
                </span>
                {MACHINE_STATES.map((s) => (
                  <span key={s} className="legend-item">
                    <i style={{ background: LAMP_COLORS[s], color: LAMP_COLORS[s] }} />
                    {LAMP_LABELS[s]}
                  </span>
                ))}
                <span className="legend-sep" style={{ background: ui.legendSep }} />
                <span className="legend-title" style={{ color: ui.legendTitle }}>
                  工件
                </span>
                {PART_STATUS_SWATCHES.map((p) => (
                  <span key={p.label} className="legend-item">
                    <i className="sq" style={{ background: p.color }} />
                    {p.label}
                  </span>
                ))}
              </div>
            )}

            {showReset ? (
              <button
                type="button"
                className="vp-reset-btn"
                onClick={handleResetView}
                aria-label="重置视角"
                title="重置视角"
                style={{
                  position: 'absolute',
                  top: fullscreen ? 52 : 12,
                  right: 12,
                  zIndex: 3,
                  width: 30,
                  height: 30,
                  padding: 0,
                  display: 'inline-flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  borderRadius: 10,
                  border: `1px solid ${ui.btnBorder}`,
                  background: ui.btnBg,
                  color: ui.btnText,
                  boxShadow: ui.btnShadow,
                  WebkitBackdropFilter: glassFilter,
                  backdropFilter: glassFilter,
                  cursor: 'pointer',
                  transition: 'background 0.15s ease, color 0.15s ease, border-color 0.15s ease',
                }}
              >
                <IconResetView />
              </button>
            ) : null}

            <div className="viewport-hint" style={{ color: ui.hint }}>
              拖拽旋转 · 滚轮缩放 · 右键平移
            </div>
          </>
        )}
      </div>
    </div>
  );
}

// Memoized so chat streaming / panel updates only re-render the viewport when
// one of its own props (including the derived genAnim) actually changes.
export default memo(Viewport3D);
