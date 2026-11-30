"""Transactional force-patching from a verified backup."""

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable
import tempfile

from app.services.build_engine.workspace import (
    _copy_source_safely,
    BuildWorkspaceError,
)

from .application import (
    PatchApplicationReport,
    PatchRunner,
    apply_patch_sequence,
)

from .backup import PatchBackupError, verify_backup
from .backup_reader import load_backup
from .backup_storage import _restore_permissions

from .integrity import (
    snapshot_workspace,
    assert_workspace_unchanged,
)

from .marker import read_patch_marker
from .service import PatchInfo

from .transaction import (
    PatchTransactionError,
    _validate_workspace_path,
    validate_staged_workspace,
)

from .workspace_lock import lock_workspace
from .workspace_exchange import exchange_workspaces


@dataclass(frozen=True)
class RepatchReport:
    backup_id: str
    source_id: str
    revision: str
    successful: bool
    published: bool
    previously_patched: bool
    application: PatchApplicationReport

    def to_dict(self):
        return {
            "backup_id": self.backup_id,
            "source_id": self.source_id,
            "revision": self.revision,
            "successful": self.successful,
            "published": self.published,
            "previously_patched": self.previously_patched,
            "application": self.application.to_dict(),
        }


def repatch_workspace(
    workspace: Path,
    backup_dir: Path,
    backup_id: str,
    patches: Iterable[PatchInfo],
    *,
    expected_source_id: str,
    expected_revision: str,
    runner: PatchRunner,
    timeout_seconds: float = 30.0,
    webif: bool = False,
    publish: bool = False,
) -> RepatchReport:
    """Apply a new patch selection to a verified clean backup.

    Never restore or modify the active workspace before
    the replacement has been successfully prepared.
    """

    if type(publish) is not bool or type(webif) is not bool:
        raise PatchBackupError("Invalid repatch options.")

    for value in (
        expected_source_id,
        expected_revision,
    ):
        if not isinstance(value, str) or not value.strip():
            raise PatchBackupError(
                "Expected source and revision required."
            )

    selected = tuple(patches)

    if not selected:
        raise PatchBackupError(
            "Repatch requires at least one patch."
        )

    root = _validate_workspace_path(Path(workspace))
    backups = _validate_workspace_path(Path(backup_dir))

    if (
        root == backups
        or root.is_relative_to(backups)
        or backups.is_relative_to(root)
    ):
        raise PatchBackupError(
            "Overlapping repatch paths."
        )

    with lock_workspace(root):
        before = snapshot_workspace(root)

        previously_patched = (
            read_patch_marker(root) is not None
        )

        backup = load_backup(
            backups,
            backup_id,
            expected_source_id=expected_source_id,
            expected_revision=expected_revision,
        )

        tree = backup.path / "workspace"
        published = False

        try:
            with tempfile.TemporaryDirectory(
                prefix=".patch-repatch-",
                dir=root.parent,
            ) as temporary:

                candidate = Path(temporary) / "workspace"

                _copy_source_safely(tree, candidate)
                _restore_permissions(tree, candidate)

                verify_backup(tree, backup.identity)
                verify_backup(candidate, backup.identity)

                report = apply_patch_sequence(
                    candidate,
                    selected,
                    runner=runner,
                    timeout_seconds=timeout_seconds,
                    publish=True,
                    webif=webif,
                    expected_snapshot_sha256=backup.identity.sha256,
                )

                if report.successful:
                    if not report.published or not report.finalized:
                        raise PatchBackupError(
                            "Repatch candidate not finalized."
                        )

                    validate_staged_workspace(candidate)

                    marker = read_patch_marker(candidate)

                    if marker is None:
                        raise PatchBackupError(
                            "Repatch marker missing."
                        )

                    assert_workspace_unchanged(
                        before,
                        snapshot_workspace(root),
                    )

                    verify_backup(tree, backup.identity)

                    if publish:
                        exchange_workspaces(root, candidate)
                        published = True

        except (OSError, BuildWorkspaceError) as exc:
            raise PatchBackupError(
                f"Repatch failed: {exc}"
            ) from exc

        return RepatchReport(
            backup_id=backup.backup_id,
            source_id=backup.identity.source_id,
            revision=backup.identity.revision,
            successful=report.successful,
            published=published,
            previously_patched=previously_patched,
            application=report,
        )
