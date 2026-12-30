// Inline engineering-drawing viewer: fetches the sheet SVG (cache-busted),
// adopts the <svg> root node and switches / zooms / pans through the viewBox
// so line work stays crisp. Also exports the shared view chips and zoom
// controls used by the center drawing stage and both editor modals.
// Interaction: mouse wheel (or Ctrl+wheel / pinch) zooms smoothly around the
// current pan, dragging pans while zoomed (clamped to the active view window),
// double-click resets to fit (zoom 100%, pan centred).
import {
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type PointerEvent as ReactPointerEvent,
} from 'react';
import { apiUrl, withQuery } from '../api/client';
import { SHEET_H, SHEET_W, viewFallbackLabel } from '../drawing';
import type { DrawingViewInfo } from '../types';
import { IconAlert, IconDrawing, IconRefresh } from './icons';

export const MIN_ZOOM = 1;
export const MAX_ZOOM = 4;
export const ZOOM_STEP = 0.25;
/** Padding around a view cell when zoomed in (sheet mm). */
export const VIEW_PAD_MM = 7;

export type SheetBox = [number, number, number, number];

export function clampZoom(z: number): number {
  if (!Number.isFinite(z)) return MIN_ZOOM;
  return Math.round(Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, z)) * 100) / 100;
}

function clampNum(v: number, lo: number, hi: number): number {
  return Math.min(hi, Math.max(lo, v));
}

/** Un-zoomed sheet-mm window of the active view (view cell + padding, or the whole sheet). */
function baseWindowMm(
  activeViewId: string,
  views: DrawingViewInfo[],
): { x0: number; y0: number; w: number; h: number } {
  let x0 = 0;
  let y0 = 0;
  let w = SHEET_W;
  let h = SHEET_H;
  if (activeViewId !== 'full') {
    const view = views.find((v) => v.id === activeViewId);
    if (view) {
      const [cx0, cy0, cx1, cy1] = view.cell;
      const px0 = Math.max(0, cx0 - VIEW_PAD_MM);
      const px1 = Math.min(SHEET_W, cx1 + VIEW_PAD_MM);
      const py0 = Math.max(0, cy0 - VIEW_PAD_MM);
      const py1 = Math.min(SHEET_H, cy1 + VIEW_PAD_MM);
      if (px1 > px0 && py1 > py0) {
        x0 = px0;
        y0 = py0;
        w = px1 - px0;
        h = py1 - py0;
      }
    }
  }
  return { x0, y0, w, h };
}

/**
 * Maximum pan offset (sheet mm, x→right / y→up) for the active view at `zoom`.
 * The view window may travel until its edge reaches the active view cell edge,
 * so zoom = 1 (or a fully visible sheet) cannot be panned.
 */
export function panLimits(
  activeViewId: string,
  views: DrawingViewInfo[],
  zoom: number,
  _sheet: SheetBox = [0, 0, SHEET_W, SHEET_H],
): { x: number; y: number } {
  const base = baseWindowMm(activeViewId, views);
  const z = clampZoom(zoom);
  return {
    x: Math.max(0, (base.w - base.w / z) / 2),
    y: Math.max(0, (base.h - base.h / z) / 2),
  };
}

/** Visible window size in sheet mm for the active view at `zoom` (used for drag→mm conversion). */
export function windowSizeMm(
  activeViewId: string,
  views: DrawingViewInfo[],
  zoom: number,
): { w: number; h: number } {
  const base = baseWindowMm(activeViewId, views);
  const z = clampZoom(zoom);
  return { w: base.w / z, h: base.h / z };
}

/**
 * viewBox for the active view + zoom factor + pan offset.
 * Cells use sheet mm with origin at the BOTTOM-LEFT (sheet 297 × 210); the SVG
 * user space has its origin at the TOP-LEFT, so Y is flipped here. `sheet` is
 * the root SVG viewBox (defaults to 0 0 297 210) to stay correct if a backend
 * emits a scaled user space. `pan` is `[xMm, yMm]`: positive x/y shift the
 * visible window right / up (clamped to the active view window limits).
 */
