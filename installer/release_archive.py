"""Bounded verification of standalone release archives."""

from dataclasses import dataclass
from pathlib import Path
import hashlib
import hmac
import os
import re
import stat
import tarfile


MAX_ARCHIVE_BYTES = 128 * 1024 * 1024
MAX_EXTRACTED_BYTES = 512 * 1024 * 1024
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_MEMBERS = 20000

RELEASE_ROOT = "speedy_oscam_build"

REQUIRED_FILES = frozenset({
    "VERSION",
    "CHANGELOG.md",
    "requirements.txt",
    "start.sh",
    "app/__init__.py",
    "app/__main__.py",
    "app/launcher.py",
    "app/main.py",
    "app/core/version.py",
})

FORBIDDEN_COMPONENTS = frozenset({
    ".git",
    ".venv",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "legacy_archive",
})

FORBIDDEN_ROOTS = frozenset({
    "data",
    "backups",
    "sources",
    "toolchains",
    "workspaces",
    "downloads",
    "archives",
    "logs",
    "artifacts",
})


class ReleaseArchiveError(ValueError):
    """Release archive cannot be safely accepted."""


@dataclass(frozen=True)
class ArchiveReport:
    sha256: str
    files: tuple[str, ...]
    directories: tuple[str, ...]
    extracted_bytes: int


def _validate_digest(expected):
    if (
        not isinstance(expected, str)
        or re.fullmatch(r"[0-9a-fA-F]{64}", expected) is None
    ):
        raise ReleaseArchiveError("Invalid SHA256 digest.")

    return expected.lower()


def _member_path(name):
    if not isinstance(name, str) or not name:
        raise ReleaseArchiveError("Invalid archive path.")

    if (
        len(name) > 1024
        or chr(92) in name
        or ":" in name
        or any(ord(char) < 32 for char in name)
        or any(ord(char) > 126 for char in name)
    ):
        raise ReleaseArchiveError("Unsafe archive path.")

    parts = name.rstrip("/").split("/")

    if any(
        part in ("", ".", "..")
        or part.endswith((" ", "."))
        or len(part) > 255
        for part in parts
    ):
        raise ReleaseArchiveError("Unsafe path component.")

    if parts[0] != RELEASE_ROOT:
        raise ReleaseArchiveError("Unexpected release root.")

    relative = parts[1:]

    for part in relative:
        folded = part.casefold()

        if (
            folded in FORBIDDEN_COMPONENTS
            or folded == ".env"
            or folded.startswith(".env.")
            or folded.startswith(".speedy-")
            or folded.endswith((".log", ".tmp", ".part"))
            or re.fullmatch(
                r"(con|prn|aux|nul|com[1-9]|lpt[1-9])",
                folded.split(".")[0],
            )
        ):
            raise ReleaseArchiveError(
                "Forbidden archive component."
            )

    if relative and relative[0].casefold() in FORBIDDEN_ROOTS:
        raise ReleaseArchiveError("Runtime data in release.")

    return "/".join(relative)


