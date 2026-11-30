"""Restricted standalone Python dependency planning."""

from dataclasses import dataclass
from pathlib import Path
import hashlib
import os
import re
import stat

from installer.python_environment import (
    PythonEnvironmentError,
    isolated_python_environment,
)
from installer.python_environment_verification import (
    verify_python_environment,
)


MAX_REQUIREMENTS_BYTES = 65536
MAX_REQUIREMENTS = 128

PACKAGE_INDEX = "https://pypi.org/simple"

REQUIREMENT_PATTERN = re.compile(
    r"([A-Za-z0-9][A-Za-z0-9._-]*[A-Za-z0-9]"
    r"|[A-Za-z0-9])"
    r"=="
    r"((?:0|[1-9][0-9]{0,8})"
    r"(?:[.](?:0|[1-9][0-9]{0,8})){1,3})"
)


class DependencyPlanningError(ValueError):
    """Unsafe or unsupported dependency configuration."""


@dataclass(frozen=True)
class Dependency:
    name: str
    version: str

    @property
    def requirement(self):
        return self.name + "==" + self.version


@dataclass(frozen=True)
class DependencyPlan:
    program_root: Path
    interpreter: Path
    requirements: tuple[Dependency, ...]
    requirements_sha256: str
    bootstrap_command: tuple[str, ...]
    installation_command: tuple[str, ...]
    verification_command: tuple[str, ...]
    execution_environment: tuple[tuple[str, str], ...]
    installation_authorized: bool = False
    network_authorized: bool = False
    dependency_hashes_verified: bool = False


def normalize_package_name(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def parse_requirements(raw):
    """Accept only simple, exactly pinned stable versions."""

    if (
        not isinstance(raw, bytes)
        or not 0 < len(raw) <= MAX_REQUIREMENTS_BYTES
    ):
        raise DependencyPlanningError(
            "Invalid requirements document size."
        )

    try:
        content = raw.decode("ascii")

    except UnicodeError as exc:
        raise DependencyPlanningError(
            "Invalid requirements encoding."
        ) from exc

    if any(
        ord(character) < 32
        and character not in "\r\n\t"
        for character in content
    ):
        raise DependencyPlanningError(
            "Invalid requirements control character."
        )

    if "\x7f" in content:
        raise DependencyPlanningError(
            "Invalid requirements control character."
        )

    dependencies = {}

    for line in content.splitlines():
        line = line.strip()

        if not line or line.startswith("#"):
            continue

        if len(line) > 256:
            raise DependencyPlanningError(
                "Requirement entry too long."
            )

        match = REQUIREMENT_PATTERN.fullmatch(line)

        if match is None:
            raise DependencyPlanningError(
                "Only exact stable package pins are supported."
            )

        name = normalize_package_name(
            match.group(1)
        )

        version = match.group(2)

        if name in dependencies:
            raise DependencyPlanningError(
                "Duplicate dependency."
            )

        if name in {
            "pip",
            "setuptools",
            "wheel",
        }:
            raise DependencyPlanningError(
                "Installer tooling must be managed separately."
            )

        dependencies[name] = Dependency(
            name=name,
            version=version,
        )

        if len(dependencies) > MAX_REQUIREMENTS:
            raise DependencyPlanningError(
                "Too many dependencies."
            )

    if not dependencies:
        raise DependencyPlanningError(
            "No dependencies specified."
        )

    return tuple(
        dependencies[name]
        for name in sorted(dependencies)
    )


def read_requirements(path):
    """Read a bounded regular file without following links."""

    if (
        not isinstance(path, Path)
        or not path.is_absolute()
        or ".." in path.parts
    ):
        raise DependencyPlanningError(
            "Invalid requirements path."
        )

    flags = (
        os.O_RDONLY
        | os.O_NOFOLLOW
        | os.O_NONBLOCK
        | os.O_CLOEXEC
    )

    try:
        descriptor = os.open(path, flags)

        with os.fdopen(descriptor, "rb") as stream:
            before = os.fstat(stream.fileno())

            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_nlink != 1
                or not 0 < before.st_size
                    <= MAX_REQUIREMENTS_BYTES
            ):
                raise DependencyPlanningError(
                    "Unsafe requirements file."
                )

            raw = stream.read(
                MAX_REQUIREMENTS_BYTES + 1
            )

            after = os.fstat(stream.fileno())
            current = path.lstat()

            def identity(info):
                return (
                    info.st_dev,
                    info.st_ino,
                    info.st_size,
                    info.st_mtime_ns,
                    info.st_ctime_ns,
                    info.st_nlink,
                )

            if (
                identity(before) != identity(after)
                or identity(after) != identity(current)
                or len(raw) != before.st_size
            ):
                raise DependencyPlanningError(
                    "Requirements changed during reading."
                )

    except OSError as exc:
        raise DependencyPlanningError(
            "Requirements file unavailable."
        ) from exc

    return raw


def plan_dependencies(program_root):
    """Prepare commands without executing or installing anything."""

    try:
        environment = verify_python_environment(
            program_root
        )

    except PythonEnvironmentError as exc:
        raise DependencyPlanningError(
            "Python environment verification failed."
        ) from exc

    raw = read_requirements(
        program_root / "requirements.txt"
    )

    dependencies = parse_requirements(raw)

    interpreter = str(
        environment.interpreter
    )

    execution_environment = (
        isolated_python_environment()
    )

    execution_environment["PIP_NO_CACHE_DIR"] = "1"

    bootstrap = (
        interpreter,
        "-I",
        "-m",
        "ensurepip",
        "--default-pip",
    )

    # Offline installation requires verified packages.
    installation = ()

    verification = (
        interpreter,
        "-I",
        "-m",
        "pip",
        "--isolated",
        "check",
    )

    return DependencyPlan(
        program_root=program_root,
        interpreter=environment.interpreter,
        requirements=dependencies,
        requirements_sha256=hashlib.sha256(
            raw
        ).hexdigest(),
        bootstrap_command=bootstrap,
        installation_command=installation,
        verification_command=verification,
        execution_environment=tuple(
            sorted(execution_environment.items())
        ),
    )
