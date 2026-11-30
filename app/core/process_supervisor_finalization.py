"""Confirm supervisor termination before accepting its report."""

import os
from dataclasses import dataclass

from app.core.process_exit_evidence import (
    observe_child_exit,
    reap_observed_child,
    confirm_reaped_child,
)
from app.core.process_supervisor_report_v2 import (
    ControlledSupervisorReport,
)


class SupervisorFinalizationError(RuntimeError):
    """Supervisor completion could not be confirmed."""


@dataclass(frozen=True)
class FinalizedSupervisor:
    confirmed_exit: object
    report: ControlledSupervisorReport

    @property
    def publication_allowed(self):
        return (
            self.confirmed_exit.returncode == 0
            and self.report.publication_allowed
        )


def finalize_supervisor(owner):
    """Reap exactly one registered supervisor.

    The caller must exclusively own the child wait operation.
    No concurrent poll, wait or communicate is permitted.
    """

    with owner._lock:
        if owner.state != "released":
            raise SupervisorFinalizationError(
                "Released supervisor required."
            )

        process = owner.process

        if (
            process is None
            or owner.registered is None
            or owner.handle is None
            or owner.handle.closed
        ):
            raise SupervisorFinalizationError(
                "Registered supervisor resources unavailable."
            )

        registration = owner.registered.registration

        if (
            type(process.pid) is not int
            or process.pid <= 0
            or process.pid != registration.pid
            or process.pid != owner.registered.identity.pid
        ):
            raise SupervisorFinalizationError(
                "Supervisor identity mismatch."
            )

        if process.returncode is not None:
            raise SupervisorFinalizationError(
                "Supervisor already reaped."
            )

        try:
            observed = os.waitid(
                os.P_PID,
                process.pid,
                os.WEXITED | os.WNOHANG | os.WNOWAIT,
            )

            if observed is None:
                raise SupervisorFinalizationError(
                    "Supervisor is still running."
                )

            if observed.si_pid != process.pid:
                raise SupervisorFinalizationError(
                    "Unexpected supervisor exit identity."
                )

            evidence = observe_child_exit(process.pid)

            if evidence.pid != registration.pid:
                raise SupervisorFinalizationError(
                    "Supervisor exit evidence mismatch."
                )

            reaped = reap_observed_child(evidence)

            process.returncode = reaped.returncode

            confirmed = confirm_reaped_child(
                evidence,
                pid=process.pid,
                wait_returncode=reaped.returncode,
                process_returncode=process.returncode,
            )

            if (
                confirmed.pid != registration.pid
                or confirmed.returncode != 0
            ):
                raise SupervisorFinalizationError(
                    "Supervisor did not complete successfully."
                )

            report = owner.receive_report()

            if (
                not isinstance(
                    report, ControlledSupervisorReport
                )
                or report.supervisor_pid != confirmed.pid
                or report.no_children_remaining is not True
            ):
                raise SupervisorFinalizationError(
                    "Supervisor completion report mismatch."
                )

            return FinalizedSupervisor(
                confirmed_exit=confirmed,
                report=report,
            )

        except BaseException:
            owner._state = "failed"
            raise
