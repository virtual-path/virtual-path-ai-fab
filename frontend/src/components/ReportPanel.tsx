// Feasibility report drawer: verdict badge, KPI summary, findings, suggestions,
// NG events and native exports (HTML / JSON via POST /api/export). Built on the
// shared Modal primitive; no window.open, anchors or Blob downloads.
import {
  fmtInt,
  fmtNum,
  fmtPct,
  fmtSimTime,
  formatDateTime,
  paramValueText,
} from '../format';
import type { ReportResponse } from '../types';
import { IconAlert, IconCheck, IconFileText, IconInfo } from './icons';
import { IconExport } from './workbenchIcons';
import { Disclosure, ExportButton, Modal } from './ui';

export interface ReportPanelProps {
  report: ReportResponse;
  onClose: () => void;
}

function sourceText(source: string | undefined): string {
  if (source === 'llm') return 'LLM 生成';
  if (source === 'fallback') return '兜底缓存';
  if (source === 'sim') return '真实 sim';
  if (source === 'local-fallback') return '本地兜底';
  return source || '—';
}

export default function ReportPanel({ report, onClose }: ReportPanelProps) {
  const sim = report.simulation;
  const k = sim.kpi;
  const feasible = report.verdict === 'FEASIBLE';
  const verdictLabel = report.verdict_label || (feasible ? '可行' : '有条件可行');
  const isRealSim = sim.meta?.source === 'sim';
  const ngEvents = sim.ng_events ?? [];
  const params = Object.entries(report.part?.params ?? {});
  const bbox = report.part?.metrics?.bbox_mm;
  const findings = report.findings ?? [];
  const suggestions = report.suggestions ?? [];

  const footer = (
    <>
      <ExportButton
        className="btn btn-primary"
        taskId={report.task_id}
        artifact="report.html"
        label="导出 HTML 报告"
        title="导出独立 HTML 报告到导出文件夹"
        icon={<IconExport size={14} />}
      />
      <ExportButton
        className="btn"
        taskId={report.task_id}
        artifact="report.json"
        label="导出 JSON"
        title="导出报告 JSON 到导出文件夹"
        icon={<IconExport size={14} />}
      />
      <button type="button" className="btn btn-ghost" onClick={onClose}>
        关闭
      </button>
    </>
  );

  return (
    <Modal
      onClose={onClose}
      backdropClassName="drawer"
      className="drawer-panel"
      labelledBy="report-panel-title"
      eyebrow="FEASIBILITY REPORT"
      title="可行性报告"
      titleId="report-panel-title"
      titleIcon={<IconFileText size={18} />}
      headerExtra={<span className="badge badge-slate mono">{report.task_id}</span>}
      closeLabel="关闭报告"
      footer={footer}
    >
      <div className="modal-body">
        {/* Verdict */}
        <div className={`verdict ${feasible ? 'ok' : 'warn'}`}>
          <div className="verdict-icon">
            {feasible ? <IconCheck size={24} /> : <IconAlert size={24} />}
          </div>
          <div className="verdict-text">
            <div className="verdict-kicker">可行性结论</div>
            <div className="verdict-label">{verdictLabel}</div>
            <div className="verdict-desc">
              {feasible
                ? '仿真结果满足交付条件：NG 率 ≤ 15% 且良品产出 ≥ 投产量的 50%。'
                : '存在交付风险：未同时满足 NG 率 ≤ 15% 与良品产出 ≥ 50% 投产量，请参考下方发现与建议。'}
            </div>
          </div>
          <div className="verdict-side">
            <div className="verdict-side-k">生成时间</div>
            <div className="verdict-side-v mono">{formatDateTime(report.generated_at)}</div>
          </div>
        </div>

        {report.prompt ? (
          <div className="report-prompt">
            <span className="report-prompt-k">零件描述</span>
            <span className="report-prompt-v">{report.prompt}</span>
          </div>
        ) : null}

        {/* KPI summary */}
        <section className="report-section">
          <div className="section-title">KPI 摘要</div>
          <div className="report-kpi-grid">
            <div className="rk">
              <div className="rk-k">节拍</div>
              <div className="rk-v mono">
                {fmtNum(k.cycle_time, 1)}
                <span className="rk-u">s</span>
              </div>
            </div>
            <div className={`rk ${k.ng_rate > 0.15 ? 'tone-bad' : k.ng_rate > 0 ? 'tone-warn' : 'tone-ok'}`}>
              <div className="rk-k">NG 率</div>
              <div className="rk-v mono">{fmtPct(k.ng_rate, 1)}</div>
            </div>
            <div className="rk rk-bottleneck">
              <div className="rk-k">瓶颈工位</div>
              <div className="rk-v mono">{k.bottleneck || '—'}</div>
            </div>
            <div className="rk">
              <div className="rk-k">最大利用率</div>
              <div className="rk-v mono">{fmtPct(k.max_utilization, 1)}</div>
            </div>
            <div className="rk">
              <div className="rk-k">良品产出</div>
              <div className="rk-v mono">
                {fmtInt(k.throughput_units)}
                <span className="rk-u">件</span>
              </div>
            </div>
            <div className={`rk ${k.scrap_units > 0 ? 'tone-bad' : ''}`}>
              <div className="rk-k">报废</div>
              <div className="rk-v mono">
                {fmtInt(k.scrap_units)}
                <span className="rk-u">件</span>
              </div>
            </div>
            <div className="rk">
              <div className="rk-k">交付周期</div>
              <div className="rk-v mono">
                {fmtNum(k.lead_time_s, 1)}
                <span className="rk-u">s</span>
              </div>
            </div>
            <div className="rk">
              <div className="rk-k">P95 交付周期</div>
              <div className="rk-v mono">
                {fmtNum(k.lead_time_p95_s, 1)}
                <span className="rk-u">s</span>
              </div>
            </div>
          </div>
        </section>

        {/* Findings + suggestions */}
        <div className="report-two-col">
          <section className="report-section">
            <div className="section-title">主要发现</div>
            {findings.length > 0 ? (
              <ul className="report-list">
                {findings.map((f, i) => (
                  <li key={i}>
                    <IconInfo size={13} />
                    <span>{f}</span>
                  </li>
                ))}
              </ul>
            ) : (
              <div className="placeholder">没有额外发现。</div>
            )}
          </section>

          <section className="report-section">
            <div className="section-title">优化建议</div>
            {suggestions.length > 0 ? (
              <ul className="report-list suggestions">
                {suggestions.map((s, i) => (
                  <li key={i}>
                    <IconCheck size={13} />
                    <span>{s}</span>
                  </li>
                ))}
              </ul>
            ) : (
              <div className="placeholder">暂无建议。</div>
            )}
          </section>
        </div>

        {/* NG events */}
        <section className="report-section">
          <div className="section-title">
            NG 事件 <span className="count-chip">{ngEvents.length}</span>
          </div>
          {ngEvents.length > 0 ? (
            <div className="table-wrap">
              <table className="ng-table">
                <thead>
                  <tr>
                    <th>时间</th>
                    <th>工件</th>
                    <th>工位</th>
                  </tr>
                </thead>
                <tbody>
                  {ngEvents.map((ev, i) => (
                    <tr key={`${ev.job_id}-${ev.t}-${i}`}>
                      <td className="mono">
                        {fmtSimTime(ev.t)}
                        <span className="muted"> · {Number(ev.t).toFixed(1)} s</span>
                      </td>
                      <td className="mono">{ev.job_id}</td>
                      <td>
                        <span className="badge badge-red">{ev.station}</span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <div className="placeholder ok-placeholder">
              <IconCheck size={13} /> 本次仿真未产生 NG 事件（全部为良品）。
            </div>
          )}
        </section>

        {/* Traceability */}
        <section className="report-section">
          <div className="section-title">生成与仿真溯源</div>
          <div className="meta-list">
            <div className="meta-row">
              <span className="k">零件生成</span>
              <span className="v">
                {sourceText(report.generation?.source)} · 重试 {fmtInt(report.generation?.retries)} ·{' '}
                {report.generation?.model ?? '未调用 LLM'}
              </span>
            </div>
            {report.process?.summary ? (
              <div className="meta-row">
                <span className="k">工艺路线</span>
                <span className="v">{report.process.summary}</span>
              </div>
            ) : null}
            <div className="meta-row">
              <span className="k">仿真来源</span>
              <span className="v">
                {sourceText(sim.meta?.source)}
                {!isRealSim && sim.meta?.fallback_reason ? `（${sim.meta.fallback_reason}）` : ''}
              </span>
            </div>
            <div className="meta-row">
              <span className="k">运行 / 场景</span>
              <span className="v">
                {sim.meta?.run_id || '—'} · {sim.meta?.scenario_id || '—'}
              </span>
            </div>
            <div className="meta-row">
              <span className="k">轨迹事件</span>
              <span className="v">{fmtInt(sim.trace_event_count ?? sim.meta?.event_count)} 条</span>
            </div>
            {bbox && bbox.length === 3 ? (
              <div className="meta-row">
                <span className="k">零件包围盒</span>
                <span className="v">{bbox.map((v) => Number(v).toFixed(1)).join(' × ')} mm</span>
              </div>
            ) : null}
          </div>

          {params.length > 0 ? (
            <Disclosure summary="零件建模参数" meta={`（${params.length} 项）`} title="展开 / 收起零件建模参数">
              <div className="params-grid">
                {params.map(([key, value]) => (
                  <div className="param-item" key={key}>
                    <span className="param-key">{key}</span>
                    <span className="param-val mono">{paramValueText(value)}</span>
                  </div>
                ))}
              </div>
            </Disclosure>
          ) : null}
        </section>
      </div>
    </Modal>
  );
}
