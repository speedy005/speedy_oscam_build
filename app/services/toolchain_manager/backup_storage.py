"""Independent persistent toolchain backup storage."""

import os
import json
import re
import stat
import shutil
import tempfile
import uuid

from dataclasses import dataclass
from pathlib import Path
from datetime import datetime, timezone

from .backup_integrity import (
    BackupIntegrityError,
    snapshot_tree,
    compare_snapshots,
)

from .backup_manifest import write_integrity_manifest
from .operation_scope import toolchain_operation

from .installation_metadata import (
    open_directory,
    read_metadata,
)


class ToolchainBackupError(ValueError):
    pass


@dataclass(frozen=True)
class ToolchainBackup:
    backup_id: str
    toolchain_id: str
    directory: str
    version: str | None
    created_at: str


def validate_id(value):
    if (
        not isinstance(value, str)
        or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,127}",
            value,
        )
        or ".." in value
    ):
        raise ToolchainBackupError("Invalid toolchain ID.")

    return value


def validate_directory(path):
    try:
        fd = open_directory(path)
    except OSError as exc:
        raise ToolchainBackupError(
            "Unsafe or inaccessible directory."
        ) from exc

    os.close(fd)


def validate_tree(root):
    """Reject special files and unsafe symbolic links."""

    root = Path(root).resolve(strict=True)

    for directory, dirs, files in os.walk(
        root, followlinks=False
    ):
        for name in dirs + files:
            path = Path(directory) / name
            info = path.lstat()

            if stat.S_ISLNK(info.st_mode):
                link = os.readlink(path)

                if os.path.isabs(link):
                    raise ToolchainBackupError(
                        "Absolute symbolic link rejected."
                    )

                try:
                    resolved = path.resolve(strict=False)
                    resolved.relative_to(root)

                except (ValueError, RuntimeError, OSError) as exc:
                    raise ToolchainBackupError(
                        "Unsafe symbolic link."
                    ) from exc

                continue

            if not (
                stat.S_ISDIR(info.st_mode)
                or stat.S_ISREG(info.st_mode)
            ):
                raise ToolchainBackupError(
                    "Special file rejected."
                )

            if info.st_mode & (stat.S_ISUID | stat.S_ISGID):
                raise ToolchainBackupError(
                    "Privileged file mode rejected."
                )


def create_toolchain_backup(
    toolchain_root,
    backup_root,
    toolchain_id,
):
    """Create a backup under the shared operation lock."""

    validate_id(toolchain_id)

    try:
        validate_directory(toolchain_root)
    except OSError as exc:
        raise ToolchainBackupError(
            "Unsafe toolchain root."
        ) from exc

    with toolchain_operation(toolchain_root):
        return _create_backup_locked(
            toolchain_root,
            backup_root,
            toolchain_id,
        )


def _create_backup_locked(
    toolchain_root,
    backup_root,
    toolchain_id,
):
    """Create a persistent backup from a stable installation."""

    validate_id(toolchain_id)

    source = Path(toolchain_root) / toolchain_id
    backup_root = Path(backup_root)

    validate_directory(source)

    source = source.resolve(strict=True)

    candidate = backup_root.resolve(strict=False)

    if (
        candidate == source
        or candidate.is_relative_to(source)
        or source.is_relative_to(candidate)
    ):
        raise ToolchainBackupError(
            "Overlapping backup and installation directories."
        )

    validate_tree(source)

    # Reserved record collisions are rejected by the
    # exclusive record writers before publication.
    source_snapshot = snapshot_tree(
        source, exclude_records=True
    )

    metadata = read_metadata(
        source, expected_id=toolchain_id
    )

    backup_root.mkdir(parents=True, exist_ok=True)
    validate_directory(backup_root)

    backup_id = uuid.uuid4().hex

    destination = backup_root / backup_id

    work = Path(tempfile.mkdtemp(
        prefix=".backup-staging-",
        dir=backup_root,
    ))

    staged = work / "toolchain"

    try:
        shutil.copytree(
            source,
            staged,
            symlinks=True,
            copy_function=shutil.copy2,
        )

        validate_tree(staged)

        copied_metadata = read_metadata(
            staged,
            expected_id=toolchain_id,
        )

        if copied_metadata != metadata:
            raise ToolchainBackupError(
                "Installation metadata changed during backup."
            )

        if destination.exists() or destination.is_symlink():
            raise ToolchainBackupError(
                "Backup destination already exists."
            )

        result = ToolchainBackup(
            backup_id=backup_id,
            toolchain_id=toolchain_id,
            directory=str(destination),
            version=metadata.version if metadata else None,
            created_at=datetime.now(
                timezone.utc
            ).isoformat(),
        )

        write_backup_record(staged, result)

        copied_snapshot = snapshot_tree(
            staged, exclude_records=True
        )

        current_snapshot = snapshot_tree(
            source, exclude_records=True
        )

        if not compare_snapshots(
            source_snapshot, current_snapshot
        ).valid:
            raise BackupIntegrityError(
                "Installation changed during backup."
            )

        if not compare_snapshots(
            source_snapshot, copied_snapshot
        ).valid:
            raise BackupIntegrityError(
                "Backup differs from source installation."
            )

        write_integrity_manifest(
            staged,
            backup_id,
            copied_snapshot,
        )

        os.rename(staged, destination)

        return result

    finally:
        shutil.rmtree(work, ignore_errors=True)


