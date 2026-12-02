"""Offline process quarantine tests."""

import signal
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.services.build_engine import runner


BUILD_ID = "a" * 32


@pytest.fixture
def environment(tmp_path, monkeypatch):
    monitor = Mock()
    backend = runner.BuildRunner(
        monitor, process_root=tmp_path
    )

    process = Mock()
    process.returncode = None

    handle = Mock()
    handle.send_group_signal.return_value = True

    backend._processes[BUILD_ID] = process
    backend._handles[BUILD_ID] = handle

    clock = Mock(return_value=100.0)
    monkeypatch.setattr(
        runner.time, "monotonic", clock
    )

    observer = Mock(return_value=False)
    monkeypatch.setattr(
        backend,
        "_protected_leader_exited",
        observer,
    )

    return SimpleNamespace(
        backend=backend,
        process=process,
        handle=handle,
        clock=clock,
        observer=observer,
    )


def test_sigkill_arms_termination_deadline(environment):
    env = environment

    assert env.backend._signal_build_process(
        BUILD_ID, env.process, signal.SIGKILL
    )

    assert env.backend._termination_deadlines[
        BUILD_ID
    ] == (env.process, 102.0)


def test_repeated_sigkill_does_not_extend_deadline(
    environment
):
    env = environment

    env.backend._signal_build_process(
        BUILD_ID, env.process, signal.SIGKILL
    )

    env.clock.return_value = 101.5

    env.backend._signal_build_process(
        BUILD_ID, env.process, signal.SIGKILL
    )

    assert env.backend._termination_deadlines[
        BUILD_ID
    ] == (env.process, 102.0)


def test_pending_termination_before_deadline(environment):
    env = environment

    env.backend._arm_termination_deadline(
        BUILD_ID, env.process
    )

    env.clock.return_value = 101.99

    assert not env.backend._protected_output_abort(
        BUILD_ID, env.process
    )

    env.observer.assert_not_called()


def test_expired_termination_requires_quarantine(
    environment
):
    env = environment

    env.backend._arm_termination_deadline(
        BUILD_ID, env.process
    )

    env.clock.return_value = 102.0

    assert env.backend._protected_output_abort(
        BUILD_ID, env.process
    )

    assert BUILD_ID in (
        env.backend.process_signal_failures()
    )


def test_exited_child_at_deadline_is_not_quarantined(
    environment
):
    env = environment

    env.backend._arm_termination_deadline(
        BUILD_ID, env.process
    )

    env.clock.return_value = 102.0
    env.observer.return_value = True

    assert not env.backend._protected_output_abort(
        BUILD_ID, env.process
    )

    assert not env.backend.process_signal_failures()


def test_unsuccessful_sigkill_still_arms_deadline(
    environment
):
    env = environment

    env.handle.send_group_signal.return_value = False

    assert not env.backend._signal_build_process(
        BUILD_ID, env.process, signal.SIGKILL
    )

    env.clock.return_value = 103.0

    assert env.backend._protected_output_abort(
        BUILD_ID, env.process
    )


def test_stale_process_cannot_trigger_deadline(
    environment
):
    env = environment

    env.backend._arm_termination_deadline(
        BUILD_ID, env.process
    )

    env.backend._processes[BUILD_ID] = Mock()
    env.clock.return_value = 103.0

    assert not env.backend._termination_deadline_exceeded(
        BUILD_ID, env.process
    )

    assert not env.backend.process_signal_failures()


def test_repeated_cancel_does_not_reschedule(
    environment, monkeypatch
):
    env = environment

    schedule = Mock()

    monkeypatch.setattr(
        env.backend, "_schedule_escalation", schedule
    )

    assert env.backend.cancel(BUILD_ID)
    assert env.backend.cancel(BUILD_ID)

    schedule.assert_called_once_with(
        BUILD_ID, env.process
    )

    env.handle.send_group_signal.assert_called_once_with(
        signal.SIGTERM
    )


def test_unresolved_completion_latches_quarantine(
    environment, monkeypatch
):
    env = environment

    persist = Mock()

    monkeypatch.setattr(
        runner, "persist_completion", persist
    )

    reservation = SimpleNamespace(build_id=BUILD_ID)

    env.backend._persist_child_outcome(
        reservation,
        None,
        env.process,
        unresolved=True,
    )

    assert BUILD_ID in (
        env.backend.process_signal_failures()
    )

    assert persist.call_args.kwargs == {
        "status": "unresolved",
        "returncode": None,
    }
