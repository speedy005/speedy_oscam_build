
"""Read-only diagnostics for the protected build runtime."""

from app.core.process_recovery import inspect_process_recovery


def inspect_runtime_status(runtime):
    """Return a sanitized diagnostic snapshot.

    Requires a bound managed runtime. Never clears evidence,
    modifies journals or authorizes process signalling.
    """

    runner = runtime.runner

    with runner._lock:
        tasks = runtime.tasks.snapshot()

        reserved = {
            item for item in tasks.reserved
            if not item.startswith("request:")
        }

        active = {
            item for item in tasks.active
            if not item.startswith("request:")
        }

        processes = (
            set(runner._starting)
            | set(runner._processes)
            | set(runner._supervisors)
            | set(runner._handles)
        )

        failures = (
            set(runner._signal_failures)
            | set(runner._unresolved_children)
        )

        release_ready = set(
            runner._session_release_ready
        )

        report = inspect_process_recovery(
            runner._process_root
        )

        journal_ids = {
            entry.build_id for entry in report.entries
        }

        expected_ids = processes | release_ready

        invalid = (
            report.status not in {
                "no_evidence",
                "unresolved",
                "children_reaped",
            }
            or bool(report.invalid_names)
            or report.recovery_allowed is not False
            or any(
                entry.status not in {
                    "reserved_pending",
                    "registered_pending",
                    "child_reaped",
                }
                for entry in report.entries
            )
            or bool(journal_ids - expected_ids)
            or bool(release_ready - journal_ids)
            or (
                report.status == "no_evidence"
                and bool(report.entries)
            )
            or (
                report.status != "no_evidence"
                and not report.entries
            )
        )

        recovery_required = bool(failures) or invalid

        shutting_down = (
            runner._shutting_down
            or not tasks.accepting
        )

        busy = bool(
            reserved
            or active
            or processes
            or release_ready
        )

        if recovery_required:
            status = "recovery_required"
        elif shutting_down:
            status = "shutting_down"
        elif busy:
            status = "busy"
        else:
            status = "ready"

        return {
            "version": 1,
            "status": status,
            "recovery_required": recovery_required,
            "accepting_tasks": (
                tasks.accepting and not shutting_down
            ),
            "build_available": status == "ready",
            "read_only": True,
            "recovery_allowed": False,
            "tasks": {
                "reserved": len(reserved),
                "active": len(active),
                "processes": len(processes),
                "pending_archive": len(release_ready),
            },
            "journal": {
                "status": report.status,
                "entries": len(report.entries),
                "invalid_entries": len(
                    report.invalid_names
                ),
            },
            "supervision": {
                "unresolved_failures": len(failures),
            },
        }
