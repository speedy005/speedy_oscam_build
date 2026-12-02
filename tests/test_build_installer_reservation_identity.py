"""Offline installer reservation identity regression tests."""

import os
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.core.instance_lock import LOCK_FILENAME
from installer import shared_runtime_reservation as shared
from installer.maintenance_integration import RUNTIME_STATE_NAME

from installer.shared_runtime_reservation import (
    SharedRuntimeReservation,
    SharedRuntimeReservationError,
    shared_runtime_reservation,
    _verify_installer_reservation_identity,
)


@pytest.fixture
def runtime(tmp_path):
    root = tmp_path / "runtime"
    root.mkdir(mode=0o700)

    lock = root / LOCK_FILENAME
    lock.touch(mode=0o600)
    lock.chmod(0o600)

    return root


@pytest.mark.parametrize("state", [None, b"clean-v1", b"clean-v1\n"])
def test_valid_reservation(runtime, state):
    if state is not None:
        path = runtime / RUNTIME_STATE_NAME
        path.write_bytes(state)
        path.chmod(0o600)

    with shared_runtime_reservation(runtime) as reservation:
        before = {
            path.name: path.read_bytes()
            for path in runtime.iterdir()
        }

        assert _verify_installer_reservation_identity(
            reservation, runtime
        ) is None

        reservation.verify(runtime)

        after = {
            path.name: path.read_bytes()
            for path in runtime.iterdir()
        }

        assert after == before


def test_unregistered_reservation(runtime):
    reservation = SharedRuntimeReservation()

    with pytest.raises(
        SharedRuntimeReservationError,
        match="Inactive installer runtime reservation",
    ):
        _verify_installer_reservation_identity(
            reservation, runtime
        )


@pytest.mark.parametrize("reservation", [None, object(), True])
def test_invalid_reservation_type(runtime, reservation):
    with pytest.raises(
        SharedRuntimeReservationError,
        match="Exact shared runtime reservation required",
    ):
        _verify_installer_reservation_identity(
            reservation, runtime
        )


def test_expired_reservation(runtime):
    with shared_runtime_reservation(runtime) as reservation:
        _verify_installer_reservation_identity(
            reservation, runtime
        )

    with pytest.raises(
        SharedRuntimeReservationError,
        match="Inactive installer runtime reservation",
    ):
        _verify_installer_reservation_identity(
            reservation, runtime
        )


@pytest.mark.parametrize(
    "kind",
    ["string", "relative", "different", "parent"],
)
def test_wrong_runtime(runtime, kind):
    roots = {
        "string": str(runtime),
        "relative": Path("runtime"),
        "different": runtime.parent / "different",
        "parent": runtime.parent,
    }

    with shared_runtime_reservation(runtime) as reservation:
        with pytest.raises(
            SharedRuntimeReservationError,
            match="Installer runtime root mismatch",
        ):
            _verify_installer_reservation_identity(
                reservation, roots[kind]
            )

        reservation.verify(runtime)


def test_foreign_thread(runtime):
    with shared_runtime_reservation(runtime) as reservation:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(
                _verify_installer_reservation_identity,
                reservation,
                runtime,
            )

            with pytest.raises(
                SharedRuntimeReservationError,
                match="Foreign installer runtime reservation",
            ):
                future.result(timeout=5)

        reservation.verify(runtime)


def test_foreign_process_identity(runtime, monkeypatch):
    with shared_runtime_reservation(runtime) as reservation:
        pid = os.getpid()

        with monkeypatch.context() as patch:
            patch.setattr(shared.os, "getpid", lambda: pid + 1)

            with pytest.raises(
                SharedRuntimeReservationError,
                match="Foreign installer runtime reservation",
            ):
                _verify_installer_reservation_identity(
                    reservation, runtime
                )

        reservation.verify(runtime)


def test_borrowed_reservation(runtime):
    with shared_runtime_reservation(runtime) as reservation:
        with reservation.borrow(runtime):
            with pytest.raises(
                SharedRuntimeReservationError,
                match="Normal unborrowed installer reservation",
            ):
                _verify_installer_reservation_identity(
                    reservation, runtime
                )

        reservation.verify(runtime)


