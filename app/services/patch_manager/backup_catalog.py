"""Persistent local patch backup catalog."""

from pathlib import Path
from dataclasses import asdict
import re

from .backup import PatchBackupError
from .backup_reader import load_backup
from .transaction import PatchTransactionError
from .service import PatchManagerError


def inspect_patch_backup(backup_dir, backup_id):
    stored = load_backup(
        Path(backup_dir), backup_id
    )

    return {
        "backup_id": stored.backup_id,
        **asdict(stored.identity),
        "valid": True,
        "error": None,
    }


def list_patch_backups(backup_dir):
    root = Path(backup_dir)

    if root.is_symlink():
        raise PatchBackupError(
            "Invalid backup directory."
        )

    entries = []

    if root.exists():
        if not root.is_dir():
            raise PatchBackupError(
                "Invalid backup directory."
            )

        for item in sorted(
            root.iterdir(), key=lambda p: p.name
        ):
            if not re.fullmatch(
                r"[0-9a-f]{64}", item.name
            ):
                continue

            try:
                entry = inspect_patch_backup(
                    root, item.name
                )
            except (
                ValueError,
                OSError,
                PatchBackupError,
                PatchTransactionError,
                PatchManagerError,
            ) as exc:
                entry = {
                    "backup_id": item.name,
                    "valid": False,
                    "error": str(exc)[:2048],
                }

            entries.append(entry)

    valid = sum(
        entry["valid"] for entry in entries
    )

    return {
        "count": len(entries),
        "valid_count": valid,
        "invalid_count": len(entries) - valid,
        "backups": entries,
    }
