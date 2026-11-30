"""Simulated execution of verified offline installation plans."""

from dataclasses import dataclass

from installer.transaction_integration import (
    VerifiedPreparation,
    _validate_preflight,
)

from installer.installation_preflight import (
    verify_installation_preflight,
)


class OfflineExecutionError(ValueError):
    """Invalid offline execution preparation."""


@dataclass(frozen=True)
class OfflineExecutionResult:
    completed_phases: tuple[str, ...]
    simulated: bool = True
    execution_performed: bool = False
    dependencies_verified: bool = False
    installation_complete: bool = False
    production_authorized: bool = False


def simulate_offline_execution(
    preparation,
    *,
    confirmed=False,
    fail_phase=None,
):
    """Exercise the command sequence without executing commands."""

    if confirmed is not True:
        raise OfflineExecutionError(
            "Explicit simulation confirmation required."
        )

    if not isinstance(preparation, VerifiedPreparation):
        raise OfflineExecutionError(
            "Verified preparation required."
        )

    if (
        preparation.preparation_only is not True
        or preparation.installation_authorized is not False
        or preparation.network_authorized is not False
        or preparation.execution_performed is not False
    ):
        raise OfflineExecutionError(
            "Unexpected preparation authorization."
        )

    bootstrap = preparation.bootstrap_session
    dependencies = preparation.dependency_session

    if bootstrap is None or dependencies is None:
        raise OfflineExecutionError(
            "Protected sessions required."
        )

    if (
        bootstrap.root != preparation.bootstrap_session_root
        or dependencies.root != preparation.dependency_session_root
    ):
        raise OfflineExecutionError(
            "Session identity mismatch."
        )

    preflight = preparation.preflight
    _validate_preflight(preflight)

    def revalidate():
        current = verify_installation_preflight(
            bootstrap,
            dependencies,
        )

        if current != preflight:
            raise OfflineExecutionError(
                "Installation preflight changed."
            )

    revalidate()

    bootstrap_command = preflight.bootstrap.command
    plan = dependencies.plan

    phases = (
        ("offline_bootstrap", bootstrap_command),
        ("offline_dependencies", plan.installation_command),
        ("dependency_check", plan.verification_command),
    )

    if fail_phase is not None and fail_phase not in {
        phase for phase, _ in phases
    }:
        raise OfflineExecutionError(
            "Unknown simulated failure phase."
        )

    for command in (
        bootstrap_command,
        plan.installation_command,
    ):
        if (
            "--no-index" not in command
            or "--no-deps" not in command
        ):
            raise OfflineExecutionError(
                "Unsafe offline command."
            )

    if "--require-hashes" not in plan.installation_command:
        raise OfflineExecutionError(
            "Dependency hash verification required."
        )

    if (
        plan.offline_only is not True
        or plan.hashes_required is not True
        or plan.binary_packages_only is not True
        or plan.installation_authorized is not False
        or plan.network_authorized is not False
        or plan.execution_performed is not False
    ):
        raise OfflineExecutionError(
            "Unexpected dependency plan authorization."
        )

    completed = []

    for phase, command in phases:
        revalidate()

        if (
            not isinstance(command, tuple)
            or not command
            or command[0] != str(plan.interpreter)
            or not all(
                isinstance(argument, str)
                and argument
                for argument in command
            )
        ):
            raise OfflineExecutionError(
                "Invalid command sequence."
            )

        if phase == fail_phase:
            raise OfflineExecutionError(
                "Simulated failure: " + phase
            )

        # Deliberately no subprocess, shell, runner
        # or external execution callback.
        completed.append(phase)

    revalidate()

    return OfflineExecutionResult(
        completed_phases=tuple(completed),
    )


EXECUTION_REQUIREMENTS = (
    "shared_environment_verified",
    "dependency_snapshot_verified",
    "combined_destinations_verified",
    "combined_entry_points_verified",
    "release_authentication_verified",
    "runtime_scheme_verified",
    "filesystem_isolation_verified",
    "network_isolation_verified",
    "generated_script_contents_verified",
    "bootstrap_authorized",
    "installation_authorized",
)


def execution_blockers(preflight):
    """Report missing execution prerequisites without side effects."""

    from installer.installation_preflight import (
        InstallationPreflight,
    )

    if not isinstance(preflight, InstallationPreflight):
        raise OfflineExecutionError(
            "Installation preflight required."
        )

    blockers = [
        name
        for name in EXECUTION_REQUIREMENTS
        if getattr(preflight, name) is not True
    ]

    if preflight.network_authorized is not False:
        blockers.append("network_must_remain_disabled")

    if preflight.execution_performed is not False:
        blockers.append("execution_already_performed")

    return tuple(blockers)


def require_execution_authorization(preflight):
    """Reject execution until all prerequisites are satisfied."""

    blockers = execution_blockers(preflight)

    if blockers:
        raise OfflineExecutionError(
            "Execution blocked: " + ", ".join(blockers)
        )

    # A static preflight is not an execution capability.
    # Production remains disabled until trusted runtime
    # evidence and a protected execution session exist.
    raise OfflineExecutionError(
        "Production execution capability unavailable."
    )
