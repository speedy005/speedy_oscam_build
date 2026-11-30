"""Scoped runtime lock borrowing for maintenance preparation."""

from contextlib import contextmanager
from pathlib import Path
import os
import stat
import threading

from app.core.instance_lock import (
    LOCK_FILENAME,
    runtime_instance_lock,
)
from app.core.runtime_recovery import (
    require_process_evidence_clear,
)
from installer.maintenance_integration import (
    verify_maintenance_runtime,
    _read_runtime_state,
)
from installer.maintenance_lock import _validate_root


class SharedRuntimeReservationError(RuntimeError):
    """Invalid or unavailable runtime reservation."""


_registry = {}
_registry_lock = threading.Lock()


def _require(condition, message):
    if not condition:
        raise SharedRuntimeReservationError(message)


def _identity(root):
    _validate_root(root)

    directory = root.lstat()
    lock = (root / LOCK_FILENAME).lstat()

    _require(
        stat.S_ISREG(lock.st_mode)
        and lock.st_uid == os.geteuid()
        and lock.st_nlink == 1
        and not lock.st_mode & 0o077,
        "Unsafe runtime lock file.",
    )

    return (
        directory.st_dev,
        directory.st_ino,
        directory.st_mode,
        directory.st_uid,
        lock.st_dev,
        lock.st_ino,
        lock.st_mode,
        lock.st_uid,
    )


class SharedRuntimeReservation:
    """Process-local capability valid only within its owning context."""

    __slots__ = ()

    def verify(self, runtime_root):
        _verify(self, runtime_root)

    def verify_marker(self, runtime_root, expected):
        """Inspect marker evidence while retaining the runtime lock.

        Does not authorize execution, recovery or marker removal.
        """
        return _verify_marker(self, runtime_root, expected)

    @contextmanager
    def borrow(self, runtime_root):
        record = _verify(self, runtime_root)

        _require(
            not record["borrowed"],
            "Runtime reservation already borrowed.",
        )

        record["borrowed"] = True

        try:
            yield runtime_root
            _verify(self, runtime_root)
        finally:
            record["borrowed"] = False


def _verify(reservation, runtime_root):
    _require(
        type(reservation) is SharedRuntimeReservation,
        "Invalid runtime reservation.",
    )

    with _registry_lock:
        record = _registry.get(reservation)

    _require(
        record is not None,
        "Inactive or unregistered runtime reservation.",
    )

    _require(
        record["pid"] == os.getpid()
        and record["thread"] == threading.get_ident(),
        "Foreign runtime reservation.",
    )

    _require(
        isinstance(runtime_root, Path)
        and runtime_root == record["root"],
        "Runtime reservation root mismatch.",
    )

    _require(
        not record.get("recovery", False),
        "Recovery reservation cannot authorize normal maintenance.",
    )

    try:
        _require(
            _identity(runtime_root) == record["identity"],
            "Runtime reservation identity changed.",
        )

        _require(
            verify_maintenance_runtime(runtime_root)
            == record["runtime_state"],
            "Runtime state changed.",
        )

        require_process_evidence_clear(runtime_root)

    except SharedRuntimeReservationError:
        raise

    except Exception as exc:
        raise SharedRuntimeReservationError(
            "Runtime reservation verification failed."
        ) from exc

    return record


@contextmanager
def shared_runtime_reservation(runtime_root):
    """Hold an existing runtime lock without authorizing execution."""

    try:
        initial = _identity(runtime_root)

        with runtime_instance_lock(
            runtime_root, create=False
        ):
            _require(
                _identity(runtime_root) == initial,
                "Runtime lock identity changed.",
            )

            runtime_state = verify_maintenance_runtime(
                runtime_root
            )

            runtime_state_raw = _read_runtime_state(
                runtime_root
            )

            _require(
                (
                    runtime_state == "uninitialized"
                    and runtime_state_raw is None
                )
                or (
                    runtime_state == "clean"
                    and runtime_state_raw in {
                        b"clean-v1", b'clean-v1\n'
                    }
                ),
                "Runtime state snapshot mismatch.",
            )

            require_process_evidence_clear(runtime_root)

            reservation = SharedRuntimeReservation()

            record = {
                "root": runtime_root,
                "identity": initial,
                "pid": os.getpid(),
                "thread": threading.get_ident(),
                "runtime_state": runtime_state,
                    "runtime_state_raw": runtime_state_raw,
                "borrowed": False,
            }

            with _registry_lock:
                _registry[reservation] = record

            try:
                reservation.verify(runtime_root)

                yield reservation

                if record.get("marked_handoff", False):
                    _verify_marked_handoff(reservation, record)
                else:
                    reservation.verify(runtime_root)

                _require(
                    not record["borrowed"],
                    "Runtime reservation still borrowed.",
                )

            finally:
                with _registry_lock:
                    _registry.pop(reservation, None)

    except SharedRuntimeReservationError:
        raise

    except Exception as exc:
        raise SharedRuntimeReservationError(
            "Shared runtime reservation unavailable."
        ) from exc


@contextmanager
def maintenance_phase_lock(
    runtime_root,
    reservation=None,
):
    """Acquire a normal lock or borrow a registered reservation."""

    if reservation is None:
        with runtime_instance_lock(
            runtime_root, create=True
        ) as root:
            yield root

        return

    _require(
        type(reservation) is SharedRuntimeReservation,
        "Invalid shared runtime reservation.",
    )

    with reservation.borrow(runtime_root) as root:
        yield root


def _verify_marker(reservation, runtime_root, expected):
    """Read marker evidence under an active runtime reservation."""

    from installer.download_storage import (
        _open_private_directory,
    )
    from updater.update_preparation_storage import (
        _verify_directory,
    )
    from updater.update_startup_marker import (
        _read_durable_startup_marker,
    )

    _require(
        type(reservation) is SharedRuntimeReservation,
        "Invalid runtime reservation.",
    )

    with _registry_lock:
        record = _registry.get(reservation)

    _require(
        record is not None,
        "Inactive or unregistered runtime reservation.",
    )

    _require(
        record["pid"] == os.getpid()
        and record["thread"] == threading.get_ident(),
        "Foreign runtime reservation.",
    )

    _require(
        isinstance(runtime_root, Path)
        and runtime_root == record["root"],
        "Runtime reservation root mismatch.",
    )

    _require(
        not record["borrowed"],
        "Runtime reservation already borrowed.",
    )

    try:
        _require(
            _identity(runtime_root) == record["identity"],
            "Runtime reservation identity changed.",
        )

        require_process_evidence_clear(runtime_root)

        directory = _open_private_directory(runtime_root)

        try:
            _verify_directory(runtime_root, directory)

            _verify_marked_maintenance_state(
                runtime_root, directory, record
            )

            identity = _read_durable_startup_marker(
                directory, expected
            )

            require_process_evidence_clear(runtime_root)

            _verify_directory(runtime_root, directory)

            _require(
                _read_durable_startup_marker(
                    directory, expected
                ) == identity,
                "Startup marker identity changed.",
            )

            _verify_marked_maintenance_state(
                runtime_root, directory, record
            )

        finally:
            os.close(directory)

        _require(
            _identity(runtime_root) == record["identity"],
            "Runtime reservation identity changed.",
        )

        if record.get("recovery", False):
            _require(
                expected == record["expected_marker"],
                "Recovery marker binding changed.",
            )

            _require(
                identity == record["marker_identity"],
                "Recovery marker identity changed.",
            )

        return identity

    except SharedRuntimeReservationError:
        raise

    except Exception as exc:
        raise SharedRuntimeReservationError(
            "Marked runtime inspection failed."
        ) from exc


def _verify_marked_maintenance_state(
    runtime_root, directory, record
):
    """Preserve maintenance conditions during marker inspection."""

    from app.core.restore_guard import (
        require_restore_clear,
    )

    from installer.maintenance_integration import (
        _read_runtime_state,
    )

    require_restore_clear(directory)

    raw = _read_runtime_state(runtime_root)

    _require(
        raw == record["runtime_state_raw"],
        "Persistent runtime state changed.",
    )

    if raw is None:
        state = "uninitialized"

    elif raw in {b"clean-v1", b'clean-v1\n'}:
        state = "clean"

    else:
        raise SharedRuntimeReservationError(
            "Unsafe marked runtime state."
        )

    _require(
        state == record["runtime_state"],
        "Runtime maintenance state changed.",
    )

    require_restore_clear(directory)

@contextmanager
def shared_runtime_recovery_reservation(
    runtime_root,
    control_root,
    transaction_control_root,
    *,
    confirmed=False,
    require_persistent_identity=False,
    controlled_recovery=False,
):
    """Reserve a marked runtime for recovery evidence.

    Does not authorize maintenance, exchange, startup,
    deployment or startup marker removal.
    """

    from dataclasses import replace

    from installer.download_storage import (
        _open_private_directory,
    )

    from updater.update_preparation_storage import (
        _verify_directory,
    )

    from updater.update_recovery_binding import (
        inspect_completed_update_preparation,
        verify_marked_update_binding,
    )

    from updater.update_recovery_storage import (
        read_recovery_journal,
    )

    from updater.update_recovery_journal import (
        encode_journal,
        IDENTITY_SCHEMA_VERSION,
    )

    from updater.update_startup_marker import (
        _read_durable_startup_marker,
    )

    _require(
        confirmed is True,
        "Explicit recovery reservation confirmation required.",
    )

    _require(
        type(require_persistent_identity) is bool,
        "Invalid persistent identity requirement.",
    )

    _require(
        type(controlled_recovery) is bool,
        "Invalid controlled recovery option.",
    )

    _require(
        not controlled_recovery
        or require_persistent_identity is True,
        "Controlled recovery requires persistent identities.",
    )

    try:
        _require(
            isinstance(runtime_root, Path)
            and runtime_root.resolve(strict=True)
                == runtime_root,
            "Invalid recovery runtime root.",
        )

        initial_identity = _identity(runtime_root)

        with runtime_instance_lock(
            runtime_root, create=False
        ):
            _require(
                _identity(runtime_root) == initial_identity,
                "Recovery runtime identity changed.",
            )

            binding = inspect_completed_update_preparation(
                control_root
            )

            _require(
                Path(binding.record.runtime_root)
                    == runtime_root,
                "Recovery preparation runtime mismatch.",
            )

            current = read_recovery_journal(
                transaction_control_root
            )

            _require(
                current is not None,
                "Persistent recovery journal required.",
            )

            _require(
                current.transaction_id
                    == binding.transaction_id
                and current.journal_sha256
                    == binding.journal_sha256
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
                "Unsupported recovery reservation state.",
            )

            if require_persistent_identity:
                _require(
                    current.schema == IDENTITY_SCHEMA_VERSION,
                    "Persistent pre-crash identity binding required.",
                )

            initial = replace(
                current,
                state="prepared",
                revision=0,
                history=("prepared",),
            )

            expected = encode_journal(initial)

            raw = _read_runtime_state(runtime_root)

            if raw is None:
                state = "uninitialized"

            elif raw in (
                b"clean-v1",
                b"clean-v1" + bytes([10]),
            ):
                state = "clean"

            else:
                raise SharedRuntimeReservationError(
                    "Unsafe recovery runtime state."
                )

            require_process_evidence_clear(runtime_root)

            reservation = SharedRuntimeReservation()

            record = {
                "root": runtime_root,
                "identity": initial_identity,
                "pid": os.getpid(),
                "thread": threading.get_ident(),
                "runtime_state": state,
                "runtime_state_raw": raw,
                "borrowed": False,
                "recovery": True,
                "expected_marker": expected,
            }

            directory = _open_private_directory(
                runtime_root
            )

            try:
                _verify_directory(
                    runtime_root, directory
                )

                _verify_marked_maintenance_state(
                    runtime_root, directory, record
                )

                marker_identity = (
                    _read_durable_startup_marker(
                        directory, expected
                    )
                )

                _verify_directory(
                    runtime_root, directory
                )

            finally:
                os.close(directory)

            record["marker_identity"] = marker_identity

            with _registry_lock:
                _registry[reservation] = record

            try:
                verified = verify_marked_update_binding(
                    control_root,
                    transaction_control_root,
                    reservation,
                )

                _require(
                    verified == (
                        binding,
                        current,
                        marker_identity,
                    ),
                    "Recovery evidence changed during acquisition.",
                )

                if controlled_recovery:

                    record.update({
                        "controlled_recovery": True,
                        "preparation_control_root": control_root,
                        "recovery_control_root": transaction_control_root,
                        "controlled_recovery_evidence": verified,
                    })

                yield reservation

                if record.get("test_marker_released") is True:

                    final = (_verify_anchored_released_test_recovery if record.get('terminal_anchor_evidence') is not None else _verify_released_test_recovery)(
                        reservation,
                        record,
                    )

                else:

                    final = verify_marked_update_binding(
                        control_root,
                        transaction_control_root,
                        reservation,
                    )

                if controlled_recovery:

                    if record.get("test_marker_released") is True:

                        expected_final = (
                            (_verify_anchored_released_test_recovery if record.get('terminal_anchor_evidence') is not None else _verify_released_test_recovery)(
                                reservation,
                                record,
                            )
                        )

                    else:

                        expected_final = (
                            _verify_controlled_recovery(
                                reservation
                            )
                        )

                    _require(
                        final == expected_final,
                        "Controlled recovery evidence changed.",
                    )

                    _require(
                        final[0] == verified[0]
                        and final[2] == verified[2]
                        and final[1].history[
                            :len(verified[1].history)
                        ] == verified[1].history,
                        "Original recovery binding changed.",
                    )

                else:

                    _require(
                        final == verified,
                        "Read-only recovery evidence changed.",
                    )

                _require(
                    not record["borrowed"],
                    "Recovery reservation unexpectedly borrowed.",
                )

            finally:
                with _registry_lock:
                    _registry.pop(reservation, None)

    except SharedRuntimeReservationError:
        raise

    except Exception as exc:
        raise SharedRuntimeReservationError(
            "Shared recovery reservation unavailable."
        ) from exc

