"""Bind an isolated update baseline to verified backup contents."""

from dataclasses import dataclass

from installer.backup_manifest import prepare_backup_manifest
from installer.shared_runtime_reservation import (
    SharedRuntimeReservation,
)

from updater.isolated_update_environment import (
    verify_isolated_environment,
)

from updater.update_backup_semantics import (
    VerifiedBackupSemantics,
    reverify_backup_semantics,
)

from updater.update_recovery_journal import (
    UpdateRecoveryJournal,
    encode_journal,
)


class BackupBaselineError(ValueError):
    """The isolated baseline does not match the recovery backup."""


@dataclass(frozen=True)
class VerifiedBackupBaseline:
    transaction_id: str
    preparation_sha256: str
    backup_manifest_sha256: str
    verified_entries: int
    verified_files: int
    verified_bytes: int
    baseline_verified: bool = True
    backup_reverified: bool = True
    source_runtime_reserved: bool = True
    simulation_only: bool = True
    rollback_verified: bool = False
    exchange_authorized: bool = False
    startup_authorized: bool = False
    production_authorized: bool = False


def _require(condition, message):
    if not condition:
        raise BackupBaselineError(message)


def verify_backup_baseline(
    environment,
    control_root,
    binding,
    service,
    reservation,
    installed_document,
    semantics,
    initial,
    *,
    simulate=False,
):
    """Compare the complete included inventory before exchange."""

    _require(
        simulate is True,
        "Explicit baseline simulation required.",
    )

    try:
        verify_isolated_environment(environment)

        _require(
            type(reservation) is SharedRuntimeReservation,
            "Active source reservation required.",
        )

        _require(
            type(semantics) is VerifiedBackupSemantics,
            "Verified backup semantics required.",
        )

        _require(
            type(initial) is UpdateRecoveryJournal,
            "Recovery journal required.",
        )

        encode_journal(initial)

        _require(
            initial.state == "prepared"
            and initial.revision == 0
            and initial.transaction_id == binding.transaction_id
            and initial.journal_sha256 == binding.journal_sha256
            and initial.preparation_sha256
                == binding.preparation_sha256,
            "Initial recovery binding mismatch.",
        )

        for root in (
            control_root,
            service.program_root,
            service.runtime_root,
            service.control_root,
            service.archive_root,
        ):
            _require(
                root != environment.root
                and root not in environment.root.parents
                and environment.root not in root.parents,
                "Source overlaps isolated environment.",
            )

        reservation.verify(service.runtime_root)

        current = reverify_backup_semantics(
            control_root,
            binding,
            service,
            reservation,
            installed_document,
            semantics,
        )

        def source_inventory():
            reservation.verify(service.runtime_root)

            result = prepare_backup_manifest(
                service.program_root,
                service.runtime_root,
            )

            _require(
                result.content_hashes_verified is True
                and result.inventory_revalidated is True
                and result.sha256
                    == current.backup_manifest_sha256,
                "Source inventory differs from backup.",
            )

            return result

        def isolated_inventory():
            verify_isolated_environment(environment)

            result = prepare_backup_manifest(
                environment.program_root,
                environment.runtime_root,
            )

            _require(
                result.content_hashes_verified is True
                and result.inventory_revalidated is True,
                "Unverified isolated inventory.",
            )

            return result

        original = source_inventory()
        isolated = isolated_inventory()

        _require(
            original.entries == isolated.entries
            and original.file_count == isolated.file_count
            and original.directory_count
                == isolated.directory_count
            and original.symlink_count
                == isolated.symlink_count
            and original.total_bytes == isolated.total_bytes,
            "Isolated baseline differs from recovery backup.",
        )

        reverify_backup_semantics(
            control_root,
            binding,
            service,
            reservation,
            installed_document,
            current,
        )

        _require(
            source_inventory() == original,
            "Source inventory changed.",
        )

        _require(
            isolated_inventory() == isolated,
            "Isolated inventory changed.",
        )

        verify_isolated_environment(environment)
        reservation.verify(service.runtime_root)

        return VerifiedBackupBaseline(
            transaction_id=current.transaction_id,
            preparation_sha256=current.preparation_sha256,
            backup_manifest_sha256=current.backup_manifest_sha256,
            verified_entries=len(isolated.entries),
            verified_files=isolated.file_count,
            verified_bytes=isolated.total_bytes,
        )

    except BackupBaselineError:
        raise

    except Exception as exc:
        raise BackupBaselineError(
            "Isolated backup baseline verification failed."
        ) from exc


def require_baseline_authorization(evidence):
    """Baseline evidence never authorizes production execution."""

    raise BackupBaselineError(
        "Production baseline authorization unavailable."
    )
