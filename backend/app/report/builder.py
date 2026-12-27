"""Feasibility report builder (JSON + standalone HTML)."""
from __future__ import annotations

import html
import math
from datetime import datetime, timezone
from typing import Any

NG_RATE_LIMIT = 0.15
THROUGHPUT_RATIO_LIMIT = 0.5


class ReportNotFound(LookupError):
    """Unknown task id."""


class ReportIncomplete(RuntimeError):
    """The task has not reached the stage needed to build a report."""


def _fmt_pct(value: float) -> str:
    return f"{value * 100:.1f}%"


def build_report(task: dict[str, Any]) -> dict[str, Any]:
    generate = task.get("generate")
    process = task.get("process")
    simulation = task.get("simulate")
    if not generate:
        raise ReportIncomplete("task has no CAD generation result yet (call /api/generate first)")
    if not simulation:
        raise ReportIncomplete("task has no simulation result yet (call /api/simulate first)")

    kpi = simulation.get("kpi") or {}
    meta = simulation.get("meta") or {}
    trace = simulation.get("trace") or []
    steps = simulation.get("steps") or (process or {}).get("steps") or []

    ng_events = [
        {
            "t": round(float(event.get("t", 0.0)), 2),
            "job_id": event.get("entityId"),
            "station": event.get("stationId"),
        }
        for event in trace
        if event.get("type") == "job.finish" and bool((event.get("data") or {}).get("scrapped"))
    ]

    throughput = int(kpi.get("throughput_units", 0) or 0)
    scrap = int(kpi.get("scrap_units", 0) or 0)
    planned = max(1, int(meta.get("workpieces") or (throughput + scrap) or 1))
    workpieces = planned
    ng_rate = float(kpi.get("ng_rate", scrap / workpieces if workpieces else 0.0) or 0.0)
    bottleneck = str(kpi.get("bottleneck") or "—")
    cycle_time = float(kpi.get("cycle_time", 0.0) or 0.0)
    max_util = float(kpi.get("max_utilization", 0.0) or 0.0)
    stations = kpi.get("stations") or []
    bottleneck_station = next((s for s in stations if s.get("station_id") == bottleneck), None)

    feasible = ng_rate <= NG_RATE_LIMIT and throughput >= THROUGHPUT_RATIO_LIMIT * workpieces
    verdict = "FEASIBLE" if feasible else "CONDITIONAL"
    verdict_label = "可行" if feasible else "有条件可行"

    generation = {
        "source": generate.get("source"),
        "retries": generate.get("retries", 0),
        "model": generate.get("model"),
    }
    generation_source = "LLM" if generation["source"] == "llm" else "cached fallback"

    findings: list[str] = [
        f"Throughput {throughput}/{workpieces} good units with {scrap} scrapped part(s); "
        f"NG rate {_fmt_pct(ng_rate)} (limit {_fmt_pct(NG_RATE_LIMIT)}).",
        f"Takt time {cycle_time:.1f} s, average lead time {float(kpi.get('lead_time_s', 0.0)):.1f} s, "
        f"max station utilisation {_fmt_pct(max_util)}.",
        f"Primary bottleneck: {bottleneck}"
        + (
            f" (utilisation {_fmt_pct(float(bottleneck_station.get('utilization', 0.0)))}, "
            f"OEE {_fmt_pct(float(bottleneck_station.get('oee', 0.0)))})."
            if bottleneck_station
            else "."
        ),
        f"CAD script source: {generation_source}"
        + (f" ({generation['model']}, {generation['retries']} retries)." if generation["retries"] else "."),
    ]
    if ng_events:
        stations_with_ng = sorted({str(event["station"]) for event in ng_events})
        findings.append(
            f"{len(ng_events)} NG part(s) rejected at {', '.join(stations_with_ng)} (inspection gate)."
        )
    if meta.get("source") == "local-fallback":
        findings.append(
            "Simulation used the deterministic local fallback (virtual-path-sim was not reachable); "
            "KPIs are illustrative, not authoritative DES results."
        )
    else:
        findings.append(
            f"Authoritative discrete-event simulation via virtual-path-sim (run {meta.get('run_id')}, "
            f"{meta.get('event_count', len(trace))} trace events)."
        )

    suggestions: list[str] = []
    if bottleneck and bottleneck != "—":
        suggestions.append(
            f"Relieve the bottleneck at {bottleneck}: add a parallel station, shorten its cycle time, "
            "or rebalance work across stations."
        )
    if ng_rate > 0.05:
        suggestions.append(
            f"NG rate {_fmt_pct(ng_rate)} exceeds 5%: review the inspection gate scrap rate, tooling and "
            "upstream drilling quality before releasing the process."
        )
    if meta.get("source") == "local-fallback":
        suggestions.append("Start virtual-path-sim and re-run the simulation for authoritative KPIs.")
    if generation["source"] != "llm":
        suggestions.append(
            "Configure an LLM (any OpenAI-compatible endpoint) to generate part scripts live instead of the cached fallback."
        )
    if not suggestions:
        suggestions.append("No blocking issues found; freeze parameters and release to the pilot build.")

    process_steps = steps or ((process or {}).get("steps") or [])
    return {
        "task_id": task.get("id"),
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "prompt": task.get("prompt") or generate.get("prompt") or "",
        "part": {
            "stl_url": generate.get("stl_url"),
            "step_url": generate.get("step_url"),
            "params": generate.get("params") or {},
            "metrics": generate.get("metrics") or {},
        },
        "generation": generation,
        "process": {
            "steps": process_steps,
            "summary": (process or {}).get("summary") or "",
        },
        "simulation": {
            "kpi": kpi,
            "meta": meta,
            "trace_event_count": len(trace),
            "ng_events": ng_events,
        },
        "verdict": verdict,
        "verdict_label": verdict_label,
        "findings": findings,
        "suggestions": suggestions,
    }


