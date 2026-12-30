// Vanilla Three.js scene controller for the center viewport.
// Two modes share one renderer/camera/controls:
//   - 'part': STL part preview with OrbitControls, grid, dimension markers.
//   - 'line': industrial factory cell (conveyor, per-op machines, stack lights,
//             safety fence, pallets, workpieces) driven by the deterministic
//             playback sampler.
// All Three.js objects live on this controller, never in React state.

import * as THREE from 'three';
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js';
import { RoomEnvironment } from 'three/examples/jsm/environments/RoomEnvironment.js';
import { RoundedBoxGeometry } from 'three/examples/jsm/geometries/RoundedBoxGeometry.js';
import { mergeGeometries } from 'three/examples/jsm/utils/BufferGeometryUtils.js';
import { loadStlGeometry, type StlLoadResult } from './stlLoader';
import { smoothCreaseNormals } from './partGeometry';
import {
  applyPartStudioTheme,
  applyPartStudioVisibility,
  createPartStudio,
  LINE_THEME,
  makeBackdropTexture,
  PART_THEME,
  pixelRatioForQuality,
  QUALITY_PRESETS,
  type PartStudio,
  type RenderQuality,
  type SceneTheme,
} from './studio';
import {
  PLAYBACK_LAYOUT,
  samplePlayback,
  type PartStatus,
  type PlaybackPlan,
  type PlaybackSample,
} from './playback';
import type { MachineState } from '../types';

export type ViewMode = 'part' | 'line';
export type { RenderQuality, SceneTheme } from './studio';
export { pixelRatioForQuality, QUALITY_PRESETS } from './studio';

export interface PartInfo {
  triangles: number;
  bbox: [number, number, number];
}

export interface SceneCallbacks {
  onPartLoaded?: (info: PartInfo) => void;
  onPartError?: (message: string) => void;
}

export interface SceneOptions {
  callbacks?: SceneCallbacks;
  /** Returns the current playback time in simulation seconds. */
  getTime?: () => number;
  /** UI theme (default 'light'). */
  theme?: SceneTheme;
  /** Render quality preset (default 'high'). */
  renderQuality?: RenderQuality;
  /** Part preview edge outline (default true). */
  showEdges?: boolean;
  /** Gentle part auto-rotation in part mode (default false). */
  autoRotate?: boolean;
  /** Floor / grid visibility for the part studio and line cell (default true). */
  showGrid?: boolean;
  /** Reduce decorative motion (auto-rotate, pulses, chevrons, label bob). */
  reduceMotion?: boolean;
}

const PART_TARGET_SIZE = 4.2;
/** Gentle turntable speed for the part preview (rad/s, ~15 s per revolution). */
const AUTO_ROTATE_SPEED = 0.42;
/** Auto-rotation stays paused this long after the user stops dragging. */
const AUTO_ROTATE_RESUME_MS = 1600;
const FONT_STACK =
  '"Inter", "HarmonyOS Sans SC", "PingFang SC", "Microsoft YaHei", "Noto Sans SC", system-ui, sans-serif';
const MONO_STACK = '"JetBrains Mono", "Cascadia Mono", Consolas, "Courier New", monospace';

// Line-mode geometry anchors (keep in sync with PLAYBACK_LAYOUT).
const PAD_TOP = 0.04;
const LABEL_Y = 4.22;
/** Label sprites use up to this world width at overview, capped in screen pixels when zoomed. */
const LABEL_MAX_WORLD = 4.9;
const LABEL_MAX_PX = 152;
const LABEL_ASPECT = 152 / 520;
const JOB_BOTTOM_OFFSET = -PLAYBACK_LAYOUT.part.h / 2 + 0.008;

// ---------------------------------------------------------------------------
// Small helpers
// ---------------------------------------------------------------------------

function withAlpha(hex: string, alpha: number): string {
  const h = hex.replace('#', '');
  const r = parseInt(h.slice(0, 2), 16);
  const g = parseInt(h.slice(2, 4), 16);
  const b = parseInt(h.slice(4, 6), 16);
  return `rgba(${r}, ${g}, ${b}, ${alpha})`;
}

function roundRectPath(
  ctx: CanvasRenderingContext2D,
  x: number,
  y: number,
  w: number,
  h: number,
  r: number,
): void {
  const rr = Math.min(r, w / 2, h / 2);
  ctx.beginPath();
  ctx.moveTo(x + rr, y);
  ctx.arcTo(x + w, y, x + w, y + h, rr);
  ctx.arcTo(x + w, y + h, x, y + h, rr);
  ctx.arcTo(x, y + h, x, y, rr);
  ctx.arcTo(x, y, x + w, y, rr);
  ctx.closePath();
}

function disposeMaterial(mat: THREE.Material): void {
  const record = mat as unknown as Record<string, unknown>;
  for (const key of [
    'map',
    'emissiveMap',
    'alphaMap',
    'bumpMap',
    'normalMap',
    'roughnessMap',
    'metalnessMap',
    'aoMap',
    'specularMap',
  ]) {
    const tex = record[key];
    if (tex && (tex as THREE.Texture).isTexture) {
      (tex as THREE.Texture).dispose();
    }
  }
  mat.dispose();
}

function disposeObject(root: THREE.Object3D): void {
  root.traverse((obj) => {
    const mesh = obj as THREE.Mesh;
    if (mesh.geometry) mesh.geometry.dispose();
    const mat = (obj as THREE.Mesh).material;
    if (Array.isArray(mat)) mat.forEach(disposeMaterial);
    else if (mat) disposeMaterial(mat);
  });
}

/** Sprite/UI texture: mipmapped so downscaled labels stay smooth and legible. */
function canvasTexture(canvas: HTMLCanvasElement, anisotropy = 8): THREE.CanvasTexture {
  const tex = new THREE.CanvasTexture(canvas);
  tex.colorSpace = THREE.SRGBColorSpace;
  tex.anisotropy = anisotropy;
  tex.minFilter = THREE.LinearMipmapLinearFilter;
  tex.magFilter = THREE.LinearFilter;
  tex.generateMipmaps = true;
  return tex;
}

/** Tiling material texture (hazard stripes, wood, mesh, pegboard). */
function tiledTexture(canvas: HTMLCanvasElement, anisotropy = 8): THREE.CanvasTexture {
  const tex = canvasTexture(canvas, anisotropy);
  tex.wrapS = THREE.RepeatWrapping;
  tex.wrapT = THREE.RepeatWrapping;
  return tex;
}

function makeLabelMaterial(texture: THREE.CanvasTexture): THREE.SpriteMaterial {
  return new THREE.SpriteMaterial({
    map: texture,
    transparent: true,
    depthWrite: false,
    toneMapped: false,
  });
}

function opBadge(op: string): string {
  const k = opKindOf(op);
  switch (k) {
    case 'mill':
      return 'MILL';
    case 'turn':
      return 'TURN';
    case 'drill':
      return 'DRILL';
    case 'deburr':
      return 'DEBURR';
    case 'inspect':
      return 'VISION';
    case 'bore':
      return 'BORE';
    case 'saw':
      return 'SAW';
    default:
      return (op || 'MACH').replace(/[^a-zA-Z0-9]/g, '').slice(0, 6).toUpperCase() || 'MACH';
  }
}

/** Refined station label sprite: station chip (id + op code) + wrapped name. */
function makeStationLabel(stationId: string, rawName: string, op: string): THREE.Sprite {
  const W = 520;
  const H = 152;
  const canvas = document.createElement('canvas');
  canvas.width = W;
  canvas.height = H;
  const ctx = canvas.getContext('2d');
  if (ctx) {
    // Glassy dark pill.
    roundRectPath(ctx, 5, 6, W - 10, H - 12, 32);
    const bg = ctx.createLinearGradient(0, 6, 0, H - 6);
    bg.addColorStop(0, 'rgba(17, 32, 54, 0.94)');
    bg.addColorStop(1, 'rgba(6, 13, 25, 0.94)');
    ctx.fillStyle = bg;
    ctx.shadowColor = 'rgba(0, 0, 0, 0.45)';
    ctx.shadowBlur = 14;
    ctx.shadowOffsetY = 4;
    ctx.fill();
    ctx.shadowColor = 'transparent';
    ctx.shadowBlur = 0;
    ctx.shadowOffsetY = 0;
    ctx.lineWidth = 2.5;
    ctx.strokeStyle = 'rgba(103, 196, 255, 0.58)';
    ctx.stroke();
    // Inner top highlight.
    ctx.beginPath();
    ctx.moveTo(26, 14);
    ctx.lineTo(W - 26, 14);
    ctx.lineWidth = 1.5;
    ctx.strokeStyle = 'rgba(255, 255, 255, 0.14)';
    ctx.stroke();

    // Left chip: station id + op badge.
    const chipX = 15;
    const chipY = 17;
    const chipW = 108;
    const chipH = H - 34;
    roundRectPath(ctx, chipX, chipY, chipW, chipH, 22);
    const chip = ctx.createLinearGradient(chipX, chipY, chipX + chipW, chipY + chipH);
    chip.addColorStop(0, '#7ee8fb');
    chip.addColorStop(0.55, '#38bdf8');
    chip.addColorStop(1, '#0d86d6');
    ctx.fillStyle = chip;
    ctx.fill();
    ctx.fillStyle = 'rgba(255,255,255,0.28)';
    roundRectPath(ctx, chipX + 5, chipY + 5, chipW - 10, 16, 8);
    ctx.fill();

    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillStyle = '#04121f';
    ctx.font = `800 ${stationId.length > 3 ? 38 : 46}px ${MONO_STACK}`;
    ctx.fillText(stationId, chipX + chipW / 2, chipY + 51, chipW - 12);
    ctx.fillStyle = 'rgba(4, 18, 31, 0.82)';
    ctx.font = `800 17px ${MONO_STACK}`;
    ctx.fillText(opBadge(op), chipX + chipW / 2, chipY + 91, chipW - 14);

    // Right: station name, single line if it fits comfortably else wrap on a space.
    const name = (rawName || stationId).trim();
    const x0 = 140;
    const maxW = W - x0 - 18;
    ctx.textAlign = 'left';
    ctx.fillStyle = '#f4f9ff';
    const setFont = (size: number) => {
      ctx.font = `700 ${size}px ${FONT_STACK}`;
    };
    const fit = (text: string, from: number, to: number): number => {
      let s = from;
      setFont(s);
      while (s > to && ctx.measureText(text).width > maxW) {
        s -= 2;
        setFont(s);
      }
      return s;
    };

    let twoLines: [string, string] | null = null;
    setFont(76);
    if (ctx.measureText(name).width > maxW) {
      let best: [string, string] | null = null;
      let bestScore = Infinity;
      for (let i = 0; i < name.length; i++) {
        if (name[i] !== ' ') continue;
        const a = name.slice(0, i).trim();
        const b = name.slice(i + 1).trim();
        if (!a || !b) continue;
        setFont(64);
        const wa = ctx.measureText(a).width;
        const wb = ctx.measureText(b).width;
        if (wa <= maxW && wb <= maxW) {
          const score = Math.abs(wa - wb);
          if (score < bestScore) {
            bestScore = score;
            best = [a, b];
          }
        }
      }
      if (best) twoLines = best;
    }

    if (twoLines) {
      const size = fit(twoLines[0], 64, 34);
      let s2 = fit(twoLines[1], 64, 34);
      const s = Math.min(size, s2);
      s2 = s;
      setFont(s2);
      ctx.fillText(twoLines[0], x0, H / 2 - 22);
      ctx.fillText(twoLines[1], x0, H / 2 + 24);
    } else {
      const size = fit(name, 76, 34);
      setFont(size);
      ctx.fillText(name, x0, H / 2 + 3);
    }
  }
  const tex = canvasTexture(canvas, 8);
  const sprite = new THREE.Sprite(makeLabelMaterial(tex));
  sprite.scale.set(LABEL_MAX_WORLD, LABEL_MAX_WORLD * LABEL_ASPECT, 1);
  sprite.renderOrder = 8;
  return sprite;
}

/** Zone label sprite ("成品区", "原料区"). Canvas 512x160. */
function makeZoneLabel(text: string, accent: string): THREE.Sprite {
  const W = 512;
  const H = 160;
  const canvas = document.createElement('canvas');
  canvas.width = W;
  canvas.height = H;
  const ctx = canvas.getContext('2d');
  if (ctx) {
    roundRectPath(ctx, 5, 6, W - 10, H - 12, 30);
    const bg = ctx.createLinearGradient(0, 6, 0, H - 6);
    bg.addColorStop(0, 'rgba(15, 30, 48, 0.94)');
    bg.addColorStop(1, 'rgba(6, 14, 25, 0.94)');
    ctx.fillStyle = bg;
    ctx.fill();
    ctx.lineWidth = 3;
    ctx.strokeStyle = withAlpha(accent, 0.62);
    ctx.stroke();
    ctx.fillStyle = accent;
    ctx.beginPath();
    ctx.arc(62, H / 2, 15, 0, Math.PI * 2);
    ctx.fill();
    ctx.fillStyle = '#eefbf7';
    ctx.font = `700 78px ${FONT_STACK}`;
    ctx.textAlign = 'left';
    ctx.textBaseline = 'middle';
    ctx.fillText(text, 96, H / 2 + 5, W - 122);
  }
  const tex = canvasTexture(canvas, 8);
  const sprite = new THREE.Sprite(makeLabelMaterial(tex));
  sprite.scale.set(2.75, (2.75 * H) / W, 1);
  sprite.renderOrder = 7;
  return sprite;
}

/** Dimension label sprite. Canvas 384x96. */
function makeDimLabel(text: string, color: string): THREE.Sprite {
  const W = 384;
  const H = 96;
  const canvas = document.createElement('canvas');
  canvas.width = W;
  canvas.height = H;
  const ctx = canvas.getContext('2d');
  if (ctx) {
    roundRectPath(ctx, 4, 8, W - 8, H - 16, 24);
    ctx.fillStyle = 'rgba(6, 12, 23, 0.86)';
    ctx.fill();
    ctx.lineWidth = 2.5;
    ctx.strokeStyle = withAlpha(color, 0.6);
    ctx.stroke();
    ctx.fillStyle = color;
    ctx.font = `600 40px ${MONO_STACK}`;
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillText(text, W / 2, H / 2 + 2, W - 36);
  }
  const tex = canvasTexture(canvas, 8);
  const sprite = new THREE.Sprite(makeLabelMaterial(tex));
  sprite.scale.set(1.5, (1.5 * H) / W, 1);
  sprite.renderOrder = 7;
  return sprite;
}

// ---------------------------------------------------------------------------
// Procedural textures
// ---------------------------------------------------------------------------

/** Seamless chevron belt texture (tiles along U = conveyor direction). */
function makeBeltTexture(): THREE.CanvasTexture {
  const W = 256;
  const H = 128;
  const canvas = document.createElement('canvas');
  canvas.width = W;
  canvas.height = H;
  const ctx = canvas.getContext('2d');
  if (ctx) {
    const base = ctx.createLinearGradient(0, 0, 0, H);
    base.addColorStop(0, '#0d141e');
    base.addColorStop(0.14, '#1a2433');
    base.addColorStop(0.5, '#1b2738');
    base.addColorStop(0.86, '#1a2433');
    base.addColorStop(1, '#0d141e');
    ctx.fillStyle = base;
    ctx.fillRect(0, 0, W, H);

    // Subtle rubber streaks (deterministic).
    let seed = 7;
    const rnd = () => {
      seed = (seed * 1664525 + 1013904223) >>> 0;
      return seed / 0xffffffff;
    };
    ctx.globalAlpha = 0.1;
    for (let i = 0; i < 42; i++) {
      const x = rnd() * W;
      const y = 16 + rnd() * (H - 32);
      ctx.fillStyle = rnd() > 0.5 ? '#7fa4cc' : '#05090f';
      ctx.fillRect(x, y, 8 + rnd() * 28, 1.4);
    }
    ctx.globalAlpha = 1;

    // Chevrons pointing +U. Period 64px = one chevron pair.
    for (const ox of [-32, 32, 96, 160, 224, 288]) {
      ctx.beginPath();
      ctx.moveTo(ox - 16, 28);
      ctx.lineTo(ox + 14, H / 2);
      ctx.lineTo(ox - 16, H - 28);
      ctx.lineWidth = 11;
      ctx.lineJoin = 'miter';
      ctx.lineCap = 'butt';
      ctx.strokeStyle = 'rgba(4, 9, 16, 0.55)';
      ctx.stroke();
      ctx.beginPath();
      ctx.moveTo(ox - 20, 24);
      ctx.lineTo(ox + 10, H / 2);
      ctx.lineTo(ox - 20, H - 24);
      ctx.lineWidth = 8;
      ctx.strokeStyle = '#41658f';
      ctx.stroke();
      ctx.beginPath();
      ctx.moveTo(ox - 22, 20);
      ctx.lineTo(ox + 7, H / 2);
      ctx.lineTo(ox - 22, H - 20);
      ctx.lineWidth = 2;
      ctx.strokeStyle = 'rgba(139, 190, 236, 0.7)';
      ctx.stroke();
    }

    // Raised edge highlights and rubber borders across V.
    const edge = ctx.createLinearGradient(0, 0, 0, H);
    edge.addColorStop(0, 'rgba(4, 8, 14, 0.9)');
    edge.addColorStop(0.075, 'rgba(0,0,0,0)');
    edge.addColorStop(0.925, 'rgba(0,0,0,0)');
    edge.addColorStop(1, 'rgba(4, 8, 14, 0.9)');
    ctx.fillStyle = edge;
    ctx.fillRect(0, 0, W, H);
    ctx.fillStyle = 'rgba(127, 180, 224, 0.7)';
    ctx.fillRect(0, 11, W, 2.5);
    ctx.fillRect(0, H - 14, W, 2.5);
  }
  const tex = canvasTexture(canvas, 8);
  tex.wrapS = THREE.RepeatWrapping;
  tex.wrapT = THREE.ClampToEdgeWrapping;
  return tex;
}

/** Soft radial glow sprite texture. */
function makeGlowTexture(): THREE.CanvasTexture {
  const S = 128;
  const canvas = document.createElement('canvas');
  canvas.width = S;
  canvas.height = S;
  const ctx = canvas.getContext('2d');
  if (ctx) {
    const grad = ctx.createRadialGradient(S / 2, S / 2, 0, S / 2, S / 2, S / 2);
    grad.addColorStop(0, 'rgba(255,255,255,1)');
    grad.addColorStop(0.22, 'rgba(255,255,255,0.7)');
    grad.addColorStop(0.5, 'rgba(255,255,255,0.22)');
    grad.addColorStop(1, 'rgba(255,255,255,0)');
    ctx.fillStyle = grad;
    ctx.fillRect(0, 0, S, S);
  }
  const tex = new THREE.CanvasTexture(canvas);
  tex.colorSpace = THREE.SRGBColorSpace;
  return tex;
}

/** Seamless yellow/black diagonal hazard texture. */
function makeHazardTexture(): THREE.CanvasTexture {
  const S = 64;
  const canvas = document.createElement('canvas');
  canvas.width = S;
  canvas.height = S;
  const ctx = canvas.getContext('2d');
  if (ctx) {
    ctx.fillStyle = '#f2c120';
    ctx.fillRect(0, 0, S, S);
    ctx.fillStyle = '#161a20';
    for (let i = -S; i < S * 2; i += 32) {
      ctx.beginPath();
      ctx.moveTo(i, 0);
      ctx.lineTo(i + 16, 0);
      ctx.lineTo(i + 16 - S, S);
      ctx.lineTo(i - S, S);
      ctx.closePath();
      ctx.fill();
    }
    ctx.fillStyle = 'rgba(255,255,255,0.10)';
    ctx.fillRect(0, 0, S, 2);
  }
  return tiledTexture(canvas, 8);
}

/** Diagonal soft sheen for machine windows. */
function makeSheenTexture(): THREE.CanvasTexture {
  const S = 128;
  const canvas = document.createElement('canvas');
  canvas.width = S;
  canvas.height = S;
  const ctx = canvas.getContext('2d');
  if (ctx) {
    ctx.clearRect(0, 0, S, S);
    const g = ctx.createLinearGradient(0, 0, S, S);
    g.addColorStop(0, 'rgba(210, 235, 255, 0.62)');
    g.addColorStop(0.3, 'rgba(190, 225, 255, 0.16)');
    g.addColorStop(0.55, 'rgba(190, 225, 255, 0.0)');
    g.addColorStop(1, 'rgba(190, 225, 255, 0)');
    ctx.fillStyle = g;
    ctx.fillRect(0, 0, S, S);
    ctx.save();
    ctx.translate(S * 0.56, 0);
    ctx.transform(1, 0, -0.55, 1, 0, 0);
    ctx.fillStyle = 'rgba(230, 244, 255, 0.2)';
    ctx.fillRect(0, 0, 16, S);
    ctx.fillStyle = 'rgba(230, 244, 255, 0.13)';
    ctx.fillRect(24, 0, 7, S);
    ctx.restore();
  }
  const tex = canvasTexture(canvas, 4);
  tex.wrapS = THREE.ClampToEdgeWrapping;
  tex.wrapT = THREE.ClampToEdgeWrapping;
  return tex;
}

/** Warm timber grain for pallets. */
function makeWoodTexture(): THREE.CanvasTexture {
  const W = 256;
  const H = 128;
  const canvas = document.createElement('canvas');
  canvas.width = W;
  canvas.height = H;
  const ctx = canvas.getContext('2d');
  if (ctx) {
    const base = ctx.createLinearGradient(0, 0, 0, H);
    base.addColorStop(0, '#a57849');
    base.addColorStop(0.5, '#8f6239');
    base.addColorStop(1, '#7a5230');
    ctx.fillStyle = base;
    ctx.fillRect(0, 0, W, H);
    let seed = 91;
    const rnd = () => {
      seed = (seed * 1664525 + 1013904223) >>> 0;
      return seed / 0xffffffff;
    };
    for (let i = 0; i < 46; i++) {
      const y = rnd() * H;
      ctx.strokeStyle = rnd() > 0.45 ? `rgba(55, 32, 14, ${0.08 + rnd() * 0.16})` : `rgba(214, 170, 112, ${0.06 + rnd() * 0.12})`;
      ctx.lineWidth = 0.8 + rnd() * 1.8;
      ctx.beginPath();
      ctx.moveTo(0, y);
      for (let x = 0; x <= W; x += 32) {
        ctx.lineTo(x, y + Math.sin((x + i * 17) * 0.045) * 2.2 + (rnd() - 0.5) * 1.5);
      }
      ctx.stroke();
    }
    // A couple of knots.
    for (const [kx, ky] of [
      [72, 40],
      [186, 88],
      [132, 98],
    ]) {
      ctx.strokeStyle = 'rgba(50, 28, 12, 0.35)';
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.ellipse(kx, ky, 9, 4.5, 0.15, 0, Math.PI * 2);
      ctx.stroke();
      ctx.beginPath();
      ctx.ellipse(kx, ky, 4, 2, 0.15, 0, Math.PI * 2);
      ctx.stroke();
    }
    // Edge darkening.
    const side = ctx.createLinearGradient(0, 0, W, 0);
    side.addColorStop(0, 'rgba(30, 18, 8, 0.28)');
    side.addColorStop(0.1, 'rgba(0,0,0,0)');
    side.addColorStop(0.9, 'rgba(0,0,0,0)');
    side.addColorStop(1, 'rgba(30, 18, 8, 0.28)');
    ctx.fillStyle = side;
    ctx.fillRect(0, 0, W, H);
  }
  const tex = tiledTexture(canvas, 4);
  tex.repeat.set(1, 1);
  return tex;
}