def _verify_marked_handoff(reservation, record):
    """Verify a completed read-only reservation handoff."""

    from updater.update_recovery_binding import (
        verify_marked_update_binding,
    )

    _require(
        record.get("marked_handoff") is True
        and record.get("recovery") is True
        and not record["borrowed"],
        "Invalid marked reservation handoff.",
    )

    current = verify_marked_update_binding(
        record["preparation_control_root"],
        record["recovery_control_root"],
        reservation,
    )

    _require(
        current == record["handoff_evidence"],
        "Marked handoff evidence changed.",
    )

    return current


def handoff_marked_runtime_reservation(
    reservation,
    control_root,
    transaction_control_root,
    *,
    confirmed=False,
):
    """Convert normal ownership into marked read-only ownership.

    Retains the existing exclusive runtime lock.
    Never authorizes exchange, recovery execution,
    startup or marker removal.
    """

    from dataclasses import replace

    from updater.update_recovery_binding import (
        verify_marked_update_binding,
    )

    from updater.update_recovery_journal import (
        IDENTITY_SCHEMA_VERSION,
        encode_journal,
    )

    _require(
        confirmed is True,
        "Explicit marked handoff confirmation required.",
    )

    _require(
        type(reservation) is SharedRuntimeReservation,
        "Invalid shared runtime reservation.",
    )

    with _registry_lock:
        record = _registry.get(reservation)

    _require(
        record is not None,
        "Inactive runtime reservation.",
    )

    _require(
        record["pid"] == os.getpid()
        and record["thread"] == threading.get_ident(),
        "Foreign runtime reservation.",
    )

    _require(
        not record["borrowed"]
        and not record.get("recovery", False)
        and not record.get("marked_handoff", False),
        "Normal unborrowed reservation required.",
    )

    try:
        binding, current, identity = (
            verify_marked_update_binding(
                control_root,
                transaction_control_root,
                reservation,
            )
        )

        _require(
            current.schema == IDENTITY_SCHEMA_VERSION,
            "Persistent identity binding required.",
        )

        _require(
            current.state == "startup_blocked",
            "Startup-blocked journal required.",
        )

        _require(
            Path(binding.record.runtime_root)
                == record["root"],
            "Marked handoff runtime mismatch.",
        )

        initial = replace(
            current,
            state="prepared",
            revision=0,
            history=("prepared",),
        )

        expected = encode_journal(initial)

        _require(
            reservation.verify_marker(
                record["root"], expected
            ) == identity,
            "Marked handoff identity changed.",
        )

        # One-way transition. Never revert to normal
        # maintenance ownership after this point.
        record.update({
            "recovery": True,
            "marked_handoff": True,
            "expected_marker": expected,
            "marker_identity": identity,
            "preparation_control_root": control_root,
            "recovery_control_root": (
                transaction_control_root
            ),
            "handoff_evidence": (
                binding, current, identity
            ),
        })

        return _verify_marked_handoff(
            reservation, record
        )

    except SharedRuntimeReservationError:
        raise

    except Exception as exc:
        raise SharedRuntimeReservationError(
            "Marked runtime handoff failed."
        ) from exc

def reconstruct_missing_recovery_journal(
    runtime_root,
    control_root,
    transaction_control_root,
    *,
    confirmed=False,
):
    """Reconstruct missing initial recovery evidence.

    The original transaction phase remains unknown.
    Never authorizes exchange, rollback execution,
    startup or marker removal.
    """

    from installer.download_storage import (
        _open_private_directory,
    )

    from updater.update_preparation_storage import (
        _verify_directory,
    )

    from updater.isolated_transaction_marker import (
        _read_marker,
    )

    from updater.update_recovery_binding import (
        inspect_completed_update_preparation,
        _persistent_identity_digest,
        _binding_directory_identity,
    )

    from updater.update_recovery_journal import (
        decode_journal,
        encode_journal,
        IDENTITY_SCHEMA_VERSION,
        create_conservative_recovery_journal,
    )

    from updater.update_recovery_storage import (
        read_recovery_journal,
        publish_reconstructed_recovery_journal,
    )

    from app.core.update_guard import (
        require_update_clear,
        UpdateRecoveryRequired,
    )

    _require(
        confirmed is True,
        "Explicit journal reconstruction confirmation required.",
    )

    try:
        roots = (
            runtime_root,
            control_root,
            transaction_control_root,
        )

        for root in roots:
            _require(
                isinstance(root, Path)
                and root.is_absolute()
                and root.resolve(strict=True) == root,
                "Canonical recovery directory required.",
            )

        initial_lock_identity = _identity(runtime_root)

        with runtime_instance_lock(
            runtime_root,
            create=False,
        ):

            _require(
                _identity(runtime_root)
                    == initial_lock_identity,
                "Runtime lock identity changed.",
            )

            require_process_evidence_clear(runtime_root)

            binding = inspect_completed_update_preparation(
                control_root
            )

            _require(
                Path(binding.record.runtime_root)
                    == runtime_root,
                "Recovery runtime binding mismatch.",
            )

            all_roots = (
                runtime_root,
                control_root,
                transaction_control_root,
                Path(binding.record.program_root),
                Path(binding.record.archive_root),
            )

            identities = tuple(
                _binding_directory_identity(root)
                for root in all_roots
            )

            for index, first in enumerate(all_roots):
                for second in all_roots[index + 1:]:
                    _require(
                        first != second
                        and first not in second.parents
                        and second not in first.parents,
                        "Recovery directory overlap.",
                    )

            _require(
                read_recovery_journal(
                    transaction_control_root
                ) is None,
                "Existing recovery journal cannot be replaced.",
            )

            runtime_state_raw = _read_runtime_state(
                runtime_root
            )

            _require(
                runtime_state_raw in (
                    None,
                    b"clean-v1",
                    b"clean-v1" + bytes([10]),
                ),
                "Unsupported recovery runtime state.",
            )

            record = {
                "runtime_state_raw": runtime_state_raw,
                "runtime_state": (
                    "uninitialized"
                    if runtime_state_raw is None
                    else "clean"
                ),
            }

            directory = _open_private_directory(
                runtime_root
            )

            try:
                _verify_directory(
                    runtime_root, directory
                )

                _verify_marked_maintenance_state(
                    runtime_root,
                    directory,
                    record,
                )

                raw, marker_identity = _read_marker(
                    directory
                )

                initial = decode_journal(raw)

                _require(
                    encode_journal(initial) == raw
                    and initial.schema
                        == IDENTITY_SCHEMA_VERSION
                    and initial.state == "prepared"
                    and initial.revision == 0
                    and initial.history == ("prepared",),
                    "Canonical initial schema 2 marker required.",
                )

                _require(
                    initial.transaction_id
                        == binding.transaction_id
                    and initial.journal_sha256
                        == binding.journal_sha256
                    and initial.preparation_sha256
                        == binding.preparation_sha256,
                    "Marker preparation binding mismatch.",
                )

                def checkpoint():

                    _require(
                        _identity(runtime_root)
                            == initial_lock_identity,
                        "Runtime lock identity changed.",
                    )

                    _verify_directory(
                        runtime_root, directory
                    )

                    _verify_marked_maintenance_state(
                        runtime_root,
                        directory,
                        record,
                    )

                    require_process_evidence_clear(
                        runtime_root
                    )

                    _require(
                        tuple(
                            _binding_directory_identity(root)
                            for root in all_roots
                        ) == identities,
                        "Recovery directory identity changed.",
                    )

                    _require(
                        inspect_completed_update_preparation(
                            control_root
                        ) == binding,
                        "Preparation binding changed.",
                    )

                    _require(
                        _persistent_identity_digest(
                            control_root,
                            transaction_control_root,
                            binding,
                        ) == initial.directory_identity_sha256,
                        "Persistent pre-crash identity mismatch.",
                    )

                    _require(
                        _read_marker(directory)
                            == (raw, marker_identity),
                        "Persistent marker changed.",
                    )

                    try:
                        require_update_clear(directory)

                    except UpdateRecoveryRequired:
                        pass

                    else:
                        raise SharedRuntimeReservationError(
                            "Startup marker not detected."
                        )

                checkpoint()

                _require(
                    read_recovery_journal(
                        transaction_control_root
                    ) is None,
                    "Recovery journal already exists.",
                )

                conservative = (
                    create_conservative_recovery_journal(
                        initial
                    )
                )

                restored = publish_reconstructed_recovery_journal(
                    transaction_control_root,
                    conservative,
                    simulate=True,
                )

                _require(
                    restored == conservative,
                    "Reconstructed journal mismatch.",
                )

                checkpoint()

                _require(
                    read_recovery_journal(
                        transaction_control_root
                    ) == conservative,
                    "Reconstructed journal changed.",
                )

                checkpoint()

                return restored

            finally:
                os.close(directory)

    except SharedRuntimeReservationError:
        raise

    except Exception as exc:
        raise SharedRuntimeReservationError(
            "Missing recovery journal reconstruction failed."
        ) from exc

def advance_marked_runtime_reservation(
    reservation,
    expected,
    target,
    *,
    confirmed=False,
):
    """Advance marked handoff evidence under continuous ownership.

    Evidence only. No file exchange, rollback execution,
    startup authorization or marker removal.
    """

    from updater.update_recovery_binding import (
        verify_marked_update_binding,
    )

    from updater.update_recovery_journal import (
        UpdateRecoveryJournal,
        IDENTITY_SCHEMA_VERSION,
        has_reconstructed_recovery_history,
    )

    from updater.update_recovery_storage import (
        advance_recovery_journal,
    )

    _require(
        confirmed is True,
        "Explicit marked transition confirmation required.",
    )

    _require(
        type(reservation) is SharedRuntimeReservation,
        "Active shared runtime reservation required.",
    )

    try:

        record = _registry.get(reservation)

        _require(
            record is not None,
            "Inactive runtime reservation.",
        )

        _require(
            record.get("marked_handoff") is True
            and record.get("recovery") is True
            and record.get("borrowed") is False,
            "Active marked handoff required.",
        )

        before = _verify_marked_handoff(
            reservation,
            record,
        )

        binding, current, marker_identity = before

        _require(
            type(expected) is UpdateRecoveryJournal
            and expected == current,
            "Expected recovery journal mismatch.",
        )

        _require(
            current.schema == IDENTITY_SCHEMA_VERSION,
            "Persistent identity schema required.",
        )

        _require(
            not has_reconstructed_recovery_history(current),
            "Reconstructed recovery cannot resume exchange.",
        )

        allowed = {
            "startup_blocked": (
                "exchange_started",
                "recovery_required",
            ),
            "exchange_started": (
                "exchange_verified",
                "recovery_required",
            ),
            "exchange_verified": (
                "recovery_required",
            ),
        }

        _require(
            type(target) is str
            and target in allowed.get(current.state, ()),
            "Unsupported marked reservation transition.",
        )

        control_root = record["preparation_control_root"]

        recovery_root = record["recovery_control_root"]

        _require(
            _verify_marked_handoff(
                reservation,
                record,
            ) == before,
            "Marked reservation changed before transition.",
        )

        advanced = advance_recovery_journal(
            recovery_root,
            current,
            target,
            simulate=True,
        )

        _require(
            advanced.state == target
            and advanced.revision == current.revision + 1
            and advanced.history == current.history + (target,)
            and advanced.directory_identity_sha256
                == current.directory_identity_sha256,
            "Unexpected persistent journal transition.",
        )

        after = verify_marked_update_binding(
            control_root,
            recovery_root,
            reservation,
        )

        _require(
            after == (
                binding,
                advanced,
                marker_identity,
            ),
            "Marked binding changed during transition.",
        )

        record["handoff_evidence"] = after

        _require(
            _verify_marked_handoff(
                reservation,
                record,
            ) == after,
            "Updated reservation verification failed.",
        )

        return advanced

    except SharedRuntimeReservationError:
        raise

    except Exception as exc:
        raise SharedRuntimeReservationError(
            "Controlled marked transition failed."
        ) from exc

