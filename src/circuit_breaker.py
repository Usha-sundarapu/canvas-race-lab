"""Circuit-breaker interaction guard for Canvas drift, stale frames, and delays.

State model:
- ``CLOSED``    : Normal operation; validated pixel coordinates allow actions.
- ``OPEN``      : Unreliable visual state detected (coordinate drift, stale frame,
                  repaint timeout, or unexpected color). Unsafe interactions are
                  blocked until the recovery cooldown elapses.
- ``HALF_OPEN`` : Controlled single-probe recovery state. A fresh pixel-state
                  validation must succeed to close the circuit and update the
                  coordinate offset; otherwise the breaker re-opens.
"""

from __future__ import annotations

import logging
import time
from dataclasses import asdict, dataclass
from enum import Enum
from typing import Any

from src.coordinate_engine import CoordinateEngine
from src.diagnostics import VisualStateTimeline
from src.pixel_detector import PixelDetectionResult

logger = logging.getLogger("canvas_race_lab.circuit_breaker")


class BreakerState(str, Enum):
    CLOSED = "CLOSED"
    OPEN = "OPEN"
    HALF_OPEN = "HALF_OPEN"


@dataclass(frozen=True)
class BreakerTransition:
    """Recorded state transition with root-cause reason."""

    from_state: str
    to_state: str
    reason: str
    failure_count: int
    recovery_attempt: int
    offset: tuple[float, float]
    timestamp_ns: int

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["offset"] = list(self.offset)
        return data


@dataclass(frozen=True)
class GuardDecision:
    """Outcome of asking the circuit breaker whether an interaction is safe."""

    allowed: bool
    state: BreakerState
    reason: str
    target_coords: tuple[float, float] | None
    drift_px: float
    recovery_triggered: bool = False


