"""Persistent, gated supervision of post-build UPX verification."""

import os
import uuid

from app.core.process_reservation import reserve_process_start
from app.core.process_supervisor_start import ProtectedSupervisorStart
from app.core.process_supervisor_output import collect_supervisor_output
from app.core.process_supervisor_persistence import (
    finalize_and_persist_supervisor,
)
from app.core.process_supervisor_emergency import (
    collect_emergency_supervisor,
)

from .upx_supervision import UPXCleanupUnresolved


def run_persistent_verification(
    command,
    *,
    process_root,
    workdir,
    directory_fd,
    admission_lock,
    timeout_seconds=15.0,
    abort_requested=None,
):
    """Execute verification under a separate persistent identity.

    The caller owns the runtime instance lock and provides
    the shared process admission lock.

    Journal records are retained. This function never grants
    recovery clearance or removes persistent evidence.
    """

    if abort_requested is not None and not callable(abort_requested):
        raise TypeError("Invalid UPX abort callback.")

    if type(directory_fd) is not int or directory_fd < 3:
        raise ValueError("Invalid UPX directory descriptor.")

    os.fstat(directory_fd)

    if abort_requested is not None and abort_requested():
        raise ValueError("UPX verification cancelled.")

    phase_id = uuid.uuid4().hex
    owner = ProtectedSupervisorStart()
    persisted = None
    reservation_attempted = False

    def request_cancellation():
        if abort_requested is not None and abort_requested():
            owner.request_stop("cancelled")
        return False

    try:
        with admission_lock:
            if abort_requested is not None and abort_requested():
                raise ValueError("UPX verification cancelled.")

            reservation_attempted = True

            reservation = reserve_process_start(
                process_root,
                phase_id,
            )

            owner.prepare(
                process_root,
                reservation,
                command,
                workdir=workdir,
                child_fds=(directory_fd,),
                process_environment={
                    "PATH": "/usr/bin:/bin",
                    "LANG": "C",
                    "LC_ALL": "C",
                },
                timeout_seconds=timeout_seconds,
            )

            owner.release()

        collect_supervisor_output(
            owner,
            lambda line: None,
            abort_requested=request_cancellation,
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
            exc.add_note(f"UPX stop failed: {cleanup}")

        try:
            if (
                owner.process is not None
                and owner.process.returncode is None
            ):
                collect_emergency_supervisor(owner)
        except BaseException as cleanup:
            exc.add_note(f"UPX collection failed: {cleanup}")

        try:
            owner.close()
        except BaseException as cleanup:
            exc.add_note(f"UPX resource cleanup failed: {cleanup}")

        if reservation_attempted:
            raise UPXCleanupUnresolved(
                f"Persistent UPX completion unresolved: {phase_id}"
            ) from exc

        raise

    if persisted is None:
        raise UPXCleanupUnresolved(
            "Persistent UPX completion unavailable."
        )

    if abort_requested is not None and abort_requested():
        raise ValueError("UPX verification cancelled.")

    if not persisted.publication_allowed:
        raise ValueError("Persistent UPX verification failed.")

    return phase_id
