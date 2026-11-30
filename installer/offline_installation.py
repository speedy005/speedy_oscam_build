"""Non-executable planning of hash-pinned offline installation."""

from dataclasses import dataclass
from pathlib import Path
import hashlib
import os
import sys

from installer.python_environment import (
    PythonEnvironmentError,
    isolated_python_environment,
)

from installer.python_environment_verification import (
    verify_python_environment,
)

from installer.python_dependencies import (
    DependencyPlanningError,
    read_requirements,
)

from installer.package_verification import (
    PackageVerificationError,
    VerifiedPackageSet,
    verify_package_set,
)

from installer.download_storage import (
    DownloadStorageError,
    _open_private_directory,
)


LOCK_FILENAME = "requirements.lock"


class OfflineInstallationError(ValueError):
    """Unsafe or incomplete offline installation plan."""


@dataclass(frozen=True)
class OfflineInstallationPlan:
    program_root: Path
    interpreter: Path
    wheel_root: Path
    control_root: Path
    lock_path: Path
    lock_content: bytes
    lock_sha256: str
    packages: VerifiedPackageSet
    installation_command: tuple[str, ...]
    verification_command: tuple[str, ...]
    execution_environment: tuple[tuple[str, str], ...]
    offline_only: bool = True
    hashes_required: bool = True
    binary_packages_only: bool = True
    dependency_resolution_disabled: bool = True
    lock_materialized: bool = False
    release_authentication_verified: bool = False
    environment_execution_verified: bool = False
    installation_authorized: bool = False
    network_authorized: bool = False
    execution_performed: bool = False


def _validate_path(path):
    if (
        not isinstance(path, Path)
        or not path.is_absolute()
        or path == Path("/")
        or ".." in path.parts
        or any(
            ord(character) < 32
            or ord(character) == 127
            for character in str(path)
        )
    ):
        raise OfflineInstallationError(
            "Invalid offline installation path."
        )

    return path


def _overlap(first, second):
    return (
        first == second
        or first in second.parents
        or second in first.parents
    )


def _private_directory(path):
    descriptor = _open_private_directory(path)

    try:
        return os.fstat(descriptor)

    finally:
        os.close(descriptor)


def plan_offline_installation(
    program_root,
    wheel_root,
    control_root,
    lock_document,
    *,
    progress=None,
):
    """Prepare an offline command without writing or executing it."""

    program_root = _validate_path(program_root)
    wheel_root = _validate_path(wheel_root)
    control_root = _validate_path(control_root)

    if progress is not None and not callable(progress):
        raise OfflineInstallationError(
            "Invalid progress callback."
        )

    paths = (
        program_root,
        wheel_root,
        control_root,
    )

    for index, first in enumerate(paths):
        for second in paths[index + 1:]:
            if _overlap(first, second):
                raise OfflineInstallationError(
                    "Installation directories overlap."
                )

    lock_path = control_root / LOCK_FILENAME

    try:
        environment = verify_python_environment(
            program_root
        )

        if environment.structure_verified is not True:
            raise OfflineInstallationError(
                "Python environment structure unverified."
            )

        if environment.version != tuple(
            sys.version_info[:3]
        ):
            raise OfflineInstallationError(
                "Target Python version mismatch."
            )

        control_before = _private_directory(
            control_root
        )

        _private_directory(wheel_root)

        if lock_path.exists() or lock_path.is_symlink():
            raise OfflineInstallationError(
                "Offline lock destination already exists."
            )

        requirements_path = (
            program_root / "requirements.txt"
        )

        requirements = read_requirements(
            requirements_path
        )

        packages = verify_package_set(
            wheel_root,
            requirements,
            lock_document,
            progress=progress,
        )

        if not all(
            value is True
            for value in (
                packages.package_hashes_verified,
                packages.wheel_metadata_verified,
                packages.compatibility_verified,
                packages.record_contents_verified,
                packages.dependency_closure_verified,
            )
        ):
            raise OfflineInstallationError(
                "Incomplete package verification."
            )

        if (
            packages.python_version
                != environment.version
            or packages.platform != sys.platform
        ):
            raise OfflineInstallationError(
                "Package environment mismatch."
            )

        if packages.storage.root != wheel_root:
            raise OfflineInstallationError(
                "Wheel storage identity mismatch."
            )

        if packages.storage.requirements_sha256 != (
            hashlib.sha256(requirements).hexdigest()
        ):
            raise OfflineInstallationError(
                "Requirements identity mismatch."
            )

        if packages.storage.lock_sha256 != (
            hashlib.sha256(lock_document).hexdigest()
        ):
            raise OfflineInstallationError(
                "Lock identity mismatch."
            )

        if read_requirements(
            requirements_path
        ) != requirements:
            raise OfflineInstallationError(
                "Requirements changed during planning."
            )

        if verify_python_environment(
            program_root
        ) != environment:
            raise OfflineInstallationError(
                "Python environment changed."
            )

        control_after = _private_directory(
            control_root
        )

        def identity(info):
            return (
                info.st_dev,
                info.st_ino,
                info.st_mode,
                info.st_uid,
                info.st_mtime_ns,
                info.st_ctime_ns,
            )

        if identity(control_before) != identity(
            control_after
        ):
            raise OfflineInstallationError(
                "Control directory changed."
            )

        if lock_path.exists() or lock_path.is_symlink():
            raise OfflineInstallationError(
                "Offline lock destination already exists."
            )

        interpreter = str(environment.interpreter)

        command = (
            interpreter,
            "-I",
            "-B", "-m",
            "pip",
            "--isolated",
            "--disable-pip-version-check",
            "--no-input",
            "install",
            "--no-index",
            "--no-cache-dir",
            "--require-hashes",
            "--only-binary=:all:",
            "--no-deps",
            "--no-compile",
            "--find-links",
            wheel_root.as_uri(),
            "-r",
            str(lock_path),
        )

        verification = (
            interpreter,
            "-I",
            "-B", "-m",
            "pip",
            "--isolated",
            "--disable-pip-version-check",
            "check",
        )

        execution_environment = (
            isolated_python_environment()
        )

        execution_environment.update({
            "PIP_NO_INDEX": "1",
            "PIP_NO_CACHE_DIR": "1",
            "PIP_CONFIG_FILE": "/dev/null",
        })

        return OfflineInstallationPlan(
            program_root=program_root,
            interpreter=environment.interpreter,
            wheel_root=wheel_root,
            control_root=control_root,
            lock_path=lock_path,
            lock_content=packages.canonical_lock,
            lock_sha256=hashlib.sha256(
                packages.canonical_lock
            ).hexdigest(),
            packages=packages,
            installation_command=command,
            verification_command=verification,
            execution_environment=tuple(
                sorted(execution_environment.items())
            ),
        )

    except OfflineInstallationError:
        raise

    except (
        PythonEnvironmentError,
        DependencyPlanningError,
        PackageVerificationError,
        DownloadStorageError,
        OSError,
    ) as exc:
        raise OfflineInstallationError(
            "Offline installation planning failed."
        ) from exc
