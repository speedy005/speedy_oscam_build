"""Atomic storage of simulation-only update recovery journals."""

import os
import secrets
import stat

from installer.download_storage import (
    _open_private_directory,
)

from installer.installation_session import (
    _session_lock,
)

from installer.installation_transaction import (
    _identity,
)

from updater.update_preparation_storage import (
    _verify_directory,
)

from updater.update_recovery_journal import (
    JOURNAL_NAME,
    MAX_JOURNAL_BYTES,
    UpdateRecoveryJournalError,
    encode_journal,
    decode_journal,
    transition_journal,
)


class UpdateRecoveryStorageError(ValueError):
    """Unsafe or inconsistent recovery journal storage."""


def _require(condition, message):
    if not condition:
        raise UpdateRecoveryStorageError(message)


def _read(directory):
    try:
        descriptor = os.open(
            JOURNAL_NAME,
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_NONBLOCK
            | os.O_CLOEXEC,
            dir_fd=directory,
        )

    except FileNotFoundError:
        return None

    try:
        before = os.fstat(descriptor)

        _require(
            stat.S_ISREG(before.st_mode)
            and before.st_uid == os.geteuid()
            and before.st_nlink == 1
            and stat.S_IMODE(before.st_mode) == 0o600
            and 0 < before.st_size <= MAX_JOURNAL_BYTES,
            "Unsafe recovery journal file.",
        )

        chunks = []
        total = 0

        while True:
            chunk = os.read(descriptor, 4096)

            if not chunk:
                break

            total += len(chunk)

            _require(
                total <= MAX_JOURNAL_BYTES,
                "Recovery journal size exceeded.",
            )

            chunks.append(chunk)

        after = os.fstat(descriptor)

        current = os.stat(
            JOURNAL_NAME,
            dir_fd=directory,
            follow_symlinks=False,
        )

        _require(
            total == before.st_size
            and _identity(before) == _identity(after)
            and _identity(after) == _identity(current),
            "Recovery journal changed during reading.",
        )

        return decode_journal(b"".join(chunks))

    finally:
        os.close(descriptor)


def read_recovery_journal(control_root):
    """Read persistent evidence without creating files."""

    try:
        directory = _open_private_directory(control_root)

        try:
            _verify_directory(control_root, directory)

            result = _read(directory)

            _verify_directory(control_root, directory)

            return result

        finally:
            os.close(directory)

    except UpdateRecoveryStorageError:
        raise

    except (OSError, ValueError, TypeError) as exc:
        raise UpdateRecoveryStorageError(
            "Recovery journal inspection failed."
        ) from exc


def _same_state(current, expected):
    if current is None or expected is None:
        return current is expected

    return encode_journal(current) == encode_journal(expected)


def _publish(directory, control_root, journal, expected):
    raw = encode_journal(journal)

    _verify_directory(control_root, directory)

    _require(
        _same_state(_read(directory), expected),
        "Recovery journal state changed.",
    )

    temporary = (
        ".update-recovery-pending-"
        + secrets.token_hex(16)
    )

    created = False

    try:
        descriptor = os.open(
            temporary,
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | os.O_NOFOLLOW
            | os.O_CLOEXEC,
            0o600,
            dir_fd=directory,
        )

        created = True

        try:
            os.fchmod(descriptor, 0o600)

            remaining = memoryview(raw)

            while remaining:
                written = os.write(
                    descriptor, remaining
                )

                _require(
                    written > 0,
                    "Recovery journal write failed.",
                )

                remaining = remaining[written:]

            os.fsync(descriptor)

            written_identity = _identity(
                os.fstat(descriptor)
            )

        finally:
            os.close(descriptor)

        _verify_directory(control_root, directory)

        _require(
            _same_state(_read(directory), expected),
            "Recovery journal changed before publication.",
        )

        temporary_info = os.stat(
            temporary,
            dir_fd=directory,
            follow_symlinks=False,
        )

        _require(
            _identity(temporary_info) == written_identity,
            "Temporary recovery journal changed.",
        )

        if expected is None:
            # Exclusive first publication: never overwrite.
            os.link(
                temporary,
                JOURNAL_NAME,
                src_dir_fd=directory,
                dst_dir_fd=directory,
                follow_symlinks=False,
            )

            os.unlink(
                temporary,
                dir_fd=directory,
            )

            created = False

        else:
            # Atomic replacement under cooperative session lock.
            os.replace(
                temporary,
                JOURNAL_NAME,
                src_dir_fd=directory,
                dst_dir_fd=directory,
            )

            created = False

        os.fsync(directory)

        _verify_directory(control_root, directory)

        _require(
            _same_state(_read(directory), journal),
            "Recovery journal readback failed.",
        )

        _verify_directory(control_root, directory)

        return journal

    finally:
        if created:
            os.unlink(
                temporary,
                dir_fd=directory,
            )


