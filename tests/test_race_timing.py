"""Tests for Hover -> Drag 15 px X-axis -> Click sequence and timing window."""

from __future__ import annotations

import asyncio

import pytest

from src.pixel_detector import CanvasPixelDetector
from src.race_controller import RaceController, TimingViolationError
from testbed.websocket_server import StreamConfig
from tests.conftest import live_canvas_session


def test_hover_drag_15px_x_and_click_sequence() -> None:
    async def _run() -> None:
        cfg = StreamConfig(initial_x=320.0, initial_y=240.0, loading_duration_ms=180)
        detector = CanvasPixelDetector()
        controller = RaceController(drag_px=15.0, drag_steps=1, min_window_ms=30.0, max_window_ms=100.0)

        async with live_canvas_session(cfg, scenario="race-timing") as (_server, page, _ws):
            det = await detector.detect(page, target_mode="active", require_gray_first=True, timeout_ms=4000)
            assert det.ok and det.coordinates is not None

            result = await controller.execute_chain(
                page,
                det,
                assert_window=True,
                enforce_lower_bound=False,
            )
            assert result.canvas_reported_drag_x == 15.0
            assert abs((result.end_coords[0] - result.start_coords[0]) - 15.0) < 0.01
            assert abs(result.end_coords[1] - result.start_coords[1]) < 0.01
            assert result.canvas_click_count >= 1
            assert result.pointer_events_seen >= 5
            assert 0.0 < result.validation_to_complete_ms <= 100.0

    asyncio.run(_run())


def test_timing_violation_raises_explicit_error() -> None:
    async def _run() -> None:
        cfg = StreamConfig(initial_x=320.0, initial_y=240.0, loading_duration_ms=150)
        detector = CanvasPixelDetector()
        # Intentionally impossible upper bound (1 ms) proves timing violations fail explicitly.
        strict_controller = RaceController(drag_px=15.0, min_window_ms=0.1, max_window_ms=1.0)

        async with live_canvas_session(cfg, scenario="race-violation") as (_server, page, _ws):
            det = await detector.detect(page, target_mode="active", timeout_ms=4000)
            with pytest.raises(TimingViolationError) as exc_info:
                await strict_controller.execute_chain(page, det, assert_window=True, enforce_lower_bound=True)
            assert "violated" in str(exc_info.value).lower()
            assert exc_info.value.metrics["validation_to_complete_ms"] > 1.0

    asyncio.run(_run())
