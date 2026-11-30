"""Local release identity comparison without network access."""

from dataclasses import dataclass
import re

from updater.version_comparison import (
    compare_release_versions,
    parse_release_version,
)


RELEASE_REPOSITORY = "speedy005/speedy_oscam_build"


class ReleaseIdentityError(ValueError):
    """Invalid or inconsistent release identity."""


@dataclass(frozen=True)
class ReleaseIdentity:
    version: str
    tag: str
    commit_sha: str
    manifest_sha256: str
    repository: str = RELEASE_REPOSITORY


@dataclass(frozen=True)
class ReleaseUpdateDecision:
    installed: ReleaseIdentity
    available: ReleaseIdentity
    channel: str
    status: str
    action: str
    version_changed: bool
    commit_changed: bool
    manifest_changed: bool
    update_available: bool = False
    release_conflict: bool = False
    release_authentication_verified: bool = False
    network_performed: bool = False
    download_performed: bool = False
    update_authorized: bool = False
    update_performed: bool = False
    production_authorized: bool = False


def normalize_release_tag(tag):
    """Normalize a canonical release tag with optional v prefix."""

    if (
        not isinstance(tag, str)
        or not 0 < len(tag) <= 101
    ):
        raise ReleaseIdentityError(
            "Invalid release tag."
        )

    value = tag[1:] if tag.startswith("v") else tag

    try:
        return str(parse_release_version(value))

    except ValueError as exc:
        raise ReleaseIdentityError(
            "Invalid release tag version."
        ) from exc


def validate_release_identity(identity):
    if not isinstance(identity, ReleaseIdentity):
        raise ReleaseIdentityError(
            "Release identity required."
        )

    if identity.repository != RELEASE_REPOSITORY:
        raise ReleaseIdentityError(
            "Unexpected release repository."
        )

    try:
        version = str(
            parse_release_version(identity.version)
        )

    except ValueError as exc:
        raise ReleaseIdentityError(
            "Invalid identity version."
        ) from exc

    if normalize_release_tag(identity.tag) != version:
        raise ReleaseIdentityError(
            "Release tag and version mismatch."
        )

    if (
        not isinstance(identity.commit_sha, str)
        or re.fullmatch(
            r"[0-9a-f]{40}",
            identity.commit_sha,
        ) is None
        or identity.commit_sha == "0" * 40
    ):
        raise ReleaseIdentityError(
            "Invalid release commit SHA."
        )

    if (
        not isinstance(identity.manifest_sha256, str)
        or re.fullmatch(
            r"[0-9a-f]{64}",
            identity.manifest_sha256,
        ) is None
        or identity.manifest_sha256 == "0" * 64
    ):
        raise ReleaseIdentityError(
            "Invalid release manifest SHA-256."
        )

    return identity


def compare_release_identities(
    installed,
    available,
    *,
    channel="stable",
):
    """Compare release identity without authorizing an update."""

    validate_release_identity(installed)
    validate_release_identity(available)

    comparison = compare_release_versions(
        installed.version,
        available.version,
        channel=channel,
    )

    version_changed = (
        installed.version != available.version
    )

    commit_changed = (
        installed.commit_sha != available.commit_sha
    )

    manifest_changed = (
        installed.manifest_sha256
        != available.manifest_sha256
    )

    tag_changed = installed.tag != available.tag

    status = comparison.status

    if not version_changed and (
        commit_changed
        or manifest_changed
        or tag_changed
    ):
        status = "release_conflict"

    elif status == "update_available" and (
        not commit_changed
        or not manifest_changed
    ):
        status = "release_conflict"

    actions = {
        "up_to_date": "none",
        "update_available": "verify_release",
        "older_release": "none",
        "prerelease_excluded": "none",
        "release_conflict": "blocked",
    }

    return ReleaseUpdateDecision(
        installed=installed,
        available=available,
        channel=channel,
        status=status,
        action=actions[status],
        version_changed=version_changed,
        commit_changed=commit_changed,
        manifest_changed=manifest_changed,
        update_available=(
            status == "update_available"
        ),
        release_conflict=(
            status == "release_conflict"
        ),
    )
