"""Read-only Linux process identity inspection."""

import os
import re
import uuid
from pathlib import Path
from dataclasses import dataclass


class ProcessIdentityError(ValueError):
    """Process identity is invalid or unavailable."""


@dataclass(frozen=True)
class ProcessIdentity:
    pid: int
    parent_pid: int
    process_group: int
    session_id: int
    start_ticks: int
    state: str
    boot_id: str
    pid_namespace: str

    @property
    def terminated(self):
        return self.state in ("Z", "X", "x")

    @property
    def session_leader(self):
        return (
            self.pid
            == self.process_group
            == self.session_id
        )


def validate_pid(pid):
    if (
        isinstance(pid, bool)
        or not isinstance(pid, int)
        or not 1 <= pid <= 2147483647
    ):
        raise ProcessIdentityError("Invalid process ID.")

    return pid


def normalize_boot_id(value):
    try:
        return str(uuid.UUID(value.strip()))
    except (ValueError, AttributeError) as exc:
        raise ProcessIdentityError(
            "Invalid Linux boot ID."
        ) from exc


def parse_process_stat(
    content, *, pid, boot_id, pid_namespace
):
    """Parse proc stat without splitting the process name."""

    validate_pid(pid)
    boot_id = normalize_boot_id(boot_id)

    if not re.fullmatch(
        r"pid:\[[1-9][0-9]*\]",
        pid_namespace,
    ):
        raise ProcessIdentityError(
            "Invalid PID namespace."
        )

    prefix = f"{pid} ("

    if not content.startswith(prefix):
        raise ProcessIdentityError(
            "Process ID mismatch."
        )

    boundary = content.rfind(") ")

    if boundary < len(prefix):
        raise ProcessIdentityError(
            "Invalid process stat format."
        )

    fields = content[boundary + 2:].split()

    if len(fields) < 20:
        raise ProcessIdentityError(
            "Incomplete process stat."
        )

    state = fields[0]

    if state not in (
        "R", "S", "D", "Z", "T", "t",
        "X", "x", "K", "W", "P", "I",
    ):
        raise ProcessIdentityError(
            "Unknown process state."
        )

    try:
        parent_pid = int(fields[1])
        process_group = int(fields[2])
        session_id = int(fields[3])
        start_ticks = int(fields[19])
    except ValueError as exc:
        raise ProcessIdentityError(
            "Invalid process stat values."
        ) from exc

    if (
        parent_pid < 0
        or process_group < 0
        or session_id < 0
        or start_ticks < 0
    ):
        raise ProcessIdentityError(
            "Negative process identity value."
        )

    return ProcessIdentity(
        pid=pid,
        parent_pid=parent_pid,
        process_group=process_group,
        session_id=session_id,
        start_ticks=start_ticks,
        state=state,
        boot_id=boot_id,
        pid_namespace=pid_namespace,
    )


def read_process_identity(pid, proc_root="/proc"):
    """Read process identity twice to detect replacement."""

    validate_pid(pid)

    root = Path(proc_root)
    directory = root / str(pid)

    def read():
        boot_id = (
            root / "sys/kernel/random/boot_id"
        ).read_text(encoding="ascii")

        namespace = os.readlink(
            directory / "ns/pid"
        )

        content = (
            directory / "stat"
        ).read_text(
            encoding="utf-8",
            errors="replace",
        )

        return parse_process_stat(
            content,
            pid=pid,
            boot_id=boot_id,
            pid_namespace=namespace,
        )

    first = read()
    second = read()

    if not same_process(first, second):
        raise ProcessIdentityError(
            "Process identity changed during inspection."
        )

    return second


def same_process(first, second):
    """Compare stable identity, not transient process state."""

    return (
        first.pid == second.pid
        and first.start_ticks == second.start_ticks
        and first.boot_id == second.boot_id
        and first.pid_namespace == second.pid_namespace
    )


def same_session(leader, candidate):
    """Check possible membership of the original session.

    This is diagnostic evidence, not authorization to signal
    or terminate a process.
    """

    if not leader.session_leader:
        raise ProcessIdentityError(
            "Original process is not a session leader."
        )

    return (
        leader.boot_id == candidate.boot_id
        and leader.pid_namespace == candidate.pid_namespace
        and leader.session_id == candidate.session_id
        and candidate.start_ticks >= leader.start_ticks
    )
