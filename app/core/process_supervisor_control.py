"""Monotonic deadline control for dedicated supervisors."""

import math
import time
from dataclasses import dataclass
from threading import RLock


def validate_interval(value):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        raise ValueError("Invalid supervisor interval.")

    return float(value)


@dataclass(frozen=True)
class SupervisorControlState:
    phase: str
    reason: str | None
    termination_required: bool
    escalation_required: bool
    recovery_required: bool


class SupervisorControl:
    """Track cancellation without sending process signals."""

    def __init__(
        self,
        *,
        timeout_seconds=None,
        grace_seconds=2.0,
        cleanup_seconds=5.0,
        clock=time.monotonic,
    ):
        if timeout_seconds is not None:
            timeout_seconds = validate_interval(
                timeout_seconds
            )

        self._grace = validate_interval(grace_seconds)
        self._cleanup = validate_interval(cleanup_seconds)

        if not callable(clock):
            raise TypeError("Invalid supervisor clock.")

        self._clock = clock
        self._lock = RLock()
        self._last_time = None
        self._reason = None
        self._termination_at = None
        self._escalation_at = None
        self._cleanup_at = None

        now = self._now()

        self._build_deadline = (
            None if timeout_seconds is None
            else self._deadline(now, timeout_seconds)
        )

    @staticmethod
    def _deadline(now, interval):
        result = now + interval

        if not math.isfinite(result) or result <= now:
            raise RuntimeError("Invalid supervisor deadline.")

        return result

    def _now(self):
        value = self._clock()

        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or value < 0
        ):
            raise RuntimeError("Invalid monotonic clock.")

        if (
            self._last_time is not None
            and value < self._last_time
        ):
            raise RuntimeError("Monotonic clock moved backwards.")

        self._last_time = value

        return value

    def _begin_stop(self, reason, now):
        if self._reason is not None:
            return False

        escalation = self._deadline(now, self._grace)
        cleanup = self._deadline(escalation, self._cleanup)

        self._reason = reason
        self._termination_at = now
        self._escalation_at = escalation
        self._cleanup_at = cleanup

        return True

    def _check_timeout(self, now):
        if (
            self._reason is None
            and self._build_deadline is not None
            and now >= self._build_deadline
        ):
            self._begin_stop(
                "timeout", self._build_deadline
            )

    def request_stop(self, reason="cancelled"):
        if reason not in (
            "cancelled", "shutdown", "parent_lost"
        ):
            raise ValueError("Invalid supervisor stop reason.")

        with self._lock:
            now = self._now()
            self._check_timeout(now)

            return self._begin_stop(reason, now)

    def remaining_cleanup_budget(self):
        """Return the bounded remaining cleanup allowance.

        Once stopping begins, the original absolute
        deadline cannot be extended.
        """
        with self._lock:
            now = self._now()
            self._check_timeout(now)

            if self._cleanup_at is None:
                return self._cleanup

            remaining = self._cleanup_at - now

            if remaining <= 0:
                raise RuntimeError(
                    "Supervisor cleanup deadline exceeded."
                )

            return min(self._cleanup, remaining)

    def snapshot(self):
        with self._lock:
            now = self._now()
            self._check_timeout(now)

            if self._reason is None:
                return SupervisorControlState(
                    "running", None, False, False, False
                )

            if now >= self._cleanup_at:
                return SupervisorControlState(
                    "unresolved", self._reason,
                    True, True, True
                )

            if now >= self._escalation_at:
                return SupervisorControlState(
                    "escalating", self._reason,
                    True, True, False
                )

            return SupervisorControlState(
                "terminating", self._reason,
                True, False, False
            )
