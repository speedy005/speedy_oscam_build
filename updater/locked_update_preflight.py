"""Repeat release verification under exclusive runtime ownership."""

from contextlib import contextmanager
from dataclasses import dataclass

from installer.backup_restore_service import BackupRestoreService

from updater.update_preflight import (
    UpdatePreflight,
    inspect_update_preflight,
)

from updater.update_backup import (
    UpdateBackupEvidence,
    prepare_update_backup,
)

from updater.update_transaction import (
    UpdateTransactionEvidence,
    prepare_update_transaction,
)

from updater.update_backup_transaction import (
    _validate_inputs,
    _verify_backup,
)


from updater.update_preparation_storage import (
    UpdatePreparationRecord,
    publish_update_preparation,
    read_update_preparation,
)

from updater.update_transaction import (
    inspect_update_transaction,
)


class LockedUpdatePreflightError(RuntimeError):
    """Locked update preflight could not be completed."""


@dataclass(frozen=True)
class LockedUpdatePreflight:
    transaction: UpdateTransactionEvidence
    preflight: UpdatePreflight
    backup: UpdateBackupEvidence
    record: UpdatePreparationRecord
    release_rechecked: bool = True
    backup_verified: bool = True
    preparation_only: bool = True
    rollback_verified: bool = False
    release_authentication_verified: bool = False
    environment_verified: bool = False
    network_performed: bool = False
    download_performed: bool = False
    update_authorized: bool = False
    update_performed: bool = False
    production_authorized: bool = False


def _require(condition, message):
    if not condition:
        raise LockedUpdatePreflightError(message)


def _validate_candidate(preflight):
    _require(
        type(preflight) is UpdatePreflight
        and preflight.status == "verification_required"
        and preflight.reason
            == "static_update_preflight_verified"
        and preflight.static_preflight_verified is True
        and preflight.manifest_binding_verified is True
        and preflight.expected_files_verified is True
        and preflight.program_inventory_verified is True
        and preflight.update_candidate is True
        and preflight.update_authorized is False
        and preflight.production_authorized is False,
        "Verified static update candidate required.",
    )


def _verify_journal(transaction):
    reservation = transaction.reservation

    _require(
        reservation is not None,
        "Active runtime reservation required.",
    )

    reservation.verify(transaction.runtime_root)

    state = inspect_update_transaction(
        transaction.control_root
    )

    _require(
        state is not None
        and state.transaction_id
            == transaction.transaction_id
        and state.operation == "update"
        and state.state == "preflight_verified"
        and state.revision == 1
        and state.preparation_only is True
        and state.installation_authorized is False
        and state.network_authorized is False
        and state.execution_performed is False,
        "Active update journal mismatch.",
    )

    reservation.verify(transaction.runtime_root)


def _build_record(
    transaction, preflight, backup, service, channel
):
    _verify_journal(transaction)

    _verify_backup(
        transaction, backup, service
    )

    _require(
        backup.preflight == preflight
        and transaction.program_root
            == service.program_root
        and transaction.runtime_root
            == service.runtime_root
        and backup.archive_root
            == service.archive_root,
        "Persistent update evidence mismatch.",
    )

    entry = backup.backup

    return UpdatePreparationRecord(
        transaction_id=transaction.transaction_id,
        program_root=str(transaction.program_root),
        runtime_root=str(transaction.runtime_root),
        archive_root=str(service.archive_root),
        installed=preflight.comparison.installed.identity,
        available=preflight.comparison.available.identity,
        channel=channel,
        backup_id=entry.backup_id,
        archive_sha256=entry.sha256,
        backup_manifest_sha256=entry.manifest_sha256,
        archive_size=entry.size,
    )


def _verify_record(transaction, expected):
    _verify_journal(transaction)

    current = read_update_preparation(
        transaction.control_root,
        transaction.transaction_id,
    )

    _require(
        current == expected,
        "Persistent update preparation mismatch.",
    )

    _verify_journal(transaction)