/** Safety-fence wire mesh (alpha cutout, tiled per panel via texture repeat). */
function makeWireTexture(theme: SceneTheme): THREE.CanvasTexture {
  const S = 64;
  const canvas = document.createElement('canvas');
  canvas.width = S;
  canvas.height = S;
  const ctx = canvas.getContext('2d');
  if (ctx) {
    ctx.clearRect(0, 0, S, S);
    // Dark theme: pale galvanised wire reads on navy. Light theme: steel blue
    // wire keeps the fence visible against the porcelain floor.
    ctx.strokeStyle = theme === 'dark' ? 'rgba(188, 208, 228, 0.92)' : 'rgba(70, 96, 126, 0.9)';
    ctx.lineWidth = 2.2;
    ctx.beginPath();
    for (const p of [0, 16, 32, 48, 64]) {
      ctx.moveTo(p, 0);
      ctx.lineTo(p, S);
      ctx.moveTo(0, p);
      ctx.lineTo(S, p);
    }
    ctx.stroke();
    ctx.strokeStyle = theme === 'dark' ? 'rgba(228, 240, 252, 0.95)' : 'rgba(40, 64, 94, 0.95)';
    ctx.lineWidth = 2.8;
    ctx.beginPath();
    ctx.moveTo(0, 0.5);
    ctx.lineTo(S, 0.5);
    ctx.moveTo(0.5, 0);
    ctx.lineTo(0.5, S);
    ctx.stroke();
  }
  const tex = tiledTexture(canvas, 8);
  tex.repeat.set(8, 6);
  return tex;
}

/** Perforated pegboard texture for the deburring backsplash. */
function makePegboardTexture(): THREE.CanvasTexture {
  const S = 128;
  const canvas = document.createElement('canvas');
  canvas.width = S;
  canvas.height = S;
  const ctx = canvas.getContext('2d');
  if (ctx) {
    const grad = ctx.createLinearGradient(0, 0, S, S);
    grad.addColorStop(0, '#3a4e68');
    grad.addColorStop(1, '#27384f');
    ctx.fillStyle = grad;
    ctx.fillRect(0, 0, S, S);
    ctx.fillStyle = '#0b1524';
    for (let y = 8; y < S; y += 16) {
      for (let x = 8 + ((y / 16) % 2) * 8; x < S; x += 16) {
        ctx.beginPath();
        ctx.arc(x, y, 2.2, 0, Math.PI * 2);
        ctx.fill();
        ctx.fillStyle = 'rgba(255,255,255,0.08)';
        ctx.beginPath();
        ctx.arc(x + 0.7, y + 0.8, 1.3, 0, Math.PI * 2);
        ctx.fill();
        ctx.fillStyle = '#0b1524';
      }
    }
  }
  const tex = tiledTexture(canvas, 4);
  tex.repeat.set(5, 2);
  return tex;
}

/** Control-panel screen: dark UI with readouts, graph and status bars. */
function makeCtrlScreenTexture(): THREE.CanvasTexture {
  const W = 384;
  const H = 224;
  const canvas = document.createElement('canvas');
  canvas.width = W;
  canvas.height = H;
  const ctx = canvas.getContext('2d');
  if (ctx) {
    const bg = ctx.createLinearGradient(0, 0, 0, H);
    bg.addColorStop(0, '#061a2b');
    bg.addColorStop(1, '#03101c');
    ctx.fillStyle = bg;
    ctx.fillRect(0, 0, W, H);
    ctx.strokeStyle = 'rgba(56,189,248,0.15)';
    ctx.lineWidth = 1;
    for (let x = 0; x <= W; x += 32) {
      ctx.beginPath();
      ctx.moveTo(x, 0);
      ctx.lineTo(x, H);
      ctx.stroke();
    }
    for (let y = 0; y <= H; y += 28) {
      ctx.beginPath();
      ctx.moveTo(0, y);
      ctx.lineTo(W, y);
      ctx.stroke();
    }
    // Header.
    ctx.fillStyle = 'rgba(56,189,248,0.2)';
    ctx.fillRect(0, 0, W, 28);
    ctx.fillStyle = '#8fe3ff';
    ctx.font = `700 14px ${MONO_STACK}`;
    ctx.textBaseline = 'middle';
    ctx.textAlign = 'left';
    ctx.fillText('AIFAB  CNC-OS  2.14', 10, 15);
    ctx.fillStyle = '#7ef0b4';
    ctx.textAlign = 'right';
    ctx.fillText('● AUTO', W - 10, 15);

    // Left diagnostics lines.
    const lines: [string, string][] = [
      ['X', '120.500'],
      ['Y', '-42.000'],
      ['Z', '8.250'],
      ['S', '8000 rpm'],
      ['F', '1200 mm/m'],
    ];
    ctx.textAlign = 'left';
    for (let i = 0; i < lines.length; i++) {
      const y = 50 + i * 24;
      ctx.fillStyle = '#38bdf8';
      ctx.font = `700 14px ${MONO_STACK}`;
      ctx.fillText(lines[i][0], 12, y);
      ctx.fillStyle = '#d7f3ff';
      ctx.font = `600 15px ${MONO_STACK}`;
      ctx.fillText(lines[i][1], 38, y);
    }
    // Tool path / graph on the right.
    ctx.strokeStyle = 'rgba(56,189,248,0.35)';
    ctx.strokeRect(196, 42, 172, 100);
    ctx.strokeStyle = '#5eead4';
    ctx.lineWidth = 2;
    ctx.beginPath();
    const pts = [0, 16, 10, 28, 46, 32, 54, 70, 44, 78, 58, 62, 40, 46, 22, 24];
    for (let i = 0; i < pts.length; i++) {
      const px = 202 + (i / (pts.length - 1)) * 160;
      const py = 130 - (pts[i] / 80) * 80;
      if (i === 0) ctx.moveTo(px, py);
      else ctx.lineTo(px, py);
    }
    ctx.stroke();
    // Bottom bars.
    const bars = [0.55, 0.8, 0.42, 0.9, 0.65, 0.3, 0.74, 0.5];
    for (let i = 0; i < bars.length; i++) {
      const bh = bars[i] * 36;
      ctx.fillStyle = i === 3 ? '#facc15' : '#2aa7e0';
      ctx.fillRect(16 + i * 20, 206 - bh, 12, bh);
      ctx.fillStyle = 'rgba(56,189,248,0.18)';
      ctx.fillRect(16 + i * 20, 170, 12, 36);
    }
    ctx.fillStyle = '#8fe3ff';
    ctx.font = `700 12px ${MONO_STACK}`;
    ctx.fillText('LOAD 62%', 196, 168);
    ctx.fillStyle = 'rgba(56,189,248,0.3)';
    ctx.fillRect(196, 180, 170, 8);
    ctx.fillStyle = '#38bdf8';
    ctx.fillRect(196, 180, 105, 8);
    ctx.fillStyle = '#fbbf24';
    ctx.fillRect(196, 196, 170, 8);
    ctx.fillStyle = '#fde68a';
    ctx.fillRect(196, 196, 34, 8);
    // Scanline overlay.
    ctx.fillStyle = 'rgba(0,0,0,0.12)';
    for (let y = 0; y < H; y += 4) ctx.fillRect(0, y, W, 1.4);
  }
  const tex = canvasTexture(canvas, 8);
  tex.wrapS = THREE.ClampToEdgeWrapping;
  tex.wrapT = THREE.ClampToEdgeWrapping;
  return tex;
}

/** Vision monitor canvas (PASS / NG). */
function drawInspectMonitor(ctx: CanvasRenderingContext2D, pass: boolean): void {
  const W = 384;
  const H = 224;
  const ok = '#2ee6a0';
  const bad = '#ff5a52';
  const accent = pass ? ok : bad;
  const bg = ctx.createLinearGradient(0, 0, 0, H);
  bg.addColorStop(0, pass ? '#041b18' : '#1c0809');
  bg.addColorStop(1, '#020a10');
  ctx.fillStyle = bg;
  ctx.fillRect(0, 0, W, H);
  // Header.
  ctx.fillStyle = 'rgba(255,255,255,0.06)';
  ctx.fillRect(0, 0, W, 30);
  ctx.fillStyle = '#9fd8ff';
  ctx.font = `700 15px ${MONO_STACK}`;
  ctx.textBaseline = 'middle';
  ctx.textAlign = 'left';
  ctx.fillText('VISION  CAM-01', 12, 16);
  ctx.fillStyle = accent;
  ctx.textAlign = 'right';
  ctx.fillText(pass ? '● ONLINE' : '● ALARM', W - 12, 16);
  // Reticle / part silhouette.
  ctx.save();
  ctx.translate(106, 118);
  ctx.strokeStyle = 'rgba(125, 211, 252, 0.38)';
  ctx.lineWidth = 1.5;
  ctx.beginPath();
  ctx.arc(0, 0, 62, 0, Math.PI * 2);
  ctx.stroke();
  ctx.beginPath();
  ctx.moveTo(-78, 0);
  ctx.lineTo(78, 0);
  ctx.moveTo(0, -72);
  ctx.lineTo(0, 72);
  ctx.stroke();
  ctx.strokeStyle = accent;
  ctx.lineWidth = 3;
  ctx.beginPath();
  ctx.arc(0, 0, 34, 0, Math.PI * 2);
  ctx.stroke();
  ctx.beginPath();
  for (let i = 0; i < 4; i++) {
    const a = Math.PI / 4 + (i * Math.PI) / 2;
    ctx.moveTo(Math.cos(a) * 30, Math.sin(a) * 30);
    ctx.lineTo(Math.cos(a) * 42, Math.sin(a) * 42);
  }
  ctx.stroke();
  ctx.fillStyle = pass ? 'rgba(46,230,160,0.28)' : 'rgba(255,90,82,0.32)';
  ctx.beginPath();
  ctx.arc(0, 0, 18, 0, Math.PI * 2);
  ctx.fill();
  ctx.restore();
  // Result word.
  ctx.textAlign = 'left';
  ctx.fillStyle = accent;
  ctx.font = `800 ${pass ? 78 : 92}px ${MONO_STACK}`;
  ctx.fillText(pass ? 'PASS' : 'NG', 196, 106);
  ctx.fillStyle = 'rgba(215, 243, 255, 0.85)';
  ctx.font = `600 15px ${MONO_STACK}`;
  ctx.fillText(pass ? 'DIA 30.002  OK' : 'DIA 30.184  OUT', 198, 156);
  ctx.fillText(pass ? 'BURR 0.012  OK' : 'SCRATCH  DETECT', 198, 178);
  ctx.fillStyle = 'rgba(56,189,248,0.28)';
  ctx.fillRect(198, 194, 156, 7);
  ctx.fillStyle = accent;
  ctx.fillRect(198, 194, pass ? 122 : 156, 7);
}

interface MonitorInfo {
  mat: THREE.MeshBasicMaterial;
  ctx: CanvasRenderingContext2D;
  tex: THREE.CanvasTexture;
  canvas: HTMLCanvasElement;
  pass: boolean | null;
}

function makeInspectMonitor(): MonitorInfo {
  const canvas = document.createElement('canvas');
  canvas.width = 384;
  canvas.height = 224;
  const ctx = canvas.getContext('2d');
  if (ctx) drawInspectMonitor(ctx, true);
  const tex = canvasTexture(canvas, 8);
  tex.wrapS = THREE.ClampToEdgeWrapping;
  tex.wrapT = THREE.ClampToEdgeWrapping;
  const mat = new THREE.MeshBasicMaterial({ map: tex, toneMapped: false });
  return { mat, ctx: ctx as CanvasRenderingContext2D, tex, canvas, pass: true };
}

/** Brushed-aluminium machine brand plate. */
function makeBrandPlateMaterial(title: string, model: string): THREE.MeshStandardMaterial {
  const W = 256;
  const H = 64;
  const canvas = document.createElement('canvas');
  canvas.width = W;
  canvas.height = H;
  const ctx = canvas.getContext('2d');
  if (ctx) {
    const g = ctx.createLinearGradient(0, 0, 0, H);
    g.addColorStop(0, '#e6ecf4');
    g.addColorStop(0.5, '#c8d2df');
    g.addColorStop(1, '#aebaca');
    ctx.fillStyle = g;
    ctx.fillRect(0, 0, W, H);
    ctx.fillStyle = '#1d5fa8';
    ctx.fillRect(0, 0, 9, H);
    ctx.strokeStyle = 'rgba(20, 35, 55, 0.55)';
    ctx.lineWidth = 2;
    ctx.strokeRect(4, 4, W - 8, H - 8);
    ctx.fillStyle = '#0f2138';
    ctx.textBaseline = 'middle';
    ctx.textAlign = 'left';
    ctx.font = `800 19px ${MONO_STACK}`;
    ctx.fillText(title, 20, 22);
    ctx.font = `700 22px ${MONO_STACK}`;
    ctx.fillText(model, 20, 45);
    ctx.textAlign = 'right';
    ctx.fillStyle = '#274b77';
    ctx.font = `700 11px ${MONO_STACK}`;
    ctx.fillText('CE', W - 16, 46);
  }
  const tex = canvasTexture(canvas, 8);
  return new THREE.MeshStandardMaterial({
    map: tex,
    roughness: 0.42,
    metalness: 0.42,
    color: 0xffffff,
  });
}

/** Red NG bin label. */
function makeBinLabelMaterial(): THREE.MeshBasicMaterial {
  const W = 256;
  const H = 128;
  const canvas = document.createElement('canvas');
  canvas.width = W;
  canvas.height = H;
  const ctx = canvas.getContext('2d');
  if (ctx) {
    ctx.fillStyle = '#f7efe6';
    ctx.fillRect(0, 0, W, H);
    ctx.strokeStyle = '#7f1d1d';
    ctx.lineWidth = 8;
    ctx.strokeRect(4, 4, W - 8, H - 8);
    ctx.fillStyle = '#b91c1c';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.font = `900 72px ${MONO_STACK}`;
    ctx.fillText('NG', W / 2, H / 2 - 8);
    ctx.font = `700 18px ${MONO_STACK}`;
    ctx.fillText('SCRAP / 不良品', W / 2, H - 22);
  }
  const tex = canvasTexture(canvas, 4);
  return new THREE.MeshBasicMaterial({ map: tex, toneMapped: false, side: THREE.DoubleSide });
}

// ---------------------------------------------------------------------------
// Static geometry batcher: merges many small parts into one mesh per material.
// ---------------------------------------------------------------------------

class Kit {
  private buckets = new Map<THREE.Material, THREE.BufferGeometry[]>();

  add(
    geo: THREE.BufferGeometry,
    mat: THREE.Material,
    x = 0,
    y = 0,
    z = 0,
    rx = 0,
    ry = 0,
    rz = 0,
    sx = 1,
    sy = 1,
    sz = 1,
  ): void {
    const g = geo.index ? geo.toNonIndexed() : geo.clone();
    geo.dispose();
    if (!g.getAttribute('normal')) g.computeVertexNormals();
    const q = new THREE.Quaternion().setFromEuler(new THREE.Euler(rx, ry, rz, 'XYZ'));
    const m = new THREE.Matrix4().compose(
      new THREE.Vector3(x, y, z),
      q,
      new THREE.Vector3(sx, sy, sz),
    );
    g.applyMatrix4(m);
    const bucket = this.buckets.get(mat);
    if (bucket) bucket.push(g);
    else this.buckets.set(mat, [g]);
  }

  box(
    w: number,
    h: number,
    d: number,
    mat: THREE.Material,
    x: number,
    y: number,
    z: number,
    rx = 0,
    ry = 0,
    rz = 0,
  ): void {
    this.add(new THREE.BoxGeometry(w, h, d), mat, x, y, z, rx, ry, rz);
  }

  rbox(
    w: number,
    h: number,
    d: number,
    rad: number,
    mat: THREE.Material,
    x: number,
    y: number,
    z: number,
    rx = 0,
    ry = 0,
    rz = 0,
    segments = 1,
  ): void {
    const r = Math.max(0.004, Math.min(rad, w / 2 - 0.002, h / 2 - 0.002, d / 2 - 0.002));
    this.add(new RoundedBoxGeometry(w, h, d, segments, r), mat, x, y, z, rx, ry, rz);
  }

  cyl(
    rTop: number,
    rBottom: number,
    h: number,
    seg: number,
    mat: THREE.Material,
    x: number,
    y: number,
    z: number,
    rx = 0,
    ry = 0,
    rz = 0,
    sx = 1,
    sy = 1,
    sz = 1,
  ): void {
    this.add(new THREE.CylinderGeometry(rTop, rBottom, h, seg), mat, x, y, z, rx, ry, rz, sx, sy, sz);
  }

  sphere(r: number, mat: THREE.Material, x: number, y: number, z: number, seg = 12): void {
    this.add(new THREE.SphereGeometry(r, seg, Math.max(6, Math.floor(seg * 0.7))), mat, x, y, z);
  }

  build(parent: THREE.Object3D, cast = true, receive = true): void {
    for (const [mat, parts] of this.buckets) {
      if (parts.length === 0) continue;
      const noShadow = mat.userData?.noShadow === true;
      const merged = parts.length === 1 ? parts[0] : mergeGeometries(parts, false);
      if (merged) {
        if (merged !== parts[0]) parts.forEach((p) => p.dispose());
        const mesh = new THREE.Mesh(merged, mat);
        mesh.castShadow = cast && !noShadow && !mat.transparent;
        mesh.receiveShadow = receive && !mat.transparent;
        parent.add(mesh);
      } else {
        // Fallback: keep individual parts (should not happen with Kit shapes).
        for (const p of parts) {
          const mesh = new THREE.Mesh(p, mat);
          mesh.castShadow = cast && !noShadow && !mat.transparent;
          mesh.receiveShadow = receive && !mat.transparent;
          parent.add(mesh);
        }
      }
    }
    this.buckets.clear();
  }
}

function hazardGeometry(w: number, h: number, tileFactor = 2.4): THREE.PlaneGeometry {
  const g = new THREE.PlaneGeometry(w, h);
  const uv = g.getAttribute('uv') as THREE.BufferAttribute;
  const rep = Math.max(1, Math.round(w / (h * tileFactor)));
  for (let i = 0; i < uv.count; i++) uv.setX(i, uv.getX(i) * rep);
  uv.needsUpdate = true;
  return g;
}

function addHazardPlane(
  K: Kit,
  mat: THREE.Material,
  w: number,
  h: number,
  x: number,
  y: number,
  z: number,
  rx = 0,
  ry = 0,
  rz = 0,
  tileFactor = 2.4,
): void {
  K.add(hazardGeometry(w, h, tileFactor), mat, x, y, z, rx, ry, rz);
}

// ---------------------------------------------------------------------------
// Line material palette (shared across the cell, disposed with the line group)
// ---------------------------------------------------------------------------

function makeLineMaterials(theme: SceneTheme) {
  const L = LINE_THEME[theme];
  const pbr = (
    color: number,
    roughness: number,
    metalness: number,
    extra: THREE.MeshStandardMaterialParameters = {},
  ) => new THREE.MeshStandardMaterial({ color, roughness, metalness, ...extra });

  const hazardTex = makeHazardTexture();
  const woodTex = makeWoodTexture();
  const sheenTex = makeSheenTexture();
  const pegTex = makePegboardTexture();
  const ctrlTex = makeCtrlScreenTexture();
  const glowTex = makeGlowTexture();
  const wireTex = makeWireTexture(theme);

  const wire = pbr(0xffffff, 0.5, 0.55, {
    map: wireTex,
    side: THREE.DoubleSide,
    alphaTest: 0.2,
  });
  wire.userData.noShadow = true;

  const hazard = pbr(0xffffff, 0.52, 0.2, { map: hazardTex });
  hazard.userData.noShadow = true;
  const glassSheen = new THREE.MeshBasicMaterial({
    map: sheenTex,
    transparent: true,
    opacity: 0.62,
    blending: THREE.AdditiveBlending,
    depthWrite: false,
    toneMapped: false,
  });
  glassSheen.userData.noShadow = true;
  const glass = pbr(0x10304a, 0.06, 0.55, {
    transparent: true,
    opacity: 0.44,
    depthWrite: false,
    envMapIntensity: 1.6,
  });
  glass.userData.noShadow = true;
  const floorMark = pbr(L.floorMarkColor, 0.68, 0.08, {
    emissive: L.floorMarkEmissive,
    emissiveIntensity: L.floorMarkEmissiveIntensity,
  });
  floorMark.userData.noShadow = true;
  const lightPool = new THREE.MeshBasicMaterial({
    map: glowTex,
    color: L.lightPoolColor,
    transparent: true,
    opacity: L.lightPoolOpacity,
    blending: THREE.AdditiveBlending,
    depthWrite: false,
    toneMapped: false,
  });
  lightPool.userData.noShadow = true;

  // Light theme keeps the same machine liveries; only the palest sheet-metal
  // bodies are nudged a touch darker so they separate from the porcelain floor.
  const light = theme === 'light';

  return {
    floor: pbr(L.floorColor, L.floorRoughness, L.floorMetalness),
    deck: pbr(L.deckColor, L.deckRoughness, L.deckMetalness),
    pad: pbr(L.padColor, L.padRoughness, L.padMetalness),
    plinth: pbr(L.plinthColor, 0.62, 0.45),
    steel: pbr(0x9aaabf, 0.32, 0.85),
    steelDark: pbr(0x33435a, 0.45, 0.78),
    gunmetal: pbr(0x1a2535, 0.5, 0.62),
    galv: pbr(light ? 0x9fadbe : 0xaebac7, 0.46, 0.74),
    aluminum: pbr(light ? 0xbfcad9 : 0xc9d4e1, 0.28, 0.88),
    rubber: pbr(0x0d121a, 0.92, 0.04),
    plastic: pbr(0x182334, 0.58, 0.12),
    windowCavity: pbr(0x050d18, 0.86, 0.2),
    glass,
    glassSheen,
    hazard,
    wire,
    wood: pbr(0xffffff, 0.86, 0.02, { map: woodTex }),
    woodDark: pbr(0x5b3d27, 0.9, 0.02),
    yellow: pbr(0xf0b81f, 0.48, 0.25),
    orange: pbr(0xd9772a, 0.48, 0.25),
    safetyRed: pbr(0xd23b32, 0.45, 0.22),
    blue: pbr(0x2766bf, 0.42, 0.3),
    teal: pbr(0x12918e, 0.42, 0.32),
    white: pbr(light ? 0xd2dce8 : 0xdde6f0, 0.42, 0.22),
    bodyMill: pbr(light ? 0xa9b9cc : 0xb9c4d3, 0.44, 0.26),
    bodyTurn: pbr(light ? 0x819db3 : 0x8faabd, 0.42, 0.3),
    bodyBore: pbr(0x5c7592, 0.45, 0.32),
    bodyDrill: pbr(0x3c6fab, 0.44, 0.28),
    bodyInspect: pbr(light ? 0xb7c6d8 : 0xc7d2e0, 0.42, 0.25),
    bodyBench: pbr(0x2a3f5c, 0.46, 0.34),
    bodySaw: pbr(0xc7872c, 0.46, 0.25),
    bodyGeneric: pbr(0x677a93, 0.46, 0.3),
    screen: new THREE.MeshBasicMaterial({ map: ctrlTex, toneMapped: false }),
    pegboard: pbr(0xffffff, 0.62, 0.3, { map: pegTex }),
    wheel: pbr(0x3b302c, 0.9, 0.06),
    ringLight: pbr(0xe6f4ff, 0.25, 0.1, {
      emissive: 0xb7dcff,
      emissiveIntensity: 3.0,
      toneMapped: false,
    }),
    taskLight: pbr(0xfff4de, 0.4, 0.1, {
      emissive: 0xffe6b4,
      emissiveIntensity: 2.2,
      toneMapped: false,
    }),
    lens: pbr(0x10304a, 0.2, 0.4, { emissive: 0x38bdf8, emissiveIntensity: 1.4 }),
    beaconGreen: pbr(0x2bd47a, 0.35, 0.2, { emissive: 0x22c55e, emissiveIntensity: 2.2 }),
    binRed: pbr(0x842b2c, 0.62, 0.14),
    binRim: pbr(0xa53a36, 0.56, 0.16),
    rawBlank: pbr(0x8d99aa, 0.44, 0.82),
    blade: pbr(0xbfcedc, 0.24, 0.94),
    floorMark,
    lightPool,
    glowTex,
  };
}