def _esc(value: Any) -> str:
    return html.escape(str(value if value is not None else "—"))


def _num(value: Any, digits: int = 1) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    if math.isnan(number):
        return "—"
    return f"{number:.{digits}f}"


def render_report_html(report: dict[str, Any]) -> str:
    """Standalone, printable HTML report page."""
    kpi = report["simulation"]["kpi"]
    meta = report["simulation"]["meta"]
    verdict = report["verdict"]
    verdict_class = "ok" if verdict == "FEASIBLE" else "warn"
    ng_rate = float(kpi.get("ng_rate", 0.0) or 0.0) * 100.0
    max_util = float(kpi.get("max_utilization", 0.0) or 0.0) * 100.0

    station_rows = "".join(
        f"<tr><td>{_esc(s.get('station_id'))}</td><td>{_num(float(s.get('utilization', 0)) * 100)}%</td>"
        f"<td>{_esc(s.get('completed_units'))}</td><td>{_esc(s.get('scrap_units'))}</td>"
        f"<td>{_num(float(s.get('oee', 0)) * 100)}%</td></tr>"
        for s in (kpi.get("stations") or [])
    ) or "<tr><td colspan='5'>—</td></tr>"

    step_items = "".join(
        f"<li><b>{_esc(step.get('station'))} · {_esc(step.get('name') or step.get('op'))}</b> — {_esc(step.get('description'))}</li>"
        for step in (report["process"]["steps"] or [])
    ) or "<li>—</li>"

    findings = "".join(f"<li>{_esc(item)}</li>" for item in report["findings"])
    suggestions = "".join(f"<li>{_esc(item)}</li>" for item in report["suggestions"])
    ng_items = ", ".join(
        f"job {_esc(e['job_id']).replace('job_', '')} @ {_esc(e['station'])} (t={_num(e['t'], 1)}s)"
        for e in (report["simulation"]["ng_events"] or [])
    ) or "none"

    params_rows = "".join(
        f"<tr><td>{_esc(k)}</td><td>{_esc(v)}</td></tr>" for k, v in (report["part"]["params"] or {}).items()
    ) or "<tr><td colspan='2'>—</td></tr>"

    source_label = "virtual-path-sim" if meta.get("source") == "sim" else "local deterministic fallback"

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>AI-Fab 可行性报告 · {_esc(report['task_id'])}</title>
<style>
  :root {{ color-scheme: dark; }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; padding: 32px; background: #0a0f1a; color: #e5e7eb;
         font-family: "Segoe UI", "Microsoft YaHei", system-ui, sans-serif; line-height: 1.6; }}
  main {{ max-width: 900px; margin: 0 auto; }}
  h1 {{ margin: 0 0 4px; font-size: 26px; letter-spacing: .3px; }}
  h2 {{ margin: 28px 0 10px; font-size: 16px; text-transform: uppercase; letter-spacing: 1.2px; color: #7dd3fc; }}
  .sub {{ color: #94a3b8; font-size: 13px; }}
  .prompt {{ margin: 18px 0; padding: 12px 16px; background: #111a2c; border: 1px solid #1f2a3a; border-radius: 10px; }}
  .verdict {{ display: inline-block; margin: 14px 0 4px; padding: 8px 18px; border-radius: 999px; font-weight: 700; font-size: 18px; }}
  .verdict.ok {{ background: rgba(34,197,94,.15); color: #4ade80; border: 1px solid rgba(34,197,94,.5); }}
  .verdict.warn {{ background: rgba(245,158,11,.15); color: #fbbf24; border: 1px solid rgba(245,158,11,.5); }}
  .cards {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 10px; }}
  .card {{ background: #111a2c; border: 1px solid #1f2a3a; border-radius: 10px; padding: 12px 14px; }}
  .card .label {{ color: #94a3b8; font-size: 12px; }}
  .card .value {{ font-family: Consolas, "SFMono-Regular", monospace; font-size: 22px; font-weight: 700; color: #f8fafc; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th, td {{ text-align: left; padding: 7px 10px; border-bottom: 1px solid #1f2a3a; }}
  th {{ color: #94a3b8; font-weight: 600; }}
  ul {{ margin: 6px 0; padding-left: 20px; }}
  li {{ margin: 4px 0; }}
  .cols {{ display: grid; grid-template-columns: 1fr 1fr; gap: 18px; }}
  .muted {{ color: #94a3b8; font-size: 12px; }}
  footer {{ margin-top: 28px; padding-top: 12px; border-top: 1px solid #1f2a3a; color: #64748b; font-size: 12px; }}
  @media print {{ body {{ background: #fff; color: #111; }} .card, .prompt {{ background: #fff; border-color: #ccc; }} .card .value {{ color: #111; }} }}
</style>
</head>
<body>
<main>
  <h1>Virtual Path AI-Fab · 可制造性报告</h1>
  <div class="sub">Task {_esc(report['task_id'])} · {_esc(report['generated_at'])} · simulation source: {_esc(source_label)}</div>
  <div class="prompt"><b>需求</b> · {_esc(report['prompt'])}</div>
  <div class="verdict {verdict_class}">{_esc(report['verdict_label'])} · {_esc(verdict)}</div>

  <h2>KPI</h2>
  <div class="cards">
    <div class="card"><div class="label">节拍 cycle time (s)</div><div class="value">{_num(kpi.get('cycle_time'), 2)}</div></div>
    <div class="card"><div class="label">NG 率 ng rate</div><div class="value">{ng_rate:.1f}%</div></div>
    <div class="card"><div class="label">瓶颈工位 bottleneck</div><div class="value">{_esc(kpi.get('bottleneck'))}</div></div>
    <div class="card"><div class="label">良品 / 报废</div><div class="value">{_esc(kpi.get('throughput_units'))} / {_esc(kpi.get('scrap_units'))}</div></div>
    <div class="card"><div class="label">平均交付周期 (s)</div><div class="value">{_num(kpi.get('lead_time_s'), 1)}</div></div>
    <div class="card"><div class="label">最高利用率</div><div class="value">{max_util:.1f}%</div></div>
  </div>

  <h2>工位指标</h2>
  <table><thead><tr><th>工位</th><th>利用率</th><th>完成</th><th>报废</th><th>OEE</th></tr></thead><tbody>{station_rows}</tbody></table>

  <h2>工序链</h2>
  <ul>{step_items}</ul>

  <div class="cols">
    <div><h2>发现 Findings</h2><ul>{findings}</ul></div>
    <div><h2>建议 Suggestions</h2><ul>{suggestions}</ul></div>
  </div>

  <h2>NG 事件</h2>
  <p>{ng_items}</p>

  <h2>零件参数</h2>
  <table><tbody>{params_rows}</tbody></table>

  <footer>
    Generated by Virtual Path AI-Fab · trace events: {_esc(report['simulation']['trace_event_count'])} ·
    run: {_esc(meta.get('run_id') or 'n/a')} · scenario: {_esc(meta.get('scenario_id'))}
  </footer>
</main>
</body>
</html>
"""
