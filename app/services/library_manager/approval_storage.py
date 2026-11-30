"""Persistent library redistribution approvals."""

from dataclasses import asdict
from pathlib import Path
import json
import os
import stat
import uuid

from .safe_files import open_root
from .library_policy import (
    LibraryApproval,
    validate_approval,
)


MAX_STORAGE_BYTES = 4 * 1024**2
MAX_APPROVALS = 4096


class ApprovalStorageError(ValueError):
    """Invalid or unsafe approval storage."""


def unique_object(pairs):
    result = {}

    for key, value in pairs:
        if key in result:
            raise ApprovalStorageError(
                "Duplicate JSON key."
            )

        result[key] = value

    return result


def normalize_approvals(approvals):
    if not isinstance(approvals, (tuple, list)):
        raise ApprovalStorageError(
            "Invalid approval collection."
        )

    if len(approvals) > MAX_APPROVALS:
        raise ApprovalStorageError(
            "Approval count limit exceeded."
        )

    result = []
    seen = set()

    for approval in approvals:
        validate_approval(approval)

        key = approval.name.casefold()

        if key in seen:
            raise ApprovalStorageError(
                "Duplicate library approval."
            )

        seen.add(key)
        result.append(approval)

    return tuple(
        sorted(result, key=lambda item: item.name)
    )


def encode_approvals(approvals):
    approvals = normalize_approvals(approvals)

    data = (
        json.dumps(
            {
                "schema_version": 1,
                "approvals": [
                    asdict(item)
                    for item in approvals
                ],
            },
            ensure_ascii=True,
            sort_keys=True,
            indent=2,
        ) + chr(10)
    ).encode("utf-8")

    if len(data) > MAX_STORAGE_BYTES:
        raise ApprovalStorageError(
            "Approval storage size exceeded."
        )

    return data


def decode_approvals(data):
    if (
        not isinstance(data, bytes)
        or len(data) > MAX_STORAGE_BYTES
    ):
        raise ApprovalStorageError(
            "Invalid approval storage size."
        )

    try:
        document = json.loads(
            data.decode("utf-8"),
            object_pairs_hook=unique_object,
        )

        if (
            not isinstance(document, dict)
            or set(document) != {
                "schema_version", "approvals"
            }
            or type(document["schema_version"]) is not int
            or document["schema_version"] != 1
            or not isinstance(
                document["approvals"], list
            )
        ):
            raise ApprovalStorageError(
                "Invalid approval storage schema."
            )

        if len(document["approvals"]) > MAX_APPROVALS:
            raise ApprovalStorageError(
                "Approval count limit exceeded."
            )

        approvals = []

        for item in document["approvals"]:
            if (
                not isinstance(item, dict)
                or set(item) != {
                    "name",
                    "sha256",
                    "license_expression",
                    "evidence",
                }
            ):
                raise ApprovalStorageError(
                    "Invalid approval record."
                )

            approvals.append(
                LibraryApproval(**item)
            )

        return normalize_approvals(approvals)

    except (
        ValueError,
        TypeError,
        RecursionError,
    ) as exc:
        raise ApprovalStorageError(
            "Invalid approval storage: " + str(exc)
        ) from exc


def load_approvals(path):
    path = Path(path).absolute()
    parent_fd = open_root(path.parent)

    try:
        try:
            fd = os.open(
                path.name,
                os.O_RDONLY
                | os.O_NOFOLLOW
                | os.O_NONBLOCK,
                dir_fd=parent_fd,
            )
        except FileNotFoundError:
            return ()

        with os.fdopen(fd, "rb") as handle:
            before = os.fstat(handle.fileno())

            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_nlink != 1
                or before.st_size > MAX_STORAGE_BYTES
            ):
                raise ApprovalStorageError(
                    "Unsafe approval storage file."
                )

            data = handle.read(
                MAX_STORAGE_BYTES + 1
            )

            after = os.fstat(handle.fileno())

            if (
                len(data) != before.st_size
                or before.st_size != after.st_size
                or before.st_mtime_ns != after.st_mtime_ns
                or before.st_ctime_ns != after.st_ctime_ns
            ):
                raise ApprovalStorageError(
                    "Approval storage changed during reading."
                )

        return decode_approvals(data)

    finally:
        os.close(parent_fd)


def save_approvals(path, approvals):
    """Atomically replace the complete approval collection."""

    data = encode_approvals(approvals)

    path = Path(path).absolute()
    parent_fd = open_root(path.parent)

    temporary = (
        ".library-approvals-"
        + uuid.uuid4().hex
        + ".tmp"
    )

    created = False

    try:
        try:
            current = os.stat(
                path.name,
                dir_fd=parent_fd,
                follow_symlinks=False,
            )
        except FileNotFoundError:
            current = None

        if current is not None and (
            not stat.S_ISREG(current.st_mode)
            or current.st_nlink != 1
        ):
            raise ApprovalStorageError(
                "Unsafe approval storage destination."
            )

        fd = os.open(
            temporary,
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | os.O_NOFOLLOW,
            0o600,
            dir_fd=parent_fd,
        )

        created = True

        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())

        os.replace(
            temporary,
            path.name,
            src_dir_fd=parent_fd,
            dst_dir_fd=parent_fd,
        )

        created = False

        return decode_approvals(data)

    finally:
        try:
            if created:
                os.unlink(
                    temporary,
                    dir_fd=parent_fd,
                )
        finally:
            os.close(parent_fd)
