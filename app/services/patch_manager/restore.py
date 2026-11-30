"""Transactional restoration of verified source backups."""

from dataclasses import dataclass, asdict
from pathlib import Path

from .backup import (
    PatchBackupError,
    verify_backup,
)

from .backup_reader import load_backup
from .backup_storage import _restore_permissions

from .integrity import (
    snapshot_workspace,
    assert_workspace_unchanged,
)

from .marker import read_patch_marker

from .transaction import (
    PatchTransactionError,
    stage_patch_workspace,
    _validate_workspace_path,
)

from .workspace_lock import lock_workspace
from .workspace_exchange import exchange_workspaces


@dataclass(frozen=True)
class RestoreReport:
    backup_id: str
    source_id: str
    revision: str
    sha256: str
    successful: bool
    published: bool
    previously_patched: bool

    def to_dict(self):
        return asdict(self)


def restore_workspace(
    workspace: Path,
    backup_dir: Path,
    backup_id: str,
    *,
    expected_source_id: str,
    expected_revision: str,
    publish: bool = False,
) -> RestoreReport:
    """Restore a verified backup without changing the Git checkout."""

    if type(publish) is not bool:
        raise PatchBackupError(
            "Invalid publication option."
        )

    for value in (
        expected_source_id,
        expected_revision,
    ):
        if (
            not isinstance(value, str)
            or not value.strip()
        ):
            raise PatchBackupError(
                "Expected source and revision required."
            )

    root = _validate_workspace_path(
        Path(workspace)
    )

    backups = _validate_workspace_path(
        Path(backup_dir)
    )

    if (
        root == backups
        or root.is_relative_to(backups)
        or backups.is_relative_to(root)
    ):
        raise PatchBackupError(
            "Overlapping restore paths."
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

        # Stage beside the destination so publication
        # does not require a cross-filesystem exchange.
        import tempfile

        from app.services.build_engine.workspace import (
            _copy_source_safely,
            BuildWorkspaceError,
        )

        try:
            with tempfile.TemporaryDirectory(
                prefix=".patch-restore-",
                dir=root.parent,
            ) as temporary:

                staged = Path(temporary) / "workspace"

                _copy_source_safely(tree, staged)
                _restore_permissions(tree, staged)

                verify_backup(tree, backup.identity)
                verify_backup(staged, backup.identity)

                assert_workspace_unchanged(
                    before,
                    snapshot_workspace(root),
                )

                if publish:
                    exchange_workspaces(root, staged)

        except (OSError, BuildWorkspaceError) as exc:
            raise PatchBackupError(
                f"Workspace restoration failed: {exc}"
            ) from exc

        return RestoreReport(
            backup_id=backup.backup_id,
            source_id=backup.identity.source_id,
            revision=backup.identity.revision,
            sha256=backup.identity.sha256,
            successful=True,
            published=publish,
            previously_patched=previously_patched,
        )
