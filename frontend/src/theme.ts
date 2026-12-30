// Central theme registry — the single source of truth for the Law-Firm palette,
// the light/dark theme tokens and the accent presets.
//
// How theming works at runtime:
//   • `styles.css` defines the default CSS custom properties for the light theme
//     (`:root`) and the dark theme (`:root[data-theme='dark']`). Components only
//     consume those variables (or the tokens mirrored below), never raw hexes.
//   • `applyThemeToDocument(theme, { accent, overrides })` sets `data-theme`,
//     `color-scheme` and the accent / override CSS variables on <html>, so the
//     whole app (portals included) re-themes instantly.
//   • Adding a new built-in theme: add an entry to `THEMES` (tokens mirrored in
//     CSS under `:root[data-theme='<id>']`) and extend `ThemeId`.
//   • Adding a custom theme / one-off brand override without touching CSS:
//       applyThemeToDocument('dark', { accent: 'violet', overrides: { warn: '#ffd166' } })
//     `overrides` is an allow-listed map of semantic token keys → safe CSS colour
//     values (hex / rgb() / hsl()); anything else is ignored.
//   • `three/studio.ts` imports `LAW_FIRM` / `hexToInt` so the 3D scene shares the
//     exact same brand colours without duplicating hex literals.

/** Law-Firm brand book palette (immutable base colours). */
export const LAW_FIRM = {
  deepInk: '#06131F',
  ink: '#071A2F',
  navy: '#0B2843',
  navyLight: '#123B5C',
  pathBlue: '#1F6FB2',
  steel: '#2F86C4',
  sky: '#54A9DC',
  ice: '#67BBE9',
  silver: '#DCE6EF',
  mist: '#EDF3F8',
  porcelain: '#F4F7FA',
  white: '#FFFFFF',
} as const;

export type LawFirmColor = keyof typeof LAW_FIRM;

