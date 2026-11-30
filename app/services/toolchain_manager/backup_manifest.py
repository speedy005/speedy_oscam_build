"""Persistent integrity records for independent toolchain backups."""

import json
import os
import re
import stat

from .installation_metadata import open_directory
from .download_catalog import unique_object

from .backup_integrity import (
    MANIFEST_FILENAME,
    BackupIntegrityError,
    snapshot_tree,
    snapshot_digest,
)


MAX_MANIFEST_BYTES = 16384


def write_integrity_manifest(directory, backup_id, entries):
    if not re.fullmatch(r"[a-f0-9]{32}", backup_id):
        raise BackupIntegrityError("Invalid backup ID.")

    entries = tuple(entries)

    data = {
        "schema_version": 1,
        "backup_id": backup_id,
        "entry_count": len(entries),
        "tree_sha256": snapshot_digest(entries),
    }

    payload = json.dumps(
        data,
        sort_keys=True,
        ensure_ascii=True,
        indent=2,
    ).encode("utf-8")

    directory_fd = open_directory(directory)

    try:
        fd = os.open(
            MANIFEST_FILENAME,
            os.O_WRONLY | os.O_CREAT |
            os.O_EXCL | os.O_NOFOLLOW,
            0o600,
            dir_fd=directory_fd,
        )

        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())

    finally:
        os.close(directory_fd)

    return data


def read_integrity_manifest(directory, backup_id):
    directory_fd = open_directory(directory)

    try:
        fd = os.open(
            MANIFEST_FILENAME,
            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
            dir_fd=directory_fd,
        )

        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())

            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_size > MAX_MANIFEST_BYTES
            ):
                raise BackupIntegrityError(
                    "Unsafe integrity manifest."
                )

            payload = stream.read(MAX_MANIFEST_BYTES + 1)

    finally:
        os.close(directory_fd)

    if len(payload) > MAX_MANIFEST_BYTES:
        raise BackupIntegrityError("Manifest too large.")

    try:
        data = json.loads(
            payload.decode("utf-8"),
            object_pairs_hook=unique_object,
        )

    except (ValueError, UnicodeError, RecursionError) as exc:
        raise BackupIntegrityError(
            "Invalid integrity manifest."
        ) from exc

    fields = {
        "schema_version",
        "backup_id",
        "entry_count",
        "tree_sha256",
    }

    if not isinstance(data, dict) or set(data) != fields:
        raise BackupIntegrityError("Invalid manifest fields.")

    if (
        type(data["schema_version"]) is not int
        or data["schema_version"] != 1
    ):
        raise BackupIntegrityError("Invalid manifest schema.")

    if (
        not isinstance(data["backup_id"], str)
        or not re.fullmatch(r"[a-f0-9]{32}", data["backup_id"])
        or data["backup_id"] != backup_id
    ):
        raise BackupIntegrityError("Backup ID mismatch.")

    if (
        type(data["entry_count"]) is not int
        or data["entry_count"] < 1
    ):
        raise BackupIntegrityError("Invalid entry count.")

    if (
        not isinstance(data["tree_sha256"], str)
        or not re.fullmatch(
            r"[a-f0-9]{64}", data["tree_sha256"]
        )
    ):
        raise BackupIntegrityError("Invalid tree digest.")

    return data


def verify_backup_integrity(backup_root, backup_id):
    from .backup_storage import (
        read_backup_record,
        validate_tree,
    )

    record = read_backup_record(backup_root, backup_id)

    validate_tree(record.directory)

    manifest = read_integrity_manifest(
        record.directory, backup_id
    )

    entries = snapshot_tree(
        record.directory,
        exclude_records=True,
    )

    if len(entries) != manifest["entry_count"]:
        raise BackupIntegrityError(
            "Backup entry count mismatch."
        )

    digest = snapshot_digest(entries)

    if digest != manifest["tree_sha256"]:
        raise BackupIntegrityError(
            "Backup integrity verification failed."
        )

    return {
        "backup_id": backup_id,
        "toolchain_id": record.toolchain_id,
        "version": record.version,
        "entry_count": len(entries),
        "tree_sha256": digest,
        "valid": True,
    }
