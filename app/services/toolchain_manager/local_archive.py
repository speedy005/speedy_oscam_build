"""Provider-independent local toolchain archive verification."""

import hashlib
import os
import re
import stat

from dataclasses import dataclass
from pathlib import Path


MAX_ARCHIVE_BYTES = 8 * 1024 * 1024 * 1024
CHUNK_BYTES = 1024 * 1024


class LocalArchiveError(ValueError):
    """Invalid or unsafe local archive."""


@dataclass(frozen=True)
class LocalArchiveEvidence:
    path: Path
    filename: str
    size_bytes: int
    sha256: str
    verified: bool = True


def verify_local_archive(
    archive_path,
    *,
    expected_sha256,
    expected_size,
    max_bytes=MAX_ARCHIVE_BYTES,
    allowed_suffixes=(".tar.xz", ".tar.bz2"),
):
    """Verify local bytes without extraction or network access."""

    if (
        not isinstance(expected_sha256, str)
        or not re.fullmatch(
            r"[a-fA-F0-9]{64}", expected_sha256
        )
    ):
        raise LocalArchiveError("Invalid expected SHA256.")

    if (
        type(max_bytes) is not int
        or not 0 < max_bytes <= MAX_ARCHIVE_BYTES
    ):
        raise LocalArchiveError("Invalid archive limit.")

    if (
        type(expected_size) is not int
        or not 0 < expected_size <= max_bytes
    ):
        raise LocalArchiveError("Invalid expected archive size.")

    path = Path(archive_path)

    if not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,239}",
        path.name,
    ) or ".." in path.name:
        raise LocalArchiveError("Invalid archive filename.")

    if (
        not isinstance(allowed_suffixes, tuple)
        or not allowed_suffixes
        or any(
            suffix not in {
                ".tar.xz", ".tar.bz2",
                ".tar.gz", ".zip"
            }
            for suffix in allowed_suffixes
        )
    ):
        raise LocalArchiveError("Invalid archive formats.")

    if not path.name.endswith(allowed_suffixes):
        raise LocalArchiveError("Unsupported archive format.")

    flags = (
        os.O_RDONLY
        | os.O_NOFOLLOW
        | os.O_NONBLOCK
        | os.O_CLOEXEC
    )

    fd = os.open(path, flags)

    try:
        before = os.fstat(fd)

        if not stat.S_ISREG(before.st_mode):
            raise LocalArchiveError("Expected regular file.")

        if before.st_size != expected_size:
            raise LocalArchiveError("Archive size mismatch.")

        digest = hashlib.sha256()
        total = 0

        while True:
            chunk = os.read(fd, CHUNK_BYTES)

            if not chunk:
                break

            total += len(chunk)

            if total > expected_size or total > max_bytes:
                raise LocalArchiveError("Archive limit exceeded.")

            digest.update(chunk)

        after = os.fstat(fd)
        current = path.stat(follow_symlinks=False)

        def identity(info):
            return (
                info.st_dev,
                info.st_ino,
                info.st_mode,
                info.st_size,
                info.st_mtime_ns,
                info.st_ctime_ns,
            )

        if (
            identity(before) != identity(after)
            or identity(after) != identity(current)
        ):
            raise LocalArchiveError(
                "Archive changed during verification."
            )

        if total != expected_size:
            raise LocalArchiveError("Archive size mismatch.")

        actual = digest.hexdigest()

        if actual != expected_sha256.lower():
            raise LocalArchiveError("Archive SHA256 mismatch.")

        return LocalArchiveEvidence(
            path=path,
            filename=path.name,
            size_bytes=total,
            sha256=actual,
        )

    finally:
        os.close(fd)


from contextlib import contextmanager
from tempfile import TemporaryDirectory


