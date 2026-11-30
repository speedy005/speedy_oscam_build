"""Persistent publication of independently verified backups."""

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import hashlib
import json
import os
import secrets
import shutil
import tempfile

from installer.backup_archive import prepare_backup_archive
from installer.backup_archive_verification import verify_backup_archive
from installer.download_storage import _open_private_directory


BACKUP_REASONS = frozenset({
    "manual",
    "before_update",
    "before_restore",
})


@dataclass(frozen=True)
class PublishedBackup:
    backup_id: str
    directory: Path
    archive: Path
    metadata: Path
    sha256: str
    manifest_sha256: str
    size: int
    reason: str


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _sync_directory(path):
    fd = _open_private_directory(path)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_metadata(path, document):
    raw = (
        json.dumps(
            document,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        ) + "\n"
    ).encode("ascii")

    fd = os.open(
        path,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL
        | os.O_NOFOLLOW | os.O_CLOEXEC,
        0o600,
    )

    with os.fdopen(fd, "wb") as stream:
        os.fchmod(stream.fileno(), 0o600)
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def publish_backup(
    program_root,
    runtime_root,
    control_root,
    archive_root,
    *,
    reason="manual",
    progress=None,
    reservation=None,
):
    """Publish a verified backup without replacing existing backups."""

    _require(
        isinstance(reason, str)
        and reason in BACKUP_REASONS,
        "Invalid backup reason.",
    )

    _require(
        progress is None or callable(progress),
        "Invalid progress callback.",
    )

    fd = _open_private_directory(archive_root)

    try:
        identity = os.fstat(fd)

        def verify_destination():
            current = _open_private_directory(archive_root)
            try:
                info = os.fstat(current)
                _require(
                    (info.st_dev, info.st_ino)
                    == (identity.st_dev, identity.st_ino),
                    "Backup destination changed.",
                )
            finally:
                os.close(current)

        now = datetime.now(timezone.utc)

        backup_id = (
            "backup-"
            + now.strftime("%Y%m%dT%H%M%SZ")
            + "-"
            + secrets.token_hex(16)
        )

        destination = archive_root / backup_id

        with tempfile.TemporaryDirectory(
            prefix=".backup-pending-",
            dir=archive_root,
        ) as temporary:

            pending = Path(temporary) / backup_id
            pending.mkdir(mode=0o700)

            archive = pending / "speedy-oscam-backup.tar.gz"
            metadata = pending / "backup.json"

            with prepare_backup_archive(
                program_root,
                runtime_root,
                control_root,
                archive_root,
                progress=progress,
                **(
                    {"reservation": reservation}
                    if reservation is not None
                    else {}
                ),
            ) as prepared:

                with prepared.path.open("rb") as original:
                    output = os.open(
                        archive,
                        os.O_WRONLY | os.O_CREAT
                        | os.O_EXCL | os.O_NOFOLLOW,
                        0o600,
                    )

                    with os.fdopen(output, "wb") as stream:
                        os.fchmod(stream.fileno(), 0o600)
                        shutil.copyfileobj(
                            original, stream, 1024 * 1024
                        )
                        stream.flush()
                        os.fsync(stream.fileno())

                verified = verify_backup_archive(archive)

                _require(
                    verified.sha256 == prepared.sha256
                    and verified.manifest_sha256
                        == prepared.manifest_sha256
                    and verified.size == prepared.size,
                    "Published archive verification mismatch.",
                )

                document = {
                    "schema": 1,
                    "backup_id": backup_id,
                    "created_at": now.isoformat(),
                    "reason": reason,
                    "archive": archive.name,
                    "sha256": verified.sha256,
                    "manifest_sha256": verified.manifest_sha256,
                    "size": verified.size,
                }

                _write_metadata(metadata, document)
                _sync_directory(pending)

            # The preparation context must complete successfully
            # before the backup becomes visible in the catalog.
            verify_destination()

            repeated = verify_backup_archive(archive)

            _require(
                repeated == verified,
                "Backup changed before publication.",
            )

            if progress is not None:
                progress("backup_publication", 0, 1)

            verify_destination()

            # Reserve the final directory exclusively.
            # Never replace an existing backup directory.
            destination.mkdir(mode=0o700)

            # Publish metadata last. Catalog readers must ignore
            # directories without valid metadata and archive.
            os.link(
                archive,
                destination / archive.name,
                follow_symlinks=False,
            )

            archive.unlink()

            os.link(
                metadata,
                destination / metadata.name,
                follow_symlinks=False,
            )

            metadata.unlink()

            _sync_directory(destination)
            os.fsync(fd)

            final_archive = destination / archive.name
            final_metadata = destination / metadata.name

            final = verify_backup_archive(final_archive)

            _require(
                final.sha256 == verified.sha256
                and final.manifest_sha256
                    == verified.manifest_sha256
                and final.size == verified.size,
                "Final backup verification failed.",
            )

            verify_destination()

            return PublishedBackup(
                backup_id=backup_id,
                directory=destination,
                archive=final_archive,
                metadata=final_metadata,
                sha256=final.sha256,
                manifest_sha256=final.manifest_sha256,
                size=final.size,
                reason=reason,
            )

    finally:
        os.close(fd)
