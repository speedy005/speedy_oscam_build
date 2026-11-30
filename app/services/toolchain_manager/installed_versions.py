"""Read-only discovery of installed toolchain package versions."""

import re
import stat

from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from .installation_metadata import (
    InstallationMetadata,
    InstallationMetadataError,
    open_directory,
    read_metadata,
)


class InstallationStatus(str, Enum):
    INSTALLED = "installed"
    NOT_INSTALLED = "not_installed"
    UNKNOWN_VERSION = "unknown_version"
    INVALID_METADATA = "invalid_metadata"
    UNSAFE_PATH = "unsafe_path"


@dataclass(frozen=True)
class InstalledToolchain:
    toolchain_id: str
    status: InstallationStatus
    metadata: InstallationMetadata | None = None
    error: str | None = None

    @property
    def version(self):
        if self.metadata is None:
            return None

        return self.metadata.version


def inspect_installed_version(root, toolchain_id):
    """Inspect package metadata without executing any tools."""

    if (
        not isinstance(toolchain_id, str)
        or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,127}",
            toolchain_id,
        )
        or ".." in toolchain_id
    ):
        raise ValueError("Invalid toolchain ID.")

    target = Path(root) / toolchain_id

    import os

    try:
        root_fd = open_directory(root)

    except FileNotFoundError:
        return InstalledToolchain(
            toolchain_id,
            InstallationStatus.NOT_INSTALLED,
        )

    except OSError:
        return InstalledToolchain(
            toolchain_id,
            InstallationStatus.UNSAFE_PATH,
            error="Unsafe or inaccessible toolchain root.",
        )

    try:
        try:
            info = os.stat(
                toolchain_id,
                dir_fd=root_fd,
                follow_symlinks=False,
            )

        except FileNotFoundError:
            return InstalledToolchain(
                toolchain_id,
                InstallationStatus.NOT_INSTALLED,
            )

        except OSError:
            return InstalledToolchain(
                toolchain_id,
                InstallationStatus.UNSAFE_PATH,
                error="Cannot inspect installation directory.",
            )

        if not stat.S_ISDIR(info.st_mode):
            return InstalledToolchain(
                toolchain_id,
                InstallationStatus.UNSAFE_PATH,
                error="Installation is not a safe directory.",
            )

        try:
            metadata = read_metadata(
                target,
                expected_id=toolchain_id,
            )

        except (InstallationMetadataError, OSError):
            return InstalledToolchain(
                toolchain_id,
                InstallationStatus.INVALID_METADATA,
                error="Invalid or inaccessible installation metadata.",
            )

        if metadata is None:
            return InstalledToolchain(
                toolchain_id,
                InstallationStatus.UNKNOWN_VERSION,
            )

        return InstalledToolchain(
            toolchain_id,
            InstallationStatus.INSTALLED,
            metadata=metadata,
        )

    finally:
        os.close(root_fd)


def inspect_installed_versions(root, toolchain_ids):
    """Inspect multiple known toolchains in stable order."""

    ids = tuple(toolchain_ids)

    if any(not isinstance(item, str) for item in ids):
        raise ValueError("Invalid toolchain ID.")

    if len({item.casefold() for item in ids}) != len(ids):
        raise ValueError("Duplicate toolchain IDs.")

    return tuple(
        inspect_installed_version(root, toolchain_id)
        for toolchain_id in sorted(ids)
    )
