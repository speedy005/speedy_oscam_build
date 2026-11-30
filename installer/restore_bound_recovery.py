"""Independent bound restore verification and recovery."""

from dataclasses import dataclass

from installer.restore_semantic_preflight import (
    verify_restore_semantic_preflight,
)

from installer.restore_shared_lock import restore_phase_lock

from app.core.runtime_recovery import (
    require_process_evidence_clear,
)

from installer.restore_transaction_binding import (
    verify_restore_binding,
)

from installer.restore_completion import (
    verify_restore_completion,
)

from installer.restore_journal import (
    inspect_restore_journal,
    advance_restore_journal,
)

from installer.restore_move_ledger import (
    RestoreMoveLedger,
    _validate_sequence,
)

from installer.restore_rollback_resume import (
    resume_restore_rollback,
)

from installer.maintenance_lock import (
    runtime_instance_lock,
)

from installer.backup_manifest import (
    prepare_backup_manifest,
)

from installer.restore_transaction_digest import (
    restore_manifest_digest,
)


class RestoreBoundRecoveryError(RuntimeError):
    """Bound restore verification or recovery failed."""


@dataclass(frozen=True)
class BoundRollbackResult:
    transaction_id: str
    binding_sha256: str
    reversed_moves: int
    resolved_intents: int
    manifest_verified: bool
    ledger_clear: bool
    startup_unlocked: bool = False
    production_authorized: bool = False


def _require(condition, message):
    if not condition:
        raise RestoreBoundRecoveryError(message)


def _verify_targets(
    program, runtime, control, exchanges
):
    _require(
        isinstance(exchanges, (tuple, list))
        and len(exchanges) == 2,
        "Two exchange scopes required.",
    )

    _require(
        all(
            isinstance(item, (tuple, list))
            and len(item) == 4
            for item in exchanges
        ),
        "Invalid exchange structure.",
    )

    _require(
        {item[1] for item in exchanges}
        == {program, runtime},
        "Exchange target mismatch.",
    )

    _require(
        all(
            item[0].parent == control
            for item in exchanges
        ),
        "Ledger directory mismatch.",
    )


def verify_bound_restore_completion(
    program,
    runtime,
    control,
    exchanges,
    *,
    transaction_id,
):
    """Verify completion against persistent binding."""

    try:
        _verify_targets(
            program, runtime, control, exchanges
        )

        journal = inspect_restore_journal(runtime)

        before = verify_restore_binding(
            control, transaction_id, exchanges
        )

        _require(
            journal is not None
            and journal.transaction_id == transaction_id
            and journal.binding_sha256 == before,
            "Persistent binding anchor mismatch.",
        )

        result = verify_restore_completion(
            program,
            runtime,
            control,
            exchanges,
            transaction_id=transaction_id,
        )

        after = verify_restore_binding(
            control, transaction_id, exchanges
        )

        _require(
            before == after
            and inspect_restore_journal(runtime)
            == journal,
            "Transaction binding changed.",
        )

        _require(
            result.transaction_id == transaction_id
            and result.manifest_verified
            and result.ledger_verified
            and not result.startup_unlocked,
            "Invalid completion evidence.",
        )

        return result

    except RestoreBoundRecoveryError:
        raise

    except (
        OSError,
        ValueError,
        RuntimeError,
        TypeError,
        AttributeError,
    ) as exc:
        raise RestoreBoundRecoveryError(
            "Bound completion verification failed."
        ) from exc


