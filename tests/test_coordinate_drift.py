"""Unit and browser-level integration tests for coordinate drift & offset tracking."""

from __future__ import annotations

import asyncio

from src.circuit_breaker import BreakerState, CircuitBreaker
from src.coordinate_engine import CoordinateEngine
from src.pixel_detector import CanvasPixelDetector
from src.race_controller import RaceController
from testbed.websocket_server import ACTIVE_COLOR, StreamConfig
from tests.conftest import live_canvas_session


def test_coordinate_engine_drift_and_recalibration() -> None:
    engine = CoordinateEngine(max_drift_px=8.0)
    engine.set_baseline((300.0, 240.0))

    minor = engine.evaluate_drift((304.0, 243.0))
    assert minor.euclidean_px == 5.0
    assert minor.drifted is False

    major = engine.evaluate_drift((330.0, 240.0))
    assert major.euclidean_px == 30.0
    assert major.drifted is True

    update = engine.recalibrate((330.0, 245.0), reason="verified pixel evidence")
    assert update.previous_offset == (0.0, 0.0)
    assert update.new_offset == (30.0, 5.0)
    assert engine.expected_coords() == (330.0, 245.0)

    post = engine.evaluate_drift((332.0, 244.0))
    assert post.drifted is False


def test_browser_coordinate_drift_trips_breaker_and_recovers() -> None:
    async def _run() -> None:
        engine = CoordinateEngine(max_drift_px=10.0)
        cb = CircuitBreaker(engine, failure_threshold=1, recovery_cooldown_ms=60)
        cfg = StreamConfig(auto_stream=False, scenario="drift-test")
        detector = CanvasPixelDetector()
        controller = RaceController(drag_px=15.0)

        async with live_canvas_session(cfg, scenario="drift-test") as (server, page, _ws):
            await server.ws_server.broadcast(
                server.ws_server.build_state_payload(state="active", x=300, y=240, color=ACTIVE_COLOR)
            )
            det1 = await detector.detect(page, target_mode="active", timeout_ms=3000)
            assert cb.evaluate(det1).allowed is True

            # Push +40px X, -15px Y drift via WebSocket
            await server.ws_server.broadcast(
                server.ws_server.build_state_payload(state="active", x=340, y=225, color=ACTIVE_COLOR)
            )
            await page.wait_for_function("() => window.__canvasRaceLab.getSnapshot().current.target.x === 340")
            det2 = await detector.detect(page, target_mode="active", timeout_ms=3000)

            d_open = cb.evaluate(det2)
            assert d_open.allowed is False
            assert cb.state == BreakerState.OPEN
            assert d_open.drift_px >= 40.0

            await asyncio.sleep(0.08)
            assert cb.begin_recovery_probe() is True
            probe_det = await detector.detect(page, target_mode="active", timeout_ms=2000)
            assert probe_det.ok is True
            d_rec = cb.evaluate(probe_det)
            assert d_rec.allowed is True
            assert cb.state == BreakerState.CLOSED
            assert abs(engine.offset_x - 40.0) <= 3.0
            assert abs(engine.offset_y - (-15.0)) <= 3.0

            race = await controller.execute_chain(page, probe_det, target_coords=d_rec.target_coords, assert_window=False)
            assert race.canvas_reported_drag_x == 15.0

    asyncio.run(_run())