export function computeViewBox(
  activeViewId: string,
  views: DrawingViewInfo[],
  zoom: number,
  sheet: SheetBox = [0, 0, SHEET_W, SHEET_H],
  pan: readonly [number, number] = [0, 0],
): SheetBox {
  const [sx0, sy0, sw, sh] = sheet;
  const scaleX = sw / SHEET_W;
  const scaleY = sh / SHEET_H;
  const { x0, y0, w, h } = baseWindowMm(activeViewId, views);
  const z = clampZoom(zoom);
  const cx = x0 + w / 2;
  const cy = y0 + h / 2;
  const vw = w / z;
  const vh = h / z;
  const maxPanX = Math.max(0, (w - vw) / 2);
  const maxPanY = Math.max(0, (h - vh) / 2);
  const panX = clampNum(Number.isFinite(pan[0]) ? pan[0] : 0, -maxPanX, maxPanX);
  const panY = clampNum(Number.isFinite(pan[1]) ? pan[1] : 0, -maxPanY, maxPanY);
  const mmX = cx - vw / 2 + panX;
  const mmY = cy - vh / 2 + panY;
  const svgX = sx0 + mmX * scaleX;
  const svgY = sy0 + (SHEET_H - (mmY + vh)) * scaleY;
  return [svgX, svgY, vw * scaleX, vh * scaleY];
}

export function formatViewBox(box: SheetBox): string {
  return box.map((n) => Number(n.toFixed(3))).join(' ');
}

// --- Shared controls ---------------------------------------------------------

export interface ViewChipsProps {
  views: DrawingViewInfo[];
  activeViewId: string;
  onViewChange: (viewId: string) => void;
  className?: string;
  disabled?: boolean;
}

/** View switcher chips: 整图 + each server view (legacy tasks only get 整图). */
export function ViewChips({ views, activeViewId, onViewChange, className, disabled }: ViewChipsProps) {
  const items = useMemo(
    () => [
      { id: 'full', label: '整图' },
      ...views.map((v) => ({ id: v.id, label: v.label || viewFallbackLabel(v.id) })),
    ],
    [views],
  );
  const active = activeViewId === 'full' || views.some((v) => v.id === activeViewId) ? activeViewId : 'full';
  return (
    <div
      className={`view-chips${className ? ` ${className}` : ''}`}
      role="tablist"
      aria-label="工程图视图"
    >
      {items.map((item) => {
        const on = active === item.id;
        return (
          <button
            key={item.id}
            type="button"
            role="tab"
            aria-selected={on}
            aria-pressed={on}
            className={`view-chip${on ? ' is-active' : ''}`}
            data-view-id={item.id}
            disabled={disabled}
            onClick={() => onViewChange(item.id)}
            title={`切换到${item.label}`}
          >
            {item.label}
          </button>
        );
      })}
    </div>
  );
}

export interface ZoomControlsProps {
  zoom: number;
  onZoomChange: (zoom: number) => void;
  className?: string;
  disabled?: boolean;
}

/** Zoom buttons: − / + / 适应 (viewBox zoom, 100%–400%). */
export function ZoomControls({ zoom, onZoomChange, className, disabled }: ZoomControlsProps) {
  const z = clampZoom(zoom);
  return (
    <div className={`view-zoom${className ? ` ${className}` : ''}`} role="group" aria-label="工程图缩放">
      <button
        type="button"
        className="view-zoom-btn view-zoom-out"
        onClick={() => onZoomChange(clampZoom(z - ZOOM_STEP))}
        disabled={disabled || z <= MIN_ZOOM}
        aria-label="缩小工程图"
        title="缩小"
      >
        −
      </button>
      <span className="view-zoom-val mono" title="当前缩放比例">
        {Math.round(z * 100)}%
      </span>
      <button
        type="button"
        className="view-zoom-btn view-zoom-in"
        onClick={() => onZoomChange(clampZoom(z + ZOOM_STEP))}
        disabled={disabled || z >= MAX_ZOOM}
        aria-label="放大工程图"
        title="放大"
      >
        +
      </button>
      <button
        type="button"
        className="view-zoom-btn view-zoom-fit"
        onClick={() => onZoomChange(1)}
        disabled={disabled || z === 1}
        title="适应窗口（100%）"
      >
        适应
      </button>
    </div>
  );
}

// --- SVG parsing / hosting ---------------------------------------------------

interface ParsedSheet {
  node: SVGSVGElement;
  box: SheetBox;
}