@contextmanager
def prepare_locked_update(
    previous,
    service,
    control_root,
    installed_identity,
    installed_document,
    available_identity,
    available_document,
    *,
    channel="stable",
    confirmed=False,
    progress=None,
    reservation=None,
):
    """Revalidate actual release files before and after backup.

    Preparation only. No release deployment or execution.
    """

    _require(
        confirmed is True,
        "Explicit locked update confirmation required.",
    )

    _require(
        progress is None or callable(progress),
        "Invalid progress callback.",
    )

    _require(
        type(service) is BackupRestoreService,
        "Shared backup service required.",
    )

    _require(
        type(installed_document) is bytes
        and type(available_document) is bytes,
        "Immutable release documents required.",
    )

    try:
        _validate_candidate(previous)

        _validate_inputs(
            previous, service, control_root
        )

        with prepare_update_transaction(
            service.program_root,
            service.runtime_root,
            control_root,
            confirmed=True,
            reservation=reservation,
        ) as transaction:

            reservation = transaction.reservation

            _require(
                reservation is not None,
                "Active runtime reservation required.",
            )

            def recheck():
                reservation.verify(service.runtime_root)

                current = inspect_update_preflight(
                    service.program_root,
                    installed_identity,
                    installed_document,
                    available_identity,
                    available_document,
                    channel=channel,
                )

                _validate_candidate(current)

                _require(
                    current == previous,
                    "Release preflight evidence changed.",
                )

                reservation.verify(service.runtime_root)

                return current

            # Recheck the actual installed files before
            # creating any automatic safety backup.
            verified = recheck()

            backup = prepare_update_backup(
                verified,
                service,
                confirmed=True,
                progress=progress,
                reservation=reservation,
            )

            _verify_backup(
                transaction, backup, service
            )

            # Detect changes during backup preparation.
            recheck()

            record = _build_record(
                transaction,
                verified,
                backup,
                service,
                channel,
            )

            publish_update_preparation(
                control_root, record
            )

            _verify_record(transaction, record)

            recheck()

            evidence = LockedUpdatePreflight(
                transaction=transaction,
                preflight=verified,
                backup=backup,
                record=record,
            )

            yield evidence

            _validate_inputs(
                previous, service, control_root
            )

            _verify_backup(
                transaction, backup, service
            )

            # Never complete preparation using stale
            # release or installed-file evidence.
            recheck()

            current_record = _build_record(
                transaction,
                verified,
                backup,
                service,
                channel,
            )

            _require(
                current_record == record,
                "Update preparation binding changed.",
            )

            _verify_record(transaction, record)

    except LockedUpdatePreflightError:
        raise

    except Exception as exc:
        raise LockedUpdatePreflightError(
            "Locked update preflight failed."
        ) from exc


def require_update_execution(evidence):
    """No production execution is available."""

    _require(
        type(evidence) is LockedUpdatePreflight,
        "Locked update preflight required.",
    )

    raise LockedUpdatePreflightError(
        "Production update execution unavailable."
    )

