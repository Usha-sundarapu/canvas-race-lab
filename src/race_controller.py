"""Chained race-action controller: Hover -> Drag 15 px X -> Click.

Measures real monotonic-clock latency (``time.perf_counter_ns``) between
pixel-state validation and the execution of the chained Playwright mouse
interactions, without inserting any artificial fixed sleeps.

Timing window interpretation (30-100 ms):
- ``validation_to_start_ms``    : Time from pixel validation resolving to the
                                  start of the Hover mouse action.
- ``action_duration_ms``        : Execution duration of Hover -> Drag(15px) -> Click.
- ``validation_to_complete_ms`` : Total elapsed time from pixel validation
                                  through Click completion.

The strict assignment window check asserts:
    ``min_window_ms <= validation_to_complete_ms <= max_window_ms`` (default 30-100 ms)
When ``enforce_lower_bound=False`` is explicitly selected for diagnostics, the
upper bound (``<= 100 ms``) is still strictly enforced and the exact measured
latency is reported honestly without padding.
"""

from __future__ import annotations

import logging
import time
from dataclasses import asdict, dataclass
from typing import Any

from playwright.async_api import Page

from src.diagnostics import VisualStateTimeline
from src.pixel_detector import PixelDetectionResult

logger = logging.getLogger("canvas_race_lab.race_controller")


class TimingViolationError(AssertionError):
    """Raised when the chained race interaction violates the timing window."""

    def __init__(self, message: str, metrics: dict[str, Any]) -> None:
        super().__init__(message)
        self.metrics = metrics


@dataclass
class RaceActionResult:
    """Measured outcome of Hover -> Drag 15 px X-axis -> Click."""

    start_coords: tuple[float, float]
    end_coords: tuple[float, float]
    drag_distance_x_px: float
    validation_perf_ns: int
    action_start_perf_ns: int
    hover_done_perf_ns: int
    drag_done_perf_ns: int
    action_end_perf_ns: int
    validation_to_start_ms: float
    action_duration_ms: float
    validation_to_complete_ms: float
    within_strict_window: bool
    within_upper_bound: bool
    canvas_reported_drag_x: float | None
    canvas_click_count: int
    pointer_events_seen: int

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["start_coords"] = list(self.start_coords)
        data["end_coords"] = list(self.end_coords)
        return data


class RaceController:
    """Executes and strictly times the Hover -> Drag(15px X) -> Click chain."""

    def __init__(
        self,
        *,
        drag_px: float = 15.0,
        drag_steps: int = 1,
        min_window_ms: float = 30.0,
        max_window_ms: float = 100.0,
        timeline: VisualStateTimeline | None = None,
    ) -> None:
        self.drag_px = drag_px
        self.drag_steps = drag_steps
        self.min_window_ms = min_window_ms
        self.max_window_ms = max_window_ms
        self.timeline = timeline

    async def execute_chain(
        self,
        page: Page,
        detection: PixelDetectionResult,
        *,
        target_coords: tuple[float, float] | None = None,
        assert_window: bool = True,
        enforce_lower_bound: bool = True,
    ) -> RaceActionResult:
        """Execute Hover -> Drag 15 px X -> Click strictly from pixel evidence."""
        coords = target_coords or detection.coordinates
        if coords is None:
            raise ValueError("Cannot execute race action without pixel-detected coordinates.")

        start_x, start_y = float(coords[0]), float(coords[1])
        end_x = round(start_x + self.drag_px, 2)
        end_y = round(start_y, 2)

        # Zero sleeps between validation and first mouse action.
        action_start_ns = time.perf_counter_ns()

        # 1. Hover
        await page.mouse.move(start_x, start_y)
        hover_done_ns = time.perf_counter_ns()

        # 2. Drag exactly 15 px along X-axis
        await page.mouse.down()
        await page.mouse.move(end_x, end_y, steps=self.drag_steps)
        await page.mouse.up()
        drag_done_ns = time.perf_counter_ns()

        # 3. Click at the dragged destination
        await page.mouse.click(end_x, end_y)
        action_end_ns = time.perf_counter_ns()

        val_to_start_ms = round((action_start_ns - detection.validation_perf_ns) / 1_000_000.0, 3)
        action_duration_ms = round((action_end_ns - action_start_ns) / 1_000_000.0, 3)
        val_to_complete_ms = round((action_end_ns - detection.validation_perf_ns) / 1_000_000.0, 3)

        within_strict = self.min_window_ms <= val_to_complete_ms <= self.max_window_ms
        within_upper = 0.0 < val_to_complete_ms <= self.max_window_ms

        # Read real pointer telemetry recorded by the Canvas event listeners
        telemetry = await page.evaluate(
            "() => window.__canvasRaceLab ? window.__canvasRaceLab.getSnapshot().pointer : null"
        )
        reported_drag_x = float(telemetry["lastDragDeltaX"]) if telemetry else None
        click_count = int(telemetry["clickCount"]) if telemetry else 0
        event_count = int(telemetry["eventCount"]) if telemetry else 0

        result = RaceActionResult(
            start_coords=(start_x, start_y),
            end_coords=(end_x, end_y),
            drag_distance_x_px=self.drag_px,
            validation_perf_ns=detection.validation_perf_ns,
            action_start_perf_ns=action_start_ns,
            hover_done_perf_ns=hover_done_ns,
            drag_done_perf_ns=drag_done_ns,
            action_end_perf_ns=action_end_ns,
            validation_to_start_ms=val_to_start_ms,
            action_duration_ms=action_duration_ms,
            validation_to_complete_ms=val_to_complete_ms,
            within_strict_window=within_strict,
            within_upper_bound=within_upper,
            canvas_reported_drag_x=reported_drag_x,
            canvas_click_count=click_count,
            pointer_events_seen=event_count,
        )

        if self.timeline is not None:
            self.timeline.record("hover_executed", coords=[start_x, start_y])
            self.timeline.record(
                "drag_15px_x_executed",
                from_coords=[start_x, start_y],
                to_coords=[end_x, end_y],
                reported_drag_x=reported_drag_x,
            )
            self.timeline.record(
                "click_executed",
                coords=[end_x, end_y],
                validation_to_start_ms=val_to_start_ms,
                action_duration_ms=action_duration_ms,
                validation_to_complete_ms=val_to_complete_ms,
                within_strict_window=within_strict,
            )

        logger.info(
            "RaceChain coords=(%.1f,%.1f)->(%.1f,%.1f) reported_dx=%s "
            "val->start=%.2fms action=%.2fms val->complete=%.2fms strict_ok=%s",
            start_x,
            start_y,
            end_x,
            end_y,
            reported_drag_x,
            val_to_start_ms,
            action_duration_ms,
            val_to_complete_ms,
            within_strict,
        )

        if assert_window:
            if enforce_lower_bound and not within_strict:
                raise TimingViolationError(
                    f"Race action timing {val_to_complete_ms:.2f} ms violated strict "
                    f"[{self.min_window_ms:.0f}, {self.max_window_ms:.0f}] ms window.",
                    result.to_dict(),
                )
            if not enforce_lower_bound and not within_upper:
                raise TimingViolationError(
                    f"Race action timing {val_to_complete_ms:.2f} ms exceeded "
                    f"upper bound {self.max_window_ms:.0f} ms.",
                    result.to_dict(),
                )

        return result
