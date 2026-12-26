"""Primary smoke test covering the core Canvas Race Lab workflow."""

from __future__ import annotations

import asyncio

from playwright.async_api import async_playwright

from src.scenarios import run_scn_01_normal, run_scn_06_corrupted_math


def test_canvas_race_core_smoke() -> None:
    async def _run() -> None:
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            try:
                normal = await run_scn_01_normal(browser)
                assert normal.passed is True, normal.assertions

                corrupt = await run_scn_06_corrupted_math(browser)
                assert corrupt.passed is True, corrupt.assertions
            finally:
                await browser.close()

    asyncio.run(_run())
