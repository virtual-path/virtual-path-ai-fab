"""Feasibility report builder (JSON + standalone HTML)."""
from __future__ import annotations

import html
import math
import string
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
            "drawing_dxf_url": generate.get("drawing_dxf_url"),
            "drawing_svg_url": generate.get("drawing_svg_url"),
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


_HTML_TEMPLATE = string.Template(
    """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Virtual Path AI-Fab · 可行性报告 · $task_id</title>
<style>
  :root { --bg:#f3f4f7; --surface:#ffffff; --ink:#0b1526; --ink-2:#1d2a40; --muted:#66738a; --faint:#97a2b4;
    --line:#e5e8ef; --navy:#0e2146; --blue:#1a52a1; --blue-2:#2f6fe4; --blue-soft:#eaf1fb; --blue-line:#c9dbf6;
    --ok:#12805c; --ok-bg:#e7f6ef; --warn:#b45309; --warn-bg:#fef3e2; --bad:#d14343; --bad-bg:#fdecec;
    --mono:'Cascadia Mono',Consolas,'SF Mono',ui-monospace,monospace;
    --font:'Segoe UI Variable Display','Segoe UI',Inter,'PingFang SC','Microsoft YaHei UI','Microsoft YaHei',sans-serif; }
  * { box-sizing: border-box; }
  body { margin:0; background: radial-gradient(900px 380px at 88% -8%, rgba(47,111,228,.08), transparent 70%), var(--bg);
    color: var(--ink); font-family: var(--font); font-size: 14px; line-height: 1.6; -webkit-font-smoothing: antialiased; }
  main { max-width: 1000px; margin: 0 auto; padding: 40px 28px 56px; }
  .eyebrow { display:inline-flex; align-items:center; gap:8px; font-size:11px; font-weight:700; letter-spacing:.16em;
    text-transform:uppercase; color:#8591a5; }
  .eyebrow::before { content:''; width:7px; height:7px; border-radius:50%; background: var(--blue-2); }
  h1 { margin: 12px 0 0; font-size: 44px; font-weight: 800; letter-spacing: -0.04em; line-height: 1.08; }
  .meta-line { display:flex; flex-wrap:wrap; gap:8px; align-items:center; margin-top:16px; }
  .chip { display:inline-flex; align-items:center; gap:6px; padding:5px 12px; border-radius:999px; border:1px solid var(--line);
    background:#fff; font-size:12px; font-weight:600; color: var(--ink-2); }
  .chip.mono { font-family: var(--mono); font-weight:500; letter-spacing:0; }
  .chip.real { background: var(--ok-bg); border-color:#bfe6d6; color:#0d6b4c; }
  .chip.fallback { background: var(--warn-bg); border-color:#f3d9b4; color:#8a4708; }
  .prompt { margin-top: 22px; display:flex; gap:14px; align-items:baseline; padding: 14px 18px; border-radius: 18px;
    background:#fff; border:1px solid var(--line); font-size: 14px; }
  .prompt .k { flex:0 0 auto; font-size:11px; font-weight:700; letter-spacing:.1em; text-transform:uppercase; color: var(--faint); }
  .prompt .v { font-weight:700; font-size:15px; }
  .hero { margin-top: 16px; display:flex; align-items:center; gap:20px; padding: 26px 28px; border-radius: 28px; color:#fff;
    overflow:hidden; position:relative; background: linear-gradient(135deg,#0b1c3c 0%,#133568 55%,#1c3f80 100%);
    box-shadow: 0 26px 48px -30px rgba(8,24,56,.7); }
  .hero.ok { background: linear-gradient(135deg,#06261e 0%,#0c4534 55%,#126048 100%); }
  .hero::after { content:''; position:absolute; right:-60px; top:-80px; width:240px; height:240px; border-radius:50%;
    background: radial-gradient(circle, rgba(125,211,252,.26), transparent 68%); }
  .hero-icon { flex:0 0 auto; width:58px; height:58px; border-radius:50%; display:grid; place-items:center; font-size:26px;
    font-weight:800; background:rgba(255,255,255,.1); border:1px solid rgba(255,255,255,.2); color:#fcd34d; }
  .hero.ok .hero-icon { color:#6ee7b7; }
  .hero-main { flex:1 1 auto; min-width:0; }
  .hero-kicker { font-size:11px; font-weight:700; letter-spacing:.16em; text-transform:uppercase; color:rgba(226,236,252,.55); }
  .hero-label { margin-top:4px; font-size:44px; font-weight:800; letter-spacing:-.04em; line-height:1.08; }
  .hero-desc { margin-top:8px; max-width:520px; font-size:13px; line-height:1.6; color:rgba(226,236,252,.75); }
  .hero-side { flex:0 0 auto; align-self:flex-start; text-align:right; z-index:1; }
  .hero-side .k { font-size:10px; font-weight:700; letter-spacing:.12em; text-transform:uppercase; color:rgba(226,236,252,.5); }
  .hero-side .v { margin-top:3px; font-family: var(--mono); font-size:12px; color:rgba(226,236,252,.88); }
  h2 { display:flex; align-items:center; gap:9px; margin: 34px 0 12px; font-size:12px; font-weight:700; letter-spacing:.1em; color:#808b9d; }
  h2::before { content:''; width:16px; height:2px; border-radius:2px; background: var(--blue-2); }
  .kpis { display:grid; grid-template-columns: repeat(4, minmax(0,1fr)); gap: 10px; }
  .kpi { background:#fff; border:1px solid var(--line); border-radius:18px; padding: 13px 15px; }
  .kpi .k { font-size:11.5px; font-weight:600; color: var(--muted); }
  .kpi .v { margin-top:5px; font-family: var(--mono); font-size:26px; font-weight:800; letter-spacing:-.05em; line-height:1.1; }
  .kpi .u { font-size:11px; font-weight:600; color: var(--muted); margin-left:2px; letter-spacing:0; }
  .kpi.bad .v { color: var(--bad); } .kpi.warn .v { color: var(--warn); } .kpi.ok .v { color: var(--ok); }
  .kpi.navy { background: var(--navy); border-color: var(--navy); color:#fff; }
  .kpi.navy .k { color:rgba(226,236,252,.62); } .kpi.navy .v { color:#fff; }
  .card { background:#fff; border:1px solid var(--line); border-radius:20px; padding: 6px 16px 8px; }
  table { width:100%; border-collapse:collapse; font-size:13px; }
  th { text-align:left; padding: 10px 8px 8px; border-bottom:1px solid var(--line); font-size:10px; font-weight:700;
    letter-spacing:.08em; text-transform:uppercase; color: var(--faint); }
  td { padding: 11px 8px; border-bottom:1px solid #f0f2f6; }
  tr:last-child td { border-bottom:none; }
  td.mono, .mono { font-family: var(--mono); font-variant-numeric: tabular-nums; }
  td.num, th.num { text-align:right; }
  .bar { height:5px; margin-top:6px; border-radius:999px; background:#edf0f5; overflow:hidden; }
  .bar i { display:block; height:100%; border-radius:999px; background: linear-gradient(90deg,#3b82f6,#1a52a1); }
  .pill { display:inline-flex; padding:2px 9px; border-radius:999px; background: var(--navy); color:#fff; font-family: var(--mono);
    font-size:11px; font-weight:700; }
  .pill.sm { font-size:9px; padding:1px 6px; margin-left:5px; vertical-align:1px; }
  .steps { display:grid; grid-template-columns: 1fr 1fr; gap: 12px; }
  .step { background:#fff; border:1px solid var(--line); border-radius:20px; padding: 16px; }
  .step .top { display:flex; justify-content:space-between; align-items:center; margin-bottom:8px; }
  .step .idx { font-family: var(--mono); font-size:12px; font-weight:700; color: var(--blue-2); }
  .step .name { margin-top:7px; font-size:16px; font-weight:800; letter-spacing:-.02em; }
  .step .desc { margin-top:4px; font-size:12.5px; line-height:1.6; color: var(--muted); }
  .cols { display:grid; grid-template-columns: 1fr 1fr; gap: 20px; }
  ul.list { list-style:none; margin:0; padding:0; display:flex; flex-direction:column; gap:8px; }
  ul.list li { display:flex; gap:9px; padding: 10px 12px; border-radius:14px; background:#fff; border:1px solid var(--line);
    font-size:12.5px; line-height:1.6; color: var(--ink-2); }
  ul.list li::before { content:'●'; font-size:9px; line-height:2; color: var(--blue-2); flex:0 0 auto; }
  ul.list.ok li::before { color: var(--ok); }
  .drawing-links { padding:11px 8px 7px; border-top:1px solid var(--line); font-size:12.5px; color: var(--muted); }
  .drawing-links a { color: var(--blue); font-weight:700; text-decoration:none; }
  .ng { display:flex; flex-wrap:wrap; gap:8px; }
  .ng .chip { font-family: var(--mono); font-weight:500; }
  .ng .chip b { color: var(--bad); }
  .empty-ok { padding: 12px 14px; border-radius:14px; background: var(--ok-bg); border:1px solid #bfe6d6; color:#0d6b4c;
    font-size:13px; font-weight:600; }
  footer { margin-top: 38px; padding-top: 16px; border-top: 1px solid var(--line); display:flex; flex-wrap:wrap; gap: 8px 18px;
    justify-content:space-between; color: var(--faint); font-size:11.5px; }
  footer .mono { font-size:11px; }
  @media (max-width: 760px) { .kpis { grid-template-columns: 1fr 1fr; } .steps, .cols { grid-template-columns: 1fr; } h1 { font-size: 34px; }
    .hero { flex-wrap: wrap; } .hero-side { text-align:left; } }
  @media print { body { background:#fff; } main { max-width:none; padding: 0; }
    .hero, .kpi.navy, .pill, .bar i { -webkit-print-color-adjust: exact; print-color-adjust: exact; } }
</style>
</head>
<body>
<main>
  <div class="eyebrow">Feasibility Report · Virtual Path AI-Fab</div>
  <h1>可行性报告</h1>
  <div class="meta-line">
    <span class="chip mono">$task_id</span>
    <span class="chip $source_chip_class">$source_chip</span>
    <span class="chip">生成时间 $generated_at</span>
  </div>

  <div class="prompt"><span class="k">零件描述</span><span class="v">$prompt</span></div>

  <section class="hero $verdict_class">
    <div class="hero-icon">$verdict_icon</div>
    <div class="hero-main">
      <div class="hero-kicker">可行性结论 · Verdict</div>
      <div class="hero-label">$verdict_label</div>
      <div class="hero-desc">$verdict_desc</div>
    </div>
    <div class="hero-side"><div class="k">Verdict</div><div class="v">$verdict_code</div></div>
  </section>

  <h2>KPI 摘要</h2>
  <div class="kpis">
    <div class="kpi"><div class="k">节拍 · Takt</div><div class="v">$cycle_time<span class="u">s</span></div></div>
    <div class="kpi $ng_class"><div class="k">NG 率</div><div class="v">$ng_rate</div></div>
    <div class="kpi navy"><div class="k">瓶颈工位</div><div class="v">$bottleneck</div></div>
    <div class="kpi"><div class="k">最大利用率</div><div class="v">$max_util</div></div>
    <div class="kpi ok"><div class="k">良品产出</div><div class="v">$throughput<span class="u">件</span></div></div>
    <div class="kpi $scrap_class"><div class="k">报废</div><div class="v">$scrap<span class="u">件</span></div></div>
    <div class="kpi"><div class="k">平均交付周期</div><div class="v">$lead_time<span class="u">s</span></div></div>
    <div class="kpi"><div class="k">P95 交付周期</div><div class="v">$lead_p95<span class="u">s</span></div></div>
  </div>

  <h2>工位指标</h2>
  <div class="card">
    <table>
      <thead><tr><th>工位</th><th>利用率</th><th class="num">完成</th><th class="num">报废</th><th>OEE</th></tr></thead>
      <tbody>$station_rows</tbody>
    </table>
  </div>

  <h2>工艺路线</h2>
  <div class="steps">$step_cards</div>

  <div class="cols" style="margin-top:34px">
    <div><h2 style="margin-top:0">主要发现 · Findings</h2><ul class="list">$finding_items</ul></div>
    <div><h2 style="margin-top:0">优化建议 · Suggestions</h2><ul class="list ok">$suggestion_items</ul></div>
  </div>

  <h2>NG 事件</h2>
  $ng_block

  <h2>零件参数</h2>
  <div class="card">
    <table><tbody>$param_rows</tbody></table>
    $drawing_links
  </div>

  <footer>
    <span>Virtual Path AI-Fab · $trace_count 条轨迹事件 · 数据来源：$source_label</span>
    <span class="mono">run $run_id · scenario $scenario_id</span>
  </footer>
</main>
</body>
</html>
"""
)


