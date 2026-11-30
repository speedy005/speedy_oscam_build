"""Verified backup binding for local toolchain activation."""

from dataclasses import dataclass
from pathlib import Path

from .local_archive import LocalArchiveError
from .local_activation import revalidate_local_activation
from .backup_storage import create_toolchain_backup
from .backup_manifest import verify_backup_integrity


@dataclass(frozen=True)
class LocalBackupBinding:
    toolchain_id: str
    backup_required: bool
    backup_id: str | None
    tree_sha256: str | None
    installation_authorized: bool = False


def prepare_local_backup(root, backup_root, prepared, plan):
    """Create and verify a backup without activating a toolchain."""

    current = revalidate_local_activation(
        root, prepared, plan
    )

    if not current.backup_required:
        return LocalBackupBinding(
            toolchain_id=current.toolchain_id,
            backup_required=False,
            backup_id=None,
            tree_sha256=None,
        )

    root = Path(root).resolve(strict=True)
    backup_root = Path(backup_root)

    if backup_root.is_symlink():
        raise LocalArchiveError("Unsafe backup root.")

    resolved = backup_root.resolve(strict=False)

    if (
        resolved == root
        or resolved.is_relative_to(root)
        or root.is_relative_to(resolved)
    ):
        raise LocalArchiveError("Overlapping backup root.")

    backup = create_toolchain_backup(
        root,
        backup_root,
        current.toolchain_id,
    )

    verification = verify_backup_integrity(
        backup_root,
        backup.backup_id,
    )

    if (
        backup.toolchain_id != current.toolchain_id
        or verification.get("valid") is not True
        or verification.get("backup_id") != backup.backup_id
        or verification.get("toolchain_id") != current.toolchain_id
        or verification.get("tree_sha256")
            != current.destination_tree_sha256
    ):
        raise LocalArchiveError("Backup binding mismatch.")

    revalidate_local_activation(root, prepared, plan)

    return LocalBackupBinding(
        toolchain_id=current.toolchain_id,
        backup_required=True,
        backup_id=backup.backup_id,
        tree_sha256=verification["tree_sha256"],
    )
