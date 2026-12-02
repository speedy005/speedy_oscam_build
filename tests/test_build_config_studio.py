"""Offline integration tests for Configuration Studio."""

from types import SimpleNamespace

import pytest

from app.services.build_engine.config_editor import (
    ConfigEditorError,
)

from app.services.build_engine.config_studio import (
    inspect_configuration_studio,
    preview_configuration_studio,
)

from app.services.build_engine.config_compatibility import (
    REFERENCE_DEPENDENCIES,
)

from app.services.patch_manager.build_access import (
    PatchBuildAccessError,
)


BUILD_ID = "a" * 32

HEADER = (
    "#define WEBIF 1\n"
    "#define WEBIF_LIVELOG 1\n"
    "#define WEBIF_JQUERY 1\n"
    "#define WEBIF_WIKI 1\n"
    "#define WITH_COMPRESS_WEBIF 1\n"
    "//#define MODULE_STREAMRELAY 1\n"
    "//#define WITH_SIGNING 1\n"
    "//#define MODULE_CCCAM 1\n"
    "//#define MODULE_CCCSHARE 1\n"
    "//#define WITH_EMU 1\n"
)

SCRIPT = (
    'addons="WEBIF WEBIF_LIVELOG WEBIF_JQUERY '
    'WEBIF_WIKI WITH_COMPRESS_WEBIF WITH_SIGNING '
    'WITH_EMU"\n'
    'protocols="MODULE_STREAMRELAY MODULE_CCCAM '
    'MODULE_CCCSHARE"\n'
    'readers=""\n'
    'card_readers=""\n'
    'update_deps() {\n'
    + "\n".join(REFERENCE_DEPENDENCIES)
    + "\n}\n"
)


@pytest.fixture
def environment(tmp_path):
    root = tmp_path / BUILD_ID
    root.mkdir()

    (root / "config.h").write_text(HEADER)
    (root / "config.sh").write_text(SCRIPT)

    session = {
        "status": "running",
        "workspace_path": str(root),
    }

    reserved = set()

    def reserve(build_id):
        if build_id in reserved:
            return False

        reserved.add(build_id)
        return True

    def release(build_id):
        reserved.discard(build_id)

    return SimpleNamespace(
        root=root,
        session=session,
        reserved=reserved,
        access={
            "monitor": SimpleNamespace(
                get_session=lambda _: session,
            ),
            "workspaces": SimpleNamespace(
                validate_workspace=lambda _: root,
            ),
            "reserve": reserve,
            "release": release,
        },
    )


def inspect(env, **kwargs):
    return inspect_configuration_studio(
        BUILD_ID,
        **env.access,
        **kwargs,
    )


def preview(env, changes=None, **kwargs):
    current = inspect(env)["modules"]

    arguments = {
        "expected_sha256": current["sha256"],
        "expected_rules_sha256": current["rules_sha256"],
    }

    arguments.update(kwargs)

    return preview_configuration_studio(
        BUILD_ID,
        {} if changes is None else changes,
        **env.access,
        **arguments,
    )


def test_studio_inspection(environment):
    result = inspect(environment)

    assert result["successful"] is True
    assert result["mode"] == "inspect"
    assert result["build_id"] == BUILD_ID


def test_schema_version(environment):
    assert inspect(environment)["schema_version"] == 1


def test_modules_available(environment):
    result = inspect(environment)

    assert result["modules"]["editable_count"] == 10


def test_compatibility_available(environment):
    result = inspect(environment)

    assert result["compatibility"]["compatible"] is True


def test_libraries_available(environment):
    result = inspect(environment)

    assert "AES" in result["libraries"]["internal_libraries"]


def test_configured_flags(environment):
    result = inspect(
        environment,
        configured_flags=["USE_LIBUSB"],
    )

    assert "libusb-1.0" in (
        result["libraries"]["external_libraries"]
    )


def test_streamrelay_preview(environment):
    result = preview(
        environment,
        {"MODULE_STREAMRELAY": True},
    )

    assert result["successful"] is True
    assert result["preview"]["changed_count"] == 1
    assert result["library_changes"]["added"] == [
        "libdvbcsa",
    ]


def test_signing_preview(environment):
    result = preview(
        environment,
        {"WITH_SIGNING": True},
    )

    assert result["library_changes"]["added"] == [
        "libcrypto",
        "libssl",
    ]


def test_cccshare_dependency(environment):
    result = preview(
        environment,
        {"MODULE_CCCSHARE": True},
    )

    assert result["preview"]["changed_count"] == 2

    assert "#define MODULE_CCCAM 1" in (
        result["preview"]["content"]
    )