def inspect_release_archive(
    archive: Path,
    expected_sha256: str,
) -> ArchiveReport:
    """Verify checksum and inspect a gzip TAR without extraction."""

    expected = _validate_digest(expected_sha256)

    if not isinstance(archive, Path):
        raise ReleaseArchiveError("Invalid archive path.")

    descriptor = None

    try:
        descriptor = os.open(
            archive,
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_NONBLOCK
            | os.O_CLOEXEC,
        )

        with os.fdopen(descriptor, "rb") as stream:
            descriptor = None
            initial = os.fstat(stream.fileno())

            if (
                not stat.S_ISREG(initial.st_mode)
                or initial.st_size <= 0
                or initial.st_size > MAX_ARCHIVE_BYTES
            ):
                raise ReleaseArchiveError(
                    "Invalid archive size or type."
                )

            digest = hashlib.sha256()
            remaining = MAX_ARCHIVE_BYTES

            while chunk := stream.read(1024 * 1024):
                remaining -= len(chunk)

                if remaining < 0:
                    raise ReleaseArchiveError(
                        "Archive exceeds size limit."
                    )

                digest.update(chunk)

            actual = digest.hexdigest()

            if not hmac.compare_digest(actual, expected):
                raise ReleaseArchiveError("SHA256 mismatch.")

            stream.seek(0)

            entries = {}
            aliases = {}
            files = set()
            directories = set()
            total = 0

            with tarfile.open(
                fileobj=stream,
                mode="r|gz",
            ) as bundle:

                for index, member in enumerate(bundle, 1):
                    if index > MAX_MEMBERS:
                        raise ReleaseArchiveError(
                            "Too many archive entries."
                        )

                    relative = _member_path(member.name)

                    if member.type not in (
                        tarfile.REGTYPE,
                        tarfile.AREGTYPE,
                        tarfile.DIRTYPE,
                    ) or member.sparse is not None:
                        raise ReleaseArchiveError(
                            "Unsupported archive entry."
                        )

                    if member.mode & 0o7000:
                        raise ReleaseArchiveError(
                            "Unsafe archive permissions."
                        )

                    if relative in entries:
                        raise ReleaseArchiveError(
                            "Duplicate archive entry."
                        )

                    if not relative and not member.isdir():
                        raise ReleaseArchiveError(
                            "Release root must be a directory."
                        )

                    parts = relative.split("/") if relative else []

                    for depth in range(1, len(parts) + 1):
                        prefix = "/".join(parts[:depth])
                        folded = prefix.casefold()

                        previous = aliases.setdefault(
                            folded, prefix
                        )

                        if previous != prefix:
                            raise ReleaseArchiveError(
                                "Case-insensitive path collision."
                            )

                    entries[relative] = (
                        "directory" if member.isdir() else "file"
                    )

                    if member.isdir():
                        if member.size != 0:
                            raise ReleaseArchiveError(
                                "Invalid directory size."
                            )

                        if relative:
                            directories.add(relative)

                        continue

                    if not 0 <= member.size <= MAX_FILE_BYTES:
                        raise ReleaseArchiveError(
                            "Invalid member size."
                        )

                    total += member.size

                    if total > MAX_EXTRACTED_BYTES:
                        raise ReleaseArchiveError(
                            "Extracted size limit exceeded."
                        )

                    content = bundle.extractfile(member)

                    if content is None:
                        raise ReleaseArchiveError(
                            "Missing archive content."
                        )

                    with content:
                        remaining = member.size

                        while remaining:
                            chunk = content.read(
                                min(remaining, 1024 * 1024)
                            )

                            if not chunk:
                                raise ReleaseArchiveError(
                                    "Truncated archive content."
                                )

                            remaining -= len(chunk)

                    files.add(relative)

            for relative in entries:
                parts = relative.split("/")

                for depth in range(1, len(parts)):
                    parent = "/".join(parts[:depth])

                    if parent in files:
                        raise ReleaseArchiveError(
                            "File used as directory."
                        )

            if not REQUIRED_FILES.issubset(files):
                raise ReleaseArchiveError(
                    "Required release files missing."
                )

            final = os.fstat(stream.fileno())

            if (
                initial.st_dev,
                initial.st_ino,
                initial.st_size,
                initial.st_mtime_ns,
                initial.st_ctime_ns,
            ) != (
                final.st_dev,
                final.st_ino,
                final.st_size,
                final.st_mtime_ns,
                final.st_ctime_ns,
            ):
                raise ReleaseArchiveError(
                    "Archive changed during inspection."
                )

            return ArchiveReport(
                sha256=actual,
                files=tuple(sorted(files)),
                directories=tuple(sorted(directories)),
                extracted_bytes=total,
            )

    except (OSError, tarfile.TarError, EOFError) as exc:
        raise ReleaseArchiveError(
            "Release archive inspection failed."
        ) from exc

    finally:
        if descriptor is not None:
            os.close(descriptor)