def _station_rows_html(stations: list[dict[str, Any]], bottleneck: str) -> str:
    if not stations:
        return "<tr><td colspan='5'>—</td></tr>"
    pieces: list[str] = []
    for station in stations:
        sid = str(station.get("station_id", ""))
        util = float(station.get("utilization", 0.0) or 0.0) * 100.0
        oee = float(station.get("oee", 0.0) or 0.0) * 100.0
        scrap = int(station.get("scrap_units", 0) or 0)
        flag = " <span class='pill sm'>瓶颈</span>" if sid == bottleneck else ""
        scrap_style = " style='color:#d14343'" if scrap > 0 else ""
        util_w = min(100.0, max(0.0, util))
        oee_w = min(100.0, max(0.0, oee))
        pieces.append(
            f"<tr><td><b>{_esc(sid)}</b>{flag}</td>"
            f"<td><span class='mono'>{util:.1f}%</span><div class='bar'><i style='width:{util_w:.1f}%'></i></div></td>"
            f"<td class='num mono'>{int(station.get('completed_units', 0) or 0)}</td>"
            f"<td class='num mono'{scrap_style}>{scrap}</td>"
            f"<td><span class='mono'>{oee:.1f}%</span><div class='bar'>"
            f"<i style='width:{oee_w:.1f}%;background:linear-gradient(90deg,#3c5a8c,#0e2146)'></i></div></td></tr>"
        )
    return "".join(pieces)


