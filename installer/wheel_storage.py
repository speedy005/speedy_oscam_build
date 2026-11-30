"""Read-only verification of hash-pinned wheel storage."""

from dataclasses import dataclass
from pathlib import Path
import hashlib
import os
import re
import stat

from installer.dependency_lock import (
    DependencyLockError,
    plan_locked_dependencies,
)
from installer.download_storage import (
    DownloadStorageError,
    _open_private_directory,
)
from installer.python_dependencies import (
    normalize_package_name,
)


MAX_WHEEL_BYTES = 128 * 1024 * 1024
MAX_WHEEL_STORAGE_BYTES = 1024 * 1024 * 1024
MAX_WHEELS = 512
CHUNK_SIZE = 128 * 1024

WHEEL_PATTERN = re.compile(
    r"([A-Za-z0-9_]+)-"
    r"([0-9]+(?:[.][0-9]+){1,3})-"
    r"(?:([0-9][A-Za-z0-9_]*)-)?"
    r"([A-Za-z0-9_]+(?:[.][A-Za-z0-9_]+)*)-"
    r"([A-Za-z0-9_]+(?:[.][A-Za-z0-9_]+)*)-"
    r"([A-Za-z0-9_]+(?:[.][A-Za-z0-9_]+)*)"
    r"[.]whl"
)


class WheelStorageError(ValueError):
    """Unsafe or inconsistent wheel storage."""


@dataclass(frozen=True)
class WheelIdentity:
    name: str
    version: str
    python_tag: str
    abi_tag: str
    platform_tag: str


@dataclass(frozen=True)
class VerifiedWheel:
    filename: str
    identity: WheelIdentity
    size: int
    sha256: str


@dataclass(frozen=True)
class VerifiedWheelStorage:
    root: Path
    wheels: tuple[VerifiedWheel, ...]
    total_bytes: int
    lock_sha256: str
    requirements_sha256: str
    package_hashes_verified: bool = True
    compatibility_verified: bool = False
    wheel_metadata_verified: bool = False
    dependency_closure_verified: bool = False
    installation_authorized: bool = False


def parse_wheel_filename(filename):
    if (
        not isinstance(filename, str)
        or not 0 < len(filename) <= 255
    ):
        raise WheelStorageError(
            "Invalid wheel filename."
        )

    match = WHEEL_PATTERN.fullmatch(filename)

    if match is None:
        raise WheelStorageError(
            "Unsupported wheel filename."
        )

    name, version, _, python, abi, platform = (
        match.groups()
    )

    return WheelIdentity(
        name=normalize_package_name(name),
        version=version,
        python_tag=python,
        abi_tag=abi,
        platform_tag=platform,
    )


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


def _verify_file(
    directory,
    filename,
    identity,
    allowed_hashes,
    remaining_bytes,
):
    flags = (
        os.O_RDONLY
        | os.O_NOFOLLOW
        | os.O_NONBLOCK
        | os.O_CLOEXEC
    )

    descriptor = os.open(
        filename,
        flags,
        dir_fd=directory,
    )

    with os.fdopen(descriptor, "rb") as stream:
        before = os.fstat(stream.fileno())

        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            or before.st_uid != os.geteuid()
            or stat.S_IMODE(before.st_mode) != 0o600
            or not 0 < before.st_size <= MAX_WHEEL_BYTES
            or before.st_size > remaining_bytes
        ):
            raise WheelStorageError(
                "Unsafe wheel file."
            )

        digest = hashlib.sha256()
        received = 0

        while True:
            chunk = stream.read(CHUNK_SIZE)

            if not chunk:
                break

            received += len(chunk)

            if received > before.st_size:
                raise WheelStorageError(
                    "Wheel size changed."
                )

            digest.update(chunk)

        after = os.fstat(stream.fileno())

        current = os.stat(
            filename,
            dir_fd=directory,
            follow_symlinks=False,
        )

        if (
            _identity(before) != _identity(after)
            or _identity(after) != _identity(current)
            or received != before.st_size
        ):
            raise WheelStorageError(
                "Wheel changed during verification."
            )

        actual = digest.hexdigest()

        if actual not in allowed_hashes:
            raise WheelStorageError(
                "Wheel SHA256 mismatch."
            )

        return (
            VerifiedWheel(
                filename=filename,
                identity=identity,
                size=received,
                sha256=actual,
            ),
            _identity(after),
        )


def verify_wheel_storage(
    root,
    requirements,
    lock_document,
):
    """Verify private wheel storage without executing packages."""

    try:
        plan = plan_locked_dependencies(
            requirements,
            lock_document,
        )

    except DependencyLockError as exc:
        raise WheelStorageError(
            "Invalid dependency lock."
        ) from exc

    packages = {
        package.name: package
        for package in plan.lock.packages
    }

    try:
        directory = _open_private_directory(root)

    except (DownloadStorageError, OSError) as exc:
        raise WheelStorageError(
            "Unsafe wheel storage directory."
        ) from exc

    try:
        initial = os.fstat(directory)

        filenames = sorted(os.listdir(directory))

        if not 0 < len(filenames) <= MAX_WHEELS:
            raise WheelStorageError(
                "Invalid wheel count."
            )

        verified = {}
        snapshots = {}
        total = 0

        for filename in filenames:
            identity = parse_wheel_filename(
                filename
            )

            package = packages.get(identity.name)

            if package is None:
                raise WheelStorageError(
                    "Unexpected wheel package."
                )

            if package.version != identity.version:
                raise WheelStorageError(
                    "Wheel version mismatch."
                )

            if identity.name in verified:
                raise WheelStorageError(
                    "Duplicate wheel package."
                )

            wheel, snapshot = _verify_file(
                directory,
                filename,
                identity,
                package.hashes,
                MAX_WHEEL_STORAGE_BYTES - total,
            )

            total += wheel.size

            verified[identity.name] = wheel
            snapshots[filename] = snapshot

        if set(verified) != set(packages):
            raise WheelStorageError(
                "Missing locked wheel package."
            )

        if sorted(os.listdir(directory)) != filenames:
            raise WheelStorageError(
                "Wheel storage contents changed."
            )

        for filename, snapshot in snapshots.items():
            current = os.stat(
                filename,
                dir_fd=directory,
                follow_symlinks=False,
            )

            if _identity(current) != snapshot:
                raise WheelStorageError(
                    "Verified wheel changed."
                )

        final = os.fstat(directory)

        if _identity(initial) != _identity(final):
            raise WheelStorageError(
                "Wheel storage directory changed."
            )

        current_directory = _open_private_directory(
            root
        )

        try:
            current = os.fstat(current_directory)

            if _identity(current) != _identity(final):
                raise WheelStorageError(
                    "Wheel storage path changed."
                )

        finally:
            os.close(current_directory)

        return VerifiedWheelStorage(
            root=root,
            wheels=tuple(
                verified[name]
                for name in sorted(verified)
            ),
            total_bytes=total,
            lock_sha256=plan.lock.sha256,
            requirements_sha256=(
                plan.requirements_sha256
            ),
        )

    except (OSError, DownloadStorageError) as exc:
        raise WheelStorageError(
            "Wheel storage verification failed."
        ) from exc

    finally:
        os.close(directory)
