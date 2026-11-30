"""Shared operation scope for independent toolchain management."""

import os
import threading

from contextlib import contextmanager
from pathlib import Path

from .locks import TOOLCHAIN_OPERATION_LOCK
from .process_lock import toolchain_process_lock
from .installation_metadata import open_directory


class ToolchainOperationError(RuntimeError):
    pass


_STATE = threading.local()


def root_identity(root):
    fd = open_directory(root)

    try:
        info = os.fstat(fd)
        return info.st_dev, info.st_ino

    finally:
        os.close(fd)


@contextmanager
def toolchain_operation(root, *, create_root=False):
    """Share one operation lock across nested service calls."""

    if type(create_root) is not bool:
        raise ValueError("Invalid create_root option.")

    root = Path(os.path.abspath(root))

    active = getattr(_STATE, "active", None)

    if active is not None:
        if (
            root != active["root"]
            or root_identity(root) != active["identity"]
        ):
            raise ToolchainOperationError(
                "Nested operation uses a different root."
            )

        active["depth"] += 1

        try:
            yield root

        finally:
            active["depth"] -= 1

        return

    with TOOLCHAIN_OPERATION_LOCK:
        if create_root:
            root.mkdir(parents=True, exist_ok=True)

        identity = root_identity(root)

        with toolchain_process_lock(root):
            if root_identity(root) != identity:
                raise ToolchainOperationError(
                    "Toolchain root changed."
                )

            _STATE.active = {
                "root": root,
                "identity": identity,
                "depth": 1,
            }

            try:
                yield root

            finally:
                del _STATE.active


def operation_active(root):
    active = getattr(_STATE, "active", None)

    if active is None:
        return False

    root = Path(os.path.abspath(root))

    return (
        root == active["root"]
        and root_identity(root) == active["identity"]
    )