@contextmanager
def prepare_marked_update(
    previous,
    service,
    control_root,
    transaction_control_root,
    installed_identity,
    installed_document,
    available_identity,
    available_document,
    plan_factory,
    *,
    channel="stable",
    confirmed=False,
    dual_interlock=False,
    persistent_anchor=False,
    progress=None,
):
    """Prepare a durable, startup-blocked update.

    Evidence only. No file exchange, rollback execution,
    startup authorization or marker removal.
    """

    if type(persistent_anchor) is not bool:
        raise ValueError(
            "Invalid persistent transaction anchor option."
        )

    if persistent_anchor and not dual_interlock:
        raise ValueError(
            "Persistent anchor requires dual interlock."
        )

    from updater.update_startup_marker import (
        _write_durable_transaction_anchor,
        _read_durable_transaction_anchor,
    )

    if type(dual_interlock) is not bool:
        raise LockedUpdatePreflightError(
            "Explicit boolean interlock option required."
        )

    import os
    from pathlib import Path

    from installer.shared_runtime_reservation import (
        shared_runtime_reservation,
        handoff_marked_runtime_reservation,
        inspect_marked_runtime_reservation,
    )

    from installer.download_storage import (
        _open_private_directory,
    )

    from updater.update_preparation_storage import (
        _verify_directory,
    )

    from updater.update_recovery_binding import (
        inspect_completed_update_preparation,
        bind_recovery_directory_identities,
        verify_marked_update_binding,
        _persistent_identity_digest,
        _binding_directory_identity,
    )

    from updater.update_recovery_journal import (
        create_recovery_journal,
        encode_journal,
        IDENTITY_SCHEMA_VERSION,
    )

    from updater.update_recovery_storage import (
        read_recovery_journal,
        publish_recovery_journal,
        advance_recovery_journal,
    )

    from updater.update_startup_marker import (
        _write_durable_startup_marker,
        _read_durable_startup_marker,
    )

    from updater.update_recovery_backup import (
        verify_marked_recovery_backup,
    )

    from app.core.update_guard import (
        require_update_clear,
    )

    _require(
        confirmed is True,
        "Explicit marked update confirmation required.",
    )

    _require(
        type(service) is BackupRestoreService,
        "Shared backup service required.",
    )

    _require(
        callable(plan_factory),
        "Exchange plan factory required.",
    )

    try:
        runtime = service.runtime_root

        roots = (
            control_root,
            transaction_control_root,
            service.program_root,
            runtime,
            service.archive_root,
        )

        identities = tuple(
            _binding_directory_identity(root)
            for root in roots
        )

        for index, first in enumerate(roots):
            for second in roots[index + 1:]:
                _require(
                    first != second
                    and first not in second.parents
                    and second not in first.parents,
                    "Transaction roots overlap.",
                )

        with shared_runtime_reservation(runtime) as owner:

            _require(
                read_recovery_journal(
                    transaction_control_root
                ) is None,
                "Existing recovery journal.",
            )

            with prepare_locked_update(
                previous,
                service,
                control_root,
                installed_identity,
                installed_document,
                available_identity,
                available_document,
                channel=channel,
                confirmed=True,
                progress=progress,
                reservation=owner,
            ) as prepared:
                record = prepared.record

            owner.verify(runtime)

            binding = inspect_completed_update_preparation(
                control_root
            )

            _require(
                binding.record == record,
                "Completed preparation mismatch.",
            )

            plan = plan_factory(record)

            initial = create_recovery_journal(
                control_root,
                binding,
                plan,
                installed_document,
                available_document,
                simulate=True,
            )

            initial = bind_recovery_directory_identities(
                control_root,
                transaction_control_root,
                initial,
                owner,
                confirmed=True,
            )

            _require(
                initial.schema == IDENTITY_SCHEMA_VERSION,
                "Persistent identity schema required.",
            )

            raw = encode_journal(initial)

            def verify_identity():
                _require(
                    tuple(
                        _binding_directory_identity(root)
                        for root in roots
                    ) == identities,
                    "Transaction directory identity changed.",
                )

                _require(
                    _persistent_identity_digest(
                        control_root,
                        transaction_control_root,
                        binding,
                    ) == initial.directory_identity_sha256,
                    "Persistent identity binding changed.",
                )

                _require(
                    inspect_completed_update_preparation(
                        control_root
                    ) == binding,
                    "Completed preparation changed.",
                )

            owner.verify(runtime)
            verify_identity()

            directory = _open_private_directory(runtime)

            try:
                _verify_directory(runtime, directory)

                require_update_clear(directory)

                _require(
                    read_recovery_journal(
                        transaction_control_root
                    ) is None,
                    "Recovery journal already exists.",
                )

                owner.verify(runtime)
                verify_identity()

                # Marker first: startup remains blocked
                # even if journal publication is interrupted.
                _write_durable_startup_marker(
                    directory, raw
                )

                marker_identity = (
                    _read_durable_startup_marker(
                        directory, raw
                    )
                )

                _verify_directory(runtime, directory)

                _require(
                    owner.verify_marker(runtime, raw)
                    == marker_identity,
                    "Startup marker identity mismatch.",
                )

                verify_identity()

                interlock_identities = None
                anchor_identity = None

                def interlock_checkpoint():

                    verify_identity()

                    _verify_directory(runtime, directory)

                    _require(
                        owner.verify_marker(runtime, raw)
                        == marker_identity,
                        "Controller update marker changed.",
                    )

                if dual_interlock:

                    interlock_identities = (
                        _prepare_controller_release_interlock(
                            directory,
                            raw,
                            interlock_checkpoint,
                        )
                    )

                    _require(
                        interlock_identities[0]
                        == marker_identity,
                        "Controller interlock binding mismatch.",
                    )


                if persistent_anchor:

                    def anchor_checkpoint():

                        verify_identity()

                        _verify_directory(runtime, directory)

                        _require(
                            owner.verify_marker(runtime, raw)
                            == marker_identity,
                            "Original marker changed during anchor publication.",
                        )

                    anchor_identity = (
                        _write_durable_transaction_anchor(
                            directory,
                            raw,
                            anchor_checkpoint,
                        )
                    )

                    anchor_checkpoint()

                    _require(
                        _read_durable_transaction_anchor(
                            directory,
                            raw,
                        ) == anchor_identity,
                        "Persistent transaction anchor changed.",
                    )

                current = publish_recovery_journal(
                    transaction_control_root,
                    initial,
                    simulate=True,
                )

                _require(
                    current == initial,
                    "Initial recovery publication mismatch.",
                )

                _require(
                    verify_marked_update_binding(
                        control_root,
                        transaction_control_root,
                        owner,
                    ) == (
                        binding,
                        initial,
                        marker_identity,
                    ),
                    "Published recovery binding mismatch.",
                )

                current = advance_recovery_journal(
                    transaction_control_root,
                    current,
                    "startup_blocked",
                    simulate=True,
                )

                evidence = handoff_marked_runtime_reservation(
                    owner,
                    control_root,
                    transaction_control_root,
                    confirmed=True,
                )

                _require(
                    evidence == (
                        binding,
                        current,
                        marker_identity,
                    ),
                    "Marked reservation handoff mismatch.",
                )

                backup = verify_marked_recovery_backup(
                    control_root,
                    transaction_control_root,
                    service,
                    owner,
                )

                _require(
                    backup.backup_reverified is True
                    and backup.runtime_reserved is True
                    and backup.production_authorized is False
                    and backup.startup_authorized is False
                    and backup.exchange_authorized is False
                    and backup.recovery_authorized is False,
                    "Invalid marked backup evidence.",
                )

                verify_identity()

                if dual_interlock:

                    _verify_controller_release_interlock(
                        directory,
                        raw,
                        interlock_identities,
                        interlock_checkpoint,
                    )

                try:

                    if persistent_anchor:

                        _require(
                            anchor_identity is not None,
                            "Persistent transaction anchor unavailable.",
                        )

                        _require(
                            _read_durable_transaction_anchor(
                                directory,
                                raw,
                            ) == anchor_identity,
                            "Persistent transaction anchor changed.",
                        )

                    yield (binding, current, plan, backup, owner)
                except BaseException as interrupted:

                    try:

                        from installer.shared_runtime_reservation import (
                            advance_marked_runtime_reservation,
                            inspect_marked_runtime_reservation,
                        )

                        interrupted_evidence = (
                            inspect_marked_runtime_reservation(owner)
                        )

                        interrupted_journal = interrupted_evidence[1]

                        if interrupted_journal.state in (
                            "startup_blocked",
                            "exchange_started",
                            "exchange_verified",
                        ):

                            recovered_journal = (
                                advance_marked_runtime_reservation(
                                    owner,
                                    interrupted_journal,
                                    "recovery_required",
                                    confirmed=True,
                                )
                            )

                            _require(
                                recovered_journal.state
                                    == "recovery_required",
                                "Exceptional recovery transition failed.",
                            )

                        else:

                            _require(
                                interrupted_journal.state
                                    == "recovery_required",
                                "Unexpected exceptional recovery state.",
                            )

                        checked = inspect_marked_runtime_reservation(
                            owner
                        )

                        _require(
                            checked[0] == interrupted_evidence[0]
                            and checked[2] == interrupted_evidence[2]
                            and checked[1].state == "recovery_required",
                            "Exceptional recovery binding changed.",
                        )

                    except BaseException as recovery_error:

                        if hasattr(interrupted, "add_note"):

                            interrupted.add_note(
                                "Automatic recovery transition failed; "
                                "startup remains blocked and strict "
                                "recovery inspection is required. "
                                + type(recovery_error).__name__
                                + ": "
                                + str(recovery_error)
                            )

                    raise

                if persistent_anchor:

                    _require(
                        anchor_identity is not None,
                        "Persistent transaction anchor unavailable.",
                    )

                    _require(
                        _read_durable_transaction_anchor(
                            directory,
                            raw,
                        ) == anchor_identity,
                        "Persistent transaction anchor changed.",
                    )


                verify_identity()

                if dual_interlock:

                    _verify_controller_release_interlock(
                        directory,
                        raw,
                        interlock_identities,
                        interlock_checkpoint,
                    )

                final_evidence = (
                    inspect_marked_runtime_reservation(
                        owner
                    )
                )

                _require(
                    final_evidence[0] == evidence[0]
                    and final_evidence[2] == evidence[2],
                    "Original marked transaction binding changed.",
                )

                final_journal = final_evidence[1]

                _require(
                    final_journal.history[
                        :len(current.history)
                    ] == current.history
                    and final_journal.revision
                        >= current.revision,
                    "Marked journal history changed.",
                )

                _require(
                    verify_marked_update_binding(
                        control_root,
                        transaction_control_root,
                        owner,
                    ) == final_evidence,
                    "Marked transaction evidence changed.",
                )

                _require(
                    verify_marked_recovery_backup(
                        control_root,
                        transaction_control_root,
                        service,
                        owner,
                    ) == backup,
                    "Marked backup evidence changed.",
                )

                _verify_directory(runtime, directory)

            finally:
                os.close(directory)

    except LockedUpdatePreflightError:
        raise

    except Exception as exc:
        raise LockedUpdatePreflightError(
            "Marked update preparation failed."
        ) from exc