type LineMaterials = ReturnType<typeof makeLineMaterials>;

// ---------------------------------------------------------------------------
// Op classification + shared machine detail helpers
// ---------------------------------------------------------------------------

type OpKind = 'mill' | 'turn' | 'drill' | 'deburr' | 'inspect' | 'bore' | 'saw' | 'generic';

function opKindOf(op: string): OpKind {
  const s = (op || '').toLowerCase().trim();
  if (!s) return 'generic';
  if (s.includes('mill') || s.includes('machin')) return 'mill';
  if (s.includes('drill')) return 'drill';
  if (s.includes('deburr') || s.includes('polish') || s.includes('grind') || s.includes('chamfer')) {
    return 'deburr';
  }
  if (
    s.includes('inspect') ||
    s.includes('vision') ||
    s.includes('aoi') ||
    s.includes('qc') ||
    s.includes('measur') ||
    s.includes('check')
  ) {
    return 'inspect';
  }
  if (s.includes('turn') || s.includes('lathe')) return 'turn';
  if (s.includes('bore') || s.includes('ream')) return 'bore';
  if (s.includes('saw') || s.includes('cut') || s.includes('band')) return 'saw';
  return 'generic';
}

interface MachineDyn {
  accentMat: THREE.MeshStandardMaterial;
  glowMat: THREE.MeshBasicMaterial;
}

interface MachineMeta {
  tower: { x: number; y: number; z: number };
  accent: { x: number; y: number; z: number; scale: number };
  monitor?: MonitorInfo;
}

interface MachineCtx {
  brand: (model: string) => THREE.MeshStandardMaterial;
  screen: THREE.MeshBasicMaterial;
}

function addPad(K: Kit, M: LineMaterials): void {
  K.box(3.1, PAD_TOP, 2.35, M.pad, 0, PAD_TOP / 2, -2.03);
  K.box(2.1, 0.008, 0.045, M.yellow, 0, PAD_TOP + 0.004, -0.935);
}

function addVentGrille(
  K: Kit,
  M: LineMaterials,
  x: number,
  y: number,
  z: number,
  w: number,
  rows: number,
  rowH = 0.028,
  gap = 0.042,
): void {
  const totalH = rows * rowH + (rows - 1) * gap;
  K.box(w + 0.06, totalH + 0.08, 0.026, M.gunmetal, x, y, z - 0.012);
  for (let i = 0; i < rows; i++) {
    const yy = y + totalH / 2 - rowH / 2 - i * (rowH + gap);
    K.box(w, rowH, 0.026, M.rubber, x, yy, z + 0.006);
  }
}

/** Recessed-look bay window with tinted glass, frame, handles and dynamic strip. */
function addWindow(
  K: Kit,
  M: LineMaterials,
  dyn: MachineDyn,
  o: {
    x: number;
    y: number;
    w: number;
    h: number;
    frontZ: number;
    mullion?: boolean;
    handles?: boolean;
    sheen?: boolean;
  },
): void {
  const { x, y, w, h, frontZ } = o;
  const bar = 0.07;
  const depth = 0.15;
  const fzc = frontZ + depth / 2;
  // Dark chamber back panel.
  K.add(new THREE.PlaneGeometry(w + 0.01, h + 0.01), M.windowCavity, x, y, frontZ + 0.006);
  // Frame bars.
  K.rbox(w + bar * 2, bar, depth, 0.025, M.steelDark, x, y + h / 2 + bar / 2, fzc);
  K.rbox(w + bar * 2, bar, depth, 0.025, M.steelDark, x, y - h / 2 - bar / 2, fzc);
  K.rbox(bar, h, depth, 0.025, M.steelDark, x - w / 2 - bar / 2, y, fzc);
  K.rbox(bar, h, depth, 0.025, M.steelDark, x + w / 2 + bar / 2, y, fzc);
  // Bright inner trim on the frame face.
  const fz = frontZ + depth + 0.002;
  K.box(w, 0.024, 0.03, M.galv, x, y + h / 2 + 0.012, fz);
  K.box(w, 0.024, 0.03, M.galv, x, y - h / 2 - 0.012, fz);
  K.box(0.024, h, 0.03, M.galv, x - w / 2 - 0.012, y, fz);
  K.box(0.024, h, 0.03, M.galv, x + w / 2 + 0.012, y, fz);
  // Tinted glass + diagonal sheen + dynamic additive glow.
  K.add(new THREE.PlaneGeometry(w, h), M.glass, x, y, frontZ + 0.106);
  if (o.sheen !== false) {
    K.add(new THREE.PlaneGeometry(w, h), M.glassSheen, x, y, frontZ + 0.11);
  }
  K.add(new THREE.PlaneGeometry(w, h), dyn.glowMat, x, y, frontZ + 0.115);
  if (o.mullion !== false) {
    K.box(0.04, h, 0.04, M.steelDark, x, y, frontZ + depth + 0.008);
  }
  if (o.handles !== false) {
    K.rbox(0.04, h * 0.42, 0.045, 0.015, M.aluminum, x - 0.085, y - h * 0.08, frontZ + depth + 0.035);
    K.rbox(0.04, h * 0.42, 0.045, 0.015, M.aluminum, x + 0.085, y - h * 0.08, frontZ + depth + 0.035);
  }
  // Glowing lintel strip (dynamic accent).
  K.box(w * 0.8, 0.034, 0.03, dyn.accentMat, x, y + h / 2 - 0.008, frontZ + depth + 0.006);
}

/** Control panel box with screen, keypad, e-stop and LEDs. Front face points +Z. */
function addControlPanel(
  K: Kit,
  M: LineMaterials,
  ctx: MachineCtx,
  cx: number,
  cy: number,
  cz: number,
  w = 0.56,
  h = 0.58,
): void {
  K.rbox(w + 0.08, h + 0.08, 0.10, 0.025, M.gunmetal, cx, cy, cz);
  K.box(w + 0.02, h + 0.02, 0.012, M.plastic, cx, cy, cz + 0.053);
  const sw = w * 0.72;
  const sh = h * 0.36;
  K.box(sw + 0.035, sh + 0.035, 0.015, M.rubber, cx, cy + h * 0.22, cz + 0.06);
  K.add(new THREE.PlaneGeometry(sw, sh), ctx.screen, cx, cy + h * 0.22, cz + 0.07);
  // Keypad.
  for (let r = 0; r < 2; r++) {
    for (let c = 0; c < 3; c++) {
      const mat = r === 0 && c === 2 ? M.safetyRed : r === 0 && c === 0 ? M.teal : r === 1 && c === 2 ? M.yellow : M.steelDark;
      K.box(w * 0.105, h * 0.07, 0.022, mat, cx - w * 0.22 + c * w * 0.155, cy - h * 0.08 - r * h * 0.105, cz + 0.068);
    }
  }
  // E-stop with yellow collar.
  K.cyl(w * 0.11, w * 0.11, 0.02, 14, M.yellow, cx + w * 0.25, cy - h * 0.20, cz + 0.064, Math.PI / 2, 0, 0);
  K.cyl(w * 0.07, w * 0.07, 0.035, 12, M.safetyRed, cx + w * 0.25, cy - h * 0.20, cz + 0.088, Math.PI / 2, 0, 0);
  // LEDs.
  K.box(w * 0.05, 0.022, 0.02, M.teal, cx - w * 0.28, cy + h * 0.455, cz + 0.068);
  K.box(w * 0.05, 0.022, 0.02, M.yellow, cx - w * 0.19, cy + h * 0.455, cz + 0.068);
}

function addBrandPlate(
  K: Kit,
  mat: THREE.Material,
  x: number,
  y: number,
  z: number,
  w = 0.44,
  h = 0.11,
): void {
  K.add(new THREE.PlaneGeometry(w, h), mat, x, y, z);
}

// ---------------------------------------------------------------------------
// Per-op machine builders (all static geometry, merged per material by Kit)
// ---------------------------------------------------------------------------

function buildMillMachine(K: Kit, M: LineMaterials, ctx: MachineCtx, dyn: MachineDyn): MachineMeta {
  addPad(K, M);
  const zc = -2.1;
  const fz = -1.2; // shell front
  // Plinth + bevelled main enclosure.
  K.rbox(2.74, 0.16, 1.88, 0.04, M.steelDark, -0.05, 0.12, -2.09);
  K.add(new RoundedBoxGeometry(2.72, 2.02, 1.8, 2, 0.075), M.bodyMill, -0.06, 1.21, zc);
  K.rbox(2.48, 0.1, 1.58, 0.035, M.galv, -0.08, 2.27, zc - 0.04);
  K.rbox(1.56, 0.22, 0.74, 0.06, M.bodyMill, -0.42, 2.4, zc - 0.42);
  // Roof extraction fan.
  K.cyl(0.21, 0.21, 0.045, 18, M.steelDark, -0.42, 2.525, zc - 0.42);
  for (let i = -2; i <= 2; i++) {
    K.box(0.028, 0.01, 0.3, M.gunmetal, -0.42 + i * 0.062, 2.55, zc - 0.42);
  }
  K.cyl(0.17, 0.17, 0.012, 16, M.gunmetal, -0.42, 2.55, zc - 0.42);
  // Sliding-door bay window.
  addWindow(K, M, dyn, { x: -0.42, y: 1.69, w: 1.52, h: 0.84, frontZ: fz });
  // Interior silhouettes (flat-ish, live in the bay between cavity and glass).
  const iz = fz + 0.06;
  K.box(0.86, 0.07, 0.06, M.galv, -0.42, 1.44, iz);
  K.box(0.18, 0.055, 0.055, M.steelDark, -0.42, 1.5, iz);
  K.cyl(0.2, 0.2, 0.1, 18, M.gunmetal, -0.42, 2.03, iz, 0, 0, 0, 1, 1, 0.3);
  K.cyl(0.085, 0.075, 0.24, 16, M.steelDark, -0.42, 1.87, iz, 0, 0, 0, 1, 1, 0.4);
  K.cyl(0.045, 0.025, 0.25, 12, M.galv, -0.42, 1.64, iz, 0, 0, 0, 1, 1, 0.4);
  K.cyl(0.02, 0.012, 0.18, 8, M.aluminum, -0.42, 1.44, iz, 0, 0, 0, 1, 1, 0.4);
  // Right-front vents, side grille.
  addVentGrille(K, M, 0.86, 0.61, fz, 0.48, 5);
  for (let i = 0; i < 6; i++) {
    K.box(0.02, 0.034, 0.5, M.rubber, 1.306, 0.68 + i * 0.074, -2.25);
  }
  // Control panel on articulated arm.
  addControlPanel(K, M, ctx, 0.88, 1.66, fz + 0.11, 0.56, 0.58);
  K.cyl(0.036, 0.036, 0.46, 10, M.steelDark, 0.47, 1.92, fz + 0.035);
  K.cyl(0.036, 0.036, 0.46, 10, M.galv, 0.68, 2.03, fz + 0.06, 0, 0, Math.PI / 2);
  // Hazard band on plinth, brand plate, colour rail.
  addHazardPlane(K, M.hazard, 2.58, 0.085, -0.05, 0.115, -1.146);
  addBrandPlate(K, ctx.brand('VMC-850'), -1.02, 2.13, fz + 0.007, 0.5, 0.115);
  K.box(1.3, 0.028, 0.035, M.blue, -0.66, 2.07, fz + 0.01);
  // Drip / chip tray at the base.
  K.rbox(2.25, 0.04, 0.3, 0.015, M.steelDark, -0.05, 0.085, -1.03);
  K.box(2.2, 0.026, 0.03, M.galv, -0.05, 0.108, -0.895);
  K.box(2.05, 0.012, 0.2, M.plastic, -0.05, 0.108, -1.04);
  // Leveling feet.
  for (const fx of [-1.2, 1.05]) {
    K.cyl(0.06, 0.07, 0.06, 10, M.steelDark, fx, 0.055, -1.05);
  }
  return {
    tower: { x: 0.82, y: 2.32, z: -2.5 },
    accent: { x: -0.42, y: 1.69, z: fz + 0.3, scale: 1.55 },
  };
}

function buildTurnMachine(K: Kit, M: LineMaterials, ctx: MachineCtx, dyn: MachineDyn): MachineMeta {
  addPad(K, M);
  const zc = -2.1;
  const fz = -1.2;
  K.rbox(2.86, 0.16, 1.88, 0.04, M.steelDark, 0, 0.12, -2.09);
  K.add(new RoundedBoxGeometry(2.8, 1.88, 1.8, 2, 0.075), M.bodyTurn, 0, 1.14, zc);
  // Rear upper housing (headstock/electronics hump).
  K.rbox(2.34, 0.34, 0.8, 0.07, M.bodyTurn, -0.08, 2.22, zc - 0.4);
  K.rbox(2.52, 0.07, 1.5, 0.025, M.galv, 0, 2.095, zc);
  K.box(2.56, 0.03, 0.035, M.teal, 0, 2.13, fz + 0.008);
  // Sliding door window with chuck + tailstock visible.
  addWindow(K, M, dyn, { x: -0.42, y: 1.52, w: 1.78, h: 0.82, frontZ: fz });
  const iz = fz + 0.06;
  K.box(1.74, 0.07, 0.065, M.steelDark, -0.42, 1.21, iz);
  // Chuck (axis X), flattened in Z to fit the bay.
  K.cyl(0.23, 0.23, 0.22, 22, M.galv, -0.93, 1.5, iz, 0, 0, Math.PI / 2, 1, 1, 0.22);
  K.cyl(0.12, 0.12, 0.24, 18, M.steelDark, -0.93, 1.5, iz, 0, 0, Math.PI / 2, 1, 1, 0.25);
  // Three-jaw hint.
  K.box(0.18, 0.06, 0.032, M.gunmetal, -0.89, 1.65, iz);
  K.box(0.18, 0.06, 0.032, M.gunmetal, -0.89, 1.35, iz - 0.05);
  K.box(0.18, 0.06, 0.032, M.gunmetal, -0.89, 1.35, iz + 0.05);
  // Stock bar + tailstock quill + housing + handwheel.
  K.cyl(0.086, 0.086, 0.68, 18, M.steel, -0.48, 1.5, iz, 0, 0, Math.PI / 2, 1, 1, 0.5);
  K.cyl(0.048, 0.048, 0.24, 14, M.galv, -0.03, 1.5, iz, 0, 0, Math.PI / 2, 1, 1, 0.5);
  K.cyl(0.11, 0.2, 0.42, 20, M.bodyTurn, 0.25, 1.5, iz, 0, 0, -Math.PI / 2, 1, 1, 0.3);
  K.cyl(0.085, 0.085, 0.035, 16, M.gunmetal, 0.47, 1.5, iz, 0, 0, Math.PI / 2, 1, 1, 0.4);
  K.box(0.035, 0.19, 0.03, M.aluminum, 0.47, 1.5, iz + 0.025);
  // Right front: vents + control panel on arm.
  addVentGrille(K, M, 0.93, 0.52, fz, 0.48, 4, 0.028, 0.044);
  addControlPanel(K, M, ctx, 0.95, 1.58, fz + 0.12, 0.54, 0.56);
  K.cyl(0.036, 0.036, 0.42, 10, M.steelDark, 0.56, 1.88, fz + 0.05);
  K.cyl(0.036, 0.036, 0.4, 10, M.galv, 0.74, 1.96, fz + 0.07, 0, 0, Math.PI / 2);
  // Side vents on right flank.
  for (let i = 0; i < 5; i++) {
    K.box(0.02, 0.034, 0.52, M.rubber, 1.406, 0.62 + i * 0.076, -2.25);
  }
  addHazardPlane(K, M.hazard, 2.66, 0.085, 0, 0.115, -1.146);
  addBrandPlate(K, ctx.brand('TL-400'), -1.02, 2.275, -2.093, 0.48, 0.11);
  // Small chip chute lip.
  K.rbox(1.4, 0.045, 0.24, 0.015, M.steelDark, -0.25, 0.085, -1.03);
  return {
    tower: { x: 1.1, y: 2.13, z: -2.32 },
    accent: { x: -0.42, y: 1.52, z: fz + 0.32, scale: 1.7 },
  };
}

function buildBoreMachine(K: Kit, M: LineMaterials, ctx: MachineCtx, dyn: MachineDyn): MachineMeta {
  addPad(K, M);
  const zc = -2.08;
  // Base.
  K.rbox(2.5, 0.1, 1.74, 0.035, M.steelDark, 0, 0.09, zc);
  K.rbox(2.34, 0.3, 1.58, 0.06, M.bodyBore, 0, 0.29, zc);
  addHazardPlane(K, M.hazard, 2.42, 0.075, 0, 0.095, -1.156);
  addVentGrille(K, M, 0.72, 0.3, -1.292, 0.52, 4, 0.026, 0.04);
  // Column.
  const colX = -0.68;
  const colZ = -2.52;
  K.add(new RoundedBoxGeometry(0.5, 1.88, 0.62, 2, 0.055), M.bodyBore, colX, 1.38, colZ);
  K.box(0.1, 1.74, 0.05, M.galv, colX, 1.37, colZ + 0.315);
  K.box(0.54, 0.06, 0.66, M.gunmetal, colX, 2.29, colZ);
  // Top motor on column.
  K.cyl(0.17, 0.17, 0.19, 18, M.steelDark, colX, 2.42, colZ);
  K.cyl(0.19, 0.19, 0.035, 18, M.gunmetal, colX, 2.525, colZ);
  // Headstock bridge from column to spindle over the worktable.
  const hx = 0.28;
  K.rbox(1.12, 0.46, 1.06, 0.06, M.bodyBore, -0.16, 2.06, -2.06);
  K.box(0.94, 0.05, 0.05, M.galv, -0.2, 2.295, -1.62);
  // Spindle drive motor above headstock.
  K.cyl(0.16, 0.16, 0.26, 18, M.steelDark, hx, 2.43, -1.7);
  for (let i = 0; i < 3; i++) K.cyl(0.172, 0.172, 0.02, 18, M.gunmetal, hx, 2.34 + i * 0.07, -1.7);
  K.cyl(0.18, 0.18, 0.045, 18, M.gunmetal, hx, 2.575, -1.7);
  // Quill, boring bar, tool head.
  K.cyl(0.08, 0.092, 0.36, 18, M.galv, hx, 1.64, -1.68);
  K.cyl(0.072, 0.072, 0.06, 18, M.gunmetal, hx, 1.82, -1.68);
  K.cyl(0.048, 0.048, 0.58, 14, M.steel, hx, 1.14, -1.68);
  K.box(0.11, 0.11, 0.11, M.steelDark, hx, 0.92, -1.68);
  K.box(0.075, 0.04, 0.045, M.yellow, hx + 0.055, 0.94, -1.68);
  // Table + saddle + fixture + bushing workpiece.
  K.rbox(0.42, 0.24, 0.44, 0.03, M.steelDark, hx, 0.42, -1.68);
  K.rbox(1.05, 0.1, 0.74, 0.025, M.galv, hx, 0.58, -1.68);
  for (const off of [-0.24, 0, 0.24]) K.box(0.035, 0.01, 0.64, M.gunmetal, hx + off, 0.633, -1.68);
  K.rbox(0.36, 0.08, 0.36, 0.02, M.steelDark, hx, 0.67, -1.68);
  K.cyl(0.155, 0.155, 0.13, 22, M.steel, hx, 0.77, -1.68);
  K.cyl(0.072, 0.072, 0.02, 16, M.windowCavity, hx, 0.838, -1.68);
  // Table handwheel.
  K.cyl(0.09, 0.09, 0.04, 16, M.steelDark, hx, 0.58, -1.3, Math.PI / 2, 0, 0);
  K.cyl(0.024, 0.024, 0.2, 8, M.galv, hx, 0.65, -1.3);
  // Enclosure frame + smoky glass guards.
  const postH = 1.62;
  for (const px of [-1.08, 1.08]) {
    for (const pz of [-2.76, -1.38]) {
      K.rbox(0.06, postH, 0.06, 0.015, M.steelDark, px, 0.44 + postH / 2, pz);
    }
  }
  K.box(2.22, 0.06, 0.06, M.steelDark, 0, 2.09, -1.38);
  K.box(2.22, 0.06, 0.06, M.steelDark, 0, 2.09, -2.76);
  K.box(0.06, 0.06, 1.42, M.steelDark, -1.08, 2.09, -2.07);
  K.box(0.06, 0.06, 1.42, M.steelDark, 1.08, 2.09, -2.07);
  // Guard panes (left, right, rear).
  K.add(new THREE.PlaneGeometry(1.32, 1.56), M.glass, -1.08, 1.25, -2.07, 0, -Math.PI / 2, 0);
  K.add(new THREE.PlaneGeometry(1.32, 1.56), M.glass, 1.08, 1.25, -2.07, 0, Math.PI / 2, 0);
  K.add(new THREE.PlaneGeometry(2.1, 1.56), M.glass, 0, 1.25, -2.755);
  // Control panel on headstock front, brand on front top beam, accent strip.
  addControlPanel(K, M, ctx, -0.3, 2.07, -1.5, 0.4, 0.38);
  K.box(0.46, 0.04, 0.025, dyn.accentMat, 0.24, 2.07, -1.52);
  K.box(0.34, 0.025, 0.02, M.blue, -0.3, 1.84, -1.522);
  addBrandPlate(K, ctx.brand('HBM-120'), 0.64, 2.09, -1.346, 0.36, 0.08);
  K.add(new THREE.PlaneGeometry(0.5, 0.4), dyn.glowMat, 0.24, 2.04, -1.515);
  return {
    tower: { x: -0.55, y: 2.29, z: -2.42 },
    accent: { x: 0.28, y: 1.52, z: -1.45, scale: 1.3 },
  };
}

