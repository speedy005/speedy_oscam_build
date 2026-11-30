"""Extract verified releases into private staging storage."""

from contextlib import contextmanager
from pathlib import Path
import hashlib
import os
import stat
import tarfile
import tempfile

from installer import release_archive as policy
from installer.release_archive import (
    ReleaseArchiveError,
    inspect_release_archive,
)


def _require_private_directory(path):
    if (
        not isinstance(path, Path)
        or not path.is_absolute()
        or path == Path("/")
        or ".." in path.parts
        or path.resolve() != path
    ):
        raise ReleaseArchiveError("Unsafe staging directory.")

    info = path.lstat()

    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.geteuid()
        or stat.S_IMODE(info.st_mode) != 0o700
    ):
        raise ReleaseArchiveError(
            "Staging directory must be private."
        )


def _copy_archive(source, target):
    digest = hashlib.sha256()
    total = 0

    fd = os.open(
        source,
        os.O_RDONLY
        | os.O_NOFOLLOW
        | os.O_NONBLOCK
        | os.O_CLOEXEC,
    )

    with os.fdopen(fd, "rb") as incoming:
        info = os.fstat(incoming.fileno())

        if (
            not stat.S_ISREG(info.st_mode)
            or not 0 < info.st_size <= policy.MAX_ARCHIVE_BYTES
        ):
            raise ReleaseArchiveError("Invalid source archive.")

        with target.open("xb") as outgoing:
            os.fchmod(outgoing.fileno(), 0o600)

            while chunk := incoming.read(1024 * 1024):
                total += len(chunk)

                if total > policy.MAX_ARCHIVE_BYTES:
                    raise ReleaseArchiveError(
                        "Archive size limit exceeded."
                    )

                digest.update(chunk)
                outgoing.write(chunk)

            outgoing.flush()
            os.fsync(outgoing.fileno())

    return digest.hexdigest()


def _extract_verified(snapshot, destination, report):
    extracted = set()
    directories = set()
    total = 0

    with tarfile.open(snapshot, "r|gz") as archive:
        for index, member in enumerate(archive, 1):
            if index > policy.MAX_MEMBERS:
                raise ReleaseArchiveError(
                    "Archive entry limit exceeded."
                )

            relative = policy._member_path(member.name)

            if member.type not in (
                tarfile.REGTYPE,
                tarfile.AREGTYPE,
                tarfile.DIRTYPE,
            ) or member.sparse is not None:
                raise ReleaseArchiveError(
                    "Unsupported archive member."
                )

            if member.mode & 0o7000:
                raise ReleaseArchiveError(
                    "Unsafe member permissions."
                )

            if not relative:
                if not member.isdir() or member.size != 0:
                    raise ReleaseArchiveError(
                        "Invalid release root."
                    )
                continue

            target = destination / relative

            if not target.is_relative_to(destination):
                raise ReleaseArchiveError(
                    "Extraction path escaped staging."
                )

            if member.isdir():
                if (
                    relative not in report.directories
                    or relative in directories
                    or member.size != 0
                ):
                    raise ReleaseArchiveError(
                        "Unexpected archive directory."
                    )

                target.mkdir(
                    parents=True,
                    exist_ok=True,
                    mode=0o700,
                )

                directories.add(relative)
                continue

            if (
                relative not in report.files
                or relative in extracted
                or not 0 <= member.size <= policy.MAX_FILE_BYTES
            ):
                raise ReleaseArchiveError(
                    "Unexpected archive file."
                )

            total += member.size

            if total > policy.MAX_EXTRACTED_BYTES:
                raise ReleaseArchiveError(
                    "Extraction size limit exceeded."
                )

            target.parent.mkdir(
                parents=True,
                exist_ok=True,
                mode=0o700,
            )

            content = archive.extractfile(member)

            if content is None:
                raise ReleaseArchiveError(
                    "Missing archive content."
                )

            with content:
                with target.open("xb") as output:
                    os.fchmod(output.fileno(), 0o600)

                    remaining = member.size

                    while remaining:
                        chunk = content.read(
                            min(remaining, 1024 * 1024)
                        )

                        if not chunk:
                            raise ReleaseArchiveError(
                                "Truncated archive member."
                            )

                        output.write(chunk)
                        remaining -= len(chunk)

                    if relative in ("start.sh", "install.sh"):
                        os.fchmod(output.fileno(), 0o700)

                    output.flush()
                    os.fsync(output.fileno())

            extracted.add(relative)

    if (
        extracted != set(report.files)
        or directories != set(report.directories)
        or total != report.extracted_bytes
    ):
        raise ReleaseArchiveError(
            "Extracted release differs from verified report."
        )


def _verify_tree(destination, report):
    actual = set()

    for directory, folders, files in os.walk(
        destination,
        followlinks=False,
    ):
        parent = Path(directory)

        for name in folders:
            path = parent / name
            info = path.lstat()

            if (
                not stat.S_ISDIR(info.st_mode)
                or info.st_uid != os.geteuid()
            ):
                raise ReleaseArchiveError(
                    "Unsafe extracted directory."
                )

        for name in files:
            path = parent / name
            info = path.lstat()

            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_uid != os.geteuid()
                or info.st_mode & 0o077
            ):
                raise ReleaseArchiveError(
                    "Unsafe extracted file."
                )

            actual.add(
                path.relative_to(destination).as_posix()
            )

    if actual != set(report.files):
        raise ReleaseArchiveError(
            "Extracted file inventory mismatch."
        )


@contextmanager
def staged_release(
    archive: Path,
    expected_sha256: str,
    *,
    staging_parent: Path,
):
    """Yield a verified temporary release, never install it."""

    expected = policy._validate_digest(expected_sha256)

    try:
        _require_private_directory(staging_parent)
    except OSError as exc:
        raise ReleaseArchiveError(
            "Staging directory unavailable."
        ) from exc

    with tempfile.TemporaryDirectory(
        prefix=".speedy-release-",
        dir=staging_parent,
    ) as temporary:

        root = Path(temporary)
        snapshot = root / "release.tar.gz"
        destination = root / policy.RELEASE_ROOT

        try:
            actual = _copy_archive(archive, snapshot)

            if actual != expected:
                raise ReleaseArchiveError(
                    "Copied archive SHA256 mismatch."
                )

            report = inspect_release_archive(
                snapshot,
                expected,
            )

            destination.mkdir(mode=0o700)

            _extract_verified(
                snapshot,
                destination,
                report,
            )

            _verify_tree(destination, report)

            if inspect_release_archive(
                snapshot, expected
            ) != report:
                raise ReleaseArchiveError(
                    "Archive changed during extraction."
                )

        except (OSError, tarfile.TarError, EOFError) as exc:
            raise ReleaseArchiveError(
                "Release extraction failed."
            ) from exc

        yield destination, report
