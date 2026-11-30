"""Read-only discovery of target toolchain sysroots."""

from dataclasses import dataclass
from pathlib import Path
import os


class SysrootError(ValueError):
    pass


@dataclass(frozen=True)
class SysrootLayout:
    toolchain_root: Path
    sysroot: Path
    detection: str
    include_dirs: tuple[Path, ...]
    library_dirs: tuple[Path, ...]
    pkgconfig_dirs: tuple[Path, ...]


def safe_directory(root, relative):
    relative = Path(relative)

    if relative.is_absolute() or ".." in relative.parts:
        raise SysrootError("Unsafe directory path")

    try:
        candidate = (root / relative).resolve(
            strict=False
        )

        candidate.relative_to(root)

        if candidate.is_dir():
            return candidate

    except (OSError, ValueError, RuntimeError) as exc:
        raise SysrootError(
            "Directory escapes toolchain"
        ) from exc

    return None


def unique_directories(root, paths):
    result = []

    for relative in paths:
        directory = safe_directory(root, relative)

        if directory is not None:
            if directory not in result:
                result.append(directory)

    return tuple(result)


def discover_sysroot(
    toolchain_root,
    *,
    configured_sysroot="",
):
    if not isinstance(configured_sysroot, str):
        raise SysrootError("Invalid configured sysroot")

    if "\x00" in configured_sysroot:
        raise SysrootError("Invalid configured sysroot")

    try:
        original = Path(toolchain_root)

        if original.is_symlink():
            raise SysrootError(
                "Symlink toolchain root"
            )

        root = original.resolve(strict=True)

    except (OSError, TypeError, RuntimeError) as exc:
        raise SysrootError(
            "Invalid toolchain root"
        ) from exc

    if not root.is_dir() or root == Path("/"):
        raise SysrootError("Invalid toolchain directory")

    if configured_sysroot.strip():
        sysroot = safe_directory(
            root, configured_sysroot.strip()
        )

        if sysroot is None:
            raise SysrootError(
                "Configured sysroot not found"
            )

        detection = "configured"

    else:
        candidates = []

        direct = safe_directory(root, "sysroot")

        if direct is not None:
            candidates.append(direct)

        with os.scandir(root) as entries:
            for entry in entries:
                if not entry.is_dir(
                    follow_symlinks=False
                ):
                    continue

                candidate = safe_directory(
                    root,
                    Path(entry.name) / "sysroot",
                )

                if (
                    candidate is not None
                    and candidate not in candidates
                ):
                    candidates.append(candidate)

        if not candidates:
            raise SysrootError("No sysroot found")

        if len(candidates) != 1:
            raise SysrootError(
                "Multiple sysroots found"
            )

        sysroot = candidates[0]
        detection = "automatic"

    include_dirs = unique_directories(
        sysroot,
        ("usr/include", "include"),
    )

    library_dirs = unique_directories(
        sysroot,
        (
            "usr/lib",
            "lib",
            "usr/lib64",
            "lib64",
            "usr/lib32",
            "lib32",
        ),
    )

    pkgconfig_dirs = unique_directories(
        sysroot,
        (
            "usr/lib/pkgconfig",
            "lib/pkgconfig",
            "usr/lib64/pkgconfig",
            "lib64/pkgconfig",
            "usr/lib32/pkgconfig",
            "lib32/pkgconfig",
            "usr/share/pkgconfig",
        ),
    )

    return SysrootLayout(
        toolchain_root=root,
        sysroot=sysroot,
        detection=detection,
        include_dirs=include_dirs,
        library_dirs=library_dirs,
        pkgconfig_dirs=pkgconfig_dirs,
    )
