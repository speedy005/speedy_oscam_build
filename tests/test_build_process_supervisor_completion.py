"""Offline tests for supervisor child completion."""

import errno
import os
from unittest.mock import Mock

import pytest

from app.core import process_supervisor_completion as module


@pytest.fixture
def environment(monkeypatch):
    now = [0.0]

    wait = Mock()

    monkeypatch.setattr(module.os, "waitpid", wait)
    monkeypatch.setattr(
        module, "read_subreaper_state", lambda: True
    )

    def sleep(seconds):
        now[0] += seconds

    def collect(**options):
        arguments = dict(
            supervisor_pid=os.getpid(),
            timeout_seconds=1.0,
            poll_seconds=0.1,
            clock=lambda: now[0],
            sleep=sleep,
        )

        arguments.update(options)

        return module.await_supervisor_children(
            **arguments
        )

    return collect, wait, now


def no_children():
    return ChildProcessError(
        errno.ECHILD, "No child processes"
    )


def test_empty_child_set(environment):
    collect, wait, _ = environment
    wait.side_effect = no_children()

    result = collect()

    assert result.no_children_remaining is True
    assert result.reaped_children == ()

    wait.assert_called_once_with(-1, os.WNOHANG)


def test_collect_multiple_children(environment):
    collect, wait, _ = environment

    wait.side_effect = [
        (101, 0),
        (102, 7 << 8),
        (103, 9),
        no_children(),
    ]

    result = collect()

    assert result.reaped_children == (
        (101, 0),
        (102, 7),
        (103, -9),
    )
    assert result.no_children_remaining is True


def test_pending_child_then_completion(environment):
    collect, wait, now = environment

    wait.side_effect = [
        (0, 0),
        (101, 0),
        no_children(),
    ]

    result = collect()

    assert result.reaped_children == ((101, 0),)
    assert now[0] > 0


def test_pending_child_timeout(environment):
    collect, wait, _ = environment
    wait.return_value = (0, 0)

    with pytest.raises(
        module.SupervisorCompletionError,
        match="deadline exceeded",
    ):
        collect()


def test_interrupted_wait_retried(environment):
    collect, wait, _ = environment

    wait.side_effect = [
        InterruptedError(errno.EINTR, "Interrupted"),
        no_children(),
    ]

    assert collect().no_children_remaining is True


def test_wait_failure(environment):
    collect, wait, _ = environment

    wait.side_effect = OSError(
        errno.EPERM, "Denied"
    )

    with pytest.raises(
        module.SupervisorCompletionError,
        match="collection failed",
    ):
        collect()


def test_invalid_child_error(environment):
    collect, wait, _ = environment

    wait.side_effect = ChildProcessError(
        errno.EINVAL, "Invalid"
    )

    with pytest.raises(module.SupervisorCompletionError):
        collect()


@pytest.mark.parametrize("result", [
    (-1, 0),
    (True, 0),
    (101, True),
    (101, -1),
    (101, 65536),
    (0, 1),
    (101, 0x137f),
])
def test_invalid_wait_result(environment, result):
    collect, wait, _ = environment
    wait.return_value = result

    with pytest.raises(module.SupervisorCompletionError):
        collect()


@pytest.mark.parametrize("pid", [
    None, True, 0, -1, "123",
])
def test_invalid_supervisor_identity(environment, pid):
    collect, wait, _ = environment

    with pytest.raises(module.SupervisorCompletionError):
        collect(supervisor_pid=pid)

    wait.assert_not_called()


def test_foreign_supervisor_identity(environment):
    collect, wait, _ = environment

    with pytest.raises(module.SupervisorCompletionError):
        collect(supervisor_pid=os.getpid() + 1)

    wait.assert_not_called()


def test_inactive_subreaper(environment, monkeypatch):
    collect, wait, _ = environment

    monkeypatch.setattr(
        module, "read_subreaper_state", lambda: False
    )

    with pytest.raises(module.SupervisorCompletionError):
        collect()

    wait.assert_not_called()


def test_child_collection_limit(environment):
    collect, wait, _ = environment

    wait.side_effect = [
        (101, 0),
        (102, 0),
        no_children(),
    ]

    with pytest.raises(
        module.SupervisorCompletionError,
        match="limit exceeded",
    ):
        collect(max_children=1)


@pytest.mark.parametrize("value", [
    0, -1, True, float("inf"), float("nan"),
])
def test_invalid_timeout(environment, value):
    collect, wait, _ = environment

    with pytest.raises(ValueError):
        collect(timeout_seconds=value)

    wait.assert_not_called()


def test_completion_does_not_send_signals(
    environment, monkeypatch
):
    collect, wait, _ = environment

    signal_process = Mock()
    signal_group = Mock()

    monkeypatch.setattr(module.os, "kill", signal_process)
    monkeypatch.setattr(module.os, "killpg", signal_group)

    wait.side_effect = no_children()

    assert collect().no_children_remaining is True

    signal_process.assert_not_called()
    signal_group.assert_not_called()
