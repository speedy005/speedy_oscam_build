"""Persistent guard for isolated restore release."""

import os
import re
import stat

from app.core.restore_guard import (
    RESTORE_RELEASE_PENDING,
)


class RestoreReleaseGuardError(RuntimeError):
    """Persistent release guard unavailable or invalid."""


def _require(condition, message):
    if not condition:
        raise RestoreReleaseGuardError(message)


def _expected(transaction_id):
    _require(
        isinstance(transaction_id, str)
        and re.fullmatch(
            r"[0-9a-f]{32}", transaction_id
        ) is not None,
        "Invalid release transaction identifier.",
    )

    return (
        "release-pending-v1:"
        + transaction_id
        + "\n"
    ).encode("ascii")


def _identity(info):
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_uid,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def _read(directory):
    try:
        descriptor = os.open(
            RESTORE_RELEASE_PENDING,
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_NONBLOCK
            | os.O_CLOEXEC,
            dir_fd=directory,
        )

    except FileNotFoundError:
        return None

    with os.fdopen(descriptor, "rb") as stream:
        before = os.fstat(stream.fileno())

        _require(
            stat.S_ISREG(before.st_mode)
            and before.st_uid == os.geteuid()
            and before.st_nlink == 1
            and stat.S_IMODE(before.st_mode) == 0o600
            and 0 < before.st_size <= 128,
            "Unsafe persistent release guard.",
        )

        raw = stream.read(129)

        after = os.fstat(stream.fileno())

        current = os.stat(
            RESTORE_RELEASE_PENDING,
            dir_fd=directory,
            follow_symlinks=False,
        )

        _require(
            _identity(before)
            == _identity(after)
            == _identity(current)
            and len(raw) == before.st_size,
            "Persistent release guard changed.",
        )

        return raw, _identity(before)


def persist_release_guard(directory, transaction_id):
    """Create or confirm a matching durable release guard."""

    expected = _expected(transaction_id)
    existing = _read(directory)

    if existing is None:
        descriptor = os.open(
            RESTORE_RELEASE_PENDING,
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | os.O_NOFOLLOW
            | os.O_CLOEXEC,
            0o600,
            dir_fd=directory,
        )

        with os.fdopen(descriptor, "wb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(expected)
            stream.flush()
            os.fsync(stream.fileno())

    else:
        _require(
            existing[0] == expected,
            "Existing release guard mismatch.",
        )

        descriptor = os.open(
            RESTORE_RELEASE_PENDING,
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_NONBLOCK
            | os.O_CLOEXEC,
            dir_fd=directory,
        )

        try:
            _require(
                _identity(os.fstat(descriptor))
                == existing[1],
                "Existing release guard changed.",
            )

            os.fsync(descriptor)

        finally:
            os.close(descriptor)

    os.fsync(directory)

    return verify_release_guard(
        directory, transaction_id
    )


def verify_release_guard(directory, transaction_id):
    """Verify the persistent marker without changing it."""

    current = _read(directory)

    _require(
        current is not None
        and current[0] == _expected(transaction_id),
        "Persistent release guard mismatch.",
    )

    return current[1]


def clear_release_guard(
    directory, transaction_id, expected_identity
):
    """Remove a verified guard after durable journal removal."""

    _require(
        verify_release_guard(
            directory, transaction_id
        ) == expected_identity,
        "Persistent release guard identity changed.",
    )

    os.unlink(
        RESTORE_RELEASE_PENDING,
        dir_fd=directory,
    )

    try:
        os.fsync(directory)

    except OSError as exc:
        try:
            persist_release_guard(
                directory, transaction_id
            )

        except Exception as recovery_exc:
            raise RestoreReleaseGuardError(
                "Release guard persistence and "
                "reinstatement failed."
            ) from recovery_exc

        raise RestoreReleaseGuardError(
            "Release guard reinstated."
        ) from exc

    _require(
        _read(directory) is None,
        "Persistent release guard still present.",
    )
