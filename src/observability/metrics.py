"""Lightweight metrics buffer that flushes to the SQLite ``metrics`` table.

Designed to be cheap and lock-free at the call site: increments accumulate
in a per-instance dict and ``flush()`` writes them in one transaction.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from ..db.repository import Repository


@dataclass
class MetricsBuffer:
    repo: Repository
    run_id: int | None = None
    _counters: dict[str, float] = field(default_factory=dict)
    _histograms: dict[str, list[float]] = field(default_factory=dict)
    _tags: dict[str, dict[str, Any]] = field(default_factory=dict)

    def incr(self, name: str, value: float = 1.0, **tags: Any) -> None:
        self._counters[name] = self._counters.get(name, 0.0) + value
        if tags:
            self._tags[name] = tags

    def observe(self, name: str, value: float, **tags: Any) -> None:
        self._histograms.setdefault(name, []).append(value)
        if tags:
            self._tags[name] = tags

    def flush(self) -> None:
        for name, total in self._counters.items():
            self.repo.record_metric(
                name=name,
                value=float(total),
                run_id=self.run_id,
                tags=self._tags.get(name),
            )
        for name, samples in self._histograms.items():
            if not samples:
                continue
            samples_sorted = sorted(samples)
            count = len(samples_sorted)
            avg = sum(samples_sorted) / count
            p95 = samples_sorted[max(0, int(count * 0.95) - 1)]
            self.repo.record_metric(
                name=f"{name}.count",
                value=float(count),
                run_id=self.run_id,
                tags=self._tags.get(name),
            )
            self.repo.record_metric(
                name=f"{name}.avg",
                value=float(avg),
                run_id=self.run_id,
                tags=self._tags.get(name),
            )
            self.repo.record_metric(
                name=f"{name}.p95",
                value=float(p95),
                run_id=self.run_id,
                tags=self._tags.get(name),
            )
        self._counters.clear()
        self._histograms.clear()
        self._tags.clear()


class Timer:
    """``with Timer(metrics, "stage.parse"):`` context manager."""

    def __init__(self, metrics: MetricsBuffer, name: str, **tags: Any) -> None:
        self.metrics = metrics
        self.name = name
        self.tags = tags
        self._start = 0.0

    def __enter__(self) -> "Timer":
        self._start = time.perf_counter()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        elapsed = time.perf_counter() - self._start
        self.metrics.observe(self.name, elapsed, **self.tags)
