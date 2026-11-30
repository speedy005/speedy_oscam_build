"""Internal restore transaction integration.

Restricted to caller-owned isolated test environments.
Not connected to the production installer or frontend.
"""

from dataclasses import dataclass

from installer.restore_transaction_binding import (
    create_restore_binding,
    verify_restore_binding,
)
import tempfile

from installer.restore_shared_lock import restore_phase_lock

from installer.restore_local_staging import (
    verify_isolated_restore_staging,
    _sync_directory,
)
from app.core.runtime_recovery import (
    require_process_evidence_clear,
)

from installer.backup_manifest import (
    prepare_backup_manifest,
)

from installer.restore_transaction_digest import (
    restore_manifest_digest,
    prepare_restore_transaction_digests,
)

from installer.restore_grouped_exchange import (
    prepare_grouped_exchange,
)

from installer.restore_exchange import (
    ReversibleExchange,
)

from installer.restore_move_ledger import (
    RestoreMoveLedger,
    _validate_sequence,
)

from installer.restore_rollback_resume import (
    resume_restore_rollback,
)

from installer.restore_journal import (
    create_restore_journal,
    advance_restore_journal,
    inspect_restore_journal,
)

from installer.maintenance_lock import (
    runtime_instance_lock,
)

from installer.maintenance_integration import (
    verify_maintenance_runtime,
)


class RestoreTransactionFlowError(RuntimeError):
    """Restore transaction could not complete safely."""


@dataclass(frozen=True)
class RestoreTransactionFlowResult:
    transaction_id: str
    state: str
    manifest_sha256: str
    operations: int
    rollback_performed: bool
    production_authorized: bool = False
    startup_unlocked: bool = False


def _require(condition, message):
    if not condition:
        raise RestoreTransactionFlowError(message)


def _digest(program, runtime):
    return restore_manifest_digest(
        prepare_backup_manifest(program, runtime)
    )


