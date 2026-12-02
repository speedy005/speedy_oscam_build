from fastapi.testclient import TestClient

from app.main import app
from app.api.routes import builds
from app.services.build_engine.preflight import BuildPreflightResult


def test_preflight_endpoint_ready(monkeypatch):
    def fake_preflight(source_id, toolchain_id):
        assert source_id == "oscam-main"
        assert toolchain_id == "tc-test"
        return BuildPreflightResult(
            ready=True,
            source_id=source_id,
            toolchain_id=toolchain_id,
            errors=(),
        )

    monkeypatch.setattr(builds, "check_build_preflight", fake_preflight)

    response = TestClient(app).post(
        "/api/builds/preflight",
        json={
            "name": "Preflight-Test",
            "source_id": "oscam-main",
            "toolchain": "tc-test",
        },
    )

    assert response.status_code == 200
    assert response.json() == {
        "ready": True,
        "source_id": "oscam-main",
        "toolchain_id": "tc-test",
        "errors": [],
    }


def test_preflight_endpoint_reports_errors(monkeypatch):
    monkeypatch.setattr(
        builds,
        "check_build_preflight",
        lambda source_id, toolchain_id: BuildPreflightResult(
            ready=False,
            source_id=source_id,
            toolchain_id=toolchain_id,
            errors=("Keine Toolchain ausgewählt.",),
        ),
    )

    response = TestClient(app).post(
        "/api/builds/preflight",
        json={"name": "Preflight-Test", "source_id": "oscam-main"},
    )

    assert response.status_code == 200
    assert response.json()["ready"] is False
    assert response.json()["errors"] == ["Keine Toolchain ausgewählt."]


def test_preflight_endpoint_validates_request():
    response = TestClient(app).post(
        "/api/builds/preflight",
        json={"name": "", "source_id": "oscam-main"},
    )

    assert response.status_code == 422
