"""Regression tests for phase-independent release evidence.

All release authentication and runtime reservations are
simulated. No installer processes are executed.
"""

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from installer import release_original_evidence as evidence
from installer.installation_transaction import TransactionState


MANIFEST = "a" * 64
BACKEND = "b" * 64
OTHER = "c" * 64
TRANSACTION_ID = "d" * 32

ALLOWED = (
    ("preflight_verified", 1),
    ("execution_started", 2),
    ("execution_verified", 3),
)

STATES = (
    "preparing",
    "preflight_verified",
    "execution_started",
    "execution_verified",
    "preparation_complete",
    "recovery_required",
    "aborted",
    "unknown",
)


@pytest.fixture
def binding(monkeypatch, tmp_path):

    transaction = TransactionState(
        transaction_id=TRANSACTION_ID,
        operation="install",
        state="preflight_verified",
        revision=1,
    )

    preparation = SimpleNamespace(
        transaction=transaction,
    )

    capability = object()
    reservation = object()

    root = tmp_path / "runtime"

    calls = []

    def verify_preparation(value):

        assert value is preparation

        calls.append("preparation")

        return preparation

    def require_reservation(value):

        assert value is preparation

        calls.append("reservation")

        return root, reservation

    def verify_release(value, token):

        assert value is preparation
        assert token is capability

        calls.append("release")

        return MANIFEST, (BACKEND,)

    def inspect_backend(policy):

        assert policy == (BACKEND,)

        calls.append("backend")

        return BACKEND

    monkeypatch.setattr(
        evidence.transaction_integration,
        "verify_live_preparation",
        verify_preparation,
    )

    monkeypatch.setattr(
        evidence.transaction_integration,
        "_require_live_runtime_reservation",
        require_reservation,
    )

    monkeypatch.setattr(
        evidence.live_release_binding,
        "verify_live_release_binding",
        verify_release,
    )

    monkeypatch.setattr(
        evidence.backend_trust_policy,
        "inspect_backend_policy_match",
        inspect_backend,
    )

    return SimpleNamespace(
        preparation=preparation,
        capability=capability,
        reservation=reservation,
        root=root,
        calls=calls,
    )


def derive(binding):

    return evidence.derive_original_release_evidence(
        binding.preparation,
        binding.capability,
    )


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("revision", range(7))
def test_state_revision_matrix(
    binding,
    state,
    revision,
):

    binding.preparation.transaction = replace(
        binding.preparation.transaction,
        state=state,
        revision=revision,
    )

    if (state, revision) in ALLOWED:

        result = derive(binding)

        assert result.transaction_id == TRANSACTION_ID
        assert result.manifest_sha256 == MANIFEST
        assert result.backend_sha256 == BACKEND
        assert result.evidence_only is True

        assert binding.calls.count("release") == 3
        assert binding.calls.count("backend") == 2
        assert binding.calls.count("reservation") == 2

    else:

        with pytest.raises(
            evidence.OriginalReleaseEvidenceError,
            match="Invalid original transaction state",
        ):
            derive(binding)

        assert binding.calls == ["preparation"]


@pytest.mark.parametrize(
    "state,revision",
    (
        ("preflight_verified", True),
        ("preflight_verified", 1.0),
        ("preflight_verified", "1"),
        ("execution_started", 2.0),
        ("execution_verified", 3.0),
        (None, 1),
        (b"preflight_verified", 1),
    ),
)
def test_invalid_field_types(
    binding,
    state,
    revision,
):

    binding.preparation.transaction = replace(
        binding.preparation.transaction,
        state=state,
        revision=revision,
    )

    with pytest.raises(
        evidence.OriginalReleaseEvidenceError,
        match="Invalid original transaction state",
    ):
        derive(binding)

    assert binding.calls == ["preparation"]


