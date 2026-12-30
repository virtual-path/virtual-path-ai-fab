// Theme palettes, render-quality presets and the part-preview studio stage.
//
// Palette source: "Law Firm" brand book — Deep Ink #06131F, Ink #071A2F,
// Navy #0B2843, NavyLight #123B5C, Path Blue #1F6FB2, Steel #2F86C4,
// Sky #54A9DC, Ice #67BBE9, Silver #DCE6EF, Mist #EDF3F8, Porcelain #F4F7FA.
//
// Everything here is pure Three.js (no React). The FabScene controller owns
// the objects created by `createPartStudio` and disposes them on teardown.
import * as THREE from 'three';
import { LAW_FIRM, hexToInt } from '../theme';

export type SceneTheme = 'light' | 'dark';
export type RenderQuality = 'low' | 'medium' | 'high' | 'ultra';

/** Law-Firm base colours shared with the CSS token registry (`src/theme.ts`). */
const PAL = {
  deepInk: hexToInt(LAW_FIRM.deepInk),
  navy: hexToInt(LAW_FIRM.navy),
  pathBlue: hexToInt(LAW_FIRM.pathBlue),
  steel: hexToInt(LAW_FIRM.steel),
  sky: hexToInt(LAW_FIRM.sky),
  ice: hexToInt(LAW_FIRM.ice),
  white: hexToInt(LAW_FIRM.white),
} as const;

export const SCENE_THEMES: readonly SceneTheme[] = ['light', 'dark'];
export const RENDER_QUALITIES: readonly RenderQuality[] = ['low', 'medium', 'high', 'ultra'];

// ---------------------------------------------------------------------------
// Render quality presets
// ---------------------------------------------------------------------------

export interface QualityPreset {
  /** Part preview shadow-map size (0 disables shadow casting). */
  partShadowSize: number;
  /** Line playback shadow-map size (0 disables shadow casting). */
  lineShadowSize: number;
  /** Whether the part preview samples the PMREM studio environment map. */
  partEnv: boolean;
  partMetalness: number;
  partRoughness: number;
  partClearcoat: number;
  /** Multiplier on the part-preview environment intensity. */
  partEnvIntensity: number;
  /** Extra machine accent-glow sprites in line playback. */
  lineAccents: boolean;
  /** Multiplier on the line-playback environment intensity. */
  lineEnvScale: number;
}

export const QUALITY_PRESETS: Record<RenderQuality, QualityPreset> = {
  low: {
    partShadowSize: 0,
    lineShadowSize: 0,
    partEnv: false,
    partMetalness: 0.16,
    partRoughness: 0.4,
    partClearcoat: 0,
    partEnvIntensity: 0,
    lineAccents: false,
    lineEnvScale: 0.72,
  },
  medium: {
    partShadowSize: 512,
    lineShadowSize: 1024,
    partEnv: true,
    partMetalness: 0.36,
    partRoughness: 0.31,
    partClearcoat: 0.2,
    partEnvIntensity: 0.9,
    lineAccents: true,
    lineEnvScale: 0.9,
  },
  high: {
    partShadowSize: 1024,
    lineShadowSize: 2048,
    partEnv: true,
    partMetalness: 0.38,
    partRoughness: 0.3,
    partClearcoat: 0.26,
    partEnvIntensity: 1,
    lineAccents: true,
    lineEnvScale: 1,
  },
  ultra: {
    partShadowSize: 2048,
    lineShadowSize: 2048,
    partEnv: true,
    partMetalness: 0.4,
    partRoughness: 0.28,
    partClearcoat: 0.3,
    partEnvIntensity: 1,
    lineAccents: true,
    lineEnvScale: 1,
  },
};

/**
 * Pixel ratio for a quality level given the display's devicePixelRatio.
 * high caps at 2×; ultra supersamples (dpr × 1.5) up to 2.5× so 1×/1.25×
 * displays get extra crispness while 2× displays gain a modest bump.
 */
