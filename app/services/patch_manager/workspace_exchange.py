"""Atomic Linux workspace directory exchange."""

import ctypes
import os
import stat
from pathlib import Path

from .transaction import (
    PatchTransactionError,
    _validate_workspace_path,
)


RENAME_EXCHANGE = 2


class WorkspaceExchangeError(PatchTransactionError):
    """Atomic workspace exchange failed."""


def _rename_exchange(
    first_fd: int,
    first_name: bytes,
    second_fd: int,
    second_name: bytes,
) -> None:
    """Call Linux renameat2 without a non-atomic fallback."""

    libc = ctypes.CDLL(
        None, use_errno=True
    )

    try:
        renameat2 = libc.renameat2

    except AttributeError as exc:
        raise WorkspaceExchangeError(
            "Atomic directory exchange unavailable."
        ) from exc

    renameat2.argtypes = [
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_uint,
    ]

    renameat2.restype = ctypes.c_int

    ctypes.set_errno(0)

    result = renameat2(
        first_fd,
        first_name,
        second_fd,
        second_name,
        RENAME_EXCHANGE,
    )

    if result != 0:
        error = ctypes.get_errno()

        raise WorkspaceExchangeError(
            f"Atomic directory exchange failed: "
            f"{os.strerror(error)}"
        )


def _open_directory(path: Path) -> int:
    flags = (
        os.O_RDONLY
        | os.O_DIRECTORY
        | os.O_NOFOLLOW
        | os.O_CLOEXEC
    )

    fd = os.open("/", flags)

    try:
        for component in path.parts[1:]:
            next_fd = os.open(
                component,
                flags,
                dir_fd=fd,
            )

            os.close(fd)
            fd = next_fd

        return fd

    except BaseException:
        os.close(fd)
        raise


def exchange_workspaces(
    original: Path,
    staged: Path,
) -> None:
    """Exchange two existing workspace directories."""

    first = _validate_workspace_path(
        Path(original)
    )

    second = _validate_workspace_path(
        Path(staged)
    )

    if (
        first == second
        or first.is_relative_to(second)
        or second.is_relative_to(first)
    ):
        raise WorkspaceExchangeError(
            "Overlapping workspace directories."
        )

    first_fd = None
    second_fd = None

    try:
        first_fd = _open_directory(
            first.parent
        )

        second_fd = _open_directory(
            second.parent
        )

        first_info = os.stat(
            first.name,
            dir_fd=first_fd,
            follow_symlinks=False,
        )

        second_info = os.stat(
            second.name,
            dir_fd=second_fd,
            follow_symlinks=False,
        )

        if not (
            stat.S_ISDIR(first_info.st_mode)
            and stat.S_ISDIR(second_info.st_mode)
        ):
            raise WorkspaceExchangeError(
                "Unsafe exchange destination."
            )

        if (
            first_info.st_dev
            != second_info.st_dev
        ):
            raise WorkspaceExchangeError(
                "Workspaces are on different filesystems."
            )

        if (
            first_info.st_dev,
            first_info.st_ino,
        ) == (
            second_info.st_dev,
            second_info.st_ino,
        ):
            raise WorkspaceExchangeError(
                "Identical workspace directories."
            )

        _rename_exchange(
            first_fd,
            os.fsencode(first.name),
            second_fd,
            os.fsencode(second.name),
        )

    except OSError as exc:
        raise WorkspaceExchangeError(
            "Workspace exchange failed."
        ) from exc

    finally:
        try:
            if second_fd is not None:
                os.close(second_fd)
        finally:
            if first_fd is not None:
                os.close(first_fd)
