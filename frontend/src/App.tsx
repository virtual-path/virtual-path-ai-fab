// Virtual Path AI-Fab — application shell: state orchestration, pipeline
// actions (generate → process → simulate → report), playback clock, task
// history, project import/export and layout (sidebar + workspace + composer).
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { api } from './api/client';
import CadEditor from './components/CadEditor';
import type { ChatActions, ChatPanelProps } from './components/ChatPanel';
import Composer from './components/Composer';
import DrawingEditor from './components/DrawingEditor';
import DrawingPreviewModal, { pickDrawingUrls } from './components/DrawingPreview';
import DrawingStage from './components/DrawingStage';
import ReportPanel from './components/ReportPanel';
import RightRail, { type RailTab } from './components/RightRail';
import SettingsModal, { type SettingsTab } from './components/SettingsModal';
import Sidebar from './components/Sidebar';
import Timeline from './components/Timeline';
import Viewport3D, { type GenAnimState, type StageMode } from './components/Viewport3D';
import WorkflowStepper, { deriveWorkflowSteps } from './components/WorkflowStepper';
import {
  GEN_STAGE_KEYS,
  PROCESS_STEPS,
  REPORT_STEPS,
  SIMULATE_STEPS,
  applyGenerateStageEvent,
  buildRestoredChat,
  errorDetailOf,
  errorStatusOf,
  finalizeStages,
  initialGenStages,
  lastCodeLines,
  miniStages,
  shortError,
  sumAttemptMs,
  timedCall,
  upsertStage,
  type ChatAssistantItem,
  type ChatItem,
  type FlowOutcome,
} from './chat';
import {
  IconAlert,
  IconArrowUpRight,
  IconCheck,
  IconFileText,
  IconInfo,
  IconMenu,
  IconPanelLeft,
  IconRefresh,
  IconWinClose,
  IconWinMax,
  IconWinMin,
  IconWinRestore,
  IconX,
} from './components/icons';
import { IconImagePlus, IconMaximize, IconMinimize } from './components/workbenchIcons';
import { useDesktopWindow } from './desktop';
import {
  DEFAULT_PROMPT,
  IDLE_DEMO,
  IDLE_STAGES,
  STAGE_LABELS,
  STAGE_ORDER,
  type DemoState,
  type Stage,
  type StageErrors,
  type StageStates,
} from './constants';
import {
  LINE_GATE_TITLE,
  canEditCad,
  drawingRevision,
  gateBlockedMessage,
  hasDrawingEntry,
  hasDrawingSvg,
  lineGateOf,
  qaPassed,
} from './drawing';
import { clampWorkpieces, errorMessage } from './format';
import { applyThemeToDocument } from './theme';
import { loadPrefs, sanitizePrefs, savePrefs, type Prefs } from './prefs';
import {
  attachmentGate,
  imageMimeOf,
  mapVisionResult,
  pickImageFile,
  readImageFile,
  validateImageFile,
  type ImageAttachment,
} from './vision';
import { buildProjectFile, parseProjectFile, projectExportName } from './project';
import { countsAt, buildPlaybackPlan, type PlaybackCounts } from './three/playback';
import { EXPORT_RESULT_EVENT, type ExportFeedbackDetail } from './components/ui';
import type {
  GenerateRequest,
  GenerateResponse,
  HealthResponse,
  ProcessResponse,
  ReportResponse,
  SimulateResponse,
  TaskSummary,
} from './types';

interface ToastAction {
  label: string;
  onClick: () => void;
  title?: string;
}

interface ToastOptions {
  /** Secondary line (e.g. the saved file path of an export). */
  detail?: string;
  /** Optional action button (e.g. 打开导出文件夹 on the desktop host). */
  action?: ToastAction;
  durationMs?: number;
}

interface ToastItem {
  id: number;
  kind: 'ok' | 'error' | 'info';
  text: string;
  detail?: string;
  action?: ToastAction;
}

interface RestoreInput {
  taskId: string | null;
  prompt: string;
  workpieces?: number | null;
  seed?: number | null;
  /** ISO timestamp of the task (used for the static chat transcript meta line). */
  at?: string | null;
  gen: GenerateResponse | null;
  proc: ProcessResponse | null;
  sim: SimulateResponse | null;
  report: ReportResponse | null;
}

/** Spec for one timed mini-stage flow (process / simulate / report). */
interface MiniSpec<T> {
  kind: 'process' | 'simulate' | 'report';
  keys: readonly string[];
  stepMs: number;
  call: () => Promise<T>;
  opId: number;
  applyResult: (res: T) => void;
  attach: (res: T) => Partial<ChatAssistantItem>;
}