def render_report_html(report: dict[str, Any]) -> str:
    """Standalone, printable HTML report page (same light editorial style as the app)."""
    kpi = report["simulation"]["kpi"]
    meta = report["simulation"]["meta"]
    feasible = report["verdict"] == "FEASIBLE"
    is_real = meta.get("source") == "sim"
    steps = report["process"]["steps"] or []

    ng_rate = float(kpi.get("ng_rate", 0.0) or 0.0)
    scrap = int(kpi.get("scrap_units", 0) or 0)
    throughput = int(kpi.get("throughput_units", 0) or 0)
    bottleneck = str(kpi.get("bottleneck") or "—")
    bottleneck_name = next((s.get("name") or "" for s in steps if s.get("station") == bottleneck), "")

    step_cards = "".join(
        f"<div class='step'><div class='top'><span class='idx'>{i + 1:02d}</span>"
        f"<span class='pill'>{_esc(step.get('station'))}</span></div>"
        f"<div class='name'>{_esc(step.get('name') or step.get('op'))}</div>"
        f"<div class='desc'>{_esc(step.get('description'))}</div></div>"
        for i, step in enumerate(steps)
    ) or "<div class='step'><div class='desc'>—</div></div>"

    findings = report.get("findings") or []
    suggestions = report.get("suggestions") or []
    finding_items = "".join(f"<li><span>{_esc(item)}</span></li>" for item in findings) or "<li><span>—</span></li>"
    suggestion_items = "".join(f"<li><span>{_esc(item)}</span></li>" for item in suggestions) or "<li><span>—</span></li>"

    ng_events = report["simulation"].get("ng_events") or []
    if ng_events:
        ng_block = "<div class='ng'>" + "".join(
            f"<span class='chip'><b>NG</b> {_esc(e.get('job_id'))} · {_esc(e.get('station'))} · t={_num(e.get('t'), 1)} s</span>"
            for e in ng_events
        ) + "</div>"
    else:
        ng_block = "<div class='empty-ok'>本次仿真未产生 NG 事件（全部为良品）。</div>"

    params = report["part"]["params"] or {}
    param_rows = "".join(
        f"<tr><td style='color:#66738a;width:46%'>{_esc(key)}</td><td class='mono'>{_esc(value)}</td></tr>"
        for key, value in params.items()
    ) or "<tr><td colspan='2'>—</td></tr>"
    drawing_links_parts: list[str] = []
    if report["part"].get("drawing_dxf_url"):
        drawing_links_parts.append(f"<a href=\"{_esc(report['part']['drawing_dxf_url'])}\" download>DXF</a>")
    if report["part"].get("drawing_svg_url"):
        drawing_links_parts.append(f"<a href=\"{_esc(report['part']['drawing_svg_url'])}\" download>SVG</a>")
    drawing_links = (
        "<div class='drawing-links'>工程图 · Engineering drawing：" + " / ".join(drawing_links_parts) + "</div>"
        if drawing_links_parts
        else ""
    )

    values = {
        "task_id": _esc(report.get("task_id")),
        "generated_at": _esc(report.get("generated_at")),
        "prompt": _esc(report.get("prompt")),
        "source_chip": "真实 sim 仿真" if is_real else "本地兜底轨迹",
        "source_chip_class": "real" if is_real else "fallback",
        "source_label": "virtual-path-sim（真实 sim）" if is_real else "本地确定性兜底",
        "verdict_class": "ok" if feasible else "warn",
        "verdict_icon": "&#10003;" if feasible else "!",
        "verdict_label": _esc(report.get("verdict_label")),
        "verdict_code": _esc(report.get("verdict")),
        "verdict_desc": _esc(
            "仿真结果满足交付条件：NG 率 ≤ 15% 且良品产出 ≥ 投产量的 50%。"
            if feasible
            else "存在交付风险：未同时满足 NG 率 ≤ 15% 与良品产出 ≥ 50% 投产量，请参考下方发现与建议。"
        ),
        "cycle_time": _num(kpi.get("cycle_time"), 1),
        "ng_class": "bad" if ng_rate > 0.15 else ("warn" if ng_rate > 0 else "ok"),
        "ng_rate": f"{ng_rate * 100:.1f}%",
        "bottleneck": _esc(bottleneck),
        "max_util": f"{float(kpi.get('max_utilization', 0.0) or 0.0) * 100:.1f}%",
        "throughput": str(throughput),
        "scrap_class": "bad" if scrap > 0 else "",
        "scrap": str(scrap),
        "lead_time": _num(kpi.get("lead_time_s"), 1),
        "lead_p95": _num(kpi.get("lead_time_p95_s"), 1),
        "station_rows": _station_rows_html(kpi.get("stations") or [], bottleneck),
        "step_cards": step_cards,
        "finding_items": finding_items,
        "suggestion_items": suggestion_items,
        "ng_block": ng_block,
        "param_rows": param_rows,
        "drawing_links": drawing_links,
        "trace_count": _esc(report["simulation"].get("trace_event_count")),
        "run_id": _esc(meta.get("run_id") or "n/a"),
        "scenario_id": _esc(meta.get("scenario_id")),
    }
    _ = bottleneck_name
    return _HTML_TEMPLATE.substitute(values)
