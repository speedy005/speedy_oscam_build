"""Offline tests for stable installer child references."""

import os
import signal
from types import SimpleNamespace

import pytest

from installer import owned_process_reference as reference


@pytest.fixture
def kernel(monkeypatch):
    state = SimpleNamespace(
        calls=[],
        closed=[],
        signals=[],
        observations=[],
        open_error=None,
        signal_error=None,
        inheritable=False,
        descriptor=90,
    )

    def waitid(kind, value, flags):
        state.calls.append((kind, value, flags))
        if state.observations:
            result = state.observations.pop(0)
            if isinstance(result, BaseException):
                raise result
            return result
        return None

    def pidfd_open(pid, flags):
        assert pid == 987654
        assert flags == 0
        if state.open_error is not None:
            raise state.open_error
        return state.descriptor

    def send(fd, signum, info, flags):
        assert fd == 90
        assert signum == signal.SIGKILL
        assert info is None
        assert flags == 0
        state.signals.append(signum)
        if state.signal_error is not None:
            raise state.signal_error

    monkeypatch.setattr(os, "waitid", waitid)
    monkeypatch.setattr(os, "pidfd_open", pidfd_open)
    monkeypatch.setattr(signal, "pidfd_send_signal", send)
    monkeypatch.setattr(
        os, "get_inheritable",
        lambda fd: state.inheritable,
    )
    monkeypatch.setattr(os, "close", state.closed.append)
    monkeypatch.setattr(
        signal, "getsignal",
        lambda signum: signal.SIG_DFL,
    )

    return state


def exited(status=0, pid=987654):
    return SimpleNamespace(
        si_pid=pid,
        si_code=os.CLD_EXITED,
        si_status=status,
    )


@pytest.mark.parametrize(
    "pid", [None, True, False, 0, -1, "123", 2147483648]
)
def test_invalid_pid(kernel, pid):
    with pytest.raises(reference.OwnedProcessReferenceError):
        with reference.open_owned_process_reference(pid):
            pytest.fail("Invalid child accepted.")
    assert kernel.calls == []
    assert kernel.signals == []


def test_reference_lifecycle(kernel):
    with reference.open_owned_process_reference(987654) as child:
        assert child.observe_exit() is None
        assert child.terminate() is True
        assert kernel.signals == [signal.SIGKILL]
        assert kernel.closed == []

    assert kernel.closed == [90]

    with pytest.raises(
        reference.OwnedProcessReferenceError,
        match="closed",
    ):
        child.observe_exit()

    with pytest.raises(
        reference.OwnedProcessReferenceError,
        match="closed",
    ):
        child.terminate()


def test_wait_flags_and_descriptor(kernel):
    with reference.open_owned_process_reference(987654):
        pass

    flags = os.WEXITED | os.WNOHANG | os.WNOWAIT

    assert kernel.calls == [
        (os.P_PID, 987654, flags),
        (os.P_PIDFD, 90, flags),
    ]


def test_already_exited(kernel):
    kernel.observations = [exited(), exited(), exited()]

    with reference.open_owned_process_reference(987654) as child:
        assert child.terminate() is False

    assert kernel.signals == []
    assert kernel.closed == [90]


def test_exit_status(kernel):
    with reference.open_owned_process_reference(987654) as child:
        kernel.observations = [exited(7)]
        evidence = child.observe_exit()
        assert evidence.pid == 987654
        assert evidence.returncode == 7


def test_not_owned(kernel):
    kernel.observations = [ChildProcessError()]

    with pytest.raises(reference.OwnedProcessReferenceError):
        with reference.open_owned_process_reference(987654):
            pytest.fail("Foreign child accepted.")

    assert kernel.closed == []
    assert kernel.signals == []


def test_open_failure(kernel):
    kernel.open_error = OSError("Simulated open failure")

    with pytest.raises(reference.OwnedProcessReferenceError):
        with reference.open_owned_process_reference(987654):
            pytest.fail("Failed descriptor accepted.")

    assert kernel.closed == []


def test_descriptor_ownership_failure(kernel):
    kernel.observations = [None, ChildProcessError()]

    with pytest.raises(reference.OwnedProcessReferenceError):
        with reference.open_owned_process_reference(987654):
            pytest.fail("Unowned descriptor accepted.")

    assert kernel.closed == [90]
    assert kernel.signals == []


def test_inheritable_descriptor(kernel):
    kernel.inheritable = True

    with pytest.raises(
        reference.OwnedProcessReferenceError,
        match="Inheritable",
    ):
        with reference.open_owned_process_reference(987654):
            pytest.fail("Inheritable descriptor accepted.")

    assert kernel.closed == [90]


def test_context_exception(kernel):
    with pytest.raises(ValueError, match="body failure"):
        with reference.open_owned_process_reference(987654):
            raise ValueError("body failure")

    assert kernel.closed == [90]


def test_signal_failure(kernel):
    kernel.signal_error = PermissionError()

    with reference.open_owned_process_reference(987654) as child:
        with pytest.raises(
            reference.OwnedProcessReferenceError,
            match="termination failed",
        ):
            child.terminate()

    assert kernel.closed == [90]


def test_disappearance_confirmed(kernel):
    kernel.signal_error = ProcessLookupError()

    with reference.open_owned_process_reference(987654) as child:
        kernel.observations = [None, exited()]
        assert child.terminate() is False

    assert kernel.closed == [90]


def test_disappearance_unresolved(kernel):
    kernel.signal_error = ProcessLookupError()

    with reference.open_owned_process_reference(987654) as child:
        with pytest.raises(
            reference.OwnedProcessReferenceError,
            match="disappearance unresolved",
        ):
            child.terminate()

    assert kernel.closed == [90]


def test_nondefault_sigchld(kernel, monkeypatch):
    monkeypatch.setattr(
        signal, "getsignal",
        lambda signum: signal.SIG_IGN,
    )

    with pytest.raises(
        reference.OwnedProcessReferenceError,
        match="SIGCHLD",
    ):
        with reference.open_owned_process_reference(987654):
            pytest.fail("Unsafe SIGCHLD accepted.")

    assert kernel.calls == []


def test_pidfd_unavailable(kernel, monkeypatch):
    monkeypatch.setattr(os, "pidfd_open", None)

    with pytest.raises(
        reference.OwnedProcessReferenceError,
        match="unsupported",
    ):
        with reference.open_owned_process_reference(987654):
            pytest.fail("Unsupported kernel accepted.")

    assert kernel.calls == []