def inspect_marked_runtime_reservation(reservation):
    """Return verified current handoff evidence.

    Does not adopt external journal changes or authorize
    execution, startup or marker removal.
    """

    _require(
        type(reservation) is SharedRuntimeReservation,
        "Active shared runtime reservation required.",
    )

    try:

        record = _registry.get(reservation)

        _require(
            record is not None,
            "Inactive runtime reservation.",
        )

        _require(
            record.get("marked_handoff") is True
            and record.get("recovery") is True
            and record.get("borrowed") is False,
            "Active marked handoff required.",
        )

        return _verify_marked_handoff(
            reservation,
            record,
        )

    except SharedRuntimeReservationError:
        raise

    except Exception as exc:
        raise SharedRuntimeReservationError(
            "Marked reservation inspection failed."
        ) from exc

def _verify_controlled_recovery(reservation):

    from updater.update_recovery_binding import (
        verify_marked_update_binding,
    )

    _require(
        type(reservation) is SharedRuntimeReservation,
        "Active shared runtime reservation required.",
    )

    with _registry_lock:

        record = _registry.get(reservation)

    _require(
        record is not None,
        "Inactive recovery reservation.",
    )

    _require(
        record.get("controlled_recovery") is True
        and record.get("recovery") is True
        and record.get("borrowed") is False
        and record.get("marked_handoff") is not True
        and record["pid"] == os.getpid()
        and record["thread"] == threading.get_ident(),
        "Active controlled recovery required.",
    )

    actual = verify_marked_update_binding(
        record["preparation_control_root"],
        record["recovery_control_root"],
        reservation,
    )

    _require(
        actual == record["controlled_recovery_evidence"],
        "Controlled recovery evidence mismatch.",
    )

    return actual


def inspect_controlled_recovery(reservation):
    """Inspect registered controlled recovery evidence."""

    return _verify_controlled_recovery(reservation)


def advance_controlled_recovery(
    reservation,
    expected,
    target,
    *,
    confirmed=False,
):
    """Allow only nonterminal recovery preparation transitions."""

    from updater.update_recovery_binding import (
        verify_marked_update_binding,
    )

    from updater.update_recovery_journal import (
        UpdateRecoveryJournal,
        IDENTITY_SCHEMA_VERSION,
    )

    from updater.update_recovery_storage import (
        advance_recovery_journal,
    )

    _require(
        confirmed is True,
        "Explicit recovery transition confirmation required.",
    )

    before = _verify_controlled_recovery(reservation)

    binding, current, marker_identity = before

    _require(
        type(expected) is UpdateRecoveryJournal
        and expected == current
        and current.schema == IDENTITY_SCHEMA_VERSION,
        "Expected persistent recovery journal required.",
    )

    allowed = {
        "prepared": ("startup_blocked",),
        "startup_blocked": ("recovery_required",),
        "exchange_started": ("recovery_required",),
        "exchange_verified": ("recovery_required",),
        "recovery_required": ("rollback_started",),
        "rollback_started": ("recovery_required",),
        "rollback_verified": ("recovery_required",),
    }

    _require(
        type(target) is str
        and target in allowed.get(current.state, ()),
        "Unsupported controlled recovery transition.",
    )

    with _registry_lock:

        record = _registry.get(reservation)

    _require(
        _verify_controlled_recovery(reservation)
        == before,
        "Recovery changed before transition.",
    )

    advanced = advance_recovery_journal(
        record["recovery_control_root"],
        current,
        target,
        simulate=True,
    )

    _require(
        advanced.state == target
        and advanced.revision == current.revision + 1
        and advanced.history == current.history + (target,)
        and advanced.directory_identity_sha256
            == current.directory_identity_sha256,
        "Unexpected recovery journal transition.",
    )

    after = verify_marked_update_binding(
        record["preparation_control_root"],
        record["recovery_control_root"],
        reservation,
    )

    _require(
        after == (
            binding,
            advanced,
            marker_identity,
        ),
        "Recovery binding changed during transition.",
    )

    record["controlled_recovery_evidence"] = after

    _require(
        _verify_controlled_recovery(reservation)
        == after,
        "Updated recovery evidence mismatch.",
    )

    return advanced

def complete_controlled_test_rollback(
    reservation,
    service,
    sandbox,
    *,
    confirmed=False,
    managed_layout=None,
    marker_evidence=None,
):
    """Independently verify and finalize a test rollback."""

    import tempfile

    from app.core.installation_layout import (
        InstallationLayout,
        is_managed_production_installation,
    )

    from updater.isolated_release_exchange import (
        _verify_transaction_marker_identity,
    )

    from installer.backup_restore_service import (
        BackupRestoreService,
    )

    from installer.backup_archive_verification import (
        verify_backup_archive,
    )

    from installer.backup_manifest import (
        verify_restored_backup_manifest,
    )

    from updater.update_recovery_backup import (
        verify_marked_recovery_backup,
    )

    from updater.update_recovery_binding import (
        verify_marked_update_binding,
        _binding_directory_identity,
    )

    from updater.update_recovery_storage import (
        advance_recovery_journal,
    )

    from updater.isolated_transaction_exchange import (
        _sync_exchange_directory_tree,
    )

    _require(
        confirmed is True,
        "Explicit rollback completion confirmation required.",
    )

    _require(
        type(service) is BackupRestoreService,
        "Verified backup service required.",
    )

    _require(
        isinstance(sandbox, Path)
        and sandbox.resolve(strict=True) == sandbox
        and sandbox.parent == Path(tempfile.gettempdir()).resolve()
        and sandbox.name.startswith(
            "speedy-controlled-recovery-"
        ),
        "Dedicated rollback test sandbox required.",
    )

    binding, current, marker_identity = (
        _verify_controlled_recovery(reservation)
    )

    _require(
        current.state in (
            "rollback_started",
            "rollback_verified",
            "rolled_back",
        ),
        "Invalid rollback completion state.",
    )

    with _registry_lock:

        record = _registry.get(reservation)

    control = record["preparation_control_root"]
    recovery = record["recovery_control_root"]

    program = service.program_root
    runtime = service.runtime_root

    managed = managed_layout is not None

    _require(
        managed == (marker_evidence is not None),
        "Incomplete managed terminal evidence.",
    )

    if managed:

        _require(
            type(managed_layout) is InstallationLayout
            and managed_layout.program_root == program
            and managed_layout.runtime_root == runtime,
            "Managed terminal layout mismatch.",
        )

        _verify_transaction_marker_identity(
            managed_layout,
            marker_evidence,
        )

    else:

        _require(
            not is_managed_production_installation(program),
            "Managed terminal verification requires evidence.",
        )

    roots = (
        program,
        runtime,
        service.control_root,
        service.archive_root,
        control,
        recovery,
    )

    for root in roots:

        _require(
            root != sandbox
            and root.is_relative_to(sandbox)
            and root.resolve(strict=True) == root,
            "Rollback completion root outside sandbox.",
        )

    identities = {
        root: _binding_directory_identity(root)
        for root in (sandbox, *roots)
    }

    def checkpoint():
        if managed:

            _verify_transaction_marker_identity(
                managed_layout,
                marker_evidence,
            )


        _require(
            _verify_controlled_recovery(
                reservation
            ) == (
                binding,
                current,
                marker_identity,
            ),
            "Rollback completion binding changed.",
        )

        for root, identity in identities.items():

            _require(
                _binding_directory_identity(root)
                == identity,
                "Rollback completion identity changed.",
            )

        if managed:

            _verify_transaction_marker_identity(
                managed_layout,
                marker_evidence,
            )


    checkpoint()

    backup = verify_marked_recovery_backup(
        control,
        recovery,
        service,
        reservation,
    )

    entry = backup.backup

    archive_path = (
        entry.directory
        / "speedy-oscam-backup.tar.gz"
    )

    archive, document = verify_backup_archive(
        archive_path,
        expected_sha256=entry.sha256,
        expected_manifest_sha256=entry.manifest_sha256,
        include_manifest=True,
    )

    _require(
        archive.external_digest_verified is True,
        "Original archive digest not verified.",
    )

    def verify_inventory():

        checkpoint()

        inventory = verify_restored_backup_manifest(
            program,
            runtime,
            document,
            entry.manifest_sha256,
        )

        _require(
            inventory.content_hashes_verified is True
            and inventory.inventory_revalidated is True,
            "Independent rollback inventory not verified.",
        )

        _require(
            verify_marked_recovery_backup(
                control,
                recovery,
                service,
                reservation,
            ) == backup,
            "Original backup changed.",
        )

        _require(
            verify_backup_archive(
                archive_path,
                expected_sha256=entry.sha256,
                expected_manifest_sha256=entry.manifest_sha256,
                include_manifest=True,
            ) == (archive, document),
            "Original archive baseline changed.",
        )

        _require(
            verify_restored_backup_manifest(
                program,
                runtime,
                document,
                entry.manifest_sha256,
            ) == inventory,
            "Rollback inventory changed.",
        )

        checkpoint()

        return inventory

    inventory = verify_inventory()

    def advance_verified(target):

        nonlocal current

        _require(
            verify_inventory() == inventory,
            "Rollback completion inventory changed.",
        )

        allowed = {
            "rollback_started": "rollback_verified",
            "rollback_verified": "rolled_back",
        }

        _require(
            allowed.get(current.state) == target,
            "Invalid terminal rollback transition.",
        )

        checkpoint()

        advanced = advance_recovery_journal(
            recovery,
            current,
            target,
            simulate=True,
        )

        _require(
            advanced.state == target
            and advanced.revision == current.revision + 1
            and advanced.history == current.history + (target,)
            and advanced.directory_identity_sha256
                == current.directory_identity_sha256,
            "Unexpected terminal journal transition.",
        )

        after = verify_marked_update_binding(
            control,
            recovery,
            reservation,
        )

        _require(
            after == (
                binding,
                advanced,
                marker_identity,
            ),
            "Terminal rollback binding changed.",
        )

        record["controlled_recovery_evidence"] = after

        current = advanced

        checkpoint()

    if current.state != "rolled_back":

        _sync_exchange_directory_tree(program)

        _require(
            verify_inventory() == inventory,
            "Rollback inventory changed before completion.",
        )

    if current.state == "rollback_started":

        advance_verified("rollback_verified")

    if current.state == "rollback_verified":

        advance_verified("rolled_back")

    _require(
        current.state == "rolled_back"
        and current.history[-2:] == (
            "rollback_verified",
            "rolled_back",
        ),
        "Invalid completed rollback history.",
    )

    _require(
        verify_inventory() == inventory,
        "Terminal rollback inventory mismatch.",
    )

    checkpoint()

    # Startup marker deliberately remains untouched.

    return inventory, current

def _verify_released_test_recovery(reservation, record):
    """Verify a released recovery while retaining its runtime lock."""

    from installer.download_storage import (
        _open_private_directory,
    )

    from updater.update_preparation_storage import (
        _verify_directory,
    )

    from updater.update_recovery_binding import (
        inspect_completed_update_preparation,
        _persistent_identity_digest,
    )

    from updater.update_recovery_storage import (
        read_recovery_journal,
    )

    from app.core.update_guard import (
        require_update_clear,
    )

    _require(
        record.get("controlled_recovery") is True
        and record.get("test_marker_released") is True
        and record.get("borrowed") is False
        and record["pid"] == os.getpid()
        and record["thread"] == threading.get_ident(),
        "Invalid released recovery reservation.",
    )

    runtime = record["root"]
    control = record["preparation_control_root"]
    recovery = record["recovery_control_root"]

    binding, current, marker_identity = (
        record["controlled_recovery_evidence"]
    )

    _require(
        current.state == "rolled_back"
        and current.history[-2:] == (
            "rollback_verified",
            "rolled_back",
        ),
        "Verified terminal rollback required.",
    )

    _require(
        _identity(runtime) == record["identity"],
        "Released runtime identity changed.",
    )

    require_process_evidence_clear(runtime)

    _require(
        inspect_completed_update_preparation(control)
            == binding
        and read_recovery_journal(recovery)
            == current,
        "Released recovery binding changed.",
    )

    _require(
        _persistent_identity_digest(
            control,
            recovery,
            binding,
        ) == current.directory_identity_sha256,
        "Released persistent identity changed.",
    )

    directory = _open_private_directory(runtime)

    try:

        _verify_directory(runtime, directory)

        _verify_marked_maintenance_state(
            runtime,
            directory,
            record,
        )

        require_update_clear(directory)



        _verify_directory(runtime, directory)

    finally:

        os.close(directory)

    require_process_evidence_clear(runtime)

    _require(
        _identity(runtime) == record["identity"],
        "Released runtime identity changed.",
    )

    return binding, current, marker_identity


