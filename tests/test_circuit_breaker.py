"""Unit tests for the CLOSED / OPEN / HALF_OPEN circuit-breaker state machine."""

from __future__ import annotations

import time

from src.circuit_breaker import BreakerState, CircuitBreaker
from src.coordinate_engine import CoordinateEngine
from src.pixel_detector import PixelDetectionResult


def _make_detection(
    *,
    state: str = "active",
    ok: bool = True,
    coords: tuple[float, float] | None = (320.0, 240.0),
    reason: str | None = None,
) -> PixelDetectionResult:
    return PixelDetectionResult(
        detected_state=state,
        ok=ok,
        coordinates=coords,
        canvas_coordinates=coords,
        validation_perf_ns=time.perf_counter_ns(),
        browser_perf_ms=10.0,
        timestamp_iso="2026-12-23T00:00:00Z",
        confidence=0.9 if ok else 0.0,
        frame_count=5,
        stale_frame_count=0,
        matched_pixel_count=800 if ok else 0,
        avg_rgb=[0.0, 212.0, 168.0] if ok else [0.0, 0.0, 0.0],
        chroma=212.0 if ok else 0.0,
        color_variation=212.0 if ok else 0.0,
        saw_gray_loading=True,
        frame_id_snapshot=1,
        reason=reason,
    )


def test_circuit_opens_on_stale_and_recovers_via_half_open() -> None:
    engine = CoordinateEngine(max_drift_px=10.0)
    cb = CircuitBreaker(engine, failure_threshold=1, recovery_cooldown_ms=20, max_recovery_attempts=3)

    assert cb.evaluate(_make_detection(coords=(300.0, 240.0))).allowed is True
    assert cb.state == BreakerState.CLOSED

    stale = _make_detection(state="stale", ok=False, coords=None, reason="frame frozen")
    decision = cb.evaluate(stale)
    assert decision.allowed is False
    assert cb.state == BreakerState.OPEN

    # Subsequent calls remain blocked while OPEN (no uncontrolled retries)
    blocked = cb.evaluate(_make_detection(coords=(300.0, 240.0)))
    assert blocked.allowed is False
    assert cb.blocked_count == 2

    time.sleep(0.03)
    assert cb.begin_recovery_probe() is True
    assert cb.state == BreakerState.HALF_OPEN

    recovered = cb.evaluate(_make_detection(coords=(330.0, 245.0)))
    assert recovered.allowed is True
    assert recovered.recovery_triggered is True
    assert cb.state == BreakerState.CLOSED
    assert engine.offset == (30.0, 5.0)
    assert [t.to_state for t in cb.transitions] == ["OPEN", "HALF_OPEN", "CLOSED"]


def test_repeated_failures_exhaust_recovery_attempts() -> None:
    engine = CoordinateEngine(max_drift_px=10.0)
    cb = CircuitBreaker(engine, failure_threshold=2, recovery_cooldown_ms=10, max_recovery_attempts=2)

    bad = _make_detection(state="timeout", ok=False, coords=None, reason="repaint timeout")
    cb.evaluate(bad)
    assert cb.state == BreakerState.CLOSED  # threshold=2
    cb.evaluate(bad)
    assert cb.state == BreakerState.OPEN

    # Fail recovery probe #1
    time.sleep(0.02)
    assert cb.begin_recovery_probe() is True
    cb.evaluate(bad)
    assert cb.state == BreakerState.OPEN

    # Fail recovery probe #2
    time.sleep(0.02)
    assert cb.begin_recovery_probe() is True
    cb.evaluate(bad)
    assert cb.state == BreakerState.OPEN

    # Probe #3 must be refused because max_recovery_attempts=2
    time.sleep(0.02)
    assert cb.begin_recovery_probe() is False
