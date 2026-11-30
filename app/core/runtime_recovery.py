"""Read-only diagnostics for standalone runtime recovery."""

import os
from dataclasses import dataclass

from app.core.instance_lock import (
    runtime_instance_lock,
    InstanceBusyError,
    InstanceLockError,
)
from app.core.process_recovery import (
    inspect_process_recovery,
)
from app.core.runtime_state import (
    ACTIVE,
    CLEAN,
    RuntimeRecoveryRequired,
    _open_root,
    _read_state,
)


@dataclass(frozen=True)
class RuntimeRecoveryStatus:
    status: str
    startup_allowed: bool
    recovery_required: bool
    reason: str


def require_process_evidence_clear(root):
    """Require an empty process journal under the instance lock.

    Child completion is not proof of descendant termination.
    Never clear, delete or signal processes during this check.
    """

    report = inspect_process_recovery(root)

    if (
        report.status != "no_evidence"
        or report.entries
        or report.invalid_names
    ):
        raise RuntimeRecoveryRequired(
            "Persistent process recovery required: "
            + report.status
        )

    return report


def inspect_runtime_recovery(root):
    """Inspect runtime state without starting build services."""

    try:
        with runtime_instance_lock(root) as directory:
            descriptor = _open_root(directory)

            try:
                from app.core.restore_guard import (
                    require_restore_clear,
                    RestoreRecoveryRequired,
                )
                from app.core.update_guard import (
                    require_update_clear,
                    UpdateRecoveryRequired,
                )

                try:
                    require_restore_clear(descriptor)
                except RestoreRecoveryRequired:
                    return RuntimeRecoveryStatus(
                        status="recovery_required",
                        startup_allowed=False,
                        recovery_required=True,
                        reason="interrupted_restore",
                    )

                try:
                    require_update_clear(descriptor)
                except UpdateRecoveryRequired:
                    return RuntimeRecoveryStatus(
                        status="recovery_required",
                        startup_allowed=False,
                        recovery_required=True,
                        reason="interrupted_update",
                    )

                state = _read_state(descriptor)
            finally:
                os.close(descriptor)

            if state == ACTIVE:
                return RuntimeRecoveryStatus(
                    status="recovery_required",
                    startup_allowed=False,
                    recovery_required=True,
                    reason="unclean_runtime_shutdown",
                )

            if state is None or state == CLEAN:
                try:
                    require_process_evidence_clear(directory)
                except RuntimeRecoveryRequired:
                    return RuntimeRecoveryStatus(
                        status="recovery_required",
                        startup_allowed=False,
                        recovery_required=True,
                        reason="persistent_process_evidence",
                    )

                return RuntimeRecoveryStatus(
                    status="ready",
                    startup_allowed=True,
                    recovery_required=False,
                    reason=(
                        "first_start"
                        if state is None
                        else "clean_shutdown"
                    ),
                )

            return RuntimeRecoveryStatus(
                status="unavailable",
                startup_allowed=False,
                recovery_required=True,
                reason="invalid_runtime_state",
            )

    except InstanceBusyError:
        return RuntimeRecoveryStatus(
            status="busy",
            startup_allowed=False,
            recovery_required=False,
            reason="instance_lock_held",
        )

    except (
        InstanceLockError,
        RuntimeRecoveryRequired,
        OSError,
    ):
        return RuntimeRecoveryStatus(
            status="unavailable",
            startup_allowed=False,
            recovery_required=True,
            reason="runtime_state_unavailable",
        )
