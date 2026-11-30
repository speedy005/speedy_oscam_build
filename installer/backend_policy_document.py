"""Canonical isolation backend policy document.

Parsing establishes document validity only.
Authentication and execution authorization are separate.
"""

import json

from installer.backend_trust_policy import (
    BACKEND_PATH,
    BackendTrustPolicyError,
    validate_backend_policy,
)

POLICY_SCHEMA = 1
POLICY_PATH = "installer/backend-trust.json"
MAX_POLICY_BYTES = 32768


def _unique_object(pairs):
    result = {}

    for key, value in pairs:
        if key in result:
            raise BackendTrustPolicyError(
                "Duplicate backend policy key."
            )
        result[key] = value

    return result


def backend_policy_bytes(digests):
    policy = validate_backend_policy(digests)

    document = {
        "schema": POLICY_SCHEMA,
        "backend": BACKEND_PATH,
        "sha256": list(policy),
    }

    raw = (
        json.dumps(
            document,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        ) + chr(10)
    ).encode("ascii")

    if len(raw) > MAX_POLICY_BYTES:
        raise BackendTrustPolicyError(
            "Backend policy document too large."
        )

    return raw


def parse_backend_policy_document(raw):
    """Validate exact canonical policy bytes.

    No signature verification, filesystem access,
    backend measurement or authorization is performed.
    """

    if (
        type(raw) is not bytes
        or not 0 < len(raw) <= MAX_POLICY_BYTES
    ):
        raise BackendTrustPolicyError(
            "Invalid backend policy document size."
        )

    try:
        data = json.loads(
            raw.decode("ascii"),
            object_pairs_hook=_unique_object,
        )

        if (
            type(data) is not dict
            or set(data) != {
                "schema", "backend", "sha256"
            }
            or type(data["schema"]) is not int
            or data["schema"] != POLICY_SCHEMA
            or type(data["backend"]) is not str
            or data["backend"] != BACKEND_PATH
            or type(data["sha256"]) is not list
        ):
            raise BackendTrustPolicyError(
                "Invalid backend policy document schema."
            )

        digests = validate_backend_policy(
            tuple(data["sha256"])
        )

        if backend_policy_bytes(digests) != raw:
            raise BackendTrustPolicyError(
                "Noncanonical backend policy document."
            )

        return digests

    except BackendTrustPolicyError:
        raise

    except (
        ValueError,
        TypeError,
        RecursionError,
    ) as exc:
        raise BackendTrustPolicyError(
            "Invalid backend policy document."
        ) from exc
