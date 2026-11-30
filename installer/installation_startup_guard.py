"""Fail-closed startup decisions for installation orchestration."""

from dataclasses import dataclass
from pathlib import Path
import os
import stat

from installer.installation_integration import (
    read_installation_state,
)

from installer.installation_controller import (
    plan_installation,
)


class InstallationStartupRefused(RuntimeError):
    """Installation is not authorized for startup."""


@dataclass(frozen=True)
class StartupDecision:
    status: str
    reason: str
    version: str | None = None
    startup_authorized: bool = False
    production_authorized: bool = False


def inspect_startup_permission(
    patch_manager_root,
    *,
    runtime_root=None,
    home=None,
):
    """Inspect installation readiness without starting anything."""

    try:
        plan = plan_installation(
            patch_manager_root,
            runtime_root=runtime_root,
            home=home,
        )

    except (OSError, ValueError, RuntimeError):
        return StartupDecision(
            status="blocked",
            reason="unsafe_installation_layout",
        )

    recovery = _inspect_update_recovery(plan)

    if recovery is not None:
        return recovery

    control = plan.control_root

    if os.path.lexists(control):
        try:
            info = control.lstat()

            if (
                control.resolve(strict=True) != control
                or not stat.S_ISDIR(info.st_mode)
                or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o700
            ):
                raise ValueError("Unsafe control directory.")

            state = read_installation_state(control)

        except (
            OSError,
            ValueError,
            RuntimeError,
            TypeError,
            KeyError,
        ):
            return StartupDecision(
                status="blocked",
                reason="invalid_installation_state",
                version=plan.version,
            )

    else:
        state = None

    if state is not None:
        if state["state"] == "failed":
            return StartupDecision(
                status="repair_required",
                reason="installation_failed",
                version=plan.version,
            )

        if state["state"] == "simulation_complete":
            return StartupDecision(
                status="blocked",
                reason="simulation_not_authorized",
                version=plan.version,
            )

        return StartupDecision(
            status="repair_required",
            reason="installation_interrupted",
            version=plan.version,
        )

    if plan.status == "not_installed":
        return StartupDecision(
            status="not_installed",
            reason="installation_required",
        )

    if plan.status == "unsafe":
        return StartupDecision(
            status="blocked",
            reason="unsafe_installation",
            version=plan.version,
        )

    if plan.status == "incomplete":
        return StartupDecision(
            status="repair_required",
            reason="installation_incomplete",
            version=plan.version,
        )

    return _inspect_receipt(plan)


def require_installation_startup(
    patch_manager_root,
    *,
    runtime_root=None,
    home=None,
):
    decision = inspect_startup_permission(
        patch_manager_root,
        runtime_root=runtime_root,
        home=home,
    )

    if (
        not decision.startup_authorized
        or not decision.production_authorized
    ):
        raise InstallationStartupRefused(
            decision.reason
        )

    return decision


