"""Bind verified wheel archives to static installation destinations."""

from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
import zipfile
import zlib

from installer.wheel_storage import VerifiedWheel

from installer.wheel_metadata import (
    WheelMetadataError,
    _read_verified_wheel,
)

from installer.wheel_record import (
    WheelRecordError,
    VerifiedWheelRecord,
    verify_wheel_record,
)

from installer.wheel_destinations import (
    WheelDestinationError,
    VerifiedWheelDestinations,
    verify_wheel_destinations,
)


MAX_INVENTORY_FILES = 20000
MAX_INVENTORY_WHEELS = 512


class WheelInventoryError(ValueError):
    """Unsafe or inconsistent verified wheel inventory."""


@dataclass(frozen=True)
class VerifiedWheelInventory:
    filename: str
    sha256: str
    package: str
    version: str
    dist_info: str
    members: tuple[str, ...]
    purelib: bool
    record: VerifiedWheelRecord
    archive_hash_verified: bool = True
    record_contents_verified: bool = True
    installation_authorized: bool = False


@dataclass(frozen=True)
class VerifiedInstallationInventory:
    wheels: tuple[VerifiedWheelInventory, ...]
    destinations: VerifiedWheelDestinations
    archive_hashes_verified: bool = True
    record_contents_verified: bool = True
    member_inventory_verified: bool = True
    static_destinations_verified: bool = True
    generated_scripts_verified: bool = False
    authenticity_verified: bool = False
    runtime_scheme_verified: bool = False
    filesystem_isolation_verified: bool = False
    installation_authorized: bool = False
    network_authorized: bool = False
    execution_performed: bool = False


def _validate_wheel(path, wheel):
    if (
        not isinstance(path, Path)
        or not path.is_absolute()
        or ".." in path.parts
        or not isinstance(wheel, VerifiedWheel)
        or path.name != wheel.filename
    ):
        raise WheelInventoryError(
            "Invalid verified wheel identity."
        )


def inspect_verified_inventory(path, wheel):
    """Read regular file names from a hash-verified wheel archive."""

    _validate_wheel(path, wheel)

    try:
        record = verify_wheel_record(path, wheel)

        if (
            record.sha256 != wheel.sha256
            or record.filename != wheel.filename
            or record.record_contents_verified is not True
        ):
            raise WheelInventoryError(
                "Wheel RECORD verification mismatch."
            )

        raw = _read_verified_wheel(path, wheel)

        members = []
        metadata_roots = set()
        seen = set()

        with zipfile.ZipFile(BytesIO(raw)) as archive:
            entries = archive.infolist()

            if len(entries) > MAX_INVENTORY_FILES:
                raise WheelInventoryError(
                    "Wheel inventory size exceeded."
                )

            for entry in entries:
                name = entry.filename

                if name in seen:
                    raise WheelInventoryError(
                        "Duplicate wheel inventory member."
                    )

                seen.add(name)

                parts = name.rstrip("/").split("/")

                if parts[0].endswith(".dist-info"):
                    metadata_roots.add(parts[0])

                if entry.is_dir():
                    continue

                if (
                    parts[0].endswith(".dist-info")
                    and len(parts) == 2
                    and parts[1].lower() in {
                        "record.jws",
                        "record.p7s",
                    }
                ):
                    raise WheelInventoryError(
                        "Unsupported wheel RECORD signature."
                    )

                members.append(name)

            if len(metadata_roots) != 1:
                raise WheelInventoryError(
                    "Unexpected distribution metadata inventory."
                )

            dist_info = next(iter(metadata_roots))

            wheel_metadata = archive.read(
                dist_info + "/WHEEL"
            )

            from email import policy
            from email.parser import BytesParser

            metadata = BytesParser(
                policy=policy.default
            ).parsebytes(wheel_metadata)

            values = metadata.get_all(
                "Root-Is-Purelib", []
            )

            if (
                metadata.defects
                or len(values) != 1
                or str(values[0]).strip().lower()
                    not in {"true", "false"}
            ):
                raise WheelInventoryError(
                    "Invalid wheel installation category."
                )

            purelib = (
                str(values[0]).strip().lower() == "true"
            )

        if not members:
            raise WheelInventoryError(
                "Empty wheel file inventory."
            )

        if _read_verified_wheel(path, wheel) != raw:
            raise WheelInventoryError(
                "Wheel changed during inventory verification."
            )

        return VerifiedWheelInventory(
            filename=wheel.filename,
            sha256=wheel.sha256,
            package=record.metadata.name,
            version=record.metadata.version,
            dist_info=dist_info,
            members=tuple(sorted(members)),
            purelib=purelib,
            record=record,
        )

    except WheelInventoryError:
        raise

    except (
        WheelMetadataError,
        WheelRecordError,
        zipfile.BadZipFile,
        zlib.error,
        ValueError,
        OSError,
        RuntimeError,
        EOFError,
        KeyError,
    ) as exc:
        raise WheelInventoryError(
            "Wheel inventory verification failed."
        ) from exc


def verify_installation_inventory(targets, wheels):
    """Bind verified wheel bytes to static destination checks.

    Each wheel specification contains its absolute path
    and its expected VerifiedWheel identity.
    No files are installed or executed.
    """

    if (
        not isinstance(wheels, (tuple, list))
        or not 0 < len(wheels) <= MAX_INVENTORY_WHEELS
    ):
        raise WheelInventoryError(
            "Invalid installation wheel inventory."
        )

    inventories = []
    specifications = []
    identities = set()
    total_files = 0

    try:
        for specification in wheels:
            if (
                not isinstance(specification, (tuple, list))
                or len(specification) != 2
            ):
                raise WheelInventoryError(
                    "Invalid wheel inventory specification."
                )

            path, wheel = specification

            inventory = inspect_verified_inventory(
                path,
                wheel,
            )

            if inventory.package in identities:
                raise WheelInventoryError(
                    "Duplicate installation package."
                )

            identities.add(inventory.package)

            total_files += len(inventory.members)

            if total_files > MAX_INVENTORY_FILES:
                raise WheelInventoryError(
                    "Installation inventory size exceeded."
                )

            inventories.append(inventory)

            specifications.append((
                inventory.package,
                inventory.dist_info,
                inventory.members,
                inventory.purelib,
            ))

        destinations = verify_wheel_destinations(
            targets,
            specifications,
        )

        if len(destinations.destinations) != total_files:
            raise WheelInventoryError(
                "Installation destination count mismatch."
            )

        for specification, inventory in zip(
            wheels, inventories
        ):
            path, wheel = specification

            if inspect_verified_inventory(
                path, wheel
            ) != inventory:
                raise WheelInventoryError(
                    "Wheel inventory changed."
                )

        if verify_wheel_destinations(
            targets,
            specifications,
        ) != destinations:
            raise WheelInventoryError(
                "Installation destinations changed."
            )

        return VerifiedInstallationInventory(
            wheels=tuple(
                sorted(
                    inventories,
                    key=lambda item: item.package,
                )
            ),
            destinations=destinations,
        )

    except WheelDestinationError as exc:
        raise WheelInventoryError(
            "Unsafe wheel installation destinations."
        ) from exc
