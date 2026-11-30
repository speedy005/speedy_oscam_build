"""Static verification of standalone Python environments."""

from dataclasses import dataclass
from pathlib import Path
import os
import re

from installer.python_environment import (
    PythonEnvironmentError,
    _validate_absolute_path,
    _reject_symlink_components,
    _require_directory,
    _require_regular_file,
    validate_python_version,
    resolve_base_python,
)


MAX_CONFIG_BYTES = 16384


@dataclass(frozen=True)
class EnvironmentVerification:
    environment_root: Path
    interpreter: Path
    base_python: Path
    version: tuple[int, ...]
    structure_verified: bool = True
    execution_verified: bool = False
    dependencies_verified: bool = False
    startup_authorized: bool = False


def parse_environment_config(raw):
    if (
        not isinstance(raw, bytes)
        or not 0 < len(raw) <= MAX_CONFIG_BYTES
        or bytes([0]) in raw
    ):
        raise PythonEnvironmentError(
            "Invalid environment configuration."
        )

    try:
        content = raw.decode("utf-8")

    except UnicodeError as exc:
        raise PythonEnvironmentError(
            "Invalid configuration encoding."
        ) from exc

    values = {}

    for line in content.splitlines():
        if not line.strip():
            continue

        key, separator, value = line.partition("=")

        key = key.strip().lower()
        value = value.strip()

        if (
            not separator
            or not key
            or not value
            or key in values
        ):
            raise PythonEnvironmentError(
                "Invalid environment configuration entry."
            )

        values[key] = value

    required = {
        "home",
        "version",
        "include-system-site-packages",
    }

    if not required.issubset(values):
        raise PythonEnvironmentError(
            "Incomplete environment configuration."
        )

    if (
        values["include-system-site-packages"].lower()
        != "false"
    ):
        raise PythonEnvironmentError(
            "System site packages are prohibited."
        )

    return values


def parse_config_version(value):
    if (
        not isinstance(value, str)
        or re.fullmatch(
            r"[0-9]{1,3}[.][0-9]{1,3}[.][0-9]{1,3}",
            value,
        ) is None
    ):
        raise PythonEnvironmentError(
            "Invalid environment Python version."
        )

    return validate_python_version(
        tuple(int(part) for part in value.split("."))
    )


def read_environment_config(path):
    _require_regular_file(path)

    flags = (
        os.O_RDONLY
        | os.O_NOFOLLOW
        | os.O_NONBLOCK
        | os.O_CLOEXEC
    )

    try:
        descriptor = os.open(path, flags)

        with os.fdopen(descriptor, "rb") as stream:
            import stat

            before = os.fstat(stream.fileno())

            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_nlink != 1
                or not 0 < before.st_size <= MAX_CONFIG_BYTES
            ):
                raise PythonEnvironmentError(
                    "Unsafe environment configuration."
                )

            raw = stream.read(MAX_CONFIG_BYTES + 1)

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
                raise PythonEnvironmentError(
                    "Environment configuration changed."
                )

    except OSError as exc:
        raise PythonEnvironmentError(
            "Environment configuration unavailable."
        ) from exc

    return parse_environment_config(raw)


def verify_python_environment(program_root):
    """Inspect environment structure without executing Python."""

    root = _validate_absolute_path(program_root)

    _reject_symlink_components(root)
    _require_directory(root)

    if root.name != "speedy_oscam_build":
        raise PythonEnvironmentError(
            "Unexpected standalone installation name."
        )

    _require_regular_file(root / "requirements.txt")

    environment = root / ".venv"
    binary_directory = environment / "bin"

    _reject_symlink_components(binary_directory)
    _require_directory(environment)
    _require_directory(binary_directory)

    configuration = read_environment_config(
        environment / "pyvenv.cfg"
    )

    version = parse_config_version(
        configuration["version"]
    )

    base = resolve_base_python()

    import sys

    if version[:2] != tuple(sys.version_info[:2]):
        raise PythonEnvironmentError(
            "Environment Python version mismatch."
        )

    home = _validate_absolute_path(
        Path(configuration["home"])
    )

    try:
        if home.resolve(strict=True) != base.parent:
            raise PythonEnvironmentError(
                "Unexpected environment base directory."
            )

        if "executable" in configuration:
            configured = _validate_absolute_path(
                Path(configuration["executable"])
            )

            if configured.resolve(strict=True) != base:
                raise PythonEnvironmentError(
                    "Unexpected configured base interpreter."
                )

        interpreter = binary_directory / "python"

        if not interpreter.is_symlink():
            raise PythonEnvironmentError(
                "Expected system Python interpreter link."
            )

        if interpreter.resolve(strict=True) != base:
            raise PythonEnvironmentError(
                "Unexpected environment interpreter."
            )

        if not os.access(interpreter, os.X_OK):
            raise PythonEnvironmentError(
                "Environment interpreter is not executable."
            )

        library = (
            environment
            / "lib"
            / ("python" + ".".join(
                str(part) for part in version[:2]
            ))
            / "site-packages"
        )

        _reject_symlink_components(library)
        _require_directory(library)

    except (OSError, RuntimeError) as exc:
        raise PythonEnvironmentError(
            "Environment structure verification failed."
        ) from exc

    return EnvironmentVerification(
        environment_root=environment,
        interpreter=interpreter,
        base_python=base,
        version=version,
    )
