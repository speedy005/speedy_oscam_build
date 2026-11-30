"""Persistent rollback initiation after isolated restore interruption."""

from installer.restore_dynamic_recovery import (
    _resolve,
    recover_isolated_dynamic_rollback,
)

from installer.restore_journal import (
    inspect_restore_journal,
    advance_restore_journal,
)

from installer.restore_transaction_binding import (
    verify_restore_binding,
)

from installer.restore_shared_lock import restore_phase_lock

from installer.restore_recovery_lock import (
    isolated_restore_recovery_reservation,
)

from app.core.runtime_recovery import (
    require_process_evidence_clear,
)


class RestoreCrashRollbackError(RuntimeError):
    """Interrupted restore cannot safely enter rollback."""


def _require(condition, message):
    if not condition:
        raise RestoreCrashRollbackError(message)


def initiate_isolated_crash_rollback(
    sandbox, *, transaction_id, reservation=None
):
    """Persist rollback intent without releasing startup protection."""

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
        "Interrupted restore state required.",
    )

    with restore_phase_lock(runtime, reservation):

        require_process_evidence_clear(runtime)

        current, current_evidence = _resolve(
            sandbox,
            transaction_id,
        )

        _require(
            current == journal
            and current_evidence == evidence,
            "Restore evidence changed before rollback.",
        )

        binding = verify_restore_binding(
            control,
            transaction_id,
            exchanges,
        )

        _require(
            binding == journal.binding_sha256,
            "Restore binding mismatch.",
        )

        require_process_evidence_clear(runtime)

        _require(
            inspect_restore_journal(runtime) == journal,
            "Restore journal changed.",
        )

        if journal.state == "rolling_back":
            return journal

        updated = advance_restore_journal(
            runtime,
            journal,
            "rolling_back",
        )

        _require(
            updated.state == "rolling_back"
            and updated.transaction_id == transaction_id
            and updated.binding_sha256 == binding,
            "Rollback intent verification failed.",
        )

        _require(
            inspect_restore_journal(runtime) == updated,
            "Persistent rollback intent unavailable.",
        )

        _require(
            verify_restore_binding(
                control,
                transaction_id,
                exchanges,
            ) == binding,
            "Restore binding changed.",
        )

        return updated


def recover_isolated_interrupted_restore(
    sandbox, *, transaction_id
):
    """Initiate or resume rollback using persistent evidence."""

    with isolated_restore_recovery_reservation(
        sandbox,
        transaction_id=transaction_id,
    ) as reservation:

        initiate_isolated_crash_rollback(
            sandbox,
            transaction_id=transaction_id,
            reservation=reservation,
        )

        reservation.verify(sandbox / "runtime")

        return recover_isolated_dynamic_rollback(
            sandbox,
            transaction_id=transaction_id,
            reservation=reservation,
        )