export default function App() {
  // --- Desktop window chrome (WebView2 host bridge; inert in browsers) --------
  const desktop = useDesktopWindow();
  const { isDesktop, enterFullscreen: desktopEnterFullscreen, exitFullscreen: desktopExitFullscreen } =
    desktop;

  // --- Persisted preferences ------------------------------------------------
  const [prefs, setPrefs] = useState<Prefs>(() => loadPrefs());
  const persistPrefs = useCallback((next: Prefs) => {
    setPrefs(next);
    savePrefs(next);
  }, []);

  // Apply the colour theme + accent to <html> before first paint (no theme flash).
  useLayoutEffect(() => {
    applyThemeToDocument(prefs.theme, { accent: prefs.accent });
  }, [prefs.theme, prefs.accent]);

  // --- Health ---------------------------------------------------------------
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [healthError, setHealthError] = useState<string | null>(null);
  const [healthChecking, setHealthChecking] = useState(false);

  const checkHealth = useCallback(async () => {
    setHealthChecking(true);
    try {
      const h = await api.health();
      setHealth(h);
      setHealthError(null);
    } catch (err) {
      setHealth(null);
      setHealthError(errorMessage(err));
    } finally {
      setHealthChecking(false);
    }
  }, []);

  useEffect(() => {
    void checkHealth();
    const id = window.setInterval(() => {
      void checkHealth();
    }, 20000);
    return () => window.clearInterval(id);
  }, [checkHealth]);

  // --- Toasts ---------------------------------------------------------------
  const [toasts, setToasts] = useState<ToastItem[]>([]);
  const toastSeq = useRef(0);
  const toastTimers = useRef<number[]>([]);

  useEffect(
    () => () => {
      toastTimers.current.forEach((id) => window.clearTimeout(id));
      toastTimers.current = [];
    },
    [],
  );

  const dismissToast = useCallback((id: number) => {
    setToasts((prev) => prev.filter((t) => t.id !== id));
  }, []);

  const notify = useCallback((kind: ToastItem['kind'], text: string, opts?: ToastOptions) => {
    const id = ++toastSeq.current;
    const item: ToastItem = {
      id,
      kind,
      text,
      ...(opts?.detail ? { detail: opts.detail } : {}),
      ...(opts?.action ? { action: opts.action } : {}),
    };
    setToasts((prev) => [...prev.slice(-2), item]);
    const duration = opts?.durationMs ?? (kind === 'error' ? 8000 : opts?.action ? 9000 : 3800);
    const timer = window.setTimeout(
      () => {
        setToasts((prev) => prev.filter((t) => t.id !== id));
      },
      duration,
    );
    toastTimers.current.push(timer);
    if (toastTimers.current.length > 12) {
      toastTimers.current = toastTimers.current.slice(-6);
    }
  }, []);

  /**
   * Native export feedback: ExportButton (and the project export) broadcast
   * their outcome through `aifab:export-result`. Success shows the saved file
   * name + path and, on the desktop host, an "打开导出文件夹" action that posts
   * `win:open:exports` (no browser download / folder picker involved).
   */
  const showExportFeedback = useCallback(
    (d: ExportFeedbackDetail) => {
      if (d.ok && d.result) {
        const res = d.result;
        notify('ok', `已导出：${res.filename}`, {
          detail: res.path || res.folder || res.filename,
          action: isDesktop
            ? { label: '打开导出文件夹', onClick: desktop.openExportsFolder, title: '在资源管理器中打开导出文件夹' }
            : undefined,
          durationMs: 10000,
        });
      } else {
        notify('error', `导出失败：${d.error || '未知错误'}`, { durationMs: 9000 });
      }
    },
    [notify, isDesktop, desktop.openExportsFolder],
  );

  useEffect(() => {
    const onExport = (e: Event) => {
      const detail = (e as CustomEvent<ExportFeedbackDetail>).detail;
      if (detail) showExportFeedback(detail);
    };
    window.addEventListener(EXPORT_RESULT_EVENT, onExport);
    return () => window.removeEventListener(EXPORT_RESULT_EVENT, onExport);
  }, [showExportFeedback]);

  // --- Task history -----------------------------------------------------------
  const [tasks, setTasks] = useState<TaskSummary[]>([]);
  const tasksSeq = useRef(0);

  // Refresh silently: unknown endpoints / network failures leave an empty list.
  const refreshTasks = useCallback(async () => {
    const seq = ++tasksSeq.current;
    try {
      const res = await api.listTasks(30);
      if (seq !== tasksSeq.current) return;
      setTasks(Array.isArray(res?.tasks) ? res.tasks : []);
    } catch {
      if (seq === tasksSeq.current) setTasks([]);
    }
  }, []);

  const online = !!health;

  useEffect(() => {
    if (online) void refreshTasks();
  }, [online, refreshTasks]);

  // --- Inputs ---------------------------------------------------------------
  const [prompt, setPrompt] = useState(DEFAULT_PROMPT);
  const [workpiecesText, setWorkpiecesText] = useState(() => String(loadPrefs().defaultWorkpieces));
  const [seed, setSeed] = useState<number>(() => loadPrefs().seed);
  /** Material id sent with generate requests; '' = auto-detect. */
  const [materialId, setMaterialId] = useState('');
  /**
   * Latest known task id (SSE `task` event, successful generate, restored task);
   * kept even when a generation fails so its AI log export stays reachable.
   */
  const [lastTaskId, setLastTaskId] = useState<string | null>(null);
  const workpieces = useMemo(() => clampWorkpieces(workpiecesText), [workpiecesText]);
  const handleWorkpiecesBlur = useCallback(() => {
    setWorkpiecesText((prev) => String(clampWorkpieces(prev)));
  }, []);

  // --- Reference image attachment + vision-capability check ------------------
  /** Image attached to the next generation (upload / drag-drop / paste), or null. */
  const [attachment, setAttachment] = useState<ImageAttachment | null>(null);
  /** Inline validation error for the last picked / dropped image. */
  const [imageError, setImageError] = useState<string | null>(null);
  /** True while files are dragged over the window (`.image-drop-overlay`). */
  const [dragActive, setDragActive] = useState(false);
  /** Mirrors `attachment` synchronously for async vision probes & event handlers. */
  const attachmentRef = useRef<ImageAttachment | null>(null);
  attachmentRef.current = attachment;
  /** Monotonic token: a newer attach / remove invalidates in-flight vision probes. */
  const visionSeqRef = useRef(0);

  const setAttachmentSafe = useCallback((next: ImageAttachment | null) => {
    attachmentRef.current = next;
    setAttachment(next);
  }, []);

  /** Probe POST /api/vision/check for one attachment and fold the result into its status. */
  const runVisionCheckFor = useCallback(
    async (target: ImageAttachment) => {
      const seq = ++visionSeqRef.current;
      setAttachmentSafe({ ...target, status: 'checking', reason: undefined });
      try {
        const res = await api.checkVision({});
        if (seq !== visionSeqRef.current) return;
        if (attachmentRef.current?.dataUrl !== target.dataUrl) return;
        const outcome = mapVisionResult(res);
        setAttachmentSafe({ ...target, status: outcome.status, vision: res, reason: outcome.reason });
      } catch (err) {
        if (seq !== visionSeqRef.current) return;
        if (attachmentRef.current?.dataUrl !== target.dataUrl) return;
        setAttachmentSafe({
          ...target,
          status: 'unknown',
          reason: `视觉能力检查失败：${errorMessage(err)}`,
        });
      }
    },
    [setAttachmentSafe],
  );

  /** Validate + read a picked/dropped/pasted file, then auto-run the vision check. */
  const attachImageFile = useCallback(
    async (file: File) => {
      const invalid = validateImageFile(file);
      if (invalid) {
        setImageError(invalid);
        notify('error', invalid);
        return;
      }
      setImageError(null);
      const token = ++visionSeqRef.current;
      try {
        const read = await readImageFile(file);
        if (visionSeqRef.current !== token) return; // superseded by a newer attach / remove
        const base: ImageAttachment = { ...read, status: 'checking' };
        attachmentRef.current = base;
        setAttachment(base);
        await runVisionCheckFor(base);
      } catch (err) {
        if (visionSeqRef.current !== token) return;
        const msg = errorMessage(err);
        setImageError(msg);
        notify('error', msg);
      }
    },
    [notify, runVisionCheckFor],
  );

  const removeAttachment = useCallback(() => {
    visionSeqRef.current += 1;
    setAttachmentSafe(null);
    setImageError(null);
  }, [setAttachmentSafe]);

  const dismissImageError = useCallback(() => setImageError(null), []);

  const runVisionCheck = useCallback(() => {
    const cur = attachmentRef.current;
    if (cur) void runVisionCheckFor(cur);
  }, [runVisionCheckFor]);

  // --- Pipeline artefacts ---------------------------------------------------
  const [taskId, setTaskId] = useState<string | null>(null);
  const [gen, setGen] = useState<GenerateResponse | null>(null);
  const [partRevision, setPartRevision] = useState(0);
  const [proc, setProc] = useState<ProcessResponse | null>(null);
  const [sim, setSim] = useState<SimulateResponse | null>(null);
  const [report, setReport] = useState<ReportResponse | null>(null);
  const [reportOpen, setReportOpen] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [settingsTab, setSettingsTab] = useState<SettingsTab>('general');

  const [stageState, setStageState] = useState<StageStates>(IDLE_STAGES);
  const [stageErrors, setStageErrors] = useState<StageErrors>({});
  const [demo, setDemo] = useState<DemoState>(IDLE_DEMO);

  const anyBusy = STAGE_ORDER.some((s) => stageState[s] === 'running');

  // --- Workbench stage mode, editors & line-verification gate ----------------
  /** Center workbench mode: 3D part preview / engineering drawing / line playback. */
  const [stageMode, setStageMode] = useState<StageMode>('part');
  /** True only after the user explicitly chose 验证产线回放 for the current generation. */
  const [lineConfirmed, setLineConfirmed] = useState(false);
  /** True while the 验证产线回放 / 暂不验证 choice card is waiting in the chat. */
  const [awaitingLineChoice, setAwaitingLineChoice] = useState(false);
  const [cadEditorOpen, setCadEditorOpen] = useState(false);
  const [drawingEditorOpen, setDrawingEditorOpen] = useState(false);
  const [stagePreviewOpen, setStagePreviewOpen] = useState(false);

  // --- Focus view & scene fullscreen (transient; never persisted) -------------
  /** Focus view: CSS-only folding of sidebar, right rail and composer (prefs untouched). */
  const [focusView, setFocusView] = useState(false);
  /** Scene fullscreen: hides all chrome and lets the center stage fill the window. */
  const [sceneFullscreen, setSceneFullscreen] = useState(false);
  /** Center stage element: receives the native Fullscreen API request in browsers. */
  const centerRef = useRef<HTMLElement>(null);
  /** True while the browser's native fullscreen is held by `centerRef`. */
  const browserFsRef = useRef(false);

  // --- AI chat transcript -----------------------------------------------------
  const [chat, setChat] = useState<ChatItem[]>([]);
  const [railTab, setRailTab] = useState<RailTab>('chat');

  // --- Playback clock -------------------------------------------------------
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(4);
  const [uiTime, setUiTime] = useState(0);
  const clockRef = useRef({ t: 0 });
  const speedRef = useRef(4);

  /** QA gate of the current generation: passed only when publishable + sheet present. */
  const gate = useMemo(() => lineGateOf(gen), [gen]);
  const gatePassed = gate.passed;
  /** Line playback / verification stages are unlocked only after explicit confirmation. */
  const lineGateOpen = gatePassed && lineConfirmed;

  useEffect(() => {
    speedRef.current = speed;
  }, [speed]);

  const plan = useMemo(() => {
    if (!sim) return null;
    return buildPlaybackPlan(sim.steps ?? [], sim.trace ?? []);
  }, [sim]);

  const duration = plan ? plan.duration : 0;
  const counts = useMemo<PlaybackCounts | null>(
    () => (plan ? countsAt(plan, uiTime) : null),
    [plan, uiTime],
  );
  /**
   * The playback bar (and with it the playback clock) exists only in the line
   * stage once the QA gate is confirmed and a playback plan is available.
   */
  const timelineVisible = stageMode === 'line' && lineGateOpen && !!plan;

  // Advance simulation time with requestAnimationFrame: speed = sim seconds per real second.
  useEffect(() => {
    if (!playing || duration <= 0) return;
    let raf = 0;
    let last = performance.now();
    let lastUi = 0;

    const tick = (now: number) => {
      const dt = Math.min(0.1, Math.max(0, (now - last) / 1000));
      last = now;
      const next = clockRef.current.t + dt * speedRef.current;
      if (next >= duration) {
        clockRef.current.t = duration;
        setUiTime(duration);
        setPlaying(false);
        return;
      }
      clockRef.current.t = next;
      if (now - lastUi >= 50) {
        lastUi = now;
        setUiTime(next);
      }
      raf = requestAnimationFrame(tick);
    };

    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [playing, duration]);

  // Leaving line playback (part / drawing / blocked placeholder) pauses the
  // clock; playback state and time are kept for when the user returns to line mode.
  useEffect(() => {
    if (playing && !timelineVisible) setPlaying(false);
  }, [playing, timelineVisible]);

  const getTime = useCallback(() => clockRef.current.t, []);

  const handleTogglePlay = useCallback(() => {
    if (!plan || duration <= 0) return;
    if (!lineGateOpen) {
      notify(
        'error',
        gatePassed ? '请先确认是否验证产线回放，再查看产线回放' : gateBlockedMessage(gen, gate),
      );
      setRailTab('chat');
      if (gatePassed) setAwaitingLineChoice(true);
      return;
    }
    if (stageMode !== 'line') setStageMode('line');
    if (playing) {
      setPlaying(false);
      return;
    }
    if (clockRef.current.t >= duration - 1e-3) {
      clockRef.current.t = 0;
      setUiTime(0);
    }
    setPlaying(true);
  }, [plan, duration, playing, stageMode, lineGateOpen, gatePassed, gen, gate, notify]);

  const handleSeek = useCallback(
    (t: number) => {
      const clamped = Math.min(duration, Math.max(0, Number.isFinite(t) ? t : 0));
      clockRef.current.t = clamped;
      setUiTime(clamped);
    },
    [duration],
  );

  const handleSpeedChange = useCallback((next: number) => {
    speedRef.current = next;
    setSpeed(next);
  }, []);

  /**
   * Mode switcher guard: 产线回放 requires a passed QA gate AND an explicit
   * 验证产线回放 confirmation. Blocked clicks explain why (toast + chat card).
   */
  const handleStageModeChange = useCallback(
    (mode: StageMode) => {
      if (mode === 'line') {
        if (!gatePassed) {
          notify('error', gateBlockedMessage(gen, gate));
          setRailTab('chat');
          return;
        }
        if (!lineConfirmed) {
          setRailTab('chat');
          setAwaitingLineChoice(true);
          notify('info', '需先确认验证产线回放：请在对话中选择「验证产线回放」或「暂不验证」');
          return;
        }
        setStageMode('line');
        return;
      }
      setStageMode(mode);
    },
    [gen, gate, gatePassed, lineConfirmed, notify],
  );

  const msgSeq = useRef(0);
  const nextMsgId = useCallback(
    (prefix: string) => `${prefix}-${Date.now().toString(36)}-${++msgSeq.current}`,
    [],
  );

  // Monotonic token: a new action, reset or restore invalidates in-flight work.
  const opSeqRef = useRef(0);
  const busyRef = useRef(false);
  const streamAbortRef = useRef<AbortController | null>(null);
  const mountedRef = useRef(true);
  const timersRef = useRef<Set<number>>(new Set());

  const addTimer = useCallback((fn: () => void, ms: number): number => {
    const id = window.setTimeout(() => {
      timersRef.current.delete(id);
      if (mountedRef.current) fn();
    }, ms);
    timersRef.current.add(id);
    return id;
  }, []);

  const cancelTimer = useCallback((id: number) => {
    window.clearTimeout(id);
    timersRef.current.delete(id);
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      opSeqRef.current += 1;
      streamAbortRef.current?.abort();
      timersRef.current.forEach((id) => window.clearTimeout(id));
      timersRef.current.clear();
    };
  }, []);

  const cancelInFlight = useCallback(() => {
    opSeqRef.current += 1;
    busyRef.current = false;
    streamAbortRef.current?.abort();
    streamAbortRef.current = null;
    timersRef.current.forEach((id) => window.clearTimeout(id));
    timersRef.current.clear();
  }, []);

  const patchChatItem = useCallback(
    (itemId: string, fn: (item: ChatAssistantItem) => ChatAssistantItem) => {
      setChat((prev) =>
        prev.map((it) => (it.id === itemId && it.role === 'assistant' ? fn(it) : it)),
      );
    },
    [],
  );

  const appendUserMessage = useCallback(
    (text: string, units: number, seedVal: number) => {
      const at = Date.now();
      setChat((prev) => [
        ...prev,
        { id: nextMsgId('user'), role: 'user', at, text, workpieces: units, seed: seedVal },
      ]);
    },
    [nextMsgId],
  );

  // --- Stage helpers ----------------------------------------------------------
  const clearStageError = useCallback((stage: Stage) => {
    setStageErrors((prev) => {
      if (!(stage in prev)) return prev;
      const next = { ...prev };
      delete next[stage];
      return next;
    });
  }, []);

  // Shared post-generate state reset for single-step and demo runs.
  const applyGenerateResult = useCallback((res: GenerateResponse) => {
    setGen(res);
    setPartRevision((r) => r + 1);
    setTaskId(res.task_id);
    if (res.task_id) setLastTaskId(res.task_id);
    setProc(null);
    setSim(null);
    setReport(null);
    setReportOpen(false);
    clockRef.current.t = 0;
    setUiTime(0);
    setPlaying(false);
    setStagePreviewOpen(false);
    // Gated flow: every fresh generation resets the line-verification choice;
    // a passed QA gate opens the explicit 验证 / 暂不验证 choice card.
    setLineConfirmed(false);
    setAwaitingLineChoice(qaPassed(res));
    // Show the engineering drawing stage right away (views + QA badge, or the blocked placeholder).
    setStageMode('drawing');
  }, []);

  /** Refresh the latest generate result card in the chat transcript after an edit. */
  const applyEditedToChat = useCallback((newGen: GenerateResponse) => {
    setChat((prev) => {
      let lastGenIdx = -1;
      prev.forEach((it, i) => {
        if (it.role === 'assistant' && it.kind === 'generate' && it.gen && !it.live) lastGenIdx = i;
      });
      const next: ChatItem[] = [];
      prev.forEach((it, i) => {
        if (it.role !== 'assistant') {
          next.push(it);
          return;
        }
        if (i === lastGenIdx) {
          next.push({
            ...it,
            gen: newGen,
            taskId: newGen.task_id || it.taskId || null,
            elapsedMs: sumAttemptMs(newGen) || it.elapsedMs,
            error: null,
            errorDetail: null,
          });
          return;
        }
        // A successful edit clears the backend's process / simulate / report stages.
        if (
          lastGenIdx >= 0 &&
          i > lastGenIdx &&
          (it.kind === 'process' || it.kind === 'simulate' || it.kind === 'report')
        ) {
          return;
        }
        next.push(it);
      });
      return next;
    });
  }, []);

  /**
   * Apply a successful /edit response (CAD or drawing): refresh the generation,
   * clear process / simulate / report artefacts, re-evaluate the QA gate and
   * return to the drawing stage. Blocks / report drawer are closed.
   */
  const handleEdited = useCallback(
    (newGen: GenerateResponse, kind: 'cad' | 'drawing') => {
      setGen(newGen);
      setPartRevision((r) => r + 1);
      if (newGen.task_id) {
        setTaskId(newGen.task_id);
        setLastTaskId(newGen.task_id);
      }
      setProc(null);
      setSim(null);
      setReport(null);
      setReportOpen(false);
      clockRef.current.t = 0;
      setUiTime(0);
      setPlaying(false);
      setStageState({ generate: 'done', process: 'idle', simulate: 'idle', report: 'idle' });
      setStageErrors({});
      setDemo(IDLE_DEMO);
      const passed = qaPassed(newGen);
      setLineConfirmed(false);
      setAwaitingLineChoice(passed);
      setStageMode('drawing');
      setCadEditorOpen(false);
      setDrawingEditorOpen(false);
      setStagePreviewOpen(false);
      applyEditedToChat(newGen);
      const rev = drawingRevision(newGen);
      const nextGate = lineGateOf(newGen);
      const qaLabel = nextGate.qa?.label || '';
      notify(
        passed ? 'ok' : 'info',
        passed
          ? `已应用${kind === 'cad' ? '参数/脚本' : '图纸'}修改 · 版本 ${rev}${qaLabel ? ` · ${qaLabel}` : ''} · 请确认是否验证产线回放`
          : `已应用${kind === 'cad' ? '参数/脚本' : '图纸'}修改 · 版本 ${rev} · 工程图仍需修正 QA 问题`,
      );
      void refreshTasks();
    },
    [applyEditedToChat, notify, refreshTasks],
  );

  /** Open the CAD editor for the current generation (guarded by script availability). */
  const openCadEditor = useCallback(
    (target?: GenerateResponse | null) => {
      const g = target ?? gen;
      if (!g) {
        notify('info', '请先生成模型，再编辑 CAD 参数');
        return;
      }
      if (!canEditCad(g)) {
        notify('info', '当前模型没有可编辑的 CAD 脚本，请重新生成模型后再编辑');
        return;
      }
      setStagePreviewOpen(false);
      setDrawingEditorOpen(false);
      setCadEditorOpen(true);
    },
    [gen, notify],
  );

  /** Open the drawing editor modal for the current generation. */
  const openDrawingEditor = useCallback(
    (target?: GenerateResponse | null) => {
      const g = target ?? gen;
      if (!g) {
        notify('info', '请先生成模型，再编辑图纸');
        return;
      }
      setStagePreviewOpen(false);
      setCadEditorOpen(false);
      setDrawingEditorOpen(true);
    },
    [gen, notify],
  );

  /**
   * Backend rejected process/simulate with 409 (QA gate): resync the task from
   * the server so the UI reflects its gate state, drop the line confirmation
   * and leave the line stage.
   */
  const resyncAfterGateReject = useCallback(
    async (tid: string | null) => {
      const id = tid || gen?.task_id || null;
      setLineConfirmed(false);
      setAwaitingLineChoice(false);
      setPlaying(false);
      setStageMode((prev) => (prev === 'line' ? 'drawing' : prev));
      if (!id) return;
      try {
        const detail = await api.getTask(id);
        if (!detail.generate) {
          void refreshTasks();
          return;
        }
        const fresh = detail.generate;
        setGen(fresh);
        applyEditedToChat(fresh);
        setProc(detail.process ?? null);
        setSim(detail.simulate ?? null);
        setReport(detail.report ?? null);
        setStageState({
          generate: 'done',
          process: detail.process ? 'done' : 'idle',
          simulate: detail.simulate ? 'done' : 'idle',
          report: detail.report ? 'done' : 'idle',
        });
        setStageMode(hasDrawingSvg(fresh) ? 'drawing' : 'part');
        void refreshTasks();
      } catch {
        // Keep the current artefacts; the 409 message is already surfaced by the failed stage card.
      }
    },
    [applyEditedToChat, gen, refreshTasks],
  );

  // --- Pipeline flows (append live AI messages to the chat) --------------------

  /**
   * Generate CAD: tries SSE first, transitions the live chat item into a
   * result card, and falls back to the synchronous POST + timed stage
   * animation when the stream fails before sending result/error.
   */
  const runGenerateFlow = useCallback(
    async (opts: {
      text: string;
      reuseTaskId: string | null;
      /** Selected material id, or null for auto-detection. */
      material: string | null;
      /** Reference image to send with this request (already passed the vision gate). */
      image?: { dataUrl: string; name: string } | null;
      opId: number;
      applyResult: (res: GenerateResponse) => void;
    }): Promise<FlowOutcome<GenerateResponse>> => {
      const { text, reuseTaskId, material, image, opId, applyResult } = opts;
      // Single request body shared by the SSE attempt and the sync fallback.
      // Image fields are only attached when a reference image passed the vision gate.
      const genReq: GenerateRequest = {
        prompt: text,
        task_id: reuseTaskId,
        material,
        ...(image ? { image_data_url: image.dataUrl, image_name: image.name } : {}),
      };
      const isCurrent = () => opSeqRef.current === opId;
      const startedAt = Date.now();
      const id = nextMsgId('gen');
      const live: ChatAssistantItem = {
        id,
        role: 'assistant',
        kind: 'generate',
        at: startedAt,
        live: true,
        startedAt,
        stages: initialGenStages(),
        codeTail: '',
        codeMode: 'skeleton',
        error: null,
        errorDetail: null,
        gen: null,
      };
      setChat((prev) => [...prev, live]);

      // Batch fast LLM deltas: flush at most every ~70 ms (~14 Hz).
      let deltaBuf = '';
      let deltaTimer: number | null = null;
      const flushDelta = () => {
        if (deltaTimer !== null) {
          window.clearTimeout(deltaTimer);
          deltaTimer = null;
        }
        if (!deltaBuf) return;
        const chunk = deltaBuf;
        deltaBuf = '';
        if (!isCurrent()) return;
        patchChatItem(id, (it) => ({
          ...it,
          codeTail: (it.codeTail ?? '') + chunk,
          codeMode: 'stream',
        }));
      };
      const queueDelta = (chunk: string) => {
        deltaBuf += chunk;
        if (deltaTimer !== null) return;
        deltaTimer = window.setTimeout(flushDelta, 70);
      };
      const stopDeltaTimer = () => {
        if (deltaTimer !== null) {
          window.clearTimeout(deltaTimer);
          deltaTimer = null;
        }
      };

      let sseResult: GenerateResponse | null = null;
      let sseSawError = false;
      let sseErrorDetail = '';
      // Task id announced by the SSE `task` event (kept for error-state log export).
      let sseTaskId = '';

      const onEvent = (event: string, data: unknown) => {
        if (!isCurrent()) return;
        if (event === 'attempt') return;
        if (event === 'task') {
          const tid =
            data && typeof data === 'object'
              ? (data as { task_id?: unknown }).task_id
              : undefined;
          if (typeof tid === 'string' && tid.trim()) {
            sseTaskId = tid.trim();
            setLastTaskId(sseTaskId);
            patchChatItem(id, (it) => ({ ...it, taskId: sseTaskId }));
          }
          return;
        }
        if (event === 'stage') {
          const ev = (data && typeof data === 'object' ? data : {}) as {
            stage?: unknown;
            status?: unknown;
            attempt?: unknown;
          };
          const retryingLlm =
            ev.stage === 'llm' && ev.status === 'start' && Number(ev.attempt) > 1;
          if (retryingLlm) {
            // A new LLM attempt streams a fresh script; drop the failed draft.
            deltaBuf = '';
            stopDeltaTimer();
          }
          patchChatItem(id, (it) => {
            const stages = applyGenerateStageEvent(it.stages, data);
            const next: ChatAssistantItem = { ...it, stages };
            if (retryingLlm) {
              next.codeTail = '';
              next.codeMode = 'skeleton';
            } else if (ev.stage === 'fallback' && !(it.codeTail ?? '').trim()) {
              next.codeMode = 'fallback';
            }
            return next;
          });
          return;
        }
        if (event === 'llm_delta') {
          const chunk =
            data && typeof data === 'object' ? (data as { text?: unknown }).text : undefined;
          if (typeof chunk === 'string' && chunk.length > 0) queueDelta(chunk);
          return;
        }
        if (event === 'result') {
          if (
            data &&
            typeof data === 'object' &&
            typeof (data as { task_id?: unknown }).task_id === 'string'
          ) {
            sseResult = data as GenerateResponse;
          }
          return;
        }
        if (event === 'error') {
          sseSawError = true;
          let detail = '';
          if (data && typeof data === 'object') {
            const rec = data as { detail?: unknown; task_id?: unknown };
            if (typeof rec.detail === 'string') detail = rec.detail;
            // Some backends attach the task id to the error payload as well.
            if (typeof rec.task_id === 'string' && rec.task_id.trim()) {
              sseTaskId = rec.task_id.trim();
              setLastTaskId(sseTaskId);
              patchChatItem(id, (it) => ({ ...it, taskId: sseTaskId }));
            }
          } else if (typeof data === 'string') {
            detail = data;
          }
          sseErrorDetail = detail.trim() || '生成失败';
        }
      };

      const finalizeSuccess = (res: GenerateResponse) => {
        const elapsed = Date.now() - startedAt;
        const resolvedTaskId = res.task_id || sseTaskId || null;
        // Apply pipeline state first so React batches it with hiding the overlay.
        applyResult(res);
        // A reference image that was sent is now stored with the task
        // (`input_image_url`): clear the composer attachment so it is never
        // silently re-sent; failures keep it for retry / removal.
        if (image && attachmentRef.current?.dataUrl === image.dataUrl) {
          visionSeqRef.current += 1;
          attachmentRef.current = null;
          setAttachment(null);
          setImageError(null);
        }
        patchChatItem(id, (it) => ({
          ...it,
          live: false,
          elapsedMs: elapsed,
          codeMode: 'none',
          gen: res,
          taskId: resolvedTaskId,
          error: null,
          errorDetail: null,
          stages: finalizeStages(it.stages, true, res),
        }));
      };

      const finalizeError = (msg: string, detail: string | null) => {
        const elapsed = Date.now() - startedAt;
        // Keep the task id when known (SSE `task` event or the reused task) so
        // the failed card can offer the AI log export.
        const errorTaskId = sseTaskId || reuseTaskId || null;
        setLastTaskId(errorTaskId);
        patchChatItem(id, (it) => ({
          ...it,
          live: false,
          elapsedMs: elapsed,
          codeMode: 'none',
          error: msg,
          errorDetail: detail && detail.trim() && detail.trim() !== msg ? detail.trim() : null,
          taskId: errorTaskId,
          stages: finalizeStages(it.stages, false, null),
        }));
      };

      // 1) SSE endpoint (falls through to sync POST when unavailable).
      const controller = new AbortController();
      streamAbortRef.current?.abort();
      streamAbortRef.current = controller;
      try {
        await api.generateStream(genReq, { onEvent, signal: controller.signal });
      } catch {
        // Decided below: a result/error event may already have arrived.
      }
      if (streamAbortRef.current === controller) streamAbortRef.current = null;
      if (!isCurrent()) {
        stopDeltaTimer();
        return { res: null, errorMsg: null, stale: true };
      }
      flushDelta();

      if (sseSawError) {
        // An explicit backend error is a failure — never silently fall back.
        const detail = sseErrorDetail || '生成失败';
        const msg = shortError(detail, 240);
        finalizeError(msg, detail);
        return { res: null, errorMsg: msg, stale: false };
      }
      if (sseResult) {
        const res = sseResult;
        finalizeSuccess(res);
        return { res, errorMsg: null, stale: false };
      }

      // 2) Sync fallback: deterministic timed stage animation around the POST.
      patchChatItem(id, (it) => ({
        ...it,
        stages: upsertStage(initialGenStages(), 'understand', 0, 'running'),
        codeTail: '',
        codeMode: 'skeleton',
      }));
      const syncTimers: number[] = [];
      const syncPlan: {
        at: number;
        done: [string, number];
        run?: [string, number];
        fallback?: boolean;
      }[] = [
        { at: 900, done: ['understand', 0], run: ['llm', 1] },
        { at: 3400, done: ['llm', 1], run: ['validate', 1] },
        { at: 4500, done: ['validate', 1], run: ['run', 1] },
        { at: 6600, done: ['run', 1], run: ['fallback', 0], fallback: true },
      ];
      syncPlan.forEach((step) => {
        syncTimers.push(
          addTimer(() => {
            if (!isCurrent()) return;
            patchChatItem(id, (it) => {
              let stages = upsertStage(it.stages, step.done[0], step.done[1], 'done');
              if (step.run) stages = upsertStage(stages, step.run[0], step.run[1], 'running');
              const next: ChatAssistantItem = { ...it, stages };
              if (step.fallback && !(it.codeTail ?? '').trim()) next.codeMode = 'fallback';
              return next;
            });
          }, step.at),
        );
      });
      const cancelSyncTimers = () => syncTimers.forEach((t) => cancelTimer(t));

      let syncRes: GenerateResponse | null = null;
      let syncErr: unknown = null;
      try {
        syncRes = await api.generate(genReq);
      } catch (err) {
        syncErr = err;
      }
      cancelSyncTimers();
      if (!isCurrent()) return { res: null, errorMsg: null, stale: true };
      if (syncRes) {
        finalizeSuccess(syncRes);
        return { res: syncRes, errorMsg: null, stale: false };
      }
      const msg = errorMessage(syncErr);
      finalizeError(msg, errorDetailOf(syncErr));
      return { res: null, errorMsg: msg, stale: false };
    },
    [addTimer, cancelTimer, nextMsgId, patchChatItem],
  );

  /** Advance mini stages 1..n-1 on timers while the real API call is in flight. */
  const playMiniStages = useCallback(
    (id: string, keys: readonly string[], stepMs: number, isCurrent: () => boolean) => {
      const timers: number[] = [];
      for (let i = 1; i < keys.length; i += 1) {
        timers.push(
          addTimer(() => {
            if (!isCurrent()) return;
            patchChatItem(id, (it) => {
              const stages = upsertStage(
                upsertStage(it.stages, keys[i - 1], 0, 'done'),
                keys[i],
                0,
                'running',
              );
              return { ...it, stages };
            });
          }, stepMs * i),
        );
      }
      return () => timers.forEach((t) => cancelTimer(t));
    },
    [addTimer, cancelTimer, patchChatItem],
  );

  const runMiniFlow = useCallback(
    async <T,>(spec: MiniSpec<T>): Promise<FlowOutcome<T>> => {
      const { kind, keys, stepMs, call, opId, applyResult, attach } = spec;
      const isCurrent = () => opSeqRef.current === opId;
      const startedAt = Date.now();
      const id = nextMsgId(kind);
      const live: ChatAssistantItem = {
        id,
        role: 'assistant',
        kind,
        at: startedAt,
        live: true,
        startedAt,
        stages: upsertStage(miniStages(keys), keys[0], 0, 'running'),
        error: null,
        errorDetail: null,
      };
      setChat((prev) => [...prev, live]);
      const clearAnim = playMiniStages(id, keys, stepMs, isCurrent);
      const outcome = await timedCall(call, stepMs * keys.length);
      clearAnim();
      if (!isCurrent()) return { res: null, errorMsg: null, stale: true };
      if (outcome.ok) {
        const res = outcome.value;
        applyResult(res);
        patchChatItem(id, (it) => ({
          ...it,
          live: false,
          elapsedMs: Date.now() - startedAt,
          stages: finalizeStages(it.stages, true),
          ...attach(res),
        }));
        return { res, errorMsg: null, stale: false };
      }
      const msg = errorMessage(outcome.error);
      patchChatItem(id, (it) => ({
        ...it,
        live: false,
        elapsedMs: Date.now() - startedAt,
        error: msg,
        errorDetail: errorDetailOf(outcome.error),
        stages: finalizeStages(it.stages, false),
      }));
      return { res: null, errorMsg: msg, stale: false, errorStatus: errorStatusOf(outcome.error) };
    },
    [nextMsgId, patchChatItem, playMiniStages],
  );

  const runProcessFlow = useCallback(
    (
      params: Record<string, unknown>,
      reuseTaskId: string | null,
      opId: number,
      applyResult: (res: ProcessResponse) => void,
    ) =>
      runMiniFlow<ProcessResponse>({
        kind: 'process',
        keys: PROCESS_STEPS,
        stepMs: 300,
        call: () => api.process({ params, task_id: reuseTaskId }),
        opId,
        applyResult,
        attach: (res) => ({ proc: res }),
      }),
    [runMiniFlow],
  );

  const runSimulateFlow = useCallback(
    (
      steps: ProcessResponse['steps'],
      units: number,
      reuseTaskId: string | null,
      seedVal: number,
      opId: number,
      applyResult: (res: SimulateResponse) => void,
    ) =>
      runMiniFlow<SimulateResponse>({
        kind: 'simulate',
        keys: SIMULATE_STEPS,
        stepMs: 340,
        call: () => api.simulate({ steps, workpieces: units, task_id: reuseTaskId, seed: seedVal }),
        opId,
        applyResult,
        attach: (res) => ({ sim: res }),
      }),
    [runMiniFlow],
  );

  const runReportFlow = useCallback(
    (taskIdForReport: string, opId: number, applyResult: (res: ReportResponse) => void) =>
      runMiniFlow<ReportResponse>({
        kind: 'report',
        keys: REPORT_STEPS,
        stepMs: 360,
        call: () => api.report(taskIdForReport),
        opId,
        applyResult,
        attach: (res) => ({ report: res }),
      }),
    [runMiniFlow],
  );

  // --- Pipeline actions -------------------------------------------------------
  /**
   * Composer / chat stage buttons while the generation is not confirmed:
   * re-open the 验证产线回放 choice card (no API call), or explain the QA block.
   */
  const promptLineChoice = useCallback(
    (message = '请先确认是否验证产线回放') => {
      setRailTab('chat');
      if (!gen) {
        notify('info', '请先生成模型');
        return;
      }
      if (!qaPassed(gen)) {
        notify('error', gateBlockedMessage(gen, gate));
        return;
      }
      setAwaitingLineChoice(true);
      notify('info', message);
    },
    [gen, gate, notify],
  );

  const handleGenerate = useCallback(async () => {
    const text = prompt.trim();
    if (!text) {
      notify('error', '请先输入零件描述');
      return;
    }
    // Reference-image gate: never call the API with an unverified / unsupported image.
    const gateInfo = attachmentGate(attachment);
    if (!gateInfo.ok) {
      notify(gateInfo.kind, gateInfo.message);
      return;
    }
    if (busyRef.current) return;
    busyRef.current = true;
    const opId = ++opSeqRef.current;
    const reuseTask = taskId;
    const image = attachment ? { dataUrl: attachment.dataUrl, name: attachment.name } : null;
    setRailTab('chat');
    setDemo(IDLE_DEMO);
    setAwaitingLineChoice(false);
    setLineConfirmed(false);
    setCadEditorOpen(false);
    setDrawingEditorOpen(false);
    setStagePreviewOpen(false);
    clearStageError('generate');
    setStageState((prev) => ({ ...prev, generate: 'running' }));
    appendUserMessage(text, workpieces, seed);
    try {
      const outcome = await runGenerateFlow({
        text,
        reuseTaskId: reuseTask,
        material: materialId || null,
        image,
        opId,
        applyResult: applyGenerateResult,
      });
      if (outcome.stale) return;
      if (outcome.res) {
        const passed = qaPassed(outcome.res);
        setStageState({ generate: 'done', process: 'idle', simulate: 'idle', report: 'idle' });
        setStageErrors({});
        const srcLabel = outcome.res.source === 'llm' ? 'LLM 生成' : '兜底缓存';
        notify(
          passed ? 'ok' : 'error',
          passed
            ? `模型与工程图已生成（${srcLabel}）· QA 通过，请确认是否验证产线回放`
            : `模型已生成（${srcLabel}），但工程图未通过 QA 门禁，产线回放已阻止`,
        );
        void refreshTasks();
      } else {
        const msg = outcome.errorMsg ?? '生成失败';
        setStageState((prev) => ({ ...prev, generate: 'error' }));
        setStageErrors((prev) => ({ ...prev, generate: msg }));
        notify('error', `生成模型失败：${msg}`);
      }
    } finally {
      if (opSeqRef.current === opId) busyRef.current = false;
    }
  }, [
    prompt,
    attachment,
    taskId,
    workpieces,
    seed,
    materialId,
    notify,
    clearStageError,
    refreshTasks,
    appendUserMessage,
    runGenerateFlow,
    applyGenerateResult,
  ]);

  const handleProcess = useCallback(async () => {
    if (!gen) return;
    if (busyRef.current) return;
    // Gate: QA must pass and the user must have confirmed 验证产线回放.
    if (!qaPassed(gen)) {
      notify('error', gateBlockedMessage(gen, gate));
      setRailTab('chat');
      return;
    }
    if (!lineConfirmed) {
      promptLineChoice();
      return;
    }
    busyRef.current = true;
    const opId = ++opSeqRef.current;
    const reuseTask = taskId;
    setRailTab('chat');
    setDemo(IDLE_DEMO);
    clearStageError('process');
    setStageState((prev) => ({ ...prev, process: 'running' }));
    try {
      const outcome = await runProcessFlow(gen.params, reuseTask, opId, (res) => {
        setProc(res);
        setSim(null);
        setReport(null);
        setReportOpen(false);
        clockRef.current.t = 0;
        setUiTime(0);
        setPlaying(false);
        setStageMode('line');
      });
      if (outcome.stale) return;
      if (outcome.res) {
        setStageState({ generate: 'done', process: 'done', simulate: 'idle', report: 'idle' });
        setStageErrors({});
        notify('ok', `已生成 ${outcome.res.steps.length} 道工序`);
        void refreshTasks();
      } else {
        const msg = outcome.errorMsg ?? '生成工序失败';
        setStageState((prev) => ({ ...prev, process: 'error' }));
        setStageErrors((prev) => ({ ...prev, process: msg }));
        notify('error', `生成工序失败：${msg}`);
        if (outcome.errorStatus === 409) void resyncAfterGateReject(reuseTask);
      }
    } finally {
      if (opSeqRef.current === opId) busyRef.current = false;
    }
  }, [
    gen,
    gate,
    lineConfirmed,
    taskId,
    notify,
    promptLineChoice,
    clearStageError,
    refreshTasks,
    runProcessFlow,
    resyncAfterGateReject,
  ]);

  const handleSimulate = useCallback(async () => {
    if (!gen) return;
    if (busyRef.current) return;
    if (!qaPassed(gen)) {
      notify('error', gateBlockedMessage(gen, gate));
      setRailTab('chat');
      return;
    }
    if (!lineConfirmed) {
      promptLineChoice();
      return;
    }
    if (!proc) {
      notify('info', '请先生成工序，再运行仿真');
      return;
    }
    busyRef.current = true;
    const opId = ++opSeqRef.current;
    const reuseTask = taskId;
    const units = clampWorkpieces(workpiecesText);
    setRailTab('chat');
    setDemo(IDLE_DEMO);
    clearStageError('simulate');
    setStageState((prev) => ({ ...prev, simulate: 'running' }));
    try {
      const outcome = await runSimulateFlow(proc.steps, units, reuseTask, seed, opId, (res) => {
        setSim(res);
        if (res.task_id) {
          setTaskId(res.task_id);
          setLastTaskId(res.task_id);
        }
        setReport(null);
        setReportOpen(false);
        // Auto: switch to line mode, reset to t=0 and start playing at 4×.
        clockRef.current.t = 0;
        setUiTime(0);
        speedRef.current = 4;
        setSpeed(4);
        setStageMode('line');
        setPlaying(true);
      });
      if (outcome.stale) return;
      if (outcome.res) {
        setStageState({ generate: 'done', process: 'done', simulate: 'done', report: 'idle' });
        setStageErrors({});
        const realSim = outcome.res.meta?.source === 'sim';
        notify(
          realSim ? 'ok' : 'info',
          realSim ? '仿真完成 · 数据来自真实 sim' : '仿真完成 · 使用本地兜底轨迹',
        );
        void refreshTasks();
      } else {
        const msg = outcome.errorMsg ?? '运行仿真失败';
        setStageState((prev) => ({ ...prev, simulate: 'error' }));
        setStageErrors((prev) => ({ ...prev, simulate: msg }));
        notify('error', `运行仿真失败：${msg}`);
        if (outcome.errorStatus === 409) void resyncAfterGateReject(reuseTask);
      }
    } finally {
      if (opSeqRef.current === opId) busyRef.current = false;
    }
  }, [
    gen,
    gate,
    lineConfirmed,
    proc,
    taskId,
    workpiecesText,
    seed,
    notify,
    promptLineChoice,
    clearStageError,
    refreshTasks,
    runSimulateFlow,
    resyncAfterGateReject,
  ]);

  const handleReport = useCallback(async () => {
    const tid = sim?.task_id || taskId;
    if (!sim || !tid) {
      notify('info', '请先运行仿真，再生成报告');
      return;
    }
    if (!lineGateOpen) {
      notify(
        'error',
        gatePassed ? '请先确认是否验证产线回放，再生成报告' : gateBlockedMessage(gen, gate),
      );
      return;
    }
    if (busyRef.current) return;
    busyRef.current = true;
    const opId = ++opSeqRef.current;
    setRailTab('chat');
    setDemo(IDLE_DEMO);
    clearStageError('report');
    setStageState((prev) => ({ ...prev, report: 'running' }));
    try {
      const outcome = await runReportFlow(tid, opId, (res) => {
        setReport(res);
        setReportOpen(true);
      });
      if (outcome.stale) return;
      if (outcome.res) {
        setStageState((prev) => ({ ...prev, report: 'done' }));
        notify('ok', `报告已生成：${outcome.res.verdict_label || outcome.res.verdict}`);
        void refreshTasks();
      } else {
        const msg = outcome.errorMsg ?? '生成报告失败';
        setStageState((prev) => ({ ...prev, report: 'error' }));
        setStageErrors((prev) => ({ ...prev, report: msg }));
        notify('error', `生成报告失败：${msg}`);
      }
    } finally {
      if (opSeqRef.current === opId) busyRef.current = false;
    }
  }, [
    sim,
    taskId,
    notify,
    lineGateOpen,
    gatePassed,
    gen,
    gate,
    clearStageError,
    refreshTasks,
    runReportFlow,
  ]);

  /**
   * Line-verification chain (生成工序 → 运行仿真 → 生成报告) executed only after
   * the user confirmed 验证产线回放. Stages whose artefacts already exist are
   * skipped. The caller owns busyRef + opId.
   */
  const runLineStages = useCallback(
    async (
      opId: number,
      g: GenerateResponse,
      startProc: ProcessResponse | null,
      startSim: SimulateResponse | null,
      startReport: ReportResponse | null,
    ): Promise<'done' | 'error' | 'stale'> => {
      const tid = g.task_id || taskId;
      const units = clampWorkpieces(workpiecesText);
      const seedVal = seed;
      const isCurrent = () => opSeqRef.current === opId;

      const fail = (stage: Stage, msg: string, status?: number) => {
        setStageState((prev) => ({ ...prev, [stage]: 'error' }));
        setStageErrors((prev) => ({ ...prev, [stage]: msg }));
        setDemo({
          active: false,
          stage: null,
          done: false,
          error: `${STAGE_LABELS[stage]}失败：${msg}`,
        });
        notify('error', `产线验证中断：${STAGE_LABELS[stage]}失败`);
        void refreshTasks();
        // 409 from the backend QA gate: resync the task and drop the confirmation.
        if (status === 409) void resyncAfterGateReject(tid);
      };

      let currentProc = startProc;
      let currentSim = startSim;
      let currentReport = startReport;
      setRailTab('chat');
      setStageMode('line');
      setReportOpen(false);

      // 1) Process plan ---------------------------------------------------------
      if (!currentProc) {
        clearStageError('process');
        setDemo({ active: true, stage: 'process', done: false, error: null });
        setStageState({
          generate: 'done',
          process: 'running',
          simulate: 'idle',
          report: 'idle',
        });
        const pOutcome = await runProcessFlow(g.params, tid, opId, (res) => {
          setProc(res);
          setSim(null);
          setReport(null);
          clockRef.current.t = 0;
          setUiTime(0);
          setPlaying(false);
        });
        if (pOutcome.stale || !isCurrent()) return 'stale';
        if (!pOutcome.res) {
          fail('process', pOutcome.errorMsg ?? '生成工序失败', pOutcome.errorStatus);
          return 'error';
        }
        currentProc = pOutcome.res;
        currentSim = null;
        currentReport = null;
        setStageState({ generate: 'done', process: 'done', simulate: 'idle', report: 'idle' });
        setStageErrors({});
      }

      // 2) Simulate -------------------------------------------------------------
      if (!currentSim) {
        clearStageError('simulate');
        setDemo({ active: true, stage: 'simulate', done: false, error: null });
        setStageState({
          generate: 'done',
          process: 'done',
          simulate: 'running',
          report: 'idle',
        });
        const sOutcome = await runSimulateFlow(currentProc.steps, units, tid, seedVal, opId, (res) => {
          setSim(res);
          if (res.task_id) {
            setTaskId(res.task_id);
            setLastTaskId(res.task_id);
          }
          setReport(null);
          setReportOpen(false);
          clockRef.current.t = 0;
          setUiTime(0);
          speedRef.current = 4;
          setSpeed(4);
          setStageMode('line');
          setPlaying(true);
        });
        if (sOutcome.stale || !isCurrent()) return 'stale';
        if (!sOutcome.res) {
          fail('simulate', sOutcome.errorMsg ?? '运行仿真失败', sOutcome.errorStatus);
          return 'error';
        }
        currentSim = sOutcome.res;
        currentReport = null;
        setStageState({ generate: 'done', process: 'done', simulate: 'done', report: 'idle' });
        setStageErrors({});
        const realSim = sOutcome.res.meta?.source === 'sim';
        notify(
          realSim ? 'ok' : 'info',
          realSim ? '仿真完成 · 数据来自真实 sim' : '仿真完成 · 使用本地兜底轨迹',
        );
        void refreshTasks();
      }

      // 3) Report ---------------------------------------------------------------
      if (!currentReport) {
        clearStageError('report');
        setDemo({ active: true, stage: 'report', done: false, error: null });
        setStageState({
          generate: 'done',
          process: 'done',
          simulate: 'done',
          report: 'running',
        });
        const reportTid = currentSim.task_id || g.task_id || taskId || '';
        const rOutcome = await runReportFlow(reportTid, opId, (res) => {
          setReport(res);
          setReportOpen(true);
        });
        if (rOutcome.stale || !isCurrent()) return 'stale';
        if (!rOutcome.res) {
          fail('report', rOutcome.errorMsg ?? '生成报告失败');
          return 'error';
        }
        currentReport = rOutcome.res;
      }

      setStageState({ generate: 'done', process: 'done', simulate: 'done', report: 'done' });
      setDemo({ active: false, stage: null, done: true, error: null });
      notify('ok', `一键演示完成：${currentReport.verdict_label || currentReport.verdict}`);
      void refreshTasks();
      return 'done';
    },
    [
      taskId,
      workpiecesText,
      seed,
      notify,
      refreshTasks,
      clearStageError,
      runProcessFlow,
      runSimulateFlow,
      runReportFlow,
      resyncAfterGateReject,
    ],
  );

  /** Choice card primary action: confirm 验证产线回放 and run the remaining stages. */
  const verifyLine = useCallback(async () => {
    if (!gen) return;
    if (!qaPassed(gen)) {
      setAwaitingLineChoice(false);
      notify('error', gateBlockedMessage(gen, gate));
      return;
    }
    if (busyRef.current) return;
    busyRef.current = true;
    const opId = ++opSeqRef.current;
    const g = gen;
    setLineConfirmed(true);
    setAwaitingLineChoice(false);
    setStageErrors({});
    try {
      await runLineStages(opId, g, proc, sim, report);
    } finally {
      if (opSeqRef.current === opId) busyRef.current = false;
    }
  }, [gen, gate, proc, sim, report, notify, runLineStages]);

  /** Choice card secondary action: 暂不验证 — keep the gate closed, run nothing. */
  const dismissChoice = useCallback(() => {
    setAwaitingLineChoice(false);
    notify('info', '已暂不验证产线回放；可稍后点击「一键演示」或模式栏「产线回放」重新选择');
  }, [notify]);

  /**
   * 一键演示: without a generation it runs 生成模型 + 工程图 QA and STOPS at the
   * 验证产线回放 choice (never auto-runs 工艺/仿真). With a passed, unconfirmed
   * generation it only re-opens the choice card; once confirmed it runs the
   * remaining line-verification stages.
   */
  const handleDemo = useCallback(async () => {
    const text = prompt.trim();
    if (!text) {
      notify('error', '请先输入零件描述');
      return;
    }
    // Reference-image gate: block 一键演示 instead of silently generating text-only.
    const gateInfo = attachmentGate(attachment);
    if (!gateInfo.ok) {
      notify(gateInfo.kind, gateInfo.message);
      return;
    }
    if (busyRef.current) return;

    // Existing generation: the QA gate always comes first (legacy / blocked tasks never call process/simulate).
    if (gen && !qaPassed(gen)) {
      setRailTab('chat');
      notify('error', gateBlockedMessage(gen, gate));
      return;
    }

    // QA passed but not confirmed yet: only re-open the choice card, never call process/simulate directly.
    if (gen && !lineConfirmed) {
      setRailTab('chat');
      setAwaitingLineChoice(true);
      notify('info', 'CAD 与工程图已通过 QA，请先确认是否验证产线回放');
      return;
    }

    // Confirmed generation: run the remaining line-verification stages.
    if (gen && lineConfirmed) {
      setRailTab('chat');
      if (proc && sim && report) {
        setStageMode('line');
        setReportOpen(true);
        notify('info', '产线验证已完成，可查看产线回放或报告');
        return;
      }
      busyRef.current = true;
      const opId = ++opSeqRef.current;
      setStageErrors({});
      try {
        await runLineStages(opId, gen, proc, sim, report);
      } finally {
        if (opSeqRef.current === opId) busyRef.current = false;
      }
      return;
    }

    // Phase 1: generate CAD + drawing QA, then stop and ask the user.
    busyRef.current = true;
    const opId = ++opSeqRef.current;
    const units = clampWorkpieces(workpiecesText);
    const seedVal = seed;
    setRailTab('chat');
    setReportOpen(false);
    setStageErrors({});
    setAwaitingLineChoice(false);
    setLineConfirmed(false);
    setCadEditorOpen(false);
    setDrawingEditorOpen(false);
    setStagePreviewOpen(false);
    setDemo({ active: true, stage: 'generate', done: false, error: null });
    setStageState({ generate: 'running', process: 'idle', simulate: 'idle', report: 'idle' });
    appendUserMessage(text, units, seedVal);

    const fail = (stage: Stage, msg: string) => {
      setStageState((prev) => ({ ...prev, [stage]: 'error' }));
      setStageErrors((prev) => ({ ...prev, [stage]: msg }));
      setDemo({
        active: false,
        stage: null,
        done: false,
        error: `${STAGE_LABELS[stage]}失败：${msg}`,
      });
      notify('error', `一键演示中断：${STAGE_LABELS[stage]}失败`);
      void refreshTasks();
    };

    try {
      const gOutcome = await runGenerateFlow({
        text,
        reuseTaskId: null,
        material: materialId || null,
        image: attachment ? { dataUrl: attachment.dataUrl, name: attachment.name } : null,
        opId,
        applyResult: applyGenerateResult,
      });
      if (gOutcome.stale) return;
      const g = gOutcome.res;
      if (!g) {
        fail('generate', gOutcome.errorMsg ?? '生成失败');
        return;
      }
      // Generation + drawing QA finished; stop here — the user decides whether to verify the line.
      setStageState({ generate: 'done', process: 'idle', simulate: 'idle', report: 'idle' });
      setStageErrors({});
      if (qaPassed(g)) {
        setDemo({ active: false, stage: null, done: false, error: null });
        notify('ok', '模型与工程图已通过 QA 门禁，请确认是否验证产线回放');
      } else {
        setDemo({
          active: false,
          stage: null,
          done: false,
          error: '工程图未通过 QA 门禁，产线回放已阻止',
        });
        notify('error', '工程图未通过 QA 门禁，产线回放已阻止，请编辑修正或重新生成');
      }
      void refreshTasks();
    } finally {
      if (opSeqRef.current === opId) busyRef.current = false;
    }
  }, [
    prompt,
    attachment,
    workpiecesText,
    seed,
    materialId,
    gen,
    lineConfirmed,
    proc,
    sim,
    report,
    gate,
    notify,
    refreshTasks,
    appendUserMessage,
    runGenerateFlow,
    runLineStages,
    applyGenerateResult,
  ]);

  // --- New task / restore / history --------------------------------------------
  const resetToNewTask = useCallback(() => {
    cancelInFlight();
    setTaskId(null);
    setLastTaskId(null);
    setGen(null);
    setProc(null);
    setSim(null);
    setReport(null);
    setReportOpen(false);
    setPrompt(DEFAULT_PROMPT);
    setWorkpiecesText(String(prefs.defaultWorkpieces));
    setSeed(prefs.seed);
    setMaterialId('');
    clockRef.current.t = 0;
    setUiTime(0);
    setPlaying(false);
    setStageMode('part');
    setLineConfirmed(false);
    setAwaitingLineChoice(false);
    setCadEditorOpen(false);
    setDrawingEditorOpen(false);
    setStagePreviewOpen(false);
    setStageState(IDLE_STAGES);
    setStageErrors({});
    setDemo(IDLE_DEMO);
    setChat([]);
    setRailTab('chat');
    // A new task starts without a pending reference image (it is never re-sent silently).
    visionSeqRef.current += 1;
    setAttachmentSafe(null);
    setImageError(null);
  }, [prefs.defaultWorkpieces, prefs.seed, cancelInFlight, setAttachmentSafe]);

  // Shared by history clicks and project import. Never auto-plays.
  const restoreState = useCallback(
    (p: RestoreInput) => {
      const simWp = p.sim?.meta?.workpieces;
      const nextWp =
        typeof simWp === 'number' && Number.isFinite(simWp)
          ? simWp
          : typeof p.workpieces === 'number' && Number.isFinite(p.workpieces)
            ? p.workpieces
            : clampWorkpieces(workpiecesText);
      const seed0 =
        p.sim && Array.isArray(p.sim.meta?.seeds) && p.sim.meta.seeds.length > 0
          ? p.sim.meta.seeds[0]
          : undefined;
      const nextSeed =
        typeof seed0 === 'number' && Number.isFinite(seed0)
          ? seed0
          : typeof p.seed === 'number' && Number.isFinite(p.seed)
            ? p.seed
            : prefs.seed;
      const restoredWp = clampWorkpieces(nextWp);
      const restoredSeed = Math.max(0, Math.round(nextSeed));
      const atMs = p.at ? Date.parse(p.at) : NaN;
      const at = Number.isFinite(atMs) ? atMs : Date.now();

      cancelInFlight();
      // Restored / imported tasks never carry the composer attachment: any
      // reference image of the task is shown read-only from gen.input_image_url.
      visionSeqRef.current += 1;
      setAttachmentSafe(null);
      setImageError(null);
      setPrompt(p.prompt);
      setWorkpiecesText(String(restoredWp));
      setSeed(restoredSeed);
      // Restore the material recorded on the historical generate result (if any).
      const restoredMaterial = p.gen?.material?.id;
      setMaterialId(typeof restoredMaterial === 'string' ? restoredMaterial : '');
      setTaskId(p.taskId);
      setLastTaskId(p.taskId ?? p.gen?.task_id ?? null);
      setGen(p.gen);
      setProc(p.proc);
      setSim(p.sim);
      setReport(p.report);
      setPartRevision((r) => r + 1);
      clockRef.current.t = 0;
      setUiTime(0);
      setPlaying(false);
      // Restored tasks: a simulate payload means the line was already verified.
      // Without simulate, a passed QA gate re-opens the 验证产线回放 choice card.
      const restoredGatePassed = qaPassed(p.gen);
      const restoredLineConfirmed = !!p.sim;
      setLineConfirmed(restoredLineConfirmed);
      setAwaitingLineChoice(restoredGatePassed && !p.sim);
      setStageMode(restoredGatePassed && p.sim ? 'line' : p.gen ? 'drawing' : 'part');
      setCadEditorOpen(false);
      setDrawingEditorOpen(false);
      setStagePreviewOpen(false);
      setStageState({
        generate: p.gen ? 'done' : 'idle',
        process: p.proc ? 'done' : 'idle',
        simulate: p.sim ? 'done' : 'idle',
        report: p.report ? 'done' : 'idle',
      });
      setStageErrors({});
      setDemo(IDLE_DEMO);
      setReportOpen(false);
      setSettingsOpen(false);
      // Static transcript rebuilt from the restored payloads (no animation).
      const restoredChat = buildRestoredChat(
        {
          prompt: p.prompt,
          workpieces: restoredWp,
          seed: restoredSeed,
          at,
          gen: p.gen,
          proc: p.proc,
          sim: p.sim,
          report: p.report,
        },
        nextMsgId,
      );
      // History tasks that failed before producing any result (status "created",
      // no generate payload): show clear context + retry/config entry points
      // instead of an apparently empty transcript.
      if (!p.gen && p.taskId) {
        restoredChat.push({
          id: nextMsgId('empty'),
          role: 'assistant',
          kind: 'generate',
          at,
          live: false,
          startedAt: at,
          stages: [],
          gen: null,
          taskId: p.taskId,
          error:
            '该记录没有生成结果（可能生成失败或被中断），未保存模型与工程图。可点击「重试」重新生成；若提示离线缓存或未配置，请先到「设置 → 模型」配置 LLM。',
          errorDetail: null,
        });
      }
      setChat(restoredChat);
      setRailTab('chat');
    },
    [workpiecesText, prefs.seed, cancelInFlight, nextMsgId, setAttachmentSafe],
  );

  const handleOpenTask = useCallback(
    async (id: string) => {
      try {
        const detail = await api.getTask(id);
        restoreState({
          taskId: detail.id || id,
          prompt: typeof detail.prompt === 'string' ? detail.prompt : '',
          at: detail.created_at ?? null,
          gen: detail.generate ?? null,
          proc: detail.process ?? null,
          sim: detail.simulate ?? null,
          report: detail.report ?? null,
        });
        void refreshTasks();
      } catch (err) {
        notify('error', `加载记录失败：${errorMessage(err)}`);
        void refreshTasks();
      }
    },
    [restoreState, refreshTasks, notify],
  );

  const handleDeleteTask = useCallback(
    async (id: string) => {
      if (!window.confirm('删除这条记录？')) return;
      try {
        await api.deleteTask(id);
      } catch (err) {
        notify('error', `删除失败：${errorMessage(err)}`);
        void refreshTasks();
        return;
      }
      setTasks((prev) => prev.filter((t) => t.id !== id));
      if (taskId === id) resetToNewTask();
      notify('ok', '记录已删除');
      void refreshTasks();
    },
    [taskId, resetToNewTask, refreshTasks, notify],
  );

  // --- Project file (.aifab.json) ----------------------------------------------
  const canExport = !!(taskId || gen || proc || sim || report);

  // Export goes through the backend (`POST /api/export/file`) into
  // `<data>/exports/virtual-path-project-<stamp>.aifab.json`; the feedback toast
  // offers 打开导出文件夹 on the desktop host.
  const handleExportProject = useCallback(async () => {
    if (!taskId && !gen && !proc && !sim && !report) return;
    const file = buildProjectFile({ taskId, prompt, workpieces, seed, gen, proc, sim, report });
    let detail: ExportFeedbackDetail;
    try {
      const res = await api.exportTextFile({
        filename: projectExportName(),
        content: JSON.stringify(file, null, 2),
      });
      detail = { ok: true, result: res, label: '导出工程' };
    } catch (err) {
      detail = { ok: false, error: errorMessage(err), label: '导出工程' };
    }
    window.dispatchEvent(new CustomEvent<ExportFeedbackDetail>(EXPORT_RESULT_EVENT, { detail }));
  }, [taskId, prompt, workpieces, seed, gen, proc, sim, report]);

  const handleImportFile = useCallback(
    async (file: File) => {
      let text = '';
      try {
        text = await file.text();
      } catch {
        notify('error', '工程文件无效');
        return;
      }
      const parsed = parseProjectFile(text, { workpieces, seed: prefs.seed });
      if (!parsed) {
        notify('error', '工程文件无效');
        return;
      }
      restoreState({
        taskId: parsed.task_id,
        prompt: parsed.prompt,
        workpieces: parsed.workpieces,
        seed: parsed.seed,
        gen: parsed.generate,
        proc: parsed.process,
        sim: parsed.simulate,
        report: parsed.report,
      });
      notify('ok', '工程已导入');
      void refreshTasks();
    },
    [workpieces, prefs.seed, restoreState, notify, refreshTasks],
  );

  // --- Settings / modal callbacks ----------------------------------------------
  const openSettings = useCallback((tab: SettingsTab = 'general') => {
    setSettingsTab(tab);
    setSettingsOpen(true);
  }, []);
  const closeSettings = useCallback(() => setSettingsOpen(false), []);
  const closeReport = useCallback(() => setReportOpen(false), []);
  const handleSettingsSaved = useCallback(() => {
    void checkHealth();
    // The LLM model / mode may have changed: re-probe vision for a pending reference image.
    const cur = attachmentRef.current;
    if (cur) void runVisionCheckFor(cur);
  }, [checkHealth, runVisionCheckFor]);

  const toggleSidebar = useCallback(() => {
    persistPrefs({ ...prefs, sidebarCollapsed: !prefs.sidebarCollapsed });
  }, [persistPrefs, prefs]);

  // --- Panel folding (persisted), focus view & scene fullscreen (transient) ---
  const collapseRail = useCallback(() => {
    if (!prefs.railCollapsed) persistPrefs({ ...prefs, railCollapsed: true });
  }, [persistPrefs, prefs]);

  const expandRail = useCallback(
    (nextTab?: RailTab) => {
      if (nextTab) setRailTab(nextTab);
      if (prefs.railCollapsed) persistPrefs({ ...prefs, railCollapsed: false });
    },
    [persistPrefs, prefs],
  );

  const toggleComposer = useCallback(() => {
    persistPrefs({ ...prefs, composerCollapsed: !prefs.composerCollapsed });
  }, [persistPrefs, prefs]);

  const toggleFocusView = useCallback(() => setFocusView((v) => !v), []);
  const exitFocusView = useCallback(() => setFocusView(false), []);

  const enterSceneFullscreen = useCallback(() => {
    if (sceneFullscreen) return;
    setSceneFullscreen(true);
    if (isDesktop) {
      // Desktop host: the launcher expands the borderless window to the full
      // monitor bounds; the browser Fullscreen API is never used there.
      desktopEnterFullscreen();
      return;
    }
    const el = centerRef.current;
    const request = el?.requestFullscreen;
    if (el && typeof request === 'function') {
      try {
        const pending = request.call(el) as Promise<void> | undefined;
        if (pending && typeof pending.catch === 'function') {
          pending.catch(() => {
            // Native fullscreen rejected / unsupported: keep the CSS app-level fullscreen.
            browserFsRef.current = false;
          });
        }
      } catch {
        // Unsupported: the CSS app-level fullscreen still fills the browser window.
      }
    }
  }, [sceneFullscreen, isDesktop, desktopEnterFullscreen]);

  const exitSceneFullscreen = useCallback(() => {
    if (!sceneFullscreen) return;
    setSceneFullscreen(false);
    if (isDesktop) {
      desktopExitFullscreen();
      return;
    }
    browserFsRef.current = false;
    if (document.fullscreenElement) {
      try {
        const pending = document.exitFullscreen?.() as Promise<void> | undefined;
        pending?.catch?.(() => {});
      } catch {
        // Already out of native fullscreen.
      }
    }
  }, [sceneFullscreen, isDesktop, desktopExitFullscreen]);

  const toggleSceneFullscreen = useCallback(() => {
    if (sceneFullscreen) exitSceneFullscreen();
    else enterSceneFullscreen();
  }, [sceneFullscreen, enterSceneFullscreen, exitSceneFullscreen]);

  // Native browser fullscreen can end without our exit button (Esc / browser
  // UI): mirror that into the app-level state. Rejections never trip this
  // because browserFsRef only becomes true once our element is fullscreen.
  useEffect(() => {
    const onChange = () => {
      const el = centerRef.current;
      if (document.fullscreenElement && el && document.fullscreenElement === el) {
        browserFsRef.current = true;
        return;
      }
      if (browserFsRef.current) {
        browserFsRef.current = false;
        setSceneFullscreen(false);
      }
    };
    document.addEventListener('fullscreenchange', onChange);
    return () => document.removeEventListener('fullscreenchange', onChange);
  }, []);

  const applySettingsPrefs = useCallback(
    (next: Prefs) => {
      const clean = sanitizePrefs(next, prefs);
      persistPrefs(clean);
      // The seed applies to the next simulation right away.
      setSeed(clean.seed);
      // Default workpieces only applies when no task is active.
      if (
        clean.defaultWorkpieces !== prefs.defaultWorkpieces &&
        !taskId &&
        !gen &&
        !proc &&
        !sim &&
        !report
      ) {
        setWorkpiecesText(String(clean.defaultWorkpieces));
      }
    },
    [persistPrefs, prefs, taskId, gen, proc, sim, report],
  );

  // Space toggles playback in line mode when focus is not in a form control or open modal.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.code !== 'Space' || e.repeat) return;
      if (settingsOpen || reportOpen || cadEditorOpen || drawingEditorOpen || stagePreviewOpen) return;
      const target = e.target as HTMLElement | null;
      if (target) {
        const tag = target.tagName;
        if (
          tag === 'INPUT' ||
          tag === 'TEXTAREA' ||
          tag === 'SELECT' ||
          tag === 'BUTTON' ||
          tag === 'A' ||
          target.isContentEditable
        ) {
          return;
        }
      }
      // Without the visible playback bar (part / drawing modes) Space is inert.
      if (!timelineVisible) return;
      e.preventDefault();
      handleTogglePlay();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [
    settingsOpen,
    reportOpen,
    cadEditorOpen,
    drawingEditorOpen,
    stagePreviewOpen,
    timelineVisible,
    handleTogglePlay,
  ]);

  // Escape / F shortcuts. Open modals keep priority (Escape closes them first);
  // after that Escape exits scene fullscreen, then focus view. F toggles scene
  // fullscreen outside text inputs.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.repeat || e.ctrlKey || e.metaKey || e.altKey) return;
      const modalOpen =
        settingsOpen ||
        reportOpen ||
        cadEditorOpen ||
        drawingEditorOpen ||
        stagePreviewOpen ||
        !!document.querySelector('.modal-backdrop');
      if (modalOpen) return;
      if (e.key === 'Escape') {
        if (sceneFullscreen) {
          e.preventDefault();
          exitSceneFullscreen();
          return;
        }
        if (focusView) {
          e.preventDefault();
          setFocusView(false);
        }
        return;
      }
      if (e.key === 'f' || e.key === 'F') {
        const target = e.target as HTMLElement | null;
        if (target) {
          const tag = target.tagName;
          if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || target.isContentEditable) {
            return;
          }
        }
        e.preventDefault();
        toggleSceneFullscreen();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [
    settingsOpen,
    reportOpen,
    cadEditorOpen,
    drawingEditorOpen,
    stagePreviewOpen,
    sceneFullscreen,
    focusView,
    exitSceneFullscreen,
    toggleSceneFullscreen,
  ]);

  // --- Drag & drop / paste reference image --------------------------------------
  // Window-level listeners so files can be dropped anywhere over the app (and
  // while the composer is folded). A depth counter avoids overlay flicker.
  useEffect(() => {
    let depth = 0;
    const hasFiles = (e: DragEvent) => {
      const types = e.dataTransfer?.types;
      if (!types) return false;
      for (let i = 0; i < types.length; i += 1) {
        if (types[i] === 'Files') return true;
      }
      return false;
    };
    const modalOpenNow = () =>
      settingsOpen ||
      reportOpen ||
      cadEditorOpen ||
      drawingEditorOpen ||
      stagePreviewOpen ||
      !!document.querySelector('.modal-backdrop');
    const onEnter = (e: DragEvent) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      depth += 1;
      if (!modalOpenNow()) setDragActive(true);
    };
    const onOver = (e: DragEvent) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      if (e.dataTransfer) e.dataTransfer.dropEffect = 'copy';
    };
    const onLeave = (e: DragEvent) => {
      if (!hasFiles(e)) return;
      depth = Math.max(0, depth - 1);
      if (depth === 0) setDragActive(false);
    };
    const onDrop = (e: DragEvent) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      depth = 0;
      setDragActive(false);
      if (modalOpenNow()) return;
      const file = pickImageFile(e.dataTransfer?.files ?? null);
      if (file) void attachImageFile(file);
    };
    const onPaste = (e: ClipboardEvent) => {
      if (modalOpenNow()) return;
      const files = e.clipboardData?.files;
      if (!files || files.length === 0) return;
      const list = Array.from(files);
      const file = list.find((f) => imageMimeOf(f) !== '');
      if (!file) return;
      e.preventDefault();
      void attachImageFile(file);
    };
    window.addEventListener('dragenter', onEnter);
    window.addEventListener('dragover', onOver);
    window.addEventListener('dragleave', onLeave);
    window.addEventListener('drop', onDrop);
    window.addEventListener('paste', onPaste);
    return () => {
      window.removeEventListener('dragenter', onEnter);
      window.removeEventListener('dragover', onOver);
      window.removeEventListener('dragleave', onLeave);
      window.removeEventListener('drop', onDrop);
      window.removeEventListener('paste', onPaste);
    };
  }, [settingsOpen, reportOpen, cadEditorOpen, drawingEditorOpen, stagePreviewOpen, attachImageFile]);

  // --- Derived status for top bar / sidebar -------------------------------------
  const offline = !health && healthError !== null;

  const backendPill: { cls: string; text: string; title: string } = health
    ? {
        cls: 'ok',
        text: '服务在线',
        title: `${health.service} v${health.version} · sim: ${health.sim_url || '—'}`,
      }
    : offline
      ? { cls: 'bad', text: '后端未连接', title: healthError ?? '' }
      : { cls: 'idle pulse', text: '检测中…', title: '正在检查后端健康状态' };

  const simPill: { cls: string; text: string; title: string } = sim
    ? sim.meta?.source === 'sim'
      ? {
          cls: 'ok',
          text: '仿真 · 真实 sim',
          title: `run ${sim.meta?.run_id ?? '—'} · scenario ${sim.meta?.scenario_id ?? '—'}`,
        }
      : {
          cls: 'warn',
          text: '仿真 · 本地兜底',
          title: sim.meta?.fallback_reason ?? '真实 sim 不可用，使用确定性本地兜底轨迹',
        }
    : { cls: 'idle', text: '仿真 · 待运行', title: '运行仿真后显示数据来源' };

  let llmPill: { cls: string; text: string; title: string };
  let llmShort: { text: string; tone: 'ok' | 'warn' | 'idle' };
  if (!health) {
    llmPill = { cls: 'idle', text: 'LLM —', title: offline ? '后端未连接，无法读取 LLM 状态' : '正在读取 LLM 状态' };
    llmShort = { text: 'LLM · —', tone: 'idle' };
  } else {
    const llm = health.llm;
    const title = `模式 ${llm.mode}${llm.model ? ` · 模型 ${llm.model}` : ''}${llm.base_url ? ` · ${llm.base_url}` : ''}`;
    if (llm.mode === 'cache') {
      llmPill = { cls: 'idle', text: 'LLM · 离线兜底', title: `${title}（不调用 LLM）` };
      llmShort = { text: 'LLM · 离线兜底', tone: 'idle' };
    } else if (llm.configured) {
      llmPill = { cls: 'ok', text: `LLM · ${llm.mode} 已配置`, title };
      llmShort = { text: 'LLM · 已配置', tone: 'ok' };
    } else {
      llmPill = { cls: 'warn', text: `LLM · ${llm.mode} 未配置`, title: `${title}（将使用兜底缓存）` };
      llmShort = { text: 'LLM · 未配置', tone: 'warn' };
    }
  }

  const reportDisabled = !sim || anyBusy || !lineGateOpen;

  /**
   * Offline / unconfigured LLM notice: in cache mode, or auto mode without a
   * configured model, generation can only pick from the 6 built-in examples —
   * unmatched prompts fail instead of silently returning the default flange.
   * Clears automatically when health refreshes to auto+configured / live.
   */
  const llmModeNow = (health?.llm.mode || '').toLowerCase();
  const llmCacheNotice = !!health && (llmModeNow === 'cache' || (llmModeNow === 'auto' && !health.llm.configured));

  const titleSource = prompt.replace(/\s+/g, ' ').trim();
  const titleText = titleSource
    ? titleSource.length > 40
      ? `${titleSource.slice(0, 40)}…`
      : titleSource
    : '新任务';

  // --- Derived chat / overlay props --------------------------------------------
  // Viewport overlay state is derived from the live generate chat item so the
  // overlay and the transcript always show the same stage + streamed code.
  const genAnim = useMemo<GenAnimState | null>(() => {
    let live: ChatAssistantItem | null = null;
    for (let i = chat.length - 1; i >= 0; i -= 1) {
      const item = chat[i];
      if (item.role === 'assistant' && item.kind === 'generate' && item.live) {
        live = item;
        break;
      }
    }
    if (!live) return null;
    const stages = live.stages;
    const running = stages.find((s) => s.status === 'running');
    const touched = [...stages].reverse().find((s) => s.status !== 'pending');
    const activeKey = running?.key ?? touched?.key ?? 'understand';
    const orderIndex = (GEN_STAGE_KEYS as readonly string[]).indexOf(activeKey);
    const step = Math.min(GEN_STAGE_KEYS.length, Math.max(1, orderIndex + 1));
    const rawCode = live.codeTail ?? '';
    const code = rawCode.trim();
    return {
      active: true,
      label: running?.label ?? (touched ? '正在整理生成结果…' : '正在理解零件需求…'),
      step,
      total: GEN_STAGE_KEYS.length,
      codeTail: code ? lastCodeLines(rawCode, 5) : '',
      codeChars: rawCode.length,
      startedAt: live.startedAt,
      fallback: running?.key === 'fallback' || live.codeMode === 'fallback',
    };
  }, [chat]);

  const chatActions = useMemo<ChatActions>(
    () => ({
      onPickExample: (text: string) => setPrompt(text),
      onProcess: () => void handleProcess(),
      onSimulate: () => void handleSimulate(),
      onReport: () => void handleReport(),
      onOpenReport: (target: ReportResponse) => {
        setReport(target);
        setReportOpen(true);
      },
      onViewPart: () => handleStageModeChange('part'),
      onEditCad: (g: GenerateResponse) => openCadEditor(g),
      onEditDrawing: (g: GenerateResponse) => openDrawingEditor(g),
      onVerifyLine: () => void verifyLine(),
      onSkipLine: dismissChoice,
      onRegenerate: () => void handleGenerate(),
      onOpenModelSettings: () => openSettings('model'),
    }),
    [
      handleProcess,
      handleSimulate,
      handleReport,
      handleStageModeChange,
      openSettings,
      openCadEditor,
      openDrawingEditor,
      verifyLine,
      dismissChoice,
      handleGenerate,
    ],
  );

  const chatPanelProps = useMemo<ChatPanelProps>(
    () => ({
      items: chat,
      busy: anyBusy,
      hasProc: !!proc,
      hasSim: !!sim,
      actions: chatActions,
      taskId: lastTaskId,
      gen,
      awaitingLineChoice,
      lineConfirmed,
    }),
    [chat, anyBusy, proc, sim, chatActions, lastTaskId, gen, awaitingLineChoice, lineConfirmed],
  );

  // --- Workbench stepper / mode guards / stage props ----------------------------
  const workflowSteps = useMemo(
    () =>
      deriveWorkflowSteps({
        hasGen: !!gen,
        gatePassed,
        gateLegacy: gate.state === 'legacy',
        lineConfirmed,
        awaitingChoice: awaitingLineChoice,
        generateRunning: stageState.generate === 'running',
        generateError: stageState.generate === 'error',
        procRunning: stageState.process === 'running',
        simRunning: stageState.simulate === 'running',
        reportRunning: stageState.report === 'running',
        hasProc: !!proc,
        hasSim: !!sim,
        hasReport: !!report,
      }),
    [gen, gate.state, gatePassed, lineConfirmed, awaitingLineChoice, stageState, proc, sim, report],
  );

  const lineGateTitle = lineGateOpen
    ? '查看产线数字孪生回放'
    : gatePassed
      ? `${LINE_GATE_TITLE}（当前等待确认）`
      : `${LINE_GATE_TITLE}（当前未通过 QA 门禁）`;
  const lineGateState: 'ok' | 'confirm' | 'blocked' = lineGateOpen
    ? 'ok'
    : gatePassed
      ? 'confirm'
      : 'blocked';

  const linePendingText = !gatePassed
    ? gateBlockedMessage(gen, gate)
    : !lineConfirmed
      ? `${LINE_GATE_TITLE}：请在对话中选择「验证产线回放」或「暂不验证」。`
      : stageState.process === 'running'
        ? '正在生成工序…'
        : stageState.simulate === 'running'
          ? '正在运行产线仿真推演…'
          : proc && !sim
            ? '工序已生成，等待运行仿真（点击「运行仿真」或「一键演示」）。'
            : '等待生成工序并运行仿真，完成后自动开始产线回放。';

  const stageRevision = drawingRevision(gen);
  const stageDrawingLabel = gen ? `A4 · 版本 ${stageRevision}` : undefined;
  const previewUrls = useMemo(() => pickDrawingUrls(gen), [gen]);
  const editTaskId = taskId ?? gen?.task_id ?? null;

  const appClassName = [
    'app',
    prefs.sidebarCollapsed ? 'is-collapsed' : '',
    prefs.railCollapsed ? 'is-rail-collapsed' : '',
    prefs.composerCollapsed ? 'is-composer-collapsed' : '',
    focusView ? 'is-focus-view' : '',
    sceneFullscreen ? 'is-scene-fullscreen' : '',
    prefs.reduceMotion ? 'reduce-motion' : '',
  ]
    .filter(Boolean)
    .join(' ');

  return (
    <div
      className={appClassName}
      data-theme={prefs.theme}
      data-reduce-motion={prefs.reduceMotion ? 'true' : undefined}
    >
      <Sidebar
        collapsed={prefs.sidebarCollapsed}
        tasks={tasks}
        activeTaskId={taskId}
        onNewTask={resetToNewTask}
        onOpenTask={(id) => void handleOpenTask(id)}
        onDeleteTask={(id) => void handleDeleteTask(id)}
        onImportFile={(file) => void handleImportFile(file)}
        onExport={() => void handleExportProject()}
        canExport={canExport}
        onOpenSettings={() => openSettings('general')}
        online={online}
        llmText={llmShort.text}
        llmTone={llmShort.tone}
      />

      <div className="main">
        <header
          className="topbar"
          onMouseDown={desktop.handleTitlebarMouseDown}
          onDoubleClick={desktop.handleTitlebarDoubleClick}
        >
          <button
            type="button"
            className="icon-btn topbar-toggle"
            onClick={toggleSidebar}
            title={prefs.sidebarCollapsed ? '展开侧栏' : '收起侧栏'}
            aria-label={prefs.sidebarCollapsed ? '展开侧栏' : '收起侧栏'}
            aria-expanded={!prefs.sidebarCollapsed}
            aria-controls="app-sidebar"
          >
            {prefs.sidebarCollapsed ? <IconMenu size={17} /> : <IconPanelLeft size={17} />}
          </button>

          <div className="topbar-title-wrap">
            <h1 className="topbar-title" title={titleSource || '新任务'}>
              {titleText}
            </h1>
            {taskId ? <span className="topbar-task mono">{taskId}</span> : null}
          </div>

          <div className="status-pills" aria-label="系统状态">
            <span className={`pill pill-${backendPill.cls}`} title={backendPill.title}>
              <i className="pill-dot" />
              {backendPill.text}
            </span>
            <span className={`pill pill-${simPill.cls}`} title={simPill.title}>
              <i className="pill-dot" />
              {simPill.text}
            </span>
            <span className={`pill pill-${llmPill.cls}`} title={llmPill.title}>
              <i className="pill-dot" />
              {llmPill.text}
            </span>
          </div>

          <div className="topbar-actions">
            <button
              type="button"
              className={`btn btn-ghost focus-view-btn${focusView ? ' is-active' : ''}`}
              onClick={toggleFocusView}
              aria-pressed={focusView}
              aria-label={focusView ? '退出专注视图' : '专注视图：折叠周边面板以扩大视图'}
              title={
                focusView
                  ? '退出专注视图（Esc）'
                  : '专注视图：折叠侧栏、右侧面板与输入区，扩大视图（Esc 退出）'
              }
            >
              {focusView ? <IconMinimize size={15} /> : <IconMaximize size={15} />}
              <span className="btn-label">{focusView ? '退出专注' : '专注视图'}</span>
            </button>
            <button
              type="button"
              className="btn btn-primary"
              onClick={() => void handleReport()}
              disabled={reportDisabled}
              title={
                sim
                  ? lineGateOpen
                    ? '生成可行性报告并打开报告面板'
                    : '请先通过 CAD 与工程图 QA 并确认验证产线回放'
                  : '请先运行仿真，再生成报告'
              }
            >
              {stageState.report === 'running' ? <span className="spinner" /> : <IconFileText size={15} />}
              <span className="btn-label">生成报告</span>
              <IconArrowUpRight size={15} />
            </button>
          </div>

          <div className="win-controls" role="group" aria-label="窗口控制">
            <button
              type="button"
              className="win-btn win-min"
              onClick={desktop.minimize}
              aria-label="最小化"
              title="最小化"
            >
              <IconWinMin />
            </button>
            <button
              type="button"
              className="win-btn win-max"
              onClick={desktop.toggleMax}
              aria-label={desktop.isMaximized ? '还原' : '最大化'}
              title={desktop.isMaximized ? '还原' : '最大化'}
            >
              {desktop.isMaximized ? <IconWinRestore /> : <IconWinMax />}
            </button>
            <button
              type="button"
              className="win-btn win-close"
              onClick={desktop.close}
              aria-label="关闭窗口"
              title="关闭窗口"
            >
              <IconWinClose />
            </button>
          </div>
        </header>

        {offline ? (
          <div className="offline-bar" role="alert">
            <IconAlert size={16} />
            <div className="grow">
              <b>后端未连接</b>
              <span> · 健康检查失败：{healthError}。每 20 秒自动重试。</span>
            </div>
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => void checkHealth()}
              disabled={healthChecking}
              title="立即重新检查后端健康状态"
            >
              {healthChecking ? <span className="spinner" /> : <IconRefresh size={13} />} 重试连接
            </button>
          </div>
        ) : null}

        <main className="stage-row">
          {focusView && !sceneFullscreen ? (
            <button
              type="button"
              className="focus-view-exit"
              onClick={exitFocusView}
              aria-label="退出专注视图"
              title="退出专注视图（Esc）"
            >
              <IconMinimize size={14} />
              <span>退出专注</span>
            </button>
          ) : null}

          <section
            className="center"
            id="scene-center"
            ref={centerRef}
            data-scene-fullscreen={sceneFullscreen ? 'true' : undefined}
            aria-label={stageMode === 'drawing' ? '工程图工作区' : '三维视口'}
          >
            <Viewport3D
              mode={stageMode === 'line' ? 'line' : 'part'}
              onModeChange={(m) => handleStageModeChange(m === 'line' ? 'line' : 'part')}
              canShowLine={!!plan && lineGateOpen}
              stlUrl={gen?.stl_url ?? ''}
              partRevision={partRevision}
              plan={lineGateOpen ? plan : null}
              getTime={getTime}
              lineCounts={lineGateOpen ? counts : null}
              genAnim={genAnim}
              stageMode={stageMode}
              onStageModeChange={handleStageModeChange}
              lineGateTitle={lineGateTitle}
              lineGateState={lineGateState}
              stepper={<WorkflowStepper steps={workflowSteps} />}
              drawingLabel={stageDrawingLabel}
              linePendingText={linePendingText}
              fullscreen={sceneFullscreen}
              onToggleFullscreen={toggleSceneFullscreen}
              theme={prefs.theme}
              renderQuality={prefs.renderQuality}
              showEdges={prefs.showEdges}
              autoRotate={prefs.autoRotate}
              showGrid={prefs.showGrid}
              reduceMotion={prefs.reduceMotion}
              drawingBody={
                <DrawingStage
                  gen={gen}
                  gate={gate}
                  generating={stageState.generate === 'running'}
                  onEditCad={() => openCadEditor()}
                  onEditDrawing={() => openDrawingEditor()}
                  onOpenPreview={() => setStagePreviewOpen(true)}
                  onRegenerate={() => void handleGenerate()}
                />
              }
            />
            {timelineVisible ? (
              <Timeline
                hasPlan={!!plan && lineGateOpen}
                duration={duration}
                currentTime={uiTime}
                playing={playing}
                speed={speed}
                counts={lineGateOpen ? counts : null}
                onTogglePlay={handleTogglePlay}
                onSpeedChange={handleSpeedChange}
                onSeek={handleSeek}
              />
            ) : null}
          </section>

          <RightRail
            tab={railTab}
            onTabChange={setRailTab}
            collapsed={prefs.railCollapsed}
            onCollapse={collapseRail}
            onExpand={expandRail}
            sim={sim}
            proc={proc}
            gen={gen}
            taskId={taskId}
            health={health}
            onOpenSettings={() => openSettings('model')}
            chat={chatPanelProps}
            onEditCad={(g) => openCadEditor(g)}
            onEditDrawing={(g) => openDrawingEditor(g)}
          />
        </main>

        {llmCacheNotice ? (
          <div className="llm-cache-notice" role="status" aria-label="离线缓存模式提示">
            <span className="llm-cache-icon" aria-hidden="true">
              <IconInfo size={15} />
            </span>
            <span className="llm-cache-text">
              当前为离线缓存/未配置 LLM：只能生成 6 个内置示例零件（方形法兰盘、L 型支架、轴套、阶梯轴、铝制散热器、轴承座）；任意需求请先配置 LLM 并在「设置 → 模型」切换为自动/实时。
            </span>
            <button
              type="button"
              className="llm-cache-btn"
              onClick={() => openSettings('model')}
              title="打开 设置 → 模型，配置 LLM 并切换为自动/实时模式"
            >
              去配置
            </button>
          </div>
        ) : null}

        <Composer
          prompt={prompt}
          onPromptChange={setPrompt}
          workpiecesText={workpiecesText}
          onWorkpiecesChange={setWorkpiecesText}
          onWorkpiecesBlur={handleWorkpiecesBlur}
          workpieces={workpieces}
          seed={seed}
          materialId={materialId}
          onMaterialChange={setMaterialId}
          gen={gen}
          proc={proc}
          sim={sim}
          stageState={stageState}
          stageErrors={stageErrors}
          demo={demo}
          onGenerate={() => void handleGenerate()}
          onProcess={() => void handleProcess()}
          onSimulate={() => void handleSimulate()}
          onReport={() => void handleReport()}
          onDemo={() => void handleDemo()}
          collapsed={prefs.composerCollapsed}
          onToggleCollapsed={toggleComposer}
          attachment={attachment}
          imageError={imageError}
          onPickImageFile={(file) => void attachImageFile(file)}
          onRemoveImage={removeAttachment}
          onRecheckVision={runVisionCheck}
          onDismissImageError={dismissImageError}
          onOpenModelSettings={() => openSettings('model')}
        />
      </div>

      {dragActive ? (
        <div className="image-drop-overlay" role="status" aria-live="polite">
          <div className="image-drop-card">
            <span className="image-drop-icon" aria-hidden="true">
              <IconImagePlus size={28} />
            </span>
            <div className="image-drop-title">松开鼠标添加参考图片</div>
            <div className="image-drop-text">
              支持 PNG / JPEG / WebP · 最大 8 MB · 添加后自动检查模型视觉能力
            </div>
          </div>
        </div>
      ) : null}

      {settingsOpen ? (
        <SettingsModal
          tab={settingsTab}
          onTabChange={setSettingsTab}
          onClose={closeSettings}
          prefs={prefs}
          onSavePrefs={applySettingsPrefs}
          health={health}
          onSaved={handleSettingsSaved}
          notify={notify}
          onOpenExports={desktop.openExportsFolder}
          canOpenExports={isDesktop}
        />
      ) : null}

      {reportOpen && report ? <ReportPanel report={report} onClose={closeReport} /> : null}

      {stagePreviewOpen && gen ? (
        <DrawingPreviewModal
          svgUrl={previewUrls.svgUrl}
          dxfUrl={previewUrls.dxfUrl}
          pdfUrl={previewUrls.pdfUrl}
          qaUrl={previewUrls.qaUrl}
          mbdUrl={previewUrls.mbdUrl}
          qa={gen.drawing_qa}
          drawingError={gen.drawing_error}
          taskId={gen.task_id}
          material={gen.material}
          massKg={gen.metrics?.mass_kg}
          assumptions={gen.assumptions}
          onEditDrawing={
            hasDrawingEntry(gen)
              ? () => {
                  setStagePreviewOpen(false);
                  openDrawingEditor(gen);
                }
              : undefined
          }
          onClose={() => setStagePreviewOpen(false)}
        />
      ) : null}

      {cadEditorOpen && gen ? (
        <CadEditor
          key={`cad-${gen.task_id}-${stageRevision}-${gen.edit?.at ?? ''}`}
          gen={gen}
          taskId={editTaskId}
          onClose={() => setCadEditorOpen(false)}
          onApplied={(res) => handleEdited(res, 'cad')}
          notify={notify}
        />
      ) : null}

      {drawingEditorOpen && gen ? (
        <DrawingEditor
          key={`draw-${gen.task_id}-${stageRevision}-${gen.edit?.at ?? ''}`}
          gen={gen}
          taskId={editTaskId}
          onClose={() => setDrawingEditorOpen(false)}
          onApplied={(res) => handleEdited(res, 'drawing')}
          notify={notify}
        />
      ) : null}

      <div className="toast-stack" aria-live="polite">
        {toasts.map((t) => (
          <div
            key={t.id}
            className={`toast toast-${t.kind}${t.action ? ' has-action' : ''}${t.detail ? ' has-detail' : ''}`}
            role="status"
          >
            {t.kind === 'ok' ? (
              <IconCheck size={15} />
            ) : t.kind === 'error' ? (
              <IconAlert size={15} />
            ) : (
              <IconInfo size={15} />
            )}
            <span className="toast-body">
              <span className="toast-text">{t.text}</span>
              {t.detail ? (
                <span className="toast-detail mono" title={t.detail}>
                  {t.detail}
                </span>
              ) : null}
            </span>
            {t.action ? (
              <button
                type="button"
                className="toast-action"
                onClick={() => {
                  t.action?.onClick();
                  dismissToast(t.id);
                }}
                title={t.action.title ?? t.action.label}
              >
                {t.action.label}
              </button>
            ) : null}
            <button
              type="button"
              className="toast-close"
              onClick={() => dismissToast(t.id)}
              aria-label="关闭提示"
            >
              <IconX size={13} />
            </button>
          </div>
        ))}
      </div>
    </div>
  );
}
