"""Conservative read-only build session diagnostics."""

import os
from pathlib import Path
from dataclasses import dataclass

from app.core.process_identity import (
    ProcessIdentity,
    ProcessIdentityError,
    read_process_identity,
    same_process,
    same_session,
)

from app.core.process_registration import (
    validate_registration,
)


@dataclass(frozen=True)
class ProcessSessionStatus:
    status: str
    active_pids: tuple[int, ...] = ()
    terminated_pids: tuple[int, ...] = ()
    unreadable_pids: tuple[int, ...] = ()
    recovery_allowed: bool = False


def inspect_process_session(
    reservation,
    registration,
    proc_root="/proc",
):
    """Inspect visible processes without sending signals.

    A process scan cannot prove that escaped descendants
    do not exist. Recovery therefore remains blocked.
    """

    validate_registration(
        registration, reservation
    )

    root = Path(proc_root)

    leader = ProcessIdentity(
        pid=registration.pid,
        parent_pid=reservation.owner_pid,
        process_group=registration.process_group,
        session_id=registration.session_id,
        start_ticks=registration.start_ticks,
        state="S",
        boot_id=registration.boot_id,
        pid_namespace=registration.pid_namespace,
    )

    try:
        observer = read_process_identity(
            os.getpid(), root
        )
    except (OSError, ValueError):
        return ProcessSessionStatus(
            "inspection_incomplete"
        )

    if observer.boot_id != leader.boot_id:
        return ProcessSessionStatus(
            "different_boot"
        )

    if observer.pid_namespace != leader.pid_namespace:
        return ProcessSessionStatus(
            "different_namespace"
        )

    active = set()
    terminated = set()
    unreadable = set()
    conflict = False

    try:
        pids = {
            int(entry.name)
            for entry in root.iterdir()
            if entry.name.isascii()
            and entry.name.isdecimal()
            and 0 < int(entry.name) <= 2147483647
        }
    except (OSError, ValueError):
        return ProcessSessionStatus(
            "inspection_incomplete"
        )

    # Always inspect the recorded leader, even if it
    # disappeared from the initial directory listing.
    pids.add(leader.pid)

    for pid in sorted(pids):
        try:
            candidate = read_process_identity(
                pid, root
            )
        except (FileNotFoundError, ProcessLookupError):
            continue
        except (OSError, ValueError):
            unreadable.add(pid)
            continue

        if candidate.pid != pid:
            unreadable.add(pid)
            continue

        if pid == leader.pid:
            if not same_process(
                leader, candidate
            ):
                conflict = True
                continue

        if not same_session(
            leader, candidate
        ):
            continue

        if candidate.terminated:
            terminated.add(pid)
        else:
            active.add(pid)

    # Recheck the observer after the non-atomic scan.
    try:
        current = read_process_identity(
            os.getpid(), root
        )

        if not same_process(observer, current):
            unreadable.add(os.getpid())

    except (OSError, ValueError):
        unreadable.add(os.getpid())

    if conflict:
        status = "identity_conflict"
    elif leader.pid in active:
        status = "leader_active"
    elif active:
        status = "session_active"
    elif unreadable:
        status = "inspection_incomplete"
    else:
        status = "no_visible_members"

    return ProcessSessionStatus(
        status=status,
        active_pids=tuple(sorted(active)),
        terminated_pids=tuple(sorted(terminated)),
        unreadable_pids=tuple(sorted(unreadable)),
        recovery_allowed=False,
    )
