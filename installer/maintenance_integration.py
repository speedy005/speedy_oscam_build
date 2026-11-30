"""Bind runtime exclusion to verified installation preparation."""

from contextlib import contextmanager, ExitStack
from dataclasses import dataclass
from pathlib import Path
import os
import stat

from installer.maintenance_lock import (
    MaintenanceLockError,
    _validate_root,
    runtime_instance_lock,
)

from installer.transaction_integration import (
    VerifiedPreparation,
    prepare_verified_transaction,
)


RUNTIME_STATE_NAME = ".speedy-runtime-state"
MAX_STATE_BYTES = 128


class MaintenanceIntegrationError(ValueError):
    """Maintenance preparation cannot safely proceed."""


@dataclass(frozen=True)
class VerifiedMaintenance:
    runtime_root: Path
    preparation: VerifiedPreparation
    runtime_lock_acquired: bool = True
    runtime_state_verified: bool = True
    preparation_only: bool = True
    installation_authorized: bool = False
    backup_authorized: bool = False
    restore_authorized: bool = False
    network_authorized: bool = False
    execution_performed: bool = False


def _identity(info):
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_uid,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def _root_identity(root):
    info = root.lstat()

    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_uid,
    )


def _read_runtime_state(root):
    """Read the persistent state without changing it."""

    from installer.download_storage import (
        _open_private_directory,
    )

    directory = _open_private_directory(root)

    try:
        try:
            descriptor = os.open(
                RUNTIME_STATE_NAME,
                os.O_RDONLY
                | os.O_NOFOLLOW
                | os.O_NONBLOCK
                | os.O_CLOEXEC,
                dir_fd=directory,
            )

        except FileNotFoundError:
            return None

        try:
            before = os.fstat(descriptor)

            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_uid != os.geteuid()
                or before.st_nlink != 1
                or stat.S_IMODE(before.st_mode) != 0o600
                or not 0 < before.st_size <= MAX_STATE_BYTES
            ):
                raise MaintenanceIntegrationError(
                    "Unsafe runtime state file."
                )

            raw = os.read(
                descriptor,
                MAX_STATE_BYTES + 1,
            )

            after = os.fstat(descriptor)

            current = os.stat(
                RUNTIME_STATE_NAME,
                dir_fd=directory,
                follow_symlinks=False,
            )

            if (
                len(raw) != before.st_size
                or len(raw) > MAX_STATE_BYTES
                or _identity(before) != _identity(after)
                or _identity(before) != _identity(current)
            ):
                raise MaintenanceIntegrationError(
                    "Runtime state changed."
                )

            return raw

        finally:
            os.close(descriptor)

    finally:
        os.close(directory)


def verify_maintenance_runtime(root):
    """Reject active, damaged or unsafe runtime state."""

    try:
        _validate_root(root)

        from app.core.restore_guard import (
            require_restore_clear,
            RestoreRecoveryRequired,
        )
        from installer.download_storage import (
            _open_private_directory,
        )

        from app.core.update_guard import (
            require_update_clear,
            UpdateRecoveryRequired,
        )

        directory = _open_private_directory(root)

        try:
            require_restore_clear(directory)
            require_update_clear(directory)
        except RestoreRecoveryRequired as exc:
            raise MaintenanceIntegrationError(
                "Interrupted restoration requires recovery."
            ) from exc
        except UpdateRecoveryRequired as exc:
            raise MaintenanceIntegrationError(
                "Interrupted update requires recovery."
            ) from exc
        finally:
            os.close(directory)

        raw = _read_runtime_state(root)

        if raw is None:
            return "uninitialized"

        if raw in {b"clean-v1", b"clean-v1\n"}:
            return "clean"

        if raw in {b"active-v1", b"active-v1\n"}:
            raise MaintenanceIntegrationError(
                "Runtime recovery required."
            )

        raise MaintenanceIntegrationError(
            "Unknown runtime state."
        )

    except MaintenanceIntegrationError:
        raise

    except (MaintenanceLockError, OSError, ValueError) as exc:
        raise MaintenanceIntegrationError(
            "Runtime state verification failed."
        ) from exc


def _validate_runtime_separation(runtime_root, paths):
    _validate_root(runtime_root)

    for path in paths:
        if (
            not isinstance(path, Path)
            or not path.is_absolute()
            or path.resolve() != path
            or ".." in path.parts
        ):
            raise MaintenanceIntegrationError(
                "Invalid preparation path."
            )

        if (
            runtime_root == path
            or runtime_root in path.parents
            or path in runtime_root.parents
        ):
            raise MaintenanceIntegrationError(
                "Runtime and preparation paths overlap."
            )


