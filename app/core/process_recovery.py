"""Read-only persistent process recovery diagnostics.

Callers must hold the runtime instance lock.
No result authorizes signalling or recovery clearance.
"""

import os
import re
from dataclasses import dataclass

from app.core.process_reservation import (
    open_root,
    read_record_at,
    ProcessReservationError,
)
from app.core.process_registration import (
    read_registration_at,
    ProcessRegistrationError,
)
from app.core.process_completion_record import (
    read_completion_at,
    CompletionRecordError,
)


PATTERN = re.compile(
    r"\.speedy-process-([0-9a-f]{32})"
    r"(?:\.(registered|completed))?\.json"
)

MAX_DIRECTORY_ENTRIES = 100000
MAX_BUILD_RECORDS = 10000


@dataclass(frozen=True)
class ProcessRecoveryEntry:
    build_id: str
    status: str
    pid: int | None = None
    returncode: int | None = None
    descendants_verified: bool = False


@dataclass(frozen=True)
class ProcessRecoveryReport:
    status: str
    entries: tuple[ProcessRecoveryEntry, ...] = ()
    invalid_names: tuple[str, ...] = ()
    recovery_allowed: bool = False


def _inspect_build(directory, build_id, names):
    try:
        reservation = read_record_at(
            directory, build_id
        )

        if reservation is None:
            return ProcessRecoveryEntry(
                build_id, "orphan_evidence"
            )

        registration = read_registration_at(
            directory, reservation
        )

        completion = read_completion_at(
            directory, reservation, registration
        )

        observed = {None}

        if registration is not None:
            observed.add("registered")

        if completion is not None:
            observed.add("completed")

        if observed != names:
            return ProcessRecoveryEntry(
                build_id, "inconsistent_evidence"
            )

        pid = (
            registration.pid
            if registration is not None else None
        )

        if completion is not None:
            return ProcessRecoveryEntry(
                build_id=build_id,
                status=completion.status,
                pid=pid,
                returncode=completion.returncode,
            )

        if registration is not None:
            return ProcessRecoveryEntry(
                build_id, "registered_pending", pid
            )

        return ProcessRecoveryEntry(
            build_id, "reserved_pending"
        )

    except (
        OSError,
        ValueError,
        TypeError,
        RecursionError,
        ProcessReservationError,
        ProcessRegistrationError,
        CompletionRecordError,
    ):
        return ProcessRecoveryEntry(
            build_id, "invalid_evidence"
        )


def _scan_names(directory):
    builds = {}
    invalid = []

    with os.scandir(directory) as entries:
        for count, entry in enumerate(entries, 1):
            if count > MAX_DIRECTORY_ENTRIES:
                raise ValueError("Directory scan limit exceeded.")

            name = entry.name

            if not name.startswith(".speedy-process-"):
                continue

            match = PATTERN.fullmatch(name)

            if match is None:
                invalid.append(name)
                continue

            build_id, kind = match.groups()
            builds.setdefault(build_id, set()).add(kind)

            if len(builds) > MAX_BUILD_RECORDS:
                raise ValueError("Build record limit exceeded.")

    return builds, tuple(sorted(invalid))


def inspect_process_recovery(root):
    """Inspect persistent evidence without modifying files."""

    try:
        directory = open_root(root)

        try:
            builds, invalid = _scan_names(directory)

            entries = tuple(
                _inspect_build(
                    directory, build_id, builds[build_id]
                )
                for build_id in sorted(builds)
            )

            if _scan_names(directory) != (builds, invalid):
                return ProcessRecoveryReport(
                    "inspection_incomplete",
                    entries,
                    invalid,
                )

        finally:
            os.close(directory)

    except (OSError, ValueError):
        return ProcessRecoveryReport(
            "inspection_unavailable"
        )

    if invalid or any(
        entry.status in (
            "invalid_evidence",
            "orphan_evidence",
            "inconsistent_evidence",
        )
        for entry in entries
    ):
        status = "invalid_evidence"

    elif any(
        entry.status != "child_reaped"
        for entry in entries
    ):
        status = "unresolved"

    elif entries:
        status = "children_reaped"

    else:
        status = "no_evidence"

    return ProcessRecoveryReport(
        status=status,
        entries=entries,
        invalid_names=invalid,
        recovery_allowed=False,
    )
