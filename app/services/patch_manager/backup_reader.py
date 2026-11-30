"""Load and verify persistent source backups."""

from pathlib import Path
import json
import os
import re
import stat

from .backup import (
    BackupIdentity,
    PatchBackupError,
    verify_backup,
)

from .backup_storage import (
    StoredBackup,
    _backup_id,
)

from .transaction import _validate_workspace_path


MAX_METADATA_BYTES = 64 * 1024


def _unique_object(pairs):
    result = {}

    for key, value in pairs:
        if key in result:
            raise PatchBackupError(
                "Duplicate backup metadata key."
            )

        result[key] = value

    return result


def _read_metadata(path: Path) -> dict:
    try:
        fd = os.open(
            path,
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_NONBLOCK
            | os.O_CLOEXEC,
        )

        with os.fdopen(fd, "rb") as stream:
            before = os.fstat(stream.fileno())

            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_nlink != 1
                or before.st_size > MAX_METADATA_BYTES
            ):
                raise PatchBackupError(
                    "Unsafe backup metadata."
                )

            data = stream.read(
                MAX_METADATA_BYTES + 1
            )

            after = os.fstat(stream.fileno())

            if (
                len(data) > MAX_METADATA_BYTES
                or len(data) != before.st_size
                or before.st_size != after.st_size
                or before.st_mtime_ns != after.st_mtime_ns
                or before.st_ctime_ns != after.st_ctime_ns
            ):
                raise PatchBackupError(
                    "Backup metadata changed."
                )

        payload = json.loads(
            data.decode("utf-8"),
            object_pairs_hook=_unique_object,
        )

        if not isinstance(payload, dict):
            raise PatchBackupError(
                "Invalid backup metadata."
            )

        return payload

    except (OSError, ValueError, UnicodeError) as exc:
        raise PatchBackupError(
            "Cannot read backup metadata."
        ) from exc


def load_backup(
    backup_dir: Path,
    backup_id: str,
    *,
    expected_source_id: str | None = None,
    expected_revision: str | None = None,
) -> StoredBackup:
    """Load a backup only after full integrity verification."""

    if (
        not isinstance(backup_id, str)
        or not re.fullmatch(
            r"[0-9a-f]{64}", backup_id
        )
    ):
        raise PatchBackupError(
            "Invalid backup ID."
        )

    root = _validate_workspace_path(
        Path(backup_dir)
    )

    target = _validate_workspace_path(
        root / backup_id
    )

    tree = _validate_workspace_path(
        target / "workspace"
    )

    metadata = _read_metadata(
        target / "backup.json"
    )

    if (
        set(metadata) != {
            "version", "backup_id", "identity"
        }
        or type(metadata["version"]) is not int
        or metadata["version"] != 1
        or metadata["backup_id"] != backup_id
        or not isinstance(metadata["identity"], dict)
    ):
        raise PatchBackupError(
            "Unsupported backup metadata."
        )

    identity_data = metadata["identity"]

    if set(identity_data) != {
        "source_id", "revision", "sha256"
    }:
        raise PatchBackupError(
            "Invalid backup identity."
        )

    for key in ("source_id", "revision"):
        value = identity_data[key]

        if (
            not isinstance(value, str)
            or not value.strip()
            or len(value) > 256
            or any(
                ord(char) < 32 or ord(char) == 127
                for char in value
            )
        ):
            raise PatchBackupError(
                "Invalid backup identity value."
            )

    checksum = identity_data["sha256"]

    if (
        not isinstance(checksum, str)
        or not re.fullmatch(
            r"[0-9a-f]{64}", checksum
        )
    ):
        raise PatchBackupError(
            "Invalid backup checksum."
        )

    identity = BackupIdentity(**identity_data)

    if _backup_id(identity) != backup_id:
        raise PatchBackupError(
            "Backup identity mismatch."
        )

    if (
        expected_source_id is not None
        and identity.source_id != expected_source_id
    ):
        raise PatchBackupError(
            "Backup source mismatch."
        )

    if (
        expected_revision is not None
        and identity.revision != expected_revision
    ):
        raise PatchBackupError(
            "Backup revision mismatch."
        )

    verify_backup(tree, identity)

    return StoredBackup(
        backup_id=backup_id,
        path=target,
        identity=identity,
    )
