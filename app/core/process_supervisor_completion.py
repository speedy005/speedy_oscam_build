"""Bounded child collection for a dedicated Linux supervisor."""

import errno
import math
import os
import time

from dataclasses import dataclass

from app.core.process_subreaper import read_subreaper_state


class SupervisorCompletionError(RuntimeError):
    """Supervisor child completion could not be confirmed."""


@dataclass(frozen=True)
class SupervisorCompletion:
    reaped_children: tuple
    no_children_remaining: bool


def await_supervisor_children(
    *,
    supervisor_pid,
    timeout_seconds=5.0,
    poll_seconds=0.05,
    max_children=100000,
    clock=time.monotonic,
    sleep=time.sleep,
):
    """Collect children until the kernel reports ECHILD.

    Only call inside a dedicated, single-owner subreaper
    after the main build child has been collected.

    This function never sends signals and does not
    establish security containment against hostile code.
    """
    if (
        type(supervisor_pid) is not int
        or supervisor_pid <= 0
        or supervisor_pid != os.getpid()
    ):
        raise SupervisorCompletionError(
            "Supervisor identity mismatch."
        )

    for value in (timeout_seconds, poll_seconds):
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or value <= 0
        ):
            raise ValueError("Invalid completion interval.")

    if type(max_children) is not int or max_children <= 0:
        raise ValueError("Invalid child collection limit.")

    if read_subreaper_state() is not True:
        raise SupervisorCompletionError(
            "Active subreaper required."
        )

    deadline = clock() + timeout_seconds
    collected = []

    while True:
        if clock() >= deadline:
            raise SupervisorCompletionError(
                "Supervisor completion deadline exceeded."
            )

        try:
            pid, status = os.waitpid(-1, os.WNOHANG)

        except InterruptedError:
            continue

        except ChildProcessError as exc:
            if exc.errno != errno.ECHILD:
                raise SupervisorCompletionError(
                    "Invalid child completion error."
                ) from exc

            return SupervisorCompletion(
                reaped_children=tuple(collected),
                no_children_remaining=True,
            )

        except OSError as exc:
            raise SupervisorCompletionError(
                "Child collection failed."
            ) from exc

        if (
            type(pid) is not int
            or type(status) is not int
            or pid < 0
            or not 0 <= status <= 65535
        ):
            raise SupervisorCompletionError(
                "Invalid child wait result."
            )

        if pid == 0:
            if status != 0:
                raise SupervisorCompletionError(
                    "Invalid pending child status."
                )

            remaining = deadline - clock()

            if remaining > 0:
                sleep(min(poll_seconds, remaining))

            continue

        if not (
            os.WIFEXITED(status)
            or os.WIFSIGNALED(status)
        ):
            raise SupervisorCompletionError(
                "Nonterminal child wait status."
            )

        if len(collected) >= max_children:
            raise SupervisorCompletionError(
                "Child collection limit exceeded."
            )

        collected.append(
            (pid, os.waitstatus_to_exitcode(status))
        )
