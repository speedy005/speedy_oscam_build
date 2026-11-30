"""Isolated extraction of verified standalone backups."""

from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
import hashlib
import os
import shutil
import stat
import tarfile
import tempfile

from installer.restore_preparation import (
    RestorePreparationError,
    prepare_restore,
)

from installer.backup_archive_verification import (
    BackupArchiveVerificationError,
    verify_backup_archive,
    _parse_manifest,
    _verify_metadata,
    _read_metadata,
    _identity,
)

from installer.backup_manifest import (
    MAX_MANIFEST_BYTES,
    prepare_backup_manifest,
    _open_parent,
)

from installer.backup_archive import (
    MANIFEST_NAME,
    CHECKSUM_NAME,
)

from installer.maintenance_lock import (
    _validate_root,
)


CHUNK_SIZE = 128 * 1024
MIN_FREE_RESERVE = 16 * 1024 * 1024


class RestoreExtractionError(ValueError):
    """Isolated restore extraction failed."""


@dataclass(frozen=True)
class ExtractedRestore:
    staging_root: Path
    program_root: Path
    runtime_root: Path
    archive_sha256: str
    manifest_sha256: str
    file_count: int
    directory_count: int
    symlink_count: int
    total_bytes: int
    runtime_lock_acquired: bool = True
    transaction_lock_acquired: bool = True
    extraction_performed: bool = True
    extracted_content_verified: bool = True
    temporary_only: bool = True
    production_modified: bool = False
    restore_authorized: bool = False
    rollback_performed: bool = False
    network_authorized: bool = False
    execution_performed: bool = False


def _require(condition, message):
    if not condition:
        raise RestoreExtractionError(message)


def _check_space(root, archive):
    free = shutil.disk_usage(root).free

    required = (
        archive.total_bytes
        + (
            archive.file_count
            + archive.directory_count
            + archive.symlink_count
        ) * 4096
        + MIN_FREE_RESERVE
    )

    _require(
        free >= required,
        "Insufficient restore staging space.",
    )


def _write_file(
    archive,
    member,
    root,
    entry,
):
    parent, name = _open_parent(
        root,
        entry["path"],
    )

    try:
        descriptor = os.open(
            name,
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | os.O_NOFOLLOW
            | os.O_CLOEXEC,
            0o600,
            dir_fd=parent,
        )

        with os.fdopen(descriptor, "wb") as output:
            digest = hashlib.sha256()
            total = 0

            with archive.extractfile(member) as source:
                while True:
                    chunk = source.read(CHUNK_SIZE)

                    if not chunk:
                        break

                    total += len(chunk)

                    _require(
                        total <= entry["size"],
                        "Extracted file exceeds expected size.",
                    )

                    output.write(chunk)
                    digest.update(chunk)

            _require(
                total == entry["size"]
                and digest.hexdigest() == entry["sha256"],
                "Extracted file checksum mismatch.",
            )

            output.flush()

            os.fchmod(
                output.fileno(),
                entry["mode"],
            )

            os.fsync(output.fileno())

    finally:
        os.close(parent)


def _create_directory(root, entry):
    parent, name = _open_parent(
        root,
        entry["path"],
    )

    try:
        os.mkdir(
            name,
            mode=0o700,
            dir_fd=parent,
        )

    finally:
        os.close(parent)


def _create_symlink(root, entry):
    parent, name = _open_parent(
        root,
        entry["path"],
    )

    try:
        os.symlink(
            entry["link_target"],
            name,
            dir_fd=parent,
        )

    finally:
        os.close(parent)


def _apply_directory_mode(root, entry):
    parent, name = _open_parent(
        root,
        entry["path"],
    )

    try:
        descriptor = os.open(
            name,
            os.O_RDONLY
            | os.O_DIRECTORY
            | os.O_NOFOLLOW
            | os.O_CLOEXEC,
            dir_fd=parent,
        )

        try:
            os.fchmod(
                descriptor,
                entry["mode"],
            )

            os.fsync(descriptor)

        finally:
            os.close(descriptor)

    finally:
        os.close(parent)


