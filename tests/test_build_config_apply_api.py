"""Offline Configuration Apply API tests."""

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

URL = f"/api/builds/{BUILD_ID}/configuration/apply"

PAYLOAD = {
    "changes": {"MODULE_STREAMRELAY": True},
    "expected_sha256": "a" * 64,
    "expected_rules_sha256": "b" * 64,
    "expected_recipe_sha256": "c" * 64,
    "expected_candidate_sha256": "d" * 64,
    "use_compress": False,
}


@pytest.fixture
def environment(monkeypatch, tmp_path):
    app = FastAPI()
    app.include_router(builds.router)

    calls = []

    def apply(build_id, **kwargs):
        calls.append((build_id, kwargs))

        return {
            "successful": True,
            "published": True,
            "workspace_modified": True,
            "backup_verified": True,
        }

    monkeypatch.setattr(
        builds,
        "apply_configuration",
        apply,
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


def test_apply_success(environment):
    client, calls, _ = environment

    response = client.post(URL, json=PAYLOAD)

    assert response.status_code == 200
    assert response.json()["published"] is True
    assert response.json()["backup_verified"] is True
    assert len(calls) == 1


def test_server_controlled_backup_path(environment):
    client, calls, root = environment

    response = client.post(URL, json=PAYLOAD)

    assert response.status_code == 200
    assert calls[0][0] == BUILD_ID

    assert calls[0][1]["backup_dir"] == (
        root / "configuration"
    )


def test_all_revision_hashes_forwarded(environment):
    client, calls, _ = environment

    response = client.post(URL, json=PAYLOAD)

    assert response.status_code == 200

    for key, value in PAYLOAD.items():
        assert calls[0][1][key] == value


@pytest.mark.parametrize("field", [
    "expected_sha256",
    "expected_rules_sha256",
    "expected_recipe_sha256",
    "expected_candidate_sha256",
])
def test_missing_hash_rejected(environment, field):
    client, calls, _ = environment

    payload = dict(PAYLOAD)
    payload.pop(field)

    assert client.post(
        URL, json=payload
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
def test_invalid_hash_rejected(environment, value):
    client, calls, _ = environment

    payload = {
        **PAYLOAD,
        "expected_candidate_sha256": value,
    }

    assert client.post(
        URL, json=payload
    ).status_code == 422

    assert calls == []


@pytest.mark.parametrize("field", [
    "backup_dir",
    "content",
    "candidate",
    "rules_complete",
    "publication_authorized",
    "configured_flags",
    "workspace_path",
    "backup_verified",
])
def test_untrusted_extra_fields_rejected(
    environment, field
):
    client, calls, _ = environment

    payload = {**PAYLOAD, field: True}

    assert client.post(
        URL, json=payload
    ).status_code == 422

    assert calls == []


@pytest.mark.parametrize("value", [
    "true",
    1,
    None,
])
def test_non_boolean_module_state(environment, value):
    client, calls, _ = environment

    payload = {
        **PAYLOAD,
        "changes": {"MODULE_STREAMRELAY": value},
    }

    assert client.post(
        URL, json=payload
    ).status_code == 422

    assert calls == []


def test_invalid_compression(environment):
    client, calls, _ = environment

    payload = {**PAYLOAD, "use_compress": "true"}

    assert client.post(
        URL, json=payload
    ).status_code == 422

    assert calls == []


def test_too_many_changes(environment):
    client, calls, _ = environment

    payload = {
        **PAYLOAD,
        "changes": {
            f"OPTION_{index}": True
            for index in range(513)
        },
    }

    assert client.post(
        URL, json=payload
    ).status_code == 422

    assert calls == []


@pytest.mark.parametrize("error,status", [
    (KeyError("unknown"), 404),
    (ConfigEditorError("Stale revision"), 422),
    (ToolchainBuildAccessError("Busy"), 409),
    (FileNotFoundError("Missing"), 422),
    (OSError("Storage error"), 503),
])
def test_service_error_mapping(
    environment, monkeypatch, error, status
):
    client, _, _ = environment

    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(
        builds,
        "apply_configuration",
        fail,
    )

    assert client.post(
        URL, json=PAYLOAD
    ).status_code == status


def test_recovery_required(environment, monkeypatch):
    client, _, _ = environment

    backup_id = "e" * 64

    def fail(*args, **kwargs):
        raise ConfigurationRecoveryRequired(
            f"Recovery required. Backup ID: {backup_id}"
        )

    monkeypatch.setattr(
        builds,
        "apply_configuration",
        fail,
    )

    response = client.post(URL, json=PAYLOAD)

    assert response.status_code == 500

    detail = response.json()["detail"]

    assert detail["recovery_required"] is True
    assert detail["workspace_modified"] is True
    assert backup_id in detail["message"]

    assert detail["code"] == (
        "configuration_recovery_required"
    )
