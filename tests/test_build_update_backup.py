"""Update safety backup regression tests."""

from dataclasses import replace
from pathlib import Path

import pytest

from installer.backup_catalog import BackupCatalogEntry
from installer.backup_restore_service import BackupRestoreService
from updater.update_preflight import (
    UpdatePreflight,
    PRODUCTION_BLOCKERS,
    require_update_authorization,
    UpdatePreflightError,
)
from updater.update_backup import (
    UpdateBackupError,
    prepare_update_backup,
    verify_update_backup,
)


@pytest.fixture
def backup_fixture(tmp_path, monkeypatch):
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
        created_at="2026-11-28T12:00:00+00:00",
        reason="before_update",
        sha256="a" * 64,
        manifest_sha256="b" * 64,
        size=1024,
    )

    calls = []

    def create(self, *, reason, progress=None):
        calls.append(("create", reason, progress))
        return entry

    def verify(self, backup_id):
        calls.append(("verify", backup_id))
        return entry

    monkeypatch.setattr(
        BackupRestoreService, "create", create
    )

    monkeypatch.setattr(
        BackupRestoreService, "verify", verify
    )

    return preflight, service, entry, calls


def prepare(backup_fixture, **kwargs):
    preflight, service, _, _ = backup_fixture

    return prepare_update_backup(
        preflight,
        service,
        confirmed=True,
        **kwargs,
    )


def test_success(backup_fixture):
    preflight, service, entry, calls = backup_fixture
    result = prepare(backup_fixture)

    assert result.backup == entry
    assert result.preflight == preflight
    assert result.backup_created is True
    assert result.backup_verified is True
    assert result.runtime_reserved is False
    assert result.rollback_verified is False
    assert result.update_authorized is False
    assert result.update_performed is False
    assert result.production_authorized is False

    assert calls == [
        ("create", "before_update", None),
        ("verify", entry.backup_id),
    ]

    with pytest.raises(UpdatePreflightError):
        require_update_authorization(preflight)


def test_progress_forwarded(backup_fixture):
    def progress(*args):
        pass

    prepare(backup_fixture, progress=progress)

    assert backup_fixture[3][0] == (
        "create", "before_update", progress
    )


@pytest.mark.parametrize(
    "confirmed", [False, None, 1, "yes"]
)
def test_confirmation_required(backup_fixture, confirmed):
    preflight, service, _, calls = backup_fixture

    with pytest.raises(UpdateBackupError):
        prepare_update_backup(
            preflight,
            service,
            confirmed=confirmed,
        )

    assert not calls


@pytest.mark.parametrize(
    "field,value",
    [
        ("status", "blocked"),
        ("reason", "invalid"),
        ("update_candidate", False),
        ("manifest_binding_verified", False),
        ("expected_files_verified", False),
        ("program_inventory_verified", False),
        ("static_preflight_verified", False),
        ("blockers", ()),
        ("update_authorized", True),
        ("update_performed", True),
        ("production_authorized", True),
        ("runtime_reserved", True),
        ("backup_verified", True),
    ],
)
def test_invalid_preflight(backup_fixture, field, value):
    preflight, service, _, calls = backup_fixture

    with pytest.raises(UpdateBackupError):
        prepare_update_backup(
            replace(preflight, **{field: value}),
            service,
            confirmed=True,
        )

    assert not calls


@pytest.mark.parametrize(
    "field,value",
    [
        ("status", "invalid"),
        ("reason", "manual"),
        ("reason", "before_restore"),
        ("size", 0),
        ("size", True),
        ("sha256", "invalid"),
        ("manifest_sha256", "A" * 64),
        ("backup_id", "../unsafe"),
        ("error", "damaged"),
        ("directory", Path("/invalid")),
    ],
)
def test_invalid_backup(backup_fixture, monkeypatch, field, value):
    entry = replace(backup_fixture[2], **{field: value})

    monkeypatch.setattr(
        BackupRestoreService,
        "create",
        lambda *args, **kwargs: entry,
    )

    with pytest.raises(UpdateBackupError):
        prepare(backup_fixture)


def test_creation_failure(backup_fixture, monkeypatch):
    def fail(*args, **kwargs):
        raise OSError("Backup failed")

    monkeypatch.setattr(
        BackupRestoreService, "create", fail
    )

    with pytest.raises(UpdateBackupError):
        prepare(backup_fixture)


def test_verification_failure(backup_fixture, monkeypatch):
    def fail(*args, **kwargs):
        raise ValueError("Damaged archive")

    monkeypatch.setattr(
        BackupRestoreService, "verify", fail
    )

    with pytest.raises(UpdateBackupError):
        prepare(backup_fixture)


def test_changed_backup(backup_fixture, monkeypatch):
    changed = replace(backup_fixture[2], sha256="c" * 64)

    monkeypatch.setattr(
        BackupRestoreService,
        "verify",
        lambda *args: changed,
    )

    with pytest.raises(UpdateBackupError):
        prepare(backup_fixture)


def test_reverify(backup_fixture):
    evidence = prepare(backup_fixture)

    assert verify_update_backup(
        evidence, backup_fixture[1]
    ) == backup_fixture[2]


def test_reverify_changed(backup_fixture, monkeypatch):
    evidence = prepare(backup_fixture)

    monkeypatch.setattr(
        BackupRestoreService,
        "verify",
        lambda *args: replace(backup_fixture[2], size=2048),
    )

    with pytest.raises(UpdateBackupError):
        verify_update_backup(evidence, backup_fixture[1])


def test_program_root_mismatch(backup_fixture):
    preflight, service, _, calls = backup_fixture

    with pytest.raises(UpdateBackupError):
        prepare_update_backup(
            preflight,
            replace(
                service,
                program_root=service.runtime_root,
            ),
            confirmed=True,
        )

    assert not calls


def test_overlapping_roots(backup_fixture):
    preflight, service, _, calls = backup_fixture

    with pytest.raises(UpdateBackupError):
        prepare_update_backup(
            preflight,
            replace(
                service,
                archive_root=service.runtime_root,
            ),
            confirmed=True,
        )

    assert not calls


def test_invalid_progress(backup_fixture):
    with pytest.raises(UpdateBackupError):
        prepare(backup_fixture, progress="invalid")

    assert not backup_fixture[3]


@pytest.mark.parametrize(
    "field,value",
    [
        ("backup_verified", False),
        ("backup_created", False),
        ("update_authorized", True),
        ("production_authorized", True),
        ("rollback_verified", True),
        ("runtime_reserved", True),
        ("archive_root", Path("/invalid")),
    ],
)
def test_invalid_evidence(backup_fixture, field, value):
    evidence = replace(
        prepare(backup_fixture), **{field: value}
    )

    with pytest.raises(UpdateBackupError):
        verify_update_backup(evidence, backup_fixture[1])
