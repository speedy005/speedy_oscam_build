"""Temporary compressed backup archive preparation."""

from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
import gzip
import hashlib
import io
import os
import stat
import tarfile
import tempfile

from installer.backup_inventory import (
    BackupInventoryError,
    inspect_backup_inventory,
)

from installer.backup_manifest import (
    BackupManifestError,
    _open_parent,
    _entry_identity,
    _file_identity,
)

from installer.backup_session import (
    BackupSessionError,
    prepare_backup_session,
)

from installer.maintenance_lock import (
    MaintenanceLockError,
    _validate_root,
)

from installer.maintenance_integration import (
    _root_identity,
)


CHUNK_SIZE = 128 * 1024

MANIFEST_NAME = "backup-manifest.json"
CHECKSUM_NAME = "backup-manifest.sha256"


class BackupArchiveError(ValueError):
    """Temporary backup archive preparation failed."""


@dataclass(frozen=True)
class PreparedBackupArchive:
    path: Path
    size: int
    sha256: str
    manifest_sha256: str
    file_count: int
    directory_count: int
    symlink_count: int
    total_bytes: int
    compression: str = "gzip"
    archive_format: str = "tar"
    temporary_only: bool = True
    source_hashes_verified: bool = True
    runtime_lock_acquired: bool = True
    independent_archive_verified: bool = False
    authenticity_verified: bool = False
    publication_authorized: bool = False
    restore_authorized: bool = False
    network_authorized: bool = False


class _HashingReader:
    """Hash exactly the bytes consumed by the archive writer."""

    def __init__(self, stream, expected_size):
        self.stream = stream
        self.expected_size = expected_size
        self.total = 0
        self.digest = hashlib.sha256()

    def read(self, size=-1):
        remaining = self.expected_size - self.total

        if size < 0:
            size = remaining

        data = self.stream.read(
            min(size, remaining)
        )

        self.total += len(data)
        self.digest.update(data)

        return data


def _tar_info(name, mode, kind, size=0, target=None):
    info = tarfile.TarInfo(name)

    info.uid = 0
    info.gid = 0
    info.uname = ""
    info.gname = ""
    info.mtime = 0
    info.mode = mode & 0o777

    if kind == "file":
        info.type = tarfile.REGTYPE
        info.size = size

    elif kind == "directory":
        info.type = tarfile.DIRTYPE
        info.size = 0

    elif kind == "symlink":
        info.type = tarfile.SYMTYPE
        info.size = 0
        info.linkname = target

    else:
        raise BackupArchiveError(
            "Unsupported archive entry."
        )

    return info


def _add_bytes(archive, name, content):
    info = _tar_info(
        name,
        0o600,
        "file",
        len(content),
    )

    archive.addfile(
        info,
        io.BytesIO(content),
    )


def _add_verified_file(
    archive,
    root,
    entry,
    inventory_entry,
):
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

        with os.fdopen(
            descriptor,
            "rb",
        ) as stream:

            before = os.fstat(
                stream.fileno()
            )

            if (
                not stat.S_ISREG(before.st_mode)
                or _file_identity(before)
                    != _entry_identity(inventory_entry)
                or before.st_size != entry.size
            ):
                raise BackupArchiveError(
                    "Archive source file changed."
                )

            reader = _HashingReader(
                stream,
                entry.size,
            )

            info = _tar_info(
                f"{entry.scope}/{entry.relative_path}",
                entry.mode,
                "file",
                entry.size,
            )

            archive.addfile(info, reader)

            if (
                reader.total != entry.size
                or reader.digest.hexdigest()
                    != entry.sha256
                or stream.read(1)
            ):
                raise BackupArchiveError(
                    "Archived content hash mismatch."
                )

            after = os.fstat(
                stream.fileno()
            )

            current = os.stat(
                name,
                dir_fd=parent,
                follow_symlinks=False,
            )

            if (
                _file_identity(before)
                    != _file_identity(after)
                or _file_identity(before)
                    != _file_identity(current)
            ):
                raise BackupArchiveError(
                    "Archive source changed during writing."
                )

    finally:
        os.close(parent)


