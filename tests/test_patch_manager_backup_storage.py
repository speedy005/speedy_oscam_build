"""Offline tests for persistent backup storage."""

import json
import subprocess

import pytest

from app.services.patch_manager import backup_storage

from app.services.patch_manager.backup_storage import (
    store_backup,
)

from app.services.patch_manager.backup import (
    PatchBackupError,
    verify_backup,
)

from app.services.patch_manager.marker import (
    AppliedPatch,
    mark_patched,
)

from app.services.patch_manager.transaction import (
    PatchTransactionError,
)


@pytest.fixture(autouse=True)
def offline_operations(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("External process forbidden.")

    def simulated_publish(staging, destination):
        if destination.exists():
            raise FileExistsError(destination)

        staging.rename(destination)

    monkeypatch.setattr(
        subprocess, "run", forbidden
    )

    monkeypatch.setattr(
        subprocess, "Popen", forbidden
    )

    monkeypatch.setattr(
        backup_storage,
        "publish_checkout_exclusive",
        simulated_publish,
    )


@pytest.fixture
def environment(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    backups = tmp_path / "backups"
    backups.mkdir()

    (workspace / "oscam.c").write_bytes(
        b"original\n"
    )

    (workspace / "config.h").write_bytes(
        b"configuration\n"
    )

    modules = workspace / "modules"
    modules.mkdir()

    (modules / "module.c").write_bytes(
        b"module\n"
    )

    return workspace, backups


def create(environment):
    workspace, backups = environment

    return store_backup(
        workspace,
        backups,
        source_id="oscam",
        revision="a" * 40,
    )


def test_store_backup(environment):
    result = create(environment)

    assert result.path.is_dir()
    assert len(result.backup_id) == 64

    assert (
        result.path / "workspace" / "oscam.c"
    ).read_bytes() == b"original\n"


def test_backup_integrity(environment):
    result = create(environment)

    verify_backup(
        result.path / "workspace",
        result.identity,
    )


def test_backup_metadata(environment):
    result = create(environment)

    data = json.loads(
        (result.path / "backup.json").read_text()
    )

    assert data["version"] == 1
    assert data["backup_id"] == result.backup_id
    assert data["identity"]["source_id"] == "oscam"
    assert data["identity"]["revision"] == "a" * 40

    assert (
        data["identity"]["sha256"]
        == result.identity.sha256
    )


def test_independent_backup(environment):
    workspace, backups = environment

    result = create(environment)

    (workspace / "oscam.c").write_bytes(
        b"new revision\n"
    )

    verify_backup(
        result.path / "workspace",
        result.identity,
    )

    assert (
        result.path / "workspace" / "oscam.c"
    ).read_bytes() == b"original\n"


def test_duplicate_backup_rejected(environment):
    first = create(environment)

    with pytest.raises(PatchBackupError):
        create(environment)

    verify_backup(
        first.path / "workspace",
        first.identity,
    )


def test_different_revision(environment):
    workspace, backups = environment

    first = create(environment)

    second = store_backup(
        workspace,
        backups,
        source_id="oscam",
        revision="b" * 40,
    )

    assert first.backup_id != second.backup_id


def test_different_contents(environment):
    workspace, backups = environment

    first = create(environment)

    (workspace / "oscam.c").write_bytes(
        b"changed\n"
    )

    second = create(environment)

    assert first.backup_id != second.backup_id


def test_file_permissions(environment):
    workspace, backups = environment

    (workspace / "oscam.c").chmod(0o640)
    (workspace / "config.h").chmod(0o755)

    result = create(environment)
    tree = result.path / "workspace"

    assert (
        (tree / "oscam.c").stat().st_mode & 0o777
    ) == 0o640

    assert (
        (tree / "config.h").stat().st_mode & 0o777
    ) == 0o755


def test_directory_permissions(environment):
    workspace, backups = environment

    workspace.chmod(0o750)
    (workspace / "modules").chmod(0o700)

    result = create(environment)
    tree = result.path / "workspace"

    assert tree.stat().st_mode & 0o777 == 0o750

    assert (
        (tree / "modules").stat().st_mode & 0o777
    ) == 0o700


def test_nested_files(environment):
    result = create(environment)

    assert (
        result.path / "workspace"
        / "modules" / "module.c"
    ).read_bytes() == b"module\n"


def test_patched_workspace_rejected(environment):
    workspace, backups = environment

    mark_patched(
        workspace,
        (AppliedPatch("oscam-emu.patch", "a" * 64),),
    )

    with pytest.raises(PatchBackupError):
        create(environment)

    assert not list(backups.iterdir())


def test_symlink_rejected(environment):
    workspace, backups = environment

    (workspace / "link.c").symlink_to(
        workspace / "oscam.c"
    )

    with pytest.raises(PatchTransactionError):
        create(environment)


def test_overlapping_paths(environment):
    workspace, backups = environment

    with pytest.raises(PatchBackupError):
        store_backup(
            workspace,
            workspace,
            source_id="oscam",
            revision="a" * 40,
        )


def test_nested_backup_directory(environment):
    workspace, backups = environment

    nested = workspace / "backups"
    nested.mkdir()

    with pytest.raises(PatchBackupError):
        store_backup(
            workspace,
            nested,
            source_id="oscam",
            revision="a" * 40,
        )


def test_publication_failure(environment, monkeypatch):
    workspace, backups = environment

    def fail(*args):
        raise OSError("Simulated publication failure")

    monkeypatch.setattr(
        backup_storage,
        "publish_checkout_exclusive",
        fail,
    )

    with pytest.raises(PatchBackupError):
        create(environment)

    assert not list(backups.iterdir())

    assert (
        workspace / "oscam.c"
    ).read_bytes() == b"original\n"


def test_staging_cleanup(environment):
    workspace, backups = environment

    result = create(environment)

    assert list(backups.iterdir()) == [result.path]


def test_original_preserved(environment):
    workspace, backups = environment

    create(environment)

    assert (
        workspace / "oscam.c"
    ).read_bytes() == b"original\n"

    assert not (
        workspace / ".speedy-patched.json"
    ).exists()
