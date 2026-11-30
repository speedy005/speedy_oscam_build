"""Protected persistent release transaction evidence.

Stored evidence is diagnostic and cannot authorize
installation, execution or application startup.
"""

import os
import stat
from pathlib import Path

from installer.release_transaction_journal import (
    ID_PATTERN,
    MAX_JOURNAL_BYTES,
    ReleaseTransactionJournalError,
    encode_release_transaction,
    decode_release_transaction,
)


class ReleaseTransactionStorageError(ValueError):
    """Persistent release evidence unavailable."""


def _filename(transaction_id):
    if (
        type(transaction_id) is not str
        or ID_PATTERN.fullmatch(transaction_id) is None
        or transaction_id == "0" * 32
    ):
        raise ReleaseTransactionStorageError(
            "Invalid release transaction identity."
        )

    return (
        ".release-transaction-"
        + transaction_id
        + ".json"
    )


def _directory_identity(info):
    return (
        info.st_dev,
        info.st_ino,
        info.st_uid,
        info.st_gid,
        info.st_mode,
    )


def _file_identity(info):
    return (
        info.st_dev,
        info.st_ino,
        info.st_uid,
        info.st_gid,
        info.st_mode,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def _verify_directory(root, descriptor):
    current = os.fstat(descriptor)

    if (
        not stat.S_ISDIR(current.st_mode)
        or current.st_uid != os.geteuid()
        or stat.S_IMODE(current.st_mode) != 0o700
        or root.resolve() != root
        or _directory_identity(current)
            != _directory_identity(root.lstat())
    ):
        raise ReleaseTransactionStorageError(
            "Unsafe release journal directory."
        )

    return _directory_identity(current)


def _open_directory(root):
    if (
        not isinstance(root, Path)
        or not root.is_absolute()
        or root == Path("/")
        or ".." in root.parts
        or root.resolve() != root
    ):
        raise ReleaseTransactionStorageError(
            "Canonical release journal directory required."
        )

    descriptor = os.open(
        root,
        os.O_RDONLY
        | os.O_DIRECTORY
        | os.O_NOFOLLOW
        | os.O_CLOEXEC,
    )

    try:
        _verify_directory(root, descriptor)

        if os.get_inheritable(descriptor):
            raise ReleaseTransactionStorageError(
                "Inheritable directory descriptor."
            )

        return descriptor

    except BaseException:
        os.close(descriptor)
        raise


def _verify_file(info):
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.geteuid()
        or info.st_nlink != 1
        or stat.S_IMODE(info.st_mode) != 0o600
        or not 0 < info.st_size <= MAX_JOURNAL_BYTES
    ):
        raise ReleaseTransactionStorageError(
            "Unsafe release journal file."
        )


def _read(directory, transaction_id):
    name = _filename(transaction_id)

    descriptor = os.open(
        name,
        os.O_RDONLY
        | os.O_NOFOLLOW
        | os.O_NONBLOCK
        | os.O_CLOEXEC,
        dir_fd=directory,
    )

    try:
        before = os.fstat(descriptor)

        _verify_file(before)

        if os.get_inheritable(descriptor):
            raise ReleaseTransactionStorageError(
                "Inheritable journal descriptor."
            )

        chunks = []
        total = 0

        while True:
            chunk = os.read(descriptor, 4096)

            if not chunk:
                break

            total += len(chunk)

            if total > MAX_JOURNAL_BYTES:
                raise ReleaseTransactionStorageError(
                    "Release journal size exceeded."
                )

            chunks.append(chunk)

        after = os.fstat(descriptor)

        current = os.stat(
            name,
            dir_fd=directory,
            follow_symlinks=False,
        )

        if (
            total != before.st_size
            or _file_identity(before)
                != _file_identity(after)
            or _file_identity(before)
                != _file_identity(current)
        ):
            raise ReleaseTransactionStorageError(
                "Release journal changed."
            )

        result = decode_release_transaction(
            b"".join(chunks)
        )

        if result.transaction_id != transaction_id:
            raise ReleaseTransactionStorageError(
                "Release journal transaction mismatch."
            )

        return result

    finally:
        os.close(descriptor)


def read_release_transaction(root, transaction_id):
    """Read evidence without granting authorization."""

    try:
        directory = _open_directory(root)

        try:
            before = _verify_directory(
                root, directory
            )

            result = _read(
                directory, transaction_id
            )

            if (
                _verify_directory(root, directory)
                != before
            ):
                raise ReleaseTransactionStorageError(
                    "Release journal directory changed."
                )

            return result

        finally:
            os.close(directory)

    except (
        OSError,
        ReleaseTransactionJournalError,
    ) as exc:
        raise ReleaseTransactionStorageError(
            "Release journal read failed."
        ) from exc


def create_release_transaction(root, evidence):
    """Create new evidence without replacing existing files.

    Incomplete files are preserved after storage failures.
    They must never be interpreted as valid evidence.
    """

    try:
        raw = encode_release_transaction(evidence)
        name = _filename(evidence.transaction_id)

        directory = _open_directory(root)

        try:
            before = _verify_directory(
                root, directory
            )

            descriptor = os.open(
                name,
                os.O_WRONLY
                | os.O_CREAT
                | os.O_EXCL
                | os.O_NOFOLLOW
                | os.O_CLOEXEC,
                0o600,
                dir_fd=directory,
            )

            try:
                os.fchmod(descriptor, 0o600)

                remaining = memoryview(raw)

                while remaining:
                    written = os.write(
                        descriptor, remaining
                    )

                    if (
                        type(written) is not int
                        or not 0 < written <= len(remaining)
                    ):
                        raise ReleaseTransactionStorageError(
                            "Release journal write failed."
                        )

                    remaining = remaining[written:]

                os.fsync(descriptor)

                stored = os.fstat(descriptor)
                _verify_file(stored)

                current = os.stat(
                    name,
                    dir_fd=directory,
                    follow_symlinks=False,
                )

                if (
                    stored.st_size != len(raw)
                    or _file_identity(stored)
                        != _file_identity(current)
                ):
                    raise ReleaseTransactionStorageError(
                        "Stored release journal changed."
                    )

            finally:
                os.close(descriptor)

            os.fsync(directory)

            if (
                _verify_directory(root, directory)
                != before
                or _read(
                    directory,
                    evidence.transaction_id,
                ) != evidence
            ):
                raise ReleaseTransactionStorageError(
                    "Release journal readback failed."
                )

            return evidence

        finally:
            os.close(directory)

    except (
        OSError,
        ReleaseTransactionJournalError,
    ) as exc:
        raise ReleaseTransactionStorageError(
            "Release journal creation failed."
        ) from exc


def verify_release_transaction(root, expected):
    """Compare stored evidence with independently verified evidence."""

    try:
        encode_release_transaction(expected)

    except ReleaseTransactionJournalError as exc:
        raise ReleaseTransactionStorageError(
            "Invalid expected release evidence."
        ) from exc

    actual = read_release_transaction(
        root,
        expected.transaction_id,
    )

    if actual != expected:
        raise ReleaseTransactionStorageError(
            "Original release evidence mismatch."
        )

    return actual
