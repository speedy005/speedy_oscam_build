
"""Passive offline diagnostics without runtime initialization."""

import os

from app.core.instance_lock import (
    runtime_instance_lock,
    InstanceBusyError,
    InstanceLockError,
)
from app.core.runtime_layout import validate_runtime_layout
from app.core.runtime_state import (
    ACTIVE,
    CLEAN,
    RuntimeRecoveryRequired,
    _open_root,
    _read_state,
)
from app.core.process_recovery import inspect_process_recovery
from app.core.process_containment_capabilities import (
    inspect_containment_capabilities,
)


def inspect_offline_diagnostics(configuration):
    """Inspect existing evidence without creating runtime files."""

    result = {
        "version": 1,
        "mode": "offline",
        "read_only": True,
        "recovery_allowed": False,
        "startup_authorized": False,
        "status": "unavailable",
        "reason": "inspection_unavailable",
        "instance_lock": "unknown",
        "runtime_state": "unknown",
        "journal": {
            "status": "not_inspected",
            "entries": None,
            "invalid_entries": None,
        },
    }

    capabilities = inspect_containment_capabilities()

    result["containment"] = {
        "status": capabilities.status,
        "directory_writable": capabilities.directory_writable,
        "processes_writable": capabilities.processes_writable,
        "kill_writable": capabilities.kill_writable,
        "events_readable": capabilities.events_readable,
        "containment_verified": False,
    }

    try:
        validate_runtime_layout(configuration)

        with runtime_instance_lock(
            configuration.DATA_DIR,
            create=False,
        ) as root:

            result["instance_lock"] = "acquired"

            descriptor = _open_root(root)

            try:
                state = _read_state(descriptor)
            finally:
                os.close(descriptor)

            result["runtime_state"] = {
                None: "missing",
                ACTIVE: "active",
                CLEAN: "clean",
            }[state]

            report = inspect_process_recovery(root)

            result["journal"] = {
                "status": report.status,
                "entries": len(report.entries),
                "invalid_entries": len(report.invalid_names),
            }

            clear = (
                report.status == "no_evidence"
                and not report.entries
                and not report.invalid_names
                and report.recovery_allowed is False
            )

            if state == ACTIVE:
                result["status"] = "recovery_required"
                result["reason"] = "unclean_runtime_shutdown"

            elif not clear:
                result["status"] = "recovery_required"
                result["reason"] = "persistent_process_evidence"

            else:
                result["status"] = "ready"
                result["reason"] = (
                    "clean_shutdown"
                    if state == CLEAN
                    else "no_previous_runtime_state"
                )

        result["instance_lock"] = "released"

    except InstanceBusyError:
        result["status"] = "busy"
        result["reason"] = "instance_lock_held"
        result["instance_lock"] = "held"

    except FileNotFoundError:
        result["status"] = "unavailable"
        result["reason"] = "required_runtime_evidence_missing"
        result["instance_lock"] = "unavailable"

    except (
        InstanceLockError,
        RuntimeRecoveryRequired,
        OSError,
    ):
        result["status"] = "unavailable"
        result["reason"] = "runtime_inspection_failed"
        result["instance_lock"] = "unavailable"

    return result