export function pixelRatioForQuality(quality: RenderQuality, devicePixelRatio: number): number {
  const dpr = Number.isFinite(devicePixelRatio) && devicePixelRatio > 0 ? devicePixelRatio : 1;
  switch (quality) {
    case 'low':
      return Math.min(dpr, 1);
    case 'medium':
      return Math.min(dpr, 1.25);
    case 'ultra':
      return Math.min(2.5, Math.max(1, dpr * 1.5));
    case 'high':
    default:
      return Math.min(dpr, 2);
  }
}

// ---------------------------------------------------------------------------
// Theme palettes
// ---------------------------------------------------------------------------

export interface PartTheme {
  floorColor: number;
  floorRoughness: number;
  floorMetalness: number;
  floorEnvIntensity: number;
  shadowCatcherOpacity: number;
  glowColor: number;
  glowOpacity: number;
  gridOpacity: number;
  ringOpacity: number;
  blobOpacity: number;
  edgeColor: number;
  edgeOpacity: number;
  bodyColor: number;
  /** X (red), CAD-Y (green), Z (blue) dimension-axis colours. */
  axisColors: [number, number, number];
  hemiSky: number;
  hemiGround: number;
  hemiIntensity: number;
  keyColor: number;
  keyIntensity: number;
  fillColor: number;
  fillIntensity: number;
  rimColor: number;
  rimIntensity: number;
  exposure: number;
  envIntensity: number;
  fogColor: number;
  shadowRadius: number;
}

export const PART_THEME: Record<SceneTheme, PartTheme> = {
  dark: {
    floorColor: 0x081a2c,
    floorRoughness: 0.6,
    floorMetalness: 0.2,
    floorEnvIntensity: 0.3,
    shadowCatcherOpacity: 0.55,
    glowColor: PAL.steel,
    glowOpacity: 0.16,
    gridOpacity: 0.55,
    ringOpacity: 0.58,
    blobOpacity: 0.72,
    edgeColor: 0xbfe2ff,
    edgeOpacity: 0.5,
    bodyColor: 0x8ca5c3,
    axisColors: [0xf87171, 0x4ade80, 0x60a5fa],
    hemiSky: 0x8fc2ff,
    hemiGround: PAL.deepInk,
    hemiIntensity: 0.28,
    keyColor: 0xd9ecff,
    keyIntensity: 1.85,
    fillColor: PAL.sky,
    fillIntensity: 0.3,
    rimColor: PAL.ice,
    rimIntensity: 1.15,
    exposure: 1.02,
    envIntensity: 0.55,
    fogColor: 0x081a2d,
    shadowRadius: 4,
  },
  light: {
    floorColor: 0xdbe7f1,
    floorRoughness: 0.85,
    floorMetalness: 0,
    floorEnvIntensity: 0.2,
    shadowCatcherOpacity: 0.3,
    glowColor: PAL.white,
    glowOpacity: 0.38,
    gridOpacity: 0.5,
    ringOpacity: 0.52,
    blobOpacity: 0.38,
    edgeColor: PAL.navy,
    edgeOpacity: 0.55,
    bodyColor: 0x94abc6,
    axisColors: [0xe5484d, 0x16a34a, PAL.pathBlue],
    hemiSky: PAL.white,
    hemiGround: 0xcfdcea,
    hemiIntensity: 0.65,
    keyColor: PAL.white,
    keyIntensity: 1.85,
    fillColor: 0x9cc9ee,
    fillIntensity: 0.3,
    rimColor: PAL.steel,
    rimIntensity: 0.7,
    exposure: 0.95,
    envIntensity: 0.5,
    fogColor: 0xe6eff7,
    shadowRadius: 3.5,
  },
};