def _inspect_receipt(plan):
    """Inspect persistent evidence without granting startup."""

    from installer.installation_receipt import (
        read_installation_receipt,
    )

    control = plan.control_root

    try:
        receipt = (
            read_installation_receipt(control)
            if os.path.lexists(control)
            else None
        )

    except (
        OSError,
        ValueError,
        RuntimeError,
        TypeError,
        KeyError,
    ):
        return StartupDecision(
            status="blocked",
            reason="invalid_installation_receipt",
            version=plan.version,
        )

    if receipt is None:
        return StartupDecision(
            status="verification_required",
            reason="production_receipt_required",
            version=plan.version,
        )

    if receipt.program_root != str(
        plan.layout.program_root
    ):
        return StartupDecision(
            status="repair_required",
            reason="receipt_program_root_mismatch",
            version=plan.version,
        )

    if receipt.version != plan.version:
        return StartupDecision(
            status="repair_required",
            reason="receipt_version_mismatch",
            version=plan.version,
        )

    from installer.installation_receipt import (
        LOCAL_SCHEMA_VERSION,
        LOCAL_INTEGRITY_SCHEMA_VERSION,
        verify_persistent_installation_integrity,
    )

    if receipt.schema in {
        LOCAL_SCHEMA_VERSION,
        LOCAL_INTEGRITY_SCHEMA_VERSION,
    }:
        from installer.python_environment_verification import (
            verify_python_environment,
        )

        try:
            environment = verify_python_environment(
                plan.layout.program_root
            )

            if (
                environment.structure_verified is not True
                or environment.environment_root
                    != plan.layout.program_root / ".venv"
                or environment.interpreter
                    != environment.environment_root / "bin" / "python"
            ):
                raise ValueError(
                    "Local Python environment mismatch."
                )

        except (OSError, ValueError, RuntimeError, TypeError):
            return StartupDecision(
                status="repair_required",
                reason="local_python_environment_invalid",
                version=plan.version,
            )

        if receipt.schema == LOCAL_INTEGRITY_SCHEMA_VERSION:
            try:
                verified = verify_persistent_installation_integrity(
                    control,
                    receipt,
                    environment,
                )

                from installer.installed_file_integrity import (
                    InstalledFileVerification,
                )

                if (
                    type(verified) is not InstalledFileVerification
                    or verified.expected_files_verified is not True
                    or verified.verified_files < receipt.verified_files
                    or verified.verified_bytes < receipt.verified_bytes
                    or verified.startup_authorized is not False
                    or verified.production_authorized is not False
                    or verified.installation_complete is not False
                ):
                    raise ValueError(
                        "Invalid persistent integrity result."
                    )

            except (
                OSError,
                ValueError,
                RuntimeError,
                TypeError,
                KeyError,
                AttributeError,
            ):
                return StartupDecision(
                    status="repair_required",
                    reason="local_persistent_integrity_invalid",
                    version=plan.version,
                )

            return StartupDecision(
                status="verification_required",
                reason="local_installation_integrity_verified",
                version=plan.version,
            )

        return StartupDecision(
            status="verification_required",
            reason="local_receipt_integrity_required",
            version=plan.version,
        )

    # Evidence-only receipts are never sufficient.
    return StartupDecision(
        status="verification_required",
        reason="receipt_not_production_authorized",
        version=plan.version,
    )


def _inspect_update_recovery(plan):
    """Inspect the update barrier without creating runtime files."""

    from app.core.update_guard import (
        require_update_clear,
        UpdateRecoveryRequired,
    )

    flags = (
        os.O_RDONLY
        | os.O_DIRECTORY
        | os.O_NOFOLLOW
        | os.O_CLOEXEC
    )

    directory = None

    try:
        root = plan.layout.runtime_root

        if (
            not isinstance(root, Path)
            or not root.is_absolute()
            or root == Path("/")
            or ".." in root.parts
        ):
            raise ValueError("Invalid runtime root.")

        directory = os.open("/", flags)

        for component in root.parts[1:]:
            try:
                child = os.open(
                    component,
                    flags,
                    dir_fd=directory,
                )
            except FileNotFoundError:
                return None

            os.close(directory)
            directory = child

        before = os.fstat(directory)

        require_update_clear(directory)

        current = root.lstat()

        if (
            not stat.S_ISDIR(current.st_mode)
            or current.st_dev != before.st_dev
            or current.st_ino != before.st_ino
        ):
            raise ValueError("Runtime directory changed.")

        require_update_clear(directory)

        return None

    except UpdateRecoveryRequired:
        return StartupDecision(
            status="blocked",
            reason="update_recovery_required",
            version=plan.version,
        )

    except (
        OSError,
        ValueError,
        RuntimeError,
        AttributeError,
        TypeError,
    ):
        return StartupDecision(
            status="blocked",
            reason="update_recovery_state_unavailable",
            version=plan.version,
        )

    finally:
        if directory is not None:
            os.close(directory)
