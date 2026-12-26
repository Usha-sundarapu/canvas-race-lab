"""Corrupted mathematical state injection helpers & boundary verifier.

Delivers deliberately corrupted state strings directly through the active
Playwright ``WebSocketInterceptor`` stream so payloads traverse the real
browser ``WebSocket.onmessage`` event handler and ``CanvasStateValidator``
exception boundary.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from typing import Any

from playwright.async_api import Page

from src.websocket_interceptor import WebSocketInterceptor

logger = logging.getLogger("canvas_race_lab.corrupted_state")


@dataclass(frozen=True)
class CorruptedCase:
    """Definition of a single corrupted mathematical state payload test."""

    case_id: str
    description: str
    raw_payload: str
    expected_error_code: str


@dataclass(frozen=True)
class InjectionVerification:
    """Outcome verifying structured rejection vs silent corruption."""

    case_id: str
    raw_payload: str
    expected_error_code: str
    actual_error_code: str | None
    rejected_cleanly: bool
    silent_corruption_detected: bool
    state_mutated: bool
    preserved_frame_id: int
    preserved_balance: Any
    observed_frame_id: int
    observed_balance: Any
    frontend_error: dict[str, Any] | None
    ws_error_ack_received: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "raw_payload": self.raw_payload,
            "expected_error_code": self.expected_error_code,
            "actual_error_code": self.actual_error_code,
            "rejected_cleanly": self.rejected_cleanly,
            "silent_corruption_detected": self.silent_corruption_detected,
            "state_mutated": self.state_mutated,
            "preserved_frame_id": self.preserved_frame_id,
            "preserved_balance": self.preserved_balance,
            "observed_frame_id": self.observed_frame_id,
            "observed_balance": self.observed_balance,
            "frontend_error": self.frontend_error,
            "ws_error_ack_received": self.ws_error_ack_received,
        }


def build_corrupted_cases(base_frame_id: int = 999) -> list[CorruptedCase]:
    """Build deterministic corrupted mathematical payload test cases."""
    def _raw(balance_literal: str) -> str:
        return (
            f'{{"type":"canvas_state","state":"active","frame_id":{base_frame_id},'
            f'"seq":{base_frame_id},"balance":{balance_literal},'
            f'"server_timestamp_ms":1700000000000,'
            f'"target":{{"x":320,"y":240,"radius":36,"color":"#00d4a8","label":"CORRUPT"}}}}'
        )

    return [
        CorruptedCase(
            case_id="CORR-SCI-STR",
            description="Scientific notation string balance ('1e+7')",
            raw_payload=_raw('"1e+7"'),
            expected_error_code="SCIENTIFIC_NOTATION_REJECTED",
        ),
        CorruptedCase(
            case_id="CORR-SCI-RAW",
            description="Raw JSON numeric scientific notation balance (1e+7)",
            raw_payload=_raw("1e+7"),
            expected_error_code="SCIENTIFIC_NOTATION_REJECTED",
        ),
        CorruptedCase(
            case_id="CORR-FRACTION-NUM",
            description="Fractional numeric balance (123.4567)",
            raw_payload=_raw("123.4567"),
            expected_error_code="FRACTIONAL_BALANCE_REJECTED",
        ),
        CorruptedCase(
            case_id="CORR-FRACTION-STR",
            description="Fractional string balance ('99.95')",
            raw_payload=_raw('"99.95"'),
            expected_error_code="FRACTIONAL_BALANCE_REJECTED",
        ),
        CorruptedCase(
            case_id="CORR-NAN",
            description="Non-finite NaN string balance",
            raw_payload=_raw('"NaN"'),
            expected_error_code="NON_FINITE_BALANCE",
        ),
        CorruptedCase(
            case_id="CORR-INFINITY",
            description="Non-finite Infinity string balance",
            raw_payload=_raw('"Infinity"'),
            expected_error_code="NON_FINITE_BALANCE",
        ),
        CorruptedCase(
            case_id="CORR-MALFORMED-JSON",
            description="Truncated malformed JSON payload containing raw 1e+7",
            raw_payload='{"type":"canvas_state","balance":1e+7',
            expected_error_code="SCIENTIFIC_NOTATION_REJECTED",
        ),
        CorruptedCase(
            case_id="CORR-SYNTAX-JSON",
            description="Standalone truncated malformed JSON syntax error",
            raw_payload='{"type":"canvas_state",',
            expected_error_code="JSON_PARSE_ERROR",
        ),
    ]


async def inject_and_verify(
    page: Page,
    interceptor: WebSocketInterceptor,
    case: CorruptedCase,
    *,
    wait_timeout_ms: int = 2000,
) -> InjectionVerification:
    """Inject ``case`` over the intercepted WebSocket stream and verify boundary handling."""
    before = await page.evaluate("() => window.__canvasRaceLab.getSnapshot()")
    before_rejected = int(before["messagesRejected"])
    before_received = int(before["messagesReceived"])
    before_frame_id = int(before["current"]["frame_id"])
    before_balance = before["current"]["balance"]
    before_ws_errs = len(interceptor.validation_errors_observed)

    # Inject directly through Playwright's active intercepted WebSocket route.
    interceptor.inject_to_client(case.raw_payload, label=case.case_id)

    # Wait until the browser processes the incoming WebSocket message.
    await page.wait_for_function(
        "(expected) => window.__canvasRaceLab.getSnapshot().messagesReceived >= expected",
        arg=before_received + 1,
        timeout=wait_timeout_ms,
    )
    # Give the outgoing validation_error WS ack a brief turn to reach the interceptor.
    await asyncio.sleep(0.05)

    after = await page.evaluate("() => window.__canvasRaceLab.getSnapshot()")
    after_rejected = int(after["messagesRejected"])
    after_frame_id = int(after["current"]["frame_id"])
    after_balance = after["current"]["balance"]
    last_error = after.get("lastError")
    ws_ack_seen = len(interceptor.validation_errors_observed) > before_ws_errs

    state_mutated = (after_frame_id != before_frame_id) or (after_balance != before_balance)
    error_recorded = after_rejected == before_rejected + 1 and last_error is not None
    actual_code = str(last_error.get("code")) if isinstance(last_error, dict) else None
    code_matches = actual_code == case.expected_error_code

    rejected_cleanly = error_recorded and (not state_mutated) and code_matches
    silent_corruption = state_mutated or (not error_recorded)

    logger.info(
        "CorruptedState case=%s rejected=%s silent_corrupt=%s expected=%s actual=%s ws_ack=%s",
        case.case_id,
        rejected_cleanly,
        silent_corruption,
        case.expected_error_code,
        actual_code,
        ws_ack_seen,
    )

    return InjectionVerification(
        case_id=case.case_id,
        raw_payload=case.raw_payload,
        expected_error_code=case.expected_error_code,
        actual_error_code=actual_code,
        rejected_cleanly=rejected_cleanly,
        silent_corruption_detected=silent_corruption,
        state_mutated=state_mutated,
        preserved_frame_id=before_frame_id,
        preserved_balance=before_balance,
        observed_frame_id=after_frame_id,
        observed_balance=after_balance,
        frontend_error=last_error if isinstance(last_error, dict) else None,
        ws_error_ack_received=ws_ack_seen,
    )


def format_injection_summary(raw_payload: str) -> str:
    """Safely summarize a raw payload string for logs."""
    try:
        obj = json.loads(raw_payload)
        return f"state={obj.get('state')} balance={obj.get('balance')!r}"
    except json.JSONDecodeError:
        return raw_payload[:80]
