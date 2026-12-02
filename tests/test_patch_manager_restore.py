"""Offline tests for transactional workspace restoration."""

import json
import subprocess

import pytest

from app.services.patch_manager import (
    backup_storage,
    restore,
)

from app.services.patch_manager.backup_storage import (
    store_backup,
)

from app.services.patch_manager.backup import (
    PatchBackupError,
    verify_backup,
)

from app.services.patch_manager.restore import (
    restore_workspace,
)

from app.services.patch_manager.marker import (
    AppliedPatch,
    MARKER_NAME,
    mark_patched,
)

from app.services.patch_manager.transaction import (
    PatchTransactionError,
)


@pytest.fixture(autouse=True)
def offline_operations(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Real operation forbidden.")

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
        restore, "exchange_workspaces", forbidden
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

    stored = store_backup(
        workspace,
        backups,
        source_id="oscam",
        revision="a" * 40,
    )

    (workspace / "oscam.c").write_bytes(
        b"patched\n"
    )

    mark_patched(
        workspace,
        (AppliedPatch("oscam-emu.patch", "b" * 64),),
    )

    return workspace, backups, stored


def run_restore(environment, **kwargs):
    workspace, backups, stored = environment

    options = {
        "expected_source_id": "oscam",
        "expected_revision": "a" * 40,
    }

    options.update(kwargs)

    return restore_workspace(
        workspace,
        backups,
        stored.backup_id,
        **options,
    )


def test_restore_simulation(environment):
    result = run_restore(environment)

    assert result.successful
    assert not result.published
    assert result.previously_patched


def test_simulation_preserves_workspace(environment):
    workspace = environment[0]

    run_restore(environment)

    assert (
        workspace / "oscam.c"
    ).read_bytes() == b"patched\n"

    assert (workspace / MARKER_NAME).exists()


def test_restore_publication(environment, monkeypatch):
    workspace, backups, stored = environment
    calls = []

    def simulated_exchange(original, staged):
        assert original == workspace

        verify_backup(
            staged,
            stored.identity,
        )

        assert not (staged / MARKER_NAME).exists()

        assert (
            staged / "oscam.c"
        ).read_bytes() == b"original\n"

        calls.append(staged)

    monkeypatch.setattr(
        restore,
        "exchange_workspaces",
        simulated_exchange,
    )

    result = run_restore(
        environment,
        publish=True,
    )

    assert result.successful
    assert result.published
    assert len(calls) == 1
    assert not calls[0].exists()


def test_wrong_source(environment):
    with pytest.raises(PatchBackupError):
        run_restore(
            environment,
            expected_source_id="other",
        )


def test_wrong_revision(environment):
    with pytest.raises(PatchBackupError):
        run_restore(
            environment,
            expected_revision="c" * 40,
        )


def test_corrupt_backup(environment):
    stored = environment[2]

    (stored.path / "workspace" / "oscam.c").write_bytes(
        b"corrupt\n"
    )

    with pytest.raises(PatchBackupError):
        run_restore(environment, publish=True)


def test_corrupt_metadata(environment):
    stored = environment[2]

    (stored.path / "backup.json").write_bytes(
        b"invalid"
    )

    with pytest.raises(PatchBackupError):
        run_restore(environment, publish=True)


def test_publication_failure(environment, monkeypatch):
    workspace = environment[0]

    def fail(*args):
        raise OSError("Simulated exchange failure")

    monkeypatch.setattr(
        restore,
        "exchange_workspaces",
        fail,
    )

    with pytest.raises(PatchBackupError):
        run_restore(environment, publish=True)

    assert (
        workspace / "oscam.c"
    ).read_bytes() == b"patched\n"

    assert (workspace / MARKER_NAME).exists()


def test_backup_preserved(environment):
    stored = environment[2]

    run_restore(environment)

    verify_backup(
        stored.path / "workspace",
        stored.identity,
    )


def test_staging_cleanup(environment):
    workspace = environment[0]

    run_restore(environment)

    assert not list(
        workspace.parent.glob(".patch-restore-*")
    )


def test_unpatched_workspace(environment):
    workspace = environment[0]

    (workspace / MARKER_NAME).unlink()

    result = run_restore(environment)

    assert result.successful
    assert not result.previously_patched


def test_corrupt_marker(environment):
    workspace = environment[0]

    (workspace / MARKER_NAME).write_bytes(
        b"invalid"
    )

    with pytest.raises(PatchTransactionError):
        run_restore(environment)


@pytest.mark.parametrize("value", [
    None, 1, "true",
])
def test_invalid_publish(environment, value):
    with pytest.raises(PatchBackupError):
        run_restore(
            environment,
            publish=value,
        )


@pytest.mark.parametrize("value", [
    None, "", " ",
])
def test_missing_revision(environment, value):
    with pytest.raises(PatchBackupError):
        run_restore(
            environment,
            expected_revision=value,
        )


@pytest.mark.parametrize("value", [
    None, "", " ",
])
def test_missing_source(environment, value):
    with pytest.raises(PatchBackupError):
        run_restore(
            environment,
            expected_source_id=value,
        )


def test_overlapping_paths(environment):
    workspace, backups, stored = environment

    with pytest.raises(PatchBackupError):
        restore_workspace(
            workspace,
            workspace,
            stored.backup_id,
            expected_source_id="oscam",
            expected_revision="a" * 40,
        )


def test_json_report(environment):
    result = run_restore(environment)
    data = result.to_dict()

    assert json.loads(json.dumps(data)) == data
    assert data["successful"] is True
    assert data["published"] is False
    assert data["previously_patched"] is True


def test_workspace_changed_during_restore(
    environment, monkeypatch
):
    workspace = environment[0]
    original_load = restore.load_backup

    def modified_load(*args, **kwargs):
        result = original_load(*args, **kwargs)

        (workspace / "oscam.c").write_bytes(
            b"external modification\n"
        )

        return result

    monkeypatch.setattr(
        restore,
        "load_backup",
        modified_load,
    )

    with pytest.raises(PatchTransactionError):
        run_restore(environment, publish=True)
