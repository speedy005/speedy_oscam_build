"""Shared runtime reservation for isolated restore integration."""

from contextlib import contextmanager
from pathlib import Path
import os
import stat
import tempfile
import threading

from installer.maintenance_lock import runtime_instance_lock
from installer.maintenance_integration import verify_maintenance_runtime
from app.core.runtime_recovery import require_process_evidence_clear


class RestoreSharedLockError(RuntimeError):
    """Invalid or inactive restore reservation."""


def _require(condition, message):
    if not condition:
        raise RestoreSharedLockError(message)


def _identity(root):
    info = root.lstat()

    _require(
        root.resolve(strict=True) == root
        and stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.geteuid()
        and stat.S_IMODE(info.st_mode) == 0o700,
        "Private canonical directory required.",
    )

    return info.st_dev, info.st_ino


class RestoreRuntimeReservation:
    def __init__(self, root):
        self._root = root
        self._identity = _identity(root)
        self._pid = os.getpid()
        self._thread = threading.get_ident()
        self._active = False
        self._borrowed = False

    def verify(self, root):
        _require(
            self._active
            and self._pid == os.getpid()
            and self._thread == threading.get_ident(),
            "Inactive or foreign restore reservation.",
        )

        _require(
            root == self._root
            and _identity(root) == self._identity,
            "Restore reservation root mismatch.",
        )

    @contextmanager
    def borrow(self, root):
        self.verify(root)

        _require(
            not self._borrowed,
            "Restore reservation already borrowed.",
        )

        self._borrowed = True

        try:
            yield root
            self.verify(root)
        finally:
            self._borrowed = False


@contextmanager
def isolated_restore_runtime_reservation(sandbox):
    """Hold one runtime lock across sequential restore phases."""

    _require(
        isinstance(sandbox, Path)
        and sandbox.is_absolute()
        and sandbox.parent
        == Path(tempfile.gettempdir()).resolve()
        and sandbox.name.startswith(
            "speedy-restore-integration-"
        ),
        "Dedicated isolated fixture required.",
    )

    _identity(sandbox)

    runtime = sandbox / "runtime"
    reservation = RestoreRuntimeReservation(runtime)

    with runtime_instance_lock(runtime, create=True):
        verify_maintenance_runtime(runtime)
        require_process_evidence_clear(runtime)

        reservation._active = True

        try:
            reservation.verify(runtime)
            yield reservation
            reservation.verify(runtime)
        finally:
            reservation._active = False


@contextmanager
def restore_phase_lock(runtime_root, reservation=None):
    """Use the normal lock or borrow an active reservation."""

    if reservation is None:
        with runtime_instance_lock(
            runtime_root, create=True
        ) as root:
            yield root

        return

    _require(
        type(reservation) is RestoreRuntimeReservation,
        "Invalid restore reservation.",
    )

    with reservation.borrow(runtime_root) as root:
        yield root