def release_controlled_test_rollback(
    reservation,
    service,
    sandbox,
    *,
    confirmed=False,
):
    """Release a verified rollback test marker."""

    from installer.download_storage import (
        _open_private_directory,
    )

    from updater.update_preparation_storage import (
        _verify_directory,
    )

    from updater.update_startup_marker import (
        _remove_durable_startup_marker,
    )

    _require(
        confirmed is True,
        "Explicit startup release confirmation required.",
    )

    before = _verify_controlled_recovery(
        reservation
    )

    _require(
        before[1].state == "rolled_back",
        "Terminal rollback required before startup release.",
    )

    inventory, current = (
        complete_controlled_test_rollback(
            reservation,
            service,
            sandbox,
            confirmed=True,
        )
    )

    _require(
        current == before[1]
        and inventory.content_hashes_verified is True
        and inventory.inventory_revalidated is True,
        "Independent terminal verification required.",
    )

    with _registry_lock:

        record = _registry.get(reservation)

    runtime = record["root"]

    directory = _open_private_directory(runtime)

    try:

        def checkpoint():

            _require(
                _verify_controlled_recovery(
                    reservation
                ) == before,
                "Startup release binding changed.",
            )

            _verify_directory(runtime, directory)

            _require(
                complete_controlled_test_rollback(
                    reservation,
                    service,
                    sandbox,
                    confirmed=True,
                ) == (inventory, current),
                "Startup release inventory changed.",
            )

            _verify_directory(runtime, directory)

        checkpoint()

        _remove_durable_startup_marker(
            directory,
            record["expected_marker"],
            before[2],
            checkpoint,
        )

        _verify_directory(runtime, directory)

        record["test_marker_released"] = True

        _require(
            _verify_released_test_recovery(
                reservation,
                record,
            ) == before,
            "Released recovery verification failed.",
        )

    finally:

        os.close(directory)

    return inventory, current

def reconcile_released_test_rollback(
    control_root,
    transaction_control_root,
    service,
    sandbox,
    *,
    confirmed=False,
):
    """Reverify a terminal test rollback with an absent marker."""

    import tempfile

    from installer.backup_restore_service import (
        BackupRestoreService,
    )

    from installer.backup_archive_verification import (
        verify_backup_archive,
    )

    from installer.backup_manifest import (
        verify_restored_backup_manifest,
    )

    from installer.download_storage import (
        _open_private_directory,
    )

    from updater.update_preparation_storage import (
        _verify_directory,
    )

    from updater.update_recovery_binding import (
        inspect_completed_update_preparation,
        _persistent_identity_digest,
        _binding_directory_identity,
    )

    from updater.update_recovery_storage import (
        read_recovery_journal,
    )

    from updater.update_recovery_backup import (
        _verify_entry,
    )

    from app.core.update_guard import (
        require_update_clear,
    )

    _require(
        confirmed is True,
        "Explicit reconciliation confirmation required.",
    )

    _require(
        type(service) is BackupRestoreService,
        "Verified backup service required.",
    )

    _require(
        isinstance(sandbox, Path)
        and sandbox.resolve(strict=True) == sandbox
        and sandbox.parent == Path(tempfile.gettempdir()).resolve()
        and sandbox.name.startswith(
            "speedy-controlled-recovery-"
        ),
        "Dedicated reconciliation test sandbox required.",
    )

    program = service.program_root
    runtime = service.runtime_root

    roots = (
        program,
        runtime,
        service.control_root,
        service.archive_root,
        control_root,
        transaction_control_root,
    )

    for root in roots:

        _require(
            root != sandbox
            and root.is_relative_to(sandbox)
            and root.resolve(strict=True) == root,
            "Reconciliation root outside sandbox.",
        )

    identities = {
        root: _binding_directory_identity(root)
        for root in (sandbox, *roots)
    }

    runtime_identity = _identity(runtime)

    with runtime_instance_lock(
        runtime,
        create=False,
    ):

        binding = inspect_completed_update_preparation(
            control_root
        )

        current = read_recovery_journal(
            transaction_control_root
        )

        _require(
            current is not None
            and current.schema == 2
            and current.state == "rolled_back"
            and current.history[-2:] == (
                "rollback_verified",
                "rolled_back",
            ),
            "Persistent terminal rollback required.",
        )

        _require(
            current.transaction_id == binding.transaction_id
            and current.journal_sha256 == binding.journal_sha256
            and current.preparation_sha256
                == binding.preparation_sha256,
            "Reconciliation journal binding mismatch.",
        )

        preparation = binding.record

        _require(
            Path(preparation.program_root) == program
            and Path(preparation.runtime_root) == runtime
            and Path(preparation.archive_root)
                == service.archive_root,
            "Reconciliation service root mismatch.",
        )

        raw = _read_runtime_state(runtime)

        _require(
            raw in (
                None,
                b"clean-v1",
                b"clean-v1" + bytes([10]),
            ),
            "Unsafe reconciliation runtime state.",
        )

        maintenance = {
            "runtime_state_raw": raw,
            "runtime_state": (
                "uninitialized"
                if raw is None
                else "clean"
            ),
        }

        directory = _open_private_directory(runtime)

        try:

            def checkpoint():

                _require(
                    _identity(runtime) == runtime_identity,
                    "Reconciliation runtime identity changed.",
                )

                for root, identity in identities.items():

                    _require(
                        _binding_directory_identity(root)
                        == identity,
                        "Reconciliation directory identity changed.",
                    )

                require_process_evidence_clear(runtime)

                _verify_directory(runtime, directory)

                _verify_marked_maintenance_state(
                    runtime,
                    directory,
                    maintenance,
                )

                require_update_clear(directory)



                _require(
                    inspect_completed_update_preparation(
                        control_root
                    ) == binding,
                    "Reconciliation preparation changed.",
                )

                _require(
                    read_recovery_journal(
                        transaction_control_root
                    ) == current,
                    "Reconciliation journal changed.",
                )

                _require(
                    _persistent_identity_digest(
                        control_root,
                        transaction_control_root,
                        binding,
                    ) == current.directory_identity_sha256,
                    "Persistent reconciliation identity mismatch.",
                )

            checkpoint()

            entry = service.verify(
                preparation.backup_id
            )

            _verify_entry(
                entry,
                service,
                preparation,
            )

            archive_path = (
                entry.directory
                / "speedy-oscam-backup.tar.gz"
            )

            archive, document = verify_backup_archive(
                archive_path,
                expected_sha256=entry.sha256,
                expected_manifest_sha256=entry.manifest_sha256,
                include_manifest=True,
            )

            _require(
                archive.external_digest_verified is True,
                "Reconciliation archive digest not verified.",
            )

            def verify_inventory():

                checkpoint()

                actual = service.verify(
                    preparation.backup_id
                )

                _verify_entry(
                    actual,
                    service,
                    preparation,
                )

                _require(
                    actual == entry,
                    "Reconciliation backup changed.",
                )

                _require(
                    verify_backup_archive(
                        archive_path,
                        expected_sha256=entry.sha256,
                        expected_manifest_sha256=entry.manifest_sha256,
                        include_manifest=True,
                    ) == (archive, document),
                    "Reconciliation archive changed.",
                )

                inventory = verify_restored_backup_manifest(
                    program,
                    runtime,
                    document,
                    entry.manifest_sha256,
                )

                _require(
                    inventory.content_hashes_verified is True
                    and inventory.inventory_revalidated is True,
                    "Reconciliation inventory not verified.",
                )

                checkpoint()

                return inventory

            inventory = verify_inventory()

            os.fsync(directory)

            _require(
                verify_inventory() == inventory,
                "Reconciliation inventory changed.",
            )

            checkpoint()

            return inventory, current

        finally:

            os.close(directory)

def _verify_terminal_recovery_inventory(
    reservation,
    service,
    sandbox,
    *,
    managed_layout=None,
    marker_evidence=None,
):
    """Verify terminal recovery independently of marker presence.

    Internal test-only verification.
    Requires an active controlled recovery reservation.
    Does not authorize startup.
    """

    import tempfile

    from app.core.installation_layout import (
        InstallationLayout,
        is_managed_production_installation,
    )

    from updater.isolated_release_exchange import (
        _verify_transaction_marker_identity,
    )

    from installer.backup_restore_service import (
        BackupRestoreService,
    )

    from installer.backup_archive_verification import (
        verify_backup_archive,
    )

    from installer.backup_manifest import (
        verify_restored_backup_manifest,
    )

    from installer.download_storage import (
        _open_private_directory,
    )

    from updater.update_preparation_storage import (
        _verify_directory,
    )

    from updater.update_recovery_binding import (
        inspect_completed_update_preparation,
        _persistent_identity_digest,
        _binding_directory_identity,
    )

    from updater.update_recovery_storage import (
        read_recovery_journal,
    )

    from updater.update_recovery_backup import (
        _verify_entry,
    )

    _require(
        type(reservation) is SharedRuntimeReservation,
        "Controlled recovery reservation required.",
    )

    _require(
        type(service) is BackupRestoreService,
        "Verified backup service required.",
    )

    _require(
        isinstance(sandbox, Path)
        and sandbox.resolve(strict=True) == sandbox
        and sandbox.parent == Path(tempfile.gettempdir()).resolve()
        and sandbox.name.startswith(
            "speedy-controlled-recovery-"
        ),
        "Dedicated terminal recovery sandbox required.",
    )

    with _registry_lock:

        record = _registry.get(reservation)

    _require(
        record is not None
        and record.get("controlled_recovery") is True
        and record.get("recovery") is True
        and record.get("borrowed") is False
        and not record.get("marked_handoff")
        and record["pid"] == os.getpid()
        and record["thread"] == threading.get_ident(),
        "Active controlled recovery required.",
    )

    evidence = record["controlled_recovery_evidence"]

    binding, current, marker_identity = evidence

    _require(
        current.schema == 2
        and current.state == "rolled_back"
        and current.history[-2:] == (
            "rollback_verified",
            "rolled_back",
        ),
        "Verified terminal rollback required.",
    )

    preparation = binding.record

    program = service.program_root
    runtime = service.runtime_root

    managed = managed_layout is not None

    _require(
        managed == (marker_evidence is not None),
        "Incomplete managed terminal evidence.",
    )

    if managed:

        _require(
            type(managed_layout) is InstallationLayout
            and managed_layout.program_root == program
            and managed_layout.runtime_root == runtime,
            "Managed terminal layout mismatch.",
        )

        _verify_transaction_marker_identity(
            managed_layout,
            marker_evidence,
        )

    else:

        _require(
            not is_managed_production_installation(program),
            "Managed terminal verification requires evidence.",
        )

    control = record["preparation_control_root"]
    recovery = record["recovery_control_root"]

    _require(
        runtime == record["root"]
        and Path(preparation.program_root) == program
        and Path(preparation.runtime_root) == runtime
        and Path(preparation.archive_root)
            == service.archive_root,
        "Terminal recovery service mismatch.",
    )

    roots = (
        program,
        runtime,
        service.control_root,
        service.archive_root,
        control,
        recovery,
    )

    for root in roots:

        _require(
            root != sandbox
            and root.is_relative_to(sandbox)
            and root.resolve(strict=True) == root,
            "Terminal recovery root outside sandbox.",
        )

    identities = {
        root: _binding_directory_identity(root)
        for root in (sandbox, *roots)
    }

    directory = _open_private_directory(runtime)

    try:

        def checkpoint():
            if managed:

                _verify_transaction_marker_identity(
                    managed_layout,
                    marker_evidence,
                )


            with _registry_lock:

                active = _registry.get(reservation)

            _require(
                active is record
                and record["controlled_recovery_evidence"]
                    == evidence,
                "Terminal recovery reservation changed.",
            )

            _require(
                _identity(runtime) == record["identity"],
                "Terminal runtime identity changed.",
            )

            for root, identity in identities.items():

                _require(
                    _binding_directory_identity(root)
                    == identity,
                    "Terminal directory identity changed.",
                )

            require_process_evidence_clear(runtime)

            _verify_directory(runtime, directory)

            _verify_marked_maintenance_state(
                runtime,
                directory,
                record,
            )

            _require(
                inspect_completed_update_preparation(
                    control
                ) == binding,
                "Terminal preparation changed.",
            )

            _require(
                read_recovery_journal(recovery)
                == current,
                "Terminal recovery journal changed.",
            )

            _require(
                _persistent_identity_digest(
                    control,
                    recovery,
                    binding,
                ) == current.directory_identity_sha256,
                "Terminal persistent identity changed.",
            )

            if managed:

                _verify_transaction_marker_identity(
                    managed_layout,
                    marker_evidence,
                )


        checkpoint()

        entry = service.verify(
            preparation.backup_id
        )

        _verify_entry(
            entry,
            service,
            preparation,
        )

        archive_path = (
            entry.directory
            / "speedy-oscam-backup.tar.gz"
        )

        archive, document = verify_backup_archive(
            archive_path,
            expected_sha256=entry.sha256,
            expected_manifest_sha256=entry.manifest_sha256,
            include_manifest=True,
        )

        _require(
            archive.external_digest_verified is True,
            "Terminal archive digest not verified.",
        )

        def verify_inventory():

            checkpoint()

            actual = service.verify(
                preparation.backup_id
            )

            _verify_entry(
                actual,
                service,
                preparation,
            )

            _require(
                actual == entry,
                "Terminal backup changed.",
            )

            _require(
                verify_backup_archive(
                    archive_path,
                    expected_sha256=entry.sha256,
                    expected_manifest_sha256=entry.manifest_sha256,
                    include_manifest=True,
                ) == (archive, document),
                "Terminal archive changed.",
            )

            inventory = verify_restored_backup_manifest(
                program,
                runtime,
                document,
                entry.manifest_sha256,
            )

            _require(
                inventory.content_hashes_verified is True
                and inventory.inventory_revalidated is True,
                "Terminal inventory not verified.",
            )

            checkpoint()

            return inventory

        inventory = verify_inventory()

        _require(
            verify_inventory() == inventory,
            "Terminal inventory changed.",
        )

        checkpoint()

        return inventory, current

    finally:

        os.close(directory)

