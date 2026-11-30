"""Collect supervisor output without signalling or reaping."""

import os

from app.core.process_output import (
    collect_process_output,
    ProcessOutputError,
)


def supervisor_exited(process):
    """Observe supervisor termination without consuming evidence."""

    if (
        type(process.pid) is not int
        or process.pid <= 0
        or process.pid == os.getpid()
    ):
        raise ProcessOutputError(
            "Invalid supervisor process identity."
        )

    if process.returncode is not None:
        raise ProcessOutputError(
            "Supervisor already reaped."
        )

    result = os.waitid(
        os.P_PID,
        process.pid,
        os.WEXITED | os.WNOHANG | os.WNOWAIT,
    )

    if result is None:
        return False

    if result.si_pid != process.pid:
        raise ProcessOutputError(
            "Supervisor exit identity mismatch."
        )

    return True


def collect_supervisor_output(
    owner,
    append_output,
    *,
    abort_requested=None,
    drain_seconds=2.0,
    raw_output=False,
):
    """Drain output while preserving exclusive wait ownership."""

    if type(raw_output) is not bool:
        raise ValueError("Invalid raw output mode.")

    with owner._lock:
        if owner.state != "released":
            raise ProcessOutputError(
                "Released supervisor required."
            )

        process = owner.process

        if (
            process is None
            or owner.registered is None
            or owner.handle is None
            or owner.handle.closed
        ):
            raise ProcessOutputError(
                "Supervisor resources unavailable."
            )

        if (
            process.pid
            != owner.registered.registration.pid
            or process.pid
            != owner.registered.identity.pid
        ):
            raise ProcessOutputError(
                "Supervisor identity mismatch."
            )

        if process.returncode is not None:
            raise ProcessOutputError(
                "Supervisor already reaped."
            )

    # Do not hold the owner lock while draining output.
    # Cancellation must remain available from another thread.

    def observe_exit():
        with owner._lock:
            if (
                owner.state != "released"
                or owner.process is not process
                or owner.handle is None
                or owner.handle.closed
            ):
                raise ProcessOutputError(
                    "Supervisor ownership changed."
                )

            return supervisor_exited(process)

    def on_exit():
        # The supervisor owns descendant termination.
        # Never send a process-group signal here.
        return None

    collect_process_output(
        process,
        append_output,
        observe_exit,
        on_exit,
        abort_requested=abort_requested,
        drain_seconds=drain_seconds,
        **({"raw_output": True} if raw_output else {}),
    )

    if not observe_exit():
        raise ProcessOutputError(
            "Supervisor termination not observed."
        )