@contextmanager
def stage_verified_local_archive(
    archive_path,
    *,
    expected_sha256,
    expected_size,
    max_bytes=MAX_ARCHIVE_BYTES,
    allowed_suffixes=(".tar.xz", ".tar.bz2"),
):
    """Create a private verified copy for a future consumer."""

    evidence = verify_local_archive(
        archive_path,
        expected_sha256=expected_sha256,
        expected_size=expected_size,
        max_bytes=max_bytes,
            allowed_suffixes=allowed_suffixes,
    )

    with TemporaryDirectory(
        prefix="speedy-local-archive-"
    ) as directory:
        root = Path(directory)
        root.chmod(0o700)

        staged = root / evidence.filename

        flags = (
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_NONBLOCK
            | os.O_CLOEXEC
        )

        fd = os.open(evidence.path, flags)

        try:
            before = os.fstat(fd)

            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_size != evidence.size_bytes
            ):
                raise LocalArchiveError(
                    "Archive changed before staging."
                )

            total = 0
            digest = hashlib.sha256()

            with staged.open("xb") as output:
                os.fchmod(output.fileno(), 0o600)

                while True:
                    chunk = os.read(fd, CHUNK_BYTES)

                    if not chunk:
                        break

                    total += len(chunk)

                    if total > evidence.size_bytes:
                        raise LocalArchiveError(
                            "Archive staging limit exceeded."
                        )

                    digest.update(chunk)
                    output.write(chunk)

                output.flush()
                os.fsync(output.fileno())

            after = os.fstat(fd)

            if (
                before.st_dev != after.st_dev
                or before.st_ino != after.st_ino
                or before.st_size != after.st_size
                or before.st_mtime_ns != after.st_mtime_ns
                or before.st_ctime_ns != after.st_ctime_ns
            ):
                raise LocalArchiveError(
                    "Archive changed during staging."
                )

            if (
                total != evidence.size_bytes
                or digest.hexdigest() != evidence.sha256
            ):
                raise LocalArchiveError(
                    "Staged archive integrity mismatch."
                )

        finally:
            os.close(fd)

        staged.chmod(0o400)

        verified = verify_local_archive(
            staged,
            expected_sha256=evidence.sha256,
            expected_size=evidence.size_bytes,
            max_bytes=max_bytes,
            allowed_suffixes=allowed_suffixes,
        )

        yield verified


def verify_original_archive(
    archive_path,
    *,
    expected_md5,
    expected_size,
    max_bytes=8 * 1024**3,
):
    """Verify an original provider archive against its pinned MD5.

    The calculated SHA256 is a local integrity reference,
    not an independently authenticated provider checksum.
    """
    import hashlib
    import hmac
    import os
    import re
    import stat
    from pathlib import Path

    if (
        not isinstance(expected_md5, str)
        or not re.fullmatch(
            r"[a-fA-F0-9]{32}", expected_md5
        )
    ):
        raise ValueError("Invalid original MD5 checksum.")

    if (
        type(expected_size) is not int
        or type(max_bytes) is not int
        or not 0 < expected_size <= max_bytes
        or not 0 < max_bytes <= 8 * 1024**3
    ):
        raise ValueError("Invalid archive size limit.")

    path = Path(archive_path)

    if not path.name.endswith(
        (".tar.xz", ".tar.bz2")
    ):
        raise ValueError("Unsupported archive format.")

    def identity(info):
        return (
            info.st_dev,
            info.st_ino,
            info.st_mode,
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
        )

    fd = os.open(
        path,
        os.O_RDONLY
        | os.O_NOFOLLOW
        | os.O_NONBLOCK
        | os.O_CLOEXEC,
    )

    try:
        before = os.fstat(fd)

        if not stat.S_ISREG(before.st_mode):
            raise ValueError("Archive is not a regular file.")

        if before.st_size != expected_size:
            raise ValueError("Archive size mismatch.")

        md5 = hashlib.md5(usedforsecurity=False)
        sha256 = hashlib.sha256()
        total = 0

        while True:
            chunk = os.read(fd, 1024 * 1024)

            if not chunk:
                break

            total += len(chunk)

            if total > expected_size or total > max_bytes:
                raise ValueError("Archive size limit exceeded.")

            md5.update(chunk)
            sha256.update(chunk)

        after = os.fstat(fd)
        current = path.stat(follow_symlinks=False)

        if (
            identity(before) != identity(after)
            or identity(after) != identity(current)
            or total != expected_size
        ):
            raise ValueError("Archive changed during verification.")

        actual_md5 = md5.hexdigest()

        if not hmac.compare_digest(
            actual_md5, expected_md5.lower()
        ):
            raise ValueError("Original MD5 checksum mismatch.")

        return {
            "filename": path.name,
            "size_bytes": total,
            "md5": actual_md5,
            "sha256": sha256.hexdigest(),
            "original_md5_verified": True,
            "local_sha256_calculated": True,
            "provider_sha256_verified": False,
            "verification_method": "original_md5",
        }

    finally:
        os.close(fd)

