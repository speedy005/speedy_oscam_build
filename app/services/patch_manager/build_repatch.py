"""Transactional replacement of a build patch selection."""

import re
from pathlib import Path

from .backup import PatchBackupError
from .build_access import patch_build_access
from .repatch import repatch_workspace
from .selection import prepare_patch_selection
from .service import PatchInfo, PatchManagerError


def repatch_build_workspace(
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
    publish=False,
):
    """Replace patches using only the assigned original backup."""

    if type(publish) is not bool or type(webif) is not bool:
        raise ValueError("Invalid repatch options.")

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

        selection = prepare_patch_selection(
            patch_dir, selected
        )

        checksums = {
            item["name"]: item["sha256"]
            for item in selection["patches"]
        }

        patches = tuple(
            PatchInfo(
                name=item["name"],
                path=Path(patch_dir) / item["name"],
                binary=item["binary"],
            )
            for item in selection["patches"]
        )

        def verified_runner(plan, dry_run, timeout):
            if (
                plan.original_sha256
                != checksums.get(plan.name)
            ):
                raise PatchManagerError(
                    "Patch checksum changed: " + plan.name
                )

            return runner(plan, dry_run, timeout)

        report = repatch_workspace(
            workspace,
            backup_dir,
            backup_id,
            patches,
            expected_source_id=source_id,
            expected_revision=revision,
            runner=verified_runner,
            timeout_seconds=timeout_seconds,
            webif=webif,
            publish=publish,
        )

        return {
            **report.to_dict(),
            "build_id": build_id,
            "mode": "repatch" if publish else "preview",
            "workspace_modified": report.published,
            "selection": selection,
        }
