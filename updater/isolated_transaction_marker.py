"""Journal-bound startup marker for isolated update rehearsals."""

from dataclasses import dataclass, replace
import hashlib
import os
import stat

from app.core.update_guard import (
    UPDATE_PENDING,
    UpdateRecoveryRequired,
    require_update_clear,
)

from installer.download_storage import _open_private_directory
from installer.installation_session import _session_lock

from updater.isolated_update_environment import (
    verify_isolated_environment,
)

from updater.update_preparation_storage import _verify_directory

from updater.update_recovery_journal import (
    MAX_JOURNAL_BYTES,
    encode_journal,
)

from updater.update_startup_marker import (
    _write_durable_startup_marker,
)
from updater.update_recovery_storage import (
    read_recovery_journal,
)


class IsolatedTransactionMarkerError(ValueError):
    """Invalid isolated transaction marker."""


@dataclass(frozen=True)
class IsolatedTransactionMarker:
    transaction_id: str
    initial_journal_sha256: str
    marker_identity: tuple
    environment_identity: tuple
    simulation_only: bool = True
    marker_verified: bool = True
    production_authorized: bool = False
    startup_authorized: bool = False
    release_authorized: bool = False


def _require(condition, message):
    if not condition:
        raise IsolatedTransactionMarkerError(message)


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


def _environment_identity(environment):
    verify_isolated_environment(environment)

    return tuple(
        (info.st_dev, info.st_ino)
        for info in (
            environment.root.lstat(),
            environment.runtime_root.lstat(),
            environment.control_root.lstat(),
        )
    )


def _read_marker(directory):
    descriptor = os.open(
        UPDATE_PENDING,
        os.O_RDONLY
        | os.O_NOFOLLOW
        | os.O_NONBLOCK
        | os.O_CLOEXEC,
        dir_fd=directory,
    )

    try:
        before = os.fstat(descriptor)

        _require(
            stat.S_ISREG(before.st_mode)
            and before.st_uid == os.geteuid()
            and stat.S_IMODE(before.st_mode) == 0o600
            and before.st_nlink == 1
            and 0 < before.st_size <= MAX_JOURNAL_BYTES,
            "Unsafe transaction marker.",
        )

        raw = bytearray()

        while chunk := os.read(descriptor, 4096):
            raw.extend(chunk)

            _require(
                len(raw) <= MAX_JOURNAL_BYTES,
                "Transaction marker size exceeded.",
            )

        after = os.fstat(descriptor)

        named = os.stat(
            UPDATE_PENDING,
            dir_fd=directory,
            follow_symlinks=False,
        )

        _require(
            len(raw) == before.st_size
            and _identity(before) == _identity(after)
            and _identity(before) == _identity(named),
            "Transaction marker changed.",
        )

        return bytes(raw), _identity(before)

    finally:
        os.close(descriptor)


def _require_blocked(directory):
    try:
        require_update_clear(directory)

    except UpdateRecoveryRequired:
        return

    raise IsolatedTransactionMarkerError(
        "Transaction startup block missing."
    )


def _inspect(environment, initial, current):
    identity = _environment_identity(environment)

    raw = encode_journal(initial)
    encode_journal(current)

    _require(
        initial.state == "prepared"
        and initial.revision == 0,
        "Initial recovery journal required.",
    )

    _require(
        replace(
            current,
            state=initial.state,
            revision=initial.revision,
            history=initial.history,
        ) == initial,
        "Foreign recovery journal.",
    )

    _require(
        read_recovery_journal(environment.control_root)
            == current,
        "Persistent recovery journal mismatch.",
    )

    directory = _open_private_directory(
        environment.runtime_root
    )

    try:
        _verify_directory(
            environment.runtime_root, directory
        )

        actual, marker_identity = _read_marker(directory)

        _require(
            actual == raw,
            "Transaction marker content mismatch.",
        )

        _require_blocked(directory)

        _require(
            _read_marker(directory)
                == (actual, marker_identity),
            "Transaction marker changed during verification.",
        )

        _verify_directory(
            environment.runtime_root, directory
        )

        _require(
            read_recovery_journal(
                environment.control_root
            ) == current,
            "Recovery journal changed.",
        )

        _require(
            _environment_identity(environment) == identity,
            "Transaction environment changed.",
        )

        return IsolatedTransactionMarker(
            transaction_id=initial.transaction_id,
            initial_journal_sha256=hashlib.sha256(
                raw
            ).hexdigest(),
            marker_identity=marker_identity,
            environment_identity=identity,
        )

    finally:
        os.close(directory)


