"""Persistent coordination of preparation-only installation transactions."""

from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
import hashlib
import json
import os
import re
import secrets
import stat

from installer.download_storage import (
    DownloadStorageError,
    _open_private_directory,
)

from installer.installation_session import (
    InstallationSessionError,
    _session_lock,
)


JOURNAL_NAME = ".installation-transaction.json"
MAX_JOURNAL_BYTES = 16384

OPERATIONS = frozenset({
    "install",
    "update",
    "backup",
    "restore",
})

TRANSITIONS = {
    "preparing": frozenset({
        "preflight_verified",
        "aborted",
    }),
    "preflight_verified": frozenset({
        "preparation_complete",
        "aborted",
        "execution_started",
    }),
    "execution_started": frozenset({
        "execution_verified",
        "recovery_required",
    }),
    "execution_verified": frozenset({
        "recovery_required",
    }),
    "recovery_required": frozenset(),
    "preparation_complete": frozenset(),
    "aborted": frozenset(),
}

TERMINAL_STATES = frozenset({
    "preparation_complete",
    "aborted",
})

ID_PATTERN = re.compile(r"[0-9a-f]{32}")
DIGEST_PATTERN = re.compile(r"[0-9a-f]{64}")


class InstallationTransactionError(ValueError):
    """Invalid or interrupted installation transaction."""


@dataclass(frozen=True)
class TransactionState:
    transaction_id: str
    operation: str
    state: str
    revision: int
    preparation_only: bool = True
    installation_authorized: bool = False
    network_authorized: bool = False
    execution_performed: bool = False


def _validate_state(state):
    if (
        not isinstance(state, TransactionState)
        or not isinstance(state.transaction_id, str)
        or ID_PATTERN.fullmatch(
            state.transaction_id
        ) is None
        or not isinstance(state.operation, str)
        or state.operation not in OPERATIONS
        or not isinstance(state.state, str)
        or state.state not in TRANSITIONS
        or type(state.revision) is not int
        or not 0 <= state.revision <= 4
        or state.preparation_only is not True
        or state.installation_authorized is not False
        or state.network_authorized is not False
        or state.execution_performed is not False
    ):
        raise InstallationTransactionError(
            "Invalid transaction state."
        )

    revisions = {
        "preparing": {0},
        "preflight_verified": {1},
        "preparation_complete": {2},
        "aborted": {1, 2},
        "execution_started": {2},
        "execution_verified": {3},
        "recovery_required": {3, 4},
    }

    if (
        state.state in {
            "execution_started",
            "execution_verified",
            "recovery_required",
        }
        and state.operation != "install"
    ):
        raise InstallationTransactionError(
            "Execution recovery state requires installation."
        )

    if state.revision not in revisions[state.state]:
        raise InstallationTransactionError(
            "Invalid transaction revision."
        )


def _canonical(document):
    return json.dumps(
        document,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("ascii")


def _unique_object(pairs):
    result = {}

    for key, value in pairs:
        if key in result:
            raise InstallationTransactionError(
                "Duplicate transaction journal key."
            )

        result[key] = value

    return result


def encode_transaction(state):
    _validate_state(state)

    document = {
        "schema": 1,
        "transaction_id": state.transaction_id,
        "operation": state.operation,
        "state": state.state,
        "revision": state.revision,
        "preparation_only": True,
        "installation_authorized": False,
        "network_authorized": False,
        "execution_performed": False,
    }

    envelope = {
        "document": document,
        "sha256": hashlib.sha256(
            _canonical(document)
        ).hexdigest(),
    }

    return _canonical(envelope) + b"\n"


def decode_transaction(raw):
    if (
        not isinstance(raw, bytes)
        or not 0 < len(raw) <= MAX_JOURNAL_BYTES
    ):
        raise InstallationTransactionError(
            "Invalid transaction journal size."
        )

    try:
        envelope = json.loads(
            raw.decode("ascii"),
            object_pairs_hook=_unique_object,
        )

        if (
            not isinstance(envelope, dict)
            or set(envelope) != {
                "document", "sha256"
            }
        ):
            raise InstallationTransactionError(
                "Invalid transaction journal envelope."
            )

        document = envelope["document"]
        digest = envelope["sha256"]

        if (
            not isinstance(document, dict)
            or not isinstance(digest, str)
            or DIGEST_PATTERN.fullmatch(digest) is None
            or hashlib.sha256(
                _canonical(document)
            ).hexdigest() != digest
        ):
            raise InstallationTransactionError(
                "Transaction journal checksum mismatch."
            )

        expected = {
            "schema",
            "transaction_id",
            "operation",
            "state",
            "revision",
            "preparation_only",
            "installation_authorized",
            "network_authorized",
            "execution_performed",
        }

        if (
            set(document) != expected
            or type(document["schema"]) is not int
            or document["schema"] != 1
        ):
            raise InstallationTransactionError(
                "Unsupported transaction journal schema."
            )

        values = dict(document)
        del values["schema"]

        state = TransactionState(**values)

        _validate_state(state)

        if encode_transaction(state) != raw:
            raise InstallationTransactionError(
                "Noncanonical transaction journal."
            )

        return state

    except InstallationTransactionError:
        raise

    except (
        ValueError,
        TypeError,
        UnicodeError,
        RecursionError,
    ) as exc:
        raise InstallationTransactionError(
            "Transaction journal parsing failed."
        ) from exc


def _identity(info):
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


def _read_journal(directory):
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

        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_uid != os.geteuid()
            or before.st_nlink != 1
            or stat.S_IMODE(before.st_mode) != 0o600
            or not 0 < before.st_size <= MAX_JOURNAL_BYTES
        ):
            raise InstallationTransactionError(
                "Unsafe transaction journal file."
            )

        chunks = []
        total = 0

        while True:
            chunk = os.read(descriptor, 4096)

            if not chunk:
                break

            total += len(chunk)

            if total > MAX_JOURNAL_BYTES:
                raise InstallationTransactionError(
                    "Transaction journal size exceeded."
                )

            chunks.append(chunk)

        after = os.fstat(descriptor)

        current = os.stat(
            JOURNAL_NAME,
            dir_fd=directory,
            follow_symlinks=False,
        )

        if (
            total != before.st_size
            or _identity(before) != _identity(after)
            or _identity(before) != _identity(current)
        ):
            raise InstallationTransactionError(
                "Transaction journal changed."
            )

        return decode_transaction(b"".join(chunks))

    finally:
        os.close(descriptor)


