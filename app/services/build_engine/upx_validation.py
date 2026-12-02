"""Validate compressed OSCam artifacts and bind their exact identity."""

import os
import subprocess
from pathlib import Path

from .upx_identity import (
    ArtifactIdentity,
    capture_workspace_identity,
    require_artifact_identity,
)


UPX_EXECUTABLE = Path("/usr/local/bin/upx")


def validate_compressed_artifact(
    workspace_fd: int,
    name: str,
    *,
    abort_requested=None,
    verification_runner=None,
) -> ArtifactIdentity:
    """Return the identity of an artifact that passes UPX verification."""

    expected = capture_workspace_identity(
        workspace_fd,
        name,
    )

    directory_fd = None

    try:
        if expected.location == "Distribution":
            directory_fd = os.open(
                "Distribution",
                os.O_RDONLY
                | os.O_DIRECTORY
                | os.O_NOFOLLOW,
                dir_fd=workspace_fd,
            )
        else:
            directory_fd = os.dup(workspace_fd)

        fd = os.open(
            name,
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_NONBLOCK,
            dir_fd=directory_fd,
        )

        try:
            require_artifact_identity(
                fd,
                expected,
                name=name,
                location=expected.location,
            )

            if capture_workspace_identity(
                workspace_fd, name
            ) != expected:
                raise ValueError(
                    "Artifact changed before UPX verification"
                )

            executable = UPX_EXECUTABLE.resolve(
                strict=True
            )

            if (
                executable != UPX_EXECUTABLE
                or not executable.is_file()
                or not os.access(executable, os.X_OK)
            ):
                raise ValueError(
                    "Invalid UPX executable"
                )

            from .upx_supervision import (
                run_supervised_verification,
            )

            verify = (
                run_supervised_verification
                if verification_runner is None
                else verification_runner
            )
            if not callable(verify):
                raise TypeError("Invalid UPX verification runner.")

            verify(
                [
                    str(executable),
                    "-t",
                    f"/proc/self/fd/{directory_fd}/{name}",
                ],
                directory_fd=directory_fd,
                timeout_seconds=15.0,
                abort_requested=abort_requested,
            )

            require_artifact_identity(
                fd,
                expected,
                name=name,
                location=expected.location,
            )

            if capture_workspace_identity(
                workspace_fd, name
            ) != expected:
                raise ValueError(
                    "Artifact changed after UPX verification"
                )

            return expected

        finally:
            os.close(fd)

    finally:
        if directory_fd is not None:
            os.close(directory_fd)
