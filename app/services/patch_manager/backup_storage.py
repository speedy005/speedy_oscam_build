"""Persistent storage for verified source backups."""

from dataclasses import dataclass, asdict
from pathlib import Path
import hashlib
import json
import os
import tempfile

from app.services.build_engine.workspace import (
    _copy_source_safely,
    BuildWorkspaceError,
)

from app.services.source_manager.checkout import (
    publish_checkout_exclusive,
    SourceCheckoutError,
)

from .backup import (
    BackupIdentity,
    PatchBackupError,
    identify_backup,
    verify_backup,
)

from .integrity import snapshot_workspace
from .transaction import _validate_workspace_path
from .workspace_lock import lock_workspace


@dataclass(frozen=True)
class StoredBackup:
    backup_id: str
    path: Path
    identity: BackupIdentity


def _backup_id(identity: BackupIdentity) -> str:
    data = json.dumps(
        asdict(identity),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")

    return hashlib.sha256(data).hexdigest()


def _restore_permissions(source, destination):
    snapshot = snapshot_workspace(source)

    for entry in snapshot.entries:
        if entry.kind == "file":
            (destination / entry.path).chmod(
                entry.mode & 0o777
            )

    directories = [
        entry for entry in snapshot.entries
        if entry.kind == "directory"
    ]

    for entry in sorted(
        directories,
        key=lambda item: len(Path(item.path).parts),
        reverse=True,
    ):
        (destination / entry.path).chmod(
            entry.mode & 0o777
        )


def store_backup(
    workspace: Path,
    backup_dir: Path,
    *,
    source_id: str,
    revision: str,
) -> StoredBackup:
    """Store a verified, independent source snapshot."""

    root = _validate_workspace_path(
        Path(workspace)
    )

    destination = _validate_workspace_path(
        Path(backup_dir)
    )

    if (
        root == destination
        or destination.is_relative_to(root)
        or root.is_relative_to(destination)
    ):
        raise PatchBackupError(
            "Overlapping workspace and backup paths."
        )

    with lock_workspace(root):
        identity = identify_backup(
            root,
            source_id=source_id,
            revision=revision,
        )

        backup_id = _backup_id(identity)
        target = destination / backup_id

        if target.exists() or target.is_symlink():
            raise PatchBackupError(
                "Backup already exists."
            )

        try:
            with tempfile.TemporaryDirectory(
                prefix=".backup-",
                dir=destination,
            ) as temporary:
                staging = Path(temporary) / "backup"
                staging.mkdir(mode=0o700)

                tree = staging / "workspace"

                _copy_source_safely(root, tree)
                _restore_permissions(root, tree)

                verify_backup(root, identity)
                verify_backup(tree, identity)

                metadata = {
                    "version": 1,
                    "backup_id": backup_id,
                    "identity": asdict(identity),
                }

                with (staging / "backup.json").open(
                    "x", encoding="utf-8"
                ) as stream:
                    json.dump(
                        metadata,
                        stream,
                        indent=2,
                        ensure_ascii=True,
                    )
                    stream.write("\n")
                    stream.flush()
                    os.fsync(stream.fileno())

                publish_checkout_exclusive(
                    staging, target
                )

        except (
            OSError,
            BuildWorkspaceError,
            SourceCheckoutError,
        ) as exc:
            raise PatchBackupError(
                f"Backup storage failed: {exc}"
            ) from exc

        return StoredBackup(
            backup_id=backup_id,
            path=target,
            identity=identity,
        )