def release_controlled_test_dual_rollback(
    reservation,
    service,
    sandbox,
    *,
    confirmed=False,
):
    """Release both startup markers after verified test rollback."""

    import hashlib
    import json
    import dataclasses

    from app.core.update_guard import (
        UPDATE_TRANSACTION_ANCHOR,
    )

    from updater.update_startup_marker import (
        _read_durable_transaction_anchor,
    )

    from updater.update_recovery_journal import (
        _encode_terminal_startup_receipt,
        _verify_terminal_startup_receipt,
    )

    from updater.update_startup_marker import (
        STARTUP_RECEIPT,
        _write_durable_startup_receipt,
        _read_durable_startup_receipt,
    )

    from updater.update_recovery_backup import (
        _verify_entry,
    )

    from installer.download_storage import (
        _open_private_directory,
    )

    from updater.update_startup_marker import (
        _read_durable_startup_marker,
        _read_durable_release_marker,
        _remove_durable_bound_markers,
    )

    from updater.update_preparation_storage import (
        _verify_directory,
    )

    from app.core.update_guard import (
        UPDATE_PENDING,
        UPDATE_RELEASE_PENDING,
    )

    _require(
        confirmed is True,
        "Explicit dual rollback release confirmation required.",
    )

    evidence = _verify_controlled_recovery(
        reservation
    )

    binding, current, marker_identity = evidence

    _require(
        current.schema == 2
        and current.state == "rolled_back",
        "Terminal rollback required.",
    )

    inventory, journal = complete_controlled_test_rollback(
        reservation,
        service,
        sandbox,
        confirmed=True,
    )

    _require(
        journal == current,
        "Terminal journal changed.",
    )

    with _registry_lock:

        record = _registry.get(reservation)

    _require(
        record is not None
        and record["controlled_recovery_evidence"] == evidence,
        "Controlled recovery evidence changed.",
    )

    runtime = service.runtime_root
    expected = record["expected_marker"]

    directory = _open_private_directory(runtime)

    try:

        _verify_directory(runtime, directory)

        update_identity = _read_durable_startup_marker(
            directory,
            expected,
        )

        _require(
            update_identity == marker_identity,
            "Original marker identity changed.",
        )

        release_identity = _read_durable_release_marker(
            directory,
            expected,
        )

        def verified_content(value):

            _require(
                value.content_hashes_verified is True
                and value.inventory_revalidated is True,
                "Terminal inventory verification incomplete.",
            )

            document = value.document

            digest = hashlib.sha256(
                document
            ).hexdigest()

            _require(
                digest == value.sha256,
                "Terminal manifest digest mismatch.",
            )

            payload = json.loads(document)

            _require(
                tuple(payload["excluded"])
                == tuple(value.excluded),
                "Terminal exclusion metadata mismatch.",
            )

            payload.pop("excluded")

            fields = dataclasses.asdict(value)

            fields.pop("document")
            fields.pop("sha256")
            fields.pop("excluded")

            return fields, payload

        baseline = verified_content(inventory)

        entry = service.verify(
            binding.record.backup_id
        )

        _verify_entry(
            entry,
            service,
            binding.record,
        )

        receipt_document = (
            _encode_terminal_startup_receipt(
                current,
                entry.manifest_sha256,
            )
        )

        receipt_identity = None

        anchor_identity = None

        try:

            os.stat(
                UPDATE_TRANSACTION_ANCHOR,
                dir_fd=directory,
                follow_symlinks=False,
            )

        except FileNotFoundError:

            pass

        else:

            anchor_identity = (
                _read_durable_transaction_anchor(
                    directory,
                    record["expected_marker"],
                )
            )

        _require(
            anchor_identity is not None,
            "Persistent transaction anchor required for dual release.",
        )

        def terminal_checkpoint():

            _verify_directory(runtime, directory)

            actual, actual_journal = (
                _verify_terminal_recovery_inventory(
                    reservation,
                    service,
                    sandbox,
                )
            )

            _require(
                actual_journal == current,
                "Terminal journal changed during release.",
            )

            _require(
                verified_content(actual) == baseline,
                "Terminal content changed during release.",
            )

            changed = (
                set(inventory.excluded)
                ^ set(actual.excluded)
            )

            allowed = {
                UPDATE_PENDING,
                UPDATE_RELEASE_PENDING,
                STARTUP_RECEIPT,
            }

            for item in changed:

                _require(
                    isinstance(item, str)
                    and any(
                        item == name
                        or item == "runtime/" + name
                        or item == "runtime:" + name
                        or item == "runtime:" + name + ":control"
                        or item == "runtime/" + name + ":control"
                        for name in allowed
                    ),
                    "Unexpected terminal exclusion change: "
                    + repr(item),
                )

            actual_entry = service.verify(
                binding.record.backup_id
            )

            _verify_entry(
                actual_entry,
                service,
                binding.record,
            )

            _require(
                actual_entry == entry,
                "Startup receipt backup binding changed.",
            )

            _verify_terminal_startup_receipt(
                receipt_document,
                actual_journal,
                actual_entry.manifest_sha256,
            )

            if anchor_identity is not None:

                _require(
                    _read_durable_transaction_anchor(
                        directory,
                        record["expected_marker"],
                    ) == anchor_identity,
                    "Persistent transaction anchor changed.",
                )

            else:

                try:

                    os.stat(
                        UPDATE_TRANSACTION_ANCHOR,
                        dir_fd=directory,
                        follow_symlinks=False,
                    )

                except FileNotFoundError:

                    pass

                else:

                    raise RuntimeError(
                        "Unexpected transaction anchor appeared."
                    )

            if receipt_identity is not None:

                _require(
                    _read_durable_startup_receipt(
                        directory,
                        receipt_document,
                    ) == receipt_identity,
                    "Persistent startup receipt changed.",
                )

            _verify_directory(runtime, directory)

        def checkpoint():

            _require(
                _verify_controlled_recovery(
                    reservation
                ) == evidence,
                "Controlled recovery binding changed.",
            )

            terminal_checkpoint()

        checkpoint()

        try:

            receipt_identity = (
                _write_durable_startup_receipt(
                    directory,
                    receipt_document,
                    checkpoint,
                )
            )

        except FileExistsError:

            # Retry only an exactly matching existing receipt.
            # Repeat file and directory synchronization.

            receipt_identity = (
                _read_durable_startup_receipt(
                    directory,
                    receipt_document,
                )
            )

            fd = os.open(
                STARTUP_RECEIPT,
                os.O_RDONLY
                | os.O_NOFOLLOW
                | os.O_NONBLOCK
                | os.O_CLOEXEC,
                dir_fd=directory,
            )

            try:

                info = os.fstat(fd)

                _require(
                    (info.st_dev, info.st_ino)
                    == receipt_identity[:2],
                    "Existing startup receipt replaced.",
                )

                os.fsync(fd)

            finally:

                os.close(fd)

            os.fsync(directory)

        checkpoint()

        _require(
            _read_durable_startup_receipt(
                directory,
                receipt_document,
            ) == receipt_identity,
            "Durable startup receipt not verified.",
        )

        _remove_durable_bound_markers(
            directory,
            expected,
            update_identity,
            release_identity,
            checkpoint,
            terminal_checkpoint,
        )

        if anchor_identity is not None:

            record["terminal_anchor_evidence"] = (
                record["expected_marker"],
                anchor_identity,
                receipt_document,
                receipt_identity,
            )

        record["test_marker_released"] = True

        if anchor_identity is not None:

            _verify_anchored_released_test_recovery(
                reservation,
                record,
            )

        else:

            _verify_released_test_recovery(
                reservation,
                record,
            )

        terminal_checkpoint()

        return _verify_terminal_recovery_inventory(
            reservation,
            service,
            sandbox,
        )

    finally:

        os.close(directory)


