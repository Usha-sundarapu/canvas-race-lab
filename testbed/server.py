"""Combined local HTTP static server and WebSocket streaming testbed.

Run standalone on Windows:
    python -m testbed.server

Or instantiate ``TestbedServer`` inside automated tests/scenarios with
ephemeral ports (``http_port=0, ws_port=0``) for isolated parallel execution.
"""

from __future__ import annotations

import argparse
import asyncio
import functools
import http.server
import logging
import socketserver
import threading
from pathlib import Path
from typing import Any

from testbed.websocket_server import CanvasWebSocketServer, StreamConfig

logger = logging.getLogger("canvas_race_lab.server")
STATIC_DIR = Path(__file__).resolve().parent


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    """Serve testbed static files without noisy stdout request logs."""

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        logger.debug("HTTP: " + format, *args)


class _ReusableTCPServer(socketserver.TCPServer):
    allow_reuse_address = True


class TestbedServer:
    """Hosts both the localized HTML5 Canvas page and its WebSocket stream."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        http_port: int = 8000,
        ws_port: int = 8765,
        stream_config: StreamConfig | None = None,
    ) -> None:
        self.host = host
        self.http_port = http_port
        self.ws_port = ws_port
        self.ws_server = CanvasWebSocketServer(host=host, port=ws_port, config=stream_config)
        self._httpd: _ReusableTCPServer | None = None
        self._http_thread: threading.Thread | None = None
        self._bound_http_port = http_port

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self._bound_http_port}"

    @property
    def ws_url(self) -> str:
        return self.ws_server.url

    def page_url(self, scenario: str = "default") -> str:
        return f"{self.base_url}/index.html?ws_port={self.ws_server.bound_port}&scenario={scenario}"

    async def start(self) -> None:
        handler = functools.partial(_QuietHandler, directory=str(STATIC_DIR))
        self._httpd = _ReusableTCPServer((self.host, self.http_port), handler)
        self._bound_http_port = int(self._httpd.server_address[1])
        self._http_thread = threading.Thread(
            target=self._httpd.serve_forever,
            name="canvas-race-lab-http",
            daemon=True,
        )
        self._http_thread.start()
        await self.ws_server.start()
        logger.info("Testbed HTTP server ready at %s", self.base_url)

    async def stop(self) -> None:
        await self.ws_server.stop()
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        if self._http_thread is not None:
            self._http_thread.join(timeout=2.0)
            self._http_thread = None


async def _serve_forever(args: argparse.Namespace) -> None:
    cfg = StreamConfig(
        initial_x=args.x,
        initial_y=args.y,
        loading_duration_ms=args.loading_ms,
        drift_x_step=args.drift_x,
        freeze_after_active=args.stale,
        scenario=args.scenario,
    )
    server = TestbedServer(
        host=args.host,
        http_port=args.http_port,
        ws_port=args.ws_port,
        stream_config=cfg,
    )
    await server.start()
    print(f"Canvas Race Lab running:")
    print(f"  Open URL : {server.page_url(args.scenario)}")
    print(f"  WS Stream: {server.ws_url}")
    print("Press Ctrl+C to stop.")
    stop_event = asyncio.Event()
    try:
        await stop_event.wait()
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        await server.stop()


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Canvas Race Lab local testbed.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--http-port", type=int, default=8000)
    parser.add_argument("--ws-port", type=int, default=8765)
    parser.add_argument("--x", type=float, default=320.0)
    parser.add_argument("--y", type=float, default=240.0)
    parser.add_argument("--loading-ms", type=int, default=500)
    parser.add_argument("--drift-x", type=float, default=0.0)
    parser.add_argument("--stale", action="store_true")
    parser.add_argument("--scenario", default="interactive")
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    asyncio.run(_serve_forever(args))


if __name__ == "__main__":
    main()
