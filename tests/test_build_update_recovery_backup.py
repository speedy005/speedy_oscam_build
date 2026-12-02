"""Real backup binding to completed update preparation."""

from dataclasses import replace

import pytest

from installer.backup_catalog import ARCHIVE_NAME
from installer.backup_restore_service import BackupRestoreService
from installer.shared_runtime_reservation import (
    shared_runtime_reservation,
)

from updater.update_recovery_binding import (
    inspect_completed_update_preparation,
)

from updater.update_recovery_backup import (
    UpdateRecoveryBackupError,
    verify_recovery_backup,
    reverify_recovery_backup,
    require_recovery_backup_authorization,
)

from tests.test_build_update_locked_preflight import (
    locked_fixture,
    prepare,
    assert_locked,
)

from tests.test_build_update_rollback_integration import (
    real_backup_fixture,
    assert_original_data,
)


@pytest.fixture
def completed(locked_fixture):
    with prepare(locked_fixture) as prepared:
        record = prepared.record

    arguments = locked_fixture[1]
    control = arguments["control_root"]
    service = arguments["service"]

    binding = inspect_completed_update_preparation(control)

    assert binding.record == record

    return control, binding, service, locked_fixture[0]


def verify(completed, reservation, **overrides):
    control, binding, service, _ = completed

    arguments = {
        "control_root": control,
        "binding": binding,
        "service": service,
        "reservation": reservation,
    }

    arguments.update(overrides)

    return verify_recovery_backup(**arguments)


def test_real_bound_backup(completed):
    control, binding, service, original = completed

    before = service.catalog()

    with shared_runtime_reservation(
        service.runtime_root
    ) as reservation:
        result = verify(completed, reservation)

        assert result.transaction_id == binding.transaction_id
        assert result.journal_sha256 == binding.journal_sha256
        assert (
            result.preparation_sha256
            == binding.preparation_sha256
        )

        assert result.backup_reverified is True
        assert result.runtime_reserved is True
        assert result.evidence_only is True

        assert result.backup.backup_id == binding.record.backup_id
        assert result.backup.sha256 == binding.record.archive_sha256
        assert result.backup.size == binding.record.archive_size

        assert (
            result.backup.manifest_sha256
            == binding.record.backup_manifest_sha256
        )

        assert result.rollback_verified is False
        assert result.exchange_authorized is False
        assert result.recovery_authorized is False
        assert result.startup_authorized is False
        assert result.update_authorized is False
        assert result.update_performed is False
        assert result.production_authorized is False

        assert_locked(service.runtime_root)

        assert reverify_recovery_backup(
            control,
            binding,
            service,
            reservation,
            result,
        ) == result

    assert service.catalog() == before
    assert_original_data(original)


@pytest.mark.parametrize(
    "reservation", [None, True, {}, object()]
)
def test_invalid_reservation(completed, reservation):
    with pytest.raises(UpdateRecoveryBackupError):
        verify(completed, reservation)


def test_expired_reservation(completed):
    service = completed[2]

    with shared_runtime_reservation(
        service.runtime_root
    ) as reservation:
        verify(completed, reservation)

    with pytest.raises(UpdateRecoveryBackupError):
        verify(completed, reservation)


def test_modified_binding(completed):
    _, binding, service, _ = completed

    with shared_runtime_reservation(
        service.runtime_root
    ) as reservation:
        with pytest.raises(UpdateRecoveryBackupError):
            verify(
                completed,
                reservation,
                binding=replace(
                    binding,
                    preparation_sha256="f" * 64,
                ),
            )


@pytest.mark.parametrize(
    "field",
    ["program_root", "runtime_root", "archive_root"],
)
def test_foreign_service_root(completed, field):
    _, _, service, _ = completed

    foreign = service.control_root.parent / "foreign"
    foreign.mkdir(mode=0o700)

    changed = replace(service, **{field: foreign})

    with shared_runtime_reservation(
        service.runtime_root
    ) as reservation:
        with pytest.raises(UpdateRecoveryBackupError):
            verify(
                completed,
                reservation,
                service=changed,
            )


@pytest.mark.parametrize(
    "field,value",
    [
        ("sha256", "f" * 64),
        ("manifest_sha256", "f" * 64),
        ("size", 1),
        ("reason", "manual"),
        ("status", "invalid"),
        ("error", "simulated error"),
    ],
)
def test_catalog_metadata_mismatch(
    completed, monkeypatch, field, value
):
    _, binding, service, _ = completed

    original = service.verify(binding.record.backup_id)

    def changed(self, backup_id):
        return replace(original, **{field: value})

    monkeypatch.setattr(
        BackupRestoreService, "verify", changed
    )

    with shared_runtime_reservation(
        service.runtime_root
    ) as reservation:
        with pytest.raises(UpdateRecoveryBackupError):
            verify(completed, reservation)


def test_corrupted_real_archive(completed):
    _, binding, service, _ = completed

    archive = (
        service.archive_root
        / binding.record.backup_id
        / ARCHIVE_NAME
    )

    with archive.open("ab") as stream:
        stream.write(b"corrupted archive")

    before = archive.read_bytes()

    with shared_runtime_reservation(
        service.runtime_root
    ) as reservation:
        with pytest.raises(UpdateRecoveryBackupError):
            verify(completed, reservation)

    assert archive.read_bytes() == before


def test_missing_real_archive(completed):
    _, binding, service, _ = completed

    archive = (
        service.archive_root
        / binding.record.backup_id
        / ARCHIVE_NAME
    )

    archive.unlink()

    with shared_runtime_reservation(
        service.runtime_root
    ) as reservation:
        with pytest.raises(UpdateRecoveryBackupError):
            verify(completed, reservation)

    assert not archive.exists()


def test_second_verification_required(
    completed, monkeypatch
):
    service = completed[2]
    original = BackupRestoreService.verify
    calls = []

    def fail_second(self, backup_id):
        calls.append(backup_id)

        if len(calls) == 2:
            raise OSError("Simulated verification failure")

        return original(self, backup_id)

    monkeypatch.setattr(
        BackupRestoreService, "verify", fail_second
    )

    with shared_runtime_reservation(
        service.runtime_root
    ) as reservation:
        with pytest.raises(UpdateRecoveryBackupError):
            verify(completed, reservation)

        assert_locked(service.runtime_root)

    assert len(calls) == 2


@pytest.mark.parametrize(
    "field,value",
    [
        ("backup_reverified", False),
        ("runtime_reserved", False),
        ("runtime_reserved", 1),
        ("transaction_id", "f" * 32),
        ("exchange_authorized", True),
        ("recovery_authorized", True),
        ("startup_authorized", True),
        ("production_authorized", True),
    ],
)
def test_modified_result(completed, field, value):
    control, binding, service, _ = completed

    with shared_runtime_reservation(
        service.runtime_root
    ) as reservation:
        result = verify(completed, reservation)

        changed = replace(result, **{field: value})

        with pytest.raises(UpdateRecoveryBackupError):
            reverify_recovery_backup(
                control,
                binding,
                service,
                reservation,
                changed,
            )


def test_no_production_authorization(completed):
    service = completed[2]

    with shared_runtime_reservation(
        service.runtime_root
    ) as reservation:
        result = verify(completed, reservation)

        for evidence in (result, None, True, {}):
            with pytest.raises(UpdateRecoveryBackupError):
                require_recovery_backup_authorization(
                    evidence
                )
