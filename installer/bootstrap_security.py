"""Static security checks before Python dependency bootstrap."""

from dataclasses import dataclass
from pathlib import Path
import hashlib
import os
import stat
import sys

from installer.python_environment import (
    PythonEnvironmentError,
    resolve_base_python,
    isolated_python_environment,
)

from installer.python_environment_verification import (
    verify_python_environment,
)


MAX_INTERPRETER_BYTES = 128 * 1024 * 1024
CHUNK_SIZE = 128 * 1024


class BootstrapSecurityError(ValueError):
    """Unsafe or incomplete Python bootstrap environment."""


@dataclass(frozen=True)
class VerifiedBootstrapEnvironment:
    program_root: Path
    environment_root: Path
    interpreter: Path
    base_python: Path
    interpreter_sha256: str
    python_version: tuple[int, ...]
    site_packages: Path
    bootstrap_command: tuple[str, ...]
    execution_environment: tuple[tuple[str, str], ...]
    empty_environment_verified: bool = True
    interpreter_integrity_measured: bool = True
    interpreter_authenticity_verified: bool = False
    bootstrap_payload_verified: bool = False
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


def _trusted_system_path(path):
    if not isinstance(path, Path):
        raise BootstrapSecurityError(
            "Invalid system interpreter path."
        )

    if not path.is_absolute():
        raise BootstrapSecurityError(
            "Absolute system interpreter required."
        )

    for component in reversed(path.parents):
        info = component.lstat()

        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != 0
            or info.st_mode & 0o022
        ):
            raise BootstrapSecurityError(
                "Unsafe system interpreter directory."
            )


def _measure_base_interpreter(path):
    """Measure a root-owned interpreter without executing it."""

    _trusted_system_path(path)

    descriptor = os.open(
        path,
        os.O_RDONLY
        | os.O_NOFOLLOW
        | os.O_NONBLOCK
        | os.O_CLOEXEC,
    )

    with os.fdopen(descriptor, "rb") as stream:
        before = os.fstat(stream.fileno())

        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_uid != 0
            or before.st_mode & 0o022
            or before.st_mode & 0o7000
            or not before.st_mode & 0o111
            or not 0 < before.st_size <= MAX_INTERPRETER_BYTES
        ):
            raise BootstrapSecurityError(
                "Unsafe system interpreter."
            )

        digest = hashlib.sha256()
        received = 0

        while True:
            chunk = stream.read(CHUNK_SIZE)

            if not chunk:
                break

            received += len(chunk)

            if received > before.st_size:
                raise BootstrapSecurityError(
                    "Interpreter size changed."
                )

            digest.update(chunk)

        after = os.fstat(stream.fileno())
        current = path.lstat()

        if (
            _identity(before) != _identity(after)
            or _identity(after) != _identity(current)
            or received != before.st_size
        ):
            raise BootstrapSecurityError(
                "Interpreter changed during measurement."
            )

    return digest.hexdigest()


def measure_base_interpreter(path):
    try:
        return _measure_base_interpreter(path)
    except OSError as exc:
        raise BootstrapSecurityError(
            "System interpreter unavailable."
        ) from exc


def _require_directory(path):
    info = path.lstat()

    if not stat.S_ISDIR(info.st_mode):
        raise BootstrapSecurityError(
            "Unsafe bootstrap directory."
        )

    return info


def _require_empty_directory(path):
    before = _require_directory(path)

    if any(path.iterdir()):
        raise BootstrapSecurityError(
            "Bootstrap directory is not empty: "
            + path.name
        )

    after = _require_directory(path)

    if _identity(before) != _identity(after):
        raise BootstrapSecurityError(
            "Bootstrap directory changed."
        )


