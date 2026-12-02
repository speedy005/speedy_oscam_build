"""Offline HTTP integration tests for build patch previews."""

from types import SimpleNamespace

import pytest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes import builds

from tests.test_patch_manager_build_preview import (
    prepared,
    environment,
    clean_reservations,
    BUILD_ID,
    simulate_patch,
)


URL = f"/api/builds/{BUILD_ID}/patches/preview"


@pytest.fixture
def api(prepared, monkeypatch):
    (
        workspace,
        patch_dir,
        selected,
        monitor,
        workspaces,
    ) = prepared

    monkeypatch.setattr(
        builds.config, "PATCH_DIR", patch_dir
    )

    monkeypatch.setattr(
        builds, "monitor", monitor
    )

    monkeypatch.setattr(
        builds,
        "coordinator",
        SimpleNamespace(workspaces=workspaces),
    )

    monkeypatch.setattr(
        builds,
        "run_patch_process",
        simulate_patch,
    )

    app = FastAPI()
    app.include_router(builds.router)

    with TestClient(app) as client:
        yield client, prepared


def test_preview_success(api):
    client, prepared = api

    response = client.post(
        URL, json={"patches": prepared[2]}
    )

    assert response.status_code == 200

    result = response.json()

    assert result["successful"]
    assert result["build_id"] == BUILD_ID
    assert result["mode"] == "preview"
    assert result["applied"] == 2
    assert not result["published"]


def test_original_unchanged(api):
    client, prepared = api

    response = client.post(
        URL, json={"patches": prepared[2]}
    )

    assert response.status_code == 200

    assert (
        prepared[0] / "oscam.c"
    ).read_bytes() == b"original\n"

    assert not (
        prepared[0] / ".speedy-patched.json"
    ).exists()


def test_build_reservation_conflict(api):
    client, prepared = api

    assert builds._reserve_build_start(BUILD_ID)

    response = client.post(
        URL, json={"patches": prepared[2]}
    )

    assert response.status_code == 409


def test_patch_reservation_conflict(api):
    client, prepared = api

    assert builds._reserve_patch_operation(
        BUILD_ID
    )

    response = client.post(
        URL, json={"patches": prepared[2]}
    )

    assert response.status_code == 409


def test_unknown_build(api):
    client, prepared = api

    prepared[3].get_session.side_effect = KeyError(
        BUILD_ID
    )

    response = client.post(
        URL, json={"patches": prepared[2]}
    )

    assert response.status_code == 404
    assert builds._reserve_build_start(BUILD_ID)


def test_finished_build(api):
    client, prepared = api

    prepared[3].get_session.return_value[
        "status"
    ] = "success"

    response = client.post(
        URL, json={"patches": prepared[2]}
    )

    assert response.status_code == 409


def test_missing_workspace(api):
    client, prepared = api

    prepared[3].get_session.return_value[
        "workspace_path"
    ] = None

    response = client.post(
        URL, json={"patches": prepared[2]}
    )

    assert response.status_code == 409


def test_checksum_changed(api):
    client, prepared = api

    prepared[2][0]["sha256"] = "0" * 64

    response = client.post(
        URL, json={"patches": prepared[2]}
    )

    assert response.status_code == 422
    assert builds._reserve_build_start(BUILD_ID)


def test_incompatible_patch_order(api):
    client, prepared = api

    response = client.post(
        URL,
        json={
            "patches": list(
                reversed(prepared[2])
            )
        },
    )

    assert response.status_code == 200

    result = response.json()

    assert not result["successful"]
    assert not result["published"]


@pytest.mark.parametrize(
    "extra",
    [
        {"publish": True},
        {"workspace": "/tmp/external"},
        {"command": ["make"]},
        {"webif": "yes"},
        {"timeout_seconds": 0},
        {"timeout_seconds": -1},
        {"timeout_seconds": 121},
        {"timeout_seconds": "30"},
    ],
)
def test_invalid_options(api, extra):
    client, prepared = api

    response = client.post(
        URL,
        json={
            "patches": prepared[2],
            **extra,
        },
    )

    assert response.status_code == 422


def test_empty_selection(api):
    client, prepared = api

    response = client.post(
        URL, json={"patches": []}
    )

    assert response.status_code == 422


def test_invalid_build_id(api):
    client, prepared = api

    response = client.post(
        "/api/builds/invalid/patches/preview",
        json={"patches": prepared[2]},
    )

    assert response.status_code == 409


def test_timeout_forwarded(api, monkeypatch):
    client, prepared = api

    calls = []

    def runner(plan, dry_run, timeout):
        calls.append(timeout)

        return simulate_patch(
            plan, dry_run, timeout
        )

    monkeypatch.setattr(
        builds, "run_patch_process", runner
    )

    response = client.post(
        URL,
        json={
            "patches": prepared[2],
            "timeout_seconds": 15.0,
        },
    )

    assert response.status_code == 200
    assert response.json()["successful"]
    assert calls == [15.0] * 4


def test_reservation_held_during_api_preview(
    api, monkeypatch
):
    client, prepared = api

    def runner(plan, dry_run, timeout):
        assert not builds._reserve_build_start(
            BUILD_ID
        )

        return simulate_patch(
            plan, dry_run, timeout
        )

    monkeypatch.setattr(
        builds, "run_patch_process", runner
    )

    response = client.post(
        URL, json={"patches": prepared[2]}
    )

    assert response.status_code == 200
    assert response.json()["successful"]
    assert builds._reserve_build_start(BUILD_ID)


def test_repeat_api_preview(api):
    client, prepared = api

    for _ in range(2):
        response = client.post(
            URL, json={"patches": prepared[2]}
        )

        assert response.status_code == 200
        assert response.json()["successful"]