export interface LineTheme {
  floorColor: number;
  floorRoughness: number;
  floorMetalness: number;
  deckColor: number;
  deckRoughness: number;
  deckMetalness: number;
  padColor: number;
  padRoughness: number;
  padMetalness: number;
  plinthColor: number;
  gridColor: number;
  gridOpacity: number;
  farGridColor: number;
  farGridOpacity: number;
  lightPoolColor: number;
  lightPoolOpacity: number;
  /** Multiplier on additive tower/accent glow sprites. */
  haloScale: number;
  fogColor: number;
  hemiSky: number;
  hemiGround: number;
  hemiIntensity: number;
  keyColor: number;
  keyIntensity: number;
  fillColor: number;
  fillIntensity: number;
  rimColor: number;
  rimIntensity: number;
  exposure: number;
  envIntensity: number;
  shadowRadius: number;
  floorMarkColor: number;
  floorMarkEmissive: number;
  floorMarkEmissiveIntensity: number;
}

export const LINE_THEME: Record<SceneTheme, LineTheme> = {
  dark: {
    floorColor: 0x071120,
    floorRoughness: 0.94,
    floorMetalness: 0.12,
    deckColor: 0x0d1a2d,
    deckRoughness: 0.6,
    deckMetalness: 0.34,
    padColor: 0x0a1423,
    padRoughness: 0.84,
    padMetalness: 0.3,
    plinthColor: 0x182538,
    gridColor: 0x3a6a9c,
    gridOpacity: 0.34,
    farGridColor: 0x24466f,
    farGridOpacity: 0.16,
    lightPoolColor: 0x2e67ad,
    lightPoolOpacity: 0.42,
    haloScale: 1,
    fogColor: 0x0a1f36,
    hemiSky: 0xbdd7ff,
    hemiGround: 0x0a1730,
    hemiIntensity: 0.58,
    keyColor: 0xe6f2ff,
    keyIntensity: 2.35,
    fillColor: 0x6fb4ff,
    fillIntensity: 0.42,
    rimColor: PAL.sky,
    rimIntensity: 1,
    exposure: 1.06,
    envIntensity: 0.62,
    shadowRadius: 3,
    floorMarkColor: 0xe8b520,
    floorMarkEmissive: 0x3a2a05,
    floorMarkEmissiveIntensity: 0.25,
  },
  light: {
    floorColor: 0xe6eef6,
    floorRoughness: 0.88,
    floorMetalness: 0.02,
    deckColor: 0xc3d4e3,
    deckRoughness: 0.74,
    deckMetalness: 0.1,
    padColor: 0xa9bdd2,
    padRoughness: 0.82,
    padMetalness: 0.12,
    plinthColor: 0x566b84,
    gridColor: 0x4f7aa5,
    gridOpacity: 0.44,
    farGridColor: 0x7b9cbc,
    farGridOpacity: 0.28,
    lightPoolColor: PAL.white,
    lightPoolOpacity: 0.24,
    haloScale: 0.6,
    fogColor: 0xdce8f3,
    hemiSky: PAL.white,
    hemiGround: 0xbfd2e2,
    hemiIntensity: 0.95,
    keyColor: 0xf6faff,
    keyIntensity: 2.6,
    fillColor: 0x8fc0ea,
    fillIntensity: 0.5,
    rimColor: PAL.steel,
    rimIntensity: 0.55,
    exposure: 0.97,
    envIntensity: 0.6,
    shadowRadius: 3.5,
    floorMarkColor: 0xcf9410,
    floorMarkEmissive: 0x000000,
    floorMarkEmissiveIntensity: 0,
  },
};

// ---------------------------------------------------------------------------
// Studio backdrop gradients (screen-space scene.background textures)
// ---------------------------------------------------------------------------

export type BackdropMode = 'part' | 'line';

