import pytest

from installer import backend_trust_policy as policy
from installer import process_isolation


A = "a" * 64
B = "b" * 64
C = "c" * 64


@pytest.mark.parametrize("digest", [
    A, B, C, "1" * 64, "f" * 64,
])
def test_valid_digest(digest):
    assert policy.validate_backend_digest(digest) == digest


@pytest.mark.parametrize("digest", [
    None, True, False, 1, b"a" * 64,
    "", "a", "a" * 63, "a" * 65,
    "A" * 64, "g" * 64, "0" * 64,
    " " * 64, "a" * 63 + "\\n",
    "a" * 63 + "\\x00",
])
def test_invalid_digest(digest):
    with pytest.raises(policy.BackendTrustPolicyError):
        policy.validate_backend_digest(digest)


@pytest.mark.parametrize("digests", [
    (A,), (A, B), (A, B, C),
])
def test_valid_policy(digests):
    assert policy.validate_backend_policy(digests) is digests


@pytest.mark.parametrize("digests", [
    None, True, A, [A], {A}, (),
    (A, A), (B, A), (A, None),
    (A, "0" * 64),
    tuple(f"{i:064x}" for i in range(1, 258)),
])
def test_invalid_policy(digests):
    with pytest.raises(policy.BackendTrustPolicyError):
        policy.validate_backend_policy(digests)


def test_maximum_policy_size():
    digests = tuple(
        f"{i:064x}" for i in range(1, 257)
    )
    assert policy.validate_backend_policy(digests) is digests


@pytest.mark.parametrize("measured", [A, B, C])
def test_exact_match(measured):
    assert policy.match_backend_digest(
        (A, B, C), measured
    ) == measured


def test_unlisted_digest():
    with pytest.raises(
        policy.BackendTrustPolicyError,
        match="not listed",
    ):
        policy.match_backend_digest((A, B), C)


@pytest.mark.parametrize("measured", [
    None, True, "0" * 64, "A" * 64,
])
def test_invalid_measured_digest(measured):
    with pytest.raises(policy.BackendTrustPolicyError):
        policy.match_backend_digest((A,), measured)


def test_policy_inspection(monkeypatch):
    calls = []

    def measure():
        calls.append(True)
        return B

    monkeypatch.setattr(
        process_isolation,
        "measure_isolation_backend",
        measure,
    )

    assert policy.inspect_backend_policy_match(
        (A, B)
    ) == B

    assert calls == [True, True]


def test_backend_changed(monkeypatch):
    measurements = iter((A, B))

    monkeypatch.setattr(
        process_isolation,
        "measure_isolation_backend",
        lambda: next(measurements),
    )

    with pytest.raises(
        policy.BackendTrustPolicyError,
        match="changed",
    ):
        policy.inspect_backend_policy_match((A, B))


def test_backend_unlisted(monkeypatch):
    monkeypatch.setattr(
        process_isolation,
        "measure_isolation_backend",
        lambda: C,
    )

    with pytest.raises(
        policy.BackendTrustPolicyError,
        match="not listed",
    ):
        policy.inspect_backend_policy_match((A, B))


def test_invalid_policy_before_measurement(monkeypatch):
    def forbidden():
        pytest.fail("Unexpected backend measurement")

    monkeypatch.setattr(
        process_isolation,
        "measure_isolation_backend",
        forbidden,
    )

    with pytest.raises(policy.BackendTrustPolicyError):
        policy.inspect_backend_policy_match(())


@pytest.mark.parametrize("failure_at", [1, 2])
def test_measurement_failure(monkeypatch, failure_at):
    calls = []

    def measure():
        calls.append(True)

        if len(calls) == failure_at:
            raise process_isolation.ProcessIsolationError(
                "Backend unavailable."
            )

        return A

    monkeypatch.setattr(
        process_isolation,
        "measure_isolation_backend",
        measure,
    )

    with pytest.raises(
        process_isolation.ProcessIsolationError,
        match="Backend unavailable",
    ):
        policy.inspect_backend_policy_match((A,))

    assert len(calls) == failure_at


def test_match_does_not_authorize_execution(monkeypatch):
    monkeypatch.setattr(
        process_isolation,
        "measure_isolation_backend",
        lambda: A,
    )

    assert policy.inspect_backend_policy_match((A,)) == A

    with pytest.raises(
        process_isolation.ProcessIsolationError,
        match="Production isolation capability unavailable",
    ):
        process_isolation.require_production_isolation()
