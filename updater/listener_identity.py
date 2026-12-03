"""Fail-closed Linux TCP listener ownership observation."""

import os
import re

from dataclasses import dataclass
from pathlib import Path
from uuid import UUID


@dataclass(frozen=True)
class ProcessIdentity:
    pid: int
    uid: int
    boot_id: str
    start_ticks: int
    pid_namespace: str
    network_namespace: str


@dataclass(frozen=True)
class ListenerIdentity:
    process: ProcessIdentity
    port: int
    inode: int


def _positive_integer(value):
    return type(value) is int and value > 0


def read_process_identity(pid):

    if not _positive_integer(pid):
        raise ValueError("Invalid process ID")

    root = Path("/proc") / str(pid)

    boot = Path(
        "/proc/sys/kernel/random/boot_id"
    ).read_text().strip()

    if str(UUID(boot)) != boot:
        raise ValueError("Invalid boot identity")

    stat = (root / "stat").read_text()

    prefix, fields = stat.rsplit(")", 1)

    if int(prefix.split(" ", 1)[0]) != pid:
        raise ValueError("Process ID mismatch")

    fields = fields.split()

    if fields[0] in ("Z", "X", "x"):
        raise ValueError("Inactive process")

    ticks = int(fields[19])

    if ticks <= 0:
        raise ValueError("Invalid process start time")

    status = (root / "status").read_text()

    uid_lines = [
        line.split()[1:]
        for line in status.splitlines()
        if line.startswith("Uid:")
    ]

    if len(uid_lines) != 1:
        raise ValueError("Missing process UID")

    uids = tuple(map(int, uid_lines[0]))

    if len(uids) != 4 or len(set(uids)) != 1:
        raise ValueError("Ambiguous process UID")

    pid_namespace = os.readlink(root / "ns/pid")
    network_namespace = os.readlink(root / "ns/net")

    if not re.fullmatch(
        r"pid:\[\d+\]", pid_namespace
    ):
        raise ValueError("Invalid PID namespace")

    if not re.fullmatch(
        r"net:\[\d+\]", network_namespace
    ):
        raise ValueError("Invalid network namespace")

    return ProcessIdentity(
        pid=pid,
        uid=uids[0],
        boot_id=boot,
        start_ticks=ticks,
        pid_namespace=pid_namespace,
        network_namespace=network_namespace,
    )


def _listener_inode(port, uid):

    matches = []

    for table in (
        Path("/proc/net/tcp"),
        Path("/proc/net/tcp6"),
    ):

        if not table.exists():
            if table.name == "tcp6":
                continue

            raise ValueError("Missing TCP table")

        lines = table.read_text().splitlines()

        if not lines:
            raise ValueError("Empty TCP table")

        for line in lines[1:]:

            fields = line.split()

            if len(fields) < 10:
                raise ValueError("Invalid TCP entry")

            address, port_hex = fields[1].split(":")

            if (
                int(port_hex, 16) != port
                or fields[3] != "0A"
            ):
                continue

            matches.append((
                table.name,
                address,
                int(fields[7]),
                int(fields[9]),
            ))

    if len(matches) != 1:
        raise ValueError("Missing or ambiguous listener")

    table, address, owner, inode = matches[0]

    if (
        table != "tcp"
        or address != "0100007F"
        or owner != uid
        or inode <= 0
    ):
        raise ValueError("Unexpected listener")

    return inode


def _owns_socket(pid, inode):

    target = f"socket:[{inode}]"

    for entry in (
        Path("/proc") / str(pid) / "fd"
    ).iterdir():

        try:
            if os.readlink(entry) == target:
                return True

        except FileNotFoundError:
            continue

    return False


def observe_listener(expected, *, port=8765):

    """Return evidence or None; never authorize on errors."""

    try:
        if type(expected) is not ProcessIdentity:
            return None

        if (
            not _positive_integer(port)
            or port > 65535
            or expected.uid != os.geteuid()
        ):
            return None

        if expected.pid_namespace != os.readlink(
            "/proc/self/ns/pid"
        ):
            return None

        if expected.network_namespace != os.readlink(
            "/proc/self/ns/net"
        ):
            return None

        if read_process_identity(
            expected.pid
        ) != expected:
            return None

        inode = _listener_inode(
            port, expected.uid
        )

        if not _owns_socket(
            expected.pid, inode
        ):
            return None

        if _listener_inode(
            port, expected.uid
        ) != inode:
            return None

        if not _owns_socket(
            expected.pid, inode
        ):
            return None

        if read_process_identity(
            expected.pid
        ) != expected:
            return None

        return ListenerIdentity(
            process=expected,
            port=port,
            inode=inode,
        )

    except Exception:
        return None