def publish_recovery_journal(
    control_root, journal, *, simulate=False
):
    """Persist initial simulation evidence without overwriting."""

    _require(
        simulate is True,
        "Explicit recovery simulation required.",
    )

    try:
        encode_journal(journal)

        _require(
            journal.state == "prepared"
            and journal.revision == 0,
            "Initial recovery journal required.",
        )

        with _session_lock(control_root):
            directory = _open_private_directory(
                control_root
            )

            try:
                return _publish(
                    directory,
                    control_root,
                    journal,
                    None,
                )

            finally:
                os.close(directory)

    except UpdateRecoveryStorageError:
        raise

    except (OSError, ValueError, TypeError) as exc:
        raise UpdateRecoveryStorageError(
            "Recovery journal publication failed."
        ) from exc


def advance_recovery_journal(
    control_root,
    expected,
    target,
    *,
    simulate=False,
):
    """Persist exactly one validated simulation transition."""

    _require(
        simulate is True,
        "Explicit recovery simulation required.",
    )

    try:
        encode_journal(expected)

        updated = transition_journal(
            expected, target, simulate=True
        )

        with _session_lock(control_root):
            directory = _open_private_directory(
                control_root
            )

            try:
                return _publish(
                    directory,
                    control_root,
                    updated,
                    expected,
                )

            finally:
                os.close(directory)

    except UpdateRecoveryStorageError:
        raise

    except (OSError, ValueError, TypeError) as exc:
        raise UpdateRecoveryStorageError(
            "Recovery journal transition failed."
        ) from exc


def require_persistent_recovery_execution(journal):
    """Persistent simulation evidence cannot authorize recovery."""

    raise UpdateRecoveryStorageError(
        "Production update recovery unavailable."
    )


def publish_reconstructed_recovery_journal(
    control_root, journal, *, simulate=False
):
    """Atomically publish conservative recovery evidence."""

    _require(
        simulate is True,
        "Explicit recovery simulation required.",
    )

    try:
        encode_journal(journal)

        _require(
            (
            journal.schema == 2
            and journal.state == "recovery_required"
            and journal.revision == 1
            and journal.history == (
                "prepared",
                "recovery_required",
            )
        ),
            "Initial recovery journal required.",
        )

        with _session_lock(control_root):
            directory = _open_private_directory(
                control_root
            )

            try:
                return _publish(
                    directory,
                    control_root,
                    journal,
                    None,
                )

            finally:
                os.close(directory)

    except UpdateRecoveryStorageError:
        raise

    except (OSError, ValueError, TypeError) as exc:
        raise UpdateRecoveryStorageError(
            "Recovery journal publication failed."
        ) from exc

PRODUCTION_STATE_NAME = "production-state.json"
MAX_PRODUCTION_STATE_BYTES = 262144
MAX_PRODUCTION_STATE_HISTORY = 1024

_PRODUCTION_STATE_TRANSITIONS = {
    "unverified": ("ready",),
    "ready": ("update_pending",),
    "update_pending": (
        "recovery_required",
        "terminal_verified",
    ),
    "recovery_required": ("terminal_verified",),
    "terminal_verified": (
        "ready",
        "recovery_required",
    ),
}


def _production_state_digest(value):
    """Validate a nonzero canonical SHA-256 digest."""

    if (
        type(value) is not str
        or len(value) != 64
        or any(
            character not in "0123456789abcdef"
            for character in value
        )
        or value == "0" * 64
    ):
        raise UpdateRecoveryStorageError(
            "Invalid production state digest."
        )

    return value


