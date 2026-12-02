"""Offline restoration tests with real build metadata."""

from types import SimpleNamespace

import pytest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes import builds
from app.services.build_engine.monitor import (
    BuildLogMonitor,
)
from app.services.build_engine.workspace_manager import (
    BuildWorkspaceManager,
)
from app.services.patch_manager.backup_storage import (
    store_backup,
)
from app.services.patch_manager.marker import (
    read_patch_marker,
)

from tests.test_patch_manager_build_preview import (
    simulate_patch,
    clean_reservations,
)


@pytest.fixture
def ready(tmp_path, monkeypatch):
    monitor = BuildLogMonitor(tmp_path / "logs")

    workspace_root = tmp_path / "workspaces"
    workspace_root.mkdir()

    backup_root = tmp_path / "backups"
    destination = backup_root / "patches"
    destination.mkdir(parents=True)

    monkeypatch.setattr(
        builds.config,
        "WORKSPACE_DIR",
        workspace_root,
    )

    monkeypatch.setattr(
        builds.config,
        "BACKUP_DIR",
        backup_root,
    )

    session = monitor.create_session(
        "Restore test",
        toolchain="native",
        source_id="test-oscam",
    )

    build_id = session["build_id"]

    workspace = workspace_root / build_id
    workspace.mkdir()

    original = workspace / "oscam.c"
    original.write_bytes(b"original\n")

    monitor.assign_workspace(
        build_id,
        str(workspace),
        source_sha256="c" * 64,
    )

    stored = store_backup(
        workspace,
        destination,
        source_id="test-oscam",
        revision="sha256-" + "c" * 64,
    )

    monitor.assign_patch_backup(
        build_id,
        stored.backup_id,
    )

    original.write_bytes(b"modified\n")

    monkeypatch.setattr(
        builds, "monitor", monitor
    )

    monkeypatch.setattr(
        builds,
        "coordinator",
        SimpleNamespace(
            workspaces=BuildWorkspaceManager(
                monitor
            )
        ),
    )

    app = FastAPI()
    app.include_router(builds.router)

    with TestClient(app) as client:
        yield SimpleNamespace(
            client=client,
            monitor=monitor,
            build_id=build_id,
            workspace=workspace,
            destination=destination,
            stored=stored,
            url=(
                f"/api/builds/{build_id}"
                "/patches/restore"
            ),
        )


def content(ready):
    return (
        ready.workspace / "oscam.c"
    ).read_bytes()


def test_preview_default(ready):
    response = ready.client.post(
        ready.url, json={}
    )

    assert response.status_code == 200
    result = response.json()

    assert result["successful"]
    assert not result["published"]
    assert not result["workspace_modified"]
    assert content(ready) == b"modified\n"


def test_restore_success(ready):
    response = ready.client.post(
        ready.url,
        json={"publish": True},
    )

    assert response.status_code == 200
    result = response.json()

    assert result["successful"]
    assert result["published"]
    assert result["workspace_modified"]
    assert result["mode"] == "restore"
    assert result["build_id"] == ready.build_id
    assert content(ready) == b"original\n"


def test_backup_identity_returned(ready):
    response = ready.client.post(
        ready.url, json={}
    )

    result = response.json()

    assert response.status_code == 200
    assert result["backup_id"] == ready.stored.backup_id
    assert result["source_id"] == "test-oscam"
    assert result["revision"] == "sha256-" + "c" * 64


def test_backup_preserved(ready):
    response = ready.client.post(
        ready.url,
        json={"publish": True},
    )

    assert response.status_code == 200

    assert (
        ready.stored.path
        / "workspace"
        / "oscam.c"
    ).read_bytes() == b"original\n"


def test_binding_preserved(ready):
    response = ready.client.post(
        ready.url,
        json={"publish": True},
    )

    assert response.status_code == 200

    session = ready.monitor.get_session(
        ready.build_id
    )

    assert session["patch_backup_id"] == (
        ready.stored.backup_id
    )


def test_repeated_restore(ready):
    for _ in range(2):
        response = ready.client.post(
            ready.url,
            json={"publish": True},
        )

        assert response.status_code == 200
        assert response.json()["successful"]

    assert content(ready) == b"original\n"


