// Virtual Path AI-Fab — application shell: state orchestration, pipeline
// actions (generate → process → simulate → report), playback clock, task
// history, project import/export and layout (sidebar + workspace + composer).
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { api } from './api/client';
import Composer from './components/Composer';
import ReportPanel from './components/ReportPanel';
import RightRail from './components/RightRail';
import SettingsModal, { type SettingsTab } from './components/SettingsModal';
import Sidebar from './components/Sidebar';
import Timeline from './components/Timeline';
import Viewport3D from './components/Viewport3D';
import {
  IconAlert,
  IconArrowUpRight,
  IconCheck,
  IconFileText,
  IconInfo,
  IconMenu,
  IconPanelLeft,
  IconRefresh,
  IconX,
} from './components/icons';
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
  gen: GenerateResponse | null;
  proc: ProcessResponse | null;
  sim: SimulateResponse | null;
  report: ReportResponse | null;
}

export default function App() {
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

  // --- Stage helpers ----------------------------------------------------------
  const clearStageError = useCallback((stage: Stage) => {
    setStageErrors((prev) => {
      if (!(stage in prev)) return prev;
      const next = { ...prev };
      delete next[stage];
      return next;
    });
  }, []);

  // --- Pipeline actions -------------------------------------------------------
  const handleGenerate = useCallback(async () => {
    const text = prompt.trim();
    if (!text) {
      notify('error', '请先输入零件描述');
      return;
    }
    const reuseTask = taskId;
    setDemo(IDLE_DEMO);
    clearStageError('generate');
    setStageState((prev) => ({ ...prev, generate: 'running' }));
    try {
      const res = await api.generate({ prompt: text, task_id: reuseTask });
      setGen(res);
      setPartRevision((r) => r + 1);
      setTaskId(res.task_id);
      setProc(null);
      setSim(null);
      setReport(null);
      setReportOpen(false);
      clockRef.current.t = 0;
      setUiTime(0);
      setPlaying(false);
      setViewMode('part');
      setStageState({ generate: 'done', process: 'idle', simulate: 'idle', report: 'idle' });
      setStageErrors({});
      notify('ok', `模型已生成（${res.source === 'llm' ? 'LLM 生成' : '兜底缓存'}）`);
      void refreshTasks();
    } catch (err) {
      const msg = errorMessage(err);
      setStageState((prev) => ({ ...prev, generate: 'error' }));
      setStageErrors((prev) => ({ ...prev, generate: msg }));
      notify('error', `生成模型失败：${msg}`);
    }
  }, [prompt, taskId, notify, clearStageError, refreshTasks]);

  const handleProcess = useCallback(async () => {
    if (!gen) return;
    const reuseTask = taskId;
    setDemo(IDLE_DEMO);
    clearStageError('process');
    setStageState((prev) => ({ ...prev, process: 'running' }));
    try {
      const res = await api.process({ params: gen.params, task_id: reuseTask });
      setProc(res);
      setSim(null);
      setReport(null);
      setReportOpen(false);
      clockRef.current.t = 0;
      setUiTime(0);
      setPlaying(false);
      setViewMode('part');
      setStageState({ generate: 'done', process: 'done', simulate: 'idle', report: 'idle' });
      setStageErrors({});
      notify('ok', `已生成 ${res.steps.length} 道工序`);
      void refreshTasks();
    } catch (err) {
      const msg = errorMessage(err);
      setStageState((prev) => ({ ...prev, process: 'error' }));
      setStageErrors((prev) => ({ ...prev, process: msg }));
      notify('error', `生成工序失败：${msg}`);
    }
  }, [gen, taskId, notify, clearStageError, refreshTasks]);

  const handleSimulate = useCallback(async () => {
    if (!proc) return;
    const reuseTask = taskId;
    const units = clampWorkpieces(workpiecesText);
    setDemo(IDLE_DEMO);
    clearStageError('simulate');
    setStageState((prev) => ({ ...prev, simulate: 'running' }));
    try {
      const res = await api.simulate({
        steps: proc.steps,
        workpieces: units,
        task_id: reuseTask,
        seed,
      });
      setSim(res);
      if (res.task_id) setTaskId(res.task_id);
      setReport(null);
      setReportOpen(false);
      setStageState({ generate: 'done', process: 'done', simulate: 'done', report: 'idle' });
      setStageErrors({});
      // Auto: switch to line mode, reset to t=0 and start playing at 4×.
      clockRef.current.t = 0;
      setUiTime(0);
      speedRef.current = 4;
      setSpeed(4);
      setViewMode('line');
      setPlaying(true);
      const realSim = res.meta?.source === 'sim';
      notify(realSim ? 'ok' : 'info', realSim ? '仿真完成 · 数据来自真实 sim' : '仿真完成 · 使用本地兜底轨迹');
      void refreshTasks();
    } catch (err) {
      const msg = errorMessage(err);
      setStageState((prev) => ({ ...prev, simulate: 'error' }));
      setStageErrors((prev) => ({ ...prev, simulate: msg }));
      notify('error', `运行仿真失败：${msg}`);
    }
  }, [proc, taskId, workpiecesText, seed, notify, clearStageError, refreshTasks]);

  const handleReport = useCallback(async () => {
    const tid = sim?.task_id || taskId;
    if (!sim || !tid) {
      notify('info', '请先运行仿真，再生成报告');
      return;
    }
    setDemo(IDLE_DEMO);
    clearStageError('report');
    setStageState((prev) => ({ ...prev, report: 'running' }));
    try {
      const res = await api.report(tid);
      setReport(res);
      setReportOpen(true);
      setStageState((prev) => ({ ...prev, report: 'done' }));
      notify('ok', `报告已生成：${res.verdict_label || res.verdict}`);
      void refreshTasks();
    } catch (err) {
      const msg = errorMessage(err);
      setStageState((prev) => ({ ...prev, report: 'error' }));
      setStageErrors((prev) => ({ ...prev, report: msg }));
      notify('error', `生成报告失败：${msg}`);
    }
  }, [sim, taskId, notify, clearStageError, refreshTasks]);

  const handleDemo = useCallback(async () => {
    const text = prompt.trim();
    if (!text) {
      notify('error', '请先输入零件描述');
      return;
    }
    const units = clampWorkpieces(workpiecesText);
    setReportOpen(false);
    setStageErrors({});
    setDemo({ active: true, stage: 'generate', done: false, error: null });
    setStageState({ generate: 'running', process: 'idle', simulate: 'idle', report: 'idle' });

    const fail = (stage: Stage, err: unknown) => {
      const msg = errorMessage(err);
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

    // 1) Generate CAD ---------------------------------------------------------
    let g: GenerateResponse;
    try {
      g = await api.generate({ prompt: text, task_id: null });
    } catch (err) {
      fail('generate', err);
      return;
    }
    setGen(g);
    setPartRevision((r) => r + 1);
    setTaskId(g.task_id);
    setProc(null);
    setSim(null);
    setReport(null);
    clockRef.current.t = 0;
    setUiTime(0);
    setPlaying(false);
    setViewMode('part');

    // 2) Process plan ---------------------------------------------------------
    setDemo({ active: true, stage: 'process', done: false, error: null });
    setStageState({ generate: 'done', process: 'running', simulate: 'idle', report: 'idle' });
    let p: ProcessResponse;
    try {
      p = await api.process({ params: g.params, task_id: g.task_id });
    } catch (err) {
      fail('process', err);
      return;
    }
    setProc(p);

    // 3) Simulate -------------------------------------------------------------
    setDemo({ active: true, stage: 'simulate', done: false, error: null });
    setStageState({ generate: 'done', process: 'done', simulate: 'running', report: 'idle' });
    let s: SimulateResponse;
    try {
      s = await api.simulate({ steps: p.steps, workpieces: units, task_id: g.task_id, seed });
    } catch (err) {
      fail('simulate', err);
      return;
    }
    setSim(s);
    if (s.task_id) setTaskId(s.task_id);
    clockRef.current.t = 0;
    setUiTime(0);
    speedRef.current = 4;
    setSpeed(4);
    setViewMode('line');
    setPlaying(true);

    // 4) Report ---------------------------------------------------------------
    setDemo({ active: true, stage: 'report', done: false, error: null });
    setStageState({ generate: 'done', process: 'done', simulate: 'done', report: 'running' });
    let r: ReportResponse;
    try {
      r = await api.report(s.task_id || g.task_id);
    } catch (err) {
      fail('report', err);
      return;
    }
    setReport(r);
    setReportOpen(true);
    setStageState({ generate: 'done', process: 'done', simulate: 'done', report: 'done' });
    setDemo({ active: false, stage: null, done: true, error: null });
    notify('ok', `一键演示完成：${r.verdict_label || r.verdict}`);
    void refreshTasks();
  }, [prompt, workpiecesText, seed, notify, refreshTasks]);

  // --- New task / restore / history --------------------------------------------
  const resetToNewTask = useCallback(() => {
    setTaskId(null);
    setGen(null);
    setProc(null);
    setSim(null);
    setReport(null);
    setReportOpen(false);
    setPrompt(DEFAULT_PROMPT);
    setWorkpiecesText(String(prefs.defaultWorkpieces));
    setSeed(prefs.seed);
    clockRef.current.t = 0;
    setUiTime(0);
    setPlaying(false);
    setViewMode('part');
    setStageState(IDLE_STAGES);
    setStageErrors({});
    setDemo(IDLE_DEMO);
  }, [prefs.defaultWorkpieces, prefs.seed]);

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

      setPrompt(p.prompt);
      setWorkpiecesText(String(clampWorkpieces(nextWp)));
      setSeed(Math.max(0, Math.round(nextSeed)));
      setTaskId(p.taskId);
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
    },
    [workpiecesText, prefs.seed],
  );

  const handleOpenTask = useCallback(
    async (id: string) => {
      try {
        const detail = await api.getTask(id);
        restoreState({
          taskId: detail.id || id,
          prompt: typeof detail.prompt === 'string' ? detail.prompt : '',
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
        <header className="topbar">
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
            sim={sim}
            proc={proc}
            gen={gen}
            taskId={taskId}
            health={health}
            onOpenSettings={() => openSettings('model')}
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
