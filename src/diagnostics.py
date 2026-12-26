"""Visual State Timeline & engineering evidence report generator.

Records timestamped events across WebSocket interception, pixel detection,
chained race actions, drift/stale-frame circuit-breaker transitions, and
corrupted-state boundary rejections, then exports JSON and Markdown reports.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger("canvas_race_lab.diagnostics")


@dataclass(frozen=True)
class TimelineEvent:
    """Single timestamped event in the Visual State Timeline."""

    index: int
    event_type: str
    elapsed_ms: float
    iso_timestamp: str
    detail: dict[str, Any]


class VisualStateTimeline:
    """Ordered, monotonic-clock timeline of execution and fault events."""

    def __init__(self, scenario_id: str = "default") -> None:
        self.scenario_id = scenario_id
        self._origin_ns = time.perf_counter_ns()
        self._events: list[TimelineEvent] = []

    def record(self, event_type: str, **detail: Any) -> TimelineEvent:
        elapsed_ms = (time.perf_counter_ns() - self._origin_ns) / 1_000_000.0
        event = TimelineEvent(
            index=len(self._events) + 1,
            event_type=event_type,
            elapsed_ms=round(elapsed_ms, 3),
            iso_timestamp=datetime.now(timezone.utc).isoformat(),
            detail=detail,
        )
        self._events.append(event)
        logger.info("[%s] +%.2fms %s %s", self.scenario_id, event.elapsed_ms, event_type, detail)
        return event

    @property
    def events(self) -> list[TimelineEvent]:
        return list(self._events)

    def to_list(self) -> list[dict[str, Any]]:
        return [asdict(e) for e in self._events]

    def format_text(self) -> str:
        lines = [f"=== Visual State Timeline: {self.scenario_id} ==="]
        for ev in self._events:
            lines.append(
                f"  #{ev.index:02d} +{ev.elapsed_ms:8.2f} ms | {ev.event_type:<30s} | {json.dumps(ev.detail)}"
            )
        return "\n".join(lines)


@dataclass
class ScenarioReport:
    """Structured machine-readable outcome of a single fault-injection scenario."""

    scenario_id: str
    title: str
    description: str
    passed: bool
    config: dict[str, Any] = field(default_factory=dict)
    delay_sequence_ms: list[int] = field(default_factory=list)
    actual_delivery_delays_ms: list[dict[str, Any]] = field(default_factory=list)
    pixel_diagnostics: dict[str, Any] = field(default_factory=dict)
    timing_metrics: dict[str, Any] = field(default_factory=dict)
    drift_metrics: dict[str, Any] = field(default_factory=dict)
    circuit_breaker_transitions: list[dict[str, Any]] = field(default_factory=list)
    corrupted_state_result: dict[str, Any] = field(default_factory=dict)
    assertions: list[dict[str, Any]] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)
    timeline: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def write_engineering_reports(
    reports: list[ScenarioReport],
    output_dir: str | Path,
    *,
    environment: dict[str, Any] | None = None,
) -> tuple[Path, Path]:
    """Write JSON and Markdown engineering evidence reports to ``output_dir``."""
    out_path = Path(output_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    generated_at = datetime.now(timezone.utc).isoformat()

    summary = {
        "project": "Canvas Race Lab — Visual State Resilience & Race Diagnostics",
        "generated_at": generated_at,
        "environment": environment or {},
        "total_scenarios": len(reports),
        "passed_scenarios": sum(1 for r in reports if r.passed),
        "failed_scenarios": sum(1 for r in reports if not r.passed),
        "scenarios": [r.to_dict() for r in reports],
    }

    json_path = out_path / "execution_report.json"
    json_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    md_lines = [
        "# Canvas Race Lab — Engineering Execution Report",
        "",
        f"- **Generated at (UTC):** `{generated_at}`",
        f"- **Scenarios executed:** `{summary['total_scenarios']}` "
        f"(Passed: `{summary['passed_scenarios']}`, Failed: `{summary['failed_scenarios']}`)",
        "",
    ]
    if environment:
        md_lines.append("## Environment")
        for k, v in environment.items():
            md_lines.append(f"- **{k}:** `{v}`")
        md_lines.append("")

    md_lines.extend(
        [
            "## Scenario Summary",
            "",
            "| Scenario ID | Title | Status | Key Evidence |",
            "|---|---|---|---|",
        ]
    )
    for r in reports:
        status = "PASS" if r.passed else "FAIL"
        evidence_bits: list[str] = []
        if r.delay_sequence_ms:
            evidence_bits.append(f"delays={r.delay_sequence_ms} ms")
        if r.timing_metrics.get("validation_to_complete_ms") is not None:
            evidence_bits.append(
                f"val→done={r.timing_metrics['validation_to_complete_ms']:.2f} ms"
            )
        if r.drift_metrics.get("offset_x") is not None:
            evidence_bits.append(f"offset=({r.drift_metrics['offset_x']}, {r.drift_metrics.get('offset_y', 0)})")
        if r.corrupted_state_result.get("error_code"):
            evidence_bits.append(f"rejected={r.corrupted_state_result['error_code']}")
        if r.error:
            evidence_bits.append(f"error={r.error}")
        md_lines.append(
            f"| `{r.scenario_id}` | {r.title} | **{status}** | {', '.join(evidence_bits) or 'ok'} |"
        )

    md_lines.append("")
    for r in reports:
        md_lines.extend(
            [
                f"## {r.scenario_id}: {r.title}",
                "",
                r.description,
                "",
                f"- **Outcome:** `{'PASS' if r.passed else 'FAIL'}`",
            ]
        )
        if r.delay_sequence_ms:
            md_lines.append(f"- **WebSocket Delay Sequence (ms):** `{r.delay_sequence_ms}`")
        if r.actual_delivery_delays_ms:
            md_lines.append(
                f"- **Actual WebSocket Delivery Delays:** `{json.dumps(r.actual_delivery_delays_ms)}`"
            )
        if r.timing_metrics:
            md_lines.append(f"- **Timing Metrics:** `{json.dumps(r.timing_metrics)}`")
        if r.pixel_diagnostics:
            compact = {
                k: v
                for k, v in r.pixel_diagnostics.items()
                if k in ("detected_state", "coordinates", "confidence", "frame_count", "avg_rgb", "chroma")
            }
            md_lines.append(f"- **Pixel Diagnostics:** `{json.dumps(compact)}`")
        if r.circuit_breaker_transitions:
            md_lines.append(
                f"- **Circuit-Breaker Transitions:** `{len(r.circuit_breaker_transitions)}`"
            )
            for tr in r.circuit_breaker_transitions:
                md_lines.append(
                    f"  - `{tr.get('from_state')}` → `{tr.get('to_state')}` ({tr.get('reason')})"
                )
        if r.corrupted_state_result:
            md_lines.append(
                f"- **Corrupted-State Result:** `{json.dumps(r.corrupted_state_result)}`"
            )
        if r.assertions:
            md_lines.append("- **Assertions:**")
            for a in r.assertions:
                mark = "PASS" if a.get("passed") else "FAIL"
                md_lines.append(f"  - [{mark}] {a.get('name')}: `{a.get('detail')}`")
        if r.timeline:
            md_lines.append("")
            md_lines.append("```text")
            for ev in r.timeline[:25]:
                md_lines.append(
                    f"#{ev['index']:02d} +{ev['elapsed_ms']:8.2f} ms | {ev['event_type']:<28s} | {json.dumps(ev['detail'])}"
                )
            md_lines.append("```")
        md_lines.append("")

    md_path = out_path / "execution_report.md"
    md_path.write_text("\n".join(md_lines), encoding="utf-8")
    return json_path, md_path
