"""Feasibility report builder (JSON + standalone HTML)."""
from __future__ import annotations

import html
import math
import string
from datetime import datetime, timezone
from typing import Any

from app.materials import estimate_mass_kg, resolve_material

NG_RATE_LIMIT = 0.15
THROUGHPUT_RATIO_LIMIT = 0.5


class ReportNotFound(LookupError):
    """Unknown task id."""


class ReportIncomplete(RuntimeError):
    """The task has not reached the stage needed to build a report."""


def _fmt_pct(value: float) -> str:
    return f"{value * 100:.1f}%"


def _qa_count(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    number = float(value)
    if number != number or number < 0:
        return 0
    return int(number)


def _drawing_qa_summary(generate: dict[str, Any]) -> dict[str, Any] | None:
    """Small, report-friendly summary of the compact ``generate["drawing_qa"]`` (None when absent)."""
    raw = generate.get("drawing_qa")
    if not isinstance(raw, dict) or not raw:
        return None
    status = raw.get("status") if isinstance(raw.get("status"), str) and raw.get("status").strip() else None
    publishable = raw.get("publishable") if isinstance(raw.get("publishable"), bool) else None

    def _text(key: str) -> str | None:
        value = raw.get(key)
        return value.strip() if isinstance(value, str) and value.strip() else None

    summary_raw = raw.get("summary") if isinstance(raw.get("summary"), dict) else {}
    dfm_raw = raw.get("dfm") if isinstance(raw.get("dfm"), dict) else {}
    dfm_summary_raw = dfm_raw.get("summary") if isinstance(dfm_raw.get("summary"), dict) else {}
    errors_raw = raw.get("errors") if isinstance(raw.get("errors"), list) else []
    errors = [str(item) for item in errors_raw if isinstance(item, str) and item.strip()][:6]
    return {
        "status": status,
        "publishable": publishable,
        "drawing_number": _text("drawing_number"),
        "revision": _text("revision"),
        "generated_at": _text("generated_at"),
        "geometry_sha256": _text("geometry_sha256"),
        "summary": {
            "pass": _qa_count(summary_raw.get("pass")),
            "warn": _qa_count(summary_raw.get("warn")),
            "fail": _qa_count(summary_raw.get("fail")),
        },
        "dfm": {
            "error": _qa_count(dfm_summary_raw.get("error")),
            "warn": _qa_count(dfm_summary_raw.get("warn")),
            "info": _qa_count(dfm_summary_raw.get("info")),
        },
        "errors": errors,
    }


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

    params = generate.get("params") or {}
    metrics = generate.get("metrics") or {}
    raw_material = generate.get("material") if isinstance(generate.get("material"), dict) else None
    if raw_material and raw_material.get("name"):
        material_id = raw_material.get("id")
        material_name = str(raw_material.get("name"))
        material_standard = raw_material.get("standard")
        material_source = raw_material.get("source")
        density = raw_material.get("density_g_cm3")
    else:
        # Payloads saved before material tracking fall back to params["material"] / default 45 steel.
        legacy = params.get("material") if isinstance(params, dict) and isinstance(params.get("material"), str) else None
        fallback_material = resolve_material(legacy, "")
        material_id = fallback_material["id"]
        material_name = fallback_material["name"]
        material_standard = fallback_material["standard"]
        material_source = "default"
        density = fallback_material["density_g_cm3"]
    part_material = {
        "id": material_id,
        "name": material_name,
        "standard": material_standard,
        "source": material_source,
    }
    raw_mass = metrics.get("mass_kg") if isinstance(metrics, dict) else None
    if isinstance(raw_mass, bool) or not isinstance(raw_mass, (int, float)):
        mass_kg = estimate_mass_kg(metrics.get("volume_mm3") if isinstance(metrics, dict) else None, density)
    else:
        mass_kg = round(float(raw_mass), 3)
    raw_assumptions = generate.get("assumptions")
    assumptions = (
        [item.strip() for item in raw_assumptions if isinstance(item, str) and item.strip()]
        if isinstance(raw_assumptions, list)
        else []
    )
    drawing_qa = _drawing_qa_summary(generate)
    raw_revision = generate.get("revision")
    revision = raw_revision.strip() if isinstance(raw_revision, str) and raw_revision.strip() else None
    raw_history = generate.get("edit_history")
    edit_history_count = (
        len([item for item in raw_history if isinstance(item, dict)])
        if isinstance(raw_history, list) else 0
    )
    raw_input_image_url = generate.get("input_image_url")
    input_image_url = (
        raw_input_image_url.strip()
        if isinstance(raw_input_image_url, str) and raw_input_image_url.strip()
        else None
    )
    raw_input_image = generate.get("input_image")
    input_image_meta = dict(raw_input_image) if isinstance(raw_input_image, dict) else None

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
    material_finding = f"Part material: {material_name}"
    if material_standard:
        material_finding += f" ({material_standard})"
    if isinstance(mass_kg, (int, float)):
        material_finding += f", estimated mass {mass_kg:.3f} kg"
    findings.append(material_finding + ".")
    if assumptions:
        findings.append(
            f"{len(assumptions)} design assumption(s) were recorded during CAD generation; review them in the part section."
        )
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
    if drawing_qa is not None:
        qa_status = drawing_qa.get("status")
        qa_label = {"passed": "passed", "warnings": "passed with warnings", "failed": "FAILED"}.get(
            str(qa_status), str(qa_status or "unknown")
        )
        qa_counts = drawing_qa["summary"]
        qa_dfm = drawing_qa["dfm"]
        number_text = f" ({drawing_qa['drawing_number']})" if drawing_qa.get("drawing_number") else ""
        findings.append(
            f"Engineering drawing QA gate {qa_label}{number_text}: {qa_counts['pass']} passed / "
            f"{qa_counts['warn']} warning(s) / {qa_counts['fail']} failed checks; DFM {qa_dfm['error']} error / "
            f"{qa_dfm['warn']} warn / {qa_dfm['info']} info."
        )
    if edit_history_count:
        findings.append(
            f"CAD/drawing edited {edit_history_count} time(s); current revision {revision or 'A'}."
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
    if drawing_qa is not None and drawing_qa.get("publishable") is False:
        suggestions.append(
            "The engineering drawing QA gate blocked publishing: resolve the failed checks in the QA report and regenerate."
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
            "drawing_pdf_url": generate.get("drawing_pdf_url"),
            "drawing_qa_url": generate.get("drawing_qa_url"),
            "mbd_url": generate.get("mbd_url"),
            "drawing_qa": drawing_qa,
            "revision": revision,
            "edit_history_count": edit_history_count,
            "params": params,
            "metrics": metrics,
            "material": part_material,
            "mass_kg": mass_kg,
            "assumptions": assumptions,
            # Reference image provenance (image -> CAD runs): URL to final/input.png + metadata.
            # Legacy text-only payloads simply report None for both fields.
            "input_image_url": input_image_url,
            "input_image": input_image_meta,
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
  .qa-line { border-top:none; padding-top:2px; padding-bottom:11px; }
  .qa-verdict { font-weight:700; }
  .qa-verdict.ok { color: var(--ok); } .qa-verdict.warn { color: var(--warn); } .qa-verdict.bad { color: var(--bad); }
  .part-summary { display:flex; flex-wrap:wrap; gap:8px; padding: 12px 8px 4px; }
  .part-summary .chip { background: var(--blue-soft); border-color: var(--blue-line); color: var(--navy); }
  .assumptions { padding: 10px 8px 8px; border-top:1px solid var(--line); }
  .assumptions-title { font-size:11px; font-weight:700; letter-spacing:.08em; color: var(--faint); margin-bottom:8px; }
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
    $part_summary
    <table><tbody>$param_rows</tbody></table>
    $assumption_block
    $drawing_links
    $qa_block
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
    part = report["part"]
    part_material = part.get("material") if isinstance(part.get("material"), dict) else {}
    summary_bits: list[str] = []
    if part_material.get("name"):
        material_text = _esc(part_material.get("name"))
        if part_material.get("standard"):
            material_text += f"（{_esc(part_material.get('standard'))}）"
        source_text = {"selected": "手动选择", "detected": "提示词识别", "default": "默认"}.get(
            str(part_material.get("source")), "默认"
        )
        summary_bits.append(f"<span class='chip'>材料 {material_text} · {source_text}</span>")
    if isinstance(part.get("mass_kg"), (int, float)):
        summary_bits.append(f"<span class='chip mono'>重量约 {float(part['mass_kg']):.3f} kg</span>")
    part_revision = part.get("revision")
    if isinstance(part_revision, str) and part_revision and part_revision != "A":
        summary_bits.append(f"<span class='chip mono'>版本 {_esc(part_revision)}</span>")
    part_edit_count = part.get("edit_history_count")
    if isinstance(part_edit_count, int) and part_edit_count > 0:
        summary_bits.append(f"<span class='chip'>已编辑 {part_edit_count} 次</span>")
    if part.get("input_image_url"):
        summary_bits.append(
            f"<a class='chip' style='text-decoration:none' href=\"{_esc(part['input_image_url'])}\" "
            "target='_blank' rel='noopener'>参考图</a>"
        )
    part_summary = f"<div class='part-summary'>{''.join(summary_bits)}</div>" if summary_bits else ""
    assumptions = part.get("assumptions") or []
    if assumptions:
        assumption_items = "".join(f"<li><span>{_esc(item)}</span></li>" for item in assumptions)
        assumption_block = (
            "<div class='assumptions'><div class='assumptions-title'>设计假设 · Assumptions</div>"
            f"<ul class='list'>{assumption_items}</ul></div>"
        )
    else:
        assumption_block = ""
    drawing_links_parts: list[str] = []
    if part.get("drawing_dxf_url"):
        drawing_links_parts.append(f"<a href=\"{_esc(part['drawing_dxf_url'])}\" download>DXF</a>")
    if part.get("drawing_svg_url"):
        drawing_links_parts.append(f"<a href=\"{_esc(part['drawing_svg_url'])}\" download>SVG</a>")
    if part.get("drawing_pdf_url"):
        drawing_links_parts.append(f"<a href=\"{_esc(part['drawing_pdf_url'])}\" download>PDF</a>")
    if part.get("drawing_qa_url"):
        drawing_links_parts.append(f"<a href=\"{_esc(part['drawing_qa_url'])}\" download>QA 报告 JSON</a>")
    if part.get("mbd_url"):
        drawing_links_parts.append(f"<a href=\"{_esc(part['mbd_url'])}\" download>MBD JSON</a>")
    drawing_links = (
        "<div class='drawing-links'>工程图 · Engineering drawing：" + " / ".join(drawing_links_parts) + "</div>"
        if drawing_links_parts
        else ""
    )
    qa_summary = part.get("drawing_qa") if isinstance(part.get("drawing_qa"), dict) else None
    qa_block = ""
    if qa_summary is not None:
        qa_status = str(qa_summary.get("status") or "")
        qa_text = {"passed": "工程图 QA 通过", "warnings": "工程图 QA 有警告", "failed": "工程图 QA 未通过"}.get(
            qa_status, "工程图 QA"
        )
        qa_class = {"passed": "ok", "warnings": "warn", "failed": "bad"}.get(qa_status, "")
        qa_bits: list[str] = [f"<span class='qa-verdict {qa_class}'>{_esc(qa_text)}</span>"]
        if qa_summary.get("drawing_number"):
            qa_bits.append(f"图号 <span class='mono'>{_esc(qa_summary['drawing_number'])}</span>")
        if qa_summary.get("revision"):
            qa_bits.append(f"版本 {_esc(qa_summary['revision'])}")
        sha = qa_summary.get("geometry_sha256")
        if isinstance(sha, str) and sha:
            qa_bits.append(f"SHA-256 <span class='mono'>{_esc(sha[:12])}</span>")
        qa_counts = qa_summary.get("summary") if isinstance(qa_summary.get("summary"), dict) else {}
        qa_dfm = qa_summary.get("dfm") if isinstance(qa_summary.get("dfm"), dict) else {}
        qa_bits.append(
            f"检查 {_qa_count(qa_counts.get('pass'))} 通过 / {_qa_count(qa_counts.get('warn'))} 警告 / "
            f"{_qa_count(qa_counts.get('fail'))} 未通过"
        )
        qa_bits.append(
            f"DFM {_qa_count(qa_dfm.get('error'))} error / {_qa_count(qa_dfm.get('warn'))} warn / "
            f"{_qa_count(qa_dfm.get('info'))} info"
        )
        qa_errors = qa_summary.get("errors") if isinstance(qa_summary.get("errors"), list) else []
        if qa_errors:
            qa_bits.append(f"错误：{_esc(qa_errors[0])}")
        qa_block = "<div class='drawing-links qa-line'>工程图 QA：" + " · ".join(qa_bits) + "</div>"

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
        "part_summary": part_summary,
        "assumption_block": assumption_block,
        "drawing_links": drawing_links,
        "qa_block": qa_block,
        "trace_count": _esc(report["simulation"].get("trace_event_count")),
        "run_id": _esc(meta.get("run_id") or "n/a"),
        "scenario_id": _esc(meta.get("scenario_id")),
    }
    _ = bottleneck_name
    return _HTML_TEMPLATE.substitute(values)
