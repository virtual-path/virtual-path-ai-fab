// Deterministic playback planner + sampler for the line viewport (contract §7).
//
// Pure TypeScript: no DOM, no Three.js, no timers. All times are simulation
// seconds. `samplePlayback(plan, t)` derives every visual from `t` alone, so
// scrubbing backwards (or jumping) always yields the same result.
//
// Job position rules (contract §7):
//   job.arrive  -> job appears at its first station.
//   job.start   -> job is processed at `stationId` (blue lamp via machine.state).
//   job.finish (not scrapped) at last station -> exits to the finished area.
//   job.finish (not scrapped) elsewhere       -> travels from the finished station
//                                                 to the next station, arriving when
//                                                 the next job.start occurs.
//   job.finish (scrapped) -> NG: turns red at that station and never moves again
//                            (parked in the station's reject tray).
//   machine.state -> lamp state; a scrapped finish flashes the station lamp red.

import type { MachineState, ProcessStep, TraceEvent } from '../types';

export const MACHINE_STATES: readonly MachineState[] = [
  'processing',
  'idle',
  'starved',
  'setup',
  'blocked',
  'down',
];

/** Lamp colours by machine state (processing blue / idle green / ... / down red). */
export const LAMP_COLORS: Record<MachineState, string> = {
  processing: '#38bdf8',
  idle: '#22c55e',
  starved: '#a3e635',
  setup: '#facc15',
  blocked: '#f59e0b',
  down: '#ef4444',
};

export const LAMP_LABELS: Record<MachineState, string> = {
  processing: '加工中',
  idle: '空闲',
  starved: '缺料',
  setup: '换型',
  blocked: '阻塞',
  down: '停机',
};

/** Shared world layout so scene geometry and playback positions always agree. */
export const PLAYBACK_LAYOUT = {
  stationSpacing: 5.2,
  beltTopY: 1.0,
  beltWidth: 2.0,
  beltStartPad: 5.0,
  beltEndPad: 3.4,
  finishOffsetX: 6.3,
  finishBaseY: 0.18,
  /** Sim seconds a good part needs to travel from the last station to the pallet. */
  exitTravelS: 2.6,
  /** Sim seconds a scrap event flashes the station lamp red. */
  scrapFlashS: 2.4,
  part: { w: 1.25, h: 0.42, d: 1.0 },
  // Reject tray in front of each station (NG parts stay at the station).
  reject: { z: 2.22, topY: 0.84, cols: 3, rows: 2, gapX: 1.38, gapZ: 1.12, layerH: 0.52 },
  // Finished-goods pallet at the right end of the line.
  finished: { cols: 2, rows: 6, gapX: 1.35, gapZ: 1.08, layerH: 0.52 },
} as const;

/**
 * Visual fan-out for jobs waiting in the buffer behind a station (contract:
 * job.arrive -> appears at its first station; queued jobs wait on the infeed
 * section right behind it so a pile of arrived blanks stays readable).
 * Purely cosmetic: state and stationIndex are unaffected.
 */
export const QUEUE_SLOT_OFFSETS: readonly number[] = [-1.55, -2.85, -4.1];

export interface Vec3 {
  x: number;
  y: number;
  z: number;
}

export type JobState = 'queued' | 'processing' | 'transfer' | 'scrapped' | 'finished';
export type PartStatus = 'wip' | 'ok' | 'ng';

export interface PlaybackStation {
  index: number;
  id: string;
  name: string;
  op: string;
  description: string;
  x: number;
  /** Sorted machine.state events for this station. */
  stateEvents: { t: number; state: MachineState }[];
  /** Merged intervals (sim seconds) during which a scrap flash is active. */
  flashIntervals: { start: number; end: number }[];
}

export interface JobPhase {
  start: number;
  /** Exclusive end; `Infinity` for the final phase. */
  end: number;
  state: JobState;
  ease: boolean;
  /** Station the job sits at / departs from (null while settled in the pallet). */
  stationIndex: number | null;
  toStationIndex: number | null;
  from: Vec3;
  to: Vec3;
}