def _prepare_controller_release_interlock(
    directory,
    expected,
    checkpoint,
):
    """Establish a durable second startup interlock."""

    from updater.update_startup_marker import (
        _read_durable_startup_marker,
        _write_durable_release_marker,
        _read_durable_release_marker,
    )

    checkpoint()

    update_identity = _read_durable_startup_marker(
        directory,
        expected,
    )

    release_identity = _write_durable_release_marker(
        directory,
        expected,
        update_identity,
        checkpoint,
    )

    checkpoint()

    if _read_durable_startup_marker(
        directory,
        expected,
    ) != update_identity:

        raise RuntimeError(
            "Controller update marker changed."
        )

    if _read_durable_release_marker(
        directory,
        expected,
    ) != release_identity:

        raise RuntimeError(
            "Controller release marker changed."
        )

    return update_identity, release_identity


def _verify_controller_release_interlock(
    directory,
    expected,
    identities,
    checkpoint,
):
    """Revalidate both controller-owned startup markers."""

    from updater.update_startup_marker import (
        _read_durable_startup_marker,
        _read_durable_release_marker,
    )

    checkpoint()

    actual = (
        _read_durable_startup_marker(
            directory,
            expected,
        ),
        _read_durable_release_marker(
            directory,
            expected,
        ),
    )

    if actual != identities:

        raise RuntimeError(
            "Controller startup interlock changed."
        )

    checkpoint()

    return actual
