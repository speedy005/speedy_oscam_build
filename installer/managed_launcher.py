"""Protected managed launcher status and startup interface."""

import argparse
import json
from dataclasses import asdict, dataclass
from pathlib import Path

from installer.installation_startup_guard import (
    StartupDecision,
    inspect_startup_permission,
    require_installation_startup,
)


class ManagedLauncherError(RuntimeError):
    """Managed startup is unavailable."""


@dataclass(frozen=True)
class ManagedLauncherStatus:
    status: str
    reason: str
    version: str | None
    action: str
    schema: int = 1
    startup_authorized: bool = False
    production_authorized: bool = False
    startup_performed: bool = False
    installation_performed: bool = False
    network_performed: bool = False


ACTIONS = {
    "ready": "start",
    "not_installed": "install",
    "verification_required": "verify",
    "repair_required": "repair",
    "blocked": "blocked",
}

EXIT_CODES = {
    "ready": 0,
    "not_installed": 10,
    "verification_required": 11,
    "repair_required": 12,
    "blocked": 13,
}


def inspect_managed_launcher(
    patch_manager_root,
    *,
    runtime_root=None,
    home=None,
):
    """Return a read-only status for the external controller."""

    decision = inspect_startup_permission(
        patch_manager_root,
        runtime_root=runtime_root,
        home=home,
    )

    if (
        not isinstance(decision, StartupDecision)
        or decision.status not in ACTIONS
        or decision.startup_authorized is not False
        or decision.production_authorized is not False
    ):
        return ManagedLauncherStatus(
            status="blocked",
            reason="unsupported_startup_decision",
            version=None,
            action="blocked",
        )

    if (
        decision.status == "verification_required"
        and decision.reason == "local_installation_integrity_verified"
    ):
        try:
            require_managed_startup(
                patch_manager_root,
                runtime_root=runtime_root,
                home=home,
            )
        except ManagedLauncherError:
            return ManagedLauncherStatus(
                status="blocked",
                reason="local_startup_verification_failed",
                version=decision.version,
                action="blocked",
            )

        return ManagedLauncherStatus(
            status="ready",
            reason="local_startup_verified",
            version=decision.version,
            action="start",
            startup_authorized=True,
            production_authorized=True,
        )

    return ManagedLauncherStatus(
        status=decision.status,
        reason=decision.reason,
        version=decision.version,
        action=ACTIONS[decision.status],
    )



def _require_runtime_restart_clear(root):
    """Inspect persistent runtime evidence under the existing lock."""

    import os

    from app.core.runtime_state import (
        ACTIVE,
        CLEAN,
        _open_root,
        _read_state,
    )
    from app.core.runtime_recovery import (
        require_process_evidence_clear,
    )
    from app.core.restore_guard import require_restore_clear
    from app.core.update_guard import require_update_clear

    directory = _open_root(root)

    try:
        require_restore_clear(directory)
        require_update_clear(directory)

        state = _read_state(directory)

        if state == ACTIVE:
            raise ManagedLauncherError(
                "Previous runtime did not shut down cleanly."
            )

        if state is not None and state != CLEAN:
            raise ManagedLauncherError(
                "Invalid persistent runtime state."
            )

        require_process_evidence_clear(root)

        if _read_state(directory) != state:
            raise ManagedLauncherError(
                "Persistent runtime state changed."
            )

        require_restore_clear(directory)
        require_update_clear(directory)

    finally:
        os.close(directory)


