import json

import pytest

from installer import github_release as module
from installer.github_release import (
    ARCHIVE_NAME,
    MANIFEST_NAME,
    METADATA_NAME,
    ASSET_LIMITS,
    GITHUB_API_URL,
    GitHubReleaseError,
    parse_github_release,
    parse_published_metadata,
    compare_release_versions,
)


REPOSITORY = "speedy005/speedy_oscam_build"


def encode(data):
    return json.dumps(data).encode("utf-8")


@pytest.fixture
def response():
    return {
        "id": 12345,
        "url": (
            "https://api.github.com/repos/"
            + REPOSITORY
            + "/releases/12345"
        ),
        "tag_name": "v1.0.0",
        "draft": False,
        "prerelease": False,
        "assets": [
            {
                "name": name,
                "state": "uploaded",
                "size": 1024,
                "browser_download_url": (
                    "https://github.com/"
                    + REPOSITORY
                    + "/releases/download/v1.0.0/"
                    + name
                ),
            }
            for name in ASSET_LIMITS
        ],
    }


@pytest.fixture
def metadata():
    return {
        "schema": 1,
        "repository": REPOSITORY,
        "version": "1.0.0",
        "commit": "a" * 40,
        "archive_sha256": "b" * 64,
        "manifest_sha256": "c" * 64,
    }


def test_fixed_repository():
    assert GITHUB_API_URL == (
        "https://api.github.com/repos/"
        + REPOSITORY
        + "/releases/latest"
    )


def test_valid_release(response):
    release = parse_github_release(encode(response))

    assert release.version == "1.0.0"
    assert release.tag == "v1.0.0"
    assert release.release_id == 12345
    assert {asset.name for asset in release.assets} == {
        ARCHIVE_NAME,
        MANIFEST_NAME,
        METADATA_NAME,
    }


@pytest.mark.parametrize(
    "field,value",
    [
        ("draft", True),
        ("draft", None),
        ("prerelease", True),
        ("prerelease", None),
        ("id", True),
        ("id", 0),
        ("id", "12345"),
        ("tag_name", "1.0.0"),
        ("tag_name", "v1.0.0-beta"),
        ("tag_name", "v01.0.0"),
        ("tag_name", "v1.0"),
        ("tag_name", None),
        ("url", "https://example.com/release"),
        ("assets", None),
    ],
)
def test_invalid_release(response, field, value):
    response[field] = value

    with pytest.raises(GitHubReleaseError):
        parse_github_release(encode(response))


@pytest.mark.parametrize("name", sorted(ASSET_LIMITS))
def test_missing_asset(response, name):
    response["assets"] = [
        asset for asset in response["assets"]
        if asset["name"] != name
    ]

    with pytest.raises(GitHubReleaseError):
        parse_github_release(encode(response))


def test_duplicate_asset(response):
    response["assets"].append(
        response["assets"][0].copy()
    )

    with pytest.raises(GitHubReleaseError):
        parse_github_release(encode(response))


@pytest.mark.parametrize(
    "url",
    [
        "http://github.com/file",
        "https://example.com/file",
        "https://github.com.evil.example/file",
        "https://github.com@evil.example/file",
        "https://github.com/other/repository/file",
        "https://github.com/file?redirect=external",
    ],
)
def test_unexpected_asset_url(response, url):
    response["assets"][0]["browser_download_url"] = url

    with pytest.raises(GitHubReleaseError):
        parse_github_release(encode(response))


@pytest.mark.parametrize(
    "size",
    [0, -1, True, "1024", 1024 ** 3],
)
def test_invalid_asset_size(response, size):
    response["assets"][0]["size"] = size

    with pytest.raises(GitHubReleaseError):
        parse_github_release(encode(response))


def test_unavailable_asset(response):
    response["assets"][0]["state"] = "new"

    with pytest.raises(GitHubReleaseError):
        parse_github_release(encode(response))


def test_unrelated_asset_ignored(response):
    response["assets"].append(
        {"name": "documentation.pdf"}
    )

    release = parse_github_release(encode(response))

    assert len(release.assets) == 3


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"invalid",
        b"[]",
        b"null",
        b'{"id":1,"id":2}',
        None,
    ],
)
def test_invalid_document(raw):
    with pytest.raises(GitHubReleaseError):
        parse_github_release(raw)


def test_api_size_limit(response, monkeypatch):
    monkeypatch.setattr(module, "MAX_API_BYTES", 1)

    with pytest.raises(GitHubReleaseError):
        parse_github_release(encode(response))


def test_valid_published_metadata(response, metadata):
    release = parse_github_release(encode(response))

    result = parse_published_metadata(
        encode(metadata),
        release,
    )

    assert result.repository == REPOSITORY
    assert result.commit == "a" * 40
    assert result.expectation.version == "1.0.0"
    assert result.expectation.archive_sha256 == "b" * 64
    assert result.expectation.manifest_sha256 == "c" * 64


@pytest.mark.parametrize(
    "field,value",
    [
        ("schema", 2),
        ("schema", True),
        ("repository", "other/repository"),
        ("version", "2.0.0"),
        ("commit", "master"),
        ("commit", "a" * 39),
        ("commit", "0" * 40),
        ("commit", "z" * 40),
        ("archive_sha256", "invalid"),
        ("manifest_sha256", "invalid"),
    ],
)
def test_invalid_published_metadata(
    response, metadata, field, value
):
    release = parse_github_release(encode(response))
    metadata[field] = value

    with pytest.raises(GitHubReleaseError):
        parse_published_metadata(
            encode(metadata),
            release,
        )


def test_unknown_metadata_field(response, metadata):
    release = parse_github_release(encode(response))
    metadata["unexpected"] = True

    with pytest.raises(GitHubReleaseError):
        parse_published_metadata(
            encode(metadata),
            release,
        )


def test_missing_metadata_field(response, metadata):
    release = parse_github_release(encode(response))
    del metadata["commit"]

    with pytest.raises(GitHubReleaseError):
        parse_published_metadata(
            encode(metadata),
            release,
        )


@pytest.mark.parametrize(
    "installed,published,status",
    [
        ("0.1.0", "1.0.0", "update_available"),
        ("1.9.0", "1.10.0", "update_available"),
        ("1.0.0", "1.0.1", "update_available"),
        ("2.0.0", "1.0.0", "older_release"),
        ("1.0.0", "1.0.0", "commit_unverified"),
    ],
)
def test_version_comparison(installed, published, status):
    result = compare_release_versions(
        installed,
        published,
    )

    assert result["status"] == status
    assert result["installation_authorized"] is False
    assert result["update_available"] == (
        status == "update_available"
    )


def test_identical_version_and_commit():
    result = compare_release_versions(
        "1.0.0",
        "1.0.0",
        installed_commit="a" * 40,
        published_commit="a" * 40,
    )

    assert result["status"] == "up_to_date"
    assert result["update_available"] is False


def test_same_version_different_commit():
    result = compare_release_versions(
        "1.0.0",
        "1.0.0",
        installed_commit="a" * 40,
        published_commit="b" * 40,
    )

    assert result["status"] == "release_conflict"
    assert result["update_available"] is False
    assert result["installation_authorized"] is False


@pytest.mark.parametrize(
    "version",
    ["invalid", "1.0", "01.0.0", None],
)
def test_invalid_version_comparison(version):
    with pytest.raises(GitHubReleaseError):
        compare_release_versions(version, "1.0.0")


def test_invalid_commit_comparison():
    with pytest.raises(GitHubReleaseError):
        compare_release_versions(
            "1.0.0",
            "2.0.0",
            published_commit="master",
        )