def _validate_production_state(record):
    """Validate the complete non-authorizing state history."""

    _require(
        type(record) is dict,
        "Invalid production state record.",
    )

    _require(
        set(record) == {
            "schema",
            "installation_id",
            "binding_sha256",
            "revision",
            "state",
            "transaction_id",
            "evidence_sha256",
            "history",
            "production_authorized",
        },
        "Invalid production state fields.",
    )

    _require(
        type(record["schema"]) is int
        and record["schema"] in (1, 2),
        "Unsupported production state schema.",
    )

    _production_state_digest(
        record["installation_id"]
    )

    _production_state_digest(
        record["binding_sha256"]
    )

    _require(
        record["production_authorized"] is False,
        "Production authorization unavailable.",
    )

    history = record["history"]

    _require(
        type(history) is list
        and 1 <= len(history) <= MAX_PRODUCTION_STATE_HISTORY,
        "Invalid production state history.",
    )

    _require(
        type(record["revision"]) is int
        and record["revision"] == len(history) - 1,
        "Production state revision mismatch.",
    )

    previous = None
    active_transaction = None
    used_transactions = set()

    for index, event in enumerate(history):

        _require(
            type(event) is dict
            and set(event) == {
                "revision",
                "state",
                "transaction_id",
                "evidence_sha256",
            },
            "Invalid production state event.",
        )

        _require(
            type(event["revision"]) is int
            and event["revision"] == index,
            "Invalid production event revision.",
        )

        state = event["state"]
        transaction = event["transaction_id"]
        evidence = event["evidence_sha256"]

        _require(
            type(state) is str
            and state in _PRODUCTION_STATE_TRANSITIONS,
            "Unknown production state.",
        )

        if index == 0:

            _require(
                state == "unverified"
                and transaction is None
                and evidence is None,
                "Invalid initial production state.",
            )

        else:

            _require(
                state in _PRODUCTION_STATE_TRANSITIONS[previous],
                "Invalid production state transition.",
            )

            _production_state_digest(evidence)

            if state == "update_pending":

                _production_state_digest(transaction)

                _require(
                    active_transaction is None
                    and transaction not in used_transactions,
                    "Reused or overlapping transaction.",
                )

                active_transaction = transaction
                used_transactions.add(transaction)

            elif state in (
                "recovery_required",
                "terminal_verified",
            ):

                _require(
                    active_transaction is not None
                    and transaction == active_transaction,
                    "Production transaction mismatch.",
                )

            elif state == "ready":

                _require(
                    transaction is None,
                    "Ready state retains active transaction.",
                )

                active_transaction = None

        previous = state

    if record["schema"] == 2:
        _require(
            len(history) == 2
            and history[0]["state"] == "unverified"
            and history[1]["state"] == "ready"
            and history[1]["transaction_id"] is None,
            "Invalid local readiness history.",
        )

    last = history[-1]

    for field in (
        "revision",
        "state",
        "transaction_id",
        "evidence_sha256",
    ):

        _require(
            type(record[field]) is type(last[field])
            and record[field] == last[field],
            "Production state history mismatch.",
        )

    return record


def encode_production_state(record):
    """Encode canonical state evidence without authorizing execution."""

    import json

    _validate_production_state(record)

    raw = (
        json.dumps(
            record,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        ).encode("ascii")
        + b"\n"
    )

    _require(
        0 < len(raw) <= MAX_PRODUCTION_STATE_BYTES,
        "Production state size exceeded.",
    )

    return raw


def decode_production_state(document):
    """Reject malformed and noncanonical state evidence."""

    import json
    import hmac

    _require(
        type(document) is bytes
        and 0 < len(document) <= MAX_PRODUCTION_STATE_BYTES,
        "Invalid production state document.",
    )

    try:

        record = json.loads(
            document.decode("ascii")
        )

    except (ValueError, UnicodeError, RecursionError) as exc:

        raise UpdateRecoveryStorageError(
            "Invalid production state encoding."
        ) from exc

    canonical = encode_production_state(record)

    _require(
        hmac.compare_digest(document, canonical),
        "Noncanonical production state document.",
    )

    return record


