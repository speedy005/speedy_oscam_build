"""Automatic verified backups before patch application."""

from pathlib import Path
import re

from .backup import (
    PatchBackupError,
    identify_backup,
)
from .backup_storage import (
    _backup_id,
    store_backup,
)
from .backup_reader import load_backup


def ensure_patch_backup(
    workspace: Path,
    backup_dir: Path,
    session: dict,
):
    """Create or reuse a verified unpatched workspace backup."""

    source_id = session.get("source_id")

    revision = session.get("source_commit_full")

    if revision is None:
        revision = session.get("source_commit")

    if revision is None:
        fingerprint = session.get("source_sha256")

        if (
            not isinstance(fingerprint, str)
            or re.fullmatch(
                r"[0-9a-f]{64}", fingerprint
            ) is None
        ):
            raise PatchBackupError(
                "Missing source revision."
            )

        revision = "sha256-" + fingerprint

    root = Path(workspace)
    destination = Path(backup_dir)

    identity = identify_backup(
        root,
        source_id=source_id,
        revision=revision,
    )

    backup_id = _backup_id(identity)
    target = destination / backup_id

    if target.exists() or target.is_symlink():
        load_backup(
            destination,
            backup_id,
            expected_source_id=source_id,
            expected_revision=revision,
        )

        reused = True

    else:
        stored = store_backup(
            root,
            destination,
            source_id=source_id,
            revision=revision,
        )

        if stored.identity != identity:
            raise PatchBackupError(
                "Workspace changed during backup."
            )

        reused = False

    if identify_backup(
        root,
        source_id=source_id,
        revision=revision,
    ) != identity:
        raise PatchBackupError(
            "Workspace changed during backup."
        )

    return {
        "backup_id": backup_id,
        "source_id": source_id,
        "revision": revision,
        "sha256": identity.sha256,
        "reused": reused,
    }
