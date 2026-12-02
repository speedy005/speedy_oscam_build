from dataclasses import replace
import json

import pytest

from app.services.build_info.settings import (
    BrandingSettings,
    BuildInfoError,
    PatchTiming,
)
from app.services.build_info.preferences import (
    BrandingPreferences,
    BrandingTiming,
)


def test_defaults():
    settings = BrandingPreferences()

    assert settings.branding.enabled
    assert settings.enable_c
    assert settings.enable_html
    assert settings.include_commit
    assert settings.automatic_metadata
    assert settings.color == "#0048ff"


@pytest.mark.parametrize("timing", list(BrandingTiming))
def test_timing(timing):
    settings = BrandingPreferences(timing=timing)

    assert settings.timing == timing


def test_json_roundtrip():
    settings = BrandingPreferences()

    data = json.loads(
        json.dumps(settings.to_dict())
    )

    assert BrandingPreferences.from_dict(data) == settings


def test_custom_preferences():
    settings = BrandingPreferences(
        branding=BrandingSettings(
            camname="My OSCam",
            html_build="Custom build",
        ),
        timing=BrandingTiming.BEFORE_BUILD,
        enable_html=False,
        include_commit=False,
        automatic_metadata=False,
        color="#ff0000",
        date_prefix="gebaut am ",
    )

    restored = BrandingPreferences.from_dict(
        settings.to_dict()
    )

    assert restored == settings


@pytest.mark.parametrize("color", [
    "#0048ff",
    "#FFFFFF",
    "#000000",
    "#abcdef",
])
def test_valid_colors(color):
    assert BrandingPreferences(
        color=color
    ).color == color


@pytest.mark.parametrize("color", [
    None, "", "red", "#fff",
    "#1234567", "#gggggg",
    "#123456;display:none",
])
def test_invalid_colors(color):
    with pytest.raises(BuildInfoError):
        BrandingPreferences(color=color)


@pytest.mark.parametrize("option", [
    "enable_c",
    "enable_html",
    "include_commit",
    "automatic_metadata",
])
def test_invalid_boolean(option):
    with pytest.raises(BuildInfoError):
        BrandingPreferences(**{option: "yes"})


@pytest.mark.parametrize("prefix", [
    None, "test\n", "x" * 65,
])
def test_invalid_date_prefix(prefix):
    with pytest.raises(BuildInfoError):
        BrandingPreferences(date_prefix=prefix)


def test_invalid_timing():
    with pytest.raises(BuildInfoError):
        BrandingPreferences(timing="checkout")


def test_invalid_branding():
    with pytest.raises(BuildInfoError):
        BrandingPreferences(branding=None)


@pytest.mark.parametrize("timing", list(PatchTiming))
def test_legacy_import(timing):
    legacy = BrandingSettings(timing=timing)

    settings = BrandingPreferences.from_legacy(
        legacy
    )

    assert settings.branding == legacy
    assert settings.timing.value == timing.value


def test_invalid_legacy():
    with pytest.raises(BuildInfoError):
        BrandingPreferences.from_legacy(None)


def test_transaction_options():
    settings = BrandingPreferences(
        enable_html=False,
        include_commit=False,
        color="#ff0000",
    )

    options = settings.transaction_options()

    assert options["settings"] == settings.branding
    assert options["enable_c"]
    assert not options["enable_html"]
    assert not options["include_commit"]
    assert options["color"] == "#ff0000"


@pytest.mark.parametrize("version", [
    0, 2, True, "1", None,
])
def test_invalid_version(version):
    data = BrandingPreferences().to_dict()
    data["version"] = version

    with pytest.raises(BuildInfoError):
        BrandingPreferences.from_dict(data)


def test_missing_field():
    data = BrandingPreferences().to_dict()
    del data["color"]

    with pytest.raises(BuildInfoError):
        BrandingPreferences.from_dict(data)


def test_unknown_field():
    data = BrandingPreferences().to_dict()
    data["unknown"] = True

    with pytest.raises(BuildInfoError):
        BrandingPreferences.from_dict(data)


def test_invalid_serialized_timing():
    data = BrandingPreferences().to_dict()
    data["timing"] = "unknown"

    with pytest.raises(BuildInfoError):
        BrandingPreferences.from_dict(data)


def test_invalid_nested_settings():
    data = BrandingPreferences().to_dict()
    data["branding"] = None

    with pytest.raises(BuildInfoError):
        BrandingPreferences.from_dict(data)


def test_independent_defaults():
    first = BrandingPreferences()
    second = BrandingPreferences()

    assert first.branding is not second.branding


def test_replace_preferences():
    original = BrandingPreferences()

    updated = replace(
        original,
        timing=BrandingTiming.MANUAL,
        color="#ff0000",
    )

    assert original.color == "#0048ff"
    assert updated.color == "#ff0000"
