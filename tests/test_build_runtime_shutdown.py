"""Offline tests for bounded runtime shutdown retries."""

from unittest.mock import Mock

import pytest

from app.core.build_runtime import shutdown_build_runtime
from app.core.instance_lock import (
    runtime_instance_lock,
    InstanceBusyError,
)


def test_immediate_shutdown():
    runner = Mock()
    runner.shutdown.return_value = 0

    shutdown_build_runtime(runner)

    runner.shutdown.assert_called_once()


def test_second_attempt_succeeds():
    runner = Mock()
    runner.shutdown.side_effect = [1, 0]

    shutdown_build_runtime(runner)

    assert runner.shutdown.call_count == 2


def test_third_attempt_succeeds():
    runner = Mock()
    runner.shutdown.side_effect = [2, 1, 0]

    shutdown_build_runtime(runner)

    assert runner.shutdown.call_count == 3


def test_shutdown_attempts_are_bounded():
    runner = Mock()
    runner.shutdown.return_value = 2

    with pytest.raises(
        RuntimeError, match="shutdown incomplete"
    ):
        shutdown_build_runtime(runner)

    assert runner.shutdown.call_count == 3


def test_custom_attempt_limit():
    runner = Mock()
    runner.shutdown.return_value = 1

    with pytest.raises(RuntimeError):
        shutdown_build_runtime(runner, attempts=2)

    assert runner.shutdown.call_count == 2


@pytest.mark.parametrize(
    "attempts", [0, -1, 11, True, 1.5, None]
)
def test_invalid_attempt_limit(attempts):
    runner = Mock()

    with pytest.raises(ValueError):
        shutdown_build_runtime(
            runner, attempts=attempts
        )

    runner.shutdown.assert_not_called()


@pytest.mark.parametrize(
    "result", [-1, None, True, False, "0", 0.5]
)
def test_invalid_shutdown_result(result):
    runner = Mock()
    runner.shutdown.return_value = result

    with pytest.raises(
        RuntimeError, match="Invalid build runner"
    ):
        shutdown_build_runtime(runner)

    runner.shutdown.assert_called_once()


def test_shutdown_exception_is_preserved():
    runner = Mock()
    runner.shutdown.side_effect = OSError(
        "Simulated shutdown error"
    )

    with pytest.raises(
        OSError, match="Simulated shutdown"
    ):
        shutdown_build_runtime(runner)


def test_runtime_lock_held_during_all_retries(tmp_path):
    root = tmp_path / "runtime"
    results = iter([2, 1, 0])

    def shutdown():
        with pytest.raises(InstanceBusyError):
            with runtime_instance_lock(root):
                pass

        return next(results)

    runner = Mock()
    runner.shutdown.side_effect = shutdown

    with runtime_instance_lock(root):
        shutdown_build_runtime(runner)

    assert runner.shutdown.call_count == 3

    with runtime_instance_lock(root):
        pass
