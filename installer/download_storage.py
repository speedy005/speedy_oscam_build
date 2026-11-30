"""Private streaming storage for standalone release assets."""

from dataclasses import dataclass
from pathlib import Path
import hashlib
import hmac
import os
import secrets
import stat

from installer.github_release import ASSET_LIMITS
from installer.release_archive import _validate_digest


MAX_CHUNK_BYTES = 1024 * 1024


class DownloadStorageError(ValueError):
    """Downloaded content could not be safely stored."""


@dataclass(frozen=True)
class StoredDownload:
    path: Path
    size: int
    sha256: str
    checksum_verified: bool


def _open_private_directory(root):
    if (
        not isinstance(root, Path)
        or not root.is_absolute()
        or root == Path("/")
        or ".." in root.parts
    ):
        raise DownloadStorageError(
            "Invalid download directory."
        )

    flags = (
        os.O_RDONLY
        | os.O_DIRECTORY
        | os.O_NOFOLLOW
        | os.O_CLOEXEC
    )

    descriptor = os.open("/", flags)

    try:
        for component in root.parts[1:]:
            child = os.open(
                component,
                flags,
                dir_fd=descriptor,
            )

            os.close(descriptor)
            descriptor = child

        info = os.fstat(descriptor)

        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o700
        ):
            raise DownloadStorageError(
                "Download directory must be private."
            )

        return descriptor

    except BaseException:
        os.close(descriptor)
        raise


def _require_absent(directory, name):
    try:
        os.stat(
            name,
            dir_fd=directory,
            follow_symlinks=False,
        )

    except FileNotFoundError:
        return

    raise DownloadStorageError(
        "Download destination already exists."
    )


def _verify_saved_file(directory, name, size, expected):
    fd = os.open(
        name,
        os.O_RDONLY
        | os.O_NOFOLLOW
        | os.O_NONBLOCK
        | os.O_CLOEXEC,
        dir_fd=directory,
    )

    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())

        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_uid != os.geteuid()
            or stat.S_IMODE(before.st_mode) != 0o600
            or before.st_nlink != 1
            or before.st_size != size
        ):
            raise DownloadStorageError(
                "Unsafe saved download."
            )

        digest = hashlib.sha256()
        total = 0

        while chunk := stream.read(MAX_CHUNK_BYTES):
            total += len(chunk)

            if total > size:
                raise DownloadStorageError(
                    "Saved download size changed."
                )

            digest.update(chunk)

        after = os.fstat(stream.fileno())

        def identity(info):
            return (
                info.st_dev,
                info.st_ino,
                info.st_size,
                info.st_mtime_ns,
                info.st_ctime_ns,
                info.st_nlink,
            )

        current = os.stat(
            name,
            dir_fd=directory,
            follow_symlinks=False,
        )

        if (
            identity(before) != identity(after)
            or identity(after) != identity(current)
            or total != size
            or not hmac.compare_digest(
                digest.hexdigest(), expected
            )
        ):
            raise DownloadStorageError(
                "Saved download integrity mismatch."
            )


def store_download(
    root: Path,
    name: str,
    chunks,
    *,
    expected_size: int,
    expected_sha256=None,
    progress=None,
):
    """Store bounded chunks without replacing existing files."""

    if (
        not isinstance(name, str)
        or name not in ASSET_LIMITS
    ):
        raise DownloadStorageError(
            "Unsupported download filename."
        )

    if (
        type(expected_size) is not int
        or not 0 < expected_size <= ASSET_LIMITS[name]
    ):
        raise DownloadStorageError(
            "Invalid expected download size."
        )

    if progress is not None and not callable(progress):
        raise DownloadStorageError(
            "Invalid progress callback."
        )

    expected = None

    if expected_sha256 is not None:
        try:
            expected = _validate_digest(expected_sha256)

        except ValueError as exc:
            raise DownloadStorageError(
                "Invalid expected checksum."
            ) from exc

    directory = None
    temporary = None
    published = False
    completed = False

    try:
        directory = _open_private_directory(root)

        _require_absent(directory, name)

        candidate = (
            ".speedy-download-"
            + secrets.token_hex(16)
            + ".part"
        )

        descriptor = os.open(
            candidate,
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | os.O_NOFOLLOW
            | os.O_CLOEXEC,
            0o600,
            dir_fd=directory,
        )

        temporary = candidate
        digest = hashlib.sha256()
        total = 0

        with os.fdopen(descriptor, "wb") as stream:
            os.fchmod(stream.fileno(), 0o600)

            if progress is not None:
                progress(0, expected_size)

            for chunk in chunks:
                if (
                    not isinstance(chunk, bytes)
                    or not chunk
                    or len(chunk) > MAX_CHUNK_BYTES
                ):
                    raise DownloadStorageError(
                        "Invalid download chunk."
                    )

                total += len(chunk)

                if total > expected_size:
                    raise DownloadStorageError(
                        "Download size exceeded."
                    )

                stream.write(chunk)
                digest.update(chunk)

                if progress is not None:
                    progress(total, expected_size)

            if total != expected_size:
                raise DownloadStorageError(
                    "Incomplete download."
                )

            actual = digest.hexdigest()

            if (
                expected is not None
                and not hmac.compare_digest(actual, expected)
            ):
                raise DownloadStorageError(
                    "Download SHA256 mismatch."
                )

            stream.flush()
            os.fsync(stream.fileno())

        _verify_saved_file(
            directory,
            temporary,
            total,
            actual,
        )

        # Atomic publication without replacing an existing file.
        os.link(
            temporary,
            name,
            src_dir_fd=directory,
            dst_dir_fd=directory,
            follow_symlinks=False,
        )

        published = True

        os.unlink(
            temporary,
            dir_fd=directory,
        )

        temporary = None

        _verify_saved_file(
            directory,
            name,
            total,
            actual,
        )

        os.fsync(directory)

        current = root.lstat()
        opened = os.fstat(directory)

        if (
            current.st_dev != opened.st_dev
            or current.st_ino != opened.st_ino
            or not stat.S_ISDIR(current.st_mode)
        ):
            raise DownloadStorageError(
                "Download directory changed."
            )

        result = StoredDownload(
            path=root / name,
            size=total,
            sha256=actual,
            checksum_verified=expected is not None,
        )

        completed = True
        return result

    except OSError as exc:
        raise DownloadStorageError(
            "Download storage failed."
        ) from exc

    finally:
        if directory is not None:
            try:
                if published and not completed:
                    os.unlink(name, dir_fd=directory)

                if temporary is not None:
                    os.unlink(
                        temporary,
                        dir_fd=directory,
                    )

                if not completed:
                    os.fsync(directory)

            finally:
                os.close(directory)