export interface PlaybackJob {
  id: string;
  unit: number;
  /** First moment the job is visible (arrive time, or first event if no arrive). */
  arriveTime: number;
  /** True when the job finished the last station as a good part. */
  finished: boolean;
  finishedAt: number | null;
  finishedStationIndex: number | null;
  scrapped: boolean;
  scrapStation: string | null;
  scrapStationIndex: number | null;
  scrapTime: number | null;
  phases: JobPhase[];
}

export interface PlaybackPlan {
  /** Timeline range is 0..duration (sim seconds). */
  duration: number;
  stations: PlaybackStation[];
  jobs: PlaybackJob[];
  finishCenter: Vec3;
}

export interface JobSample {
  id: string;
  unit: number;
  x: number;
  y: number;
  z: number;
  state: JobState;
  status: PartStatus;
  /** Eased 0..1 progress inside the current phase. */
  progress: number;
  scrapped: boolean;
  finished: boolean;
  stationIndex: number | null;
  toStationIndex: number | null;
}

export interface StationSample {
  id: string;
  index: number;
  state: MachineState;
  lamp: string;
  flash: boolean;
  processingJobId: string | null;
}

export interface PlaybackCounts {
  total: number;
  arrived: number;
  finished: number;
  scrapped: number;
  wip: number;
}

export interface PlaybackSample {
  t: number;
  jobs: JobSample[];
  stations: StationSample[];
  counts: PlaybackCounts;
  activeTransfers: number;
}

// ---------------------------------------------------------------------------
// Layout helpers
// ---------------------------------------------------------------------------

export function stationX(index: number): number {
  return index * PLAYBACK_LAYOUT.stationSpacing;
}

export function finishedCenterX(stationCount: number): number {
  return Math.max(0, stationCount - 1) * PLAYBACK_LAYOUT.stationSpacing + PLAYBACK_LAYOUT.finishOffsetX;
}

function clamp(v: number, lo: number, hi: number): number {
  return v < lo ? lo : v > hi ? hi : v;
}

function beltJobPos(stationIdx: number): Vec3 {
  return {
    x: stationX(stationIdx),
    y: PLAYBACK_LAYOUT.beltTopY + PLAYBACK_LAYOUT.part.h / 2,
    z: 0,
  };
}

function finishedSlot(slot: number, centerX: number): Vec3 {
  const F = PLAYBACK_LAYOUT.finished;
  const perLayer = F.cols * F.rows;
  const layer = Math.floor(slot / perLayer);
  const rem = slot % perLayer;
  const col = rem % F.cols;
  const row = Math.floor(rem / F.cols);
  return {
    x: centerX + (col - (F.cols - 1) / 2) * F.gapX,
    y: PLAYBACK_LAYOUT.finishBaseY + PLAYBACK_LAYOUT.part.h / 2 + layer * F.layerH,
    z: (row - (F.rows - 1) / 2) * F.gapZ,
  };
}

function rejectSlot(stationIdx: number, slot: number): Vec3 {
  const R = PLAYBACK_LAYOUT.reject;
  const perLayer = R.cols * R.rows;
  const layer = Math.floor(slot / perLayer);
  const rem = slot % perLayer;
  const col = rem % R.cols;
  const row = Math.floor(rem / R.cols);
  return {
    x: stationX(stationIdx) + (col - (R.cols - 1) / 2) * R.gapX,
    y: R.topY + PLAYBACK_LAYOUT.part.h / 2 + layer * R.layerH,
    z: R.z + row * R.gapZ,
  };
}

// ---------------------------------------------------------------------------
// Plan builder
// ---------------------------------------------------------------------------

const EVENT_PRIORITY: Record<string, number> = {
  'job.arrive': 0,
  'job.start': 1,
  'job.finish': 2,
};

function parseUnit(id: string, events: TraceEvent[], fallback: number): number {
  for (const ev of events) {
    if (ev.type !== 'job.arrive') continue;
    const data = ev.data;
    if (data && typeof data === 'object') {
      const unit = (data as Record<string, unknown>).unit;
      if (typeof unit === 'number' && Number.isFinite(unit)) return unit;
    }
  }
  const match = /(\d+)\s*$/.exec(id);
  return match ? Number(match[1]) : fallback;
}

