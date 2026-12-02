"""Offline tests for stable process handles."""

import signal
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.core import process_handle as module
from app.core.process_identity import ProcessIdentity


@pytest.fixture
def environment(monkeypatch):
    identity = ProcessIdentity(
        pid=123456,
        parent_pid=100,
        process_group=123456,
        session_id=123456,
        start_ticks=500,
        state="S",
        boot_id="12345678-1234-1234-1234-123456789abc",
        pid_namespace="pid:[12345]",
    )

    read = Mock(return_value=identity)
    opened = Mock(return_value=91)
    sent = Mock()
    closed = Mock()

    monkeypatch.setattr(
        module, "read_process_identity", read
    )

    monkeypatch.setattr(
        module.os, "pidfd_open", opened,
        raising=False
    )

    monkeypatch.setattr(
        module.signal, "pidfd_send_signal", sent,
        raising=False
    )

    monkeypatch.setattr(module.os, "close", closed)

    return SimpleNamespace(
        identity=identity,
        read=read,
        opened=opened,
        sent=sent,
        closed=closed,
    )


def test_supported(environment):
    assert module.pidfd_supported()


def test_acquire_handle(environment):
    env = environment

    with module.ProcessHandle(env.identity) as handle:
        assert not handle.closed
        assert handle.identity == env.identity

    assert handle.closed
    env.opened.assert_called_once_with(
        env.identity.pid, 0
    )
    env.sent.assert_called_once_with(
        91, 0, None, 0
    )
    env.closed.assert_called_once_with(91)


def test_identity_read_twice(environment):
    env = environment

    with module.ProcessHandle(env.identity):
        assert env.read.call_count == 2


@pytest.mark.parametrize("signum", [
    signal.SIGTERM,
    signal.SIGKILL,
])
def test_signal_uses_descriptor(environment, signum):
    env = environment

    with module.ProcessHandle(env.identity) as handle:
        assert handle.send_signal(signum)

    assert env.sent.call_args.args == (
        91, signum, None, 0
    )


@pytest.mark.parametrize("signum", [
    None, True, False, 0, -1,
    999, "SIGTERM", signal.SIGSTOP,
])
def test_invalid_signal(environment, signum):
    env = environment

    with module.ProcessHandle(env.identity) as handle:
        env.sent.reset_mock()

        with pytest.raises(module.ProcessHandleError):
            handle.send_signal(signum)

        env.sent.assert_not_called()


def test_close_is_idempotent(environment):
    env = environment

    handle = module.ProcessHandle(env.identity)
    handle.close()
    handle.close()

    env.closed.assert_called_once_with(91)


def test_closed_handle_cannot_signal(environment):
    env = environment

    handle = module.ProcessHandle(env.identity)
    handle.close()
    env.sent.reset_mock()

    with pytest.raises(module.ProcessHandleError):
        handle.send_signal(signal.SIGTERM)

    env.sent.assert_not_called()


def test_closed_handle_cannot_reenter(environment):
    env = environment

    handle = module.ProcessHandle(env.identity)
    handle.close()

    with pytest.raises(module.ProcessHandleError):
        with handle:
            pytest.fail("Unexpected open handle")


def test_identity_mismatch_before_open(environment):
    env = environment

    env.read.return_value = replace(
        env.identity, start_ticks=501
    )

    with pytest.raises(module.ProcessHandleError):
        module.ProcessHandle(env.identity)

    env.opened.assert_not_called()


def test_identity_changed_after_open(environment):
    env = environment

    env.read.side_effect = [
        env.identity,
        replace(env.identity, start_ticks=501),
    ]

    with pytest.raises(module.ProcessHandleError):
        module.ProcessHandle(env.identity)

    env.closed.assert_called_once_with(91)
    env.sent.assert_not_called()


def test_terminated_identity(environment):
    env = environment

    with pytest.raises(module.ProcessHandleError):
        module.ProcessHandle(
            replace(env.identity, state="Z")
        )

    env.opened.assert_not_called()


def test_terminated_after_open(environment):
    env = environment

    env.read.side_effect = [
        env.identity,
        replace(env.identity, state="Z"),
    ]

    with pytest.raises(module.ProcessHandleError):
        module.ProcessHandle(env.identity)

    env.closed.assert_called_once_with(91)


def test_open_failure(environment):
    env = environment
    env.opened.side_effect = OSError("unavailable")

    with pytest.raises(module.ProcessHandleError):
        module.ProcessHandle(env.identity)

    env.closed.assert_not_called()


def test_read_failure_after_open(environment):
    env = environment

    env.read.side_effect = [
        env.identity,
        FileNotFoundError(),
    ]

    with pytest.raises(module.ProcessHandleError):
        module.ProcessHandle(env.identity)

    env.closed.assert_called_once_with(91)


def test_probe_failure(environment):
    env = environment
    env.sent.side_effect = PermissionError()

    with pytest.raises(module.ProcessHandleError):
        module.ProcessHandle(env.identity)

    env.closed.assert_called_once_with(91)


def test_process_already_gone(environment):
    env = environment

    with module.ProcessHandle(env.identity) as handle:
        env.sent.side_effect = ProcessLookupError()

        assert handle.send_signal(
            signal.SIGTERM
        ) is False


