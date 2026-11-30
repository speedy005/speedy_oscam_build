"""Validate independent standalone runtime directory layouts."""

from pathlib import Path

from app.core.instance_lock import InstanceLockError


WRITABLE_DIRECTORIES = (
    "LOG_DIR",
    "ARTIFACT_DIR",
    "SOURCE_DIR",
    "WORKSPACE_DIR",
    "SOURCE_CONFIG_DIR",
    "TOOLCHAIN_DIR",
    "PROFILE_DIR",
    "PATCH_DIR",
    "LIBRARY_DIR",
    "BACKUP_DIR",
)


def validate_runtime_layout(config):
    """Reject writable directories outside the owned runtime root."""

    root = Path(config.DATA_DIR).expanduser().resolve()

    if root == Path("/"):
        raise InstanceLockError("Invalid runtime root.")

    paths = {}

    for name in WRITABLE_DIRECTORIES:
        path = Path(getattr(config, name)).expanduser().resolve()

        if path == root or not path.is_relative_to(root):
            raise InstanceLockError(
                f"{name} must be inside DATA_DIR."
            )

        paths[name] = path

    for index, (name, path) in enumerate(paths.items()):
        for other_name, other in list(paths.items())[index + 1:]:
            if (
                path == other
                or path.is_relative_to(other)
                or other.is_relative_to(path)
            ):
                raise InstanceLockError(
                    f"Overlapping runtime directories: "
                    f"{name}, {other_name}."
                )

    return root