BACKUP_RECORD = ".speedy-backup.json"
MAX_BACKUP_RECORD_BYTES = 16384


def validate_backup_id(value):
    if (
        not isinstance(value, str)
        or not re.fullmatch(r"[a-f0-9]{32}", value)
    ):
        raise ToolchainBackupError("Invalid backup ID.")

    return value


def write_backup_record(directory, backup):
    validate_backup_id(backup.backup_id)
    validate_id(backup.toolchain_id)

    data = {
        "schema_version": 1,
        "backup_id": backup.backup_id,
        "toolchain_id": backup.toolchain_id,
        "version": backup.version,
        "created_at": backup.created_at,
    }

    payload = json.dumps(
        data,
        sort_keys=True,
        ensure_ascii=True,
        indent=2,
    ).encode("utf-8")

    if len(payload) > MAX_BACKUP_RECORD_BYTES:
        raise ToolchainBackupError("Backup record too large.")

    directory_fd = open_directory(directory)

    try:
        fd = os.open(
            BACKUP_RECORD,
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


def read_backup_record(backup_root, backup_id):
    from .download_catalog import unique_object

    validate_backup_id(backup_id)

    directory = Path(backup_root) / backup_id

    directory_fd = open_directory(directory)

    try:
        fd = os.open(
            BACKUP_RECORD,
            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
            dir_fd=directory_fd,
        )

        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())

            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_size > MAX_BACKUP_RECORD_BYTES
            ):
                raise ToolchainBackupError(
                    "Unsafe backup record."
                )

            payload = stream.read(
                MAX_BACKUP_RECORD_BYTES + 1
            )

    finally:
        os.close(directory_fd)

    if len(payload) > MAX_BACKUP_RECORD_BYTES:
        raise ToolchainBackupError("Backup record too large.")

    try:
        data = json.loads(
            payload.decode("utf-8"),
            object_pairs_hook=unique_object,
        )

    except (ValueError, UnicodeError, RecursionError) as exc:
        raise ToolchainBackupError(
            "Invalid backup record JSON."
        ) from exc

    fields = {
        "schema_version",
        "backup_id",
        "toolchain_id",
        "version",
        "created_at",
    }

    if not isinstance(data, dict) or set(data) != fields:
        raise ToolchainBackupError("Invalid backup fields.")

    if (
        type(data["schema_version"]) is not int
        or data["schema_version"] != 1
    ):
        raise ToolchainBackupError("Invalid backup schema.")

    if data["backup_id"] != backup_id:
        raise ToolchainBackupError("Backup ID mismatch.")

    validate_id(data["toolchain_id"])

    version = data["version"]

    if version is not None and (
        not isinstance(version, str)
        or not version
        or len(version) > 4096
        or version != version.strip()
        or any(ord(c) < 32 or ord(c) == 127 for c in version)
    ):
        raise ToolchainBackupError("Invalid backup version.")

    try:
        timestamp = datetime.fromisoformat(
            data["created_at"]
        )

        if timestamp.tzinfo is None:
            raise ValueError("Missing timezone.")

    except (ValueError, TypeError) as exc:
        raise ToolchainBackupError(
            "Invalid backup timestamp."
        ) from exc

    metadata = read_metadata(
        directory,
        expected_id=data["toolchain_id"],
    )

    actual_version = metadata.version if metadata else None

    if actual_version != version:
        raise ToolchainBackupError(
            "Backup version mismatch."
        )

    return ToolchainBackup(
        backup_id=backup_id,
        toolchain_id=data["toolchain_id"],
        directory=str(directory),
        version=version,
        created_at=data["created_at"],
    )


def list_toolchain_backups(backup_root, *, toolchain_id=None):
    if toolchain_id is not None:
        validate_id(toolchain_id)

    try:
        fd = open_directory(backup_root)

    except FileNotFoundError:
        return {"backups": (), "invalid": ()}

    backups = []
    invalid = []

    try:
        for name in sorted(os.listdir(fd)):
            if not re.fullmatch(r"[a-f0-9]{32}", name):
                continue

            try:
                record = read_backup_record(
                    backup_root, name
                )

            except (ValueError, OSError):
                invalid.append(name)
                continue

            if (
                toolchain_id is None
                or record.toolchain_id == toolchain_id
            ):
                backups.append(record)

    finally:
        os.close(fd)

    backups.sort(
        key=lambda item: (
            datetime.fromisoformat(item.created_at),
            item.backup_id,
        ),
        reverse=True,
    )

    return {
        "backups": tuple(backups),
        "invalid": tuple(invalid),
    }
