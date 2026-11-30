"""Isolated rollback rehearsal for update safety backups."""

from dataclasses import dataclass
from pathlib import Path
import os
import stat
import tempfile

from installer.restore_archive_integration import (
    RestoreArchiveIntegrationResult,
)

from installer.backup_archive_verification import (
    verify_backup_archive,
)

from installer.backup_manifest import (
    verify_restored_backup_manifest,
)

from updater.update_backup import (
    UpdateBackupEvidence,
    verify_update_backup,
)


class UpdateRollbackError(RuntimeError):
    """Rollback rehearsal failed."""


@dataclass(frozen=True)
class UpdateRollbackEvidence:
    backup: UpdateBackupEvidence
    sandbox: Path
    restoration: RestoreArchiveIntegrationResult
    archive_reverified: bool = True
    isolated_restore_completed: bool = True
    rollback_verified: bool = False
    production_restore_performed: bool = False
    runtime_reserved: bool = False
    release_authentication_verified: bool = False
    network_performed: bool = False
    download_performed: bool = False
    update_authorized: bool = False
    update_performed: bool = False
    production_authorized: bool = False


def _require(condition, message):
    if not condition:
        raise UpdateRollbackError(message)


def _sandbox_identity(sandbox):
    _require(
        isinstance(sandbox, Path)
        and sandbox.is_absolute()
        and sandbox.parent
            == Path(tempfile.gettempdir()).resolve()
        and sandbox.name.startswith(
            "speedy-restore-integration-"
        )
        and sandbox.resolve(strict=True) == sandbox,
        "Dedicated restore sandbox required.",
    )

    info = sandbox.lstat()

    _require(
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.geteuid()
        and stat.S_IMODE(info.st_mode) == 0o700,
        "Private restore sandbox required.",
    )

    return info.st_dev, info.st_ino


def rehearse_update_rollback(
    evidence,
    service,
    sandbox,
    *,
    confirmed=False,
    progress=None,
    require_exact_inventory=False,
):
    """Rehearse restoration without modifying the live installation."""

    _require(
        confirmed is True,
        "Explicit rollback rehearsal confirmation required.",
    )

    _require(
        progress is None or callable(progress),
        "Invalid progress callback.",
    )

    _require(
        isinstance(evidence, UpdateBackupEvidence),
        "Update backup evidence required.",
    )

    _require(
        type(require_exact_inventory) is bool,
        "Invalid exact inventory option.",
    )

    try:
        identity = _sandbox_identity(sandbox)

        before = verify_update_backup(
            evidence, service
        )

        for root in (
            service.program_root,
            service.runtime_root,
            service.control_root,
            service.archive_root,
        ):
            _require(
                root != sandbox
                and root not in sandbox.parents
                and sandbox not in root.parents,
                "Restore sandbox overlaps live data.",
            )

        _require(
            _sandbox_identity(sandbox) == identity,
            "Restore sandbox changed.",
        )

        if require_exact_inventory:
            archive_path = (
                before.directory
                / "speedy-oscam-backup.tar.gz"
            )

            archive_evidence, manifest_document = (
                verify_backup_archive(
                    archive_path,
                    expected_sha256=before.sha256,
                    expected_manifest_sha256=before.manifest_sha256,
                    include_manifest=True,
                )
            )

            _require(
                archive_evidence.external_digest_verified is True,
                "External archive digest not verified.",
            )

        restored = service.restore_isolated(
            before.backup_id,
            sandbox,
            confirmed=True,
            progress=progress,
        )

        _require(
            isinstance(
                restored,
                RestoreArchiveIntegrationResult,
            )
            and restored.preparation_completed is True
            and restored.shared_runtime_lock is True
            and restored.production_authorized is False
            and restored.archive_sha256 == before.sha256
            and restored.archive_manifest_sha256
                == before.manifest_sha256,
            "Invalid isolated restoration evidence.",
        )

        if require_exact_inventory:
            exact_inventory = verify_restored_backup_manifest(
                sandbox / "program",
                sandbox / "runtime",
                manifest_document,
                before.manifest_sha256,
            )

            _require(
                exact_inventory.content_hashes_verified is True
                and exact_inventory.inventory_revalidated is True,
                "Exact restored inventory not verified.",
            )

            _require(
                verify_backup_archive(
                    archive_path,
                    expected_sha256=before.sha256,
                    expected_manifest_sha256=before.manifest_sha256,
                    include_manifest=True,
                ) == (archive_evidence, manifest_document),
                "Archive evidence changed.",
            )

        after = verify_update_backup(
            evidence, service
        )

        _require(
            before == after,
            "Backup changed during rollback rehearsal.",
        )

        _require(
            _sandbox_identity(sandbox) == identity,
            "Restore sandbox changed.",
        )

        if require_exact_inventory:
            _require(
                verify_restored_backup_manifest(
                    sandbox / "program",
                    sandbox / "runtime",
                    manifest_document,
                    before.manifest_sha256,
                ) == exact_inventory,
                "Restored inventory changed.",
            )

            _require(
                _sandbox_identity(sandbox) == identity,
                "Restore sandbox changed.",
            )

        return UpdateRollbackEvidence(
            backup=evidence,
            sandbox=sandbox,
            restoration=restored,
        )

    except UpdateRollbackError:
        raise

    except Exception as exc:
        raise UpdateRollbackError(
            "Isolated rollback rehearsal failed."
        ) from exc


def require_production_rollback(evidence):
    """Production rollback remains deliberately unavailable."""

    _require(
        isinstance(evidence, UpdateRollbackEvidence),
        "Rollback evidence required.",
    )

    raise UpdateRollbackError(
        "Production rollback capability unavailable."
    )
