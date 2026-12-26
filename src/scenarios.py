"""Reproducible fault-injection scenarios for Canvas Race Lab.

Each scenario launches an isolated localized ``TestbedServer`` with ephemeral
ports, attaches a real Playwright ``WebSocketInterceptor``, executes real
browser ``requestAnimationFrame`` pixel detection and actions, and produces a
structured ``ScenarioReport`` for JSON/Markdown evidence generation.
"""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

from playwright.async_api import Browser, BrowserContext, Page, async_playwright

from src.circuit_breaker import BreakerState, CircuitBreaker
from src.coordinate_engine import CoordinateEngine
from src.corrupted_state_injector import build_corrupted_cases, inject_and_verify
from src.diagnostics import ScenarioReport, VisualStateTimeline
from src.fibonacci_jitter import FibonacciJitter
from src.pixel_detector import CanvasPixelDetector, PixelThresholds
from src.race_controller import RaceController
from src.websocket_interceptor import WebSocketInterceptor
from testbed.server import TestbedServer
from testbed.websocket_server import ACTIVE_COLOR, LOADING_COLOR, StreamConfig

logger = logging.getLogger("canvas_race_lab.scenarios")


@asynccontextmanager
async def _scenario_session(
    browser: Browser,
    scenario_id: str,
    stream_config: StreamConfig,
    interceptor: WebSocketInterceptor,
) -> AsyncIterator[tuple[TestbedServer, Page]]:
    server = TestbedServer(http_port=0, ws_port=0, stream_config=stream_config)
    await server.start()
    context: BrowserContext = await browser.new_context(viewport={"width": 900, "height": 720})
    page: Page = await context.new_page()
    await interceptor.attach(page)
    try:
        await page.goto(server.page_url(scenario_id), wait_until="domcontentloaded")
        await asyncio.wait_for(interceptor.connected.wait(), timeout=5.0)
        await server.ws_server.wait_for_client(timeout=5.0)
        yield server, page
    finally:
        await interceptor.drain()
        await context.close()
        await server.stop()


async def run_scn_01_normal(browser: Browser) -> ScenarioReport:
    """SCN-01-NORMAL: Baseline WebSocket loading -> active -> Hover -> Drag 15px X -> Click."""
    sid = "SCN-01-NORMAL"
    timeline = VisualStateTimeline(sid)
    cfg = StreamConfig(loading_duration_ms=400, scenario=sid)
    interceptor = WebSocketInterceptor(timeline=timeline)
    detector = CanvasPixelDetector(timeline=timeline)
    controller = RaceController(drag_px=15.0, timeline=timeline)

    async with _scenario_session(browser, sid, cfg, interceptor) as (_srv, page):
        gray = await detector.detect(page, target_mode="loading", timeout_ms=3000)
        active = await detector.detect(
            page,
            target_mode="active",
            require_gray_first=True,
            timeout_ms=5000,
        )
        race = await controller.execute_chain(
            page,
            active,
            assert_window=False,
        )

    assertions = [
        {"name": "gray_loading_detected", "passed": gray.ok and gray.detected_state == "loading", "detail": gray.detected_state},
        {"name": "active_pixel_detected", "passed": active.ok and active.detected_state == "active" and active.saw_gray_loading, "detail": f"coords={active.coordinates} saw_gray={active.saw_gray_loading}"},
        {"name": "drag_15px_x", "passed": race.canvas_reported_drag_x == 15.0, "detail": f"reported_dx={race.canvas_reported_drag_x}"},
        {"name": "click_recorded", "passed": race.canvas_click_count >= 1, "detail": f"clicks={race.canvas_click_count}"},
        {"name": "within_100ms_upper_bound", "passed": race.within_upper_bound, "detail": f"{race.validation_to_complete_ms} ms"},
    ]
    return ScenarioReport(
        scenario_id=sid,
        title="Normal WebSocket Canvas Transition",
        description="Validates gray loading -> active color detection and Hover -> Drag 15px X -> Click.",
        passed=all(a["passed"] for a in assertions),
        config={"loading_duration_ms": cfg.loading_duration_ms, "drag_px": 15.0},
        pixel_diagnostics=active.to_dict(),
        timing_metrics={
            "validation_to_start_ms": race.validation_to_start_ms,
            "action_duration_ms": race.action_duration_ms,
            "validation_to_complete_ms": race.validation_to_complete_ms,
            "within_strict_30_100_ms": race.within_strict_window,
            "within_upper_bound_100_ms": race.within_upper_bound,
            "canvas_reported_drag_x": race.canvas_reported_drag_x,
        },
        assertions=assertions,
        timeline=timeline.to_list(),
    )


