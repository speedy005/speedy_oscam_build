"""Passive recovery diagnosis for preparation transactions."""

from dataclasses import dataclass
import errno
import fcntl
import os
import stat

from installer.download_storage import (
    DownloadStorageError,
    _open_private_directory,
)

from installer.installation_session import (
    SESSION_LOCK,
)

from installer.installation_transaction import (
    InstallationTransactionError,
    TransactionState,
    _read_journal,
)


@dataclass(frozen=True)
class TransactionRecoveryStatus:
    status: str
    transaction: TransactionState | None
    lock_busy: bool
    recovery_required: bool
    new_transaction_possible: bool
    read_only: bool = True
    recovery_authorized: bool = False
    installation_authorized: bool = False
    execution_performed: bool = False


def _result(
    status,
    transaction=None,
    *,
    busy=False,
    recovery=False,
    possible=False,
):
    return TransactionRecoveryStatus(
        status=status,
        transaction=transaction,
        lock_busy=busy,
        recovery_required=recovery,
        new_transaction_possible=possible,
    )


def _inspect_locked(directory):
    try:
        transaction = _read_journal(directory)

    except (InstallationTransactionError, OSError):
        return _result(
            "invalid_journal",
            recovery=True,
        )

    if transaction is None:
        return _result(
            "idle",
            possible=True,
        )

    if transaction.state == "preparation_complete":
        return _result(
            "preparation_complete",
            transaction,
            possible=True,
        )

    if transaction.state == "aborted":
        return _result(
            "aborted",
            transaction,
            possible=True,
        )

    return _result(
        "interrupted",
        transaction,
        recovery=True,
    )


def diagnose_transaction(control_root):
    """Inspect journal and lock without creating files.

    Results describe an observed state, not a reservation
    or authorization for a future operation.
    """

    directory = None
    descriptor = None

    try:
        directory = _open_private_directory(
            control_root
        )

        try:
            descriptor = os.open(
                SESSION_LOCK,
                os.O_RDONLY
                | os.O_NOFOLLOW
                | os.O_NONBLOCK
                | os.O_CLOEXEC,
                dir_fd=directory,
            )

        except FileNotFoundError:
            # A journal without its persistent lock file
            # is unexpected and requires investigation.

            result = _inspect_locked(directory)

            if result.status != "idle":
                return _result(
                    "missing_lock",
                    result.transaction,
                    recovery=True,
                )

            try:
                os.stat(
                    SESSION_LOCK,
                    dir_fd=directory,
                    follow_symlinks=False,
                )

            except FileNotFoundError:
                return result

            return _result("state_changed")

        info = os.fstat(descriptor)

        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_size != 0
        ):
            return _result(
                "unsafe_lock",
                recovery=True,
            )

        try:
            fcntl.flock(
                descriptor,
                fcntl.LOCK_SH | fcntl.LOCK_NB,
            )

        except OSError as exc:
            if exc.errno in {
                errno.EACCES,
                errno.EAGAIN,
            }:
                return _result(
                    "busy",
                    busy=True,
                )

            raise

        current = os.stat(
            SESSION_LOCK,
            dir_fd=directory,
            follow_symlinks=False,
        )

        if (
            info.st_dev,
            info.st_ino,
            info.st_mode,
            info.st_uid,
            info.st_nlink,
            info.st_size,
        ) != (
            current.st_dev,
            current.st_ino,
            current.st_mode,
            current.st_uid,
            current.st_nlink,
            current.st_size,
        ):
            return _result(
                "unsafe_lock",
                recovery=True,
            )

        return _inspect_locked(directory)

    except (
        DownloadStorageError,
        OSError,
        ValueError,
    ):
        return _result(
            "unavailable",
            recovery=True,
        )

    finally:
        if descriptor is not None:
            os.close(descriptor)

        if directory is not None:
            os.close(directory)
