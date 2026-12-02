import hashlib
from dataclasses import replace

import pytest

from installer import authenticated_backend_policy as policy
from installer import signed_release
from installer import process_isolation

from installer.backend_policy_document import (
    POLICY_PATH,
    backend_policy_bytes,
)

from installer.backend_trust_policy import (
    BackendTrustPolicyError,
)

from installer.release_manifest import (
    ReleaseManifest,
    FileRecord,
)


A = "a" * 64
B = "b" * 64
RAW = backend_policy_bytes((A, B))


def record(raw=RAW):
    return FileRecord(
        POLICY_PATH,
        len(raw),
        hashlib.sha256(raw).hexdigest(),
    )


def manifest(*records):
    return ReleaseManifest("0.1.0", tuple(records))


@pytest.fixture
def evidence():
    # Synthetic evidence is used only with mocked verification.
    return signed_release.SignedRelease(
        prepared=None,
        authentication=None,
    )


@pytest.fixture
def verifier(monkeypatch, evidence):
    calls = []
    inventories = [manifest(record())]

    def verify(candidate):
        assert candidate is evidence
        calls.append(candidate)
        return inventories[min(
            len(calls) - 1,
            len(inventories) - 1,
        )]

    monkeypatch.setattr(
        signed_release,
        "verify_authenticated_release_inventory",
        verify,
    )

    # These unit tests do not construct a complete release tree.
    # Full manifest validation remains in the real verifier.
    monkeypatch.setattr(
        policy,
        "manifest_bytes",
        lambda value: repr(value).encode("utf-8"),
    )

    return calls, inventories


def test_valid_authenticated_policy(evidence, verifier):
    calls, inventories = verifier

    assert policy.authenticate_backend_policy(
        evidence, RAW
    ) == (A, B)

    assert len(calls) == 2


@pytest.mark.parametrize("candidate", [
    None, True, False, {}, (), "release",
])
def test_invalid_release(candidate, verifier):
    calls, inventories = verifier

    with pytest.raises(
        BackendTrustPolicyError,
        match="Exact signed release",
    ):
        policy.authenticate_backend_policy(candidate, RAW)

    assert calls == []


@pytest.mark.parametrize("raw", [
    None, True, "", b"", bytearray(RAW),
    b"x" * 32769,
])
def test_invalid_bytes(evidence, verifier, raw):
    calls, inventories = verifier

    with pytest.raises(
        BackendTrustPolicyError,
        match="Invalid backend policy bytes",
    ):
        policy.authenticate_backend_policy(evidence, raw)

    assert calls == []


@pytest.mark.parametrize("damage", [
    "missing",
    "duplicate",
    "wrong_path",
    "wrong_size",
    "boolean_size",
    "wrong_digest",
    "zero_digest",
    "uppercase_digest",
    "invalid_manifest",
])
def test_invalid_record(evidence, verifier, damage):
    calls, inventories = verifier
    original = record()

    if damage == "missing":
        value = manifest()
    elif damage == "duplicate":
        value = manifest(original, original)
    elif damage == "wrong_path":
        value = manifest(replace(
            original, path="backend-trust.json"
        ))
    elif damage == "wrong_size":
        value = manifest(replace(
            original, size=len(RAW) + 1
        ))
    elif damage == "boolean_size":
        value = manifest(replace(
            original, size=True
        ))
    elif damage == "wrong_digest":
        value = manifest(replace(
            original, sha256=A
        ))
    elif damage == "zero_digest":
        value = manifest(replace(
            original, sha256="0" * 64
        ))
    elif damage == "uppercase_digest":
        value = manifest(replace(
            original, sha256="A" * 64
        ))
    else:
        value = None

    inventories[:] = [value]

    with pytest.raises(BackendTrustPolicyError):
        policy.authenticate_backend_policy(evidence, RAW)

    assert len(calls) == 1


def test_tampered_bytes(evidence, verifier):
    changed = RAW.replace(
        A.encode("ascii"),
        ("c" * 64).encode("ascii"),
    )

    assert len(changed) == len(RAW)

    with pytest.raises(
        BackendTrustPolicyError,
        match="digest mismatch",
    ):
        policy.authenticate_backend_policy(
            evidence, changed
        )


@pytest.mark.parametrize("raw", [
    b"{}",
    b"[]",
    RAW + bytes([10]),
    RAW.rstrip(),
])
def test_authenticated_but_invalid_document(
    evidence, verifier, raw,
):
    calls, inventories = verifier
    inventories[:] = [manifest(record(raw))]

    with pytest.raises(BackendTrustPolicyError):
        policy.authenticate_backend_policy(evidence, raw)

    assert len(calls) == 1


@pytest.mark.parametrize("damage", [
    "missing",
    "changed_record",
    "changed_inventory",
    "changed_version",
])
def test_changed_inventory(evidence, verifier, damage):
    calls, inventories = verifier
    original = record()

    if damage == "missing":
        changed = manifest()
    elif damage == "changed_record":
        changed = manifest(replace(
            original, sha256=A
        ))
    elif damage == "changed_inventory":
        changed = manifest(
            original,
            FileRecord("VERSION", 5, A),
        )
    else:
        changed = ReleaseManifest(
            "0.1.1", (original,)
        )

    inventories.append(changed)

    with pytest.raises(BackendTrustPolicyError):
        policy.authenticate_backend_policy(evidence, RAW)

    assert len(calls) == 2


@pytest.mark.parametrize("failure_at", [1, 2])
def test_authentication_failure(
    monkeypatch, evidence, verifier, failure_at,
):
    calls = []

    def verify(candidate):
        calls.append(candidate)

        if len(calls) == failure_at:
            raise signed_release.SignedReleaseError(
                "Authentication failed."
            )

        return manifest(record())

    monkeypatch.setattr(
        signed_release,
        "verify_authenticated_release_inventory",
        verify,
    )

    with pytest.raises(
        signed_release.SignedReleaseError,
        match="Authentication failed",
    ):
        policy.authenticate_backend_policy(evidence, RAW)

    assert len(calls) == failure_at


def test_unexpected_authorization(evidence, verifier):
    calls, inventories = verifier

    candidate = replace(
        evidence, installation_authorized=True
    )

    with pytest.raises(
        BackendTrustPolicyError,
        match="Unexpected release authorization",
    ):
        policy.authenticate_backend_policy(candidate, RAW)

    assert calls == []


def test_synthetic_release_rejected_without_mock(evidence):
    with pytest.raises(signed_release.SignedReleaseError):
        policy.authenticate_backend_policy(evidence, RAW)


def test_no_backend_execution(
    monkeypatch, evidence, verifier,
):
    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected backend access")

    monkeypatch.setattr(
        process_isolation,
        "measure_isolation_backend",
        forbidden,
    )

    assert policy.authenticate_backend_policy(
        evidence, RAW
    ) == (A, B)

    with pytest.raises(
        process_isolation.ProcessIsolationError,
        match="Production isolation capability unavailable",
    ):
        process_isolation.require_production_isolation()
