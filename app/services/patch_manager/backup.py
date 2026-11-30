"""Verified backups of unpatched workspaces."""

from dataclasses import dataclass, asdict
from pathlib import Path
import hashlib
import json

from .integrity import (
    WorkspaceSnapshot,
    snapshot_workspace,
)

from .marker import read_patch_marker
from .transaction import PatchTransactionError


class PatchBackupError(PatchTransactionError):
    """Backup validation failed."""


@dataclass(frozen=True)
class BackupIdentity:
    source_id: str
    revision: str
    sha256: str


def snapshot_digest(snapshot: WorkspaceSnapshot) -> str:
    """Calculate a deterministic workspace fingerprint."""

    payload = json.dumps(
        [asdict(entry) for entry in snapshot.entries],
        sort_keys=True,
        ensure_ascii=True,
        separators=(",", ":"),
    ).encode("utf-8")

    return hashlib.sha256(payload).hexdigest()


def identify_backup(
    workspace: Path,
    *,
    source_id: str,
    revision: str,
) -> BackupIdentity:
    """Identify an unpatched source snapshot."""

    for value in (source_id, revision):
        if (
            not isinstance(value, str)
            or not value.strip()
            or len(value) > 256
            or any(ord(char) < 32 or ord(char) == 127
                   for char in value)
        ):
            raise PatchBackupError(
                "Invalid backup identity."
            )

    root = Path(workspace)

    if read_patch_marker(root) is not None:
        raise PatchBackupError(
            "Cannot back up an already patched workspace."
        )

    snapshot = snapshot_workspace(root)

    return BackupIdentity(
        source_id=source_id,
        revision=revision,
        sha256=snapshot_digest(snapshot),
    )


def verify_backup(
    workspace: Path,
    expected: BackupIdentity,
) -> None:
    """Reject modified or invalid backup contents."""

    if not isinstance(expected, BackupIdentity):
        raise PatchBackupError(
            "Invalid expected backup identity."
        )

    actual = identify_backup(
        workspace,
        source_id=expected.source_id,
        revision=expected.revision,
    )

    if actual != expected:
        raise PatchBackupError(
            "Backup integrity verification failed."
        )
