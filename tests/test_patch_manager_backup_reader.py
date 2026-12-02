"""Offline tests for persistent backup loading."""

import json
import os
import subprocess

import pytest

from app.services.patch_manager import backup_storage

from app.services.patch_manager.backup_storage import (
    store_backup,
)

from app.services.patch_manager.backup_reader import (
    load_backup,
)

from app.services.patch_manager.backup import (
    PatchBackupError,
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

    stored = store_backup(
        workspace,
        backups,
        source_id="oscam",
        revision="a" * 40,
    )

    return workspace, backups, stored


def load(environment, **kwargs):
    workspace, backups, stored = environment

    return load_backup(
        backups,
        stored.backup_id,
        **kwargs,
    )


def test_load_backup(environment):
    assert load(environment) == environment[2]


def test_expected_source(environment):
    assert load(
        environment,
        expected_source_id="oscam",
    ) == environment[2]


def test_expected_revision(environment):
    assert load(
        environment,
        expected_revision="a" * 40,
    ) == environment[2]


def test_wrong_source(environment):
    with pytest.raises(
        PatchBackupError,
        match="source mismatch",
    ):
        load(
            environment,
            expected_source_id="other",
        )


def test_wrong_revision(environment):
    with pytest.raises(
        PatchBackupError,
        match="revision mismatch",
    ):
        load(
            environment,
            expected_revision="b" * 40,
        )


@pytest.mark.parametrize("value", [
    None,
    "",
    "../backup",
    "/tmp/backup",
    "a" * 63,
    "a" * 65,
    "A" * 64,
    "z" * 64,
])
def test_invalid_backup_id(environment, value):
    with pytest.raises(PatchBackupError):
        load_backup(environment[1], value)


def test_missing_backup(environment):
    with pytest.raises(PatchTransactionError):
        load_backup(
            environment[1], "b" * 64
        )


def test_modified_source(environment):
    stored = environment[2]

    (stored.path / "workspace" / "oscam.c").write_bytes(
        b"modified\n"
    )

    with pytest.raises(PatchBackupError):
        load(environment)


def test_removed_source(environment):
    stored = environment[2]

    (stored.path / "workspace" / "config.h").unlink()

    with pytest.raises(PatchBackupError):
        load(environment)


def test_added_source(environment):
    stored = environment[2]

    (stored.path / "workspace" / "extra.c").write_bytes(
        b"extra\n"
    )

    with pytest.raises(PatchBackupError):
        load(environment)


def test_invalid_json(environment):
    metadata = environment[2].path / "backup.json"
    metadata.write_bytes(b"invalid")

    with pytest.raises(PatchBackupError):
        load(environment)


def test_duplicate_metadata_keys(environment):
    metadata = environment[2].path / "backup.json"

    metadata.write_text(
        '{"version": 1, "version": 1}',
        encoding="utf-8",
    )

    with pytest.raises(PatchBackupError):
        load(environment)


def test_missing_metadata(environment):
    (environment[2].path / "backup.json").unlink()

    with pytest.raises(PatchBackupError):
        load(environment)


@pytest.mark.parametrize("version", [
    0, 2, True, "1",
])
def test_unsupported_version(environment, version):
    metadata = environment[2].path / "backup.json"

    payload = json.loads(metadata.read_text())
    payload["version"] = version

    metadata.write_text(json.dumps(payload))

    with pytest.raises(PatchBackupError):
        load(environment)


def test_modified_identity(environment):
    metadata = environment[2].path / "backup.json"

    payload = json.loads(metadata.read_text())
    payload["identity"]["revision"] = "b" * 40

    metadata.write_text(json.dumps(payload))

    with pytest.raises(PatchBackupError):
        load(environment)


def test_metadata_symlink(environment):
    metadata = environment[2].path / "backup.json"

    outside = environment[0] / "outside.json"
    outside.write_bytes(metadata.read_bytes())

    metadata.unlink()
    metadata.symlink_to(outside)

    with pytest.raises(PatchBackupError):
        load(environment)


def test_metadata_hardlink(environment):
    metadata = environment[2].path / "backup.json"

    os.link(
        metadata,
        environment[0] / "outside.json",
    )

    with pytest.raises(PatchBackupError):
        load(environment)


def test_oversized_metadata(environment):
    metadata = environment[2].path / "backup.json"

    metadata.write_bytes(b"x" * 65537)

    with pytest.raises(PatchBackupError):
        load(environment)


def test_workspace_symlink(environment):
    tree = environment[2].path / "workspace"

    tree.rename(tree.with_name("old-workspace"))
    tree.symlink_to(
        environment[0],
        target_is_directory=True,
    )

    with pytest.raises(PatchTransactionError):
        load(environment)


def test_original_checkout_independent(environment):
    workspace, backups, stored = environment

    (workspace / "oscam.c").write_bytes(
        b"new revision\n"
    )

    assert load(environment) == stored


def test_loading_preserves_metadata(environment):
    metadata = environment[2].path / "backup.json"
    before = metadata.read_bytes()

    load(environment)

    assert metadata.read_bytes() == before
