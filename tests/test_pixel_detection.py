"""Tests for the browser-side requestAnimationFrame Canvas pixel detection engine."""

from __future__ import annotations

import asyncio

from src.pixel_detector import CanvasPixelDetector, PixelThresholds
from testbed.websocket_server import ACTIVE_COLOR, LOADING_COLOR, StreamConfig
from tests.conftest import live_canvas_session


def test_detects_gray_loading_then_active_transition_and_coordinates() -> None:
    async def _run() -> None:
        cfg = StreamConfig(initial_x=420.0, initial_y=280.0, loading_duration_ms=250)
        detector = CanvasPixelDetector(PixelThresholds())

        async with live_canvas_session(cfg, scenario="pixel-transition") as (_server, page, _ws):
            gray = await detector.detect(page, target_mode="loading", timeout_ms=2000)
            assert gray.ok
            assert gray.detected_state == "loading"
            assert gray.canvas_coordinates is not None
            assert abs(gray.canvas_coordinates[0] - 420.0) <= 3.0
            assert abs(gray.canvas_coordinates[1] - 280.0) <= 3.0

            active = await detector.detect(
                page,
                target_mode="active",
                require_gray_first=True,
                timeout_ms=4000,
            )
            assert active.ok
            assert active.detected_state == "active"
            assert active.saw_gray_loading is True
            assert active.canvas_coordinates is not None
            assert abs(active.canvas_coordinates[0] - 420.0) <= 3.0
            assert abs(active.canvas_coordinates[1] - 280.0) <= 3.0
            assert active.confidence > 0.5
            assert active.chroma >= 80
            assert active.color_variation >= 80

    asyncio.run(_run())


def test_detects_stale_frame_and_unexpected_color() -> None:
    async def _run() -> None:
        cfg = StreamConfig(auto_stream=False)
        detector = CanvasPixelDetector()

        async with live_canvas_session(cfg, scenario="pixel-guards") as (server, page, _ws):
            # 1. Stale frame via pixel checksum / unchanged frame_id
            await server.ws_server.broadcast(
                server.ws_server.build_state_payload(
                    state="active", x=320, y=240, color=ACTIVE_COLOR, stale_hint=True, frame_id_override=5
                )
            )
            stale = await detector.detect(page, target_mode="active", detect_stale=True, max_stale_frames=10, timeout_ms=2000)
            assert not stale.ok
            assert stale.detected_state == "stale"

            # 2. Unexpected magenta color instead of active emerald/teal
            await server.ws_server.broadcast(
                server.ws_server.build_state_payload(state="active", x=320, y=240, color="#ff22cc")
            )
            await page.wait_for_function("() => window.__canvasRaceLab.getSnapshot().current.target.color === '#ff22cc'")
            unexpected = await detector.detect(page, target_mode="active", fail_on_unexpected=True, timeout_ms=2000)
            assert not unexpected.ok
            assert unexpected.detected_state == "unexpected"

            # 3. Repaint timeout when stuck on gray loading
            await server.ws_server.broadcast(
                server.ws_server.build_state_payload(state="loading", x=320, y=240, color=LOADING_COLOR)
            )
            await page.wait_for_function("() => window.__canvasRaceLab.getSnapshot().current.state === 'loading'")
            timed_out = await detector.detect(page, target_mode="active", timeout_ms=250)
            assert not timed_out.ok
            assert timed_out.detected_state == "timeout"

    asyncio.run(_run())


def test_handles_unavailable_canvas_safely() -> None:
    async def _run() -> None:
        cfg = StreamConfig(auto_stream=False)
        detector = CanvasPixelDetector()
        async with live_canvas_session(cfg, scenario="pixel-unavail") as (_server, page, _ws):
            await page.evaluate("() => { const c = document.getElementsByTagName('canvas')[0]; c.remove(); }")
            res = await detector.detect(page, target_mode="active", timeout_ms=500)
            assert not res.ok
            assert res.detected_state == "unavailable"
            assert res.reason is not None

    asyncio.run(_run())


def test_detects_stale_frame_via_pure_pixel_hash_without_hint() -> None:
    """Verifies stale-frame detection purely via unchanged RGBA pixel hashes when stale_hint=False."""
    async def _run() -> None:
        cfg = StreamConfig(auto_stream=False)
        detector = CanvasPixelDetector()
        async with live_canvas_session(cfg, scenario="pixel-stale-hash") as (server, page, _ws):
            await server.ws_server.broadcast(
                server.ws_server.build_state_payload(
                    state="loading", x=320, y=240, color=LOADING_COLOR, stale_hint=False
                )
            )
            await page.wait_for_function("() => window.__canvasRaceLab.getSnapshot().messagesAccepted >= 1")
            stale = await detector.detect(
                page,
                target_mode="active",
                require_gray_first=True,
                detect_stale=True,
                max_stale_frames=10,
                timeout_ms=3000,
            )
            assert not stale.ok
            assert stale.detected_state == "stale"
            assert stale.diagnostics["stale_hint"] is False
            assert stale.stale_frame_count >= 10
            assert stale.reason is not None
            assert "pixel hash unchanged" in stale.reason.lower()

    asyncio.run(_run())
