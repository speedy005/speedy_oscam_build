"""Validated atomic storage for downloaded patches."""

from dataclasses import dataclass
from pathlib import Path
import hashlib
import hmac
import os
import secrets
import stat

from .download_config import (
    PatchConfigError,
    _validate_name,
)

from .download_transport import (
    DownloadResult,
    MAX_DOWNLOAD_BYTES,
)

from .parser import (
    PatchFormatError,
    parse_patch_structure,
)

from .binary import (
    BinaryPatchError,
    validate_binary_sections,
)

from .service import (
    PatchManagerError,
    _validate_git_modes,
)


class PatchStorageError(ValueError):
    """Patch could not be safely stored."""


@dataclass(frozen=True)
class StoredPatch:
    name: str
    path: Path
    size_bytes: int
    sha256: str
    replaced: bool
    placeholder: bool
    binary_section_count: int
    normalization_count: int


def _open_storage_directory(path: Path) -> int:
    """Open directory without following symbolic links."""

    absolute = path.absolute()

    if ".." in absolute.parts:
        raise PatchStorageError(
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
        for part in absolute.parts[1:]:
            next_fd = os.open(
                part, flags, dir_fd=fd
            )

            os.close(fd)
            fd = next_fd

        return fd

    except BaseException:
        os.close(fd)
        raise


def _existing_target(fd: int, name: str) -> bool:
    """Reject unsafe existing destination files."""

    try:
        info = os.stat(
            name,
            dir_fd=fd,
            follow_symlinks=False,
        )

    except FileNotFoundError:
        return False

    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
    ):
        raise PatchStorageError(
            "Unsafe existing patch destination."
        )

    return True


def store_downloaded_patch(
    patch_dir: Path,
    name: str,
    result: DownloadResult,
    *,
    overwrite: bool = True,
) -> StoredPatch:
    """Validate and atomically publish original patch bytes."""

    try:
        _validate_name(name)

    except PatchConfigError as exc:
        raise PatchStorageError(str(exc)) from exc

    if type(overwrite) is not bool:
        raise PatchStorageError(
            "Invalid overwrite option."
        )

    data = result.data

    if (
        not isinstance(data, bytes)
        or len(data) > MAX_DOWNLOAD_BYTES
    ):
        raise PatchStorageError(
            "Invalid patch download data."
        )

    digest = hashlib.sha256(data).hexdigest()

    if (
        not isinstance(result.sha256, str)
        or not result.sha256.isascii()
        or not hmac.compare_digest(
            digest, result.sha256
        )
    ):
        raise PatchStorageError(
            "Download checksum mismatch."
        )

    placeholder = not data and name == "no.patch"

    binary_count = 0
    normalization_count = 0

    if not placeholder:
        try:
            structure = parse_patch_structure(data)

            _validate_git_modes(
                structure.metadata_lines
            )

            sections = validate_binary_sections(
                structure.metadata_lines
            )

            if not structure.hunk_count and not sections:
                raise PatchStorageError(
                    "No supported patch content."
                )

            binary_count = len(sections)

            normalization_count = len(
                structure.normalized_lines
            )

        except (
            PatchFormatError,
            BinaryPatchError,
            PatchManagerError,
        ) as exc:
            raise PatchStorageError(
                f"Invalid downloaded patch: {exc}"
            ) from exc

    directory = Path(patch_dir)
    directory_fd = None
    temporary_name = None

    try:
        directory_fd = _open_storage_directory(
            directory
        )

        replaced = _existing_target(
            directory_fd, name
        )

        if replaced and not overwrite:
            raise PatchStorageError(
                "Patch already exists."
            )

        candidate = (
            ".download-"
            + secrets.token_hex(16)
            + ".tmp"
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

        with os.fdopen(file_fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())

        _existing_target(
            directory_fd, name
        )

        if overwrite:
            os.replace(
                temporary_name,
                name,
                src_dir_fd=directory_fd,
                dst_dir_fd=directory_fd,
            )
        else:
            try:
                os.link(
                    temporary_name,
                    name,
                    src_dir_fd=directory_fd,
                    dst_dir_fd=directory_fd,
                    follow_symlinks=False,
                )
            except FileExistsError as exc:
                raise PatchStorageError(
                    "Patch already exists."
                ) from exc

            os.unlink(
                temporary_name,
                dir_fd=directory_fd,
            )

        temporary_name = None

        return StoredPatch(
            name=name,
            path=directory / name,
            size_bytes=len(data),
            sha256=digest,
            replaced=replaced,
            placeholder=placeholder,
            binary_section_count=binary_count,
            normalization_count=normalization_count,
        )

    except OSError as exc:
        raise PatchStorageError(
            "Patch storage failed."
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
