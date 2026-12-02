"""Update rollback rehearsal regression."""

from dataclasses import replace
from pathlib import Path
import tempfile

import pytest

from installer.backup_catalog import BackupCatalogEntry
from installer.backup_restore_service import BackupRestoreService
from installer.restore_archive_integration import (
    RestoreArchiveIntegrationResult,
)

from updater.update_preflight import (
    UpdatePreflight,
    PRODUCTION_BLOCKERS,
)

from updater.update_backup import UpdateBackupEvidence

from updater.update_rollback import (
    UpdateRollbackError,
    rehearse_update_rollback,
    require_production_rollback,
)


@pytest.fixture
def rollback_fixture(tmp_path, monkeypatch):
    roots = tuple(
        tmp_path / name
        for name in (
            "program", "runtime", "control", "archives"
        )
    )

    for root in roots:
        root.mkdir(mode=0o700)

    service = BackupRestoreService(*roots)

    preflight = UpdatePreflight(
        program_root=roots[0],
        status="verification_required",
        reason="static_update_preflight_verified",
        comparison=None,
        blockers=PRODUCTION_BLOCKERS,
        update_candidate=True,
        expected_files_verified=True,
        program_inventory_verified=True,
        static_preflight_verified=True,
    )

    backup_id = (
        "backup-20261128T120000Z-" + "a" * 32
    )

    entry = BackupCatalogEntry(
        backup_id=backup_id,
        directory=roots[3] / backup_id,
        status="verified",
        reason="before_update",
        created_at="2026-11-28T12:00:00+00:00",
        sha256="a" * 64,
        manifest_sha256="b" * 64,
        size=1024,
    )

    evidence = UpdateBackupEvidence(
        program_root=roots[0],
        runtime_root=roots[1],
        archive_root=roots[3],
        preflight=preflight,
        backup=entry,
    )

    restoration = RestoreArchiveIntegrationResult(
        transaction=None,
        staging=None,
        transfer=None,
        archive_sha256=entry.sha256,
        archive_manifest_sha256=entry.manifest_sha256,
    )

    calls = []

    def verify(self, backup_id):
        calls.append(("verify", backup_id))
        return entry

    def restore(
        self,
        backup_id,
        sandbox,
        *,
        confirmed=False,
        progress=None,
    ):
        calls.append(
            (
                "restore",
                backup_id,
                sandbox,
                confirmed,
                progress,
            )
        )
        return restoration

    monkeypatch.setattr(
        BackupRestoreService, "verify", verify
    )

    monkeypatch.setattr(
        BackupRestoreService,
        "restore_isolated",
        restore,
    )

    with tempfile.TemporaryDirectory(
        prefix="speedy-restore-integration-"
    ) as directory:
        sandbox = Path(directory).resolve()

        yield (
            evidence,
            service,
            sandbox,
            restoration,
            calls,
        )


def rehearse(fixture, **kwargs):
    return rehearse_update_rollback(
        *fixture[:3],
        confirmed=True,
        **kwargs,
    )


def test_success(rollback_fixture):
    evidence, service, sandbox, restored, calls = (
        rollback_fixture
    )

    result = rehearse(rollback_fixture)

    assert result.backup == evidence
    assert result.sandbox == sandbox
    assert result.restoration == restored
    assert result.archive_reverified is True
    assert result.isolated_restore_completed is True

    for field in (
        "rollback_verified",
        "production_restore_performed",
        "runtime_reserved",
        "release_authentication_verified",
        "network_performed",
        "download_performed",
        "update_authorized",
        "update_performed",
        "production_authorized",
    ):
        assert getattr(result, field) is False

    assert [call[0] for call in calls] == [
        "verify", "restore", "verify"
    ]

    with pytest.raises(UpdateRollbackError):
        require_production_rollback(result)


@pytest.mark.parametrize(
    "confirmed", [False, None, 1, "yes"]
)
def test_confirmation(rollback_fixture, confirmed):
    with pytest.raises(UpdateRollbackError):
        rehearse_update_rollback(
            *rollback_fixture[:3],
            confirmed=confirmed,
        )

    assert not rollback_fixture[4]