def create_transaction_marker(
    environment, journal, *, simulate=False
):
    """Publish a marker exclusively in a live isolated environment."""

    _require(
        simulate is True,
        "Explicit marker simulation required.",
    )

    try:
        identity = _environment_identity(environment)
        raw = encode_journal(journal)

        _require(
            journal.state == "prepared"
            and journal.revision == 0,
            "Initial recovery journal required.",
        )

        with _session_lock(environment.control_root):
            _require(
                read_recovery_journal(
                    environment.control_root
                ) == journal,
                "Persistent recovery journal mismatch.",
            )

            directory = _open_private_directory(
                environment.runtime_root
            )

            try:
                _verify_directory(
                    environment.runtime_root, directory
                )

                require_update_clear(directory)

                _require(
                    _environment_identity(environment)
                        == identity,
                    "Transaction environment changed.",
                )

                created_identity = _identity(
                    _write_durable_startup_marker(directory, raw)
                )

                _verify_directory(
                    environment.runtime_root, directory
                )

                result = _inspect(
                    environment, journal, journal
                )

                _require(
                    result.marker_identity == created_identity
                    and result.environment_identity == identity,
                    "Published marker identity changed.",
                )

                return result

            finally:
                os.close(directory)

    except IsolatedTransactionMarkerError:
        raise

    except (OSError, ValueError, TypeError, RuntimeError) as exc:
        raise IsolatedTransactionMarkerError(
            "Transaction marker creation failed."
        ) from exc


def verify_transaction_marker(
    environment, initial, current, evidence
):
    """Verify the original marker against the current journal."""

    try:
        _require(
            type(evidence) is IsolatedTransactionMarker,
            "Transaction marker evidence required.",
        )

        verify_isolated_environment(environment)

        with _session_lock(environment.control_root):
            actual = _inspect(
                environment, initial, current
            )

            _require(
                actual == evidence,
                "Transaction marker evidence changed.",
            )

            for name, value in vars(actual).items():
                _require(
                    type(getattr(evidence, name)) is type(value),
                    "Invalid transaction marker field type.",
                )

            return actual

    except IsolatedTransactionMarkerError:
        raise

    except (OSError, ValueError, TypeError, RuntimeError) as exc:
        raise IsolatedTransactionMarkerError(
            "Transaction marker verification failed."
        ) from exc


def release_completed_transaction_marker(
    environment, initial, current, evidence, *, simulate=False
):
    """Release a completed update simulation marker."""

    return _release_terminal_transaction_marker(
        environment,
        initial,
        current,
        evidence,
        expected_state="completed",
        simulate=simulate,
    )


def _release_terminal_transaction_marker(
    environment,
    initial,
    current,
    evidence,
    *,
    expected_state,
    simulate=False,
):
    """Release a verified terminal simulation marker."""

    _require(
        simulate is True,
        "Explicit marker release simulation required.",
    )

    _require(
        expected_state in ("completed", "rolled_back")
        and current.state == expected_state,
        "Matching terminal transaction required.",
    )

    with _session_lock(environment.control_root):
        actual = _inspect(environment, initial, current)

        _require(
            type(evidence) is IsolatedTransactionMarker
            and actual == evidence,
            "Transaction marker evidence mismatch.",
        )

        directory = _open_private_directory(
            environment.runtime_root
        )

        try:
            _verify_directory(
                environment.runtime_root, directory
            )

            raw, identity = _read_marker(directory)

            _require(
                raw == encode_journal(initial)
                and identity == evidence.marker_identity,
                "Transaction marker changed.",
            )

            _require(
                read_recovery_journal(
                    environment.control_root
                ) == current,
                "Recovery journal changed.",
            )

            from updater.update_startup_marker import (
                _remove_durable_startup_marker,
            )

            def checkpoint():

                verify_isolated_environment(environment)

                _verify_directory(
                    environment.runtime_root,
                    directory,
                )

                _require(
                    read_recovery_journal(
                        environment.control_root
                    ) == current,
                    "Recovery journal changed before marker removal.",
                )

            _remove_durable_startup_marker(
                directory,
                encode_journal(initial),
                evidence.marker_identity,
                checkpoint,
            )

            _verify_directory(
                environment.runtime_root, directory
            )

        finally:
            os.close(directory)


def require_transaction_marker_release(evidence):
    """Marker release remains unavailable."""

    raise IsolatedTransactionMarkerError(
        "Transaction marker release unavailable."
    )