def recover_interrupted_test_dual_release(
    control_root,
    transaction_control_root,
    service,
    sandbox,
    *,
    confirmed=False,
):
    """Restore the original marker after interrupted test release."""

    import tempfile
    import hashlib
    import json
    import dataclasses

    from dataclasses import replace

    from updater.update_recovery_journal import (
        encode_journal,
    )

    from updater.update_startup_marker import (
        _read_durable_startup_marker,
        _read_durable_release_marker,
        _restore_interrupted_release_interlock,
    )

    from app.core.update_guard import (
        UPDATE_PENDING,
        UPDATE_RELEASE_PENDING,
    )

    from installer.backup_restore_service import (
        BackupRestoreService,
    )

    from installer.backup_archive_verification import (
        verify_backup_archive,
    )

    from installer.backup_manifest import (
        verify_restored_backup_manifest,
    )

    from installer.download_storage import (
        _open_private_directory,
    )

    from updater.update_preparation_storage import (
        _verify_directory,
    )

    from updater.update_recovery_binding import (
        inspect_completed_update_preparation,
        _persistent_identity_digest,
        _binding_directory_identity,
    )

    from updater.update_recovery_storage import (
        read_recovery_journal,
    )

    from updater.update_recovery_backup import (
        _verify_entry,
    )

    from app.core.update_guard import (
        require_update_clear,
    )

    _require(
        confirmed is True,
        "Explicit reconciliation confirmation required.",
    )

    _require(
        type(service) is BackupRestoreService,
        "Verified backup service required.",
    )

    _require(
        isinstance(sandbox, Path)
        and sandbox.resolve(strict=True) == sandbox
        and sandbox.parent == Path(tempfile.gettempdir()).resolve()
        and sandbox.name.startswith(
            "speedy-controlled-recovery-"
        ),
        "Dedicated reconciliation test sandbox required.",
    )

    program = service.program_root
    runtime = service.runtime_root

    roots = (
        program,
        runtime,
        service.control_root,
        service.archive_root,
        control_root,
        transaction_control_root,
    )

    for root in roots:

        _require(
            root != sandbox
            and root.is_relative_to(sandbox)
            and root.resolve(strict=True) == root,
            "Reconciliation root outside sandbox.",
        )

    identities = {
        root: _binding_directory_identity(root)
        for root in (sandbox, *roots)
    }

    runtime_identity = _identity(runtime)

    with runtime_instance_lock(
        runtime,
        create=False,
    ):

        binding = inspect_completed_update_preparation(
            control_root
        )

        current = read_recovery_journal(
            transaction_control_root
        )

        _require(
            current is not None
            and current.schema == 2
            and current.state == "rolled_back"
            and current.history[-2:] == (
                "rollback_verified",
                "rolled_back",
            ),
            "Persistent terminal rollback required.",
        )

        _require(
            current.transaction_id == binding.transaction_id
            and current.journal_sha256 == binding.journal_sha256
            and current.preparation_sha256
                == binding.preparation_sha256,
            "Reconciliation journal binding mismatch.",
        )

        preparation = binding.record

        _require(
            Path(preparation.program_root) == program
            and Path(preparation.runtime_root) == runtime
            and Path(preparation.archive_root)
                == service.archive_root,
            "Reconciliation service root mismatch.",
        )

        raw = _read_runtime_state(runtime)

        _require(
            raw in (
                None,
                b"clean-v1",
                b"clean-v1" + bytes([10]),
            ),
            "Unsafe reconciliation runtime state.",
        )

        maintenance = {
            "runtime_state_raw": raw,
            "runtime_state": (
                "uninitialized"
                if raw is None
                else "clean"
            ),
        }

        directory = _open_private_directory(runtime)

        try:

            initial = replace(
                current,
                state="prepared",
                revision=0,
                history=("prepared",),
            )

            expected = encode_journal(initial)

            release_identity = (
                _read_durable_release_marker(
                    directory,
                    expected,
                )
            )

            restored_identity = None

            def require_original_absent():

                try:

                    os.stat(
                        UPDATE_PENDING,
                        dir_fd=directory,
                        follow_symlinks=False,
                    )

                except FileNotFoundError:

                    return

                _require(
                    False,
                    "Original marker already exists.",
                )

            require_original_absent()

            def checkpoint():

                _require(
                    _identity(runtime) == runtime_identity,
                    "Reconciliation runtime identity changed.",
                )

                for root, identity in identities.items():

                    _require(
                        _binding_directory_identity(root)
                        == identity,
                        "Reconciliation directory identity changed.",
                    )

                require_process_evidence_clear(runtime)

                _verify_directory(runtime, directory)

                _verify_marked_maintenance_state(
                    runtime,
                    directory,
                    maintenance,
                )

                _require(
                    _read_durable_release_marker(
                        directory,
                        expected,
                    ) == release_identity,
                    "Persistent release marker changed.",
                )

                _require(
                    inspect_completed_update_preparation(
                        control_root
                    ) == binding,
                    "Reconciliation preparation changed.",
                )

                _require(
                    read_recovery_journal(
                        transaction_control_root
                    ) == current,
                    "Reconciliation journal changed.",
                )

                _require(
                    _persistent_identity_digest(
                        control_root,
                        transaction_control_root,
                        binding,
                    ) == current.directory_identity_sha256,
                    "Persistent reconciliation identity mismatch.",
                )

            checkpoint()

            entry = service.verify(
                preparation.backup_id
            )

            _verify_entry(
                entry,
                service,
                preparation,
            )

            archive_path = (
                entry.directory
                / "speedy-oscam-backup.tar.gz"
            )

            archive, document = verify_backup_archive(
                archive_path,
                expected_sha256=entry.sha256,
                expected_manifest_sha256=entry.manifest_sha256,
                include_manifest=True,
            )

            _require(
                archive.external_digest_verified is True,
                "Reconciliation archive digest not verified.",
            )

            def verify_inventory():

                checkpoint()

                actual = service.verify(
                    preparation.backup_id
                )

                _verify_entry(
                    actual,
                    service,
                    preparation,
                )

                _require(
                    actual == entry,
                    "Reconciliation backup changed.",
                )

                _require(
                    verify_backup_archive(
                        archive_path,
                        expected_sha256=entry.sha256,
                        expected_manifest_sha256=entry.manifest_sha256,
                        include_manifest=True,
                    ) == (archive, document),
                    "Reconciliation archive changed.",
                )

                inventory = verify_restored_backup_manifest(
                    program,
                    runtime,
                    document,
                    entry.manifest_sha256,
                )

                _require(
                    inventory.content_hashes_verified is True
                    and inventory.inventory_revalidated is True,
                    "Reconciliation inventory not verified.",
                )

                checkpoint()

                return inventory

            inventory = verify_inventory()

            os.fsync(directory)

            _require(
                verify_inventory() == inventory,
                "Reconciliation inventory changed.",
            )

            checkpoint()

            def verified_content(value):

                _require(
                    value.content_hashes_verified is True
                    and value.inventory_revalidated is True,
                    "Persistent inventory verification incomplete.",
                )

                document = value.document

                _require(
                    hashlib.sha256(document).hexdigest()
                    == value.sha256,
                    "Persistent manifest SHA256 mismatch.",
                )

                payload = json.loads(document)

                _require(
                    tuple(payload["excluded"])
                    == tuple(value.excluded),
                    "Persistent exclusion metadata mismatch.",
                )

                payload.pop("excluded")

                fields = dataclasses.asdict(value)

                fields.pop("document")
                fields.pop("sha256")
                fields.pop("excluded")

                return fields, payload

            baseline = verified_content(inventory)

            def terminal_checkpoint():

                checkpoint()

                actual = verify_inventory()

                _require(
                    verified_content(actual) == baseline,
                    "Persistent terminal inventory changed.",
                )

                changed = (
                    set(inventory.excluded)
                    ^ set(actual.excluded)
                )

                allowed = {
                    UPDATE_PENDING,
                    "runtime/" + UPDATE_PENDING,
                    "runtime:" + UPDATE_PENDING,
                    "runtime:" + UPDATE_PENDING + ":control",
                    "runtime/" + UPDATE_PENDING + ":control",
                }

                _require(
                    changed <= allowed,
                    "Unexpected persistent exclusion change.",
                )

                checkpoint()

            terminal_checkpoint()

            require_original_absent()

            restored_identity, retained_identity = (
                _restore_interrupted_release_interlock(
                    directory,
                    expected,
                    release_identity,
                    terminal_checkpoint,
                )
            )

            _require(
                retained_identity == release_identity,
                "Persistent release identity changed.",
            )

            terminal_checkpoint()

            _require(
                _read_durable_startup_marker(
                    directory,
                    expected,
                ) == restored_identity,
                "Restored persistent marker changed.",
            )

            return (
                verify_inventory(),
                current,
                restored_identity,
                retained_identity,
            )

        finally:

            os.close(directory)


def _verify_anchored_released_test_recovery(reservation, record):
    """Verify a released recovery while retaining its runtime lock."""

    from app.core.update_guard import (
        require_update_markers_clear,
    )

    from installer.download_storage import (
        _open_private_directory,
    )

    from updater.update_preparation_storage import (
        _verify_directory,
    )

    from updater.update_recovery_binding import (
        inspect_completed_update_preparation,
        _persistent_identity_digest,
    )

    from updater.update_recovery_storage import (
        read_recovery_journal,
    )

    from app.core.update_guard import (
        require_update_clear,
    )

    _require(
        record.get("controlled_recovery") is True
        and record.get("test_marker_released") is True
        and record.get("borrowed") is False
        and record["pid"] == os.getpid()
        and record["thread"] == threading.get_ident(),
        "Invalid released recovery reservation.",
    )

    runtime = record["root"]
    control = record["preparation_control_root"]
    recovery = record["recovery_control_root"]

    binding, current, marker_identity = (
        record["controlled_recovery_evidence"]
    )

    _require(
        current.state == "rolled_back"
        and current.history[-2:] == (
            "rollback_verified",
            "rolled_back",
        ),
        "Verified terminal rollback required.",
    )

    _require(
        _identity(runtime) == record["identity"],
        "Released runtime identity changed.",
    )

    require_process_evidence_clear(runtime)

    _require(
        inspect_completed_update_preparation(control)
            == binding
        and read_recovery_journal(recovery)
            == current,
        "Released recovery binding changed.",
    )

    _require(
        _persistent_identity_digest(
            control,
            recovery,
            binding,
        ) == current.directory_identity_sha256,
        "Released persistent identity changed.",
    )

    directory = _open_private_directory(runtime)

    try:

        _verify_directory(runtime, directory)

        _verify_marked_maintenance_state(
            runtime,
            directory,
            record,
        )

        require_update_markers_clear(directory)

        _verify_directory(runtime, directory)

    finally:

        os.close(directory)

    require_process_evidence_clear(runtime)

    _require(
        _identity(runtime) == record["identity"],
        "Released runtime identity changed.",
    )



    from updater.update_startup_marker import (
        _read_durable_transaction_anchor,
        _read_durable_startup_receipt,
    )

    anchor_evidence = record.get(
        "terminal_anchor_evidence"
    )

    _require(
        type(anchor_evidence) is tuple
        and len(anchor_evidence) == 4,
        "Terminal anchor evidence unavailable.",
    )

    anchor_raw, anchor_identity, receipt_raw, receipt_identity = (
        anchor_evidence
    )

    runtime = record["root"]

    fd = os.open(
        runtime,
        os.O_RDONLY
        | os.O_DIRECTORY
        | os.O_NOFOLLOW
        | os.O_CLOEXEC,
    )

    try:

        _require(
            _read_durable_transaction_anchor(
                fd,
                anchor_raw,
            ) == anchor_identity,
            "Retained transaction anchor changed.",
        )

        _require(
            _read_durable_startup_receipt(
                fd,
                receipt_raw,
            ) == receipt_identity,
            "Retained startup receipt changed.",
        )

    finally:

        os.close(fd)

    return binding, current, marker_identity


