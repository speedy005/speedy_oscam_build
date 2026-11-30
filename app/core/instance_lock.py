"""Exclusive runtime ownership for Speedy OSCam Build Station."""

import errno
import fcntl
import os
import stat

from pathlib import Path
from contextlib import contextmanager


LOCK_FILENAME = ".speedy-build-station.lock"


class InstanceBusyError(RuntimeError):
    """Another instance owns the runtime directory."""


class InstanceLockError(ValueError):
    """Runtime ownership cannot be safely established."""


@contextmanager
def runtime_instance_lock(data_dir, *, create=True):
    """Acquire exclusive runtime ownership without blocking.

    With create=False, never create directories or lock files.
    """

    if type(create) is not bool:
        raise ValueError("Invalid lock creation mode.")

    root = Path(data_dir).expanduser().absolute()

    if root == Path("/") or ".." in root.parts:
        raise InstanceLockError("Invalid runtime directory.")

    flags = (
        os.O_RDONLY
        | os.O_DIRECTORY
        | os.O_NOFOLLOW
        | os.O_CLOEXEC
    )

    directory_fd = os.open("/", flags)
    lock_fd = None
    acquired = False

    try:
        for component in root.parts[1:]:
            try:
                child = os.open(
                    component,
                    flags,
                    dir_fd=directory_fd,
                )
            except FileNotFoundError:
                if not create:
                    raise

                try:
                    os.mkdir(
                        component,
                        mode=0o700,
                        dir_fd=directory_fd,
                    )
                except FileExistsError:
                    pass

                child = os.open(
                    component,
                    flags,
                    dir_fd=directory_fd,
                )

            os.close(directory_fd)
            directory_fd = child

        lock_fd = os.open(
            LOCK_FILENAME,
            (os.O_RDWR | os.O_CREAT if create else os.O_RDONLY)
            | os.O_NOFOLLOW
            | os.O_NONBLOCK
            | os.O_CLOEXEC,
            0o600,
            dir_fd=directory_fd,
        )

        info = os.fstat(lock_fd)

        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.geteuid()
            or info.st_mode & 0o077
        ):
            raise InstanceLockError(
                "Unsafe instance lock file."
            )

        try:
            fcntl.flock(
                lock_fd,
                fcntl.LOCK_EX | fcntl.LOCK_NB,
            )
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EAGAIN):
                raise InstanceBusyError(
                    "Another Build Station instance is active."
                ) from exc
            raise

        acquired = True

        current = os.stat(
            LOCK_FILENAME,
            dir_fd=directory_fd,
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
            raise InstanceLockError(
                "Instance lock file changed."
            )

        directory_info = os.fstat(directory_fd)
        current_root = root.lstat()

        if (
            not stat.S_ISDIR(current_root.st_mode)
            or current_root.st_dev != directory_info.st_dev
            or current_root.st_ino != directory_info.st_ino
        ):
            raise InstanceLockError(
                "Runtime directory changed."
            )

        yield root

    finally:
        try:
            if lock_fd is not None:
                try:
                    if acquired:
                        fcntl.flock(
                            lock_fd,
                            fcntl.LOCK_UN,
                        )
                finally:
                    os.close(lock_fd)
        finally:
            os.close(directory_fd)
