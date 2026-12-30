// Desktop host bridge (WebView2 launcher). The launcher renders a borderless
// window and exposes `window.chrome.webview`; the page draws its own title bar
// inside `.topbar` and drives the native window through string messages:
//   page -> host : 'win:minimize' | 'win:toggleMax' | 'win:close' | 'win:drag'
//                  | 'win:fullscreen:enter' | 'win:fullscreen:exit'
//                  | 'win:open:exports' (open <data>/exports in Explorer)
//   host -> page : 'win:state:max' | 'win:state:normal' | { type: 'win:state', maximized }
// In a regular browser (Vite, packaged web build, QA) no host is present, so
// `isDesktop` stays false and `.win-controls` is hidden via CSS.
import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type MouseEvent as ReactMouseEvent,
} from 'react';

export const WIN_MINIMIZE = 'win:minimize';
export const WIN_TOGGLE_MAX = 'win:toggleMax';
export const WIN_CLOSE = 'win:close';
export const WIN_DRAG = 'win:drag';
/** Scene fullscreen: launcher expands the borderless window to the full monitor bounds. */
export const WIN_FULLSCREEN_ENTER = 'win:fullscreen:enter';
/** Scene fullscreen off: launcher restores the previous window bounds. */
export const WIN_FULLSCREEN_EXIT = 'win:fullscreen:exit';
/** Open the native exports folder (`<data>/exports`) in Explorer. */
export const WIN_OPEN_EXPORTS = 'win:open:exports';

export const WIN_STATE_MAX = 'win:state:max';
export const WIN_STATE_NORMAL = 'win:state:normal';

/** Interactive elements inside the title bar that must keep native behavior. */
const NO_DRAG_SELECTOR = 'button, a, input, textarea, select, [data-no-drag], [role="tab"]';

interface WebViewMessageEvent {
  data: unknown;
}

interface WebViewHost {
  postMessage: (message: string) => void;
  addEventListener?: (type: 'message', listener: (event: WebViewMessageEvent) => void) => void;
  removeEventListener?: (type: 'message', listener: (event: WebViewMessageEvent) => void) => void;
}

/** Resolve the WebView2 host object, or null when running in a normal browser. */
export function getDesktopHost(): WebViewHost | null {
  const wv = (window as unknown as { chrome?: { webview?: unknown } }).chrome?.webview as
    | Partial<WebViewHost>
    | undefined;
  if (wv && typeof wv.postMessage === 'function') return wv as WebViewHost;
  return null;
}

/** True when the page runs inside the desktop WebView2 launcher. */
export function isDesktopHost(): boolean {
  return getDesktopHost() !== null;
}

/** Alias used by export UI: is there a native host that can act on messages? */
export const hasHost = isDesktopHost;

/** True when the native "open exports folder" bridge is available (desktop host). */
export function canOpenExports(): boolean {
  return isDesktopHost();
}

/**
 * Ask the desktop host to open `<data>/exports` in Explorer (posts
 * `win:open:exports`). No-op in a regular browser. Returns true when the
 * message was handed to a host.
 */
export function openExportsFolder(): boolean {
  const host = getDesktopHost();
  if (!host) return false;
  host.postMessage(WIN_OPEN_EXPORTS);
  return true;
}

/**
 * Normalize a host message into the maximized flag.
 * Accepts the plain strings and the `{ type: 'win:state', maximized }` object
 * (also when the object arrives JSON-encoded as a string). Null = ignore.
 */
export function parseWindowStateMessage(data: unknown): boolean | null {
  if (typeof data === 'string') {
    if (data === WIN_STATE_MAX) return true;
    if (data === WIN_STATE_NORMAL) return false;
    const trimmed = data.trim();
    if (trimmed.startsWith('{') && trimmed.endsWith('}')) {
      try {
        return parseWindowStateMessage(JSON.parse(trimmed) as unknown);
      } catch {
        return null;
      }
    }
    return null;
  }
  if (data && typeof data === 'object') {
    const rec = data as { type?: unknown; maximized?: unknown };
    if (rec.type === 'win:state' && typeof rec.maximized === 'boolean') return rec.maximized;
  }
  return null;
}

function isNoDragTarget(target: EventTarget | null): boolean {
  return target instanceof Element && target.closest(NO_DRAG_SELECTOR) !== null;
}