export function makeBackdropTexture(mode: BackdropMode, theme: SceneTheme): THREE.CanvasTexture {
  const S = 512;
  const canvas = document.createElement('canvas');
  canvas.width = S;
  canvas.height = S;
  const ctx = canvas.getContext('2d');
  if (ctx) {
    const base = ctx.createLinearGradient(0, 0, 0, S);
    if (theme === 'dark') {
      if (mode === 'part') {
        // Deep Ink -> Ink -> Navy with the glow centred behind the part.
        base.addColorStop(0, '#0d2c49');
        base.addColorStop(0.44, '#071a2f');
        base.addColorStop(1, '#06131f');
      } else {
        base.addColorStop(0, '#06131f');
        base.addColorStop(0.5, '#0a2138');
        base.addColorStop(0.8, '#0f3252');
        base.addColorStop(1, '#071627');
      }
      ctx.fillStyle = base;
      ctx.fillRect(0, 0, S, S);

      const gy = S * (mode === 'part' ? 0.44 : 0.36);
      const glow = ctx.createRadialGradient(S * 0.5, gy, 0, S * 0.5, gy, S * 0.64);
      glow.addColorStop(0, mode === 'part' ? 'rgba(47, 134, 196, 0.46)' : 'rgba(47, 134, 196, 0.3)');
      glow.addColorStop(0.45, 'rgba(18, 59, 92, 0.22)');
      glow.addColorStop(1, 'rgba(6, 19, 31, 0)');
      ctx.fillStyle = glow;
      ctx.fillRect(0, 0, S, S);

      if (mode === 'part') {
        // Subtle ice bounce from the lower right + vignette.
        const ice = ctx.createRadialGradient(S * 0.72, S * 0.82, 0, S * 0.72, S * 0.82, S * 0.5);
        ice.addColorStop(0, 'rgba(103, 187, 233, 0.14)');
        ice.addColorStop(1, 'rgba(103, 187, 233, 0)');
        ctx.fillStyle = ice;
        ctx.fillRect(0, 0, S, S);
      }
      const vig = ctx.createRadialGradient(S * 0.5, S * 0.5, S * 0.34, S * 0.5, S * 0.5, S * 0.8);
      vig.addColorStop(0, 'rgba(3, 10, 18, 0)');
      vig.addColorStop(1, 'rgba(3, 10, 18, 0.56)');
      ctx.fillStyle = vig;
      ctx.fillRect(0, 0, S, S);
    } else {
      if (mode === 'part') {
        // Porcelain -> Mist -> cool silver-blue.
        base.addColorStop(0, '#f8fbfd');
        base.addColorStop(0.42, '#edf3f8');
        base.addColorStop(1, '#d4e4f0');
      } else {
        base.addColorStop(0, '#f4f7fa');
        base.addColorStop(0.48, '#e6eff7');
        base.addColorStop(0.8, '#d6e6f3');
        base.addColorStop(1, '#e9f1f7');
      }
      ctx.fillStyle = base;
      ctx.fillRect(0, 0, S, S);

      const gy = S * (mode === 'part' ? 0.44 : 0.36);
      const glow = ctx.createRadialGradient(S * 0.5, gy, 0, S * 0.5, gy, S * 0.62);
      glow.addColorStop(0, 'rgba(255, 255, 255, 0.96)');
      glow.addColorStop(0.5, 'rgba(255, 255, 255, 0.36)');
      glow.addColorStop(1, 'rgba(255, 255, 255, 0)');
      ctx.fillStyle = glow;
      ctx.fillRect(0, 0, S, S);

      // Cool navy/steel tint pooling toward the lower edge.
      const cool = ctx.createLinearGradient(0, S * 0.5, 0, S);
      cool.addColorStop(0, 'rgba(47, 134, 196, 0)');
      cool.addColorStop(1, mode === 'part' ? 'rgba(47, 134, 196, 0.18)' : 'rgba(47, 134, 196, 0.14)');
      ctx.fillStyle = cool;
      ctx.fillRect(0, 0, S, S);
    }
  }
  const tex = new THREE.CanvasTexture(canvas);
  tex.colorSpace = THREE.SRGBColorSpace;
  tex.generateMipmaps = false;
  tex.minFilter = THREE.LinearFilter;
  tex.magFilter = THREE.LinearFilter;
  tex.wrapS = THREE.ClampToEdgeWrapping;
  tex.wrapT = THREE.ClampToEdgeWrapping;
  return tex;
}