def create_production_state(layout):
    """Bind an initial unverified state to existing installation evidence."""

    import hashlib

    from app.core.installation_layout import (
        InstallationLayout,
        inspect_production_installation_binding,
    )

    _require(
        type(layout) is InstallationLayout,
        "Verified installation layout required.",
    )

    binding, identity = (
        inspect_production_installation_binding(
            layout
        )
    )

    event = {
        "revision": 0,
        "state": "unverified",
        "transaction_id": None,
        "evidence_sha256": None,
    }

    record = {
        "schema": 1,
        "installation_id": layout.installation_id,
        "binding_sha256": hashlib.sha256(
            binding
        ).hexdigest(),
        **event,
        "history": [dict(event)],
        "production_authorized": False,
    }

    encode_production_state(record)

    return record


def transition_production_state(
    record,
    target,
    *,
    evidence_sha256,
    transaction_id=None,
    simulate=False,
):
    """Construct a validated state transition without execution rights."""

    import copy

    _require(
        simulate is True,
        "Explicit production state simulation required.",
    )

    encode_production_state(record)

    _require(
        record["schema"] == 1,
        "Local readiness cannot use simulation transitions.",
    )

    _require(
        type(target) is str
        and target in _PRODUCTION_STATE_TRANSITIONS[
            record["state"]
        ],
        "Invalid production state transition.",
    )

    _production_state_digest(evidence_sha256)

    if target == "update_pending":

        _production_state_digest(transaction_id)

    elif target == "ready":

        _require(
            transaction_id is None,
            "Ready state cannot retain a transaction.",
        )

    else:

        _require(
            transaction_id == record["transaction_id"],
            "Production transaction mismatch.",
        )

    updated = copy.deepcopy(record)

    event = {
        "revision": record["revision"] + 1,
        "state": target,
        "transaction_id": transaction_id,
        "evidence_sha256": evidence_sha256,
    }

    updated.update(event)

    updated["history"].append(dict(event))

    encode_production_state(updated)

    return updated

def _read_production_state(directory):
    """Read stable canonical state evidence from a private directory."""

    try:

        descriptor = os.open(
            PRODUCTION_STATE_NAME,
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_NONBLOCK
            | os.O_CLOEXEC,
            dir_fd=directory,
        )

    except FileNotFoundError:

        return None

    try:

        before = os.fstat(descriptor)

        _require(
            stat.S_ISREG(before.st_mode)
            and before.st_uid == os.geteuid()
            and before.st_nlink == 1
            and stat.S_IMODE(before.st_mode) == 0o600
            and 0 < before.st_size <= MAX_PRODUCTION_STATE_BYTES,
            "Unsafe production state file.",
        )

        chunks = []
        total = 0

        while True:

            chunk = os.read(descriptor, 4096)

            if not chunk:
                break

            total += len(chunk)

            _require(
                total <= MAX_PRODUCTION_STATE_BYTES,
                "Production state size exceeded.",
            )

            chunks.append(chunk)

        after = os.fstat(descriptor)

        current = os.stat(
            PRODUCTION_STATE_NAME,
            dir_fd=directory,
            follow_symlinks=False,
        )

        _require(
            total == before.st_size
            and _identity(before) == _identity(after)
            and _identity(after) == _identity(current),
            "Production state changed during reading.",
        )

        return decode_production_state(
            b"".join(chunks)
        )

    finally:

        os.close(descriptor)


def _production_state_checkpoint(layout, directory, binding):
    """Verify the control directory and persistent installation binding."""

    from app.core.installation_layout import (
        inspect_production_installation_binding,
    )

    root = layout.production_authorization_root

    _verify_directory(root, directory)

    _require(
        inspect_production_installation_binding(layout) == binding,
        "Production installation binding changed.",
    )

    _verify_directory(root, directory)


def _verify_production_state_binding(layout, record, binding):
    """Reject state evidence belonging to another installation."""

    import hashlib

    encode_production_state(record)

    _require(
        record["installation_id"] == layout.installation_id
        and record["binding_sha256"] == hashlib.sha256(
            binding[0]
        ).hexdigest(),
        "Production state installation mismatch.",
    )

    return record


def _same_production_state(current, expected):

    if current is None or expected is None:

        return current is expected

    return (
        encode_production_state(current)
        == encode_production_state(expected)
    )