def _extract_snapshot(
    prepared,
    program,
    runtime,
    progress,
):
    roots = {
        "program": program,
        "runtime": runtime,
    }

    parent, name = _open_parent(
        prepared.snapshot_path.parent,
        prepared.snapshot_path.name,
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

        with os.fdopen(descriptor, "rb") as source:
            before = os.fstat(source.fileno())

            _require(
                stat.S_ISREG(before.st_mode)
                and before.st_uid == os.geteuid()
                and before.st_nlink == 1
                and stat.S_IMODE(before.st_mode) == 0o600
                and before.st_size == prepared.archive.size,
                "Unsafe restore snapshot.",
            )

            with tarfile.open(
                fileobj=source,
                mode="r|gz",
            ) as archive:

                raw = _read_metadata(
                    archive,
                    MANIFEST_NAME,
                    MAX_MANIFEST_BYTES,
                )

                checksum = _read_metadata(
                    archive,
                    CHECKSUM_NAME,
                    65,
                )

                digest = hashlib.sha256(
                    raw
                ).hexdigest()

                _require(
                    digest == prepared.archive.manifest_sha256
                    and checksum == (
                        digest + "\n"
                    ).encode("ascii"),
                    "Restore manifest changed.",
                )

                document, entries = _parse_manifest(raw)

                for scope in ("program", "runtime"):
                    _verify_metadata(
                        archive.next(),
                        scope,
                        "directory",
                        0o700,
                        0,
                    )

                directories = []
                links = []

                total = len(entries)

                if progress is not None:
                    progress(
                        "restore_extraction",
                        0,
                        total,
                    )

                for completed, entry in enumerate(
                    entries.values(),
                    start=1,
                ):
                    member = archive.next()

                    _verify_metadata(
                        member,
                        entry["scope"]
                        + "/"
                        + entry["path"],
                        entry["kind"],
                        entry["mode"],
                        entry["size"],
                    )

                    root = roots[entry["scope"]]

                    if entry["kind"] == "file":
                        _write_file(
                            archive,
                            member,
                            root,
                            entry,
                        )

                    elif entry["kind"] == "directory":
                        _create_directory(root, entry)
                        directories.append((root, entry))

                    elif entry["kind"] == "symlink":
                        _require(
                            member.linkname
                                == entry["link_target"],
                            "Restore link target mismatch.",
                        )

                        links.append((root, entry))

                    if progress is not None:
                        progress(
                            "restore_extraction",
                            completed,
                            total,
                        )

                _require(
                    archive.next() is None,
                    "Unexpected restore archive member.",
                )

                # Create links only after all regular
                # files and directories are written.

                for root, entry in links:
                    _create_symlink(root, entry)

                # Apply final directory permissions
                # from deepest directory to root.

                for root, entry in reversed(directories):
                    _apply_directory_mode(root, entry)

            after = os.fstat(source.fileno())

            current = os.stat(
                name,
                dir_fd=parent,
                follow_symlinks=False,
            )

            _require(
                _identity(before) == _identity(after)
                and _identity(before) == _identity(current),
                "Restore snapshot changed during extraction.",
            )

    finally:
        os.close(parent)

    return document


def _verify_extracted(program, runtime, document):
    result = prepare_backup_manifest(
        program,
        runtime,
    )

    actual = [
        {
            "scope": entry.scope,
            "path": entry.relative_path,
            "kind": entry.kind,
            "size": entry.size,
            "mode": entry.mode,
            "sha256": entry.sha256,
            "link_target": entry.link_target,
        }
        for entry in result.entries
    ]

    _require(
        actual == document["entries"]
        and result.total_bytes == document["total_bytes"]
        and result.file_count == document["file_count"]
        and result.directory_count == document["directory_count"]
        and result.symlink_count == document["symlink_count"]
        and not result.excluded,
        "Extracted restore inventory mismatch.",
    )


@contextmanager
def prepare_extracted_restore(
    archive_path,
    program_root,
    runtime_root,
    control_root,
    staging_root,
    *,
    expected_sha256,
    expected_manifest_sha256=None,
    progress=None,
    reservation=None,
):
    """Extract only into temporary private directories."""

    try:
        with prepare_restore(
            archive_path,
            program_root,
            runtime_root,
            control_root,
            staging_root,
            expected_sha256=expected_sha256,
            expected_manifest_sha256=(
                expected_manifest_sha256
            ),
            progress=progress,
            reservation=reservation,
        ) as prepared:

            _check_space(
                staging_root,
                prepared.archive,
            )

            with tempfile.TemporaryDirectory(
                prefix="restore-extraction-",
                dir=staging_root,
            ) as temporary:

                root = Path(temporary)
                _validate_root(root)

                program = root / "program"
                runtime = root / "runtime"

                program.mkdir(mode=0o700)
                runtime.mkdir(mode=0o700)

                document = _extract_snapshot(
                    prepared,
                    program,
                    runtime,
                    progress,
                )

                verified = verify_backup_archive(
                    prepared.snapshot_path,
                    expected_sha256=expected_sha256,
                    expected_manifest_sha256=(
                        prepared.archive.manifest_sha256
                    ),
                )

                _require(
                    verified == prepared.archive,
                    "Restore snapshot verification changed.",
                )

                _verify_extracted(
                    program,
                    runtime,
                    document,
                )

                yield ExtractedRestore(
                    staging_root=root,
                    program_root=program,
                    runtime_root=runtime,
                    archive_sha256=verified.sha256,
                    manifest_sha256=verified.manifest_sha256,
                    file_count=verified.file_count,
                    directory_count=verified.directory_count,
                    symlink_count=verified.symlink_count,
                    total_bytes=verified.total_bytes,
                )

                _verify_extracted(
                    program,
                    runtime,
                    document,
                )

    except RestoreExtractionError:
        raise

    except RestorePreparationError as exc:
        # Preserve extraction-specific failures wrapped
        # by the outer restore preparation context.
        cause = exc.__cause__

        if isinstance(cause, RestoreExtractionError):
            raise cause from None

        raise RestoreExtractionError(
            "Isolated restore extraction failed."
        ) from exc

    except (
        BackupArchiveVerificationError,
        OSError,
        ValueError,
        tarfile.TarError,
        EOFError,
    ) as exc:
        raise RestoreExtractionError(
            "Isolated restore extraction failed."
        ) from exc
