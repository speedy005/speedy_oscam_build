"""Release identity and update status regression."""

from dataclasses import replace

import pytest

from updater.release_identity import (
    RELEASE_REPOSITORY,
    ReleaseIdentity,
    ReleaseIdentityError,
    compare_release_identities,
    normalize_release_tag,
    validate_release_identity,
)


@pytest.fixture
def installed():
    return ReleaseIdentity(
        version="1.0.0",
        tag="v1.0.0",
        commit_sha="a" * 40,
        manifest_sha256="b" * 64,
    )


@pytest.fixture
def available():
    return ReleaseIdentity(
        version="1.1.0",
        tag="v1.1.0",
        commit_sha="c" * 40,
        manifest_sha256="d" * 64,
    )


@pytest.mark.parametrize(
    "tag,version",
    [
        ("v1.0.0", "1.0.0"),
        ("1.0.0", "1.0.0"),
        ("v2.0.0rc1", "2.0.0rc1"),
        ("2.0.0b1", "2.0.0b1"),
        ("v1.10.0", "1.10.0"),
    ],
)
def test_normalize_tag(tag, version):
    assert normalize_release_tag(tag) == version


@pytest.mark.parametrize(
    "tag",
    [
        None,
        True,
        "",
        "v",
        "vv1.0.0",
        "V1.0.0",
        "latest",
        "../v1.0.0",
        "v01.0.0",
        "v1.0.0 ",
    ],
)
def test_invalid_tag(tag):
    with pytest.raises(ReleaseIdentityError):
        normalize_release_tag(tag)


def test_valid_identity(installed):
    assert validate_release_identity(
        installed
    ) == installed

    assert installed.repository == RELEASE_REPOSITORY


@pytest.mark.parametrize(
    "field,value",
    [
        ("version", "invalid"),
        ("tag", "v2.0.0"),
        ("repository", "other/repository"),
        ("repository", None),
        ("commit_sha", None),
        ("commit_sha", "a" * 39),
        ("commit_sha", "A" * 40),
        ("commit_sha", "g" * 40),
        ("commit_sha", "0" * 40),
        ("manifest_sha256", None),
        ("manifest_sha256", "b" * 63),
        ("manifest_sha256", "B" * 64),
        ("manifest_sha256", "g" * 64),
        ("manifest_sha256", "0" * 64),
    ],
)
def test_invalid_identity(installed, field, value):
    with pytest.raises(ReleaseIdentityError):
        validate_release_identity(
            replace(installed, **{field: value})
        )


@pytest.mark.parametrize(
    "identity",
    [None, {}, "invalid", ()],
)
def test_invalid_identity_type(identity):
    with pytest.raises(ReleaseIdentityError):
        validate_release_identity(identity)


def test_new_release(installed, available):
    result = compare_release_identities(
        installed,
        available,
    )

    assert result.status == "update_available"
    assert result.action == "verify_release"
    assert result.update_available

    assert result.version_changed
    assert result.commit_changed
    assert result.manifest_changed
    assert not result.release_conflict

    for field in (
        "release_authentication_verified",
        "network_performed",
        "download_performed",
        "update_authorized",
        "update_performed",
        "production_authorized",
    ):
        assert getattr(result, field) is False


def test_identical_release(installed):
    result = compare_release_identities(
        installed,
        installed,
    )

    assert result.status == "up_to_date"
    assert result.action == "none"

    assert not result.version_changed
    assert not result.commit_changed
    assert not result.manifest_changed
    assert not result.update_available


@pytest.mark.parametrize(
    "changes",
    [
        {"commit_sha": "c" * 40},
        {"manifest_sha256": "d" * 64},
        {
            "commit_sha": "c" * 40,
            "manifest_sha256": "d" * 64,
        },
        {"tag": "1.0.0"},
    ],
)
def test_same_version_conflict(installed, changes):
    result = compare_release_identities(
        installed,
        replace(installed, **changes),
    )

    assert result.status == "release_conflict"
    assert result.action == "blocked"
    assert result.release_conflict
    assert not result.update_available
    assert not result.update_authorized


@pytest.mark.parametrize(
    "field",
    ["commit_sha", "manifest_sha256"],
)
def test_new_version_reused_identity(
    installed, available, field
):
    available = replace(
        available,
        **{field: getattr(installed, field)},
    )

    result = compare_release_identities(
        installed,
        available,
    )

    assert result.status == "release_conflict"
    assert result.action == "blocked"
    assert not result.update_available


def test_older_release(installed, available):
    result = compare_release_identities(
        available,
        installed,
    )

    assert result.status == "older_release"
    assert result.action == "none"
    assert not result.update_available


@pytest.mark.parametrize(
    "channel,status",
    [
        ("stable", "prerelease_excluded"),
        ("preview", "update_available"),
    ],
)
def test_prerelease_channel(
    installed, available, channel, status
):
    available = replace(
        available,
        version="1.1.0rc1",
        tag="v1.1.0rc1",
    )

    result = compare_release_identities(
        installed,
        available,
        channel=channel,
    )

    assert result.status == status
    assert not result.update_authorized


@pytest.mark.parametrize(
    "side",
    ["installed", "available"],
)
def test_invalid_comparison_identity(
    installed, available, side
):
    if side == "installed":
        installed = None
    else:
        available = None

    with pytest.raises(ReleaseIdentityError):
        compare_release_identities(
            installed,
            available,
        )
