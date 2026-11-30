"""Transactional patch application with mandatory backup."""

from .automatic_backup import ensure_patch_backup
from .build_access import patch_build_access
from .selection import prepare_patch_selection
from .preview import apply_patch_selection


def apply_build_patches_with_backup(
    build_id,
    patch_dir,
    selected,
    *,
    backup_dir,
    monitor,
    workspaces,
    reserve,
    release,
    runner,
    webif=False,
    timeout_seconds=30.0,
):
    """Back up the workspace before publishing patch changes."""

    with patch_build_access(
        build_id,
        monitor=monitor,
        workspaces=workspaces,
        reserve=reserve,
        release=release,
    ) as workspace:

        prepare_patch_selection(
            patch_dir,
            selected,
        )

        session = monitor.get_session(build_id)

        backup = ensure_patch_backup(
            workspace,
            backup_dir,
            session,
        )

        monitor.assign_patch_backup(
            build_id,
            backup["backup_id"],
        )

        result = apply_patch_selection(
            workspace,
            patch_dir,
            selected,
            runner=runner,
            expected_snapshot_sha256=backup["sha256"],
            webif=webif,
            timeout_seconds=timeout_seconds,
        )

        return {
            **result,
            "build_id": build_id,
            "backup": backup,
        }
