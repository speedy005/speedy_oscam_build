"""Scoped release phase evidence.

This module grants no production execution authorization.
"""

import os
import threading

from contextlib import contextmanager

from installer import release_execution_evidence
from installer import transaction_integration

from installer.release_transaction_journal import (
    ReleaseTransactionEvidence,
)


class ReleasePhaseBindingError(RuntimeError):
    """Original release phase binding unavailable."""


class ReleasePhaseBinding:
    """Process-local identity token."""

    __slots__ = ()


PHASES = (
    "offline_bootstrap",
    "offline_dependencies",
    "dependency_check",
)

_bindings = {}


def _require(condition, message):
    if not condition:
        raise ReleasePhaseBindingError(message)


def _inspect(preparation, capability, transaction_control):
    evidence = (
        release_execution_evidence
        .verify_release_execution_evidence(
            preparation,
            capability,
            transaction_control,
        )
    )

    _require(
        type(evidence) is ReleaseTransactionEvidence
        and evidence.evidence_only is True,
        "Original release phase evidence required.",
    )

    root, reservation = (
        transaction_integration
        ._require_live_runtime_reservation(preparation)
    )

    transaction = preparation.transaction

    _require(
        transaction.state == "execution_started"
        and type(transaction.revision) is int
        and transaction.revision == 2
        and transaction.transaction_id == evidence.transaction_id,
        "Active execution transaction required.",
    )

    return evidence, root, reservation, transaction


@contextmanager
def bind_release_phase(
    preparation,
    capability,
    transaction_control,
    *,
    phase,
    timeout,
):
    """Bind one phase without authorizing process creation."""

    _require(
        type(phase) is str and phase in PHASES,
        "Invalid release phase.",
    )

    _require(
        type(timeout) is int and 1 <= timeout <= 1800,
        "Invalid release phase timeout.",
    )

    key = id(preparation)

    _require(
        key not in _bindings,
        "Release phase already bound.",
    )

    evidence, root, reservation, transaction = _inspect(
        preparation,
        capability,
        transaction_control,
    )

    _require(
        key not in _bindings,
        "Release phase already bound.",
    )

    token = ReleasePhaseBinding()

    record = (
        preparation,
        capability,
        transaction_control,
        evidence,
        root,
        reservation,
        transaction,
        phase,
        timeout,
        os.getpid(),
        threading.get_ident(),
        token,
    )

    _bindings[key] = record

    try:
        verify_release_phase_binding(
            preparation,
            token,
            phase=phase,
            expected_backend_sha256=evidence.backend_sha256,
            timeout=timeout,
        )

        yield token

        verify_release_phase_binding(
            preparation,
            token,
            phase=phase,
            expected_backend_sha256=evidence.backend_sha256,
            timeout=timeout,
        )

    finally:
        if _bindings.get(key) is record:
            del _bindings[key]


def verify_release_phase_binding(
    preparation,
    token,
    *,
    phase,
    expected_backend_sha256,
    timeout,
):
    """Reverify the original scoped phase evidence.

    Must be called before process journal reservation
    or after verified journal archival.
    """

    key = id(preparation)
    record = _bindings.get(key)

    _require(
        type(token) is ReleasePhaseBinding
        and record is not None
        and record[0] is preparation
        and record[11] is token,
        "Original active release phase required.",
    )

    _require(
        record[9] == os.getpid()
        and record[10] == threading.get_ident(),
        "Foreign release phase binding.",
    )

    _require(
        type(phase) is str
        and phase == record[7]
        and type(timeout) is int
        and timeout == record[8]
        and type(expected_backend_sha256) is str
        and expected_backend_sha256
            == record[3].backend_sha256,
        "Release phase parameters changed.",
    )

    evidence, root, reservation, transaction = _inspect(
        preparation,
        record[1],
        record[2],
    )

    _require(
        evidence == record[3]
        and root == record[4]
        and reservation is record[5]
        and transaction is record[6]
        and _bindings.get(key) is record,
        "Original release phase evidence changed.",
    )

    return evidence
