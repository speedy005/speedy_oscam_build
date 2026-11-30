"""Lifecycle control for a dedicated build supervisor."""

import os
from dataclasses import dataclass

from app.core.process_subreaper import (
    activate_supervisor_subreaper,
)
from app.core.process_supervisor_completion import (
    await_supervisor_children,
    SupervisorCompletion,
)


class SupervisorError(RuntimeError):
    """Supervisor lifecycle could not be completed."""


@dataclass(frozen=True)
class SupervisorResult:
    returncode: int
    reaped_children: tuple
    no_children_remaining: bool


def supervise_build(
    *,
    supervisor_pid,
    execute,
    completion_timeout=5.0,
):
    """Execute one build inside a dedicated supervisor.

    The caller must provide an isolated process with
    exclusive ownership of its child processes.

    The execute callback must collect the main child
    before returning its exit code.
    """
    if (
        type(supervisor_pid) is not int
        or supervisor_pid <= 0
        or supervisor_pid != os.getpid()
    ):
        raise SupervisorError(
            "Supervisor identity mismatch."
        )

    if not callable(execute):
        raise TypeError("Invalid build callback.")

    import math

    if (
        isinstance(completion_timeout, bool)
        or not isinstance(completion_timeout, (int, float))
        or not math.isfinite(completion_timeout)
        or completion_timeout <= 0
    ):
        raise ValueError("Invalid completion timeout.")

    if activate_supervisor_subreaper(
        supervisor_pid=supervisor_pid
    ) is not True:
        raise SupervisorError(
            "Subreaper activation not confirmed."
        )

    def collect():
        completion = await_supervisor_children(
            supervisor_pid=supervisor_pid,
            timeout_seconds=completion_timeout,
        )

        if (
            not isinstance(completion, SupervisorCompletion)
            or completion.no_children_remaining is not True
        ):
            raise SupervisorError(
                "Child completion not confirmed."
            )

        return completion

    try:
        returncode = execute()

        if (
            type(returncode) is not int
            or not -64 <= returncode <= 255
        ):
            raise SupervisorError(
                "Invalid main child exit code."
            )

    except BaseException as original:
        try:
            collect()
        except BaseException as cleanup:
            original.add_note(
                f"Supervisor cleanup failed: {cleanup}"
            )

        raise

    completion = collect()

    return SupervisorResult(
        returncode=returncode,
        reaped_children=completion.reaped_children,
        no_children_remaining=True,
    )
