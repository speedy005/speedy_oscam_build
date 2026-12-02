"""Publish artifacts only from successfully completed managed builds."""

import os
import re
import stat
from pathlib import Path

from app.services.build_engine.monitor import BuildLogMonitor
from app.services.build_engine.publisher import (
    publish_binary,
    archive_published_binary,
)
from app.services.build_engine.workspace_manager import BuildWorkspaceManager
from .upx_identity import (
    ArtifactIdentity,
    require_artifact_identity,
)


_BINARY_NAME = re.compile(r"oscam-[A-Za-z0-9_.+@-]{1,200}\Z")


def publish_successful_build(
    monitor: BuildLogMonitor,
    build_id: str,
    binary_name: str,
    *,
    destination_dir: Path | None = None,
    keep_debug: bool = False,
    keep_list_smargo: bool = False,
    archive_binary: bool = True,
    expected_identity: ArtifactIdentity | None = None,
) -> Path:
    """Publish one verified workspace binary after a successful build."""
    if not isinstance(binary_name, str) or not _BINARY_NAME.fullmatch(binary_name):
        raise ValueError("Ungültiger OSCam-Dateiname.")

    if type(keep_debug) is not bool:
        raise ValueError("Ungültige Debug-Einstellung.")

    if type(archive_binary) is not bool:
        raise ValueError("Ungültige Archiv-Einstellung.")

    if type(keep_list_smargo) is not bool:
        raise ValueError("Ungültige List-Smargo-Einstellung.")

    if expected_identity is not None:
        if type(expected_identity) is not ArtifactIdentity:
            raise ValueError("Invalid verified artifact identity")
        if expected_identity.name != binary_name:
            raise ValueError("Verified artifact filename mismatch")

    session = monitor.get_session(build_id)
    if session["status"] != "success":
        raise ValueError("Nur erfolgreiche Builds dürfen veröffentlicht werden.")

    manager = BuildWorkspaceManager(monitor)
    workspace = manager.validate_workspace(build_id)

    # Revalidate the exact source using a pinned directory descriptor.
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    workspace_fd = os.open(workspace, directory_flags)

    try:
        workspace_info = os.fstat(workspace_fd)
        if not stat.S_ISDIR(workspace_info.st_mode):
            raise ValueError("Ungültiger Build-Workspace.")

        # Prefer the OSCam Distribution directory, then the workspace root.
        # Both locations are opened relative to the pinned workspace.
        locations = []

        try:
            distribution_fd = os.open(
                "Distribution",
                directory_flags,
                dir_fd=workspace_fd,
            )
        except FileNotFoundError:
            distribution_fd = None

        if distribution_fd is not None:
            locations.append(distribution_fd)

        locations.append(workspace_fd)

        try:
            for directory_fd in locations:
                try:
                    binary_fd = os.open(
                        binary_name,
                        os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                        dir_fd=directory_fd,
                    )
                except FileNotFoundError:
                    continue

                try:
                    binary_info = os.fstat(binary_fd)
                    if not stat.S_ISREG(binary_info.st_mode):
                        raise ValueError(
                            "Build-Ausgabe ist keine reguläre Datei."
                        )

                    identity_options = {}

                    if expected_identity is not None:
                        location = (
                            "Distribution"
                            if directory_fd == distribution_fd
                            else "."
                        )

                        require_artifact_identity(
                            binary_fd,
                            expected_identity,
                            name=binary_name,
                            location=location,
                        )

                        identity_options["expected_identity"] = (
                            expected_identity
                        )

                    published = publish_binary(
                        binary_fd,
                        binary_name,
                        destination_dir=destination_dir,
                        **identity_options,
                    )

                    if archive_binary:
                        archive_published_binary(
                            published,
                            published.parent / "archive",
                        )

                    if keep_debug:
                        _publish_debug_binary(
                            directory_fd,
                            binary_name,
                            published.parent,
                            archive_binary=archive_binary,
                        )

                    if keep_list_smargo:
                        _publish_list_smargo(
                            directory_fd,
                            published.parent,
                            archive_binary=archive_binary,
                        )

                    return published
                finally:
                    os.close(binary_fd)

            raise FileNotFoundError(
                f"OSCam-Binärdatei im Workspace nicht gefunden: {binary_name}"
            )
        finally:
            if distribution_fd is not None:
                os.close(distribution_fd)
    finally:
        os.close(workspace_fd)


def _publish_debug_binary(
    directory_fd: int,
    binary_name: str,
    destination_dir: Path,
    *,
    archive_binary: bool = True,
) -> Path | None:
    """Publish an optional debug companion from the same workspace."""
    debug_name = binary_name + ".debug"

    if not _BINARY_NAME.fullmatch(debug_name):
        raise ValueError("Ungültiger Debug-Dateiname.")

    try:
        debug_fd = os.open(
            debug_name,
            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
            dir_fd=directory_fd,
        )
    except FileNotFoundError:
        return None

    try:
        info = os.fstat(debug_fd)

        if (
            not stat.S_ISREG(info.st_mode)
            or not 0 < info.st_size <= 512 * 1024 * 1024
        ):
            raise ValueError("Ungültige Debug-Datei.")

        published = publish_binary(
            debug_fd,
            debug_name,
            destination_dir=destination_dir,
        )

        if archive_binary:
            archive_published_binary(
                published,
                published.parent / "archive",
            )

        return published
    finally:
        os.close(debug_fd)


def _publish_list_smargo(
    directory_fd: int,
    destination_dir: Path,
    *,
    archive_binary: bool = True,
) -> Path | None:
    """Publish one unambiguous list_smargo build artifact."""
    pattern = re.compile(
        r"list_smargo-[A-Za-z0-9_.+@-]{1,200}\Z"
    )

    candidates = sorted(
        name for name in os.listdir(directory_fd)
        if pattern.fullmatch(name)
        and not name.endswith(
            (".debug", ".tar.gz", ".tar.xz", ".zip")
        )
    )

    if not candidates:
        return None

    if len(candidates) != 1:
        raise ValueError(
            "Mehrere List-Smargo-Ausgaben gefunden."
        )

    name = candidates[0]

    fd = os.open(
        name,
        os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
        dir_fd=directory_fd,
    )

    try:
        info = os.fstat(fd)

        if (
            not stat.S_ISREG(info.st_mode)
            or not 0 < info.st_size <= 512 * 1024 * 1024
        ):
            raise ValueError("Ungültige List-Smargo-Datei.")

        published = publish_binary(
            fd,
            name,
            destination_dir=destination_dir,
        )

        if archive_binary:
            archive_published_binary(
                published,
                published.parent / "archive",
            )

        return published
    finally:
        os.close(fd)
