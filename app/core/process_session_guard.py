"""Fail-closed process admission during a managed session."""

from app.core.process_recovery import inspect_process_recovery


class ProcessSessionError(RuntimeError):
    """Persistent process evidence prevents another launch."""


def require_session_process_clear(root):
    """Require an empty and consistent process journal.

    The caller must hold the runtime instance lock and
    serialize process admission and journal release.
    This function never modifies persistent evidence.
    """
    report = inspect_process_recovery(root)

    if (
        report.status != "no_evidence"
        or report.entries
        or report.invalid_names
        or report.recovery_allowed is not False
    ):
        raise ProcessSessionError(
            "Previous process evidence requires resolution."
        )

    return report
