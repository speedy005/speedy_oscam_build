"""Deterministic offline bootstrap command planning."""

from dataclasses import dataclass
from pathlib import Path
import hashlib
import os
import sys

from installer.bootstrap_session import (
    PreparedBootstrapSession,
)

from installer.bootstrap_security import (
    BootstrapSecurityError,
    verify_bootstrap_environment,
)

from installer.bootstrap_payload import (
    BootstrapPayloadError,
    verify_bootstrap_snapshot,
)

from installer.download_storage import (
    DownloadStorageError,
    _open_private_directory,
)


class OfflineBootstrapError(ValueError):
    """Unsafe or inconsistent offline bootstrap plan."""


# This script is only stored as command data.
# It must not be executed by the planning module.

BOOTSTRAP_SCRIPT = (
    "import runpy, sys\n"
    "wheel = sys.argv[1]\n"
    "sys.path.insert(0, wheel)\n"
    "sys.argv = ['pip'] + sys.argv[2:]\n"
    "runpy.run_module('pip', run_name='__main__')\n"
)


@dataclass(frozen=True)
class OfflineBootstrapPlan:
    program_root: Path
    interpreter: Path
    wheel_root: Path
    pip_wheel: Path
    pip_sha256: str
    pip_version: str
    command: tuple[str, ...]
    execution_environment: tuple[tuple[str, str], ...]
    script_sha256: str
    offline_requested: bool = True
    dependency_resolution_disabled: bool = True
    isolated_python_requested: bool = True
    site_initialization_disabled: bool = True
    snapshot_revalidated: bool = True
    authenticity_verified: bool = False
    execution_environment_verified: bool = False
    bootstrap_authorized: bool = False
    installation_authorized: bool = False
    network_authorized: bool = False
    execution_performed: bool = False


def _require_private_directory(path):
    descriptor = _open_private_directory(path)

    try:
        return os.fstat(descriptor)

    finally:
        os.close(descriptor)


def plan_offline_bootstrap(session):
    """Create a disabled command plan from a prepared session."""

    if not isinstance(
        session,
        PreparedBootstrapSession,
    ):
        raise OfflineBootstrapError(
            "Prepared bootstrap session required."
        )

    if (
        session.snapshot_verified is not True
        or session.execution_performed is not False
        or session.bootstrap_authorized is not False
        or session.installation_authorized is not False
        or session.network_authorized is not False
    ):
        raise OfflineBootstrapError(
            "Invalid bootstrap session state."
        )

    try:
        if session.wheel_root != (
            session.root / "wheelhouse"
        ):
            raise OfflineBootstrapError(
                "Bootstrap snapshot path mismatch."
            )

        _require_private_directory(session.root)
        _require_private_directory(session.wheel_root)

        environment = verify_bootstrap_environment(
            session.environment.program_root
        )

        if environment != session.environment:
            raise OfflineBootstrapError(
                "Bootstrap environment changed."
            )

        if environment.python_version != tuple(
            sys.version_info[:3]
        ):
            raise OfflineBootstrapError(
                "Bootstrap Python version mismatch."
            )

        expected = {
            wheel.path.name: wheel.sha256
            for wheel in session.payload.inventory.wheels
        }

        payload = verify_bootstrap_snapshot(
            session.wheel_root,
            expected,
        )

        if payload != session.payload:
            raise OfflineBootstrapError(
                "Bootstrap payload changed."
            )

        pip_wheels = tuple(
            wheel
            for wheel in payload.inventory.wheels
            if wheel.name == "pip"
        )

        if len(pip_wheels) != 1:
            raise OfflineBootstrapError(
                "Exactly one pip wheel required."
            )

        pip = pip_wheels[0]

        if pip.path.parent != session.wheel_root:
            raise OfflineBootstrapError(
                "Unexpected pip wheel location."
            )

        if not pip.path.is_absolute():
            raise OfflineBootstrapError(
                "Absolute pip wheel path required."
            )

        # Use the exact verified wheel rather than
        # allowing ensurepip to select another package.

        command = (
            str(environment.interpreter),
            "-I",
            "-S",
            "-B",
            "-c",
            BOOTSTRAP_SCRIPT,
            str(pip.path),
            "--isolated",
            "--disable-pip-version-check",
            "--no-input",
            "install",
            "--no-index",
            "--no-cache-dir",
            "--no-deps",
            "--only-binary=:all:",
            "--no-compile",
            str(pip.path),
        )

        execution_environment = dict(
            environment.execution_environment
        )

        execution_environment.update({
            "PIP_CONFIG_FILE": "/dev/null",
            "PIP_NO_INDEX": "1",
            "PIP_NO_CACHE_DIR": "1",
            "PIP_DISABLE_PIP_VERSION_CHECK": "1",
            "PIP_NO_INPUT": "1",
        })

        # Verify once more before returning command data.

        if verify_bootstrap_environment(
            environment.program_root
        ) != environment:
            raise OfflineBootstrapError(
                "Bootstrap environment changed."
            )

        if verify_bootstrap_snapshot(
            session.wheel_root,
            expected,
        ) != payload:
            raise OfflineBootstrapError(
                "Bootstrap snapshot changed."
            )

        return OfflineBootstrapPlan(
            program_root=environment.program_root,
            interpreter=environment.interpreter,
            wheel_root=session.wheel_root,
            pip_wheel=pip.path,
            pip_sha256=pip.sha256,
            pip_version=pip.version,
            command=command,
            execution_environment=tuple(
                sorted(execution_environment.items())
            ),
            script_sha256=hashlib.sha256(
                BOOTSTRAP_SCRIPT.encode("utf-8")
            ).hexdigest(),
        )

    except OfflineBootstrapError:
        raise

    except (
        BootstrapSecurityError,
        BootstrapPayloadError,
        DownloadStorageError,
        OSError,
    ) as exc:
        raise OfflineBootstrapError(
            "Offline bootstrap planning failed."
        ) from exc
