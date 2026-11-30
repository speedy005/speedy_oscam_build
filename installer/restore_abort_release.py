"""Verified release of an isolated aborted restore."""

from dataclasses import dataclass
from pathlib import Path
import os
import re
import stat
import tempfile

from app.core.restore_guard import (
    RESTORE_JOURNAL,
    require_restore_clear,
)

from app.core.runtime_recovery import (
    require_process_evidence_clear,
)

from installer.download_storage import (
    _open_private_directory,
)

from installer.maintenance_lock import (
    runtime_instance_lock,
)

from installer.restore_journal import (
    inspect_restore_journal,
    encode_restore_journal,
    decode_restore_journal,
    _identity,
)

from installer.restore_prepared_diagnosis import (
    _directory_identity,
    _verify_unanchored_binding,
    _verify_prepared_incoming,
)

from installer.restore_release_guard import (
    persist_release_guard,
    verify_release_guard,
    clear_release_guard,
)

from installer.backup_manifest import (
    prepare_backup_manifest,
)

from installer.restore_transaction_digest import (
    restore_manifest_digest,
)


RECEIPT = "restore-abort-receipt.json"


class RestoreAbortReleaseError(RuntimeError):
    """Aborted restore cannot safely be released."""


@dataclass(frozen=True)
class AbortReleaseResult:
    transaction_id: str
    state: str = "aborted"
    original_manifest_verified: bool = True
    evidence_retained: bool = True
    startup_unlocked: bool = True
    production_authorized: bool = False


def _require(condition, message):
    if not condition:
        raise RestoreAbortReleaseError(message)


def _read_receipt(directory):
    try:
        fd = os.open(
            RECEIPT,
            os.O_RDONLY | os.O_NOFOLLOW
            | os.O_NONBLOCK | os.O_CLOEXEC,
            dir_fd=directory,
        )
    except FileNotFoundError:
        return None

    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())

        _require(
            stat.S_ISREG(before.st_mode)
            and before.st_uid == os.geteuid()
            and before.st_nlink == 1
            and stat.S_IMODE(before.st_mode) == 0o600
            and 0 < before.st_size <= 16384,
            "Unsafe abort receipt.",
        )

        raw = stream.read(16385)

        _require(
            len(raw) == before.st_size
            and _identity(before)
            == _identity(os.fstat(stream.fileno()))
            == _identity(os.stat(
                RECEIPT,
                dir_fd=directory,
                follow_symlinks=False,
            )),
            "Abort receipt changed.",
        )

        return raw


def _persist_receipt(directory, journal):
    raw = encode_restore_journal(journal)
    existing = _read_receipt(directory)

    if existing is None:
        fd = os.open(
            RECEIPT,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL
            | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o600,
            dir_fd=directory,
        )

        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
    else:
        _require(
            existing == raw,
            "Existing abort receipt mismatch.",
        )

        fd = os.open(
            RECEIPT,
            os.O_RDONLY | os.O_NOFOLLOW
            | os.O_NONBLOCK | os.O_CLOEXEC,
            dir_fd=directory,
        )
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    os.fsync(directory)

    _require(
        _read_receipt(directory) == raw,
        "Abort receipt readback failed.",
    )

    return raw


def release_isolated_aborted_restore(
    sandbox, *, transaction_id, confirmed=False
):
    """Release or resume release of a verified isolated abort."""

    _require(
        confirmed is True,
        "Explicit release confirmation required.",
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
    transaction = control / transaction_id

    roots = (
        sandbox, program, runtime,
        control, transaction,
    )

    identities = tuple(
        _directory_identity(root) for root in roots
    )

    with runtime_instance_lock(runtime, create=False):
        require_process_evidence_clear(runtime)

        directory = _open_private_directory(runtime)

        try:
            receipt_dir = _open_private_directory(
                transaction
            )

            try:
                existing = inspect_restore_journal(
                    runtime
                )

                raw = _read_receipt(receipt_dir)

                if existing is None:
                    verify_release_guard(
                        directory, transaction_id
                    )

                    _require(
                        raw is not None,
                        "Abort receipt missing.",
                    )

                    journal = decode_restore_journal(raw)

                else:
                    journal = existing

                    _require(
                        raw is None
                        or raw == encode_restore_journal(
                            journal
                        ),
                        "Abort receipt mismatch.",
                    )

                _require(
                    journal.transaction_id == transaction_id
                    and journal.state == "aborted"
                    and journal.revision == 1
                    and journal.binding_sha256 is None
                    and journal.abort_evidence_sha256
                        is not None,
                    "Anchored abort journal required.",
                )

                def verify_evidence():
                    _require(
                        tuple(
                            _directory_identity(root)
                            for root in roots
                        ) == identities,
                        "Abort root identities changed.",
                    )

                    _require(
                        tuple(sorted(control.iterdir()))
                        == (transaction,),
                        "Unexpected control entries.",
                    )

                    allowed = {
                        "program",
                        "runtime",
                        "restore-binding.json",
                    }

                    if _read_receipt(receipt_dir) is not None:
                        allowed.add(RECEIPT)

                    _require(
                        {p.name for p in transaction.iterdir()}
                        == allowed,
                        "Unexpected transaction entries.",
                    )

                    require_process_evidence_clear(runtime)

                    _require(
                        _verify_unanchored_binding(
                            control, transaction_id
                        ) == journal.abort_evidence_sha256,
                        "Abort evidence anchor mismatch.",
                    )

                    manifest = prepare_backup_manifest(
                        program, runtime
                    )

                    _require(
                        restore_manifest_digest(manifest)
                        == journal.current_sha256,
                        "Original manifest mismatch.",
                    )

                    _verify_prepared_incoming(
                        control, journal, manifest
                    )

                    _require(
                        restore_manifest_digest(
                            prepare_backup_manifest(
                                program, runtime
                            )
                        ) == journal.current_sha256,
                        "Original manifest changed.",
                    )

                verify_evidence()

                raw = _persist_receipt(
                    receipt_dir, journal
                )

                guard_identity = persist_release_guard(
                    directory, transaction_id
                )

                verify_evidence()

                _require(
                    _read_receipt(receipt_dir) == raw,
                    "Abort receipt changed.",
                )

                _require(
                    inspect_restore_journal(runtime)
                    == existing,
                    "Abort journal changed.",
                )

                _require(
                    verify_release_guard(
                        directory, transaction_id
                    ) == guard_identity,
                    "Release guard changed.",
                )

                if existing is not None:
                    os.unlink(
                        RESTORE_JOURNAL,
                        dir_fd=directory,
                    )

                os.fsync(directory)

                _require(
                    inspect_restore_journal(runtime)
                    is None,
                    "Abort journal still present.",
                )

                verify_evidence()

                _require(
                    _read_receipt(receipt_dir) == raw,
                    "Abort receipt changed.",
                )

                clear_release_guard(
                    directory,
                    transaction_id,
                    guard_identity,
                )

                require_restore_clear(directory)

                return AbortReleaseResult(
                    transaction_id=transaction_id,
                )

            finally:
                os.close(receipt_dir)

        finally:
            os.close(directory)