def require_managed_startup(
    patch_manager_root,
    *,
    runtime_root=None,
    home=None,
):
    """Protected managed startup with persistent production evidence."""

    from app.core.installation_layout import (
        layout_for_patch_manager,
        _trusted_production_home,
        RUNTIME_NAME,
    )

    from app.core.instance_lock import runtime_instance_lock
    from app.core.update_guard import (
        _require_production_runtime_clear,
        require_verified_local_startup,
    )

    try:

        trusted_home = _trusted_production_home()

        if home is not None and home != trusted_home:
            raise ManagedLauncherError(
                "Managed startup home override rejected."
            )

        if runtime_root is None:
            runtime_root = (
                trusted_home
                / ".local"
                / "share"
                / RUNTIME_NAME
            )

        layout = layout_for_patch_manager(
            patch_manager_root,
            runtime_root=runtime_root,
        )

        with runtime_instance_lock(
            layout.runtime_root,
            create=False,
        ):

            _require_production_runtime_clear(layout.runtime_root)

            decision = inspect_startup_permission(
                patch_manager_root,
                runtime_root=layout.runtime_root,
                home=trusted_home,
            )

            if (
                not isinstance(decision, StartupDecision)
                or decision.status != "verification_required"
                or decision.reason != "local_installation_integrity_verified"
                or decision.startup_authorized is not False
                or decision.production_authorized is not False
            ):
                raise ManagedLauncherError(
                    "Verified local installation required."
                )

            require_verified_local_startup(layout)
            _require_runtime_restart_clear(layout.runtime_root)

            return layout

    except ManagedLauncherError:
        raise

    except Exception as exc:
        raise ManagedLauncherError(
            "Managed production startup blocked: " + str(exc)
        ) from exc


def start_managed_application(
    patch_manager_root,
    *,
    runtime_root=None,
    home=None,
):
    """Replace the launcher with the verified installed application."""

    import os

    from app.core.installation_layout import (
        InstallationLayout,
        _trusted_production_home,
        RUNTIME_NAME,
    )
    from installer.python_environment_verification import (
        verify_python_environment,
    )

    try:
        layout = require_managed_startup(
            patch_manager_root,
            runtime_root=runtime_root,
            home=home,
        )

        if type(layout) is not InstallationLayout:
            raise ManagedLauncherError(
                "Verified installation layout required."
            )

        trusted_home = _trusted_production_home()

        expected_runtime = (
            trusted_home / ".local" / "share" / RUNTIME_NAME
        )

        if layout.runtime_root != expected_runtime:
            raise ManagedLauncherError(
                "Nonstandard production runtime rejected."
            )

        program = layout.program_root

        environment = verify_python_environment(program)

        interpreter = program / ".venv" / "bin" / "python"

        if (
            environment.structure_verified is not True
            or environment.environment_root != program / ".venv"
            or environment.interpreter != interpreter
        ):
            raise ManagedLauncherError(
                "Verified installed interpreter required."
            )

        # Do not inherit Python, loader or application overrides.
        child_environment = {
            "HOME": str(trusted_home),
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "PYTHONNOUSERSITE": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        }

        os.chdir(program)

        # The application reacquires the runtime lock and
        # repeats its complete authorization before startup.
        os.execve(
            str(interpreter),
            [
                str(interpreter),
                "-E",
                "-s",
                "-B",
                "-m",
                "app",
            ],
            child_environment,
        )

        raise ManagedLauncherError(
            "Managed process replacement returned unexpectedly."
        )

    except ManagedLauncherError:
        raise

    except Exception as exc:
        raise ManagedLauncherError(
            "Managed application startup blocked: " + str(exc)
        ) from exc


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Speedy OSCam Build installation status"
    )

    parser.add_argument(
        "--patch-manager-root",
        required=True,
        type=Path,
    )

    parser.add_argument(
        "--runtime-root",
        type=Path,
    )

    parser.add_argument(
        "--home",
        type=Path,
    )

    operation = parser.add_mutually_exclusive_group(
        required=True
    )

    operation.add_argument(
        "--status",
        action="store_true",
    )

    operation.add_argument(
        "--start",
        action="store_true",
    )

    arguments = parser.parse_args(argv)

    if arguments.start:
        import sys

        try:
            start_managed_application(
                arguments.patch_manager_root,
                runtime_root=arguments.runtime_root,
                home=arguments.home,
            )
        except ManagedLauncherError as exc:
            print(str(exc), file=sys.stderr)
            return 13

        return 13

    result = inspect_managed_launcher(
        arguments.patch_manager_root,
        runtime_root=arguments.runtime_root,
        home=arguments.home,
    )

    print(
        json.dumps(
            asdict(result),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        )
    )

    return EXIT_CODES[result.status]


if __name__ == "__main__":
    raise SystemExit(main())