def _publish_production_state(
    layout,
    directory,
    binding,
    record,
    expected,
):
    """Publish exactly one state under the cooperative installation lock."""

    raw = encode_production_state(record)

    _verify_production_state_binding(
        layout,
        record,
        binding,
    )

    _production_state_checkpoint(
        layout,
        directory,
        binding,
    )

    _require(
        _same_production_state(
            _read_production_state(directory),
            expected,
        ),
        "Production state revision changed.",
    )

    temporary = (
        ".production-state-pending-"
        + secrets.token_hex(16)
    )

    created = False

    try:

        descriptor = os.open(
            temporary,
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | os.O_NOFOLLOW
            | os.O_CLOEXEC,
            0o600,
            dir_fd=directory,
        )

        created = True

        try:

            os.fchmod(descriptor, 0o600)

            remaining = memoryview(raw)

            while remaining:

                written = os.write(
                    descriptor,
                    remaining,
                )

                _require(
                    written > 0,
                    "Production state write failed.",
                )

                remaining = remaining[written:]

            os.fsync(descriptor)

            written_identity = _identity(
                os.fstat(descriptor)
            )

        finally:

            os.close(descriptor)

        _production_state_checkpoint(
            layout,
            directory,
            binding,
        )

        _require(
            _same_production_state(
                _read_production_state(directory),
                expected,
            ),
            "Production state changed before publication.",
        )

        current = os.stat(
            temporary,
            dir_fd=directory,
            follow_symlinks=False,
        )

        _require(
            _identity(current) == written_identity,
            "Temporary production state changed.",
        )

        if expected is None:

            os.link(
                temporary,
                PRODUCTION_STATE_NAME,
                src_dir_fd=directory,
                dst_dir_fd=directory,
                follow_symlinks=False,
            )

            os.unlink(
                temporary,
                dir_fd=directory,
            )

            created = False

        else:

            os.replace(
                temporary,
                PRODUCTION_STATE_NAME,
                src_dir_fd=directory,
                dst_dir_fd=directory,
            )

            created = False

        os.fsync(directory)

        _production_state_checkpoint(
            layout,
            directory,
            binding,
        )

        actual = _read_production_state(directory)

        _require(
            _same_production_state(actual, record),
            "Production state readback failed.",
        )

        _production_state_checkpoint(
            layout,
            directory,
            binding,
        )

        return actual

    finally:

        if created:

            os.unlink(
                temporary,
                dir_fd=directory,
            )


def read_production_state(layout):
    """Inspect existing state without creating files or granting rights."""

    from app.core.installation_layout import (
        inspect_production_installation_binding,
    )

    binding = inspect_production_installation_binding(
        layout
    )

    directory = _open_private_directory(
        layout.production_authorization_root
    )

    try:

        _production_state_checkpoint(
            layout,
            directory,
            binding,
        )

        record = _read_production_state(directory)

        _require(
            record is not None,
            "Persistent production state missing.",
        )

        _verify_production_state_binding(
            layout,
            record,
            binding,
        )

        _production_state_checkpoint(
            layout,
            directory,
            binding,
        )

        _require(
            _same_production_state(
                _read_production_state(directory),
                record,
            ),
            "Production state changed during inspection.",
        )

        _production_state_checkpoint(
            layout,
            directory,
            binding,
        )

        return record

    finally:

        os.close(directory)


def publish_initial_production_state(
    layout,
    *,
    simulate=False,
):
    """Publish initial unverified evidence exclusively."""

    from app.core.installation_layout import (
        inspect_production_installation_binding,
    )

    _require(
        simulate is True,
        "Explicit production state simulation required.",
    )

    binding = inspect_production_installation_binding(
        layout
    )

    root = layout.production_authorization_root

    with _session_lock(root):

        directory = _open_private_directory(root)

        try:

            _production_state_checkpoint(
                layout,
                directory,
                binding,
            )

            _require(
                _read_production_state(directory) is None,
                "Production state already exists.",
            )

            record = create_production_state(layout)

            return _publish_production_state(
                layout,
                directory,
                binding,
                record,
                None,
            )

        finally:

            os.close(directory)