function parseSvgSheet(text: string): ParsedSheet | null {
  let doc: Document;
  try {
    doc = new DOMParser().parseFromString(text, 'image/svg+xml');
  } catch {
    return null;
  }
  const root = doc.documentElement as Element | null;
  if (!root || root.tagName.toLowerCase() !== 'svg') return null;
  if (doc.getElementsByTagName('parsererror').length > 0) return null;
  // Defensive sanitising: the sheet is our own SVG, still strip active content.
  root.querySelectorAll('script, foreignObject').forEach((n) => n.remove());
  const all: Element[] = [root, ...Array.from(root.querySelectorAll('*'))];
  for (const el of all) {
    for (const attr of Array.from(el.attributes)) {
      const name = attr.name.toLowerCase();
      if (name.startsWith('on')) {
        el.removeAttribute(attr.name);
      } else if (
        (name === 'href' || name === 'xlink:href') &&
        /^\s*javascript:/i.test(attr.value)
      ) {
        el.removeAttribute(attr.name);
      }
    }
  }
  let box: SheetBox = [0, 0, SHEET_W, SHEET_H];
  const rawVb = (root.getAttribute('viewBox') || '').trim();
  if (rawVb) {
    const parts = rawVb.split(/[\s,]+/).map(Number);
    if (
      parts.length === 4 &&
      parts.every((n) => Number.isFinite(n)) &&
      parts[2] > 0 &&
      parts[3] > 0
    ) {
      box = [parts[0], parts[1], parts[2], parts[3]];
    }
  }
  const node = document.importNode(root, true) as SVGSVGElement;
  node.removeAttribute('width');
  node.removeAttribute('height');
  node.style.removeProperty('width');
  node.style.removeProperty('height');
  node.setAttribute('width', '100%');
  node.setAttribute('height', '100%');
  node.setAttribute('preserveAspectRatio', 'xMidYMid meet');
  node.setAttribute('focusable', 'false');
  node.classList.add('dsv-svg');
  return { node, box };
}

function SvgHost({ sheet, viewBox, ariaLabel }: { sheet: ParsedSheet; viewBox: string; ariaLabel: string }) {
  const hostRef = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    const node = sheet.node;
    if (node.parentNode !== host) host.replaceChildren(node);
    node.setAttribute('viewBox', viewBox);
    node.setAttribute('preserveAspectRatio', 'xMidYMid meet');
    node.setAttribute('width', '100%');
    node.setAttribute('height', '100%');
    node.setAttribute('role', 'img');
    node.setAttribute('aria-label', ariaLabel);
  }, [sheet, viewBox, ariaLabel]);
  return <div ref={hostRef} className="dsv-host" />;
}

// --- Viewer ------------------------------------------------------------------

export interface DrawingSheetViewProps {
  /** SVG path or resolved URL (cache-busting query is the caller's job). */
  svgUrl?: string | null;
  /** Pre-fetched SVG markup (skips the network request; useful in tests). */
  svgText?: string;
  views?: DrawingViewInfo[];
  /** Controlled active view id ("full" or a view id); omit for uncontrolled. */
  activeViewId?: string;
  defaultActiveViewId?: string;
  onViewChange?: (viewId: string) => void;
  /** Controlled zoom factor (1–4); omit for uncontrolled. */
  zoom?: number;
  defaultZoom?: number;
  onZoomChange?: (zoom: number) => void;
  /** Render built-in view chips + zoom buttons above the sheet. */
  showControls?: boolean;
  className?: string;
  ariaLabel?: string;
}