function buildDrillMachine(K: Kit, M: LineMaterials, ctx: MachineCtx, dyn: MachineDyn): MachineMeta {
  addPad(K, M);
  const bc = -2.07;
  K.rbox(2.55, 0.05, 1.78, 0.03, M.steelDark, 0, 0.065, bc);
  K.rbox(2.4, 0.2, 1.66, 0.07, M.bodyDrill, 0, 0.19, bc);
  for (const sx of [-0.36, -0.06, 0.24, 0.54]) {
    K.box(0.04, 0.012, 1.02, M.gunmetal, sx, 0.294, -1.96);
  }
  addHazardPlane(K, M.hazard, 2.12, 0.075, 0, 0.175, -1.237);
  // Pillar.
  const colX = -0.82;
  const colZ = -2.08;
  K.cyl(0.22, 0.25, 0.44, 20, M.bodyDrill, colX, 0.5, colZ);
  K.cyl(0.155, 0.155, 1.58, 20, M.galv, colX, 1.49, colZ);
  K.cyl(0.19, 0.2, 0.07, 20, M.steelDark, colX, 2.3, colZ);
  K.box(0.035, 1.62, 0.03, M.gunmetal, colX, 1.45, colZ + 0.166);
  // Radial arm + clamp + rear motor.
  K.rbox(2.08, 0.29, 0.34, 0.05, M.bodyDrill, -0.16, 1.93, colZ);
  K.rbox(2.12, 0.045, 0.085, 0.02, M.galv, -0.16, 2.085, colZ + 0.125);
  K.cyl(0.24, 0.24, 0.42, 22, M.bodyDrill, colX, 1.93, colZ);
  K.cyl(0.165, 0.165, 0.28, 18, M.steelDark, -1.28, 1.93, colZ, 0, 0, Math.PI / 2);
  K.cyl(0.19, 0.19, 0.045, 18, M.gunmetal, -1.43, 1.93, colZ, 0, 0, Math.PI / 2);
  // Spindle head + power-head motor on arm.
  const hx = 0.48;
  K.rbox(0.38, 0.5, 0.44, 0.05, M.bodyDrill, hx, 1.63, colZ);
  K.rbox(0.42, 0.07, 0.48, 0.025, M.galv, hx, 1.84, colZ);
  K.cyl(0.17, 0.17, 0.26, 18, M.steelDark, hx, 2.22, colZ);
  for (let i = 0; i < 3; i++) K.cyl(0.182, 0.182, 0.022, 18, M.gunmetal, hx, 2.14 + i * 0.075, colZ);
  K.cyl(0.18, 0.18, 0.05, 18, M.steelDark, hx, 2.375, colZ);
  // Quill, chuck, twist drill.
  K.cyl(0.075, 0.09, 0.34, 16, M.galv, hx, 1.3, colZ);
  K.cyl(0.105, 0.105, 0.16, 18, M.steelDark, hx, 1.06, colZ);
  K.cyl(0.105, 0.105, 0.03, 18, M.gunmetal, hx, 0.98, colZ);
  K.cyl(0.032, 0.032, 0.16, 12, M.blade, hx, 0.91, colZ);
  K.cyl(0.032, 0.002, 0.07, 12, M.blade, hx, 0.795, colZ);
  // Table, fixture, workpiece.
  K.rbox(0.42, 0.24, 0.42, 0.03, M.steelDark, hx, 0.43, colZ);
  K.rbox(0.86, 0.1, 0.76, 0.025, M.galv, hx, 0.55, colZ);
  for (const off of [-0.2, 0, 0.2]) K.box(0.035, 0.01, 0.64, M.gunmetal, hx + off, 0.602, colZ);
  K.rbox(0.4, 0.07, 0.36, 0.015, M.steelDark, hx, 0.635, colZ);
  K.cyl(0.115, 0.115, 0.09, 18, M.steel, hx, 0.715, colZ);
  // Table handwheel + drill feed handle.
  K.cyl(0.09, 0.09, 0.04, 16, M.steelDark, hx, 0.55, colZ + 0.405, Math.PI / 2, 0, 0);
  K.cyl(0.028, 0.028, 0.26, 10, M.galv, hx + 0.05, 1.78, colZ + 0.31, Math.PI / 2, 0, 0);
  K.cyl(0.055, 0.055, 0.04, 12, M.safetyRed, hx + 0.05, 1.78, colZ + 0.45, Math.PI / 2, 0, 0);
  // Control panel mounted on arm front.
  addControlPanel(K, M, ctx, -0.36, 1.93, colZ + 0.21, 0.38, 0.38);
  addBrandPlate(K, ctx.brand('RD-1000'), 0.79, 1.95, colZ + 0.175, 0.28, 0.08);
  // Dynamic accent glow on head front.
  K.add(new THREE.PlaneGeometry(0.34, 0.46), dyn.glowMat, hx, 1.62, colZ + 0.223);
  K.box(0.3, 0.042, 0.025, dyn.accentMat, hx, 1.42, colZ + 0.228);
  return {
    tower: { x: hx, y: 2.4, z: colZ },
    accent: { x: hx, y: 1.52, z: -1.55, scale: 1.25 },
  };
}

function buildDeburrMachine(K: Kit, M: LineMaterials, ctx: MachineCtx, dyn: MachineDyn): MachineMeta {
  addPad(K, M);
  // Steel workbench top + edge lip.
  K.rbox(2.86, 0.09, 1.55, 0.025, M.galv, 0, 1.02, -2.08);
  K.box(2.86, 0.06, 0.055, M.steelDark, 0, 0.985, -1.31);
  K.box(2.72, 0.018, 1.4, M.steel, 0, 1.073, -2.08);
  addHazardPlane(K, M.hazard, 2.35, 0.05, 0, 0.992, -1.278);
  // Legs + feet + braces + lower shelf.
  for (const lx of [-1.32, 1.32]) {
    for (const lz of [-1.48, -2.68]) {
      K.rbox(0.09, 0.96, 0.09, 0.02, M.steelDark, lx, 0.52, lz);
      K.rbox(0.19, 0.035, 0.19, 0.015, M.gunmetal, lx, 0.04, lz);
    }
    K.box(0.07, 0.07, 1.12, M.steelDark, lx, 0.82, -2.08);
    K.box(0.07, 0.07, 1.12, M.steelDark, lx, 0.28, -2.08);
  }
  K.box(2.56, 0.06, 0.06, M.steelDark, 0, 0.82, -2.68);
  K.rbox(2.58, 0.04, 0.98, 0.02, M.steelDark, 0, 0.31, -2.08);
  // Drawer unit under the right half.
  K.rbox(0.86, 0.62, 0.62, 0.035, M.bodyBench, 0.78, 0.66, -1.78);
  for (let i = 0; i < 3; i++) {
    K.box(0.76, 0.15, 0.026, i === 1 ? M.steelDark : M.bodyBench, 0.78, 0.87 - i * 0.19, -1.458);
    K.box(0.34, 0.025, 0.03, M.aluminum, 0.78, 0.9 - i * 0.19, -1.44);
  }
  // Backsplash + pegboard.
  K.rbox(2.86, 0.82, 0.07, 0.02, M.bodyBench, 0, 1.48, -2.8);
  K.box(2.36, 0.62, 0.02, M.pegboard, 0.02, 1.48, -2.756);
  K.box(2.86, 0.035, 0.1, M.steelDark, 0, 1.895, -2.78);
  addBrandPlate(K, ctx.brand('DB-200'), -1.02, 1.845, -2.762, 0.42, 0.075);
  // Overhead task-light gantry + bar.
  for (const tx of [-0.98, 0.98]) {
    K.rbox(0.07, 0.58, 0.07, 0.02, M.steelDark, tx, 2.17, -2.8);
    K.box(0.07, 0.075, 0.98, M.steelDark, tx, 2.44, -2.36);
    K.box(0.1, 0.03, 0.1, M.galv, tx, 2.46, -1.9);
  }
  K.rbox(2.12, 0.075, 0.11, 0.025, M.gunmetal, 0, 2.425, -1.92);
  K.box(1.78, 0.035, 0.055, M.taskLight, 0, 2.378, -1.9);
  K.add(new THREE.PlaneGeometry(1.9, 0.5), dyn.glowMat, 0, 2.35, -1.86, -Math.PI / 2, 0, 0);
  // Deburring motor + spindle + wheel + guard.
  K.rbox(0.74, 0.12, 0.62, 0.03, M.steelDark, -0.58, 1.13, -2.1);
  K.rbox(0.52, 0.38, 0.44, 0.06, M.teal, -0.83, 1.38, -2.1);
  for (let i = 0; i < 4; i++) {
    K.box(0.025, 0.34, 0.46, M.gunmetal, -1.0 + i * 0.11, 1.4, -2.1);
  }
  K.cyl(0.06, 0.06, 0.3, 14, M.galv, -0.47, 1.38, -2.1, 0, 0, Math.PI / 2);
  K.cyl(0.24, 0.24, 0.07, 24, M.wheel, -0.27, 1.38, -2.1, 0, 0, Math.PI / 2);
  K.cyl(0.08, 0.08, 0.085, 16, M.steelDark, -0.27, 1.38, -2.1, 0, 0, Math.PI / 2);
  // Wheel guard hood + extraction chute.
  K.rbox(0.3, 0.085, 0.58, 0.03, M.yellow, -0.27, 1.64, -2.1);
  K.box(0.3, 0.2, 0.035, M.yellow, -0.27, 1.54, -2.38);
  K.box(0.3, 0.2, 0.035, M.yellow, -0.27, 1.54, -1.82);
  K.rbox(0.16, 0.14, 0.4, 0.03, M.steelDark, -0.27, 1.61, -2.58);
  // Work rest in front of the wheel.
  K.box(0.42, 0.035, 0.22, M.galv, -0.25, 1.22, -1.72);
  K.box(0.08, 0.16, 0.1, M.steelDark, -0.25, 1.12, -1.72);
  K.box(0.18, 0.1, 0.16, M.steel, -0.25, 1.29, -1.72);
  // Accent strip on motor front.
  K.box(0.3, 0.035, 0.022, dyn.accentMat, -0.83, 1.44, -1.872);
  // Bench vise.
  K.cyl(0.2, 0.2, 0.08, 18, M.steelDark, 0.55, 1.12, -1.82);
  K.rbox(0.38, 0.22, 0.34, 0.03, M.steelDark, 0.55, 1.28, -1.82);
  K.rbox(0.52, 0.22, 0.075, 0.02, M.steel, 0.55, 1.44, -1.96);
  K.rbox(0.52, 0.22, 0.075, 0.02, M.steel, 0.55, 1.44, -1.66);
  K.cyl(0.035, 0.035, 0.28, 10, M.galv, 0.55, 1.42, -1.5, Math.PI / 2, 0, 0);
  K.box(0.44, 0.035, 0.035, M.steel, 0.55, 1.42, -1.4);
  // Part tray + two deburred blanks.
  K.rbox(0.48, 0.035, 0.44, 0.015, M.steelDark, 1.18, 1.105, -1.62);
  K.box(0.48, 0.055, 0.03, M.galv, 1.18, 1.13, -1.4);
  K.cyl(0.085, 0.085, 0.12, 16, M.steel, 1.08, 1.19, -1.68);
  K.cyl(0.085, 0.085, 0.12, 16, M.steel, 1.27, 1.19, -1.56);
  // Tool rack on pegboard.
  K.box(1.25, 0.045, 0.035, M.galv, 0.55, 1.76, -2.71);
  for (const [tx, th] of [
    [0.08, 0.24],
    [0.36, 0.3],
    [0.66, 0.22],
    [0.98, 0.28],
  ] as [number, number][]) {
    K.rbox(0.055, th, 0.035, 0.015, M.steelDark, tx, 1.76 - 0.03 - th / 2, -2.69);
    K.cyl(0.012, 0.03, 0.11, 8, M.steel, tx, 1.76 - 0.04 - th - 0.03, -2.69);
  }
  // Support post for the raised stack tower at the right rear.
  K.cyl(0.04, 0.05, 0.2, 10, M.steelDark, 1.16, 1.99, -2.8);
  return {
    tower: { x: 1.16, y: 2.09, z: -2.8 },
    accent: { x: -0.55, y: 1.42, z: -1.55, scale: 1.35 },
  };
}

function buildSawMachine(K: Kit, M: LineMaterials, ctx: MachineCtx, dyn: MachineDyn): MachineMeta {
  addPad(K, M);
  // Base cabinet.
  K.rbox(2.15, 0.1, 1.58, 0.03, M.steelDark, 0, 0.09, -2.14);
  K.rbox(2.05, 0.78, 1.5, 0.06, M.bodySaw, 0, 0.55, -2.14);
  addHazardPlane(K, M.hazard, 1.86, 0.075, 0, 0.205, -1.386);
  K.box(0.9, 0.42, 0.03, M.steelDark, -0.38, 0.58, -1.383);
  K.box(0.36, 0.035, 0.035, M.aluminum, -0.38, 0.68, -1.362);
  addVentGrille(K, M, 0.66, 0.56, -1.39, 0.4, 4, 0.026, 0.04);
  addBrandPlate(K, ctx.brand('BS-360'), -0.42, 0.9, -1.385, 0.4, 0.075);
  // Upright column + upper arm (band-saw C-frame).
  K.rbox(0.56, 1.56, 0.52, 0.07, M.bodySaw, -0.62, 1.72, -2.54);
  K.rbox(1.62, 0.42, 0.46, 0.08, M.bodySaw, 0.02, 2.25, -2.48);
  // Upper wheel cover + hub.
  K.cyl(0.35, 0.35, 0.06, 24, M.steelDark, 0.25, 2.12, -2.27, Math.PI / 2, 0, 0);
  K.cyl(0.3, 0.3, 0.14, 26, M.galv, 0.25, 2.12, -2.19, Math.PI / 2, 0, 0);
  K.cyl(0.085, 0.085, 0.1, 16, M.steelDark, 0.25, 2.12, -2.1, Math.PI / 2, 0, 0);
  K.cyl(0.035, 0.035, 0.11, 10, M.gunmetal, 0.25, 2.12, -2.09, Math.PI / 2, 0, 0);
  // Blade + guides.
  K.box(0.028, 1.04, 0.065, M.blade, 0.25, 1.44, -2.24);
  K.rbox(0.1, 0.18, 0.15, 0.02, M.steelDark, 0.25, 1.72, -2.24);
  K.rbox(0.1, 0.14, 0.13, 0.02, M.steelDark, 0.25, 1.1, -2.24);
  // Saw table + slot + fence/clamp.
  K.rbox(1.22, 0.09, 1.04, 0.025, M.galv, 0.1, 0.93, -1.8);
  K.box(0.045, 0.012, 0.94, M.rubber, 0.25, 0.979, -1.8);
  K.box(1.1, 0.04, 0.045, M.steelDark, 0.1, 0.955, -1.295);
  K.rbox(0.34, 0.14, 0.32, 0.025, M.steelDark, -0.2, 1.05, -1.95);
  K.rbox(0.2, 0.11, 0.2, 0.02, M.steel, -0.2, 1.115, -1.95);
  K.box(0.03, 0.24, 0.03, M.galv, -0.46, 1.12, -1.95);
  // Drive motor housing.
  K.rbox(0.42, 0.36, 0.42, 0.06, M.steelDark, 0.8, 1.11, -2.4);
  for (let i = 0; i < 4; i++) K.box(0.03, 0.26, 0.025, M.gunmetal, 0.66 + i * 0.09, 1.12, -2.182);
  // Control panel mounted beside the cabinet front.
  K.box(0.52, 0.46, 0.2, M.steelDark, 0.8, 1.27, -1.32);
  addControlPanel(K, M, ctx, 0.8, 1.27, -1.21, 0.4, 0.38);
  // Dynamic accent on the upper arm.
  K.box(0.5, 0.042, 0.03, dyn.accentMat, -0.42, 2.27, -2.24);
  K.add(new THREE.PlaneGeometry(0.7, 0.36), dyn.glowMat, 0.1, 1.52, -2.2);
  return {
    tower: { x: -0.42, y: 2.42, z: -2.46 },
    accent: { x: 0.0, y: 1.62, z: -1.45, scale: 1.3 },
  };
}

function buildGenericMachine(K: Kit, M: LineMaterials, ctx: MachineCtx, dyn: MachineDyn): MachineMeta {
  addPad(K, M);
  const zc = -2.1;
  const fz = -1.2;
  K.rbox(2.74, 0.16, 1.88, 0.04, M.steelDark, 0, 0.12, -2.09);
  K.add(new RoundedBoxGeometry(2.66, 1.9, 1.8, 2, 0.07), M.bodyGeneric, -0.02, 1.15, zc);
  K.rbox(2.4, 0.1, 1.58, 0.035, M.galv, -0.02, 2.14, zc - 0.03);
  K.rbox(1.3, 0.2, 0.7, 0.055, M.bodyGeneric, -0.35, 2.27, zc - 0.4);
  K.cyl(0.19, 0.19, 0.04, 18, M.steelDark, -0.35, 2.385, zc - 0.4);
  addWindow(K, M, dyn, { x: -0.38, y: 1.5, w: 1.18, h: 0.74, frontZ: fz });
  const iz = fz + 0.06;
  K.cyl(0.17, 0.17, 0.09, 18, M.gunmetal, -0.38, 1.79, iz, 0, 0, 0, 1, 1, 0.3);
  K.cyl(0.075, 0.06, 0.24, 14, M.steelDark, -0.38, 1.62, iz, 0, 0, 0, 1, 1, 0.4);
  K.box(0.68, 0.06, 0.06, M.galv, -0.38, 1.3, iz);
  K.box(0.24, 0.07, 0.055, M.steelDark, -0.38, 1.36, iz);
  addVentGrille(K, M, 0.86, 0.56, fz, 0.46, 5, 0.028, 0.044);
  addControlPanel(K, M, ctx, 0.86, 1.52, fz + 0.11, 0.5, 0.52);
  K.cyl(0.034, 0.034, 0.4, 10, M.steelDark, 0.49, 1.8, fz + 0.04);
  K.cyl(0.034, 0.034, 0.4, 10, M.galv, 0.67, 1.89, fz + 0.065, 0, 0, Math.PI / 2);
  addHazardPlane(K, M.hazard, 2.58, 0.085, 0, 0.115, -1.146);
  addBrandPlate(K, ctx.brand('MC-01'), -1.0, 2.015, fz + 0.007, 0.46, 0.105);
  for (let i = 0; i < 5; i++) K.box(0.02, 0.034, 0.48, M.rubber, 1.316, 0.64 + i * 0.074, -2.24);
  K.rbox(2.2, 0.04, 0.28, 0.015, M.steelDark, -0.02, 0.085, -1.03);
  return {
    tower: { x: 0.82, y: 2.19, z: -2.5 },
    accent: { x: -0.38, y: 1.5, z: fz + 0.28, scale: 1.35 },
  };
}

