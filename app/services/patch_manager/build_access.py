"""Reserved access to prepared build workspaces."""

from contextlib import contextmanager
from pathlib import Path
import re


class PatchBuildAccessError(ValueError):
    """Build workspace unavailable for patch operations."""


@contextmanager
def patch_build_access(
    build_id,
    *,
    monitor,
    workspaces,
    reserve,
    release,
):
    """Reserve and validate a prepared build workspace."""

    if (
        not isinstance(build_id, str)
        or re.fullmatch(
            r"[0-9a-f]{32}", build_id
        ) is None
    ):
        raise PatchBuildAccessError(
            "Invalid build ID."
        )

    if not reserve(build_id):
        raise PatchBuildAccessError(
            "Build workspace is busy."
        )

    try:
        session = monitor.get_session(build_id)

        if session.get("status") != "running":
            raise PatchBuildAccessError(
                "Build session is not running."
            )

        if not session.get("workspace_path"):
            raise PatchBuildAccessError(
                "Build workspace is not prepared."
            )

        workspace = Path(
            workspaces.validate_workspace(build_id)
        )

        yield workspace

    finally:
        release(build_id)
