"""Read-only inventory of target libraries."""

from dataclasses import dataclass, asdict
from pathlib import Path
import os
import re
import stat


class LibraryInventoryError(ValueError):
    """Invalid or unsafe library inventory."""


@dataclass(frozen=True)
class LibraryFile:
    name: str
    relative_path: str
    kind: str
    size_bytes: int
    link_target: str | None = None

    def to_dict(self):
        return asdict(self)


_STATIC = re.compile(r"lib[^/]+[.]a")
_SHARED = re.compile(r"lib[^/]+[.]so(?:[.][0-9]+)*")


def library_kind(name):
    if _STATIC.fullmatch(name):
        return "static"

    if _SHARED.fullmatch(name):
        return "shared"

    return None


def scan_library_inventory(sysroot, *, max_entries=100000):
    """Discover libraries without executing target programs."""

    if type(max_entries) is not int or max_entries <= 0:
        raise LibraryInventoryError("Invalid inventory limit.")

    root = Path(os.path.abspath(sysroot))

    for component in (*reversed(root.parents), root):
        if component.is_symlink():
            raise LibraryInventoryError("Unsafe sysroot path.")

    if not root.is_dir():
        raise LibraryInventoryError("Sysroot is not a directory.")

    results = []
    visited = 0

    def walk_error(error):
        raise LibraryInventoryError(
            "Cannot read library inventory."
        ) from error

    for directory, dirs, files in os.walk(
        root,
        followlinks=False,
        onerror=walk_error,
    ):
        dirs.sort()
        files.sort()

        visited += len(dirs) + len(files)

        if visited > max_entries:
            raise LibraryInventoryError(
                "Inventory entry limit exceeded."
            )

        for filename in files:
            kind = library_kind(filename)

            if kind is None:
                continue

            path = Path(directory) / filename
            info = path.lstat()
            relative = path.relative_to(root).as_posix()

            if stat.S_ISLNK(info.st_mode):
                target = os.readlink(path)

                if os.path.isabs(target):
                    raise LibraryInventoryError(
                        "Absolute library symlink: " + relative
                    )

                try:
                    resolved = path.resolve(strict=True)
                    resolved.relative_to(root)
                except (OSError, ValueError, RuntimeError) as exc:
                    raise LibraryInventoryError(
                        "Unsafe library symlink: " + relative
                    ) from exc

                if not resolved.is_file():
                    raise LibraryInventoryError(
                        "Invalid library symlink: " + relative
                    )

                results.append(
                    LibraryFile(
                        filename,
                        relative,
                        kind,
                        0,
                        target,
                    )
                )

            elif stat.S_ISREG(info.st_mode):
                results.append(
                    LibraryFile(
                        filename,
                        relative,
                        kind,
                        info.st_size,
                    )
                )

            else:
                raise LibraryInventoryError(
                    "Unsupported library file: " + relative
                )

    return tuple(
        sorted(results, key=lambda item: item.relative_path)
    )