function buildInspectMachine(
  K: Kit,
  M: LineMaterials,
  ctx: MachineCtx,
  dyn: MachineDyn,
): MachineMeta {
  addPad(K, M);
  const cabZ = -2.54;
  const shellFront = -2.13;
  // Rear equipment cabinet.
  K.rbox(2.44, 0.12, 0.86, 0.035, M.steelDark, 0, 0.1, -2.53);
  K.add(new RoundedBoxGeometry(2.36, 2.08, 0.82, 2, 0.07), M.bodyInspect, 0, 1.2, cabZ);
  K.rbox(2.16, 0.07, 0.62, 0.025, M.galv, 0, 2.265, -2.58);
  // Door with seam on the left.
  K.box(1.12, 1.7, 0.02, M.steelDark, -0.52, 1.32, shellFront - 0.004);
  K.rbox(1.02, 1.58, 0.04, 0.03, M.white, -0.52, 1.32, shellFront + 0.012);
  K.rbox(0.04, 0.34, 0.045, 0.015, M.aluminum, -0.11, 1.38, shellFront + 0.048);
  addBrandPlate(K, ctx.brand('VIS-500'), -0.72, 2.16, shellFront + 0.008, 0.42, 0.08);
  addVentGrille(K, M, 0.6, 0.86, shellFront, 0.54, 5, 0.028, 0.044);
  addHazardPlane(K, M.hazard, 2.3, 0.07, 0, 0.1, -2.096);
  // Overhead portal gantry anchored on the cabinet top.
  for (const gx of [-0.95, 0.95]) {
    K.rbox(0.2, 0.22, 2.4, 0.045, M.bodyInspect, gx, 2.36, -0.92);
    K.rbox(0.26, 0.12, 0.3, 0.035, M.steelDark, gx, 2.25, -2.0);
    K.rbox(0.26, 0.1, 0.14, 0.03, M.steelDark, gx, 2.24, 0.22);
    // Slim vertical gusset / cable channel.
    K.box(0.045, 0.36, 0.045, M.steelDark, gx, 2.15, -1.82);
  }
  K.rbox(2.14, 0.24, 0.22, 0.05, M.bodyInspect, 0, 2.36, 0.26);
  K.rbox(1.5, 0.07, 0.26, 0.025, M.galv, 0, 2.492, 0.26);
  K.box(1.62, 0.045, 0.022, dyn.accentMat, 0, 2.375, 0.38);
  K.add(new THREE.PlaneGeometry(1.7, 0.15), dyn.glowMat, 0, 2.31, 0.382);
  // Camera carriage + camera + lens + ring light.
  K.rbox(0.36, 0.2, 0.34, 0.04, M.steelDark, 0, 2.2, 0.18);
  K.rbox(0.2, 0.14, 0.26, 0.035, M.gunmetal, 0, 2.1, 0.1);
  K.rbox(0.28, 0.26, 0.26, 0.045, M.gunmetal, 0, 1.97, 0.06);
  K.box(0.32, 0.035, 0.3, M.steelDark, 0, 2.1, 0.06);
  K.cyl(0.1, 0.085, 0.2, 20, M.steelDark, 0, 1.83, 0.06);
  K.cyl(0.07, 0.07, 0.035, 18, M.steelDark, 0, 1.725, 0.06);
  K.cyl(0.062, 0.062, 0.012, 18, M.lens, 0, 1.707, 0.06);
  // Ring light: torus lies flat (XZ plane) under the camera.
  K.cyl(0.285, 0.285, 0.045, 28, M.steelDark, 0, 1.845, 0.06);
  const torus = new THREE.TorusGeometry(0.21, 0.036, 10, 30);
  K.add(torus, M.ringLight, 0, 1.795, 0.06, Math.PI / 2, 0, 0);
  // Flexible cable conduit from camera back to the cabinet.
  const curve = new THREE.CatmullRomCurve3([
    new THREE.Vector3(0.12, 2.12, 0.24),
    new THREE.Vector3(0.22, 2.5, 0.12),
    new THREE.Vector3(0.27, 2.55, -0.6),
    new THREE.Vector3(0.3, 2.46, -1.5),
    new THREE.Vector3(0.36, 2.33, -2.02),
    new THREE.Vector3(0.42, 2.12, -2.14),
  ]);
  K.add(new THREE.TubeGeometry(curve, 36, 0.026, 6, false), M.rubber, 0, 0, 0);
  // Conduits on the cabinet front/side.
  K.cyl(0.028, 0.028, 1.72, 8, M.steelDark, 1.09, 1.1, shellFront + 0.035);
  K.cyl(0.028, 0.028, 1.72, 8, M.steelDark, 1.18, 1.1, -2.3);
  // Control panel on cabinet front right.
  addControlPanel(K, M, ctx, 0.6, 1.62, shellFront + 0.095, 0.56, 0.56);
  K.cyl(0.05, 0.05, 0.1, 12, M.gunmetal, 0.6, 1.62, shellFront + 0.03, Math.PI / 2, 0, 0);
  // Vision monitor on a floor stand at the right.
  const monX = 1.64;
  const monZ = -1.5;
  K.rbox(0.48, 0.05, 0.44, 0.02, M.steelDark, monX, 0.065, monZ);
  K.cyl(0.042, 0.052, 1.96, 14, M.steelDark, monX, 1.07, monZ - 0.08);
  K.rbox(0.22, 0.24, 0.14, 0.025, M.gunmetal, monX, 2.14, monZ - 0.07);
  K.rbox(0.86, 0.56, 0.085, 0.04, M.gunmetal, monX, 2.26, monZ - 0.03);
  K.rbox(0.9, 0.6, 0.04, 0.04, M.bodyInspect, monX, 2.26, monZ - 0.065);
  // Monitor screen (dynamic PASS / NG texture).
  const monitor = makeInspectMonitor();
  K.add(new THREE.PlaneGeometry(0.78, 0.46), monitor.mat, monX, 2.26, monZ + 0.016);
  // Small status LED strip under the monitor.
  K.box(0.22, 0.025, 0.025, M.beaconGreen, monX, 1.955, monZ + 0.02);
  // Cable from monitor stand to cabinet.
  K.add(
    new THREE.TubeGeometry(
      new THREE.CatmullRomCurve3([
        new THREE.Vector3(monX, 1.58, monZ - 0.08),
        new THREE.Vector3(1.46, 1.1, -1.9),
        new THREE.Vector3(1.24, 0.55, -2.18),
        new THREE.Vector3(1.15, 0.3, -2.35),
      ]),
      18,
      0.022,
      6,
      false,
    ),
    M.rubber,
    0,
    0,
    0.0,
  );
  return {
    tower: { x: -0.78, y: 2.3, z: -2.6 },
    accent: { x: 0, y: 1.84, z: 0.06, scale: 1.55 },
    monitor,
  };
}

// ---------------------------------------------------------------------------
// Station visual state machine (tower segments, halos, accent, monitor)
// ---------------------------------------------------------------------------

interface StationVisual {
  red: [number, number];
  amber: [number, number];
  green: [number, number];
  halo: number;
  haloOpacity: number;
  haloScale: number;
  accent: number;
  accentIntensity: number;
  glowOpacity: number;
  flash: number;
  monitorPass: boolean;
}

const OFF_RED = 0x341416;
const OFF_AMBER = 0x352810;
const OFF_GREEN = 0x0f2c1c;

function hexToInt(hex: string, fallback: number): number {
  const v = parseInt(hex.replace('#', ''), 16);
  return Number.isFinite(v) ? v : fallback;
}

function stationVisual(
  state: MachineState,
  flash: boolean,
  lamp: string,
  t: number,
  reduced: boolean,
): StationVisual {
  const lampHex = hexToInt(lamp, 0x38bdf8);
  if (flash) {
    const pulse = reduced ? 0.85 : 0.55 + 0.45 * Math.sin((t * Math.PI * 2) / 0.6);
    const hot = 0xff3a30;
    return {
      red: [hot, 2.4 + 2.0 * pulse],
      amber: [hot, 1.7 + 1.6 * pulse],
      green: [hot, 1.7 + 1.6 * pulse],
      halo: hot,
      haloOpacity: 0.7 + 0.25 * pulse,
      haloScale: 1.45 + 0.35 * pulse,
      accent: hot,
      accentIntensity: 1.6 + 1.4 * pulse,
      glowOpacity: 0.22 + 0.12 * pulse,
      flash: 0.45 + 0.55 * pulse,
      monitorPass: false,
    };
  }
  switch (state) {
    case 'processing': {
      const p = reduced ? 0.5 : 0.5 + 0.5 * Math.sin((t * Math.PI * 2) / 1.1);
      return {
        red: [0, 0],
        amber: [0, 0],
        green: [0x22d46b, 2.3 + 0.3 * p],
        halo: lampHex,
        haloOpacity: 0.55 + 0.1 * p,
        haloScale: 1.15 + 0.1 * p,
        accent: 0x38bdf8,
        accentIntensity: 1.7 + 0.8 * p,
        glowOpacity: 0.2 + 0.09 * p,
        flash: 0,
        monitorPass: true,
      };
    }
    case 'idle':
      return {
        red: [0, 0],
        amber: [0, 0],
        green: [0x22c55e, 1.0],
        halo: lampHex,
        haloOpacity: 0.3,
        haloScale: 0.82,
        accent: 0x38bdf8,
        accentIntensity: 0.35,
        glowOpacity: 0.045,
        flash: 0,
        monitorPass: true,
      };
    case 'starved': {
      const p = reduced ? 0.5 : 0.5 + 0.5 * Math.sin((t * Math.PI * 2) / 1.8);
      return {
        red: [0, 0],
        amber: [0xffb020, 2.0 + 0.35 * p],
        green: [0, 0],
        halo: lampHex,
        haloOpacity: 0.5 + 0.08 * p,
        haloScale: 1.0 + 0.06 * p,
        accent: 0xffb020,
        accentIntensity: 0.85 + 0.3 * p,
        glowOpacity: 0.07 + 0.03 * p,
        flash: 0,
        monitorPass: true,
      };
    }
    case 'setup': {
      const b = reduced ? 0.68 : 0.5 + 0.5 * Math.sin((t * Math.PI * 2) / 0.8);
      return {
        red: [0xfff2cf, 0.15 + 1.5 * b],
        amber: [0xffc233, 0.5 + 2.2 * b],
        green: [0, 0],
        halo: 0xffdc84,
        haloOpacity: 0.42 + 0.18 * b,
        haloScale: 0.98 + 0.16 * b,
        accent: 0xffd36b,
        accentIntensity: 0.65 + 1.25 * b,
        glowOpacity: 0.07 + 0.08 * b,
        flash: 0,
        monitorPass: true,
      };
    }
    case 'blocked': {
      const p = reduced ? 0.5 : 0.5 + 0.5 * Math.sin((t * Math.PI * 2) / 1.0);
      return {
        red: [0xff3b30, 1.25 + 0.65 * p],
        amber: [0xffa41c, 2.0 + 0.4 * p],
        green: [0, 0],
        halo: lampHex,
        haloOpacity: 0.55 + 0.1 * p,
        haloScale: 1.08 + 0.08 * p,
        accent: 0xf59e0b,
        accentIntensity: 1.1 + 0.5 * p,
        glowOpacity: 0.12 + 0.04 * p,
        flash: 0,
        monitorPass: false,
      };
    }
    case 'down':
      return {
        red: [0xff3b30, 2.7],
        amber: [0, 0],
        green: [0, 0],
        halo: lampHex,
        haloOpacity: 0.64,
        haloScale: 1.12,
        accent: 0xef4444,
        accentIntensity: 1.4,
        glowOpacity: 0.17,
        flash: 0,
        monitorPass: false,
      };
    default:
      return {
        red: [0, 0],
        amber: [0, 0],
        green: [0x22c55e, 1.0],
        halo: lampHex,
        haloOpacity: 0.3,
        haloScale: 0.82,
        accent: 0x38bdf8,
        accentIntensity: 0.35,
        glowOpacity: 0.045,
        flash: 0,
        monitorPass: true,
      };
  }
}

function setTier(mat: THREE.MeshStandardMaterial, spec: [number, number], offHex: number): void {
  const [hex, intensity] = spec;
  if (intensity <= 0.02) {
    mat.color.setHex(offHex);
    mat.emissive.setHex(offHex);
    mat.emissiveIntensity = 0.25;
  } else {
    mat.color.setHex(hex);
    mat.emissive.setHex(hex);
    mat.emissiveIntensity = intensity;
  }
}

// ---------------------------------------------------------------------------
// Workpiece geometries (inline STL normalisation + fallback machined blank)
// ---------------------------------------------------------------------------

function makeBlankGeometry(): THREE.BufferGeometry {
  // RoundedBoxGeometry is already non-indexed.
  const base = new RoundedBoxGeometry(0.96, 0.32, 0.82, 1, 0.05);
  const b = new THREE.Box3().setFromBufferAttribute(base.getAttribute('position') as THREE.BufferAttribute);
  base.translate(0, JOB_BOTTOM_OFFSET - b.min.y, 0);
  const boss = new THREE.CylinderGeometry(0.21, 0.23, 0.085, 22, 1).toNonIndexed();
  const bossBottom = JOB_BOTTOM_OFFSET + 0.3;
  boss.translate(0, bossBottom + 0.0425, 0);
  // Recess ring on the boss top adds a machined hint.
  const ring = new THREE.CylinderGeometry(0.11, 0.11, 0.016, 18, 1).toNonIndexed();
  ring.translate(0, bossBottom + 0.085 + 0.004, 0);
  const merged = mergeGeometries([base, boss, ring], false);
  base.dispose();
  boss.dispose();
  ring.dispose();
  const geo = merged ?? new THREE.BoxGeometry(0.96, 0.36, 0.82);
  geo.computeBoundingBox();
  geo.computeBoundingSphere();
  return geo;
}

function makeRawBlankGeometry(): THREE.BufferGeometry {
  // Machined billet: bevelled cylinder (axis Y, height 0.34, bottom at -0.17).
  const g = new THREE.CylinderGeometry(0.235, 0.27, 0.34, 20, 1, false);
  const nonIndexed = g.toNonIndexed();
  g.dispose();
  nonIndexed.computeVertexNormals();
  return nonIndexed;
}

/** Normalise a preview-space STL geometry (Y-up, minY=0, centred XZ) for line jobs. */
function normaliseInlineGeometry(src: THREE.BufferGeometry): THREE.BufferGeometry {
  const g = src.clone();
  g.computeBoundingBox();
  const box = g.boundingBox ?? new THREE.Box3();
  const size = new THREE.Vector3();
  const center = new THREE.Vector3();
  box.getSize(size);
  box.getCenter(center);
  g.translate(-center.x, -box.min.y, -center.z);
  const maxDim = Math.max(size.x, size.y, size.z, 1e-6);
  let s = 0.82 / maxDim;
  if (size.y * s > 0.46) s = 0.46 / Math.max(size.y, 1e-6);
  g.scale(s, s, s);
  g.translate(0, JOB_BOTTOM_OFFSET, 0);
  g.computeBoundingBox();
  g.computeBoundingSphere();
  return g;
}

// ---------------------------------------------------------------------------
// Line runtime types
// ---------------------------------------------------------------------------

interface ViewPose {
  position: THREE.Vector3;
  target: THREE.Vector3;
}

interface JobNode {
  root: THREE.Group;
  mesh: THREE.Mesh;
  lastStatus: PartStatus | null;
}

interface StationRt {
  tier: {
    green: THREE.MeshStandardMaterial;
    amber: THREE.MeshStandardMaterial;
    red: THREE.MeshStandardMaterial;
  };
  halo: THREE.Sprite;
  haloMat: THREE.SpriteMaterial;
  haloBase: number;
  accent: THREE.Sprite;
  accentSpriteMat: THREE.SpriteMaterial;
  accentBaseScale: number;
  accentMat: THREE.MeshStandardMaterial;
  glowMat: THREE.MeshBasicMaterial;
  flashLight: THREE.PointLight;
  monitor: MonitorInfo | null;
  label: THREE.Sprite;
  labelBaseY: number;
}

interface LineBounds {
  centerX: number;
  totalLen: number;
  minX: number;
  maxX: number;
  minZ: number;
  maxZ: number;
  maxY: number;
}

interface LineRuntime {
  plan: PlaybackPlan;
  group: THREE.Group;
  jobNodes: JobNode[];
  jobGeometry: THREE.BufferGeometry;
  stationRts: StationRt[];
  beltTexture: THREE.CanvasTexture | null;
  statusMats: Record<PartStatus, THREE.MeshStandardMaterial>;
  bounds: LineBounds;
  /** Real silhouette points (labels, fence, floor edge, pallets) used for camera fitting. */
  fitPoints: Array<[number, number, number]>;
  /** Palette materials owned by this runtime (including ones unused by the current op mix). */
  materials: THREE.Material[];
  /** Floor grid segments (cell deck + distant surround) toggled by `showGrid`. */
  grids: THREE.LineSegments[];
}

interface PartFit {
  target: THREE.Vector3;
  spanH: number;
  spanW: number;
}

type BackdropKey = 'part' | 'line';

// ---------------------------------------------------------------------------
// Scene controller
// ---------------------------------------------------------------------------

export class FabScene {
  private readonly container: HTMLElement;
  private readonly renderer: THREE.WebGLRenderer;
  private readonly scene: THREE.Scene;
  private readonly camera: THREE.PerspectiveCamera;
  private readonly controls: OrbitControls;
  private readonly callbacks: SceneCallbacks;
  private getTime: () => number;
  private readonly envRT: THREE.WebGLRenderTarget;
  /** OS-level prefers-reduced-motion; combined with the `reduceMotion` option. */
  private readonly systemReducedMotion: boolean;

  // Live options (all can be changed through the public setters).
  private theme: SceneTheme;
  private quality: RenderQuality;
  private showEdges: boolean;
  private autoRotate: boolean;
  private showGrid: boolean;
  private reduceMotion: boolean;

  private readonly hemi: THREE.HemisphereLight;
  private readonly keyLight: THREE.DirectionalLight;
  private readonly fillLight: THREE.DirectionalLight;
  private readonly rimLight: THREE.DirectionalLight;

  private readonly backdrops: Record<BackdropKey, Record<SceneTheme, THREE.CanvasTexture>>;
  private readonly studio: PartStudio;
  private readonly partStage: THREE.Group;
  private partGroup: THREE.Group | null = null;
  private partSpinner: THREE.Group | null = null;
  private partBodyMat: THREE.MeshPhysicalMaterial | null = null;
  private partEdgeMat: THREE.LineBasicMaterial | null = null;
  private partEdgeLines: THREE.LineSegments | null = null;
  private partAxisMats: Partial<Record<'x' | 'y' | 'z', THREE.LineBasicMaterial>> = {};
  private partFit: PartFit | null = null;
  private partToken = 0;

  /** Cached in-line normalised STL geometry (owned here, shared by cloning into line jobs). */
  private inlinePartGeometry: THREE.BufferGeometry | null = null;

  private line: LineRuntime | null = null;
  private autoPose: ViewPose | null = null;
  private readonly tmpLabelPos = new THREE.Vector3();

  private readonly resizeObserver: ResizeObserver | null = null;
  private width = 0;
  private height = 0;
  private currentPixelRatio = 0;
  private raf = 0;
  private disposed = false;
  private mode: ViewMode = 'part';

  // Part turntable state.
  private spinSpeed = 0;
  private interacting = false;
  private lastInteract = -1e9;
  private lastTick = 0;

  constructor(canvas: HTMLCanvasElement, container: HTMLElement, options: SceneOptions = {}) {
    this.container = container;
    this.callbacks = options.callbacks ?? {};
    this.getTime = options.getTime ?? (() => 0);
    this.theme = options.theme === 'dark' ? 'dark' : 'light';
    this.quality =
      options.renderQuality && options.renderQuality in QUALITY_PRESETS ? options.renderQuality : 'high';
    this.showEdges = options.showEdges !== false;
    this.autoRotate = options.autoRotate === true;
    this.showGrid = options.showGrid !== false;
    this.reduceMotion = options.reduceMotion === true;
    this.systemReducedMotion =
      typeof window !== 'undefined' &&
      typeof window.matchMedia === 'function' &&
      window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    this.renderer = new THREE.WebGLRenderer({
      canvas,
      antialias: true,
      alpha: false,
      powerPreference: 'high-performance',
    });
    this.renderer.toneMapping = THREE.ACESFilmicToneMapping;
    this.renderer.outputColorSpace = THREE.SRGBColorSpace;
    this.renderer.shadowMap.enabled = true;
    this.renderer.shadowMap.type = THREE.PCFShadowMap;
    this.applyPixelRatio();

    this.scene = new THREE.Scene();
    this.scene.fog = new THREE.Fog(LINE_THEME[this.theme].fogColor, 26, 95);

    // Studio-like environment for metallic reflections.
    const pmrem = new THREE.PMREMGenerator(this.renderer);
    const envScene = new RoomEnvironment();
    this.envRT = pmrem.fromScene(envScene, 0.04);
    envScene.dispose();
    pmrem.dispose();

    // Screen-space studio gradients per mode + theme (tone-mapping independent).
    this.backdrops = {
      part: {
        dark: makeBackdropTexture('part', 'dark'),
        light: makeBackdropTexture('part', 'light'),
      },
      line: {
        dark: makeBackdropTexture('line', 'dark'),
        light: makeBackdropTexture('line', 'light'),
      },
    };

    this.camera = new THREE.PerspectiveCamera(42, 1, 0.05, 700);
    this.camera.position.set(6, 5.2, 9.5);

    this.controls = new OrbitControls(this.camera, canvas);
    this.controls.enableDamping = true;
    this.controls.dampingFactor = 0.08;
    this.controls.rotateSpeed = 0.75;
    this.controls.zoomSpeed = 0.9;
    this.controls.panSpeed = 0.8;
    this.controls.target.set(0, 1.2, 0);
    this.controls.addEventListener('start', this.onControlStart);
    this.controls.addEventListener('end', this.onControlEnd);

    // Lights (colours / intensities are applied by applyLighting()).
    this.hemi = new THREE.HemisphereLight(0xbdd7ff, 0x0a1730, 0.6);
    this.scene.add(this.hemi);

    this.keyLight = new THREE.DirectionalLight(0xffffff, 2.3);
    this.keyLight.position.set(7, 11, 8);
    this.keyLight.castShadow = true;
    this.keyLight.shadow.mapSize.set(1024, 1024);
    this.keyLight.shadow.bias = -0.0004;
    this.keyLight.shadow.normalBias = 0.028;
    this.keyLight.shadow.radius = 3;
    this.scene.add(this.keyLight);
    this.scene.add(this.keyLight.target);

    this.fillLight = new THREE.DirectionalLight(0x8fc2ff, 0.5);
    this.fillLight.position.set(-9, 6, 7);
    this.scene.add(this.fillLight);
    this.scene.add(this.fillLight.target);

    this.rimLight = new THREE.DirectionalLight(0x38bdf8, 0.85);
    this.rimLight.position.set(-8, 9, -12);
    this.scene.add(this.rimLight);
    this.scene.add(this.rimLight.target);

    // Part-mode studio: floor disc + fading grid + turntable ring + shadow rig.
    const maxAniso = Math.min(8, this.renderer.capabilities.getMaxAnisotropy());
    this.studio = createPartStudio(Math.max(1, maxAniso));
    this.partStage = this.studio.group;
    this.partStage.visible = false;
    this.scene.add(this.partStage);
    // The studio is born in its dark palette; sync it to the initial option.
    this.applyPartStudioTheme();

    this.applyMode(false);
    this.resize();

    if (typeof ResizeObserver !== 'undefined') {
      this.resizeObserver = new ResizeObserver(() => this.resize());
      this.resizeObserver.observe(container);
    }
    if (typeof window !== 'undefined') {
      window.addEventListener('resize', this.onWindowResize);
    }

    this.raf = requestAnimationFrame(this.tick);
  }

  // -------------------------------------------------------------------------
  // Public API
  // -------------------------------------------------------------------------

  setMode(mode: ViewMode): void {
    if (this.disposed) return;
    this.mode = mode;
    this.applyMode(false);
  }

  /** UI theme ('light' | 'dark'); updates part studio, line cell, lights and backdrops live. */
  setTheme(theme: SceneTheme): void {
    if (this.disposed || (theme !== 'light' && theme !== 'dark') || theme === this.theme) return;
    this.theme = theme;
    this.applyPartStudioTheme();
    this.rebuildLineForTheme();
    this.applyMode(true);
  }

