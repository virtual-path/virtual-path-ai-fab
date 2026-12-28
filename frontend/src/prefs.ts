// Local UI preferences persisted in localStorage under `aifab.prefs`.
export interface Prefs {
  defaultWorkpieces: number;
  seed: number;
  sidebarCollapsed: boolean;
}

export const PREFS_KEY = 'aifab.prefs';
export const MAX_SEED = 2_147_483_647;

export const DEFAULT_PREFS: Prefs = {
  defaultWorkpieces: 10,
  seed: 42,
  sidebarCollapsed: false,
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

/** Coerce arbitrary input into a valid Prefs object; missing/bad fields fall back to `base`. */
export function sanitizePrefs(input: unknown, base: Prefs = DEFAULT_PREFS): Prefs {
  const raw = input && typeof input === 'object' ? (input as Partial<Prefs>) : {};
  return {
    defaultWorkpieces: clampInt(raw.defaultWorkpieces ?? base.defaultWorkpieces, 1, 100, base.defaultWorkpieces),
    seed: clampInt(raw.seed ?? base.seed, 0, MAX_SEED, base.seed),
    sidebarCollapsed:
      typeof raw.sidebarCollapsed === 'boolean' ? raw.sidebarCollapsed : base.sidebarCollapsed,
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
