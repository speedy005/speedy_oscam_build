"""Prepare isolated build workspaces without modifying source trees."""

from __future__ import annotations

import os
import re
import shutil
import stat
import sys
import uuid
from pathlib import Path
from collections.abc import Callable

from app.core import config
from .source_fingerprint import (
    fingerprint_source_tree,
    SourceFingerprintError,
)
from app.services.source_manager.checkout import (
    SourceCheckoutError,
    publish_checkout_exclusive,
)


_BUILD_ID = re.compile(r"^[0-9a-f]{32}$")
_EXCLUDED = {".git", ".svn"}


class BuildWorkspaceError(Exception):
    """Workspace preparation was rejected or failed."""


def _validate_tree(source: Path) -> None:
    """Reject symlinks and special files before copying."""
    for root, directories, files in os.walk(source, followlinks=False):
        base = Path(root)

        for name in directories + files:
            entry = base / name

            try:
                mode = entry.lstat().st_mode
            except OSError as exc:
                raise BuildWorkspaceError(
                    f"Quelldatei nicht lesbar: {entry}"
                ) from exc

            if stat.S_ISLNK(mode):
                raise BuildWorkspaceError(
                    f"Symlink im Quellbaum nicht erlaubt: {entry}"
                )

            if name in _EXCLUDED and stat.S_ISDIR(mode):
                if name in directories:
                    directories.remove(name)
                continue

            if not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
                raise BuildWorkspaceError(
                    f"Spezialdatei im Quellbaum nicht erlaubt: {entry}"
                )



def _copy_source_safely(source: Path, destination: Path) -> None:
    """Copy regular files using descriptor-relative, no-follow operations."""
    if sys.platform != "linux":
        raise BuildWorkspaceError(
            "Sicheres Workspace-Kopieren benötigt Linux."
        )

    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    file_flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK

    def copy_directory(source_fd: int, target: Path) -> None:
        with os.scandir(source_fd) as entries:
            names = [entry.name for entry in entries]

        for name in names:
            if name in _EXCLUDED:
                continue

            info = os.stat(name, dir_fd=source_fd, follow_symlinks=False)

            if stat.S_ISDIR(info.st_mode):
                child_fd = os.open(
                    name, directory_flags, dir_fd=source_fd
                )
                try:
                    child_info = os.fstat(child_fd)
                    if not stat.S_ISDIR(child_info.st_mode):
                        raise BuildWorkspaceError(
                            "Quellverzeichnis wurde verändert."
                        )

                    child_target = target / name
                    child_target.mkdir()
                    copy_directory(child_fd, child_target)
                finally:
                    os.close(child_fd)

            elif stat.S_ISREG(info.st_mode):
                file_fd = os.open(name, file_flags, dir_fd=source_fd)
                try:
                    opened_info = os.fstat(file_fd)
                    if not stat.S_ISREG(opened_info.st_mode):
                        raise BuildWorkspaceError(
                            "Quelldatei wurde verändert."
                        )

                    output_flags = (
                        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                    )
                    output_fd = os.open(
                        target / name, output_flags, 0o600
                    )
                    try:
                        os.fchmod(
                            output_fd,
                            0o600 | (opened_info.st_mode & 0o111),
                        )
                        with os.fdopen(file_fd, "rb", closefd=False) as reader:
                            with os.fdopen(output_fd, "wb", closefd=False) as writer:
                                shutil.copyfileobj(reader, writer)
                    finally:
                        os.close(output_fd)

                    final_info = os.fstat(file_fd)
                    if (
                        final_info.st_dev != opened_info.st_dev
                        or final_info.st_ino != opened_info.st_ino
                        or final_info.st_size != opened_info.st_size
                        or final_info.st_mtime_ns != opened_info.st_mtime_ns
                        or final_info.st_ctime_ns != opened_info.st_ctime_ns
                    ):
                        raise BuildWorkspaceError(
                            "Quelldatei wurde während des Kopierens verändert."
                        )
                finally:
                    os.close(file_fd)

            else:
                raise BuildWorkspaceError(
                    f"Symlink oder Spezialdatei nicht erlaubt: {name}"
                )

    source_fd = os.open(source, directory_flags)
    try:
        destination.mkdir(parents=False, exist_ok=False)
        copy_directory(source_fd, destination)
    finally:
        os.close(source_fd)


def prepare_build_workspace(
    build_id: str,
    source_path: Path | str,
    *,
    workspace_dir: Path | None = None,
    on_verified: Callable[[str], None] | None = None,
) -> Path:
    """Copy a validated source tree into a new, exclusive workspace."""
    if not isinstance(build_id, str) or not _BUILD_ID.fullmatch(build_id):
        raise BuildWorkspaceError("Ungültige Build-ID.")

    try:
        source = Path(source_path).expanduser().resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise BuildWorkspaceError(
            "Quellverzeichnis nicht erreichbar."
        ) from exc

    if not source.is_dir():
        raise BuildWorkspaceError("Quelle ist kein Verzeichnis.")

    root = Path(
        workspace_dir if workspace_dir is not None else config.WORKSPACE_DIR
    ).expanduser().resolve()

    # Avoid recursive copies if the workspace root lies inside the source.
    if root == source or root.is_relative_to(source):
        raise BuildWorkspaceError(
            "Workspace-Verzeichnis liegt innerhalb der Quelle."
        )

    target = root / build_id

    if target.exists() or target.is_symlink():
        raise BuildWorkspaceError("Build-Workspace existiert bereits.")

    _validate_tree(source)

    root.mkdir(parents=True, exist_ok=True)
    staging = root / f".{build_id}.{uuid.uuid4().hex}.tmp"

    try:
        before = fingerprint_source_tree(source)

        _copy_source_safely(source, staging)

        # Recheck the copy before publishing.
        _validate_tree(staging)

        copied = fingerprint_source_tree(staging)
        after = fingerprint_source_tree(source)

        if before != copied or before != after:
            raise BuildWorkspaceError(
                "Source fingerprint mismatch."
            )

        # Atomic exclusive publication: never replace an existing workspace.
        if on_verified is not None:
            on_verified(before)

        publish_checkout_exclusive(staging, target)

        return target

    except (
        OSError,
        shutil.Error,
        BuildWorkspaceError,
        SourceCheckoutError,
        SourceFingerprintError,
    ) as exc:
        raise BuildWorkspaceError(
            f"Workspace-Vorbereitung fehlgeschlagen: {exc}"
        ) from exc
    finally:
        if staging.exists():
            shutil.rmtree(staging)
