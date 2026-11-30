"""Persistent fail-closed runtime startup state.

All operations must run under the runtime instance lock.
"""

import os
import stat
import secrets
from pathlib import Path


STATE_FILE = ".speedy-runtime-state"
ACTIVE = b"active-v1\n"
CLEAN = b"clean-v1\n"


class RuntimeRecoveryRequired(RuntimeError):
    """Runtime requires recovery before another startup."""


def _open_root(root):
    return os.open(
        Path(root),
        os.O_RDONLY
        | os.O_DIRECTORY
        | os.O_NOFOLLOW
        | os.O_CLOEXEC,
    )


def _read_state(directory):
    try:
        descriptor = os.open(
            STATE_FILE,
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_NONBLOCK
            | os.O_CLOEXEC,
            dir_fd=directory,
        )
    except FileNotFoundError:
        return None

    try:
        info = os.fstat(descriptor)

        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.geteuid()
            or info.st_mode & 0o077
            or info.st_size > 32
        ):
            raise RuntimeRecoveryRequired(
                "Unsafe runtime state file."
            )

        content = os.read(descriptor, 33)

        current = os.stat(
            STATE_FILE,
            dir_fd=directory,
            follow_symlinks=False,
        )

        if (
            current.st_dev != info.st_dev
            or current.st_ino != info.st_ino
            or current.st_nlink != 1
        ):
            raise RuntimeRecoveryRequired(
                "Runtime state file changed."
            )

        if content not in (ACTIVE, CLEAN):
            raise RuntimeRecoveryRequired(
                "Invalid runtime state."
            )

        return content

    finally:
        os.close(descriptor)


def _write_state(directory, content):
    temporary = (
        ".speedy-runtime-state-"
        + secrets.token_hex(16)
        + ".tmp"
    )

    descriptor = os.open(
        temporary,
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | os.O_NOFOLLOW
        | os.O_CLOEXEC,
        0o600,
        dir_fd=directory,
    )

    try:
        try:
            remaining = memoryview(content)

            while remaining:
                written = os.write(
                    descriptor, remaining
                )

                if written <= 0:
                    raise OSError(
                        "Incomplete runtime state write."
                    )

                remaining = remaining[written:]

            os.fsync(descriptor)

        finally:
            os.close(descriptor)

        os.replace(
            temporary,
            STATE_FILE,
            src_dir_fd=directory,
            dst_dir_fd=directory,
        )

        os.fsync(directory)

        if _read_state(directory) != content:
            raise RuntimeRecoveryRequired(
                "Runtime state verification failed."
            )

    finally:
        try:
            os.unlink(
                temporary,
                dir_fd=directory,
            )
        except FileNotFoundError:
            pass


def _confirm_persisted_state(directory, expected):
    """Confirm state durability before allowing another startup."""

    descriptor = os.open(
        STATE_FILE,
        os.O_RDONLY
        | os.O_NOFOLLOW
        | os.O_NONBLOCK
        | os.O_CLOEXEC,
        dir_fd=directory,
    )

    try:
        info = os.fstat(descriptor)

        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.geteuid()
            or info.st_mode & 0o077
            or info.st_size > 32
        ):
            raise RuntimeRecoveryRequired(
                "Unsafe persisted runtime state."
            )

        if os.read(descriptor, 33) != expected:
            raise RuntimeRecoveryRequired(
                "Persisted runtime state changed."
            )

        os.fsync(descriptor)
        os.fsync(directory)

        current = os.stat(
            STATE_FILE,
            dir_fd=directory,
            follow_symlinks=False,
        )

        if (
            current.st_dev != info.st_dev
            or current.st_ino != info.st_ino
        ):
            raise RuntimeRecoveryRequired(
                "Persisted runtime state replaced."
            )

        if _read_state(directory) != expected:
            raise RuntimeRecoveryRequired(
                "Persisted runtime state verification failed."
            )

    finally:
        os.close(descriptor)


def begin_runtime(root):
    """Persist active state before initializing services."""

    directory = _open_root(root)

    try:
        from app.core.restore_guard import (
            require_restore_clear,
            RestoreRecoveryRequired,
        )

        try:
            require_restore_clear(directory)
        except RestoreRecoveryRequired as exc:
            raise RuntimeRecoveryRequired(
                "Interrupted restoration requires recovery."
            ) from exc

        from app.core.update_guard import (
            require_update_clear,
            UpdateRecoveryRequired,
        )

        try:
            require_update_clear(directory)
        except UpdateRecoveryRequired as exc:
            raise RuntimeRecoveryRequired(
                "Interrupted update requires recovery."
            ) from exc

        previous = _read_state(directory)

        if previous == ACTIVE:
            raise RuntimeRecoveryRequired(
                "Previous runtime did not shut down cleanly."
            )

        if previous == CLEAN:
            _confirm_persisted_state(directory, CLEAN)
        else:
            os.fsync(directory)

        _write_state(directory, ACTIVE)

    except OSError as exc:
        raise RuntimeRecoveryRequired(
            "Runtime startup state unavailable."
        ) from exc

    finally:
        os.close(directory)


def complete_runtime(root):
    """Record clean shutdown after all services have stopped."""

    directory = _open_root(root)

    try:
        if _read_state(directory) != ACTIVE:
            raise RuntimeRecoveryRequired(
                "Active runtime state missing."
            )

        _write_state(directory, CLEAN)

    except OSError as exc:
        raise RuntimeRecoveryRequired(
            "Runtime shutdown state unavailable."
        ) from exc

    finally:
        os.close(directory)
