"""Offline wall-clock observations, kept outside deterministic evidence records."""
from __future__ import annotations

import json
import math
from collections import defaultdict
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter

_events: ContextVar[list | None] = ContextVar("knowledge_timing_events", default=None)
_scope: ContextVar[dict] = ContextVar("knowledge_timing_scope", default={})


def event(stage: str, seconds: float, **metadata) -> None:
    rows = _events.get()
    if rows is not None:
        rows.append({**_scope.get(), **metadata, "stage": stage,
                     "seconds": round(seconds, 6)})


@contextmanager
def scope(**metadata):
    token = _scope.set({**_scope.get(), **metadata})
    try:
        yield
    finally:
        _scope.reset(token)


@contextmanager
def measure(stage: str, **metadata):
    started = perf_counter()
    status = "completed"
    try:
        yield
    except BaseException:
        status = "failed"
        raise
    finally:
        event(stage, perf_counter() - started, status=status, **metadata)


def summarize(rows: list[dict]) -> dict:
    grouped = defaultdict(list)
    for row in rows:
        grouped[row["stage"]].append(row)
    stages = {}
    for stage, values in grouped.items():
        times = sorted(v["seconds"] for v in values)
        def quantile(q):
            return times[max(0, math.ceil(len(times) * q) - 1)]
        stages[stage] = {"count": len(times), "seconds_sum_inclusive": round(sum(times), 6),
                         "p50_seconds": quantile(.5), "p95_seconds": quantile(.95),
                         "min_seconds": times[0], "max_seconds": times[-1],
                         "failed": sum(v.get("status") == "failed" for v in values)}
    return {"clock": "time.perf_counter", "stages": stages,
            "interpretation": "Nested stage durations overlap; never add them as total wall time. Quantiles use nearest rank and describe this sample only."}


@contextmanager
def record_run(output: Path):
    rows = []
    token = _events.set(rows)
    started = perf_counter()
    started_at = datetime.now(timezone.utc).isoformat()
    try:
        yield rows
    finally:
        event("run.total", perf_counter() - started)
        _events.reset(token)
        output.mkdir(parents=True, exist_ok=True)
        (output / "timings.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
        report = {"started_at_utc": started_at, "finished_at_utc": datetime.now(timezone.utc).isoformat(), **summarize(rows)}
        (output / "performance-summary.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
