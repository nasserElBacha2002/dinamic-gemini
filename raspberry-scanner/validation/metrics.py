"""Aggregate validation metrics (latency percentiles, host samples, failures)."""

from __future__ import annotations

import csv
import json
import math
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class PercentileSummary:
    count: int
    p50: float | None
    p95: float | None
    p99: float | None
    min: float | None
    max: float | None


@dataclass
class MetricsReport:
    sample_count: int
    latency_ms: PercentileSummary
    cpu_load_percent: PercentileSummary
    memory_used_bytes: PercentileSummary
    temperature_celsius: PercentileSummary
    disk_free_bytes: PercentileSummary
    failures: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _percentile(values: list[float], percentile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * percentile
    lower = math.floor(rank)
    upper = math.ceil(rank)
    if lower == upper:
        return ordered[int(rank)]
    weight = rank - lower
    return ordered[lower] * (1 - weight) + ordered[upper] * weight


def _summarize(values: list[float]) -> PercentileSummary:
    if not values:
        return PercentileSummary(
            count=0, p50=None, p95=None, p99=None, min=None, max=None
        )
    return PercentileSummary(
        count=len(values),
        p50=_percentile(values, 0.50),
        p95=_percentile(values, 0.95),
        p99=_percentile(values, 0.99),
        min=min(values),
        max=max(values),
    )


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _float_or_none(row: dict[str, Any], key: str) -> float | None:
    value = row.get(key)
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def build_metrics_report(
    diagnostics_samples_path: Path,
    *,
    failures_path: Path | None = None,
) -> MetricsReport:
    rows = _load_jsonl(diagnostics_samples_path)
    latencies = [v for v in (_float_or_none(r, "latency_ms") for r in rows) if v is not None]
    cpu = [
        v for v in (_float_or_none(r, "cpu_load_percent") for r in rows) if v is not None
    ]
    memory = [
        v
        for v in (_float_or_none(r, "memory_used_bytes") for r in rows)
        if v is not None
    ]
    temperature = [
        v
        for v in (_float_or_none(r, "temperature_celsius") for r in rows)
        if v is not None
    ]
    disk_free = [
        v for v in (_float_or_none(r, "disk_free_bytes") for r in rows) if v is not None
    ]

    failures: list[dict[str, Any]] = []
    if failures_path is not None and failures_path.is_file():
        payload = json.loads(failures_path.read_text(encoding="utf-8"))
        if isinstance(payload, list):
            failures = [row for row in payload if isinstance(row, dict)]

    return MetricsReport(
        sample_count=len(rows),
        latency_ms=_summarize(latencies),
        cpu_load_percent=_summarize(cpu),
        memory_used_bytes=_summarize(memory),
        temperature_celsius=_summarize(temperature),
        disk_free_bytes=_summarize(disk_free),
        failures=failures,
    )


def write_metrics_markdown(report: MetricsReport, path: Path) -> None:
    def fmt(summary: PercentileSummary) -> str:
        if summary.count == 0:
            return "_sin muestras_"
        return (
            f"p50={summary.p50}, p95={summary.p95}, p99={summary.p99}, "
            f"min={summary.min}, max={summary.max} (n={summary.count})"
        )

    lines = [
        "# Informe de métricas (DIN-748)",
        "",
        f"- Muestras procesadas: **{report.sample_count}**",
        "",
        "## Percentiles",
        "",
        f"- Latencia (ms): {fmt(report.latency_ms)}",
        f"- CPU (%): {fmt(report.cpu_load_percent)}",
        f"- Memoria usada (bytes): {fmt(report.memory_used_bytes)}",
        f"- Temperatura (°C): {fmt(report.temperature_celsius)}",
        f"- Disco libre (bytes): {fmt(report.disk_free_bytes)}",
        "",
        "## Fallas registradas",
        "",
    ]
    if not report.failures:
        lines.append("- _(ninguna en el archivo de fallas)_")
    else:
        for failure in report.failures:
            lines.append(f"- `{failure.get('code', 'UNKNOWN')}`: {failure.get('message', '')}")
    lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def write_metrics_csv(report: MetricsReport, path: Path) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["metric", "count", "p50", "p95", "p99", "min", "max"])
        for name, summary in (
            ("latency_ms", report.latency_ms),
            ("cpu_load_percent", report.cpu_load_percent),
            ("memory_used_bytes", report.memory_used_bytes),
            ("temperature_celsius", report.temperature_celsius),
            ("disk_free_bytes", report.disk_free_bytes),
        ):
            writer.writerow(
                [
                    name,
                    summary.count,
                    summary.p50,
                    summary.p95,
                    summary.p99,
                    summary.min,
                    summary.max,
                ]
            )