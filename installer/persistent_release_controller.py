"""Persistent evidence for authenticated release preparation.

The journal is diagnostic evidence only. It does not
authorize installation, execution, recovery or startup.
"""

from contextlib import contextmanager

from installer import release_transaction_controller
from installer import release_original_evidence
from installer import release_transaction_storage
from installer import transaction_integration


class PersistentReleaseControllerError(ValueError):
    """Persistent original release evidence unavailable."""


@contextmanager
def prepare_persistent_release_transaction(
    evidence,
    layout,
    marker_evidence,
    bootstrap_source,
    dependency_source,
    transaction_control,
    bootstrap_control,
    dependency_control,
    lock_document,
):
    """Persist original evidence within the protected scope."""

    with (
        release_transaction_controller
        .prepare_authenticated_release_transaction(
            evidence,
            layout,
            marker_evidence,
            bootstrap_source,
            dependency_source,
            transaction_control,
            bootstrap_control,
            dependency_control,
            lock_document,
        )
    ) as binding:

        preparation, capability = binding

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
                current != original
                or current_root != root
                or current_reservation is not reservation
            ):
                raise PersistentReleaseControllerError(
                    "Original release transaction changed."
                )

            return current

        def verify_persistent():
            verify_original()

            release_transaction_storage.verify_release_transaction(
                transaction_control,
                original,
            )

            persisted = (
                release_transaction_storage
                .read_release_transaction(
                    transaction_control,
                    original.transaction_id,
                )
            )

            if persisted != original:
                raise PersistentReleaseControllerError(
                    "Persistent release evidence mismatch."
                )

            verify_original()

            return persisted

        verify_original()

        release_transaction_storage.create_release_transaction(
            transaction_control,
            original,
        )

        verify_persistent()

        yield preparation, capability

        verify_persistent()
