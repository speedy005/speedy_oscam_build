"""Static wheel destination and collision verification."""

from dataclasses import dataclass
from pathlib import Path
import re
import stat

from installer.bootstrap_target import BootstrapTargets


MAX_DESTINATIONS = 20000
MAX_PATH_LENGTH = 1024

WINDOWS_RESERVED = frozenset({
    "con", "prn", "aux", "nul",
    *(f"com{number}" for number in range(10)),
    *(f"lpt{number}" for number in range(10)),
})

PACKAGE_PATTERN = re.compile(
    r"[A-Za-z0-9_]+(?:-[A-Za-z0-9_]+)*"
)

DIST_INFO_PATTERN = re.compile(
    r"[A-Za-z0-9_]+-[0-9]+"
    r"(?:\.[0-9]+){1,3}\.dist-info"
)


class WheelDestinationError(ValueError):
    """Unsafe or conflicting wheel installation destination."""


@dataclass(frozen=True)
class WheelDestination:
    package: str
    member: str
    destination: Path
    category: str


@dataclass(frozen=True)
class VerifiedWheelDestinations:
    destinations: tuple[WheelDestination, ...]
    static_destinations_verified: bool = True
    collisions_checked: bool = True
    wheel_contents_verified: bool = False
    generated_scripts_verified: bool = False
    runtime_scheme_verified: bool = False
    filesystem_isolation_verified: bool = False
    installation_authorized: bool = False
    execution_performed: bool = False


def _validate_parts(member):
    if (
        not isinstance(member, str)
        or not 0 < len(member) <= MAX_PATH_LENGTH
        or not member.isascii()
        or any(
            ord(character) < 32
            or ord(character) == 127
            or character in '\\<>:"|?*'
            for character in member
        )
    ):
        raise WheelDestinationError(
            "Invalid wheel member path."
        )

    parts = tuple(member.split("/"))

    for part in parts:
        if (
            not part
            or part in {".", ".."}
            or len(part) > 255
            or part.endswith((" ", "."))
            or part.split(".", 1)[0].lower()
                in WINDOWS_RESERVED
        ):
            raise WheelDestinationError(
                "Unsafe wheel path component."
            )

    return parts


def _validate_targets(targets):
    if not isinstance(targets, BootstrapTargets):
        raise WheelDestinationError(
            "Verified bootstrap targets required."
        )

    root = targets.environment_root

    if (
        not isinstance(root, Path)
        or not root.is_absolute()
        or root.name != ".venv"
        or ".." in root.parts
    ):
        raise WheelDestinationError(
            "Invalid environment root."
        )

    version = targets.python_version

    if (
        not isinstance(version, tuple)
        or len(version) != 3
        or any(
            type(value) is not int or value < 0
            for value in version
        )
        or version[0] != 3
        or version[1] < 11
    ):
        raise WheelDestinationError(
            "Invalid target Python version."
        )

    short = f"{version[0]}.{version[1]}"

    expected = (
        root / "lib" / f"python{short}" / "site-packages"
    )

    if (
        targets.purelib != expected
        or targets.platlib != expected
        or targets.scripts != root / "bin"
        or targets.headers_root != root / "include"
        or targets.data != root
        or targets.static_paths_verified is not True
        or targets.installation_authorized is not False
    ):
        raise WheelDestinationError(
            "Unexpected wheel installation scheme."
        )


def _validate_existing_path(root, destination):
    if (
        destination == root
        or root not in destination.parents
    ):
        raise WheelDestinationError(
            "Wheel destination escapes environment."
        )

    for parent in reversed(destination.parents):
        try:
            info = parent.lstat()

        except FileNotFoundError:
            continue

        if not stat.S_ISDIR(info.st_mode):
            raise WheelDestinationError(
                "Unsafe existing destination parent."
            )

    try:
        destination.lstat()

    except FileNotFoundError:
        return

    raise WheelDestinationError(
        "Wheel destination already exists."
    )


def _reject_startup_files(parts):
    for part in parts:
        lowered = part.lower()

        if (
            lowered.endswith(".pth")
            or lowered.split(".", 1)[0] in {
                "sitecustomize",
                "usercustomize",
            }
        ):
            raise WheelDestinationError(
                "Python startup content prohibited."
            )


