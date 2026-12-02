"""Offline HTTP tests for backed patch application."""

from unittest.mock import Mock

import pytest

from app.api.routes import builds

from app.services.patch_manager.marker import (
    read_patch_marker,
)
from app.services.patch_manager.application import (
    PatchProcessResult,
)
from app.services.patch_manager.backup import (
    PatchBackupError,
)
from app.services.patch_manager import backed_apply

from tests.test_patch_manager_preview_api import (
    api,
    prepared,
    environment,
    clean_reservations,
    BUILD_ID,
    simulate_patch,
)


URL = f"/api/builds/{BUILD_ID}/patches/apply"


@pytest.fixture
def ready(api, tmp_path, monkeypatch):
    client, prepared = api

    root = tmp_path / "backups"
    destination = root / "patches"
    destination.mkdir(parents=True)

    monkeypatch.setattr(
        builds.config, "BACKUP_DIR", root
    )

    prepared[3].get_session.return_value.update({
        "source_id": "test-oscam",
        "source_commit": "abcdef12",
        "source_commit_full": "abcdef12" + "a" * 32,
        "source_sha256": "b" * 64,
    })

    return client, prepared, destination


def test_apply_success(ready):
    client, prepared, destination = ready

    response = client.post(
        URL, json={"patches": prepared[2]}
    )

    assert response.status_code == 200

    result = response.json()

    assert result["successful"]
    assert result["published"]
    assert result["workspace_modified"]
    assert result["mode"] == "apply"
    assert result["build_id"] == BUILD_ID
    assert result["applied"] == 2

    assert (
        prepared[0] / "oscam.c"
    ).read_bytes() == b"icam\n"


def test_backup_returned(ready):
    client, prepared, destination = ready

    response = client.post(
        URL, json={"patches": prepared[2]}
    )

    assert response.status_code == 200

    backup = response.json()["backup"]

    assert len(backup["backup_id"]) == 64
    assert backup["source_id"] == "test-oscam"

    assert (
        destination
        / backup["backup_id"]
        / "workspace"
        / "oscam.c"
    ).read_bytes() == b"original\n"


def test_marker_created(ready):
    client, prepared, _ = ready

    response = client.post(
        URL, json={"patches": prepared[2]}
    )

    assert response.status_code == 200

    marker = read_patch_marker(prepared[0])

    assert marker.to_dict()["patches"] == (
        prepared[2]
    )


def test_build_conflict(ready):
    client, prepared, destination = ready

    assert builds._reserve_build_start(BUILD_ID)

    response = client.post(
        URL, json={"patches": prepared[2]}
    )

    assert response.status_code == 409
    assert list(destination.iterdir()) == []


def test_patch_conflict(ready):
    client, prepared, _ = ready

    assert builds._reserve_patch_operation(
        BUILD_ID
    )

    response = client.post(
        URL, json={"patches": prepared[2]}
    )

    assert response.status_code == 409


def test_unknown_build(ready):
    client, prepared, _ = ready

    prepared[3].get_session.side_effect = (
        KeyError(BUILD_ID)
    )

    response = client.post(
        URL, json={"patches": prepared[2]}
    )

    assert response.status_code == 404


def test_finished_build(ready):
    client, prepared, _ = ready

    prepared[3].get_session.return_value[
        "status"
    ] = "success"

    response = client.post(
        URL, json={"patches": prepared[2]}
    )

    assert response.status_code == 409


def test_missing_workspace(ready):
    client, prepared, _ = ready

    prepared[3].get_session.return_value[
        "workspace_path"
    ] = None

    response = client.post(
        URL, json={"patches": prepared[2]}
    )

    assert response.status_code == 409


def test_invalid_checksum(ready):
    client, prepared, destination = ready

    prepared[2][0]["sha256"] = "0" * 64

    response = client.post(
        URL, json={"patches": prepared[2]}
    )

    assert response.status_code == 422
    assert list(destination.iterdir()) == []


def test_backup_failure_blocks_patch(
    ready, monkeypatch
):
    client, prepared, _ = ready

    def fail(*args, **kwargs):
        raise PatchBackupError(
            "Simulated backup failure"
        )

    monkeypatch.setattr(
        backed_apply, "ensure_patch_backup", fail
    )

    runner = Mock()

    monkeypatch.setattr(
        builds, "run_patch_process", runner
    )

    response = client.post(
        URL, json={"patches": prepared[2]}
    )

    assert response.status_code == 422

    runner.assert_not_called()

    assert (
        prepared[0] / "oscam.c"
    ).read_bytes() == b"original\n"

    assert builds._reserve_build_start(BUILD_ID)


def test_patch_failure_rolls_back(
    ready, monkeypatch
):
    client, prepared, destination = ready

    def runner(plan, dry_run, timeout):
        if plan.name == "oscam-icam.patch":
            return PatchProcessResult(
                1, stderr=b"Simulated failure"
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

    result = response.json()

    assert not result["successful"]
    assert not result["published"]
    assert result["rolled_back"]

    assert (
        prepared[0] / "oscam.c"
    ).read_bytes() == b"original\n"

    assert (
        destination
        / result["backup"]["backup_id"]
        / "workspace"
        / "oscam.c"
    ).read_bytes() == b"original\n"

    assert builds._reserve_build_start(BUILD_ID)


def test_reservation_held(ready, monkeypatch):
    client, prepared, _ = ready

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


def test_second_application_rejected(ready):
    client, prepared, _ = ready

    first = client.post(
        URL, json={"patches": prepared[2]}
    )

    assert first.status_code == 200
    assert first.json()["successful"]

    second = client.post(
        URL, json={"patches": prepared[2]}
    )

    assert second.status_code == 422

    assert (
        prepared[0] / "oscam.c"
    ).read_bytes() == b"icam\n"


@pytest.mark.parametrize(
    "extra",
    [
        {"backup": False},
        {"skip_backup": True},
        {"backup_dir": "/tmp/external"},
        {"workspace": "/tmp/external"},
        {"publish": False},
        {"command": ["make"]},
        {"webif": "yes"},
        {"timeout_seconds": 121},
    ],
)
def test_invalid_options(ready, extra):
    client, prepared, destination = ready

    response = client.post(
        URL,
        json={
            "patches": prepared[2],
            **extra,
        },
    )

    assert response.status_code == 422
    assert list(destination.iterdir()) == []


def test_empty_selection(ready):
    client, _, destination = ready

    response = client.post(
        URL, json={"patches": []}
    )

    assert response.status_code == 422
    assert list(destination.iterdir()) == []


def test_preview_then_apply(ready):
    client, prepared, destination = ready

    preview_url = URL.rsplit(
        "/", 1
    )[0] + "/preview"

    payload = {"patches": prepared[2]}

    preview = client.post(
        preview_url, json=payload
    )

    assert preview.status_code == 200
    assert preview.json()["successful"]
    assert not preview.json()["published"]
    assert list(destination.iterdir()) == []

    applied = client.post(
        URL, json=payload
    )

    assert applied.status_code == 200
    assert applied.json()["successful"]
    assert applied.json()["published"]
