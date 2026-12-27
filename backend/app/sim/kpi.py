"""KPI helpers shared by the sim adapter and the local fallback generator."""
from __future__ import annotations

from typing import Any

_EVENT_KEYS = ("t", "type", "entityId", "entityType", "state", "orderId", "productId", "stationId", "data")


def normalize_event(raw: dict[str, Any]) -> dict[str, Any]:
    """Keep only the SimEvent v1 keys used by the contract and round `t`."""
    event: dict[str, Any] = {}
    for key in _EVENT_KEYS:
        value = raw.get(key)
        if value is not None:
            event[key] = value
    try:
        event["t"] = round(float(event.get("t", 0.0)), 4)
    except (TypeError, ValueError):
        event["t"] = 0.0
    return event


def compute_takt(
    trace: list[dict[str, Any]],
    last_station_id: str,
    throughput_units: int,
    lead_time_s: float,
    station_count: int,
) -> float:
    """Takt time in seconds from the trace; falls back to lead_time / station_count."""
    if throughput_units >= 2:
        completions = [
            float(e.get("t", 0.0))
            for e in trace
            if e.get("type") == "job.finish"
            and e.get("stationId") == last_station_id
            and not bool((e.get("data") or {}).get("scrapped"))
        ]
        if len(completions) >= 2:
            completions.sort()
            span = completions[-1] - completions[0]
            if span > 0:
                return round(span / (len(completions) - 1), 2)
    return round(float(lead_time_s) / max(1, int(station_count)), 2)
