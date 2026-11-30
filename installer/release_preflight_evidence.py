"""Transaction-bound release preflight evidence.

This module does not modify the original preflight
or authorize process execution or installation.
"""

from dataclasses import dataclass
import re

from installer import transaction_integration
from installer import release_execution_evidence

from installer.installation_preflight import (
    InstallationPreflight,
)

from installer.release_transaction_journal import (
    ReleaseTransactionEvidence,
)


class ReleasePreflightEvidenceError(ValueError):
    """Original authenticated preflight unavailable."""


@dataclass(frozen=True)
class ReleasePreflightEvidence:
    transaction_id: str
    manifest_sha256: str
    backend_sha256: str
    dependency_lock_sha256: str
    release_authentication_verified: bool = True
    evidence_only: bool = True
    installation_authorized: bool = False
    execution_authorized: bool = False
    network_authorized: bool = False


def _require_digest(value):
    if (
        type(value) is not str
        or re.fullmatch("[0-9a-f]{64}", value) is None
    ):
        raise ReleasePreflightEvidenceError(
            "Invalid evidence digest."
        )


def verify_release_preflight_evidence(
    preparation,
    capability,
    transaction_control,
    *,
    preflight,
):
    """Derive evidence from the original authenticated transaction."""

    def verify_original():
        actual = (
            transaction_integration.verify_live_preparation(
                preparation
            )
        )

        if actual is not preparation:
            raise ReleasePreflightEvidenceError(
                "Original live preparation required."
            )

        if (
            type(preflight) is not InstallationPreflight
            or preparation.preflight is not preflight
        ):
            raise ReleasePreflightEvidenceError(
                "Original installation preflight required."
            )

        for name in (
            "shared_environment_verified",
            "dependency_snapshot_verified",
            "combined_destinations_verified",
            "combined_entry_points_verified",
        ):
            if getattr(preflight, name) is not True:
                raise ReleasePreflightEvidenceError(
                    "Incomplete original preflight."
                )

        for name in (
            "bootstrap_authorized",
            "installation_authorized",
            "network_authorized",
            "execution_performed",
        ):
            if getattr(preflight, name) is not False:
                raise ReleasePreflightEvidenceError(
                    "Unexpected preflight authorization."
                )

        _require_digest(
            preflight.dependency_lock_sha256
        )

        return (
            preflight.program_root,
            preflight.dependency_lock_sha256,
        )

    original = verify_original()

    root, reservation = (
        transaction_integration
        ._require_live_runtime_reservation(preparation)
    )

    evidence = (
        release_execution_evidence
        .verify_release_execution_evidence(
            preparation,
            capability,
            transaction_control,
        )
    )

    if (
        type(evidence) is not ReleaseTransactionEvidence
        or evidence.evidence_only is not True
    ):
        raise ReleasePreflightEvidenceError(
            "Original release evidence required."
        )

    if (
        type(evidence.transaction_id) is not str
        or re.fullmatch(
            "[0-9a-f]{32}",
            evidence.transaction_id,
        ) is None
    ):
        raise ReleasePreflightEvidenceError(
            "Invalid transaction identity."
        )

    _require_digest(evidence.manifest_sha256)
    _require_digest(evidence.backend_sha256)

    repeated = (
        release_execution_evidence
        .verify_release_execution_evidence(
            preparation,
            capability,
            transaction_control,
        )
    )

    final_root, final_reservation = (
        transaction_integration
        ._require_live_runtime_reservation(preparation)
    )

    if (
        repeated != evidence
        or final_root != root
        or final_reservation is not reservation
        or verify_original() != original
    ):
        raise ReleasePreflightEvidenceError(
            "Original preflight evidence changed."
        )

    return ReleasePreflightEvidence(
        transaction_id=evidence.transaction_id,
        manifest_sha256=evidence.manifest_sha256,
        backend_sha256=evidence.backend_sha256,
        dependency_lock_sha256=original[1],
    )
