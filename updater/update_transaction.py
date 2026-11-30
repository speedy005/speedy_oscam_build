"""Exclusive preparation-only update transaction."""

from contextlib import contextmanager, ExitStack
from dataclasses import dataclass
from pathlib import Path
import os
import stat

from installer.shared_runtime_reservation import (
    SharedRuntimeReservation,
    shared_runtime_reservation,
)
from app.core.runtime_recovery import (
    require_process_evidence_clear,
)

from installer.installation_transaction import (
    preparation_transaction,
    inspect_transaction,
)

from installer.maintenance_integration import (
    verify_maintenance_runtime,
)


class UpdateTransactionError(RuntimeError):
    """Update transaction cannot safely proceed."""


@dataclass(frozen=True)
class UpdateTransactionEvidence:
    transaction_id: str
    program_root: Path
    runtime_root: Path
    control_root: Path
    reservation: SharedRuntimeReservation | None = None
    status: str = "preflight_verified"
    preparation_only: bool = True
    runtime_idle_verified: bool = True
    backup_verified: bool = False
    rollback_verified: bool = False
    release_authentication_verified: bool = False
    network_performed: bool = False
    download_performed: bool = False
    update_authorized: bool = False
    update_performed: bool = False
    production_authorized: bool = False


def _require(condition, message):
    if not condition:
        raise UpdateTransactionError(message)


def _identity(root, *, private):
    _require(
        isinstance(root, Path)
        and root.is_absolute()
        and root != Path("/")
        and ".." not in root.parts
        and root.resolve(strict=True) == root,
        "Invalid update directory.",
    )

    info = root.lstat()

    _require(
        stat.S_ISDIR(info.st_mode),
        "Update directory required.",
    )

    if private:
        _require(
            info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) == 0o700,
            "Private update directory required.",
        )

    return (
        info.st_dev,
        info.st_ino,
        info.st_uid,
        info.st_mode,
    )


def _validate_roots(program, runtime, control):
    roots = (program, runtime, control)

    identities = tuple(
        _identity(root, private=index != 0)
        for index, root in enumerate(roots)
    )

    _require(
        program.name == "speedy_oscam_build",
        "Managed program directory required.",
    )

    for index, root in enumerate(roots):
        for other in roots[index + 1:]:
            _require(
                root != other
                and root not in other.parents
                and other not in root.parents,
                "Overlapping update directories.",
            )

    return identities


def inspect_update_transaction(control_root):
    """Read persistent transaction evidence without mutation."""

    try:
        _identity(control_root, private=True)
        return inspect_transaction(control_root)

    except Exception as exc:
        raise UpdateTransactionError(
            "Update transaction inspection failed."
        ) from exc



@contextmanager
def _update_runtime_reservation(runtime_root, reservation):
    """Borrow an active reservation or own a new one.

    Borrowed reservations remain owned by the caller.
    This helper does not authorize deployment.
    """
    if reservation is None:
        with shared_runtime_reservation(runtime_root) as owned:
            yield owned
        return

    _require(
        type(reservation) is SharedRuntimeReservation,
        "Active shared runtime reservation required.",
    )

    reservation.verify(runtime_root)

    try:
        yield reservation
    finally:
        reservation.verify(runtime_root)


@contextmanager
def prepare_update_transaction(
    program_root,
    runtime_root,
    control_root,
    *,
    confirmed=False,
    reservation=None,
):
    """Reserve an idle runtime for preparation only.

    No backup creation, deployment or execution is authorized.
    """

    _require(
        confirmed is True,
        "Explicit transaction confirmation required.",
    )

    try:
        roots = (
            program_root,
            runtime_root,
            control_root,
        )

        identities = _validate_roots(*roots)

        # Keep the runtime lock outermost for both owned
        # and externally supplied reservations.
        with ExitStack() as runtime_stack:
            try:
                reservation = runtime_stack.enter_context(
                    _update_runtime_reservation(
                        runtime_root, reservation
                    )
                )
            except Exception:
                # Record a rejected initial attempt without
                # replacing existing transaction evidence.
                if reservation is None:
                    try:
                        with preparation_transaction(
                            control_root,
                            "update",
                            require_empty=True,
                        ) as rejected:
                            rejected.transition("aborted")
                    except Exception as journal_error:
                        raise UpdateTransactionError(
                            "Runtime rejected; abort journal "
                            "could not be created."
                        ) from journal_error
                raise

            with preparation_transaction(
                control_root, "update"
            ) as transaction:
                _require(
                    _validate_roots(*roots) == identities,
                    "Update directory identity changed.",
                )

                verify_maintenance_runtime(runtime_root)
                require_process_evidence_clear(runtime_root)

                state = transaction.transition(
                    "preflight_verified"
                )

                evidence = UpdateTransactionEvidence(
                    transaction_id=state.transaction_id,
                    program_root=program_root,
                    runtime_root=runtime_root,
                    control_root=control_root,
                    reservation=reservation,
                )

                yield evidence

                _require(
                    _validate_roots(*roots) == identities,
                    "Update directory identity changed.",
                )

                verify_maintenance_runtime(runtime_root)
                require_process_evidence_clear(runtime_root)

                _require(
                    inspect_transaction(control_root)
                    == transaction.state,
                    "Update transaction journal changed.",
                )

                reservation.verify(runtime_root)

                transaction.transition(
                    "preparation_complete"
                )

    except UpdateTransactionError:
        raise

    except Exception as exc:
        raise UpdateTransactionError(
            "Update transaction preparation failed."
        ) from exc


def require_update_execution(evidence):
    """Production execution remains unavailable."""

    _require(
        isinstance(evidence, UpdateTransactionEvidence),
        "Update transaction evidence required.",
    )

    raise UpdateTransactionError(
        "Production update execution unavailable."
    )
