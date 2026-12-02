import pytest

from app.services.build_info.settings import (
    BrandingSettings,
    BuildInfoError,
    PatchTiming,
    PatchStatus,
    SPEEDY005_REPOSITORY,
    is_speedy005_repository,
    parse_branding_config,
    parse_patch_timing,
)


def test_defaults():
    settings = BrandingSettings()

    assert settings.camname == "OSCam-Emu-Icam"
    assert settings.c_build == "by speedy005"
    assert settings.html_build == "- by speedy005"
    assert settings.enabled is True
    assert settings.timing == PatchTiming.CHECKOUT


def test_custom_branding():
    settings = BrandingSettings(
        camname="My OSCam",
        c_build="Custom Build",
        html_build="My WebIf",
    )

    assert settings.camname == "My OSCam"
    assert settings.c_build == "Custom Build"
    assert settings.html_build == "My WebIf"


def test_original_config():
    settings = parse_branding_config(
        "camname=OSCam-Emu-Icam\n"
        "c_build=by speedy005\n"
        "html_build=- by speedy005\n"
    )

    assert settings == BrandingSettings()


def test_empty_config():
    assert parse_branding_config("") == BrandingSettings()


def test_config_comments():
    settings = parse_branding_config(
        "# Branding\n\ncamname=Custom OSCam\n"
    )

    assert settings.camname == "Custom OSCam"


def test_config_preserves_spaces():
    settings = parse_branding_config(
        "html_build=- Custom Build\n"
    )

    assert settings.html_build == "- Custom Build"


def test_serialization():
    settings = BrandingSettings(
        timing=PatchTiming.AFTER_REPO_PATCH
    )

    assert settings.to_dict()["timing"] == "after_repo_patch"


def test_speedy_repository():
    assert is_speedy005_repository(SPEEDY005_REPOSITORY)


@pytest.mark.parametrize("url", [
    "",
    "https://github.com/other/oscam-git",
    "https://github.com/speedy005/other",
    "https://example.org/oscam-git",
])
def test_other_repositories(url):
    assert not is_speedy005_repository(url)


@pytest.mark.parametrize("value", [
    "",
    " ",
    "\n",
    "OSCam\rTest",
    "OSCam\x00",
    "OSCam\x7f",
    "x" * 257,
    None,
    123,
])
def test_invalid_camname(value):
    with pytest.raises(BuildInfoError):
        BrandingSettings(camname=value)


@pytest.mark.parametrize("value", [
    "Build\nTest",
    "Build\rTest",
    "Build\x00",
    "x" * 257,
])
def test_invalid_build_text(value):
    with pytest.raises(BuildInfoError):
        BrandingSettings(c_build=value)


@pytest.mark.parametrize("value", [
    "HTML\nTest",
    "HTML\x00",
    "x" * 257,
])
def test_invalid_html_text(value):
    with pytest.raises(BuildInfoError):
        BrandingSettings(html_build=value)


@pytest.mark.parametrize("text", [
    "unknown=value",
    "camname",
    "camname=one\ncamname=two",
    "camname=",
    "x" * 16385,
])
def test_invalid_config(text):
    with pytest.raises(BuildInfoError):
        parse_branding_config(text)


@pytest.mark.parametrize("text,expected", [
    ("", PatchTiming.CHECKOUT),
    ("mode=checkout\n", PatchTiming.CHECKOUT),
    ("mode=after_repo_patch\n", PatchTiming.AFTER_REPO_PATCH),
])
def test_patch_timing(text, expected):
    assert parse_patch_timing(text) == expected


@pytest.mark.parametrize("text", [
    "mode=unknown",
    "checkout",
    "unknown=checkout",
    "mode=checkout\nmode=after_repo_patch",
])
def test_invalid_patch_timing(text):
    with pytest.raises(BuildInfoError):
        parse_patch_timing(text)


def test_invalid_enabled():
    with pytest.raises(BuildInfoError):
        BrandingSettings(enabled=1)


def test_invalid_timing():
    with pytest.raises(BuildInfoError):
        BrandingSettings(timing="unknown")


def test_patch_status():
    assert {status.value for status in PatchStatus} == {
        "pending",
        "waiting",
        "applied",
        "skipped",
        "failed",
    }
