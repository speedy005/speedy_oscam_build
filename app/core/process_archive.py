"""Persistent archive of confirmed direct child completion.

The caller must hold the runtime instance lock.
Archiving alone never authorizes process release.
"""

import json
import os
import stat
from dataclasses import asdict

from app.core.process_reservation import (
    open_root,
    reservation_name,
    read_record_at,
)
from app.core.process_registration import (
    read_registration_at,
)
from app.core.process_completion_record import (
    read_completion_at,
)


class ProcessArchiveError(RuntimeError):
    """Process archive could not be created or verified."""


MAX_ARCHIVE_SIZE = 16384


def archive_name(build_id, token):
    reservation_name(build_id)

    if (
        type(token) is not str
        or len(token) != 64
        or any(c not in "0123456789abcdef" for c in token)
    ):
        raise ProcessArchiveError("Invalid archive token.")

    return (
        f".speedy-archive-{build_id}-{token}.json"
    )


def _collect_evidence(directory, build_id):
    reservation = read_record_at(directory, build_id)

    if reservation is None:
        raise ProcessArchiveError(
            "Process reservation missing."
        )

    registration = read_registration_at(
        directory, reservation
    )

    if registration is None:
        raise ProcessArchiveError(
            "Process registration missing."
        )

    completion = read_completion_at(
        directory, reservation, registration
    )

    if (
        completion is None
        or completion.status != "child_reaped"
        or completion.descendants_verified is not False
    ):
        raise ProcessArchiveError(
            "Confirmed child completion missing."
        )

    return reservation, registration, completion


def _encode_evidence(records):
    reservation, registration, completion = records

    content = (
        json.dumps(
            {
                "schema": 1,
                "policy": "cooperative-direct-child-v1",
                "reservation": asdict(reservation),
                "registration": asdict(registration),
                "completion": asdict(completion),
                "descendants_verified": False,
            },
            sort_keys=True,
            separators=(",", ":"),
        ) + "\n"
    ).encode("utf-8")

    if not 0 < len(content) <= MAX_ARCHIVE_SIZE:
        raise ProcessArchiveError(
            "Invalid archive size."
        )

    return content


def _verify_archive(directory, name, expected):
    fd = os.open(
        name,
        os.O_RDONLY | os.O_NOFOLLOW
        | os.O_NONBLOCK | os.O_CLOEXEC,
        dir_fd=directory,
    )

    try:
        before = os.fstat(fd)

        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            or before.st_uid != os.geteuid()
            or before.st_mode & 0o077
            or before.st_size != len(expected)
        ):
            raise ProcessArchiveError(
                "Unsafe archive file."
            )

        content = bytearray()

        while len(content) <= MAX_ARCHIVE_SIZE:
            chunk = os.read(
                fd,
                MAX_ARCHIVE_SIZE + 1 - len(content),
            )

            if not chunk:
                break

            content.extend(chunk)

        if bytes(content) != expected:
            raise ProcessArchiveError(
                "Archive content mismatch."
            )

        os.fsync(fd)

        after = os.stat(
            name,
            dir_fd=directory,
            follow_symlinks=False,
        )

        fields = (
            "st_dev", "st_ino", "st_uid",
            "st_nlink", "st_mode", "st_size",
            "st_mtime_ns", "st_ctime_ns",
        )

        if any(
            getattr(before, field)
            != getattr(after, field)
            for field in fields
        ):
            raise ProcessArchiveError(
                "Archive changed during verification."
            )

    finally:
        os.close(fd)


def archive_completed_process(
    root, build_id, *, expected_records=None
):
    """Archive validated evidence without removing originals.

    Existing identical archives are verified and reused.
    Conflicting or incomplete archives are never overwritten.
    """

    try:
        directory = open_root(root)

        try:
            records = _collect_evidence(
                directory, build_id
            )

            if expected_records is not None:
                if (
                    type(expected_records) is not tuple
                    or len(expected_records) != 3
                    or records != expected_records
                ):
                    raise ProcessArchiveError(
                        "Bound archive evidence mismatch."
                    )

            name = archive_name(
                build_id, records[0].token
            )

            content = _encode_evidence(records)

            try:
                fd = os.open(
                    name,
                    os.O_WRONLY | os.O_CREAT
                    | os.O_EXCL | os.O_NOFOLLOW
                    | os.O_CLOEXEC,
                    0o600,
                    dir_fd=directory,
                )
            except FileExistsError:
                fd = None

            if fd is not None:
                try:
                    remaining = memoryview(content)

                    while remaining:
                        written = os.write(
                            fd, remaining
                        )

                        if written <= 0:
                            raise ProcessArchiveError(
                                "Incomplete archive write."
                            )

                        remaining = remaining[written:]

                    os.fsync(fd)

                finally:
                    os.close(fd)

            _verify_archive(
                directory, name, content
            )

            os.fsync(directory)

            if _collect_evidence(
                directory, build_id
            ) != records:
                raise ProcessArchiveError(
                    "Process evidence changed."
                )

            return name

        finally:
            os.close(directory)

    except ProcessArchiveError:
        raise
    except Exception as exc:
        raise ProcessArchiveError(
            "Process archive unavailable."
        ) from exc
