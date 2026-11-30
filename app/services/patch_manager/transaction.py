"""Isolated staging workspaces for patch transactions."""

from contextlib import contextmanager
from pathlib import Path
from threading import local
import os
import stat
import tempfile

from app.services.build_engine.workspace import (
    BuildWorkspaceError,
    _copy_source_safely,
    _validate_tree,
)


class PatchTransactionError(ValueError):
    """Patch transaction could not be safely prepared."""


def _validate_workspace_path(workspace: Path) -> Path:
    """Reject missing directories and symlink components."""

    root = workspace.absolute()

    if ".." in root.parts or root == Path("/"):
        raise PatchTransactionError(
            "Unsafe workspace path."
        )

    current = Path("/")

    for component in root.parts[1:]:
        current = current / component

        try:
            info = current.lstat()

        except OSError as exc:
            raise PatchTransactionError(
                "Workspace path is not accessible."
            ) from exc

        if not stat.S_ISDIR(info.st_mode):
            raise PatchTransactionError(
                "Unsafe workspace directory component."
            )

    return root


def validate_staged_workspace(workspace: Path) -> None:
    """Reject unsafe files before transaction publication."""

    root = _validate_workspace_path(
        Path(workspace)
    )

    def walk_error(exc):
        raise exc

    try:
        _validate_tree(root)

        for directory, directories, files in os.walk(
            root,
            followlinks=False,
            onerror=walk_error,
        ):
            base = Path(directory)

            for name in directories + files:
                entry = base / name
                info = entry.lstat()

                if name.casefold() in {
                    ".git", ".svn", ".hg"
                }:
                    raise PatchTransactionError(
                        "Repository metadata is not allowed."
                    )

                if stat.S_ISDIR(info.st_mode):
                    continue

                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_nlink != 1
                    or info.st_mode & (
                        stat.S_ISUID | stat.S_ISGID
                    )
                ):
                    raise PatchTransactionError(
                        "Unsafe staged workspace entry."
                    )

    except (OSError, BuildWorkspaceError) as exc:
        raise PatchTransactionError(
            "Staged workspace validation failed."
        ) from exc


_staging_state = local()


def _staging_registry():
    pid = os.getpid()

    if getattr(_staging_state, "pid", None) != pid:
        _staging_state.pid = pid
        _staging_state.entries = {}

    return _staging_state.entries


def _staging_identity(path):
    path = _validate_workspace_path(Path(path))
    info = path.stat()
    parent = path.parent.stat()

    return (
        parent.st_dev,
        parent.st_ino,
        info.st_dev,
        info.st_ino,
    )


@contextmanager
def _register_staging_workspace(root, staged):
    entries = _staging_registry()
    key = str(staged)

    if key in entries:
        raise PatchTransactionError(
            "Staging workspace already registered."
        )

    entries[key] = (
        str(root),
        _staging_identity(root),
        _staging_identity(staged),
    )

    try:
        yield staged
    finally:
        entries.pop(key, None)


def require_registered_staging(root, staged):
    root = _validate_workspace_path(Path(root))
    staged = _validate_workspace_path(Path(staged))

    expected = (
        str(root),
        _staging_identity(root),
        _staging_identity(staged),
    )

    if _staging_registry().get(str(staged)) != expected:
        raise PatchTransactionError(
            "Unregistered or changed staging workspace."
        )


@contextmanager
def stage_patch_workspace(workspace: Path):
    """Yield an isolated copy and discard it on context exit.

    The original workspace is never modified.
    Publication is deliberately handled separately.
    """

    root = _validate_workspace_path(
        Path(workspace)
    )

    try:
        _validate_tree(root)

        with tempfile.TemporaryDirectory(
            prefix=".patch-transaction-",
            dir=root.parent,
        ) as temporary:

            staged = Path(temporary) / "workspace"

            _copy_source_safely(
                root, staged
            )

            validate_staged_workspace(staged)

            with _register_staging_workspace(root, staged):
                yield staged

    except (OSError, BuildWorkspaceError) as exc:
        raise PatchTransactionError(
            "Patch workspace transaction failed."
        ) from exc