def verify_persistent_terminal_startup_evidence(
    control_root,
    transaction_control_root,
    service,
    sandbox,
    *,
    confirmed=False,
):
    """Verify persistent terminal startup evidence in a test sandbox."""

    import tempfile

    from dataclasses import replace

    from updater.update_recovery_journal import (
        encode_journal,
        _encode_terminal_startup_receipt,
        _verify_terminal_startup_receipt,
    )

    from updater.update_startup_marker import (
        _read_durable_transaction_anchor,
        _read_durable_startup_receipt,
    )

    from installer.backup_restore_service import (
        BackupRestoreService,
    )

    from installer.backup_archive_verification import (
        verify_backup_archive,
    )

    from installer.backup_manifest import (
        verify_restored_backup_manifest,
    )

    from installer.download_storage import (
        _open_private_directory,
    )

    from updater.update_preparation_storage import (
        _verify_directory,
    )

    from updater.update_recovery_binding import (
        inspect_completed_update_preparation,
        _persistent_identity_digest,
        _binding_directory_identity,
    )

    from updater.update_recovery_storage import (
        read_recovery_journal,
    )

    from updater.update_recovery_backup import (
        _verify_entry,
    )

    from app.core.update_guard import (
        require_update_markers_clear,
    )

    _require(
        confirmed is True,
        "Explicit reconciliation confirmation required.",
    )

    _require(
        type(service) is BackupRestoreService,
        "Verified backup service required.",
    )

    _require(
        isinstance(sandbox, Path)
        and sandbox.resolve(strict=True) == sandbox
        and sandbox.parent == Path(tempfile.gettempdir()).resolve()
        and sandbox.name.startswith(
            "speedy-controlled-recovery-"
        ),
        "Dedicated reconciliation test sandbox required.",
    )

    program = service.program_root
    runtime = service.runtime_root

    roots = (
        program,
        runtime,
        service.control_root,
        service.archive_root,
        control_root,
        transaction_control_root,
    )

    for root in roots:

        _require(
            root != sandbox
            and root.is_relative_to(sandbox)
            and root.resolve(strict=True) == root,
            "Reconciliation root outside sandbox.",
        )

    identities = {
        root: _binding_directory_identity(root)
        for root in (sandbox, *roots)
    }

    runtime_identity = _identity(runtime)

    with runtime_instance_lock(
        runtime,
        create=False,
    ):

        binding = inspect_completed_update_preparation(
            control_root
        )

        current = read_recovery_journal(
            transaction_control_root
        )

        _require(
            current is not None
            and current.schema == 2
            and current.state == "rolled_back"
            and current.history[-2:] == (
                "rollback_verified",
                "rolled_back",
            ),
            "Persistent terminal rollback required.",
        )

        _require(
            current.transaction_id == binding.transaction_id
            and current.journal_sha256 == binding.journal_sha256
            and current.preparation_sha256
                == binding.preparation_sha256,
            "Reconciliation journal binding mismatch.",
        )

        preparation = binding.record

        _require(
            Path(preparation.program_root) == program
            and Path(preparation.runtime_root) == runtime
            and Path(preparation.archive_root)
                == service.archive_root,
            "Reconciliation service root mismatch.",
        )

        raw = _read_runtime_state(runtime)

        _require(
            raw in (
                None,
                b"clean-v1",
                b"clean-v1" + bytes([10]),
            ),
            "Unsafe reconciliation runtime state.",
        )

        maintenance = {
            "runtime_state_raw": raw,
            "runtime_state": (
                "uninitialized"
                if raw is None
                else "clean"
            ),
        }

        initial = replace(
            current,
            state="prepared",
            revision=0,
            history=("prepared",),
        )

        anchor_document = encode_journal(initial)

        directory = _open_private_directory(runtime)

        try:

            anchor_identity = (
                _read_durable_transaction_anchor(
                    directory,
                    anchor_document,
                )
            )

            receipt_document = None
            receipt_identity = None

            def checkpoint():

                _require(
                    _identity(runtime) == runtime_identity,
                    "Reconciliation runtime identity changed.",
                )

                for root, identity in identities.items():

                    _require(
                        _binding_directory_identity(root)
                        == identity,
                        "Reconciliation directory identity changed.",
                    )

                require_process_evidence_clear(runtime)

                _verify_directory(runtime, directory)

                _verify_marked_maintenance_state(
                    runtime,
                    directory,
                    maintenance,
                )

                require_update_markers_clear(directory)

                _require(
                    _read_durable_transaction_anchor(
                        directory,
                        anchor_document,
                    ) == anchor_identity,
                    "Persistent transaction anchor changed.",
                )

                if receipt_identity is not None:

                    _require(
                        _read_durable_startup_receipt(
                            directory,
                            receipt_document,
                        ) == receipt_identity,
                        "Persistent startup receipt changed.",
                    )

                _require(
                    inspect_completed_update_preparation(
                        control_root
                    ) == binding,
                    "Reconciliation preparation changed.",
                )

                _require(
                    read_recovery_journal(
                        transaction_control_root
                    ) == current,
                    "Reconciliation journal changed.",
                )

                _require(
                    _persistent_identity_digest(
                        control_root,
                        transaction_control_root,
                        binding,
                    ) == current.directory_identity_sha256,
                    "Persistent reconciliation identity mismatch.",
                )

            checkpoint()

            entry = service.verify(
                preparation.backup_id
            )

            _verify_entry(
                entry,
                service,
                preparation,
            )

            receipt_document = (
                _encode_terminal_startup_receipt(
                    current,
                    entry.manifest_sha256,
                )
            )

            receipt_identity = (
                _read_durable_startup_receipt(
                    directory,
                    receipt_document,
                )
            )

            _verify_terminal_startup_receipt(
                receipt_document,
                current,
                entry.manifest_sha256,
            )

            checkpoint()

            archive_path = (
                entry.directory
                / "speedy-oscam-backup.tar.gz"
            )

            archive, document = verify_backup_archive(
                archive_path,
                expected_sha256=entry.sha256,
                expected_manifest_sha256=entry.manifest_sha256,
                include_manifest=True,
            )

            _require(
                archive.external_digest_verified is True,
                "Reconciliation archive digest not verified.",
            )

            def verify_inventory():

                checkpoint()

                actual = service.verify(
                    preparation.backup_id
                )

                _verify_entry(
                    actual,
                    service,
                    preparation,
                )

                _require(
                    actual == entry,
                    "Reconciliation backup changed.",
                )

                _require(
                    verify_backup_archive(
                        archive_path,
                        expected_sha256=entry.sha256,
                        expected_manifest_sha256=entry.manifest_sha256,
                        include_manifest=True,
                    ) == (archive, document),
                    "Reconciliation archive changed.",
                )

                _verify_terminal_startup_receipt(
                    receipt_document,
                    current,
                    actual.manifest_sha256,
                )

                inventory = verify_restored_backup_manifest(
                    program,
                    runtime,
                    document,
                    entry.manifest_sha256,
                )

                _require(
                    inventory.content_hashes_verified is True
                    and inventory.inventory_revalidated is True,
                    "Reconciliation inventory not verified.",
                )

                checkpoint()

                return inventory

            inventory = verify_inventory()

            os.fsync(directory)

            _require(
                verify_inventory() == inventory,
                "Reconciliation inventory changed.",
            )

            checkpoint()

            _require(
                receipt_identity is not None,
                "Persistent startup receipt unavailable.",
            )

            checkpoint()

            return inventory, current

        finally:

            os.close(directory)


def publish_verified_test_terminal_authorization(
    control_root,
    transaction_control_root,
    service,
    sandbox,
    *,
    confirmed=False,
):
    """Publish verified terminal authorization evidence in a test sandbox."""

    import tempfile

    from updater.update_recovery_journal import (
        _encode_terminal_authorization_record,
        _verify_terminal_authorization_record,
    )

    from updater.update_startup_marker import (
        _read_durable_terminal_authorization,
        _resume_durable_terminal_authorization,
    )

    from dataclasses import replace

    from updater.update_recovery_journal import (
        encode_journal,
        _encode_terminal_startup_receipt,
        _verify_terminal_startup_receipt,
    )

    from updater.update_startup_marker import (
        _read_durable_transaction_anchor,
        _read_durable_startup_receipt,
    )

    from installer.backup_restore_service import (
        BackupRestoreService,
    )

    from installer.backup_archive_verification import (
        verify_backup_archive,
    )

    from installer.backup_manifest import (
        verify_restored_backup_manifest,
    )

    from installer.download_storage import (
        _open_private_directory,
    )

    from updater.update_preparation_storage import (
        _verify_directory,
    )

    from updater.update_recovery_binding import (
        inspect_completed_update_preparation,
        _persistent_identity_digest,
        _binding_directory_identity,
    )

    from updater.update_recovery_storage import (
        read_recovery_journal,
    )

    from updater.update_recovery_backup import (
        _verify_entry,
    )

    from app.core.update_guard import (
        require_update_markers_clear,
    )

    _require(
        confirmed is True,
        "Explicit reconciliation confirmation required.",
    )

    _require(
        type(service) is BackupRestoreService,
        "Verified backup service required.",
    )

    _require(
        isinstance(sandbox, Path)
        and sandbox.resolve(strict=True) == sandbox
        and sandbox.parent == Path(tempfile.gettempdir()).resolve()
        and sandbox.name.startswith(
            "speedy-controlled-recovery-"
        ),
        "Dedicated reconciliation test sandbox required.",
    )

    program = service.program_root
    runtime = service.runtime_root

    roots = (
        program,
        runtime,
        service.control_root,
        service.archive_root,
        control_root,
        transaction_control_root,
    )

    for root in roots:

        _require(
            root != sandbox
            and root.is_relative_to(sandbox)
            and root.resolve(strict=True) == root,
            "Reconciliation root outside sandbox.",
        )

    identities = {
        root: _binding_directory_identity(root)
        for root in (sandbox, *roots)
    }

    runtime_identity = _identity(runtime)

    with runtime_instance_lock(
        runtime,
        create=False,
    ):

        binding = inspect_completed_update_preparation(
            control_root
        )

        current = read_recovery_journal(
            transaction_control_root
        )

        _require(
            current is not None
            and current.schema == 2
            and current.state == "rolled_back"
            and current.history[-2:] == (
                "rollback_verified",
                "rolled_back",
            ),
            "Persistent terminal rollback required.",
        )

        _require(
            current.transaction_id == binding.transaction_id
            and current.journal_sha256 == binding.journal_sha256
            and current.preparation_sha256
                == binding.preparation_sha256,
            "Reconciliation journal binding mismatch.",
        )

        preparation = binding.record

        _require(
            Path(preparation.program_root) == program
            and Path(preparation.runtime_root) == runtime
            and Path(preparation.archive_root)
                == service.archive_root,
            "Reconciliation service root mismatch.",
        )

        raw = _read_runtime_state(runtime)

        _require(
            raw in (
                None,
                b"clean-v1",
                b"clean-v1" + bytes([10]),
            ),
            "Unsafe reconciliation runtime state.",
        )

        maintenance = {
            "runtime_state_raw": raw,
            "runtime_state": (
                "uninitialized"
                if raw is None
                else "clean"
            ),
        }

        initial = replace(
            current,
            state="prepared",
            revision=0,
            history=("prepared",),
        )

        anchor_document = encode_journal(initial)

        directory = _open_private_directory(runtime)

        try:

            anchor_identity = (
                _read_durable_transaction_anchor(
                    directory,
                    anchor_document,
                )
            )

            receipt_document = None
            receipt_identity = None

            def checkpoint():

                _require(
                    _identity(runtime) == runtime_identity,
                    "Reconciliation runtime identity changed.",
                )

                for root, identity in identities.items():

                    _require(
                        _binding_directory_identity(root)
                        == identity,
                        "Reconciliation directory identity changed.",
                    )

                require_process_evidence_clear(runtime)

                _verify_directory(runtime, directory)

                _verify_marked_maintenance_state(
                    runtime,
                    directory,
                    maintenance,
                )

                require_update_markers_clear(directory)

                _require(
                    _read_durable_transaction_anchor(
                        directory,
                        anchor_document,
                    ) == anchor_identity,
                    "Persistent transaction anchor changed.",
                )

                if receipt_identity is not None:

                    _require(
                        _read_durable_startup_receipt(
                            directory,
                            receipt_document,
                        ) == receipt_identity,
                        "Persistent startup receipt changed.",
                    )

                _require(
                    inspect_completed_update_preparation(
                        control_root
                    ) == binding,
                    "Reconciliation preparation changed.",
                )

                _require(
                    read_recovery_journal(
                        transaction_control_root
                    ) == current,
                    "Reconciliation journal changed.",
                )

                _require(
                    _persistent_identity_digest(
                        control_root,
                        transaction_control_root,
                        binding,
                    ) == current.directory_identity_sha256,
                    "Persistent reconciliation identity mismatch.",
                )

            checkpoint()

            entry = service.verify(
                preparation.backup_id
            )

            _verify_entry(
                entry,
                service,
                preparation,
            )

            receipt_document = (
                _encode_terminal_startup_receipt(
                    current,
                    entry.manifest_sha256,
                )
            )

            receipt_identity = (
                _read_durable_startup_receipt(
                    directory,
                    receipt_document,
                )
            )

            _verify_terminal_startup_receipt(
                receipt_document,
                current,
                entry.manifest_sha256,
            )

            checkpoint()

            archive_path = (
                entry.directory
                / "speedy-oscam-backup.tar.gz"
            )

            archive, document = verify_backup_archive(
                archive_path,
                expected_sha256=entry.sha256,
                expected_manifest_sha256=entry.manifest_sha256,
                include_manifest=True,
            )

            _require(
                archive.external_digest_verified is True,
                "Reconciliation archive digest not verified.",
            )

            def verify_inventory():

                checkpoint()

                actual = service.verify(
                    preparation.backup_id
                )

                _verify_entry(
                    actual,
                    service,
                    preparation,
                )

                _require(
                    actual == entry,
                    "Reconciliation backup changed.",
                )

                _require(
                    verify_backup_archive(
                        archive_path,
                        expected_sha256=entry.sha256,
                        expected_manifest_sha256=entry.manifest_sha256,
                        include_manifest=True,
                    ) == (archive, document),
                    "Reconciliation archive changed.",
                )

                _verify_terminal_startup_receipt(
                    receipt_document,
                    current,
                    actual.manifest_sha256,
                )

                inventory = verify_restored_backup_manifest(
                    program,
                    runtime,
                    document,
                    entry.manifest_sha256,
                )

                _require(
                    inventory.content_hashes_verified is True
                    and inventory.inventory_revalidated is True,
                    "Reconciliation inventory not verified.",
                )

                checkpoint()

                return inventory

            inventory = verify_inventory()

            os.fsync(directory)

            _require(
                verify_inventory() == inventory,
                "Reconciliation inventory changed.",
            )

            checkpoint()

            _require(
                receipt_identity is not None,
                "Persistent startup receipt unavailable.",
            )

            checkpoint()

            def authorization_inventory_content(value):

                import json
                import hashlib

                from dataclasses import fields

                _require(
                    value.content_hashes_verified is True
                    and value.inventory_revalidated is True,
                    "Authorization inventory not verified.",
                )

                _require(
                    hashlib.sha256(value.document).hexdigest()
                    == value.sha256,
                    "Authorization inventory digest mismatch.",
                )

                payload = json.loads(value.document)

                _require(
                    tuple(payload["excluded"]) == tuple(value.excluded),
                    "Authorization inventory exclusions mismatch.",
                )

                payload.pop("excluded")

                attributes = tuple(
                    (field.name, getattr(value, field.name))
                    for field in fields(value)
                    if field.name not in (
                        "document",
                        "sha256",
                        "excluded",
                    )
                )

                return payload, attributes

            baseline_content = authorization_inventory_content(inventory)
            baseline_exclusions = set(inventory.excluded)

            from updater.update_startup_marker import TERMINAL_AUTHORIZATION

            allowed_exclusions = {
                TERMINAL_AUTHORIZATION,
                "runtime/" + TERMINAL_AUTHORIZATION,
                "runtime:" + TERMINAL_AUTHORIZATION,
                "runtime/" + TERMINAL_AUTHORIZATION + ":control",
                "runtime:" + TERMINAL_AUTHORIZATION + ":control",
            }

            def verify_authorization_inventory():

                actual = verify_inventory()

                _require(
                    authorization_inventory_content(actual)
                    == baseline_content,
                    "Authorization inventory content changed.",
                )

                _require(
                    set(actual.excluded).symmetric_difference(
                        baseline_exclusions
                    ).issubset(allowed_exclusions),
                    "Unexpected authorization inventory exclusion.",
                )

            authorization_document = (
                _encode_terminal_authorization_record(
                    current,
                    entry.manifest_sha256,
                    receipt_document,
                )
            )

            authorization_identity = None

            def authorization_checkpoint():

                checkpoint()

                verify_authorization_inventory()

                _verify_terminal_authorization_record(
                    authorization_document,
                    current,
                    entry.manifest_sha256,
                    receipt_document,
                )

                if authorization_identity is not None:

                    _require(
                        _read_durable_terminal_authorization(
                            directory,
                            authorization_document,
                        ) == authorization_identity,
                        "Terminal authorization identity changed.",
                    )

                checkpoint()

            authorization_checkpoint()

            authorization_identity = (
                _resume_durable_terminal_authorization(
                    directory,
                    authorization_document,
                    authorization_checkpoint,
                )
            )

            authorization_checkpoint()

            _require(
                _read_durable_terminal_authorization(
                    directory,
                    authorization_document,
                ) == authorization_identity,
                "Terminal authorization readback mismatch.",
            )

            authorization_checkpoint()

            return (
                inventory,
                current,
                authorization_document,
                authorization_identity,
            )

        finally:

            os.close(directory)


