"""Persist confirmed supervisor completion before publication."""

from dataclasses import dataclass

from app.core.process_completion_record import (
    persist_completion,
    load_completion,
)
from app.core.process_supervisor_finalization import (
    finalize_supervisor,
    FinalizedSupervisor,
)


class SupervisorPersistenceError(RuntimeError):
    """Supervisor completion persistence failed."""


@dataclass(frozen=True)
class PersistedSupervisor:
    finalized: FinalizedSupervisor
    completion: object

    @property
    def publication_allowed(self):
        return (
            self.completion.status == "child_reaped"
            and self.completion.returncode == 0
            and self.completion.descendants_verified is False
            and self.finalized.publication_allowed
        )


def finalize_and_persist_supervisor(
    root, reservation, owner
):
    """Confirm, reap and persist under exclusive wait ownership.

    The caller must own the managed runtime instance lock.
    Journal schema 1 describes the supervisor child only.
    No journal release is performed here.
    """

    with owner._lock:
        if owner.state != "released":
            raise SupervisorPersistenceError(
                "Released supervisor required."
            )

        if owner.registered is None:
            raise SupervisorPersistenceError(
                "Supervisor registration unavailable."
            )

        registration = owner.registered.registration

        if (
            registration.build_id != reservation.build_id
            or registration.token != reservation.token
        ):
            raise SupervisorPersistenceError(
                "Supervisor reservation mismatch."
            )

        try:
            finalized = finalize_supervisor(owner)

            if not isinstance(
                finalized, FinalizedSupervisor
            ):
                raise SupervisorPersistenceError(
                    "Invalid finalized supervisor."
                )

            confirmed = finalized.confirmed_exit
            report = finalized.report

            if (
                owner.state != "completed"
                or owner.process is None
                or confirmed.pid != registration.pid
                or confirmed.pid != owner.process.pid
                or type(confirmed.returncode) is not int
                or confirmed.returncode != 0
                or owner.process.returncode != 0
                or report.supervisor_pid != confirmed.pid
                or report.no_children_remaining is not True
            ):
                raise SupervisorPersistenceError(
                    "Supervisor completion evidence mismatch."
                )

            completion = persist_completion(
                root,
                reservation,
                registration,
                status="child_reaped",
                returncode=confirmed.returncode,
            )

            if (
                completion.build_id != reservation.build_id
                or completion.token != reservation.token
                or completion.pid != registration.pid
                or completion.status != "child_reaped"
                or completion.returncode != 0
                or completion.descendants_verified is not False
            ):
                raise SupervisorPersistenceError(
                    "Persistent completion mismatch."
                )

            if load_completion(
                root, reservation.build_id
            ) != completion:
                raise SupervisorPersistenceError(
                    "Persistent completion verification failed."
                )

            return PersistedSupervisor(
                finalized=finalized,
                completion=completion,
            )

        except BaseException:
            owner._state = "failed"
            raise
