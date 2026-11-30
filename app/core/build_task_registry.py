"""Track complete build tasks across runtime shutdown."""

import math
import threading
from dataclasses import dataclass


class BuildTaskError(RuntimeError):
    """Invalid build task lifecycle operation."""


@dataclass(frozen=True)
class BuildTaskSnapshot:
    accepting: bool
    reserved: tuple
    active: tuple

    @property
    def remaining(self):
        return len(self.reserved) + len(self.active)


class BuildTaskRegistry:
    """Thread-safe registry for queued and executing tasks."""

    def __init__(self):
        self._condition = threading.Condition()
        self._accepting = True
        self._reserved = {}
        self._active = {}

    def reserve(self, build_id):
        if (
            type(build_id) is not str
            or not build_id
            or len(build_id) > 128
        ):
            raise ValueError("Invalid build task ID.")

        with self._condition:
            if not self._accepting:
                raise BuildTaskError(
                    "Build task registry is shutting down."
                )

            if (
                build_id in self._reserved
                or build_id in self._active
            ):
                raise BuildTaskError(
                    "Build task already reserved."
                )

            token = object()
            self._reserved[build_id] = token
            return token

    def activate(self, build_id, token):
        with self._condition:
            if (
                build_id not in self._reserved
                or self._reserved[build_id] is not token
            ):
                raise BuildTaskError(
                    "Invalid build task reservation."
                )

            if not self._accepting:
                raise BuildTaskError(
                    "Build task registry is shutting down."
                )

            self._active[build_id] = token
            del self._reserved[build_id]

    def abandon(self, build_id, token):
        """Release a reservation that never began execution."""

        with self._condition:
            if (
                build_id not in self._reserved
                or self._reserved[build_id] is not token
            ):
                raise BuildTaskError(
                    "Invalid build task reservation."
                )

            del self._reserved[build_id]
            self._condition.notify_all()

    def finish(self, build_id, token):
        """Release a task only after all its work has ended."""

        with self._condition:
            if (
                build_id not in self._active
                or self._active[build_id] is not token
            ):
                raise BuildTaskError(
                    "Invalid active build task."
                )

            del self._active[build_id]
            self._condition.notify_all()

    def close_admission(self):
        """Reject new reservations and task activation."""

        with self._condition:
            self._accepting = False
            self._condition.notify_all()

    def snapshot(self):
        with self._condition:
            return BuildTaskSnapshot(
                accepting=self._accepting,
                reserved=tuple(sorted(self._reserved)),
                active=tuple(sorted(self._active)),
            )

    def wait_until_idle(self, timeout_seconds=5.0):
        if (
            type(timeout_seconds) not in (int, float)
            or not 0 <= timeout_seconds <= 60
            or not math.isfinite(timeout_seconds)
        ):
            raise ValueError("Invalid task shutdown timeout.")

        with self._condition:
            if self._accepting:
                raise BuildTaskError(
                    "Close task admission before waiting."
                )

            self._condition.wait_for(
                lambda: not self._reserved
                and not self._active,
                timeout=timeout_seconds,
            )

            return len(self._reserved) + len(self._active)
