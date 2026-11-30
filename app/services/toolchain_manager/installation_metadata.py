"""Independent toolchain installation records."""

import json
import os
import re
import stat

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from .download_catalog import (
    ToolchainDownload,
    MAX_ARCHIVE_BYTES,
    ID_PATTERN,
    ARCHIVE_PATTERN,
    SHA256_PATTERN,
    unique_object,
)


METADATA_FILENAME = ".speedy-toolchain.json"
MAX_METADATA_BYTES = 65536


class InstallationMetadataError(ValueError):
    pass


@dataclass(frozen=True)
class InstallationMetadata:
    schema_version: int
    toolchain_id: str
    version: str
    provider: str
    filename: str
    sha256: str
    size_bytes: int
    installed_at: str


def validate_metadata(data):
    fields = set(InstallationMetadata.__dataclass_fields__)

    if not isinstance(data, dict) or set(data) != fields:
        raise InstallationMetadataError("Invalid metadata fields.")

    if (
        type(data["schema_version"]) is not int
        or data["schema_version"] != 1
    ):
        raise InstallationMetadataError("Invalid schema version.")

    for key in fields - {"schema_version", "size_bytes"}:
        value = data[key]

        if (
            not isinstance(value, str)
            or not value
            or len(value) > 4096
            or value != value.strip()
            or any(ord(c) < 32 or ord(c) == 127 for c in value)
        ):
            raise InstallationMetadataError(
                f"Invalid metadata field: {key}"
            )

    if (
        not ID_PATTERN.fullmatch(data["toolchain_id"])
        or ".." in data["toolchain_id"]
    ):
        raise InstallationMetadataError("Invalid toolchain ID.")

    if not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}",
        data["provider"],
    ):
        raise InstallationMetadataError("Invalid provider.")

    if (
        not ARCHIVE_PATTERN.fullmatch(data["filename"])
        or ".." in data["filename"]
        or not data["filename"].endswith(
            (".tar.xz", ".tar.bz2", ".tar.gz", ".zip")
        )
    ):
        raise InstallationMetadataError("Invalid archive filename.")

    if not SHA256_PATTERN.fullmatch(data["sha256"]):
        raise InstallationMetadataError("Invalid SHA256.")

    size = data["size_bytes"]

    if type(size) is not int or not 0 < size <= MAX_ARCHIVE_BYTES:
        raise InstallationMetadataError("Invalid archive size.")

    try:
        timestamp = datetime.fromisoformat(data["installed_at"])

        if timestamp.tzinfo is None:
            raise ValueError("Missing timezone.")

    except ValueError as exc:
        raise InstallationMetadataError(
            "Invalid installation timestamp."
        ) from exc

    return InstallationMetadata(
        **{**data, "sha256": data["sha256"].lower()}
    )


def create_metadata(entry):
    if not isinstance(entry, ToolchainDownload):
        raise InstallationMetadataError("Invalid catalog entry.")

    return validate_metadata({
        "schema_version": 1,
        "toolchain_id": entry.toolchain_id,
        "version": entry.version,
        "provider": entry.provider,
        "filename": entry.filename,
        "sha256": entry.sha256,
        "size_bytes": entry.size_bytes,
        "installed_at": datetime.now(timezone.utc).isoformat(),
    })


def open_directory(directory):
    path = Path(os.path.abspath(directory))

    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)

    try:
        for part in path.parts[1:]:
            next_fd = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = next_fd

        return fd

    except BaseException:
        os.close(fd)
        raise


def write_metadata(directory, metadata):
    if not isinstance(metadata, InstallationMetadata):
        raise InstallationMetadataError("Invalid metadata object.")

    metadata = validate_metadata(asdict(metadata))

    payload = (
        json.dumps(
            asdict(metadata),
            ensure_ascii=True,
            sort_keys=True,
            indent=2,
        ) + "\n"
    ).encode("utf-8")

    if len(payload) > MAX_METADATA_BYTES:
        raise InstallationMetadataError("Metadata too large.")

    directory_fd = open_directory(directory)

    try:
        fd = os.open(
            METADATA_FILENAME,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
            dir_fd=directory_fd,
        )

        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())

        except BaseException:
            os.unlink(METADATA_FILENAME, dir_fd=directory_fd)
            raise

    finally:
        os.close(directory_fd)

    return metadata


def read_metadata(directory, *, expected_id=None):
    directory_fd = open_directory(directory)

    try:
        try:
            fd = os.open(
                METADATA_FILENAME,
                os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                dir_fd=directory_fd,
            )
        except FileNotFoundError:
            return None

        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())

            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_size > MAX_METADATA_BYTES
            ):
                raise InstallationMetadataError(
                    "Unsafe metadata file."
                )

            payload = stream.read(MAX_METADATA_BYTES + 1)

        if len(payload) > MAX_METADATA_BYTES:
            raise InstallationMetadataError("Metadata too large.")

        try:
            data = json.loads(
                payload.decode("utf-8"),
                object_pairs_hook=unique_object,
            )
        except (ValueError, UnicodeError, RecursionError) as exc:
            raise InstallationMetadataError(
                "Invalid metadata JSON."
            ) from exc

        metadata = validate_metadata(data)

        if (
            expected_id is not None
            and metadata.toolchain_id != expected_id
        ):
            raise InstallationMetadataError(
                "Toolchain ID mismatch."
            )

        return metadata

    finally:
        os.close(directory_fd)