function eventStation(ev: TraceEvent, byId: Map<string, number>): number | undefined {
  const sid = typeof ev.stationId === 'string' && ev.stationId ? ev.stationId : null;
  return sid === null ? undefined : byId.get(sid);
}

/**
 * Build a deterministic playback plan from the process steps and the trace.
 * `steps` defines station order; `trace` is expected sorted by `t` but is
 * re-sorted defensively.
 */
export function buildPlaybackPlan(steps: ProcessStep[], trace: TraceEvent[]): PlaybackPlan {
  const L = PLAYBACK_LAYOUT;
  const safeSteps = Array.isArray(steps) ? steps : [];
  const stations: PlaybackStation[] = safeSteps.map((s, index) => ({
    index,
    id: String(s.station ?? `S${index + 1}`),
    name: String(s.name ?? ''),
    op: String(s.op ?? ''),
    description: String(s.description ?? ''),
    x: stationX(index),
    stateEvents: [],
    flashIntervals: [],
  }));
  const byId = new Map<string, number>();
  for (const st of stations) {
    if (!byId.has(st.id)) byId.set(st.id, st.index);
  }
  const stationCount = stations.length;
  const finishCenter: Vec3 = {
    x: finishedCenterX(stationCount),
    y: L.finishBaseY + L.part.h / 2,
    z: 0,
  };

  const events = (Array.isArray(trace) ? trace : [])
    .map((e, i) => ({ e, i }))
    .filter(({ e }) => e && typeof e.t === 'number' && Number.isFinite(e.t))
    .sort((a, b) => a.e.t - b.e.t || a.i - b.i)
    .map(({ e }) => e);

  interface JobDraft {
    id: string;
    firstT: number;
    order: number;
    events: TraceEvent[];
  }
  const drafts = new Map<string, JobDraft>();
  let order = 0;

  // Pass 1: bucket machine states and job events.
  for (const ev of events) {
    if (ev.type === 'machine.state') {
      const idx = typeof ev.entityId === 'string' ? byId.get(ev.entityId) : undefined;
      if (idx === undefined) continue;
      const data = ev.data && typeof ev.data === 'object' ? (ev.data as Record<string, unknown>) : null;
      const raw = ev.state ?? data?.state;
      if (typeof raw === 'string' && (MACHINE_STATES as readonly string[]).includes(raw)) {
        stations[idx].stateEvents.push({ t: ev.t, state: raw as MachineState });
      }
      continue;
    }
    if (ev.type !== 'job.arrive' && ev.type !== 'job.start' && ev.type !== 'job.finish') continue;
    if (typeof ev.entityId !== 'string' || !ev.entityId) continue;
    let draft = drafts.get(ev.entityId);
    if (!draft) {
      draft = { id: ev.entityId, firstT: ev.t, order: order++, events: [] };
      drafts.set(ev.entityId, draft);
    } else if (ev.t < draft.firstT) {
      draft.firstT = ev.t;
    }
    draft.events.push(ev);
  }

  const sortedDrafts = [...drafts.values()].sort((a, b) => a.firstT - b.firstT || a.order - b.order);
  const jobs: PlaybackJob[] = [];

  // Pass 2: turn each job's events into ordered, gapless phases.
  for (const draft of sortedDrafts) {
    const jobEvents = [...draft.events].sort(
      (a, b) => a.t - b.t || (EVENT_PRIORITY[a.type] ?? 9) - (EVENT_PRIORITY[b.type] ?? 9),
    );
    const phases: JobPhase[] = [];

    let placed = false;
    let posIdx: number | null = null;
    // Time since which the job has been sitting idle at posIdx (arrived / finished waiting).
    let idleSinceT: number | null = null;
    let processing: { startT: number; stationIdx: number } | null = null;
    let visibleFrom = jobEvents[0].t;
    let finishedAt: number | null = null;
    let finishedStationIdx: number | null = null;
    let scrapTime: number | null = null;
    let scrapStationIdx: number | null = null;
    let closed = false;

    const placeAt = (idx: number, t: number) => {
      placed = true;
      posIdx = idx;
      idleSinceT = t;
      if (t < visibleFrom) visibleFrom = t;
    };

    const pushPhase = (
      start: number,
      end: number,
      state: JobState,
      from: Vec3,
      to: Vec3,
      stationIndex: number | null,
      toStationIndex: number | null,
      ease = false,
    ) => {
      const safeEnd = Math.max(start, end);
      phases.push({ start, end: safeEnd, state, ease, stationIndex, toStationIndex, from, to });
    };

    for (const ev of jobEvents) {
      if (closed) break;
      const t = ev.t;
      const sIdx = eventStation(ev, byId);
      if (sIdx === undefined) continue;

      if (ev.type === 'job.arrive') {
        if (!placed) placeAt(sIdx, t);
        continue;
      }

      if (ev.type === 'job.start') {
        if (!placed) placeAt(sIdx, t);
        if (processing) {
          // Duplicate/overlapping start: same station is a no-op, otherwise close the visit.
          if (processing.stationIdx === sIdx) continue;
          pushPhase(
            processing.startT,
            t,
            'processing',
            beltJobPos(processing.stationIdx),
            beltJobPos(processing.stationIdx),
            processing.stationIdx,
            null,
          );
          processing = null;
          posIdx = processingStation(phases) ?? posIdx;
          idleSinceT = t;
        }
        if (posIdx !== null && idleSinceT !== null) {
          if (posIdx === sIdx) {
            // Waiting at this station (arrived, or already there).
            pushPhase(idleSinceT, t, 'queued', beltJobPos(posIdx), beltJobPos(posIdx), posIdx, null);
          } else {
            // Contract: travel starts at the previous station's finish and ends at this start.
            pushPhase(idleSinceT, t, 'transfer', beltJobPos(posIdx), beltJobPos(sIdx), posIdx, sIdx, true);
          }
        }
        processing = { startT: t, stationIdx: sIdx };
        posIdx = sIdx;
        idleSinceT = null;
        continue;
      }

      if (ev.type === 'job.finish') {
        const data = ev.data && typeof ev.data === 'object' ? (ev.data as Record<string, unknown>) : null;
        const scrapped = data?.scrapped === true;
        if (!placed) placeAt(sIdx, t);

        if (processing) {
          const p = processing;
          pushPhase(
            p.startT,
            t,
            'processing',
            beltJobPos(p.stationIdx),
            beltJobPos(p.stationIdx),
            p.stationIdx,
            null,
          );
          processing = null;
          posIdx = p.stationIdx;
        } else if (posIdx !== null && idleSinceT !== null && posIdx !== sIdx) {
          // Finish without a matching start: the job travels there first.
          pushPhase(idleSinceT, t, 'transfer', beltJobPos(posIdx), beltJobPos(sIdx), posIdx, sIdx, true);
        }
        posIdx = sIdx;
        idleSinceT = t;

        if (scrapped) {
          scrapTime = t;
          scrapStationIdx = sIdx;
          closed = true;
        } else if (stationCount > 0 && sIdx === stationCount - 1) {
          finishedAt = t;
          finishedStationIdx = sIdx;
          closed = true;
        }
      }
    }

    if (!placed) continue;

    if (processing) {
      const p = processing as { startT: number; stationIdx: number };
      pushPhase(p.startT, Infinity, 'processing', beltJobPos(p.stationIdx), beltJobPos(p.stationIdx), p.stationIdx, null);
    } else if (posIdx !== null && idleSinceT !== null) {
      const at = posIdx as number;
      pushPhase(idleSinceT, Infinity, 'queued', beltJobPos(at), beltJobPos(at), at, null);
    }

    if (phases.length === 0) {
      // Degenerate trace entry (e.g. a single event at the only station): keep the job visible.
      const at = posIdx ?? scrapStationIdx ?? finishedStationIdx ?? 0;
      pushPhase(visibleFrom, Infinity, 'queued', beltJobPos(at), beltJobPos(at), at, null);
    }

    jobs.push({
      id: draft.id,
      unit: parseUnit(draft.id, jobEvents, jobs.length + 1),
      arriveTime: visibleFrom,
      finished: finishedAt !== null,
      finishedAt,
      finishedStationIndex: finishedStationIdx,
      scrapped: scrapTime !== null,
      scrapStation: scrapStationIdx !== null ? stations[scrapStationIdx].id : null,
      scrapStationIndex: scrapStationIdx,
      scrapTime,
      phases,
    });
  }

  // Pass 3: terminal phases (finished pallet slots, reject trays) + flash intervals.
  const removeTerminalQueued = (job: PlaybackJob, at: number) => {
    const last = job.phases[job.phases.length - 1];
    if (last && last.state === 'queued' && last.start === at && last.end === Infinity) {
      job.phases.pop();
    }
  };

  const finishedJobs = jobs
    .filter((j) => j.finishedAt !== null)
    .sort((a, b) => (a.finishedAt as number) - (b.finishedAt as number) || a.arriveTime - b.arriveTime);
  finishedJobs.forEach((job, slot) => {
    const end = job.finishedAt as number;
    const fromIdx = job.finishedStationIndex ?? Math.max(0, stationCount - 1);
    removeTerminalQueued(job, end);
    const from = beltJobPos(fromIdx);
    const to = finishedSlot(slot, finishCenter.x);
    const arriveAt = end + L.exitTravelS;
    if (L.exitTravelS > 0) {
      job.phases.push({
        start: end,
        end: arriveAt,
        state: 'transfer',
        ease: true,
        stationIndex: fromIdx,
        toStationIndex: null,
        from,
        to,
      });
    }
    job.phases.push({
      start: arriveAt,
      end: Infinity,
      state: 'finished',
      ease: false,
      stationIndex: null,
      toStationIndex: null,
      from: to,
      to,
    });
  });

  const scrapJobs = jobs
    .filter((j) => j.scrapTime !== null)
    .sort((a, b) => (a.scrapTime as number) - (b.scrapTime as number) || a.arriveTime - b.arriveTime);
  const rejectCounts = new Map<number, number>();
  for (const job of scrapJobs) {
    const sIdx = job.scrapStationIndex ?? 0;
    const slot = rejectCounts.get(sIdx) ?? 0;
    rejectCounts.set(sIdx, slot + 1);
    const end = job.scrapTime as number;
    removeTerminalQueued(job, end);
    const to = rejectSlot(sIdx, slot);
    job.phases.push({
      start: end,
      end: Infinity,
      state: 'scrapped',
      ease: false,
      stationIndex: sIdx,
      toStationIndex: null,
      from: to,
      to,
    });
    // Flash interval for this station, merging overlaps (scrapJobs is time-sorted).
    if (stations[sIdx]) {
      const list = stations[sIdx].flashIntervals;
      const lastIv = list[list.length - 1];
      const flashEnd = end + L.scrapFlashS;
      if (lastIv && end <= lastIv.end) lastIv.end = Math.max(lastIv.end, flashEnd);
      else list.push({ start: end, end: flashEnd });
    }
  }

  let duration = 0;
  for (const ev of events) duration = Math.max(duration, ev.t);
  for (const job of jobs) {
    for (const phase of job.phases) {
      if (Number.isFinite(phase.end)) duration = Math.max(duration, phase.end);
    }
  }

  return { duration, stations, jobs, finishCenter };
}

