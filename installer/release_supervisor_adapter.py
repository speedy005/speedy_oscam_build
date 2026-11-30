"""Authenticated release adapter for supervised installer phases.

Persistent release evidence is diagnostic only.
This adapter grants no execution authorization.
No direct process execution fallback is supported.
"""

from installer import release_original_evidence
from installer import release_transaction_storage
from installer import transaction_integration
from installer import supervised_execution_adapter
from installer import release_phase_binding

from installer.release_transaction_journal import (
    ReleaseTransactionEvidence,
)

from installer.process_execution import (
    ProcessExecutionResult,
)


class ReleaseSupervisorAdapterError(RuntimeError):
    """Original release supervisor binding unavailable."""


def execute_release_supervised_phase(
    preparation,
    capability,
    transaction_control,
    *,
    phase,
    timeout=300,
):
    """Forward one phase using independently verified release evidence."""

    if (
        type(phase) is not str
        or phase not in supervised_execution_adapter.INSTALLER_PHASES
    ):
        raise ReleaseSupervisorAdapterError(
            "Invalid release installation phase."
        )

    if type(timeout) is not int or not 1 <= timeout <= 1800:
        raise ReleaseSupervisorAdapterError(
            "Invalid release installation timeout."
        )

    root, reservation = (
        transaction_integration
        ._require_live_runtime_reservation(preparation)
    )

    original = (
        release_original_evidence
        .derive_original_release_evidence(
            preparation,
            capability,
        )
    )

    if (
        type(original) is not ReleaseTransactionEvidence
        or original.evidence_only is not True
    ):
        raise ReleaseSupervisorAdapterError(
            "Original release evidence required."
        )

    def verify_original():
        current = (
            release_original_evidence
            .derive_original_release_evidence(
                preparation,
                capability,
            )
        )

        current_root, current_reservation = (
            transaction_integration
            ._require_live_runtime_reservation(
                preparation
            )
        )

        if (
            type(current) is not ReleaseTransactionEvidence
            or current != original
            or current_root != root
            or current_reservation is not reservation
        ):
            raise ReleaseSupervisorAdapterError(
                "Original release supervisor binding changed."
            )

        return current

    def verify_persistent():
        verify_original()

        persisted = (
            release_transaction_storage
            .verify_release_transaction(
                transaction_control,
                original,
            )
        )

        if (
            type(persisted) is not ReleaseTransactionEvidence
            or persisted != original
        ):
            raise ReleaseSupervisorAdapterError(
                "Persistent release supervisor evidence changed."
            )

        verify_original()

        return persisted

    verified = verify_persistent()

    with release_phase_binding.bind_release_phase(
        preparation,
        capability,
        transaction_control,
        phase=phase,
        timeout=timeout,
    ) as phase_binding:

        result = (
            supervised_execution_adapter
            .execute_supervised_phase(
                preparation,
                phase=phase,
                expected_backend_sha256=verified.backend_sha256,
                timeout=timeout,
                release_phase_token=phase_binding,
            )
        )

    if (
        type(result) is not ProcessExecutionResult
        or type(result.returncode) is not int
        or result.returncode != 0
    ):
        raise ReleaseSupervisorAdapterError(
            "Successful release supervisor result required."
        )

    verify_persistent()

    return result
