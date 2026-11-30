"""Derive persistent evidence from an original live release.

This module grants no installation, execution or startup
authorization.
"""

from installer import live_release_binding
from installer import transaction_integration
from installer import backend_trust_policy

from installer.installation_transaction import (
    TransactionState,
)

from installer.release_transaction_journal import (
    ReleaseTransactionEvidence,
)


class OriginalReleaseEvidenceError(ValueError):
    """Original release transaction evidence unavailable."""


def derive_original_release_evidence(
    preparation,
    capability,
):
    """Derive evidence without accepting caller-supplied hashes."""

    if (
        transaction_integration.verify_live_preparation(
            preparation
        ) is not preparation
    ):
        raise OriginalReleaseEvidenceError(
            "Original preparation required."
        )

    transaction = preparation.transaction

    if (
        type(transaction) is not TransactionState
        or transaction.operation != "install"
        or type(transaction.state) is not str
        or type(transaction.revision) is not int
        or (transaction.state, transaction.revision) not in (
            ("preflight_verified", 1),
            ("execution_started", 2),
            ("execution_verified", 3),
        )
        or transaction.preparation_only is not True
        or transaction.installation_authorized is not False
        or transaction.network_authorized is not False
        or transaction.execution_performed is not False
    ):
        raise OriginalReleaseEvidenceError(
            "Invalid original transaction state."
        )

    transaction_id = transaction.transaction_id

    if (
        type(transaction_id) is not str
        or len(transaction_id) != 32
        or any(
            char not in "0123456789abcdef"
            for char in transaction_id
        )
    ):
        raise OriginalReleaseEvidenceError(
            "Invalid original transaction identifier."
        )

    root, reservation = (
        transaction_integration
        ._require_live_runtime_reservation(preparation)
    )

    original = (
        live_release_binding.verify_live_release_binding(
            preparation,
            capability,
        )
    )

    if type(original) is not tuple or len(original) != 2:
        raise OriginalReleaseEvidenceError(
            "Invalid authenticated release evidence."
        )

    manifest, policy = original

    manifest = backend_trust_policy.validate_backend_digest(
        manifest
    )

    policy = backend_trust_policy.validate_backend_policy(
        policy
    )

    backend = backend_trust_policy.inspect_backend_policy_match(
        policy
    )

    backend_trust_policy.match_backend_digest(
        policy,
        backend,
    )

    repeated = (
        live_release_binding.verify_live_release_binding(
            preparation,
            capability,
        )
    )

    if repeated != original:
        raise OriginalReleaseEvidenceError(
            "Authenticated release evidence changed."
        )

    repeated_backend = (
        backend_trust_policy.inspect_backend_policy_match(
            policy
        )
    )

    if repeated_backend != backend:
        raise OriginalReleaseEvidenceError(
            "Measured backend changed."
        )

    final = (
        live_release_binding.verify_live_release_binding(
            preparation,
            capability,
        )
    )

    final_root, final_reservation = (
        transaction_integration
        ._require_live_runtime_reservation(preparation)
    )

    if (
        final != original
        or final_root != root
        or final_reservation is not reservation
        or preparation.transaction is not transaction
        or transaction.transaction_id != transaction_id
    ):
        raise OriginalReleaseEvidenceError(
            "Original transaction evidence changed."
        )

    return ReleaseTransactionEvidence(
        transaction_id=transaction_id,
        manifest_sha256=manifest,
        backend_sha256=backend,
        evidence_only=True,
    )
