"""Mandatory safety backup preparation for future updates."""

from dataclasses import dataclass
from pathlib import Path
import re

from installer.backup_restore_service import (
    BackupRestoreService,
)
from installer.backup_catalog import (
    BackupCatalogEntry,
    BACKUP_ID_PATTERN,
)
from updater.update_preflight import (
    UpdatePreflight,
    PRODUCTION_BLOCKERS,
)


from installer.shared_runtime_reservation import (
    SharedRuntimeReservation,
)


class UpdateBackupError(RuntimeError):
    """Update safety backup could not be verified."""


@dataclass(frozen=True)
class UpdateBackupEvidence:
    program_root: Path
    runtime_root: Path
    archive_root: Path
    preflight: UpdatePreflight
    backup: BackupCatalogEntry
    backup_created: bool = True
    backup_verified: bool = True
    runtime_reserved: bool = False
    rollback_verified: bool = False
    release_authentication_verified: bool = False
    network_performed: bool = False
    download_performed: bool = False
    update_authorized: bool = False
    update_performed: bool = False
    production_authorized: bool = False


def _require(condition, message):
    if not condition:
        raise UpdateBackupError(message)


def _validate_preflight(preflight):
    _require(
        isinstance(preflight, UpdatePreflight),
        "Update preflight required.",
    )

    _require(
        preflight.status == "verification_required"
        and preflight.reason
            == "static_update_preflight_verified"
        and preflight.manifest_binding_verified is True
        and preflight.update_candidate is True
        and preflight.expected_files_verified is True
        and preflight.program_inventory_verified is True
        and preflight.static_preflight_verified is True
        and preflight.blockers == PRODUCTION_BLOCKERS,
        "Verified update candidate required.",
    )

    for name in (
        "release_authentication_verified",
        "installation_receipt_verified",
        "environment_verified",
        "runtime_reserved",
        "runtime_idle_verified",
        "backup_verified",
        "rollback_verified",
        "network_performed",
        "download_performed",
        "update_authorized",
        "update_performed",
        "production_authorized",
    ):
        _require(
            getattr(preflight, name) is False,
            "Unexpected preflight authorization.",
        )


def _validate_service(service, preflight):
    _require(
        type(service) is BackupRestoreService,
        "Shared backup service required.",
    )

    _require(
        service.program_root == preflight.program_root,
        "Backup program root mismatch.",
    )

    roots = (
        service.program_root,
        service.runtime_root,
        service.control_root,
        service.archive_root,
    )

    for root in roots:
        _require(
            isinstance(root, Path)
            and root.is_absolute()
            and root != Path("/")
            and ".." not in root.parts
            and root.resolve(strict=True) == root
            and root.is_dir(),
            "Invalid backup directory.",
        )

    for index, root in enumerate(roots):
        for other in roots[index + 1:]:
            _require(
                root != other
                and root not in other.parents
                and other not in root.parents,
                "Overlapping backup directories.",
            )


def _validate_backup(entry, service):
    _require(
        isinstance(entry, BackupCatalogEntry),
        "Invalid backup evidence.",
    )

    _require(
        isinstance(entry.backup_id, str)
        and re.fullmatch(
            BACKUP_ID_PATTERN, entry.backup_id
        ) is not None,
        "Invalid backup identifier.",
    )

    _require(
        entry.directory
            == service.archive_root / entry.backup_id
        and entry.status == "verified"
        and entry.reason == "before_update"
        and entry.error == ""
        and type(entry.size) is int
        and entry.size > 0,
        "Invalid update backup metadata.",
    )

    for digest in (
        entry.sha256,
        entry.manifest_sha256,
    ):
        _require(
            isinstance(digest, str)
            and re.fullmatch(
                r"[0-9a-f]{64}", digest
            ) is not None,
            "Invalid backup checksum.",
        )


def prepare_update_backup(
    preflight,
    service,
    *,
    confirmed=False,
    progress=None,
    reservation=None,
):
    """Create and independently reverify a safety backup.

    Preparation only. No update execution or authorization.
    """

    _require(
        confirmed is True,
        "Explicit backup confirmation required.",
    )

    _require(
        progress is None or callable(progress),
        "Invalid progress callback.",
    )

    try:
        _validate_preflight(preflight)
        _validate_service(service, preflight)

        if reservation is not None:
            _require(
                type(reservation) is SharedRuntimeReservation,
                "Invalid shared runtime reservation.",
            )
            reservation.verify(service.runtime_root)

        entry = service.create(
            reason="before_update",
            progress=progress,
            **(
                {"reservation": reservation}
                if reservation is not None
                else {}
            ),
        )

        _validate_backup(entry, service)

        repeated = service.verify(entry.backup_id)

        _validate_backup(repeated, service)

        _require(
            repeated == entry,
            "Safety backup changed after creation.",
        )

        _validate_service(service, preflight)

        if reservation is not None:
            reservation.verify(service.runtime_root)

        return UpdateBackupEvidence(
            program_root=service.program_root,
            runtime_root=service.runtime_root,
            archive_root=service.archive_root,
            preflight=preflight,
            backup=repeated,
        )

    except UpdateBackupError:
        raise

    except Exception as exc:
        raise UpdateBackupError(
            "Update safety backup failed."
        ) from exc


def verify_update_backup(evidence, service):
    """Recheck previously prepared backup evidence."""

    _require(
        isinstance(evidence, UpdateBackupEvidence),
        "Update backup evidence required.",
    )

    try:
        _validate_preflight(evidence.preflight)
        _validate_service(service, evidence.preflight)

        _require(
            evidence.program_root == service.program_root
            and evidence.runtime_root == service.runtime_root
            and evidence.archive_root == service.archive_root
            and evidence.backup_created is True
            and evidence.backup_verified is True,
            "Backup evidence binding mismatch.",
        )

        for name in (
            "runtime_reserved",
            "rollback_verified",
            "release_authentication_verified",
            "network_performed",
            "download_performed",
            "update_authorized",
            "update_performed",
            "production_authorized",
        ):
            _require(
                getattr(evidence, name) is False,
                "Unexpected backup authorization.",
            )

        _validate_backup(evidence.backup, service)

        current = service.verify(
            evidence.backup.backup_id
        )

        _validate_backup(current, service)

        _require(
            current == evidence.backup,
            "Update backup evidence changed.",
        )

        return current

    except UpdateBackupError:
        raise

    except Exception as exc:
        raise UpdateBackupError(
            "Update backup verification failed."
        ) from exc
