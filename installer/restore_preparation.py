"""Protected, non-destructive restore preparation."""

from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
import hashlib
import os
import stat
import tempfile

from installer.backup_archive_verification import (
    BackupArchiveVerificationError,
    VerifiedBackupArchive,
    verify_backup_archive,
    MAX_ARCHIVE_BYTES,
    _identity,
    _valid_digest,
)

from installer.backup_manifest import (
    _open_parent,
)

from installer.backup_session import (
    _validate_paths,
)

from installer.maintenance_lock import (
    MaintenanceLockError,
    runtime_instance_lock,
    _validate_root,
)

from installer.maintenance_integration import (
    MaintenanceIntegrationError,
    verify_maintenance_runtime,
    _root_identity,
)

from installer.installation_transaction import (
    preparation_transaction,
)


CHUNK_SIZE = 128 * 1024


class RestorePreparationError(ValueError):
    """Restore preparation cannot safely continue."""


@dataclass(frozen=True)
class PreparedRestore:
    program_root: Path
    runtime_root: Path
    control_root: Path
    snapshot_path: Path
    archive: VerifiedBackupArchive
    runtime_state: str
    runtime_lock_acquired: bool = True
    transaction_lock_acquired: bool = True
    archive_snapshot_verified: bool = True
    preparation_only: bool = True
    recreate_virtual_environment: bool = True
    process_evidence_verified: bool = False
    extraction_performed: bool = False
    program_modified: bool = False
    runtime_modified: bool = False
    restore_authorized: bool = False
    network_authorized: bool = False
    execution_performed: bool = False


def _require(condition, message):
    if not condition:
        raise RestorePreparationError(message)


def _validate_restore_paths(
    archive_path,
    program_root,
    runtime_root,
    control_root,
    staging_root,
):
    _validate_paths(
        program_root,
        runtime_root,
        control_root,
    )

    _validate_root(staging_root)

    _require(
        isinstance(archive_path, Path)
        and archive_path.is_absolute()
        and ".." not in archive_path.parts
        and archive_path.resolve() == archive_path,
        "Invalid restore archive path.",
    )

    for root in (
        program_root,
        runtime_root,
        control_root,
    ):
        _require(
            staging_root != root
            and staging_root not in root.parents
            and root not in staging_root.parents,
            "Restore staging overlaps existing data.",
        )

        _require(
            archive_path != root
            and root not in archive_path.parents,
            "Restore archive overlaps protected data.",
        )

    _require(
        staging_root not in archive_path.parents,
        "Restore archive overlaps staging.",
    )


