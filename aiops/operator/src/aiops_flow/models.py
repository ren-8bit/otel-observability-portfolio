from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field


def _fmt_float(value: float | None) -> str:
    if value is None:
        return "N/A"
    return f"{value:.2f}"


class ProbeResult(BaseModel):
    name: str
    status_code: str
    latency_sec: float
    ok: bool


class SloMetrics(BaseModel):
    prometheus_unreachable: bool = False
    scrape_down_targets: list[str] = Field(default_factory=list)
    ingress_slo_percent: float | None = None
    ingress_p99_ms: float | None = None
    ingress_5xx_rate_percent: float | None = None
    backend_slo_percent: float | None = None
    backend_p99_ms: float | None = None
    backend_5xx_rate_percent: float | None = None


class LogSummaryEntry(BaseModel):
    count: int
    message: str


class TraceSummaryEntry(BaseModel):
    trace_id: str
    service: str
    operation: str
    duration_ms: str


class DiagnoseReport(BaseModel):
    timestamp_utc: str
    prom_window: str
    lookback_seconds: int
    slo_threshold_percent: float
    p99_threshold_ms: float
    max_log_lines: int
    max_traces: int
    probes: list[ProbeResult] = Field(default_factory=list)
    metrics: SloMetrics
    logs: list[LogSummaryEntry] = Field(default_factory=list)
    logs_unreachable: bool = False
    traces: list[TraceSummaryEntry] = Field(default_factory=list)
    traces_unreachable: bool = False
    status: Literal["OK", "DEGRADED"]
    degraded_reasons: list[str] = Field(default_factory=list)

    def to_summary_text(self) -> str:
        lines: list[str] = [
            "=== AIOPS OBSERVABILITY SUMMARY ===",
            f"timestamp_utc={self.timestamp_utc}",
            f"window={self.prom_window} (logs/traces lookback={self.lookback_seconds}s)",
            "",
            "[1. ENDPOINT PROBES]",
        ]
        for probe in self.probes:
            lines.append(
                f"{probe.name}: status={probe.status_code} latency_s={probe.latency_sec:.3f}"
            )

        lines.extend(
            [
                "",
                (
                    f"[2. SLI / SLO METRICS "
                    f"(threshold: slo>={self.slo_threshold_percent}%, "
                    f"p99<={self.p99_threshold_ms}ms)]"
                ),
            ]
        )
        if self.metrics.prometheus_unreachable:
            down_str = "ERR"
        elif self.metrics.scrape_down_targets:
            down_str = ",".join(self.metrics.scrape_down_targets)
        else:
            down_str = "none"

        lines.extend(
            [
                f"scrape_down_targets={down_str}",
                f"ingress_slo_percent={_fmt_float(self.metrics.ingress_slo_percent)}",
                f"ingress_p99_ms={_fmt_float(self.metrics.ingress_p99_ms)}",
                f"ingress_5xx_rate_percent={_fmt_float(self.metrics.ingress_5xx_rate_percent)}",
                f"backend_slo_percent={_fmt_float(self.metrics.backend_slo_percent)}",
                f"backend_p99_ms={_fmt_float(self.metrics.backend_p99_ms)}",
                f"backend_5xx_rate_percent={_fmt_float(self.metrics.backend_5xx_rate_percent)}",
                "",
                f"[3. RECENT ERROR/WARN LOGS (deduplicated, max {self.max_log_lines})]",
            ]
        )

        if self.logs_unreachable:
            lines.append("loki_unreachable")
        elif not self.logs:
            lines.append("none")
        else:
            for entry in self.logs:
                lines.append(f"(x{entry.count}) {entry.message}")

        lines.extend(
            [
                "",
                f"[4. SLOW OR ERROR TRACES (>500ms or error, max {self.max_traces})]",
            ]
        )
        if self.traces_unreachable:
            lines.append("tempo_unreachable")
        elif not self.traces:
            lines.append("none")
        else:
            for trace in self.traces:
                lines.append(
                    f"- trace_id={trace.trace_id} service={trace.service} "
                    f"op={trace.operation} duration_ms={trace.duration_ms}"
                )

        reasons_str = ",".join(self.degraded_reasons) if self.degraded_reasons else "none"
        lines.extend(
            [
                "",
                "[5. VERDICT]",
                f"DIAGNOSE_STATUS={self.status}",
                f"DEGRADED_REASONS={reasons_str}",
            ]
        )
        return "\n".join(lines)


class VulnerabilityRecord(BaseModel):
    target: str
    package: str
    installed_version: str
    fixed_version: str = "-"
    severity: str
    cve_id: str


class SecReportSummary(BaseModel):
    total_count: int
    high_or_critical_count: int
    csv_path: Path
    markdown_path: Path


class LoopdevState(BaseModel):
    orig_branch: str | None = None
    orig_wiki_ref: str | None = None
    last_good_sha: str | None = None
    last_failure: str | None = None
    updated_at_utc: str | None = None
