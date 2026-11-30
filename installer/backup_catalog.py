"""Read-only catalog of persistent Speedy OSCam backups."""

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import json
import os
import re
import stat

from installer.backup_publication import (
    BACKUP_REASONS,
    publish_backup,
)

from installer.backup_archive_verification import (
    verify_backup_archive,
)

from installer.download_storage import (
    _open_private_directory,
)


ARCHIVE_NAME = "speedy-oscam-backup.tar.gz"
METADATA_NAME = "backup.json"
MAX_METADATA_BYTES = 16384

BACKUP_ID_PATTERN = (
    r"backup-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{32}"
)


@dataclass(frozen=True)
class BackupCatalogEntry:
    backup_id: str
    directory: Path
    status: str
    created_at: str = ""
    reason: str = ""
    sha256: str = ""
    manifest_sha256: str = ""
    size: int = 0
    error: str = ""


def _require(condition, message):
    if not condition:
        raise ValueError(message)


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


def _read_metadata(directory):
    fd = os.open(
        METADATA_NAME,
        os.O_RDONLY | os.O_NOFOLLOW
        | os.O_NONBLOCK | os.O_CLOEXEC,
        dir_fd=directory,
    )

    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())

        _require(
            stat.S_ISREG(before.st_mode)
            and before.st_uid == os.geteuid()
            and before.st_nlink == 1
            and stat.S_IMODE(before.st_mode) == 0o600
            and 0 < before.st_size <= MAX_METADATA_BYTES,
            "Unsafe backup metadata.",
        )

        raw = stream.read(MAX_METADATA_BYTES + 1)

        _require(
            len(raw) == before.st_size
            and _identity(before)
            == _identity(os.fstat(stream.fileno()))
            == _identity(os.stat(
                METADATA_NAME,
                dir_fd=directory,
                follow_symlinks=False,
            )),
            "Backup metadata changed.",
        )

    document = json.loads(raw.decode("ascii"))

    _require(
        isinstance(document, dict),
        "Invalid backup metadata.",
    )

    canonical = (
        json.dumps(
            document,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        ) + "\n"
    ).encode("ascii")

    _require(
        canonical == raw,
        "Noncanonical backup metadata.",
    )

    return document


def _validate_metadata(document, backup_id):
    expected = {
        "schema",
        "backup_id",
        "created_at",
        "reason",
        "archive",
        "sha256",
        "manifest_sha256",
        "size",
    }

    _require(
        set(document) == expected
        and type(document["schema"]) is int
        and document["schema"] == 1
        and document["backup_id"] == backup_id
        and document["archive"] == ARCHIVE_NAME,
        "Invalid backup metadata structure.",
    )

    _require(
        isinstance(document["reason"], str)
        and document["reason"] in BACKUP_REASONS,
        "Invalid backup reason.",
    )

    _require(
        type(document["size"]) is int
        and document["size"] > 0,
        "Invalid backup size.",
    )

    for key in ("sha256", "manifest_sha256"):
        _require(
            isinstance(document[key], str)
            and re.fullmatch(
                r"[0-9a-f]{64}", document[key]
            ) is not None,
            "Invalid backup digest.",
        )

    created = datetime.fromisoformat(
        document["created_at"]
    )

    _require(
        created.utcoffset() is not None
        and created.utcoffset().total_seconds() == 0,
        "Invalid backup timestamp.",
    )

    _require(
        backup_id.startswith(
            "backup-"
            + created.strftime("%Y%m%dT%H%M%SZ")
            + "-"
        ),
        "Backup timestamp mismatch.",
    )


def inspect_published_backup(archive_root, backup_id):
    """Verify metadata and archive without modifying either."""

    _require(
        isinstance(backup_id, str)
        and re.fullmatch(
            BACKUP_ID_PATTERN, backup_id
        ) is not None,
        "Invalid backup identifier.",
    )

    root_fd = _open_private_directory(archive_root)

    try:
        path = archive_root / backup_id
        directory = _open_private_directory(path)

        try:
            before = os.fstat(directory)

            _require(
                stat.S_IMODE(before.st_mode) == 0o700,
                "Unsafe backup directory permissions.",
            )

            _require(
                set(os.listdir(directory))
                == {ARCHIVE_NAME, METADATA_NAME},
                "Incomplete or unexpected backup contents.",
            )

            document = _read_metadata(directory)
            _validate_metadata(document, backup_id)

            archive = path / ARCHIVE_NAME

            info = os.stat(
                ARCHIVE_NAME,
                dir_fd=directory,
                follow_symlinks=False,
            )

            _require(
                stat.S_ISREG(info.st_mode)
                and info.st_uid == os.geteuid()
                and info.st_nlink == 1
                and stat.S_IMODE(info.st_mode) == 0o600,
                "Unsafe backup archive.",
            )

            verified = verify_backup_archive(archive)

            _require(
                verified.sha256 == document["sha256"]
                and verified.manifest_sha256
                    == document["manifest_sha256"]
                and verified.size == document["size"],
                "Backup integrity mismatch.",
            )

            _require(
                _identity(info)
                == _identity(archive.lstat())
                and _read_metadata(directory) == document
                and set(os.listdir(directory))
                    == {ARCHIVE_NAME, METADATA_NAME}
                and _identity(before)
                    == _identity(path.lstat()),
                "Backup changed during verification.",
            )

            root_info = archive_root.lstat()
            opened = os.fstat(root_fd)

            _require(
                (root_info.st_dev, root_info.st_ino)
                == (opened.st_dev, opened.st_ino),
                "Backup root changed.",
            )

            return BackupCatalogEntry(
                backup_id=backup_id,
                directory=path,
                status="verified",
                created_at=document["created_at"],
                reason=document["reason"],
                sha256=document["sha256"],
                manifest_sha256=document["manifest_sha256"],
                size=document["size"],
            )

        finally:
            os.close(directory)

    finally:
        os.close(root_fd)


def list_published_backups(archive_root):
    """Report valid, damaged and interrupted backups."""

    directory = _open_private_directory(archive_root)

    try:
        names = sorted(
            os.listdir(directory), reverse=True
        )

        results = []

        for name in names:
            path = archive_root / name

            if name.startswith(".backup-pending-"):
                results.append(
                    BackupCatalogEntry(
                        backup_id=name,
                        directory=path,
                        status="incomplete",
                        error="Unfinished publication.",
                    )
                )
                continue

            if not re.fullmatch(
                BACKUP_ID_PATTERN, name
            ):
                continue

            try:
                entry = inspect_published_backup(
                    archive_root, name
                )

            except (
                OSError,
                ValueError,
                RuntimeError,
                TypeError,
                KeyError,
                OverflowError,
            ) as exc:
                entry = BackupCatalogEntry(
                    backup_id=name,
                    directory=path,
                    status="invalid",
                    error=str(exc),
                )

            results.append(entry)

        return tuple(results)

    finally:
        os.close(directory)


def create_verified_backup(
    program_root,
    runtime_root,
    control_root,
    archive_root,
    *,
    reason="manual",
    progress=None,
    reservation=None,
):
    """Common entry point for manual and automatic backups."""

    published = publish_backup(
        program_root,
        runtime_root,
        control_root,
        archive_root,
        reason=reason,
        progress=progress,
        **(
            {"reservation": reservation}
            if reservation is not None
            else {}
        ),
    )

    verified = inspect_published_backup(
        archive_root,
        published.backup_id,
    )

    _require(
        verified.sha256 == published.sha256
        and verified.manifest_sha256
            == published.manifest_sha256
        and verified.size == published.size
        and verified.reason == reason,
        "Published backup catalog mismatch.",
    )

    return verified
