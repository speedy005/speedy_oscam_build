"""Reverify the backup bound to completed update preparation."""

from dataclasses import dataclass
from pathlib import Path

from installer.backup_catalog import BackupCatalogEntry
from installer.backup_restore_service import BackupRestoreService
from installer.shared_runtime_reservation import (
    SharedRuntimeReservation,
)

from updater.update_backup import _validate_backup
from updater.update_recovery_binding import (
    reverify_update_recovery_binding,
)


class UpdateRecoveryBackupError(ValueError):
    """The bound safety backup could not be reverified."""


@dataclass(frozen=True)
class VerifiedRecoveryBackup:
    transaction_id: str
    journal_sha256: str
    preparation_sha256: str
    program_root: Path
    runtime_root: Path
    archive_root: Path
    backup: BackupCatalogEntry
    backup_reverified: bool = True
    runtime_reserved: bool = True
    evidence_only: bool = True
    rollback_verified: bool = False
    release_authentication_verified: bool = False
    exchange_authorized: bool = False
    recovery_authorized: bool = False
    startup_authorized: bool = False
    update_authorized: bool = False
    update_performed: bool = False
    production_authorized: bool = False


def _require(condition, message):
    if not condition:
        raise UpdateRecoveryBackupError(message)


def _validate_roots(control_root, service, record):
    _require(
        type(service) is BackupRestoreService,
        "Shared backup service required.",
    )

    _require(
        str(service.program_root) == record.program_root
        and str(service.runtime_root) == record.runtime_root
        and str(service.archive_root) == record.archive_root,
        "Recovery backup root mismatch.",
    )

    roots = (
        control_root,
        service.program_root,
        service.runtime_root,
        service.control_root,
        service.archive_root,
    )

    identities = []

    for root in roots:
        _require(
            isinstance(root, Path)
            and root.is_absolute()
            and root != Path("/")
            and ".." not in root.parts
            and root.resolve(strict=True) == root
            and root.is_dir(),
            "Invalid recovery backup directory.",
        )

        info = root.lstat()

        identities.append(
            (info.st_dev, info.st_ino, info.st_mode)
        )

    for index, root in enumerate(roots):
        for other in roots[index + 1:]:
            _require(
                root != other
                and root not in other.parents
                and other not in root.parents,
                "Overlapping recovery backup directories.",
            )

    return tuple(identities)


def _verify_entry(entry, service, record):
    _require(
        type(entry) is BackupCatalogEntry,
        "Invalid recovery backup catalog entry.",
    )

    _validate_backup(entry, service)

    _require(
        entry.backup_id == record.backup_id
        and entry.sha256 == record.archive_sha256
        and entry.manifest_sha256
            == record.backup_manifest_sha256
        and entry.size == record.archive_size,
        "Persistent recovery backup metadata mismatch.",
    )

    return entry


def verify_recovery_backup(
    control_root,
    binding,
    service,
    reservation,
):
    """Reverify existing backup evidence under runtime ownership.

    No backup creation, restoration or update authorization.
    """

    try:
        _require(
            type(reservation) is SharedRuntimeReservation,
            "Active runtime reservation required.",
        )

        _require(
            type(service) is BackupRestoreService,
            "Shared backup service required.",
        )

        reservation.verify(service.runtime_root)

        current = reverify_update_recovery_binding(
            control_root, binding
        )

        record = current.record

        identities = _validate_roots(
            control_root, service, record
        )

        reservation.verify(service.runtime_root)

        first = _verify_entry(
            service.verify(record.backup_id),
            service,
            record,
        )

        reservation.verify(service.runtime_root)

        reverify_update_recovery_binding(
            control_root, current
        )

        second = _verify_entry(
            service.verify(record.backup_id),
            service,
            record,
        )

        _require(
            first == second,
            "Recovery backup changed during verification.",
        )

        _require(
            _validate_roots(
                control_root, service, record
            ) == identities,
            "Recovery backup directory identity changed.",
        )

        reverify_update_recovery_binding(
            control_root, current
        )

        reservation.verify(service.runtime_root)

        return VerifiedRecoveryBackup(
            transaction_id=current.transaction_id,
            journal_sha256=current.journal_sha256,
            preparation_sha256=current.preparation_sha256,
            program_root=service.program_root,
            runtime_root=service.runtime_root,
            archive_root=service.archive_root,
            backup=second,
        )

    except UpdateRecoveryBackupError:
        raise

    except Exception as exc:
        raise UpdateRecoveryBackupError(
            "Recovery backup verification failed."
        ) from exc


def reverify_recovery_backup(
    control_root,
    binding,
    service,
    reservation,
    evidence,
):
    """Reject stale or modified recovery backup evidence."""

    _require(
        type(evidence) is VerifiedRecoveryBackup,
        "Verified recovery backup required.",
    )

    current = verify_recovery_backup(
        control_root,
        binding,
        service,
        reservation,
    )

    _require(
        evidence == current,
        "Recovery backup evidence changed.",
    )

    for name, value in vars(current).items():
        _require(
            type(getattr(evidence, name)) is type(value),
            "Invalid recovery backup evidence field type.",
        )

    _require(
        type(evidence.backup) is BackupCatalogEntry,
        "Invalid nested recovery backup evidence.",
    )

    for name, value in vars(current.backup).items():
        _require(
            type(getattr(evidence.backup, name))
                is type(value),
            "Invalid nested backup field type.",
        )

    return current


