// Virtual Path AI-Fab — application shell: state orchestration, pipeline
// actions (generate → process → simulate → report), playback clock, task
// history, project import/export and layout (sidebar + workspace + composer).
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { api } from './api/client';
import type { ChatActions, ChatPanelProps } from './components/ChatPanel';
import Composer from './components/Composer';
import ReportPanel from './components/ReportPanel';
import RightRail, { type RailTab } from './components/RightRail';
import SettingsModal, { type SettingsTab } from './components/SettingsModal';
import Sidebar from './components/Sidebar';
import Timeline from './components/Timeline';
import Viewport3D, { type GenAnimState } from './components/Viewport3D';
import {
  GEN_STAGE_KEYS,
  PROCESS_STEPS,
  REPORT_STEPS,
  SIMULATE_STEPS,
  applyGenerateStageEvent,
  buildRestoredChat,
  errorDetailOf,
  finalizeStages,
  initialGenStages,
  lastCodeLines,
  miniStages,
  shortError,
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
import { clampWorkpieces, errorMessage } from './format';
import { loadPrefs, sanitizePrefs, savePrefs, type Prefs } from './prefs';
import { buildProjectFile, downloadProjectFile, parseProjectFile } from './project';
import { countsAt, buildPlaybackPlan, type PlaybackCounts } from './three/playback';
import type { ViewMode } from './three/scene';
import type {
  GenerateRequest,
  GenerateResponse,
  HealthResponse,
  ProcessResponse,
  ReportResponse,
  SimulateResponse,
  TaskSummary,
} from './types';

interface ToastItem {
  id: number;
  kind: 'ok' | 'error' | 'info';
  text: string;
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

  // --- Persisted preferences ------------------------------------------------
  const [prefs, setPrefs] = useState<Prefs>(() => loadPrefs());
  const persistPrefs = useCallback((next: Prefs) => {
    setPrefs(next);
    savePrefs(next);
  }, []);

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

  const notify = useCallback((kind: ToastItem['kind'], text: string) => {
    const id = ++toastSeq.current;
    setToasts((prev) => [...prev.slice(-2), { id, kind, text }]);
    const timer = window.setTimeout(
      () => {
        setToasts((prev) => prev.filter((t) => t.id !== id));
      },
      kind === 'error' ? 7000 : 3800,
    );
    toastTimers.current.push(timer);
    if (toastTimers.current.length > 12) {
      toastTimers.current = toastTimers.current.slice(-6);
    }
  }, []);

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

  // --- Playback clock -------------------------------------------------------
  const [viewMode, setViewMode] = useState<ViewMode>('part');
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(4);
  const [uiTime, setUiTime] = useState(0);
  const clockRef = useRef({ t: 0 });
  const speedRef = useRef(4);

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

  const getTime = useCallback(() => clockRef.current.t, []);

  const handleTogglePlay = useCallback(() => {
    if (!plan || duration <= 0) return;
    if (viewMode !== 'line') setViewMode('line');
    if (playing) {
      setPlaying(false);
      return;
    }
    if (clockRef.current.t >= duration - 1e-3) {
      clockRef.current.t = 0;
      setUiTime(0);
    }
    setPlaying(true);
  }, [plan, duration, playing, viewMode]);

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

  const handleModeChange = useCallback(
    (mode: ViewMode) => {
      if (mode === 'line' && !plan) {
        notify('info', '请先运行仿真，再查看产线回放');
        return;
      }
      setViewMode(mode);
    },
    [plan, notify],
  );

  // --- AI chat transcript -----------------------------------------------------
  const [chat, setChat] = useState<ChatItem[]>([]);
  const [railTab, setRailTab] = useState<RailTab>('chat');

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
    setViewMode('part');
  }, []);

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
      opId: number;
      applyResult: (res: GenerateResponse) => void;
    }): Promise<FlowOutcome<GenerateResponse>> => {
      const { text, reuseTaskId, material, opId, applyResult } = opts;
      // Single request body shared by the SSE attempt and the sync fallback.
      const genReq: GenerateRequest = { prompt: text, task_id: reuseTaskId, material };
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
        const msg = shortError(detail);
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
      return { res: null, errorMsg: msg, stale: false };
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
  const handleGenerate = useCallback(async () => {
    const text = prompt.trim();
    if (!text) {
      notify('error', '请先输入零件描述');
      return;
    }
    if (busyRef.current) return;
    busyRef.current = true;
    const opId = ++opSeqRef.current;
    const reuseTask = taskId;
    setRailTab('chat');
    setDemo(IDLE_DEMO);
    clearStageError('generate');
    setStageState((prev) => ({ ...prev, generate: 'running' }));
    appendUserMessage(text, workpieces, seed);
    try {
      const outcome = await runGenerateFlow({
        text,
        reuseTaskId: reuseTask,
        material: materialId || null,
        opId,
        applyResult: applyGenerateResult,
      });
      if (outcome.stale) return;
      if (outcome.res) {
        setStageState({ generate: 'done', process: 'idle', simulate: 'idle', report: 'idle' });
        setStageErrors({});
        notify('ok', `模型已生成（${outcome.res.source === 'llm' ? 'LLM 生成' : '兜底缓存'}）`);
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
        setViewMode('part');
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
      }
    } finally {
      if (opSeqRef.current === opId) busyRef.current = false;
    }
  }, [gen, taskId, notify, clearStageError, refreshTasks, runProcessFlow]);

  const handleSimulate = useCallback(async () => {
    if (!proc) return;
    if (busyRef.current) return;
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
        setViewMode('line');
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
      }
    } finally {
      if (opSeqRef.current === opId) busyRef.current = false;
    }
  }, [
    proc,
    taskId,
    workpiecesText,
    seed,
    notify,
    clearStageError,
    refreshTasks,
    runSimulateFlow,
  ]);

  const handleReport = useCallback(async () => {
    const tid = sim?.task_id || taskId;
    if (!sim || !tid) {
      notify('info', '请先运行仿真，再生成报告');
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
  }, [sim, taskId, notify, clearStageError, refreshTasks, runReportFlow]);

  const handleDemo = useCallback(async () => {
    const text = prompt.trim();
    if (!text) {
      notify('error', '请先输入零件描述');
      return;
    }
    if (busyRef.current) return;
    busyRef.current = true;
    const opId = ++opSeqRef.current;
    const units = clampWorkpieces(workpiecesText);
    const seedVal = seed;
    setRailTab('chat');
    setReportOpen(false);
    setStageErrors({});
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
      // 1) Generate CAD -------------------------------------------------------
      const gOutcome = await runGenerateFlow({
        text,
        reuseTaskId: null,
        material: materialId || null,
        opId,
        applyResult: applyGenerateResult,
      });
      if (gOutcome.stale) return;
      const g = gOutcome.res;
      if (!g) {
        fail('generate', gOutcome.errorMsg ?? '生成失败');
        return;
      }

      // 2) Process plan -------------------------------------------------------
      setDemo({ active: true, stage: 'process', done: false, error: null });
      setStageState({ generate: 'done', process: 'running', simulate: 'idle', report: 'idle' });
      const pOutcome = await runProcessFlow(g.params, g.task_id, opId, (res) => setProc(res));
      if (pOutcome.stale) return;
      const p = pOutcome.res;
      if (!p) {
        fail('process', pOutcome.errorMsg ?? '生成工序失败');
        return;
      }

      // 3) Simulate -----------------------------------------------------------
      setDemo({ active: true, stage: 'simulate', done: false, error: null });
      setStageState({ generate: 'done', process: 'done', simulate: 'running', report: 'idle' });
      const sOutcome = await runSimulateFlow(p.steps, units, g.task_id, seedVal, opId, (res) => {
        setSim(res);
        if (res.task_id) {
          setTaskId(res.task_id);
          setLastTaskId(res.task_id);
        }
        clockRef.current.t = 0;
        setUiTime(0);
        speedRef.current = 4;
        setSpeed(4);
        setViewMode('line');
        setPlaying(true);
      });
      if (sOutcome.stale) return;
      const s = sOutcome.res;
      if (!s) {
        fail('simulate', sOutcome.errorMsg ?? '运行仿真失败');
        return;
      }

      // 4) Report -------------------------------------------------------------
      setDemo({ active: true, stage: 'report', done: false, error: null });
      setStageState({ generate: 'done', process: 'done', simulate: 'done', report: 'running' });
      const rOutcome = await runReportFlow(s.task_id || g.task_id, opId, (res) => {
        setReport(res);
        setReportOpen(true);
      });
      if (rOutcome.stale) return;
      const r = rOutcome.res;
      if (!r) {
        fail('report', rOutcome.errorMsg ?? '生成报告失败');
        return;
      }

      setStageState({ generate: 'done', process: 'done', simulate: 'done', report: 'done' });
      setDemo({ active: false, stage: null, done: true, error: null });
      notify('ok', `一键演示完成：${r.verdict_label || r.verdict}`);
      void refreshTasks();
    } finally {
      if (opSeqRef.current === opId) busyRef.current = false;
    }
  }, [
    prompt,
    workpiecesText,
    seed,
    materialId,
    notify,
    refreshTasks,
    appendUserMessage,
    runGenerateFlow,
    runProcessFlow,
    runSimulateFlow,
    runReportFlow,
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
    setViewMode('part');
    setStageState(IDLE_STAGES);
    setStageErrors({});
    setDemo(IDLE_DEMO);
    setChat([]);
    setRailTab('chat');
  }, [prefs.defaultWorkpieces, prefs.seed, cancelInFlight]);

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
      setViewMode(p.sim ? 'line' : 'part');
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
      setChat(
        buildRestoredChat(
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
        ),
      );
      setRailTab('chat');
    },
    [workpiecesText, prefs.seed, cancelInFlight, nextMsgId],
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

  const handleExportProject = useCallback(() => {
    if (!taskId && !gen && !proc && !sim && !report) return;
    const file = buildProjectFile({ taskId, prompt, workpieces, seed, gen, proc, sim, report });
    downloadProjectFile(file);
    notify('ok', '工程已导出');
  }, [taskId, prompt, workpieces, seed, gen, proc, sim, report, notify]);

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
  const handleSettingsSaved = useCallback(() => checkHealth(), [checkHealth]);

  const toggleSidebar = useCallback(() => {
    persistPrefs({ ...prefs, sidebarCollapsed: !prefs.sidebarCollapsed });
  }, [persistPrefs, prefs]);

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

  // Space toggles playback when focus is not in a form control or open modal.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.code !== 'Space' || e.repeat) return;
      if (settingsOpen || reportOpen) return;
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
      if (!sim) return;
      e.preventDefault();
      handleTogglePlay();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [settingsOpen, reportOpen, sim, handleTogglePlay]);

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

  const reportDisabled = !sim || anyBusy;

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
      onViewPart: () => setViewMode('part'),
    }),
    [handleProcess, handleSimulate, handleReport],
  );

  const chatPanelProps = useMemo<ChatPanelProps>(
    () => ({
      items: chat,
      busy: anyBusy,
      hasProc: !!proc,
      hasSim: !!sim,
      actions: chatActions,
      taskId: lastTaskId,
    }),
    [chat, anyBusy, proc, sim, chatActions, lastTaskId],
  );

  return (
    <div className={`app ${prefs.sidebarCollapsed ? 'is-collapsed' : ''}`}>
      <Sidebar
        collapsed={prefs.sidebarCollapsed}
        tasks={tasks}
        activeTaskId={taskId}
        onNewTask={resetToNewTask}
        onOpenTask={(id) => void handleOpenTask(id)}
        onDeleteTask={(id) => void handleDeleteTask(id)}
        onImportFile={(file) => void handleImportFile(file)}
        onExport={handleExportProject}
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
              className="btn btn-primary"
              onClick={() => void handleReport()}
              disabled={reportDisabled}
              title={sim ? '生成可行性报告并打开报告面板' : '请先运行仿真，再生成报告'}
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
          <section className="center" aria-label="三维视口">
            <Viewport3D
              mode={viewMode}
              onModeChange={handleModeChange}
              canShowLine={!!plan}
              stlUrl={gen?.stl_url ?? ''}
              partRevision={partRevision}
              plan={plan}
              getTime={getTime}
              lineCounts={counts}
              genAnim={genAnim}
            />
            <Timeline
              hasPlan={!!plan}
              duration={duration}
              currentTime={uiTime}
              playing={playing}
              speed={speed}
              counts={counts}
              onTogglePlay={handleTogglePlay}
              onSpeedChange={handleSpeedChange}
              onSeek={handleSeek}
            />
          </section>

          <RightRail
            tab={railTab}
            onTabChange={setRailTab}
            sim={sim}
            proc={proc}
            gen={gen}
            taskId={taskId}
            health={health}
            onOpenSettings={() => openSettings('model')}
            chat={chatPanelProps}
          />
        </main>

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
        />
      </div>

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
        />
      ) : null}

      {reportOpen && report ? (
        <ReportPanel report={report} onClose={closeReport} notify={notify} />
      ) : null}

      <div className="toast-stack" aria-live="polite">
        {toasts.map((t) => (
          <div key={t.id} className={`toast toast-${t.kind}`} role="status">
            {t.kind === 'ok' ? (
              <IconCheck size={15} />
            ) : t.kind === 'error' ? (
              <IconAlert size={15} />
            ) : (
              <IconInfo size={15} />
            )}
            <span className="toast-text">{t.text}</span>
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
