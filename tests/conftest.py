"""Shared async browser + localized testbed session helper for pytest."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import AsyncIterator

from playwright.async_api import Page, async_playwright

from src.websocket_interceptor import WebSocketInterceptor
from testbed.server import TestbedServer
from testbed.websocket_server import StreamConfig


@asynccontextmanager
async def live_canvas_session(
    stream_config: StreamConfig | None = None,
    interceptor: WebSocketInterceptor | None = None,
    *,
    scenario: str = "pytest",
    viewport: dict[str, int] | None = None,
) -> AsyncIterator[tuple[TestbedServer, Page, WebSocketInterceptor]]:
    """Launch an isolated local HTTP+WS testbed, Chromium page, and WS interceptor."""
    cfg = stream_config or StreamConfig(scenario=scenario)
    ws_int = interceptor or WebSocketInterceptor()
    server = TestbedServer(http_port=0, ws_port=0, stream_config=cfg)
    await server.start()

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context(viewport=viewport or {"width": 900, "height": 720})
        page = await context.new_page()
        await ws_int.attach(page)
        try:
            await page.goto(server.page_url(scenario), wait_until="domcontentloaded")
            await asyncio.wait_for(ws_int.connected.wait(), timeout=5.0)
            await server.ws_server.wait_for_client(timeout=5.0)
            yield server, page, ws_int
        finally:
            await ws_int.drain()
            await context.close()
            await browser.close()
            await server.stop()
