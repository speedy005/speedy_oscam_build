"""Read-only Speedy release availability check.

Release metadata is informational and untrusted until
the existing authenticated update workflow verifies it.

This service never downloads release assets, installs
packages or authorizes an update transaction.
"""

from app.core.version import read_version

from app.services.nitro_check_policy import (
    NitroCheckPolicy,
)

from app.services.nitro_preferences import (
    snapshot_nitro_preferences,
)

from installer.github_download import (
    DownloadError,
    download_latest_release,
)

from installer.github_release import (
    GitHubReleaseError,
    compare_release_versions,
    parse_github_release,
)


def current_update_policy():
    snapshot = snapshot_nitro_preferences()

    if snapshot is None:
        return NitroCheckPolicy.defaults()

    return NitroCheckPolicy.from_general(
        snapshot.general_values()
    )


def check_speedy_update(
    *,
    policy=None,
    installed_version=None,
    opener=None,
):
    """Check release availability without update authorization."""

    if policy is None:
        policy = current_update_policy()

    if type(policy) is not NitroCheckPolicy:
        raise ValueError("Invalid Nitro check policy")

    if installed_version is None:
        installed_version = read_version()

    result = {
        "service": "Speedy Update",
        "installed_version": installed_version,
        "published_version": None,
        "status": "disabled",
        "check_enabled": policy.update_check_enabled,
        "update_available": False,
        "metadata_authenticated": False,
        "installation_authorized": False,
        "read_only": True,
    }

    if not policy.update_check_enabled:
        return result

    try:
        downloaded = download_latest_release(
            opener=opener
        )

        release = parse_github_release(
            downloaded.content
        )

        comparison = compare_release_versions(
            installed_version,
            release.version,
        )

    except (
        DownloadError,
        GitHubReleaseError,
        OSError,
        TimeoutError,
        ValueError,
    ):
        result["status"] = "check_failed"
        return result

    result.update({
        "published_version": release.version,
        "status": comparison["status"],
        "update_available": comparison[
            "update_available"
        ],
    })

    return result
