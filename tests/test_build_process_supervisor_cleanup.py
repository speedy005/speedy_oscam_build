"""Controlled adopted-child cleanup tests."""

import errno
import os
import signal

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.core import process_supervisor_cleanup as module


@pytest.fixture
def environment(monkeypatch):
    discover = Mock(return_value=())
    terminate = Mock(return_value=True)

    wait = Mock(
        side_effect=ChildProcessError(
            errno.ECHILD, "No children"
        )
    )

    monkeypatch.setattr(
        module,
        "discover_supervisor_children",
        discover,
    )

    monkeypatch.setattr(
        module,
        "terminate_owned_child",
        terminate,
    )

    monkeypatch.setattr(
        module.os, "waitpid", wait
    )

    monkeypatch.setattr(
        module.signal,
        "getsignal",
        Mock(return_value=signal.SIG_DFL),
    )

    return discover, terminate, wait


def cleanup(**kwargs):
    return module.cleanup_supervisor_children(
        supervisor_pid=os.getpid(),
        **kwargs,
    )


def test_empty_supervisor(environment):
    _, terminate, _ = environment

    result = cleanup()

    assert result.no_children_remaining is True
    assert result.reaped_children == ()

    terminate.assert_not_called()


def test_empty_snapshot_is_not_completion(environment):
    discover, terminate, wait = environment

    discover.side_effect = [(), (123,)]

    wait.side_effect = [
        (0, 0),
        (123, int(signal.SIGKILL)),
        ChildProcessError(errno.ECHILD, "Done"),
    ]

    result = cleanup(sleep=lambda _: None)

    terminate.assert_called_once_with(123)

    assert result.reaped_children == ((123, -9),)


def test_multiple_children(environment):
    discover, terminate, wait = environment

    discover.return_value = (123, 456)

    wait.side_effect = [
        (123, int(signal.SIGKILL)),
        (456, 7 << 8),
        ChildProcessError(errno.ECHILD, "Done"),
    ]

    result = cleanup()

    assert result.no_children_remaining is True
    assert result.reaped_children == (
        (123, -9), (456, 7),
    )

    assert terminate.call_count == 2


def test_newly_adopted_child_is_collected(environment):
    discover, terminate, wait = environment

    discover.side_effect = [(123,), (456,)]

    wait.side_effect = [
        (123, int(signal.SIGKILL)),
        (0, 0),
        (456, int(signal.SIGKILL)),
        ChildProcessError(errno.ECHILD, "Done"),
    ]

    result = cleanup(sleep=lambda _: None)

    assert result.reaped_children == (
        (123, -9), (456, -9),
    )

    assert [
        call.args[0]
        for call in terminate.call_args_list
    ] == [123, 456]


def test_cleanup_timeout(environment):
    _, _, wait = environment

    wait.side_effect = None
    wait.return_value = (0, 0)

    now = [0.0]

    def sleep(seconds):
        now[0] += seconds

    with pytest.raises(
        module.SupervisorCleanupError,
        match="deadline",
    ):
        cleanup(
            timeout_seconds=1,
            poll_seconds=0.25,
            clock=lambda: now[0],
            sleep=sleep,
        )


def test_termination_failure_blocks_completion(environment):
    discover, terminate, wait = environment

    discover.return_value = (123,)

    terminate.side_effect = (
        module.SupervisorCleanupError("Denied")
    )

    with pytest.raises(module.SupervisorCleanupError):
        cleanup()

    wait.assert_not_called()


def test_discovery_failure_blocks_completion(environment):
    discover, _, wait = environment

    discover.side_effect = RuntimeError("Unavailable")

    with pytest.raises(RuntimeError):
        cleanup()

    wait.assert_not_called()


def test_interrupted_wait_retried(environment):
    _, _, wait = environment

    wait.side_effect = [
        InterruptedError(),
        ChildProcessError(errno.ECHILD, "Done"),
    ]

    assert cleanup().no_children_remaining is True


def test_invalid_echild_error(environment):
    _, _, wait = environment

    wait.side_effect = ChildProcessError(
        errno.EINVAL, "Invalid"
    )

    with pytest.raises(module.SupervisorCleanupError):
        cleanup()


