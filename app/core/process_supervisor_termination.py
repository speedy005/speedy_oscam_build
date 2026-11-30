"""Stable direct-child termination inside a dedicated supervisor."""

import os
import signal
import threading

from app.core.process_supervisor_control import (
    SupervisorControlState,
)


class SupervisorTerminationError(RuntimeError):
    """Controlled child termination could not be confirmed."""


class SupervisorChildTermination:
    """Own a stable PIDFD for an exclusively owned direct child.

    The caller must prevent concurrent child reaping during
    construction and must retain exclusive child ownership.

    This class never signals a process group or claims that
    descendants have terminated.
    """

    def __init__(self, child):
        pid = getattr(child, "pid", None)

        if (
            type(pid) is not int
            or pid <= 0
            or pid == os.getpid()
        ):
            raise SupervisorTerminationError(
                "Invalid child identity."
            )

        if not callable(getattr(child, "poll", None)):
            raise SupervisorTerminationError(
                "Invalid child process object."
            )

        self._lock = threading.RLock()
        self._child = child
        self._fd = None
        self._closed = False
        self._failed = False
        self._term_sent = False
        self._kill_sent = False

        if child.poll() is not None:
            return

        descriptor = None

        try:
            descriptor = os.pidfd_open(pid, 0)

            signal.pidfd_send_signal(
                descriptor, 0, None, 0
            )

            self._fd = descriptor
            descriptor = None

        except ProcessLookupError as exc:
            if child.poll() is None:
                raise SupervisorTerminationError(
                    "Child identity unresolved."
                ) from exc

        except (OSError, AttributeError) as exc:
            raise SupervisorTerminationError(
                "Stable child handle unavailable."
            ) from exc

        finally:
            if descriptor is not None:
                os.close(descriptor)

    def _send(self, signum):
        if self._fd is None:
            raise SupervisorTerminationError(
                "Child handle unavailable."
            )

        try:
            signal.pidfd_send_signal(
                self._fd, signum, None, 0
            )

            return True

        except ProcessLookupError as exc:
            if self._child.poll() is not None:
                return False

            raise SupervisorTerminationError(
                "Child termination unresolved."
            ) from exc

        except OSError as exc:
            raise SupervisorTerminationError(
                "Stable child signalling failed."
            ) from exc

    def apply(self, state):
        """Apply a validated stop phase without extending deadlines."""

        with self._lock:
            if self._closed:
                raise SupervisorTerminationError(
                    "Child termination handle closed."
                )

            if self._failed:
                raise SupervisorTerminationError(
                    "Previous termination failure unresolved."
                )

            try:
                return self._apply(state)

            except BaseException:
                self._failed = True
                raise

    def _apply(self, state):
        if not isinstance(state, SupervisorControlState):
            raise SupervisorTerminationError(
                "Invalid supervisor control state."
            )

        expected = {
            "running": (False, False, False),
            "terminating": (True, False, False),
            "escalating": (True, True, False),
            "unresolved": (True, True, True),
        }

        flags = (
            state.termination_required,
            state.escalation_required,
            state.recovery_required,
        )

        if (
            state.phase not in expected
            or any(type(flag) is not bool for flag in flags)
            or flags != expected[state.phase]
        ):
            raise SupervisorTerminationError(
                "Inconsistent supervisor control state."
            )

        if state.phase == "running":
            if state.reason is not None:
                raise SupervisorTerminationError(
                    "Unexpected stop reason."
                )

        elif state.reason not in (
            "cancelled", "shutdown",
            "parent_lost", "timeout",
        ):
            raise SupervisorTerminationError(
                "Invalid stop reason."
            )

        if state.recovery_required:
            raise SupervisorTerminationError(
                "Child termination deadline exceeded."
            )

        if self._child.poll() is not None:
            return "child_exited"

        if state.escalation_required:
            if not self._kill_sent:
                if not self._send(signal.SIGKILL):
                    return "child_exited"

                self._kill_sent = True

            return "kill_requested"

        if state.termination_required:
            if self._kill_sent:
                return "kill_requested"

            if not self._term_sent:
                if not self._send(signal.SIGTERM):
                    return "child_exited"

                self._term_sent = True

            return "termination_requested"

        if self._kill_sent:
            return "kill_requested"

        if self._term_sent:
            return "termination_requested"

        return "running"

    def close(self):
        with self._lock:
            self._closed = True

            if self._fd is not None:
                descriptor = self._fd
                self._fd = None
                os.close(descriptor)

    def __enter__(self):
        if self._closed:
            raise SupervisorTerminationError(
                "Child termination handle closed."
            )

        return self

    def __exit__(self, *args):
        self.close()
