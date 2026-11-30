"""Bind backend policy to authenticated installed program bytes.

This verification grants no execution authorization.
"""

from installer.authenticated_program_binding import (
    verify_authenticated_program_binding,
)

from installer.authenticated_backend_policy import (
    authenticate_backend_policy,
    read_backend_policy_file,
)

from installer.backend_trust_policy import (
    BackendTrustPolicyError,
)


def verify_authenticated_backend_binding(
    evidence,
    layout,
    marker_evidence,
):
    """Verify program and backend policy against one release."""

    original = verify_authenticated_program_binding(
        evidence,
        layout,
        marker_evidence,
    )

    root = layout.program_root

    raw = read_backend_policy_file(root)

    digests = authenticate_backend_policy(
        evidence,
        raw,
    )

    repeated = verify_authenticated_program_binding(
        evidence,
        layout,
        marker_evidence,
    )

    if repeated != original:
        raise BackendTrustPolicyError(
            "Authenticated program binding changed."
        )

    if layout.program_root != root:
        raise BackendTrustPolicyError(
            "Authenticated program root changed."
        )

    if read_backend_policy_file(root) != raw:
        raise BackendTrustPolicyError(
            "Authenticated backend policy changed."
        )

    return original, digests
