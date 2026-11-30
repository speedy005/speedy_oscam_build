"""Read-only verification of installed files against expected hashes."""

from dataclasses import dataclass
from pathlib import Path
import hashlib
import hmac
import os
import re
import stat


MAX_FILES = 20000
MAX_FILE_BYTES = 512 * 1024 * 1024
CHUNK_SIZE = 128 * 1024


class InstalledFileError(ValueError):
    """Missing, modified or unsafe installed file."""


@dataclass(frozen=True)
class ExpectedInstalledFile:
    relative_path: str
    size: int
    sha256: str


@dataclass(frozen=True)
class InstalledFileVerification:
    verified_files: int
    verified_bytes: int
    expected_files_verified: bool = True
    complete_inventory_verified: bool = False
    generated_scripts_verified: bool = False
    release_authentication_verified: bool = False
    installation_complete: bool = False
    startup_authorized: bool = False
    production_authorized: bool = False


def _identity(info):
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_uid,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def _validate_record(record):
    if not isinstance(record, ExpectedInstalledFile):
        raise InstalledFileError("Invalid expected file record.")

    name = record.relative_path

    if (
        not isinstance(name, str)
        or not name
        or len(name) > 4096
        or "\\" in name
        or any(ord(character) < 32 for character in name)
        or any(ord(character) == 127 for character in name)
        or any(
            part in {"", ".", ".."}
            for part in name.split("/")
        )
    ):
        raise InstalledFileError("Unsafe relative file path.")

    if (
        type(record.size) is not int
        or not 0 <= record.size <= MAX_FILE_BYTES
    ):
        raise InstalledFileError("Invalid expected file size.")

    if (
        not isinstance(record.sha256, str)
        or re.fullmatch(
            r"[0-9a-f]{64}", record.sha256
        ) is None
    ):
        raise InstalledFileError("Invalid expected SHA256.")


def _verify_file(root_fd, record):
    parts = record.relative_path.split("/")
    descriptors = []
    directory_fd = root_fd

    try:
        for part in parts[:-1]:
            descriptor = os.open(
                part,
                os.O_RDONLY
                | os.O_DIRECTORY
                | os.O_NOFOLLOW
                | os.O_CLOEXEC,
                dir_fd=directory_fd,
            )

            descriptors.append(descriptor)
            directory_fd = descriptor

        descriptor = os.open(
            parts[-1],
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_NONBLOCK
            | os.O_CLOEXEC,
            dir_fd=directory_fd,
        )

        with os.fdopen(descriptor, "rb") as stream:
            before = os.fstat(stream.fileno())

            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_nlink != 1
                or before.st_size != record.size
            ):
                raise InstalledFileError(
                    "Unsafe file or size mismatch: "
                    + record.relative_path
                )

            digest = hashlib.sha256()
            received = 0

            while True:
                chunk = stream.read(CHUNK_SIZE)

                if not chunk:
                    break

                received += len(chunk)

                if received > record.size:
                    raise InstalledFileError(
                        "Installed file grew during verification."
                    )

                digest.update(chunk)

            after = os.fstat(stream.fileno())

            current = os.stat(
                parts[-1],
                dir_fd=directory_fd,
                follow_symlinks=False,
            )

            if (
                received != record.size
                or _identity(before) != _identity(after)
                or _identity(after) != _identity(current)
            ):
                raise InstalledFileError(
                    "Installed file changed during verification."
                )

            if not hmac.compare_digest(
                digest.hexdigest(),
                record.sha256,
            ):
                raise InstalledFileError(
                    "SHA256 mismatch: "
                    + record.relative_path
                )

        return received

    finally:
        for descriptor in reversed(descriptors):
            os.close(descriptor)


def verify_installed_files(root, expected):
    """Verify expected files without importing or executing them."""

    if (
        not isinstance(root, Path)
        or not root.is_absolute()
        or root == Path("/")
        or ".." in root.parts
        or root.resolve() != root
        or not root.is_dir()
    ):
        raise InstalledFileError(
            "Invalid installation verification root."
        )

    if (
        not isinstance(expected, (tuple, list))
        or not 1 <= len(expected) <= MAX_FILES
    ):
        raise InstalledFileError(
            "Invalid expected file inventory."
        )

    seen = set()

    for record in expected:
        _validate_record(record)

        if record.relative_path in seen:
            raise InstalledFileError(
                "Duplicate expected file."
            )

        seen.add(record.relative_path)

    total = 0

    try:
        descriptor = os.open(
            root,
            os.O_RDONLY
            | os.O_DIRECTORY
            | os.O_NOFOLLOW
            | os.O_CLOEXEC,
        )

        try:
            before = os.fstat(descriptor)

            if _identity(before) != _identity(root.lstat()):
                raise InstalledFileError(
                    "Installation root identity mismatch."
                )

            for record in expected:
                total += _verify_file(
                    descriptor,
                    record,
                )

            if (
                _identity(before)
                != _identity(os.fstat(descriptor))
                or _identity(before)
                != _identity(root.lstat())
            ):
                raise InstalledFileError(
                    "Installation root changed."
                )

        finally:
            os.close(descriptor)

    except OSError as exc:
        raise InstalledFileError(
            "Installed file unavailable or unsafe."
        ) from exc

    return InstalledFileVerification(
        verified_files=len(expected),
        verified_bytes=total,
    )