def _run_isolated_transaction(
    sandbox,
    *,
    progress=None,
    staging=None,
    expected_staging_sha256=None,
    reservation=None,
):
    """Exercise a complete transaction in a dedicated fixture.

    Nested content is exchanged in top-level groups.
    Groups containing protected paths are rejected.
    """

    _require(
        sandbox.is_absolute()
        and sandbox.resolve() == sandbox
        and sandbox.is_dir()
        and sandbox.parent == (
            __import__("pathlib").Path(
                tempfile.gettempdir()
            ).resolve()
        )
        and sandbox.name.startswith(
            "speedy-restore-integration-"
        ),
        "Dedicated isolated fixture required.",
    )

    program = sandbox / "program"
    runtime = sandbox / "runtime"
    restored_program = sandbox / "restored-program"
    restored_runtime = sandbox / "restored-runtime"
    control = sandbox / "control"

    if staging is not None:
        verify_isolated_restore_staging(
            sandbox, staging
        )

        restored_program = staging.program.incoming
        restored_runtime = staging.runtime.incoming

    roots = (
        program,
        runtime,
        restored_program,
        restored_runtime,
        control,
    )

    for root in roots:
        _require(
            root.is_dir()
            and root.resolve() == root,
            "Invalid isolated transaction root.",
        )

    _require(
        not any(control.iterdir()),
        "Transaction control directory is not empty.",
    )

    with restore_phase_lock(runtime, reservation):
        verify_maintenance_runtime(runtime)
        require_process_evidence_clear(runtime)

        if staging is not None:
            verify_isolated_restore_staging(
                sandbox, staging
            )

            _require(
                not any(staging.program.rollback.iterdir())
                and not any(staging.runtime.rollback.iterdir()),
                "Existing rollback evidence retained.",
            )

            staged_manifest = prepare_backup_manifest(
                restored_program, restored_runtime
            )

            _require(
                not staged_manifest.excluded
                and staged_manifest.sha256
                == expected_staging_sha256,
                "Verified staging manifest required.",
            )
        else:
            _require(
                expected_staging_sha256 is None,
                "Unexpected staging digest.",
            )

        actions = prepare_grouped_exchange(
            program,
            runtime,
            restored_program,
            restored_runtime,
        )

        current_digest, restored_digest = (
            prepare_restore_transaction_digests(
                program,
                runtime,
                restored_program,
                restored_runtime,
            )
        )

        if staging is not None:
            verify_isolated_restore_staging(
                sandbox, staging
            )

            _require(
                prepare_backup_manifest(
                    restored_program, restored_runtime
                ).sha256 == expected_staging_sha256,
                "Staging changed before transaction.",
            )

        require_process_evidence_clear(runtime)

        journal = create_restore_journal(
            runtime,
            current_digest,
            restored_digest,
        )

        transaction_root = (
            control / journal.transaction_id
        )

        transaction_root.mkdir(mode=0o700)
        _sync_directory(transaction_root)
        _sync_directory(control)

        exchanges = {}
        recovery = []

        for scope, target, incoming in (
            ("program", program, restored_program),
            ("runtime", runtime, restored_runtime),
        ):
            ledger_root = transaction_root / scope
            ledger_root.mkdir(mode=0o700)

            if staging is None:
                rollback = sandbox / (
                    scope + "-rollback"
                )
                rollback.mkdir(mode=0o700)
                _sync_directory(rollback)
                _sync_directory(sandbox)
            else:
                rollback = getattr(
                    staging, scope
                ).rollback

            ledger = RestoreMoveLedger(ledger_root)

            exchanges[scope] = ReversibleExchange(
                target,
                incoming,
                rollback,
                ledger=ledger,
            )

            recovery.append(
                (ledger, target, incoming, rollback)
            )

        binding_exchanges = tuple(
            (ledger.root, target, incoming, rollback)
            for ledger, target, incoming, rollback in recovery
        )

        binding_digest = create_restore_binding(
            transaction_root,
            journal.transaction_id,
            binding_exchanges,
        )

        def require_binding():
            if staging is not None:
                verify_isolated_restore_staging(
                    sandbox, staging
                )

            _require(
                journal is not None
                and inspect_restore_journal(runtime)
                == journal
                and (
                    journal.state == "prepared"
                    or journal.binding_sha256
                    == binding_digest
                ),
                "Persistent binding anchor mismatch.",
            )

            if verify_restore_binding(
                transaction_root,
                journal.transaction_id,
                binding_exchanges,
            ) != binding_digest:
                raise RestoreTransactionFlowError(
                    "Restore transaction binding changed."
                )

        require_binding()
        journal = advance_restore_journal(
            runtime,
            journal,
            "applying",
            binding_sha256=binding_digest,
        )

        _require(
            journal.binding_sha256 == binding_digest
            and inspect_restore_journal(runtime) == journal,
            "Persistent binding anchor unavailable.",
        )

        operations = 0

        try:
            for action in actions:
                require_binding()
                exchanges[action.scope].apply(
                    action.path,
                    action.operation,
                )

                operations += 1

                if progress is not None:
                    progress(
                        "restore_applying",
                        operations,
                        len(actions),
                    )

            require_binding()
            journal = advance_restore_journal(
                runtime, journal, "verifying"
            )

            _require(
                _digest(program, runtime)
                == restored_digest,
                "Restored manifest mismatch.",
            )

            for ledger, _, _, _ in recovery:
                pending, completed = (
                    _validate_sequence(
                        ledger.records()
                    )
                )

                _require(
                    pending is None,
                    "Pending restore operation.",
                )

        except BaseException:
            journal = inspect_restore_journal(
                runtime
            )

            require_binding()
            journal = advance_restore_journal(
                runtime, journal, "rolling_back"
            )

            for evidence in reversed(recovery):
                require_binding()

                result = resume_restore_rollback(
                    *evidence
                )

                _require(
                    result.ledger_clear,
                    "Rollback ledger remains incomplete.",
                )

            _require(
                _digest(program, runtime)
                == current_digest,
                "Original manifest mismatch after rollback.",
            )

            require_binding()
            advance_restore_journal(
                runtime, journal, "rolled_back"
            )

            raise

        # Commit only after content and ledger verification.
        # If persistence fails here, retain all evidence.
        require_binding()
        journal = advance_restore_journal(
            runtime, journal, "committed"
        )

        return RestoreTransactionFlowResult(
            transaction_id=journal.transaction_id,
            state=journal.state,
            manifest_sha256=restored_digest,
            operations=operations,
            rollback_performed=False,
        )