async def run_scn_02_fib_jitter(browser: Browser) -> ScenarioReport:
    """SCN-02-FIB-JITTER: Real WebSocket interception with Fibonacci delay escalation."""
    sid = "SCN-02-FIB-JITTER"
    timeline = VisualStateTimeline(sid)
    jitter = FibonacciJitter(base_ms=1000, max_delay_ms=8000, jitter_ratio=0.0)
    cfg = StreamConfig(loading_duration_ms=100, auto_stream=False, scenario=sid)
    interceptor = WebSocketInterceptor(
        jitter=jitter,
        enable_delay=True,
        delay_states={"active"},
        timeline=timeline,
    )
    detector = CanvasPixelDetector(timeline=timeline)

    async with _scenario_session(browser, sid, cfg, interceptor) as (server, page):
        # Emit loading immediately, then active messages delayed by Fibonacci progression (1000, 1000, 2000 ms).
        await server.ws_server.broadcast(
            server.ws_server.build_state_payload(state="loading", x=320, y=240, color=LOADING_COLOR)
        )
        gray = await detector.detect(page, target_mode="loading", timeout_ms=2000)

        t0 = asyncio.get_running_loop().time()
        await server.ws_server.broadcast(
            server.ws_server.build_state_payload(state="active", x=320, y=240, color=ACTIVE_COLOR)
        )
        active = await detector.detect(page, target_mode="active", timeout_ms=4000)
        elapsed_ms = (asyncio.get_running_loop().time() - t0) * 1000.0

        # Send a second & third active frame to demonstrate Fibonacci scaling live: 1000 -> 1000 -> 2000 ms
        await server.ws_server.broadcast(
            server.ws_server.build_state_payload(state="active", x=340, y=240, color=ACTIVE_COLOR)
        )
        await server.ws_server.broadcast(
            server.ws_server.build_state_payload(state="active", x=360, y=240, color=ACTIVE_COLOR)
        )
        # Wait for the 2nd (1000ms) and 3rd (2000ms) delayed frames to actually be delivered
        await asyncio.sleep(2.35)

    delays = interceptor.applied_delays_ms()
    delivery_metrics = interceptor.delayed_delivery_metrics()
    all_delivered_on_time = (
        len(delivery_metrics) >= 3
        and all(
            m["delivered"]
            and m["actual_delay_ms"] is not None
            and m["actual_delay_ms"] >= m["scheduled_delay_ms"] * 0.9
            for m in delivery_metrics[:3]
        )
    )
    assertions = [
        {"name": "gray_observed_during_delay", "passed": gray.ok, "detail": gray.detected_state},
        {"name": "active_recovered_after_delay", "passed": active.ok and elapsed_ms >= 900.0, "detail": f"elapsed={elapsed_ms:.1f}ms"},
        {"name": "fib_sequence_matches", "passed": delays[:3] == [1000, 1000, 2000], "detail": f"delays={delays}"},
        {"name": "actual_delivery_delays_verified", "passed": all_delivered_on_time, "detail": json.dumps(delivery_metrics[:3])},
    ]
    return ScenarioReport(
        scenario_id=sid,
        title="Fibonacci WebSocket Delay Escalation",
        description="Demonstrates real Playwright route_web_socket() delay injection following 1000, 1000, 2000 ms (capped at 8000 ms).",
        passed=all(a["passed"] for a in assertions),
        config={"base_ms": 1000, "max_delay_ms": 8000, "observed_elapsed_ms": round(elapsed_ms, 2)},
        delay_sequence_ms=delays,
        actual_delivery_delays_ms=delivery_metrics,
        pixel_diagnostics=active.to_dict(),
        assertions=assertions,
        timeline=timeline.to_list(),
    )


