"""Protected supervisor routing in the build runner."""

import signal
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.services.build_engine.runner import BuildRunner
from app.core.process_handle import ProcessHandleError
from app.core.process_supervisor_start import (
    ProtectedSupervisorStart,
)


BUILD_ID = "a" * 32
OTHER_ID = "b" * 32


@pytest.fixture
def environment(tmp_path, monkeypatch):
    runner = BuildRunner(
        Mock(),
        process_root=tmp_path,
    )

    owner = ProtectedSupervisorStart()
    owner._state = "registered"

    stop = Mock(return_value=True)
    monkeypatch.setattr(owner, "request_stop", stop)

    legacy_signal = Mock()
    escalation = Mock()

    monkeypatch.setattr(
        runner, "_schedule_escalation", escalation
    )

    monkeypatch.setattr(
        "app.services.build_engine.runner.os.killpg",
        legacy_signal,
    )

    runner._starting.add(BUILD_ID)

    return SimpleNamespace(
        runner=runner,
        owner=owner,
        stop=stop,
        legacy_signal=legacy_signal,
        escalation=escalation,
    )


def register(environment):
    environment.runner._register_supervisor_owner(
        BUILD_ID,
        environment.owner,
    )


def test_register_supervisor(environment):
    register(environment)

    assert environment.runner._supervisors == {
        BUILD_ID: environment.owner
    }


def test_duplicate_registration(environment):
    register(environment)

    with pytest.raises(ProcessHandleError):
        register(environment)


def test_invalid_owner(environment):
    with pytest.raises(TypeError):
        environment.runner._register_supervisor_owner(
            BUILD_ID, object()
        )


def test_unprotected_registration_refused(environment):
    environment.runner._process_root = None

    with pytest.raises(ProcessHandleError):
        register(environment)


def test_missing_start_reservation(environment):
    environment.runner._starting.clear()

    with pytest.raises(ProcessHandleError):
        register(environment)


def test_shutdown_blocks_registration(environment):
    environment.runner._shutting_down = True

    with pytest.raises(ProcessHandleError):
        register(environment)


def test_failure_blocks_registration(environment):
    environment.runner._signal_failures[OTHER_ID] = "error"

    with pytest.raises(ProcessHandleError):
        register(environment)


@pytest.mark.parametrize("state", [
    "new", "preparing", "released",
    "completed", "aborted", "failed", "closed",
])
def test_invalid_registration_state(environment, state):
    environment.owner._state = state

    with pytest.raises(ProcessHandleError):
        register(environment)


@pytest.mark.parametrize("attribute", [
    "_processes", "_handles",
])
def test_legacy_owner_conflict(environment, attribute):
    getattr(
        environment.runner, attribute
    )[BUILD_ID] = object()

    with pytest.raises(ProcessHandleError):
        register(environment)


def test_owner_cannot_be_registered_twice(environment):
    register(environment)

    environment.runner._starting.add(OTHER_ID)

    with pytest.raises(ProcessHandleError):
        environment.runner._register_supervisor_owner(
            OTHER_ID,
            environment.owner,
        )


def test_cancel_uses_control_channel(environment):
    register(environment)

    environment.owner._state = "released"

    assert environment.runner.cancel(BUILD_ID)

    environment.stop.assert_called_once_with("cancelled")
    environment.legacy_signal.assert_not_called()
    environment.escalation.assert_not_called()


def test_shutdown_uses_control_channel(environment):
    register(environment)

    environment.owner._state = "released"
    environment.runner._shutting_down = True

    assert environment.runner.cancel(BUILD_ID)

    environment.stop.assert_called_once_with("shutdown")
    environment.legacy_signal.assert_not_called()
    environment.escalation.assert_not_called()


def test_repeated_cancel_is_idempotent(environment):
    register(environment)

    assert environment.runner.cancel(BUILD_ID)
    assert environment.runner.cancel(BUILD_ID)

    environment.stop.assert_called_once_with("cancelled")


@pytest.mark.parametrize("state", [
    "completed", "aborted",
])
def test_terminal_owner_not_signalled(environment, state):
    register(environment)

    environment.owner._state = state

    assert not environment.runner.cancel(BUILD_ID)

    environment.stop.assert_not_called()


def test_control_failure_latched(environment):
    register(environment)

    error = RuntimeError("Control channel failed")
    environment.stop.side_effect = error

    with pytest.raises(RuntimeError) as captured:
        environment.runner.cancel(BUILD_ID)

    assert captured.value is error

    assert BUILD_ID in (
        environment.runner.process_signal_failures()
    )

    environment.legacy_signal.assert_not_called()
    environment.escalation.assert_not_called()


@pytest.mark.parametrize("signum", [
    signal.SIGTERM,
    signal.SIGKILL,
])
def test_legacy_signal_path_blocked(environment, signum):
    register(environment)

    with pytest.raises(ProcessHandleError):
        environment.runner._signal_build_process(
            BUILD_ID,
            object(),
            signum,
        )

    environment.legacy_signal.assert_not_called()


def test_remove_completed_owner(environment):
    register(environment)

    environment.owner._state = "completed"

    environment.runner._remove_supervisor_owner(
        BUILD_ID,
        environment.owner,
    )

    assert not environment.runner._supervisors


def test_wrong_owner_cannot_be_removed(environment):
    register(environment)

    with pytest.raises(ProcessHandleError):
        environment.runner._remove_supervisor_owner(
            BUILD_ID,
            object(),
        )


@pytest.mark.parametrize("state", [
    "registered", "released", "failed",
    "aborted", "closed",
])
def test_unconfirmed_owner_not_removed(environment, state):
    register(environment)

    environment.owner._state = state

    with pytest.raises(ProcessHandleError):
        environment.runner._remove_supervisor_owner(
            BUILD_ID,
            environment.owner,
        )

    assert BUILD_ID in environment.runner._supervisors


def test_shutdown_counts_unresolved_supervisor(environment):
    register(environment)

    environment.runner._starting.clear()
    environment.owner._state = "released"

    remaining = environment.runner.shutdown(
        timeout_seconds=0.05
    )

    assert remaining == 1

    environment.stop.assert_called_once_with("shutdown")
    environment.legacy_signal.assert_not_called()


def test_shutdown_after_completed_owner_removed(environment):
    register(environment)

    environment.owner._state = "completed"

    environment.runner._remove_supervisor_owner(
        BUILD_ID,
        environment.owner,
    )

    environment.runner._starting.clear()

    assert environment.runner.shutdown() == 0


def test_unknown_supervisor_stop(environment):
    assert not environment.runner._request_supervisor_stop(
        OTHER_ID, "cancelled"
    )

    environment.stop.assert_not_called()


def test_invalid_stop_reason(environment):
    register(environment)

    with pytest.raises(ValueError):
        environment.runner._request_supervisor_stop(
            BUILD_ID, "invalid"
        )

    environment.stop.assert_not_called()
