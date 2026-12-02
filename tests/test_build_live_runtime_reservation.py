"""Offline regression of the original live runtime reservation."""

import os
import threading
from dataclasses import replace

import pytest

from installer import transaction_integration as transaction
from installer import execution_integration as execution


@pytest.fixture
def live_binding(monkeypatch, tmp_path):
    preparation = transaction.VerifiedPreparation(
        transaction=object(),
        preflight=object(),
        bootstrap_session_root=tmp_path / "bootstrap",
        dependency_session_root=tmp_path / "dependencies",
    )

    root = tmp_path / "runtime"
    reservation = object()
    binding = (root, reservation)
    events = []

    registry = {}

    monkeypatch.setattr(
        transaction,
        "_LIVE_PREPARATIONS",
        registry,
    )

    def verify():
        events.append("preparation")

    def access():
        events.append("access")
        return binding

    def verify_reservation(actual_root, actual_reservation):
        events.append("reservation")

        if (
            actual_root != root
            or actual_reservation is not reservation
        ):
            raise execution.ExecutionIntegrationError(
                "Foreign reservation."
            )

    monkeypatch.setattr(
        execution,
        "_verify_execution_runtime_reservation",
        verify_reservation,
    )

    owner = (os.getpid(), threading.get_ident())

    entry = (
        preparation,
        owner,
        verify,
        access,
    )

    registry[id(preparation)] = entry

    return (
        preparation,
        root,
        reservation,
        binding,
        events,
        registry,
        entry,
    )


def test_original_reservation_access(live_binding):
    p, root, reservation, binding, events, registry, entry = (
        live_binding
    )

    result = transaction._require_live_runtime_reservation(p)

    assert result is binding
    assert result[0] == root
    assert result[1] is reservation
    assert registry[id(p)] is entry

    assert events == [
        "preparation",
        "access",
        "reservation",
        "preparation",
    ]

    assert p.installation_authorized is False
    assert p.network_authorized is False
    assert p.execution_performed is False


def test_repeated_access_preserves_identity(live_binding):
    p, _, _, binding, events, registry, entry = live_binding

    for _ in range(3):
        assert (
            transaction._require_live_runtime_reservation(p)
            is binding
        )

    assert events.count("access") == 3
    assert events.count("reservation") == 3
    assert registry[id(p)] is entry


@pytest.mark.parametrize("candidate", [None, object(), {}, 1])
def test_invalid_preparation(candidate, live_binding):
    with pytest.raises(
        transaction.TransactionIntegrationError,
        match="Exact verified preparation required",
    ):
        transaction._require_live_runtime_reservation(candidate)


def test_copied_preparation(live_binding):
    p, _, _, _, events, _, _ = live_binding

    copied = replace(p)

    assert copied == p
    assert copied is not p

    with pytest.raises(
        transaction.TransactionIntegrationError,
        match="Original live preparation required",
    ):
        transaction._require_live_runtime_reservation(copied)

    assert events == []


def test_expired_preparation(live_binding):
    p, _, _, _, events, registry, _ = live_binding

    registry.clear()

    with pytest.raises(
        transaction.TransactionIntegrationError,
        match="Original live preparation required",
    ):
        transaction._require_live_runtime_reservation(p)

    assert events == []


@pytest.mark.parametrize("owner_index", [0, 1])
def test_foreign_owner(live_binding, owner_index):
    p, _, _, _, events, registry, entry = live_binding

    owner = list(entry[1])
    owner[owner_index] += 1

    registry[id(p)] = (
        p,
        tuple(owner),
        entry[2],
        entry[3],
    )

    with pytest.raises(
        transaction.TransactionIntegrationError,
        match="Original live preparation required",
    ):
        transaction._require_live_runtime_reservation(p)

    assert events == []


@pytest.mark.parametrize(
    "field,value",
    [
        ("preflight_bound", False),
        ("preparation_only", False),
        ("installation_authorized", True),
        ("network_authorized", True),
        ("execution_performed", True),
    ],
)
def test_invalid_preparation_flags(
    live_binding, field, value
):
    p, _, _, _, events, registry, entry = live_binding

    candidate = replace(p, **{field: value})

    registry[id(candidate)] = (
        candidate,
        entry[1],
        entry[2],
        entry[3],
    )

    with pytest.raises(
        transaction.TransactionIntegrationError,
        match="Invalid live preparation state",
    ):
        transaction._require_live_runtime_reservation(candidate)

    assert events == []