@pytest.mark.parametrize("result", [
    (-1, 0),
    (0, 1),
    (123, -1),
    (123, 65536),
    (True, 0),
    (123, True),
    (123, 0x7f),
])
def test_invalid_wait_results(environment, result):
    _, _, wait = environment

    wait.side_effect = None
    wait.return_value = result

    with pytest.raises(module.SupervisorCleanupError):
        cleanup()


def test_child_limit(environment):
    _, _, wait = environment

    wait.side_effect = [(123, 0), (456, 0)]

    with pytest.raises(module.SupervisorCleanupError):
        cleanup(max_children=1)


def test_foreign_supervisor_refused():
    with pytest.raises(module.SupervisorCleanupError):
        module.cleanup_supervisor_children(
            supervisor_pid=os.getpid() + 1,
        )


@pytest.mark.parametrize("value", [
    0, -1, True, float("inf"), float("nan"),
])
@pytest.mark.parametrize("field", [
    "timeout_seconds", "poll_seconds",
])
def test_invalid_intervals(field, value):
    with pytest.raises(ValueError):
        cleanup(**{field: value})


def test_nondefault_sigchld_refused(
    environment, monkeypatch
):
    monkeypatch.setattr(
        module.signal,
        "getsignal",
        Mock(return_value=signal.SIG_IGN),
    )

    with pytest.raises(module.SupervisorCleanupError):
        cleanup()


@pytest.fixture
def handle_environment(monkeypatch):
    waitid = Mock(return_value=None)
    open_handle = Mock(return_value=123)
    send = Mock()
    close = Mock()

    monkeypatch.setattr(module.os, "waitid", waitid)
    monkeypatch.setattr(
        module.os, "pidfd_open", open_handle
    )
    monkeypatch.setattr(
        module.signal, "pidfd_send_signal", send
    )
    monkeypatch.setattr(module.os, "close", close)

    return waitid, open_handle, send, close


def test_stable_child_signal(handle_environment):
    waitid, open_handle, send, close = (
        handle_environment
    )

    assert module.terminate_owned_child(456) is True

    waitid.assert_called_once_with(
        os.P_PID,
        456,
        os.WEXITED | os.WNOHANG | os.WNOWAIT,
    )

    open_handle.assert_called_once_with(456, 0)

    send.assert_called_once_with(
        123, signal.SIGKILL, None, 0
    )

    close.assert_called_once_with(123)


def test_nonchild_never_signalled(handle_environment):
    waitid, open_handle, send, _ = handle_environment

    waitid.side_effect = ChildProcessError(
        errno.ECHILD, "Not a child"
    )

    with pytest.raises(module.SupervisorCleanupError):
        module.terminate_owned_child(456)

    open_handle.assert_not_called()
    send.assert_not_called()


def test_exited_child_not_signalled(handle_environment):
    waitid, open_handle, send, _ = handle_environment

    waitid.return_value = SimpleNamespace(si_pid=456)

    assert module.terminate_owned_child(456) is False

    open_handle.assert_not_called()
    send.assert_not_called()


def test_wrong_exit_identity_refused(handle_environment):
    waitid, open_handle, send, _ = handle_environment

    waitid.return_value = SimpleNamespace(si_pid=789)

    with pytest.raises(module.SupervisorCleanupError):
        module.terminate_owned_child(456)

    open_handle.assert_not_called()
    send.assert_not_called()


def test_signal_failure_closes_handle(handle_environment):
    _, _, send, close = handle_environment

    send.side_effect = PermissionError("Denied")

    with pytest.raises(module.SupervisorCleanupError):
        module.terminate_owned_child(456)

    close.assert_called_once_with(123)


def test_disappearance_without_evidence(
    handle_environment
):
    _, _, send, close = handle_environment

    send.side_effect = ProcessLookupError()

    with pytest.raises(module.SupervisorCleanupError):
        module.terminate_owned_child(456)

    close.assert_called_once_with(123)


def test_disappearance_with_exit_evidence(
    handle_environment
):
    waitid, _, send, close = handle_environment

    waitid.side_effect = [
        None,
        SimpleNamespace(si_pid=456),
    ]

    send.side_effect = ProcessLookupError()

    assert module.terminate_owned_child(456) is False

    close.assert_called_once_with(123)


@pytest.mark.parametrize("pid", [
    None, True, 0, -1, "123", os.getpid(),
])
def test_invalid_child_pid(pid):
    with pytest.raises(module.SupervisorCleanupError):
        module.terminate_owned_child(pid)
