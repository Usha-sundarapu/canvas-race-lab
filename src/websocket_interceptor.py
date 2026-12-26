"""Playwright native WebSocket interceptor with non-blocking Fibonacci jitter.

Uses Playwright's supported ``Page.route_web_socket()`` API (available since
Playwright 1.48; verified present in Playwright 1.66.1) paired with
``WebSocketRoute.connect_to_server()`` to intercept real WebSocket traffic
between Chromium and the localized ``websockets`` server.

Note: Ordinary ``page.route()`` only intercepts HTTP/HTTPS requests and does
NOT intercept WebSocket messages. We deliberately use ``route_web_socket()``.

Delays are scheduled with ``asyncio.create_task`` + ``await asyncio.sleep``
so the Playwright event loop and browser ``requestAnimationFrame`` rendering
loop remain responsive while messages are delayed.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from playwright.async_api import Page, WebSocketRoute

from src.diagnostics import VisualStateTimeline
from src.fibonacci_jitter import FibonacciJitter

logger = logging.getLogger("canvas_race_lab.ws_interceptor")

MessageModifier = Callable[[str, int], str | None]


@dataclass
class InterceptedMessage:
    """Telemetry record for an intercepted or injected WebSocket message."""

    direction: str  # "server_to_client" | "client_to_server" | "injected_to_client"
    seq: int
    raw_message: str
    forwarded_message: str | None
    delay_ms: int
    dropped: bool
    modified: bool
    received_perf_ms: float
    delivered_perf_ms: float | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


class WebSocketInterceptor:
    """Intercepts, delays, modifies, and injects live WebSocket traffic."""

    def __init__(
        self,
        url_pattern: str = "**/ws**",
        *,
        jitter: FibonacciJitter | None = None,
        enable_delay: bool = False,
        delay_states: set[str] | None = None,
        modifier: MessageModifier | None = None,
        timeline: VisualStateTimeline | None = None,
    ) -> None:
        self.url_pattern = url_pattern
        self.jitter = jitter
        self.enable_delay = enable_delay
        self.delay_states = delay_states
        self.modifier = modifier
        self.timeline = timeline

        self._client_ws: WebSocketRoute | None = None
        self._server_ws: WebSocketRoute | None = None
        self._origin_ns = time.perf_counter_ns()
        self._pending_tasks: list[asyncio.Task[None]] = []
        self._seq = 0
        self._closed = False

        self.records: list[InterceptedMessage] = []
        self.client_messages: list[dict[str, Any]] = []
        self.validation_errors_observed: list[dict[str, Any]] = []
        self.connected = asyncio.Event()

    def _elapsed_ms(self) -> float:
        return round((time.perf_counter_ns() - self._origin_ns) / 1_000_000.0, 3)

    @property
    def is_connected(self) -> bool:
        return self._client_ws is not None

    async def attach(self, page: Page) -> None:
        """Install the WebSocket route interceptor on the Playwright page."""
        await page.route_web_socket(self.url_pattern, self._handle_route)
        logger.info("WebSocket interceptor attached for pattern '%s'", self.url_pattern)

    async def _handle_route(self, ws: WebSocketRoute) -> None:
        """Bridge browser WebSocket to the real local WebSocket server."""
        self._client_ws = ws
        server_ws = ws.connect_to_server()
        self._server_ws = server_ws
        self.connected.set()

        if self.timeline is not None:
            self.timeline.record("ws_route_connected", url=ws.url)
        logger.info("Intercepted active WebSocket connection: %s", ws.url)

        server_ws.on_message(self._on_server_message)
        ws.on_message(self._on_client_message)

    def _on_client_message(self, message: str | bytes) -> None:
        raw = message.decode("utf-8", errors="replace") if isinstance(message, bytes) else message
        self._seq += 1
        rec = InterceptedMessage(
            direction="client_to_server",
            seq=self._seq,
            raw_message=raw,
            forwarded_message=raw,
            delay_ms=0,
            dropped=False,
            modified=False,
            received_perf_ms=self._elapsed_ms(),
            delivered_perf_ms=self._elapsed_ms(),
        )
        self.records.append(rec)

        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                self.client_messages.append(parsed)
                if parsed.get("type") == "validation_error":
                    self.validation_errors_observed.append(parsed)
                    if self.timeline is not None:
                        self.timeline.record(
                            "ws_validation_error_ack",
                            error_code=parsed.get("error", {}).get("code"),
                        )
        except json.JSONDecodeError:
            pass

        if self._server_ws is not None and not self._closed:
            self._server_ws.send(raw)

    def _should_delay(self, raw: str) -> bool:
        if not self.enable_delay or self.jitter is None:
            return False
        if not self.delay_states:
            return True
        try:
            parsed = json.loads(raw)
            return str(parsed.get("state")) in self.delay_states
        except json.JSONDecodeError:
            return False

    def _on_server_message(self, message: str | bytes) -> None:
        raw = message.decode("utf-8", errors="replace") if isinstance(message, bytes) else message
        self._seq += 1
        seq = self._seq
        received_ms = self._elapsed_ms()

        forwarded: str | None = raw
        modified = False
        if self.modifier is not None:
            forwarded = self.modifier(raw, seq)
            modified = forwarded != raw

        dropped = forwarded is None
        delay_ms = 0
        if not dropped and self._should_delay(forwarded or ""):
            assert self.jitter is not None
            step = self.jitter.next_step()
            delay_ms = step.applied_delay_ms
            if self.timeline is not None:
                self.timeline.record(
                    "ws_jitter_applied",
                    seq=seq,
                    step=step.sequence_index,
                    raw_fib_ms=step.raw_fibonacci_ms,
                    delay_ms=delay_ms,
                    capped=step.capped,
                )

        rec = InterceptedMessage(
            direction="server_to_client",
            seq=seq,
            raw_message=raw,
            forwarded_message=forwarded,
            delay_ms=delay_ms,
            dropped=dropped,
            modified=modified,
            received_perf_ms=received_ms,
        )
        self.records.append(rec)

        if self.timeline is not None:
            summary: dict[str, Any] = {"seq": seq, "delay_ms": delay_ms, "modified": modified}
            try:
                parsed = json.loads(raw)
                summary["state"] = parsed.get("state")
                summary["frame_id"] = parsed.get("frame_id")
            except json.JSONDecodeError:
                pass
            self.timeline.record("ws_message_intercepted", **summary)

        if dropped:
            logger.info("Dropped server->client WS message seq=%d", seq)
            return

        assert forwarded is not None
        if delay_ms > 0:
            task = asyncio.create_task(self._deliver_after(rec, forwarded, delay_ms))
            self._pending_tasks.append(task)
        else:
            self._deliver_now(rec, forwarded)

    def _deliver_now(self, rec: InterceptedMessage, payload: str) -> None:
        if self._client_ws is None or self._closed:
            return
        try:
            self._client_ws.send(payload)
            rec.delivered_perf_ms = self._elapsed_ms()
        except Exception as exc:
            logger.debug("Skipped WS send after close: %s", exc)

    async def _deliver_after(self, rec: InterceptedMessage, payload: str, delay_ms: int) -> None:
        try:
            await asyncio.sleep(delay_ms / 1000.0)
        except asyncio.CancelledError:
            return
        self._deliver_now(rec, payload)
        logger.info(
            "Delivered delayed WS message seq=%d after %d ms (actual=%.2f ms)",
            rec.seq,
            delay_ms,
            (rec.delivered_perf_ms or rec.received_perf_ms) - rec.received_perf_ms,
        )

    def inject_to_client(self, payload: str | dict[str, Any], *, label: str = "injected") -> InterceptedMessage:
        """Inject a raw or JSON message directly into the intercepted client WS stream."""
        if self._client_ws is None:
            raise RuntimeError("Cannot inject WebSocket message before client connects.")
        raw = payload if isinstance(payload, str) else json.dumps(payload)
        self._seq += 1
        now_ms = self._elapsed_ms()
        rec = InterceptedMessage(
            direction="injected_to_client",
            seq=self._seq,
            raw_message=raw,
            forwarded_message=raw,
            delay_ms=0,
            dropped=False,
            modified=True,
            received_perf_ms=now_ms,
            delivered_perf_ms=now_ms,
            metadata={"label": label},
        )
        self.records.append(rec)
        self._client_ws.send(raw)

        if self.timeline is not None:
            self.timeline.record("ws_message_injected", seq=self._seq, label=label, raw=raw)
        logger.warning("Injected message into active client WebSocket stream: %s", raw)
        return rec

    async def drain(self) -> None:
        """Cancel any still-pending delayed delivery tasks cleanly during teardown."""
        self._closed = True
        for task in list(self._pending_tasks):
            if not task.done():
                task.cancel()
        if self._pending_tasks:
            await asyncio.gather(*self._pending_tasks, return_exceptions=True)
        self._pending_tasks.clear()

    def server_messages(self) -> list[InterceptedMessage]:
        return [r for r in self.records if r.direction == "server_to_client"]

    def applied_delays_ms(self) -> list[int]:
        return [r.delay_ms for r in self.server_messages() if r.delay_ms > 0]

    def delayed_delivery_metrics(self) -> list[dict[str, Any]]:
        """Return scheduled vs actual monotonic delivery delay for delayed messages."""
        metrics: list[dict[str, Any]] = []
        for rec in self.server_messages():
            if rec.delay_ms <= 0:
                continue
            actual_ms = (
                round(rec.delivered_perf_ms - rec.received_perf_ms, 3)
                if rec.delivered_perf_ms is not None
                else None
            )
            metrics.append(
                {
                    "seq": rec.seq,
                    "scheduled_delay_ms": rec.delay_ms,
                    "actual_delay_ms": actual_ms,
                    "delivered": rec.delivered_perf_ms is not None,
                }
            )
        return metrics
