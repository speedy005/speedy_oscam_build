"""Apply the immutable build-command preference before execution."""

from pathlib import Path

from .nitro_buildcmd_storage import (
    store_build_command,
    clear_last_build_command,
)


def apply_buildcmd_setting(
    coordinator,
    build_id: str,
    command: list[str],
    *,
    enabled: bool,
) -> Path | None:
    if type(enabled) is not bool:
        raise ValueError("Invalid build command setting.")

    session = coordinator.monitor.get_session(build_id)

    if session["status"] != "running":
        raise ValueError("Running build required.")

    directory = Path(
        coordinator.monitor.log_dir
    ).absolute() / "build_commands"

    if not enabled:
        clear_last_build_command(directory)
        return None

    with coordinator.workspaces.open_workspace(build_id):
        workspace = coordinator.workspaces.validate_workspace(
            build_id
        )

        return store_build_command(
            directory,
            build_id,
            command,
            workdir=workspace,
        )
