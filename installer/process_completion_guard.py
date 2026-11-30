"""Installer-specific supervisor completion validation.

This module grants no production authorization and never
releases journals, starts processes or changes runtime state.
"""

from pathlib import Path


class InstallerProcessCompletionError(RuntimeError):
    """Installer process completion could not be verified."""


def verify_installer_process_completion(
    runtime_root,
    reservation,
    persisted,
):
    """Validate one successful, durably recorded supervisor.

    The caller must retain the original runtime instance lock.
    This check does not establish ownership of that lock.
    """
    from app.core.process_supervisor_persistence import (
        PersistedSupervisor,
    )
    from app.core.process_reservation import load_reservation
    from app.core.process_completion_record import load_completion
    from app.core.runtime_recovery import inspect_process_recovery

    if (
        not isinstance(runtime_root, Path)
        or not runtime_root.is_absolute()
        or runtime_root == Path("/")
        or runtime_root.resolve() != runtime_root
        or not runtime_root.is_dir()
    ):
        raise InstallerProcessCompletionError(
            "Canonical runtime root required."
        )

    if type(persisted) is not PersistedSupervisor:
        raise InstallerProcessCompletionError(
            "Exact persisted supervisor required."
        )

    try:
        completion = persisted.completion
        finalized = persisted.finalized
        report = finalized.report
        confirmed = finalized.confirmed_exit

        if (
            persisted.publication_allowed is not True
            or report.stop_reason is not None
            or report.no_children_remaining is not True
            or report.reaped_children
            or type(report.returncode) is not int
            or report.returncode != 0
            or type(confirmed.returncode) is not int
            or confirmed.returncode != 0
            or type(completion.returncode) is not int
            or completion.returncode != 0
            or completion.status != "child_reaped"
            or completion.descendants_verified is not False
            or completion.build_id != reservation.build_id
            or completion.token != reservation.token
            or completion.pid != confirmed.pid
            or report.supervisor_pid != confirmed.pid
        ):
            failed_checks = []
            if persisted.publication_allowed is not True:
                failed_checks.append('persisted.publication_allowed is not True')
            if report.stop_reason is not None:
                failed_checks.append('report.stop_reason is not None')
            if report.no_children_remaining is not True:
                failed_checks.append('report.no_children_remaining is not True')
            if report.reaped_children:
                failed_checks.append('report.reaped_children')
            if type(report.returncode) is not int:
                failed_checks.append('type(report.returncode) is not int')
            if report.returncode != 0:
                failed_checks.append('report.returncode != 0')
            if type(confirmed.returncode) is not int:
                failed_checks.append('type(confirmed.returncode) is not int')
            if confirmed.returncode != 0:
                failed_checks.append('confirmed.returncode != 0')
            if type(completion.returncode) is not int:
                failed_checks.append('type(completion.returncode) is not int')
            if completion.returncode != 0:
                failed_checks.append('completion.returncode != 0')
            if completion.status != 'child_reaped':
                failed_checks.append("completion.status != 'child_reaped'")
            if completion.descendants_verified is not False:
                failed_checks.append('completion.descendants_verified is not False')
            if completion.build_id != reservation.build_id:
                failed_checks.append('completion.build_id != reservation.build_id')
            if completion.token != reservation.token:
                failed_checks.append('completion.token != reservation.token')
            if completion.pid != confirmed.pid:
                failed_checks.append('completion.pid != confirmed.pid')
            if report.supervisor_pid != confirmed.pid:
                failed_checks.append('report.supervisor_pid != confirmed.pid')
            raise InstallerProcessCompletionError(
                "Successful installer completion required. "
                + "Failed checks: "
                + "; ".join(failed_checks)
                + f"; report.returncode={report.returncode!r}"
                + f"; confirmed.returncode={confirmed.returncode!r}"
                + f"; completion.returncode={completion.returncode!r}"
            )

        if load_reservation(
            runtime_root, reservation.build_id
        ) != reservation:
            raise InstallerProcessCompletionError(
                "Persistent reservation mismatch."
            )

        if load_completion(
            runtime_root, reservation.build_id
        ) != completion:
            raise InstallerProcessCompletionError(
                "Persistent completion mismatch."
            )

        recovery = inspect_process_recovery(runtime_root)

        if (
            recovery.status != "children_reaped"
            or recovery.invalid_names
            or recovery.recovery_allowed is not False
            or len(recovery.entries) != 1
        ):
            raise InstallerProcessCompletionError(
                "Exclusive completed process evidence required."
            )

        entry = recovery.entries[0]

        if (
            entry.build_id != reservation.build_id
            or entry.status != "child_reaped"
            or type(entry.pid) is not int
            or entry.pid != confirmed.pid
            or type(entry.returncode) is not int
            or entry.returncode != 0
            or entry.descendants_verified is not False
        ):
            raise InstallerProcessCompletionError(
                "Recovery evidence mismatch."
            )

        if load_reservation(
            runtime_root, reservation.build_id
        ) != reservation:
            raise InstallerProcessCompletionError(
                "Reservation changed during verification."
            )

        if load_completion(
            runtime_root, reservation.build_id
        ) != completion:
            raise InstallerProcessCompletionError(
                "Completion changed during verification."
            )

        if inspect_process_recovery(runtime_root) != recovery:
            raise InstallerProcessCompletionError(
                "Recovery evidence changed during verification."
            )

        return completion

    except InstallerProcessCompletionError:
        raise

    except Exception as exc:
        raise InstallerProcessCompletionError(
            "Installer completion verification failed."
        ) from exc
