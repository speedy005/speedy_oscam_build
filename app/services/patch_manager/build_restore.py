"""Restore the original backup assigned to a build."""

import re

from .backup import PatchBackupError
from .build_access import patch_build_access
from .restore import restore_workspace


def restore_build_workspace(
    build_id,
    *,
    backup_dir,
    monitor,
    workspaces,
    reserve,
    release,
    publish=False,
):
    """Restore only the backup bound to this build session."""

    if type(publish) is not bool:
        raise ValueError("Invalid publication option.")

    with patch_build_access(
        build_id,
        monitor=monitor,
        workspaces=workspaces,
        reserve=reserve,
        release=release,
    ) as workspace:

        session = monitor.get_session(build_id)
        backup_id = session.get("patch_backup_id")

        if (
            not isinstance(backup_id, str)
            or re.fullmatch(
                r"[0-9a-f]{64}", backup_id
            ) is None
        ):
            raise PatchBackupError(
                "No original patch backup assigned."
            )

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

        report = restore_workspace(
            workspace,
            backup_dir,
            backup_id,
            expected_source_id=source_id,
            expected_revision=revision,
            publish=publish,
        )

        return {
            **report.to_dict(),
            "build_id": build_id,
            "mode": "restore" if publish else "preview",
            "workspace_modified": report.published,
        }