@pytest.mark.parametrize("damage", ["legacy", "extra", "callback"])
def test_invalid_registry_structure(live_binding, damage):
    p, _, _, _, events, registry, entry = live_binding

    if damage == "legacy":
        registry[id(p)] = entry[:3]
    elif damage == "extra":
        registry[id(p)] = entry + (object(),)
    else:
        registry[id(p)] = entry[:3] + (None,)

    with pytest.raises(
        transaction.TransactionIntegrationError,
        match="Original runtime reservation binding required",
    ):
        transaction._require_live_runtime_reservation(p)

    assert "access" not in events
    assert "reservation" not in events


@pytest.mark.parametrize(
    "invalid",
    [None, (), (1,), (1, 2, 3), [1, 2]],
)
def test_invalid_returned_binding(live_binding, invalid):
    p, _, _, _, events, registry, entry = live_binding

    registry[id(p)] = entry[:3] + (lambda: invalid,)

    with pytest.raises(
        transaction.TransactionIntegrationError,
        match="Invalid live runtime reservation binding",
    ):
        transaction._require_live_runtime_reservation(p)

    assert "reservation" not in events


@pytest.mark.parametrize("damage", ["root", "reservation"])
def test_foreign_reservation_binding(live_binding, damage):
    p, root, reservation, _, events, registry, entry = live_binding

    if damage == "root":
        foreign = (root / "foreign", reservation)
    else:
        foreign = (root, object())

    registry[id(p)] = entry[:3] + (lambda: foreign,)

    with pytest.raises(
        execution.ExecutionIntegrationError,
        match="Foreign reservation",
    ):
        transaction._require_live_runtime_reservation(p)

    assert events == ["preparation", "reservation"]


def test_registration_removed_during_access(live_binding):
    p, _, _, binding, _, registry, entry = live_binding

    def access():
        registry.clear()
        return binding

    registry[id(p)] = entry[:3] + (access,)

    with pytest.raises(
        transaction.TransactionIntegrationError,
        match="Original live preparation required",
    ):
        transaction._require_live_runtime_reservation(p)


def test_registration_replaced_during_access(live_binding):
    p, _, _, binding, _, registry, entry = live_binding

    def access():
        registry[id(p)] = tuple(list(entry))
        return binding

    registry[id(p)] = entry[:3] + (access,)

    with pytest.raises(
        transaction.TransactionIntegrationError,
        match="Live runtime reservation registration changed",
    ):
        transaction._require_live_runtime_reservation(p)


def test_registration_changed_during_verification(live_binding):
    p, _, _, _, _, registry, entry = live_binding

    def verify():
        registry[id(p)] = tuple(list(entry))

    registry[id(p)] = (
        p,
        entry[1],
        verify,
        entry[3],
    )

    with pytest.raises(
        transaction.TransactionIntegrationError,
        match="Live preparation registration changed",
    ):
        transaction._require_live_runtime_reservation(p)


def test_access_failure_propagates(live_binding):
    p, _, _, _, events, registry, entry = live_binding

    failure = RuntimeError("Reservation access failed.")

    def access():
        raise failure

    registry[id(p)] = entry[:3] + (access,)

    with pytest.raises(RuntimeError) as caught:
        transaction._require_live_runtime_reservation(p)

    assert caught.value is failure
    assert "reservation" not in events


def test_final_verification_failure(live_binding):
    p, _, _, _, events, registry, entry = live_binding

    calls = []

    def verify():
        calls.append(True)

        if len(calls) == 2:
            raise transaction.TransactionIntegrationError(
                "Final verification failed."
            )

    registry[id(p)] = (
        p,
        entry[1],
        verify,
        entry[3],
    )

    with pytest.raises(
        transaction.TransactionIntegrationError,
        match="Final verification failed",
    ):
        transaction._require_live_runtime_reservation(p)

    assert len(calls) == 2
    assert events == ["access", "reservation"]


def test_reservation_verification_failure(
    live_binding, monkeypatch
):
    p, _, _, _, events, _, _ = live_binding

    failure = execution.ExecutionIntegrationError(
        "Reservation no longer active."
    )

    def reject(*args):
        raise failure

    monkeypatch.setattr(
        execution,
        "_verify_execution_runtime_reservation",
        reject,
    )

    with pytest.raises(
        execution.ExecutionIntegrationError
    ) as caught:
        transaction._require_live_runtime_reservation(p)

    assert caught.value is failure
    assert events == ["preparation", "access"]
