"""Read-only discovery of OSCam binaries inside a build workspace."""

import hashlib
import os
import stat
from pathlib import Path


def discover_oscam_artifacts(workspace: Path) -> list[dict]:
    """Return verified OSCam binary metadata without following symlinks."""
    workspace = Path(workspace)
    directory = workspace / "Distribution"

    try:
        directory_info = directory.lstat()
    except FileNotFoundError:
        return []

    if not stat.S_ISDIR(directory_info.st_mode):
        raise ValueError("Distribution must be a real directory.")

    artifacts = []

    with os.scandir(directory) as entries:
        for entry in entries:
            if not entry.name.startswith("oscam-"):
                continue

            if not entry.is_file(follow_symlinks=False):
                continue

            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK

            try:
                fd = os.open(entry.path, flags)
            except OSError as exc:
                raise ValueError(
                    f"Cannot safely open artifact: {entry.name}"
                ) from exc

            try:
                info = os.fstat(fd)

                if not stat.S_ISREG(info.st_mode):
                    raise ValueError(
                        f"Artifact is not a regular file: {entry.name}"
                    )

                digest = hashlib.sha256()
                size = 0

                with os.fdopen(os.dup(fd), "rb") as stream:
                    while chunk := stream.read(1024 * 1024):
                        digest.update(chunk)
                        size += len(chunk)

                artifacts.append({
                    "filename": entry.name,
                    "size": size,
                    "sha256": digest.hexdigest(),
                })
            finally:
                os.close(fd)

    return sorted(artifacts, key=lambda item: item["filename"])
