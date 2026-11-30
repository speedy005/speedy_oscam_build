"""Scoped authenticated release evidence.

This binding does not authorize execution and is not
persistent recovery evidence.
"""

import os
import threading
from contextlib import contextmanager

from installer import transaction_integration

from installer.authenticated_backend_binding import (
    verify_authenticated_backend_binding,
)


class LiveReleaseBindingError(ValueError):
    """Original release transaction evidence unavailable."""


_release_bindings = {}


def _verify_context(preparation, layout):
    actual = (
        transaction_integration.verify_live_preparation(
            preparation
        )
    )

    if actual is not preparation:
        raise LiveReleaseBindingError(
            "Original live preparation required."
        )

    root, reservation = (
        transaction_integration._require_live_runtime_reservation(
            preparation
        )
    )

    if (
        preparation.preflight.program_root
        != layout.program_root
    ):
        raise LiveReleaseBindingError(
            "Release program root mismatch."
        )

    if root != layout.runtime_root:
        raise LiveReleaseBindingError(
            "Release runtime root mismatch."
        )

    return root, reservation


@contextmanager
def bind_live_release(
    preparation,
    evidence,
    layout,
    marker_evidence,
):
    """Keep verified evidence bound to one active preparation."""

    root, reservation = _verify_context(
        preparation,
        layout,
    )

    key = id(preparation)

    if key in _release_bindings:
        raise LiveReleaseBindingError(
            "Release already bound."
        )

    result = verify_authenticated_backend_binding(
        evidence,
        layout,
        marker_evidence,
    )

    repeated_root, repeated_reservation = (
        _verify_context(preparation, layout)
    )

    if (
        repeated_root != root
        or repeated_reservation is not reservation
        or key in _release_bindings
    ):
        raise LiveReleaseBindingError(
            "Release transaction changed."
        )

    capability = object()

    entry = (
        preparation,
        evidence,
        layout,
        marker_evidence,
        root,
        reservation,
        result,
        os.getpid(),
        threading.get_ident(),
        capability,
    )

    _release_bindings[key] = entry

    try:
        verify_live_release_binding(
            preparation,
            capability,
        )

        yield capability

        verify_live_release_binding(
            preparation,
            capability,
        )

    finally:
        if _release_bindings.get(key) is entry:
            del _release_bindings[key]


def verify_live_release_binding(
    preparation,
    capability,
):
    """Reverify original scoped release evidence."""

    key = id(preparation)
    entry = _release_bindings.get(key)

    if (
        entry is None
        or entry[0] is not preparation
        or entry[7] != os.getpid()
        or entry[8] != threading.get_ident()
        or entry[9] is not capability
    ):
        raise LiveReleaseBindingError(
            "Original live release binding required."
        )

    root, reservation = _verify_context(
        preparation,
        entry[2],
    )

    if (
        root != entry[4]
        or reservation is not entry[5]
    ):
        raise LiveReleaseBindingError(
            "Release reservation changed."
        )

    result = verify_authenticated_backend_binding(
        entry[1],
        entry[2],
        entry[3],
    )

    final_root, final_reservation = (
        _verify_context(preparation, entry[2])
    )

    if (
        result != entry[6]
        or final_root != root
        or final_reservation is not reservation
        or _release_bindings.get(key) is not entry
    ):
        raise LiveReleaseBindingError(
            "Live release evidence changed."
        )

    return result
