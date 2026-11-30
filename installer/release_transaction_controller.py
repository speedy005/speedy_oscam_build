"""Scoped authenticated release preparation.

This controller binds release evidence to the original
protected installation transaction. It does not authorize
installation, process execution or application startup.
"""

from contextlib import contextmanager

from installer import transaction_integration
from installer import live_release_binding
from installer import authenticated_backend_binding


class ReleaseTransactionControllerError(ValueError):
    """Authenticated release preparation unavailable."""


@contextmanager
def prepare_authenticated_release_transaction(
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
    """Bind one authenticated release to protected preparation."""

    program_root = layout.program_root
    runtime_root = layout.runtime_root

    original = (
        authenticated_backend_binding
        .verify_authenticated_backend_binding(
            evidence,
            layout,
            marker_evidence,
        )
    )

    if (
        layout.program_root != program_root
        or layout.runtime_root != runtime_root
    ):
        raise ReleaseTransactionControllerError(
            "Release layout changed."
        )

    with transaction_integration.prepare_verified_transaction(
        program_root,
        bootstrap_source,
        dependency_source,
        transaction_control,
        bootstrap_control,
        dependency_control,
        lock_document,
        operation="install",
        system_owned=True,
        simulate_offline=False,
        runtime_root=runtime_root,
    ) as preparation:

        with live_release_binding.bind_live_release(
            preparation,
            evidence,
            layout,
            marker_evidence,
        ) as capability:

            def verify_original():
                result = (
                    live_release_binding
                    .verify_live_release_binding(
                        preparation,
                        capability,
                    )
                )

                if (
                    result != original
                    or layout.program_root != program_root
                    or layout.runtime_root != runtime_root
                ):
                    raise ReleaseTransactionControllerError(
                        "Original release evidence changed."
                    )

                return result

            verify_original()

            yield preparation, capability

            verify_original()
