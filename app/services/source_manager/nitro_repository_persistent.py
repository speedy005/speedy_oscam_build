"""Internal persistent repository execution.

The caller must own the managed runtime instance lock.
This module does not authorize repository operations.
"""

import uuid

from dataclasses import dataclass
from pathlib import Path

from app.core.nitro_repository_fd_policy import (
    build_repository_fd_command,
    MAX_REPOSITORY_TIMEOUT_SECONDS,
)

from app.core.process_reservation import (
    reserve_process_start,
)

from app.core.process_release import (
    release_completed_process,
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

from app.core.runtime_recovery import (
    require_process_evidence_clear,
)

from app.services.speedy_update_supervision import (
    collect_emergency_supervisor,
)

from app.services.source_manager.nitro_repository_command_fd import (
    create_repository_command_fd,
)

from app.services.source_manager.nitro_repository_output import (
    MAX_WIRE_BYTES,
    RepositoryOutputError,
    decode_repository_result,
)

import os


class RepositoryCleanupUnresolved(RuntimeError):
    """Persistent repository cleanup cannot be confirmed."""


@dataclass(frozen=True, slots=True)
class PersistentRepositoryResult:
    phase_id: str | None
    payload: bytes
    successful: bool
    cancelled: bool
    output_exceeded: bool


def run_persistent_repository(
    command,
    *,
    process_root,
    workdir,
    admission_lock,
    timeout_seconds,
    abort_requested=None,
):
    """Execute one internal repository command.

    Successful transport is not equivalent to a successful
    Git or SVN command. The original repository return code
    remains part of the bounded result payload.
    """

    if (
        type(timeout_seconds) is not int
        or not 1 <= timeout_seconds
        <= MAX_REPOSITORY_TIMEOUT_SECONDS
    ):
        raise ValueError("Invalid repository timeout")

    if (
        abort_requested is not None
        and not callable(abort_requested)
    ):
        raise TypeError("Invalid repository cancellation callback")

    if type(command) not in (tuple, list):
        raise ValueError("Invalid repository command")

    command = tuple(command)

    workdir = Path(workdir)

    if not workdir.is_absolute() or not workdir.is_dir():
        raise ValueError("Invalid repository working directory")

    def cancelled():
        return (
            abort_requested is not None
            and bool(abort_requested())
        )

    def cancelled_result():
        return PersistentRepositoryResult(
            phase_id=None,
            payload=b"",
            successful=False,
            cancelled=True,
            output_exceeded=False,
        )

    if cancelled():
        return cancelled_result()

    fd = create_repository_command_fd(command)

    try:
        protected_command = build_repository_fd_command(
            fd, timeout_seconds
        )

        with admission_lock:
            require_process_evidence_clear(process_root)

            if cancelled():
                return cancelled_result()

            phase_id = uuid.uuid4().hex

            owner = ProtectedSupervisorStart()

            reservation_attempted = False
            persisted = None

            chunks = []
            output_size = 0
            output_exceeded = False
            stop_requested = False
            cancellation_seen = False

            def append_output(chunk):
                nonlocal output_size
                nonlocal output_exceeded

                if type(chunk) is not bytes:
                    raise ValueError(
                        "Invalid repository output"
                    )

                if (
                    output_size + len(chunk)
                    > MAX_WIRE_BYTES
                ):
                    output_exceeded = True
                    chunks.clear()
                    return

                if not output_exceeded:
                    chunks.append(chunk)
                    output_size += len(chunk)

            def request_cancellation():
                nonlocal stop_requested
                nonlocal cancellation_seen

                if cancelled():
                    cancellation_seen = True

                if (
                    not stop_requested
                    and (
                        cancellation_seen
                        or output_exceeded
                    )
                ):
                    owner.request_stop("cancelled")
                    stop_requested = True

                # Never transfer process termination
                # ownership to the output collector.
                return False

            try:
                reservation_attempted = True

                reservation = reserve_process_start(
                    process_root,
                    phase_id,
                )

                owner.prepare(
                    process_root,
                    reservation,
                    protected_command,
                    workdir=workdir,
                    child_fds=(fd,),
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

                persisted = finalize_and_persist_supervisor(
                    process_root,
                    reservation,
                    owner,
                )

                expected_records = (
                    reservation,
                    owner.registered.registration,
                    persisted.completion,
                )

                owner.close()

                release_completed_process(
                    process_root,
                    phase_id,
                    expected_records=expected_records,
                )

                require_process_evidence_clear(
                    process_root
                )

            except BaseException as exc:
                try:
                    if owner.state == "released":
                        owner.request_stop("shutdown")
                    elif owner.state == "registered":
                        owner.abort()

                except BaseException as cleanup:
                    exc.add_note(
                        "Repository stop failed: "
                        + type(cleanup).__name__
                    )

                try:
                    if (
                        owner.process is not None
                        and owner.process.returncode is None
                    ):
                        collect_emergency_supervisor(owner)

                except BaseException as cleanup:
                    exc.add_note(
                        "Repository collection failed: "
                        + type(cleanup).__name__
                    )

                try:
                    owner.close()

                except BaseException as cleanup:
                    exc.add_note(
                        "Repository resource cleanup failed: "
                        + type(cleanup).__name__
                    )

                if reservation_attempted:
                    raise RepositoryCleanupUnresolved(
                        "Persistent repository completion "
                        "unresolved: " + phase_id
                    ) from exc

                raise

            if persisted is None:
                raise RepositoryCleanupUnresolved(
                    "Repository completion unavailable"
                )

            was_cancelled = (
                cancellation_seen or cancelled()
            )

            successful = (
                persisted.publication_allowed is True
                and not was_cancelled
                and not output_exceeded
                and output_size > 0
            )

            payload = (
                b"".join(chunks)
                if successful else b""
            )

            if successful:
                try:
                    decode_repository_result(
                        payload,
                        command,
                    )
                except RepositoryOutputError:
                    successful = False
                    payload = b""

            return PersistentRepositoryResult(
                phase_id=phase_id,
                payload=payload,
                successful=successful,
                cancelled=was_cancelled,
                output_exceeded=output_exceeded,
            )

    finally:
        os.close(fd)
