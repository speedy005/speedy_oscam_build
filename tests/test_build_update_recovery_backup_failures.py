"""Failure injection for bound recovery backup verification."""

from dataclasses import replace
import errno

import pytest

from installer.backup_restore_service import BackupRestoreService
from installer.shared_runtime_reservation import (
    shared_runtime_reservation,
)

import updater.update_recovery_backup as recovery

from updater.update_recovery_backup import (
    UpdateRecoveryBackupError,
    reverify_recovery_backup,
)

from tests.test_build_update_recovery_backup import (
    completed,
    locked_fixture,
    real_backup_fixture,
    verify,
    assert_locked,
)


@pytest.mark.parametrize(
    "error_number",
    [errno.EIO, errno.EACCES, errno.EPERM, errno.ENOENT],
)
@pytest.mark.parametrize("failure_call", [1, 2])
def test_backup_verification_io_failure(
    completed, monkeypatch, error_number, failure_call
):
    _, binding, service, _ = completed

    original = BackupRestoreService.verify
    calls = []

    def failing(self, backup_id):
        calls.append(backup_id)

        if len(calls) == failure_call:
            raise OSError(
                error_number,
                "Simulated backup verification failure",
            )

        return original(self, backup_id)

    before = service.catalog()

    with monkeypatch.context() as patch:
        patch.setattr(
            BackupRestoreService, "verify", failing
        )

        with shared_runtime_reservation(
            service.runtime_root
        ) as reservation:
            with pytest.raises(UpdateRecoveryBackupError):
                verify(completed, reservation)

            assert_locked(service.runtime_root)

    assert calls == [
        binding.record.backup_id
    ] * failure_call

    assert service.catalog() == before


@pytest.mark.parametrize("failure_call", [1, 2, 3])
def test_binding_reverification_failure(
    completed, monkeypatch, failure_call
):
    service = completed[2]

    original = recovery.reverify_update_recovery_binding
    calls = []

    def failing(control_root, binding):
        calls.append(binding.transaction_id)

        if len(calls) == failure_call:
            raise ValueError(
                "Simulated persistent binding change"
            )

        return original(control_root, binding)

    before = service.catalog()

    with monkeypatch.context() as patch:
        patch.setattr(
            recovery,
            "reverify_update_recovery_binding",
            failing,
        )

        with shared_runtime_reservation(
            service.runtime_root
        ) as reservation:
            with pytest.raises(UpdateRecoveryBackupError):
                verify(completed, reservation)

            assert_locked(service.runtime_root)

    assert len(calls) == failure_call
    assert service.catalog() == before


@pytest.mark.parametrize(
    "field",
    ["created_at", "reason", "status", "sha256",
     "manifest_sha256", "error"],
)
def test_second_catalog_result_changed(
    completed, monkeypatch, field
):
    service = completed[2]

    original = BackupRestoreService.verify
    calls = []

    def changed(self, backup_id):
        result = original(self, backup_id)
        calls.append(backup_id)

        if len(calls) == 2:
            return replace(
                result,
                **{field: "modified metadata"},
            )

        return result

    before = service.catalog()

    with monkeypatch.context() as patch:
        patch.setattr(
            BackupRestoreService, "verify", changed
        )

        with shared_runtime_reservation(
            service.runtime_root
        ) as reservation:
            with pytest.raises(UpdateRecoveryBackupError):
                verify(completed, reservation)

            assert_locked(service.runtime_root)

    assert len(calls) == 2
    assert service.catalog() == before


@pytest.mark.parametrize(
    "field",
    ["program_root", "control_root", "archive_root"],
)
def test_directory_identity_replacement(
    completed, monkeypatch, field
):
    service = completed[2]
    root = getattr(service, field)

    retired = root.with_name(root.name + "-retired")

    original = BackupRestoreService.verify
    calls = []

    def changed(self, backup_id):
        result = original(self, backup_id)
        calls.append(backup_id)

        if len(calls) == 2:
            root.rename(retired)
            root.mkdir(mode=0o700)

        return result

    before = service.catalog()

    try:
        with monkeypatch.context() as patch:
            patch.setattr(
                BackupRestoreService, "verify", changed
            )

            with shared_runtime_reservation(
                service.runtime_root
            ) as reservation:
                with pytest.raises(
                    UpdateRecoveryBackupError,
                    match="directory identity changed",
                ):
                    verify(completed, reservation)

                assert_locked(service.runtime_root)

        assert len(calls) == 2
        assert retired.is_dir()

    finally:
        if retired.exists():
            root.rmdir()
            retired.rename(root)

    assert service.catalog() == before


