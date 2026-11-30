"""Content verification and deterministic backup manifests."""

from dataclasses import dataclass
from pathlib import Path
import hashlib
import json
import os
import stat

from installer.backup_inventory import (
    BackupEntry,
    BackupInventoryError,
    inspect_backup_inventory,
)


CHUNK_SIZE = 128 * 1024
MAX_MANIFEST_BYTES = 256 * 1024 * 1024
MANIFEST_SCHEMA = 1


class BackupManifestError(ValueError):
    """Backup content verification failed."""


@dataclass(frozen=True)
class BackupManifestEntry:
    scope: str
    relative_path: str
    kind: str
    size: int
    mode: int
    sha256: str | None
    link_target: str | None


@dataclass(frozen=True)
class VerifiedBackupManifest:
    entries: tuple[BackupManifestEntry, ...]
    excluded: tuple[str, ...]
    total_bytes: int
    file_count: int
    directory_count: int
    symlink_count: int
    document: bytes
    sha256: str
    content_hashes_verified: bool = True
    inventory_revalidated: bool = True
    runtime_lock_verified: bool = False
    archive_verified: bool = False
    authenticity_verified: bool = False
    backup_created: bool = False
    restore_authorized: bool = False
    network_authorized: bool = False


def _entry_identity(entry):
    return (
        entry.device,
        entry.inode,
        entry.mode,
        entry.size,
        entry.modified_ns,
        entry.changed_ns,
    )


def _file_identity(info):
    return (
        info.st_dev,
        info.st_ino,
        stat.S_IMODE(info.st_mode),
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def _open_directory(root):
    if (
        not isinstance(root, Path)
        or not root.is_absolute()
        or root == Path("/")
        or ".." in root.parts
    ):
        raise BackupManifestError(
            "Invalid backup directory."
        )

    flags = (
        os.O_RDONLY
        | os.O_DIRECTORY
        | os.O_NOFOLLOW
        | os.O_CLOEXEC
    )

    descriptor = os.open("/", flags)

    try:
        for part in root.parts[1:]:
            child = os.open(
                part,
                flags,
                dir_fd=descriptor,
            )

            os.close(descriptor)
            descriptor = child

        return descriptor

    except BaseException:
        os.close(descriptor)
        raise


def _open_parent(root, relative_path):
    if not isinstance(relative_path, str):
        raise BackupManifestError(
            "Invalid relative backup path."
        )

    parts = relative_path.split("/")

    if any(
        not part
        or part in {".", ".."}
        or "\\" in part
        or any(
            ord(character) < 32
            or ord(character) == 127
            for character in part
        )
        for part in parts
    ):
        raise BackupManifestError(
            "Unsafe relative backup path."
        )

    descriptor = _open_directory(root)

    flags = (
        os.O_RDONLY
        | os.O_DIRECTORY
        | os.O_NOFOLLOW
        | os.O_CLOEXEC
    )

    try:
        for part in parts[:-1]:
            child = os.open(
                part,
                flags,
                dir_fd=descriptor,
            )

            os.close(descriptor)
            descriptor = child

        return descriptor, parts[-1]

    except BaseException:
        os.close(descriptor)
        raise


def _hash_file(root, entry):
    if (
        not isinstance(entry, BackupEntry)
        or entry.kind != "file"
        or type(entry.size) is not int
        or entry.size < 0
    ):
        raise BackupManifestError(
            "Invalid file inventory entry."
        )

    parent, name = _open_parent(
        root,
        entry.relative_path,
    )

    try:
        descriptor = os.open(
            name,
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_NONBLOCK
            | os.O_CLOEXEC,
            dir_fd=parent,
        )

        try:
            before = os.fstat(descriptor)

            if (
                not stat.S_ISREG(before.st_mode)
                or _file_identity(before)
                    != _entry_identity(entry)
            ):
                raise BackupManifestError(
                    "Backup file changed before reading."
                )

            digest = hashlib.sha256()
            total = 0

            while True:
                chunk = os.read(
                    descriptor,
                    CHUNK_SIZE,
                )

                if not chunk:
                    break

                total += len(chunk)

                if total > entry.size:
                    raise BackupManifestError(
                        "Backup file grew during reading."
                    )

                digest.update(chunk)

            after = os.fstat(descriptor)

            current = os.stat(
                name,
                dir_fd=parent,
                follow_symlinks=False,
            )

            if (
                total != entry.size
                or _file_identity(before)
                    != _file_identity(after)
                or _file_identity(before)
                    != _file_identity(current)
            ):
                raise BackupManifestError(
                    "Backup file changed during reading."
                )

            return digest.hexdigest()

        finally:
            os.close(descriptor)

    finally:
        os.close(parent)


def _canonical_document(entries, inventory):
    payload = {
        "schema": MANIFEST_SCHEMA,
        "format": "speedy-oscam-build-backup",
        "hash_algorithm": "sha256",
        "total_bytes": inventory.total_bytes,
        "file_count": inventory.file_count,
        "directory_count": inventory.directory_count,
        "symlink_count": inventory.symlink_count,
        "excluded": list(inventory.excluded),
        "entries": [
            {
                "scope": entry.scope,
                "path": entry.relative_path,
                "kind": entry.kind,
                "size": entry.size,
                "mode": entry.mode,
                "sha256": entry.sha256,
                "link_target": entry.link_target,
            }
            for entry in entries
        ],
    }

    document = (
        json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        ).encode("ascii")
        + b"\n"
    )

    if len(document) > MAX_MANIFEST_BYTES:
        raise BackupManifestError(
            "Backup manifest size limit exceeded."
        )

    return document


