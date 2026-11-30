"""Static validation of isolated bootstrap installation targets."""

from dataclasses import dataclass
from pathlib import Path
import os
import stat

from installer.bootstrap_session import (
    PreparedBootstrapSession,
)

from installer.bootstrap_security import (
    BootstrapSecurityError,
    verify_bootstrap_environment,
)

from installer.offline_bootstrap import (
    OfflineBootstrapError,
    OfflineBootstrapPlan,
    plan_offline_bootstrap,
)


class BootstrapTargetError(ValueError):
    """Unsafe bootstrap installation destination."""


@dataclass(frozen=True)
class BootstrapTargets:
    environment_root: Path
    purelib: Path
    platlib: Path
    scripts: Path
    data: Path
    headers_root: Path
    python_version: tuple[int, ...]
    static_paths_verified: bool = True
    runtime_scheme_verified: bool = False
    filesystem_isolation_verified: bool = False
    installation_authorized: bool = False


@dataclass(frozen=True)
class TargetedBootstrapPlan:
    bootstrap: OfflineBootstrapPlan
    targets: BootstrapTargets
    command: tuple[str, ...]
    explicit_prefix_requested: bool = True
    static_target_paths_verified: bool = True
    runtime_target_paths_verified: bool = False
    network_isolation_verified: bool = False
    authenticity_verified: bool = False
    bootstrap_authorized: bool = False
    installation_authorized: bool = False
    network_authorized: bool = False
    execution_performed: bool = False


def _validate_absolute_path(path):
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
        raise BootstrapTargetError(
            "Invalid bootstrap target path."
        )


def _require_directory(path):
    _validate_absolute_path(path)

    for component in (
        *reversed(path.parents),
        path,
    ):
        info = component.lstat()

        if not stat.S_ISDIR(info.st_mode):
            raise BootstrapTargetError(
                "Unsafe bootstrap target directory."
            )

    if path.resolve(strict=True) != path:
        raise BootstrapTargetError(
            "Noncanonical bootstrap target directory."
        )


def _require_contained(root, path):
    _validate_absolute_path(path)

    if path == root or root not in path.parents:
        raise BootstrapTargetError(
            "Bootstrap target escapes environment."
        )


def _validate_version(version):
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
        raise BootstrapTargetError(
            "Unsupported bootstrap Python version."
        )


def validate_bootstrap_targets(
    environment_root,
    python_version,
):
    """Validate expected Linux venv paths without executing Python."""

    _validate_absolute_path(environment_root)
    _validate_version(python_version)

    if environment_root.name != ".venv":
        raise BootstrapTargetError(
            "Dedicated virtual environment required."
        )

    short_version = ".".join(
        str(value)
        for value in python_version[:2]
    )

    purelib = (
        environment_root
        / "lib"
        / ("python" + short_version)
        / "site-packages"
    )

    scripts = environment_root / "bin"
    headers = environment_root / "include"

    try:
        _require_directory(environment_root)

        for target in (
            purelib,
            scripts,
            headers,
        ):
            _require_contained(
                environment_root,
                target,
            )

        _require_directory(purelib)
        _require_directory(scripts)

        if headers.exists() or headers.is_symlink():
            _require_directory(headers)

        if any(purelib.iterdir()):
            raise BootstrapTargetError(
                "Bootstrap target is not empty."
            )

        if (
            purelib in scripts.parents
            or scripts in purelib.parents
        ):
            raise BootstrapTargetError(
                "Bootstrap targets overlap."
            )

        return BootstrapTargets(
            environment_root=environment_root,
            purelib=purelib,
            platlib=purelib,
            scripts=scripts,
            data=environment_root,
            headers_root=headers,
            python_version=python_version,
        )

    except BootstrapTargetError:
        raise

    except (OSError, RuntimeError) as exc:
        raise BootstrapTargetError(
            "Bootstrap target verification failed."
        ) from exc


def plan_targeted_bootstrap(session):
    """Bind a disabled bootstrap plan to explicit venv targets."""

    if not isinstance(
        session,
        PreparedBootstrapSession,
    ):
        raise BootstrapTargetError(
            "Prepared bootstrap session required."
        )

    try:
        bootstrap = plan_offline_bootstrap(session)

        environment = verify_bootstrap_environment(
            session.environment.program_root
        )

        if environment != session.environment:
            raise BootstrapTargetError(
                "Bootstrap environment changed."
            )

        root = environment.environment_root

        if root != (
            environment.program_root / ".venv"
        ):
            raise BootstrapTargetError(
                "Unexpected virtual environment location."
            )

        targets = validate_bootstrap_targets(
            root,
            environment.python_version,
        )

        if targets.purelib != environment.site_packages:
            raise BootstrapTargetError(
                "Bootstrap site-packages mismatch."
            )

        if bootstrap.interpreter != (
            targets.scripts / "python"
        ):
            raise BootstrapTargetError(
                "Bootstrap interpreter target mismatch."
            )

        forbidden = {
            "--prefix",
            "--target",
            "--root",
            "--user",
            "--home",
        }

        if any(
            argument.split("=", 1)[0] in forbidden
            for argument in bootstrap.command[7:]
        ):
            raise BootstrapTargetError(
                "Unexpected bootstrap destination option."
            )

        if bootstrap.command[-1] != str(
            bootstrap.pip_wheel
        ):
            raise BootstrapTargetError(
                "Unexpected bootstrap wheel argument."
            )

        command = (
            *bootstrap.command[:-1],
            "--prefix",
            str(root),
            bootstrap.command[-1],
        )

        if verify_bootstrap_environment(
            environment.program_root
        ) != environment:
            raise BootstrapTargetError(
                "Bootstrap environment changed."
            )

        if validate_bootstrap_targets(
            root,
            environment.python_version,
        ) != targets:
            raise BootstrapTargetError(
                "Bootstrap targets changed."
            )

        return TargetedBootstrapPlan(
            bootstrap=bootstrap,
            targets=targets,
            command=command,
        )

    except BootstrapTargetError:
        raise

    except (
        BootstrapSecurityError,
        OfflineBootstrapError,
        OSError,
    ) as exc:
        raise BootstrapTargetError(
            "Targeted bootstrap planning failed."
        ) from exc
