"""Deterministic fingerprints of isolated source trees."""

import hashlib
import os
import stat
from pathlib import Path


class SourceFingerprintError(ValueError):
    """Source tree could not be fingerprinted safely."""


EXCLUDED = {".git", ".svn"}

MAX_ENTRIES = 100_000
MAX_BYTES = 4 * 1024**3
MAX_DEPTH = 128

DIRECTORY_FLAGS = (
    os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
)

FILE_FLAGS = (
    os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
)


def identity(info):
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def fingerprint_source_tree(root: Path) -> str:
    """Hash names, contents, directory structure and executable bits."""
    digest = hashlib.sha256()
    digest.update(b"speedy-source-tree-v1\\0")

    entries_count = 0
    total_bytes = 0

    def record(kind, name):
        encoded = os.fsencode(name)

        digest.update(kind)
        digest.update(len(encoded).to_bytes(8, "big"))
        digest.update(encoded)

    def walk(fd, depth):
        nonlocal entries_count, total_bytes

        if depth > MAX_DEPTH:
            raise SourceFingerprintError(
                "Source tree depth limit exceeded."
            )

        initial = os.fstat(fd)

        with os.scandir(fd) as entries:
            names = sorted(
                entry.name for entry in entries
                if entry.name not in EXCLUDED
            )

        for name in names:
            entries_count += 1

            if entries_count > MAX_ENTRIES:
                raise SourceFingerprintError(
                    "Source tree entry limit exceeded."
                )

            info = os.stat(
                name,
                dir_fd=fd,
                follow_symlinks=False,
            )

            if stat.S_ISDIR(info.st_mode):
                record(b"D", name)

                child = os.open(
                    name, DIRECTORY_FLAGS, dir_fd=fd
                )

                try:
                    if identity(os.fstat(child)) != identity(info):
                        raise SourceFingerprintError(
                            "Source directory changed."
                        )

                    walk(child, depth + 1)

                finally:
                    os.close(child)

                digest.update(b"E")

            elif stat.S_ISREG(info.st_mode):
                record(b"F", name)

                file_fd = os.open(
                    name, FILE_FLAGS, dir_fd=fd
                )

                try:
                    opened = os.fstat(file_fd)

                    if identity(opened) != identity(info):
                        raise SourceFingerprintError(
                            "Source file changed."
                        )

                    total_bytes += opened.st_size

                    if total_bytes > MAX_BYTES:
                        raise SourceFingerprintError(
                            "Source tree size limit exceeded."
                        )

                    digest.update(
                        (opened.st_mode & 0o111).to_bytes(
                            2, "big"
                        )
                    )

                    digest.update(
                        opened.st_size.to_bytes(8, "big")
                    )

                    remaining = opened.st_size

                    while remaining:
                        chunk = os.read(
                            file_fd,
                            min(1024 * 1024, remaining),
                        )

                        if not chunk:
                            raise SourceFingerprintError(
                                "Source file truncated."
                            )

                        digest.update(chunk)
                        remaining -= len(chunk)

                    if os.read(file_fd, 1):
                        raise SourceFingerprintError(
                            "Source file grew."
                        )

                    if identity(os.fstat(file_fd)) != identity(opened):
                        raise SourceFingerprintError(
                            "Source file changed during hashing."
                        )

                finally:
                    os.close(file_fd)

            else:
                raise SourceFingerprintError(
                    "Symlink or special source file rejected."
                )

            current = os.stat(
                name,
                dir_fd=fd,
                follow_symlinks=False,
            )

            if identity(current) != identity(info):
                raise SourceFingerprintError(
                    "Source tree entry changed."
                )

        if identity(os.fstat(fd)) != identity(initial):
            raise SourceFingerprintError(
                "Source directory changed during hashing."
            )

    fd = os.open(root, DIRECTORY_FLAGS)

    try:
        walk(fd, 0)

        if identity(os.fstat(fd)) != identity(
            os.stat(root, follow_symlinks=False)
        ):
            raise SourceFingerprintError(
                "Source root changed."
            )

        return digest.hexdigest()

    finally:
        os.close(fd)
