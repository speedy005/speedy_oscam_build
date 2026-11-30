"""Validated diagnostic runtime results.

No execution, installation, network or release
authorization is granted by this module.
"""

from installer.process_execution import ProcessExecutionResult
from installer.bootstrap_target import BootstrapTargets
from installer.runtime_scheme_verification import (
    RuntimeSchemeEvidence,
    verify_reported_runtime_scheme,
)


class RuntimeSchemeResultError(ValueError):
    """Invalid diagnostic runtime result."""


def prepare_runtime_scheme_result(
    evidence,
    digest,
    targets,
):
    """Construct a diagnostic result without publishing it.

    The caller remains responsible for original process
    ownership, successful completion, resource cleanup
    and persistent journal handling.

    The digest is structurally validated here. Its binding
    to the raw report belongs to RuntimeSchemeCapture.
    """

    if type(evidence) is not RuntimeSchemeEvidence:
        raise RuntimeSchemeResultError(
            "Exact runtime scheme evidence required."
        )

    if type(targets) is not BootstrapTargets:
        raise RuntimeSchemeResultError(
            "Exact bootstrap targets required."
        )

    if (
        evidence.evidence_only is not True
        or evidence.destination_paths_match is not True
        or evidence.runtime_scheme_verified is not False
        or evidence.installation_authorized is not False
        or evidence.execution_authorized is not False
        or evidence.network_authorized is not False
    ):
        raise RuntimeSchemeResultError(
            "Invalid diagnostic authorization state."
        )

    if (
        type(digest) is not str
        or len(digest) != 64
        or any(
            char not in "0123456789abcdef"
            for char in digest
        )
    ):
        raise RuntimeSchemeResultError(
            "Invalid runtime report digest."
        )

    if (
        type(evidence.destinations) is not tuple
        or len(evidence.destinations) != 4
        or any(
            type(item) is not tuple
            or len(item) != 2
            or type(item[0]) is not str
            or type(item[1]) is not str
            for item in evidence.destinations
        )
    ):
        raise RuntimeSchemeResultError(
            "Invalid diagnostic destinations."
        )

    try:
        checked = verify_reported_runtime_scheme(
            targets,
            interpreter=str(evidence.interpreter),
            python_version=evidence.python_version,
            scheme=evidence.scheme,
            paths=dict(evidence.destinations),
        )

    except (ValueError, TypeError) as exc:
        raise RuntimeSchemeResultError(
            "Runtime evidence revalidation failed."
        ) from exc

    if checked != evidence:
        raise RuntimeSchemeResultError(
            "Runtime evidence mismatch."
        )

    return ProcessExecutionResult(
        returncode=0,
        runtime_scheme_evidence=evidence,
        runtime_scheme_sha256=digest,
    )
