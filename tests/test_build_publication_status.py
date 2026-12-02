from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from app.services.build_engine.coordinator import BuildCoordinator
from app.services.build_engine.monitor import BuildLogMonitor


@pytest.fixture(autouse=True)
def isolated_publication_environment(tmp_path, monkeypatch):
    from app.core import config

    workspaces = tmp_path / "workspaces"
    toolchains = tmp_path / "toolchains"
    profiles = tmp_path / "profiles"

    for directory in (workspaces, toolchains, profiles):
        directory.mkdir()

    monkeypatch.setattr(
        config, "WORKSPACE_DIR", workspaces
    )
    monkeypatch.setattr(
        config, "TOOLCHAIN_DIR", toolchains
    )
    monkeypatch.setattr(
        config, "PROFILE_DIR", profiles
    )
    monkeypatch.setattr(
        config, "BACKUP_DIR", tmp_path / "backups"
    )


def _assign_test_workspace(monitor, build_id):
    from app.core import config

    workspace = Path(config.WORKSPACE_DIR) / build_id
    workspace.mkdir()
    (workspace / "config.h").write_text("/* Synthetic OSCam test configuration */\n", encoding="utf-8")

    monitor.assign_workspace(
        build_id, str(workspace)
    )

    return workspace



BINARY_NAME = "oscam-2.26.11-11991@efe064ec-vuplus4k_arm"


@pytest.mark.parametrize(
    ("initial_status", "expected_status"),
    [
        ("running", "failed"),
        ("cancelled", "cancelled"),
        ("failed", "failed"),
        ("success", "success"),
    ],
)
def test_execution_exception_preserves_terminal_status(
    tmp_path, initial_status, expected_status
):
    monitor = BuildLogMonitor(tmp_path)
    coordinator = BuildCoordinator(monitor)

    session = monitor.create_session(
        "Simulierter Build",
        "vuplus4k_arm",
        source_id="test-source",
    )
    build_id = session["build_id"]
    _assign_test_workspace(monitor, build_id)

    def execute_then_raise(*args, **kwargs):
        assert (
            monitor.get_session(build_id)["publication_status"]
            == "pending"
        )

        if initial_status != "running":
            monitor.finish(
                build_id,
                success=initial_status == "success",
                cancelled=initial_status == "cancelled",
            )

        raise RuntimeError("Simulierter Ausführungsfehler")

    with (
        patch.object(
            coordinator,
            "preflight",
            return_value=MagicMock(ready=True),
        ),
        patch.object(
            coordinator,
            "execute",
            side_effect=execute_then_raise,
        ),
    ):
        with pytest.raises(
            RuntimeError,
            match="Simulierter Ausführungsfehler",
        ):
            coordinator.execute_and_publish(build_id, BINARY_NAME)

    result = monitor.get_session(build_id)

    assert result["status"] == expected_status
    assert result["publication_status"] == "failed"
    assert result["published_binary"] is None

    restored = BuildLogMonitor(tmp_path).get_session(build_id)

    assert restored["status"] == expected_status
    assert restored["publication_status"] == "failed"
    assert restored["published_binary"] is None


def test_successful_publication_is_persisted(tmp_path):
    monitor = BuildLogMonitor(tmp_path)
    coordinator = BuildCoordinator(monitor)

    session = monitor.create_session(
        "Erfolgreicher Build",
        "vuplus4k_arm",
        source_id="test-source",
    )
    build_id = session["build_id"]
    _assign_test_workspace(monitor, build_id)

    def execute_success(*args, **kwargs):
        monitor.finish(build_id, success=True)
        return monitor.get_session(build_id)

    with (
        patch.object(
            coordinator,
            "preflight",
            return_value=MagicMock(ready=True),
        ),
        patch.object(
            coordinator,
            "execute",
            side_effect=execute_success,
        ),
        patch(
            "app.services.build_engine.coordinator.publish_successful_build",
            return_value=Path(tmp_path) / BINARY_NAME,
        ),
    ):
        result = coordinator.execute_and_publish(build_id, BINARY_NAME)

    assert result["status"] == "success"
    assert result["publication_status"] == "published"
    assert result["published_binary"] == BINARY_NAME

    restored = BuildLogMonitor(tmp_path).get_session(build_id)

    assert restored["publication_status"] == "published"
    assert restored["published_binary"] == BINARY_NAME


def test_publication_error_preserves_successful_build(tmp_path):
    monitor = BuildLogMonitor(tmp_path)
    coordinator = BuildCoordinator(monitor)

    session = monitor.create_session(
        "Veröffentlichungsfehler",
        "vuplus4k_arm",
        source_id="test-source",
    )
    build_id = session["build_id"]
    _assign_test_workspace(monitor, build_id)

    def execute_success(*args, **kwargs):
        monitor.finish(build_id, success=True)
        return monitor.get_session(build_id)

    with (
        patch.object(
            coordinator,
            "preflight",
            return_value=MagicMock(ready=True),
        ),
        patch.object(
            coordinator,
            "execute",
            side_effect=execute_success,
        ),
        patch(
            "app.services.build_engine.coordinator.publish_successful_build",
            side_effect=FileExistsError("Datei existiert bereits"),
        ),
    ):
        with pytest.raises(FileExistsError):
            coordinator.execute_and_publish(build_id, BINARY_NAME)

    result = monitor.get_session(build_id)

    assert result["status"] == "success"
    assert result["publication_status"] == "failed"
    assert result["published_binary"] is None
