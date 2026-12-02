"""API tests for saved, passive QEMU diagnostics."""

import json
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.main import app
from app.api.routes import builds
from app.services.build_engine.monitor import BuildLogMonitor


client = TestClient(app)
BINARY_NAME = "oscam-test-vuplus4k_arm"


def _setup(tmp_path, *, published=True):
    monitor = BuildLogMonitor(tmp_path)

    session = monitor.create_session(
        "QEMU-API-Test",
        "vuplus4k_arm",
    )

    build_id = session["build_id"]

    if published:
        monitor.set_publication_status(build_id, "pending")
        monitor.finish(build_id, success=True)
        monitor.set_publication_status(
            build_id,
            "published",
            published_binary=BINARY_NAME,
        )

    return monitor, build_id


def _write_report(monitor, build_id, content):
    directory = monitor.log_dir / "qemu_diagnostics"
    directory.mkdir(parents=True, exist_ok=True)

    path = directory / f"{build_id}.json"
    path.write_text(content, encoding="utf-8")

    return path


def test_qemu_api_returns_report(tmp_path):
    monitor, build_id = _setup(tmp_path)

    report = {
        "build_id": build_id,
        "binary_name": BINARY_NAME,
        "toolchain_id": "vuplus4k_arm",
        "status": "ready_for_manual_review",
        "diagnostics": {
            "status": "ready_for_manual_review",
            "execution_allowed": False,
        },
    }

    _write_report(
        monitor,
        build_id,
        json.dumps(report),
    )

    with patch.object(builds, "monitor", monitor):
        response = client.get(
            f"/api/builds/{build_id}/qemu-diagnostics"
        )

    assert response.status_code == 200
    assert response.json() == report


def test_qemu_api_unknown_build(tmp_path):
    monitor = BuildLogMonitor(tmp_path)

    with patch.object(builds, "monitor", monitor):
        response = client.get(
            "/api/builds/00000000000000000000000000000000/"
            "qemu-diagnostics"
        )

    assert response.status_code == 404
    assert response.json()["detail"] == "Build not found."


def test_qemu_api_missing_report(tmp_path):
    monitor, build_id = _setup(tmp_path)

    with patch.object(builds, "monitor", monitor):
        response = client.get(
            f"/api/builds/{build_id}/qemu-diagnostics"
        )

    assert response.status_code == 404
    assert (
        response.json()["detail"]
        == "QEMU diagnostics not found."
    )


def test_qemu_api_invalid_json(tmp_path):
    monitor, build_id = _setup(tmp_path)

    _write_report(
        monitor,
        build_id,
        "{invalid-json",
    )

    with patch.object(builds, "monitor", monitor):
        response = client.get(
            f"/api/builds/{build_id}/qemu-diagnostics"
        )

    assert response.status_code == 500
    assert (
        response.json()["detail"]
        == "QEMU diagnostics could not be read."
    )


def test_qemu_api_unpublished_build(tmp_path):
    monitor, build_id = _setup(
        tmp_path,
        published=False,
    )

    report = {
        "build_id": build_id,
        "binary_name": BINARY_NAME,
        "status": "skip",
    }

    _write_report(
        monitor,
        build_id,
        json.dumps(report),
    )

    with patch.object(builds, "monitor", monitor):
        response = client.get(
            f"/api/builds/{build_id}/qemu-diagnostics"
        )

    assert response.status_code == 404
    assert (
        response.json()["detail"]
        == "QEMU diagnostics not found."
    )
