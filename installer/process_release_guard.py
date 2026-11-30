"""Read-only installer process release prerequisites.

This module grants no production authorization.
It does not start processes or remove persistent evidence.
"""

from installer.process_transaction_binding import (
    verify_installer_process_journal,
)

from installer.process_completion_guard import (
    verify_installer_process_completion,
)


class InstallerProcessReleaseError(RuntimeError):
    """Installer process release prerequisites unavailable."""


def verify_installer_release_prerequisites(
    preparation,
    capability,
    reservation,
    persisted,
):
    """Verify the original journal and successful process completion."""

    root, owner = verify_installer_process_journal(
        preparation,
        capability,
        reservation,
    )

    completion = verify_installer_process_completion(
        root,
        reservation,
        persisted,
    )

    checked_root, checked_owner = (
        verify_installer_process_journal(
            preparation,
            capability,
            reservation,
        )
    )

    if checked_root != root or checked_owner is not owner:
        raise InstallerProcessReleaseError(
            "Installer release ownership changed."
        )

    checked_completion = verify_installer_process_completion(
        root,
        reservation,
        persisted,
    )

    if checked_completion != completion:
        raise InstallerProcessReleaseError(
            "Installer release completion changed."
        )

    final_root, final_owner = (
        verify_installer_process_journal(
            preparation,
            capability,
            reservation,
        )
    )

    if final_root != root or final_owner is not owner:
        raise InstallerProcessReleaseError(
            "Installer release ownership changed."
        )

    return completion


def verify_exclusive_installer_completion(
    preparation,
    capability,
    reservation,
    persisted,
):
    """Inspect exclusive successful completion evidence.

    Does not authorize execution, publication or journal removal.
    Recovery diagnostics do not replace completion verification.
    """

    from app.core.process_recovery import (
        inspect_process_recovery,
        ProcessRecoveryEntry,
        ProcessRecoveryReport,
    )

    root, owner = verify_installer_process_journal(
        preparation,
        capability,
        reservation,
    )

    completion = verify_installer_release_prerequisites(
        preparation,
        capability,
        reservation,
        persisted,
    )

    if (
        type(completion.pid) is not int
        or completion.pid <= 0
        or type(completion.returncode) is not int
        or completion.returncode != 0
        or completion.status != "child_reaped"
    ):
        raise InstallerProcessReleaseError(
            "Successful installer completion required."
        )

    expected = ProcessRecoveryReport(
        status="children_reaped",
        entries=(
            ProcessRecoveryEntry(
                build_id=reservation.build_id,
                status="child_reaped",
                pid=completion.pid,
                returncode=0,
            ),
        ),
        invalid_names=(),
        recovery_allowed=False,
    )

    for _ in range(2):
        if inspect_process_recovery(root) != expected:
            raise InstallerProcessReleaseError(
                "Exclusive installer completion evidence required."
            )

        checked = verify_installer_release_prerequisites(
            preparation,
            capability,
            reservation,
            persisted,
        )

        if checked != completion:
            raise InstallerProcessReleaseError(
                "Installer completion evidence changed."
            )

        checked_root, checked_owner = (
            verify_installer_process_journal(
                preparation,
                capability,
                reservation,
            )
        )

        if checked_root != root or checked_owner is not owner:
            raise InstallerProcessReleaseError(
                "Installer completion ownership changed."
            )

    return completion
