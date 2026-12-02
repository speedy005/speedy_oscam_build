"""Exclusive isolated reservation and marker binding tests."""

from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor
import os

import pytest

from app.core.instance_lock import (
    LOCK_FILENAME,
    InstanceBusyError,
    runtime_instance_lock,
)

from app.core.update_guard import UPDATE_PENDING

from app.core.restore_guard import (
    RESTORE_JOURNAL,
    RESTORE_RELEASE_PENDING,
)

from installer.maintenance_integration import (
    MaintenanceIntegrationError,
    verify_maintenance_runtime,
)

from updater.isolated_update_environment import (
    isolated_update_environment,
)

from updater.isolated_transaction_marker import (
    create_transaction_marker,
)

from updater.isolated_transaction_reservation import (
    IsolatedTransactionReservation,
    TransactionReservationError,
    isolated_transaction_reservation,
    require_reservation_production_authorization,
)

from updater.update_recovery_journal import (
    UpdateRecoveryJournal,
)

from updater.update_recovery_storage import (
    publish_recovery_journal,
    advance_recovery_journal,
)


@pytest.fixture
def environment():
    with isolated_update_environment(
        simulate=True
    ) as result:
        yield result


def reserve(environment):
    return isolated_transaction_reservation(
        environment, simulate=True
    )


def bind(environment, reservation):
    initial = UpdateRecoveryJournal(
        transaction_id="a" * 32,
        journal_sha256="b" * 64,
        preparation_sha256="c" * 64,
        exchange_plan_sha256="d" * 64,
    )

    publish_recovery_journal(
        environment.control_root,
        initial,
        simulate=True,
    )

    marker = create_transaction_marker(
        environment, initial, simulate=True
    )

    reservation.bind_marker(
        environment, initial, initial, marker
    )

    return initial, marker


def test_exclusive_reservation(environment):
    with reserve(environment) as reservation:
        assert reservation.verify(
            environment
        ) is reservation

        with pytest.raises(InstanceBusyError):
            with runtime_instance_lock(
                environment.runtime_root,
                create=False,
            ):
                pytest.fail("Second runtime lock acquired")

    with runtime_instance_lock(
        environment.runtime_root,
        create=False,
    ):
        pass


def test_marker_does_not_release_lock(environment):
    with reserve(environment) as reservation:
        initial, _ = bind(environment, reservation)

        current = initial

        for state in (
            "startup_blocked",
            "exchange_started",
            "exchange_verified",
            "completed",
        ):
            current = advance_recovery_journal(
                environment.control_root,
                current,
                state,
                simulate=True,
            )

            assert reservation.verify_marked(
                environment, current
            ) is reservation

            with pytest.raises(InstanceBusyError):
                with runtime_instance_lock(
                    environment.runtime_root,
                    create=False,
                ):
                    pytest.fail("Runtime lock released")

            with pytest.raises(MaintenanceIntegrationError):
                verify_maintenance_runtime(
                    environment.runtime_root
                )

    assert (
        environment.runtime_root / UPDATE_PENDING
    ).is_file()

    with pytest.raises(MaintenanceIntegrationError):
        verify_maintenance_runtime(
            environment.runtime_root
        )


@pytest.mark.parametrize(
    "simulate", [False, None, 1, "true", {}]
)
def test_explicit_simulation(environment, simulate):
    with pytest.raises(TransactionReservationError):
        with isolated_transaction_reservation(
            environment, simulate=simulate
        ):
            pytest.fail("Invalid simulation accepted")

    assert not list(environment.runtime_root.iterdir())


def test_unregistered_reservation(environment):
    reservation = IsolatedTransactionReservation()

    with pytest.raises(TransactionReservationError):
        reservation.verify(environment)


def test_expired_reservation(environment):
    with reserve(environment) as reservation:
        reservation.verify(environment)

    with pytest.raises(TransactionReservationError):
        reservation.verify(environment)


def test_foreign_environment(environment):
    with reserve(environment) as reservation:
        with isolated_update_environment(
            simulate=True
        ) as foreign:
            with pytest.raises(TransactionReservationError):
                reservation.verify(foreign)


def test_copied_environment(environment):
    with reserve(environment) as reservation:
        with pytest.raises(TransactionReservationError):
            reservation.verify(replace(environment))


def test_foreign_thread(environment):
    with reserve(environment) as reservation:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(
                reservation.verify, environment
            )

            with pytest.raises(TransactionReservationError):
                future.result()


def test_nested_reservation(environment):
    with reserve(environment):
        with pytest.raises(TransactionReservationError):
            with reserve(environment):
                pytest.fail("Nested reservation accepted")