export interface DesktopWindowApi {
  /** True when running inside the WebView2 desktop host. */
  isDesktop: boolean;
  /** Mirrors the native window state reported by the host. */
  isMaximized: boolean;
  minimize: () => void;
  toggleMax: () => void;
  close: () => void;
  /** Ask the host to expand to full monitor bounds (desktop scene fullscreen). */
  enterFullscreen: () => void;
  /** Ask the host to restore the window bounds captured before fullscreen. */
  exitFullscreen: () => void;
  /** Ask the host to open `<data>/exports` in Explorer (desktop only; no-op in browsers). */
  openExportsFolder: () => void;
  /** Ask the host to start a native window drag (move / snap). */
  startDrag: () => void;
  /** `.topbar` onMouseDown handler: starts a drag from empty title bar space. */
  handleTitlebarMouseDown: (e: ReactMouseEvent<HTMLElement>) => void;
  /** `.topbar` onDoubleClick handler: toggles maximize from empty title bar space. */
  handleTitlebarDoubleClick: (e: ReactMouseEvent<HTMLElement>) => void;
}

/**
 * Desktop window bridge hook. Marks `<html data-desktop="true">` while the
 * WebView2 host is present (CSS shows `.win-controls` only then) and keeps
 * `isMaximized` in sync with host state messages.
 */
export function useDesktopWindow(): DesktopWindowApi {
  const hostRef = useRef<WebViewHost | null>(null);
  const [isDesktop] = useState<boolean>(() => {
    const host = getDesktopHost();
    if (host) {
      hostRef.current = host;
      document.documentElement.dataset.desktop = 'true';
      return true;
    }
    return false;
  });
  const [isMaximized, setIsMaximized] = useState(false);

  useEffect(() => {
    const host = getDesktopHost();
    hostRef.current = host;
    if (!host) {
      delete document.documentElement.dataset.desktop;
      return;
    }
    document.documentElement.dataset.desktop = 'true';
    const onMessage = (event: WebViewMessageEvent) => {
      const next = parseWindowStateMessage(event?.data);
      if (next !== null) setIsMaximized(next);
    };
    host.addEventListener?.('message', onMessage);
    return () => {
      host.removeEventListener?.('message', onMessage);
      delete document.documentElement.dataset.desktop;
      if (hostRef.current === host) hostRef.current = null;
    };
  }, []);

  const send = useCallback((message: string) => {
    const host = hostRef.current ?? getDesktopHost();
    if (!host) return;
    hostRef.current = host;
    host.postMessage(message);
  }, []);

  const minimize = useCallback(() => send(WIN_MINIMIZE), [send]);
  const toggleMax = useCallback(() => send(WIN_TOGGLE_MAX), [send]);
  const close = useCallback(() => send(WIN_CLOSE), [send]);
  const enterFullscreen = useCallback(() => send(WIN_FULLSCREEN_ENTER), [send]);
  const exitFullscreen = useCallback(() => send(WIN_FULLSCREEN_EXIT), [send]);
  const openExports = useCallback(() => {
    // Post only when a native host is present (browser = silent no-op).
    if (hostRef.current ?? getDesktopHost()) send(WIN_OPEN_EXPORTS);
  }, [send]);
  const startDrag = useCallback(() => send(WIN_DRAG), [send]);

  const handleTitlebarMouseDown = useCallback(
    (e: ReactMouseEvent<HTMLElement>) => {
      if (!isDesktop) return;
      if (e.button !== 0 || isNoDragTarget(e.target)) return;
      e.preventDefault();
      send(WIN_DRAG);
    },
    [isDesktop, send],
  );

  const handleTitlebarDoubleClick = useCallback(
    (e: ReactMouseEvent<HTMLElement>) => {
      if (!isDesktop) return;
      if (e.button !== 0 || isNoDragTarget(e.target)) return;
      e.preventDefault();
      send(WIN_TOGGLE_MAX);
    },
    [isDesktop, send],
  );

  return {
    isDesktop,
    isMaximized,
    minimize,
    toggleMax,
    close,
    enterFullscreen,
    exitFullscreen,
    openExportsFolder: openExports,
    startDrag,
    handleTitlebarMouseDown,
    handleTitlebarDoubleClick,
  };
}
