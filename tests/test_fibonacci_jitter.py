"""Unit tests for the dynamic Fibonacci jitter delay model."""

from __future__ import annotations

import pytest

from src.fibonacci_jitter import FibonacciJitter


def test_deterministic_fibonacci_progression_and_8000ms_cap() -> None:
    jitter = FibonacciJitter(base_ms=1000, max_delay_ms=8000, jitter_ratio=0.0)
    generated = [jitter.next_delay_ms() for _ in range(9)]
    assert generated == [1000, 1000, 2000, 3000, 5000, 8000, 8000, 8000, 8000]
    assert jitter.history[0].capped is False
    assert jitter.history[5].raw_fibonacci_ms == 8000
    assert jitter.history[5].capped is False
    assert jitter.history[6].raw_fibonacci_ms == 13000
    assert jitter.history[6].capped is True


def test_jitter_ratio_stays_bounded_and_capped() -> None:
    jitter = FibonacciJitter(base_ms=1000, max_delay_ms=8000, jitter_ratio=0.25, seed=42)
    steps = [jitter.next_step() for _ in range(10)]
    for s in steps:
        assert 0 <= s.applied_delay_ms <= 8000
        if not s.capped:
            assert int(s.capped_base_ms * 0.75) - 1 <= s.applied_delay_ms <= int(s.capped_base_ms * 1.25) + 1


def test_peek_and_reset_do_not_corrupt_state() -> None:
    jitter = FibonacciJitter(base_ms=1000, max_delay_ms=8000)
    preview = jitter.peek_sequence(6)
    assert preview == [1000, 1000, 2000, 3000, 5000, 8000]
    assert jitter.delays_applied_ms == []

    assert jitter.next_delay_ms() == 1000
    assert jitter.next_delay_ms() == 1000
    assert jitter.next_delay_ms() == 2000
    jitter.reset()
    assert jitter.delays_applied_ms == []
    assert jitter.next_delay_ms() == 1000


def test_invalid_parameters_raise_value_error() -> None:
    with pytest.raises(ValueError):
        FibonacciJitter(base_ms=0)
    with pytest.raises(ValueError):
        FibonacciJitter(base_ms=2000, max_delay_ms=1000)
    with pytest.raises(ValueError):
        FibonacciJitter(jitter_ratio=0.8)