def _validate_destination(
    program_root,
    runtime_root,
    control_root,
    archive_root,
):
    try:
        _validate_root(archive_root)

        for root in (
            program_root,
            runtime_root,
            control_root,
        ):
            if (
                not isinstance(root, Path)
                or not root.is_absolute()
                or root.resolve() != root
            ):
                raise BackupArchiveError(
                    "Invalid archive source root."
                )

            if (
                archive_root == root
                or archive_root in root.parents
                or root in archive_root.parents
            ):
                raise BackupArchiveError(
                    "Archive destination overlaps source."
                )

    except BackupArchiveError:
        raise

    except (
        MaintenanceLockError,
        OSError,
        ValueError,
        RuntimeError,
    ) as exc:
        raise BackupArchiveError(
            "Unsafe archive destination."
        ) from exc


def _measure_archive(path):
    descriptor = os.open(
        path,
        os.O_RDONLY
        | os.O_NOFOLLOW
        | os.O_NONBLOCK
        | os.O_CLOEXEC,
    )

    with os.fdopen(
        descriptor,
        "rb",
    ) as stream:

        before = os.fstat(
            stream.fileno()
        )

        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_uid != os.geteuid()
            or before.st_nlink != 1
            or stat.S_IMODE(before.st_mode) != 0o600
            or before.st_size <= 0
        ):
            raise BackupArchiveError(
                "Unsafe temporary archive."
            )

        digest = hashlib.sha256()
        total = 0

        while True:
            data = stream.read(CHUNK_SIZE)

            if not data:
                break

            total += len(data)

            if total > before.st_size:
                raise BackupArchiveError(
                    "Temporary archive grew."
                )

            digest.update(data)

        after = os.fstat(
            stream.fileno()
        )

        current = path.lstat()

        if (
            total != before.st_size
            or _file_identity(before)
                != _file_identity(after)
            or _file_identity(before)
                != _file_identity(current)
            or after.st_nlink != 1
            or current.st_nlink != 1
        ):
            raise BackupArchiveError(
                "Temporary archive changed."
            )

        return total, digest.hexdigest()


def _write_archive(
    path,
    session,
    inventory,
    compression_level,
    progress,
):
    manifest = session.manifest

    roots = {
        "program": session.program_root,
        "runtime": session.runtime_root,
    }

    indexed = {
        (entry.scope, entry.relative_path): entry
        for entry in inventory.entries
    }

    if len(indexed) != len(manifest.entries):
        raise BackupArchiveError(
            "Archive inventory mismatch."
        )

    descriptor = os.open(
        path,
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | os.O_NOFOLLOW
        | os.O_CLOEXEC,
        0o600,
    )

    with os.fdopen(
        descriptor,
        "wb",
    ) as raw:

        os.fchmod(raw.fileno(), 0o600)

        with gzip.GzipFile(
            filename="",
            mode="wb",
            compresslevel=compression_level,
            fileobj=raw,
            mtime=0,
        ) as compressed:

            with tarfile.open(
                fileobj=compressed,
                mode="w|",
                format=tarfile.PAX_FORMAT,
            ) as archive:

                _add_bytes(
                    archive,
                    MANIFEST_NAME,
                    manifest.document,
                )

                _add_bytes(
                    archive,
                    CHECKSUM_NAME,
                    (
                        manifest.sha256
                        + "\n"
                    ).encode("ascii"),
                )

                for scope in (
                    "program",
                    "runtime",
                ):
                    archive.addfile(
                        _tar_info(
                            scope,
                            0o700,
                            "directory",
                        )
                    )

                completed = 0
                total = len(manifest.entries)

                if progress is not None:
                    progress(
                        "backup_archiving",
                        completed,
                        total,
                    )

                for entry in manifest.entries:
                    key = (
                        entry.scope,
                        entry.relative_path,
                    )

                    original = indexed.get(key)

                    if original is None or (
                        original.kind != entry.kind
                        or original.mode != entry.mode
                        or original.size != entry.size
                        or original.link_target
                            != entry.link_target
                    ):
                        raise BackupArchiveError(
                            "Archive entry mismatch."
                        )

                    if entry.mode & 0o7000:
                        raise BackupArchiveError(
                            "Special permission bits require review."
                        )

                    if entry.kind == "file":
                        _add_verified_file(
                            archive,
                            roots[entry.scope],
                            entry,
                            original,
                        )

                    else:
                        archive.addfile(
                            _tar_info(
                                f"{entry.scope}/{entry.relative_path}",
                                entry.mode,
                                entry.kind,
                                target=entry.link_target,
                            )
                        )

                    completed += 1

                    if progress is not None:
                        progress(
                            "backup_archiving",
                            completed,
                            total,
                        )

        raw.flush()
        os.fsync(raw.fileno())


