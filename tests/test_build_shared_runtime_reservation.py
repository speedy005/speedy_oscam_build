"""Shared runtime reservation regression."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import sys

import pytest

from app.core.instance_lock import (
    LOCK_FILENAME,
    InstanceBusyError,
    runtime_instance_lock,
)
from installer.shared_runtime_reservation import (
    SharedRuntimeReservation,
    SharedRuntimeReservationError,
    maintenance_phase_lock,
    shared_runtime_reservation,
)


@pytest.fixture
def runtime(tmp_path):
    root = tmp_path / "runtime"
    root.mkdir(mode=0o700)

    with runtime_instance_lock(root, create=True):
        pass

    return root


def test_active_reservation(runtime):
    with shared_runtime_reservation(runtime) as reservation:
        reservation.verify(runtime)

        with maintenance_phase_lock(
            runtime, reservation
        ) as root:
            assert root == runtime

        reservation.verify(runtime)


def test_lock_held_before_during_after_borrow(runtime):
    with shared_runtime_reservation(runtime) as reservation:
        with pytest.raises(InstanceBusyError):
            with runtime_instance_lock(runtime, create=False):
                pytest.fail("Lock not held")

        with maintenance_phase_lock(runtime, reservation):
            with pytest.raises(InstanceBusyError):
                with runtime_instance_lock(
                    runtime, create=False
                ):
                    pytest.fail("Borrow released lock")

        with pytest.raises(InstanceBusyError):
            with runtime_instance_lock(runtime, create=False):
                pytest.fail("Lock released too early")

    with runtime_instance_lock(runtime, create=False):
        pass


def test_sequential_borrows(runtime):
    with shared_runtime_reservation(runtime) as reservation:
        for _ in range(3):
            with maintenance_phase_lock(runtime, reservation):
                reservation.verify(runtime)


def test_nested_borrow_rejected(runtime):
    with shared_runtime_reservation(runtime) as reservation:
        with maintenance_phase_lock(runtime, reservation):
            with pytest.raises(SharedRuntimeReservationError):
                with maintenance_phase_lock(
                    runtime, reservation
                ):
                    pytest.fail("Nested borrow accepted")


def test_expired_reservation_rejected(runtime):
    with shared_runtime_reservation(runtime) as reservation:
        pass

    with pytest.raises(SharedRuntimeReservationError):
        reservation.verify(runtime)

    with pytest.raises(SharedRuntimeReservationError):
        with maintenance_phase_lock(runtime, reservation):
            pytest.fail("Expired reservation accepted")


def test_unregistered_reservation_rejected(runtime):
    reservation = SharedRuntimeReservation()

    with pytest.raises(SharedRuntimeReservationError):
        with maintenance_phase_lock(runtime, reservation):
            pytest.fail("Unregistered reservation accepted")


@pytest.mark.parametrize(
    "reservation",
    [True, False, 1, "reserved", object()],
)
def test_invalid_reservation_rejected(runtime, reservation):
    with pytest.raises(SharedRuntimeReservationError):
        with maintenance_phase_lock(runtime, reservation):
            pytest.fail("Invalid reservation accepted")


def test_wrong_root_rejected(runtime):
    other = runtime.parent / "other"
    other.mkdir(mode=0o700)

    with shared_runtime_reservation(runtime) as reservation:
        with pytest.raises(SharedRuntimeReservationError):
            with maintenance_phase_lock(other, reservation):
                pytest.fail("Foreign root accepted")


def test_foreign_thread_rejected(runtime):
    def attempt(reservation):
        with pytest.raises(SharedRuntimeReservationError):
            with maintenance_phase_lock(runtime, reservation):
                pytest.fail("Foreign thread accepted")

    with shared_runtime_reservation(runtime) as reservation:
        with ThreadPoolExecutor(max_workers=1) as executor:
            executor.submit(attempt, reservation).result(
                timeout=10
            )

        reservation.verify(runtime)


def test_busy_runtime_rejected(runtime):
    with runtime_instance_lock(runtime, create=False):
        with pytest.raises(SharedRuntimeReservationError):
            with shared_runtime_reservation(runtime):
                pytest.fail("Busy runtime accepted")


def test_missing_lock_rejected(runtime):
    lock = runtime / LOCK_FILENAME
    lock.unlink()

    with pytest.raises(SharedRuntimeReservationError):
        with shared_runtime_reservation(runtime):
            pytest.fail("Missing lock accepted")

    assert not lock.exists()


def test_nonprivate_runtime_rejected(runtime):
    runtime.chmod(0o755)

    with pytest.raises(SharedRuntimeReservationError):
        with shared_runtime_reservation(runtime):
            pytest.fail("Nonprivate runtime accepted")


def test_symlink_runtime_rejected(runtime):
    link = runtime.parent / "link"
    link.symlink_to(runtime, target_is_directory=True)

    with pytest.raises(SharedRuntimeReservationError):
        with shared_runtime_reservation(link):
            pytest.fail("Symlink runtime accepted")


def test_replaced_lock_detected(runtime):
    lock = runtime / LOCK_FILENAME
    old = runtime / "old-lock"

    with pytest.raises(SharedRuntimeReservationError):
        with shared_runtime_reservation(runtime) as reservation:
            lock.rename(old)

            try:
                lock.touch(mode=0o600)

                with pytest.raises(
                    SharedRuntimeReservationError
                ):
                    reservation.verify(runtime)

                # Leave the changed identity visible to
                # the owning context's final verification.

            except BaseException:
                raise


def test_borrow_exception_releases_borrow_only(runtime):
    with shared_runtime_reservation(runtime) as reservation:
        with pytest.raises(RuntimeError, match="Injected"):
            with maintenance_phase_lock(runtime, reservation):
                raise RuntimeError("Injected")

        with maintenance_phase_lock(runtime, reservation):
            reservation.verify(runtime)

        with pytest.raises(InstanceBusyError):
            with runtime_instance_lock(runtime, create=False):
                pytest.fail("Outer lock released")


def test_owner_exception_invalidates_reservation(runtime):
    with pytest.raises(SharedRuntimeReservationError):
        with shared_runtime_reservation(runtime) as reservation:
            raise RuntimeError("Injected")

    with pytest.raises(SharedRuntimeReservationError):
        reservation.verify(runtime)

    with runtime_instance_lock(runtime, create=False):
        pass


def test_standalone_lock_unchanged(runtime):
    with maintenance_phase_lock(runtime) as root:
        assert root == runtime

        with pytest.raises(InstanceBusyError):
            with runtime_instance_lock(runtime, create=False):
                pytest.fail("Standalone lock unavailable")


def test_cross_process_exclusion(runtime):
    code = """
import sys
from pathlib import Path
from app.core.instance_lock import (
    InstanceBusyError,
    runtime_instance_lock,
)

try:
    with runtime_instance_lock(
        Path(sys.argv[1]), create=False
    ):
        sys.exit(0)
except InstanceBusyError:
    sys.exit(23)
"""

    def check():
        return subprocess.run(
            [sys.executable, "-c", code, str(runtime)],
            capture_output=True,
            timeout=15,
            check=False,
        )

    with shared_runtime_reservation(runtime) as reservation:
        assert check().returncode == 23

        with maintenance_phase_lock(runtime, reservation):
            assert check().returncode == 23

        assert check().returncode == 23

    assert check().returncode == 0