  /** Render quality ('low' | 'medium' | 'high' | 'ultra'); applies live without reloading the STL. */
  setRenderQuality(quality: RenderQuality): void {
    if (this.disposed || !(quality in QUALITY_PRESETS) || quality === this.quality) return;
    this.quality = quality;
    this.applyPixelRatio();
    this.applyPartMaterialLook();
    this.applyLineQuality();
    this.applyMode(true);
  }

  /** Toggle the part-preview edge outline overlay live. */
  setShowEdges(show: boolean): void {
    if (this.disposed) return;
    this.showEdges = !!show;
    this.applyPartEdgeStyle();
  }

  /** Toggle gentle part auto-rotation (still suppressed by reduceMotion). */
  setAutoRotate(enable: boolean): void {
    if (this.disposed) return;
    this.autoRotate = !!enable;
  }

  /** Toggle floor + grid decoration in both the part studio and the line cell. */
  setShowGrid(show: boolean): void {
    if (this.disposed) return;
    this.showGrid = !!show;
    this.applyPartStudioVisibility();
    if (this.line) {
      for (const grid of this.line.grids) grid.visible = this.showGrid;
    }
  }

  /** Reduce decorative motion (turntable, pulses, chevron flow, label bob). */
  setReduceMotion(reduce: boolean): void {
    if (this.disposed) return;
    this.reduceMotion = !!reduce;
  }

  /** Reset the camera to the mode's automatic fit and clear the part turntable spin. */
  resetView(): void {
    if (this.disposed) return;
    if (this.partSpinner) this.partSpinner.rotation.y = 0;
    this.spinSpeed = 0;
    const isLine = this.mode === 'line' && this.line !== null;
    const pose = isLine ? this.computeLinePose() : this.computePartPose();
    if (pose) {
      this.applyPose(pose);
    } else {
      this.camera.position.set(6, 5.2, 9.5);
      this.controls.target.set(0, 1.2, 0);
      this.controls.update();
    }
  }

  /** Lightweight runtime diagnostics (used by QA harnesses and smoke tests). */
  getStats(): Record<string, number | boolean | string> {
    const info = this.renderer.info;
    return {
      mode: this.mode === 'line' && this.line ? 'line' : 'part',
      theme: this.theme,
      quality: this.quality,
      pixelRatio: this.currentPixelRatio,
      shadowCasting: this.keyLight.castShadow,
      shadowMapSize: this.keyLight.shadow.mapSize.x,
      environment: this.scene.environment !== null,
      showEdges: this.showEdges,
      showGrid: this.showGrid,
      autoRotate: this.autoRotate,
      reduceMotion: this.reduceMotion,
      partSpin: this.partSpinner ? this.partSpinner.rotation.y : 0,
      partLoaded: this.partGroup !== null,
      lineLoaded: this.line !== null,
      geometries: info.memory.geometries,
      textures: info.memory.textures,
      programs: info.programs ? info.programs.length : 0,
      calls: info.render.calls,
      triangles: info.render.triangles,
      disposed: this.disposed,
    };
  }

  /** Load (or clear, with an empty url) the part STL. Stale loads are discarded. */
  async loadPart(url: string): Promise<void> {
    if (this.disposed) return;
    const token = ++this.partToken;
    this.disposePartGroup();
    if (!url) {
      this.applyMode(false);
      return;
    }
    try {
      const result = await loadStlGeometry(url);
      if (this.disposed || token !== this.partToken) {
        result.geometry.dispose();
        return;
      }
      this.buildPart(result);
      this.callbacks.onPartLoaded?.({
        triangles: result.triangles,
        bbox: [result.bbox.x, result.bbox.y, result.bbox.z],
      });
    } catch (err) {
      if (this.disposed || token !== this.partToken) return;
      this.callbacks.onPartError?.(err instanceof Error ? err.message : String(err));
    }
  }

  /** Cancel any in-flight part load and remove the current part. */
  clearPart(): void {
    this.partToken++;
    this.disposePartGroup();
    this.applyMode(false);
  }

  /** Replace the factory-cell geometry used by line playback. */
  setPlaybackPlan(plan: PlaybackPlan | null): void {
    if (this.disposed) return;
    if (this.line) {
      this.disposeLineRuntime(this.line);
      this.line = null;
    }
    if (plan) {
      this.line = this.buildLine(plan);
      this.scene.add(this.line.group);
    }
    this.applyMode(false);
  }

  private disposeLineRuntime(rt: LineRuntime): void {
    this.scene.remove(rt.group);
    disposeObject(rt.group);
    // Shared geometries/materials referenced by job meshes (or unused when there are no jobs).
    rt.jobGeometry.dispose();
    disposeMaterial(rt.statusMats.wip);
    disposeMaterial(rt.statusMats.ok);
    disposeMaterial(rt.statusMats.ng);
    for (const mat of rt.materials) disposeMaterial(mat);
  }

  dispose(): void {
    if (this.disposed) return;
    this.disposed = true;
    cancelAnimationFrame(this.raf);
    this.resizeObserver?.disconnect();
    if (typeof window !== 'undefined') {
      window.removeEventListener('resize', this.onWindowResize);
    }
    this.controls.removeEventListener('start', this.onControlStart);
    this.controls.removeEventListener('end', this.onControlEnd);
    this.partToken++;
    this.disposePartGroup();
    if (this.line) {
      this.disposeLineRuntime(this.line);
      this.line = null;
    }
    disposeObject(this.partStage);
    for (const key of ['part', 'line'] as const) {
      for (const th of ['dark', 'light'] as const) this.backdrops[key][th].dispose();
    }
    const shadowMap = this.keyLight.shadow.map;
    if (shadowMap) {
      shadowMap.dispose();
      this.keyLight.shadow.map = null;
    }
    this.scene.environment = null;
    this.controls.dispose();
    this.envRT.dispose();
    this.renderer.dispose();
  }

  // -------------------------------------------------------------------------
  // Options -> renderer / theme helpers
  // -------------------------------------------------------------------------

  private get reduced(): boolean {
    return this.reduceMotion || this.systemReducedMotion;
  }

  private applyPixelRatio(): void {
    const dpr = typeof window !== 'undefined' ? window.devicePixelRatio || 1 : 1;
    const next = pixelRatioForQuality(this.quality, dpr);
    if (Math.abs(next - this.currentPixelRatio) < 1e-3) return;
    this.currentPixelRatio = next;
    this.renderer.setPixelRatio(next);
    if (this.width > 0 && this.height > 0) {
      this.renderer.setSize(this.width, this.height, false);
    }
  }

  private applyPartStudioTheme(): void {
    const T = PART_THEME[this.theme];
    applyPartStudioTheme(this.studio, this.theme);
    if (this.partBodyMat) this.partBodyMat.color.setHex(T.bodyColor);
    const axis = this.partAxisMats;
    if (axis.x) axis.x.color.setHex(T.axisColors[0]);
    if (axis.y) axis.y.color.setHex(T.axisColors[1]);
    if (axis.z) axis.z.color.setHex(T.axisColors[2]);
    this.applyPartMaterialLook();
    this.applyPartEdgeStyle();
  }

  private applyPartStudioVisibility(): void {
    applyPartStudioVisibility(this.studio, this.showGrid, this.partGroup !== null);
  }

  /** PBR look of the part body for the current theme + quality (live). */
  private applyPartMaterialLook(): void {
    const mat = this.partBodyMat;
    if (!mat) return;
    const preset = QUALITY_PRESETS[this.quality];
    const T = PART_THEME[this.theme];
    mat.metalness = preset.partMetalness;
    mat.roughness = preset.partRoughness;
    mat.clearcoat = preset.partClearcoat;
    mat.clearcoatRoughness = preset.partClearcoat > 0 ? 0.32 : 0;
    mat.envMapIntensity = preset.partEnv ? T.envIntensity * preset.partEnvIntensity : 0;
  }

  private applyPartEdgeStyle(): void {
    const T = PART_THEME[this.theme];
    if (this.partEdgeMat) {
      this.partEdgeMat.color.setHex(T.edgeColor);
      this.partEdgeMat.opacity = T.edgeOpacity;
    }
    if (this.partEdgeLines) this.partEdgeLines.visible = this.showEdges;
  }

  private applyLineQuality(): void {
    const rt = this.line;
    if (!rt) return;
    const accents = QUALITY_PRESETS[this.quality].lineAccents;
    for (const st of rt.stationRts) st.accent.visible = accents;
  }

  private rebuildLineForTheme(): void {
    const rt = this.line;
    if (!rt) return;
    const plan = rt.plan;
    const wasVisible = rt.group.visible;
    this.disposeLineRuntime(rt);
    this.line = null;
    const next = this.buildLine(plan);
    this.line = next;
    this.scene.add(next.group);
    next.group.visible = wasVisible;
  }

  // -------------------------------------------------------------------------
  // Mode / camera
  // -------------------------------------------------------------------------

  private applyMode(keepCamera: boolean): void {
    const lineRt = this.line;
    const isLine = this.mode === 'line' && lineRt !== null;

    this.partStage.visible = !isLine;
    if (this.partGroup) this.partGroup.visible = !isLine;
    if (lineRt) lineRt.group.visible = isLine;
    this.applyPartStudioVisibility();

    // Backdrop + environment + exposure.
    const T = isLine ? LINE_THEME[this.theme] : PART_THEME[this.theme];
    this.scene.background = this.backdrops[isLine ? 'line' : 'part'][this.theme];
    (this.scene.fog as THREE.Fog).color.setHex(T.fogColor);
    this.renderer.toneMappingExposure = T.exposure;
    const preset = QUALITY_PRESETS[this.quality];
    if (isLine) {
      // Line metals always keep an environment so PBR steel never goes black.
      this.scene.environment = this.envRT.texture;
      this.scene.environmentIntensity = T.envIntensity * preset.lineEnvScale;
    } else {
      this.scene.environment = preset.partEnv ? this.envRT.texture : null;
      this.scene.environmentIntensity = T.envIntensity;
    }

    // Camera fit (auto pose) and orbit limits.
    const pose = isLine && lineRt ? this.computeLinePose() : this.computePartPose();
    if (pose) {
      this.configureCameraBounds(pose);
      if (!keepCamera) {
        this.camera.position.copy(pose.position);
        this.controls.target.copy(pose.target);
      }
    } else if (!keepCamera) {
      this.autoPose = null;
    }

    if (isLine) {
      this.controls.minAzimuthAngle = -Math.PI * 0.42;
      this.controls.maxAzimuthAngle = Math.PI * 0.42;
      this.controls.minPolarAngle = 0.12;
      this.controls.maxPolarAngle = Math.PI * 0.475;
    } else {
      this.controls.minAzimuthAngle = -Infinity;
      this.controls.maxAzimuthAngle = Infinity;
      this.controls.minPolarAngle = 0.05;
      this.controls.maxPolarAngle = Math.PI * 0.495;
    }

    this.applyLighting(isLine);
    this.controls.update();
  }

  private applyLighting(isLine: boolean): void {
    const T = isLine ? LINE_THEME[this.theme] : PART_THEME[this.theme];
    const preset = QUALITY_PRESETS[this.quality];
    this.hemi.color.setHex(T.hemiSky);
    this.hemi.groundColor.setHex(T.hemiGround);
    this.hemi.intensity = T.hemiIntensity;
    this.keyLight.color.setHex(T.keyColor);
    this.keyLight.intensity = T.keyIntensity;
    this.fillLight.color.setHex(T.fillColor);
    this.fillLight.intensity = T.fillIntensity;
    this.rimLight.color.setHex(T.rimColor);
    this.rimLight.intensity = T.rimIntensity;

    const shadowCam = this.keyLight.shadow.camera;
    let shadowSize: number;
    if (isLine && this.line) {
      const { centerX, totalLen } = this.line.bounds;
      const halfW = totalLen / 2 + 4;
      this.keyLight.position.set(centerX - 7, 27, 16);
      this.keyLight.target.position.set(centerX, 0.8, 0.2);
      this.fillLight.position.set(centerX - 16, 9, 12);
      this.fillLight.target.position.set(centerX, 0.8, 0.2);
      this.rimLight.position.set(centerX - 12, 11, -14);
      this.rimLight.target.position.set(centerX, 1.0, 0);
      shadowCam.left = -halfW;
      shadowCam.right = halfW;
      shadowCam.top = 16;
      shadowCam.bottom = -16;
      shadowCam.near = 1;
      shadowCam.far = 100;
      shadowSize = preset.lineShadowSize;
    } else {
      this.keyLight.position.set(6.4, 10, 7.6);
      this.keyLight.target.position.set(0, 0.55, 0);
      this.fillLight.position.set(-8, 5.5, 6.2);
      this.fillLight.target.position.set(0, 0.6, 0);
      this.rimLight.position.set(-6.2, 7.4, -9);
      this.rimLight.target.position.set(0, 0.8, 0);
      shadowCam.left = -6.8;
      shadowCam.right = 6.8;
      shadowCam.top = 6.8;
      shadowCam.bottom = -6.8;
      shadowCam.near = 0.5;
      shadowCam.far = 34;
      shadowSize = preset.partShadowSize;
    }
    shadowCam.updateProjectionMatrix();
    this.keyLight.shadow.radius = T.shadowRadius;
    this.keyLight.shadow.bias = -0.0004;
    this.keyLight.shadow.normalBias = isLine ? 0.03 : 0.026;

    const shadowOn = shadowSize > 0;
    if (this.keyLight.castShadow !== shadowOn) {
      this.keyLight.castShadow = shadowOn;
    }
    if (shadowOn && this.keyLight.shadow.mapSize.x !== shadowSize) {
      this.keyLight.shadow.mapSize.set(shadowSize, shadowSize);
      const oldMap = this.keyLight.shadow.map;
      if (oldMap) {
        oldMap.dispose();
        this.keyLight.shadow.map = null;
      }
    }
  }

  private configureCameraBounds(pose: ViewPose): void {
    const fog = this.scene.fog as THREE.Fog;
    const dist = pose.position.distanceTo(pose.target);
    fog.near = dist * 1.12;
    fog.far = dist * 2.9 + 40;
    this.controls.minDistance = Math.max(2, dist * 0.22);
    this.controls.maxDistance = Math.max(40, dist * 2.6);
    this.autoPose = {
      position: pose.position.clone(),
      target: pose.target.clone(),
    };
  }

  private applyPose(pose: ViewPose): void {
    this.camera.position.copy(pose.position);
    this.controls.target.copy(pose.target);
    this.configureCameraBounds(pose);
    this.controls.update();
  }

  private onControlStart = (): void => {
    this.interacting = true;
    this.lastInteract = performance.now();
  };

  private onControlEnd = (): void => {
    this.interacting = false;
    this.lastInteract = performance.now();
  };

  private onWindowResize = (): void => {
    if (this.disposed) return;
    this.applyPixelRatio();
    this.resize();
  };

  private computePartPose(): ViewPose | null {
    const fit = this.partFit;
    if (!fit) return null;
    const vFov = THREE.MathUtils.degToRad(this.camera.fov);
    const aspect = Math.max(this.camera.aspect, 0.35);
    const tanV = Math.tan(vFov / 2);
    const tanH = tanV * aspect;
    const distH = fit.spanH / 2 / tanV;
    const distW = fit.spanW / 2 / tanH;
    const dist = Math.max(distH, distW) * 1.5 + 1.1;
    const dir = new THREE.Vector3(0.6, 0.5, 0.86).normalize();
    return {
      position: fit.target.clone().addScaledVector(dir, dist),
      target: fit.target.clone(),
    };
  }

  /** Tight perspective fit of the whole cell bounding box for a 3/4 front view. */
  private computeLinePose(): ViewPose | null {
    const rt = this.line;
    if (!rt) return null;
    const b = rt.bounds;
    const vFov = THREE.MathUtils.degToRad(this.camera.fov);
    const aspect = Math.max(this.camera.aspect, 0.35);
    const tanV = Math.tan(vFov / 2);
    const tanH = tanV * aspect;

    const target = new THREE.Vector3(b.centerX, 2.02, (b.minZ + b.maxZ) / 2);
    const dir = new THREE.Vector3(0.06, 0.56, 0.826).normalize();
    const f = dir.clone().negate();
    const right = new THREE.Vector3().crossVectors(f, new THREE.Vector3(0, 1, 0)).normalize();
    const up = new THREE.Vector3().crossVectors(right, f).normalize();

    const mx = 0.978;
    const my = 0.94;
    let dist = 4;
    const corner = new THREE.Vector3();
    const rel = new THREE.Vector3();
    const consider = (x: number, y: number, z: number) => {
      corner.set(x, y, z);
      rel.copy(corner).sub(target);
      const rf = rel.dot(f);
      dist = Math.max(
        dist,
        Math.abs(rel.dot(right)) / (mx * tanH) - rf,
        Math.abs(rel.dot(up)) / (my * tanV) - rf,
      );
    };
    if (rt.fitPoints.length > 0) {
      for (const [x, y, z] of rt.fitPoints) consider(x, y, z);
    } else {
      for (const x of [b.minX, b.maxX]) {
        for (const y of [0, b.maxY]) {
          for (const z of [b.minZ, b.maxZ]) consider(x, y, z);
        }
      }
    }
    return {
      position: target.clone().addScaledVector(dir, dist),
      target,
    };
  }

  // -------------------------------------------------------------------------
  // Part mode
  // -------------------------------------------------------------------------

  private disposePartGroup(): void {
    if (this.partGroup) {
      this.scene.remove(this.partGroup);
      disposeObject(this.partGroup);
      this.partGroup = null;
    }
    this.partSpinner = null;
    this.partBodyMat = null;
    this.partEdgeMat = null;
    this.partEdgeLines = null;
    this.partAxisMats = {};
    this.partFit = null;
    this.spinSpeed = 0;
    this.applyPartStudioVisibility();
    if (this.inlinePartGeometry) {
      this.inlinePartGeometry.dispose();
      this.inlinePartGeometry = null;
      this.refreshLineJobGeometry();
    }
  }

  private buildPart(result: StlLoadResult): void {
    const geometry = result.geometry;
    geometry.computeBoundingBox();
    const firstBox = geometry.boundingBox ?? new THREE.Box3();
    const center = firstBox.getCenter(new THREE.Vector3());
    geometry.translate(-center.x, -center.y, -center.z);
    geometry.computeBoundingBox();

    const mmSize = new THREE.Vector3();
    (geometry.boundingBox ?? new THREE.Box3()).getSize(mmSize);
    const maxDim = Math.max(mmSize.x, mmSize.y, mmSize.z, 1e-6);
    const scale = PART_TARGET_SIZE / maxDim;
    geometry.scale(scale, scale, scale);
    // CAD is Z-up; rotate so Z becomes height (three.js Y-up).
    geometry.rotateX(-Math.PI / 2);
    geometry.computeBoundingBox();
    const rotatedBox = geometry.boundingBox ?? new THREE.Box3();
    geometry.translate(0, -rotatedBox.min.y, 0);
    geometry.computeBoundingBox();
    geometry.computeBoundingSphere();

    // Raw STL soup has flat per-face normals; smooth across shallow creases
    // (bores, fillets, cylinders) while keeping machined edges hard.
    smoothCreaseNormals(geometry, 36);

    const box = geometry.boundingBox ?? new THREE.Box3();
    const size = new THREE.Vector3();
    box.getSize(size);

    // Cache a small normalised copy for in-line playback jobs.
    const inline = normaliseInlineGeometry(geometry);
    this.inlinePartGeometry?.dispose();
    this.inlinePartGeometry = inline;
    this.refreshLineJobGeometry();

    const group = new THREE.Group();
    group.name = 'part';

    // Rotating assembly: mesh + edge overlay spin together around Y.
    const spinner = new THREE.Group();
    spinner.name = 'part-spinner';
    group.add(spinner);

    const T = PART_THEME[this.theme];
    const bodyMat = new THREE.MeshPhysicalMaterial({
      color: T.bodyColor,
      metalness: 0.38,
      roughness: 0.3,
      clearcoat: 0.24,
      clearcoatRoughness: 0.32,
      envMapIntensity: T.envIntensity,
      // Push the solid back a hair so the edge overlay never z-fights.
      polygonOffset: true,
      polygonOffsetFactor: 1,
      polygonOffsetUnits: 1,
    });
    const mesh = new THREE.Mesh(geometry, bodyMat);
    mesh.castShadow = true;
    mesh.receiveShadow = true;
    spinner.add(mesh);

    // Crisp feature edges for a machined look (skipped for extremely dense meshes).
    let edgeMat: THREE.LineBasicMaterial | null = null;
    let edgeLines: THREE.LineSegments | null = null;
    if (result.triangles > 0 && result.triangles <= 160000) {
      const edges = new THREE.EdgesGeometry(geometry, 26);
      edgeMat = new THREE.LineBasicMaterial({
        color: T.edgeColor,
        transparent: true,
        opacity: T.edgeOpacity,
        depthWrite: false,
        toneMapped: false,
      });
      edgeLines = new THREE.LineSegments(edges, edgeMat);
      edgeLines.renderOrder = 2;
      edgeLines.visible = this.showEdges;
      spinner.add(edgeLines);
    }

    // --- Dimension markers: CAD X (red), CAD Y (green), CAD Z (blue) ------
    // Kept outside the spinner so annotations stay put while the part rotates.
    const bbox = result.bbox;
    const ox = box.max.x + 0.34;
    const oz = box.max.z + 0.34;
    const yLine = 0.025;
    const axisMats: Partial<Record<'x' | 'y' | 'z', THREE.LineBasicMaterial>> = {};
    const addAxis = (kind: 'x' | 'y' | 'z', a: THREE.Vector3, b: THREE.Vector3) => {
      const g = new THREE.BufferGeometry().setFromPoints([a, b]);
      const m = new THREE.LineBasicMaterial({
        color: T.axisColors[kind === 'x' ? 0 : kind === 'y' ? 1 : 2],
        transparent: true,
        opacity: 0.95,
        toneMapped: false,
      });
      axisMats[kind] = m;
      group.add(new THREE.Line(g, m));
    };
    // X axis (along world +X, CAD X)
    addAxis('x', new THREE.Vector3(ox, yLine, oz), new THREE.Vector3(box.min.x - 0.25, yLine, oz));
    // CAD Y axis (maps to world -Z)
    addAxis('y', new THREE.Vector3(ox, yLine, oz), new THREE.Vector3(ox, yLine, box.min.z - 0.25));
    // CAD Z axis (height, world +Y)
    addAxis('z', new THREE.Vector3(ox, 0.0, oz), new THREE.Vector3(ox, box.max.y + 0.3, oz));

    // Dark glass dimension chips stay readable on both studio themes.
    const lx = makeDimLabel(`X ${bbox.x.toFixed(1)} mm`, '#fca5a5');
    lx.position.set(box.min.x + 0.35, 0.25, oz + 0.62);
    group.add(lx);

    const ly = makeDimLabel(`Y ${bbox.y.toFixed(1)} mm`, '#86efac');
    ly.position.set(ox + 0.64, 0.25, -0.15);
    group.add(ly);

    const lz = makeDimLabel(`Z ${bbox.z.toFixed(1)} mm`, '#93c5fd');
    lz.position.set(ox + 0.62, Math.max(box.max.y * 0.6, 0.3) + 0.2, oz - 0.5);
    group.add(lz);

    this.partGroup = group;
    this.partSpinner = spinner;
    this.partBodyMat = bodyMat;
    this.partEdgeMat = edgeMat;
    this.partEdgeLines = edgeLines;
    this.partAxisMats = axisMats;
    this.spinSpeed = 0;

    // Contact-shadow blob sized to the part footprint.
    this.studio.blob.scale.set(size.x * 1.5 + 0.9, size.z * 1.5 + 0.9, 1);

    this.applyPartMaterialLook();
    this.applyPartEdgeStyle();
    this.applyPartStudioVisibility();

    group.visible = this.mode !== 'line' || this.line === null;
    this.scene.add(group);

    this.partFit = {
      target: new THREE.Vector3(0, Math.max(size.y * 0.42, 0.35), 0),
      spanH: size.y + 1.5,
      spanW: Math.max(size.x, size.z, 3.2) * 1.12 + 2.1,
    };

    if (this.mode === 'part') {
      const pose = this.computePartPose();
      if (pose) this.applyPose(pose);
    }
  }