def expected_files_from_wheel(
    environment_root,
    wheel_path,
    wheel,
    inventory,
):
    """Derive unchanged installed file hashes from a verified wheel."""

    from io import BytesIO
    import zipfile

    from installer.wheel_storage import VerifiedWheel
    from installer.wheel_metadata import _read_verified_wheel
    from installer.wheel_inventory import (
        VerifiedInstallationInventory,
        inspect_verified_inventory,
    )

    if (
        not isinstance(environment_root, Path)
        or not environment_root.is_absolute()
        or environment_root.name != ".venv"
        or ".." in environment_root.parts
        or environment_root.resolve() != environment_root
    ):
        raise InstalledFileError(
            "Invalid environment root."
        )

    if not isinstance(wheel, VerifiedWheel):
        raise InstalledFileError(
            "Verified wheel required."
        )

    if not isinstance(
        inventory, VerifiedInstallationInventory
    ):
        raise InstalledFileError(
            "Verified installation inventory required."
        )

    for field in (
        "archive_hashes_verified",
        "record_contents_verified",
        "member_inventory_verified",
        "static_destinations_verified",
    ):
        if getattr(inventory, field) is not True:
            raise InstalledFileError(
                "Incomplete wheel inventory verification."
            )

    matches = tuple(
        item
        for item in inventory.wheels
        if item.filename == wheel.filename
        and item.sha256 == wheel.sha256
    )

    if len(matches) != 1:
        raise InstalledFileError(
            "Wheel inventory identity mismatch."
        )

    verified = inspect_verified_inventory(
        wheel_path, wheel
    )

    if verified != matches[0]:
        raise InstalledFileError(
            "Wheel inventory changed."
        )

    destinations = {}

    for item in inventory.destinations.destinations:
        if item.package != verified.package:
            continue

        if item.member in destinations:
            raise InstalledFileError(
                "Duplicate wheel destination."
            )

        if (
            not isinstance(item.destination, Path)
            or not item.destination.is_absolute()
            or not item.destination.is_relative_to(
                environment_root
            )
            or ".." in item.destination.parts
        ):
            raise InstalledFileError(
                "Wheel destination outside environment."
            )

        destinations[item.member] = (
            item.destination.relative_to(
                environment_root
            ).as_posix()
        )

    if set(destinations) != set(verified.members):
        raise InstalledFileError(
            "Incomplete wheel destination mapping."
        )

    raw = _read_verified_wheel(wheel_path, wheel)

    records = []

    with zipfile.ZipFile(BytesIO(raw)) as archive:
        for member in verified.members:

            # RECORD is rewritten by the installer.
            if member == verified.dist_info + "/RECORD":
                continue

            # Wheel scripts may receive rewritten shebangs.
            parts = member.split("/")

            if (
                len(parts) >= 3
                and parts[0].endswith(".data")
                and parts[1] == "scripts"
            ):
                continue

            info = archive.getinfo(member)

            if not 0 <= info.file_size <= MAX_FILE_BYTES:
                raise InstalledFileError(
                    "Wheel member size exceeds limit."
                )

            digest = hashlib.sha256()
            size = 0

            with archive.open(info, "r") as stream:
                while True:
                    chunk = stream.read(CHUNK_SIZE)

                    if not chunk:
                        break

                    size += len(chunk)

                    if size > info.file_size:
                        raise InstalledFileError(
                            "Wheel member size changed."
                        )

                    digest.update(chunk)

            if size != info.file_size:
                raise InstalledFileError(
                    "Wheel member size mismatch."
                )

            record = ExpectedInstalledFile(
                relative_path=destinations[member],
                size=size,
                sha256=digest.hexdigest(),
            )

            _validate_record(record)
            records.append(record)

    if not records:
        raise InstalledFileError(
            "No unchanged wheel files available."
        )

    if len(records) > MAX_FILES:
        raise InstalledFileError(
            "Wheel file inventory limit exceeded."
        )

    if len({
        record.relative_path for record in records
    }) != len(records):
        raise InstalledFileError(
            "Duplicate installed file destination."
        )

    return tuple(
        sorted(
            records,
            key=lambda record: record.relative_path,
        )
    )


def verify_installed_wheel(
    environment_root,
    wheel_path,
    wheel,
    inventory,
):
    """Verify unchanged installed files against the original wheel."""

    expected = expected_files_from_wheel(
        environment_root,
        wheel_path,
        wheel,
        inventory,
    )

    return verify_installed_files(
        environment_root,
        expected,
    )