@pytest.mark.parametrize(
    "field",
    ["recovery", "marked_handoff"],
)
def test_recovery_reservation_refused(
    runtime, monkeypatch, field
):
    with shared_runtime_reservation(runtime) as reservation:
        with shared._registry_lock:
            record = shared._registry[reservation]

        with monkeypatch.context() as patch:
            patch.setitem(record, field, True)

            with pytest.raises(
                SharedRuntimeReservationError,
                match="Normal unborrowed installer reservation",
            ):
                _verify_installer_reservation_identity(
                    reservation, runtime
                )

        reservation.verify(runtime)


@pytest.mark.parametrize(
    "state",
    [b"clean-v1", b"active-v1", b"invalid", b""],
)
def test_runtime_state_changed(runtime, state):
    path = runtime / RUNTIME_STATE_NAME

    with shared_runtime_reservation(runtime) as reservation:
        try:
            path.write_bytes(state)
            path.chmod(0o600)

            with pytest.raises(
                SharedRuntimeReservationError
            ):
                _verify_installer_reservation_identity(
                    reservation, runtime
                )

        finally:
            path.unlink()

        reservation.verify(runtime)


def test_lock_identity_changed(runtime):
    lock = runtime / LOCK_FILENAME
    saved = runtime / "original-lock"

    with shared_runtime_reservation(runtime) as reservation:
        lock.rename(saved)

        try:
            lock.touch(mode=0o600)
            lock.chmod(0o600)

            with pytest.raises(
                SharedRuntimeReservationError,
                match="Installer runtime identity changed",
            ):
                _verify_installer_reservation_identity(
                    reservation, runtime
                )

        finally:
            if lock.exists():
                lock.unlink()

            saved.rename(lock)

        reservation.verify(runtime)


def test_unsafe_lock_permissions(runtime):
    lock = runtime / LOCK_FILENAME

    with shared_runtime_reservation(runtime) as reservation:
        try:
            lock.chmod(0o644)

            with pytest.raises(
                SharedRuntimeReservationError
            ):
                _verify_installer_reservation_identity(
                    reservation, runtime
                )

        finally:
            lock.chmod(0o600)

        reservation.verify(runtime)


def test_maintenance_failure(runtime, monkeypatch):
    def fail(root):
        raise OSError("simulated maintenance failure")

    with shared_runtime_reservation(runtime) as reservation:
        with monkeypatch.context() as patch:
            patch.setattr(
                shared, "verify_maintenance_runtime", fail
            )

            with pytest.raises(
                SharedRuntimeReservationError,
                match="Installer reservation identity unavailable",
            ) as error:
                _verify_installer_reservation_identity(
                    reservation, runtime
                )

            assert isinstance(error.value.__cause__, OSError)

        reservation.verify(runtime)


def test_normal_process_evidence_guard_preserved(
    runtime, monkeypatch
):
    calls = []

    def blocked(root):
        calls.append(root)
        raise RuntimeError("simulated open process evidence")

    with shared_runtime_reservation(runtime) as reservation:
        with monkeypatch.context() as patch:
            patch.setattr(
                shared,
                "require_process_evidence_clear",
                blocked,
            )

            _verify_installer_reservation_identity(
                reservation, runtime
            )

            assert calls == []

            with pytest.raises(
                SharedRuntimeReservationError
            ):
                reservation.verify(runtime)

            assert calls == [runtime]

        reservation.verify(runtime)


def test_registration_changes(runtime, monkeypatch):
    original = shared.verify_maintenance_runtime

    with shared_runtime_reservation(runtime) as reservation:
        with shared._registry_lock:
            record = shared._registry[reservation]

        def changed(root):
            result = original(root)

            with shared._registry_lock:
                shared._registry[reservation] = dict(record)

            return result

        try:
            with monkeypatch.context() as patch:
                patch.setattr(
                    shared,
                    "verify_maintenance_runtime",
                    changed,
                )

                with pytest.raises(
                    SharedRuntimeReservationError,
                    match="Installer reservation registration changed",
                ):
                    _verify_installer_reservation_identity(
                        reservation, runtime
                    )

        finally:
            with shared._registry_lock:
                shared._registry[reservation] = record

        reservation.verify(runtime)
