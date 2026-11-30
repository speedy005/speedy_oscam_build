"""Mandatory verified backup within an update transaction."""

from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from installer.backup_restore_service import (
    BackupRestoreService,
)
from updater.update_preflight import UpdatePreflight
from updater.update_backup import (
    UpdateBackupEvidence,
    prepare_update_backup,
    verify_update_backup,
)
from updater.update_transaction import (
    UpdateTransactionEvidence,
    prepare_update_transaction,
)


class UpdateBackupTransactionError(RuntimeError):
    """Mandatory update backup preparation failed."""


@dataclass(frozen=True)
class PreparedUpdateBackupTransaction:
    transaction: UpdateTransactionEvidence
    backup: UpdateBackupEvidence
    backup_verified: bool = True
    preparation_only: bool = True
    rollback_verified: bool = False
    release_authentication_verified: bool = False
    network_performed: bool = False
    download_performed: bool = False
    update_authorized: bool = False
    update_performed: bool = False
    production_authorized: bool = False


def _require(condition, message):
    if not condition:
        raise UpdateBackupTransactionError(message)


def _validate_inputs(preflight, service, control_root):
    _require(
        type(preflight) is UpdatePreflight,
        "Update preflight required.",
    )

    _require(
        type(service) is BackupRestoreService,
        "Shared backup service required.",
    )

    _require(
        preflight.program_root == service.program_root,
        "Update program root mismatch.",
    )

    roots = (
        service.program_root,
        service.runtime_root,
        service.control_root,
        service.archive_root,
        control_root,
    )

    for root in roots:
        _require(
            isinstance(root, Path)
            and root.is_absolute()
            and root != Path("/")
            and ".." not in root.parts
            and root.resolve(strict=True) == root
            and root.is_dir(),
            "Invalid update backup directory.",
        )

    for index, root in enumerate(roots):
        for other in roots[index + 1:]:
            _require(
                root != other
                and root not in other.parents
                and other not in root.parents,
                "Overlapping update backup directories.",
            )


def _verify_backup(transaction, backup, service):
    reservation = transaction.reservation

    _require(
        reservation is not None,
        "Active runtime reservation required.",
    )

    reservation.verify(service.runtime_root)

    _require(
        type(backup) is UpdateBackupEvidence
        and backup.program_root == transaction.program_root
        and backup.runtime_root == transaction.runtime_root
        and backup.backup_created is True
        and backup.backup_verified is True,
        "Mandatory backup evidence mismatch.",
    )

    current = verify_update_backup(backup, service)

    _require(
        current == backup.backup,
        "Mandatory backup verification mismatch.",
    )

    reservation.verify(service.runtime_root)


@contextmanager
def prepare_update_with_backup(
    preflight,
    service,
    control_root,
    *,
    confirmed=False,
    progress=None,
):
    """Require a verified backup before and after preparation.

    No release deployment or update execution is authorized.
    """

    _require(
        confirmed is True,
        "Explicit update backup confirmation required.",
    )

    _require(
        progress is None or callable(progress),
        "Invalid progress callback.",
    )

    try:
        _validate_inputs(
            preflight, service, control_root
        )

        with prepare_update_transaction(
            service.program_root,
            service.runtime_root,
            control_root,
            confirmed=True,
        ) as transaction:

            reservation = transaction.reservation

            _require(
                reservation is not None,
                "Runtime reservation unavailable.",
            )

            reservation.verify(service.runtime_root)

            backup = prepare_update_backup(
                preflight,
                service,
                confirmed=True,
                progress=progress,
                reservation=reservation,
            )

            _verify_backup(
                transaction, backup, service
            )

            evidence = PreparedUpdateBackupTransaction(
                transaction=transaction,
                backup=backup,
            )

            yield evidence

            _validate_inputs(
                preflight, service, control_root
            )

            _verify_backup(
                transaction, backup, service
            )

    except UpdateBackupTransactionError:
        raise

    except Exception as exc:
        raise UpdateBackupTransactionError(
            "Mandatory update backup transaction failed."
        ) from exc


def require_update_execution(evidence):
    """Production execution remains unavailable."""

    _require(
        type(evidence) is PreparedUpdateBackupTransaction,
        "Prepared update backup transaction required.",
    )

    raise UpdateBackupTransactionError(
        "Production update execution unavailable."
    )
