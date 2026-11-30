"""Bounded cleanup of adopted supervisor children."""

import errno
import math
import os
import signal
import time

from app.core.process_supervisor_children import (
    discover_supervisor_children,
)
from app.core.process_supervisor_completion import (
    SupervisorCompletion,
)


class SupervisorCleanupError(RuntimeError):
    """Adopted child cleanup could not be confirmed."""


def terminate_owned_child(pid):
    """Signal an exclusively owned, unreaped direct child.

    The caller must be a dedicated single-threaded supervisor
    with exclusive wait ownership and normal SIGCHLD handling.
    """

    if (
        type(pid) is not int
        or pid <= 0
        or pid == os.getpid()
    ):
        raise SupervisorCleanupError(
            "Invalid child identity."
        )

    descriptor = None

    try:
        try:
            evidence = os.waitid(
                os.P_PID,
                pid,
                os.WEXITED | os.WNOHANG | os.WNOWAIT,
            )
        except ChildProcessError as exc:
            raise SupervisorCleanupError(
                "Direct child ownership not confirmed."
            ) from exc

        if evidence is not None:
            if evidence.si_pid != pid:
                raise SupervisorCleanupError(
                    "Child identity mismatch."
                )

            return False

        descriptor = os.pidfd_open(pid, 0)

        try:
            signal.pidfd_send_signal(
                descriptor,
                signal.SIGKILL,
                None,
                0,
            )
        except ProcessLookupError:
            evidence = os.waitid(
                os.P_PID,
                pid,
                os.WEXITED | os.WNOHANG | os.WNOWAIT,
            )

            if (
                evidence is None
                or evidence.si_pid != pid
            ):
                raise SupervisorCleanupError(
                    "Child disappearance unresolved."
                )

            return False

        return True

    except OSError as exc:
        raise SupervisorCleanupError(
            "Stable child termination failed."
        ) from exc

    finally:
        if descriptor is not None:
            os.close(descriptor)


def cleanup_supervisor_children(
    *,
    supervisor_pid,
    timeout_seconds=5.0,
    poll_seconds=0.05,
    max_children=100000,
    clock=time.monotonic,
    sleep=time.sleep,
):
    """Terminate and collect adopted direct children.

    Only call after the main child has been collected,
    inside a dedicated single-threaded subreaper.

    This is cooperative process cleanup, not a sandbox.
    """

    if (
        type(supervisor_pid) is not int
        or supervisor_pid != os.getpid()
        or supervisor_pid <= 0
    ):
        raise SupervisorCleanupError(
            "Supervisor identity mismatch."
        )

    for value in (timeout_seconds, poll_seconds):
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or value <= 0
        ):
            raise ValueError("Invalid cleanup interval.")

    if type(max_children) is not int or max_children <= 0:
        raise ValueError("Invalid child collection limit.")

    if signal.getsignal(signal.SIGCHLD) != signal.SIG_DFL:
        raise SupervisorCleanupError(
            "Default SIGCHLD handling required."
        )

    deadline = clock() + timeout_seconds

    if not math.isfinite(deadline):
        raise SupervisorCleanupError(
            "Invalid cleanup deadline."
        )

    collected = []

    def check_deadline():
        if clock() >= deadline:
            raise SupervisorCleanupError(
                "Supervisor cleanup deadline exceeded."
            )

    while True:
        check_deadline()

        children = discover_supervisor_children(
            supervisor_pid=supervisor_pid,
        )

        for pid in children:
            check_deadline()
            terminate_owned_child(pid)

        while True:
            check_deadline()

            try:
                pid, status = os.waitpid(
                    -1, os.WNOHANG
                )

            except InterruptedError:
                continue

            except ChildProcessError as exc:
                if exc.errno != errno.ECHILD:
                    raise SupervisorCleanupError(
                        "Invalid child completion error."
                    ) from exc

                return SupervisorCompletion(
                    reaped_children=tuple(collected),
                    no_children_remaining=True,
                )

            except OSError as exc:
                raise SupervisorCleanupError(
                    "Child collection failed."
                ) from exc

            if (
                type(pid) is not int
                or type(status) is not int
                or pid < 0
                or not 0 <= status <= 65535
            ):
                raise SupervisorCleanupError(
                    "Invalid child wait result."
                )

            if pid == 0:
                if status != 0:
                    raise SupervisorCleanupError(
                        "Invalid pending child status."
                    )

                break

            if not (
                os.WIFEXITED(status)
                or os.WIFSIGNALED(status)
            ):
                raise SupervisorCleanupError(
                    "Nonterminal child status."
                )

            if len(collected) >= max_children:
                raise SupervisorCleanupError(
                    "Child collection limit exceeded."
                )

            collected.append(
                (pid, os.waitstatus_to_exitcode(status))
            )

        remaining = deadline - clock()

        if remaining > 0:
            sleep(min(poll_seconds, remaining))
