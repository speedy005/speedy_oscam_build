"""Offline tests for bounded process completion."""

import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.core.process_completion import (
    await_child_exit,
    ProcessCompletionError,
)
from app.core.process_output import (
    collect_process_output,
    ProcessOutputError,
)


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def test_immediate_completion():
    observer = Mock(return_value=True)
    sleep = Mock()

    await_child_exit(observer, sleep=sleep)

    observer.assert_called_once()
    sleep.assert_not_called()


def test_delayed_completion():
    clock = FakeClock()
    observer = Mock(side_effect=[False, False, True])

    await_child_exit(
        observer,
        clock=clock.clock,
        sleep=clock.sleep,
    )

    assert observer.call_count == 3
    assert clock.now == pytest.approx(0.1)


def test_completion_deadline():
    clock = FakeClock()

    with pytest.raises(
        ProcessCompletionError,
        match="deadline exceeded",
    ):
        await_child_exit(
            lambda: False,
            timeout_seconds=0.2,
            clock=clock.clock,
            sleep=clock.sleep,
        )

    assert clock.now == pytest.approx(0.2)


def test_observation_error():
    observer = Mock(side_effect=ChildProcessError())

    with pytest.raises(
        ProcessCompletionError,
        match="Unable to observe",
    ):
        await_child_exit(observer)


@pytest.mark.parametrize("value", [
    None, 0, 1, "exited", object(),
])
def test_invalid_observation(value):
    with pytest.raises(ProcessCompletionError):
        await_child_exit(lambda: value)


@pytest.mark.parametrize("value", [
    True, False, 0, -1,
    float("inf"), float("nan"), "2",
])
@pytest.mark.parametrize("parameter", [
    "timeout_seconds", "poll_seconds",
])
def test_invalid_intervals(parameter, value):
    with pytest.raises(ValueError):
        await_child_exit(
            lambda: True,
            **{parameter: value},
        )


def test_output_aborts_on_supervision_failure():
    read_fd, write_fd = os.pipe()

    try:
        with os.fdopen(read_fd, "rb") as stream:
            leader = Mock(return_value=False)
            finish = Mock()

            with pytest.raises(
                ProcessOutputError,
                match="supervision failed",
            ):
                collect_process_output(
                    SimpleNamespace(stdout=stream),
                    Mock(),
                    leader,
                    finish,
                    abort_requested=lambda: True,
                )

            leader.assert_not_called()
            finish.assert_not_called()
            assert os.get_blocking(stream.fileno())
    finally:
        os.close(write_fd)


def test_output_aborts_after_initial_observation():
    read_fd, write_fd = os.pipe()

    try:
        with os.fdopen(read_fd, "rb") as stream:
            leader = Mock(return_value=False)
            abort = Mock(side_effect=[False, True])

            with pytest.raises(ProcessOutputError):
                collect_process_output(
                    SimpleNamespace(stdout=stream),
                    Mock(),
                    leader,
                    Mock(),
                    abort_requested=abort,
                )

            leader.assert_called_once()
            assert abort.call_count == 2
    finally:
        os.close(write_fd)


def test_output_aborts_even_after_pipe_eof():
    read_fd, write_fd = os.pipe()
    os.close(write_fd)

    with os.fdopen(read_fd, "rb") as stream:
        with pytest.raises(ProcessOutputError):
            collect_process_output(
                SimpleNamespace(stdout=stream),
                Mock(),
                lambda: False,
                Mock(),
                abort_requested=Mock(
                    side_effect=[False, True]
                ),
            )



def test_owned_child_already_reaped():
    from app.core.process_completion import finish_owned_child

    process = Mock()
    process.returncode = 0
    observer = Mock()

    finish_owned_child(process, observer)

    process.stdout.close.assert_called_once()
    process.wait.assert_not_called()
    observer.assert_not_called()


def test_owned_child_confirmed_exit():
    from app.core.process_completion import finish_owned_child

    process = Mock()
    process.returncode = None
    observer = Mock(return_value=True)

    finish_owned_child(process, observer)

    process.stdout.close.assert_called_once()
    process.wait.assert_called_once_with(timeout=2.0)


def test_owned_child_unconfirmed_exit():
    from app.core.process_completion import finish_owned_child

    process = Mock()
    process.returncode = None

    with pytest.raises(ProcessCompletionError):
        finish_owned_child(
            process,
            lambda: False,
            timeout_seconds=0.01,
        )

    process.stdout.close.assert_called_once()
    process.wait.assert_not_called()


def test_owned_child_observation_failure():
    from app.core.process_completion import finish_owned_child

    process = Mock()
    process.returncode = None

    with pytest.raises(ProcessCompletionError):
        finish_owned_child(
            process,
            Mock(side_effect=ChildProcessError()),
        )

    process.wait.assert_not_called()


def test_owned_child_wait_failure():
    import subprocess
    from app.core.process_completion import finish_owned_child

    process = Mock()
    process.returncode = None
    process.wait.side_effect = subprocess.TimeoutExpired(
        "simulated", 2
    )

    with pytest.raises(subprocess.TimeoutExpired):
        finish_owned_child(process, lambda: True)

    process.wait.assert_called_once_with(timeout=2.0)
