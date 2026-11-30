"""Semantic verification of a transaction-bound recovery backup."""

from dataclasses import dataclass
import hashlib

from installer.backup_manifest import (
    prepare_backup_manifest,
)

from installer.shared_runtime_reservation import (
    SharedRuntimeReservation,
)

from updater.release_manifest_binding import (
    bind_release_manifest,
)

from updater.update_recovery_backup import (
    verify_recovery_backup,
    reverify_recovery_backup,
)


class BackupSemanticError(ValueError):
    """Backup does not match the current protected inventory."""


@dataclass(frozen=True)
class VerifiedBackupSemantics:
    transaction_id: str
    preparation_sha256: str
    backup_id: str
    archive_sha256: str
    backup_manifest_sha256: str
    installed_manifest_sha256: str
    verified_release_files: int
    verified_backup_files: int
    verified_backup_bytes: int
    verified_directories: int
    verified_symlinks: int
    backup_reverified: bool = True
    current_inventory_verified: bool = True
    installed_release_verified: bool = True
    runtime_reserved: bool = True
    evidence_only: bool = True
    rollback_verified: bool = False
    release_authentication_verified: bool = False
    exchange_authorized: bool = False
    recovery_authorized: bool = False
    startup_authorized: bool = False
    production_authorized: bool = False


def _require(condition, message):
    if not condition:
        raise BackupSemanticError(message)


def _verify_inventory(manifest, record, release):
    _require(
        manifest.content_hashes_verified is True
        and manifest.inventory_revalidated is True,
        "Unverified current backup inventory.",
    )

    _require(
        hashlib.sha256(manifest.document).hexdigest()
        == manifest.sha256
        == record.backup_manifest_sha256,
        "Current inventory differs from recovery backup.",
    )

    program = {
        entry.relative_path: entry
        for entry in manifest.entries
        if entry.scope == "program"
    }

    for expected in release.manifest.files:
        actual = program.get(expected.path)

        _require(
            actual is not None
            and actual.kind == "file"
            and actual.size == expected.size
            and actual.sha256 == expected.sha256,
            "Installed release file differs from backup: "
            + expected.path,
        )


def verify_backup_semantics(
    control_root,
    binding,
    service,
    reservation,
    installed_document,
):
    """Compare the verified archive with the reserved live inventory."""

    try:
        _require(
            type(reservation) is SharedRuntimeReservation,
            "Active runtime reservation required.",
        )

        reservation.verify(service.runtime_root)

        backup = verify_recovery_backup(
            control_root,
            binding,
            service,
            reservation,
        )

        record = binding.record

        release = bind_release_manifest(
            record.installed,
            installed_document,
        )

        reservation.verify(service.runtime_root)

        first = prepare_backup_manifest(
            service.program_root,
            service.runtime_root,
        )

        _verify_inventory(first, record, release)

        reservation.verify(service.runtime_root)

        reverify_recovery_backup(
            control_root,
            binding,
            service,
            reservation,
            backup,
        )

        reservation.verify(service.runtime_root)

        second = prepare_backup_manifest(
            service.program_root,
            service.runtime_root,
        )

        _verify_inventory(second, record, release)

        _require(
            first == second,
            "Current backup inventory changed.",
        )

        reservation.verify(service.runtime_root)

        return VerifiedBackupSemantics(
            transaction_id=backup.transaction_id,
            preparation_sha256=backup.preparation_sha256,
            backup_id=backup.backup.backup_id,
            archive_sha256=backup.backup.sha256,
            backup_manifest_sha256=second.sha256,
            installed_manifest_sha256=release.document_sha256,
            verified_release_files=len(release.manifest.files),
            verified_backup_files=second.file_count,
            verified_backup_bytes=second.total_bytes,
            verified_directories=second.directory_count,
            verified_symlinks=second.symlink_count,
        )

    except BackupSemanticError:
        raise

    except Exception as exc:
        raise BackupSemanticError(
            "Semantic recovery backup verification failed."
        ) from exc


def reverify_backup_semantics(
    control_root,
    binding,
    service,
    reservation,
    installed_document,
    evidence,
):
    """Reconstruct evidence instead of trusting a previous result."""

    _require(
        type(evidence) is VerifiedBackupSemantics,
        "Verified backup semantics required.",
    )

    current = verify_backup_semantics(
        control_root,
        binding,
        service,
        reservation,
        installed_document,
    )

    _require(
        current == evidence,
        "Semantic backup evidence changed.",
    )

    for name, value in vars(current).items():
        _require(
            type(getattr(evidence, name)) is type(value),
            "Invalid semantic evidence field type.",
        )

    return current


def require_semantic_backup_authorization(evidence):
    """Semantic evidence never authorizes production execution."""

    raise BackupSemanticError(
        "Production backup authorization unavailable."
    )
