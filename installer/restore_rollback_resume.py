"""Resume interrupted rollback under exclusive caller ownership.

Internal recovery primitive. Not a production restore entry point.
"""

from dataclasses import dataclass
import os

from installer.restore_mount_guard import (
    require_unmounted_exchange,
)

from installer.restore_move_ledger import (
    RestoreMoveLedger,
    _validate_sequence,
)

from installer.restore_move_recovery import (
    diagnose_restore_moves,
    _validate_roots,
    _validate_move,
    _identity,
)

from installer.restore_exchange import (
    ExchangeMove,
    _sync_move,
)


class RestoreRollbackResumeError(RuntimeError):
    """Rollback cannot safely continue."""


@dataclass(frozen=True)
class RollbackResumeResult:
    reversed_moves: int
    resolved_intents: int
    pending_moves: int
    ledger_clear: bool
    production_authorized: bool = False
    startup_unlocked: bool = False


def _require(condition, message):
    if not condition:
        raise RestoreRollbackResumeError(message)


def resume_restore_rollback(
    ledger,
    target,
    incoming,
    rollback,
):
    """Resolve pending intents and reverse completed moves.

    The caller must hold exclusive ownership of the roots
    and ledger throughout this operation.
    """

    _require(
        isinstance(ledger, RestoreMoveLedger),
        "Restore move ledger required.",
    )

    roots = (target, incoming, rollback)

    _validate_roots(roots)

    root_identities = tuple(
        _identity(root) for root in roots
    )

    for root in roots:
        _require(
            ledger.root != root
            and ledger.root not in root.parents
            and root not in ledger.root.parents,
            "Ledger overlaps exchange directories.",
        )

    def verify_roots():
        _validate_roots(roots)

        _require(
            tuple(
                _identity(root) for root in roots
            ) == root_identities,
            "Recovery root identity changed.",
        )

    def verify_location(source, destination, expected):
        verify_roots()

        _require(
            _identity(source) == expected
            and _identity(destination) is None,
            "Recovery path identity conflict.",
        )

    def reverse_move(move, *, pending=False):
        source, destination, expected = _validate_move(
            move, roots
        )

        verify_location(
            destination, source, expected
        )

        if not pending:
            ledger.append(
                "reverse_intent",
                source,
                destination,
                expected,
            )

        verify_location(
            destination, source, expected
        )

        require_unmounted_exchange(
            (destination).parent,
            (destination).name,
        )
        require_unmounted_exchange(
            (source).parent,
            (source).name,
        )

        os.rename(destination, source)

        verify_location(
            source, destination, expected
        )

        _sync_move(
            ExchangeMove(source, destination)
        )

        ledger.append(
            "reverse_done",
            source,
            destination,
            expected,
        )

    reversed_moves = 0
    resolved_intents = 0

    try:
        records = ledger.records()

        diagnosis = diagnose_restore_moves(
            ledger.root,
            target,
            incoming,
            rollback,
        )

        _require(
            ledger.records() == records,
            "Recovery evidence changed.",
        )

        _require(
            diagnosis.status != "manual_recovery_required",
            "Ambiguous recovery state.",
        )

        pending, completed = _validate_sequence(records)

        if pending is not None:
            phase, move = pending

            source, destination, expected = _validate_move(
                move, roots
            )

            if diagnosis.status == "forward_applied":
                verify_location(
                    destination, source, expected
                )

                _sync_move(
                    ExchangeMove(source, destination)
                )

                ledger.append(
                    "forward_done",
                    source,
                    destination,
                    expected,
                )

            elif diagnosis.status == "forward_not_applied":
                verify_location(
                    source, destination, expected
                )

                ledger.append(
                    "forward_cancelled",
                    source,
                    destination,
                    expected,
                )

            elif diagnosis.status == "reverse_applied":
                verify_location(
                    source, destination, expected
                )

                _sync_move(
                    ExchangeMove(source, destination)
                )

                ledger.append(
                    "reverse_done",
                    source,
                    destination,
                    expected,
                )

            elif diagnosis.status == "reverse_not_applied":
                reverse_move(move, pending=True)
                reversed_moves += 1

            else:
                raise RestoreRollbackResumeError(
                    "Unsupported pending recovery state."
                )

            resolved_intents += 1

        while True:
            verify_roots()

            pending, completed = _validate_sequence(
                ledger.records()
            )

            _require(
                pending is None,
                "Unresolved recovery intent.",
            )

            if not completed:
                break

            reverse_move(completed[-1])
            reversed_moves += 1

        verify_roots()

        pending, completed = _validate_sequence(
            ledger.records()
        )

        _require(
            pending is None and not completed,
            "Rollback evidence remains incomplete.",
        )

        return RollbackResumeResult(
            reversed_moves=reversed_moves,
            resolved_intents=resolved_intents,
            pending_moves=0,
            ledger_clear=True,
        )

    except RestoreRollbackResumeError:
        raise

    except (
        OSError,
        ValueError,
        RuntimeError,
        TypeError,
    ) as exc:
        raise RestoreRollbackResumeError(
            "Rollback interrupted; retain recovery evidence."
        ) from exc
