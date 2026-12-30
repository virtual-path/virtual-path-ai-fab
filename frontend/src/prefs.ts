// Local UI preferences persisted in localStorage under `aifab.prefs`.
export type ThemeMode = 'light' | 'dark';
export type RenderQuality = 'low' | 'medium' | 'high' | 'ultra';

export const THEME_MODES: readonly ThemeMode[] = ['light', 'dark'];
export const RENDER_QUALITIES: readonly RenderQuality[] = ['low', 'medium', 'high', 'ultra'];

export interface Prefs {
  defaultWorkpieces: number;
  seed: number;
  sidebarCollapsed: boolean;
  /** Right detail rail folded into a slim 56px dock. */
  railCollapsed: boolean;
  /** Bottom composer folded into a single compact bar. */
  composerCollapsed: boolean;
  /** UI colour theme: cool porcelain light glass (default) or deep-ink dark glass. */
  theme: ThemeMode;
  /** 3D render quality preset (pixel ratio, shadows, environment lighting). */
  renderQuality: RenderQuality;
  /** Draw part outline edges in the 3D preview. */
  showEdges: boolean;
  /** Slowly auto-rotate the part preview (disabled while reduceMotion is on). */
  autoRotate: boolean;
  /** Show the 3D floor grid. */
  showGrid: boolean;
  /** Reduce non-essential animations / motion. */
  reduceMotion: boolean;
}

export const PREFS_KEY = 'aifab.prefs';
export const MAX_SEED = 2_147_483_647;

export const DEFAULT_PREFS: Prefs = {
  defaultWorkpieces: 10,
  seed: 42,
  sidebarCollapsed: false,
  railCollapsed: false,
  composerCollapsed: false,
  theme: 'light',
  renderQuality: 'high',
  showEdges: true,
  autoRotate: false,
  showGrid: true,
  reduceMotion: false,
};

function clampInt(value: unknown, min: number, max: number, fallback: number): number {
  const n =
    typeof value === 'number'
      ? value
      : typeof value === 'string' && value.trim() !== ''
        ? Number(value)
        : NaN;
  if (!Number.isFinite(n)) return fallback;
  return Math.min(max, Math.max(min, Math.round(n)));
}

function pickBool(value: unknown, fallback: boolean): boolean {
  return typeof value === 'boolean' ? value : fallback;
}

function pickTheme(value: unknown, fallback: ThemeMode): ThemeMode {
  return value === 'light' || value === 'dark' ? value : fallback;
}

function pickQuality(value: unknown, fallback: RenderQuality): RenderQuality {
  return typeof value === 'string' && (RENDER_QUALITIES as readonly string[]).includes(value)
    ? (value as RenderQuality)
    : fallback;
}

/**
 * Coerce arbitrary input into a valid Prefs object; missing/bad fields fall back to `base`.
 * Older stored prefs (without rail/composer folding or appearance fields) stay compatible.
 */
export function sanitizePrefs(input: unknown, base: Prefs = DEFAULT_PREFS): Prefs {
  const raw = input && typeof input === 'object' ? (input as Partial<Prefs>) : {};
  return {
    defaultWorkpieces: clampInt(raw.defaultWorkpieces ?? base.defaultWorkpieces, 1, 100, base.defaultWorkpieces),
    seed: clampInt(raw.seed ?? base.seed, 0, MAX_SEED, base.seed),
    sidebarCollapsed:
      typeof raw.sidebarCollapsed === 'boolean' ? raw.sidebarCollapsed : base.sidebarCollapsed,
    railCollapsed: pickBool(raw.railCollapsed, base.railCollapsed),
    composerCollapsed: pickBool(raw.composerCollapsed, base.composerCollapsed),
    theme: pickTheme(raw.theme, base.theme),
    renderQuality: pickQuality(raw.renderQuality, base.renderQuality),
    showEdges: pickBool(raw.showEdges, base.showEdges),
    autoRotate: pickBool(raw.autoRotate, base.autoRotate),
    showGrid: pickBool(raw.showGrid, base.showGrid),
    reduceMotion: pickBool(raw.reduceMotion, base.reduceMotion),
  };
}

export function loadPrefs(): Prefs {
  try {
    const text = window.localStorage.getItem(PREFS_KEY);
    if (!text) return { ...DEFAULT_PREFS };
    return sanitizePrefs(JSON.parse(text) as unknown, DEFAULT_PREFS);
  } catch {
    return { ...DEFAULT_PREFS };
  }
}

export function savePrefs(prefs: Prefs): void {
  try {
    window.localStorage.setItem(PREFS_KEY, JSON.stringify(prefs));
  } catch {
    // Storage may be unavailable (private mode / quota); preferences stay in memory.
  }
}

/** Apply the colour theme to the document root (drives CSS tokens, body glow, native controls). */
export function applyThemeToDocument(theme: ThemeMode): void {
  if (typeof document === 'undefined') return;
  const root = document.documentElement;
  if (root.dataset.theme !== theme) root.dataset.theme = theme;
  root.style.colorScheme = theme === 'dark' ? 'dark' : 'light';
}
