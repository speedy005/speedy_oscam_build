"""Independent cross-process toolchain operation lock."""

import errno
import fcntl
import os
import stat

from contextlib import contextmanager

from .installation_metadata import open_directory


LOCK_FILENAME = ".speedy-toolchain-operation.lock"


class ToolchainBusyError(RuntimeError):
    pass


class ToolchainLockError(ValueError):
    pass


@contextmanager
def toolchain_process_lock(root, *, shared=False):
    """Acquire an exclusive non-blocking filesystem lock."""
    if type(shared) is not bool:
        raise ValueError("Invalid shared lock option.")


    directory_fd = open_directory(root)
    lock_fd = None
    acquired = False

    try:
        lock_fd = os.open(
            LOCK_FILENAME,
            os.O_RDWR |
            os.O_CREAT |
            os.O_NOFOLLOW |
            os.O_NONBLOCK,
            0o600,
            dir_fd=directory_fd,
        )

        info = os.fstat(lock_fd)

        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.geteuid()
        ):
            raise ToolchainLockError(
                "Unsafe toolchain lock file."
            )

        try:
            fcntl.flock(
                lock_fd,
                (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB,
            )

        except OSError as exc:
            if exc.errno in (
                errno.EACCES,
                errno.EAGAIN,
            ):
                raise ToolchainBusyError(
                    "Another toolchain operation is active."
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
        ):
            raise ToolchainLockError(
                "Toolchain lock file changed."
            )

        yield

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
