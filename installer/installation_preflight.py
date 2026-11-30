"""Combined static installation preflight verification."""

from dataclasses import dataclass
from pathlib import Path
import hashlib

from installer.bootstrap_session import (
    PreparedBootstrapSession,
)

from installer.installation_session import (
    PreparedInstallationSession,
)

from installer.bootstrap_target import (
    BootstrapTargetError,
    TargetedBootstrapPlan,
    plan_targeted_bootstrap,
)

from installer.wheel_storage import (
    VerifiedWheel,
    parse_wheel_filename,
)

from installer.wheel_inventory import (
    WheelInventoryError,
    VerifiedInstallationInventory,
    verify_installation_inventory,
)

from installer.wheel_entry_points import (
    WheelEntryPointError,
    VerifiedEntryPointInventory,
    verify_entry_point_inventory,
)

from installer.offline_installation import (
    OfflineInstallationError,
)

from installer.installation_session import (
    InstallationSessionError,
    _verify_lock,
)


class InstallationPreflightError(ValueError):
    """Incomplete or unsafe installation preflight."""


@dataclass(frozen=True)
class InstallationPreflight:
    program_root: Path
    bootstrap: TargetedBootstrapPlan
    inventory: VerifiedInstallationInventory
    entry_points: VerifiedEntryPointInventory
    dependency_lock_sha256: str
    bootstrap_packages: tuple[str, ...]
    dependency_packages: tuple[str, ...]
    shared_environment_verified: bool = True
    dependency_snapshot_verified: bool = True
    combined_destinations_verified: bool = True
    combined_entry_points_verified: bool = True
    release_authentication_verified: bool = False
    runtime_scheme_verified: bool = False
    filesystem_isolation_verified: bool = False
    network_isolation_verified: bool = False
    generated_script_contents_verified: bool = False
    bootstrap_authorized: bool = False
    installation_authorized: bool = False
    network_authorized: bool = False
    execution_performed: bool = False


def _validate_sessions(bootstrap, installation):
    if not isinstance(
        bootstrap,
        PreparedBootstrapSession,
    ):
        raise InstallationPreflightError(
            "Prepared bootstrap session required."
        )

    if not isinstance(
        installation,
        PreparedInstallationSession,
    ):
        raise InstallationPreflightError(
            "Prepared installation session required."
        )

    if (
        bootstrap.snapshot_verified is not True
        or bootstrap.bootstrap_authorized is not False
        or bootstrap.installation_authorized is not False
        or bootstrap.network_authorized is not False
        or bootstrap.execution_performed is not False
        or installation.lock_materialized is not True
        or installation.wheel_snapshot_verified is not True
        or installation.installation_authorized is not False
        or installation.network_authorized is not False
        or installation.execution_performed is not False
    ):
        raise InstallationPreflightError(
            "Invalid installation session state."
        )

    if (
        bootstrap.environment.program_root
        != installation.plan.program_root
        or bootstrap.environment.interpreter
        != installation.plan.interpreter
    ):
        raise InstallationPreflightError(
            "Installation environments do not match."
        )

    if (
        bootstrap.root == installation.root
        or bootstrap.root in installation.root.parents
        or installation.root in bootstrap.root.parents
    ):
        raise InstallationPreflightError(
            "Installation session roots overlap."
        )


