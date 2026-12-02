"""Local update version comparison regression."""

import pytest

from updater.version_comparison import (
    UpdateVersionError,
    compare_release_versions,
    parse_release_version,
)


@pytest.mark.parametrize(
    "installed,available,status",
    [
        ("1.0.0", "1.0.1", "update_available"),
        ("1.0.0", "1.1.0", "update_available"),
        ("1.0.0", "2.0.0", "update_available"),
        ("0.1.0", "1.0.0", "update_available"),
        ("1.9.0", "1.10.0", "update_available"),
        ("1.0.9", "1.0.10", "update_available"),
        ("1.0.0", "1.0.0", "up_to_date"),
        ("2.0.0", "1.9.9", "older_release"),
        ("1.0.1", "1.0.0", "older_release"),
        ("1.10.0", "1.9.0", "older_release"),
        ("1.0.0rc1", "1.0.0", "update_available"),
    ],
)
def test_stable_version_comparison(
    installed, available, status
):
    result = compare_release_versions(
        installed,
        available,
    )

    assert result.status == status
    assert result.installed_version == installed
    assert result.available_version == available
    assert result.channel == "stable"

    assert result.update_available is (
        status == "update_available"
    )

    assert result.downgrade_available is (
        status == "older_release"
    )

    for field in (
        "release_authentication_verified",
        "network_performed",
        "download_performed",
        "update_authorized",
        "update_performed",
        "production_authorized",
    ):
        assert getattr(result, field) is False


@pytest.mark.parametrize(
    "available",
    [
        "2.0.0a1",
        "2.0.0b1",
        "2.0.0rc1",
    ],
)
def test_stable_excludes_prerelease(available):
    result = compare_release_versions(
        "1.0.0",
        available,
    )

    assert result.status == "prerelease_excluded"
    assert not result.update_available
    assert not result.downgrade_available


@pytest.mark.parametrize(
    "installed,available,status",
    [
        (
            "1.0.0",
            "2.0.0a1",
            "update_available",
        ),
        (
            "2.0.0a1",
            "2.0.0b1",
            "update_available",
        ),
        (
            "2.0.0b1",
            "2.0.0rc1",
            "update_available",
        ),
        (
            "2.0.0rc1",
            "2.0.0rc2",
            "update_available",
        ),
        (
            "2.0.0rc2",
            "2.0.0rc1",
            "older_release",
        ),
        (
            "2.0.0rc1",
            "2.0.0rc1",
            "up_to_date",
        ),
        (
            "2.0.0rc1",
            "2.0.0",
            "update_available",
        ),
    ],
)
def test_preview_version_comparison(
    installed, available, status
):
    result = compare_release_versions(
        installed,
        available,
        channel="preview",
    )

    assert result.status == status
    assert result.channel == "preview"
    assert not result.update_authorized
    assert not result.update_performed


@pytest.mark.parametrize(
    "value",
    [
        None,
        True,
        1,
        "",
        "latest",
        "v1.0.0",
        "1.0",
        "1",
        "01.0.0",
        "1.00.0",
        "1.0.00",
        "-1.0.0",
        "1.0.0 ",
        " 1.0.0",
        "1.0.0\n",
        "../1.0.0",
        "1.0.0+local",
        "1.0.0.post1",
        "1.0.0.dev1",
        "1.0.0rc01",
        "1.0.0-beta",
        "9" * 101,
    ],
)
def test_invalid_release_version(value):
    with pytest.raises(UpdateVersionError):
        parse_release_version(value)


@pytest.mark.parametrize(
    "channel",
    [
        None,
        True,
        "",
        "nightly",
        "Stable",
        [],
    ],
)
def test_invalid_release_channel(channel):
    with pytest.raises(UpdateVersionError):
        compare_release_versions(
            "1.0.0",
            "2.0.0",
            channel=channel,
        )


@pytest.mark.parametrize(
    "installed,available",
    [
        ("invalid", "1.0.0"),
        ("1.0.0", "invalid"),
    ],
)
def test_invalid_comparison_input(
    installed, available
):
    with pytest.raises(UpdateVersionError):
        compare_release_versions(
            installed,
            available,
        )