def _write_journal(directory, state, expected):
    raw = encode_transaction(state)

    if _read_journal(directory) != expected:
        raise InstallationTransactionError(
            "Transaction journal state changed."
        )

    temporary = (
        ".transaction-" + secrets.token_hex(16) + ".tmp"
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

                if written <= 0:
                    raise InstallationTransactionError(
                        "Transaction journal write failed."
                    )

                remaining = remaining[written:]

            os.fsync(descriptor)

        finally:
            os.close(descriptor)

        if _read_journal(directory) != expected:
            raise InstallationTransactionError(
                "Transaction journal changed before publication."
            )

        os.replace(
            temporary,
            JOURNAL_NAME,
            src_dir_fd=directory,
            dst_dir_fd=directory,
        )

        created = False

        os.fsync(directory)

        if _read_journal(directory) != state:
            raise InstallationTransactionError(
                "Transaction journal readback failed."
            )

    finally:
        if created:
            os.unlink(
                temporary,
                dir_fd=directory,
            )


def inspect_transaction(control_root):
    """Inspect persistent state without modifying it."""

    try:
        directory = _open_private_directory(
            control_root
        )

        try:
            return _read_journal(directory)

        finally:
            os.close(directory)

    except (
        DownloadStorageError,
        OSError,
    ) as exc:
        raise InstallationTransactionError(
            "Transaction journal inspection failed."
        ) from exc


class PreparationTransaction:
    """Live preparation-only transaction under a process lock."""

    def __init__(self, directory, state):
        self._directory = directory
        self._state = state
        self._active = True

    @property
    def state(self):
        return self._state



    def verify_identity(self, control_root, expected):
        """Verify the exact current live transaction state.

        Preparation and execution recovery states are supported.
        This read-only check does not authorize execution.
        """

        if (
            type(self) is not PreparationTransaction
            or self._active is not True
        ):
            raise InstallationTransactionError(
                "Active preparation transaction required."
            )

        if (
            type(expected) is not TransactionState
            or self._state != expected
            or expected.state not in {
                "preflight_verified",
                "execution_started",
                "execution_verified",
            }
            or expected.preparation_only is not True
            or expected.installation_authorized is not False
            or expected.network_authorized is not False
            or expected.execution_performed is not False
        ):
            raise InstallationTransactionError(
                "Original preparation state required."
            )

        _validate_state(expected)

        if (
            not isinstance(control_root, Path)
            or not control_root.is_absolute()
            or control_root.resolve() != control_root
        ):
            raise InstallationTransactionError(
                "Canonical transaction control root required."
            )

        def identity(info):
            return (
                info.st_dev,
                info.st_ino,
                info.st_uid,
                info.st_gid,
                info.st_mode,
            )

        try:
            directory = _open_private_directory(
                control_root
            )

            try:
                baseline = identity(
                    os.fstat(self._directory)
                )

                if (
                    identity(os.fstat(directory)) != baseline
                    or identity(control_root.lstat()) != baseline
                ):
                    raise InstallationTransactionError(
                        "Transaction control identity mismatch."
                    )

                if (
                    _read_journal(self._directory) != expected
                    or _read_journal(directory) != expected
                ):
                    raise InstallationTransactionError(
                        "Persistent transaction state changed."
                    )

                if (
                    self._active is not True
                    or self._state != expected
                    or identity(os.fstat(self._directory))
                        != baseline
                    or identity(os.fstat(directory))
                        != baseline
                    or identity(control_root.lstat())
                        != baseline
                ):
                    raise InstallationTransactionError(
                        "Live transaction identity changed."
                    )

                return expected

            finally:
                os.close(directory)

        except (OSError, DownloadStorageError) as exc:
            raise InstallationTransactionError(
                "Live transaction verification failed."
            ) from exc


    def transition_verified(
        self,
        control_root,
        expected,
        target,
    ):
        """Persist an execution transition under the original binding.

        This method does not grant execution authorization.
        """

        self.verify_identity(
            control_root,
            expected,
        )

        allowed = {
            "preflight_verified": "execution_started",
            "execution_started": "execution_verified",
        }

        if (
            type(target) is not str
            or allowed.get(expected.state) != target
            or expected.operation != "install"
        ):
            raise InstallationTransactionError(
                "Invalid verified execution transition."
            )

        updated = self.transition(target)

        if (
            type(updated) is not TransactionState
            or updated.transaction_id
                != expected.transaction_id
            or updated.operation != expected.operation
            or updated.state != target
            or updated.revision != expected.revision + 1
        ):
            raise InstallationTransactionError(
                "Execution transition identity changed."
            )

        self.verify_identity(
            control_root,
            updated,
        )

        return updated

    def transition(self, target):
        if not self._active:
            raise InstallationTransactionError(
                "Transaction is no longer active."
            )

        if (
            not isinstance(target, str)
            or target not in TRANSITIONS[
                self._state.state
            ]
        ):
            raise InstallationTransactionError(
                "Invalid transaction state transition."
            )

        updated = replace(
            self._state,
            state=target,
            revision=self._state.revision + 1,
        )

        try:
            _write_journal(
                self._directory,
                updated,
                self._state,
            )

        except OSError as exc:
            raise InstallationTransactionError(
                "Transaction journal update failed."
            ) from exc

        self._state = updated

        return updated


@contextmanager
def preparation_transaction(
    control_root,
    operation,
    *,
    require_empty=False,
):
    """Coordinate preparation without authorizing installation."""

    if (
        not isinstance(operation, str)
        or operation not in OPERATIONS
    ):
        raise InstallationTransactionError(
            "Unsupported transaction operation."
        )

    try:
        with _session_lock(control_root):
            directory = _open_private_directory(
                control_root
            )

            transaction = None

            try:
                previous = _read_journal(directory)

                if require_empty is True and previous is not None:
                    raise InstallationTransactionError(
                        "Existing transaction journal preserved."
                    )

                if (
                    previous is not None
                    and previous.state
                        not in TERMINAL_STATES
                ):
                    raise InstallationTransactionError(
                        "Interrupted transaction requires recovery."
                    )

                initial = TransactionState(
                    transaction_id=secrets.token_hex(16),
                    operation=operation,
                    state="preparing",
                    revision=0,
                )

                _write_journal(
                    directory,
                    initial,
                    previous,
                )

                transaction = PreparationTransaction(
                    directory,
                    initial,
                )

                try:
                    yield transaction

                except BaseException:
                    if (
                        transaction.state.state
                        not in TERMINAL_STATES
                    ):
                        _close_incomplete_transaction(transaction)

                    raise

                else:
                    if (
                        transaction.state.state
                        not in TERMINAL_STATES
                    ):
                        _close_incomplete_transaction(transaction)

            finally:
                if transaction is not None:
                    transaction._active = False

                os.close(directory)

    except (
        InstallationSessionError,
        DownloadStorageError,
        OSError,
    ) as exc:
        raise InstallationTransactionError(
            "Transaction coordination failed."
        ) from exc


def _close_incomplete_transaction(transaction):
    """Close incomplete preparation without losing recovery evidence."""

    state = transaction.state.state

    if state in TERMINAL_STATES:
        return

    if state == "recovery_required":
        # Already persistently blocked.
        return

    if state in {
        "execution_started",
        "execution_verified",
    }:
        transaction.transition("recovery_required")
        return

    if state in {
        "preparing",
        "preflight_verified",
    }:
        transaction.transition("aborted")
        return

    raise InstallationTransactionError(
        "Unknown incomplete transaction state."
    )
