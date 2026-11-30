"""Reserved patch previews for prepared build workspaces."""

from .build_access import patch_build_access
from .preview import preview_patch_selection


def preview_build_patches(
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
    """Preview patches while blocking concurrent build starts."""

    with patch_build_access(
        build_id,
        monitor=monitor,
        workspaces=workspaces,
        reserve=reserve,
        release=release,
    ) as workspace:

        result = preview_patch_selection(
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
