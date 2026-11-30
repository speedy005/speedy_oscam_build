"""Local release comparison without network or update execution."""

from dataclasses import dataclass
import re

from packaging.version import Version, InvalidVersion


class UpdateVersionError(ValueError):
    """Invalid or unsupported release version."""


VERSION_PATTERN = re.compile(
    r"(?:0|[1-9][0-9]*)"
    r"\.(?:0|[1-9][0-9]*)"
    r"\.(?:0|[1-9][0-9]*)"
    r"(?:(?:a|b|rc)(?:0|[1-9][0-9]*))?"
    r"\Z",
    re.ASCII,
)


@dataclass(frozen=True)
class UpdateVersionDecision:
    installed_version: str
    available_version: str
    status: str
    channel: str
    update_available: bool = False
    downgrade_available: bool = False
    release_authentication_verified: bool = False
    network_performed: bool = False
    download_performed: bool = False
    update_authorized: bool = False
    update_performed: bool = False
    production_authorized: bool = False


def parse_release_version(value):
    """Accept canonical stable and prerelease versions."""

    if (
        not isinstance(value, str)
        or not 0 < len(value) <= 100
        or VERSION_PATTERN.fullmatch(value) is None
    ):
        raise UpdateVersionError(
            "Invalid release version."
        )

    try:
        version = Version(value)

    except InvalidVersion as exc:
        raise UpdateVersionError(
            "Unsupported release version."
        ) from exc

    if str(version) != value:
        raise UpdateVersionError(
            "Noncanonical release version."
        )

    return version


def compare_release_versions(
    installed_version,
    available_version,
    *,
    channel="stable",
):
    """Compare release versions without authorizing updates."""

    if (
        not isinstance(channel, str)
        or channel not in ("stable", "preview")
    ):
        raise UpdateVersionError(
            "Unsupported release channel."
        )

    installed = parse_release_version(
        installed_version
    )

    available = parse_release_version(
        available_version
    )

    if (
        channel == "stable"
        and available.is_prerelease
    ):
        status = "prerelease_excluded"

    elif available > installed:
        status = "update_available"

    elif available < installed:
        status = "older_release"

    else:
        status = "up_to_date"

    return UpdateVersionDecision(
        installed_version=str(installed),
        available_version=str(available),
        status=status,
        channel=channel,
        update_available=(
            status == "update_available"
        ),
        downgrade_available=(
            status == "older_release"
        ),
    )