export default function DrawingSheetView({
  svgUrl,
  svgText,
  views,
  activeViewId,
  defaultActiveViewId = 'full',
  onViewChange,
  zoom,
  defaultZoom = 1,
  onZoomChange,
  showControls = false,
  className,
  ariaLabel = '工程图图纸',
}: DrawingSheetViewProps) {
  const viewList = useMemo<DrawingViewInfo[]>(() => (Array.isArray(views) ? views : []), [views]);
  const [innerView, setInnerView] = useState(defaultActiveViewId);
  const [innerZoom, setInnerZoom] = useState(clampZoom(defaultZoom));
  const rawView = activeViewId ?? innerView;
  const effectiveView = rawView !== 'full' && !viewList.some((v) => v.id === rawView) ? 'full' : rawView;
  const currentZoom = clampZoom(zoom ?? innerZoom);

  // --- Fetch (or accept direct svgText) --------------------------------------
  const resolved = svgUrl ? apiUrl(svgUrl) : '';
  const [loaded, setLoaded] = useState<{ key: string; text: string } | null>(null);
  const [fetchState, setFetchState] = useState<'idle' | 'loading' | 'ready' | 'error'>('idle');
  const [fetchError, setFetchError] = useState('');
  const [retryTick, setRetryTick] = useState(0);
  const direct = svgText !== undefined;

  useEffect(() => {
    if (direct) return;
    if (!resolved) {
      setLoaded(null);
      setFetchState('idle');
      setFetchError('');
      return;
    }
    const ctrl = new AbortController();
    setLoaded(null);
    setFetchState('loading');
    setFetchError('');
    const url = retryTick > 0 ? withQuery(resolved, `retry=${retryTick}`) : resolved;
    void (async () => {
      try {
        const res = await fetch(url, {
          signal: ctrl.signal,
          headers: { Accept: 'image/svg+xml' },
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const text = await res.text();
        if (ctrl.signal.aborted) return;
        setLoaded({ key: resolved, text });
        setFetchState('ready');
      } catch (err) {
        if (ctrl.signal.aborted) return;
        setFetchState('error');
        setFetchError(err instanceof Error && err.message ? err.message : '无法加载工程图');
      }
    })();
    return () => ctrl.abort();
  }, [resolved, direct, retryTick]);

  const sourceText = direct
    ? (svgText ?? '')
    : fetchState === 'ready' && loaded && loaded.key === resolved
      ? loaded.text
      : '';

  const sheet = useMemo<ParsedSheet | null>(() => (sourceText ? parseSvgSheet(sourceText) : null), [sourceText]);

  type ViewStatus = 'idle' | 'loading' | 'ready' | 'error';
  let status: ViewStatus;
  if (direct) {
    status = !sourceText.trim() ? 'idle' : sheet ? 'ready' : 'error';
  } else {
    status = !resolved ? 'idle' : fetchState === 'loading' ? 'loading' : fetchState === 'error' ? 'error' : sheet ? 'ready' : fetchState === 'ready' ? 'error' : 'idle';
  }
  const errorText =
    status === 'error'
      ? !direct && fetchState === 'error'
        ? fetchError || '无法加载工程图'
        : '工程图 SVG 解析失败'
      : '';

  // --- Fit the 297:210 sheet inside the frame --------------------------------
  const frameRef = useRef<HTMLDivElement>(null);
  const [frame, setFrame] = useState({ w: 0, h: 0 });
  useEffect(() => {
    const el = frameRef.current;
    if (!el) return;
    const measure = () => {
      const rect = el.getBoundingClientRect();
      const w = Math.max(0, Math.round(rect.width));
      const h = Math.max(0, Math.round(rect.height));
      setFrame((prev) => (prev.w === w && prev.h === h ? prev : { w, h }));
    };
    measure();
    if (typeof ResizeObserver === 'undefined') {
      window.addEventListener('resize', measure);
      return () => window.removeEventListener('resize', measure);
    }
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const FRAME_PAD = 10;
  const availW = Math.max(0, frame.w - FRAME_PAD * 2);
  const availH = Math.max(0, frame.h - FRAME_PAD * 2);
  let sheetW = 0;
  let sheetH = 0;
  if (availW > 0 && availH > 0) {
    sheetW = availW;
    sheetH = sheetW * (SHEET_H / SHEET_W);
    if (sheetH > availH) {
      sheetH = availH;
      sheetW = sheetH * (SHEET_W / SHEET_H);
    }
  }

  const sheetBox = sheet?.box ?? ([0, 0, SHEET_W, SHEET_H] as SheetBox);

  // --- Pan state (sheet mm, clamped to the active view window) ----------------
  const [pan, setPan] = useState({ x: 0, y: 0 });
  const [dragging, setDragging] = useState(false);
  const sheetRef = useRef<HTMLDivElement>(null);
  const dragRef = useRef<{
    pointerId: number;
    startX: number;
    startY: number;
    panX: number;
    panY: number;
    mmPerPx: number;
    moved: boolean;
  } | null>(null);

  const limits = useMemo(
    () => panLimits(effectiveView, viewList, currentZoom, sheetBox),
    [effectiveView, viewList, currentZoom, sheetBox],
  );
  const canPan = currentZoom > 1 && (limits.x > 0.01 || limits.y > 0.01);

  // Reset pan on view switch and keep it inside the limits when zoom changes
  // (fit / 100% collapses the limits to zero, which recentres the sheet).
  useEffect(() => {
    setPan({ x: 0, y: 0 });
  }, [effectiveView]);

  useEffect(() => {
    setPan((p) => {
      const nx = clampNum(p.x, -limits.x, limits.x);
      const ny = clampNum(p.y, -limits.y, limits.y);
      return nx === p.x && ny === p.y ? p : { x: nx, y: ny };
    });
  }, [limits.x, limits.y]);

  useEffect(() => {
    if (status !== 'ready' || canPan) return;
    dragRef.current = null;
    setDragging(false);
  }, [status, canPan]);

  const viewBox = useMemo(
    () => formatViewBox(computeViewBox(effectiveView, viewList, currentZoom, sheetBox, [pan.x, pan.y])),
    [effectiveView, viewList, currentZoom, sheetBox, pan.x, pan.y],
  );

  const changeView = (id: string) => {
    setPan({ x: 0, y: 0 });
    if (activeViewId === undefined) setInnerView(id);
    if (zoom === undefined) setInnerZoom(1);
    else onZoomChange?.(1);
    onViewChange?.(id);
  };
  const changeZoom = (z: number) => {
    const next = clampZoom(z);
    const lim = panLimits(effectiveView, viewList, next, sheetBox);
    setPan((p) => {
      const nx = clampNum(p.x, -lim.x, lim.x);
      const ny = clampNum(p.y, -lim.y, lim.y);
      return nx === p.x && ny === p.y ? p : { x: nx, y: ny };
    });
    if (zoom === undefined) setInnerZoom(next);
    onZoomChange?.(next);
  };
  const resetFit = () => {
    setPan({ x: 0, y: 0 });
    changeZoom(1);
  };

  // --- Wheel zoom: native non-passive listener so preventDefault works -------
  // (also stops browser Ctrl+wheel page zoom while the pointer is over the sheet)
  const zoomRef = useRef(currentZoom);
  zoomRef.current = currentZoom;
  const statusRef = useRef(status);
  statusRef.current = status;
  const changeZoomRef = useRef(changeZoom);
  changeZoomRef.current = changeZoom;

  useEffect(() => {
    const el = frameRef.current;
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      if (statusRef.current !== 'ready') return;
      if (e.deltaY === 0 && e.deltaX !== 0) return;
      e.preventDefault();
      const cur = zoomRef.current;
      // Exponential factor: smooth for both notched wheels (~100-120) and trackpads.
      const factor = Math.exp(-e.deltaY * (e.ctrlKey ? 0.0024 : 0.0016));
      const next = clampZoom(cur * factor);
      if (next !== cur) changeZoomRef.current(next);
    };
    el.addEventListener('wheel', onWheel, { passive: false });
    return () => el.removeEventListener('wheel', onWheel);
  }, []);

  // --- Drag to pan while zoomed ------------------------------------------------
  const onSheetPointerDown = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (status !== 'ready' || !canPan || e.button !== 0) return;
    const el = sheetRef.current;
    if (!el) return;
    const win = windowSizeMm(effectiveView, viewList, currentZoom);
    const mmPerPx = win.w / Math.max(1, el.clientWidth);
    dragRef.current = {
      pointerId: e.pointerId,
      startX: e.clientX,
      startY: e.clientY,
      panX: pan.x,
      panY: pan.y,
      mmPerPx,
      moved: false,
    };
    try {
      el.setPointerCapture(e.pointerId);
    } catch {
      // Pointer capture is best-effort (older engines / synthetic events).
    }
  };
  const onSheetPointerMove = (e: ReactPointerEvent<HTMLDivElement>) => {
    const d = dragRef.current;
    if (!d || d.pointerId !== e.pointerId) return;
    const dx = e.clientX - d.startX;
    const dy = e.clientY - d.startY;
    if (!d.moved && Math.hypot(dx, dy) < 3) return;
    d.moved = true;
    setDragging(true);
    // Drag right → content follows the pointer → the view window moves left.
    // Drag down → content moves down → the window moves up (mm y is bottom-up).
    const nx = clampNum(d.panX - dx * d.mmPerPx, -limits.x, limits.x);
    const ny = clampNum(d.panY + dy * d.mmPerPx, -limits.y, limits.y);
    setPan((p) => (p.x === nx && p.y === ny ? p : { x: nx, y: ny }));
  };
  const endSheetDrag = (e: ReactPointerEvent<HTMLDivElement>) => {
    const d = dragRef.current;
    if (!d || d.pointerId !== e.pointerId) return;
    dragRef.current = null;
    // Always clear the flag: pointermove + pointerup can land in the same tick,
    // so the `dragging` state captured in this closure may still be stale.
    setDragging(false);
    try {
      sheetRef.current?.releasePointerCapture(e.pointerId);
    } catch {
      // Already released.
    }
  };
  const onSheetDoubleClick = () => {
    if (status !== 'ready') return;
    resetFit();
  };

  const panXOut = Number(clampNum(pan.x, -limits.x, limits.x).toFixed(2));
  const panYOut = Number(clampNum(pan.y, -limits.y, limits.y).toFixed(2));

  return (
    <div
      className={`dsv-root${className ? ` ${className}` : ''}`}
      data-drawing-viewer="true"
      data-view={effectiveView}
      data-zoom={currentZoom}
      data-status={status}
      data-pan-x={panXOut}
      data-pan-y={panYOut}
      data-pannable={canPan ? 'true' : 'false'}
    >
      {showControls ? (
        <div className="dsv-controls">
          <ViewChips
            views={viewList}
            activeViewId={effectiveView}
            onViewChange={changeView}
            disabled={status !== 'ready'}
          />
          <ZoomControls zoom={currentZoom} onZoomChange={changeZoom} disabled={status !== 'ready'} />
        </div>
      ) : null}

      <div className="dsv-frame" ref={frameRef}>
        {status === 'loading' ? (
          <div className="dsv-skeleton" role="status" aria-live="polite">
            <span className="spinner spinner-dark" />
            <span>正在加载工程图…</span>
            <i className="dsv-skel-line" style={{ width: '62%' }} />
            <i className="dsv-skel-line" style={{ width: '84%' }} />
            <i className="dsv-skel-line" style={{ width: '46%' }} />
          </div>
        ) : null}

        {status === 'error' ? (
          <div className="dsv-error" role="alert">
            <span className="dsv-state-icon">
              <IconAlert size={20} />
            </span>
            <b>工程图加载失败</b>
            <span className="dsv-error-text">{errorText}</span>
            <button
              type="button"
              className="btn btn-sm dsv-retry-btn"
              onClick={() => setRetryTick((v) => v + 1)}
            >
              <IconRefresh size={13} /> 重试
            </button>
          </div>
        ) : null}

        {status === 'idle' ? (
          <div className="dsv-empty">
            <span className="dsv-state-icon">
              <IconDrawing size={20} />
            </span>
            <b>暂无可预览的工程图</b>
          </div>
        ) : null}

        {status === 'ready' && sheet ? (
          <div
            ref={sheetRef}
            className={`dsv-sheet${currentZoom > 1 ? ' is-zoomed' : ''}${canPan ? ' is-pannable' : ''}${dragging ? ' is-panning' : ''}`}
            data-view={effectiveView}
            data-viewbox={viewBox}
            data-pan-x={panXOut}
            data-pan-y={panYOut}
            onPointerDown={onSheetPointerDown}
            onPointerMove={onSheetPointerMove}
            onPointerUp={endSheetDrag}
            onPointerCancel={endSheetDrag}
            onDoubleClick={onSheetDoubleClick}
            title="滚轮缩放 · 放大后拖动平移 · 双击适应"
            style={
              sheetW > 0 && sheetH > 0
                ? { width: `${Math.floor(sheetW)}px`, height: `${Math.floor(sheetH)}px` }
                : undefined
            }
          >
            <SvgHost sheet={sheet} viewBox={viewBox} ariaLabel={ariaLabel} />
          </div>
        ) : null}
      </div>
    </div>
  );
}
