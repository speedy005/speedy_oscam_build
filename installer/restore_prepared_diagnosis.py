"""Read-only diagnosis of unbound prepared restore transactions."""

from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path

import hashlib
import os
import re
import stat
import tempfile

from installer.restore_journal import (
    inspect_restore_journal,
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

from installer.restore_transaction_binding import (
    BINDING_NAME,
    MAX_BINDING_BYTES,
    _read,
    verify_restore_binding,
    resolve_isolated_restore_exchanges,
)

from installer.download_storage import (
    _open_private_directory,
)

from installer.restore_move_ledger import (
    LEDGER_NAME,
)

from installer.restore_mount_guard import (
    require_unmounted_exchange,
)

from installer.restore_move_ledger import (
    RestoreMoveLedger,
)

from app.core.runtime_recovery import (
    require_process_evidence_clear,
)


class RestorePreparedDiagnosisError(RuntimeError):
    """Prepared transaction cannot safely be diagnosed."""


@dataclass(frozen=True)
class PreparedRestoreDiagnosis:
    transaction_id: str
    status: str
    original_manifest_verified: bool
    transaction_directory_present: bool
    binding_present: bool
    binding_anchored: bool
    ledger_count: int
    empty_ledgers_verified: bool
    binding_content_verified: bool = False
    incoming_manifest_verified: bool = False
    preparation_evidence_complete: bool = False
    read_only: bool = True
    recovery_required: bool = True
    startup_unlocked: bool = False
    recovery_authorized: bool = False
    production_authorized: bool = False


def _require(condition, message):
    if not condition:
        raise RestorePreparedDiagnosisError(message)


def _directory_identity(path):
    info = path.lstat()

    _require(
        path.resolve(strict=True) == path
        and stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.geteuid()
        and stat.S_IMODE(info.st_mode) == 0o700,
        "Unsafe diagnosis directory.",
    )

    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_uid,
    )


def _optional_identity(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None

    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_uid,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )



def _verify_unanchored_binding(
    control, transaction_id
):
    """Check consistency without trusting the binding as an anchor."""

    transaction = control / transaction_id

    directory = _open_private_directory(transaction)

    try:
        raw = _read(directory)

        # This digest identifies observed bytes only.
        # It is not a trusted journal anchor.
        observed_digest = hashlib.sha256(raw).hexdigest()

        exchanges = resolve_isolated_restore_exchanges(
            control.parent,
            transaction_id,
            observed_digest,
        )

        _require(
            verify_restore_binding(
                transaction,
                transaction_id,
                exchanges,
            ) == observed_digest,
            "Unanchored binding content mismatch.",
        )

        for ledger_root, target, incoming, rollback in exchanges:
            ledger = RestoreMoveLedger.reopen(
                ledger_root
            )

            _require(
                not ledger.records(),
                "Prepared binding contains movement records.",
            )

            _require(
                tuple(sorted(ledger_root.iterdir()))
                == (ledger_root / LEDGER_NAME,),
                "Unexpected prepared ledger entries.",
            )

            _require(
                not any(rollback.iterdir()),
                "Prepared rollback directory is not empty.",
            )

            for root in (target, incoming, rollback):
                require_unmounted_exchange(
                    root.parent, root.name
                )

        _require(
            _read(directory) == raw,
            "Unanchored binding changed during inspection.",
        )

        _require(
            verify_restore_binding(
                transaction,
                transaction_id,
                exchanges,
            ) == observed_digest,
            "Unanchored directory identities changed.",
        )

        return observed_digest

    finally:
        os.close(directory)


