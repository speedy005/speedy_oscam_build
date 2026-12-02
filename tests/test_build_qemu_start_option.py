"""Tests for optional passive QEMU diagnostics at build start."""

from unittest.mock import Mock

import pytest
from fastapi import BackgroundTasks
from fastapi.testclient import TestClient

from app.main import app
from app.api.routes import builds
from app.core import config


BUILD_ID = "b" * 32


@pytest.fixture
def prepared_build(monkeypatch, tmp_path):
    monkeypatch.setattr(
        config, "BACKUP_DIR", tmp_path / "backups"
    )

    monitor = Mock()
    monitor.get_session.return_value = {
        "build_id": BUILD_ID,
        "status": "running",
        "workspace_path": "/tmp/test-workspace",
    }

    coordinator = Mock()
    coordinator.preflight.return_value = Mock(
        ready=True,
        errors=[],
    )
    coordinator.binary_name.return_value = "oscam-test"
    coordinator.recipe.return_value = ["make"]

    monkeypatch.setattr(builds, "monitor", monitor)
    monkeypatch.setattr(builds, "coordinator", coordinator)

    with builds._start_lock:
        builds._pending_starts.clear()
        builds._pending_patch_operations.clear()

    yield monitor, coordinator

    with builds._start_lock:
        builds._pending_starts.clear()
        builds._pending_patch_operations.clear()


def test_enabled_option_is_forwarded(prepared_build):
    _, coordinator = prepared_build
    tasks = BackgroundTasks()

    response = builds.builds_start(
        BUILD_ID,
        tasks,
        qemu_diagnostics=True,
    )

    assert response["start_accepted"] is True
    assert len(tasks.tasks) == 1
    assert tasks.tasks[0].args == (
        BUILD_ID,
        "oscam-test",
        True,
    )

    tasks.tasks[0].func(*tasks.tasks[0].args)

    coordinator.execute_and_publish.assert_called_once_with(
        BUILD_ID,
        "oscam-test",
        qemu_diagnostics=True,
    )


def test_disabled_option_keeps_legacy_arguments(prepared_build):
    _, coordinator = prepared_build
    tasks = BackgroundTasks()

    builds.builds_start(
        BUILD_ID,
        tasks,
        qemu_diagnostics=False,
    )

    assert tasks.tasks[0].args == (
        BUILD_ID,
        "oscam-test",
    )

    tasks.tasks[0].func(*tasks.tasks[0].args)

    coordinator.execute_and_publish.assert_called_once_with(
        BUILD_ID,
        "oscam-test",
    )


def test_http_rejects_invalid_boolean(prepared_build):
    response = TestClient(app).post(
        f"/api/builds/{BUILD_ID}/start",
        params={"qemu_diagnostics": "not-a-boolean"},
    )

    assert response.status_code == 422


def test_http_enabled_option(prepared_build):
    _, coordinator = prepared_build

    response = TestClient(app).post(
        f"/api/builds/{BUILD_ID}/start",
        params={"qemu_diagnostics": "true"},
    )

    assert response.status_code == 202
    coordinator.execute_and_publish.assert_called_once_with(
        BUILD_ID,
        "oscam-test",
        qemu_diagnostics=True,
    )