def _verify_environment_contents(environment, base):
    root = environment.environment_root

    binary = root / "bin"
    library = root / "lib"

    short_version = ".".join(
        str(value)
        for value in environment.version[:2]
    )

    python_library = (
        library / ("python" + short_version)
    )

    site_packages = python_library / "site-packages"

    for directory in (
        root,
        binary,
        library,
        python_library,
        site_packages,
    ):
        _require_directory(directory)

    allowed_root = {
        "bin",
        "lib",
        "lib64",
        "include",
        "pyvenv.cfg",
        ".gitignore",
    }

    if set(os.listdir(root)) - allowed_root:
        raise BootstrapSecurityError(
            "Unexpected bootstrap environment entry."
        )

    if set(os.listdir(library)) != {
        python_library.name
    }:
        raise BootstrapSecurityError(
            "Unexpected Python library entry."
        )

    if set(os.listdir(python_library)) != {
        "site-packages"
    }:
        raise BootstrapSecurityError(
            "Unexpected Python startup content."
        )

    _require_empty_directory(site_packages)

    include = root / "include"

    if include.exists() or include.is_symlink():
        _require_directory(include)

        for child in include.iterdir():
            if child.name != "python" + short_version:
                raise BootstrapSecurityError(
                    "Unexpected include directory entry."
                )

            _require_empty_directory(child)

    lib64 = root / "lib64"

    if lib64.exists() or lib64.is_symlink():
        if (
            not lib64.is_symlink()
            or os.readlink(lib64) != "lib"
        ):
            raise BootstrapSecurityError(
                "Unsafe lib64 alias."
            )

    aliases = {
        "python",
        "python3",
        "python" + short_version,
    }

    if (
        environment.version[:2] == (3, 14)
        and sys.getfilesystemencoding() == "utf-8"
    ):
        aliases.add("\U0001d70bthon")

    activation_files = {
        "activate",
        "activate.csh",
        "activate.fish",
        "Activate.ps1",
    }

    for entry in binary.iterdir():
        if entry.name in aliases:
            if (
                not entry.is_symlink()
                or entry.resolve(strict=True) != base
            ):
                raise BootstrapSecurityError(
                    "Unsafe Python interpreter alias."
                )

        elif entry.name in activation_files:
            info = entry.lstat()

            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_size > 128 * 1024
            ):
                raise BootstrapSecurityError(
                    "Unsafe activation file."
                )

        else:
            raise BootstrapSecurityError(
                "Unexpected bootstrap executable: "
                + entry.name
            )

    gitignore = root / ".gitignore"

    if gitignore.exists() or gitignore.is_symlink():
        info = gitignore.lstat()

        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_size > 16384
        ):
            raise BootstrapSecurityError(
                "Unsafe environment ignore file."
            )

    return site_packages


def verify_bootstrap_environment(program_root):
    """Inspect an empty venv and prepare a disabled bootstrap plan."""

    try:
        environment = verify_python_environment(
            program_root
        )

        if environment.structure_verified is not True:
            raise BootstrapSecurityError(
                "Environment structure unverified."
            )

        if environment.version != tuple(
            sys.version_info[:3]
        ):
            raise BootstrapSecurityError(
                "Bootstrap Python version mismatch."
            )

        base = resolve_base_python()

        if environment.base_python != base:
            raise BootstrapSecurityError(
                "Bootstrap interpreter mismatch."
            )

        digest = measure_base_interpreter(base)

        site_packages = _verify_environment_contents(
            environment,
            base,
        )

        if verify_python_environment(
            program_root
        ) != environment:
            raise BootstrapSecurityError(
                "Bootstrap environment changed."
            )

        if measure_base_interpreter(base) != digest:
            raise BootstrapSecurityError(
                "Base interpreter changed."
            )

        _verify_environment_contents(
            environment,
            base,
        )

        command = (
            str(environment.interpreter),
            "-I",
            "-m",
            "ensurepip",
            "--default-pip",
        )

        execution_environment = (
            isolated_python_environment()
        )

        execution_environment.update({
            "PIP_NO_INDEX": "1",
            "PIP_NO_CACHE_DIR": "1",
            "PIP_CONFIG_FILE": "/dev/null",
        })

        return VerifiedBootstrapEnvironment(
            program_root=program_root,
            environment_root=environment.environment_root,
            interpreter=environment.interpreter,
            base_python=base,
            interpreter_sha256=digest,
            python_version=environment.version,
            site_packages=site_packages,
            bootstrap_command=command,
            execution_environment=tuple(
                sorted(execution_environment.items())
            ),
        )

    except BootstrapSecurityError:
        raise

    except (
        PythonEnvironmentError,
        OSError,
        RuntimeError,
    ) as exc:
        raise BootstrapSecurityError(
            "Bootstrap environment verification failed."
        ) from exc
