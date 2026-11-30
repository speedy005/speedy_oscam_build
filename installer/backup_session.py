"""Protected preparation of standalone backup sessions."""

from contextlib import contextmanager, ExitStack
from dataclasses import dataclass
from pathlib import Path

from installer.backup_inventory import (
    BackupInventoryError,
    inspect_backup_inventory,
    _validate_roots,
)

from installer.backup_manifest import (
    BackupManifestError,
    VerifiedBackupManifest,
    prepare_backup_manifest,
)

from installer.maintenance_lock import (
    MaintenanceLockError,
    _validate_root,
    runtime_instance_lock,
)

from installer.maintenance_integration import (
    MaintenanceIntegrationError,
    verify_maintenance_runtime,
    _root_identity,
)

from installer.installation_transaction import (
    preparation_transaction,
)


from installer.shared_runtime_reservation import (
    maintenance_phase_lock,
)


class BackupSessionError(ValueError):
    """Protected backup preparation failed."""


@dataclass(frozen=True)
class PreparedBackupSession:
    program_root: Path
    runtime_root: Path
    control_root: Path
    manifest: VerifiedBackupManifest
    runtime_state: str
    runtime_lock_acquired: bool = True
    transaction_lock_acquired: bool = True
    content_hashes_verified: bool = True
    preparation_only: bool = True
    process_evidence_verified: bool = False
    archive_created: bool = False
    backup_authorized: bool = False
    restore_authorized: bool = False
    network_authorized: bool = False
    execution_performed: bool = False


def _validate_paths(
    program_root,
    runtime_root,
    control_root,
):
    try:
        _validate_roots(
            program_root,
            runtime_root,
        )

        _validate_root(runtime_root)
        _validate_root(control_root)

        for root in (program_root, runtime_root):
            if (
                root == control_root
                or root in control_root.parents
                or control_root in root.parents
            ):
                raise BackupSessionError(
                    "Backup control directory overlaps data."
                )

    except BackupSessionError:
        raise

    except (
        BackupInventoryError,
        MaintenanceLockError,
        OSError,
        ValueError,
        RuntimeError,
    ) as exc:
        raise BackupSessionError(
            "Unsafe backup session paths."
        ) from exc


def _validate_manifest(manifest):
    if (
        not isinstance(
            manifest,
            VerifiedBackupManifest,
        )
        or manifest.content_hashes_verified is not True
        or manifest.inventory_revalidated is not True
        or manifest.backup_created is not False
        or manifest.restore_authorized is not False
        or manifest.network_authorized is not False
    ):
        raise BackupSessionError(
            "Verified backup manifest required."
        )


@contextmanager
def prepare_backup_session(
    program_root,
    runtime_root,
    control_root,
    *,
    progress=None,
    reservation=None,
):
    """Hold shared locks throughout backup preparation.

    No archive is created and no restoration is authorized.
    """

    if progress is not None and not callable(progress):
        raise BackupSessionError(
            "Invalid progress callback."
        )

    _validate_paths(
        program_root,
        runtime_root,
        control_root,
    )

    roots = (
        program_root,
        runtime_root,
        control_root,
    )

    identities = tuple(
        _root_identity(root)
        for root in roots
    )

    def verify_roots():
        _validate_paths(*roots)

        if tuple(
            _root_identity(root)
            for root in roots
        ) != identities:
            raise BackupSessionError(
                "Backup session directory changed."
            )

    def verify_runtime(expected):
        verify_roots()

        try:
            current = verify_maintenance_runtime(
                runtime_root
            )

        except MaintenanceIntegrationError as exc:
            raise BackupSessionError(
                "Runtime recovery required."
            ) from exc

        if current != expected:
            raise BackupSessionError(
                "Runtime state changed."
            )

    with ExitStack() as stack:
        try:
            stack.enter_context(
                (
                    runtime_instance_lock(
                        runtime_root,
                        create=True,
                    )
                    if reservation is None
                    else maintenance_phase_lock(
                        runtime_root,
                        reservation,
                    )
                )
            )

        except Exception as exc:
            raise BackupSessionError(
                "Runtime lock unavailable."
            ) from exc

        verify_roots()

        try:
            runtime_state = verify_maintenance_runtime(
                runtime_root
            )

        except MaintenanceIntegrationError as exc:
            raise BackupSessionError(
                "Runtime recovery required."
            ) from exc

        try:
            transaction = stack.enter_context(
                preparation_transaction(
                    control_root,
                    "backup",
                )
            )

        except Exception as exc:
            raise BackupSessionError(
                "Backup transaction unavailable."
            ) from exc

        try:
            initial_inventory = inspect_backup_inventory(
                program_root,
                runtime_root,
            )

            manifest = prepare_backup_manifest(
                program_root,
                runtime_root,
                progress=progress,
            )

            _validate_manifest(manifest)

            if inspect_backup_inventory(
                program_root,
                runtime_root,
            ) != initial_inventory:
                raise BackupSessionError(
                    "Backup inventory changed."
                )

            verify_runtime(runtime_state)

        except (
            BackupInventoryError,
            BackupManifestError,
        ) as exc:
            raise BackupSessionError(
                "Backup manifest preparation failed."
            ) from exc

        transaction.transition(
            "preflight_verified"
        )

        yield PreparedBackupSession(
            program_root=program_root,
            runtime_root=runtime_root,
            control_root=control_root,
            manifest=manifest,
            runtime_state=runtime_state,
        )

        verify_runtime(runtime_state)

        try:
            final_manifest = prepare_backup_manifest(
                program_root,
                runtime_root,
            )

            if final_manifest != manifest:
                raise BackupSessionError(
                    "Backup content changed during session."
                )

            if inspect_backup_inventory(
                program_root,
                runtime_root,
            ) != initial_inventory:
                raise BackupSessionError(
                    "Backup inventory changed during session."
                )

        except (
            BackupInventoryError,
            BackupManifestError,
        ) as exc:
            raise BackupSessionError(
                "Final backup verification failed."
            ) from exc

        verify_runtime(runtime_state)

        transaction.transition(
            "preparation_complete"
        )
