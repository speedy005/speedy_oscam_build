"""Tests for OSCam build command generation."""

import pytest

from app.services.build_engine.recipe import create_build_recipe


def test_vuplus4k_arm_recipe():
    command = create_build_recipe("vuplus4k_arm")

    assert command[:2] == ["make", "all"]
    assert "CROSS=arm-vuplus4k-linux-gnueabihf-" in command
    assert "CONF_DIR=/etc/tuxbox/config" in command
    assert "USE_LIBCRYPTO=1" in command
    assert any(
        argument.startswith("CROSS_DIR=")
        and argument.endswith("/toolchains/vuplus4k_arm/bin/")
        for argument in command
    )


def test_unknown_toolchain_rejected():
    with pytest.raises(ValueError, match="Unbekannte Toolchain"):
        create_build_recipe("nicht_vorhanden")


def test_recipe_does_not_require_installed_toolchain():
    command = create_build_recipe("vuplus4k_arm")

    assert command[0] == "make"
    assert "USE_LIBCRYPTO=1" in command
