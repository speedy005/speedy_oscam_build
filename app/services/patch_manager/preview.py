"""Checksum-bound patch previews in isolated workspaces."""

from pathlib import Path

from .application import (
    apply_patch_sequence,
    PatchRunner,
)
from .selection import (
    prepare_patch_selection,
    PatchSelectionError,
)
from .service import (
    PatchInfo,
    PatchManagerError,
)


def _execute_patch_selection(
    workspace: Path,
    patch_dir: Path,
    selected: list,
    *,
    runner: PatchRunner,
    publish: bool,
    webif: bool = False,
    timeout_seconds: float = 30.0,
    expected_snapshot_sha256: str | None = None,
) -> dict:
    """Execute a checksum-bound patch transaction."""

    if type(publish) is not bool:
        raise PatchSelectionError(
            "Invalid publication option."
        )


    selection = prepare_patch_selection(
        patch_dir, selected
    )

    if type(webif) is not bool:
        raise PatchSelectionError(
            "Invalid WebIf option."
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
        expected = checksums.get(plan.name)

        if (
            expected is None
            or plan.original_sha256 != expected
        ):
            raise PatchManagerError(
                "Patch checksum changed: " + plan.name
            )

        return runner(plan, dry_run, timeout)

    report = apply_patch_sequence(
        Path(workspace),
        patches,
        runner=verified_runner,
        timeout_seconds=timeout_seconds,
        publish=publish,
        webif=webif,
        expected_snapshot_sha256=expected_snapshot_sha256,
    )

    return {
        **report.to_dict(),
        "mode": "apply" if publish else "preview",
        "selection": selection,
        "workspace_modified": report.published,
    }


def preview_patch_selection(
    workspace: Path,
    patch_dir: Path,
    selected: list,
    *,
    runner: PatchRunner,
    webif: bool = False,
    timeout_seconds: float = 30.0,
) -> dict:
    """Preview without publishing workspace changes."""

    return _execute_patch_selection(
        workspace,
        patch_dir,
        selected,
        runner=runner,
        publish=False,
        webif=webif,
        timeout_seconds=timeout_seconds,
    )


def apply_patch_selection(
    workspace: Path,
    patch_dir: Path,
    selected: list,
    *,
    runner: PatchRunner,
    webif: bool = False,
    timeout_seconds: float = 30.0,
    expected_snapshot_sha256: str | None = None,
) -> dict:
    """Publish only a successful patch transaction."""

    return _execute_patch_selection(
        workspace,
        patch_dir,
        selected,
        runner=runner,
        publish=True,
        webif=webif,
        expected_snapshot_sha256=expected_snapshot_sha256,
        timeout_seconds=timeout_seconds,
    )
