"""Real backup creation under an existing update reservation."""

from pathlib import Path

import pytest

from app.core.instance_lock import (
    InstanceBusyError,
    runtime_instance_lock,
)

from installer.backup_restore_service import BackupRestoreService
from installer.shared_runtime_reservation import (
    SharedRuntimeReservation,
    SharedRuntimeReservationError,
)

from updater.update_backup import (
    UpdateBackupError,
    prepare_update_backup,
    verify_update_backup,
)
from updater.update_transaction import (
    inspect_update_transaction,
    prepare_update_transaction,
)

from tests.test_build_update_rollback_integration import (
    real_backup_fixture,
    assert_original_data,
)


@pytest.fixture
def shared_fixture(real_backup_fixture):
    preflight, service = real_backup_fixture[:2]

    control = service.control_root.parent / "update-control"
    control.mkdir(mode=0o700)

    with runtime_instance_lock(
        service.runtime_root, create=True
    ):
        pass

    return real_backup_fixture, control


def transaction(fixture, control):
    service = fixture[1]

    return prepare_update_transaction(
        service.program_root,
        service.runtime_root,
        control,
        confirmed=True,
    )


def assert_locked(runtime):
    with pytest.raises(InstanceBusyError):
        with runtime_instance_lock(runtime, create=False):
            pytest.fail("Runtime lock released unexpectedly")


def test_real_backup_under_update_lock(shared_fixture):
    fixture, control = shared_fixture
    preflight, service = fixture[:2]
    phases = []

    def progress(phase, completed, total):
        assert_locked(service.runtime_root)
        phases.append(phase)

    with transaction(fixture, control) as evidence:
        reservation = evidence.reservation

        assert type(reservation) is SharedRuntimeReservation

        reservation.verify(service.runtime_root)
        assert_locked(service.runtime_root)

        backup = prepare_update_backup(
            preflight,
            service,
            confirmed=True,
            progress=progress,
            reservation=reservation,
        )

        assert backup.backup_verified is True
        assert backup.production_authorized is False
        assert backup.update_authorized is False

        assert "backup_archiving" in phases
        assert "backup_publication" in phases

        assert verify_update_backup(
            backup, service
        ) == backup.backup

        reservation.verify(service.runtime_root)
        assert_locked(service.runtime_root)

    assert inspect_update_transaction(
        control
    ).state == "preparation_complete"

    with pytest.raises(SharedRuntimeReservationError):
        reservation.verify(service.runtime_root)

    with runtime_instance_lock(
        service.runtime_root, create=False
    ):
        pass

    assert_original_data(fixture)


def test_manual_backup_without_reservation(shared_fixture):
    fixture, _ = shared_fixture
    service = fixture[1]

    backup = service.create(reason="manual")

    assert backup.reason == "manual"
    assert backup.status == "verified"
    assert service.verify(backup.backup_id) == backup

    assert_original_data(fixture)


def test_manual_backup_blocked_during_update(shared_fixture):
    fixture, control = shared_fixture
    service = fixture[1]

    with transaction(fixture, control):
        with pytest.raises(Exception):
            service.create(reason="manual")

        assert_locked(service.runtime_root)

    assert not service.catalog()
    assert_original_data(fixture)


@pytest.mark.parametrize(
    "reservation",
    [True, False, 1, "reserved", object()],
)
def test_invalid_reservation(shared_fixture, reservation):
    fixture, _ = shared_fixture
    preflight, service = fixture[:2]

    with pytest.raises(UpdateBackupError):
        prepare_update_backup(
            preflight,
            service,
            confirmed=True,
            reservation=reservation,
        )

    assert not service.catalog()


def test_unregistered_reservation(shared_fixture):
    fixture, _ = shared_fixture
    preflight, service = fixture[:2]

    with pytest.raises(UpdateBackupError):
        prepare_update_backup(
            preflight,
            service,
            confirmed=True,
            reservation=SharedRuntimeReservation(),
        )

    assert not service.catalog()


def test_expired_reservation(shared_fixture):
    fixture, control = shared_fixture
    preflight, service = fixture[:2]

    with transaction(fixture, control) as evidence:
        reservation = evidence.reservation

    with pytest.raises(UpdateBackupError):
        prepare_update_backup(
            preflight,
            service,
            confirmed=True,
            reservation=reservation,
        )

    assert not service.catalog()


def test_manual_backup_preserved(shared_fixture):
    fixture, control = shared_fixture
    preflight, service = fixture[:2]

    manual = service.create(reason="manual")

    with transaction(fixture, control) as evidence:
        automatic = prepare_update_backup(
            preflight,
            service,
            confirmed=True,
            reservation=evidence.reservation,
        )

        assert manual.backup_id != automatic.backup.backup_id

        assert service.verify(manual.backup_id) == manual

        assert_locked(service.runtime_root)

    assert service.verify(manual.backup_id) == manual
    assert_original_data(fixture)


def test_backup_failure_keeps_outer_lock(shared_fixture):
    fixture, control = shared_fixture
    preflight, service = fixture[:2]

    def progress(phase, completed, total):
        assert_locked(service.runtime_root)

        if phase == "backup_archiving":
            raise RuntimeError("Injected backup failure")

    with transaction(fixture, control) as evidence:
        with pytest.raises(UpdateBackupError):
            prepare_update_backup(
                preflight,
                service,
                confirmed=True,
                progress=progress,
                reservation=evidence.reservation,
            )

        evidence.reservation.verify(service.runtime_root)
        assert_locked(service.runtime_root)

    assert not service.catalog()
    assert_original_data(fixture)