async def run_scn_03_coord_drift(browser: Browser) -> ScenarioReport:
    """SCN-03-COORD-DRIFT: Coordinate drift opens breaker, HALF_OPEN recalibrates offset, recovers."""
    sid = "SCN-03-COORD-DRIFT"
    timeline = VisualStateTimeline(sid)
    coord_engine = CoordinateEngine(max_drift_px=10.0, timeline=timeline)
    breaker = CircuitBreaker(coord_engine, failure_threshold=1, recovery_cooldown_ms=100, timeline=timeline)
    cfg = StreamConfig(auto_stream=False, scenario=sid)
    interceptor = WebSocketInterceptor(timeline=timeline)
    detector = CanvasPixelDetector(timeline=timeline)
    controller = RaceController(drag_px=15.0, timeline=timeline)

    async with _scenario_session(browser, sid, cfg, interceptor) as (server, page):
        await server.ws_server.broadcast(
            server.ws_server.build_state_payload(state="active", x=300, y=240, color=ACTIVE_COLOR)
        )
        baseline_det = await detector.detect(page, target_mode="active", timeout_ms=3000)
        d1 = breaker.evaluate(baseline_det)

        # Inject significant +45px X drift via real WebSocket update
        await server.ws_server.broadcast(
            server.ws_server.build_state_payload(state="active", x=345, y=252, color=ACTIVE_COLOR)
        )
        await page.wait_for_function("() => window.__canvasRaceLab.getSnapshot().current.target.x === 345")
        drifted_det = await detector.detect(page, target_mode="active", timeout_ms=3000)
        d2 = breaker.evaluate(drifted_det)
        blocked_decision = breaker.evaluate(drifted_det)

        # Recovery probe after cooldown using fresh pixel detection (not reusing drifted_det)
        await asyncio.sleep(0.15)
        probe_started = breaker.begin_recovery_probe()
        probe_det = await detector.detect(page, target_mode="active", timeout_ms=2000)
        d3 = breaker.evaluate(probe_det)
        race = await controller.execute_chain(page, probe_det, target_coords=d3.target_coords, assert_window=False)

    assertions = [
        {"name": "baseline_allowed", "passed": d1.allowed and d1.state == BreakerState.CLOSED, "detail": d1.reason},
        {"name": "drift_opened_breaker", "passed": (not d2.allowed) and d2.state == BreakerState.OPEN, "detail": f"drift={d2.drift_px}px"},
        {"name": "unsafe_action_blocked", "passed": not blocked_decision.allowed, "detail": f"blocked_count={breaker.blocked_count}"},
        {"name": "recovery_probe_closed", "passed": probe_started and probe_det.ok and d3.allowed and d3.state == BreakerState.CLOSED, "detail": f"new_offset={coord_engine.offset}"},
        {"name": "post_recovery_drag_15px", "passed": race.canvas_reported_drag_x == 15.0, "detail": f"dx={race.canvas_reported_drag_x}"},
    ]
    return ScenarioReport(
        scenario_id=sid,
        title="Coordinate Drift & Dynamic Offset Recovery",
        description="Detects +45px X / +12px Y drift from pixel evidence, trips circuit breaker, updates offset via fresh HALF_OPEN detection, and recovers.",
        passed=all(a["passed"] for a in assertions),
        timing_metrics={
            "validation_to_start_ms": race.validation_to_start_ms,
            "action_duration_ms": race.action_duration_ms,
            "validation_to_complete_ms": race.validation_to_complete_ms,
            "within_strict_30_100_ms": race.within_strict_window,
            "within_upper_bound_100_ms": race.within_upper_bound,
            "canvas_reported_drag_x": race.canvas_reported_drag_x,
        },
        drift_metrics={
            "baseline_coords": list(coord_engine.baseline_coords or (0, 0)),
            "offset_x": coord_engine.offset_x,
            "offset_y": coord_engine.offset_y,
            "measured_drift_px": d2.drift_px,
        },
        circuit_breaker_transitions=breaker.history_dicts(),
        assertions=assertions,
        timeline=timeline.to_list(),
    )


