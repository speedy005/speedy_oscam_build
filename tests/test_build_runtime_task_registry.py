"""Runtime integration tests for complete build tasks."""

from unittest.mock import Mock

import pytest

from app.core.build_task_registry import (
    BuildTaskRegistry,
    BuildTaskError,
)
from app.core.build_runtime import shutdown_runtime_tasks


def test_idle_registry_shutdown():
    runner = Mock()
    runner.shutdown.return_value = 0
    tasks = BuildTaskRegistry()

    shutdown_runtime_tasks(
        runner, tasks, timeout_seconds=0
    )

    assert tasks.snapshot().accepting is False
    assert tasks.snapshot().remaining == 0
    runner.shutdown.assert_called_once_with()


def test_admission_closed_before_runner_shutdown():
    tasks = BuildTaskRegistry()
    runner = Mock()

    def shutdown():
        assert tasks.snapshot().accepting is False

        with pytest.raises(BuildTaskError):
            tasks.reserve("late")

        return 0

    runner.shutdown.side_effect = shutdown

    shutdown_runtime_tasks(
        runner, tasks, timeout_seconds=0
    )


def test_reserved_task_blocks_shutdown():
    tasks = BuildTaskRegistry()
    tasks.reserve("queued")
    runner = Mock()
    runner.shutdown.return_value = 0

    with pytest.raises(
        RuntimeError, match="Build task shutdown incomplete"
    ):
        shutdown_runtime_tasks(
            runner, tasks, timeout_seconds=0
        )

    assert tasks.snapshot().reserved == ("queued",)


def test_active_task_blocks_shutdown():
    tasks = BuildTaskRegistry()
    token = tasks.reserve("publishing")
    tasks.activate("publishing", token)

    runner = Mock()
    runner.shutdown.return_value = 0

    with pytest.raises(
        RuntimeError, match="Build task shutdown incomplete"
    ):
        shutdown_runtime_tasks(
            runner, tasks, timeout_seconds=0
        )

    assert tasks.snapshot().active == ("publishing",)


def test_task_finishes_during_runner_shutdown():
    tasks = BuildTaskRegistry()
    token = tasks.reserve("build")
    tasks.activate("build", token)
    runner = Mock()

    def shutdown():
        tasks.finish("build", token)
        return 0

    runner.shutdown.side_effect = shutdown

    shutdown_runtime_tasks(
        runner, tasks, timeout_seconds=0
    )

    assert tasks.snapshot().remaining == 0


def test_queued_task_abandoned_during_shutdown():
    tasks = BuildTaskRegistry()
    token = tasks.reserve("queued")
    runner = Mock()

    def shutdown():
        tasks.abandon("queued", token)
        return 0

    runner.shutdown.side_effect = shutdown

    shutdown_runtime_tasks(
        runner, tasks, timeout_seconds=0
    )

    assert tasks.snapshot().remaining == 0


def test_runner_failure_keeps_admission_closed():
    tasks = BuildTaskRegistry()
    runner = Mock()
    runner.shutdown.side_effect = OSError("shutdown failed")

    with pytest.raises(OSError):
        shutdown_runtime_tasks(
            runner, tasks, timeout_seconds=0
        )

    assert tasks.snapshot().accepting is False


def test_incomplete_runner_shutdown_is_rejected():
    tasks = BuildTaskRegistry()
    runner = Mock()
    runner.shutdown.return_value = 1

    with pytest.raises(
        RuntimeError, match="Build runner shutdown incomplete"
    ):
        shutdown_runtime_tasks(
            runner, tasks, timeout_seconds=0
        )

    assert runner.shutdown.call_count == 3
    assert tasks.snapshot().accepting is False


@pytest.mark.parametrize(
    "result", [None, True, False, -1, 0.0, "0"]
)
def test_invalid_task_shutdown_result(result):
    runner = Mock()
    runner.shutdown.return_value = 0
    tasks = Mock()
    tasks.wait_until_idle.return_value = result

    with pytest.raises(
        RuntimeError, match="Invalid build task shutdown result"
    ):
        shutdown_runtime_tasks(
            runner, tasks, timeout_seconds=0
        )


@pytest.mark.parametrize(
    "accepting,reserved,active",
    [
        (True, (), ()),
        (False, ("queued",), ()),
        (False, (), ("active",)),
    ],
)
def test_contradictory_idle_snapshot(
    accepting, reserved, active
):
    runner = Mock()
    runner.shutdown.return_value = 0
    tasks = Mock()
    tasks.wait_until_idle.return_value = 0

    tasks.snapshot.return_value.accepting = accepting
    tasks.snapshot.return_value.reserved = reserved
    tasks.snapshot.return_value.active = active

    with pytest.raises(
        RuntimeError, match="Build task registry is not idle"
    ):
        shutdown_runtime_tasks(
            runner, tasks, timeout_seconds=0
        )


def test_shutdown_order():
    events = []
    tasks = BuildTaskRegistry()
    runner = Mock()

    close = tasks.close_admission
    wait = tasks.wait_until_idle

    def close_admission():
        events.append("close")
        close()

    def shutdown():
        events.append("runner")
        return 0

    def wait_until_idle(timeout_seconds):
        events.append("tasks")
        return wait(timeout_seconds)

    tasks.close_admission = close_admission
    tasks.wait_until_idle = wait_until_idle
    runner.shutdown.side_effect = shutdown

    shutdown_runtime_tasks(
        runner, tasks, timeout_seconds=0
    )

    assert events == ["close", "runner", "tasks"]
