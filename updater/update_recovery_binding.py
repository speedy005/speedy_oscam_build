"""Read-only binding of completed update preparation evidence."""

from dataclasses import dataclass
import hashlib
import os

from installer.download_storage import (
    _open_private_directory,
)

from installer.installation_transaction import (
    _read_journal,
    encode_transaction,
)

from updater.update_preparation_storage import (
    UpdatePreparationRecord,
    _read,
    _verify_directory,
    encode_record,
)


class UpdateRecoveryBindingError(ValueError):
    """Missing, interrupted or inconsistent update preparation."""


@dataclass(frozen=True)
class UpdateRecoveryBinding:
    transaction_id: str
    journal_sha256: str
    preparation_sha256: str
    record: UpdatePreparationRecord
    preparation_complete: bool = True
    evidence_only: bool = True
    recovery_journal_created: bool = False
    backup_reverified: bool = False
    runtime_reserved: bool = False
    release_authentication_verified: bool = False
    recovery_authorized: bool = False
    startup_authorized: bool = False
    update_authorized: bool = False
    update_performed: bool = False
    production_authorized: bool = False


def _require(condition, message):
    if not condition:
        raise UpdateRecoveryBindingError(message)


def inspect_completed_update_preparation(control_root):
    """Bind the current completed journal to its stored record.

    Does not create files, acquire locks or authorize recovery.
    """

    try:
        directory = _open_private_directory(control_root)

        try:
            _verify_directory(control_root, directory)

            journal = _read_journal(directory)

            _require(
                journal is not None,
                "Update preparation journal missing.",
            )

            _require(
                journal.operation == "update"
                and journal.state == "preparation_complete"
                and journal.revision == 2
                and journal.preparation_only is True
                and journal.installation_authorized is False
                and journal.network_authorized is False
                and journal.execution_performed is False,
                "Completed update preparation required.",
            )

            record = _read(
                directory, journal.transaction_id
            )

            _require(
                type(record) is UpdatePreparationRecord
                and record.transaction_id
                    == journal.transaction_id,
                "Matching update preparation record required.",
            )

            journal_digest = hashlib.sha256(
                encode_transaction(journal)
            ).hexdigest()

            preparation_digest = hashlib.sha256(
                encode_record(record)
            ).hexdigest()

            _require(
                _read_journal(directory) == journal,
                "Update preparation journal changed.",
            )

            _require(
                _read(directory, journal.transaction_id)
                    == record,
                "Update preparation record changed.",
            )

            _verify_directory(control_root, directory)

            _require(
                _read_journal(directory) == journal,
                "Final update journal verification failed.",
            )

            return UpdateRecoveryBinding(
                transaction_id=journal.transaction_id,
                journal_sha256=journal_digest,
                preparation_sha256=preparation_digest,
                record=record,
            )

        finally:
            os.close(directory)

    except UpdateRecoveryBindingError:
        raise

    except (OSError, ValueError, TypeError) as exc:
        raise UpdateRecoveryBindingError(
            "Update recovery binding failed."
        ) from exc


def reverify_update_recovery_binding(
    control_root, evidence
):
    """Reject stale or modified preparation evidence."""

    _require(
        type(evidence) is UpdateRecoveryBinding,
        "Update recovery binding required.",
    )

    current = inspect_completed_update_preparation(
        control_root
    )

    _require(
        evidence == current,
        "Update recovery binding changed.",
    )

    for name, value in vars(current).items():
        _require(
            type(getattr(evidence, name)) is type(value),
            "Invalid recovery binding field type.",
        )

    _require(
        encode_record(evidence.record)
            == encode_record(current.record),
        "Invalid nested preparation evidence.",
    )

    return current


def require_recovery_authorization(evidence):
    """Recovery execution remains unavailable."""

    raise UpdateRecoveryBindingError(
        "Production update recovery unavailable."
    )