def _inspect_control(control, transaction_id):
    transaction = control / transaction_id

    entries = tuple(sorted(control.iterdir()))

    if not entries:
        return (
            "journal_only",
            False,
            False,
            0,
            False,
            (),
        )

    _require(
        entries == (transaction,),
        "Unexpected transaction control entries.",
    )

    _directory_identity(transaction)

    children = tuple(sorted(transaction.iterdir()))

    allowed = {
        "program",
        "runtime",
        BINDING_NAME,
    }

    _require(
        all(path.name in allowed for path in children),
        "Unexpected prepared transaction entries.",
    )

    evidence = [
        (transaction, _optional_identity(transaction))
    ]

    ledger_count = 0

    for name in ("program", "runtime"):
        ledger_root = transaction / name

        identity = _optional_identity(ledger_root)

        if identity is None:
            continue

        _directory_identity(ledger_root)

        ledger = RestoreMoveLedger.reopen(ledger_root)

        _require(
            not ledger.records(),
            "Prepared transaction contains move records.",
        )

        _require(
            tuple(sorted(ledger_root.iterdir()))
            == (ledger_root / LEDGER_NAME,),
            "Unexpected prepared ledger entries.",
        )

        ledger_count += 1

        evidence.append(
            (ledger_root, identity)
        )

        for entry in sorted(ledger_root.iterdir()):
            evidence.append(
                (entry, _optional_identity(entry))
            )

    binding = transaction / BINDING_NAME

    binding_identity = _optional_identity(binding)

    binding_present = binding_identity is not None

    if binding_present:
        info = binding.lstat()

        _require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.geteuid()
            and info.st_nlink == 1
            and stat.S_IMODE(info.st_mode) == 0o600
            and 0 < info.st_size <= MAX_BINDING_BYTES,
            "Unsafe unanchored binding file.",
        )

        _require(
            ledger_count == 2,
            "Binding exists without complete ledgers.",
        )

        observed_digest = _verify_unanchored_binding(
            control, transaction_id
        )

        evidence.append(
            (binding, binding_identity, observed_digest)
        )

    status = (
        "binding_unanchored"
        if binding_present
        else "preparation_incomplete"
    )

    return (
        status,
        True,
        binding_present,
        ledger_count,
        ledger_count == 2,
        tuple(evidence),
    )



def _verify_prepared_incoming(
    control, journal, original_manifest
):
    """Compare staged contents with persistent restore evidence."""

    transaction = control / journal.transaction_id

    directory = _open_private_directory(transaction)

    try:
        raw = _read(directory)

        observed_digest = hashlib.sha256(
            raw
        ).hexdigest()

        exchanges = resolve_isolated_restore_exchanges(
            control.parent,
            journal.transaction_id,
            observed_digest,
        )

        incoming = {
            target.name: incoming_root
            for _, target, incoming_root, _ in exchanges
        }

        _require(
            set(incoming) == {"program", "runtime"},
            "Incomplete incoming exchange scopes.",
        )

        manifest = prepare_backup_manifest(
            incoming["program"],
            incoming["runtime"],
        )

        _require(
            not manifest.excluded,
            "Unexpected incoming manifest exclusions.",
        )

        digest = restore_manifest_digest(
            manifest,
            preserved_exclusions=original_manifest.excluded,
        )

        _require(
            digest == journal.restored_sha256,
            "Prepared incoming manifest mismatch.",
        )

        repeated = prepare_backup_manifest(
            incoming["program"],
            incoming["runtime"],
        )

        _require(
            repeated == manifest,
            "Prepared incoming manifest changed.",
        )

        _require(
            _read(directory) == raw,
            "Prepared binding changed.",
        )

        _require(
            verify_restore_binding(
                transaction,
                journal.transaction_id,
                exchanges,
            ) == observed_digest,
            "Prepared exchange identities changed.",
        )

        return digest

    finally:
        os.close(directory)