/** Index of the station the most recent phase sits at (used only for malformed traces). */
function processingStation(phases: JobPhase[]): number | null {
  for (let i = phases.length - 1; i >= 0; i--) {
    if (phases[i].stationIndex !== null) return phases[i].stationIndex;
  }
  return null;
}

// ---------------------------------------------------------------------------
// Sampling
// ---------------------------------------------------------------------------

function findPhase(phases: JobPhase[], t: number): JobPhase | null {
  for (let i = phases.length - 1; i >= 0; i--) {
    const p = phases[i];
    if (t >= p.start && t < p.end) return p;
  }
  return phases.length > 0 ? phases[phases.length - 1] : null;
}

/** Sample a single job at simulation time `t` (null before it becomes visible). */
export function sampleJob(job: PlaybackJob, t: number): JobSample | null {
  if (t < job.arriveTime) return null;
  const phase = findPhase(job.phases, t);
  if (!phase) return null;

  let k = 0;
  if (Number.isFinite(phase.end) && phase.end > phase.start) {
    k = clamp((t - phase.start) / (phase.end - phase.start), 0, 1);
    if (phase.ease) k = k * k * (3 - 2 * k);
  }
  const x = phase.from.x + (phase.to.x - phase.from.x) * k;
  const y = phase.from.y + (phase.to.y - phase.from.y) * k;
  const z = phase.from.z + (phase.to.z - phase.from.z) * k;

  const scrapped = job.scrapTime !== null && t >= job.scrapTime;
  const finished = !scrapped && job.finishedAt !== null && t >= job.finishedAt;
  const status: PartStatus = scrapped ? 'ng' : finished ? 'ok' : 'wip';

  return {
    id: job.id,
    unit: job.unit,
    x,
    y,
    z,
    state: phase.state,
    status,
    progress: k,
    scrapped,
    finished,
    stationIndex: phase.stationIndex,
    toStationIndex: phase.toStationIndex,
  };
}