def verify_marked_update_binding(
    control_root,
    transaction_control_root,
    reservation,
):
    """Bind persistent marker evidence to completed preparation.

    Read-only evidence verification. Does not authorize
    deployment, recovery, startup or marker removal.
    """
    from dataclasses import replace
    from pathlib import Path

    from installer.shared_runtime_reservation import (
        SharedRuntimeReservation,
    )

    from updater.update_recovery_journal import (
        encode_journal,
    )

    from updater.update_recovery_storage import (
        read_recovery_journal,
    )

    _require(
        type(reservation) is SharedRuntimeReservation,
        "Active shared runtime reservation required.",
    )

    control_identity = _binding_directory_identity(
        control_root
    )

    recovery_identity = _binding_directory_identity(
        transaction_control_root
    )

    binding = inspect_completed_update_preparation(
        control_root
    )

    runtime_root = Path(binding.record.runtime_root)
    program_root = Path(binding.record.program_root)
    archive_root = Path(binding.record.archive_root)

    roots = (
        Path(control_root),
        Path(transaction_control_root),
        runtime_root,
        program_root,
        archive_root,
    )

    identities = tuple(
        _binding_directory_identity(root)
        for root in roots
    )

    _require(
        identities[0] == control_identity
        and identities[1] == recovery_identity,
        "Control directory identity changed.",
    )

    _require(
        len({identity[:2] for identity in identities})
        == len(identities),
        "Binding directories must be distinct.",
    )

    current = read_recovery_journal(
        transaction_control_root
    )

    _require(
        current is not None,
        "Persistent recovery journal required.",
    )

    _require(
        current.transaction_id == binding.transaction_id
        and current.journal_sha256 == binding.journal_sha256
        and current.preparation_sha256
            == binding.preparation_sha256,
        "Recovery journal binding mismatch.",
    )

    _require(
        current.state in (
            "prepared",
            "startup_blocked",
            "exchange_started",
            "exchange_verified",
            "recovery_required",
            "rollback_started",
            "rollback_verified",
            "completed",
            "rolled_back",
        ),
        "Unsupported marked recovery state.",
    )

    from updater.update_recovery_journal import (
        IDENTITY_SCHEMA_VERSION,
    )

    def verify_persistent_identity():
        if current.schema == IDENTITY_SCHEMA_VERSION:
            _require(
                _persistent_identity_digest(
                    control_root,
                    transaction_control_root,
                    binding,
                ) == current.directory_identity_sha256,
                "Persistent pre-crash directory identity mismatch.",
            )

    verify_persistent_identity()

    initial = replace(
        current,
        state="prepared",
        revision=0,
        history=("prepared",),
    )

    expected = encode_journal(initial)

    identity = reservation.verify_marker(
        runtime_root,
        expected,
    )

    _require(
        inspect_completed_update_preparation(
            control_root
        ) == binding,
        "Update preparation binding changed.",
    )

    _require(
        read_recovery_journal(
            transaction_control_root
        ) == current,
        "Persistent recovery journal changed.",
    )

    _require(
        reservation.verify_marker(
            runtime_root,
            expected,
        ) == identity,
        "Persistent marker identity changed.",
    )

    _require(
        tuple(
            _binding_directory_identity(root)
            for root in roots
        ) == identities,
        "Binding directory identity changed.",
    )

    verify_persistent_identity()

    return binding, current, identity


def _binding_directory_identity(root):
    """Capture a canonical directory identity without mutation."""
    import os
    import stat
    from pathlib import Path

    root = Path(root)

    _require(
        root.is_absolute()
        and root.resolve(strict=True) == root,
        "Noncanonical binding directory.",
    )

    descriptor = os.open(
        root,
        os.O_RDONLY
        | os.O_DIRECTORY
        | os.O_NOFOLLOW
        | os.O_CLOEXEC,
    )

    try:
        opened = os.fstat(descriptor)
        current = root.lstat()

        _require(
            stat.S_ISDIR(current.st_mode)
            and opened.st_dev == current.st_dev
            and opened.st_ino == current.st_ino
            and opened.st_uid == os.getuid()
            and opened.st_mode == current.st_mode
            and not opened.st_mode & 0o022,
            "Unsafe binding directory identity.",
        )

        return (
            opened.st_dev,
            opened.st_ino,
            opened.st_uid,
            opened.st_gid,
            opened.st_mode,
        )

    finally:
        os.close(descriptor)

