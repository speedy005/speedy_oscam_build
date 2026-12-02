"""Validation tests for generated OSCam build recipes."""

from copy import deepcopy

import pytest

from app.services.build_engine import recipe


@pytest.fixture
def toolchain(monkeypatch):
    entry = {
        "id": "vuplus4k_arm",
        "compiler": "arm-vuplus4k-linux-gnueabihf-",
        "default_config_dir": "/etc/tuxbox/config",
        "default_use": "USE_LIBCRYPTO",
        "extra_use": "",
        "extra_cc": "",
        "extra_c": "",
        "extra_ld": "",
    }
    monkeypatch.setattr(
        recipe,
        "list_toolchains",
        lambda: [entry],
    )
    return entry


@pytest.mark.parametrize(
    "compiler",
    [
        "../compiler-",
        "arm prefix-",
        "arm/evil-",
        "arm;evil-",
        "",
    ],
)
def test_rejects_invalid_compiler_prefix(toolchain, compiler):
    toolchain["compiler"] = compiler

    with pytest.raises(ValueError, match="Compiler"):
        recipe.create_build_recipe("vuplus4k_arm")


@pytest.mark.parametrize(
    "config_dir",
    [
        "../etc/config",
        "/etc/../tmp/config",
        "relative/config",
    ],
)
def test_rejects_invalid_config_directory(toolchain, config_dir):
    toolchain["default_config_dir"] = config_dir

    with pytest.raises(ValueError, match="Konfigurationspfad"):
        recipe.create_build_recipe("vuplus4k_arm")


@pytest.mark.parametrize(
    "use_flag",
    [
        "USE_TEST;evil",
        "USE_TEST=1",
        "../USE_TEST",
    ],
)
def test_rejects_invalid_use_flags(toolchain, use_flag):
    toolchain["extra_use"] = use_flag

    with pytest.raises(ValueError, match="USE-Flag"):
        recipe.create_build_recipe("vuplus4k_arm")


def test_accepts_valid_additional_use_flag(toolchain):
    toolchain["extra_use"] = "USE_SSL"

    command = recipe.create_build_recipe("vuplus4k_arm")

    assert "USE_LIBCRYPTO=1" in command
    assert "USE_SSL=1" in command


@pytest.mark.parametrize(
    "toolchain_id",
    [
        "../vuplus4k_arm",
        "/tmp/vuplus4k_arm",
        "vuplus4k_arm/../andere",
        "vuplus4k_arm\\\\andere",
        "..",
        ".",
        "",
        "vuplus4k_arm;evil",
        "vuplus4k_arm mit leerzeichen",
        None,
    ],
)
def test_rejects_invalid_toolchain_id(toolchain_id, monkeypatch):
    def unexpected_catalog_access():
        raise AssertionError("Katalog darf nicht abgefragt werden.")

    monkeypatch.setattr(
        recipe,
        "list_toolchains",
        unexpected_catalog_access,
    )

    with pytest.raises(ValueError, match="Ungültige Toolchain-ID"):
        recipe.create_build_recipe(toolchain_id)


@pytest.mark.parametrize(
    "field",
    ["extra_cc", "extra_c", "extra_ld"],
)
@pytest.mark.parametrize(
    "value",
    [
        "$(shell touch /tmp/unsafe)",
        "${MAKEFLAGS}",
        "-O2\\nINJECTED=1",
        "-O2\\rINJECTED=1",
        "-O2\\tINJECTED=1",
        "-O2#comment",
        r"-O2\\unexpected",
    ],
)
def test_rejects_unsafe_build_flags(toolchain, field, value):
    toolchain[field] = value

    with pytest.raises(ValueError, match="Buildflags"):
        recipe.create_build_recipe("vuplus4k_arm")


def test_accepts_normal_build_flags(toolchain):
    toolchain["extra_cc"] = "-O2 -pipe"
    toolchain["extra_c"] = "-fPIC"
    toolchain["extra_ld"] = "-Wl,--gc-sections"

    command = recipe.create_build_recipe("vuplus4k_arm")

    assert "EXTRA_CC_OPTS=-O2 -pipe" in command
    assert "EXTRA_CFLAGS=-fPIC" in command
    assert "EXTRA_LDFLAGS=-Wl,--gc-sections" in command


def test_android_empty_library_assignments(toolchain):
    toolchain["extra_use"] = "LIB_RT= LIB_PTHREAD="

    command = recipe.create_build_recipe("vuplus4k_arm")

    assert "USE_LIBCRYPTO=1" in command
    assert "LIB_RT=" in command
    assert "LIB_PTHREAD=" in command


@pytest.mark.parametrize(
    "invalid_assignment",
    [
        "LIB_RT=evil",
        "LIB_PTHREAD=-lpthread",
        "CC=malicious",
        "MAKEFLAGS=--eval=evil",
        "LIB_UNKNOWN=",
    ],
)
def test_rejects_unapproved_make_assignments(
    toolchain, invalid_assignment
):
    toolchain["extra_use"] = invalid_assignment

    with pytest.raises(ValueError, match="USE-Flag"):
        recipe.create_build_recipe("vuplus4k_arm")


def test_real_android_10_recipe():
    command = recipe.create_build_recipe("android_10_arm")

    assert "CROSS=arm-linux-androideabi-" in command
    assert "LIB_RT=" in command
    assert "LIB_PTHREAD=" in command
    assert any(
        argument.startswith("EXTRA_CFLAGS=")
        and "-D__ANDROID_API__=29" in argument
        for argument in command
    )
