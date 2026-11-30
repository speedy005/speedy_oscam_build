"""Installer verification stage definitions.

This module describes verification timing only.
It does not establish evidence or authorize execution.
"""

from enum import Enum
from types import MappingProxyType


class VerificationStageError(ValueError):
    """Invalid verification stage or requirement."""


class VerificationStage(Enum):
    PREPARATION = "preparation"
    PROCESS_ISOLATION = "process_isolation"
    POST_EXECUTION = "post_execution"


_REQUIREMENTS = MappingProxyType({
    "release_authentication_verified":
        VerificationStage.PREPARATION,
    "runtime_scheme_verified":
        VerificationStage.PREPARATION,
    "filesystem_isolation_verified":
        VerificationStage.PROCESS_ISOLATION,
    "network_isolation_verified":
        VerificationStage.PROCESS_ISOLATION,
    "generated_script_contents_verified":
        VerificationStage.POST_EXECUTION,
})


def verification_stage(requirement):
    """Return the required stage without granting authority."""

    if type(requirement) is not str:
        raise VerificationStageError(
            "Invalid verification requirement."
        )

    try:
        return _REQUIREMENTS[requirement]

    except KeyError as exc:
        raise VerificationStageError(
            "Unknown verification requirement."
        ) from exc


def requirements_for_stage(stage):
    """Return immutable requirement names for one stage."""

    if type(stage) is not VerificationStage:
        raise VerificationStageError(
            "Invalid verification stage."
        )

    return tuple(
        name
        for name, required_stage in _REQUIREMENTS.items()
        if required_stage is stage
    )


def all_verification_requirements():
    """Return all known requirements without evidence flags."""

    return tuple(_REQUIREMENTS)
