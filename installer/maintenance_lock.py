"""Shared runtime and maintenance coordination."""

from contextlib import contextmanager, ExitStack
from dataclasses import dataclass
from pathlib import Path
import os
import stat

from app.core.instance_lock import runtime_instance_lock

from installer.download_storage import (
    _open_private_directory,
)

from installer.installation_transaction import (
    preparation_transaction,
)


MAINTENANCE_OPERATIONS = frozenset({
    "install",
    "update",
    "backup",
    "restore",
})


class MaintenanceLockError(ValueError):
    """Unsafe or unavailable maintenance lock."""


@dataclass(frozen=True)
class MaintenanceReservation:
    runtime_root: Path
    control_root: Path
    operation: str
    runtime_lock_acquired: bool = True
    maintenance_lock_acquired: bool = True
    preparation_only: bool = True
    installation_authorized: bool = False
    backup_authorized: bool = False
    restore_authorized: bool = False
    network_authorized: bool = False
    execution_performed: bool = False


def _validate_root(path):
    try:
        if (
            not isinstance(path, Path)
            or not path.is_absolute()
            or path == Path("/")
            or ".." in path.parts
            or path.resolve() != path
        ):
            raise MaintenanceLockError(
                "Invalid maintenance root."
            )

        info = path.lstat()

        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o700
        ):
            raise MaintenanceLockError(
                "Maintenance root must be private."
            )

        descriptor = _open_private_directory(path)

        try:
            verified = os.fstat(descriptor)

            if (
                info.st_dev,
                info.st_ino,
            ) != (
                verified.st_dev,
                verified.st_ino,
            ):
                raise MaintenanceLockError(
                    "Maintenance root changed."
                )

        finally:
            os.close(descriptor)

    except MaintenanceLockError:
        raise

    except (OSError, ValueError, RuntimeError) as exc:
        raise MaintenanceLockError(
            "Maintenance root unavailable."
        ) from exc


def _validate_roots(runtime_root, control_root):
    _validate_root(runtime_root)
    _validate_root(control_root)

    if (
        runtime_root == control_root
        or runtime_root in control_root.parents
        or control_root in runtime_root.parents
    ):
        raise MaintenanceLockError(
            "Maintenance roots overlap."
        )


@contextmanager
def maintenance_reservation(
    runtime_root,
    control_root,
    operation,
):
    """Reserve maintenance without authorizing execution."""

    if (
        not isinstance(operation, str)
        or operation not in MAINTENANCE_OPERATIONS
    ):
        raise MaintenanceLockError(
            "Unsupported maintenance operation."
        )

    _validate_roots(runtime_root, control_root)

    with ExitStack() as stack:
        try:
            stack.enter_context(
                runtime_instance_lock(
                    runtime_root,
                    create=True,
                )
            )

        except Exception as exc:
            raise MaintenanceLockError(
                "Runtime lock unavailable."
            ) from exc

        _validate_roots(runtime_root, control_root)

        try:
            stack.enter_context(
                preparation_transaction(
                    control_root,
                    operation,
                )
            )

        except Exception as exc:
            raise MaintenanceLockError(
                "Maintenance transaction unavailable."
            ) from exc

        yield MaintenanceReservation(
            runtime_root=runtime_root,
            control_root=control_root,
            operation=operation,
        )

        # Reservation alone is not a verified preflight.
        # The transaction closes as aborted.