  /** Re-point every active line job at the newest inline STL (or fallback blank). */
  private refreshLineJobGeometry(): void {
    const rt = this.line;
    if (!rt) return;
    const next = this.inlinePartGeometry
      ? this.inlinePartGeometry.clone()
      : makeBlankGeometry();
    const old = rt.jobGeometry;
    rt.jobGeometry = next;
    for (const node of rt.jobNodes) {
      node.mesh.geometry = next;
    }
    old.dispose();
  }

  // -------------------------------------------------------------------------
  // Line mode
  // -------------------------------------------------------------------------

  private buildLine(plan: PlaybackPlan): LineRuntime {
    const L = PLAYBACK_LAYOUT;
    const group = new THREE.Group();
    group.name = 'line';

    const n = plan.stations.length;
    const hasStations = n > 0;
    const firstX = hasStations ? plan.stations[0].x : 0;
    const lastX = hasStations ? plan.stations[n - 1].x : 0;
    const finishX = hasStations ? plan.finishCenter.x : 0;

    const statusMats: Record<PartStatus, THREE.MeshStandardMaterial> = {
      wip: new THREE.MeshStandardMaterial({
        color: 0x5ba9d2,
        metalness: 0.74,
        roughness: 0.27,
        emissive: 0x0a3048,
        emissiveIntensity: 0.3,
      }),
      ok: new THREE.MeshStandardMaterial({
        color: 0x27c79a,
        metalness: 0.56,
        roughness: 0.28,
        emissive: 0x0a5140,
        emissiveIntensity: 0.55,
      }),
      ng: new THREE.MeshStandardMaterial({
        color: 0xf24d45,
        metalness: 0.4,
        roughness: 0.32,
        emissive: 0x7e1713,
        emissiveIntensity: 0.95,
      }),
    };

    const LT = LINE_THEME[this.theme];
    const M = makeLineMaterials(this.theme);
    const ownedMaterials = Object.values(M).filter(
      (v) => (v as THREE.Material).isMaterial === true,
    ) as THREE.Material[];
    const glowTex = M.glowTex;
    const brandCache = new Map<string, THREE.MeshStandardMaterial>();
    const ctx: MachineCtx = {
      brand: (model: string) => {
        let mat = brandCache.get(model);
        if (!mat) {
          mat = makeBrandPlateMaterial('AIFAB', model);
          brandCache.set(model, mat);
        }
        return mat;
      },
      screen: M.screen,
    };

    const jobGeometry = this.inlinePartGeometry ? this.inlinePartGeometry.clone() : makeBlankGeometry();

    // --- Empty-cell guard ---------------------------------------------------
    if (!hasStations) {
      const cellW = 40;
      const cellD = 9.7;
      const cellCz = 0.1;
      const outerFloor = new THREE.Mesh(new THREE.PlaneGeometry(170, 150), M.floor);
      outerFloor.rotation.x = -Math.PI / 2;
      outerFloor.position.set(0, -0.075, -25);
      outerFloor.receiveShadow = true;
      group.add(outerFloor);
      const deck = new THREE.Mesh(new THREE.BoxGeometry(cellW, 0.08, cellD), M.deck);
      deck.position.set(0, -0.04, cellCz);
      deck.receiveShadow = true;
      group.add(deck);
      const cellGrid = this.makeGridLines(-cellW / 2, cellW / 2, cellCz - cellD / 2, cellCz + cellD / 2, 2, 0.006, LT.gridColor, LT.gridOpacity);
      const farGrid = this.makeGridLines(-60, 60, -70, 24, 4, -0.068, LT.farGridColor, LT.farGridOpacity);
      cellGrid.visible = this.showGrid;
      farGrid.visible = this.showGrid;
      group.add(cellGrid, farGrid);
      const pool = new THREE.Mesh(new THREE.PlaneGeometry(cellW * 0.92, 14), M.lightPool);
      pool.rotation.x = -Math.PI / 2;
      pool.position.set(0, 0.011, 0.2);
      pool.renderOrder = 1;
      group.add(pool);
      return {
        plan,
        group,
        jobNodes: [],
        jobGeometry,
        stationRts: [],
        beltTexture: null,
        statusMats,
        bounds: { centerX: 0, totalLen: 28, minX: -14.6, maxX: 14.6, minZ: -4.62, maxZ: 4.92, maxY: LABEL_Y + (LABEL_MAX_WORLD * LABEL_ASPECT) / 2 + 0.06 },
        fitPoints: [],
        materials: ownedMaterials,
        grids: [cellGrid, farGrid],
      };
    }

    // --- Cell extents / layout --------------------------------------------
    const beltStartX = firstX - L.beltStartPad;
    const beltEndX = lastX + L.beltEndPad;
    const beltLen = Math.max(8, beltEndX - beltStartX);
    const beltCenterX = (beltStartX + beltEndX) / 2;

    const F = L.finished;
    const palletW = F.gapX + L.part.w + 0.5;
    const palletD = (F.rows - 1) * F.gapZ + L.part.d + 0.65;

    const rawW = 1.08;
    const rawD = 1.72;
    const rawCenterX = beltStartX - 1.38;
    const rawCenterZ = 0;

    const leftExtent = Math.min(rawCenterX - rawW / 2 - 0.3, beltStartX - 2.15);
    const cabW = 0.92;
    const cabD = 0.62;
    const cabX = finishX + palletW / 2 + 0.95;
    const cabZ = -0.15;
    const rightExtent = Math.max(beltEndX + 1.8, finishX + palletW / 2 + 1.68, cabX + cabW / 2 + 0.28);
    const totalLen = rightExtent - leftExtent;
    const centerX = (leftExtent + rightExtent) / 2;

    const fenceBackZ = -4.35;
    const cellMinX = leftExtent - 0.45;
    const cellMaxX = rightExtent + 0.45;
    const cellMinZ = -4.75;
    const cellMaxZ = 4.95;
    const cellCz = (cellMinZ + cellMaxZ) / 2;
    const cellW = cellMaxX - cellMinX;
    const cellD = cellMaxZ - cellMinZ;
    const fenceLeft = leftExtent + 0.12;
    const fenceRight = rightExtent - 0.12;

    // --- Floor, deck, grid, light pool -------------------------------------
    const outerFloor = new THREE.Mesh(new THREE.PlaneGeometry(cellW + 110, 150), M.floor);
    outerFloor.rotation.x = -Math.PI / 2;
    outerFloor.position.set(centerX, -0.075, -25);
    outerFloor.receiveShadow = true;
    group.add(outerFloor);

    const deck = new THREE.Mesh(new THREE.BoxGeometry(cellW, 0.08, cellD), M.deck);
    deck.position.set(centerX, -0.04, cellCz);
    deck.receiveShadow = true;
    group.add(deck);

    const deckGrid = this.makeGridLines(cellMinX, cellMaxX, cellMinZ, cellMaxZ, 2, 0.006, LT.gridColor, LT.gridOpacity);
    const farGrid = this.makeGridLines(centerX - 58, centerX + 58, -75, 26, 4, -0.068, LT.farGridColor, LT.farGridOpacity);
    deckGrid.visible = this.showGrid;
    farGrid.visible = this.showGrid;
    group.add(deckGrid, farGrid);

    const pool = new THREE.Mesh(new THREE.PlaneGeometry(cellW * 0.92, 14.5), M.lightPool);
    pool.rotation.x = -Math.PI / 2;
    pool.position.set(centerX, 0.011, 0.15);
    pool.renderOrder = 1;
    group.add(pool);

    // --- Environment kit ----------------------------------------------------
    const env = new Kit();

    // Perimeter safety fence (back + both ends, open front).
    this.addFenceRun(env, M, fenceLeft, fenceBackZ, fenceRight, fenceBackZ, 1.95);
    this.addFenceRun(env, M, fenceLeft, fenceBackZ, fenceLeft, 1.85, 1.95);
    this.addFenceRun(env, M, fenceRight, fenceBackZ, fenceRight, 1.85, 1.95);
    // Yellow floor safety markings: front edge + finished pallet zone.
    const markW = cellW - 1.3;
    env.box(markW, 0.012, 0.045, M.floorMark, centerX, 0.012, 4.5);
    addHazardPlane(env, M.hazard, markW, 0.17, centerX, 0.014, 4.72, -Math.PI / 2, 0, 0, 4.4);
    const pLineX = palletW / 2 + 0.27;
    const pLineZ = palletD / 2 + 0.27;
    env.box(palletW + 0.62, 0.012, 0.06, M.floorMark, finishX, 0.012, pLineZ);
    env.box(palletW + 0.62, 0.012, 0.06, M.floorMark, finishX, 0.012, -pLineZ);
    env.box(0.06, 0.012, palletD + 0.6, M.floorMark, finishX - pLineX, 0.012, 0);
    env.box(0.06, 0.012, palletD + 0.6, M.floorMark, finishX + pLineX, 0.012, 0);

    // Raw-material pallet + billets at the line start.
    this.addWoodPallet(env, M, rawCenterX, rawCenterZ, rawW, rawD, L.finishBaseY);
    for (const layer of [0, 1]) {
      for (const z of [-0.42, 0.42]) {
        env.add(
          makeRawBlankGeometry(),
          M.rawBlank,
          rawCenterX,
          L.finishBaseY + 0.17 + layer * 0.34,
          z,
          0,
          layer * 0.7,
          0,
        );
      }
    }
    // Loading chute (raw pallet -> belt start).
    this.addChute(
      env,
      M,
      rawCenterX + rawW / 2 - 0.02,
      0.71,
      beltStartX + 0.12,
      1.02,
      1.24,
      [0.3, 0.72],
    );

    // Finished-goods pallet (wooden) + exit chute from belt end.
    this.addWoodPallet(env, M, finishX, 0, palletW, palletD, L.finishBaseY);
    env.box(palletW, 0.028, 0.04, M.teal, finishX, 0.16, palletD / 2 + 0.02);
    env.box(palletW, 0.028, 0.04, M.teal, finishX, 0.16, -palletD / 2 - 0.02);
    const palletLeft = finishX - palletW / 2;
    if (palletLeft - beltEndX > 0.35) {
      this.addChute(env, M, beltEndX + 0.02, 1.0, palletLeft - 0.02, 0.202, 1.24, [0.5]);
    }

    // Raw / finished zone labels.
    const rawLabel = makeZoneLabel('原料区', '#fbbf24');
    rawLabel.position.set(rawCenterX, 2.0, rawCenterZ + 0.15);
    group.add(rawLabel);
    const finishLabel = makeZoneLabel('成品区', '#2dd4bf');
    finishLabel.position.set(finishX, 3.05, 0.1);
    group.add(finishLabel);

    // NG bin between conveyor end and pallet.
    const binX = beltEndX + 0.55;
    const binZ = 2.25;
    const binRedMat = new THREE.MeshStandardMaterial({
      color: 0xc23630,
      roughness: 0.58,
      metalness: 0.14,
      side: THREE.DoubleSide,
    });
    env.rbox(0.68, 0.05, 0.68, 0.02, M.steelDark, binX, 0.055, binZ);
    env.add(new THREE.CylinderGeometry(0.55, 0.38, 0.72, 4, 1, true), binRedMat, binX, 0.41, binZ, 0, Math.PI / 4, 0);
    env.box(0.78, 0.045, 0.055, M.binRim, binX, 0.775, binZ + 0.365);
    env.box(0.78, 0.045, 0.055, M.binRim, binX, 0.775, binZ - 0.365);
    env.box(0.055, 0.045, 0.78, M.binRim, binX + 0.365, 0.775, binZ);
    env.box(0.055, 0.045, 0.78, M.binRim, binX - 0.365, 0.775, binZ);
    const binLabel = makeBinLabelMaterial();
    env.add(new THREE.PlaneGeometry(0.42, 0.25), binLabel, binX, 0.43, binZ + 0.33);

    // Control cabinet at the far end.
    env.rbox(cabW + 0.06, 0.08, cabD + 0.06, 0.02, M.steelDark, cabX, 0.05, cabZ);
    env.rbox(cabW, 1.92, cabD, 0.045, M.bodyBore, cabX, 1.06, cabZ);
    env.rbox(cabW + 0.06, 0.06, cabD + 0.06, 0.02, M.galv, cabX, 2.04, cabZ);
    const cabFront = cabZ + cabD / 2;
    env.box(cabW - 0.12, 1.56, 0.022, M.steelDark, cabX, 1.1, cabFront + 0.002);
    env.rbox(cabW - 0.2, 1.44, 0.032, 0.025, M.bodyBore, cabX, 1.1, cabFront + 0.018);
    env.box(0.035, 0.3, 0.03, M.aluminum, cabX + cabW / 2 - 0.14, 1.15, cabFront + 0.045);
    env.add(new THREE.PlaneGeometry(0.34, 0.21), M.screen, cabX, 1.6, cabFront + 0.038);
    env.box(0.38, 0.25, 0.02, M.gunmetal, cabX, 1.6, cabFront + 0.03);
    env.cyl(0.032, 0.032, 0.025, 12, M.teal, cabX - 0.11, 1.39, cabFront + 0.045, Math.PI / 2, 0, 0);
    env.cyl(0.032, 0.032, 0.025, 12, M.yellow, cabX, 1.39, cabFront + 0.045, Math.PI / 2, 0, 0);
    env.cyl(0.032, 0.032, 0.025, 12, M.safetyRed, cabX + 0.11, 1.39, cabFront + 0.045, Math.PI / 2, 0, 0);
    addVentGrille(env, M, cabX, 0.62, cabFront + 0.04, 0.5, 5, 0.028, 0.044);
    env.cyl(0.085, 0.085, 0.055, 16, M.steelDark, cabX, 2.095, cabZ);
    env.cyl(0.06, 0.06, 0.12, 14, M.beaconGreen, cabX, 2.18, cabZ);
    addBrandPlate(env, ctx.brand('CC-24'), cabX, 1.93, cabFront + 0.04, 0.38, 0.085);
    addHazardPlane(env, M.hazard, cabW - 0.1, 0.07, cabX, 0.12, cabFront + 0.004);
    // Conduit up to the fence height.
    env.cyl(0.03, 0.03, 1.9, 8, M.steelDark, cabX - cabW / 2 + 0.08, 1.0, cabZ - cabD / 2 - 0.03);

    // Reject tray benches with red NG trays for every station.
    const R = L.reject;
    const trayW = (R.cols - 1) * R.gapX + L.part.w + 0.66;
    const trayD = (R.rows - 1) * R.gapZ + L.part.d + 0.7;
    const trayCenterZ = R.z + ((R.rows - 1) * R.gapZ) / 2;
    const tableTop = 0.62;
    for (const st of plan.stations) {
      // Steel bench deck + legs (dark deck so the red trays read clearly).
      env.rbox(trayW, 0.06, trayD, 0.025, M.steelDark, st.x, tableTop - 0.03, trayCenterZ);
      env.box(trayW + 0.02, 0.03, 0.05, M.galv, st.x, tableTop - 0.01, trayCenterZ + trayD / 2 - 0.02);
      env.box(trayW + 0.02, 0.03, 0.05, M.galv, st.x, tableTop - 0.01, trayCenterZ - trayD / 2 + 0.02);
      for (const fx of [-1, 1]) {
        for (const fz of [-1, 1]) {
          const lx = st.x + fx * (trayW / 2 - 0.17);
          const lz = trayCenterZ + fz * (trayD / 2 - 0.15);
          env.rbox(0.09, tableTop - 0.09, 0.09, 0.02, M.steelDark, lx, (tableTop - 0.09) / 2, lz);
          env.rbox(0.19, 0.035, 0.19, 0.015, M.gunmetal, lx, 0.04, lz);
        }
        env.box(0.055, 0.055, trayD - 0.38, M.steelDark, st.x + fx * (trayW / 2 - 0.17), 0.2, trayCenterZ);
      }
      env.box(trayW - 0.4, 0.055, 0.055, M.steelDark, st.x, 0.2, trayCenterZ);
      // Six red NG trays (3 x 2).
      for (let row = 0; row < R.rows; row++) {
        for (let col = 0; col < R.cols; col++) {
          const bx = st.x + (col - (R.cols - 1) / 2) * R.gapX;
          const bz = R.z + row * R.gapZ;
          const bw = R.gapX - 0.18;
          const bd = R.gapZ - 0.18;
          // Solid lower body top = R.topY (job support plane).
          const bodyBottom = tableTop;
          env.box(bw, R.topY - bodyBottom, bd, M.binRed, bx, (R.topY + bodyBottom) / 2, bz);
          // Raised rim walls around the tray top.
          const rimH = 0.075;
          const rimT = 0.055;
          const rimY = R.topY + rimH / 2;
          env.box(bw, rimH, rimT, M.binRim, bx, rimY, bz + bd / 2 - rimT / 2);
          env.box(bw, rimH, rimT, M.binRim, bx, rimY, bz - bd / 2 + rimT / 2);
          env.box(rimT, rimH, bd - rimT * 2, M.binRim, bx - bw / 2 + rimT / 2, rimY, bz);
          env.box(rimT, rimH, bd - rimT * 2, M.binRim, bx + bw / 2 - rimT / 2, rimY, bz);
        }
      }
    }

    env.build(group, true, true);

    // --- Conveyor (static frame merged, belt surface animated) ---------------
    const conv = new Kit();
    conv.rbox(beltLen, 0.18, 1.88, 0.03, M.steelDark, beltCenterX, L.beltTopY - 0.11, 0);
    for (const s of [-1, 1]) {
      const zRail = s * 1.018;
      conv.box(beltLen, 0.19, 0.095, M.steelDark, beltCenterX, L.beltTopY - 0.1, zRail);
      conv.box(beltLen + 0.16, 0.045, 0.13, M.galv, beltCenterX, L.beltTopY + 0.055, zRail);
      conv.box(beltLen + 0.16, 0.03, 0.025, M.steel, beltCenterX, L.beltTopY - 0.035, s * 1.07);
      // Rail bolts.
      for (let bx = beltStartX + 0.55; bx < beltEndX - 0.3; bx += 1.28) {
        conv.cyl(0.028, 0.028, 0.022, 8, M.steel, bx, L.beltTopY + 0.008, s * 1.086, Math.PI / 2, 0, 0);
      }
    }
    // Legs, feet, cross-braces and longitudinal beam.
    conv.box(beltLen - 0.2, 0.095, 0.1, M.steelDark, beltCenterX, 0.73, 0);
    const legXs: number[] = [];
    for (let lx = beltStartX + 1.15; lx <= beltEndX - 0.85; lx += 2.5) legXs.push(lx);
    if (!legXs.some((v) => Math.abs(v - beltEndX) < 1.2)) legXs.push(beltEndX - 1.25);
    for (const lx of legXs) {
      for (const s of [-1, 1]) {
        conv.box(0.09, 0.78, 0.09, M.steelDark, lx, 0.425, s * 0.8);
        conv.rbox(0.24, 0.035, 0.24, 0.015, M.galv, lx, 0.0175, s * 0.8);
        conv.cyl(0.035, 0.035, 0.04, 8, M.steel, lx, 0.055, s * 0.8);
      }
      conv.box(0.06, 0.07, 1.56, M.steelDark, lx, 0.34, 0);
    }
    // End rollers + bearing caps.
    for (const ex of [beltStartX - 0.015, beltEndX + 0.015]) {
      conv.cyl(0.105, 0.105, 2.14, 20, M.steel, ex, L.beltTopY - 0.09, 0, Math.PI / 2, 0, 0);
      for (const s of [-1, 1]) {
        conv.cyl(0.078, 0.078, 0.055, 16, M.galv, ex, L.beltTopY - 0.09, s * 1.075, Math.PI / 2, 0, 0);
        conv.cyl(0.036, 0.036, 0.03, 6, M.steelDark, ex, L.beltTopY - 0.09, s * 1.11, Math.PI / 2, 0, 0);
      }
    }
    conv.build(group, true, true);

    // Belt surface.
    const beltTexture = makeBeltTexture();
    beltTexture.repeat.set(beltLen / 2.0, 1);
    const beltTopMat = new THREE.MeshStandardMaterial({
      map: beltTexture,
      roughness: 0.58,
      metalness: 0.32,
      envMapIntensity: 0.7,
    });
    const beltTop = new THREE.Mesh(new THREE.PlaneGeometry(beltLen, 1.92), beltTopMat);
    beltTop.rotation.x = -Math.PI / 2;
    beltTop.position.set(beltCenterX, L.beltTopY + 0.01, 0);
    beltTop.receiveShadow = true;
    group.add(beltTop);

    // Subtle emissive belt edge guides.
    const edgeMat = new THREE.MeshStandardMaterial({
      color: 0x3d7fa6,
      roughness: 0.4,
      metalness: 0.3,
      emissive: 0x2a7aa8,
      emissiveIntensity: 0.75,
    });
    for (const s of [-1, 1]) {
      const edge = new THREE.Mesh(new THREE.BoxGeometry(beltLen - 0.12, 0.014, 0.026), edgeMat);
      edge.position.set(beltCenterX, L.beltTopY + 0.02, s * 0.938);
      edge.receiveShadow = false;
      edge.castShadow = false;
      group.add(edge);
    }

    // --- Stations -----------------------------------------------------------
    const stationRts: StationRt[] = [];
    const tierGeo = new THREE.CylinderGeometry(0.108, 0.108, 0.132, 18);
    const TOWER_GREEN_Y = 0.425;
    const TOWER_AMBER_Y = 0.565;
    const TOWER_RED_Y = 0.705;

    for (const st of plan.stations) {
      const sg = new THREE.Group();
      sg.position.set(st.x, 0, 0);
      group.add(sg);

      const accentMat = new THREE.MeshStandardMaterial({
        color: 0x102334,
        roughness: 0.35,
        metalness: 0.3,
        emissive: 0x38bdf8,
        emissiveIntensity: 0.4,
      });
      const glowMat = new THREE.MeshBasicMaterial({
        color: 0x38bdf8,
        transparent: true,
        opacity: 0.08,
        blending: THREE.AdditiveBlending,
        depthWrite: false,
        toneMapped: false,
        side: THREE.DoubleSide,
      });
      const dyn: MachineDyn = { accentMat, glowMat };
      const K = new Kit();
      const kind = opKindOf(st.op);
      let meta: MachineMeta;
      switch (kind) {
        case 'mill':
          meta = buildMillMachine(K, M, ctx, dyn);
          break;
        case 'turn':
          meta = buildTurnMachine(K, M, ctx, dyn);
          break;
        case 'drill':
          meta = buildDrillMachine(K, M, ctx, dyn);
          break;
        case 'deburr':
          meta = buildDeburrMachine(K, M, ctx, dyn);
          break;
        case 'inspect':
          meta = buildInspectMachine(K, M, ctx, dyn);
          break;
        case 'bore':
          meta = buildBoreMachine(K, M, ctx, dyn);
          break;
        case 'saw':
          meta = buildSawMachine(K, M, ctx, dyn);
          break;
        default:
          meta = buildGenericMachine(K, M, ctx, dyn);
          break;
      }

      // Stack-light pole + dark core (static).
      const tw = meta.tower;
      K.cyl(0.11, 0.13, 0.055, 16, M.steelDark, tw.x, tw.y + 0.0275, tw.z);
      K.cyl(0.032, 0.04, 0.3, 10, M.galv, tw.x, tw.y + 0.2, tw.z);
      K.cyl(0.056, 0.056, 0.48, 10, M.gunmetal, tw.x, tw.y + 0.56, tw.z);
      K.cyl(0.092, 0.1, 0.03, 14, M.gunmetal, tw.x, tw.y + 0.495, tw.z);
      K.cyl(0.092, 0.1, 0.03, 14, M.gunmetal, tw.x, tw.y + 0.635, tw.z);
      K.cyl(0.085, 0.095, 0.035, 14, M.gunmetal, tw.x, tw.y + 0.785, tw.z);

      K.build(sg, true, true);

      // Dynamic stack-light tiers.
      const mkTier = (offHex: number) =>
        new THREE.MeshStandardMaterial({
          color: offHex,
          emissive: offHex,
          emissiveIntensity: 0.3,
          roughness: 0.28,
          metalness: 0.15,
        });
      const greenMat = mkTier(OFF_GREEN);
      const amberMat = mkTier(OFF_AMBER);
      const redMat = mkTier(OFF_RED);
      const greenMesh = new THREE.Mesh(tierGeo, greenMat);
      greenMesh.position.set(tw.x, tw.y + TOWER_GREEN_Y, tw.z);
      const amberMesh = new THREE.Mesh(tierGeo, amberMat);
      amberMesh.position.set(tw.x, tw.y + TOWER_AMBER_Y, tw.z);
      const redMesh = new THREE.Mesh(tierGeo, redMat);
      redMesh.position.set(tw.x, tw.y + TOWER_RED_Y, tw.z);
      greenMesh.castShadow = false;
      amberMesh.castShadow = false;
      redMesh.castShadow = false;
      sg.add(greenMesh, amberMesh, redMesh);

      // Tower halo sprite.
      const haloMat = new THREE.SpriteMaterial({
        map: glowTex,
        color: 0x22c55e,
        transparent: true,
        opacity: 0.6,
        blending: THREE.AdditiveBlending,
        depthWrite: false,
        depthTest: false,
        toneMapped: false,
      });
      const halo = new THREE.Sprite(haloMat);
      const haloBase = 1.35;
      halo.position.set(tw.x, tw.y + 0.56, tw.z + 0.05);
      halo.scale.setScalar(haloBase);
      halo.renderOrder = 4;
      sg.add(halo);

      // Machine accent halo sprite.
      const accentSpriteMat = new THREE.SpriteMaterial({
        map: glowTex,
        color: 0x38bdf8,
        transparent: true,
        opacity: 0.25,
        blending: THREE.AdditiveBlending,
        depthWrite: false,
        depthTest: false,
        toneMapped: false,
      });
      const accent = new THREE.Sprite(accentSpriteMat);
      accent.position.set(meta.accent.x, meta.accent.y, meta.accent.z);
      accent.scale.setScalar(meta.accent.scale);
      accent.renderOrder = 5;
      accent.visible = QUALITY_PRESETS[this.quality].lineAccents;
      sg.add(accent);

      // Red point light used only during scrap flashes.
      const flashLight = new THREE.PointLight(0xff3528, 0, 8, 1.8);
      flashLight.position.set(0, 2.2, 0.4);
      sg.add(flashLight);

      // Floating station label.
      const label = makeStationLabel(st.id, st.name || st.id, st.op || '');
      label.position.set(0, LABEL_Y, 0.35);
      label.scale.set(LABEL_MAX_WORLD, LABEL_MAX_WORLD * LABEL_ASPECT, 1);
      sg.add(label);

      stationRts.push({
        tier: { green: greenMat, amber: amberMat, red: redMat },
        halo,
        haloMat,
        haloBase,
        accent,
        accentSpriteMat,
        accentBaseScale: meta.accent.scale,
        accentMat,
        glowMat,
        flashLight,
        monitor: meta.monitor ?? null,
        label,
        labelBaseY: LABEL_Y,
      });
    }

    // --- Workpiece pool -----------------------------------------------------
    const jobNodes: JobNode[] = plan.jobs.map(() => {
      const root = new THREE.Group();
      const mesh = new THREE.Mesh(jobGeometry, statusMats.wip);
      mesh.castShadow = true;
      mesh.receiveShadow = true;
      root.add(mesh);
      root.visible = false;
      group.add(root);
      return { root, mesh, lastStatus: 'wip' };
    });

    const bounds: LineBounds = {
      centerX,
      totalLen,
      // Fit the fenced cell (slightly inside the deck edges so the cell fills the viewport).
      minX: fenceLeft - 0.4,
      maxX: fenceRight + 0.4,
      minZ: -4.62,
      maxZ: 4.92,
      maxY: LABEL_Y + (LABEL_MAX_WORLD * LABEL_ASPECT) / 2 + 0.06,
    };

    // Camera-fit points: only geometry that actually exists, so the fit stays tight
    // (a full cuboid would include impossible front-top corners and pull back too far).
    const fitPoints: Array<[number, number, number]> = [];
    const addFit = (x: number, y: number, z: number) => fitPoints.push([x, y, z]);
    const labelHalfW = LABEL_MAX_WORLD / 2 + 0.06;
    const labelHalfH = (LABEL_MAX_WORLD * LABEL_ASPECT) / 2 + 0.08;
    for (const st of plan.stations) {
      addFit(st.x - labelHalfW, LABEL_Y + labelHalfH, 0.35);
      addFit(st.x + labelHalfW, LABEL_Y + labelHalfH, 0.35);
      addFit(st.x - labelHalfW, LABEL_Y - labelHalfH, 0.35);
      addFit(st.x + labelHalfW, LABEL_Y - labelHalfH, 0.35);
      addFit(st.x, 3.24, -2.5);
    }
    // Fence corners (back and front ends of both sides).
    for (const fx of [fenceLeft, fenceRight]) {
      for (const fz of [fenceBackZ, 1.85]) {
        addFit(fx, 0, fz);
        addFit(fx, 1.95, fz);
      }
    }
    // Front floor hazard line extents.
    addFit(fenceLeft - 0.32, 0, 4.86);
    addFit(fenceRight + 0.32, 0, 4.86);
    addFit(fenceLeft - 0.32, 0, 4.4);
    addFit(fenceRight + 0.32, 0, 4.4);
    // Raw pallet + zone label.
    addFit(rawCenterX - 1.48, 2.48, rawCenterZ + 0.15);
    addFit(rawCenterX + 1.48, 2.48, rawCenterZ + 0.15);
    addFit(rawCenterX - rawW / 2, 0, rawCenterZ + rawD / 2);
    addFit(rawCenterX - rawW / 2, 0, rawCenterZ - rawD / 2);
    // Finished pallet outline + zone label.
    const zoneHalfW = 1.48;
    const zoneHalfH = (2.75 * 160) / 512 / 2 + 0.06;
    addFit(finishX - pLineX, 0, pLineZ);
    addFit(finishX + pLineX, 0, pLineZ);
    addFit(finishX - pLineX, 0, -pLineZ);
    addFit(finishX + pLineX, 0, -pLineZ);
    addFit(finishX - zoneHalfW, 3.05 + zoneHalfH, 0.1);
    addFit(finishX + zoneHalfW, 3.05 + zoneHalfH, 0.1);
    addFit(finishX - zoneHalfW, 3.05 - zoneHalfH, 0.1);
    // Control cabinet top/front.
    addFit(cabX - cabW / 2, 2.28, cabZ + cabD / 2);
    addFit(cabX + cabW / 2, 2.28, cabZ + cabD / 2);

    return {
      plan,
      group,
      jobNodes,
      jobGeometry,
      stationRts,
      beltTexture,
      statusMats,
      bounds,
      fitPoints,
      materials: ownedMaterials,
      grids: [deckGrid, farGrid],
    };
  }

