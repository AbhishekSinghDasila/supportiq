"""Circuit breaker: stop hammering a failing dependency, probe it again after a cool-down.

CLOSED    → calls pass through; consecutive failures counted.
OPEN      → calls fail fast with DependencyUnavailable until `reset_seconds` elapse.
HALF_OPEN → one trial call; success closes the breaker, failure re-opens it.
"""
from __future__ import annotations

import threading
import time
from collections.abc import Callable
from enum import Enum
from typing import TypeVar

from app.core.errors import DependencyUnavailable
from app.core.metrics import BREAKER_STATE

T = TypeVar("T")


class BreakerState(str, Enum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitBreaker:
    def __init__(self, name: str, failure_threshold: int = 5, reset_seconds: float = 30.0,
                 clock: Callable[[], float] = time.monotonic):
        self.name = name
        self._threshold = failure_threshold
        self._reset = reset_seconds
        self._clock = clock
        self._failures = 0
        self._opened_at = 0.0
        self._state = BreakerState.CLOSED
        self._lock = threading.Lock()

    @property
    def state(self) -> BreakerState:
        with self._lock:
            if self._state is BreakerState.OPEN and self._clock() - self._opened_at >= self._reset:
                self._state = BreakerState.HALF_OPEN
            return self._state

    def call(self, fn: Callable[[], T], is_failure: Callable[[Exception], bool] = lambda e: True) -> T:
        state = self.state
        if state is BreakerState.OPEN:
            raise DependencyUnavailable(f"{self.name} circuit is open")
        try:
            result = fn()
        except Exception as exc:
            if is_failure(exc):
                self._on_failure(trial=state is BreakerState.HALF_OPEN)
            raise
        self._on_success()
        return result

    def _on_success(self) -> None:
        with self._lock:
            self._failures = 0
            self._state = BreakerState.CLOSED
        BREAKER_STATE.set(0)

    def _on_failure(self, trial: bool) -> None:
        with self._lock:
            self._failures += 1
            if trial or self._failures >= self._threshold:
                self._state = BreakerState.OPEN
                self._opened_at = self._clock()
                BREAKER_STATE.set(1)