def test_corrupted_backup_rejected(ready):
    (
        ready.stored.path
        / "workspace"
        / "oscam.c"
    ).write_bytes(b"corrupted\n")

    response = ready.client.post(
        ready.url,
        json={"publish": True},
    )

    assert response.status_code == 422
    assert content(ready) == b"modified\n"


def test_missing_backup_rejected(ready):
    ready.stored.path.rename(
        ready.destination / "unavailable"
    )

    response = ready.client.post(
        ready.url,
        json={"publish": True},
    )

    assert response.status_code == 422
    assert content(ready) == b"modified\n"


def test_build_conflict(ready):
    assert builds._reserve_build_start(
        ready.build_id
    )

    response = ready.client.post(
        ready.url,
        json={"publish": True},
    )

    assert response.status_code == 409
    assert content(ready) == b"modified\n"


def test_patch_conflict(ready):
    assert builds._reserve_patch_operation(
        ready.build_id
    )

    response = ready.client.post(
        ready.url,
        json={"publish": True},
    )

    assert response.status_code == 409


def test_reservation_released(ready):
    response = ready.client.post(
        ready.url,
        json={"publish": True},
    )

    assert response.status_code == 200

    assert builds._reserve_build_start(
        ready.build_id
    )


def test_finished_session_rejected(ready):
    ready.monitor.finish(
        ready.build_id,
        success=True,
    )

    response = ready.client.post(
        ready.url,
        json={"publish": True},
    )

    assert response.status_code == 409
    assert content(ready) == b"modified\n"


def test_unknown_session(ready):
    response = ready.client.post(
        "/api/builds/"
        + "0" * 32
        + "/patches/restore",
        json={},
    )

    assert response.status_code == 404


@pytest.mark.parametrize(
    "payload",
    [
        {"backup_id": "a" * 64},
        {"backup_dir": "/tmp/external"},
        {"workspace": "/tmp/external"},
        {"source_id": "other-source"},
        {"revision": "other-revision"},
        {"publish": "true"},
        {"publish": 1},
        {"publish": None},
    ],
)
def test_invalid_options(ready, payload):
    response = ready.client.post(
        ready.url, json=payload
    )

    assert response.status_code == 422
    assert content(ready) == b"modified\n"


def test_wrong_source_rejected(ready, monkeypatch):
    original = ready.monitor.get_session

    def session(build_id):
        result = original(build_id)
        result["source_id"] = "different-source"
        return result

    monkeypatch.setattr(
        ready.monitor, "get_session", session
    )

    response = ready.client.post(
        ready.url,
        json={"publish": True},
    )

    assert response.status_code == 422
    assert content(ready) == b"modified\n"


def test_wrong_revision_rejected(ready, monkeypatch):
    original = ready.monitor.get_session

    def session(build_id):
        result = original(build_id)
        result["source_sha256"] = "d" * 64
        return result

    monkeypatch.setattr(
        ready.monitor, "get_session", session
    )

    response = ready.client.post(
        ready.url,
        json={"publish": True},
    )

    assert response.status_code == 422
    assert content(ready) == b"modified\n"


def test_unassigned_backup_rejected(
    ready, monkeypatch
):
    original = ready.monitor.get_session

    def session(build_id):
        result = original(build_id)
        result["patch_backup_id"] = None
        return result

    monkeypatch.setattr(
        ready.monitor, "get_session", session
    )

    response = ready.client.post(
        ready.url,
        json={"publish": True},
    )

    assert response.status_code == 422
    assert content(ready) == b"modified\n"


def test_external_workspace_rejected(
    ready, monkeypatch, tmp_path
):
    external = tmp_path / "external"
    external.mkdir()

    original = ready.monitor.get_session

    def session(build_id):
        result = original(build_id)
        result["workspace_path"] = str(external)
        return result

    monkeypatch.setattr(
        ready.monitor, "get_session", session
    )

    response = ready.client.post(
        ready.url,
        json={"publish": True},
    )

    assert response.status_code == 422
    assert list(external.iterdir()) == []
    assert content(ready) == b"modified\n"
