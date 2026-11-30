"""Shared runtime reservation for isolated restore recovery."""

from contextlib import contextmanager

from installer.restore_dynamic_recovery import _resolve

from installer.restore_shared_lock import (
    RestoreRuntimeReservation,
)

from installer.restore_journal import (
    inspect_restore_journal,
)

from installer.restore_transaction_binding import (
    verify_restore_binding,
)

from installer.maintenance_lock import runtime_instance_lock

from app.core.runtime_recovery import (
    require_process_evidence_clear,
)


class RestoreRecoveryLockError(RuntimeError):
    """Persistent recovery reservation cannot be established."""


def _require(condition, message):
    if not condition:
        raise RestoreRecoveryLockError(message)


@contextmanager
def isolated_restore_recovery_reservation(
    sandbox, *, transaction_id
):
    """Reserve the runtime without clearing restore protection."""

    journal, evidence = _resolve(
        sandbox,
        transaction_id,
    )

    program, runtime, control, exchanges = evidence

    _require(
        journal.state in {
            "applying",
            "verifying",
            "rolling_back",
        },
        "Interrupted restore required.",
    )

    reservation = RestoreRuntimeReservation(runtime)

    with runtime_instance_lock(runtime):

        require_process_evidence_clear(runtime)

        current, current_evidence = _resolve(
            sandbox,
            transaction_id,
        )

        _require(
            current == journal
            and current_evidence == evidence,
            "Recovery evidence changed before reservation.",
        )

        binding = verify_restore_binding(
            control,
            transaction_id,
            exchanges,
        )

        _require(
            binding == journal.binding_sha256,
            "Recovery binding mismatch.",
        )

        require_process_evidence_clear(runtime)

        reservation._active = True

        try:
            reservation.verify(runtime)

            yield reservation

            reservation.verify(runtime)

            terminal = inspect_restore_journal(runtime)

            _require(
                terminal is not None
                and terminal.transaction_id == transaction_id
                and terminal.binding_sha256 == binding
                and terminal.state in {
                    "applying",
                    "verifying",
                    "rolling_back",
                    "rolled_back",
                },
                "Persistent recovery protection changed.",
            )

            _require(
                verify_restore_binding(
                    control,
                    transaction_id,
                    exchanges,
                ) == binding,
                "Recovery binding changed.",
            )

            require_process_evidence_clear(runtime)

        finally:
            reservation._active = False
