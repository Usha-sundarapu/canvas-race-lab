"""Canvas Race Lab — Reproducible demonstration & evidence report runner.

Usage on Windows:
    python run_demo.py
    python run_demo.py --headed
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.metadata
import logging
import platform
import sys
from pathlib import Path

from src.diagnostics import write_engineering_reports
from src.scenarios import run_all_scenarios


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run all Canvas Race Lab scenarios and generate JSON/Markdown evidence reports."
    )
    parser.add_argument("--headed", action="store_true", help="Launch Chromium in visible mode.")
    parser.add_argument("--output-dir", default="reports", help="Directory for generated reports.")
    parser.add_argument("--verbose", action="store_true", help="Enable INFO logging.")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    print("Canvas Race Lab — Visual State Resilience & Race Diagnostics")
    print("=" * 64)
    reports = asyncio.run(run_all_scenarios(headless=not args.headed))

    for r in reports:
        badge = "PASS" if r.passed else "FAIL"
        print(f"  [{badge}] {r.scenario_id:<24s} | {r.title}")

    env = {
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "playwright": importlib.metadata.version("playwright"),
        "websockets": importlib.metadata.version("websockets"),
        "pytest": importlib.metadata.version("pytest"),
        "mode": "headed" if args.headed else "headless",
    }
    json_path, md_path = write_engineering_reports(reports, Path(args.output_dir), environment=env)

    passed = sum(1 for r in reports if r.passed)
    failed = len(reports) - passed
    print("-" * 64)
    print(f"Summary: {passed}/{len(reports)} scenarios passed ({failed} failed)")
    print(f"JSON Report    : {json_path.resolve()}")
    print(f"Markdown Report: {md_path.resolve()}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