def require_recovery_backup_authorization(evidence):
    """Production execution remains unavailable."""

    raise UpdateRecoveryBackupError(
        "Production recovery backup authorization unavailable."
    )


def verify_interrupted_update_backup(
    control_root,
    transaction_control_root,
    service,
    reservation,
    *,
    simulate=False,
):
    """Bind an interrupted update to its original verified backup."""

    from updater.update_recovery_storage import (
        read_recovery_journal,
    )

    from updater.update_recovery_binding import (
        inspect_completed_update_preparation,
    )

    _require(
        simulate is True,
        "Explicit recovery simulation required.",
    )

    try:
        journal = read_recovery_journal(
            transaction_control_root
        )

        _require(
            journal is not None
            and journal.state in (
                "startup_blocked",
                "exchange_started",
                "exchange_verified",
                "recovery_required",
                "rollback_started",
                "rollback_verified",
            "rolled_back",),
            "Interrupted update required.",
        )

        binding = inspect_completed_update_preparation(
            control_root
        )

        _require(
            journal.transaction_id
                == binding.transaction_id
            and journal.journal_sha256
                == binding.journal_sha256
            and journal.preparation_sha256
                == binding.preparation_sha256,
            "Interrupted update binding mismatch.",
        )

        evidence = verify_recovery_backup(
            control_root,
            binding,
            service,
            reservation,
        )

        _require(
            evidence.transaction_id
                == journal.transaction_id
            and evidence.journal_sha256
                == journal.journal_sha256
            and evidence.preparation_sha256
                == journal.preparation_sha256,
            "Interrupted backup binding mismatch.",
        )

        _require(
            read_recovery_journal(
                transaction_control_root
            ) == journal,
            "Interrupted journal changed.",
        )

        reverify_recovery_backup(
            control_root,
            binding,
            service,
            reservation,
            evidence,
        )

        _require(
            read_recovery_journal(
                transaction_control_root
            ) == journal,
            "Interrupted journal changed.",
        )

        return evidence

    except UpdateRecoveryBackupError:
        raise

    except Exception as exc:
        raise UpdateRecoveryBackupError(
            "Interrupted update backup verification failed."
        ) from exc


def verify_marked_recovery_backup(
    control_root,
    transaction_control_root,
    service,
    reservation,
):
    """Verify archived backup evidence under a marked reservation.

    Does not compare archive contents with the current program
    inventory. Does not authorize restoration or execution.
    """

    from updater.update_recovery_binding import (
        verify_marked_update_binding,
    )

    try:
        _require(
            type(service) is BackupRestoreService,
            "Shared backup service required.",
        )

        _require(
            type(reservation) is SharedRuntimeReservation,
            "Active runtime reservation required.",
        )

        def checkpoint():
            return verify_marked_update_binding(
                control_root,
                transaction_control_root,
                reservation,
            )

        initial = checkpoint()
        binding, journal, marker_identity = initial

        record = binding.record

        identities = _validate_roots(
            control_root,
            service,
            record,
        )

        first = _verify_entry(
            service.verify(record.backup_id),
            service,
            record,
        )

        _require(
            checkpoint() == initial,
            "Marked recovery binding changed.",
        )

        second = _verify_entry(
            service.verify(record.backup_id),
            service,
            record,
        )

        _require(
            first == second,
            "Recovery backup changed during verification.",
        )

        _require(
            _validate_roots(
                control_root,
                service,
                record,
            ) == identities,
            "Recovery backup directory identity changed.",
        )

        _require(
            checkpoint() == initial,
            "Marked recovery evidence changed.",
        )

        return VerifiedRecoveryBackup(
            transaction_id=binding.transaction_id,
            journal_sha256=binding.journal_sha256,
            preparation_sha256=binding.preparation_sha256,
            program_root=service.program_root,
            runtime_root=service.runtime_root,
            archive_root=service.archive_root,
            backup=first,
        )

    except UpdateRecoveryBackupError:
        raise

    except Exception as exc:
        raise UpdateRecoveryBackupError(
            "Marked recovery backup verification failed."
        ) from exc


