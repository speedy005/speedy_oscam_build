"""Authenticate supported pinned releases for the native updater."""

from contextlib import contextmanager
import re

from installer.secure_release import prepare_secure_release
from installer.signed_release import verify_authenticated_release_inventory


@contextmanager
def prepare_production_update_release(
    download_control_root,
    *,
    installed_version,
    expected_version,
    expected_commit,
    confirmed=False,
    progress=None,
    opener=None,
):
    """Keep the authenticated release available for native update preparation."""
    if confirmed is not True:
        raise ValueError("Explicit update confirmation required.")
    if (installed_version, expected_version) not in {
        ("0.1.1", "0.1.2"), ("0.1.1", "0.1.3"), ("0.1.2", "0.1.3"),
    }:
        raise ValueError("Unsupported production update transition.")
    if (
        not isinstance(expected_commit, str)
        or re.fullmatch(r"[0-9a-f]{40}", expected_commit) is None
        or expected_commit == "0" * 40
    ):
        raise ValueError("Exact confirmed release commit required.")

    with prepare_secure_release(
        download_control_root,
        installed_version=installed_version,
        expected_version=expected_version,
        expected_commit=expected_commit,
        progress=progress,
        opener=opener,
    ) as release:
        verify_authenticated_release_inventory(release.signed)
        yield release