@contextmanager
def prepare_maintenance_installation(
    runtime_root,
    program_root,
    bootstrap_source,
    dependency_source,
    transaction_control,
    bootstrap_control,
    dependency_control,
    lock_document,
    *,
    operation="install",
    system_owned=True,
    bundle_root=None,
):
    """Hold runtime exclusion throughout verified preparation."""

    if bundle_root is None:
        paths = (
            program_root,
            bootstrap_source,
            dependency_source,
            transaction_control,
            bootstrap_control,
            dependency_control,
        )
    else:
        if (
            bootstrap_source is not None
            or dependency_source is not None
            or lock_document is not None
        ):
            raise MaintenanceIntegrationError(
                "Bundled and external packages cannot be mixed."
            )

        if (
            not isinstance(bundle_root, Path)
            or not bundle_root.is_absolute()
            or bundle_root.resolve(strict=True) != bundle_root
            or not bundle_root.is_dir()
        ):
            raise MaintenanceIntegrationError(
                "Unsafe bundled package directory."
            )

        paths = (
            program_root,
            bundle_root,
            transaction_control,
            bootstrap_control,
            dependency_control,
        )

    _validate_runtime_separation(
        runtime_root,
        paths,
    )

    identity = _root_identity(runtime_root)

    with ExitStack() as stack:
        try:
            stack.enter_context(
                runtime_instance_lock(
                    runtime_root,
                    create=True,
                )
            )

        except Exception as exc:
            raise MaintenanceIntegrationError(
                "Runtime lock unavailable."
            ) from exc

        _validate_runtime_separation(
            runtime_root,
            paths,
        )

        if _root_identity(runtime_root) != identity:
            raise MaintenanceIntegrationError(
                "Runtime directory changed."
            )

        initial_state = verify_maintenance_runtime(
            runtime_root
        )

        # Do not acquire preparation_transaction here.
        # The integrated preparation owns that lock.

        if bundle_root is None:
            context = prepare_verified_transaction(
                program_root,
                bootstrap_source,
                dependency_source,
                transaction_control,
                bootstrap_control,
                dependency_control,
                lock_document,
                operation=operation,
                system_owned=system_owned,
            )
        else:
            from installer.transaction_integration import (
                prepare_bundled_transaction,
            )

            context = prepare_bundled_transaction(
                program_root,
                bundle_root,
                transaction_control,
                bootstrap_control,
                dependency_control,
                operation=operation,
            )

        with context as preparation:

            if not isinstance(
                preparation,
                VerifiedPreparation,
            ):
                raise MaintenanceIntegrationError(
                    "Verified preparation required."
                )

            if (
                preparation.preflight_bound is not True
                or preparation.preparation_only is not True
                or preparation.installation_authorized is not False
                or preparation.network_authorized is not False
                or preparation.execution_performed is not False
                or preparation.transaction.state
                    != "preflight_verified"
            ):
                raise MaintenanceIntegrationError(
                    "Invalid preparation state."
                )

            if (
                _root_identity(runtime_root) != identity
                or verify_maintenance_runtime(runtime_root)
                    != initial_state
            ):
                raise MaintenanceIntegrationError(
                    "Runtime state changed during preparation."
                )

            yield VerifiedMaintenance(
                runtime_root=runtime_root,
                preparation=preparation,
            )

            if (
                _root_identity(runtime_root) != identity
                or verify_maintenance_runtime(runtime_root)
                    != initial_state
            ):
                raise MaintenanceIntegrationError(
                    "Runtime state changed before completion."
                )


@contextmanager
def prepare_protected_local_installation(
    runtime_root,
    program_root,
    bundle_root,
    transaction_control,
    bootstrap_control,
    dependency_control,
    *,
    confirmed=False,
):
    """Bind local offline preparation to its original runtime reservation."""
    from installer.transaction_integration import (
        prepare_bundled_transaction,
        verify_live_preparation,
        _require_live_runtime_reservation,
    )

    if confirmed is not True:
        raise MaintenanceIntegrationError(
            "Explicit local preparation confirmation required."
        )

    paths = (
        program_root,
        bundle_root,
        transaction_control,
        bootstrap_control,
        dependency_control,
    )

    _validate_runtime_separation(runtime_root, paths)

    # Initialize the standard runtime lock for a fresh installation.
    # Release it before the protected transaction acquires its own lock.
    with runtime_instance_lock(runtime_root, create=True):
        identity = _root_identity(runtime_root)
        initial_state = verify_maintenance_runtime(runtime_root)

    # The protected transaction owns the runtime reservation.
    # Never acquire a second runtime lock here.
    with prepare_bundled_transaction(
        program_root,
        bundle_root,
        transaction_control,
        bootstrap_control,
        dependency_control,
        operation="install",
        runtime_root=runtime_root,
    ) as preparation:

        def verify_binding():
            if verify_live_preparation(preparation) is not preparation:
                raise MaintenanceIntegrationError(
                    "Original live preparation required."
                )

            root, reservation = (
                _require_live_runtime_reservation(preparation)
            )

            if root != runtime_root:
                raise MaintenanceIntegrationError(
                    "Runtime reservation mismatch."
                )

            reservation.verify(root)

            if (
                _root_identity(runtime_root) != identity
                or verify_maintenance_runtime(runtime_root)
                    != initial_state
            ):
                raise MaintenanceIntegrationError(
                    "Runtime changed during local preparation."
                )

            return reservation

        owner = verify_binding()

        if (
            preparation.preflight_bound is not True
            or preparation.preparation_only is not True
            or preparation.installation_authorized is not False
            or preparation.network_authorized is not False
            or preparation.execution_performed is not False
        ):
            raise MaintenanceIntegrationError(
                "Unexpected local preparation authorization."
            )

        yield preparation

        if verify_binding() is not owner:
            raise MaintenanceIntegrationError(
                "Original runtime reservation changed."
            )
