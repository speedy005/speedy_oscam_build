"""Continuous runtime reservation during crash recovery."""

from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

import installer.restore_crash_rollback as crash
import installer.restore_bound_recovery as bound

from installer.restore_coordinated_integration import (
    run_coordinated_isolated_restore,
)

from installer.restore_journal import (
    inspect_restore_journal,
)

from installer.restore_dynamic_recovery import (
    release_isolated_dynamic_completion,
)

from installer.maintenance_lock import runtime_instance_lock

from installer.maintenance_integration import (
    verify_maintenance_runtime,
)


@pytest.fixture
def interrupted():
    from unittest.mock import patch

    with TemporaryDirectory(
        prefix="speedy-restore-integration-"
    ) as directory:

        sandbox = Path(directory).resolve()

        for name in (
            "program",
            "runtime",
            "control",
            "restored-program",
            "restored-runtime",
        ):
            (sandbox / name).mkdir(mode=0o700)

        (sandbox / "program" / "VERSION").write_text("old")
        (sandbox / "runtime" / "settings").write_text("old")

        (
            sandbox / "restored-program" / "VERSION"
        ).write_text("new")

        (
            sandbox / "restored-runtime" / "settings"
        ).write_text("new")

        def progress(phase, current, total):
            if phase == "restore_applying":
                raise RuntimeError("Injected exchange failure")

        with patch(
            "installer.restore_transaction_flow."
            "resume_restore_rollback",
            side_effect=RuntimeError(
                "Injected rollback interruption"
            ),
        ):
            with pytest.raises(RuntimeError):
                run_coordinated_isolated_restore(
                    sandbox,
                    progress=progress,
                )

        journal = inspect_restore_journal(
            sandbox / "runtime"
        )

        assert journal.state == "rolling_back"

        yield sandbox, journal


def recover(interrupted):
    sandbox, journal = interrupted

    return crash.recover_isolated_interrupted_restore(
        sandbox,
        transaction_id=journal.transaction_id,
    )


def assert_locked(runtime):
    with pytest.raises(RuntimeError):
        with runtime_instance_lock(runtime):
            pytest.fail("Recovery runtime lock escaped")


def test_continuous_recovery(interrupted):
    result = recover(interrupted)

    assert result.manifest_verified
    assert result.ledger_clear
    assert not result.startup_unlocked
    assert not result.production_authorized


def test_lock_between_recovery_phases(
    interrupted, monkeypatch
):
    sandbox, journal = interrupted
    original = crash.initiate_isolated_crash_rollback
    observed = []

    def wrapped(*args, **kwargs):
        result = original(*args, **kwargs)

        assert_locked(sandbox / "runtime")

        observed.append("between_phases")

        return result

    monkeypatch.setattr(
        crash,
        "initiate_isolated_crash_rollback",
        wrapped,
    )

    recover(interrupted)

    assert observed == ["between_phases"]


def test_lock_during_rollback(
    interrupted, monkeypatch
):
    sandbox, journal = interrupted
    original = bound.resume_restore_rollback
    observed = []

    def wrapped(*args, **kwargs):
        assert_locked(sandbox / "runtime")

        result = original(*args, **kwargs)

        assert_locked(sandbox / "runtime")

        observed.append("rollback")

        return result

    monkeypatch.setattr(
        bound,
        "resume_restore_rollback",
        wrapped,
    )

    recover(interrupted)

    assert len(observed) == 2


def test_lock_after_terminal_persistence(
    interrupted, monkeypatch
):
    sandbox, journal = interrupted
    original = bound.advance_restore_journal
    observed = []

    def wrapped(*args, **kwargs):
        result = original(*args, **kwargs)

        assert_locked(sandbox / "runtime")

        observed.append(result.state)

        return result

    monkeypatch.setattr(
        bound,
        "advance_restore_journal",
        wrapped,
    )

    recover(interrupted)

    assert observed == ["rolled_back"]


def test_original_content_restored(interrupted):
    sandbox, journal = interrupted

    recover(interrupted)

    assert (
        sandbox / "program" / "VERSION"
    ).read_text() == "old"

    assert (
        sandbox / "runtime" / "settings"
    ).read_text() == "old"


def test_terminal_binding_preserved(interrupted):
    sandbox, journal = interrupted

    recover(interrupted)

    terminal = inspect_restore_journal(
        sandbox / "runtime"
    )

    assert terminal.state == "rolled_back"
    assert terminal.transaction_id == journal.transaction_id

    assert (
        terminal.binding_sha256
        == journal.binding_sha256
    )


def test_startup_protection_preserved(interrupted):
    sandbox, journal = interrupted

    recover(interrupted)

    with pytest.raises((RuntimeError, ValueError)):
        verify_maintenance_runtime(
            sandbox / "runtime"
        )


def test_runtime_lock_released_after_recovery(interrupted):
    sandbox, journal = interrupted

    recover(interrupted)

    with runtime_instance_lock(
        sandbox / "runtime"
    ):
        pass


def test_failure_between_phases_retains_journal(
    interrupted, monkeypatch
):
    sandbox, journal = interrupted

    def fail(*args, **kwargs):
        assert_locked(sandbox / "runtime")
        raise RuntimeError("Injected phase failure")

    with monkeypatch.context() as patch:
        patch.setattr(
            crash,
            "recover_isolated_dynamic_rollback",
            fail,
        )

        with pytest.raises(RuntimeError):
            recover(interrupted)

    assert inspect_restore_journal(
        sandbox / "runtime"
    ).state == "rolling_back"

    with runtime_instance_lock(
        sandbox / "runtime"
    ):
        pass

    result = recover(interrupted)

    assert result.manifest_verified


def test_rollback_failure_can_be_retried(
    interrupted, monkeypatch
):
    sandbox, journal = interrupted

    def fail(*args, **kwargs):
        assert_locked(sandbox / "runtime")
        raise RuntimeError("Injected rollback failure")

    with monkeypatch.context() as patch:
        patch.setattr(
            bound,
            "resume_restore_rollback",
            fail,
        )

        with pytest.raises(RuntimeError):
            recover(interrupted)

    assert inspect_restore_journal(
        sandbox / "runtime"
    ).state == "rolling_back"

    result = recover(interrupted)

    assert result.ledger_clear
    assert result.manifest_verified


def test_separate_startup_release(interrupted):
    sandbox, journal = interrupted

    recover(interrupted)

    released = release_isolated_dynamic_completion(
        sandbox,
        transaction_id=journal.transaction_id,
    )

    assert released.startup_unlocked
    assert released.state == "rolled_back"

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) is None


def test_busy_runtime_blocks_recovery(interrupted):
    sandbox, journal = interrupted

    with runtime_instance_lock(
        sandbox / "runtime"
    ):
        with pytest.raises(RuntimeError):
            recover(interrupted)

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) == journal
