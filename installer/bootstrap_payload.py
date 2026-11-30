"""Static inspection of local Python bootstrap wheel packages."""

from dataclasses import dataclass
from pathlib import Path
import hashlib
import hmac
import os
import re
import stat

from installer.bootstrap_security import (
    BootstrapSecurityError,
    _trusted_system_path,
)

from installer.download_storage import DownloadStorageError

from installer.wheel_storage import (
    MAX_WHEEL_BYTES,
    VerifiedWheel,
    parse_wheel_filename,
)

from installer.wheel_record import (
    VerifiedWheelRecord,
    WheelRecordError,
    verify_wheel_record,
)


MAX_BOOTSTRAP_WHEELS = 8
MAX_BOOTSTRAP_BYTES = 128 * 1024 * 1024
CHUNK_SIZE = 128 * 1024

ALLOWED_PACKAGES = frozenset({
    "pip",
    "setuptools",
})

DIGEST_PATTERN = re.compile(r"[a-f0-9]{64}")


class BootstrapPayloadError(ValueError):
    """Unsafe or inconsistent bootstrap payload."""


@dataclass(frozen=True)
class BootstrapWheel:
    path: Path
    name: str
    version: str
    size: int
    sha256: str


@dataclass(frozen=True)
class BootstrapInventory:
    root: Path
    wheels: tuple[BootstrapWheel, ...]
    total_bytes: int
    system_ownership_verified: bool
    integrity_measured: bool = True
    authenticity_verified: bool = False
    bootstrap_authorized: bool = False
    installation_authorized: bool = False
    network_authorized: bool = False


@dataclass(frozen=True)
class VerifiedBootstrapPayload:
    inventory: BootstrapInventory
    records: tuple[VerifiedWheelRecord, ...]
    expected_hashes_matched: bool = True
    wheel_contents_verified: bool = True
    authenticity_verified: bool = False
    bootstrap_authorized: bool = False
    installation_authorized: bool = False
    network_authorized: bool = False
    execution_performed: bool = False


def _identity(info):
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_uid,
        info.st_gid,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def _validate_root(root):
    if (
        not isinstance(root, Path)
        or not root.is_absolute()
        or root == Path("/")
        or ".." in root.parts
    ):
        raise BootstrapPayloadError(
            "Invalid bootstrap wheel directory."
        )


def _validate_system_directory(root):
    _trusted_system_path(root / "placeholder")


def _validate_private_directory(root):
    from installer.download_storage import (
        _open_private_directory,
    )

    descriptor = _open_private_directory(root)
    os.close(descriptor)


def _measure_wheel(path, *, system_owned):
    identity = parse_wheel_filename(path.name)

    if identity.name not in ALLOWED_PACKAGES:
        raise BootstrapPayloadError(
            "Unexpected bootstrap package."
        )

    descriptor = os.open(
        path,
        os.O_RDONLY
        | os.O_NOFOLLOW
        | os.O_NONBLOCK
        | os.O_CLOEXEC,
    )

    with os.fdopen(descriptor, "rb") as stream:
        before = os.fstat(stream.fileno())

        expected_owner = (
            0 if system_owned else os.geteuid()
        )

        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_uid != expected_owner
            or before.st_nlink != 1
            or before.st_mode & 0o7022
            or not 0 < before.st_size <= MAX_WHEEL_BYTES
        ):
            raise BootstrapPayloadError(
                "Unsafe bootstrap wheel."
            )

        if (
            not system_owned
            and stat.S_IMODE(before.st_mode) != 0o600
        ):
            raise BootstrapPayloadError(
                "Unsafe private wheel permissions."
            )

        digest = hashlib.sha256()
        received = 0

        while True:
            chunk = stream.read(CHUNK_SIZE)

            if not chunk:
                break

            received += len(chunk)

            if received > before.st_size:
                raise BootstrapPayloadError(
                    "Bootstrap wheel size changed."
                )

            digest.update(chunk)

        after = os.fstat(stream.fileno())
        current = path.lstat()

        if (
            _identity(before) != _identity(after)
            or _identity(after) != _identity(current)
            or received != before.st_size
        ):
            raise BootstrapPayloadError(
                "Bootstrap wheel changed during reading."
            )

    return BootstrapWheel(
        path=path,
        name=identity.name,
        version=identity.version,
        size=received,
        sha256=digest.hexdigest(),
    )


