"""End-to-end tests running all reproducible scenarios and report generation."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from src.diagnostics import write_engineering_reports
from src.scenarios import run_all_scenarios


def test_end_to_end_scenarios_and_evidence_reports(tmp_path: Path) -> None:
    reports = asyncio.run(run_all_scenarios(headless=True))
    assert len(reports) == 7
    for r in reports:
        assert r.passed is True, f"Scenario {r.scenario_id} failed: {r.assertions}"
        assert len(r.timeline) > 0

    json_path, md_path = write_engineering_reports(reports, tmp_path, environment={"suite": "pytest-e2e"})
    assert json_path.exists()
    assert md_path.exists()

    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert payload["total_scenarios"] == 7
    assert payload["passed_scenarios"] == 7
    assert payload["failed_scenarios"] == 0
    assert "SCN-06-CORRUPTED-MATH" in md_path.read_text(encoding="utf-8")
