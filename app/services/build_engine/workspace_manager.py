"""Bind an isolated source workspace to an existing build session."""

import os
import shutil

from app.services.source_manager.locking import (
    managed_checkout_lock,
    SourceLockError,
)
from app.services.source_manager.revisions import (
    get_git_head_commit,
)

from app.services.build_engine.version_info import (
    read_oscam_version,
)
import stat
from contextlib import contextmanager
from pathlib import Path

from app.core import config
from app.services.build_engine.monitor import BuildLogMonitor
from app.services.build_engine.source_resolver import resolve_build_source
from app.services.build_engine.workspace import prepare_build_workspace


def _cleanup_unassigned_workspace(
    workspace, build_id, identity
):
    """Remove only the newly created, identified workspace."""
    if identity is None:
        return False

    root = Path(
        config.WORKSPACE_DIR
    ).expanduser().absolute()

    if (
        not isinstance(build_id, str)
        or len(build_id) != 32
        or any(c not in "0123456789abcdef" for c in build_id)
        or Path(workspace) != root / build_id
        or not shutil.rmtree.avoids_symlink_attacks
    ):
        return False

    flags = (
        os.O_RDONLY
        | os.O_DIRECTORY
        | os.O_NOFOLLOW
        | os.O_CLOEXEC
    )

    fd = os.open("/", flags)

    try:
        for component in root.parts[1:]:
            child = os.open(
                component, flags, dir_fd=fd
            )
            os.close(fd)
            fd = child

        try:
            info = os.stat(
                build_id,
                dir_fd=fd,
                follow_symlinks=False,
            )
        except FileNotFoundError:
            return True

        if (
            not stat.S_ISDIR(info.st_mode)
            or (info.st_dev, info.st_ino) != identity
        ):
            return False

        shutil.rmtree(build_id, dir_fd=fd)
        return True

    finally:
        os.close(fd)


class BuildWorkspaceManager:
    def __init__(self, monitor: BuildLogMonitor):
        self.monitor = monitor

    def validate_workspace(self, build_id: str) -> Path:
        """Validate the persisted workspace before managed execution."""
        session = self.monitor.get_session(build_id)
        stored = session.get("workspace_path")

        if not stored or not isinstance(stored, str):
            raise ValueError("Build session has no assigned workspace.")

        root = Path(config.WORKSPACE_DIR).expanduser().absolute()
        expected = root / build_id
        candidate = Path(stored).expanduser()

        if not candidate.is_absolute():
            raise ValueError("Workspace path must be absolute.")

        if candidate != expected:
            raise ValueError("Workspace path does not match build ID.")

        if root.is_symlink() or candidate.is_symlink():
            raise ValueError("Workspace symlink is not allowed.")

        if not candidate.is_dir():
            raise ValueError("Assigned workspace does not exist.")

        if candidate.resolve(strict=True) != expected:
            raise ValueError("Workspace resolves outside expected location.")

        return candidate

    @contextmanager
    def open_workspace(self, build_id: str):
        """Hold a verified workspace directory open for managed execution."""
        session = self.monitor.get_session(build_id)

        if session["status"] != "running":
            raise ValueError("Build session is not running.")

        stored = session.get("workspace_path")
        if not isinstance(stored, str) or not stored:
            raise ValueError("Build session has no assigned workspace.")

        root = Path(config.WORKSPACE_DIR).expanduser().absolute()
        expected = root / build_id

        if (
            not isinstance(build_id, str)
            or len(build_id) != 32
            or any(char not in "0123456789abcdef" for char in build_id)
            or Path(stored) != expected
        ):
            raise ValueError("Workspace path does not match build ID.")

        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        root_fd = os.open("/", flags)
        try:
            for component in root.parts[1:]:
                next_fd = os.open(component, flags, dir_fd=root_fd)
                os.close(root_fd)
                root_fd = next_fd

            workspace_fd = os.open(build_id, flags, dir_fd=root_fd)
            try:
                root_info = os.fstat(root_fd)
                workspace_info = os.fstat(workspace_fd)

                if (
                    not stat.S_ISDIR(root_info.st_mode)
                    or not stat.S_ISDIR(workspace_info.st_mode)
                ):
                    raise ValueError("Workspace is not a directory.")

                yield workspace_fd
            finally:
                os.close(workspace_fd)
        finally:
            os.close(root_fd)

    def prepare(self, build_id: str) -> dict:
        """Coordinate workspace creation with managed source operations."""
        try:
            with managed_checkout_lock():
                return self._prepare_locked(build_id)
        except SourceLockError as exc:
            raise ValueError(
                "Source checkout operation is busy or unavailable."
            ) from exc

    def _prepare_locked(self, build_id: str) -> dict:
        session = self.monitor.get_session(build_id)

        if session["status"] != "running":
            raise ValueError("Build session is no longer running.")
        if session.get("workspace_path") is not None:
            raise ValueError("Build workspace is already assigned.")

        source_id = session.get("source_id")
        if not source_id:
            raise ValueError("Build session has no source ID.")

        source_path = resolve_build_source(source_id)

        git_marker = source_path / ".git"

        def read_identity():
            if git_marker.is_symlink():
                raise ValueError("Git metadata symlink is not allowed.")

            if git_marker.exists():
                return get_git_head_commit(source_path)

            return None

        before = read_identity()

        source_sha256 = None

        def capture_fingerprint(value):
            nonlocal source_sha256
            source_sha256 = value

        workspace = prepare_build_workspace(
            build_id,
            source_path,
            on_verified=capture_fingerprint,
        )

        identity = None

        if source_sha256 is not None:
            info = workspace.lstat()

            if stat.S_ISDIR(info.st_mode):
                identity = (info.st_dev, info.st_ino)

        try:
            after = read_identity()

            if before != after:
                raise ValueError(
                    "Source commit changed during workspace preparation."
                )

            return self.monitor.assign_workspace(
                build_id,
                str(workspace),
                source_commit=before[:8] if before else None,
                source_commit_full=before,
                source_sha256=source_sha256,
            )

        except BaseException as exc:
            if identity is not None:
                try:
                    current = self.monitor.get_session(
                        build_id
                    )

                    if current.get("workspace_path") is None:
                        removed = _cleanup_unassigned_workspace(
                            workspace, build_id, identity
                        )

                        if not removed:
                            exc.add_note(
                                "Workspace cleanup refused."
                            )

                except Exception as cleanup_error:
                    exc.add_note(
                        "Workspace cleanup failed: "
                        + str(cleanup_error)
                    )

            raise
