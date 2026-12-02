"""Offline tests for Configuration Studio toolchain integration."""

from types import SimpleNamespace

import pytest

from app.services.build_engine import config_toolchain
from app.services.build_engine import config_studio

from app.services.build_engine.config_editor import (
    ConfigEditorError,
)

from app.services.build_engine.config_toolchain import (
    inspect_recipe_context,
)


COMMAND = [
    "make",
    "all",
    "CROSS=armv7a-vuplus4k-linux-gnueabihf-",
    "CROSS_DIR=/example/bin/",
    "USE_SSL=1",
    "USE_LIBUSB=1",
    "USE_PCSC=1",
    "EXTRA_CFLAGS=-O2 -mfpu=neon",
]

TOOLCHAIN = "example-arm"

HEADER = (
    "#define WEBIF 1\n"
    "//#define MODULE_STREAMRELAY 1\n"
)

SCRIPT = (
    'addons="WEBIF"\n'
    'protocols="MODULE_STREAMRELAY"\n'
    'readers=""\n'
    'card_readers=""\n'
)

BUILD_ID = "a" * 32


def test_toolchain_identity():
    result = inspect_recipe_context(TOOLCHAIN, COMMAND)

    assert result["toolchain_id"] == TOOLCHAIN


def test_configured_flags():
    result = inspect_recipe_context(TOOLCHAIN, COMMAND)

    assert result["configured_flags"] == [
        "USE_LIBUSB",
        "USE_PCSC",
        "USE_SSL",
    ]


def test_compiler_prefix():
    result = inspect_recipe_context(TOOLCHAIN, COMMAND)

    assert result["compiler_prefix"] == COMMAND[2][6:]


def test_target_architecture():
    target = inspect_recipe_context(
        TOOLCHAIN, COMMAND
    )["target"]

    assert target["machine"] == 40
    assert target["bits"] == 32
    assert target["endian"] == "little"
    assert target["flags"] == 0x400


def test_duplicate_flags():
    result = inspect_recipe_context(
        TOOLCHAIN,
        COMMAND + ["USE_SSL=1"],
    )

    assert result["configured_flags"].count("USE_SSL") == 1


def test_compression():
    result = inspect_recipe_context(
        TOOLCHAIN,
        COMMAND + ["USE_COMPRESS=1"],
    )

    assert result["compression_configured"] is True


def test_compression_not_configured():
    result = inspect_recipe_context(TOOLCHAIN, COMMAND)

    assert result["compression_configured"] is False


def test_recipe_checksum():
    result = inspect_recipe_context(TOOLCHAIN, COMMAND)

    assert len(result["recipe_sha256"]) == 64


def test_recipe_checksum_stable():
    assert (
        inspect_recipe_context(TOOLCHAIN, COMMAND)
        == inspect_recipe_context(TOOLCHAIN, list(COMMAND))
    )


def test_recipe_checksum_changes():
    before = inspect_recipe_context(TOOLCHAIN, COMMAND)

    after = inspect_recipe_context(
        TOOLCHAIN,
        COMMAND + ["USE_COMPRESS=1"],
    )

    assert before["recipe_sha256"] != after["recipe_sha256"]


def test_no_execution_claim():
    result = inspect_recipe_context(TOOLCHAIN, COMMAND)

    assert result["compiler_executed"] is False
    assert result["toolchain_verified"] is False
    assert result["library_availability_verified"] is False


@pytest.mark.parametrize("toolchain_id", [
    "",
    "../example",
    "/tmp/example",
    "example/arm",
    None,
    123,
])
def test_invalid_toolchain(toolchain_id):
    with pytest.raises(ConfigEditorError):
        inspect_recipe_context(toolchain_id, COMMAND)


@pytest.mark.parametrize("argument", [
    "USE_SSL=0",
    "USE_SSL=yes",
    "USE_SSL",
    "USE_SSL=1;command",
    "USE_invalid=1",
])
def test_invalid_use_argument(argument):
    with pytest.raises(ConfigEditorError):
        inspect_recipe_context(
            TOOLCHAIN,
            COMMAND + [argument],
        )


def test_duplicate_compiler_prefix():
    with pytest.raises(ConfigEditorError):
        inspect_recipe_context(
            TOOLCHAIN,
            COMMAND + ["CROSS=other-"],
        )


