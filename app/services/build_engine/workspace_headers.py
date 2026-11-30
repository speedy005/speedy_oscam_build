"""Read regular OSCam workspace headers without following symlinks."""

import os
import stat


def read_workspace_header(workspace_fd: int, filename: str) -> str:
    """Read a top-level header relative to a verified workspace descriptor."""
    if filename not in {"globals.h", "config.h"}:
        raise ValueError("Nicht erlaubter OSCam-Header.")

    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open(filename, flags, dir_fd=workspace_fd)

    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("OSCam-Header ist keine reguläre Datei.")

        if info.st_size > 1024 * 1024:
            raise ValueError("OSCam-Header überschreitet 1 MiB.")

        with os.fdopen(os.dup(fd), "rb") as stream:
            data = stream.read(1024 * 1024 + 1)

        if len(data) > 1024 * 1024:
            raise ValueError("OSCam-Header überschreitet 1 MiB.")

        return data.decode("utf-8", errors="replace")
    finally:
        os.close(fd)
