"""Verify persistent release evidence at execution checkpoints.

Evidence verification alone never authorizes execution.
"""

from installer import release_original_evidence
from installer import release_transaction_storage
from installer import transaction_integration


class ReleaseExecutionEvidenceError(ValueError):
    """Original persistent execution evidence unavailable."""


def verify_release_execution_evidence(
    preparation,
    capability,
    transaction_control,
):
    """Verify the original release and persistent journal."""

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

    if original.evidence_only is not True:
        raise ReleaseExecutionEvidenceError(
            "Diagnostic release evidence required."
        )

    release_transaction_storage.verify_release_transaction(
        transaction_control,
        original,
    )

    persisted = (
        release_transaction_storage.read_release_transaction(
            transaction_control,
            original.transaction_id,
        )
    )

    if persisted != original:
        raise ReleaseExecutionEvidenceError(
            "Persistent release evidence mismatch."
        )

    repeated = (
        release_original_evidence
        .derive_original_release_evidence(
            preparation,
            capability,
        )
    )

    final_root, final_reservation = (
        transaction_integration
        ._require_live_runtime_reservation(preparation)
    )

    if (
        repeated != original
        or final_root != root
        or final_reservation is not reservation
    ):
        raise ReleaseExecutionEvidenceError(
            "Original execution evidence changed."
        )

    release_transaction_storage.verify_release_transaction(
        transaction_control,
        original,
    )

    return original