def _verify_dependency_snapshot(session):
    plan = session.plan

    if (
        session.wheel_root != plan.wheel_root
        or session.lock_path != plan.lock_path
        or session.lock_sha256 != plan.lock_sha256
    ):
        raise InstallationPreflightError(
            "Dependency snapshot identity mismatch."
        )

    if hashlib.sha256(
        plan.lock_content
    ).hexdigest() != session.lock_sha256:
        raise InstallationPreflightError(
            "Dependency lock digest mismatch."
        )

    _verify_lock(
        session.lock_path,
        plan.lock_content,
        session.lock_sha256,
    )

    # Reverify the package set directly. The original
    # planning function expects an absent lock target,
    # whereas this session already contains its lock.

    from installer.python_dependencies import (
        read_requirements,
    )

    from installer.package_verification import (
        verify_package_set,
    )

    requirements = read_requirements(
        plan.program_root / "requirements.txt"
    )

    if isinstance(requirements, tuple):
        requirements = requirements[0]

    if not isinstance(requirements, bytes):
        raise InstallationPreflightError(
            "Unexpected requirements reader result."
        )

    packages = verify_package_set(
        session.wheel_root,
        requirements,
        plan.lock_content,
    )

    if packages != plan.packages:
        raise InstallationPreflightError(
            "Dependency package snapshot changed."
        )

    return packages


def _bootstrap_wheels(plan, session):
    selected = tuple(
        wheel
        for wheel in session.payload.inventory.wheels
        if wheel.name == "pip"
    )

    if len(selected) != 1:
        raise InstallationPreflightError(
            "Exactly one bootstrap pip wheel required."
        )

    wheel = selected[0]

    if (
        wheel.path != plan.bootstrap.pip_wheel
        or wheel.sha256 != plan.bootstrap.pip_sha256
    ):
        raise InstallationPreflightError(
            "Bootstrap pip identity mismatch."
        )

    return (
        (
            wheel.path,
            VerifiedWheel(
                filename=wheel.path.name,
                identity=parse_wheel_filename(
                    wheel.path.name
                ),
                size=wheel.size,
                sha256=wheel.sha256,
            ),
        ),
    )


def verify_installation_preflight(
    bootstrap_session,
    installation_session,
):
    """Combine all static checks without executing commands."""

    _validate_sessions(
        bootstrap_session,
        installation_session,
    )

    try:
        bootstrap = plan_targeted_bootstrap(
            bootstrap_session
        )

        dependencies = _verify_dependency_snapshot(
            installation_session
        )

        bootstrap_wheels = _bootstrap_wheels(
            bootstrap,
            bootstrap_session,
        )

        dependency_wheels = tuple(
            (
                installation_session.wheel_root
                / wheel.filename,
                wheel,
            )
            for wheel in dependencies.storage.wheels
        )

        wheels = (
            *bootstrap_wheels,
            *dependency_wheels,
        )

        inventory = verify_installation_inventory(
            bootstrap.targets,
            wheels,
        )

        entry_points = verify_entry_point_inventory(
            bootstrap.targets,
            wheels,
        )

        if (
            plan_targeted_bootstrap(
                bootstrap_session
            ) != bootstrap
        ):
            raise InstallationPreflightError(
                "Bootstrap plan changed."
            )

        if (
            _verify_dependency_snapshot(
                installation_session
            ) != dependencies
        ):
            raise InstallationPreflightError(
                "Dependency snapshot changed."
            )

        if verify_installation_inventory(
            bootstrap.targets,
            wheels,
        ) != inventory:
            raise InstallationPreflightError(
                "Combined wheel inventory changed."
            )

        if verify_entry_point_inventory(
            bootstrap.targets,
            wheels,
        ) != entry_points:
            raise InstallationPreflightError(
                "Combined entry point inventory changed."
            )

        return InstallationPreflight(
            program_root=(
                bootstrap.bootstrap.program_root
            ),
            bootstrap=bootstrap,
            inventory=inventory,
            entry_points=entry_points,
            dependency_lock_sha256=(
                installation_session.lock_sha256
            ),
            bootstrap_packages=("pip",),
            dependency_packages=tuple(
                sorted(
                    wheel.identity.name
                    for _, wheel in dependency_wheels
                )
            ),
        )

    except InstallationPreflightError:
        raise

    except (
        BootstrapTargetError,
        WheelInventoryError,
        WheelEntryPointError,
        OfflineInstallationError,
        InstallationSessionError,
        OSError,
        ValueError,
    ) as exc:
        raise InstallationPreflightError(
            "Combined installation preflight failed."
        ) from exc