async def run_scn_04_stale_frame(browser: Browser) -> ScenarioReport:
    """SCN-04-STALE-FRAME: Stale frozen frames trigger stale detection & open circuit breaker."""
    sid = "SCN-04-STALE-FRAME"
    timeline = VisualStateTimeline(sid)
    coord_engine = CoordinateEngine(max_drift_px=10.0, timeline=timeline)
    breaker = CircuitBreaker(coord_engine, failure_threshold=1, recovery_cooldown_ms=100, timeline=timeline)
    cfg = StreamConfig(auto_stream=False, scenario=sid)
    interceptor = WebSocketInterceptor(timeline=timeline)
    detector = CanvasPixelDetector(timeline=timeline)

    async with _scenario_session(browser, sid, cfg, interceptor) as (server, page):
        frozen = server.ws_server.build_state_payload(
            state="active", x=320, y=240, color=ACTIVE_COLOR, stale_hint=True, frame_id_override=7
        )
        await server.ws_server.broadcast(frozen)
        stale_det = await detector.detect(page, target_mode="active", detect_stale=True, max_stale_frames=10, timeout_ms=3000)
        guard = breaker.evaluate(stale_det)

        # Recover with a fresh non-stale frame
        await asyncio.sleep(0.15)
        breaker.begin_recovery_probe()
        await server.ws_server.broadcast(
            server.ws_server.build_state_payload(state="active", x=320, y=240, color=ACTIVE_COLOR, stale_hint=False)
        )
        await page.wait_for_function("() => window.__canvasRaceLab.getSnapshot().current.stale_hint === false")
        fresh_det = await detector.detect(page, target_mode="active", detect_stale=True, max_stale_frames=20, timeout_ms=3000)
        recovered = breaker.evaluate(fresh_det)

    assertions = [
        {"name": "stale_detected", "passed": (not stale_det.ok) and stale_det.detected_state == "stale", "detail": stale_det.reason},
        {"name": "breaker_opened_on_stale", "passed": (not guard.allowed) and guard.state == BreakerState.OPEN, "detail": guard.reason},
        {"name": "breaker_recovered_on_fresh", "passed": recovered.allowed and recovered.state == BreakerState.CLOSED, "detail": recovered.reason},
    ]
    return ScenarioReport(
        scenario_id=sid,
        title="Stale Frame Detection & Guard Recovery",
        description="Detects frozen Canvas frames via pixel hash / stale signal and blocks unsafe interaction until fresh state arrives.",
        passed=all(a["passed"] for a in assertions),
        pixel_diagnostics=stale_det.to_dict(),
        circuit_breaker_transitions=breaker.history_dicts(),
        assertions=assertions,
        timeline=timeline.to_list(),
    )


async def run_scn_05_delayed_repaint(browser: Browser) -> ScenarioReport:
    """SCN-05-DELAYED-REPAINT: Repaint delay triggers timeout guard, then recovers after update."""
    sid = "SCN-05-DELAYED-REPAINT"
    timeline = VisualStateTimeline(sid)
    coord_engine = CoordinateEngine(max_drift_px=10.0, timeline=timeline)
    breaker = CircuitBreaker(coord_engine, failure_threshold=1, recovery_cooldown_ms=100, timeline=timeline)
    cfg = StreamConfig(auto_stream=False, scenario=sid)
    interceptor = WebSocketInterceptor(timeline=timeline)
    detector = CanvasPixelDetector(timeline=timeline)

    async with _scenario_session(browser, sid, cfg, interceptor) as (server, page):
        await server.ws_server.broadcast(
            server.ws_server.build_state_payload(state="loading", x=320, y=240, color=LOADING_COLOR)
        )
        timed_out = await detector.detect(page, target_mode="active", timeout_ms=350)
        d1 = breaker.evaluate(timed_out)

        await asyncio.sleep(0.15)
        breaker.begin_recovery_probe()
        await server.ws_server.broadcast(
            server.ws_server.build_state_payload(state="active", x=320, y=240, color=ACTIVE_COLOR)
        )
        active = await detector.detect(page, target_mode="active", timeout_ms=3000)
        d2 = breaker.evaluate(active)

    assertions = [
        {"name": "repaint_timeout_detected", "passed": timed_out.detected_state == "timeout" and not timed_out.ok, "detail": timed_out.reason},
        {"name": "breaker_opened_on_timeout", "passed": d1.state == BreakerState.OPEN, "detail": d1.reason},
        {"name": "recovered_when_repainted", "passed": d2.allowed and d2.state == BreakerState.CLOSED, "detail": d2.reason},
    ]
    return ScenarioReport(
        scenario_id=sid,
        title="Delayed Repaint Timeout & Recovery",
        description="Simulates a stalled loading screen exceeding detection timeout, tripping the breaker, then recovering on repaint.",
        passed=all(a["passed"] for a in assertions),
        pixel_diagnostics=timed_out.to_dict(),
        circuit_breaker_transitions=breaker.history_dicts(),
        assertions=assertions,
        timeline=timeline.to_list(),
    )


