// Right rail: KPI hero stats (takt / NG rate / bottleneck), secondary KPI cards,
// station table and traceability details for the latest simulation.
import { fmtInt, fmtNum, fmtPct } from '../format';
import type { ProcessStep, SimulateResponse } from '../types';
import {
  IconAlert,
  IconClock,
  IconFactory,
  IconGauge,
  IconLayers,
} from './icons';

export interface KpiPanelProps {
  sim: SimulateResponse | null;
  steps: ProcessStep[] | null;
  taskId: string | null;
}

function SourceBadge({ sim }: { sim: SimulateResponse }) {
  const source = sim.meta?.source;
  const isReal = source === 'sim';
  const reason = sim.meta?.fallback_reason;
  const title = isReal
    ? `真实仿真服务计算结果（source = ${sim.meta.source}）`
    : reason
      ? `真实 sim 不可用：${reason}`
      : '使用了确定性本地兜底轨迹（source = local-fallback）';
  return (
    <span className={`badge ${isReal ? 'badge-green' : 'badge-amber'}`} title={title}>
      <span className={`badge-dot ${isReal ? 'ok' : 'warn'}`} />
      {isReal ? '真实 sim' : '本地兜底'}
    </span>
  );
}

export default function KpiPanel({ sim, steps, taskId }: KpiPanelProps) {
  if (!sim) {
    return (
      <div className="panel-scroll">
        <div className="rail-head">
          <div>
            <div className="eyebrow">PERFORMANCE</div>
            <h2 className="rail-title">KPI 看板</h2>
          </div>
          <span className="badge badge-slate">待仿真</span>
        </div>

        <div className="card empty-state">
          <div className="empty-state-icon">
            <IconFactory size={22} />
          </div>
          <div className="empty-state-title">尚无仿真结果</div>
          <div className="empty-state-text">
            完成「生成模型 → 生成工序 → 运行仿真」后，这里会显示节拍、NG 率、瓶颈工位、产出与各工位利用率。
          </div>
        </div>

        <div className="card meta-card">
          <div className="meta-list">
            <div className="meta-row">
              <span className="k">当前任务</span>
              <span className="v mono">{taskId ?? '未创建'}</span>
            </div>
            <div className="meta-row">
              <span className="k">工艺路线</span>
              <span className="v">{steps && steps.length > 0 ? `${steps.length} 道工序` : '未生成'}</span>
            </div>
            <div className="meta-row">
              <span className="k">可执行操作</span>
              <span className="v">{taskId ? '继续生成工序 / 仿真' : '从「生成模型」开始'}</span>
            </div>
          </div>
        </div>
      </div>
    );
  }

  const k = sim.kpi;
  const meta = sim.meta;
  const isReal = meta?.source === 'sim';
  const stationKpis = k.stations ?? [];
  const stepList = sim.steps && sim.steps.length > 0 ? sim.steps : (steps ?? []);

  const kpiByStation = new Map(stationKpis.map((s) => [s.station_id, s]));
  const rows: { id: string; name: string }[] = [];
  for (const st of stepList) {
    if (!rows.some((r) => r.id === st.station)) rows.push({ id: st.station, name: st.name });
  }
  for (const s of stationKpis) {
    if (!rows.some((r) => r.id === s.station_id)) rows.push({ id: s.station_id, name: '' });
  }

  const bottleneckName = stepList.find((s) => s.station === k.bottleneck)?.name ?? '';
  const ngTone = k.ng_rate > 0.15 ? 'bad' : k.ng_rate > 0 ? 'warn' : 'ok';

  return (
    <div className="panel-scroll">
      <div className="rail-head">
        <div>
          <div className="eyebrow">PERFORMANCE</div>
          <h2 className="rail-title">KPI 看板</h2>
        </div>
        <SourceBadge sim={sim} />
      </div>

      <section className="card kpi-hero">
        <div className="stat-row">
          <div className="stat">
            <div className="stat-k">节拍 <span>TAKT</span></div>
            <div className="stat-v">
              {fmtNum(k.cycle_time, 1)}
              <span className="unit">s</span>
            </div>
            <div className="stat-h">平均下线间隔</div>
          </div>
          <div className={`stat is-${ngTone}`}>
            <div className="stat-k">NG 率 <span>SCRAP</span></div>
            <div className="stat-v">{fmtPct(k.ng_rate, 1)}</div>
            <div className="stat-h">{k.ng_rate > 0.15 ? '高于 15% 阈值' : '报废 / 总投产'}</div>
          </div>
          <div className="stat is-blue">
            <div className="stat-k">瓶颈 <span>LIMIT</span></div>
            <div className="stat-v">{k.bottleneck || '—'}</div>
            <div className="stat-h" title={bottleneckName}>
              {bottleneckName || '利用率最高'}
            </div>
          </div>
        </div>
      </section>

      <div className="kpi-grid">
        <div className="card kpi-card">
          <div className="kpi-label">
            <IconLayers size={12} />
            <span>产出</span>
          </div>
          <div className="kpi-value">
            <span className="kpi-number">{fmtInt(k.throughput_units)}</span>
            <span className="kpi-unit">件</span>
          </div>
          <div className="kpi-hint">完成最后工位的良品</div>
        </div>
        <div className={`card kpi-card ${k.scrap_units > 0 ? 'tone-bad' : ''}`}>
          <div className="kpi-label">
            <IconAlert size={12} />
            <span>报废</span>
          </div>
          <div className="kpi-value">
            <span className="kpi-number">{fmtInt(k.scrap_units)}</span>
            <span className="kpi-unit">件</span>
          </div>
          <div className="kpi-hint">NG 工件数</div>
        </div>
        <div className="card kpi-card">
          <div className="kpi-label">
            <IconClock size={12} />
            <span>交付周期</span>
          </div>
          <div className="kpi-value">
            <span className="kpi-number">{fmtNum(k.lead_time_s, 1)}</span>
            <span className="kpi-unit">s</span>
          </div>
          <div className="kpi-hint">
            P95 {fmtNum(k.lead_time_p95_s, 1)} s · 准时率 {fmtPct(k.on_time_rate, 0)}
          </div>
        </div>
        <div className="card kpi-card">
          <div className="kpi-label">
            <IconGauge size={12} />
            <span>最大利用率</span>
          </div>
          <div className="kpi-value">
            <span className="kpi-number">{fmtPct(k.max_utilization, 1)}</span>
          </div>
          <div className="kpi-hint">所有工位中最高值</div>
        </div>
      </div>

      <section className="card station-card">
        <div className="section-head compact">
          <div>
            <div className="eyebrow">STATIONS</div>
            <h3 className="section-h sm">工位明细</h3>
          </div>
          <span className="count-pill mono">{rows.length} ST</span>
        </div>
        {rows.length === 0 ? (
          <div className="placeholder">工位数据为空</div>
        ) : (
          <div className="table-wrap">
            <table className="station-table">
              <colgroup>
                <col style={{ width: '31%' }} />
                <col style={{ width: '23%' }} />
                <col style={{ width: '11%' }} />
                <col style={{ width: '11%' }} />
                <col style={{ width: '24%' }} />
              </colgroup>
              <thead>
                <tr>
                  <th>工位</th>
                  <th>利用率</th>
                  <th className="num">完成</th>
                  <th className="num">报废</th>
                  <th>OEE</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((row) => {
                  const s = kpiByStation.get(row.id);
                  const util = s?.utilization ?? 0;
                  const oee = s?.oee ?? 0;
                  const isBottleneck = row.id === k.bottleneck;
                  return (
                    <tr key={row.id} className={isBottleneck ? 'is-bottleneck' : ''}>
                      <td>
                        <span className="st-id">{row.id}</span>
                        {isBottleneck ? <span className="st-flag">瓶颈</span> : null}
                        <span className="st-name" title={row.name}>
                          {row.name || '—'}
                        </span>
                      </td>
                      <td>
                        <span className="mono">{fmtPct(s ? util : null, 1)}</span>
                        <div className="mini-bar">
                          <i style={{ width: `${Math.min(100, Math.max(0, util * 100))}%` }} />
                        </div>
                      </td>
                      <td className="num mono">{s ? fmtInt(s.completed_units) : '—'}</td>
                      <td className={`num mono ${s && s.scrap_units > 0 ? 'txt-bad' : ''}`}>
                        {s ? fmtInt(s.scrap_units) : '—'}
                      </td>
                      <td>
                        <span className="mono">{fmtPct(s ? oee : null, 1)}</span>
                        <div className="mini-bar oee">
                          <i style={{ width: `${Math.min(100, Math.max(0, oee * 100))}%` }} />
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="card source-card">
        <div className="section-head compact">
          <div>
            <div className="eyebrow">TRACEABILITY</div>
            <h3 className="section-h sm">数据来源</h3>
          </div>
        </div>
        <div className="meta-list">
          <div className="meta-row">
            <span className="k">仿真来源</span>
            <span className="v">
              <SourceBadge sim={sim} />
            </span>
          </div>
          <div className="meta-row">
            <span className="k">任务编号</span>
            <span className="v mono">{sim.task_id}</span>
          </div>
          <div className="meta-row">
            <span className="k">场景</span>
            <span className="v mono">{meta?.scenario_id || '—'}</span>
          </div>
          <div className="meta-row">
            <span className="k">运行</span>
            <span className="v mono">{meta?.run_id || '—'}</span>
          </div>
          <div className="meta-row">
            <span className="k">随机种子</span>
            <span className="v mono">
              {Array.isArray(meta?.seeds) && meta.seeds.length > 0 ? meta.seeds.join(', ') : '—'}
            </span>
          </div>
          <div className="meta-row">
            <span className="k">轨迹事件</span>
            <span className="v mono">{fmtInt(meta?.event_count)} 条</span>
          </div>
          <div className="meta-row">
            <span className="k">仿真时域</span>
            <span className="v mono">{fmtNum(meta?.horizon_s, 0)} s</span>
          </div>
        </div>
        {!isReal && meta?.fallback_reason ? (
          <div className="alert alert-warn">
            <IconAlert size={14} />
            <div>
              <b>本地兜底原因：</b>
              {meta.fallback_reason}
            </div>
          </div>
        ) : null}
      </section>
    </div>
  );
}