// ---------------------------------------------------------------------------
// Part-preview studio stage
// ---------------------------------------------------------------------------

export interface PartStudio {
  group: THREE.Group;
  floor: THREE.Mesh;
  shadowCatcher: THREE.Mesh;
  glow: THREE.Mesh;
  grid: THREE.Mesh;
  ring: THREE.Mesh;
  blob: THREE.Mesh;
  gridCanvas: HTMLCanvasElement;
  gridTex: THREE.CanvasTexture;
  ringCanvas: HTMLCanvasElement;
  ringTex: THREE.CanvasTexture;
}

function makeCanvas(size: number): { canvas: HTMLCanvasElement; ctx: CanvasRenderingContext2D | null } {
  const canvas = document.createElement('canvas');
  canvas.width = size;
  canvas.height = size;
  return { canvas, ctx: canvas.getContext('2d') };
}

/** Radial alpha mask used as the floor material's alphaMap (grayscale). */
function makeFloorAlphaTexture(): THREE.CanvasTexture {
  const S = 256;
  const { canvas, ctx } = makeCanvas(S);
  if (ctx) {
    // Floor quad is 19×19 world units (half = 9.5): opaque out to ~5.9 (under
    // the part + turntable ring), then eases to fully transparent at the edge.
    const g = ctx.createRadialGradient(S / 2, S / 2, 0, S / 2, S / 2, S / 2);
    g.addColorStop(0, '#ffffff');
    g.addColorStop(0.62, '#ffffff');
    g.addColorStop(0.72, '#cfcfcf');
    g.addColorStop(0.84, '#707070');
    g.addColorStop(0.94, '#1c1c1c');
    g.addColorStop(1, '#000000');
    ctx.fillStyle = g;
    ctx.fillRect(0, 0, S, S);
  }
  const tex = new THREE.CanvasTexture(canvas);
  tex.wrapS = THREE.ClampToEdgeWrapping;
  tex.wrapT = THREE.ClampToEdgeWrapping;
  return tex;
}

/** Soft white radial glow (tinted per theme by the material colour). */
function makeSoftGlowTexture(): THREE.CanvasTexture {
  const S = 256;
  const { canvas, ctx } = makeCanvas(S);
  if (ctx) {
    const g = ctx.createRadialGradient(S / 2, S / 2, 0, S / 2, S / 2, S / 2);
    g.addColorStop(0, 'rgba(255, 255, 255, 0.85)');
    g.addColorStop(0.28, 'rgba(255, 255, 255, 0.5)');
    g.addColorStop(0.58, 'rgba(255, 255, 255, 0.16)');
    g.addColorStop(1, 'rgba(255, 255, 255, 0)');
    ctx.fillStyle = g;
    ctx.fillRect(0, 0, S, S);
  }
  const tex = new THREE.CanvasTexture(canvas);
  tex.colorSpace = THREE.SRGBColorSpace;
  return tex;
}

/** Soft contact-shadow blob mapped onto a quad under the part. */
function makeBlobTexture(): THREE.CanvasTexture {
  const S = 256;
  const { canvas, ctx } = makeCanvas(S);
  if (ctx) {
    ctx.clearRect(0, 0, S, S);
    const g = ctx.createRadialGradient(S / 2, S / 2, 0, S / 2, S / 2, S / 2);
    g.addColorStop(0, 'rgba(0, 0, 0, 0.92)');
    g.addColorStop(0.3, 'rgba(0, 0, 0, 0.6)');
    g.addColorStop(0.58, 'rgba(0, 0, 0, 0.24)');
    g.addColorStop(0.82, 'rgba(0, 0, 0, 0.06)');
    g.addColorStop(1, 'rgba(0, 0, 0, 0)');
    ctx.fillStyle = g;
    ctx.fillRect(0, 0, S, S);
  }
  const tex = new THREE.CanvasTexture(canvas);
  tex.colorSpace = THREE.SRGBColorSpace;
  return tex;
}

