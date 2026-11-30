"""Compare expected and reported installed Python packages."""

from dataclasses import dataclass
import re

from packaging.version import Version, InvalidVersion


class InstalledPackageError(ValueError):
    """Invalid or inconsistent installed package inventory."""


@dataclass(frozen=True)
class InstalledPackageComparison:
    expected: tuple
    reported: tuple
    missing: tuple
    unexpected: tuple
    mismatched: tuple
    inventory_matches: bool
    execution_verified: bool = False
    files_verified: bool = False
    installation_complete: bool = False
    startup_authorized: bool = False
    production_authorized: bool = False


def _normalize_inventory(records):
    if not isinstance(records, (tuple, list)):
        raise InstalledPackageError(
            "Invalid package inventory."
        )

    if len(records) > 10000:
        raise InstalledPackageError(
            "Package inventory limit exceeded."
        )

    result = {}

    for record in records:
        if (
            not isinstance(record, (tuple, list))
            or len(record) != 2
        ):
            raise InstalledPackageError(
                "Invalid package record."
            )

        name, version = record

        if (
            not isinstance(name, str)
            or len(name) > 200
            or re.fullmatch(
                r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?",
                name,
            ) is None
        ):
            raise InstalledPackageError(
                "Invalid package name."
            )

        if (
            not isinstance(version, str)
            or not version
            or len(version) > 200
            or version.strip() != version
        ):
            raise InstalledPackageError(
                "Invalid package version."
            )

        name = re.sub(r"[-_.]+", "-", name).lower()

        if name in result:
            raise InstalledPackageError(
                "Duplicate package: " + name
            )

        try:
            result[name] = Version(version)

        except InvalidVersion as exc:
            raise InstalledPackageError(
                "Invalid package version: " + name
            ) from exc

    return result


def compare_installed_packages(expected, reported):
    """Compare inventories without executing Python or pip."""

    wanted = _normalize_inventory(expected)
    actual = _normalize_inventory(reported)

    if not wanted:
        raise InstalledPackageError(
            "Expected package inventory is empty."
        )

    if "pip" not in wanted:
        raise InstalledPackageError(
            "Expected bootstrap package is missing."
        )

    missing = tuple(sorted(wanted.keys() - actual.keys()))

    unexpected = tuple(
        sorted(actual.keys() - wanted.keys())
    )

    mismatched = tuple(
        (name, str(wanted[name]), str(actual[name]))
        for name in sorted(wanted.keys() & actual.keys())
        if wanted[name] != actual[name]
    )

    return InstalledPackageComparison(
        expected=tuple(
            (name, str(version))
            for name, version in sorted(wanted.items())
        ),
        reported=tuple(
            (name, str(version))
            for name, version in sorted(actual.items())
        ),
        missing=missing,
        unexpected=unexpected,
        mismatched=mismatched,
        inventory_matches=not (
            missing or unexpected or mismatched
        ),
    )


def require_matching_packages(expected, reported):
    result = compare_installed_packages(
        expected,
        reported,
    )

    if not result.inventory_matches:
        raise InstalledPackageError(
            "Installed package inventory mismatch: "
            f"missing={result.missing!r}; "
            f"unexpected={result.unexpected!r}; "
            f"mismatched={result.mismatched!r}"
        )

    return result


MAX_METADATA_BYTES = 4 * 1024 * 1024


def read_installed_inventory(site_packages):
    """Read installed distribution metadata without importing packages."""

    from pathlib import Path
    from email.parser import BytesParser
    from email.policy import default
    import os
    import stat

    if (
        not isinstance(site_packages, Path)
        or not site_packages.is_absolute()
        or site_packages.resolve() != site_packages
        or not site_packages.is_dir()
        or site_packages == Path("/")
    ):
        raise InstalledPackageError(
            "Invalid site-packages directory."
        )

    def identity(info):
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

    records = []

    try:
        initial = identity(site_packages.lstat())

        entries = sorted(
            site_packages.iterdir(),
            key=lambda entry: entry.name,
        )

        for entry in entries:
            if entry.name.endswith(".egg-info"):
                raise InstalledPackageError(
                    "Unexpected legacy package metadata."
                )

            if not entry.name.endswith(".dist-info"):
                continue

            directory = entry.lstat()

            if (
                not stat.S_ISDIR(directory.st_mode)
                or entry.resolve() != entry
            ):
                raise InstalledPackageError(
                    "Unsafe distribution directory."
                )

            metadata = entry / "METADATA"

            descriptor = os.open(
                metadata,
                os.O_RDONLY
                | os.O_NOFOLLOW
                | os.O_NONBLOCK
                | os.O_CLOEXEC,
            )

            with os.fdopen(descriptor, "rb") as stream:
                before = os.fstat(stream.fileno())

                if (
                    not stat.S_ISREG(before.st_mode)
                    or before.st_nlink != 1
                    or not 0 < before.st_size <= MAX_METADATA_BYTES
                ):
                    raise InstalledPackageError(
                        "Unsafe package metadata."
                    )

                content = stream.read(MAX_METADATA_BYTES + 1)

                if (
                    len(content) != before.st_size
                    or identity(before)
                    != identity(os.fstat(stream.fileno()))
                    or identity(before)
                    != identity(metadata.lstat())
                ):
                    raise InstalledPackageError(
                        "Package metadata changed."
                    )

            if identity(directory) != identity(entry.lstat()):
                raise InstalledPackageError(
                    "Distribution directory changed."
                )

            message = BytesParser(
                policy=default
            ).parsebytes(content, headersonly=True)

            if message.defects:
                raise InstalledPackageError(
                    "Malformed package metadata."
                )

            names = message.get_all("Name", [])
            versions = message.get_all("Version", [])

            if len(names) != 1 or len(versions) != 1:
                raise InstalledPackageError(
                    "Invalid package metadata headers."
                )

            records.append(
                (str(names[0]), str(versions[0]))
            )

            if len(records) > 10000:
                raise InstalledPackageError(
                    "Package inventory limit exceeded."
                )

        if (
            identity(site_packages.lstat()) != initial
            or site_packages.resolve() != site_packages
        ):
            raise InstalledPackageError(
                "Package directory changed."
            )

    except OSError as exc:
        raise InstalledPackageError(
            "Installed package inventory unavailable."
        ) from exc

    normalized = _normalize_inventory(records)

    return tuple(
        (name, str(version))
        for name, version in sorted(normalized.items())
    )


def verify_installed_inventory(expected, site_packages):
    """Compare expected packages with on-disk metadata."""

    reported = read_installed_inventory(site_packages)

    return require_matching_packages(
        expected,
        reported,
    )