def _resume_bound_restore_rollback(
    program,
    runtime,
    control,
    exchanges,
    *,
    transaction_id,
    finalize=False,
    reservation=None,
):
    """Resume rollback without clearing recovery markers."""

    try:
        _verify_targets(
            program, runtime, control, exchanges
        )

        with restore_phase_lock(runtime, reservation):
            require_process_evidence_clear(runtime)

            journal = inspect_restore_journal(
                runtime
            )

            _require(
                journal is not None
                and journal.transaction_id
                == transaction_id,
                "Restore journal mismatch.",
            )

            _require(
                journal.state == "rolling_back",
                "Rollback state required.",
            )

            binding = verify_restore_binding(
                control,
                transaction_id,
                exchanges,
            )

            _require(
                journal.binding_sha256 == binding,
                "Persistent binding anchor mismatch.",
            )

            def require_binding():
                require_process_evidence_clear(runtime)

                _require(
                    verify_restore_binding(
                        control,
                        transaction_id,
                        exchanges,
                    ) == binding,
                    "Transaction binding changed.",
                )

                _require(
                    inspect_restore_journal(
                        runtime
                    ) == journal,
                    "Restore journal changed.",
                )

            # Validate every persistent ledger before
            # performing any rollback filesystem mutation.
            preflight_records = {}
            semantic_evidence = {}

            for evidence in exchanges:
                require_binding()

                ledger_root, target, incoming, rollback = (
                    evidence
                )

                ledger = RestoreMoveLedger.reopen(
                    ledger_root
                )

                records = tuple(ledger.records())

                _validate_sequence(records)

                preflight_records[ledger_root] = records

                semantic = verify_restore_semantic_preflight(
                    ledger, target, incoming, rollback
                )

                _require(
                    semantic.records == records,
                    "Semantic ledger evidence mismatch.",
                )

                semantic_evidence[ledger_root] = semantic

                require_binding()

            # Recheck all scopes after the complete preflight.
            for evidence in exchanges:
                ledger_root, target, incoming, rollback = evidence

                ledger = RestoreMoveLedger.reopen(
                    ledger_root
                )

                _require(
                    tuple(ledger.records())
                    == preflight_records[ledger_root],
                    "Move ledger changed during preflight.",
                )

                _require(
                    verify_restore_semantic_preflight(
                        ledger, target, incoming, rollback
                    ) == semantic_evidence[ledger_root],
                    "Semantic evidence changed during preflight.",
                )

            require_binding()

            reversed_moves = 0
            resolved_intents = 0

            for evidence in reversed(exchanges):
                require_binding()

                ledger_root, target, incoming, rollback = (
                    evidence
                )

                ledger = RestoreMoveLedger.reopen(
                    ledger_root
                )

                _require(
                    tuple(ledger.records())
                    == preflight_records[ledger_root],
                    "Move ledger changed after preflight.",
                )

                _require(
                    verify_restore_semantic_preflight(
                        ledger, target, incoming, rollback
                    ) == semantic_evidence[ledger_root],
                    "Semantic evidence changed after preflight.",
                )

                require_binding()

                result = resume_restore_rollback(
                    ledger,
                    target,
                    incoming,
                    rollback,
                )

                _require(
                    result.ledger_clear,
                    "Rollback ledger not clear.",
                )

                reversed_moves += (
                    result.reversed_moves
                )

                resolved_intents += (
                    result.resolved_intents
                )

                require_binding()

            manifest = prepare_backup_manifest(
                program, runtime
            )

            _require(
                restore_manifest_digest(manifest)
                == journal.current_sha256,
                "Original manifest mismatch.",
            )

            require_binding()

            for evidence in exchanges:
                ledger_root, _, _, rollback = evidence

                ledger = RestoreMoveLedger.reopen(
                    ledger_root
                )

                pending, completed = _validate_sequence(
                    ledger.records()
                )

                _require(
                    pending is None and not completed,
                    "Rollback ledger contains unresolved moves.",
                )

                _require(
                    not any(rollback.iterdir()),
                    "Rollback directory is not empty.",
                )

            require_binding()

            _require(
                restore_manifest_digest(
                    prepare_backup_manifest(program, runtime)
                ) == journal.current_sha256,
                "Original manifest changed.",
            )

            require_binding()

            if finalize:
                terminal = advance_restore_journal(
                    runtime, journal, "rolled_back"
                )

                _require(
                    inspect_restore_journal(runtime) == terminal
                    and terminal.state == "rolled_back",
                    "Terminal journal verification failed.",
                )

            return BoundRollbackResult(
                transaction_id=transaction_id,
                binding_sha256=binding,
                reversed_moves=reversed_moves,
                resolved_intents=resolved_intents,
                manifest_verified=True,
                ledger_clear=True,
            )

    except RestoreBoundRecoveryError:
        raise

    except (
        OSError,
        ValueError,
        RuntimeError,
        TypeError,
        AttributeError,
    ) as exc:
        raise RestoreBoundRecoveryError(
            "Bound rollback recovery failed."
        ) from exc



def resume_bound_restore_rollback(
    program,
    runtime,
    control,
    exchanges,
    *,
    transaction_id,
):
    """Resume rollback and retain the recovery state."""

    return _resume_bound_restore_rollback(
        program,
        runtime,
        control,
        exchanges,
        transaction_id=transaction_id,
        finalize=False,
    )


def finalize_bound_restore_rollback(
    program,
    runtime,
    control,
    exchanges,
    *,
    transaction_id,
    reservation=None,
):
    """Finalize verified rollback without unlocking startup."""

    return _resume_bound_restore_rollback(
        program,
        runtime,
        control,
        exchanges,
        transaction_id=transaction_id,
        finalize=True,
        reservation=reservation,
    )