def _persistent_identity_digest(
    control_root,
    transaction_control_root,
    binding,
):
    """Hash canonical pre-crash directory and lock identities."""

    import json

    from pathlib import Path

    from installer.shared_runtime_reservation import (
        _identity,
    )

    roots = (
        ("preparation", Path(control_root)),
        ("recovery", Path(transaction_control_root)),
        ("runtime", Path(binding.record.runtime_root)),
        ("program", Path(binding.record.program_root)),
        ("archive", Path(binding.record.archive_root)),
    )

    def capture():

        identities = tuple(
            _binding_directory_identity(root)
            for _, root in roots
        )

        _require(
            len({
                identity[:2]
                for identity in identities
            }) == len(identities),
            "Persistent identity roots must be distinct.",
        )

        lock_identity = _identity(
            Path(binding.record.runtime_root)
        )

        runtime_identity = identities[2]

        _require(
            lock_identity[:4] == (
                runtime_identity[0],
                runtime_identity[1],
                runtime_identity[4],
                runtime_identity[2],
            ),
            "Runtime directory identity mismatch.",
        )

        return {
            "schema": 1,
            "transaction_id": binding.transaction_id,
            "preparation_sha256": (
                binding.preparation_sha256
            ),
            "directories": [
                {
                    "role": role,
                    "path": str(root),
                    "identity": identity,
                }
                for (role, root), identity in zip(
                    roots, identities
                )
            ],
            "runtime_lock_identity": lock_identity,
        }

    first = capture()
    second = capture()

    _require(
        first == second,
        "Persistent directory identities changed.",
    )

    raw = json.dumps(
        first,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("ascii")

    return hashlib.sha256(raw).hexdigest()


def bind_recovery_directory_identities(
    control_root,
    transaction_control_root,
    journal,
    reservation,
    *,
    confirmed=False,
):
    """Bind initial recovery evidence before marker publication."""

    from dataclasses import replace
    from pathlib import Path

    from installer.shared_runtime_reservation import (
        SharedRuntimeReservation,
    )

    from updater.update_recovery_journal import (
        SCHEMA_VERSION,
        IDENTITY_SCHEMA_VERSION,
        validate_journal,
        encode_journal,
    )

    from updater.update_recovery_storage import (
        read_recovery_journal,
    )

    _require(
        confirmed is True,
        "Explicit identity binding confirmation required.",
    )

    _require(
        type(reservation) is SharedRuntimeReservation,
        "Active normal runtime reservation required.",
    )

    validate_journal(journal)

    _require(
        journal.schema == SCHEMA_VERSION
        and journal.state == "prepared"
        and journal.revision == 0,
        "Unbound initial recovery journal required.",
    )

    binding = inspect_completed_update_preparation(
        control_root
    )

    runtime = Path(binding.record.runtime_root)

    reservation.verify(runtime)

    _require(
        journal.transaction_id == binding.transaction_id
        and journal.journal_sha256 == binding.journal_sha256
        and journal.preparation_sha256
            == binding.preparation_sha256,
        "Initial recovery journal binding mismatch.",
    )

    _require(
        read_recovery_journal(
            transaction_control_root
        ) is None,
        "Recovery journal already published.",
    )

    digest = _persistent_identity_digest(
        control_root,
        transaction_control_root,
        binding,
    )

    result = replace(
        journal,
        schema=IDENTITY_SCHEMA_VERSION,
        directory_identity_sha256=digest,
    )

    encode_journal(result)

    reservation.verify(runtime)

    _require(
        inspect_completed_update_preparation(
            control_root
        ) == binding,
        "Preparation changed during identity binding.",
    )

    _require(
        _persistent_identity_digest(
            control_root,
            transaction_control_root,
            binding,
        ) == digest,
        "Directory identities changed during binding.",
    )

    _require(
        read_recovery_journal(
            transaction_control_root
        ) is None,
        "Recovery journal published during identity binding.",
    )

    reservation.verify(runtime)

    return result
