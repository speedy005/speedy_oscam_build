"""Protected registration before supervisor execution."""

import os
from dataclasses import dataclass

from app.core.process_registration import (
    register_started_process,
)
from app.core.process_identity import ProcessIdentity
from app.core.process_handle import ProcessHandle
from app.core.process_reservation import load_reservation


class SupervisorRegistrationError(RuntimeError):
    """Supervisor registration could not be confirmed."""


@dataclass(frozen=True)
class RegisteredSupervisor:
    registration: object
    identity: ProcessIdentity


def register_supervisor(root, reservation, process):
    """Register a gated, locally owned supervisor.

    The caller must hold the runtime instance lock.
    The start gate must remain closed throughout registration.
    """

    pid = getattr(process, "pid", None)

    if (
        type(pid) is not int
        or pid <= 0
        or pid == os.getpid()
    ):
        raise SupervisorRegistrationError(
            "Invalid supervisor process identity."
        )

    if reservation.owner_pid != os.getpid():
        raise SupervisorRegistrationError(
            "Supervisor reservation owner mismatch."
        )

    current = load_reservation(
        root, reservation.build_id
    )

    if current != reservation:
        raise SupervisorRegistrationError(
            "Supervisor reservation mismatch."
        )

    if getattr(process, "returncode", None) is not None:
        raise SupervisorRegistrationError(
            "Supervisor already terminated."
        )

    registration = register_started_process(
        root,
        reservation,
        pid,
    )

    if (
        registration.pid != pid
        or registration.process_group != pid
        or registration.session_id != pid
    ):
        raise SupervisorRegistrationError(
            "Supervisor session identity mismatch."
        )

    identity = ProcessIdentity(
        pid=registration.pid,
        parent_pid=reservation.owner_pid,
        process_group=registration.process_group,
        session_id=registration.session_id,
        start_ticks=registration.start_ticks,
        state="S",
        boot_id=registration.boot_id,
        pid_namespace=registration.pid_namespace,
    )

    with ProcessHandle(identity) as handle:
        if handle.probe_group() is not True:
            raise SupervisorRegistrationError(
                "Supervisor process group unavailable."
            )

    return RegisteredSupervisor(
        registration=registration,
        identity=identity,
    )