ORIGINAL_METADATA_FILENAME = ".speedy-original-source.json"


def validate_original_metadata(data):
    from email.utils import parsedate_to_datetime
    from urllib.parse import urlsplit

    fields = {
        "schema_version",
        "toolchain_id",
        "url",
        "original_md5",
        "local_sha256",
        "size_bytes",
        "last_modified",
        "etag",
        "verification_method",
        "provider_sha256_verified",
    }

    if not isinstance(data, dict) or set(data) != fields:
        raise InstallationMetadataError(
            "Invalid original metadata fields."
        )

    if (
        type(data["schema_version"]) is not int
        or data["schema_version"] != 1
        or data["verification_method"] != "original_md5"
        or data["provider_sha256_verified"] is not False
    ):
        raise InstallationMetadataError(
            "Invalid original verification metadata."
        )

    for key, pattern in (
        ("toolchain_id", ID_PATTERN),
        ("original_md5", re.compile(r"[a-f0-9]{32}")),
        ("local_sha256", SHA256_PATTERN),
    ):
        if (
            not isinstance(data[key], str)
            or not pattern.fullmatch(data[key])
        ):
            raise InstallationMetadataError(
                f"Invalid original metadata: {key}"
            )

    if (
        ".." in data["toolchain_id"]
        or data["toolchain_id"].casefold() == "native"
        or type(data["size_bytes"]) is not int
        or not 0 < data["size_bytes"] <= MAX_ARCHIVE_BYTES
    ):
        raise InstallationMetadataError(
            "Invalid original package identity."
        )

    url = data["url"]

    if (
        not isinstance(url, str)
        or not url
        or len(url) > 4096
        or any(ord(c) < 33 or ord(c) == 127 for c in url)
    ):
        raise InstallationMetadataError(
            "Invalid original URL."
        )

    parsed = urlsplit(url)

    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
    ):
        raise InstallationMetadataError(
            "Unsafe original URL."
        )

    for key in ("last_modified", "etag"):
        value = data[key]

        if value is not None and (
            not isinstance(value, str)
            or not value
            or len(value) > 1024
            or any(ord(c) < 32 or ord(c) == 127 for c in value)
        ):
            raise InstallationMetadataError(
                f"Invalid server metadata: {key}"
            )

    if data["last_modified"] is not None:
        try:
            timestamp = parsedate_to_datetime(
                data["last_modified"]
            )

            if timestamp.tzinfo is None:
                raise ValueError("Missing timezone.")

        except (ValueError, TypeError, OverflowError) as exc:
            raise InstallationMetadataError(
                "Invalid server timestamp."
            ) from exc

    return dict(data)


def write_original_metadata(directory, data):
    data = validate_original_metadata(data)

    payload = (
        json.dumps(
            data,
            ensure_ascii=True,
            sort_keys=True,
            indent=2,
        ) + chr(10)
    ).encode("utf-8")

    if len(payload) > MAX_METADATA_BYTES:
        raise InstallationMetadataError(
            "Original metadata too large."
        )

    directory_fd = open_directory(directory)

    try:
        fd = os.open(
            ORIGINAL_METADATA_FILENAME,
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | os.O_NOFOLLOW,
            0o600,
            dir_fd=directory_fd,
        )

        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())

        except BaseException:
            os.unlink(
                ORIGINAL_METADATA_FILENAME,
                dir_fd=directory_fd,
            )
            raise

    finally:
        os.close(directory_fd)

    return data


def read_original_metadata(directory, *, expected_id=None):
    directory_fd = open_directory(directory)

    try:
        try:
            fd = os.open(
                ORIGINAL_METADATA_FILENAME,
                os.O_RDONLY
                | os.O_NOFOLLOW
                | os.O_NONBLOCK,
                dir_fd=directory_fd,
            )
        except FileNotFoundError:
            return None

        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())

            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_size > MAX_METADATA_BYTES
            ):
                raise InstallationMetadataError(
                    "Unsafe original metadata."
                )

            payload = stream.read(MAX_METADATA_BYTES + 1)

        if len(payload) > MAX_METADATA_BYTES:
            raise InstallationMetadataError(
                "Original metadata too large."
            )

        data = validate_original_metadata(
            json.loads(
                payload.decode("utf-8"),
                object_pairs_hook=unique_object,
            )
        )

        if (
            expected_id is not None
            and data["toolchain_id"] != expected_id
        ):
            raise InstallationMetadataError(
                "Original metadata ID mismatch."
            )

        installed = read_metadata(
            directory,
            expected_id=data["toolchain_id"],
        )

        if (
            installed is None
            or installed.sha256 != data["local_sha256"]
            or installed.size_bytes != data["size_bytes"]
        ):
            raise InstallationMetadataError(
                "Original installation metadata mismatch."
            )

        return data

    finally:
        os.close(directory_fd)
