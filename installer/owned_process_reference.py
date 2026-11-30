"""Stable references to exclusively owned installer children.

The caller must serialize all wait operations and prevent
automatic child reaping. This module does not establish
descendant containment or production authorization.
"""

import os
import signal

from contextlib import contextmanager

from app.core.process_exit_evidence import (
    decode_exit_observation,
)


class OwnedProcessReferenceError(RuntimeError):
    """Stable direct-child reference unavailable."""


class OwnedProcessReference:
    """A borrowed PIDFD valid only inside its owning context."""

    def __init__(self, pid, descriptor):
        self._pid = pid
        self._descriptor = descriptor

    def _require_descriptor(self):
        if self._descriptor is None:
            raise OwnedProcessReferenceError(
                "Owned process reference is closed."
            )
        return self._descriptor

    def observe_exit(self):
        """Observe exit without consuming the child wait status."""
        descriptor = self._require_descriptor()

        try:
            observation = os.waitid(
                os.P_PIDFD,
                descriptor,
                os.WEXITED | os.WNOHANG | os.WNOWAIT,
            )
        except OSError as exc:
            raise OwnedProcessReferenceError(
                "Stable child observation failed."
            ) from exc

        if observation is None:
            return None

        return decode_exit_observation(
            self._pid, observation
        )

    def terminate(self):
        """Signal the stable child reference, never a numeric PID."""
        descriptor = self._require_descriptor()

        if self.observe_exit() is not None:
            return False

        try:
            signal.pidfd_send_signal(
                descriptor,
                signal.SIGKILL,
                None,
                0,
            )
        except ProcessLookupError as exc:
            if self.observe_exit() is None:
                raise OwnedProcessReferenceError(
                    "Child disappearance unresolved."
                ) from exc
            return False
        except OSError as exc:
            raise OwnedProcessReferenceError(
                "Stable child termination failed."
            ) from exc

        return True


@contextmanager
def open_owned_process_reference(pid):
    """Pin an unreaped direct child under exclusive wait ownership."""

    if (
        type(pid) is not int
        or not 1 <= pid <= 2147483647
        or pid == os.getpid()
    ):
        raise OwnedProcessReferenceError(
            "Invalid owned child PID."
        )

    if signal.getsignal(signal.SIGCHLD) != signal.SIG_DFL:
        raise OwnedProcessReferenceError(
            "Default SIGCHLD handling required."
        )

    if (
        not callable(getattr(os, "pidfd_open", None))
        or not callable(
            getattr(signal, "pidfd_send_signal", None)
        )
        or not callable(getattr(os, "waitid", None))
        or not hasattr(os, "P_PIDFD")
        or not hasattr(os, "WNOWAIT")
    ):
        raise OwnedProcessReferenceError(
            "Stable child reference unsupported."
        )

    descriptor = None
    reference = None

    try:
        try:
            observation = os.waitid(
                os.P_PID,
                pid,
                os.WEXITED | os.WNOHANG | os.WNOWAIT,
            )

            if observation is not None:
                decode_exit_observation(pid, observation)

            descriptor = os.pidfd_open(pid, 0)

            if type(descriptor) is not int or descriptor < 3:
                raise OwnedProcessReferenceError(
                    "Invalid stable child descriptor."
                )

            if os.get_inheritable(descriptor):
                raise OwnedProcessReferenceError(
                    "Inheritable child descriptor rejected."
                )

            reference = OwnedProcessReference(
                pid, descriptor
            )

            # Confirm that the descriptor refers to our child.
            reference.observe_exit()

        except OSError as exc:
            raise OwnedProcessReferenceError(
                "Owned child reference unavailable."
            ) from exc

        yield reference

    finally:
        if reference is not None:
            reference._descriptor = None

        if type(descriptor) is int and descriptor >= 0:
            os.close(descriptor)