def _copy_archive(
    source,
    destination,
    expected_sha256,
    progress,
):
    parent, name = _open_parent(
        source.parent,
        source.name,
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

        with os.fdopen(descriptor, "rb") as reader:
            before = os.fstat(reader.fileno())

            _require(
                stat.S_ISREG(before.st_mode)
                and before.st_uid == os.geteuid()
                and before.st_nlink == 1
                and stat.S_IMODE(before.st_mode) == 0o600
                and 0 < before.st_size <= MAX_ARCHIVE_BYTES,
                "Unsafe restore archive.",
            )

            output = os.open(
                destination,
                os.O_WRONLY
                | os.O_CREAT
                | os.O_EXCL
                | os.O_NOFOLLOW
                | os.O_CLOEXEC,
                0o600,
            )

            with os.fdopen(output, "wb") as writer:
                os.fchmod(writer.fileno(), 0o600)

                digest = hashlib.sha256()
                total = 0

                if progress is not None:
                    progress(
                        "restore_snapshot",
                        0,
                        before.st_size,
                    )

                while True:
                    chunk = reader.read(CHUNK_SIZE)

                    if not chunk:
                        break

                    total += len(chunk)

                    _require(
                        total <= before.st_size,
                        "Restore archive grew.",
                    )

                    writer.write(chunk)
                    digest.update(chunk)

                    if progress is not None:
                        progress(
                            "restore_snapshot",
                            total,
                            before.st_size,
                        )

                _require(
                    total == before.st_size,
                    "Incomplete restore snapshot.",
                )

                _require(
                    digest.hexdigest() == expected_sha256,
                    "Restore archive checksum mismatch.",
                )

                writer.flush()
                os.fsync(writer.fileno())

            after = os.fstat(reader.fileno())

            current = os.stat(
                name,
                dir_fd=parent,
                follow_symlinks=False,
            )

            _require(
                _identity(before) == _identity(after)
                and _identity(before) == _identity(current)
                and _identity(before)
                    == _identity(source.lstat()),
                "Restore source changed during copying.",
            )

    finally:
        os.close(parent)


def _validate_verified_archive(result, digest):
    _require(
        isinstance(result, VerifiedBackupArchive)
        and result.sha256 == digest
        and result.archive_hash_verified is True
        and result.manifest_hash_verified is True
        and result.member_hashes_verified is True
        and result.member_inventory_verified is True
        and result.external_digest_verified is True
        and result.extraction_performed is False
        and result.restore_authorized is False,
        "Verified restore archive required.",
    )


from installer.restore_shared_lock import restore_phase_lock


@contextmanager
def prepare_restore(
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
    """Prepare a verified restore snapshot without extraction."""

    _require(
        _valid_digest(expected_sha256),
        "External archive checksum required.",
    )

    _require(
        expected_manifest_sha256 is None
        or _valid_digest(expected_manifest_sha256),
        "Invalid expected manifest checksum.",
    )

    _require(
        progress is None or callable(progress),
        "Invalid progress callback.",
    )

    arguments = (
        archive_path,
        program_root,
        runtime_root,
        control_root,
        staging_root,
    )

    roots = (
        program_root,
        runtime_root,
        control_root,
        staging_root,
    )

    try:
        _validate_restore_paths(*arguments)

        identities = tuple(
            _root_identity(root)
            for root in roots
        )

        def verify_roots():
            _validate_restore_paths(*arguments)

            _require(
                tuple(
                    _root_identity(root)
                    for root in roots
                ) == identities,
                "Restore directory identity changed.",
            )

        with restore_phase_lock(
            runtime_root, reservation
        ):
            verify_roots()

            runtime_state = verify_maintenance_runtime(
                runtime_root
            )

            def verify_runtime():
                verify_roots()

                _require(
                    verify_maintenance_runtime(
                        runtime_root
                    ) == runtime_state,
                    "Runtime state changed.",
                )

            with preparation_transaction(
                control_root,
                "restore",
            ) as transaction:

                with tempfile.TemporaryDirectory(
                    prefix="restore-preparation-",
                    dir=staging_root,
                ) as temporary:

                    temporary_root = Path(temporary)
                    _validate_root(temporary_root)

                    snapshot = (
                        temporary_root
                        / "verified-backup.tar.gz"
                    )

                    _copy_archive(
                        archive_path,
                        snapshot,
                        expected_sha256,
                        progress,
                    )

                    verified = verify_backup_archive(
                        snapshot,
                        expected_sha256=expected_sha256,
                        expected_manifest_sha256=(
                            expected_manifest_sha256
                        ),
                        progress=progress,
                    )

                    _validate_verified_archive(
                        verified,
                        expected_sha256,
                    )

                    verify_runtime()

                    transaction.transition(
                        "preflight_verified"
                    )

                    yield PreparedRestore(
                        program_root=program_root,
                        runtime_root=runtime_root,
                        control_root=control_root,
                        snapshot_path=snapshot,
                        archive=verified,
                        runtime_state=runtime_state,
                    )

                    verify_runtime()

                    final = verify_backup_archive(
                        snapshot,
                        expected_sha256=expected_sha256,
                        expected_manifest_sha256=(
                            verified.manifest_sha256
                        ),
                    )

                    _validate_verified_archive(
                        final,
                        expected_sha256,
                    )

                    _require(
                        final == verified,
                        "Restore snapshot changed.",
                    )

                    verify_runtime()

                verify_runtime()

                transaction.transition(
                    "preparation_complete"
                )

    except RestorePreparationError:
        raise

    except (
        BackupArchiveVerificationError,
        MaintenanceLockError,
        MaintenanceIntegrationError,
        OSError,
        ValueError,
    ) as exc:
        raise RestorePreparationError(
            "Restore preparation failed."
        ) from exc
