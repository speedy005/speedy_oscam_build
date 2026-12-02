"""Stable supervisor child termination tests."""

import os
import signal
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.core import process_supervisor_termination as module
from app.core.process_supervisor_control import (
    SupervisorControlState,
)


RUNNING = SupervisorControlState(
    "running", None, False, False, False
)

TERMINATING = SupervisorControlState(
    "terminating", "cancelled", True, False, False
)

ESCALATING = SupervisorControlState(
    "escalating", "cancelled", True, True, False
)

UNRESOLVED = SupervisorControlState(
    "unresolved", "cancelled", True, True, True
)


@pytest.fixture
def environment(monkeypatch):
    child = SimpleNamespace(
        pid=os.getpid() + 10000,
        poll=Mock(return_value=None),
    )

    open_handle = Mock(return_value=123)
    send = Mock()
    close = Mock()

    monkeypatch.setattr(
        module.os, "pidfd_open", open_handle
    )

    monkeypatch.setattr(
        module.signal, "pidfd_send_signal", send
    )

    monkeypatch.setattr(
        module.os, "close", close
    )

    with module.SupervisorChildTermination(child) as owner:
        send.reset_mock()

        yield child, owner, open_handle, send, close


def test_running_does_not_signal(environment):
    _, owner, _, send, _ = environment

    assert owner.apply(RUNNING) == "running"
    send.assert_not_called()


def test_termination_uses_stable_handle(environment):
    _, owner, _, send, _ = environment

    assert owner.apply(TERMINATING) == (
        "termination_requested"
    )

    send.assert_called_once_with(
        123, signal.SIGTERM, None, 0
    )


def test_repeated_termination_is_idempotent(environment):
    _, owner, _, send, _ = environment

    owner.apply(TERMINATING)
    owner.apply(TERMINATING)

    send.assert_called_once()


def test_escalation_uses_stable_handle(environment):
    _, owner, _, send, _ = environment

    assert owner.apply(ESCALATING) == "kill_requested"

    send.assert_called_once_with(
        123, signal.SIGKILL, None, 0
    )


def test_repeated_escalation_is_idempotent(environment):
    _, owner, _, send, _ = environment

    owner.apply(ESCALATING)
    owner.apply(ESCALATING)

    send.assert_called_once()


def test_termination_then_escalation(environment):
    _, owner, _, send, _ = environment

    owner.apply(TERMINATING)
    owner.apply(ESCALATING)

    assert [
        call.args[1]
        for call in send.call_args_list
    ] == [signal.SIGTERM, signal.SIGKILL]


def test_escalation_cannot_be_downgraded(environment):
    _, owner, _, send, _ = environment

    owner.apply(ESCALATING)

    assert owner.apply(TERMINATING) == "kill_requested"
    assert owner.apply(RUNNING) == "kill_requested"

    send.assert_called_once()


def test_exited_child_is_not_signalled(environment):
    child, owner, _, send, _ = environment

    child.poll.return_value = 0

    assert owner.apply(TERMINATING) == "child_exited"

    send.assert_not_called()


def test_signal_delivery_is_not_exit_confirmation(environment):
    child, owner, _, _, _ = environment

    assert owner.apply(ESCALATING) == "kill_requested"
    assert child.poll() is None


def test_expired_deadline_requires_recovery(environment):
    _, owner, _, send, _ = environment

    with pytest.raises(module.SupervisorTerminationError):
        owner.apply(UNRESOLVED)

    send.assert_not_called()


def test_expired_deadline_cannot_be_reset(environment):
    _, owner, _, send, _ = environment

    with pytest.raises(module.SupervisorTerminationError):
        owner.apply(UNRESOLVED)

    with pytest.raises(module.SupervisorTerminationError):
        owner.apply(RUNNING)

    send.assert_not_called()


def test_signal_failure_is_sticky(environment):
    _, owner, _, send, _ = environment

    send.side_effect = PermissionError("Denied")

    with pytest.raises(module.SupervisorTerminationError):
        owner.apply(TERMINATING)

    send.side_effect = None

    with pytest.raises(module.SupervisorTerminationError):
        owner.apply(ESCALATING)

    send.assert_called_once()


def test_process_disappearance_without_exit_evidence(environment):
    _, owner, _, send, _ = environment

    send.side_effect = ProcessLookupError()

    with pytest.raises(module.SupervisorTerminationError):
        owner.apply(TERMINATING)


def test_process_disappearance_with_exit_evidence(environment):
    child, owner, _, send, _ = environment

    child.poll.side_effect = [None, -15]
    send.side_effect = ProcessLookupError()

    assert owner.apply(TERMINATING) == "child_exited"


@pytest.mark.parametrize("state", [
    None,
    {},
    SupervisorControlState(
        "unknown", None, False, False, False
    ),
    SupervisorControlState(
        "running", "cancelled", False, False, False
    ),
    SupervisorControlState(
        "terminating", None, True, False, False
    ),
    SupervisorControlState(
        "terminating", "cancelled", False, False, False
    ),
    SupervisorControlState(
        "escalating", "cancelled", True, False, False
    ),
    SupervisorControlState(
        "terminating", "cancelled", 1, False, False
    ),
])
def test_invalid_control_state(environment, state):
    _, owner, _, send, _ = environment

    with pytest.raises(module.SupervisorTerminationError):
        owner.apply(state)

    send.assert_not_called()


@pytest.mark.parametrize("pid", [
    None, True, 0, -1, "123", os.getpid(),
])
def test_invalid_child_identity(pid):
    child = SimpleNamespace(
        pid=pid,
        poll=Mock(return_value=None),
    )

    with pytest.raises(module.SupervisorTerminationError):
        module.SupervisorChildTermination(child)


def test_close_is_idempotent(environment):
    _, owner, _, _, close = environment

    owner.close()
    owner.close()

    close.assert_called_once_with(123)


def test_closed_handle_refuses_signalling(environment):
    _, owner, _, send, _ = environment

    owner.close()

    with pytest.raises(module.SupervisorTerminationError):
        owner.apply(TERMINATING)

    send.assert_not_called()


def test_already_exited_child_needs_no_handle(monkeypatch):
    open_handle = Mock()

    monkeypatch.setattr(
        module.os, "pidfd_open", open_handle
    )

    child = SimpleNamespace(
        pid=os.getpid() + 10000,
        poll=Mock(return_value=0),
    )

    with module.SupervisorChildTermination(child) as owner:
        assert owner.apply(RUNNING) == "child_exited"

    open_handle.assert_not_called()


def test_handle_open_failure(monkeypatch):
    monkeypatch.setattr(
        module.os,
        "pidfd_open",
        Mock(side_effect=PermissionError()),
    )

    child = SimpleNamespace(
        pid=os.getpid() + 10000,
        poll=Mock(return_value=None),
    )

    with pytest.raises(module.SupervisorTerminationError):
        module.SupervisorChildTermination(child)


def test_probe_failure_closes_descriptor(monkeypatch):
    monkeypatch.setattr(
        module.os,
        "pidfd_open",
        Mock(return_value=123),
    )

    monkeypatch.setattr(
        module.signal,
        "pidfd_send_signal",
        Mock(side_effect=PermissionError()),
    )

    close = Mock()
    monkeypatch.setattr(module.os, "close", close)

    child = SimpleNamespace(
        pid=os.getpid() + 10000,
        poll=Mock(return_value=None),
    )

    with pytest.raises(module.SupervisorTerminationError):
        module.SupervisorChildTermination(child)

    close.assert_called_once_with(123)