def verify_persistent_test_terminal_authorization(
    control_root,
    transaction_control_root,
    service,
    sandbox,
    *,
    confirmed=False,
):
    """Verify published authorization evidence without authorizing production startup."""

    import tempfile

    from updater.update_recovery_journal import (
        _encode_terminal_authorization_record,
        _verify_terminal_authorization_record,
    )

    from updater.update_startup_marker import (
        _read_durable_terminal_authorization,
    )

    from dataclasses import replace

    from updater.update_recovery_journal import (
        encode_journal,
        _encode_terminal_startup_receipt,
        _verify_terminal_startup_receipt,
    )

    from updater.update_startup_marker import (
        _read_durable_transaction_anchor,
        _read_durable_startup_receipt,
    )

    from installer.backup_restore_service import (
        BackupRestoreService,
    )

    from installer.backup_archive_verification import (
        verify_backup_archive,
    )

    from installer.backup_manifest import (
        verify_restored_backup_manifest,
    )

    from installer.download_storage import (
        _open_private_directory,
    )

    from updater.update_preparation_storage import (
        _verify_directory,
    )

    from updater.update_recovery_binding import (
        inspect_completed_update_preparation,
        _persistent_identity_digest,
        _binding_directory_identity,
    )

    from updater.update_recovery_storage import (
        read_recovery_journal,
    )

    from updater.update_recovery_backup import (
        _verify_entry,
    )

    from app.core.update_guard import (
        require_update_markers_clear,
    )

    _require(
        confirmed is True,
        "Explicit reconciliation confirmation required.",
    )

    _require(
        type(service) is BackupRestoreService,
        "Verified backup service required.",
    )

    _require(
        isinstance(sandbox, Path)
        and sandbox.resolve(strict=True) == sandbox
        and sandbox.parent == Path(tempfile.gettempdir()).resolve()
        and sandbox.name.startswith(
            "speedy-controlled-recovery-"
        ),
        "Dedicated reconciliation test sandbox required.",
    )

    program = service.program_root
    runtime = service.runtime_root

    roots = (
        program,
        runtime,
        service.control_root,
        service.archive_root,
        control_root,
        transaction_control_root,
    )

    for root in roots:

        _require(
            root != sandbox
            and root.is_relative_to(sandbox)
            and root.resolve(strict=True) == root,
            "Reconciliation root outside sandbox.",
        )

    identities = {
        root: _binding_directory_identity(root)
        for root in (sandbox, *roots)
    }

    runtime_identity = _identity(runtime)

    with runtime_instance_lock(
        runtime,
        create=False,
    ):

        binding = inspect_completed_update_preparation(
            control_root
        )

        current = read_recovery_journal(
            transaction_control_root
        )

        _require(
            current is not None
            and current.schema == 2
            and current.state == "rolled_back"
            and current.history[-2:] == (
                "rollback_verified",
                "rolled_back",
            ),
            "Persistent terminal rollback required.",
        )

        _require(
            current.transaction_id == binding.transaction_id
            and current.journal_sha256 == binding.journal_sha256
            and current.preparation_sha256
                == binding.preparation_sha256,
            "Reconciliation journal binding mismatch.",
        )

        preparation = binding.record

        _require(
            Path(preparation.program_root) == program
            and Path(preparation.runtime_root) == runtime
            and Path(preparation.archive_root)
                == service.archive_root,
            "Reconciliation service root mismatch.",
        )

        raw = _read_runtime_state(runtime)

        _require(
            raw in (
                None,
                b"clean-v1",
                b"clean-v1" + bytes([10]),
            ),
            "Unsafe reconciliation runtime state.",
        )

        maintenance = {
            "runtime_state_raw": raw,
            "runtime_state": (
                "uninitialized"
                if raw is None
                else "clean"
            ),
        }

        initial = replace(
            current,
            state="prepared",
            revision=0,
            history=("prepared",),
        )

        anchor_document = encode_journal(initial)

        directory = _open_private_directory(runtime)

        try:

            anchor_identity = (
                _read_durable_transaction_anchor(
                    directory,
                    anchor_document,
                )
            )

            receipt_document = None
            receipt_identity = None

            authorization_document = None
            authorization_identity = None

            def checkpoint():

                _require(
                    _identity(runtime) == runtime_identity,
                    "Reconciliation runtime identity changed.",
                )

                for root, identity in identities.items():

                    _require(
                        _binding_directory_identity(root)
                        == identity,
                        "Reconciliation directory identity changed.",
                    )

                require_process_evidence_clear(runtime)

                _verify_directory(runtime, directory)

                _verify_marked_maintenance_state(
                    runtime,
                    directory,
                    maintenance,
                )

                require_update_markers_clear(directory)

                _require(
                    _read_durable_transaction_anchor(
                        directory,
                        anchor_document,
                    ) == anchor_identity,
                    "Persistent transaction anchor changed.",
                )

                if authorization_identity is not None:

                    _require(
                        _read_durable_terminal_authorization(
                            directory,
                            authorization_document,
                        ) == authorization_identity,
                        "Persistent authorization identity changed.",
                    )

                if receipt_identity is not None:

                    _require(
                        _read_durable_startup_receipt(
                            directory,
                            receipt_document,
                        ) == receipt_identity,
                        "Persistent startup receipt changed.",
                    )

                _require(
                    inspect_completed_update_preparation(
                        control_root
                    ) == binding,
                    "Reconciliation preparation changed.",
                )

                _require(
                    read_recovery_journal(
                        transaction_control_root
                    ) == current,
                    "Reconciliation journal changed.",
                )

                _require(
                    _persistent_identity_digest(
                        control_root,
                        transaction_control_root,
                        binding,
                    ) == current.directory_identity_sha256,
                    "Persistent reconciliation identity mismatch.",
                )

            checkpoint()

            entry = service.verify(
                preparation.backup_id
            )

            _verify_entry(
                entry,
                service,
                preparation,
            )

            receipt_document = (
                _encode_terminal_startup_receipt(
                    current,
                    entry.manifest_sha256,
                )
            )

            receipt_identity = (
                _read_durable_startup_receipt(
                    directory,
                    receipt_document,
                )
            )

            _verify_terminal_startup_receipt(
                receipt_document,
                current,
                entry.manifest_sha256,
            )

            checkpoint()

            authorization_document = (
                _encode_terminal_authorization_record(
                    current,
                    entry.manifest_sha256,
                    receipt_document,
                )
            )

            authorization_identity = (
                _read_durable_terminal_authorization(
                    directory,
                    authorization_document,
                )
            )

            _verify_terminal_authorization_record(
                authorization_document,
                current,
                entry.manifest_sha256,
                receipt_document,
            )

            checkpoint()

            archive_path = (
                entry.directory
                / "speedy-oscam-backup.tar.gz"
            )

            archive, document = verify_backup_archive(
                archive_path,
                expected_sha256=entry.sha256,
                expected_manifest_sha256=entry.manifest_sha256,
                include_manifest=True,
            )

            _require(
                archive.external_digest_verified is True,
                "Reconciliation archive digest not verified.",
            )

            def verify_inventory():

                checkpoint()

                actual = service.verify(
                    preparation.backup_id
                )

                _verify_entry(
                    actual,
                    service,
                    preparation,
                )

                _require(
                    actual == entry,
                    "Reconciliation backup changed.",
                )

                _require(
                    verify_backup_archive(
                        archive_path,
                        expected_sha256=entry.sha256,
                        expected_manifest_sha256=entry.manifest_sha256,
                        include_manifest=True,
                    ) == (archive, document),
                    "Reconciliation archive changed.",
                )

                _verify_terminal_startup_receipt(
                    receipt_document,
                    current,
                    actual.manifest_sha256,
                )

                _verify_terminal_authorization_record(
                    authorization_document,
                    current,
                    actual.manifest_sha256,
                    receipt_document,
                )

                inventory = verify_restored_backup_manifest(
                    program,
                    runtime,
                    document,
                    entry.manifest_sha256,
                )

                _require(
                    inventory.content_hashes_verified is True
                    and inventory.inventory_revalidated is True,
                    "Reconciliation inventory not verified.",
                )

                checkpoint()

                return inventory

            inventory = verify_inventory()

            os.fsync(directory)

            _require(
                verify_inventory() == inventory,
                "Reconciliation inventory changed.",
            )

            checkpoint()

            _require(
                receipt_identity is not None,
                "Persistent startup receipt unavailable.",
            )

            checkpoint()

            _require(
                authorization_identity is not None,
                "Persistent authorization unavailable.",
            )

            checkpoint()

            _verify_terminal_authorization_record(
                authorization_document,
                current,
                entry.manifest_sha256,
                receipt_document,
            )

            checkpoint()

            return (
                inventory,
                current,
                authorization_document,
                authorization_identity,
            )

        finally:

            os.close(directory)


def _verify_installer_reservation_identity(
    reservation,
    runtime_root,
):
    """Inspect active installer lock ownership.

    This is an identity check only. It grants no process,
    journal release, maintenance or production authorization.
    Normal reservation verification remains mandatory outside
    the dedicated installer process phase.
    """

    _require(
        type(reservation) is SharedRuntimeReservation,
        "Exact shared runtime reservation required.",
    )

    with _registry_lock:
        record = _registry.get(reservation)

    _require(
        record is not None,
        "Inactive installer runtime reservation.",
    )

    _require(
        record["pid"] == os.getpid()
        and record["thread"] == threading.get_ident(),
        "Foreign installer runtime reservation.",
    )

    _require(
        isinstance(runtime_root, Path)
        and runtime_root == record["root"],
        "Installer runtime root mismatch.",
    )

    _require(
        record["borrowed"] is False
        and not record.get("recovery", False)
        and not record.get("marked_handoff", False),
        "Normal unborrowed installer reservation required.",
    )

    try:
        _require(
            _identity(runtime_root) == record["identity"],
            "Installer runtime identity changed.",
        )

        _require(
            _read_runtime_state(runtime_root)
            == record["runtime_state_raw"],
            "Installer runtime state changed.",
        )

        _require(
            verify_maintenance_runtime(runtime_root)
            == record["runtime_state"],
            "Installer maintenance state changed.",
        )

        _require(
            _identity(runtime_root) == record["identity"],
            "Installer runtime identity changed.",
        )

        with _registry_lock:
            _require(
                _registry.get(reservation) is record,
                "Installer reservation registration changed.",
            )

    except SharedRuntimeReservationError:
        raise

    except Exception as exc:
        raise SharedRuntimeReservationError(
            "Installer reservation identity unavailable."
        ) from exc
