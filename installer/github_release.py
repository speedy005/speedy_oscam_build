"""Offline validation of GitHub stable release metadata."""

from dataclasses import dataclass
import json
import re

from app.core.version import (
    RELEASE_REPOSITORY,
    parse_version,
)
from installer.release_archive import MAX_ARCHIVE_BYTES
from installer.release_manifest import MAX_MANIFEST_BYTES
from installer.release_verification import (
    ReleaseExpectation,
    validate_expectation,
)


GITHUB_API_URL = (
    "https://api.github.com/repos/"
    + RELEASE_REPOSITORY
    + "/releases/latest"
)

ARCHIVE_NAME = "speedy_oscam_build.tar.gz"
MANIFEST_NAME = "release-manifest.json"
METADATA_NAME = "release-metadata.json"

MAX_API_BYTES = 2 * 1024 * 1024
MAX_METADATA_BYTES = 16384

ASSET_LIMITS = {
    ARCHIVE_NAME: MAX_ARCHIVE_BYTES,
    MANIFEST_NAME: MAX_MANIFEST_BYTES,
    METADATA_NAME: MAX_METADATA_BYTES,
}


class GitHubReleaseError(ValueError):
    """Invalid or unsupported release metadata."""


@dataclass(frozen=True)
class ReleaseAsset:
    name: str
    url: str
    size: int


@dataclass(frozen=True)
class GitHubRelease:
    version: str
    tag: str
    release_id: int
    assets: tuple[ReleaseAsset, ...]


@dataclass(frozen=True)
class PublishedMetadata:
    repository: str
    commit: str
    expectation: ReleaseExpectation


def _decode_document(raw, limit):
    if (
        not isinstance(raw, bytes)
        or not 0 < len(raw) <= limit
    ):
        raise GitHubReleaseError(
            "Invalid metadata document size."
        )

    def unique_object(pairs):
        result = {}

        for key, value in pairs:
            if key in result:
                raise GitHubReleaseError(
                    "Duplicate metadata key."
                )

            result[key] = value

        return result

    try:
        data = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=unique_object,
        )

    except (ValueError, RecursionError) as exc:
        raise GitHubReleaseError(
            "Invalid JSON metadata."
        ) from exc

    if not isinstance(data, dict):
        raise GitHubReleaseError(
            "Metadata object required."
        )

    return data


def _validate_version(version):
    try:
        return parse_version(version)

    except ValueError as exc:
        raise GitHubReleaseError(
            "Invalid stable release version."
        ) from exc


def _validate_commit(commit):
    if (
        not isinstance(commit, str)
        or re.fullmatch(r"[0-9a-f]{40}", commit) is None
        or commit == "0" * 40
    ):
        raise GitHubReleaseError(
            "Invalid release commit."
        )

    return commit


def _asset_url(tag, name):
    return (
        "https://github.com/"
        + RELEASE_REPOSITORY
        + "/releases/download/"
        + tag
        + "/"
        + name
    )


def parse_github_release(raw):
    """Validate a GitHub response without network access."""

    data = _decode_document(raw, MAX_API_BYTES)

    if (
        data.get("draft") is not False
        or data.get("prerelease") is not False
    ):
        raise GitHubReleaseError(
            "Only published stable releases are supported."
        )

    tag = data.get("tag_name")

    if not isinstance(tag, str) or not tag.startswith("v"):
        raise GitHubReleaseError("Invalid release tag.")

    version = tag[1:]
    _validate_version(version)

    release_id = data.get("id")

    if type(release_id) is not int or release_id <= 0:
        raise GitHubReleaseError("Invalid release ID.")

    expected_api_url = (
        "https://api.github.com/repos/"
        + RELEASE_REPOSITORY
        + "/releases/"
        + str(release_id)
    )

    if data.get("url") != expected_api_url:
        raise GitHubReleaseError(
            "Unexpected release repository."
        )

    assets = data.get("assets")

    if not isinstance(assets, list) or len(assets) > 100:
        raise GitHubReleaseError(
            "Invalid release asset inventory."
        )

    selected = {}

    for asset in assets:
        if not isinstance(asset, dict):
            raise GitHubReleaseError("Invalid release asset.")

        name = asset.get("name")

        if not isinstance(name, str):
            raise GitHubReleaseError("Invalid asset name.")

        if name not in ASSET_LIMITS:
            continue

        if name in selected:
            raise GitHubReleaseError(
                "Duplicate required release asset."
            )

        if asset.get("state") != "uploaded":
            raise GitHubReleaseError(
                "Release asset is not available."
            )

        size = asset.get("size")

        if (
            type(size) is not int
            or not 0 < size <= ASSET_LIMITS[name]
        ):
            raise GitHubReleaseError(
                "Invalid release asset size."
            )

        url = asset.get("browser_download_url")

        if url != _asset_url(tag, name):
            raise GitHubReleaseError(
                "Unexpected release asset URL."
            )

        selected[name] = ReleaseAsset(
            name=name,
            url=url,
            size=size,
        )

    if set(selected) != set(ASSET_LIMITS):
        raise GitHubReleaseError(
            "Required release assets missing."
        )

    return GitHubRelease(
        version=version,
        tag=tag,
        release_id=release_id,
        assets=tuple(
            selected[name]
            for name in sorted(selected)
        ),
    )


def parse_published_metadata(raw, release):
    """Validate metadata against the selected GitHub release."""

    if not isinstance(release, GitHubRelease):
        raise GitHubReleaseError(
            "Invalid selected GitHub release."
        )

    data = _decode_document(raw, MAX_METADATA_BYTES)

    if set(data) != {
        "schema",
        "repository",
        "version",
        "commit",
        "archive_sha256",
        "manifest_sha256",
    }:
        raise GitHubReleaseError(
            "Invalid published metadata schema."
        )

    if (
        type(data["schema"]) is not int
        or data["schema"] != 1
    ):
        raise GitHubReleaseError(
            "Unsupported metadata schema."
        )

    if data["repository"] != RELEASE_REPOSITORY:
        raise GitHubReleaseError(
            "Unexpected metadata repository."
        )

    if data["version"] != release.version:
        raise GitHubReleaseError(
            "Published version mismatch."
        )

    commit = _validate_commit(data["commit"])

    try:
        expectation = validate_expectation(
            ReleaseExpectation(
                version=data["version"],
                archive_sha256=data["archive_sha256"],
                manifest_sha256=data["manifest_sha256"],
            )
        )

    except ValueError as exc:
        raise GitHubReleaseError(
            "Invalid release checksums."
        ) from exc

    return PublishedMetadata(
        repository=RELEASE_REPOSITORY,
        commit=commit,
        expectation=expectation,
    )


def compare_release_versions(
    installed_version,
    published_version,
    *,
    installed_commit=None,
    published_commit=None,
):
    """Determine update status without authorizing installation."""

    current = _validate_version(installed_version)
    available = _validate_version(published_version)

    if installed_commit is not None:
        _validate_commit(installed_commit)

    if published_commit is not None:
        _validate_commit(published_commit)

    if available > current:
        status = "update_available"

    elif available < current:
        status = "older_release"

    elif installed_commit is None or published_commit is None:
        status = "commit_unverified"

    elif installed_commit != published_commit:
        status = "release_conflict"

    else:
        status = "up_to_date"

    return {
        "installed_version": installed_version,
        "published_version": published_version,
        "installed_commit": installed_commit,
        "published_commit": published_commit,
        "status": status,
        "update_available": status == "update_available",
        "installation_authorized": False,
    }