/** "#1F6FB2" -> 0x1f6fb2 (for Three.js numeric colours). */export function hexToInt(hex: string): number {
  const clean = hex.trim().replace(/^#/, '');
  const full =
    clean.length === 3
      ? clean
          .split('')
          .map((c) => c + c)
          .join('')
      : clean.slice(0, 6);
  const n = Number.parseInt(full, 16);
  return Number.isFinite(n) ? n : 0;
}

// --- Themes -------------------------------------------------------------------

export type ThemeId = 'light' | 'dark';

export const THEME_IDS: readonly ThemeId[] = ['light', 'dark'];

export function isThemeId(value: unknown): value is ThemeId {
  return value === 'light' || value === 'dark';
}

/**
 * Semantic tokens mirrored from the CSS `:root` (light) and
 * `:root[data-theme='dark']` blocks. Keys map 1:1 to CSS custom properties via
 * `TOKEN_CSS_VARS`; values must stay in sync with `styles.css`.
 */
export interface ThemeTokens {
  bg: string;
  porcelain: string;
  mist: string;
  silver: string;
  ice: string;
  sky: string;
  steel: string;
  pathBlue: string;
  navy: string;
  navyLight: string;
  deepInk: string;
  ink: string;
  ink2: string;
  muted: string;
  faint: string;
  line: string;
  lineStrong: string;
  hairline: string;
  hairlineStrong: string;
  silverLine: string;
  ok: string;
  okBg: string;
  okLine: string;
  okInk: string;
  warn: string;
  warnBg: string;
  warnLine: string;
  warnInk: string;
  bad: string;
  badBg: string;
  badLine: string;
  badInk: string;
  slateInk: string;
  violetInk: string;
  glassBg: string;
  glassBgStrong: string;
  glassBgSoft: string;
  glassBorder: string;
  glassBorderStrong: string;
  darkGlass: string;
  darkLine: string;
  surface: string;
  surface2: string;
  fieldBg: string;
  fieldBorder: string;
  chart1: string;
  chart2: string;
  chart3: string;
  chart4: string;
  chart5: string;
}

/** Semantic token key → CSS custom property name. */
export const TOKEN_CSS_VARS: Record<keyof ThemeTokens, string> = {
  bg: '--bg',
  porcelain: '--porcelain',
  mist: '--mist',
  silver: '--silver',
  ice: '--ice',
  sky: '--sky',
  steel: '--steel',
  pathBlue: '--path-blue',
  navy: '--navy',
  navyLight: '--navy-light',
  deepInk: '--deep-ink',
  ink: '--ink',
  ink2: '--ink-2',
  muted: '--muted',
  faint: '--faint',
  line: '--line',
  lineStrong: '--line-strong',
  hairline: '--hairline',
  hairlineStrong: '--hairline-strong',
  silverLine: '--silver-line',
  ok: '--ok',
  okBg: '--ok-bg',
  okLine: '--ok-line',
  okInk: '--ok-ink',
  warn: '--warn',
  warnBg: '--warn-bg',
  warnLine: '--warn-line',
  warnInk: '--warn-ink',
  bad: '--bad',
  badBg: '--bad-bg',
  badLine: '--bad-line',
  badInk: '--bad-ink',
  slateInk: '--slate-ink',
  violetInk: '--violet-ink',
  glassBg: '--glass-bg',
  glassBgStrong: '--glass-bg-strong',
  glassBgSoft: '--glass-bg-soft',
  glassBorder: '--glass-border',
  glassBorderStrong: '--glass-border-strong',
  darkGlass: '--dark-glass',
  darkLine: '--dark-line',
  surface: '--surface',
  surface2: '--surface-2',
  fieldBg: '--field-bg',
  fieldBorder: '--field-border',
  chart1: '--chart-1',
  chart2: '--chart-2',
  chart3: '--chart-3',
  chart4: '--chart-4',
  chart5: '--chart-5',
};

const LIGHT_TOKENS: ThemeTokens = {
  bg: '#EDF3F8',
  porcelain: LAW_FIRM.porcelain,
  mist: LAW_FIRM.mist,
  silver: LAW_FIRM.silver,
  ice: LAW_FIRM.ice,
  sky: LAW_FIRM.sky,
  steel: LAW_FIRM.steel,
  pathBlue: LAW_FIRM.pathBlue,
  navy: LAW_FIRM.navy,
  navyLight: LAW_FIRM.navyLight,
  deepInk: LAW_FIRM.deepInk,
  ink: LAW_FIRM.ink,
  ink2: '#143352',
  muted: '#465C74',
  faint: '#5C7189',
  line: 'rgba(255, 255, 255, 0.74)',
  lineStrong: 'rgba(255, 255, 255, 0.94)',
  hairline: 'rgba(11, 40, 67, 0.09)',
  hairlineStrong: 'rgba(11, 40, 67, 0.16)',
  silverLine: 'rgba(140, 170, 200, 0.34)',
  ok: '#0c7354',
  okBg: 'rgba(18, 128, 92, 0.11)',
  okLine: 'rgba(18, 128, 92, 0.24)',
  okInk: '#0b6146',
  warn: '#a14a07',
  warnBg: 'rgba(180, 83, 9, 0.1)',
  warnLine: 'rgba(180, 83, 9, 0.24)',
  warnInk: '#84460b',
  bad: '#c23434',
  badBg: 'rgba(209, 67, 67, 0.1)',
  badLine: 'rgba(209, 67, 67, 0.24)',
  badInk: '#9a2b2b',
  slateInk: '#46546b',
  violetInk: '#3d3b84',
  glassBg: 'rgba(255, 255, 255, 0.62)',
  glassBgStrong: 'rgba(255, 255, 255, 0.78)',
  glassBgSoft: 'rgba(255, 255, 255, 0.46)',
  glassBorder: 'rgba(255, 255, 255, 0.78)',
  glassBorderStrong: 'rgba(255, 255, 255, 0.94)',
  darkGlass: 'rgba(7, 22, 40, 0.8)',
  darkLine: 'rgba(190, 220, 250, 0.14)',
  surface: 'rgba(255, 255, 255, 0.62)',
  surface2: 'rgba(255, 255, 255, 0.44)',
  fieldBg: 'rgba(255, 255, 255, 0.62)',
  fieldBorder: 'rgba(140, 170, 200, 0.42)',
  chart1: LAW_FIRM.pathBlue,
  chart2: LAW_FIRM.steel,
  chart3: LAW_FIRM.sky,
  chart4: '#7c6bd6',
  chart5: '#c47a1c',
};

const DARK_TOKENS: ThemeTokens = {
  bg: LAW_FIRM.deepInk,
  porcelain: LAW_FIRM.porcelain,
  mist: LAW_FIRM.mist,
  silver: LAW_FIRM.silver,
  ice: LAW_FIRM.ice,
  sky: LAW_FIRM.sky,
  steel: LAW_FIRM.steel,
  pathBlue: LAW_FIRM.pathBlue,
  navy: LAW_FIRM.navyLight,
  navyLight: LAW_FIRM.navyLight,
  deepInk: LAW_FIRM.deepInk,
  ink: '#eaf2fa',
  ink2: '#d2e2f2',
  muted: '#9fb3c8',
  faint: '#8198b3',
  line: 'rgba(140, 180, 220, 0.18)',
  lineStrong: 'rgba(160, 200, 235, 0.32)',
  hairline: 'rgba(150, 190, 230, 0.14)',
  hairlineStrong: 'rgba(150, 190, 230, 0.24)',
  silverLine: 'rgba(140, 180, 220, 0.22)',
  ok: '#4ed6a8',
  okBg: 'rgba(78, 214, 168, 0.12)',
  okLine: 'rgba(78, 214, 168, 0.32)',
  okInk: '#7fe6c0',
  warn: '#ffc46b',
  warnBg: 'rgba(255, 196, 107, 0.12)',
  warnLine: 'rgba(255, 196, 107, 0.32)',
  warnInk: '#ffd28c',
  bad: '#ff8c8c',
  badBg: 'rgba(255, 120, 120, 0.12)',
  badLine: 'rgba(255, 120, 120, 0.34)',
  badInk: '#ffb3b3',
  slateInk: '#b9cadd',
  violetInk: '#c3c1f2',
  glassBg: 'rgba(10, 26, 46, 0.62)',
  glassBgStrong: 'rgba(10, 26, 46, 0.76)',
  glassBgSoft: 'rgba(10, 26, 46, 0.46)',
  glassBorder: 'rgba(140, 180, 220, 0.18)',
  glassBorderStrong: 'rgba(150, 195, 235, 0.3)',
  darkGlass: 'rgba(4, 14, 26, 0.82)',
  darkLine: 'rgba(190, 220, 250, 0.14)',
  surface: 'rgba(16, 36, 60, 0.62)',
  surface2: 'rgba(16, 36, 60, 0.44)',
  fieldBg: 'rgba(8, 22, 40, 0.62)',
  fieldBorder: 'rgba(140, 180, 220, 0.24)',
  chart1: '#6fbbe9',
  chart2: '#54a9dc',
  chart3: '#9b8cf2',
  chart4: '#ffc46b',
  chart5: '#4ed6a8',
};

export interface ThemeDefinition {
  id: ThemeId;
  label: string;
  description: string;
  colorScheme: 'light' | 'dark';
  tokens: ThemeTokens;
}

export const THEMES: Record<ThemeId, ThemeDefinition> = {
  light: {
    id: 'light',
    label: '浅色主题',
    description: '冷瓷银蓝 · 白色磨砂玻璃',
    colorScheme: 'light',
    tokens: LIGHT_TOKENS,
  },
  dark: {
    id: 'dark',
    label: '深色主题',
    description: '深墨海军蓝 · 暗色磨砂玻璃',
    colorScheme: 'dark',
    tokens: DARK_TOKENS,
  },
};

// --- Accent presets -----------------------------------------------------------

export type AccentId = 'steel' | 'ice' | 'violet' | 'amber';

export const ACCENT_IDS: readonly AccentId[] = ['steel', 'ice', 'violet', 'amber'];

export function isAccentId(value: unknown): value is AccentId {
  return typeof value === 'string' && (ACCENT_IDS as readonly string[]).includes(value);
}

/** Accent CSS variables (set on <html> by applyThemeToDocument). */
export interface AccentPalette {
  /** Primary accent (text / icons / borders / charts). */
  base: string;
  /** Slightly lighter companion for gradients and hover. */
  strong: string;
  /** Readable accent text colour on panels. */
  ink: string;
  /** Translucent tinted background. */
  soft: string;
  /** Translucent tinted border. */
  line: string;
  /** Focus ring colour (translucent). */
  focus: string;
  /** Primary button / active pill gradient. */
  grad: string;
  gradHover: string;
  gradPress: string;
  /** Accent gradient for the one-click demo button. */
  demoGrad: string;
}

export interface AccentDefinition {
  id: AccentId;
  label: string;
  description: string;
  /** Representative swatch for the settings preview cards. */
  swatch: string;
  light: AccentPalette;
  dark: AccentPalette;
}

export const ACCENTS: Record<AccentId, AccentDefinition> = {
  steel: {
    id: 'steel',
    label: '钢蓝',
    description: '默认 · 律所品牌 Path Blue / Steel',
    swatch: '#2F86C4',
    light: {
      base: '#1F6FB2',
      strong: '#2F86C4',
      ink: '#17478E',
      soft: 'rgba(47, 134, 196, 0.1)',
      line: 'rgba(31, 111, 178, 0.24)',
      focus: 'rgba(47, 134, 196, 0.28)',
      grad: 'linear-gradient(135deg, #0B2843 0%, #06131F 100%)',
      gradHover: 'linear-gradient(135deg, #123B5C 0%, #0B2843 100%)',
      gradPress: 'linear-gradient(135deg, #071A2F 0%, #06131F 100%)',
      demoGrad: 'linear-gradient(135deg, #0B2843 0%, #1F6FB2 100%)',
    },
    dark: {
      base: '#6FBBE9',
      strong: '#54A9DC',
      ink: '#9BD5F8',
      soft: 'rgba(84, 169, 220, 0.16)',
      line: 'rgba(103, 187, 233, 0.34)',
      focus: 'rgba(103, 187, 233, 0.32)',
      grad: 'linear-gradient(135deg, #1F6FB2 0%, #2F86C4 100%)',
      gradHover: 'linear-gradient(135deg, #2A80C8 0%, #45A0DC 100%)',
      gradPress: 'linear-gradient(135deg, #175A95 0%, #246FA8 100%)',
      demoGrad: 'linear-gradient(135deg, #1F6FB2 0%, #2F86C4 55%, #54A9DC 100%)',
    },
  },
  ice: {
    id: 'ice',
    label: '冰青',
    description: '冷调青蓝 · 清爽工程感',
    swatch: '#12A8BE',
    light: {
      base: '#0E7C93',
      strong: '#12A0B8',
      ink: '#0B5F73',
      soft: 'rgba(18, 160, 184, 0.1)',
      line: 'rgba(14, 124, 147, 0.26)',
      focus: 'rgba(18, 160, 184, 0.3)',
      grad: 'linear-gradient(135deg, #0A3542 0%, #0E6F86 100%)',
      gradHover: 'linear-gradient(135deg, #10495A 0%, #1288A2 100%)',
      gradPress: 'linear-gradient(135deg, #082B36 0%, #0B5C70 100%)',
      demoGrad: 'linear-gradient(135deg, #0A3542 0%, #12A0B8 100%)',
    },
    dark: {
      base: '#4FD2E8',
      strong: '#2AB9D4',
      ink: '#93E4F2',
      soft: 'rgba(79, 210, 232, 0.14)',
      line: 'rgba(79, 210, 232, 0.34)',
      focus: 'rgba(79, 210, 232, 0.32)',
      grad: 'linear-gradient(135deg, #0F8CA6 0%, #1CAEC9 100%)',
      gradHover: 'linear-gradient(135deg, #179BB7 0%, #2BC2DB 100%)',
      gradPress: 'linear-gradient(135deg, #0C7690 0%, #1697B1 100%)',
      demoGrad: 'linear-gradient(135deg, #0F8CA6 0%, #2BC2DB 100%)',
    },
  },
  violet: {
    id: 'violet',
    label: '紫晶',
    description: '冷紫罗兰 · 设计工作室氛围',
    swatch: '#6D5BD0',
    light: {
      base: '#5B4BC4',
      strong: '#6D5BD0',
      ink: '#45379E',
      soft: 'rgba(109, 91, 208, 0.1)',
      line: 'rgba(91, 75, 196, 0.26)',
      focus: 'rgba(109, 91, 208, 0.3)',
      grad: 'linear-gradient(135deg, #28205E 0%, #4A3CB0 100%)',
      gradHover: 'linear-gradient(135deg, #362C7A 0%, #5B4BC4 100%)',
      gradPress: 'linear-gradient(135deg, #20194C 0%, #3D3194 100%)',
      demoGrad: 'linear-gradient(135deg, #28205E 0%, #6D5BD0 100%)',
    },
    dark: {
      base: '#A99BF5',
      strong: '#8E7EEA',
      ink: '#C9C0FF',
      soft: 'rgba(169, 155, 245, 0.16)',
      line: 'rgba(169, 155, 245, 0.36)',
      focus: 'rgba(169, 155, 245, 0.34)',
      grad: 'linear-gradient(135deg, #5B4BC4 0%, #7565DB 100%)',
      gradHover: 'linear-gradient(135deg, #6A5AD2 0%, #8779E6 100%)',
      gradPress: 'linear-gradient(135deg, #4B3DAA 0%, #6353C6 100%)',
      demoGrad: 'linear-gradient(135deg, #5B4BC4 0%, #8779E6 100%)',
    },
  },
  amber: {
    id: 'amber',
    label: '琥珀',
    description: '暖金橙 · 高对比强调色',
    swatch: '#C97A1A',
    light: {
      base: '#A85A0A',
      strong: '#C8741A',
      ink: '#84460B',
      soft: 'rgba(200, 116, 26, 0.12)',
      line: 'rgba(168, 90, 10, 0.28)',
      focus: 'rgba(200, 116, 26, 0.32)',
      grad: 'linear-gradient(135deg, #4A2606 0%, #9A530C 100%)',
      gradHover: 'linear-gradient(135deg, #63350D 0%, #B56512 100%)',
      gradPress: 'linear-gradient(135deg, #3B1E05 0%, #84470A 100%)',
      demoGrad: 'linear-gradient(135deg, #4A2606 0%, #C8741A 100%)',
    },
    dark: {
      base: '#F5B65C',
      strong: '#E89A3C',
      ink: '#FFD28C',
      soft: 'rgba(245, 182, 92, 0.14)',
      line: 'rgba(245, 182, 92, 0.34)',
      focus: 'rgba(245, 182, 92, 0.34)',
      grad: 'linear-gradient(135deg, #A85A0A 0%, #C8741A 100%)',
      gradHover: 'linear-gradient(135deg, #BC6A14 0%, #DC8A2C 100%)',
      gradPress: 'linear-gradient(135deg, #8E4B07 0%, #AE6314 100%)',
      demoGrad: 'linear-gradient(135deg, #A85A0A 0%, #DC8A2C 100%)',
    },
  },
};

/** Accent palette field → CSS custom property. */
export const ACCENT_CSS_VARS: Record<keyof AccentPalette, string> = {
  base: '--accent',
  strong: '--accent-2',
  ink: '--accent-ink',
  soft: '--accent-soft',
  line: '--accent-line',
  focus: '--focus-ring',
  grad: '--grad-primary',
  gradHover: '--grad-primary-hover',
  gradPress: '--grad-primary-press',
  demoGrad: '--grad-demo',
};

// Safe colour allow-list for custom token overrides (no url(), no expressions).
const SAFE_COLOR_RE =
  /^(#[0-9a-fA-F]{3,8}|rgba?\(\s*[\d.]+\s*,\s*[\d.]+\s*,\s*[\d.]+\s*(,\s*[\d.]+\s*)?\)|hsla?\(\s*[\d.]+\s*,\s*[\d.]+%\s*,\s*[\d.]+%\s*(,\s*[\d.]+\s*)?\))$/;

export function isSafeColorValue(value: unknown): value is string {
  return typeof value === 'string' && SAFE_COLOR_RE.test(value.trim());
}

/** Allow-listed per-token overrides (semantic key → colour). */
export type ThemeTokenOverrides = Partial<Record<keyof ThemeTokens, string>>;

export interface ThemeApplyOptions {
  accent?: AccentId;
  /** Optional semantic-token overrides for custom themes; invalid entries are ignored. */
  overrides?: ThemeTokenOverrides;
}

/** CSS variables applied for one (theme, accent, overrides) combination. */
export function themeCssVars(
  theme: ThemeId,
  accent: AccentId = 'steel',
  overrides?: ThemeTokenOverrides | null,
): Record<string, string> {
  const t = isThemeId(theme) ? theme : 'light';
  const a = isAccentId(accent) ? accent : 'steel';
  const palette = ACCENTS[a][t];
  const out: Record<string, string> = {};
  for (const key of Object.keys(ACCENT_CSS_VARS) as (keyof AccentPalette)[]) {
    out[ACCENT_CSS_VARS[key]] = palette[key];
  }
  if (overrides && typeof overrides === 'object') {
    for (const [key, value] of Object.entries(overrides)) {
      const cssVar = TOKEN_CSS_VARS[key as keyof ThemeTokens];
      if (cssVar && isSafeColorValue(value)) out[cssVar] = value.trim();
    }
  }
  return out;
}

let activeState: { theme: ThemeId; accent: AccentId; overrides: ThemeTokenOverrides } = {
  theme: 'light',
  accent: 'steel',
  overrides: {},
};
const appliedVars = new Set<string>();

/** Current document theme + accent + token overrides (last applied). */
export function getTheme(): { theme: ThemeId; accent: AccentId; overrides: ThemeTokenOverrides } {
  return { theme: activeState.theme, accent: activeState.accent, overrides: { ...activeState.overrides } };
}

/**
 * Apply a theme to <html>: sets `data-theme`, `color-scheme` and the accent /
 * custom-override CSS variables. Invalid theme ids fall back to `light`; invalid
 * accents fall back to `steel`; unsafe override values are ignored.
 */
export function applyThemeToDocument(theme: ThemeId, options: ThemeApplyOptions = {}): void {
  const t: ThemeId = isThemeId(theme) ? theme : 'light';
  const accent: AccentId = isAccentId(options.accent) ? options.accent : 'steel';
  const overrides: ThemeTokenOverrides = {};
  if (options.overrides && typeof options.overrides === 'object') {
    for (const [key, value] of Object.entries(options.overrides)) {
      if (key in TOKEN_CSS_VARS && isSafeColorValue(value)) {
        (overrides as Record<string, string>)[key] = value.trim();
      }
    }
  }
  activeState = { theme: t, accent, overrides };
  if (typeof document === 'undefined') return;
  const root = document.documentElement;
  if (root.dataset.theme !== t) root.dataset.theme = t;
  root.style.colorScheme = t === 'dark' ? 'dark' : 'light';
  for (const name of appliedVars) root.style.removeProperty(name);
  appliedVars.clear();
  const vars = themeCssVars(t, accent, overrides);
  for (const [name, value] of Object.entries(vars)) {
    root.style.setProperty(name, value);
    appliedVars.add(name);
  }
}
