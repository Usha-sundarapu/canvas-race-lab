"""Tests for corrupted mathematical state injection via the intercepted WS stream."""

from __future__ import annotations

import asyncio

from src.corrupted_state_injector import build_corrupted_cases, inject_and_verify
from testbed.websocket_server import ACTIVE_COLOR, StreamConfig
from tests.conftest import live_canvas_session


def test_all_corrupted_math_payloads_rejected_via_intercepted_stream() -> None:
    async def _run() -> None:
        cfg = StreamConfig(auto_stream=False, scenario="corrupted-state")
        cases = build_corrupted_cases(base_frame_id=999)

        async with live_canvas_session(cfg, scenario="corrupted-state") as (server, page, ws_int):
            await server.ws_server.broadcast(
                server.ws_server.build_state_payload(
                    state="active", x=320, y=240, color=ACTIVE_COLOR, balance=1000
                )
            )
            await page.wait_for_function("() => window.__canvasRaceLab.getSnapshot().messagesAccepted >= 1")

            for case in cases:
                ver = await inject_and_verify(page, ws_int, case)
                assert ver.silent_corruption_detected is False, f"{case.case_id} silently corrupted state: {ver}"
                assert ver.state_mutated is False, f"{case.case_id} mutated frame/balance: {ver}"
                assert ver.rejected_cleanly is True, f"{case.case_id} failed clean rejection: {ver}"
                assert ver.actual_error_code == case.expected_error_code
                assert ver.ws_error_ack_received is True
                assert ver.observed_balance == 1000

    asyncio.run(_run())


def test_detector_flags_silent_corruption_if_validator_bypassed() -> None:
    """Proves our assertions distinguish silent acceptance from clean rejection."""
    async def _run() -> None:
        cfg = StreamConfig(auto_stream=False, scenario="silent-corrupt-check")

        async with live_canvas_session(cfg, scenario="silent-corrupt-check") as (server, page, ws_int):
            await server.ws_server.broadcast(
                server.ws_server.build_state_payload(
                    state="active", x=320, y=240, color=ACTIVE_COLOR, balance=1000
                )
            )
            await page.wait_for_function("() => window.__canvasRaceLab.getSnapshot().messagesAccepted >= 1")

            # Inject a valid message wearing a corrupted test label to simulate a validator that failed to reject!
            from src.corrupted_state_injector import CorruptedCase

            fake_unrejected = CorruptedCase(
                case_id="SIM-SILENT-ACCEPT",
                description="Verifies silent acceptance is explicitly flagged as corruption",
                raw_payload=(
                    '{"type":"canvas_state","state":"active","frame_id":555,"seq":555,'
                    '"balance":999999,"server_timestamp_ms":1700000000000,'
                    '"target":{"x":320,"y":240,"radius":36,"color":"#00d4a8","label":"OK"}}'
                ),
                expected_error_code="SCIENTIFIC_NOTATION_REJECTED",
            )
            ver = await inject_and_verify(page, ws_int, fake_unrejected)
            assert ver.state_mutated is True
            assert ver.silent_corruption_detected is True
            assert ver.rejected_cleanly is False

    asyncio.run(_run())
