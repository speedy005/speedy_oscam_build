"""Stable Linux process handles for controlled builds."""

import os
import signal
import threading

from app.core.process_identity import (
    ProcessIdentity,
    read_process_identity,
    same_process,
    validate_pid,
)


# Linux UAPI: include/uapi/linux/pidfd.h
PIDFD_SIGNAL_PROCESS_GROUP = 1 << 2


class ProcessHandleError(RuntimeError):
    """Stable process handle unavailable or invalid."""


def pidfd_supported():
    return (
        callable(getattr(os, "pidfd_open", None))
        and callable(
            getattr(signal, "pidfd_send_signal", None)
        )
    )


class ProcessHandle:
    """Own a stable descriptor for one verified process."""

    def __init__(self, expected):
        if not isinstance(expected, ProcessIdentity):
            raise ProcessHandleError(
                "Invalid expected process identity."
            )

        validate_pid(expected.pid)

        if expected.terminated:
            raise ProcessHandleError(
                "Expected process is terminated."
            )

        if not pidfd_supported():
            raise ProcessHandleError(
                "PIDFD support unavailable."
            )

        self._lock = threading.RLock()
        self._descriptor = None
        self.identity = expected

        descriptor = None

        try:
            before = read_process_identity(expected.pid)

            if (
                before.terminated
                or not same_process(expected, before)
            ):
                raise ProcessHandleError(
                    "Process identity mismatch."
                )

            descriptor = os.pidfd_open(expected.pid, 0)

            after = read_process_identity(expected.pid)

            if (
                after.terminated
                or not same_process(expected, after)
            ):
                raise ProcessHandleError(
                    "Process changed during handle creation."
                )

            # Signal zero checks the opened handle without
            # delivering a termination signal.
            signal.pidfd_send_signal(
                descriptor, 0, None, 0
            )

            self._descriptor = descriptor
            descriptor = None

        except (OSError, ValueError) as exc:
            raise ProcessHandleError(
                "Unable to acquire stable process handle."
            ) from exc

        finally:
            if descriptor is not None:
                os.close(descriptor)

    @property
    def closed(self):
        with self._lock:
            return self._descriptor is None

    def send_signal(self, signum):
        """Signal only the process referenced by this handle."""

        if (
            isinstance(signum, bool)
            or not isinstance(signum, int)
            or signum not in (
                signal.SIGTERM,
                signal.SIGKILL,
            )
        ):
            raise ProcessHandleError(
                "Unsupported process signal."
            )

        with self._lock:
            if self._descriptor is None:
                raise ProcessHandleError(
                    "Process handle is closed."
                )

            try:
                signal.pidfd_send_signal(
                    self._descriptor, signum, None, 0
                )
                return True

            except ProcessLookupError:
                return False

            except OSError as exc:
                raise ProcessHandleError(
                    "Process signalling failed."
                ) from exc

    def _require_group_handle(self):
        if self._descriptor is None:
            raise ProcessHandleError(
                "Process handle is closed."
            )

        if not self.identity.session_leader:
            raise ProcessHandleError(
                "Process is not a registered session leader."
            )

    def probe_group(self):
        """Check group signalling without delivering a signal."""
        with self._lock:
            self._require_group_handle()

            try:
                signal.pidfd_send_signal(
                    self._descriptor,
                    0,
                    None,
                    PIDFD_SIGNAL_PROCESS_GROUP,
                )
            except OSError as exc:
                raise ProcessHandleError(
                    "PIDFD process group support unavailable."
                ) from exc

            return True

    def send_group_signal(self, signum):
        """Signal the group associated with the stable handle."""
        if (
            isinstance(signum, bool)
            or not isinstance(signum, int)
            or signum not in (
                signal.SIGTERM,
                signal.SIGKILL,
            )
        ):
            raise ProcessHandleError(
                "Unsupported process group signal."
            )

        with self._lock:
            self._require_group_handle()

            try:
                signal.pidfd_send_signal(
                    self._descriptor,
                    signum,
                    None,
                    PIDFD_SIGNAL_PROCESS_GROUP,
                )
                return True

            except ProcessLookupError:
                return False

            except OSError as exc:
                raise ProcessHandleError(
                    "Process group signalling failed."
                ) from exc

    def close(self):
        with self._lock:
            descriptor = self._descriptor
            self._descriptor = None

            if descriptor is not None:
                os.close(descriptor)

    def __enter__(self):
        if self.closed:
            raise ProcessHandleError(
                "Process handle is closed."
            )
        return self

    def __exit__(self, *args):
        self.close()
