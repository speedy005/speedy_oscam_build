"""Exclusive runtime ownership for isolated update transactions."""

from contextlib import contextmanager
import os
import threading

from app.core.instance_lock import runtime_instance_lock
from app.core.restore_guard import require_restore_clear
from app.core.runtime_recovery import require_process_evidence_clear

from installer.download_storage import _open_private_directory

from installer.maintenance_integration import (
    _read_runtime_state,
    verify_maintenance_runtime,
)

from installer.shared_runtime_reservation import (
    _identity,
)

from updater.isolated_update_environment import (
    verify_isolated_environment,
)

from updater.isolated_transaction_marker import (
    verify_transaction_marker,
    release_completed_transaction_marker,
    _release_terminal_transaction_marker,
)

from updater.update_preparation_storage import (
    _verify_directory,
)


class TransactionReservationError(RuntimeError):
    """Invalid isolated transaction reservation."""


_ACTIVE = {}
_LOCK = threading.RLock()


def _require(condition, message):
    if not condition:
        raise TransactionReservationError(message)


class IsolatedTransactionReservation:
    """Live process-local reservation for one isolated environment."""

    __slots__ = ()

    def verify(self, environment):
        record = _verify_owner(self, environment)

        try:
            _require(
                record["marker"] is None,
                "Transaction marker verification required.",
            )

            if record.get("rollback_released") is True:
                from app.core.update_guard import (
                    require_update_clear,
                )

                directory = _open_private_directory(
                    environment.runtime_root
                )

                try:
                    _verify_directory(
                        environment.runtime_root,
                        directory,
                    )

                    require_update_clear(directory)

                    _verify_directory(
                        environment.runtime_root,
                        directory,
                    )

                finally:
                    os.close(directory)

            else:
                _require(
                    verify_maintenance_runtime(
                        environment.runtime_root
                    ) == record["state"],
                    "Runtime state changed.",
                )

            _verify_owner(self, environment)

        except TransactionReservationError:
            raise

        except Exception as exc:
            raise TransactionReservationError(
                "Unmarked reservation verification failed."
            ) from exc

        return self

    def bind_marker(
        self, environment, initial, current, marker
    ):
        record = _verify_owner(self, environment)

        _require(
            record["marker"] is None,
            "Transaction marker already bound.",
        )

        _require(
            current.state == "prepared"
            and current == initial,
            "Initial transaction journal required.",
        )

        try:
            verify_transaction_marker(
                environment, initial, current, marker
            )

            _verify_owner(self, environment)

            record["initial"] = initial
            record["marker"] = marker

            return self.verify_marked(
                environment, current
            )

        except TransactionReservationError:
            raise

        except Exception as exc:
            raise TransactionReservationError(
                "Transaction marker binding failed."
            ) from exc

    def release_completed_marker(self, environment, current):
        record = _verify_owner(self, environment)

        self.verify_marked(environment, current)

        release_completed_transaction_marker(
            environment,
            record["initial"],
            current,
            record["marker"],
            simulate=True,
        )

        record["marker"] = None
        record["initial"] = None

        return self.verify(environment)

    def _release_verified_rollback_marker(
        self,
        environment,
        current,
    ):
        """Internal terminal release after verified rollback."""

        record = _verify_owner(self, environment)

        _require(
            record.get("recovery") is True
            and current.state == "rolled_back"
            and current.history[-2:] == (
                "rollback_verified",
                "rolled_back",
            ),
            "Verified terminal rollback required.",
        )

        self.verify_marked(environment, current)

        _release_terminal_transaction_marker(
            environment,
            record["initial"],
            current,
            record["marker"],
            expected_state="rolled_back",
            simulate=True,
        )

        record["marker"] = None
        record["initial"] = None
        record["rollback_released"] = True

        return self.verify(environment)

    def verify_marked(self, environment, current):
        record = _verify_owner(self, environment)

        _require(
            record["marker"] is not None,
            "Bound transaction marker required.",
        )

        try:
            verify_transaction_marker(
                environment,
                record["initial"],
                current,
                record["marker"],
            )

            _verify_owner(self, environment)

        except TransactionReservationError:
            raise

        except Exception as exc:
            raise TransactionReservationError(
                "Marked reservation verification failed."
            ) from exc

        return self


