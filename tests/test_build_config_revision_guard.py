"""Offline revision protection tests."""

import pytest

from app.services.build_engine.config_editor import (
    ConfigEditorError,
)

from app.services.build_engine.config_revision_guard import (
    configuration_revision,
    verify_configuration_revision,
    validate_checksum,
)


@pytest.fixture
def modules():
    return {
        "sha256": "a" * 64,
        "rules_sha256": "b" * 64,
    }


@pytest.fixture
def toolchain():
    return {
        "profile_resolved": True,
        "recipe_sha256": "c" * 64,
    }


def test_revision_created(modules, toolchain):
    assert configuration_revision(
        modules, toolchain
    ) == {
        "config_sha256": "a" * 64,
        "rules_sha256": "b" * 64,
        "recipe_sha256": "c" * 64,
    }


def test_matching_revision(modules, toolchain):
    expected = configuration_revision(
        modules, toolchain
    )

    result = verify_configuration_revision(
        expected, modules, toolchain
    )

    assert result["revision_verified"] is True
    assert result["revision"] == expected


def test_configuration_changed(modules, toolchain):
    expected = configuration_revision(
        modules, toolchain
    )

    modules["sha256"] = "d" * 64

    with pytest.raises(
        ConfigEditorError,
        match="Configuration changed",
    ):
        verify_configuration_revision(
            expected, modules, toolchain
        )


def test_rules_changed(modules, toolchain):
    expected = configuration_revision(
        modules, toolchain
    )

    modules["rules_sha256"] = "d" * 64

    with pytest.raises(
        ConfigEditorError,
        match="Configuration rules changed",
    ):
        verify_configuration_revision(
            expected, modules, toolchain
        )


def test_recipe_changed(modules, toolchain):
    expected = configuration_revision(
        modules, toolchain
    )

    toolchain["recipe_sha256"] = "d" * 64

    with pytest.raises(
        ConfigEditorError,
        match="Build recipe changed",
    ):
        verify_configuration_revision(
            expected, modules, toolchain
        )


@pytest.mark.parametrize("key", [
    "config_sha256",
    "rules_sha256",
    "recipe_sha256",
])
def test_missing_checksum(modules, toolchain, key):
    expected = configuration_revision(
        modules, toolchain
    )

    expected.pop(key)

    with pytest.raises(ConfigEditorError):
        verify_configuration_revision(
            expected, modules, toolchain
        )


def test_unknown_revision_field(modules, toolchain):
    expected = configuration_revision(
        modules, toolchain
    )

    expected["publish"] = True

    with pytest.raises(ConfigEditorError):
        verify_configuration_revision(
            expected, modules, toolchain
        )


@pytest.mark.parametrize("value", [
    None,
    True,
    123,
    "",
    "a" * 63,
    "a" * 65,
    "g" * 64,
    "A" * 64,
    "a" * 64 + "\n",
    [],
    {},
])
def test_invalid_checksum(value):
    with pytest.raises(ConfigEditorError):
        validate_checksum(value, "Test")


@pytest.mark.parametrize("value", [
    False,
    None,
    1,
    "true",
])
def test_unresolved_profile(
    modules, toolchain, value
):
    toolchain["profile_resolved"] = value

    with pytest.raises(ConfigEditorError):
        configuration_revision(
            modules, toolchain
        )


@pytest.mark.parametrize("value", [
    None,
    [],
    "invalid",
    True,
])
def test_invalid_revision(
    modules, toolchain, value
):
    with pytest.raises(ConfigEditorError):
        verify_configuration_revision(
            value, modules, toolchain
        )


def test_no_publication_authorization(
    modules, toolchain
):
    expected = configuration_revision(
        modules, toolchain
    )

    result = verify_configuration_revision(
        expected, modules, toolchain
    )

    assert result["publication_authorized"] is False
    assert result["workspace_modified"] is False


def test_input_unchanged(modules, toolchain):
    before_modules = dict(modules)
    before_toolchain = dict(toolchain)

    expected = configuration_revision(
        modules, toolchain
    )

    before_expected = dict(expected)

    verify_configuration_revision(
        expected, modules, toolchain
    )

    assert modules == before_modules
    assert toolchain == before_toolchain
    assert expected == before_expected