async def run_scn_06_corrupted_math(browser: Browser) -> ScenarioReport:
    """SCN-06-CORRUPTED-MATH: Injects corrupted mathematical strings through intercepted WS."""
    sid = "SCN-06-CORRUPTED-MATH"
    timeline = VisualStateTimeline(sid)
    cfg = StreamConfig(auto_stream=False, scenario=sid)
    interceptor = WebSocketInterceptor(timeline=timeline)
    cases = build_corrupted_cases()
    results: list[dict[str, Any]] = []

    async with _scenario_session(browser, sid, cfg, interceptor) as (server, page):
        await server.ws_server.broadcast(
            server.ws_server.build_state_payload(state="active", x=320, y=240, color=ACTIVE_COLOR, balance=1000)
        )
        await page.wait_for_function("() => window.__canvasRaceLab.getSnapshot().messagesAccepted >= 1")
        for case in cases:
            ver = await inject_and_verify(page, interceptor, case)
            results.append(ver.to_dict())

    all_rejected = all(r["rejected_cleanly"] and not r["silent_corruption_detected"] for r in results)
    assertions = [
        {
            "name": r["case_id"],
            "passed": r["rejected_cleanly"] and not r["silent_corruption_detected"],
            "detail": f"code={r['actual_error_code']} mutated={r['state_mutated']} ws_ack={r['ws_error_ack_received']}",
        }
        for r in results
    ]
    return ScenarioReport(
        scenario_id=sid,
        title="Corrupted Mathematical State Injection",
        description="Injects scientific notation ('1e+7', raw 1e+7), fractional balances, NaN, Infinity, and malformed JSON over the live WS stream.",
        passed=all_rejected,
        corrupted_state_result={
            "total_cases": len(results),
            "cleanly_rejected": sum(1 for r in results if r["rejected_cleanly"]),
            "silent_corruptions": sum(1 for r in results if r["silent_corruption_detected"]),
            "error_code": results[0]["actual_error_code"] if results else None,
            "cases": results,
        },
        assertions=assertions,
        timeline=timeline.to_list(),
    )