/** Fading studio grid: 19×19 world units on a 1024² canvas (minor + major lines). */
function paintGridCanvas(canvas: HTMLCanvasElement, theme: SceneTheme): void {
  const S = canvas.width;
  const ctx = canvas.getContext('2d');
  if (!ctx) return;
  ctx.clearRect(0, 0, S, S);
  const cells = 20;
  const step = S / cells;
  ctx.lineCap = 'butt';
  for (let i = 0; i <= cells; i++) {
    const major = i % 5 === 0;
    const p = Math.round(i * step) + 0.5;
    ctx.strokeStyle =
      theme === 'dark'
        ? major
          ? 'rgba(156, 204, 244, 0.66)'
          : 'rgba(126, 178, 226, 0.3)'
        : major
          ? 'rgba(31, 95, 152, 0.44)'
          : 'rgba(47, 111, 178, 0.22)';
    ctx.lineWidth = major ? 3 : 2;
    ctx.beginPath();
    ctx.moveTo(p, 0);
    ctx.lineTo(p, S);
    ctx.moveTo(0, p);
    ctx.lineTo(S, p);
    ctx.stroke();
  }
  // Radial fade so the grid dissolves into the backdrop: opaque to ~5.9 world
  // (same plateau as the floor disc), fully transparent at the 9.5 edge.
  ctx.globalCompositeOperation = 'destination-in';
  const mask = ctx.createRadialGradient(S / 2, S / 2, S * 0.16, S / 2, S / 2, S * 0.5);
  mask.addColorStop(0, 'rgba(0, 0, 0, 1)');
  mask.addColorStop(0.44, 'rgba(0, 0, 0, 1)');
  mask.addColorStop(1, 'rgba(0, 0, 0, 0)');
  ctx.fillStyle = mask;
  ctx.fillRect(0, 0, S, S);
  ctx.globalCompositeOperation = 'source-over';
}

/** CAD turntable ring with 72 ticks (major every 30°) on a 9.4-unit quad. */
function paintRingCanvas(canvas: HTMLCanvasElement, theme: SceneTheme): void {
  const S = canvas.width;
  const ctx = canvas.getContext('2d');
  if (!ctx) return;
  ctx.clearRect(0, 0, S, S);
  const cx = S / 2;
  const cy = S / 2;
  const pxPerUnit = S / 9.4;
  const outerR = 3.9 * pxPerUnit;
  const innerR = 3.58 * pxPerUnit;
  const ink = theme === 'dark' ? '156, 204, 244' : '31, 95, 152';

  // Outer ring + inner hairline.
  ctx.strokeStyle = `rgba(${ink}, 0.9)`;
  ctx.lineWidth = 2.6;
  ctx.beginPath();
  ctx.arc(cx, cy, outerR, 0, Math.PI * 2);
  ctx.stroke();
  ctx.strokeStyle = `rgba(${ink}, 0.36)`;
  ctx.lineWidth = 1.6;
  ctx.beginPath();
  ctx.arc(cx, cy, innerR, 0, Math.PI * 2);
  ctx.stroke();

  // Ticks radiating inward from the outer ring.
  const ticks = 72;
  for (let i = 0; i < ticks; i++) {
    const a = (i / ticks) * Math.PI * 2;
    const major = i % 6 === 0;
    const len = (major ? 0.24 : 0.1) * pxPerUnit;
    ctx.strokeStyle = `rgba(${ink}, ${major ? 0.92 : 0.5})`;
    ctx.lineWidth = major ? 3.4 : 1.8;
    ctx.beginPath();
    ctx.moveTo(cx + Math.cos(a) * (outerR - 1), cy + Math.sin(a) * (outerR - 1));
    ctx.lineTo(cx + Math.cos(a) * (outerR - len), cy + Math.sin(a) * (outerR - len));
    ctx.stroke();
  }

  // Cardinal datum diamonds between the rings.
  const midR = (outerR + innerR) / 2;
  for (let i = 0; i < 4; i++) {
    const a = (i / 4) * Math.PI * 2;
    const px = cx + Math.cos(a) * midR;
    const py = cy + Math.sin(a) * midR;
    const d = 6;
    ctx.fillStyle = `rgba(${ink}, 0.95)`;
    ctx.beginPath();
    ctx.moveTo(px, py - d);
    ctx.lineTo(px + d, py);
    ctx.lineTo(px, py + d);
    ctx.lineTo(px - d, py);
    ctx.closePath();
    ctx.fill();
  }
}

