"""Integration tests for real Playwright route_web_socket() interception."""

from __future__ import annotations

import asyncio
import json
import time

from src.fibonacci_jitter import FibonacciJitter
from src.pixel_detector import CanvasPixelDetector
from src.websocket_interceptor import WebSocketInterceptor
from testbed.websocket_server import ACTIVE_COLOR, LOADING_COLOR, StreamConfig
from tests.conftest import live_canvas_session


def test_websocket_interception_delays_active_frame_with_fibonacci() -> None:
    async def _run() -> None:
        jitter = FibonacciJitter(base_ms=1000, max_delay_ms=8000, jitter_ratio=0.0)
        interceptor = WebSocketInterceptor(
            jitter=jitter,
            enable_delay=True,
            delay_states={"active"},
        )
        cfg = StreamConfig(auto_stream=False, scenario="ws-delay-test")
        detector = CanvasPixelDetector()

        async with live_canvas_session(cfg, interceptor, scenario="ws-delay-test") as (server, page, ws_int):
            await server.ws_server.broadcast(
                server.ws_server.build_state_payload(state="loading", x=320, y=240, color=LOADING_COLOR)
            )
            gray = await detector.detect(page, target_mode="loading", timeout_ms=2000)
            assert gray.ok and gray.detected_state == "loading"

            t0 = time.perf_counter()
            await server.ws_server.broadcast(
                server.ws_server.build_state_payload(state="active", x=320, y=240, color=ACTIVE_COLOR)
            )
            # Confirm frame stays gray shortly after broadcast because WS message is delayed ~1000 ms
            await asyncio.sleep(0.25)
            snap_mid = await page.evaluate("() => window.__canvasRaceLab.getSnapshot()")
            assert snap_mid["current"]["state"] == "loading"

            active = await detector.detect(page, target_mode="active", timeout_ms=3000)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            assert active.ok and active.detected_state == "active"
            assert elapsed_ms >= 900.0

            # Second & third delayed active frames prove progression 1000 -> 1000 -> 2000 ms
            await server.ws_server.broadcast(
                server.ws_server.build_state_payload(state="active", x=360, y=240, color=ACTIVE_COLOR)
            )
            await server.ws_server.broadcast(
                server.ws_server.build_state_payload(state="active", x=400, y=240, color=ACTIVE_COLOR)
            )
            await asyncio.sleep(2.35)
            assert ws_int.applied_delays_ms() == [1000, 1000, 2000]
            delivery = ws_int.delayed_delivery_metrics()
            assert len(delivery) == 3
            for item in delivery:
                assert item["delivered"] is True
                assert item["actual_delay_ms"] is not None
                assert item["actual_delay_ms"] >= item["scheduled_delay_ms"] * 0.9

    asyncio.run(_run())


def test_websocket_interception_modifies_and_injects_messages() -> None:
    async def _run() -> None:
        def shift_target(raw: str, _seq: int) -> str:
            obj = json.loads(raw)
            if obj.get("state") == "active":
                obj["target"]["x"] = 510
                obj["balance"] = 4242
            return json.dumps(obj)

        interceptor = WebSocketInterceptor(modifier=shift_target)
        cfg = StreamConfig(auto_stream=False, scenario="ws-modify-test")

        async with live_canvas_session(cfg, interceptor, scenario="ws-modify-test") as (server, page, ws_int):
            await server.ws_server.broadcast(
                server.ws_server.build_state_payload(state="active", x=320, y=240, color=ACTIVE_COLOR, balance=1000)
            )
            await page.wait_for_function("() => window.__canvasRaceLab.getSnapshot().messagesAccepted >= 1")
            snap = await page.evaluate("() => window.__canvasRaceLab.getSnapshot()")
            assert snap["current"]["target"]["x"] == 510
            assert snap["current"]["balance"] == 4242
            assert any(r.modified for r in ws_int.server_messages())

            # Direct synthetic valid state injection
            ws_int.inject_to_client(
                server.ws_server.build_state_payload(state="active", x=220, y=180, color=ACTIVE_COLOR, balance=7777),
                label="direct-valid-injection",
            )
            await page.wait_for_function("() => window.__canvasRaceLab.getSnapshot().current.balance === 7777")
            snap2 = await page.evaluate("() => window.__canvasRaceLab.getSnapshot()")
            assert snap2["current"]["target"]["x"] == 220

    asyncio.run(_run())
