// Process route rendering: numbered station cards (op icon, station pill, name,
// description, equipment chip) plus the template rules returned by /api/process.
import type { ComponentType } from 'react';
import type { ProcessResponse } from '../types';
import {
  IconBore,
  IconCog,
  IconDrill,
  IconEye,
  IconLathe,
  IconMachine,
  IconMill,
  IconSaw,
  IconSparkles,
  type IconProps,
} from './icons';

export interface OpMeta {
  label: string;
  color: string;
  Icon: ComponentType<IconProps>;
}

const OP_META: Record<string, OpMeta> = {
  mill: { label: '铣削', color: '#1a52a1', Icon: IconMill },
  drill: { label: '钻孔', color: '#0f766e', Icon: IconDrill },
  turn: { label: '车削', color: '#5b5bd6', Icon: IconLathe },
  bore: { label: '镗孔', color: '#0e7490', Icon: IconBore },
  saw: { label: '锯切', color: '#475569', Icon: IconSaw },
  deburr: { label: '去毛刺', color: '#b45309', Icon: IconSparkles },
  inspect: { label: '视觉检测', color: '#15803d', Icon: IconEye },
};

export function opMeta(op: string): OpMeta {
  return (
    OP_META[(op || '').toLowerCase()] ?? { label: op || '工序', color: '#5b6779', Icon: IconCog }
  );
}

export default function ProcessChain({ proc }: { proc: ProcessResponse }) {
  const familyLabel = typeof proc.family_label === 'string' ? proc.family_label.trim() : '';
  return (
    <div className="chain-wrap">
      {familyLabel ? (
        <div className="chain-meta">
          <span
            className="family-pill"
            title={proc.family ? `工艺族：${proc.family}` : '工艺族'}
          >
            {familyLabel}
          </span>
        </div>
      ) : null}
      {proc.summary ? <div className="chain-summary">{proc.summary}</div> : null}
      <ol className="chain">
        {proc.steps.map((step, i) => {
          const meta = opMeta(step.op);
          const Icon = meta.Icon;
          const equipName =
            typeof step.equipment?.name === 'string' ? step.equipment.name.trim() : '';
          const equipModel =
            typeof step.equipment?.model_id === 'string' ? step.equipment.model_id.trim() : '';
          return (
            <li className="chain-step" key={`${step.station}-${i}`}>
              <div className="chain-top">
                <span className="chain-idx mono">{String(i + 1).padStart(2, '0')}</span>
                <span
                  className="op-icon"
                  style={{
                    color: meta.color,
                    borderColor: `${meta.color}33`,
                    background: `${meta.color}12`,
                  }}
                >
                  <Icon size={15} />
                </span>
              </div>
              <div className="chain-head">
                <span className="station-pill">{step.station}</span>
                <span
                  className="op-tag"
                  style={{ color: meta.color, borderColor: `${meta.color}44` }}
                >
                  {meta.label}
                </span>
              </div>
              {equipName ? (
                <div
                  className="chain-equipment"
                  title={equipModel ? `设备：${equipName} · 型号 ${equipModel}` : `设备：${equipName}`}
                >
                  <IconMachine size={12} />
                  <span className="chain-equipment-name">{equipName}</span>
                </div>
              ) : null}
              <div className="chain-name">{step.name}</div>
              <div className="chain-desc" title={step.description}>
                {step.description}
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