def _diagnose_isolated_prepared_restore(
    sandbox, *, transaction_id, lock_context
):
    """Inspect prepared evidence without authorizing recovery."""

    _require(
        isinstance(sandbox, Path)
        and sandbox.is_absolute()
        and sandbox.resolve(strict=True) == sandbox
        and sandbox.parent
        == Path(tempfile.gettempdir()).resolve()
        and sandbox.name.startswith(
            "speedy-restore-integration-"
        ),
        "Isolated restore sandbox required.",
    )

    _require(
        isinstance(transaction_id, str)
        and re.fullmatch(
            r"[0-9a-f]{32}", transaction_id
        ) is not None,
        "Invalid transaction identifier.",
    )

    program = sandbox / "program"
    runtime = sandbox / "runtime"
    control = sandbox / "control"

    roots = (sandbox, program, runtime, control)

    identities = tuple(
        _directory_identity(root) for root in roots
    )

    with lock_context(runtime):
        require_process_evidence_clear(runtime)

        journal = inspect_restore_journal(runtime)

        _require(
            journal is not None
            and journal.transaction_id == transaction_id
            and journal.state == "prepared"
            and journal.binding_sha256 is None,
            "Unbound prepared transaction required.",
        )

        manifest = prepare_backup_manifest(
            program, runtime
        )

        manifest_verified = (
            restore_manifest_digest(manifest)
            == journal.current_sha256
        )

        try:
            evidence = _inspect_control(
                control, transaction_id
            )

        except (
            OSError,
            ValueError,
            RuntimeError,
        ):
            evidence = (
                "manual_recovery_required",
                _optional_identity(
                    control / transaction_id
                ) is not None,
                _optional_identity(
                    control / transaction_id / BINDING_NAME
                ) is not None,
                0,
                False,
                (),
            )

        (
            status,
            transaction_present,
            binding_present,
            ledger_count,
            empty_ledgers,
            _,
        ) = evidence

        if not manifest_verified:
            status = "manual_recovery_required"

        binding_content_verified = (
            status == "binding_unanchored"
        )

        incoming_manifest_verified = False
        incoming_digest = None

        if binding_content_verified:
            try:
                incoming_digest = _verify_prepared_incoming(
                    control, journal, manifest
                )

                incoming_manifest_verified = True

            except (
                OSError,
                ValueError,
                RuntimeError,
                TypeError,
                AttributeError,
            ):
                status = "manual_recovery_required"

        if status != "manual_recovery_required":
            _require(
                _inspect_control(
                    control, transaction_id
                ) == evidence,
                "Prepared evidence changed.",
            )

        _require(
            tuple(
                _directory_identity(root)
                for root in roots
            ) == identities,
            "Diagnosis directory identity changed.",
        )

        _require(
            inspect_restore_journal(runtime) == journal,
            "Prepared journal changed.",
        )

        _require(
            restore_manifest_digest(
                prepare_backup_manifest(program, runtime)
            ) == restore_manifest_digest(manifest),
            "Original manifest changed during diagnosis.",
        )

        if incoming_manifest_verified:
            _require(
                _verify_prepared_incoming(
                    control, journal, manifest
                ) == incoming_digest,
                "Incoming evidence changed during diagnosis.",
            )

            _require(
                _inspect_control(
                    control, transaction_id
                ) == evidence,
                "Prepared control evidence changed.",
            )

        _require(
            inspect_restore_journal(runtime) == journal,
            "Prepared journal changed after verification.",
        )

        require_process_evidence_clear(runtime)

        return PreparedRestoreDiagnosis(
            transaction_id=transaction_id,
            status=status,
            original_manifest_verified=manifest_verified,
            transaction_directory_present=transaction_present,
            binding_present=binding_present,
            binding_anchored=False,
            ledger_count=ledger_count,
            empty_ledgers_verified=empty_ledgers,
            binding_content_verified=binding_content_verified,
            incoming_manifest_verified=incoming_manifest_verified,
            preparation_evidence_complete=(
                status == "binding_unanchored"
                and manifest_verified
                and empty_ledgers
                and binding_content_verified
                and incoming_manifest_verified
            ),
        )



def diagnose_isolated_prepared_restore(
    sandbox, *, transaction_id
):
    """Public read-only diagnosis with exclusive runtime ownership."""

    return _diagnose_isolated_prepared_restore(
        sandbox,
        transaction_id=transaction_id,
        lock_context=lambda root: runtime_instance_lock(
            root, create=False
        ),
    )


def _diagnose_prepared_restore_locked(
    sandbox, *, transaction_id
):
    """Internal diagnosis for an already locked runtime."""

    return _diagnose_isolated_prepared_restore(
        sandbox,
        transaction_id=transaction_id,
        lock_context=lambda root: nullcontext(root),
    )
