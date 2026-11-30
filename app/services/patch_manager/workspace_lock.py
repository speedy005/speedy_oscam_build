"""Cooperative workspace locking for patch transactions."""

from contextlib import contextmanager
from pathlib import Path
import fcntl
import hashlib
import os
import stat

from .transaction import (
    PatchTransactionError,
    _validate_workspace_path,
)


class WorkspaceBusyError(PatchTransactionError):
    """Workspace is locked by another operation."""


@contextmanager
def lock_workspace(workspace: Path):
    """Acquire an exclusive lock for an existing workspace."""
    root = _validate_workspace_path(Path(workspace))

    with _lock_workspace_path(root):
        _validate_workspace_path(root)
        yield root


@contextmanager
def lock_workspace_preparation(workspace_root: Path, build_id: str):
    """Reserve a build workspace before its directory exists."""

    if (
        not isinstance(build_id, str)
        or len(build_id) != 32
        or any(c not in "0123456789abcdef" for c in build_id)
    ):
        raise PatchTransactionError("Invalid build ID.")

    parent = _validate_workspace_path(Path(workspace_root))
    root = parent / build_id

    with _lock_workspace_path(root):
        try:
            info = root.lstat()
        except FileNotFoundError:
            pass
        else:
            if not stat.S_ISDIR(info.st_mode):
                raise PatchTransactionError(
                    "Unsafe workspace preparation target."
                )

            _validate_workspace_path(root)

        yield root


@contextmanager
def _lock_workspace_path(root: Path):
    """Acquire the stable lock associated with a workspace path."""

    identifier = hashlib.sha256(
        os.fsencode(root.name)
    ).hexdigest()

    lock_name = (
        ".workspace-" + identifier + ".lock"
    )

    flags = (
        os.O_RDONLY
        | os.O_DIRECTORY
        | os.O_NOFOLLOW
        | os.O_CLOEXEC
    )

    parent_fd = None
    lock_fd = None
    acquired = False

    try:
        parent_fd = os.open("/", flags)

        for component in root.parent.parts[1:]:
            next_fd = os.open(
                component,
                flags,
                dir_fd=parent_fd,
            )

            os.close(parent_fd)
            parent_fd = next_fd

        lock_fd = os.open(
            lock_name,
            os.O_RDWR
            | os.O_CREAT
            | os.O_NOFOLLOW
            | os.O_NONBLOCK
            | os.O_CLOEXEC,
            0o600,
            dir_fd=parent_fd,
        )

        info = os.fstat(lock_fd)

        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.geteuid()
            or info.st_mode & 0o077
        ):
            raise PatchTransactionError(
                "Unsafe workspace lock file."
            )

        try:
            fcntl.flock(
                lock_fd,
                fcntl.LOCK_EX | fcntl.LOCK_NB,
            )

        except BlockingIOError as exc:
            raise WorkspaceBusyError(
                "Workspace is already locked."
            ) from exc

        acquired = True

        current = os.stat(
            lock_name,
            dir_fd=parent_fd,
            follow_symlinks=False,
        )

        if (
            current.st_dev != info.st_dev
            or current.st_ino != info.st_ino
            or current.st_nlink != 1
            or current.st_uid != os.geteuid()
            or not stat.S_ISREG(current.st_mode)
            or current.st_mode & 0o077
        ):
            raise PatchTransactionError(
                "Workspace lock file changed."
            )

        parent_info = os.fstat(parent_fd)
        current_parent = root.parent.lstat()

        if (
            not stat.S_ISDIR(current_parent.st_mode)
            or current_parent.st_dev != parent_info.st_dev
            or current_parent.st_ino != parent_info.st_ino
        ):
            raise PatchTransactionError(
                "Workspace lock parent changed."
            )

    except BaseException:
        if lock_fd is not None:
            os.close(lock_fd)

        if parent_fd is not None:
            os.close(parent_fd)

        raise

    try:
        yield root

    finally:
        try:
            if acquired:
                fcntl.flock(
                    lock_fd, fcntl.LOCK_UN
                )
        finally:
            try:
                os.close(lock_fd)
            finally:
                os.close(parent_fd)
