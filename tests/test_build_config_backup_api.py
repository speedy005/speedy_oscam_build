"""Offline API tests for the Configuration Backup Center."""

import pytest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes import builds

from app.services.build_engine.config_editor import (
    ConfigEditorError,
)

from app.services.build_engine.config_atomic_writer import (
    ConfigurationRecoveryRequired,
)

from app.services.toolchain_manager.build_access import (
    ToolchainBuildAccessError,
)


BUILD_ID = "a" * 32
BACKUP_ID = "b" * 64

BASE = f"/api/builds/{BUILD_ID}/configuration/backups"
COMPARE = f"{BASE}/{BACKUP_ID}/compare"
RESTORE = f"{BASE}/{BACKUP_ID}/restore"

PAYLOAD = {
    "expected_sha256": "c" * 64,
    "expected_rules_sha256": "d" * 64,
    "expected_recipe_sha256": "e" * 64,
    "expected_candidate_sha256": "f" * 64,
}


@pytest.fixture
def environment(monkeypatch, tmp_path):
    app = FastAPI()
    app.include_router(builds.router)

    calls = []

    def catalog(root, build_id):
        calls.append(("catalog", root, build_id))

        return {
            "successful": True,
            "backups": [],
            "count": 0,
            "workspace_modified": False,
        }

    def compare(build_id, backup_id, **kwargs):
        calls.append(
            ("compare", build_id, backup_id, kwargs)
        )

        return {
            "successful": True,
            "backup_verified": True,
            "restore_supported": True,
            "workspace_modified": False,
        }

    def restore(build_id, backup_id, **kwargs):
        calls.append(
            ("restore", build_id, backup_id, kwargs)
        )

        return {
            "successful": True,
            "restored": True,
            "backup_verified": True,
            "workspace_modified": True,
        }

    monkeypatch.setattr(
        builds,
        "list_configuration_backups",
        catalog,
    )

    monkeypatch.setattr(
        builds,
        "compare_configuration_backup",
        compare,
    )

    monkeypatch.setattr(
        builds,
        "restore_configuration_backup",
        restore,
    )

    monkeypatch.setattr(
        builds.config,
        "BACKUP_DIR",
        tmp_path,
    )

    monkeypatch.setattr(
        builds,
        "_configuration_studio_access",
        lambda: {"monitor": "test-monitor"},
    )

    return TestClient(app), calls, tmp_path


def test_backup_catalog(environment):
    client, calls, root = environment

    response = client.get(BASE)

    assert response.status_code == 200
    assert response.json()["count"] == 0

    assert calls == [
        ("catalog", root / "configuration", BUILD_ID)
    ]


def test_backup_compare(environment):
    client, calls, root = environment

    response = client.get(COMPARE)

    assert response.status_code == 200
    assert response.json()["backup_verified"] is True

    assert calls[0][:3] == (
        "compare", BUILD_ID, BACKUP_ID
    )

    assert calls[0][3]["backup_dir"] == (
        root / "configuration"
    )


def test_backup_restore(environment):
    client, calls, root = environment

    response = client.post(RESTORE, json=PAYLOAD)

    assert response.status_code == 200
    assert response.json()["restored"] is True

    assert calls[0][:3] == (
        "restore", BUILD_ID, BACKUP_ID
    )

    assert calls[0][3]["backup_dir"] == (
        root / "configuration"
    )


def test_restore_revision_forwarded(environment):
    client, calls, _ = environment

    response = client.post(RESTORE, json=PAYLOAD)

    assert response.status_code == 200

    for key, value in PAYLOAD.items():
        assert calls[0][3][key] == value


@pytest.mark.parametrize("field", list(PAYLOAD))
def test_missing_revision(environment, field):
    client, calls, _ = environment

    payload = dict(PAYLOAD)
    payload.pop(field)

    assert client.post(
        RESTORE, json=payload
    ).status_code == 422

    assert calls == []


@pytest.mark.parametrize("value", [
    "",
    "a" * 63,
    "a" * 65,
    "G" * 64,
    None,
    123,
])
def test_invalid_revision(environment, value):
    client, calls, _ = environment

    payload = {
        **PAYLOAD,
        "expected_candidate_sha256": value,
    }

    assert client.post(
        RESTORE, json=payload
    ).status_code == 422

    assert calls == []


@pytest.mark.parametrize("field", [
    "backup_dir",
    "workspace_path",
    "content",
    "config_h",
    "config_sh",
    "changes",
    "restore_supported",
    "backup_verified",
    "use_compress",
])
def test_extra_fields_rejected(environment, field):
    client, calls, _ = environment

    payload = {**PAYLOAD, field: True}

    assert client.post(
        RESTORE, json=payload
    ).status_code == 422

    assert calls == []


def test_restore_requires_post(environment):
    client, calls, _ = environment

    assert client.get(RESTORE).status_code == 405
    assert calls == []


def test_catalog_is_read_only(environment):
    client, calls, _ = environment

    assert client.post(
        BASE, json={}
    ).status_code == 405

    assert calls == []


@pytest.mark.parametrize("error,status", [
    (KeyError("unknown"), 404),
    (FileNotFoundError("missing"), 404),
    (ConfigEditorError("invalid backup"), 422),
    (ToolchainBuildAccessError("busy"), 409),
    (OSError("storage error"), 503),
])
def test_restore_error_mapping(
    environment, monkeypatch, error, status
):
    client, _, _ = environment

    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(
        builds,
        "restore_configuration_backup",
        fail,
    )

    assert client.post(
        RESTORE, json=PAYLOAD
    ).status_code == status


def test_restore_recovery_required(
    environment, monkeypatch
):
    client, _, _ = environment

    safety_id = "1" * 64

    def fail(*args, **kwargs):
        raise ConfigurationRecoveryRequired(
            f"Recovery required. Backup ID: {safety_id}"
        )

    monkeypatch.setattr(
        builds,
        "restore_configuration_backup",
        fail,
    )

    response = client.post(RESTORE, json=PAYLOAD)

    assert response.status_code == 500

    detail = response.json()["detail"]

    assert detail["recovery_required"] is True
    assert detail["workspace_modified"] is True
    assert safety_id in detail["message"]

    assert detail["code"] == (
        "configuration_recovery_required"
    )


def test_missing_backup_compare(
    environment, monkeypatch
):
    client, _, _ = environment

    def fail(*args, **kwargs):
        raise FileNotFoundError("Missing backup")

    monkeypatch.setattr(
        builds,
        "compare_configuration_backup",
        fail,
    )

    assert client.get(COMPARE).status_code == 404


def test_catalog_storage_error(
    environment, monkeypatch
):
    client, _, _ = environment

    def fail(*args, **kwargs):
        raise OSError("Storage unavailable")

    monkeypatch.setattr(
        builds,
        "list_configuration_backups",
        fail,
    )

    assert client.get(BASE).status_code == 503