def test_webif_dependencies(environment):
    result = preview(
        environment,
        {"WEBIF": False},
    )

    candidate = result["preview"]["content"]

    for name in (
        "WEBIF",
        "WEBIF_LIVELOG",
        "WEBIF_JQUERY",
        "WEBIF_WIKI",
    ):
        assert f"//#define {name} 1" in candidate


def test_compression_dependency(environment):
    result = preview(
        environment,
        use_compress=True,
    )

    assert result["compression_requested"] is True

    assert "//#define WITH_COMPRESS_WEBIF 1" in (
        result["preview"]["content"]
    )


def test_compression_from_flags(environment):
    result = preview(
        environment,
        configured_flags=["USE_COMPRESS"],
    )

    assert result["compression_requested"] is True

    assert "//#define WITH_COMPRESS_WEBIF 1" in (
        result["preview"]["content"]
    )


def test_unchanged_libraries(environment):
    result = preview(
        environment,
        {"WITH_EMU": True},
        configured_flags=["USE_LIBUSB"],
    )

    assert result["library_changes"]["unchanged"] == [
        "libusb-1.0",
    ]


def test_removed_library(environment):
    header = HEADER.replace(
        "//#define MODULE_STREAMRELAY",
        "#define MODULE_STREAMRELAY",
    )

    (environment.root / "config.h").write_text(header)

    result = preview(
        environment,
        {"MODULE_STREAMRELAY": False},
    )

    assert result["library_changes"]["removed"] == [
        "libdvbcsa",
    ]


def test_explicit_library_flag_preserved(environment):
    result = preview(
        environment,
        {"MODULE_STREAMRELAY": False},
        configured_flags=["USE_LIBDVBCSA"],
    )

    assert result["library_changes"]["removed"] == []

    assert "libdvbcsa" in (
        result["candidate_libraries"]["external_libraries"]
    )


def test_no_changes(environment):
    result = preview(environment)

    assert result["preview"]["changed_count"] == 0
    assert result["library_changes"]["added"] == []
    assert result["library_changes"]["removed"] == []


def test_workspace_unchanged(environment):
    preview(
        environment,
        {"WITH_EMU": True},
    )

    assert (
        environment.root / "config.h"
    ).read_text() == HEADER

    assert (
        environment.root / "config.sh"
    ).read_text() == SCRIPT


def test_inspection_write_protected(environment):
    result = inspect(environment)

    assert result["write_supported"] is False
    assert result["workspace_modified"] is False
    assert result["rules_complete"] is False


def test_preview_write_protected(environment):
    result = preview(environment)

    assert result["write_supported"] is False
    assert result["workspace_modified"] is False
    assert result["rules_complete"] is False


@pytest.mark.parametrize("field", [
    "expected_sha256",
    "expected_rules_sha256",
])
def test_stale_checksums(environment, field):
    with pytest.raises(ConfigEditorError):
        preview(
            environment,
            **{field: "0" * 64},
        )

    assert not environment.reserved


@pytest.mark.parametrize("flags", [
    None,
    "USE_SSL",
    ["USE_SSL=1"],
])
def test_invalid_flags(environment, flags):
    with pytest.raises(ConfigEditorError):
        inspect(
            environment,
            configured_flags=flags,
        )

    assert not environment.reserved


@pytest.mark.parametrize("value", [
    1,
    "true",
    None,
])
def test_invalid_compression(environment, value):
    with pytest.raises(ConfigEditorError):
        preview(
            environment,
            use_compress=value,
        )


def test_busy_workspace(environment):
    environment.reserved.add(BUILD_ID)

    with pytest.raises(PatchBuildAccessError):
        inspect(environment)


def test_inactive_workspace(environment):
    environment.session["status"] = "completed"

    with pytest.raises(PatchBuildAccessError):
        inspect(environment)


def test_reservation_released(environment):
    inspect(environment)
    preview(environment)

    assert not environment.reserved


def test_unknown_dependency_detected(environment):
    source = SCRIPT.replace(
        "update_deps() {\n",
        "update_deps() {\n"
        "enabled WITH_EMU && enable_opt MODULE_CCCAM\n",
    )

    (environment.root / "config.sh").write_text(source)

    result = inspect(environment)

    assert result["compatibility"]["compatible"] is False
    assert result["write_supported"] is False


def test_no_toolchain_availability_claim(environment):
    result = preview(environment)

    libraries = result["candidate_libraries"]

    assert libraries["toolchain_verified"] is False
    assert libraries["library_availability_verified"] is False


def test_candidate_checksum_consistent(environment):
    result = preview(
        environment,
        {"WITH_EMU": True},
    )

    assert (
        result["preview"]["candidate_sha256"]
        == result["candidate_libraries"]["configuration_sha256"]
    )
