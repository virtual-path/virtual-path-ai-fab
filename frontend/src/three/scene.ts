// Vanilla Three.js scene controller for the center viewport.
// Two modes share one renderer/camera/controls:
//   - 'part': STL part preview with OrbitControls, grid, dimension markers.
//   - 'line': procedural factory cell (conveyor, stations, lamps, workpieces)
//             driven by the deterministic playback sampler.
// All Three.js objects live on this controller, never in React state.

import * as THREE from 'three';
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js';
import { RoomEnvironment } from 'three/examples/jsm/environments/RoomEnvironment.js';
import { loadStlGeometry, type StlLoadResult } from './stlLoader';
import {
  PLAYBACK_LAYOUT,
  samplePlayback,
  type PartStatus,
  type PlaybackPlan,
  type PlaybackSample,
} from './playback';

export type ViewMode = 'part' | 'line';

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
}

const BG_COLOR = 0x0b1730;
const PART_TARGET_SIZE = 4.2;
const FONT_STACK =
  '"Inter", "HarmonyOS Sans SC", "PingFang SC", "Microsoft YaHei", "Noto Sans SC", system-ui, sans-serif';
const MONO_STACK = '"JetBrains Mono", "Cascadia Mono", Consolas, "Courier New", monospace';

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

function canvasTexture(canvas: HTMLCanvasElement, anisotropy = 4): THREE.CanvasTexture {
  const tex = new THREE.CanvasTexture(canvas);
  tex.colorSpace = THREE.SRGBColorSpace;
  tex.anisotropy = anisotropy;
  tex.minFilter = THREE.LinearFilter;
  tex.magFilter = THREE.LinearFilter;
  tex.generateMipmaps = false;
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

/** Station label sprite: cyan station chip + station name. Canvas 640x170. */
function makeStationLabel(stationId: string, name: string): THREE.Sprite {
  const W = 640;
  const H = 170;
  const canvas = document.createElement('canvas');
  canvas.width = W;
  canvas.height = H;
  const ctx = canvas.getContext('2d');
  if (ctx) {
    roundRectPath(ctx, 4, 8, W - 8, H - 16, 30);
    ctx.fillStyle = 'rgba(7, 14, 27, 0.9)';
    ctx.fill();
    ctx.lineWidth = 3.5;
    ctx.strokeStyle = 'rgba(56, 189, 248, 0.55)';
    ctx.stroke();

    // station chip
    roundRectPath(ctx, 22, 30, 136, H - 60, 22);
    const grad = ctx.createLinearGradient(22, 30, 158, H - 30);
    grad.addColorStop(0, '#22d3ee');
    grad.addColorStop(1, '#0ea5e9');
    ctx.fillStyle = grad;
    ctx.fill();
    ctx.fillStyle = '#04121f';
    ctx.font = `800 70px ${MONO_STACK}`;
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillText(stationId, 90, H / 2 + 4, 118);

    // name (auto-shrink to fit)
    ctx.textAlign = 'left';
    ctx.fillStyle = '#f2f8ff';
    const maxW = W - 184 - 22;
    let size = 78;
    ctx.font = `700 ${size}px ${FONT_STACK}`;
    while (size > 44 && ctx.measureText(name).width > maxW) {
      size -= 2;
      ctx.font = `700 ${size}px ${FONT_STACK}`;
    }
    ctx.fillText(name, 182, H / 2 + 5, maxW);
  }
  const tex = canvasTexture(canvas, 8);
  const sprite = new THREE.Sprite(makeLabelMaterial(tex));
  sprite.scale.set(4.9, (4.9 * H) / W, 1);
  sprite.renderOrder = 6;
  return sprite;
}

/** Zone label sprite ("成品区"). Canvas 512x168. */
function makeZoneLabel(text: string, accent: string): THREE.Sprite {
  const W = 512;
  const H = 168;
  const canvas = document.createElement('canvas');
  canvas.width = W;
  canvas.height = H;
  const ctx = canvas.getContext('2d');
  if (ctx) {
    roundRectPath(ctx, 4, 8, W - 8, H - 16, 30);
    ctx.fillStyle = 'rgba(7, 14, 27, 0.9)';
    ctx.fill();
    ctx.lineWidth = 3.5;
    ctx.strokeStyle = withAlpha(accent, 0.6);
    ctx.stroke();
    ctx.fillStyle = accent;
    ctx.beginPath();
    ctx.arc(64, H / 2, 16, 0, Math.PI * 2);
    ctx.fill();
    ctx.fillStyle = '#e9fbf7';
    ctx.font = `700 86px ${FONT_STACK}`;
    ctx.textAlign = 'left';
    ctx.textBaseline = 'middle';
    ctx.fillText(text, 102, H / 2 + 6, W - 132);
  }
  const tex = canvasTexture(canvas, 8);
  const sprite = new THREE.Sprite(makeLabelMaterial(tex));
  sprite.scale.set(3.0, (3.0 * H) / W, 1);
  sprite.renderOrder = 6;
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

/** Seamless chevron belt texture (tiles along U = conveyor direction). */
function makeBeltTexture(): THREE.CanvasTexture {
  const S = 128;
  const canvas = document.createElement('canvas');
  canvas.width = S;
  canvas.height = S;
  const ctx = canvas.getContext('2d');
  if (ctx) {
    ctx.fillStyle = '#121c2c';
    ctx.fillRect(0, 0, S, S);
    // chevrons pointing along +U (belt travel direction)
    ctx.strokeStyle = '#2a4666';
    ctx.lineWidth = 10;
    ctx.lineJoin = 'miter';
    ctx.lineCap = 'butt';
    for (const ox of [-64, 0, 64, 128]) {
      ctx.beginPath();
      ctx.moveTo(ox - 20, 12);
      ctx.lineTo(ox + 20, 64);
      ctx.lineTo(ox - 20, 116);
      ctx.stroke();
    }
    // darker edges across V (belt width)
    const grad = ctx.createLinearGradient(0, 0, 0, S);
    grad.addColorStop(0, 'rgba(0, 0, 0, 0.45)');
    grad.addColorStop(0.2, 'rgba(0, 0, 0, 0)');
    grad.addColorStop(0.8, 'rgba(0, 0, 0, 0)');
    grad.addColorStop(1, 'rgba(0, 0, 0, 0.45)');
    ctx.fillStyle = grad;
    ctx.fillRect(0, 0, S, S);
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
    grad.addColorStop(0.25, 'rgba(255,255,255,0.65)');
    grad.addColorStop(0.55, 'rgba(255,255,255,0.2)');
    grad.addColorStop(1, 'rgba(255,255,255,0)');
    ctx.fillStyle = grad;
    ctx.fillRect(0, 0, S, S);
  }
  const tex = new THREE.CanvasTexture(canvas);
  tex.colorSpace = THREE.SRGBColorSpace;
  return tex;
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
  meshes: THREE.Mesh[];
  lastStatus: PartStatus | null;
}

interface StationRt {
  lampMat: THREE.MeshStandardMaterial;
  glow: THREE.Sprite;
  glowMat: THREE.SpriteMaterial;
  lastKey: string;
}

interface LineRuntime {
  plan: PlaybackPlan;
  group: THREE.Group;
  jobNodes: JobNode[];
  stationRts: StationRt[];
  beltTexture: THREE.CanvasTexture | null;
  statusMats: Record<PartStatus, THREE.MeshStandardMaterial>;
  bounds: { centerX: number; totalLen: number };
}

interface PartFit {
  target: THREE.Vector3;
  spanH: number;
  spanW: number;
}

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

  private readonly hemi: THREE.HemisphereLight;
  private readonly keyLight: THREE.DirectionalLight;
  private readonly fillLight: THREE.DirectionalLight;
  private readonly rimLight: THREE.DirectionalLight;

  private readonly partStage: THREE.Group;
  private partGroup: THREE.Group | null = null;
  private partFit: PartFit | null = null;
  private partToken = 0;

  private line: LineRuntime | null = null;

  private readonly resizeObserver: ResizeObserver | null = null;
  private width = 0;
  private height = 0;
  private raf = 0;
  private disposed = false;
  private mode: ViewMode = 'part';

  constructor(canvas: HTMLCanvasElement, container: HTMLElement, options: SceneOptions = {}) {
    this.container = container;
    this.callbacks = options.callbacks ?? {};
    this.getTime = options.getTime ?? (() => 0);

    this.renderer = new THREE.WebGLRenderer({
      canvas,
      antialias: true,
      alpha: false,
      powerPreference: 'high-performance',
    });
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    this.renderer.toneMapping = THREE.ACESFilmicToneMapping;
    this.renderer.toneMappingExposure = 1.02;
    this.renderer.outputColorSpace = THREE.SRGBColorSpace;
    this.renderer.shadowMap.enabled = true;
    this.renderer.shadowMap.type = THREE.PCFShadowMap;

    this.scene = new THREE.Scene();
    this.scene.background = new THREE.Color(BG_COLOR);
    this.scene.fog = new THREE.Fog(BG_COLOR, 26, 95);

    // Studio-like environment for metallic reflections.
    const pmrem = new THREE.PMREMGenerator(this.renderer);
    const envScene = new RoomEnvironment();
    this.envRT = pmrem.fromScene(envScene, 0.04);
    envScene.dispose();
    pmrem.dispose();
    this.scene.environment = this.envRT.texture;
    this.scene.environmentIntensity = 0.6;

    this.camera = new THREE.PerspectiveCamera(42, 1, 0.05, 700);
    this.camera.position.set(6, 5.2, 9.5);

    this.controls = new OrbitControls(this.camera, canvas);
    this.controls.enableDamping = true;
    this.controls.dampingFactor = 0.08;
    this.controls.rotateSpeed = 0.75;
    this.controls.zoomSpeed = 0.9;
    this.controls.panSpeed = 0.8;
    this.controls.target.set(0, 1.2, 0);

    // Lights
    this.hemi = new THREE.HemisphereLight(0xbdd7ff, 0x0a1730, 0.6);
    this.scene.add(this.hemi);

    this.keyLight = new THREE.DirectionalLight(0xffffff, 2.3);
    this.keyLight.position.set(7, 11, 8);
    this.keyLight.castShadow = true;
    this.keyLight.shadow.mapSize.set(2048, 2048);
    this.keyLight.shadow.bias = -0.0004;
    this.keyLight.shadow.normalBias = 0.02;
    this.keyLight.shadow.radius = 3;
    this.keyLight.shadow.camera.near = 0.5;
    this.keyLight.shadow.camera.far = 90;
    this.scene.add(this.keyLight);
    this.scene.add(this.keyLight.target);

    this.fillLight = new THREE.DirectionalLight(0x8fc2ff, 0.5);
    this.fillLight.position.set(-9, 6, 7);
    this.scene.add(this.fillLight);

    this.rimLight = new THREE.DirectionalLight(0x38bdf8, 0.85);
    this.rimLight.position.set(-8, 9, -12);
    this.scene.add(this.rimLight);

    // Part-mode stage: floor + grid.
    this.partStage = new THREE.Group();
    const floorMat = new THREE.MeshStandardMaterial({
      color: 0x0d1e3d,
      roughness: 0.94,
      metalness: 0.08,
    });
    const floor = new THREE.Mesh(new THREE.PlaneGeometry(60, 60), floorMat);
    floor.rotation.x = -Math.PI / 2;
    floor.position.y = -0.012;
    floor.receiveShadow = true;
    this.partStage.add(floor);

    const grid = new THREE.GridHelper(30, 30, 0x2f628f, 0x172b45);
    const gridMat = grid.material as THREE.Material;
    gridMat.transparent = true;
    gridMat.opacity = 0.5;
    gridMat.depthWrite = false;
    grid.position.y = 0.004;
    this.partStage.add(grid);

    this.scene.add(this.partStage);

    this.applyMode();
    this.resize();

    if (typeof ResizeObserver !== 'undefined') {
      this.resizeObserver = new ResizeObserver(() => this.resize());
      this.resizeObserver.observe(container);
    }

    this.raf = requestAnimationFrame(this.tick);
  }

  // -------------------------------------------------------------------------
  // Public API
  // -------------------------------------------------------------------------

  setMode(mode: ViewMode): void {
    if (this.disposed) return;
    this.mode = mode;
    this.applyMode();
  }

  /** Load (or clear, with an empty url) the part STL. Stale loads are discarded. */
  async loadPart(url: string): Promise<void> {
    if (this.disposed) return;
    const token = ++this.partToken;
    this.disposePartGroup();
    if (!url) {
      this.applyMode();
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
    this.applyMode();
  }

  /** Replace the factory-cell geometry used by line playback. */
  setPlaybackPlan(plan: PlaybackPlan | null): void {
    if (this.disposed) return;
    if (this.line) {
      this.scene.remove(this.line.group);
      disposeObject(this.line.group);
      this.line = null;
    }
    if (plan) {
      this.line = this.buildLine(plan);
      this.scene.add(this.line.group);
    }
    this.applyMode();
  }

  setTimeProvider(fn: () => number): void {
    this.getTime = fn;
  }

  dispose(): void {
    if (this.disposed) return;
    this.disposed = true;
    cancelAnimationFrame(this.raf);
    this.resizeObserver?.disconnect();
    this.partToken++;
    this.disposePartGroup();
    if (this.line) {
      this.scene.remove(this.line.group);
      disposeObject(this.line.group);
      this.line = null;
    }
    disposeObject(this.partStage);
    this.controls.dispose();
    this.envRT.dispose();
    this.renderer.dispose();
  }

  // -------------------------------------------------------------------------
  // Mode / camera
  // -------------------------------------------------------------------------

  private applyMode(): void {
    const lineRt = this.line;
    const isLine = this.mode === 'line' && lineRt !== null;

    this.partStage.visible = !isLine;
    if (this.partGroup) this.partGroup.visible = !isLine;
    if (lineRt) lineRt.group.visible = isLine;

    const fog = this.scene.fog as THREE.Fog;
    const shadowCam = this.keyLight.shadow.camera;

    if (isLine && lineRt) {
      const { centerX, totalLen } = lineRt.bounds;
      const halfW = totalLen / 2 + 5;

      this.keyLight.position.set(centerX - 9, 24, 18);
      this.keyLight.target.position.set(centerX, 0, 0);
      this.keyLight.intensity = 2.5;
      shadowCam.left = -halfW;
      shadowCam.right = halfW;
      shadowCam.top = 17;
      shadowCam.bottom = -17;
      shadowCam.near = 1;
      shadowCam.far = 85;
      shadowCam.updateProjectionMatrix();

      this.hemi.intensity = 0.62;
      this.fillLight.intensity = 0.45;
      this.rimLight.intensity = 0.9;
      this.scene.environmentIntensity = 0.32;

      this.controls.minAzimuthAngle = -Math.PI * 0.42;
      this.controls.maxAzimuthAngle = Math.PI * 0.42;
      this.controls.minPolarAngle = 0.12;
      this.controls.maxPolarAngle = Math.PI * 0.475;

      const pose = this.computeLinePose();
      if (pose) this.applyPose(pose, fog);
    } else {
      this.keyLight.position.set(7, 11, 8);
      this.keyLight.target.position.set(0, 1.2, 0);
      this.keyLight.intensity = 2.0;
      shadowCam.left = -7;
      shadowCam.right = 7;
      shadowCam.top = 8.5;
      shadowCam.bottom = -7;
      shadowCam.near = 0.5;
      shadowCam.far = 45;
      shadowCam.updateProjectionMatrix();

      this.hemi.intensity = 0.55;
      this.fillLight.intensity = 0.45;
      this.rimLight.intensity = 0.85;
      this.scene.environmentIntensity = 0.5;

      this.controls.minAzimuthAngle = -Infinity;
      this.controls.maxAzimuthAngle = Infinity;
      this.controls.minPolarAngle = 0.05;
      this.controls.maxPolarAngle = Math.PI * 0.495;

      const pose = this.computePartPose();
      if (pose) this.applyPose(pose, fog);
    }
    this.controls.update();
  }

  private applyPose(pose: ViewPose, fog: THREE.Fog): void {
    this.camera.position.copy(pose.position);
    this.controls.target.copy(pose.target);
    const dist = pose.position.distanceTo(pose.target);
    fog.near = dist * 1.12;
    fog.far = dist * 2.9 + 40;
    this.controls.minDistance = Math.max(2, dist * 0.22);
    this.controls.maxDistance = Math.max(40, dist * 2.6);
    this.controls.update();
  }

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

  private computeLinePose(): ViewPose | null {
    const rt = this.line;
    if (!rt) return null;
    const vFov = THREE.MathUtils.degToRad(this.camera.fov);
    const aspect = Math.max(this.camera.aspect, 0.35);
    const tanV = Math.tan(vFov / 2);
    const tanH = tanV * aspect;
    const halfW = rt.bounds.totalLen / 2 + 0.9;
    const halfH = 4.4;
    const dist = Math.max(halfW / tanH, halfH / tanV) * 1.02 + 0.6;
    const target = new THREE.Vector3(rt.bounds.centerX, 1.6, 0.55);
    const dir = new THREE.Vector3(0.12, 0.56, 0.82).normalize();
    return {
      position: target.clone().addScaledVector(dir, dist),
      target,
    };
  }

  // -------------------------------------------------------------------------
  // Part mode
  // -------------------------------------------------------------------------

  private disposePartGroup(): void {
    if (!this.partGroup) return;
    this.scene.remove(this.partGroup);
    disposeObject(this.partGroup);
    this.partGroup = null;
    this.partFit = null;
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
    const box = geometry.boundingBox ?? new THREE.Box3();
    const size = new THREE.Vector3();
    box.getSize(size);

    const group = new THREE.Group();
    group.name = 'part';

    // Machined metallic slate body.
    const bodyMat = new THREE.MeshStandardMaterial({
      color: 0x8399b8,
      metalness: 0.72,
      roughness: 0.38,
      envMapIntensity: 0.85,
    });
    const mesh = new THREE.Mesh(geometry, bodyMat);
    mesh.castShadow = true;
    mesh.receiveShadow = true;
    group.add(mesh);

    // Crisp feature edges for a machined look (skipped for very dense meshes).
    if (result.triangles > 0 && result.triangles <= 90000) {
      const edges = new THREE.EdgesGeometry(geometry, 26);
      const edgeLines = new THREE.LineSegments(
        edges,
        new THREE.LineBasicMaterial({ color: 0x081120, transparent: true, opacity: 0.45 }),
      );
      group.add(edgeLines);
    }

    // --- Dimension markers: CAD X (red), CAD Y (green), CAD Z (blue) ------
    const bbox = result.bbox;
    const ox = box.max.x + 0.34;
    const oz = box.max.z + 0.34;
    const yLine = 0.025;

    const addAxis = (a: THREE.Vector3, b: THREE.Vector3, color: number) => {
      const g = new THREE.BufferGeometry().setFromPoints([a, b]);
      const m = new THREE.LineBasicMaterial({ color, transparent: true, opacity: 0.92, toneMapped: false });
      group.add(new THREE.Line(g, m));
    };
    // X axis (along world +X, CAD X)
    addAxis(new THREE.Vector3(ox, yLine, oz), new THREE.Vector3(box.min.x - 0.25, yLine, oz), 0xf87171);
    // CAD Y axis (maps to world -Z)
    addAxis(new THREE.Vector3(ox, yLine, oz), new THREE.Vector3(ox, yLine, box.min.z - 0.25), 0x4ade80);
    // CAD Z axis (height, world +Y)
    addAxis(new THREE.Vector3(ox, 0.0, oz), new THREE.Vector3(ox, box.max.y + 0.3, oz), 0x60a5fa);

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
    group.visible = this.mode !== 'line' || this.line === null;
    this.scene.add(group);

    this.partFit = {
      target: new THREE.Vector3(0, Math.max(size.y * 0.42, 0.35), 0),
      spanH: size.y + 1.5,
      spanW: Math.max(size.x, size.z, 3.2) * 1.12 + 2.1,
    };

    if (this.mode === 'part') {
      const pose = this.computePartPose();
      const fog = this.scene.fog as THREE.Fog;
      if (pose) this.applyPose(pose, fog);
    }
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
    const finishX = plan.finishCenter.x;

    const statusMats: Record<PartStatus, THREE.MeshStandardMaterial> = {
      wip: new THREE.MeshStandardMaterial({ color: 0xa9c2e0, metalness: 0.68, roughness: 0.3 }),
      ok: new THREE.MeshStandardMaterial({
        color: 0x2fd6a5,
        metalness: 0.48,
        roughness: 0.3,
        emissive: 0x0b5a46,
        emissiveIntensity: 0.55,
      }),
      ng: new THREE.MeshStandardMaterial({
        color: 0xf05d5d,
        metalness: 0.36,
        roughness: 0.34,
        emissive: 0x7f1d1d,
        emissiveIntensity: 0.9,
      }),
    };

    // Floor + grid.
    const totalLenGuess = hasStations ? finishX - (firstX - L.beltStartPad) + 12 : 30;
    const gridSize = Math.ceil(Math.max(totalLenGuess + 12, 48) / 4) * 4;
    const floorW = gridSize + 16;
    const floorD = 48;
    const floorMat = new THREE.MeshStandardMaterial({ color: 0x0b1424, roughness: 0.94, metalness: 0.08 });
    const floor = new THREE.Mesh(new THREE.PlaneGeometry(floorW, floorD), floorMat);
    floor.rotation.x = -Math.PI / 2;
    floor.position.set(0, -0.02, 0);
    floor.receiveShadow = true;
    group.add(floor);

    const grid = new THREE.GridHelper(gridSize, Math.round(gridSize / 2), 0x21416a, 0x13243a);
    const gridMat = grid.material as THREE.Material;
    gridMat.transparent = true;
    gridMat.opacity = 0.42;
    gridMat.depthWrite = false;
    grid.position.y = 0.0;
    group.add(grid);

    if (!hasStations) {
      // Still show an empty cell floor so the mode does not render blank.
      floor.position.x = 0;
      grid.position.x = 0;
      return {
        plan,
        group,
        jobNodes: [],
        stationRts: [],
        beltTexture: null,
        statusMats,
        bounds: { centerX: 0, totalLen: 28 },
      };
    }

    const beltStartX = firstX - L.beltStartPad;
    const beltEndX = lastX + L.beltEndPad;
    const beltLen = Math.max(8, beltEndX - beltStartX);
    const beltCenterX = (beltStartX + beltEndX) / 2;

    const F = L.finished;
    const palletW = F.gapX + L.part.w + 0.5;
    const palletD = (F.rows - 1) * F.gapZ + L.part.d + 0.65;
    const leftExtent = beltStartX - 2.4;
    const rightExtent = Math.max(beltEndX + 1.6, finishX + palletW / 2 + 1.7);
    const centerX = (leftExtent + rightExtent) / 2;
    const totalLen = rightExtent - leftExtent;

    floor.position.x = centerX;
    grid.position.x = centerX;

    // Shared materials (disposed with the group via traverse).
    const matPad = new THREE.MeshStandardMaterial({ color: 0x0f1b2e, roughness: 0.86, metalness: 0.25 });
    const matBeltBody = new THREE.MeshStandardMaterial({ color: 0x121b2a, roughness: 0.8, metalness: 0.3 });
    const matSteel = new THREE.MeshStandardMaterial({ color: 0x506684, roughness: 0.38, metalness: 0.78 });
    const matDarkSteel = new THREE.MeshStandardMaterial({ color: 0x2a3a52, roughness: 0.5, metalness: 0.65 });
    const matCabinet = new THREE.MeshStandardMaterial({ color: 0x1c2b44, roughness: 0.48, metalness: 0.55 });
    const matPanel = new THREE.MeshStandardMaterial({
      color: 0x0c1c2e,
      roughness: 0.35,
      metalness: 0.4,
      emissive: 0x0a4f63,
      emissiveIntensity: 0.9,
    });
    const matTray = new THREE.MeshStandardMaterial({ color: 0x2e1a22, roughness: 0.62, metalness: 0.35 });
    const matTrayEdge = new THREE.MeshStandardMaterial({
      color: 0x7f1d1d,
      roughness: 0.5,
      metalness: 0.3,
      emissive: 0x7f1d1d,
      emissiveIntensity: 0.6,
    });
    const matPallet = new THREE.MeshStandardMaterial({ color: 0x143630, roughness: 0.55, metalness: 0.45 });
    const matPalletEdge = new THREE.MeshStandardMaterial({
      color: 0x115e59,
      roughness: 0.45,
      metalness: 0.4,
      emissive: 0x0f766e,
      emissiveIntensity: 0.9,
    });

    const addBox = (
      parent: THREE.Object3D,
      w: number,
      h: number,
      d: number,
      x: number,
      y: number,
      z: number,
      mat: THREE.Material,
      cast = true,
      receive = true,
    ): THREE.Mesh => {
      const mesh = new THREE.Mesh(new THREE.BoxGeometry(w, h, d), mat);
      mesh.position.set(x, y, z);
      mesh.castShadow = cast;
      mesh.receiveShadow = receive;
      parent.add(mesh);
      return mesh;
    };

    // --- Conveyor ---------------------------------------------------------
    const beltRoot = new THREE.Group();
    group.add(beltRoot);

    addBox(beltRoot, beltLen, 0.22, L.beltWidth, beltCenterX, L.beltTopY - 0.11, 0, matBeltBody);

    const beltTexture = makeBeltTexture();
    beltTexture.repeat.set(beltLen / 1.9, 1);
    const beltTopMat = new THREE.MeshStandardMaterial({
      map: beltTexture,
      roughness: 0.72,
      metalness: 0.25,
    });
    const beltTop = new THREE.Mesh(new THREE.PlaneGeometry(beltLen, L.beltWidth), beltTopMat);
    beltTop.rotation.x = -Math.PI / 2;
    beltTop.position.set(beltCenterX, L.beltTopY + 0.005, 0);
    beltTop.receiveShadow = true;
    beltRoot.add(beltTop);

    for (const z of [-(L.beltWidth / 2 + 0.1), L.beltWidth / 2 + 0.1]) {
      addBox(beltRoot, beltLen + 0.5, 0.2, 0.16, beltCenterX, L.beltTopY, z, matSteel);
    }

    const legHeight = L.beltTopY - 0.22;
    for (let x = beltStartX + 1.0; x <= beltEndX - 0.6; x += 4.6) {
      // Skip leg frames that would sit right under a station cabinet/front.
      for (const z of [-0.72, 0.72]) {
        addBox(beltRoot, 0.16, legHeight, 0.16, x, legHeight / 2, z, matDarkSteel);
      }
      addBox(beltRoot, 0.14, 0.12, 1.6, x, 0.36, 0, matDarkSteel);
    }
    for (const x of [beltStartX - 0.04, beltEndX + 0.04]) {
      const roller = new THREE.Mesh(new THREE.CylinderGeometry(0.15, 0.15, L.beltWidth + 0.32, 20), matSteel);
      roller.rotation.x = Math.PI / 2;
      roller.position.set(x, L.beltTopY - 0.11, 0);
      roller.castShadow = true;
      beltRoot.add(roller);
    }

    // --- Stations ---------------------------------------------------------
    const stationRts: StationRt[] = [];
    const glowTexture = makeGlowTexture();
    const R = L.reject;
    const trayW = (R.cols - 1) * R.gapX + L.part.w + 0.66;
    const trayD = (R.rows - 1) * R.gapZ + L.part.d + 0.7;
    const trayCenterZ = R.z + ((R.rows - 1) * R.gapZ) / 2;
    const trayTop = R.topY;

    for (const st of plan.stations) {
      const sg = new THREE.Group();
      sg.position.set(st.x, 0, 0);
      group.add(sg);

      // Floor pad marking the station footprint.
      addBox(sg, 3.7, 0.04, 6.3, 0, 0.02, 1.25, matPad, false, true);

      // Back cabinet.
      addBox(sg, 3.0, 2.35, 0.95, 0, 1.215, -1.95, matCabinet);
      addBox(sg, 3.12, 0.1, 1.08, 0, 2.44, -1.95, matSteel);
      addBox(sg, 2.06, 0.78, 0.035, 0, 1.74, -1.468, matDarkSteel, false, false);
      addBox(sg, 1.9, 0.64, 0.05, 0, 1.74, -1.455, matPanel, false, false);
      addBox(sg, 1.9, 0.28, 0.04, 0, 0.78, -1.47, matBeltBody, false, false);
      for (let b = 0; b < 3; b++) {
        addBox(sg, 0.12, 0.12, 0.05, -0.9 + b * 0.26, 1.14, -1.46, matSteel, false, false);
      }

      // Arch / gantry over the belt.
      for (const z of [-1.22, 1.22]) {
        addBox(sg, 0.28, 2.5, 0.28, 0, 1.29, z, matCabinet);
        addBox(sg, 0.5, 0.1, 0.5, 0, 0.09, z, matDarkSteel);
      }
      addBox(sg, 0.32, 0.28, 2.92, 0, 2.54, 0, matCabinet);
      addBox(sg, 0.36, 0.06, 2.98, 0, 2.71, 0, matSteel);

      // Tool head + spindle.
      const head = new THREE.Mesh(new THREE.CylinderGeometry(0.2, 0.2, 0.46, 20), matSteel);
      head.position.set(0, 2.17, 0);
      head.castShadow = true;
      sg.add(head);
      const spindle = new THREE.Mesh(new THREE.CylinderGeometry(0.095, 0.05, 0.34, 16), matDarkSteel);
      spindle.position.set(0, 1.79, 0);
      spindle.castShadow = true;
      sg.add(spindle);

      // Status lamp tower on the beam.
      const lampPos = new THREE.Vector3(0, 3.1, 1.02);
      const pole = new THREE.Mesh(new THREE.CylinderGeometry(0.045, 0.045, 0.34, 10), matSteel);
      pole.position.set(0, 2.88, 1.02);
      sg.add(pole);
      const lampMat = new THREE.MeshStandardMaterial({
        color: 0x22c55e,
        emissive: 0x22c55e,
        emissiveIntensity: 2.2,
        roughness: 0.35,
        metalness: 0.2,
      });
      const lamp = new THREE.Mesh(new THREE.SphereGeometry(0.17, 20, 14), lampMat);
      lamp.position.copy(lampPos);
      sg.add(lamp);
      const glowMat = new THREE.SpriteMaterial({
        map: glowTexture,
        color: 0x22c55e,
        transparent: true,
        opacity: 0.8,
        blending: THREE.AdditiveBlending,
        depthWrite: false,
        toneMapped: false,
      });
      const glow = new THREE.Sprite(glowMat);
      glow.position.copy(lampPos);
      glow.scale.setScalar(1.0);
      glow.renderOrder = 4;
      sg.add(glow);

      // Station label (name + id).
      const label = makeStationLabel(st.id, st.name || st.id);
      label.position.set(0, 4.1, 0.3);
      sg.add(label);

      // Reject tray in front of the station (NG parts stay here).
      const trayY = trayTop - 0.07;
      addBox(sg, trayW - 0.2, trayY - 0.07, trayD - 0.24, 0, (trayY - 0.07) / 2, trayCenterZ, matPad);
      addBox(sg, trayW, 0.14, trayD, 0, trayY, trayCenterZ, matTray);
      addBox(sg, trayW, 0.05, 0.045, 0, trayY + 0.02, trayCenterZ + trayD / 2, matTrayEdge, false, false);

      stationRts.push({ lampMat, glow, glowMat, lastKey: '' });
    }

    // --- Finished goods pallet -------------------------------------------
    addBox(group, palletW, L.finishBaseY, palletD, finishX, L.finishBaseY / 2, 0, matPallet);
    addBox(group, palletW, 0.06, 0.045, finishX, L.finishBaseY / 2, palletD / 2 + 0.02, matPalletEdge, false, false);
    const finishLabel = makeZoneLabel('成品区', '#2dd4bf');
    finishLabel.position.set(finishX, 3.05, palletD / 2 + 0.5);
    group.add(finishLabel);

    // --- Workpiece pool ---------------------------------------------------
    const bodyGeo = new THREE.BoxGeometry(L.part.w, L.part.h, L.part.d);
    const bossGeo = new THREE.CylinderGeometry(0.24, 0.24, 0.1, 20);
    const jobNodes: JobNode[] = plan.jobs.map(() => {
      const root = new THREE.Group();
      const body = new THREE.Mesh(bodyGeo, statusMats.wip);
      body.castShadow = true;
      body.receiveShadow = true;
      const boss = new THREE.Mesh(bossGeo, statusMats.wip);
      boss.position.y = L.part.h / 2 + 0.04;
      boss.castShadow = true;
      root.add(body);
      root.add(boss);
      root.visible = false;
      group.add(root);
      return { root, meshes: [body, boss], lastStatus: 'wip' };
    });

    return {
      plan,
      group,
      jobNodes,
      stationRts,
      beltTexture,
      statusMats,
      bounds: { centerX, totalLen },
    };
  }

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
          const mat = rt.statusMats[js.status];
          node.meshes[0].material = mat;
          node.meshes[1].material = mat;
        }
      } else {
        node.root.visible = false;
      }
    }

    for (const ss of sample.stations) {
      const stRt = rt.stationRts[ss.index];
      if (!stRt) continue;
      const key = ss.lamp + (ss.flash ? '!' : '');
      if (stRt.lastKey !== key) {
        stRt.lastKey = key;
        const col = new THREE.Color(ss.lamp);
        stRt.lampMat.color.copy(col);
        stRt.lampMat.emissive.copy(col);
        stRt.glowMat.color.copy(col);
        if (!ss.flash) {
          stRt.glow.scale.setScalar(1.0);
          stRt.glowMat.opacity = 0.8;
          stRt.lampMat.emissiveIntensity = 2.2;
        }
      }
      if (ss.flash) {
        // Deterministic pulse derived from simulation time (scrub-safe).
        const pulse = 0.5 + 0.5 * Math.sin((sample.t * Math.PI * 2) / 0.6);
        stRt.glow.scale.setScalar(1.0 + 1.15 * pulse);
        stRt.glowMat.opacity = 0.62 + 0.36 * pulse;
        stRt.lampMat.emissiveIntensity = 2.0 + 2.8 * pulse;
      }
    }

    if (rt.beltTexture) {
      rt.beltTexture.offset.x = -((sample.t * 0.55) % 1);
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
    this.renderer.setSize(w, h, false);
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
  }

  private tick = (): void => {
    if (this.disposed) return;
    this.raf = requestAnimationFrame(this.tick);
    this.controls.update();
    const rt = this.line;
    if (rt && this.mode === 'line') {
      const t = this.getTime();
      const sample = samplePlayback(rt.plan, t);
      this.applyLineSample(rt, sample);
    }
    this.renderer.render(this.scene, this.camera);
  };
}
