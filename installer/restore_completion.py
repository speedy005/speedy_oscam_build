"""Locked restore completion verification.

Verification does not remove recovery markers or authorize startup.
"""

from dataclasses import dataclass
import os

from installer.restore_transaction_binding import (
    verify_restore_binding,
)

from installer.backup_manifest import (
    prepare_backup_manifest,
)

from installer.maintenance_lock import (
    runtime_instance_lock,
    _validate_root,
)

from installer.restore_journal import (
    inspect_restore_journal,
)

from installer.restore_transaction_digest import (
    restore_manifest_digest,
)

from installer.restore_move_ledger import (
    inspect_move_ledger,
    _validate_sequence,
)

from installer.restore_move_recovery import (
    diagnose_restore_moves,
)


class RestoreCompletionError(RuntimeError):
    """Restore completion could not be verified."""


@dataclass(frozen=True)
class VerifiedRestoreCompletion:
    transaction_id: str
    state: str
    manifest_sha256: str
    completed_moves: int
    runtime_lock_acquired: bool = True
    manifest_verified: bool = True
    ledger_verified: bool = True
    read_only: bool = True
    startup_unlocked: bool = False
    journal_removed: bool = False
    production_authorized: bool = False


def _require(condition, message):
    if not condition:
        raise RestoreCompletionError(message)


def _identity(path):
    info = path.lstat()

    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_uid,
    )


def _verify_restore_completion_locked(
    program_root,
    runtime_root,
    control_root,
    exchanges,
    *,
    transaction_id,
    lock_context,
):
    """Verify terminal restore evidence under the runtime lock.

    Each exchange is a tuple containing:
    ledger root, target root, incoming root, rollback root.

    The control directory must be named after the transaction.
    """

    try:
        _validate_root(runtime_root)
        _validate_root(control_root)

        _require(
            control_root.name == transaction_id,
            "Restore transaction directory mismatch.",
        )

        _require(
            isinstance(exchanges, (tuple, list))
            and len(exchanges) == 2,
            "Program and runtime exchange evidence required.",
        )

        roots = [program_root, runtime_root, control_root]

        for root in roots:
            _require(
                root.is_absolute()
                and root.resolve() == root
                and root.is_dir(),
                "Invalid restore completion root.",
            )

        for index, root in enumerate(roots):
            for other in roots[index + 1:]:
                _require(
                    root != other
                    and root not in other.parents
                    and other not in root.parents,
                    "Restore completion roots overlap.",
                )

        with lock_context:
            journal = inspect_restore_journal(
                runtime_root
            )

            _require(
                journal is not None
                and journal.transaction_id
                == transaction_id,
                "Restore transaction identity mismatch.",
            )

            _require(
                journal.state in {
                    "committed", "rolled_back"
                },
                "Restore journal is not terminal.",
            )

            if journal.binding_sha256 is not None:
                _require(
                    verify_restore_binding(
                        control_root,
                        transaction_id,
                        exchanges,
                    ) == journal.binding_sha256,
                    "Persistent binding anchor mismatch.",
                )

            identities = tuple(
                _identity(root) for root in roots
            )

            expected_targets = {
                program_root,
                runtime_root,
            }

            seen_targets = set()
            seen_ledgers = set()
            evidence = []
            completed_count = 0
            all_exchange_roots = []

            for exchange in exchanges:
                _require(
                    isinstance(exchange, (tuple, list))
                    and len(exchange) == 4,
                    "Invalid exchange evidence.",
                )

                ledger_root, target, incoming, rollback = (
                    exchange
                )

                _require(
                    target in expected_targets
                    and target not in seen_targets,
                    "Unexpected or duplicate exchange target.",
                )

                _require(
                    ledger_root.parent == control_root
                    and ledger_root not in seen_ledgers,
                    "Exchange ledger transaction mismatch.",
                )

                seen_targets.add(target)
                seen_ledgers.add(ledger_root)

                for staging in (incoming, rollback):
                    for protected in roots:
                        _require(
                            staging != protected
                            and staging not in protected.parents
                            and protected not in staging.parents,
                            "Staging overlaps protected root.",
                        )

                all_exchange_roots.extend(
                    (target, incoming, rollback)
                )

                records = inspect_move_ledger(
                    ledger_root
                )

                status = diagnose_restore_moves(
                    ledger_root,
                    target,
                    incoming,
                    rollback,
                )

                pending, completed = _validate_sequence(
                    records
                )

                _require(
                    pending is None
                    and status.pending_phase is None,
                    "Unresolved restore move intent.",
                )

                if journal.state == "rolled_back":
                    _require(
                        not completed
                        and not status.recovery_required
                        and not any(rollback.iterdir()),
                        "Rollback evidence incomplete.",
                    )

                completed_count += len(completed)

                evidence.append(
                    (
                        ledger_root,
                        records,
                        target,
                        incoming,
                        rollback,
                        tuple(
                            _identity(root)
                            for root in (
                                ledger_root,
                                target,
                                incoming,
                                rollback,
                            )
                        ),
                    )
                )

            for index, root in enumerate(
                all_exchange_roots
            ):
                for other in all_exchange_roots[index + 1:]:
                    _require(
                        root != other
                        and root not in other.parents
                        and other not in root.parents,
                        "Exchange directories overlap.",
                    )

            _require(
                seen_targets == expected_targets,
                "Missing exchange target.",
            )

            manifest = prepare_backup_manifest(
                program_root,
                runtime_root,
            )

            digest = restore_manifest_digest(manifest)

            expected_digest = (
                journal.current_sha256
                if journal.state == "rolled_back"
                else journal.restored_sha256
            )

            _require(
                digest == expected_digest,
                "Restore completion manifest mismatch.",
            )

            for (
                ledger_root,
                records,
                target,
                incoming,
                rollback,
                expected_identities,
            ) in evidence:
                _require(
                    inspect_move_ledger(ledger_root)
                    == records,
                    "Restore ledger changed.",
                )

                _require(
                    tuple(
                        _identity(root)
                        for root in (
                            ledger_root,
                            target,
                            incoming,
                            rollback,
                        )
                    ) == expected_identities,
                    "Exchange root identity changed.",
                )

            _require(
                inspect_restore_journal(runtime_root)
                == journal,
                "Restore journal changed.",
            )

            _require(
                tuple(
                    _identity(root) for root in roots
                ) == identities,
                "Restore root identity changed.",
            )

            _require(
                prepare_backup_manifest(
                    program_root, runtime_root
                ) == manifest,
                "Restore manifest changed.",
            )

            if journal.binding_sha256 is not None:
                _require(
                    verify_restore_binding(
                        control_root,
                        transaction_id,
                        exchanges,
                    ) == journal.binding_sha256,
                    "Persistent binding anchor changed.",
                )

            return VerifiedRestoreCompletion(
                transaction_id=transaction_id,
                state=journal.state,
                manifest_sha256=digest,
                completed_moves=completed_count,
            )

    except RestoreCompletionError:
        raise

    except Exception as exc:
        raise RestoreCompletionError(
            "Restore completion verification failed."
        ) from exc



def verify_restore_completion(
    program_root,
    runtime_root,
    control_root,
    exchanges,
    *,
    transaction_id,
):
    """Verify completion while holding the runtime lock."""

    return _verify_restore_completion_locked(
        program_root,
        runtime_root,
        control_root,
        exchanges,
        transaction_id=transaction_id,
        lock_context=runtime_instance_lock(
            runtime_root, create=True
        ),
    )
