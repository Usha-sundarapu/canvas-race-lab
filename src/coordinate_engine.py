"""Pixel-evidence coordinate calculation, drift detection, and offset tracking."""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field

from src.diagnostics import VisualStateTimeline

logger = logging.getLogger("canvas_race_lab.coordinate_engine")


@dataclass(frozen=True)
class DriftMeasurement:
    """Computed deviation between expected and pixel-detected target coordinates."""

    expected_coords: tuple[float, float]
    observed_coords: tuple[float, float]
    delta_x: float
    delta_y: float
    euclidean_px: float
    drifted: bool
    max_drift_px: float


@dataclass
class OffsetUpdate:
    """Audit entry for every dynamic coordinate offset update."""

    previous_offset: tuple[float, float]
    new_offset: tuple[float, float]
    evidence_coords: tuple[float, float]
    drift_px: float
    reason: str


class CoordinateEngine:
    """Maintains baseline coordinates, dynamic offsets, and drift evidence."""

    def __init__(
        self,
        max_drift_px: float = 8.0,
        timeline: VisualStateTimeline | None = None,
    ) -> None:
        self.max_drift_px = max_drift_px
        self.timeline = timeline
        self.baseline_coords: tuple[float, float] | None = None
        self.offset_x: float = 0.0
        self.offset_y: float = 0.0
        self.measurements: list[DriftMeasurement] = []
        self.offset_history: list[OffsetUpdate] = []

    @property
    def offset(self) -> tuple[float, float]:
        return (round(self.offset_x, 2), round(self.offset_y, 2))

    def set_baseline(self, coords: tuple[float, float]) -> None:
        """Anchor baseline coordinates from verified pixel-state evidence."""
        self.baseline_coords = (round(coords[0], 2), round(coords[1], 2))
        self.offset_x = 0.0
        self.offset_y = 0.0
        if self.timeline is not None:
            self.timeline.record("coordinate_baseline_set", baseline=list(self.baseline_coords))
        logger.info("Coordinate baseline set to %s", self.baseline_coords)

    def expected_coords(self) -> tuple[float, float]:
        """Return baseline plus currently compensated offset."""
        if self.baseline_coords is None:
            raise ValueError("Baseline coordinates have not been initialized.")
        return (
            round(self.baseline_coords[0] + self.offset_x, 2),
            round(self.baseline_coords[1] + self.offset_y, 2),
        )

    def evaluate_drift(self, observed_coords: tuple[float, float]) -> DriftMeasurement:
        """Compare pixel-detected coordinates against baseline + current offset."""
        if self.baseline_coords is None:
            self.set_baseline(observed_coords)
        exp = self.expected_coords()
        dx = round(observed_coords[0] - exp[0], 2)
        dy = round(observed_coords[1] - exp[1], 2)
        dist = round(math.hypot(dx, dy), 2)
        measurement = DriftMeasurement(
            expected_coords=exp,
            observed_coords=(round(observed_coords[0], 2), round(observed_coords[1], 2)),
            delta_x=dx,
            delta_y=dy,
            euclidean_px=dist,
            drifted=dist > self.max_drift_px,
            max_drift_px=self.max_drift_px,
        )
        self.measurements.append(measurement)
        if measurement.drifted and self.timeline is not None:
            self.timeline.record(
                "coordinate_drift_detected",
                expected=list(exp),
                observed=list(measurement.observed_coords),
                delta_x=dx,
                delta_y=dy,
                euclidean_px=dist,
                threshold_px=self.max_drift_px,
            )
        return measurement

    def recalibrate(self, evidence_coords: tuple[float, float], *, reason: str) -> OffsetUpdate:
        """Update target coordinate offset using newly validated pixel evidence."""
        if self.baseline_coords is None:
            self.set_baseline(evidence_coords)
        assert self.baseline_coords is not None

        prev = self.offset
        new_ox = round(evidence_coords[0] - self.baseline_coords[0], 2)
        new_oy = round(evidence_coords[1] - self.baseline_coords[1], 2)
        drift_px = round(math.hypot(new_ox - prev[0], new_oy - prev[1]), 2)

        self.offset_x = new_ox
        self.offset_y = new_oy
        update = OffsetUpdate(
            previous_offset=prev,
            new_offset=self.offset,
            evidence_coords=(round(evidence_coords[0], 2), round(evidence_coords[1], 2)),
            drift_px=drift_px,
            reason=reason,
        )
        self.offset_history.append(update)
        if self.timeline is not None:
            self.timeline.record(
                "coordinate_offset_updated",
                previous_offset=list(prev),
                new_offset=list(self.offset),
                drift_px=drift_px,
                reason=reason,
            )
        logger.info(
            "Coordinate offset updated %s -> %s (drift=%.2fpx, reason=%s)",
            prev,
            self.offset,
            drift_px,
            reason,
        )
        return update
