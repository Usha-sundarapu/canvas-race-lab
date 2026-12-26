"""Dynamic Fibonacci-based jitter delay model for WebSocket interception.

Progression formula:
    base_delay(0) = 1000 ms
    base_delay(1) = 1000 ms
    base_delay(n) = min(max_delay_ms, base_delay(n - 1) + base_delay(n - 2))

With default parameters (``base_ms=1000``, ``max_delay_ms=8000``), the
deterministic sequence is:
    1000, 1000, 2000, 3000, 5000, 8000, 8000, ...

When ``jitter_ratio > 0``, a bounded symmetric pseudo-random offset within
``[-jitter_ratio, +jitter_ratio]`` is applied and strictly clamped to
``[0, max_delay_ms]`` so the 8000 ms cap is never violated.
"""

from __future__ import annotations

import logging
import random
from dataclasses import dataclass

logger = logging.getLogger("canvas_race_lab.fibonacci_jitter")


@dataclass(frozen=True)
class JitterStep:
    """Single computed Fibonacci jitter delay step."""

    sequence_index: int
    raw_fibonacci_ms: int
    capped_base_ms: int
    applied_delay_ms: int
    capped: bool


class FibonacciJitter:
    """Stateful Fibonacci backoff/jitter generator capped at 8000 ms."""

    def __init__(
        self,
        base_ms: int = 1000,
        max_delay_ms: int = 8000,
        jitter_ratio: float = 0.0,
        seed: int | None = None,
    ) -> None:
        if base_ms <= 0:
            raise ValueError("base_ms must be > 0")
        if max_delay_ms < base_ms:
            raise ValueError("max_delay_ms must be >= base_ms")
        if not (0.0 <= jitter_ratio <= 0.5):
            raise ValueError("jitter_ratio must be in [0.0, 0.5]")

        self.base_ms = base_ms
        self.max_delay_ms = max_delay_ms
        self.jitter_ratio = jitter_ratio
        self._rng = random.Random(seed)
        self._prev = 0
        self._curr = base_ms
        self._index = 0
        self.history: list[JitterStep] = []

    def next_step(self) -> JitterStep:
        """Advance the Fibonacci progression and return the logged step."""
        raw_ms = self._curr
        capped_base = min(raw_ms, self.max_delay_ms)
        capped = raw_ms > self.max_delay_ms

        if self.jitter_ratio > 0.0:
            delta = self._rng.uniform(-self.jitter_ratio, self.jitter_ratio)
            applied = int(round(capped_base * (1.0 + delta)))
            applied = max(0, min(self.max_delay_ms, applied))
        else:
            applied = capped_base

        step = JitterStep(
            sequence_index=self._index,
            raw_fibonacci_ms=raw_ms,
            capped_base_ms=capped_base,
            applied_delay_ms=applied,
            capped=capped,
        )
        self.history.append(step)

        logger.info(
            "FibonacciJitter step=%d raw=%dms base=%dms applied=%dms capped=%s",
            step.sequence_index,
            step.raw_fibonacci_ms,
            step.capped_base_ms,
            step.applied_delay_ms,
            step.capped,
        )

        # Advance F(n) = F(n-1) + F(n-2)
        next_val = self._prev + self._curr
        self._prev = self._curr
        self._curr = next_val
        self._index += 1
        return step

    def next_delay_ms(self) -> int:
        """Return the next applied delay in milliseconds."""
        return self.next_step().applied_delay_ms

    def peek_sequence(self, count: int) -> list[int]:
        """Preview the next ``count`` deterministic capped delays without mutating state."""
        prev, curr = self._prev, self._curr
        preview: list[int] = []
        for _ in range(count):
            preview.append(min(curr, self.max_delay_ms))
            prev, curr = curr, prev + curr
        return preview

    @property
    def delays_applied_ms(self) -> list[int]:
        return [s.applied_delay_ms for s in self.history]

    def reset(self) -> None:
        """Reset progression back to the initial 1000 ms delay."""
        self._prev = 0
        self._curr = self.base_ms
        self._index = 0
        self.history.clear()
        logger.debug("FibonacciJitter reset to base_ms=%d", self.base_ms)