def inspect_bootstrap_inventory(
    root,
    *,
    system_owned=True,
):
    """Measure local wheels without importing or executing them."""

    _validate_root(root)

    if type(system_owned) is not bool:
        raise BootstrapPayloadError(
            "Invalid ownership policy."
        )

    try:
        if system_owned:
            _validate_system_directory(root)
        else:
            _validate_private_directory(root)

        before = root.lstat()

        names = []

        with os.scandir(root) as entries:
            for entry in entries:
                names.append(entry.name)

                if len(names) > MAX_BOOTSTRAP_WHEELS:
                    raise BootstrapPayloadError(
                        "Too many bootstrap wheels."
                    )

        if not names:
            raise BootstrapPayloadError(
                "No bootstrap wheels available."
            )

        wheels = []
        packages = set()
        total = 0

        for name in sorted(names):
            if not name.endswith(".whl"):
                raise BootstrapPayloadError(
                    "Unexpected bootstrap directory entry."
                )

            wheel = _measure_wheel(
                root / name,
                system_owned=system_owned,
            )

            if wheel.name in packages:
                raise BootstrapPayloadError(
                    "Duplicate bootstrap package."
                )

            packages.add(wheel.name)
            wheels.append(wheel)
            total += wheel.size

            if total > MAX_BOOTSTRAP_BYTES:
                raise BootstrapPayloadError(
                    "Bootstrap payload size exceeded."
                )

        if "pip" not in packages:
            raise BootstrapPayloadError(
                "Required pip wheel missing."
            )

        after = root.lstat()

        if (
            _identity(before) != _identity(after)
            or set(os.listdir(root)) != set(names)
        ):
            raise BootstrapPayloadError(
                "Bootstrap directory changed."
            )

        return BootstrapInventory(
            root=root,
            wheels=tuple(wheels),
            total_bytes=total,
            system_ownership_verified=system_owned,
        )

    except BootstrapPayloadError:
        raise

    except (
        BootstrapSecurityError,
        DownloadStorageError,
        ValueError,
        OSError,
    ) as exc:
        raise BootstrapPayloadError(
            "Bootstrap inventory verification failed."
        ) from exc


def verify_bootstrap_snapshot(root, expected_hashes):
    """Verify private bootstrap wheels against expected SHA256 values.

    The caller must establish the authenticity of expected hashes.
    This function deliberately does not authorize execution.
    """

    if (
        not isinstance(expected_hashes, dict)
        or not 0 < len(expected_hashes)
            <= MAX_BOOTSTRAP_WHEELS
    ):
        raise BootstrapPayloadError(
            "Invalid expected bootstrap hashes."
        )

    expected = dict(expected_hashes)

    for filename, digest in expected.items():
        if (
            not isinstance(filename, str)
            or Path(filename).name != filename
            or not filename.endswith(".whl")
            or not isinstance(digest, str)
            or DIGEST_PATTERN.fullmatch(digest) is None
            or digest == "0" * 64
        ):
            raise BootstrapPayloadError(
                "Invalid expected bootstrap wheel identity."
            )

    inventory = inspect_bootstrap_inventory(
        root,
        system_owned=False,
    )

    actual = {
        wheel.path.name
        for wheel in inventory.wheels
    }

    if actual != set(expected):
        raise BootstrapPayloadError(
            "Bootstrap wheel set mismatch."
        )

    records = []

    try:
        for wheel in inventory.wheels:
            if not hmac.compare_digest(
                wheel.sha256,
                expected[wheel.path.name],
            ):
                raise BootstrapPayloadError(
                    "Bootstrap wheel SHA256 mismatch."
                )

            verified = VerifiedWheel(
                filename=wheel.path.name,
                identity=parse_wheel_filename(
                    wheel.path.name
                ),
                size=wheel.size,
                sha256=wheel.sha256,
            )

            record = verify_wheel_record(
                wheel.path,
                verified,
            )

            if (
                record.sha256 != wheel.sha256
                or record.metadata.name != wheel.name
                or record.record_contents_verified is not True
            ):
                raise BootstrapPayloadError(
                    "Bootstrap wheel record mismatch."
                )

            records.append(record)

        final = inspect_bootstrap_inventory(
            root,
            system_owned=False,
        )

        if final != inventory:
            raise BootstrapPayloadError(
                "Bootstrap snapshot changed."
            )

        return VerifiedBootstrapPayload(
            inventory=inventory,
            records=tuple(records),
        )

    except WheelRecordError as exc:
        raise BootstrapPayloadError(
            "Bootstrap wheel content verification failed."
        ) from exc