async def run_scn_07_combined_fault(browser: Browser) -> ScenarioReport:
    """SCN-07-COMBINED-FAULT: Fibonacci jitter + drift + corrupted state + self-recovery + action."""
    sid = "SCN-07-COMBINED-FAULT"
    timeline = VisualStateTimeline(sid)
    jitter = FibonacciJitter(base_ms=1000, max_delay_ms=8000, jitter_ratio=0.0)
    coord_engine = CoordinateEngine(max_drift_px=10.0, timeline=timeline)
    breaker = CircuitBreaker(coord_engine, failure_threshold=1, recovery_cooldown_ms=100, timeline=timeline)
    cfg = StreamConfig(auto_stream=False, scenario=sid)
    interceptor = WebSocketInterceptor(
        jitter=jitter,
        enable_delay=True,
        delay_states={"active"},
        timeline=timeline,
    )
    detector = CanvasPixelDetector(timeline=timeline)
    controller = RaceController(drag_px=15.0, timeline=timeline)

    async with _scenario_session(browser, sid, cfg, interceptor) as (server, page):
        # 1. Loading state
        await server.ws_server.broadcast(
            server.ws_server.build_state_payload(state="loading", x=300, y=240, color=LOADING_COLOR)
        )
        await detector.detect(page, target_mode="loading", timeout_ms=2000)

        # 2. Delayed active frame (1000 ms Fibonacci step 0)
        await server.ws_server.broadcast(
            server.ws_server.build_state_payload(state="active", x=300, y=240, color=ACTIVE_COLOR, balance=2500)
        )
        det1 = await detector.detect(page, target_mode="active", timeout_ms=4000)
        g1 = breaker.evaluate(det1)

        # 3. Inject corrupted scientific notation payload mid-stream — must be rejected without mutating state!
        corrupt_case = build_corrupted_cases()[0]
        corr = await inject_and_verify(page, interceptor, corrupt_case)

        # 4. Emit drifted frame (delayed 1000 ms Fibonacci step 1) -> trip breaker -> recover -> act
        await server.ws_server.broadcast(
            server.ws_server.build_state_payload(state="active", x=350, y=240, color=ACTIVE_COLOR, balance=2600)
        )
        await page.wait_for_function("() => window.__canvasRaceLab.getSnapshot().current.target.x === 350", timeout=4000)
        det2 = await detector.detect(page, target_mode="active", timeout_ms=2000)
        g2 = breaker.evaluate(det2)

        await asyncio.sleep(0.15)
        breaker.begin_recovery_probe()
        probe_det = await detector.detect(page, target_mode="active", timeout_ms=2000)
        g3 = breaker.evaluate(probe_det)
        race = await controller.execute_chain(page, probe_det, target_coords=g3.target_coords, assert_window=False)

    assertions = [
        {"name": "initial_active_allowed", "passed": g1.allowed, "detail": g1.reason},
        {"name": "corrupt_payload_rejected", "passed": corr.rejected_cleanly, "detail": corr.actual_error_code},
        {"name": "drift_opened_breaker", "passed": g2.state == BreakerState.OPEN, "detail": f"drift={g2.drift_px}px"},
        {"name": "recovered_and_recalibrated", "passed": probe_det.ok and g3.allowed and abs(coord_engine.offset_x - 50.0) <= 2.0, "detail": f"offset={coord_engine.offset}"},
        {"name": "final_drag_15px_x", "passed": race.canvas_reported_drag_x == 15.0, "detail": f"dx={race.canvas_reported_drag_x}"},
    ]
    return ScenarioReport(
        scenario_id=sid,
        title="Combined Asynchronous Fault Resilience",
        description="Combines Fibonacci WS delay, corrupted scientific-notation injection, coordinate drift, circuit-breaker recovery, and chained interaction.",
        passed=all(a["passed"] for a in assertions),
        delay_sequence_ms=interceptor.applied_delays_ms(),
        actual_delivery_delays_ms=interceptor.delayed_delivery_metrics(),
        timing_metrics={
            "validation_to_start_ms": race.validation_to_start_ms,
            "action_duration_ms": race.action_duration_ms,
            "validation_to_complete_ms": race.validation_to_complete_ms,
            "within_strict_30_100_ms": race.within_strict_window,
            "within_upper_bound_100_ms": race.within_upper_bound,
            "canvas_reported_drag_x": race.canvas_reported_drag_x,
        },
        drift_metrics={"offset_x": coord_engine.offset_x, "offset_y": coord_engine.offset_y},
        circuit_breaker_transitions=breaker.history_dicts(),
        corrupted_state_result=corr.to_dict(),
        assertions=assertions,
        timeline=timeline.to_list(),
    )


ALL_SCENARIOS = [
    run_scn_01_normal,
    run_scn_02_fib_jitter,
    run_scn_03_coord_drift,
    run_scn_04_stale_frame,
    run_scn_05_delayed_repaint,
    run_scn_06_corrupted_math,
    run_scn_07_combined_fault,
]


async def run_all_scenarios(*, headless: bool = True) -> list[ScenarioReport]:
    """Execute the full suite of reproducible fault-injection scenarios."""
    reports: list[ScenarioReport] = []
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=headless)
        try:
            for fn in ALL_SCENARIOS:
                reports.append(await fn(browser))
        finally:
            await browser.close()
    return reports
