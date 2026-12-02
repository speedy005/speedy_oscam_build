"""Persistent supervision for read-only update checks.

The caller owns the runtime instance lock and supplies
the shared process admission lock.

This module does not authorize installation or recovery.
"""

import uuid

from app.core.nitro_url_fd_policy import (
    validate_url_fd_request,
    worker_prefix,
)

from dataclasses import dataclass

from app.core.process_reservation import (
    reserve_process_start,
)

from app.core.process_supervisor_start import (
    ProtectedSupervisorStart,
)

from app.core.process_supervisor_output import (
    collect_supervisor_output,
)

from app.core.process_supervisor_persistence import (
    finalize_and_persist_supervisor,
)

from app.services.build_engine.upx_persistent_supervision import (
    collect_emergency_supervisor,
)


class UpdateCleanupUnresolved(RuntimeError):
    """Persistent update process completion is uncertain."""


@dataclass(frozen=True, slots=True)
class SupervisedUpdateResult:
    phase_id: str
    output: str
    successful: bool
    cancelled: bool
    output_exceeded: bool


def run_supervised_update(
    command,
    *,
    process_root,
    workdir,
    admission_lock,
    timeout_seconds=20.0,
    abort_requested=None,
    max_output_bytes=16384,
    child_fds=(),
):
    """Run a bounded command and retain its persistent evidence."""

    if abort_requested is not None and not callable(
        abort_requested
    ):
        raise TypeError("Invalid update abort callback")

    if (
        type(max_output_bytes) is not int
        or not 1 <= max_output_bytes <= 16384
    ):
        raise ValueError("Invalid update output limit")

    if (
        type(timeout_seconds) not in (int, float)
        or not 0 < timeout_seconds <= 20.0
    ):
        raise ValueError("Invalid update timeout")

    if not isinstance(command, (list, tuple)) or not command:
        raise ValueError("Invalid update command")

    if any(
        type(item) is not str
        or not item
        or "\x00" in item
        for item in command
    ):
        raise ValueError("Invalid update command argument")

    # Validate dedicated descriptor admission before
    # creating any persistent process reservation.
    if type(child_fds) is not tuple:
        raise ValueError("Invalid update child descriptors")

    dedicated_url = validate_url_fd_request(
        command, child_fds
    )

    if child_fds and not dedicated_url:
        raise ValueError(
            "Unexpected update child descriptors"
        )

    if (
        tuple(command[:6]) == worker_prefix()
        and not dedicated_url
    ):
        raise ValueError(
            "Protected URL descriptor required"
        )

    if dedicated_url and int(command[9]) != timeout_seconds:
        raise ValueError(
            "URL worker and supervisor timeout mismatch"
        )

    def cancelled():
        return (
            abort_requested is not None
            and abort_requested()
        )

    if cancelled():
        raise ValueError("Update check cancelled")

    phase_id = uuid.uuid4().hex
    owner = ProtectedSupervisorStart()

    reservation_attempted = False
    persisted = None

    chunks = []
    output_size = 0
    output_exceeded = False
    stop_requested = False

    def append_output(chunk):
        nonlocal output_size, output_exceeded

        if type(chunk) is not bytes:
            raise ValueError("Invalid update output")

        size = len(chunk)

        if output_size + size > max_output_bytes:
            output_exceeded = True
            return

        if not output_exceeded:
            chunks.append(chunk)
            output_size += size

    def request_cancellation():
        nonlocal stop_requested

        if (
            not stop_requested
            and (cancelled() or output_exceeded)
        ):
            owner.request_stop("cancelled")
            stop_requested = True

        # The supervisor retains termination ownership.
        return False

    try:
        with admission_lock:
            if cancelled():
                raise ValueError("Update check cancelled")

            reservation_attempted = True

            reservation = reserve_process_start(
                process_root,
                phase_id,
            )

            owner.prepare(
                process_root,
                reservation,
                tuple(command),
                workdir=workdir,
                child_fds=child_fds,
                process_environment={
                    "PATH": "/usr/bin:/bin",
                    "LANG": "C",
                    "LC_ALL": "C",
                },
                timeout_seconds=timeout_seconds,
                grace_seconds=0.5,
                cleanup_seconds=2.0,
            )

            owner.release()

        collect_supervisor_output(
            owner,
            append_output,
            abort_requested=request_cancellation,
            raw_output=True,
        )

        with admission_lock:
            persisted = finalize_and_persist_supervisor(
                process_root,
                reservation,
                owner,
            )

            owner.close()

    except BaseException as exc:
        try:
            if owner.state == "released":
                owner.request_stop("shutdown")

            elif owner.state == "registered":
                owner.abort()

        except BaseException as cleanup:
            exc.add_note(
                f"Update stop failed: {cleanup}"
            )

        try:
            if (
                owner.process is not None
                and owner.process.returncode is None
            ):
                collect_emergency_supervisor(owner)

        except BaseException as cleanup:
            exc.add_note(
                f"Update collection failed: {cleanup}"
            )

        try:
            owner.close()

        except BaseException as cleanup:
            exc.add_note(
                f"Update resource cleanup failed: {cleanup}"
            )

        if reservation_attempted:
            raise UpdateCleanupUnresolved(
                f"Persistent update completion unresolved: "
                f"{phase_id}"
            ) from exc

        raise

    if persisted is None:
        raise UpdateCleanupUnresolved(
            "Persistent update completion unavailable"
        )

    was_cancelled = bool(cancelled())

    encoding_valid = True

    try:
        output = b"".join(chunks).decode(
            "utf-8", errors="strict"
        )

    except UnicodeDecodeError:
        output = ""
        encoding_valid = False

    successful = (
        persisted.publication_allowed is True
        and not was_cancelled
        and not output_exceeded
        and encoding_valid
    )

    return SupervisedUpdateResult(
        phase_id=phase_id,
        output=output,
        successful=successful,
        cancelled=was_cancelled,
        output_exceeded=output_exceeded,
    )