export function createPartStudio(anisotropy = 8): PartStudio {
  const group = new THREE.Group();
  group.name = 'part-studio';

  // Floor: glossy studio disc fading into the backdrop, receives real shadows.
  const alphaTex = makeFloorAlphaTexture();
  const floorMat = new THREE.MeshStandardMaterial({
    color: PART_THEME.dark.floorColor,
    roughness: PART_THEME.dark.floorRoughness,
    metalness: PART_THEME.dark.floorMetalness,
    envMapIntensity: PART_THEME.dark.floorEnvIntensity,
    alphaMap: alphaTex,
    transparent: true,
    depthWrite: false,
  });
  const floor = new THREE.Mesh(new THREE.PlaneGeometry(19, 19), floorMat);
  floor.rotation.x = -Math.PI / 2;
  floor.position.y = 0;
  floor.renderOrder = 0;
  floor.receiveShadow = true;
  group.add(floor);

  // Additive light pool on the floor under the part.
  const glowTex = makeSoftGlowTexture();
  const glowMat = new THREE.MeshBasicMaterial({
    map: glowTex,
    color: PART_THEME.dark.glowColor,
    transparent: true,
    opacity: PART_THEME.dark.glowOpacity,
    blending: THREE.AdditiveBlending,
    depthWrite: false,
    toneMapped: false,
  });
  const glow = new THREE.Mesh(new THREE.PlaneGeometry(24, 24), glowMat);
  glow.rotation.x = -Math.PI / 2;
  glow.position.y = 0.004;
  glow.renderOrder = 1;
  group.add(glow);

  // Grid plane (painted canvas, fades radially).
  const gridCanvas = document.createElement('canvas');
  gridCanvas.width = 1024;
  gridCanvas.height = 1024;
  const gridTex = new THREE.CanvasTexture(gridCanvas);
  gridTex.colorSpace = THREE.SRGBColorSpace;
  gridTex.anisotropy = anisotropy;
  const grid = new THREE.Mesh(
    new THREE.PlaneGeometry(19, 19),
    new THREE.MeshBasicMaterial({
      map: gridTex,
      transparent: true,
      opacity: PART_THEME.dark.gridOpacity,
      depthWrite: false,
      toneMapped: false,
    }),
  );
  grid.rotation.x = -Math.PI / 2;
  grid.position.y = 0.008;
  grid.renderOrder = 2;
  group.add(grid);

  // Turntable ring / datum ticks.
  const ringCanvas = document.createElement('canvas');
  ringCanvas.width = 1024;
  ringCanvas.height = 1024;
  const ringTex = new THREE.CanvasTexture(ringCanvas);
  ringTex.colorSpace = THREE.SRGBColorSpace;
  ringTex.anisotropy = anisotropy;
  const ring = new THREE.Mesh(
    new THREE.PlaneGeometry(9.4, 9.4),
    new THREE.MeshBasicMaterial({
      map: ringTex,
      transparent: true,
      opacity: PART_THEME.dark.ringOpacity,
      depthWrite: false,
      toneMapped: false,
    }),
  );
  ring.rotation.x = -Math.PI / 2;
  ring.position.y = 0.012;
  ring.renderOrder = 3;
  group.add(ring);

  // Real-shadow catcher used when the decorative floor is hidden.
  const shadowCatcher = new THREE.Mesh(
    new THREE.PlaneGeometry(64, 64),
    new THREE.ShadowMaterial({
      color: 0x000000,
      opacity: PART_THEME.dark.shadowCatcherOpacity,
      transparent: true,
      depthWrite: false,
    }),
  );
  shadowCatcher.rotation.x = -Math.PI / 2;
  shadowCatcher.position.y = 0.002;
  shadowCatcher.renderOrder = 4;
  shadowCatcher.receiveShadow = true;
  shadowCatcher.visible = false;
  group.add(shadowCatcher);

  // Soft ambient-occlusion blob under the part (always visible with a part).
  const blobTex = makeBlobTexture();
  const blob = new THREE.Mesh(
    new THREE.PlaneGeometry(1, 1),
    new THREE.MeshBasicMaterial({
      map: blobTex,
      color: 0x000000,
      transparent: true,
      opacity: PART_THEME.dark.blobOpacity,
      depthWrite: false,
      toneMapped: false,
    }),
  );
  blob.rotation.x = -Math.PI / 2;
  blob.position.set(-0.12, 0.016, -0.16);
  blob.renderOrder = 5;
  blob.visible = false;
  group.add(blob);

  const studio: PartStudio = {
    group,
    floor,
    shadowCatcher,
    glow,
    grid,
    ring,
    blob,
    gridCanvas,
    gridTex,
    ringCanvas,
    ringTex,
  };
  applyPartStudioTheme(studio, 'dark');
  return studio;
}

