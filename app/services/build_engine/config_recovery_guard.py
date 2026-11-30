"""Shared recovery guard for build operations."""

from pathlib import Path

from app.core import config

from .config_editor import ConfigEditorError
from .config_recovery_storage import recovery_status


class RecoveryOperationBlocked(ConfigEditorError):
    """An unresolved recovery state blocks an operation."""


def inspect_build_recovery(build_id):
    root = (
        Path(config.BACKUP_DIR)
        / "configuration"
        / "recovery"
    )

    return recovery_status(root, build_id)


def require_build_recovery_clear(build_id):
    status = inspect_build_recovery(build_id)

    if (
        status.get("status") != "clear"
        or status.get("recovery_required") is not False
        or status.get("build_id") != build_id
        or status.get("record") is not None
    ):
        raise RecoveryOperationBlocked(
            "Configuration recovery required. "
            "Build operation blocked."
        )

    return status
