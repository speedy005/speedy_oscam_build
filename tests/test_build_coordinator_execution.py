"""Tests for controlled OSCam recipe execution."""

from unittest.mock import Mock
from pathlib import Path

import pytest

from app.services.build_engine.coordinator import BuildCoordinator


BUILD_ID = "a" * 32


@pytest.fixture(autouse=True)
def isolated_recovery_storage(tmp_path, monkeypatch):
    from app.core import config

    monkeypatch.setattr(
        config, "BACKUP_DIR", tmp_path / "backups"
    )
    monkeypatch.setattr(
        config, "WORKSPACE_DIR", tmp_path / "workspaces"
    )
    profiles = tmp_path / "profiles"
    profiles.mkdir()

    monkeypatch.setattr(
        config, "PROFILE_DIR", profiles
    )
    toolchains = tmp_path / "toolchains"
    toolchains.mkdir()
    monkeypatch.setattr(
        config, "TOOLCHAIN_DIR", toolchains
    )


def make_coordinator(*, status="running", workspace=True):
    from app.core import config

    if workspace is True:
        directory = Path(config.WORKSPACE_DIR) / BUILD_ID
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "config.h").write_text("/* Synthetic OSCam test configuration */\n", encoding="utf-8")
        workspace = str(directory)

    monitor = Mock()
    monitor.get_session.return_value = {
        "status": status,
        "toolchain": "vuplus4k_arm",
        "workspace_path": workspace,
    }
    coordinator = BuildCoordinator(monitor)
    coordinator.runner.run_managed = Mock(
        return_value={"status": "completed"}
    )
    coordinator.preflight = Mock(
        return_value=Mock(ready=True, errors=[])
    )
    return coordinator


def test_execute_recipe_passes_generated_command_to_runner():
    coordinator = make_coordinator()

    result = coordinator.execute_recipe(
        BUILD_ID, timeout_seconds=120
    )

    assert result == {"status": "completed"}

    coordinator.runner.run_managed.assert_called_once()
    args, kwargs = coordinator.runner.run_managed.call_args

    assert args[0] == BUILD_ID
    assert args[1][:2] == ["make", "all"]
    assert "CROSS=arm-vuplus4k-linux-gnueabihf-" in args[1]
    assert "USE_LIBCRYPTO=1" in args[1]
    assert kwargs == {"timeout_seconds": 120}


def test_execute_recipe_rejects_missing_workspace():
    coordinator = make_coordinator(workspace=None)

    with pytest.raises(ValueError, match="workspace"):
        coordinator.execute_recipe(BUILD_ID)

    coordinator.runner.run_managed.assert_not_called()


def test_execute_recipe_rejects_finished_session():
    coordinator = make_coordinator(status="completed")

    with pytest.raises(ValueError, match="not running"):
        coordinator.execute_recipe(BUILD_ID)

    coordinator.runner.run_managed.assert_not_called()


def test_execute_recipe_rejects_failed_preflight():
    coordinator = make_coordinator()
    coordinator.preflight.return_value = Mock(
        ready=False,
        errors=["Toolchain ist nicht bereit."],
    )

    with pytest.raises(ValueError, match="Build preflight failed"):
        coordinator.execute_recipe(BUILD_ID)

    coordinator.runner.run_managed.assert_not_called()