def test_foreign_runtime_reservation(completed, tmp_path):
    foreign = tmp_path / "foreign-runtime"
    foreign.mkdir(mode=0o700)

    from app.core.instance_lock import runtime_instance_lock

    with runtime_instance_lock(foreign):
        pass

    with shared_runtime_reservation(
        foreign
    ) as reservation:
        with pytest.raises(UpdateRecoveryBackupError):
            verify(completed, reservation)

        assert_locked(foreign)


@pytest.mark.parametrize(
    "field,value",
    [
        ("size", True),
        ("size", 0),
        ("sha256", "0" * 64),
        ("manifest_sha256", "0" * 64),
        ("backup_id", "foreign-backup"),
        ("status", "invalid"),
        ("reason", "manual"),
        ("error", "modified"),
    ],
)
def test_modified_nested_backup_evidence(
    completed, field, value
):
    control, binding, service, _ = completed

    with shared_runtime_reservation(
        service.runtime_root
    ) as reservation:
        result = verify(completed, reservation)

        changed = replace(
            result,
            backup=replace(
                result.backup,
                **{field: value},
            ),
        )

        with pytest.raises(UpdateRecoveryBackupError):
            reverify_recovery_backup(
                control,
                binding,
                service,
                reservation,
                changed,
            )

        assert_locked(service.runtime_root)


@pytest.mark.parametrize(
    "field",
    [
        "rollback_verified",
        "release_authentication_verified",
        "exchange_authorized",
        "recovery_authorized",
        "startup_authorized",
        "update_authorized",
        "update_performed",
        "production_authorized",
    ],
)
def test_all_authorization_flags_rejected(
    completed, field
):
    control, binding, service, _ = completed

    with shared_runtime_reservation(
        service.runtime_root
    ) as reservation:
        result = verify(completed, reservation)

        changed = replace(result, **{field: True})

        with pytest.raises(UpdateRecoveryBackupError):
            reverify_recovery_backup(
                control,
                binding,
                service,
                reservation,
                changed,
            )


def test_retry_after_verification_failure(
    completed, monkeypatch
):
    service = completed[2]
    before = service.catalog()

    def failing(self, backup_id):
        raise OSError("Temporary verification failure")

    with shared_runtime_reservation(
        service.runtime_root
    ) as reservation:
        expected = verify(completed, reservation)

        with monkeypatch.context() as patch:
            patch.setattr(
                BackupRestoreService, "verify", failing
            )

            with pytest.raises(UpdateRecoveryBackupError):
                verify(completed, reservation)

            assert_locked(service.runtime_root)

        assert verify(completed, reservation) == expected

    assert service.catalog() == before


def test_expired_evidence_cannot_be_reverified(completed):
    control, binding, service, _ = completed

    with shared_runtime_reservation(
        service.runtime_root
    ) as reservation:
        result = verify(completed, reservation)

    with pytest.raises(UpdateRecoveryBackupError):
        reverify_recovery_backup(
            control,
            binding,
            service,
            reservation,
            result,
        )


def test_verification_never_creates_or_restores_backup(
    completed, monkeypatch
):
    service = completed[2]
    before = service.catalog()
    forbidden_calls = []

    def forbidden(*args, **kwargs):
        forbidden_calls.append(True)
        pytest.fail("Unexpected backup mutation")

    with monkeypatch.context() as patch:
        patch.setattr(
            BackupRestoreService, "create", forbidden
        )

        patch.setattr(
            BackupRestoreService,
            "restore_isolated",
            forbidden,
        )

        with shared_runtime_reservation(
            service.runtime_root
        ) as reservation:
            result = verify(completed, reservation)

            assert result.backup_reverified is True
            assert result.production_authorized is False

    assert not forbidden_calls
    assert service.catalog() == before
