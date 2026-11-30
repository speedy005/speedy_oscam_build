"""Reserved transactional patch application."""

from .build_access import patch_build_access
from .preview import apply_patch_selection


def apply_build_patches(
    build_id,
    patch_dir,
    selected,
    *,
    monitor,
    workspaces,
    reserve,
    release,
    runner,
    webif=False,
    timeout_seconds=30.0,
):
    """Apply patches while holding the workspace reservation."""

    with patch_build_access(
        build_id,
        monitor=monitor,
        workspaces=workspaces,
        reserve=reserve,
        release=release,
    ) as workspace:

        result = apply_patch_selection(
            workspace,
            patch_dir,
            selected,
            runner=runner,
            webif=webif,
            timeout_seconds=timeout_seconds,
        )

        return {
            **result,
            "build_id": build_id,
        }
