"""Shared restore reservation regression tests."""

from pathlib import Path
from tempfile import TemporaryDirectory
from concurrent.futures import ThreadPoolExecutor

import pytest

from installer.restore_shared_lock import (
    isolated_restore_runtime_reservation,
    RestoreRuntimeReservation,
    RestoreSharedLockError,
)
from installer.maintenance_lock import runtime_instance_lock


@pytest.fixture
def sandbox():
    with TemporaryDirectory(
        prefix="speedy-restore-integration-"
    ) as directory:
        root = Path(directory).resolve()
        (root / "runtime").mkdir(mode=0o700)
        yield root


def test_active_reservation(sandbox):
    runtime = sandbox / "runtime"

    with isolated_restore_runtime_reservation(
        sandbox
    ) as reservation:
        reservation.verify(runtime)


def test_sequential_phases(sandbox):
    runtime = sandbox / "runtime"

    with isolated_restore_runtime_reservation(
        sandbox
    ) as reservation:
        with reservation.borrow(runtime):
            reservation.verify(runtime)

        with reservation.borrow(runtime):
            reservation.verify(runtime)


def test_external_lock_remains_blocked(sandbox):
    runtime = sandbox / "runtime"

    with isolated_restore_runtime_reservation(
        sandbox
    ) as reservation:
        with reservation.borrow(runtime):
            with pytest.raises(RuntimeError):
                with runtime_instance_lock(runtime):
                    pytest.fail("Duplicate lock acquired")

        with pytest.raises(RuntimeError):
            with runtime_instance_lock(runtime):
                pytest.fail("Outer lock was released")


def test_lock_released_after_context(sandbox):
    with isolated_restore_runtime_reservation(sandbox):
        pass

    with runtime_instance_lock(sandbox / "runtime"):
        pass


def test_expired_reservation_rejected(sandbox):
    runtime = sandbox / "runtime"

    with isolated_restore_runtime_reservation(
        sandbox
    ) as reservation:
        pass

    with pytest.raises(RestoreSharedLockError):
        with reservation.borrow(runtime):
            pytest.fail("Expired reservation accepted")


def test_wrong_root_rejected(sandbox):
    with isolated_restore_runtime_reservation(
        sandbox
    ) as reservation:
        with pytest.raises(RestoreSharedLockError):
            with reservation.borrow(sandbox):
                pytest.fail("Wrong runtime accepted")


def test_nested_borrow_rejected(sandbox):
    runtime = sandbox / "runtime"

    with isolated_restore_runtime_reservation(
        sandbox
    ) as reservation:
        with reservation.borrow(runtime):
            with pytest.raises(RestoreSharedLockError):
                with reservation.borrow(runtime):
                    pytest.fail("Nested borrow accepted")


def test_unactivated_reservation_rejected(sandbox):
    runtime = sandbox / "runtime"
    reservation = RestoreRuntimeReservation(runtime)

    with pytest.raises(RestoreSharedLockError):
        reservation.verify(runtime)


def test_foreign_thread_rejected(sandbox):
    runtime = sandbox / "runtime"

    with isolated_restore_runtime_reservation(
        sandbox
    ) as reservation:
        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(
                reservation.verify, runtime
            )

            with pytest.raises(RestoreSharedLockError):
                result.result(timeout=5)


def test_borrow_failure_preserves_outer_lock(sandbox):
    runtime = sandbox / "runtime"

    with isolated_restore_runtime_reservation(
        sandbox
    ) as reservation:
        with pytest.raises(ValueError):
            with reservation.borrow(runtime):
                raise ValueError("Injected phase failure")

        with pytest.raises(RuntimeError):
            with runtime_instance_lock(runtime):
                pytest.fail("Outer lock was released")

        with reservation.borrow(runtime):
            reservation.verify(runtime)


def test_outer_failure_releases_lock(sandbox):
    runtime = sandbox / "runtime"

    with pytest.raises(ValueError):
        with isolated_restore_runtime_reservation(
            sandbox
        ):
            raise ValueError("Injected restore failure")

    with runtime_instance_lock(runtime):
        pass


def test_external_fixture_rejected(tmp_path):
    with pytest.raises(RestoreSharedLockError):
        with isolated_restore_runtime_reservation(
            tmp_path
        ):
            pytest.fail("External fixture accepted")


def test_nonprivate_fixture_rejected(sandbox):
    sandbox.chmod(0o755)

    with pytest.raises(RestoreSharedLockError):
        with isolated_restore_runtime_reservation(
            sandbox
        ):
            pytest.fail("Nonprivate fixture accepted")
