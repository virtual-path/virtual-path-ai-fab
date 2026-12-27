// Bottom playback bar: play/pause, speed (1×/2×/4×/8×/16×), scrubbable range
// slider (0..max t, step 0.1 s), time readout, finished + NG counters.
import type { CSSProperties } from 'react';
import { fmtInt, fmtSimTime } from '../format';
import type { PlaybackCounts } from '../three/playback';
import { IconPause, IconPlay } from './icons';

export const PLAYBACK_SPEEDS = [1, 2, 4, 8, 16] as const;

export interface TimelineProps {
  hasPlan: boolean;
  duration: number;
  currentTime: number;
  playing: boolean;
  speed: number;
  counts: PlaybackCounts | null;
  onTogglePlay: () => void;
  onSpeedChange: (speed: number) => void;
  onSeek: (t: number) => void;
}

export default function Timeline({
  hasPlan,
  duration,
  currentTime,
  playing,
  speed,
  counts,
  onTogglePlay,
  onSpeedChange,
  onSeek,
}: TimelineProps) {
  const safeDuration = Math.max(0, duration);
  const clamped = Math.min(Math.max(0, currentTime), safeDuration);
  const pct = safeDuration > 0 ? (clamped / safeDuration) * 100 : 0;
  const ready = hasPlan && safeDuration > 0;

  return (
    <footer className={`timeline ${hasPlan ? '' : 'is-idle'}`} aria-label="回放时间轴">
      <div className="tl-left">
        <button
          type="button"
          className="play-btn"
          onClick={onTogglePlay}
          disabled={!ready}
          aria-label={playing ? '暂停回放' : '开始回放'}
          title={!hasPlan ? '运行仿真后可回放' : playing ? '暂停（空格）' : '播放（空格）'}
        >
          {playing ? <IconPause size={18} /> : <IconPlay size={18} />}
        </button>
        <div className="speed-group" role="group" aria-label="回放速度">
          {PLAYBACK_SPEEDS.map((s) => (
            <button
              key={s}
              type="button"
              className={speed === s ? 'active' : ''}
              onClick={() => onSpeedChange(s)}
              disabled={!hasPlan}
              title={`${s} 仿真秒 / 真实秒`}
            >
              {s}×
            </button>
          ))}
        </div>
      </div>

      <div className="tl-center">
        <input
          type="range"
          className="tl-slider"
          min={0}
          max={safeDuration > 0 ? safeDuration : 1}
          step={0.1}
          value={clamped}
          onChange={(e) => onSeek(Number(e.target.value))}
          disabled={!ready}
          style={{ '--pct': `${pct}%` } as CSSProperties}
          aria-label="回放进度（仿真秒）"
        />
        <div className="tl-meta">
          <span className="mono tl-time">{fmtSimTime(clamped)}</span>
          <span className="mono tl-total">/ {fmtSimTime(safeDuration)}</span>
          <span className="muted tl-hint">
            {hasPlan ? `速度 ${speed}× · 范围 0–${safeDuration.toFixed(1)} s` : '运行仿真后自动切到产线回放'}
          </span>
        </div>
      </div>

      <div className="tl-right">
        <div className="tl-counter ok" title="当前时刻已完成最后一道工位的良品数">
          <span className="dot" />
          已完成
          <b className="mono">{counts ? fmtInt(counts.finished) : 0}</b>
          <span className="muted">/ {counts ? fmtInt(counts.total) : 0}</span>
        </div>
        <div
          className={`tl-counter ng ${counts && counts.scrapped > 0 ? 'hot' : ''}`}
          title="当前时刻已判定的 NG 数（scrapTime ≤ 当前时间）"
        >
          <span className="dot" />
          NG
          <b className="mono">{counts ? fmtInt(counts.scrapped) : 0}</b>
        </div>
      </div>
    </footer>
  );
}
