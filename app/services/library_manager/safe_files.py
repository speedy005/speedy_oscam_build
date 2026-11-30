"""Descriptor-based access to target sysroot files."""

from collections import deque
from dataclasses import dataclass
from pathlib import Path
import hashlib
import os
import stat


class SafeLibraryFileError(ValueError):
    """Unsafe or unsupported target file."""


@dataclass(frozen=True)
class LibraryFileSnapshot:
    requested_path: str
    real_path: str
    size_bytes: int
    sha256: str
    mode: int
    data: bytes


DIRECTORY_FLAGS = (
    os.O_RDONLY
    | os.O_DIRECTORY
    | os.O_NOFOLLOW
)

FILE_FLAGS = (
    os.O_RDONLY
    | os.O_NOFOLLOW
    | os.O_NONBLOCK
)


def validate_path(value):
    if not isinstance(value, str) or not value:
        raise SafeLibraryFileError("Invalid target path.")

    if chr(92) in value or any(
        ord(char) < 32 or ord(char) == 127
        for char in value
    ):
        raise SafeLibraryFileError("Unsafe target path.")

    return value


def open_root(root):
    root = Path(os.path.abspath(root))
    fd = os.open("/", DIRECTORY_FLAGS)

    try:
        for part in root.parts[1:]:
            child = os.open(
                part, DIRECTORY_FLAGS, dir_fd=fd
            )

            os.close(fd)
            fd = child

        return fd

    except BaseException:
        os.close(fd)
        raise


def identity(info):
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def read_target_file(
    sysroot,
    relative_path,
    *,
    max_bytes=128 * 1024**2,
    max_symlinks=40,
):
    """Read a regular file using target-root symlink semantics."""

    if type(max_bytes) is not int or max_bytes <= 0:
        raise SafeLibraryFileError("Invalid file size limit.")

    if type(max_symlinks) is not int or max_symlinks <= 0:
        raise SafeLibraryFileError("Invalid symlink limit.")

    validate_path(relative_path)

    if relative_path.startswith("/"):
        raise SafeLibraryFileError(
            "Expected sysroot-relative file path."
        )

    pending = deque(relative_path.split("/"))
    directories = [open_root(sysroot)]
    resolved = []
    links = 0
    steps = 0

    try:
        while pending:
            steps += 1

            if steps > 4096:
                raise SafeLibraryFileError(
                    "Path resolution limit exceeded."
                )

            part = pending.popleft()

            if part in ("", "."):
                continue

            if part == "..":
                if not resolved:
                    raise SafeLibraryFileError(
                        "Path escapes sysroot."
                    )

                resolved.pop()
                os.close(directories.pop())
                continue

            parent = directories[-1]

            before = os.stat(
                part,
                dir_fd=parent,
                follow_symlinks=False,
            )

            if stat.S_ISLNK(before.st_mode):
                links += 1

                if links > max_symlinks:
                    raise SafeLibraryFileError(
                        "Symlink limit exceeded."
                    )

                target = os.readlink(
                    part, dir_fd=parent
                )

                after = os.stat(
                    part,
                    dir_fd=parent,
                    follow_symlinks=False,
                )

                if identity(before) != identity(after):
                    raise SafeLibraryFileError(
                        "Symlink changed during reading."
                    )

                validate_path(target)

                if target.startswith("/"):
                    while len(directories) > 1:
                        os.close(directories.pop())

                    resolved.clear()

                pending.extendleft(
                    reversed(target.split("/"))
                )

                continue

            if pending:
                if not stat.S_ISDIR(before.st_mode):
                    raise SafeLibraryFileError(
                        "Invalid intermediate directory."
                    )

                child = os.open(
                    part,
                    DIRECTORY_FLAGS,
                    dir_fd=parent,
                )

                if identity(os.fstat(child)) != identity(before):
                    os.close(child)

                    raise SafeLibraryFileError(
                        "Directory changed during opening."
                    )

                directories.append(child)
                resolved.append(part)
                continue

            if not stat.S_ISREG(before.st_mode):
                raise SafeLibraryFileError(
                    "Target is not a regular file."
                )

            fd = os.open(
                part, FILE_FLAGS, dir_fd=parent
            )

            with os.fdopen(fd, "rb") as handle:
                opened = os.fstat(handle.fileno())

                if identity(opened) != identity(before):
                    raise SafeLibraryFileError(
                        "File changed during opening."
                    )

                if opened.st_size > max_bytes:
                    raise SafeLibraryFileError(
                        "File exceeds size limit."
                    )

                data = handle.read(opened.st_size + 1)
                after = os.fstat(handle.fileno())

                current = os.stat(
                    part,
                    dir_fd=parent,
                    follow_symlinks=False,
                )

                if (
                    len(data) != opened.st_size
                    or identity(opened) != identity(after)
                    or identity(opened) != identity(current)
                ):
                    raise SafeLibraryFileError(
                        "File changed during reading."
                    )

                return LibraryFileSnapshot(
                    requested_path=relative_path,
                    real_path="/".join(
                        resolved + [part]
                    ),
                    size_bytes=len(data),
                    sha256=hashlib.sha256(data).hexdigest(),
                    mode=stat.S_IMODE(opened.st_mode),
                    data=data,
                )

        raise SafeLibraryFileError(
            "Target does not identify a regular file."
        )

    finally:
        for fd in reversed(directories):
            os.close(fd)