def verify_marked_restored_backup(
    control_root,
    transaction_control_root,
    service,
    reservation,
    sandbox,
):
    """Verify isolated restored contents under a marked reservation.

    This function does not perform an exchange, release a marker,
    or authorize production recovery.
    """

    import tempfile

    from installer.backup_archive_verification import (
        verify_backup_archive,
    )
    from installer.backup_manifest import (
        verify_restored_backup_manifest,
    )
    from installer.restore_prepared_diagnosis import (
        _directory_identity,
    )
    from updater.update_recovery_binding import (
        verify_marked_update_binding,
    )

    try:
        _require(
            type(sandbox) is Path
            or isinstance(sandbox, Path),
            "Invalid recovery sandbox.",
        )

        _require(
            sandbox.is_absolute()
            and sandbox.resolve(strict=True) == sandbox
            and sandbox.parent == Path(tempfile.gettempdir()).resolve()
            and sandbox.name.startswith(
                "speedy-restore-integration-"
            ),
            "Dedicated isolated recovery sandbox required.",
        )

        for root in (
            service.program_root,
            service.runtime_root,
            service.control_root,
            service.archive_root,
            control_root,
            transaction_control_root,
        ):
            _require(
                root != sandbox
                and root not in sandbox.parents
                and sandbox not in root.parents,
                "Recovery sandbox overlaps protected data.",
            )

        program = sandbox / "program"
        runtime = sandbox / "runtime"

        def identities():
            return tuple(
                _directory_identity(root)
                for root in (sandbox, program, runtime)
            )

        initial_identities = identities()

        initial_binding = verify_marked_update_binding(
            control_root,
            transaction_control_root,
            reservation,
        )

        before = verify_marked_recovery_backup(
            control_root,
            transaction_control_root,
            service,
            reservation,
        )

        entry = before.backup

        archive_path = (
            entry.directory
            / "speedy-oscam-backup.tar.gz"
        )

        archive, document = verify_backup_archive(
            archive_path,
            expected_sha256=entry.sha256,
            expected_manifest_sha256=entry.manifest_sha256,
            include_manifest=True,
        )

        _require(
            archive.external_digest_verified is True,
            "External backup digest not verified.",
        )

        restored = verify_restored_backup_manifest(
            program,
            runtime,
            document,
            entry.manifest_sha256,
        )

        _require(
            restored.content_hashes_verified is True
            and restored.inventory_revalidated is True,
            "Restored inventory not verified.",
        )

        _require(
            verify_marked_recovery_backup(
                control_root,
                transaction_control_root,
                service,
                reservation,
            ) == before,
            "Marked recovery backup changed.",
        )

        _require(
            verify_backup_archive(
                archive_path,
                expected_sha256=entry.sha256,
                expected_manifest_sha256=entry.manifest_sha256,
                include_manifest=True,
            ) == (archive, document),
            "Bound archive manifest changed.",
        )

        _require(
            verify_restored_backup_manifest(
                program,
                runtime,
                document,
                entry.manifest_sha256,
            ) == restored,
            "Restored inventory changed.",
        )

        _require(
            identities() == initial_identities,
            "Recovery sandbox identity changed.",
        )

        _require(
            verify_marked_update_binding(
                control_root,
                transaction_control_root,
                reservation,
            ) == initial_binding,
            "Marked recovery binding changed.",
        )

        return before, restored

    except UpdateRecoveryBackupError:
        raise

    except Exception as exc:
        raise UpdateRecoveryBackupError(
            "Marked restored backup verification failed."
        ) from exc

def prepare_controlled_recovery_restore(
    control_root,
    transaction_control_root,
    service,
    reservation,
    sandbox,
    *,
    confirmed=False,
):
    """Restore and verify a backup under controlled recovery."""

    from installer.shared_runtime_reservation import (
        inspect_controlled_recovery,
        advance_controlled_recovery,
    )

    _require(
        confirmed is True,
        "Explicit recovery restore confirmation required.",
    )

    initial = inspect_controlled_recovery(
        reservation
    )

    binding, current, marker_identity = initial

    _require(
        current.state in (
            "startup_blocked",
            "exchange_started",
            "exchange_verified",
            "recovery_required",
            "rollback_started",
            "rollback_verified",
        ),
        "Unsupported recovery restore state.",
    )

    backup = verify_marked_recovery_backup(
        control_root,
        transaction_control_root,
        service,
        reservation,
    )

    _require(
        backup.backup_reverified is True
        and backup.runtime_reserved is True,
        "Verified recovery backup required.",
    )

    def checkpoint():

        _require(
            inspect_controlled_recovery(
                reservation
            ) == (
                binding,
                current,
                marker_identity,
            ),
            "Controlled recovery binding changed.",
        )

    checkpoint()

    if current.state != "recovery_required":

        current = advance_controlled_recovery(
            reservation,
            current,
            "recovery_required",
            confirmed=True,
        )

    checkpoint()

    service.restore_isolated(
        binding.record.backup_id,
        sandbox,
        confirmed=True,
    )

    checkpoint()

    verified_backup, restored = (
        verify_marked_restored_backup(
            control_root,
            transaction_control_root,
            service,
            reservation,
            sandbox,
        )
    )

    _require(
        verified_backup == backup,
        "Original recovery backup changed.",
    )

    _require(
        restored.content_hashes_verified is True
        and restored.inventory_revalidated is True,
        "Restored backup inventory not verified.",
    )

    checkpoint()

    return backup, restored, current