def _verify_owner(reservation, environment):
    _require(
        type(reservation) is IsolatedTransactionReservation,
        "Invalid isolated reservation.",
    )

    with _LOCK:
        record = _ACTIVE.get(reservation)

    _require(
        record is not None,
        "Inactive isolated reservation.",
    )

    _require(
        record["environment"] is environment
        and record["pid"] == os.getpid()
        and record["thread"] == threading.get_ident(),
        "Foreign isolated reservation owner.",
    )

    try:
        verify_isolated_environment(environment)

        root = environment.runtime_root

        _require(
            _identity(root) == record["identity"],
            "Runtime reservation identity changed.",
        )

        directory = _open_private_directory(root)

        try:
            _verify_directory(root, directory)

            require_restore_clear(directory)

            _require(
                _read_runtime_state(root) == record["raw"],
                "Persistent runtime state changed.",
            )

            require_process_evidence_clear(root)

            require_restore_clear(directory)

            _verify_directory(root, directory)

        finally:
            os.close(directory)

        _require(
            _identity(root) == record["identity"],
            "Runtime reservation identity changed.",
        )

        verify_isolated_environment(environment)

        return record

    except TransactionReservationError:
        raise

    except Exception as exc:
        raise TransactionReservationError(
            "Isolated reservation ownership verification failed."
        ) from exc


@contextmanager
def isolated_transaction_reservation(
    environment, *, simulate=False, recovery=False
):
    """Hold exclusive runtime ownership throughout a rehearsal."""

    _require(
        simulate is True,
        "Explicit reservation simulation required.",
    )

    try:
        verify_isolated_environment(environment)

        root = environment.runtime_root

        with runtime_instance_lock(root, create=True):
            verify_isolated_environment(environment)

            _require(
                type(recovery) is bool,
                "Invalid recovery option.",
            )

            initial = None
            marker = None
            current = None

            if recovery:
                from dataclasses import replace

                from updater.update_recovery_storage import (
                    read_recovery_journal,
                )

                from updater.isolated_transaction_marker import (
                    _inspect,
                )

                current = read_recovery_journal(
                    environment.control_root
                )

                _require(
                    current is not None
                    and current.state in (
                        "startup_blocked",
                        "exchange_started",
                        "exchange_verified",
                        "recovery_required",
                        "rollback_started",
                        "rollback_verified",
                    "rolled_back",),
                    "Interrupted transaction required.",
                )

                initial = replace(
                    current,
                    state="prepared",
                    revision=0,
                    history=("prepared",),
                )

                marker = _inspect(
                    environment,
                    initial,
                    current,
                )

                state = None

            else:
                state = verify_maintenance_runtime(root)

            raw = _read_runtime_state(root)

            require_process_evidence_clear(root)

            reservation = IsolatedTransactionReservation()

            record = {
                "environment": environment,
                "pid": os.getpid(),
                "thread": threading.get_ident(),
                "identity": _identity(root),
                "state": state,
                "raw": raw,
                "initial": initial,
                "marker": marker,
                "recovery": recovery,
                "rollback_released": False,
            }

            with _LOCK:
                _ACTIVE[reservation] = record

            try:
                if recovery:
                    reservation.verify_marked(
                        environment,
                        current,
                    )
                else:
                    reservation.verify(environment)

                yield reservation

                if record["marker"] is None:
                    reservation.verify(environment)

                else:
                    from updater.update_recovery_storage import (
                        read_recovery_journal,
                    )

                    current = read_recovery_journal(
                        environment.control_root
                    )

                    reservation.verify_marked(
                        environment, current
                    )

            finally:
                with _LOCK:
                    _ACTIVE.pop(reservation, None)

    except TransactionReservationError:
        raise

    except Exception as exc:
        raise TransactionReservationError(
            "Isolated transaction reservation failed."
        ) from exc


def require_reservation_production_authorization(evidence):
    """An isolated reservation never authorizes production."""

    raise TransactionReservationError(
        "Production reservation authorization unavailable."
    )
