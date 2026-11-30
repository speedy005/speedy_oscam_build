"""Fail-closed release execution prerequisite policy.

Successful verification is evidence only.
This module grants no process creation, installation,
network or production authorization.
"""

from installer.installation_preflight import (
    InstallationPreflight,
)


class ReleaseExecutionPolicyError(RuntimeError):
    """Release execution prerequisites unavailable."""


REQUIRED_VERIFICATIONS = (
    "shared_environment_verified",
    "dependency_snapshot_verified",
    "combined_destinations_verified",
    "combined_entry_points_verified",
    "release_authentication_verified",
    "runtime_scheme_verified",
    "filesystem_isolation_verified",
    "network_isolation_verified",
    "generated_script_contents_verified",
)


REQUIRED_DISABLED_FLAGS = (
    "bootstrap_authorized",
    "installation_authorized",
    "network_authorized",
    "execution_performed",
)


def verify_release_execution_prerequisites(preflight):
    """Verify static prerequisites without granting authority."""

    if type(preflight) is not InstallationPreflight:
        raise ReleaseExecutionPolicyError(
            "Exact installation preflight required."
        )

    missing = tuple(
        name
        for name in REQUIRED_VERIFICATIONS
        if getattr(preflight, name, None) is not True
    )

    if missing:
        raise ReleaseExecutionPolicyError(
            "Release prerequisites missing: "
            + ", ".join(missing)
        )

    unexpected = tuple(
        name
        for name in REQUIRED_DISABLED_FLAGS
        if getattr(preflight, name, None) is not False
    )

    if unexpected:
        raise ReleaseExecutionPolicyError(
            "Unexpected static authorization: "
            + ", ".join(unexpected)
        )

    return None


def verify_release_stage_prerequisites(
    preflight,
    *,
    stage,
):
    """Check stage-specific diagnostic evidence.

    This function does not establish the authenticity
    of individual flags and grants no execution authority.
    """

    from installer.release_verification_stages import (
        VerificationStage,
    )

    if type(preflight) is not InstallationPreflight:
        raise ReleaseExecutionPolicyError(
            "Exact installation preflight required."
        )

    if type(stage) is not VerificationStage:
        raise ReleaseExecutionPolicyError(
            "Exact verification stage required."
        )

    common = (
        "shared_environment_verified",
        "dependency_snapshot_verified",
        "combined_destinations_verified",
        "combined_entry_points_verified",
        "release_authentication_verified",
        "runtime_scheme_verified",
    )

    isolation = (
        "filesystem_isolation_verified",
        "network_isolation_verified",
    )

    post_execution = (
        "generated_script_contents_verified",
    )

    if stage is VerificationStage.PREPARATION:
        required = common

    elif stage is VerificationStage.PROCESS_ISOLATION:
        required = common + isolation

    elif stage is VerificationStage.POST_EXECUTION:
        required = common + isolation + post_execution

    else:
        raise ReleaseExecutionPolicyError(
            "Unsupported verification stage."
        )

    unexpected = tuple(
        name
        for name in REQUIRED_DISABLED_FLAGS
        if getattr(preflight, name, None) is not False
    )

    if unexpected:
        raise ReleaseExecutionPolicyError(
            "Unexpected static authorization: "
            + ", ".join(unexpected)
        )

    missing = tuple(
        name
        for name in required
        if getattr(preflight, name, None) is not True
    )

    if missing:
        raise ReleaseExecutionPolicyError(
            "Release stage prerequisites missing: "
            + ", ".join(missing)
        )

    return None
