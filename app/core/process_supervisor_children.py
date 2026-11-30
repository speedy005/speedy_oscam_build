"""Direct-child discovery for a dedicated Linux subreaper."""

import os
import threading
from pathlib import Path

from app.core.process_subreaper import (
    read_subreaper_state,
)


MAX_CHILDREN = 100000
MAX_BYTES = 2 * 1024 * 1024
MAX_PID = 2147483647


class SupervisorChildrenError(RuntimeError):
    """Direct-child discovery could not be completed."""


def parse_child_ids(payload, *, supervisor_pid):
    """Validate a bounded kernel child-list snapshot."""

    if (
        type(supervisor_pid) is not int
        or not 0 < supervisor_pid <= MAX_PID
    ):
        raise SupervisorChildrenError(
            "Invalid supervisor identity."
        )

    if (
        type(payload) is not bytes
        or len(payload) > MAX_BYTES
    ):
        raise SupervisorChildrenError(
            "Invalid child-list payload."
        )

    values = payload.split()

    if len(values) > MAX_CHILDREN:
        raise SupervisorChildrenError(
            "Child-list limit exceeded."
        )

    children = set()

    for value in values:
        if (
            not value.isdigit()
            or len(value) > 10
        ):
            raise SupervisorChildrenError(
                "Invalid child identity."
            )

        pid = int(value)

        if (
            not 0 < pid <= MAX_PID
            or pid == supervisor_pid
            or pid in children
        ):
            raise SupervisorChildrenError(
                "Inconsistent child identity."
            )

        children.add(pid)

    return tuple(sorted(children))


def discover_supervisor_children(*, supervisor_pid):
    """Read a direct-child snapshot without sending signals.

    Requires a dedicated single-threaded subreaper.
    An empty snapshot is not proof of child completion.
    """

    if (
        type(supervisor_pid) is not int
        or supervisor_pid <= 0
        or supervisor_pid != os.getpid()
    ):
        raise SupervisorChildrenError(
            "Supervisor identity mismatch."
        )

    if read_subreaper_state() is not True:
        raise SupervisorChildrenError(
            "Active subreaper required."
        )

    if threading.current_thread() is not threading.main_thread():
        raise SupervisorChildrenError(
            "Supervisor main thread required."
        )

    try:
        task_root = Path("/proc/self/task")

        tasks = tuple(task_root.iterdir())

        if (
            len(tasks) != 1
            or tasks[0].name != str(supervisor_pid)
        ):
            raise SupervisorChildrenError(
                "Dedicated single-threaded supervisor required."
            )

        child_path = (
            task_root
            / str(supervisor_pid)
            / "children"
        )

        with child_path.open("rb") as stream:
            payload = stream.read(MAX_BYTES + 1)

        return parse_child_ids(
            payload,
            supervisor_pid=supervisor_pid,
        )

    except OSError as exc:
        raise SupervisorChildrenError(
            "Kernel child discovery unavailable."
        ) from exc
