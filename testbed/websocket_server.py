"""Real WebSocket streaming server for Canvas Race Lab.

Uses ``websockets.asyncio.server`` (websockets 17.x) to push deterministic,
asynchronous HTML5 Canvas state updates to connected browsers and record
client interaction and validation-error acknowledgements.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any

from websockets.asyncio.server import Server, ServerConnection, serve

logger = logging.getLogger("canvas_race_lab.ws_server")

LOADING_COLOR = "#8a94a6"
ACTIVE_COLOR = "#00d4a8"


@dataclass
class StreamConfig:
    """Configuration controlling server-side asynchronous visual updates."""

    initial_x: float = 320.0
    initial_y: float = 240.0
    radius: float = 36.0
    loading_duration_ms: int = 250
    active_interval_ms: int = 400
    drift_x_step: float = 0.0
    drift_y_step: float = 0.0
    freeze_after_active: bool = False
    initial_balance: int = 1000
    auto_stream: bool = True
    scenario: str = "default"


@dataclass
class ServerTelemetry:
    """Captured server-side evidence of streamed frames and client acks."""

    sent_frames: list[dict[str, Any]] = field(default_factory=list)
    client_events: list[dict[str, Any]] = field(default_factory=list)
    validation_errors: list[dict[str, Any]] = field(default_factory=list)


class CanvasWebSocketServer:
    """Manages a real local WebSocket server for the Canvas testbed."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 8765,
        config: StreamConfig | None = None,
    ) -> None:
        self.host = host
        self.port = port
        self.config = config or StreamConfig()
        self.telemetry = ServerTelemetry()
        self._server: Server | None = None
        self._clients: set[ServerConnection] = set()
        self.client_connected = asyncio.Event()
        self._frame_id = 0
        self._seq = 0
        self._bound_port: int = port

    async def wait_for_client(self, timeout: float = 5.0) -> None:
        """Wait until at least one browser client completes the WebSocket handshake."""
        await asyncio.wait_for(self.client_connected.wait(), timeout=timeout)

    @property
    def url(self) -> str:
        return f"ws://{self.host}:{self._bound_port}/ws"

    @property
    def bound_port(self) -> int:
        return self._bound_port

    def build_state_payload(
        self,
        *,
        state: str,
        x: float,
        y: float,
        color: str,
        balance: int | None = None,
        radius: float | None = None,
        label: str | None = None,
        stale_hint: bool = False,
        frame_id_override: int | None = None,
        scenario: str | None = None,
    ) -> dict[str, Any]:
        """Construct a schema-valid JSON state payload for the Canvas client."""
        if frame_id_override is None:
            self._frame_id += 1
            fid = self._frame_id
        else:
            fid = frame_id_override
        self._seq += 1
        return {
            "type": "canvas_state",
            "state": state,
            "frame_id": fid,
            "seq": self._seq,
            "balance": self.config.initial_balance if balance is None else balance,
            "server_timestamp_ms": int(time.time() * 1000),
            "target": {
                "x": round(x, 2),
                "y": round(y, 2),
                "radius": round(self.config.radius if radius is None else radius, 2),
                "color": color,
                "label": label or ("READY" if state == "active" else "SYNC"),
            },
            "scenario": scenario or self.config.scenario,
            "stale_hint": stale_hint,
        }

    async def start(self) -> None:
        """Start listening for WebSocket connections."""
        self._server = await serve(self._handle_client, self.host, self.port)
        sockets = self._server.sockets
        if sockets:
            self._bound_port = int(sockets[0].getsockname()[1])
        logger.info("WebSocket server listening on %s", self.url)

    async def stop(self) -> None:
        """Gracefully close all active clients and stop the server."""
        for ws in list(self._clients):
            await ws.close()
        self._clients.clear()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
            logger.info("WebSocket server stopped")

    async def broadcast(self, payload: dict[str, Any] | str) -> None:
        """Send a state update payload to all connected clients."""
        raw = payload if isinstance(payload, str) else json.dumps(payload)
        if isinstance(payload, dict):
            self.telemetry.sent_frames.append(payload)
        dead: list[ServerConnection] = []
        for ws in list(self._clients):
            try:
                await ws.send(raw)
            except Exception:  # pragma: no cover - defensive disconnect cleanup
                dead.append(ws)
        for ws in dead:
            self._clients.discard(ws)

    async def _send_to(self, ws: ServerConnection, payload: dict[str, Any]) -> None:
        self.telemetry.sent_frames.append(payload)
        await ws.send(json.dumps(payload))

    async def _run_auto_stream(self, ws: ServerConnection) -> None:
        """Emit deterministic loading -> active progression for a client."""
        cfg = self.config
        loading = self.build_state_payload(
            state="loading",
            x=cfg.initial_x,
            y=cfg.initial_y,
            color=LOADING_COLOR,
            label="SYNC",
        )
        await self._send_to(ws, loading)

        if cfg.loading_duration_ms > 0:
            await asyncio.sleep(cfg.loading_duration_ms / 1000.0)

        active = self.build_state_payload(
            state="active",
            x=cfg.initial_x,
            y=cfg.initial_y,
            color=ACTIVE_COLOR,
            label="READY",
        )
        await self._send_to(ws, active)
        frozen_frame_id = active["frame_id"]

        if cfg.freeze_after_active:
            # Repeatedly transmit an unchanged frame_id and coordinates to simulate stale frames.
            for _ in range(3):
                await asyncio.sleep(cfg.active_interval_ms / 1000.0)
                stale = self.build_state_payload(
                    state="active",
                    x=cfg.initial_x,
                    y=cfg.initial_y,
                    color=ACTIVE_COLOR,
                    stale_hint=True,
                    frame_id_override=frozen_frame_id,
                )
                await self._send_to(ws, stale)
            return

        if cfg.drift_x_step != 0.0 or cfg.drift_y_step != 0.0:
            for step in range(1, 5):
                await asyncio.sleep(cfg.active_interval_ms / 1000.0)
                drifted = self.build_state_payload(
                    state="active",
                    x=cfg.initial_x + cfg.drift_x_step * step,
                    y=cfg.initial_y + cfg.drift_y_step * step,
                    color=ACTIVE_COLOR,
                )
                await self._send_to(ws, drifted)

    async def _handle_client(self, ws: ServerConnection) -> None:
        self._clients.add(ws)
        self.client_connected.set()
        logger.info("WebSocket client connected (total=%d)", len(self._clients))
        stream_task: asyncio.Task[None] | None = None
        try:
            if self.config.auto_stream:
                stream_task = asyncio.create_task(self._run_auto_stream(ws))

            async for raw_msg in ws:
                if not isinstance(raw_msg, str):
                    continue
                try:
                    data = json.loads(raw_msg)
                except json.JSONDecodeError:
                    continue

                msg_type = data.get("type")
                if msg_type == "validation_error":
                    self.telemetry.validation_errors.append(data)
                    logger.warning("Client reported validation error: %s", data.get("error"))
                elif msg_type == "interaction_event":
                    self.telemetry.client_events.append(data)
                elif msg_type == "control":
                    await self._handle_control(ws, data)
                else:
                    self.telemetry.client_events.append(data)
        except Exception as exc:
            logger.debug("WebSocket client closed with exception: %s", exc)
        finally:
            if stream_task is not None and not stream_task.done():
                stream_task.cancel()
            self._clients.discard(ws)
            logger.info("WebSocket client disconnected (total=%d)", len(self._clients))

    async def _handle_control(self, ws: ServerConnection, data: dict[str, Any]) -> None:
        """Allow deterministic test triggers over the real WebSocket channel."""
        action = data.get("action")
        if action == "emit_loading":
            await self._send_to(
                ws,
                self.build_state_payload(
                    state="loading",
                    x=float(data.get("x", self.config.initial_x)),
                    y=float(data.get("y", self.config.initial_y)),
                    color=LOADING_COLOR,
                ),
            )
        elif action == "emit_active":
            await self._send_to(
                ws,
                self.build_state_payload(
                    state="active",
                    x=float(data.get("x", self.config.initial_x)),
                    y=float(data.get("y", self.config.initial_y)),
                    color=str(data.get("color", ACTIVE_COLOR)),
                    balance=data.get("balance"),
                ),
            )
        elif action == "emit_stale":
            await self._send_to(
                ws,
                self.build_state_payload(
                    state="active",
                    x=float(data.get("x", self.config.initial_x)),
                    y=float(data.get("y", self.config.initial_y)),
                    color=ACTIVE_COLOR,
                    stale_hint=True,
                    frame_id_override=int(data.get("frame_id", max(1, self._frame_id))),
                ),
            )
