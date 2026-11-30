"""Read-only configuration access for prepared build workspaces."""

from contextlib import contextmanager
from pathlib import Path
import os
import stat

from .config_editor import (
    ConfigEditorError,
    MAX_CONFIG_BYTES,
)

from .config_compatibility import (
    inspect_dependency_compatibility,
)

from .config_rules import (
    inspect_module_rules,
    preview_module_rules,
)

from ..patch_manager.build_access import patch_build_access
from ..patch_manager.workspace_lock import lock_workspace


ALLOWED_FILES = frozenset({
    "config.h",
    "config.sh",
})


def identity(info):
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


@contextmanager
def open_config_directory(workspace):
    root = Path(workspace).absolute()

    if ".." in root.parts or root == Path("/"):
        raise ConfigEditorError("Invalid workspace path.")

    flags = (
        os.O_RDONLY
        | os.O_DIRECTORY
        | os.O_NOFOLLOW
        | os.O_CLOEXEC
    )

    fd = os.open("/", flags)

    try:
        for component in root.parts[1:]:
            next_fd = os.open(
                component,
                flags,
                dir_fd=fd,
            )
            os.close(fd)
            fd = next_fd

        yield fd

    finally:
        os.close(fd)


def read_config_file(directory_fd, name):
    if name not in ALLOWED_FILES:
        raise ConfigEditorError(
            "Configuration filename not allowed."
        )

    fd = os.open(
        name,
        os.O_RDONLY
        | os.O_NOFOLLOW
        | os.O_NONBLOCK
        | os.O_CLOEXEC,
        dir_fd=directory_fd,
    )

    try:
        before = os.fstat(fd)

        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
        ):
            raise ConfigEditorError(
                f"Unsafe configuration file: {name}"
            )

        stream = os.fdopen(fd, "rb")

    except BaseException:
        os.close(fd)
        raise

    with stream:
        if before.st_size > MAX_CONFIG_BYTES:
            raise ConfigEditorError(
                f"Configuration file too large: {name}"
            )

        data = stream.read(MAX_CONFIG_BYTES + 1)
        after = os.fstat(stream.fileno())

        current = os.stat(
            name,
            dir_fd=directory_fd,
            follow_symlinks=False,
        )

        if (
            len(data) > MAX_CONFIG_BYTES
            or len(data) != before.st_size
            or identity(before) != identity(after)
            or identity(before) != identity(current)
        ):
            raise ConfigEditorError(
                f"Configuration changed during read: {name}"
            )

    try:
        text = data.decode("utf-8")
    except UnicodeError as exc:
        raise ConfigEditorError(
            f"Invalid configuration encoding: {name}"
        ) from exc

    if "\x00" in text:
        raise ConfigEditorError(
            f"NUL byte in configuration: {name}"
        )

    return text


def read_workspace_configuration(workspace):
    with open_config_directory(workspace) as fd:
        content = read_config_file(fd, "config.h")
        script = read_config_file(fd, "config.sh")

        if (
            content != read_config_file(fd, "config.h")
            or script != read_config_file(fd, "config.sh")
        ):
            raise ConfigEditorError(
                "Workspace configuration changed during read."
            )

    return content, script


@contextmanager
def configuration_access(
    build_id,
    *,
    monitor,
    workspaces,
    reserve,
    release,
):
    with patch_build_access(
        build_id,
        monitor=monitor,
        workspaces=workspaces,
        reserve=reserve,
        release=release,
    ) as workspace:
        with lock_workspace(workspace) as root:
            yield read_workspace_configuration(root)


def inspect_build_configuration(build_id, **access):
    with configuration_access(build_id, **access) as files:
        content, script = files
        result = inspect_module_rules(content, script)

        return {
            **result,
            "build_id": build_id,
            "compatibility": inspect_dependency_compatibility(script),
            "workspace_modified": False,
            "write_supported": False,
        }


def preview_build_configuration(
    build_id,
    changes,
    *,
    expected_sha256,
    expected_rules_sha256,
    use_compress=False,
    **access,
):
    with configuration_access(build_id, **access) as files:
        content, script = files

        result = preview_module_rules(
            content,
            script,
            changes,
            expected_sha256=expected_sha256,
            expected_rules_sha256=expected_rules_sha256,
            use_compress=use_compress,
        )

        return {
            **result,
            "build_id": build_id,
            "compatibility": inspect_dependency_compatibility(script),
            "write_supported": False,
        }
