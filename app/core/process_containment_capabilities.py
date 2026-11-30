"""Passive Linux process containment capability diagnostics."""

import os
from pathlib import Path
from dataclasses import dataclass


@dataclass(frozen=True)
class ContainmentCapabilities:
    status: str
    cgroup_path: str | None = None
    directory_writable: bool = False
    processes_writable: bool = False
    kill_writable: bool = False
    events_readable: bool = False

    @property
    def containment_verified(self):
        """Capability inspection never proves containment."""
        return False


def inspect_containment_capabilities(
    *,
    proc_root="/proc",
    cgroup_root="/sys/fs/cgroup",
):
    """Inspect capabilities without modifying kernel state."""

    try:
        membership = (
            Path(proc_root) / "self/cgroup"
        ).read_text(encoding="ascii")

        paths = [
            line[3:]
            for line in membership.splitlines()
            if line.startswith("0::")
        ]

        if not paths:
            return ContainmentCapabilities(
                "unified_membership_unavailable"
            )

        if len(paths) != 1:
            return ContainmentCapabilities(
                "invalid_membership"
            )

        relative = paths[0]

        if (
            not relative.startswith("/")
            or ".." in relative.split("/")
            or "\x00" in relative
        ):
            return ContainmentCapabilities(
                "invalid_membership"
            )

        root = Path(cgroup_root).resolve(strict=True)

        if not (root / "cgroup.controllers").is_file():
            return ContainmentCapabilities(
                "cgroup_v2_unavailable"
            )

        current = (
            root / relative.lstrip("/")
        ).resolve(strict=True)

        if not current.is_relative_to(root):
            return ContainmentCapabilities(
                "invalid_membership"
            )

        if not current.is_dir():
            return ContainmentCapabilities(
                "inspection_unavailable"
            )

        def accessible(name, mode):
            path = current / name
            return path.is_file() and os.access(path, mode)

        directory = os.access(
            current, os.W_OK | os.X_OK
        )
        processes = accessible(
            "cgroup.procs", os.W_OK
        )
        kill = accessible(
            "cgroup.kill", os.W_OK
        )
        events = accessible(
            "cgroup.events", os.R_OK
        )

        status = (
            "candidate"
            if directory and processes and kill and events
            else "insufficient_permissions"
        )

        return ContainmentCapabilities(
            status=status,
            cgroup_path=relative,
            directory_writable=directory,
            processes_writable=processes,
            kill_writable=kill,
            events_readable=events,
        )

    except (OSError, ValueError, RuntimeError):
        return ContainmentCapabilities(
            "inspection_unavailable"
        )