def test_unbound_marker_rejected(environment):
    with pytest.raises(TransactionReservationError):
        with reserve(environment) as reservation:
            marker = (
                environment.runtime_root / UPDATE_PENDING
            )

            marker.write_bytes(b"foreign")

            with pytest.raises(TransactionReservationError):
                reservation.verify(environment)

    assert marker.read_bytes() == b"foreign"


def test_marked_verification_requires_binding(environment):
    with reserve(environment) as reservation:
        with pytest.raises(TransactionReservationError):
            reservation.verify_marked(environment, None)


def test_normal_verification_rejected_after_binding(environment):
    with reserve(environment) as reservation:
        bind(environment, reservation)

        with pytest.raises(TransactionReservationError):
            reservation.verify(environment)


def test_duplicate_binding_rejected(environment):
    with reserve(environment) as reservation:
        initial, marker = bind(environment, reservation)

        with pytest.raises(TransactionReservationError):
            reservation.bind_marker(
                environment, initial, initial, marker
            )


def test_stale_journal_rejected(environment):
    with reserve(environment) as reservation:
        initial, _ = bind(environment, reservation)

        current = advance_recovery_journal(
            environment.control_root,
            initial,
            "startup_blocked",
            simulate=True,
        )

        with pytest.raises(TransactionReservationError):
            reservation.verify_marked(
                environment, initial
            )

        reservation.verify_marked(environment, current)


@pytest.mark.parametrize(
    "name", [RESTORE_JOURNAL, RESTORE_RELEASE_PENDING]
)
def test_restore_markers_still_block(environment, name):
    with pytest.raises(TransactionReservationError):
        with reserve(environment) as reservation:
            initial, _ = bind(environment, reservation)

            marker = environment.runtime_root / name
            marker.write_bytes(b"restore")

            with pytest.raises(TransactionReservationError):
                reservation.verify_marked(
                    environment, initial
                )

    assert marker.read_bytes() == b"restore"


@pytest.mark.parametrize(
    "raw", [b"active-v1\n", b"invalid", b"clean-v1\n"]
)
def test_runtime_state_change(environment, raw):
    with pytest.raises(TransactionReservationError):
        with reserve(environment) as reservation:
            initial, _ = bind(environment, reservation)

            state = (
                environment.runtime_root
                / ".speedy-runtime-state"
            )

            state.write_bytes(raw)
            state.chmod(0o600)

            with pytest.raises(TransactionReservationError):
                reservation.verify_marked(
                    environment, initial
                )

    assert state.read_bytes() == raw


@pytest.mark.parametrize(
    "kind", ["missing", "modified", "replacement"]
)
def test_marker_manipulation(environment, kind):
    with pytest.raises(TransactionReservationError):
        with reserve(environment) as reservation:
            initial, _ = bind(environment, reservation)

            marker = (
                environment.runtime_root / UPDATE_PENDING
            )

            if kind == "missing":
                marker.unlink()

            elif kind == "modified":
                marker.write_bytes(b"modified")

            else:
                raw = marker.read_bytes()
                marker.rename(marker.with_name("retired"))
                marker.write_bytes(raw)
                marker.chmod(0o600)

            with pytest.raises(TransactionReservationError):
                reservation.verify_marked(
                    environment, initial
                )


def test_lock_replacement_rejected(environment):
    with pytest.raises(TransactionReservationError):
        with reserve(environment) as reservation:
            lock = (
                environment.runtime_root / LOCK_FILENAME
            )

            lock.rename(lock.with_name("retired-lock"))
            lock.touch(mode=0o600)

            with pytest.raises(TransactionReservationError):
                reservation.verify(environment)


def test_process_evidence_failure(environment, monkeypatch):
    import updater.isolated_transaction_reservation as module

    def reject(root):
        raise RuntimeError("Persistent process evidence")

    with pytest.raises(TransactionReservationError):
        with reserve(environment) as reservation:
            initial, _ = bind(environment, reservation)

            monkeypatch.setattr(
                module,
                "require_process_evidence_clear",
                reject,
            )

            with pytest.raises(TransactionReservationError):
                reservation.verify_marked(
                    environment, initial
                )


def test_exception_releases_os_lock(environment):
    with pytest.raises(TransactionReservationError):
        with reserve(environment):
            raise ValueError("Injected failure")

    with runtime_instance_lock(
        environment.runtime_root,
        create=False,
    ):
        pass


def test_production_always_blocked(environment):
    with reserve(environment) as reservation:
        for value in (reservation, None, True, {}):
            with pytest.raises(TransactionReservationError):
                require_reservation_production_authorization(
                    value
                )