/** Repaint theme-dependent studio colours, grid/ring canvases and opacities. */
export function applyPartStudioTheme(studio: PartStudio, theme: SceneTheme): void {
  const T = PART_THEME[theme];
  const floorMat = studio.floor.material as THREE.MeshStandardMaterial;
  floorMat.color.setHex(T.floorColor);
  floorMat.roughness = T.floorRoughness;
  floorMat.metalness = T.floorMetalness;
  floorMat.envMapIntensity = T.floorEnvIntensity;
  const glowMat = studio.glow.material as THREE.MeshBasicMaterial;
  glowMat.color.setHex(T.glowColor);
  glowMat.opacity = T.glowOpacity;
  (studio.grid.material as THREE.MeshBasicMaterial).opacity = T.gridOpacity;
  (studio.ring.material as THREE.MeshBasicMaterial).opacity = T.ringOpacity;
  (studio.shadowCatcher.material as THREE.ShadowMaterial).opacity = T.shadowCatcherOpacity;
  (studio.blob.material as THREE.MeshBasicMaterial).opacity = T.blobOpacity;

  paintGridCanvas(studio.gridCanvas, theme);
  studio.gridTex.needsUpdate = true;
  paintRingCanvas(studio.ringCanvas, theme);
  studio.ringTex.needsUpdate = true;
}

/**
 * showGrid=true: glossy floor disc + grid + turntable ring, real shadow lands
 * on the floor. showGrid=false: decorative floor/grid/ring are hidden and only
 * the soft light pool, transparent shadow catcher and contact blob keep the
 * part grounded against the studio backdrop.
 */
export function applyPartStudioVisibility(studio: PartStudio, showGrid: boolean, hasPart: boolean): void {
  studio.floor.visible = showGrid;
  studio.grid.visible = showGrid;
  studio.ring.visible = showGrid;
  studio.shadowCatcher.visible = !showGrid;
  studio.glow.visible = true;
  studio.blob.visible = hasPart;
}
