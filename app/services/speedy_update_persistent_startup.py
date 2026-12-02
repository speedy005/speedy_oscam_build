"""Persistent, informational Speedy Update execution."""

import json
import sys
from pathlib import Path

from app.core.process_release import (
    release_completed_process,
)

from app.core.runtime_recovery import (
    require_process_evidence_clear,
)

from app.services.nitro_check_policy import (
    NitroCheckPolicy,
)

from app.services.speedy_update_supervision import (
    UpdateCleanupUnresolved,
    run_supervised_update,
)


def persistent_worker_command(policy):
    if type(policy) is not NitroCheckPolicy:
        raise ValueError("Invalid update policy")

    if policy.update_check_enabled is not True:
        raise ValueError("Update check disabled")

    return (
        sys.executable,
        "-E",
        "-s",
        "-B",
        "-m",
        "app.services.speedy_update_worker",
        "@speedy-supervisor-parent",
        "1",
        str(policy.url_check_timeout),
        "1" if policy.native_dvbcsa_enabled else "0",
    )


def validate_update_result(payload):
    if type(payload) is not dict:
        return False

    if payload.get("service") != "Speedy Update":
        return False

    status = payload.get("status")

    if (
        type(status) is not str
        or not status
        or len(status) > 128
    ):
        return False

    if type(payload.get("update_available")) is not bool:
        return False

    if payload.get("installation_authorized") is not False:
        return False

    if payload.get("metadata_authenticated") is not False:
        return False

    if payload.get("read_only") is not True:
        return False

    return True


def run_persistent_startup_check(
    policy,
    *,
    process_root,
    workdir,
    admission_lock,
    abort_requested=None,
    timeout_seconds=20.0,
):
    """Run one read-only check and release verified evidence."""

    if type(policy) is not NitroCheckPolicy:
        raise ValueError("Invalid update policy")

    if (
        abort_requested is not None
        and not callable(abort_requested)
    ):
        raise ValueError("Invalid cancellation callback")

    if policy.update_check_enabled is not True:
        return None

    if abort_requested is not None and abort_requested():
        return None

    command = persistent_worker_command(policy)

    # Startup owns admission for this short phase.
    # Do not bypass an existing recovery restriction.
    with admission_lock:
        require_process_evidence_clear(process_root)

        if abort_requested is not None and abort_requested():
            return None

        result = run_supervised_update(
            command,
            process_root=process_root,
            workdir=Path(workdir),
            admission_lock=admission_lock,
            timeout_seconds=timeout_seconds,
            abort_requested=abort_requested,
        )

        # A returned phase must still pass the original
        # persistent completion and release requirements.
        try:
            release_completed_process(
                process_root,
                result.phase_id,
            )

            require_process_evidence_clear(process_root)

        except Exception as exc:
            raise UpdateCleanupUnresolved(
                "Update journal release unresolved: "
                + result.phase_id
            ) from exc

    if not result.successful:
        return None

    if result.cancelled or result.output_exceeded:
        return None

    if abort_requested is not None and abort_requested():
        return None

    try:
        payload = json.loads(result.output)
    except (ValueError, TypeError):
        return None

    if not validate_update_result(payload):
        return None

    return payload