  /** Grid lines confined to the cell deck (avoids an oversized square GridHelper). */
  private makeGridLines(
    minX: number,
    maxX: number,
    minZ: number,
    maxZ: number,
    step: number,
    y = 0.006,
    color = 0x335f8f,
    opacity = 0.3,
  ): THREE.LineSegments {
    const pts: number[] = [];
    const startX = Math.ceil(minX / step) * step;
    const startZ = Math.ceil(minZ / step) * step;
    for (let x = startX; x <= maxX + 1e-6; x += step) {
      pts.push(x, y, minZ, x, y, maxZ);
    }
    for (let z = startZ; z <= maxZ + 1e-6; z += step) {
      pts.push(minX, y, z, maxX, y, z);
    }
    const geo = new THREE.BufferGeometry();
    geo.setAttribute('position', new THREE.Float32BufferAttribute(pts, 3));
    const mat = new THREE.LineBasicMaterial({
      color,
      transparent: true,
      opacity,
      depthWrite: false,
    });
    const lines = new THREE.LineSegments(geo, mat);
    lines.renderOrder = 0;
    return lines;
  }

  /** Safety fence run along a straight line, axis-aligned or arbitrary. */
  private addFenceRun(
    K: Kit,
    M: LineMaterials,
    x1: number,
    z1: number,
    x2: number,
    z2: number,
    height = 1.95,
  ): void {
    const dx = x2 - x1;
    const dz = z2 - z1;
    const len = Math.hypot(dx, dz);
    if (len < 0.5) return;
    const ux = dx / len;
    const uz = dz / len;
    const rotY = -Math.atan2(dz, dx);
    const nSeg = Math.max(1, Math.round(len / 2.3));
    const seg = len / nSeg;

    // Posts + base plates.
    for (let i = 0; i <= nSeg; i++) {
      const t = i * seg;
      const px = x1 + ux * t;
      const pz = z1 + uz * t;
      K.rbox(0.08, height, 0.08, 0.018, M.yellow, px, height / 2 + 0.006, pz);
      K.box(0.24, 0.035, 0.24, M.steelDark, px, 0.022, pz);
      K.box(0.11, 0.04, 0.11, M.steelDark, px, height + 0.01, pz);
    }
    for (let i = 0; i < nSeg; i++) {
      const mid = (i + 0.5) * seg;
      const mx = x1 + ux * mid;
      const mz = z1 + uz * mid;
      // Rails.
      K.box(seg - 0.06, 0.055, 0.055, M.yellow, mx, height - 0.09, mz, 0, rotY, 0);
      K.box(seg - 0.06, 0.05, 0.05, M.yellow, mx, 0.18, mz, 0, rotY, 0);
      // Wire-mesh panel.
      const panel = new THREE.PlaneGeometry(seg - 0.1, height - 0.32);
      K.add(panel, M.wire, mx, (height - 0.11 + 0.2) / 2, mz, 0, rotY, 0);
    }
  }

  /** Wooden pallet: runners + deck boards; top surface exactly at topY. */
  private addWoodPallet(
    K: Kit,
    M: LineMaterials,
    cx: number,
    cz: number,
    w: number,
    d: number,
    topY: number,
  ): void {
    const bottom = 0.006;
    const runnerTop = Math.min(0.095, topY - 0.055);
    const runnerH = runnerTop - bottom;
    const nRunners = 3;
    for (let i = 0; i < nRunners; i++) {
      const ox = (i - 1) * (w / 2 - 0.1);
      K.box(0.11, runnerH, d - 0.02, M.woodDark, cx + ox, bottom + runnerH / 2, cz);
    }
    const boardH = topY - runnerTop;
    const nBoards = Math.max(3, Math.round(d / 0.45));
    const pitch = d / nBoards;
    const boardD = pitch * 0.82;
    for (let i = 0; i < nBoards; i++) {
      const bz = cz - d / 2 + (i + 0.5) * pitch;
      K.rbox(w, boardH, boardD, 0.012, M.wood, cx, runnerTop + boardH / 2, bz);
    }
    // End caps / stringer edge accents.
    K.box(w, 0.055, 0.055, M.woodDark, cx, runnerTop + 0.03, cz + d / 2 - 0.04);
    K.box(w, 0.055, 0.055, M.woodDark, cx, runnerTop + 0.03, cz - d / 2 + 0.04);
  }

  /** Inclined transfer chute with side guides and legs. */
  private addChute(
    K: Kit,
    M: LineMaterials,
    x0: number,
    y0: number,
    x1: number,
    y1: number,
    width: number,
    legFracs: number[],
  ): void {
    const dx = x1 - x0;
    const dy = y1 - y0;
    const len = Math.hypot(dx, dy);
    const ang = Math.atan2(dy, dx);
    const mx = (x0 + x1) / 2;
    const my = (y0 + y1) / 2;
    // Deck (slightly thicker so it reads as steel plate).
    K.box(len + 0.04, 0.05, width, M.galv, mx, my - 0.022, 0, 0, 0, ang);
    // Side guides.
    for (const s of [-1, 1]) {
      K.box(len + 0.06, 0.12, 0.06, M.steelDark, mx, my + 0.005, s * (width / 2 + 0.012), 0, 0, ang);
      K.box(len + 0.02, 0.03, 0.07, M.yellow, mx, my + 0.08, s * (width / 2 + 0.012), 0, 0, ang);
    }
    // Rollers/cross ribs hinted by dark strips.
    for (let t = 0.18; t < 0.9; t += 0.24) {
      const px = x0 + dx * t;
      const py = y0 + dy * t;
      K.box(0.035, 0.018, width - 0.14, M.steelDark, px, py + 0.006, 0, 0, 0, ang);
    }
    // Support legs.
    for (const frac of legFracs) {
      const lx = x0 + dx * frac;
      const top = y0 + dy * frac - 0.06;
      if (top < 0.15) continue;
      for (const s of [-1, 1]) {
        K.box(0.07, top, 0.07, M.steelDark, lx, top / 2, s * (width / 2 - 0.14));
        K.rbox(0.17, 0.03, 0.17, 0.012, M.gunmetal, lx, 0.015, s * (width / 2 - 0.14));
      }
      K.box(0.05, 0.05, width - 0.28, M.steelDark, lx, top * 0.55, 0);
    }
  }


  // -------------------------------------------------------------------------
  // Per-frame playback application
  // -------------------------------------------------------------------------

  private applyLineSample(rt: LineRuntime, sample: PlaybackSample): void {
    // sample.jobs is an order-preserving subsequence of rt.plan.jobs.
    let si = 0;
    const jobs = sample.jobs;
    for (let j = 0; j < rt.jobNodes.length; j++) {
      const node = rt.jobNodes[j];
      const js = jobs[si];
      if (js && js.id === rt.plan.jobs[j].id) {
        si++;
        node.root.visible = true;
        node.root.position.set(js.x, js.y, js.z);
        if (node.lastStatus !== js.status) {
          node.lastStatus = js.status;
          node.mesh.material = rt.statusMats[js.status];
        }
      } else {
        node.root.visible = false;
      }
    }

    const t = sample.t;
    const reduced = this.reduced;
    const LT = LINE_THEME[this.theme];
    const haloScale = LT.haloScale;
    const viewH = Math.max(1, this.height);
    const tanHalfV = Math.tan(THREE.MathUtils.degToRad(this.camera.fov * 0.5));
    for (const ss of sample.stations) {
      const stRt = rt.stationRts[ss.index];
      if (!stRt) continue;
      const v = stationVisual(ss.state, ss.flash, ss.lamp, t, reduced);

      setTier(stRt.tier.red, v.red, OFF_RED);
      setTier(stRt.tier.amber, v.amber, OFF_AMBER);
      setTier(stRt.tier.green, v.green, OFF_GREEN);

      // Tower halo (additive glows are toned down on the bright theme).
      stRt.haloMat.color.setHex(v.halo);
      stRt.haloMat.opacity = Math.min(1, v.haloOpacity * haloScale);
      stRt.halo.scale.setScalar(stRt.haloBase * v.haloScale);

      // Accent glow sprite + emissive strip/window overlay.
      stRt.accentSpriteMat.color.setHex(v.accent);
      stRt.accentSpriteMat.opacity = Math.min(0.85, 0.12 + v.accentIntensity * 0.2) * haloScale;
      const aScale = stRt.accentBaseScale * (0.9 + 0.1 * Math.min(2.5, v.accentIntensity));
      stRt.accent.scale.setScalar(aScale);
      stRt.accentMat.emissive.setHex(v.accent);
      stRt.accentMat.emissiveIntensity = v.accentIntensity;
      stRt.glowMat.color.setHex(v.accent);
      stRt.glowMat.opacity = v.glowOpacity * (this.theme === 'light' ? 0.55 : 1);

      // Red point light only on scrap flashes.
      stRt.flashLight.intensity = v.flash * 14 * (this.theme === 'light' ? 0.65 : 1);

      // Vision monitor PASS/NG swap on state change.
      const mon = stRt.monitor;
      if (mon && mon.pass !== v.monitorPass) {
        mon.pass = v.monitorPass;
        if (mon.ctx) drawInspectMonitor(mon.ctx, v.monitorPass);
        mon.tex.needsUpdate = true;
      }

      // Hover / slight scale. Labels shrink when zoomed in so they stay readable
      // at the full-cell overview without dominating close-ups.
      const bob = reduced ? 0 : Math.sin(t * 1.25 + ss.index * 1.7) * 0.035;
      stRt.label.position.y = stRt.labelBaseY + bob;
      stRt.label.getWorldPosition(this.tmpLabelPos);
      const camDist = Math.max(0.5, this.camera.position.distanceTo(this.tmpLabelPos));
      const pxPerWorld = viewH / (2 * camDist * tanHalfV);
      const hover = reduced ? 1 : 1 + 0.014 * Math.sin(t * 1.55 + ss.index);
      const worldW = Math.min(LABEL_MAX_WORLD, LABEL_MAX_PX / Math.max(pxPerWorld, 0.01)) * hover;
      stRt.label.scale.set(worldW, worldW * LABEL_ASPECT, 1);
    }

    if (rt.beltTexture) {
      // Belt travel is driven purely by simulation time: static while paused /
      // scrubbing, and frozen (chevrons still) when reduced motion is requested.
      rt.beltTexture.offset.x = reduced ? 0 : -((t * 0.75) % 1);
    }
  }

  // -------------------------------------------------------------------------
  // Loop / resize
  // -------------------------------------------------------------------------

  private resize(): void {
    if (this.disposed) return;
    const w = Math.max(1, Math.floor(this.container.clientWidth));
    const h = Math.max(1, Math.floor(this.container.clientHeight));
    if (w === this.width && h === this.height) return;
    this.width = w;
    this.height = h;
    this.renderer.setPixelRatio(this.currentPixelRatio || 1);
    this.renderer.setSize(w, h, false);
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();

    // Re-fit the auto camera pose on container resize if the user has not moved it.
    if (this.autoPose) {
      const samePos = this.camera.position.distanceToSquared(this.autoPose.position) < 1e-4;
      const sameTarget = this.controls.target.distanceToSquared(this.autoPose.target) < 1e-4;
      if (samePos && sameTarget) {
        const pose =
          this.mode === 'line' && this.line
            ? this.computeLinePose()
            : this.mode === 'part'
              ? this.computePartPose()
              : null;
        if (pose) this.applyPose(pose);
      }
    }
  }

  private tick = (): void => {
    if (this.disposed) return;
    this.raf = requestAnimationFrame(this.tick);
    const now = performance.now();
    const dt = this.lastTick > 0 ? Math.min(0.2, Math.max(0, (now - this.lastTick) / 1000)) : 0;
    this.lastTick = now;

    this.controls.update();

    // Gentle turntable rotation of the part when idle: pauses while dragging,
    // briefly after interaction, and whenever reduced motion is requested.
    if (this.partSpinner) {
      const wantSpin =
        this.autoRotate &&
        !this.reduced &&
        this.mode === 'part' &&
        this.partGroup !== null &&
        !this.interacting &&
        now - this.lastInteract > AUTO_ROTATE_RESUME_MS;
      const target = wantSpin ? AUTO_ROTATE_SPEED : 0;
      // Reduced motion / explicit stop halts promptly; normal drag pauses ease back in.
      const ease = this.reduced || !this.autoRotate ? 14 : 3.5;
      this.spinSpeed += (target - this.spinSpeed) * (1 - Math.exp(-dt * ease));
      if (Math.abs(this.spinSpeed) > 1e-4 && dt > 0) {
        this.partSpinner.rotation.y = (this.partSpinner.rotation.y + this.spinSpeed * dt) % (Math.PI * 2);
      }
    } else {
      this.spinSpeed = 0;
    }

    const rt = this.line;
    if (rt && this.mode === 'line') {
      const t = this.getTime();
      const sample = samplePlayback(rt.plan, t);
      this.applyLineSample(rt, sample);
    }
    this.renderer.render(this.scene, this.camera);
  };
}
