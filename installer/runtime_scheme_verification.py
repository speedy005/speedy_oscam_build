"""Validate reported Python installation destinations.

Reported paths are diagnostic evidence only.
This module does not execute an interpreter, establish
the origin of a report or authorize installation.
"""

from dataclasses import dataclass
from pathlib import Path

from installer.bootstrap_target import BootstrapTargets


class RuntimeSchemeError(ValueError):
    """Invalid Python runtime scheme evidence."""


@dataclass(frozen=True)
class RuntimeSchemeEvidence:
    environment_root: Path
    interpreter: Path
    python_version: tuple[int, ...]
    scheme: str
    destinations: tuple[tuple[str, str], ...]
    destination_paths_match: bool = True
    runtime_scheme_verified: bool = False
    evidence_only: bool = True
    installation_authorized: bool = False
    execution_authorized: bool = False
    network_authorized: bool = False


_ALLOWED_SCHEMES = (
    "venv",
    "posix_venv",
    "posix_prefix",
)

_REQUIRED_PATHS = (
    "purelib",
    "platlib",
    "scripts",
    "data",
)


def _validate_path(value):
    if (
        type(value) is not str
        or not value
        or any(
            ord(character) < 32
            or ord(character) == 127
            for character in value
        )
    ):
        raise RuntimeSchemeError(
            "Invalid reported runtime path."
        )

    path = Path(value)

    if (
        not path.is_absolute()
        or path == Path("/")
        or ".." in path.parts
        or str(path) != value
        or value.startswith("//")
    ):
        raise RuntimeSchemeError(
            "Noncanonical reported runtime path."
        )

    return path


def _validate_version(version):
    if (
        type(version) is not tuple
        or len(version) != 3
        or any(
            type(part) is not int or part < 0
            for part in version
        )
        or version[0] != 3
        or version[1] < 11
    ):
        raise RuntimeSchemeError(
            "Invalid runtime Python version."
        )


def verify_reported_runtime_scheme(
    targets,
    *,
    interpreter,
    python_version,
    scheme,
    paths,
):
    """Compare reported paths with exact bootstrap destinations.

    This is a structural comparison, not proof that the
    report originated from the protected target interpreter.
    """

    if type(targets) is not BootstrapTargets:
        raise RuntimeSchemeError(
            "Exact bootstrap targets required."
        )

    if (
        targets.static_paths_verified is not True
        or targets.installation_authorized is not False
    ):
        raise RuntimeSchemeError(
            "Invalid bootstrap target state."
        )

    _validate_version(python_version)
    _validate_version(targets.python_version)

    if python_version != targets.python_version:
        raise RuntimeSchemeError(
            "Runtime Python version mismatch."
        )

    if (
        type(scheme) is not str
        or scheme not in _ALLOWED_SCHEMES
    ):
        raise RuntimeSchemeError(
            "Unsupported runtime installation scheme."
        )

    root = targets.environment_root

    if (
        not isinstance(root, Path)
        or _validate_path(str(root)) != root
        or root.name != ".venv"
    ):
        raise RuntimeSchemeError(
            "Invalid runtime environment root."
        )

    short_version = ".".join(
        str(part) for part in python_version[:2]
    )

    site_packages = (
        root / "lib"
        / ("python" + short_version)
        / "site-packages"
    )

    expected = {
        "purelib": site_packages,
        "platlib": site_packages,
        "scripts": root / "bin",
        "data": root,
    }

    for name, destination in expected.items():
        if getattr(targets, name) != destination:
            raise RuntimeSchemeError(
                "Bootstrap destination mismatch: " + name
            )

    if targets.headers_root != root / "include":
        raise RuntimeSchemeError(
            "Bootstrap headers destination mismatch."
        )

    reported_interpreter = _validate_path(interpreter)

    if reported_interpreter != root / "bin" / "python":
        raise RuntimeSchemeError(
            "Runtime interpreter mismatch."
        )

    if type(paths) is not dict:
        raise RuntimeSchemeError(
            "Exact runtime path mapping required."
        )

    if any(type(name) is not str for name in paths):
        raise RuntimeSchemeError(
            "Invalid runtime path key."
        )

    if set(paths) != set(_REQUIRED_PATHS):
        raise RuntimeSchemeError(
            "Incomplete or unexpected runtime destinations."
        )

    destinations = []

    for name in _REQUIRED_PATHS:
        value = paths[name]
        actual = _validate_path(value)

        if actual != expected[name]:
            raise RuntimeSchemeError(
                "Runtime destination mismatch: " + name
            )

        destinations.append((name, value))

    return RuntimeSchemeEvidence(
        environment_root=root,
        interpreter=reported_interpreter,
        python_version=python_version,
        scheme=scheme,
        destinations=tuple(destinations),
    )
