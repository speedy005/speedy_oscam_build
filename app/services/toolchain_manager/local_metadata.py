"""Provider-independent local archive metadata preparation."""

from datetime import datetime, timezone

from .installation_metadata import (
    InstallationMetadataError,
    validate_metadata,
)

from .versions import parse_version


LOCAL_PROVIDER = "local_archive"


def prepare_local_metadata(staged, *, version):
    """Prepare metadata without activating an installation."""

    if not isinstance(staged, dict):
        raise InstallationMetadataError(
            "Invalid staging result."
        )

    required = {
        "transaction_staged": True,
        "archive_verified": True,
        "extraction_verified": True,
        "installed": False,
        "installation_authorized": False,
        "source": "local_archive",
    }

    for key, expected in required.items():
        actual = staged.get(key)

        if type(actual) is not type(expected) or actual != expected:
            raise InstallationMetadataError(
                f"Invalid staging field: {key}"
            )

    if parse_version(version) is None:
        raise InstallationMetadataError(
            "Invalid local package version."
        )

    toolchain_id = staged.get("toolchain_id")

    if (
        not isinstance(toolchain_id, str)
        or toolchain_id.casefold() == "native"
    ):
        raise InstallationMetadataError(
            "Invalid local toolchain ID."
        )

    return validate_metadata({
        "schema_version": 1,
        "toolchain_id": toolchain_id,
        "version": version,
        "provider": LOCAL_PROVIDER,
        "filename": staged.get("filename"),
        "sha256": staged.get("sha256"),
        "size_bytes": staged.get("size_bytes"),
        "installed_at": datetime.now(timezone.utc).isoformat(),
    })