def advance_persistent_production_state(
    layout,
    expected,
    target,
    *,
    evidence_sha256,
    transaction_id=None,
    simulate=False,
):
    """Persist one validated simulation transition under the lock."""

    from app.core.installation_layout import (
        inspect_production_installation_binding,
    )

    _require(
        simulate is True,
        "Explicit production state simulation required.",
    )

    encode_production_state(expected)

    binding = inspect_production_installation_binding(
        layout
    )

    _verify_production_state_binding(
        layout,
        expected,
        binding,
    )

    updated = transition_production_state(
        expected,
        target,
        evidence_sha256=evidence_sha256,
        transaction_id=transaction_id,
        simulate=True,
    )

    root = layout.production_authorization_root

    with _session_lock(root):

        directory = _open_private_directory(root)

        try:

            _production_state_checkpoint(
                layout,
                directory,
                binding,
            )

            return _publish_production_state(
                layout,
                directory,
                binding,
                updated,
                expected,
            )

        finally:

            os.close(directory)


def _create_local_readiness_state(
    layout, integrity_sha256,
):
    """Construct non-authorizing local readiness evidence."""

    _production_state_digest(integrity_sha256)

    record = create_production_state(layout)

    event = {
        "revision": 1,
        "state": "ready",
        "transaction_id": None,
        "evidence_sha256": integrity_sha256,
    }

    record["schema"] = 2
    record.update(event)
    record["history"].append(dict(event))

    encode_production_state(record)

    return record


def verify_local_readiness_state(
    layout, control, receipt,
):
    """Verify local readiness against persistent installation evidence."""

    from app.core.installation_layout import (
        InstallationLayout,
        _trusted_production_home,
        inspect_production_installation_marker,
    )
    from installer.foundation import installer_control_root
    from installer.installation_receipt import (
        InstallationReceipt,
        LOCAL_INTEGRITY_SCHEMA_VERSION,
        read_installation_receipt,
        verify_persistent_installation_integrity,
    )
    from installer.python_environment_verification import (
        verify_python_environment,
    )
    from app.core.update_guard import (
        _require_production_runtime_clear,
    )

    _require(
        type(layout) is InstallationLayout,
        "Verified installation layout required.",
    )

    _require(
        control == installer_control_root(
            _trusted_production_home()
        ),
        "Trusted installer control required.",
    )

    _require(
        type(receipt) is InstallationReceipt
        and receipt.schema == LOCAL_INTEGRITY_SCHEMA_VERSION
        and receipt.program_root == str(layout.program_root)
        and receipt.evidence_only is True
        and receipt.installation_complete is False
        and receipt.startup_authorized is False
        and receipt.production_authorized is False
        and read_installation_receipt(control) == receipt,
        "Verified local installation receipt required.",
    )

    _require_production_runtime_clear(layout.runtime_root)

    marker = inspect_production_installation_marker(layout)

    environment = verify_python_environment(
        layout.program_root
    )

    verified = verify_persistent_installation_integrity(
        control, receipt, environment
    )

    _require(
        verified.expected_files_verified is True
        and verified.startup_authorized is False
        and verified.production_authorized is False,
        "Invalid local integrity evidence.",
    )

    expected = _create_local_readiness_state(
        layout, receipt.integrity_sha256
    )

    _require(
        inspect_production_installation_marker(layout) == marker
        and read_installation_receipt(control) == receipt,
        "Local installation evidence changed.",
    )

    _require_production_runtime_clear(layout.runtime_root)

    return expected


def publish_local_readiness_state(
    layout, control, receipt, *, confirmed=False,
):
    """Persist verified local readiness without granting execution."""

    from app.core.installation_layout import (
        inspect_production_installation_binding,
    )

    _require(
        confirmed is True,
        "Explicit local readiness publication required.",
    )

    binding = inspect_production_installation_binding(layout)

    root = layout.production_authorization_root

    with _session_lock(root):

        directory = _open_private_directory(root)

        try:

            _production_state_checkpoint(
                layout, directory, binding
            )

            record = verify_local_readiness_state(
                layout, control, receipt
            )

            current = _read_production_state(directory)

            if current is None:

                actual = _publish_production_state(
                    layout,
                    directory,
                    binding,
                    record,
                    None,
                )

            else:

                _require(
                    _same_production_state(current, record),
                    "Conflicting persistent production state.",
                )

                actual = current

            _require(
                verify_local_readiness_state(
                    layout, control, receipt
                ) == actual,
                "Local readiness evidence changed.",
            )

            _production_state_checkpoint(
                layout, directory, binding
            )

            _require(
                _same_production_state(
                    _read_production_state(directory),
                    actual,
                ),
                "Local readiness readback failed.",
            )

            return actual

        finally:

            os.close(directory)
