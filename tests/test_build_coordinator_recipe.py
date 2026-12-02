"""Tests for BuildCoordinator recipe generation."""

from unittest.mock import Mock

import pytest

from app.services.build_engine.coordinator import BuildCoordinator


def test_recipe_for_running_vuplus4k_arm_build():
    monitor = Mock()
    monitor.get_session.return_value = {
        "status": "running",
        "toolchain": "vuplus4k_arm",
    }

    coordinator = BuildCoordinator(monitor)
    command = coordinator.recipe("test-build")

    assert command[:2] == ["make", "all"]
    assert "CROSS=arm-vuplus4k-linux-gnueabihf-" in command
    assert "CONF_DIR=/etc/tuxbox/config" in command
    assert "USE_LIBCRYPTO=1" in command
    monitor.get_session.assert_called_once_with("test-build")


def test_recipe_rejects_finished_build():
    monitor = Mock()
    monitor.get_session.return_value = {
        "status": "completed",
        "toolchain": "vuplus4k_arm",
    }

    coordinator = BuildCoordinator(monitor)

    with pytest.raises(ValueError, match="not running"):
        coordinator.recipe("test-build")


def test_recipe_rejects_unknown_toolchain():
    monitor = Mock()
    monitor.get_session.return_value = {
        "status": "running",
        "toolchain": "nicht_vorhanden",
    }

    coordinator = BuildCoordinator(monitor)

    with pytest.raises(ValueError, match="Unbekannte Toolchain"):
        coordinator.recipe("test-build")
