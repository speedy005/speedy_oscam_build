"""Persistent release transaction evidence format.

This module provides serialization only.
A checksum is not a signature or authorization.
No installation or process execution is permitted.
"""

from dataclasses import dataclass
import hashlib
import hmac
import json
import re


MAX_JOURNAL_BYTES = 16384

ID_PATTERN = re.compile(r"[0-9a-f]{32}")
DIGEST_PATTERN = re.compile(r"[0-9a-f]{64}")


class ReleaseTransactionJournalError(ValueError):
    """Invalid persistent release evidence."""


@dataclass(frozen=True)
class ReleaseTransactionEvidence:
    transaction_id: str
    manifest_sha256: str
    backend_sha256: str
    evidence_only: bool = True


def _validate_digest(value):
    if (
        type(value) is not str
        or DIGEST_PATTERN.fullmatch(value) is None
        or value == "0" * 64
    ):
        raise ReleaseTransactionJournalError(
            "Invalid release evidence digest."
        )


def _validate_evidence(evidence):
    if type(evidence) is not ReleaseTransactionEvidence:
        raise ReleaseTransactionJournalError(
            "Exact release evidence required."
        )

    if (
        type(evidence.transaction_id) is not str
        or ID_PATTERN.fullmatch(
            evidence.transaction_id
        ) is None
        or evidence.transaction_id == "0" * 32
    ):
        raise ReleaseTransactionJournalError(
            "Invalid release transaction identity."
        )

    _validate_digest(evidence.manifest_sha256)
    _validate_digest(evidence.backend_sha256)

    if evidence.evidence_only is not True:
        raise ReleaseTransactionJournalError(
            "Release journal cannot authorize execution."
        )


def _canonical(document):
    return json.dumps(
        document,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("ascii")


def _unique_object(pairs):
    result = {}

    for key, value in pairs:
        if key in result:
            raise ReleaseTransactionJournalError(
                "Duplicate release journal key."
            )

        result[key] = value

    return result


def encode_release_transaction(evidence):
    _validate_evidence(evidence)

    document = {
        "schema": 1,
        "transaction_id": evidence.transaction_id,
        "manifest_sha256": evidence.manifest_sha256,
        "backend_sha256": evidence.backend_sha256,
        "evidence_only": True,
    }

    envelope = {
        "document": document,
        "sha256": hashlib.sha256(
            _canonical(document)
        ).hexdigest(),
    }

    raw = _canonical(envelope) + b"\n"

    if len(raw) > MAX_JOURNAL_BYTES:
        raise ReleaseTransactionJournalError(
            "Release journal size exceeded."
        )

    return raw


def decode_release_transaction(raw):
    if (
        type(raw) is not bytes
        or not 0 < len(raw) <= MAX_JOURNAL_BYTES
    ):
        raise ReleaseTransactionJournalError(
            "Invalid release journal size."
        )

    try:
        envelope = json.loads(
            raw.decode("ascii"),
            object_pairs_hook=_unique_object,
        )

        if (
            type(envelope) is not dict
            or set(envelope) != {"document", "sha256"}
        ):
            raise ReleaseTransactionJournalError(
                "Invalid release journal envelope."
            )

        document = envelope["document"]
        digest = envelope["sha256"]

        _validate_digest(digest)

        if (
            type(document) is not dict
            or set(document) != {
                "schema",
                "transaction_id",
                "manifest_sha256",
                "backend_sha256",
                "evidence_only",
            }
            or type(document["schema"]) is not int
            or document["schema"] != 1
        ):
            raise ReleaseTransactionJournalError(
                "Unsupported release journal schema."
            )

        actual = hashlib.sha256(
            _canonical(document)
        ).hexdigest()

        if not hmac.compare_digest(actual, digest):
            raise ReleaseTransactionJournalError(
                "Release journal checksum mismatch."
            )

        evidence = ReleaseTransactionEvidence(
            transaction_id=document["transaction_id"],
            manifest_sha256=document["manifest_sha256"],
            backend_sha256=document["backend_sha256"],
            evidence_only=document["evidence_only"],
        )

        _validate_evidence(evidence)

        if encode_release_transaction(evidence) != raw:
            raise ReleaseTransactionJournalError(
                "Noncanonical release journal."
            )

        return evidence

    except ReleaseTransactionJournalError:
        raise

    except (
        ValueError,
        TypeError,
        UnicodeError,
        RecursionError,
    ) as exc:
        raise ReleaseTransactionJournalError(
            "Release journal parsing failed."
        ) from exc
