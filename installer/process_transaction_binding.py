"""Internal installer process transaction binding.

No execution or journal release authorization is granted.
"""

import os
import threading

from contextlib import contextmanager

from installer import transaction_integration
from installer.shared_runtime_reservation import (
    _verify_installer_reservation_identity,
)


class InstallerProcessBindingError(RuntimeError):
    """Invalid or unavailable installer process binding."""


class InstallerProcessBinding:
    """Process-local identity capability."""

    __slots__ = ()


_bindings = {}
_journal_bindings = {}


def _require(condition, message):
    if not condition:
        raise InstallerProcessBindingError(message)


@contextmanager
def bind_installer_process_transaction(preparation):
    """Capture the original preparation before process journals exist."""

    root, owner = (
        transaction_integration
        ._require_live_runtime_reservation(preparation)
    )

    _verify_installer_reservation_identity(owner, root)

    key = id(preparation)

    _require(
        key not in _bindings,
        "Installer process binding already active.",
    )

    entry = transaction_integration._LIVE_PREPARATIONS.get(key)

    _require(
        type(entry) is tuple
        and len(entry) == 4
        and entry[0] is preparation,
        "Original preparation registration required.",
    )

    capability = InstallerProcessBinding()

    record = (
        capability,
        preparation,
        entry,
        root,
        owner,
        os.getpid(),
        threading.get_ident(),
    )

    _bindings[key] = record

    try:
        verify_installer_process_binding(
            preparation, capability
        )

        yield capability

        verify_installer_process_binding(
            preparation, capability
        )

        owner.verify(root)

        _require(
            transaction_integration.verify_live_preparation(
                preparation
            ) is preparation,
            "Original preparation changed.",
        )

    finally:
        _journal_bindings.pop(capability, None)

        if _bindings.get(key) is record:
            del _bindings[key]


def verify_installer_process_binding(
    preparation,
    capability,
):
    """Inspect the captured transaction and reservation identity.

    Does not replace complete preparation verification.
    Does not authorize execution or journal removal.
    """

    _require(
        type(capability) is InstallerProcessBinding,
        "Exact installer process binding required.",
    )

    key = id(preparation)
    record = _bindings.get(key)

    _require(
        record is not None
        and record[0] is capability
        and record[1] is preparation,
        "Original active process binding required.",
    )

    _require(
        record[5] == os.getpid()
        and record[6] == threading.get_ident(),
        "Foreign installer process binding.",
    )

    _require(
        transaction_integration._LIVE_PREPARATIONS.get(key)
        is record[2],
        "Preparation registration changed.",
    )

    root, owner = record[3:5]

    _verify_installer_reservation_identity(owner, root)

    _require(
        _bindings.get(key) is record
        and transaction_integration._LIVE_PREPARATIONS.get(key)
        is record[2],
        "Installer process binding changed.",
    )

    return root, owner


def reserve_installer_process_journal(
    preparation,
    capability,
    build_id,
):
    """Reserve exactly one journal for an active installer binding.

    No process execution or journal release is authorized.
    Failed reservations must remain available for recovery.
    """

    from app.core.process_reservation import (
        reserve_process_start,
        load_reservation,
    )

    root, owner = verify_installer_process_binding(
        preparation, capability
    )

    _require(
        capability not in _journal_bindings,
        "Installer process journal already assigned.",
    )

    owner.verify(root)

    _require(
        transaction_integration.verify_live_preparation(
            preparation
        ) is preparation,
        "Original preparation changed.",
    )

    verify_installer_process_binding(
        preparation, capability
    )

    # Consume this binding before attempting persistent writes.
    # An uncertain reservation must never be retried automatically.
    _journal_bindings[capability] = None

    reservation = reserve_process_start(
        root, build_id
    )

    _require(
        reservation.build_id == build_id,
        "Installer process journal identity mismatch.",
    )

    _require(
        load_reservation(root, build_id) == reservation,
        "Installer process journal evidence changed.",
    )

    verify_installer_process_binding(
        preparation, capability
    )

    _journal_bindings[capability] = reservation

    return reservation


def verify_installer_process_journal(
    preparation,
    capability,
    reservation,
):
    """Inspect the exact assigned journal without modifying it."""

    from app.core.process_reservation import load_reservation

    root, owner = verify_installer_process_binding(
        preparation, capability
    )

    _require(
        reservation is not None
        and _journal_bindings.get(capability) is reservation,
        "Original installer process journal required.",
    )

    _require(
        load_reservation(
            root, reservation.build_id
        ) == reservation,
        "Installer process journal evidence changed.",
    )

    verify_installer_process_binding(
        preparation, capability
    )

    _require(
        _journal_bindings.get(capability) is reservation,
        "Installer process journal binding changed.",
    )

    return root, owner


def verify_exclusive_installer_process_journal(
    preparation,
    capability,
    reservation,
):
    """Verify exclusive pre-registration journal evidence.

    Read-only evidence verification.
    Does not authorize execution, recovery or journal removal.
    """

    from app.core.process_recovery import (
        inspect_process_recovery,
        ProcessRecoveryEntry,
        ProcessRecoveryReport,
    )

    before = verify_installer_process_journal(
        preparation,
        capability,
        reservation,
    )

    root, owner = before

    expected = ProcessRecoveryReport(
        status="unresolved",
        entries=(
            ProcessRecoveryEntry(
                build_id=reservation.build_id,
                status="reserved_pending",
            ),
        ),
        invalid_names=(),
        recovery_allowed=False,
    )

    if inspect_process_recovery(root) != expected:
        raise InstallerProcessBindingError(
            "Exclusive installer process evidence required."
        )

    after = verify_installer_process_journal(
        preparation,
        capability,
        reservation,
    )

    if after[0] != root or after[1] is not owner:
        raise InstallerProcessBindingError(
            "Installer journal ownership changed."
        )

    if inspect_process_recovery(root) != expected:
        raise InstallerProcessBindingError(
            "Installer process evidence changed."
        )

    final = verify_installer_process_journal(
        preparation,
        capability,
        reservation,
    )

    if final[0] != root or final[1] is not owner:
        raise InstallerProcessBindingError(
            "Installer journal binding changed."
        )

    return final