def map_wheel_destination(
    targets,
    package,
    dist_info,
    member,
    *,
    purelib=True, installed=False):
    """Map a regular wheel member to a restricted target."""

    _validate_targets(targets)

    if (
        not isinstance(package, str)
        or len(package) > 128
        or PACKAGE_PATTERN.fullmatch(package) is None
        or not isinstance(dist_info, str)
        or DIST_INFO_PATTERN.fullmatch(dist_info) is None
        or type(purelib) is not bool
    ):
        raise WheelDestinationError(
            "Invalid wheel destination identity."
        )

    stem = dist_info.removesuffix(".dist-info")
    distribution = stem.rsplit("-", 1)[0]

    if (
        distribution.lower().replace("_", "-")
        != package.lower().replace("_", "-")
    ):
        raise WheelDestinationError(
            "Wheel distribution identity mismatch."
        )

    parts = _validate_parts(member)
    _reject_startup_files(parts)

    root = targets.environment_root

    data_name = stem + ".data"

    category = "purelib" if purelib else "platlib"
    base = targets.purelib if purelib else targets.platlib

    if parts[0].lower().endswith(".data"):
        if parts[0] != data_name or len(parts) < 3:
            raise WheelDestinationError(
                "Invalid wheel data directory."
            )

        category = parts[1]
        parts = parts[2:]

        if category == "purelib":
            base = targets.purelib

        elif category == "platlib":
            base = targets.platlib

        elif category == "scripts":
            base = targets.scripts

            if len(parts) != 1:
                raise WheelDestinationError(
                    "Nested wheel scripts prohibited."
                )

            name = parts[0].lower()

            if (
                name.startswith("python")
                or name.startswith("activate")
                or name.startswith("deactivate")
            ):
                raise WheelDestinationError(
                    "Protected interpreter or activation script."
                )

        else:
            # Deliberately reject arbitrary data and
            # header destinations until runtime scheme
            # verification is available.
            raise WheelDestinationError(
                "Unsupported wheel data category."
            )

    for index, part in enumerate(parts):
        lowered = part.lower()

        if lowered.endswith(".dist-info"):
            if (
                index != 0
                or part != dist_info
                or category not in {"purelib", "platlib"}
            ):
                raise WheelDestinationError(
                    "Unexpected distribution metadata path."
                )

        if lowered.endswith(".data"):
            raise WheelDestinationError(
                "Unexpected nested wheel data directory."
            )

    destination = base.joinpath(*parts)

    try:
        if type(installed) is not bool:
            raise WheelDestinationError(
                "Invalid destination verification mode."
            )

        if installed:
            if destination.resolve() != destination:
                raise WheelDestinationError(
                    "Unsafe installed destination."
                )

            info = destination.lstat()

            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
            ):
                raise WheelDestinationError(
                    "Unsafe installed destination file."
                )

        else:
            _validate_existing_path(root, destination)

    except OSError as exc:
        raise WheelDestinationError(
            "Destination filesystem verification failed."
        ) from exc

    return WheelDestination(
        package=package,
        member=member,
        destination=destination,
        category=category,
    )



def verify_wheel_destinations(targets, packages):
    """Check mapped file destinations across multiple wheels.

    Each package specification contains:
        package, dist_info, members, purelib

    Members must be regular file names, not directory entries.
    This function does not authenticate the member inventory.
    """

    _validate_targets(targets)

    if not isinstance(packages, (tuple, list)) or not packages:
        raise WheelDestinationError(
            "Wheel destination inventory required."
        )

    destinations = []
    files = set()
    directories = {}
    package_names = set()

    for specification in packages:
        if (
            not isinstance(specification, (tuple, list))
            or len(specification) != 4
        ):
            raise WheelDestinationError(
                "Invalid wheel destination inventory."
            )

        package, dist_info, members, purelib = specification

        if (
            not isinstance(package, str)
            or not isinstance(members, (tuple, list))
            or not members
        ):
            raise WheelDestinationError(
                "Invalid package member inventory."
            )

        canonical = package.lower().replace("_", "-")

        if canonical in package_names:
            raise WheelDestinationError(
                "Duplicate package destination inventory."
            )

        package_names.add(canonical)

        for member in members:
            if len(destinations) >= MAX_DESTINATIONS:
                raise WheelDestinationError(
                    "Wheel destination limit exceeded."
                )

            mapped = map_wheel_destination(
                targets,
                package,
                dist_info,
                member,
                purelib=purelib,
            )

            relative = mapped.destination.relative_to(
                targets.environment_root
            )

            key = tuple(
                part.casefold()
                for part in relative.parts
            )

            if key in files or key in directories:
                raise WheelDestinationError(
                    "Wheel destination collision."
                )

            for index in range(1, len(key)):
                parent = key[:index]
                spelling = relative.parts[:index]

                if parent in files:
                    raise WheelDestinationError(
                        "File and directory collision."
                    )

                if (
                    parent in directories
                    and directories[parent] != spelling
                ):
                    raise WheelDestinationError(
                        "Case-insensitive directory collision."
                    )

                directories[parent] = spelling

            files.add(key)
            destinations.append(mapped)

    return VerifiedWheelDestinations(
        destinations=tuple(
            sorted(
                destinations,
                key=lambda item: str(item.destination),
            )
        )
    )