@contextmanager
def prepare_backup_archive(
    program_root,
    runtime_root,
    control_root,
    archive_root,
    *,
    compression_level=6,
    progress=None,
    reservation=None,
):
    """Prepare an unpublished archive under shared locks.

    The temporary archive is removed when the context ends.
    This function does not publish or restore backups.
    """

    if (
        type(compression_level) is not int
        or not 0 <= compression_level <= 9
    ):
        raise BackupArchiveError(
            "Invalid compression level."
        )

    if progress is not None and not callable(progress):
        raise BackupArchiveError(
            "Invalid progress callback."
        )

    _validate_destination(
        program_root,
        runtime_root,
        control_root,
        archive_root,
    )

    destination_identity = _root_identity(
        archive_root
    )

    try:
        with tempfile.TemporaryDirectory(
            prefix="backup-preparation-",
            dir=archive_root,
        ) as temporary:

            temporary_root = Path(temporary)
            _validate_root(temporary_root)

            path = (
                temporary_root
                / "speedy-oscam-backup.tar.gz"
            )

            with prepare_backup_session(
                program_root,
                runtime_root,
                control_root,
                progress=progress,
                **(
                    {"reservation": reservation}
                    if reservation is not None
                    else {}
                ),
            ) as session:

                inventory = inspect_backup_inventory(
                    program_root,
                    runtime_root,
                )

                _write_archive(
                    path,
                    session,
                    inventory,
                    compression_level,
                    progress,
                )

                if inspect_backup_inventory(
                    program_root,
                    runtime_root,
                ) != inventory:
                    raise BackupArchiveError(
                        "Source inventory changed."
                    )

                size, digest = _measure_archive(path)

                if (
                    _root_identity(archive_root)
                    != destination_identity
                ):
                    raise BackupArchiveError(
                        "Archive destination changed."
                    )

                yield PreparedBackupArchive(
                    path=path,
                    size=size,
                    sha256=digest,
                    manifest_sha256=session.manifest.sha256,
                    file_count=session.manifest.file_count,
                    directory_count=session.manifest.directory_count,
                    symlink_count=session.manifest.symlink_count,
                    total_bytes=session.manifest.total_bytes,
                )

                if _measure_archive(path) != (
                    size,
                    digest,
                ):
                    raise BackupArchiveError(
                        "Temporary archive was modified."
                    )

                if (
                    _root_identity(archive_root)
                    != destination_identity
                ):
                    raise BackupArchiveError(
                        "Archive destination changed."
                    )

                # Remove the temporary archive before
                # the backup transaction completes.

                path.unlink()

    except BackupArchiveError:
        raise

    except (
        BackupSessionError,
        BackupInventoryError,
        BackupManifestError,
        MaintenanceLockError,
        OSError,
        tarfile.TarError,
        ValueError,
    ) as exc:
        raise BackupArchiveError(
            "Temporary archive preparation failed."
        ) from exc