def test_progress(rollback_fixture):
    def progress(*args):
        pass

    rehearse(
        rollback_fixture,
        progress=progress,
    )

    assert rollback_fixture[4][1][-1] is progress


def test_invalid_progress(rollback_fixture):
    with pytest.raises(UpdateRollbackError):
        rehearse(
            rollback_fixture,
            progress="invalid",
        )

    assert not rollback_fixture[4]


@pytest.mark.parametrize(
    "field,value",
    [
        ("archive_sha256", "c" * 64),
        ("archive_manifest_sha256", "c" * 64),
        ("preparation_completed", False),
        ("shared_runtime_lock", False),
        ("production_authorized", True),
    ],
)
def test_invalid_restore_evidence(
    rollback_fixture, monkeypatch, field, value
):
    restored = replace(
        rollback_fixture[3],
        **{field: value},
    )

    monkeypatch.setattr(
        BackupRestoreService,
        "restore_isolated",
        lambda *args, **kwargs: restored,
    )

    with pytest.raises(UpdateRollbackError):
        rehearse(rollback_fixture)


def test_restore_failure(
    rollback_fixture, monkeypatch
):
    def fail(*args, **kwargs):
        raise OSError("Restore failed.")

    monkeypatch.setattr(
        BackupRestoreService,
        "restore_isolated",
        fail,
    )

    with pytest.raises(UpdateRollbackError):
        rehearse(rollback_fixture)


def test_invalid_restore_result(
    rollback_fixture, monkeypatch
):
    monkeypatch.setattr(
        BackupRestoreService,
        "restore_isolated",
        lambda *args, **kwargs: None,
    )

    with pytest.raises(UpdateRollbackError):
        rehearse(rollback_fixture)


def test_backup_changed_before_restore(
    rollback_fixture, monkeypatch
):
    entry = rollback_fixture[0].backup

    monkeypatch.setattr(
        BackupRestoreService,
        "verify",
        lambda *args: replace(entry, size=2048),
    )

    with pytest.raises(UpdateRollbackError):
        rehearse(rollback_fixture)

    assert not rollback_fixture[4]


def test_backup_changed_after_restore(
    rollback_fixture, monkeypatch
):
    entry = rollback_fixture[0].backup
    responses = iter(
        (entry, replace(entry, size=2048))
    )

    monkeypatch.setattr(
        BackupRestoreService,
        "verify",
        lambda *args: next(responses),
    )

    with pytest.raises(UpdateRollbackError):
        rehearse(rollback_fixture)


@pytest.mark.parametrize(
    "sandbox",
    [None, Path("/"), Path("relative")],
)
def test_invalid_sandbox(
    rollback_fixture, sandbox
):
    evidence, service = rollback_fixture[:2]

    with pytest.raises(UpdateRollbackError):
        rehearse_update_rollback(
            evidence,
            service,
            sandbox,
            confirmed=True,
        )

    assert not rollback_fixture[4]


def test_nonprivate_sandbox(rollback_fixture):
    sandbox = rollback_fixture[2]
    sandbox.chmod(0o755)

    try:
        with pytest.raises(UpdateRollbackError):
            rehearse(rollback_fixture)
    finally:
        sandbox.chmod(0o700)

    assert not rollback_fixture[4]


def test_live_program_rejected(rollback_fixture):
    evidence, service = rollback_fixture[:2]

    with pytest.raises(UpdateRollbackError):
        rehearse_update_rollback(
            evidence,
            service,
            service.program_root,
            confirmed=True,
        )

    assert not rollback_fixture[4]


def test_forged_production_rollback(
    rollback_fixture,
):
    result = rehearse(rollback_fixture)

    forged = replace(
        result,
        rollback_verified=True,
        runtime_reserved=True,
        production_authorized=True,
    )

    with pytest.raises(
        UpdateRollbackError,
        match="Production rollback capability unavailable",
    ):
        require_production_rollback(forged)


def test_invalid_backup_evidence(rollback_fixture):
    _, service, sandbox = rollback_fixture[:3]

    with pytest.raises(UpdateRollbackError):
        rehearse_update_rollback(
            None,
            service,
            sandbox,
            confirmed=True,
        )

    assert not rollback_fixture[4]