function stationStateAt(st: PlaybackStation, t: number): MachineState {
  const evs = st.stateEvents;
  for (let i = evs.length - 1; i >= 0; i--) {
    if (evs[i].t <= t) return evs[i].state;
  }
  return 'idle';
}

function stationFlashAt(st: PlaybackStation, t: number): boolean {
  const list = st.flashIntervals;
  for (let i = list.length - 1; i >= 0; i--) {
    if (t >= list[i].start && t < list[i].end) return true;
    if (list[i].end <= t) break;
  }
  return false;
}

/**
 * Sample the whole playback plan at simulation time `time`. Pure function of
 * `(plan, time)` — safe for scrubbing backwards and jumping anywhere.
 */
export function samplePlayback(plan: PlaybackPlan, time: number): PlaybackSample {
  const duration = Math.max(0, plan.duration);
  const rawT = Number.isFinite(time) ? time : 0;
  const t = clamp(rawT, 0, duration);

  const jobs: JobSample[] = [];
  const busyByStation = new Map<number, string>();
  const queueRankByStation = new Map<number, number>();
  let finished = 0;
  let scrapped = 0;
  let activeTransfers = 0;

  for (const job of plan.jobs) {
    if (t < job.arriveTime) continue;
    const sample = sampleJob(job, t);
    if (!sample) continue;
    jobs.push(sample);
    if (sample.scrapped) scrapped++;
    else if (sample.finished) finished++;
    if (sample.state === 'processing' && sample.stationIndex !== null) {
      busyByStation.set(sample.stationIndex, sample.id);
    }
    if (sample.state === 'queued' && sample.stationIndex !== null) {
      // Fan queued jobs out along the infeed buffer behind the station.
      const rank = queueRankByStation.get(sample.stationIndex) ?? 0;
      queueRankByStation.set(sample.stationIndex, rank + 1);
      const offset = QUEUE_SLOT_OFFSETS[Math.min(rank, QUEUE_SLOT_OFFSETS.length - 1)];
      sample.x = stationX(sample.stationIndex) + offset;
    }
    if (sample.state === 'transfer') activeTransfers++;
  }

  const stations: StationSample[] = plan.stations.map((st) => {
    const state = stationStateAt(st, t);
    const flash = stationFlashAt(st, t);
    return {
      id: st.id,
      index: st.index,
      state,
      lamp: flash ? LAMP_COLORS.down : LAMP_COLORS[state],
      flash,
      processingJobId: busyByStation.get(st.index) ?? null,
    };
  });

  const arrived = jobs.length;
  const wip = Math.max(0, arrived - finished - scrapped);

  return {
    t,
    jobs,
    stations,
    counts: { total: plan.jobs.length, arrived, finished, scrapped, wip },
    activeTransfers,
  };
}

/** Counts only (finished = good parts past the last station, scrapped = NG so far). */
export function countsAt(plan: PlaybackPlan, time: number): PlaybackCounts {
  return samplePlayback(plan, time).counts;
}
