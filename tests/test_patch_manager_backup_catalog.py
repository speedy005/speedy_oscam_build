"""Offline tests for persistent patch backups."""

import pytest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes import patches
from app.services.patch_manager.backup_catalog import (
    list_patch_backups,
    inspect_patch_backup,
)
from app.services.patch_manager.backup_storage import (
    store_backup,
)
from app.services.patch_manager.backup import (
    PatchBackupError,
)


@pytest.fixture
def catalog(tmp_path, monkeypatch):
    root = tmp_path / "backups"
    destination = root / "patches"
    destination.mkdir(parents=True)

    workspace = tmp_path / "workspace"
    workspace.mkdir()

    (workspace / "oscam.c").write_bytes(
        b"original\n"
    )

    monkeypatch.setattr(
        patches.config, "BACKUP_DIR", root
    )

    app = FastAPI()
    app.include_router(patches.router)

    with TestClient(app) as client:
        yield destination, workspace, client


def create(catalog, revision="abcdef12"):
    return store_backup(
        catalog[1],
        catalog[0],
        source_id="test-oscam",
        revision=revision,
    )


def test_empty_catalog(catalog):
    assert list_patch_backups(catalog[0]) == {
        "count": 0,
        "valid_count": 0,
        "invalid_count": 0,
        "backups": [],
    }


def test_missing_directory(catalog):
    catalog[0].rmdir()
    assert list_patch_backups(catalog[0])["count"] == 0


def test_valid_backup(catalog):
    stored = create(catalog)
    result = list_patch_backups(catalog[0])
    entry = result["backups"][0]

    assert result["valid_count"] == 1
    assert entry["backup_id"] == stored.backup_id
    assert entry["source_id"] == "test-oscam"
    assert entry["revision"] == "abcdef12"
    assert entry["sha256"] == stored.identity.sha256
    assert entry["valid"]


def test_multiple_backups(catalog):
    create(catalog, "abcdef12")
    create(catalog, "abcdef13")
    result = list_patch_backups(catalog[0])
    assert result["count"] == 2
    assert result["valid_count"] == 2


def test_deterministic_order(catalog):
    create(catalog, "abcdef12")
    create(catalog, "abcdef13")
    ids = [
        entry["backup_id"]
        for entry in list_patch_backups(
            catalog[0]
        )["backups"]
    ]
    assert ids == sorted(ids)


def test_unrelated_files_ignored(catalog):
    (catalog[0] / "notes.txt").write_text("notes")
    (catalog[0] / ".temporary").mkdir()
    assert list_patch_backups(catalog[0])["count"] == 0


def test_corrupted_backup(catalog):
    stored = create(catalog)
    (
        stored.path / "workspace" / "oscam.c"
    ).write_bytes(b"corrupted\n")

    result = list_patch_backups(catalog[0])

    assert result["invalid_count"] == 1
    assert not result["backups"][0]["valid"]
    assert result["backups"][0]["error"]


def test_mixed_backups(catalog):
    create(catalog, "abcdef12")
    damaged = create(catalog, "abcdef13")
    (
        damaged.path / "workspace" / "oscam.c"
    ).unlink()

    result = list_patch_backups(catalog[0])

    assert result["valid_count"] == 1
    assert result["invalid_count"] == 1


def test_invalid_metadata(catalog):
    stored = create(catalog)
    (stored.path / "backup.json").write_text("{}")
    assert list_patch_backups(
        catalog[0]
    )["invalid_count"] == 1


def test_symlink_backup(catalog):
    stored = create(catalog)
    (catalog[0] / ("f" * 64)).symlink_to(
        stored.path, target_is_directory=True
    )

    result = list_patch_backups(catalog[0])

    assert result["valid_count"] == 1
    assert result["invalid_count"] == 1


def test_symlink_root(catalog, tmp_path):
    alias = tmp_path / "alias"
    alias.symlink_to(
        catalog[0], target_is_directory=True
    )

    with pytest.raises(PatchBackupError):
        list_patch_backups(alias)


def test_detail(catalog):
    stored = create(catalog)
    result = inspect_patch_backup(
        catalog[0], stored.backup_id
    )
    assert result["valid"]
    assert result["backup_id"] == stored.backup_id


def test_api_empty(catalog):
    response = catalog[2].get("/api/patches/backups")
    assert response.status_code == 200
    assert response.json()["count"] == 0


def test_api_list(catalog):
    create(catalog)
    response = catalog[2].get("/api/patches/backups")
    assert response.status_code == 200
    assert response.json()["valid_count"] == 1


def test_api_detail(catalog):
    stored = create(catalog)
    response = catalog[2].get(
        "/api/patches/backups/" + stored.backup_id
    )
    assert response.status_code == 200
    assert response.json()["valid"]


def test_api_unknown(catalog):
    response = catalog[2].get(
        "/api/patches/backups/" + "0" * 64
    )
    assert response.status_code == 404


@pytest.mark.parametrize(
    "backup_id", ["invalid", "a" * 63, "A" * 64]
)
def test_api_invalid_id(catalog, backup_id):
    response = catalog[2].get(
        "/api/patches/backups/" + backup_id
    )
    assert response.status_code == 400


def test_api_corrupted(catalog):
    stored = create(catalog)
    (
        stored.path / "workspace" / "oscam.c"
    ).write_bytes(b"corrupted\n")

    response = catalog[2].get(
        "/api/patches/backups/" + stored.backup_id
    )
    assert response.status_code == 422


def test_api_no_internal_paths(catalog):
    create(catalog)
    response = catalog[2].get("/api/patches/backups")
    assert response.status_code == 200
    entry = response.json()["backups"][0]
    assert "path" not in entry
    assert "workspace" not in entry


def test_read_only_catalog(catalog):
    stored = create(catalog)
    metadata = stored.path / "backup.json"
    original = metadata.read_bytes()

    list_patch_backups(catalog[0])
    list_patch_backups(catalog[0])

    assert metadata.read_bytes() == original
    assert (
        stored.path / "workspace" / "oscam.c"
    ).read_bytes() == b"original\n"