def test_signal_permission_failure(environment):
    env = environment

    with module.ProcessHandle(env.identity) as handle:
        env.sent.side_effect = PermissionError()

        with pytest.raises(module.ProcessHandleError):
            handle.send_signal(signal.SIGTERM)


def test_no_pidfd_support(environment, monkeypatch):
    env = environment

    monkeypatch.setattr(
        module.os, "pidfd_open", None
    )

    assert not module.pidfd_supported()

    with pytest.raises(module.ProcessHandleError):
        module.ProcessHandle(env.identity)


def test_invalid_identity(environment):
    with pytest.raises(module.ProcessHandleError):
        module.ProcessHandle(None)


def test_context_exception_closes_handle(environment):
    env = environment

    with pytest.raises(RuntimeError):
        with module.ProcessHandle(env.identity):
            raise RuntimeError("simulated failure")

    env.closed.assert_called_once_with(91)


def test_signal_does_not_resolve_pid_again(environment):
    env = environment

    with module.ProcessHandle(env.identity) as handle:
        env.read.reset_mock()

        assert handle.send_signal(signal.SIGKILL)

        env.read.assert_not_called()
        assert env.sent.call_args.args[0] == 91


def test_group_probe_uses_signal_zero(environment):
    env = environment

    with module.ProcessHandle(env.identity) as handle:
        env.sent.reset_mock()
        assert handle.probe_group()

        env.sent.assert_called_once_with(
            91, 0, None, 4
        )


@pytest.mark.parametrize("signum", [
    signal.SIGTERM,
    signal.SIGKILL,
])
def test_group_signal_uses_descriptor(environment, signum):
    env = environment

    with module.ProcessHandle(env.identity) as handle:
        env.sent.reset_mock()
        assert handle.send_group_signal(signum)

        env.sent.assert_called_once_with(
            91, signum, None, 4
        )


@pytest.mark.parametrize("signum", [
    None, True, False, 0, -1,
    999, "SIGTERM", signal.SIGSTOP,
])
def test_invalid_group_signal(environment, signum):
    env = environment

    with module.ProcessHandle(env.identity) as handle:
        env.sent.reset_mock()

        with pytest.raises(module.ProcessHandleError):
            handle.send_group_signal(signum)

        env.sent.assert_not_called()


def test_closed_group_handle_cannot_signal(environment):
    env = environment

    handle = module.ProcessHandle(env.identity)
    handle.close()
    env.sent.reset_mock()

    with pytest.raises(module.ProcessHandleError):
        handle.send_group_signal(signal.SIGKILL)

    env.sent.assert_not_called()


def test_closed_group_handle_cannot_probe(environment):
    env = environment

    handle = module.ProcessHandle(env.identity)
    handle.close()
    env.sent.reset_mock()

    with pytest.raises(module.ProcessHandleError):
        handle.probe_group()

    env.sent.assert_not_called()


def test_nonleader_group_signal_rejected(environment):
    env = environment

    identity = replace(
        env.identity,
        process_group=100,
        session_id=100,
    )

    env.read.return_value = identity

    with module.ProcessHandle(identity) as handle:
        env.sent.reset_mock()

        with pytest.raises(module.ProcessHandleError):
            handle.send_group_signal(signal.SIGTERM)

        env.sent.assert_not_called()


def test_nonleader_group_probe_rejected(environment):
    env = environment

    identity = replace(
        env.identity,
        process_group=100,
        session_id=100,
    )

    env.read.return_value = identity

    with module.ProcessHandle(identity) as handle:
        env.sent.reset_mock()

        with pytest.raises(module.ProcessHandleError):
            handle.probe_group()

        env.sent.assert_not_called()


def test_group_probe_failure(environment):
    env = environment

    with module.ProcessHandle(env.identity) as handle:
        env.sent.side_effect = OSError(
            "Group flag unsupported"
        )

        with pytest.raises(module.ProcessHandleError):
            handle.probe_group()


def test_group_permission_failure(environment):
    env = environment

    with module.ProcessHandle(env.identity) as handle:
        env.sent.side_effect = PermissionError()

        with pytest.raises(module.ProcessHandleError):
            handle.send_group_signal(signal.SIGKILL)


def test_group_already_gone(environment):
    env = environment

    with module.ProcessHandle(env.identity) as handle:
        env.sent.side_effect = ProcessLookupError()

        assert handle.send_group_signal(
            signal.SIGTERM
        ) is False


def test_group_signal_does_not_resolve_pid(environment):
    env = environment

    with module.ProcessHandle(env.identity) as handle:
        env.read.reset_mock()

        assert handle.send_group_signal(
            signal.SIGKILL
        )

        env.read.assert_not_called()


def test_individual_signal_remains_independent(environment):
    env = environment

    with module.ProcessHandle(env.identity) as handle:
        env.sent.reset_mock()

        assert handle.send_signal(signal.SIGTERM)
        assert handle.send_group_signal(signal.SIGTERM)

        assert [
            call.args[3]
            for call in env.sent.call_args_list
        ] == [0, 4]