def test_missing_compiler_prefix():
    with pytest.raises(ConfigEditorError):
        inspect_recipe_context(
            TOOLCHAIN,
            ["make", "all"],
        )


def test_unknown_architecture():
    result = inspect_recipe_context(
        TOOLCHAIN,
        ["make", "all", "CROSS=unknown-"],
    )

    assert result["target"] is None


def test_existing_recipe_reused(monkeypatch):
    calls = []

    def recipe(toolchain_id):
        calls.append(toolchain_id)
        return COMMAND

    monkeypatch.setattr(
        config_toolchain,
        "create_build_recipe",
        recipe,
    )

    result = config_toolchain.inspect_toolchain_context(
        TOOLCHAIN
    )

    assert calls == [TOOLCHAIN]
    assert result["profile_resolved"] is True


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    root = tmp_path / BUILD_ID
    root.mkdir()

    (root / "config.h").write_text(HEADER)
    (root / "config.sh").write_text(SCRIPT)

    session = {
        "status": "running",
        "workspace_path": str(root),
        "toolchain": TOOLCHAIN,
    }

    monkeypatch.setattr(
        config_toolchain,
        "create_build_recipe",
        lambda _: COMMAND,
    )

    access = {
        "monitor": SimpleNamespace(
            get_session=lambda _: session,
        ),
        "workspaces": SimpleNamespace(
            validate_workspace=lambda _: root,
        ),
        "reserve": lambda _: True,
        "release": lambda _: None,
    }

    return SimpleNamespace(
        root=root,
        session=session,
        access=access,
    )


def inspect(workspace, **kwargs):
    return config_studio.inspect_configuration_studio(
        BUILD_ID,
        **kwargs,
        **workspace.access,
    )


def preview(workspace, **kwargs):
    data = inspect(workspace)

    return config_studio.preview_configuration_studio(
        BUILD_ID,
        {"MODULE_STREAMRELAY": True},
        expected_sha256=data["modules"]["sha256"],
        expected_rules_sha256=data["modules"]["rules_sha256"],
        **kwargs,
        **workspace.access,
    )


def test_automatic_toolchain(workspace):
    data = inspect(workspace)

    assert data["toolchain"]["toolchain_id"] == TOOLCHAIN


def test_automatic_libraries(workspace):
    libraries = inspect(workspace)["libraries"]

    assert libraries["external_libraries"] == [
        "libcrypto",
        "libpcsclite",
        "libssl",
        "libusb-1.0",
    ]


def test_automatic_preview_flags(workspace):
    result = preview(workspace)

    assert "USE_SSL" in (
        result["candidate_libraries"]["configured_flags"]
    )


def test_streamrelay_additional_library(workspace):
    result = preview(workspace)

    assert result["library_changes"]["added"] == [
        "libdvbcsa",
    ]


def test_additional_preview_flags(workspace):
    data = inspect(
        workspace,
        configured_flags=["USE_LIBDVBCSA"],
    )

    assert "USE_LIBDVBCSA" in (
        data["libraries"]["configured_flags"]
    )


def test_missing_toolchain(workspace):
    workspace.session.pop("toolchain")

    data = inspect(workspace)

    assert data["toolchain"]["profile_resolved"] is False


def test_invalid_additional_flags(workspace):
    with pytest.raises(ConfigEditorError):
        inspect(
            workspace,
            configured_flags=["USE_SSL=1"],
        )


def test_workspace_unchanged(workspace):
    inspect(workspace)
    preview(workspace)

    assert (
        workspace.root / "config.h"
    ).read_text() == HEADER

    assert (
        workspace.root / "config.sh"
    ).read_text() == SCRIPT


def test_write_protection(workspace):
    result = preview(workspace)

    assert result["write_supported"] is False
    assert result["workspace_modified"] is False


def test_toolchain_not_verified(workspace):
    result = inspect(workspace)

    assert result["toolchain"]["toolchain_verified"] is False
    assert result["libraries"]["toolchain_verified"] is False


def test_library_availability_not_verified(workspace):
    result = inspect(workspace)

    assert (
        result["libraries"]["library_availability_verified"]
        is False
    )
