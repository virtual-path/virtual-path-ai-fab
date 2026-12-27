// Process route rendering: op icon + colour, station pill, name, description,
// plus the template rules returned by /api/process.
import type { ComponentType } from 'react';
import type { ProcessResponse } from '../types';
import {
  IconCog,
  IconDrill,
  IconEye,
  IconMill,
  IconSparkles,
  type IconProps,
} from './icons';

export interface OpMeta {
  label: string;
  color: string;
  Icon: ComponentType<IconProps>;
}

const OP_META: Record<string, OpMeta> = {
  mill: { label: '铣削', color: '#38bdf8', Icon: IconMill },
  drill: { label: '钻孔', color: '#a78bfa', Icon: IconDrill },
  deburr: { label: '去毛刺', color: '#fbbf24', Icon: IconSparkles },
  inspect: { label: '视觉检测', color: '#34d399', Icon: IconEye },
};

export function opMeta(op: string): OpMeta {
  return OP_META[(op || '').toLowerCase()] ?? { label: op || '工序', color: '#94a3b8', Icon: IconCog };
}

export default function ProcessChain({ proc }: { proc: ProcessResponse }) {
  return (
    <div className="chain-wrap">
      {proc.summary ? <div className="chain-summary">{proc.summary}</div> : null}
      <ol className="chain">
        {proc.steps.map((step, i) => {
          const meta = opMeta(step.op);
          const Icon = meta.Icon;
          return (
            <li className="chain-step" key={`${step.station}-${i}`}>
              <span
                className="op-icon"
                style={{
                  color: meta.color,
                  borderColor: `${meta.color}66`,
                  background: `${meta.color}14`,
                }}
              >
                <Icon size={15} />
              </span>
              <div className="chain-body">
                <div className="chain-head">
                  <span className="station-pill">{step.station}</span>
                  <span className="chain-name">{step.name}</span>
                  <span
                    className="op-tag"
                    style={{ color: meta.color, borderColor: `${meta.color}44` }}
                  >
                    {meta.label}
                  </span>
                </div>
                <div className="chain-desc">{step.description}</div>
              </div>
            </li>
          );
        })}
      </ol>
      {proc.rules && proc.rules.length > 0 ? (
        <ul className="rules">
          {proc.rules.map((rule, i) => (
            <li key={i}>{rule}</li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}
