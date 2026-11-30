"""Read-only activation planning for prepared local toolchains."""

import os
import stat
import re

from dataclasses import dataclass
from pathlib import Path

from .local_archive import LocalArchiveError
from .operation_scope import operation_active
from .backup_integrity import (
    snapshot_tree,
    snapshot_digest,
)
from .backup_storage import validate_tree
from .installation_metadata import (
    InstallationMetadata,
    read_metadata,
)


@dataclass(frozen=True)
class LocalActivationPlan:
    toolchain_id: str
    staged_directory: Path
    destination: Path
    metadata: InstallationMetadata
    backup_required: bool
    destination_identity: tuple | None
    staged_tree_sha256: str
    destination_tree_sha256: str | None
    installation_authorized: bool = False


def plan_local_activation(root, prepared):
    """Inspect activation requirements without changing installations."""

    root = Path(root)

    if root.is_symlink() or not root.is_dir():
        raise LocalArchiveError("Invalid toolchain root.")

    root = root.resolve(strict=True)

    if not operation_active(root):
        raise LocalArchiveError("Operation lock required.")

    if not isinstance(prepared, dict):
        raise LocalArchiveError("Invalid preparation.")

    required = {
        "prepared": True,
        "metadata_verified": True,
        "transaction_staged": True,
        "archive_verified": True,
        "extraction_verified": True,
        "installed": False,
        "installation_authorized": False,
    }

    for key, expected in required.items():
        if prepared.get(key) is not expected:
            raise LocalArchiveError(
                f"Invalid preparation field: {key}"
            )

    toolchain_id = prepared.get("toolchain_id")

    if (
        not isinstance(toolchain_id, str)
        or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,127}",
            toolchain_id,
        )
        or ".." in toolchain_id
        or toolchain_id.casefold() == "native"
    ):
        raise LocalArchiveError("Invalid toolchain ID.")

    workspace = Path(prepared["transaction_workspace"])
    staged = Path(prepared["directory"])

    if (
        workspace.parent != root
        or not workspace.name.startswith(
            ".speedy-local-transaction-"
        )
        or workspace.is_symlink()
        or not workspace.is_dir()
        or staged != workspace / "staging" / toolchain_id
        or staged.parent.is_symlink()
        or staged.is_symlink()
        or not staged.is_dir()
    ):
        raise LocalArchiveError("Invalid staged directory.")

    metadata = prepared.get("metadata")

    if (
        not isinstance(metadata, InstallationMetadata)
        or metadata.toolchain_id != toolchain_id
        or metadata.provider != "local_archive"
        or metadata.sha256 != prepared.get("sha256")
        or metadata.size_bytes != prepared.get("size_bytes")
        or read_metadata(
            staged, expected_id=toolchain_id
        ) != metadata
    ):
        raise LocalArchiveError("Metadata identity mismatch.")

    destination = root / toolchain_id

    if staged.stat().st_dev != root.stat().st_dev:
        raise LocalArchiveError("Different filesystem.")

    try:
        info = destination.lstat()
    except FileNotFoundError:
        identity = None
    else:
        if not stat.S_ISDIR(info.st_mode):
            raise LocalArchiveError("Unsafe destination.")

        if info.st_dev != root.stat().st_dev:
            raise LocalArchiveError("Different destination filesystem.")

        identity = (
            info.st_dev,
            info.st_ino,
            info.st_mode,
            info.st_mtime_ns,
            info.st_ctime_ns,
        )

    validate_tree(staged)

    staged_digest = snapshot_digest(
        snapshot_tree(staged)
    )

    destination_digest = None

    if identity is not None:
        validate_tree(destination)

        destination_digest = snapshot_digest(
            snapshot_tree(destination)
        )

        current = destination.lstat()

        if (
            current.st_dev,
            current.st_ino,
            current.st_mode,
            current.st_mtime_ns,
            current.st_ctime_ns,
        ) != identity:
            raise LocalArchiveError(
                "Destination changed during inspection."
            )

    elif destination.exists() or destination.is_symlink():
        raise LocalArchiveError(
            "Destination appeared during inspection."
        )

    if not operation_active(root):
        raise LocalArchiveError("Operation lock lost.")

    return LocalActivationPlan(
        toolchain_id=toolchain_id,
        staged_directory=staged,
        destination=destination,
        metadata=metadata,
        backup_required=identity is not None,
        destination_identity=identity,
        staged_tree_sha256=staged_digest,
        destination_tree_sha256=destination_digest,
    )



def revalidate_local_activation(root, prepared, plan):
    """Recheck activation prerequisites without authorizing changes."""

    if type(plan) is not LocalActivationPlan:
        raise LocalArchiveError("Invalid activation plan.")

    if plan.installation_authorized is not False:
        raise LocalArchiveError("Unexpected authorization.")

    current = plan_local_activation(root, prepared)

    if current != plan:
        raise LocalArchiveError(
            "Activation prerequisites changed."
        )

    return current
