"""Offline HTTP integration tests for Configuration Studio."""

import importlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from fastapi import FastAPI
from fastapi.testclient import TestClient


BUILD_ID = "a" * 32

HEADER = (
    "#define WEBIF 1\n"
    "//#define MODULE_STREAMRELAY 1\n"
    "//#define WITH_EMU 1\n"
)

SCRIPT = (
    'addons="WEBIF WITH_EMU"\n'
    'protocols="MODULE_STREAMRELAY"\n'
    'readers=""\n'
    'card_readers=""\n'
)

URL = f"/api/builds/{BUILD_ID}/configuration"


@pytest.fixture
def environment(tmp_path, monkeypatch):
    candidates = list(
        Path("app/api").rglob("builds.py")
    )

    assert len(candidates) == 1

    module_name = ".".join(
        candidates[0].with_suffix("").parts
    )

    routes = importlib.import_module(module_name)

    root = tmp_path / BUILD_ID
    root.mkdir()

    (root / "config.h").write_text(HEADER)
    (root / "config.sh").write_text(SCRIPT)

    session = {
        "status": "running",
        "workspace_path": str(root),
    }

    reserved = set()

    def get_session(build_id):
        if build_id != BUILD_ID:
            raise KeyError(build_id)

        return session

    def reserve(build_id):
        if build_id in reserved:
            return False

        reserved.add(build_id)
        return True

    def release(build_id):
        reserved.discard(build_id)

    access = {
        "monitor": SimpleNamespace(
            get_session=get_session,
        ),
        "workspaces": SimpleNamespace(
            validate_workspace=lambda _: root,
        ),
        "reserve": reserve,
        "release": release,
    }

    monkeypatch.setattr(
        routes,
        "_configuration_studio_access",
        lambda: access,
    )

    app = FastAPI()
    app.include_router(routes.router)

    with TestClient(app) as client:
        yield SimpleNamespace(
            client=client,
            root=root,
            session=session,
            reserved=reserved,
        )


def payload(env, **overrides):
    response = env.client.get(URL)
    assert response.status_code == 200

    modules = response.json()["modules"]

    data = {
        "changes": {"WITH_EMU": True},
        "expected_sha256": modules["sha256"],
        "expected_rules_sha256": modules["rules_sha256"],
    }

    data.update(overrides)

    return data


def preview(env, **overrides):
    return env.client.post(
        URL + "/preview",
        json=payload(env, **overrides),
    )


def test_inspect_configuration(environment):
    response = environment.client.get(URL)

    assert response.status_code == 200
    assert response.json()["successful"] is True


def test_module_count(environment):
    data = environment.client.get(URL).json()

    assert data["modules"]["editable_count"] == 3


def test_build_identity(environment):
    data = environment.client.get(URL).json()

    assert data["build_id"] == BUILD_ID


def test_inspection_read_only(environment):
    data = environment.client.get(URL).json()

    assert data["write_supported"] is False
    assert data["workspace_modified"] is False


def test_preview_configuration(environment):
    response = preview(environment)

    assert response.status_code == 200

    data = response.json()

    assert data["preview"]["changed_count"] == 1
    assert data["write_supported"] is False


def test_streamrelay_library(environment):
    response = preview(
        environment,
        changes={"MODULE_STREAMRELAY": True},
    )

    assert response.status_code == 200

    assert response.json()["library_changes"]["added"] == [
        "libdvbcsa",
    ]


def test_configured_flags(environment):
    response = preview(
        environment,
        configured_flags=["USE_SSL"],
    )

    assert response.status_code == 200

    libraries = response.json()["candidate_libraries"]

    assert "libssl" in libraries["external_libraries"]


def test_workspace_not_modified(environment):
    preview(environment)

    assert (
        environment.root / "config.h"
    ).read_text() == HEADER

    assert (
        environment.root / "config.sh"
    ).read_text() == SCRIPT


def test_unknown_build(environment):
    response = environment.client.get(
        "/api/builds/"
        + "b" * 32
        + "/configuration"
    )

    assert response.status_code == 404


def test_busy_workspace(environment):
    environment.reserved.add(BUILD_ID)

    response = environment.client.get(URL)

    assert response.status_code == 409


def test_inactive_workspace(environment):
    environment.session["status"] = "completed"

    response = environment.client.get(URL)

    assert response.status_code == 409


def test_unprepared_workspace(environment):
    environment.session["workspace_path"] = None

    response = environment.client.get(URL)

    assert response.status_code == 409


def test_missing_header(environment):
    (environment.root / "config.h").unlink()

    response = environment.client.get(URL)

    assert response.status_code == 422


def test_missing_script(environment):
    (environment.root / "config.sh").unlink()

    response = environment.client.get(URL)

    assert response.status_code == 422


@pytest.mark.parametrize("field", [
    "expected_sha256",
    "expected_rules_sha256",
])
def test_stale_checksum(environment, field):
    response = preview(
        environment,
        **{field: "0" * 64},
    )

    assert response.status_code == 422


@pytest.mark.parametrize("value", [
    "true",
    1,
    None,
    [],
])
def test_invalid_module_state(environment, value):
    response = preview(
        environment,
        changes={"WITH_EMU": value},
    )

    assert response.status_code == 422


def test_unknown_module(environment):
    response = preview(
        environment,
        changes={"UNKNOWN": True},
    )

    assert response.status_code == 422


def test_invalid_build_flag(environment):
    response = preview(
        environment,
        configured_flags=["USE_SSL=1"],
    )

    assert response.status_code == 422


def test_unknown_request_field(environment):
    response = preview(
        environment,
        unexpected=True,
    )

    assert response.status_code == 422


def test_publish_request_rejected(environment):
    response = preview(
        environment,
        publish=True,
    )

    assert response.status_code == 422


def test_rules_override_rejected(environment):
    response = preview(
        environment,
        rules_complete=True,
    )

    assert response.status_code == 422


def test_invalid_checksum_format(environment):
    response = preview(
        environment,
        expected_sha256="invalid",
    )

    assert response.status_code == 422


def test_too_many_changes(environment):
    response = preview(
        environment,
        changes={
            f"OPTION_{i}": True
            for i in range(513)
        },
    )

    assert response.status_code == 422


def test_too_many_flags(environment):
    response = preview(
        environment,
        configured_flags=["USE_SSL"] * 513,
    )

    assert response.status_code == 422


def test_invalid_compression(environment):
    response = preview(
        environment,
        use_compress="true",
    )

    assert response.status_code == 422


def test_reservation_released(environment):
    environment.client.get(URL)
    preview(environment)

    assert not environment.reserved


def test_reservation_released_after_failure(environment):
    preview(
        environment,
        changes={"UNKNOWN": True},
    )

    assert not environment.reserved


def test_apply_endpoint_rejects_incomplete_request(environment):
    response = environment.client.post(
        URL + "/apply",
        json={},
    )

    assert response.status_code == 422


def test_toolchain_availability_not_claimed(environment):
    data = environment.client.get(URL).json()

    assert data["libraries"]["toolchain_verified"] is False
    assert data["libraries"]["library_availability_verified"] is False
