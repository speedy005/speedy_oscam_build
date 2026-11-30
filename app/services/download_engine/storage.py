"""Safe storage of verified download streams."""

import os
import re
import secrets
from pathlib import Path
from dataclasses import dataclass

from .streaming import stream_verified


class DownloadStorageError(ValueError):
    pass


FILENAME_PATTERN = re.compile(
    r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,239}"
)


@dataclass(frozen=True)
class StoredDownload:
    path: Path
    size_bytes: int
    sha256: str
    chunks_written: int


def open_storage_directory(directory):
    path = Path(directory).absolute()

    if ".." in path.parts:
        raise DownloadStorageError(
            "Unsafe storage directory."
        )

    flags = (
        os.O_RDONLY
        | os.O_DIRECTORY
        | os.O_NOFOLLOW
        | os.O_CLOEXEC
    )

    fd = os.open("/", flags)

    try:
        for part in path.parts[1:]:
            next_fd = os.open(
                part, flags, dir_fd=fd
            )
            os.close(fd)
            fd = next_fd

        return fd

    except BaseException:
        os.close(fd)
        raise


def ensure_destination_missing(fd, filename):
    try:
        os.stat(
            filename,
            dir_fd=fd,
            follow_symlinks=False,
        )
    except FileNotFoundError:
        return

    raise DownloadStorageError(
        "Destination already exists."
    )


def store_verified_stream(
    directory,
    filename,
    chunks,
    *,
    expected_size,
    expected_sha256,
    expected_md5=None,
):
    """Publish a verified stream without overwriting files."""

    if (
        not isinstance(filename, str)
        or not FILENAME_PATTERN.fullmatch(filename)
        or ".." in filename
    ):
        raise DownloadStorageError(
            "Invalid download filename."
        )

    directory = Path(directory).absolute()
    directory_fd = None
    temporary_name = None

    try:
        directory_fd = open_storage_directory(
            directory
        )

        ensure_destination_missing(
            directory_fd, filename
        )

        candidate = (
            ".download-"
            + secrets.token_hex(16)
            + ".part"
        )

        file_fd = os.open(
            candidate,
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | os.O_NOFOLLOW
            | os.O_CLOEXEC,
            0o600,
            dir_fd=directory_fd,
        )

        temporary_name = candidate

        with os.fdopen(file_fd, "wb") as output:
            result = stream_verified(
                chunks,
                output,
                expected_size=expected_size,
                expected_sha256=expected_sha256,
                **(
                    {"expected_md5": expected_md5}
                    if expected_md5 is not None
                    else {}
                ),
            )

            output.flush()
            os.fsync(output.fileno())

        os.link(
            temporary_name,
            filename,
            src_dir_fd=directory_fd,
            dst_dir_fd=directory_fd,
            follow_symlinks=False,
        )

        os.unlink(
            temporary_name,
            dir_fd=directory_fd,
        )

        temporary_name = None

        return StoredDownload(
            path=directory / filename,
            size_bytes=result.size_bytes,
            sha256=result.sha256,
            chunks_written=result.chunks_written,
        )

    except TimeoutError:
        raise
    except OSError as exc:
        raise DownloadStorageError(
            "Download storage failed."
        ) from exc

    finally:
        if directory_fd is not None:
            try:
                if temporary_name is not None:
                    try:
                        os.unlink(
                            temporary_name,
                            dir_fd=directory_fd,
                        )
                    except FileNotFoundError:
                        pass
            finally:
                os.close(directory_fd)
