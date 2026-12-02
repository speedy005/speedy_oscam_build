import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.api.routes import builds
from app.services.build_engine.monitor import BuildLogMonitor
from app.services.build_engine.runner import BuildRunner
from app.services.build_engine.coordinator import BuildCoordinator
from app.services.build_engine.preflight import BuildPreflightResult


@pytest.fixture
def client(tmp_path, monkeypatch):
    test_monitor = BuildLogMonitor(tmp_path / "build-logs")
    test_coordinator = BuildCoordinator(test_monitor)
    monkeypatch.setattr(builds, "monitor", test_monitor)
    monkeypatch.setattr(builds, "coordinator", test_coordinator)
    monkeypatch.setattr(builds, "runner", test_coordinator.runner)
    return TestClient(app)


def test_create_build_session(client):
    response = client.post(
        "/api/builds",
        json={"name": "OSCam ARM", "toolchain": "arm"},
    )

    assert response.status_code == 201
    data = response.json()
    assert data["name"] == "OSCam ARM"
    assert data["toolchain"] == "arm"
    assert data["status"] == "running"
    assert data["build_id"]
    assert "log_file" not in data
    assert "metadata_file" not in data


def test_list_build_sessions(client):
    client.post("/api/builds", json={"name": "First"})
    client.post("/api/builds", json={"name": "Second"})

    response = client.get("/api/builds")

    assert response.status_code == 200
    assert len(response.json()) == 2
    assert {item["name"] for item in response.json()} == {"First", "Second"}
    assert all("log_file" not in item for item in response.json())


def test_get_build_details(client):
    created = client.post("/api/builds", json={"name": "Details"}).json()

    response = client.get(f"/api/builds/{created['build_id']}")

    assert response.status_code == 200
    assert response.json()["build_id"] == created["build_id"]
    assert "metadata_file" not in response.json()


def test_get_build_log(client):
    created = client.post("/api/builds", json={"name": "Log Test"}).json()

    response = client.get(f"/api/builds/{created['build_id']}/log")

    assert response.status_code == 200
    assert isinstance(response.text, str)


@pytest.mark.parametrize(
    "payload",
    [
        {"name": ""},
        {"name": "   "},
        {"name": "Valid", "unexpected": True},
    ],
)
def test_invalid_build_request_returns_422(client, payload):
    response = client.post("/api/builds", json=payload)

    assert response.status_code == 422


def test_unknown_build_returns_404(client):
    response = client.get("/api/builds/nonexistent")

    assert response.status_code == 404


def test_unknown_build_log_returns_404(client):
    response = client.get("/api/builds/nonexistent/log")

    assert response.status_code == 404


def test_cancel_session_without_process_returns_conflict(client):
    """A session without an executing process cannot be cancelled."""
    created = client.post(
        "/api/builds",
        json={"name": "Session without process"},
    ).json()

    response = client.post(f"/api/builds/{created['build_id']}/cancel")

    assert response.status_code == 409
    assert client.get(
        f"/api/builds/{created['build_id']}"
    ).json()["status"] == "running"


def test_cancel_unknown_build_returns_404(client):
    response = client.post("/api/builds/nonexistent/cancel")

    assert response.status_code == 404


def test_cancel_running_build_through_api(client, tmp_path):
    """The API must terminate a real running build process."""
    import sys
    import threading
    import time

    build = client.post(
        "/api/builds",
        json={"name": "API Cancellation Integration"},
    ).json()

    build_id = build["build_id"]
    result = {}

    def run_build():
        result["session"] = builds.runner.run(
            build_id,
            [
                sys.executable,
                "-u",
                "-c",
                "import time; print('READY', flush=True); time.sleep(30)",
            ],
            tmp_path,
        )

    worker = threading.Thread(target=run_build, daemon=True)
    worker.start()

    deadline = time.monotonic() + 5
    process = None

    while time.monotonic() < deadline:
        with builds.runner._lock:
            process = builds.runner._processes.get(build_id)

        if process is not None:
            break

        time.sleep(0.02)

    assert process is not None, "Build process did not start"

    response = client.post(f"/api/builds/{build_id}/cancel")

    assert response.status_code == 202
    assert response.json()["cancel_requested"] is True

    worker.join(timeout=5)

    assert not worker.is_alive(), "Build process was not terminated"
    assert result["session"]["status"] == "cancelled"
    assert build_id not in builds.runner._processes
    assert build_id not in builds.runner._starting
    assert build_id not in builds.runner._cancelled



def test_prepare_build_workspace_through_api(
    client, tmp_path, monkeypatch
):
    from app.core import config
    from app.services.build_engine import workspace_manager

    source = tmp_path / "source"
    source.mkdir()
    (source / "marker.txt").write_text(
        "API_WORKSPACE_TEST", encoding="utf-8"
    )

    workspace_root = tmp_path / "workspaces"
    workspace_root.mkdir()

    monkeypatch.setattr(config, "WORKSPACE_DIR", workspace_root)
    monkeypatch.setattr(
        builds,
        "resolve_build_source",
        lambda source_id: source,
    )
    monkeypatch.setattr(
        workspace_manager,
        "resolve_build_source",
        lambda source_id: source,
    )
    monkeypatch.setattr(
        builds.coordinator,
        "preflight",
        lambda build_id: BuildPreflightResult(
            ready=True,
            source_id="oscam-main",
            toolchain_id="test-toolchain",
            errors=(),
        ),
    )

    created = client.post(
        "/api/builds",
        json={
            "name": "API Workspace Test",
            "source_id": "oscam-main",
            "toolchain": "test-toolchain",
        },
    )

    assert created.status_code == 201
    build_id = created.json()["build_id"]

    response = client.post(f"/api/builds/{build_id}/prepare")

    assert response.status_code == 200
    assert "workspace_path" not in response.json()
    assert (
        workspace_root / build_id / "marker.txt"
    ).read_text(encoding="utf-8") == "API_WORKSPACE_TEST"


def test_prepare_unknown_build_returns_404(client):
    response = client.post("/api/builds/nonexistent/prepare")

    assert response.status_code == 404


def test_prepare_rejects_failed_preflight(client, monkeypatch):
    monkeypatch.setattr(
        builds.coordinator,
        "preflight",
        lambda build_id: BuildPreflightResult(
            ready=False,
            source_id="oscam-main",
            toolchain_id=None,
            errors=("Toolchain nicht bereit.",),
        ),
    )

    created = client.post(
        "/api/builds",
        json={"name": "Failed API Preflight"},
    ).json()

    response = client.post(
        f"/api/builds/{created['build_id']}/prepare"
    )

    assert response.status_code == 409
    assert "Toolchain nicht bereit" in response.json()["detail"]
    assert client.get(
        f"/api/builds/{created['build_id']}"
    ).json().get("workspace_path") is None
