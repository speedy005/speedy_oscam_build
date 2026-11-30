"""Controlled abort of isolated prepared restore transactions."""

from dataclasses import dataclass
from pathlib import Path
import re
import tempfile

from installer.maintenance_lock import runtime_instance_lock

from installer.restore_journal import (
    inspect_restore_journal,
    advance_restore_journal,
)

from installer.restore_prepared_diagnosis import (
    _directory_identity,
    _inspect_control,
    _verify_unanchored_binding,
    _diagnose_prepared_restore_locked,
)

from app.core.runtime_recovery import (
    require_process_evidence_clear,
)


class RestorePreparedAbortError(RuntimeError):
    """Prepared transaction cannot safely be aborted."""


@dataclass(frozen=True)
class PreparedAbortResult:
    transaction_id: str
    state: str
    journal_persisted: bool = True
    original_data_preserved: bool = True
    evidence_retained: bool = True
    rollback_performed: bool = False
    startup_unlocked: bool = False
    production_authorized: bool = False


def _require(condition, message):
    if not condition:
        raise RestorePreparedAbortError(message)


def abort_isolated_prepared_restore(
    sandbox, *, transaction_id, confirmed=False
):
    """Persist an abort without moving or deleting restored data."""

    _require(
        confirmed is True,
        "Explicit abort confirmation required.",
    )

    _require(
        isinstance(sandbox, Path)
        and sandbox.is_absolute()
        and sandbox.resolve(strict=True) == sandbox
        and sandbox.parent
        == Path(tempfile.gettempdir()).resolve()
        and sandbox.name.startswith(
            "speedy-restore-integration-"
        ),
        "Dedicated isolated restore sandbox required.",
    )

    _require(
        isinstance(transaction_id, str)
        and re.fullmatch(
            r"[0-9a-f]{32}", transaction_id
        ) is not None,
        "Invalid transaction identifier.",
    )

    runtime = sandbox / "runtime"
    program = sandbox / "program"
    control = sandbox / "control"

    roots = (sandbox, runtime, program, control)

    identities = tuple(
        _directory_identity(root) for root in roots
    )

    with runtime_instance_lock(runtime, create=False):
        require_process_evidence_clear(runtime)

        journal = inspect_restore_journal(runtime)

        _require(
            journal is not None
            and journal.transaction_id == transaction_id
            and journal.state == "prepared"
            and journal.binding_sha256 is None,
            "Unbound prepared transaction required.",
        )

        evidence = _inspect_control(
            control, transaction_id
        )

        first = _diagnose_prepared_restore_locked(
            sandbox,
            transaction_id=transaction_id,
        )

        _require(
            first.preparation_evidence_complete
            and first.original_manifest_verified
            and first.incoming_manifest_verified
            and first.binding_content_verified
            and first.empty_ledgers_verified
            and not first.binding_anchored,
            "Complete preparation evidence required.",
        )

        second = _diagnose_prepared_restore_locked(
            sandbox,
            transaction_id=transaction_id,
        )

        _require(
            second == first,
            "Preparation diagnosis changed.",
        )

        _require(
            _inspect_control(
                control, transaction_id
            ) == evidence,
            "Preparation control evidence changed.",
        )

        _require(
            tuple(
                _directory_identity(root)
                for root in roots
            ) == identities,
            "Restore directory identities changed.",
        )

        require_process_evidence_clear(runtime)

        _require(
            inspect_restore_journal(runtime) == journal,
            "Prepared journal changed.",
        )

        observed_digest = _verify_unanchored_binding(
            control, transaction_id
        )

        _require(
            _inspect_control(
                control, transaction_id
            ) == evidence,
            "Abort evidence changed before persistence.",
        )

        updated = advance_restore_journal(
            runtime,
            journal,
            "aborted",
            abort_evidence_sha256=observed_digest,
        )

        _require(
            updated.state == "aborted"
            and updated.revision == 1
            and updated.transaction_id == transaction_id
            and updated.binding_sha256 is None
            and updated.abort_evidence_sha256
                == observed_digest
            and updated.current_sha256
                == journal.current_sha256
            and updated.restored_sha256
                == journal.restored_sha256
            and inspect_restore_journal(runtime) == updated,
            "Abort journal verification failed.",
        )

        _require(
            _inspect_control(
                control, transaction_id
            ) == evidence,
            "Abort control evidence changed.",
        )

        require_process_evidence_clear(runtime)

        return PreparedAbortResult(
            transaction_id=transaction_id,
            state="aborted",
        )
