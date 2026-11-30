"""Installer backend digest policy validation.

A validated policy is not authenticated release evidence.
A matching digest is not execution authorization.
"""

import hmac

from installer import process_isolation


MAX_BACKEND_DIGESTS = 256

BACKEND_PATH = "/usr/bin/bwrap"


class BackendTrustPolicyError(ValueError):
    """Invalid or unsupported isolation backend policy."""


def validate_backend_digest(value):
    """Require a canonical nonzero SHA256 digest."""

    if (
        type(value) is not str
        or len(value) != 64
        or value == "0" * 64
        or any(
            char not in "0123456789abcdef"
            for char in value
        )
    ):
        raise BackendTrustPolicyError(
            "Invalid backend digest."
        )

    return value


def validate_backend_policy(digests):
    """Validate a bounded immutable digest inventory."""

    if (
        type(digests) is not tuple
        or not 1 <= len(digests) <= MAX_BACKEND_DIGESTS
    ):
        raise BackendTrustPolicyError(
            "Invalid backend digest inventory."
        )

    for digest in digests:
        validate_backend_digest(digest)

    if len(set(digests)) != len(digests):
        raise BackendTrustPolicyError(
            "Duplicate backend digest."
        )

    if tuple(sorted(digests)) != digests:
        raise BackendTrustPolicyError(
            "Noncanonical backend digest inventory."
        )

    return digests


def match_backend_digest(digests, measured):
    """Match measured integrity against supplied policy data."""

    policy = validate_backend_policy(digests)
    measured = validate_backend_digest(measured)

    matches = tuple(
        digest
        for digest in policy
        if hmac.compare_digest(digest, measured)
    )

    if len(matches) != 1:
        raise BackendTrustPolicyError(
            "Isolation backend not listed in policy."
        )

    return matches[0]


def inspect_backend_policy_match(digests):
    """Perform read-only backend measurement and policy matching.

    The caller must separately establish authenticated policy
    provenance. This function does not authorize execution.
    """

    policy = validate_backend_policy(digests)

    first = process_isolation.measure_isolation_backend()

    expected = match_backend_digest(policy, first)

    second = process_isolation.measure_isolation_backend()

    if (
        validate_backend_digest(second) != expected
        or match_backend_digest(policy, second) != expected
    ):
        raise BackendTrustPolicyError(
            "Isolation backend changed during policy inspection."
        )

    return expected