def prepare_backup_manifest(
    program_root,
    runtime_root,
    *,
    progress=None,
):
    """Hash inventoried files without creating a backup."""

    if progress is not None and not callable(progress):
        raise BackupManifestError(
            "Invalid progress callback."
        )

    try:
        inventory = inspect_backup_inventory(
            program_root,
            runtime_root,
        )

        roots = {
            "program": program_root,
            "runtime": runtime_root,
        }

        entries = []
        completed = 0

        if progress is not None:
            progress(
                "backup_hashing",
                completed,
                inventory.file_count,
            )

        for entry in inventory.entries:
            digest = None

            if entry.kind == "file":
                digest = _hash_file(
                    roots[entry.scope],
                    entry,
                )

                completed += 1

                if progress is not None:
                    progress(
                        "backup_hashing",
                        completed,
                        inventory.file_count,
                    )

            elif entry.kind not in {
                "directory",
                "symlink",
            }:
                raise BackupManifestError(
                    "Unsupported backup entry."
                )

            entries.append(
                BackupManifestEntry(
                    scope=entry.scope,
                    relative_path=entry.relative_path,
                    kind=entry.kind,
                    size=entry.size,
                    mode=entry.mode,
                    sha256=digest,
                    link_target=entry.link_target,
                )
            )

        if completed != inventory.file_count:
            raise BackupManifestError(
                "Backup file count mismatch."
            )

        if progress is not None:
            progress(
                "backup_inventory_verification",
                0,
                1,
            )

        final_inventory = inspect_backup_inventory(
            program_root,
            runtime_root,
        )

        if final_inventory != inventory:
            raise BackupManifestError(
                "Backup inventory changed."
            )

        entries = tuple(entries)

        document = _canonical_document(
            entries,
            inventory,
        )

        if progress is not None:
            progress(
                "backup_inventory_verification",
                1,
                1,
            )

        # A callback must not invalidate the final
        # inventory verification.

        if inspect_backup_inventory(
            program_root,
            runtime_root,
        ) != inventory:
            raise BackupManifestError(
                "Backup inventory changed before completion."
            )

        return VerifiedBackupManifest(
            entries=entries,
            excluded=inventory.excluded,
            total_bytes=inventory.total_bytes,
            file_count=inventory.file_count,
            directory_count=inventory.directory_count,
            symlink_count=inventory.symlink_count,
            document=document,
            sha256=hashlib.sha256(
                document
            ).hexdigest(),
        )

    except BackupManifestError:
        raise

    except (
        BackupInventoryError,
        OSError,
        ValueError,
        RuntimeError,
        UnicodeError,
    ) as exc:
        raise BackupManifestError(
            "Backup manifest preparation failed."
        ) from exc


def verify_restored_backup_manifest(
    program_root,
    runtime_root,
    expected_document,
    expected_manifest_sha256,
):
    """Verify restored inventory against a bound backup manifest.

    Read-only evidence. Does not authorize restoration or startup.
    """

    import hashlib
    import hmac
    import json
    import re

    from installer.backup_archive_verification import (
        _parse_manifest,
    )

    if (
        type(expected_document) is not bytes
        or type(expected_manifest_sha256) is not str
        or re.fullmatch(
            r"[0-9a-f]{64}",
            expected_manifest_sha256,
        ) is None
    ):
        raise BackupManifestError(
            "Invalid expected backup manifest."
        )

    digest = hashlib.sha256(
        expected_document
    ).hexdigest()

    if not hmac.compare_digest(
        digest,
        expected_manifest_sha256,
    ):
        raise BackupManifestError(
            "Expected backup manifest digest mismatch."
        )

    try:
        _parse_manifest(expected_document)

        expected = json.loads(expected_document)

        first = prepare_backup_manifest(
            program_root,
            runtime_root,
        )

        actual = json.loads(first.document)

        # Exclusions describe intentionally omitted paths.
        # They are not part of the restored file inventory.

        expected.pop("excluded", None)
        actual.pop("excluded", None)

        if actual != expected:
            raise BackupManifestError(
                "Restored backup inventory mismatch."
            )

        second = prepare_backup_manifest(
            program_root,
            runtime_root,
        )

        if first != second:
            raise BackupManifestError(
                "Restored inventory changed during verification."
            )

        return second

    except BackupManifestError:
        raise

    except Exception as exc:
        raise BackupManifestError(
            "Restored backup verification failed."
        ) from exc
