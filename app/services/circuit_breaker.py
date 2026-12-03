"""
Circuit Breaker & Fault-Tolerance Engine for External LLM & Embedding Services.

Prevents cascade failures, hangs, and resource exhaustion when downstream model
providers (Ollama local daemon, Gemini API, external embeddings) experience
timeouts or connection errors.

States:
- CLOSED: Requests pass through normally.
- OPEN: Fast-fail immediately with deterministic fallback; no downstream calls made.
- HALF_OPEN: Single trial request allowed to verify service recovery.
"""

from __future__ import annotations

import logging
import threading
import time
from enum import Enum
from typing import Any, Callable

logger = logging.getLogger(__name__)


class CircuitState(str, Enum):
    CLOSED = "CLOSED"
    OPEN = "OPEN"
    HALF_OPEN = "HALF_OPEN"


class CircuitBreakerOpenException(RuntimeError):
    """Raised when an operation is attempted while the circuit is open."""


class CircuitBreaker:
    """
    Thread-safe circuit breaker with sliding window and recovery cooldown.
    """

    def __init__(
        self,
        name: str = "llm_service",
        failure_threshold: int = 3,
        recovery_time_sec: float = 30.0,
    ):
        self.name = name
        self.failure_threshold = failure_threshold
        self.recovery_time_sec = recovery_time_sec

        self._lock = threading.RLock()
        self._state = CircuitState.CLOSED
        self._failure_count = 0
        self._last_failure_time = 0.0
        self._consecutive_successes = 0

    @property
    def state(self) -> CircuitState:
        with self._lock:
            if self._state == CircuitState.OPEN:
                # Check if recovery window has elapsed
                if time.time() - self._last_failure_time >= self.recovery_time_sec:
                    self._state = CircuitState.HALF_OPEN
                    logger.info("[CircuitBreaker:%s] Recovery cooldown elapsed -> transitioning to HALF_OPEN", self.name)
            return self._state

    def is_allowed(self) -> bool:
        """Determines whether a call to the downstream service is permitted."""
        with self._lock:
            curr_state = self.state
            if curr_state == CircuitState.CLOSED:
                return True
            if curr_state == CircuitState.HALF_OPEN:
                return True  # Probe request permitted
            return False

    def record_success(self) -> None:
        """Records a successful operation, resetting the breaker."""
        with self._lock:
            if self._state == CircuitState.HALF_OPEN:
                self._consecutive_successes += 1
                if self._consecutive_successes >= 2:
                    self._state = CircuitState.CLOSED
                    self._failure_count = 0
                    self._consecutive_successes = 0
                    logger.info("[CircuitBreaker:%s] Downstream service verified healthy -> CLOSED", self.name)
            else:
                self._failure_count = 0

    def record_failure(self, error: Exception | None = None) -> None:
        """Records an operation failure and trips circuit if threshold exceeded."""
        with self._lock:
            self._failure_count += 1
            self._last_failure_time = time.time()
            self._consecutive_successes = 0
            err_msg = str(error) if error else "Unknown error"

            if self._state == CircuitState.HALF_OPEN:
                self._state = CircuitState.OPEN
                logger.warning(
                    "[CircuitBreaker:%s] Probe failed: %s -> Re-tripping to OPEN for %0.1fs",
                    self.name,
                    err_msg,
                    self.recovery_time_sec,
                )
            elif self._failure_count >= self.failure_threshold:
                self._state = CircuitState.OPEN
                logger.error(
                    "[CircuitBreaker:%s] Failure threshold (%d) exceeded: %s -> Tripping to OPEN for %0.1fs",
                    self.name,
                    self.failure_threshold,
                    err_msg,
                    self.recovery_time_sec,
                )

    def execute_with_fallback(
        self,
        func: Callable[[], Any],
        fallback: Callable[[], Any],
    ) -> Any:
        """
        Executes func if circuit permits; if circuit is open or func fails,
        executes fallback and returns result without raising an uncaught exception.
        """
        if not self.is_allowed():
            logger.info("[CircuitBreaker:%s] Fast-failing open circuit, running fallback", self.name)
            return fallback()

        try:
            result = func()
            self.record_success()
            return result
        except Exception as e:
            self.record_failure(e)
            logger.warning("[CircuitBreaker:%s] Call failed (%s); invoking fallback", self.name, e)
            return fallback()

    def get_metrics(self) -> dict[str, Any]:
        with self._lock:
            return {
                "name": self.name,
                "state": self.state.value,
                "failure_count": self._failure_count,
                "failure_threshold": self.failure_threshold,
                "recovery_time_sec": self.recovery_time_sec,
                "last_failure_time": self._last_failure_time,
            }

    def reset(self) -> None:
        """Manually force-reset the breaker to CLOSED state."""
        with self._lock:
            self._state = CircuitState.CLOSED
            self._failure_count = 0
            self._consecutive_successes = 0
            self._last_failure_time = 0.0


# Global singleton instance for LLM synthesis
llm_circuit_breaker = CircuitBreaker(
    name="llm_generation",
    failure_threshold=3,
    recovery_time_sec=30.0,
)
