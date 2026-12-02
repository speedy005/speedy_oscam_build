"""Recovery reservation regression tests."""

from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from installer.restore_coordinated_integration import (
    run_coordinated_isolated_restore,
)

from installer.restore_recovery_lock import (
    isolated_restore_recovery_reservation,
    RestoreRecoveryLockError,
)

from installer.restore_shared_lock import (
    RestoreSharedLockError,
    restore_phase_lock,
)

from installer.restore_journal import (
    inspect_restore_journal,
)

from installer.maintenance_lock import runtime_instance_lock

from installer.maintenance_integration import (
    verify_maintenance_runtime,
)


@pytest.fixture
def sandbox():
    with TemporaryDirectory(
        prefix="speedy-restore-integration-"
    ) as directory:

        root = Path(directory).resolve()

        for name in (
            "program",
            "runtime",
            "control",
            "restored-program",
            "restored-runtime",
        ):
            (root / name).mkdir(mode=0o700)

        (root / "program" / "VERSION").write_text("old")
        (root / "runtime" / "settings").write_text("old")

        (
            root / "restored-program" / "VERSION"
        ).write_text("new")

        (
            root / "restored-runtime" / "settings"
        ).write_text("new")

        yield root


@pytest.fixture
def interrupted(sandbox, monkeypatch):
    import installer.restore_transaction_flow as flow

    def fail_rollback(*args, **kwargs):
        raise RuntimeError("Injected rollback interruption")

    def progress(phase, current, total):
        if phase == "restore_applying":
            raise RuntimeError("Injected exchange failure")

    with monkeypatch.context() as patch:
        patch.setattr(
            flow,
            "resume_restore_rollback",
            fail_rollback,
        )

        with pytest.raises(RuntimeError):
            run_coordinated_isolated_restore(
                sandbox,
                progress=progress,
            )

    journal = inspect_restore_journal(
        sandbox / "runtime"
    )

    assert journal.state == "rolling_back"

    return sandbox, journal


def test_recovery_reservation(interrupted):
    sandbox, journal = interrupted

    with isolated_restore_recovery_reservation(
        sandbox,
        transaction_id=journal.transaction_id,
    ) as reservation:

        reservation.verify(sandbox / "runtime")


def test_sequential_recovery_phases(interrupted):
    sandbox, journal = interrupted
    runtime = sandbox / "runtime"

    with isolated_restore_recovery_reservation(
        sandbox,
        transaction_id=journal.transaction_id,
    ) as reservation:

        with restore_phase_lock(runtime, reservation):
            reservation.verify(runtime)

        with restore_phase_lock(runtime, reservation):
            reservation.verify(runtime)


def test_runtime_lock_remains_held(interrupted):
    sandbox, journal = interrupted
    runtime = sandbox / "runtime"

    with isolated_restore_recovery_reservation(
        sandbox,
        transaction_id=journal.transaction_id,
    ) as reservation:

        for _ in range(2):
            with restore_phase_lock(runtime, reservation):
                with pytest.raises(RuntimeError):
                    with runtime_instance_lock(runtime):
                        pytest.fail("Duplicate runtime lock")

            with pytest.raises(RuntimeError):
                with runtime_instance_lock(runtime):
                    pytest.fail("Recovery lock escaped")


def test_startup_protection_preserved(interrupted):
    sandbox, journal = interrupted

    with isolated_restore_recovery_reservation(
        sandbox,
        transaction_id=journal.transaction_id,
    ):
        with pytest.raises((RuntimeError, ValueError)):
            verify_maintenance_runtime(
                sandbox / "runtime"
            )

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) == journal


def test_lock_released_after_context(interrupted):
    sandbox, journal = interrupted

    with isolated_restore_recovery_reservation(
        sandbox,
        transaction_id=journal.transaction_id,
    ):
        pass

    with runtime_instance_lock(
        sandbox / "runtime"
    ):
        pass


def test_expired_reservation_rejected(interrupted):
    sandbox, journal = interrupted

    with isolated_restore_recovery_reservation(
        sandbox,
        transaction_id=journal.transaction_id,
    ) as reservation:
        pass

    with pytest.raises(RestoreSharedLockError):
        reservation.verify(sandbox / "runtime")


def test_busy_runtime_rejected(interrupted):
    sandbox, journal = interrupted

    with runtime_instance_lock(
        sandbox / "runtime"
    ):
        with pytest.raises(RuntimeError):
            with isolated_restore_recovery_reservation(
                sandbox,
                transaction_id=journal.transaction_id,
            ):
                pytest.fail("Busy runtime accepted")


def test_wrong_transaction_rejected(interrupted):
    sandbox, journal = interrupted

    with pytest.raises((RuntimeError, ValueError)):
        with isolated_restore_recovery_reservation(
            sandbox,
            transaction_id="0" * 32,
        ):
            pytest.fail("Wrong transaction accepted")


def test_damaged_binding_rejected(interrupted):
    sandbox, journal = interrupted

    binding = (
        sandbox / "control"
        / journal.transaction_id
        / "restore-binding.json"
    )

    binding.write_bytes(b"damaged recovery evidence")

    with pytest.raises((RuntimeError, ValueError)):
        with isolated_restore_recovery_reservation(
            sandbox,
            transaction_id=journal.transaction_id,
        ):
            pytest.fail("Damaged binding accepted")

    assert binding.read_bytes() == b"damaged recovery evidence"

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) == journal


def test_exception_releases_lock(interrupted):
    sandbox, journal = interrupted

    with pytest.raises(ValueError):
        with isolated_restore_recovery_reservation(
            sandbox,
            transaction_id=journal.transaction_id,
        ):
            raise ValueError("Injected recovery failure")

    with runtime_instance_lock(
        sandbox / "runtime"
    ):
        pass

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) == journal


def test_committed_transaction_rejected(sandbox):
    result = run_coordinated_isolated_restore(sandbox)

    with pytest.raises(RestoreRecoveryLockError):
        with isolated_restore_recovery_reservation(
            sandbox,
            transaction_id=result.transaction.transaction_id,
        ):
            pytest.fail("Committed transaction accepted")


def test_external_fixture_rejected(tmp_path):
    with pytest.raises((RuntimeError, ValueError)):
        with isolated_restore_recovery_reservation(
            tmp_path,
            transaction_id="0" * 32,
        ):
            pytest.fail("External fixture accepted")


def test_binding_change_during_reservation(interrupted):
    sandbox, journal = interrupted

    binding = (
        sandbox / "control"
        / journal.transaction_id
        / "restore-binding.json"
    )

    with pytest.raises((RuntimeError, ValueError)):
        with isolated_restore_recovery_reservation(
            sandbox,
            transaction_id=journal.transaction_id,
        ):
            binding.write_bytes(b"changed during recovery")

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) == journal

    with runtime_instance_lock(
        sandbox / "runtime"
    ):
        pass