@pytest.mark.parametrize("state,revision", ALLOWED)
@pytest.mark.parametrize(
    "field,value",
    (
        ("operation", "update"),
        ("preparation_only", False),
        ("installation_authorized", True),
        ("network_authorized", True),
        ("execution_performed", True),
        ("installation_authorized", 0),
        ("preparation_only", 1),
    ),
)
def test_authorization_flags_rejected(
    binding,
    state,
    revision,
    field,
    value,
):

    binding.preparation.transaction = replace(
        binding.preparation.transaction,
        state=state,
        revision=revision,
        **{field: value},
    )

    with pytest.raises(
        evidence.OriginalReleaseEvidenceError,
        match="Invalid original transaction state",
    ):
        derive(binding)

    assert binding.calls == ["preparation"]


def test_evidence_stable_across_phases(binding):

    results = []

    for state, revision in ALLOWED:

        binding.preparation.transaction = replace(
            binding.preparation.transaction,
            state=state,
            revision=revision,
        )

        results.append(derive(binding))

    assert results[0] == results[1] == results[2]

    assert all(
        result.evidence_only is True
        for result in results
    )


@pytest.mark.parametrize("state,revision", ALLOWED)
@pytest.mark.parametrize(
    "changed",
    (
        "reservation",
        "runtime",
        "transaction",
        "release",
        "backend",
    ),
)
def test_changed_original_evidence(
    binding,
    monkeypatch,
    state,
    revision,
    changed,
):

    binding.preparation.transaction = replace(
        binding.preparation.transaction,
        state=state,
        revision=revision,
    )

    if changed in ("reservation", "runtime"):

        calls = []

        def require_reservation(value):

            assert value is binding.preparation

            calls.append(value)

            if len(calls) == 1:
                return binding.root, binding.reservation

            if changed == "reservation":
                return binding.root, object()

            return (
                binding.root.parent / "foreign-runtime",
                binding.reservation,
            )

        monkeypatch.setattr(
            evidence.transaction_integration,
            "_require_live_runtime_reservation",
            require_reservation,
        )

    elif changed == "transaction":

        def verify_release(value, token):

            assert value is binding.preparation
            assert token is binding.capability

            value.transaction = replace(
                value.transaction
            )

            return MANIFEST, (BACKEND,)

        monkeypatch.setattr(
            evidence.live_release_binding,
            "verify_live_release_binding",
            verify_release,
        )

    elif changed == "release":

        calls = []

        def verify_release(value, token):

            assert value is binding.preparation
            assert token is binding.capability

            calls.append(value)

            return (
                MANIFEST if len(calls) == 1 else OTHER,
                (BACKEND,),
            )

        monkeypatch.setattr(
            evidence.live_release_binding,
            "verify_live_release_binding",
            verify_release,
        )

    elif changed == "backend":

        calls = []

        def inspect_backend(policy):

            assert policy == (BACKEND,)

            calls.append(policy)

            return (
                BACKEND if len(calls) == 1 else OTHER
            )

        monkeypatch.setattr(
            evidence.backend_trust_policy,
            "inspect_backend_policy_match",
            inspect_backend,
        )

    messages = {
        "reservation": "Original transaction evidence changed",
        "runtime": "Original transaction evidence changed",
        "transaction": "Original transaction evidence changed",
        "release": "Authenticated release evidence changed",
        "backend": "Measured backend changed",
    }

    with pytest.raises(
        evidence.OriginalReleaseEvidenceError,
        match=messages[changed],
    ):
        derive(binding)


def test_foreign_preparation_rejected(
    binding,
    monkeypatch,
):

    monkeypatch.setattr(
        evidence.transaction_integration,
        "verify_live_preparation",
        lambda value: object(),
    )

    with pytest.raises(
        evidence.OriginalReleaseEvidenceError,
        match="Original preparation required",
    ):
        derive(binding)

    assert not binding.calls


def test_evidence_is_not_authorization(binding):

    result = derive(binding)

    assert result.evidence_only is True

    transaction = binding.preparation.transaction

    assert transaction.preparation_only is True
    assert transaction.installation_authorized is False
    assert transaction.network_authorized is False
    assert transaction.execution_performed is False

    from installer import process_isolation

    with pytest.raises(
        process_isolation.ProcessIsolationError,
        match="Production isolation capability unavailable",
    ):
        process_isolation.require_production_isolation()