class CircuitBreaker:
    """Prevents unsafe Canvas actions when visual state validation is unreliable."""

    def __init__(
        self,
        coordinate_engine: CoordinateEngine,
        *,
        failure_threshold: int = 1,
        recovery_cooldown_ms: int = 250,
        max_recovery_attempts: int = 3,
        timeline: VisualStateTimeline | None = None,
    ) -> None:
        if failure_threshold < 1:
            raise ValueError("failure_threshold must be >= 1")
        self.coords = coordinate_engine
        self.failure_threshold = failure_threshold
        self.recovery_cooldown_ms = recovery_cooldown_ms
        self.max_recovery_attempts = max_recovery_attempts
        self.timeline = timeline

        self.state: BreakerState = BreakerState.CLOSED
        self.consecutive_failures: int = 0
        self.recovery_attempts: int = 0
        self._opened_at_ns: int | None = None
        self.transitions: list[BreakerTransition] = []
        self.blocked_count: int = 0
        self.last_open_reason: str | None = None

    def _transition(self, to_state: BreakerState, reason: str) -> None:
        prev = self.state
        if prev == to_state:
            return
        self.state = to_state
        now_ns = time.perf_counter_ns()
        if to_state == BreakerState.OPEN:
            self._opened_at_ns = now_ns
            self.last_open_reason = reason

        entry = BreakerTransition(
            from_state=prev.value,
            to_state=to_state.value,
            reason=reason,
            failure_count=self.consecutive_failures,
            recovery_attempt=self.recovery_attempts,
            offset=self.coords.offset,
            timestamp_ns=now_ns,
        )
        self.transitions.append(entry)
        if self.timeline is not None:
            self.timeline.record(
                "circuit_breaker_transition",
                from_state=prev.value,
                to_state=to_state.value,
                reason=reason,
                failure_count=self.consecutive_failures,
                recovery_attempt=self.recovery_attempts,
                offset=list(self.coords.offset),
            )
        logger.warning(
            "CircuitBreaker %s -> %s | reason=%s | failures=%d | recovery=%d | offset=%s",
            prev.value,
            to_state.value,
            reason,
            self.consecutive_failures,
            self.recovery_attempts,
            self.coords.offset,
        )

    def cooldown_elapsed(self) -> bool:
        if self._opened_at_ns is None:
            return True
        elapsed_ms = (time.perf_counter_ns() - self._opened_at_ns) / 1_000_000.0
        return elapsed_ms >= self.recovery_cooldown_ms

    def begin_recovery_probe(self) -> bool:
        """Attempt transition OPEN -> HALF_OPEN when cooldown has elapsed."""
        if self.state != BreakerState.OPEN:
            return self.state == BreakerState.HALF_OPEN
        if self.recovery_attempts >= self.max_recovery_attempts:
            logger.error("CircuitBreaker exhausted max_recovery_attempts=%d", self.max_recovery_attempts)
            return False
        if not self.cooldown_elapsed():
            return False
        self.recovery_attempts += 1
        self._transition(
            BreakerState.HALF_OPEN,
            f"Recovery probe #{self.recovery_attempts} after cooldown elapsed.",
        )
        return True

    def record_failure(self, reason: str) -> None:
        """Register an unreliable visual condition (stale frame, timeout, unexpected color, drift)."""
        self.consecutive_failures += 1
        if self.state == BreakerState.HALF_OPEN:
            self._transition(BreakerState.OPEN, f"Recovery probe failed: {reason}")
        elif self.state == BreakerState.CLOSED and self.consecutive_failures >= self.failure_threshold:
            self._transition(BreakerState.OPEN, reason)

    def evaluate(self, detection: PixelDetectionResult) -> GuardDecision:
        """Decide whether Playwright may safely interact given fresh pixel evidence."""
        # Block immediately if circuit is OPEN (unless ready for HALF_OPEN recovery probe)
        if self.state == BreakerState.OPEN:
            self.blocked_count += 1
            return GuardDecision(
                allowed=False,
                state=self.state,
                reason=f"Circuit OPEN ({self.last_open_reason}); interaction blocked to prevent unsafe action.",
                target_coords=None,
                drift_px=0.0,
            )

        # Reject invalid pixel detection outcomes (stale, timeout, unexpected, unavailable)
        if not detection.ok or detection.detected_state != "active" or detection.coordinates is None:
            reason = detection.reason or f"Invalid pixel state '{detection.detected_state}'."
            self.record_failure(reason)
            self.blocked_count += 1
            return GuardDecision(
                allowed=False,
                state=self.state,
                reason=reason,
                target_coords=None,
                drift_px=0.0,
            )

        observed = detection.coordinates

        # During HALF_OPEN recovery probe, accept fresh valid active evidence & recalibrate offset!
        if self.state == BreakerState.HALF_OPEN:
            drift = self.coords.evaluate_drift(observed)
            self.coords.recalibrate(
                observed,
                reason=f"HALF_OPEN recovery recalibrated drift={drift.euclidean_px:.2f}px",
            )
            self.consecutive_failures = 0
            self._transition(
                BreakerState.CLOSED,
                f"Recovery probe succeeded at {observed} (recalibrated offset={self.coords.offset}).",
            )
            return GuardDecision(
                allowed=True,
                state=self.state,
                reason="Recovery validated; coordinate offset updated.",
                target_coords=observed,
                drift_px=drift.euclidean_px,
                recovery_triggered=True,
            )

        # Normal CLOSED path: check coordinate drift relative to baseline + offset.
        drift = self.coords.evaluate_drift(observed)
        if drift.drifted:
            reason = (
                f"Coordinate drift {drift.euclidean_px:.2f}px exceeds "
                f"threshold {drift.max_drift_px:.2f}px (dx={drift.delta_x}, dy={drift.delta_y})."
            )
            self.record_failure(reason)
            self.blocked_count += 1
            return GuardDecision(
                allowed=False,
                state=self.state,
                reason=reason,
                target_coords=None,
                drift_px=drift.euclidean_px,
            )

        self.consecutive_failures = 0
        return GuardDecision(
            allowed=True,
            state=self.state,
            reason="Pixel state and coordinates within drift tolerance.",
            target_coords=observed,
            drift_px=drift.euclidean_px,
        )

    def history_dicts(self) -> list[dict[str, Any]]:
        return [t.to_dict() for t in self.transitions]
