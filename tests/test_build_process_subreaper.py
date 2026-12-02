"""Offline tests for dedicated supervisor subreaper support."""

import ctypes
import errno
import os
from unittest.mock import Mock

import pytest

from app.core import process_subreaper as module


class FakeKernel:
    def __init__(self, state=0):
        self.state = state
        self.calls = []
        self.fail = None
        self.ignore_activation = False

    def __call__(self, operation, argument, *unused):
        self.calls.append(operation)

        if operation == self.fail:
            ctypes.set_errno(errno.EPERM)
            return -1

        if operation == module.PR_GET_CHILD_SUBREAPER:
            ctypes.c_int.from_address(
                argument
            ).value = self.state

        elif operation == module.PR_SET_CHILD_SUBREAPER:
            if not self.ignore_activation:
                self.state = argument

        return 0


@pytest.fixture
def kernel(monkeypatch):
    fake = FakeKernel()

    monkeypatch.setattr(
        module, "_load_prctl", lambda: fake
    )

    return fake


@pytest.mark.parametrize("state", [0, 1])
def test_read_state(kernel, state):
    kernel.state = state

    assert module.read_subreaper_state() is bool(state)

    assert kernel.calls == [
        module.PR_GET_CHILD_SUBREAPER
    ]


def test_activation_verified(kernel):
    assert module.activate_supervisor_subreaper(
        supervisor_pid=os.getpid()
    ) is True

    assert kernel.state == 1
    assert kernel.calls == [37, 36, 37]


def test_existing_activation(kernel):
    kernel.state = 1

    assert module.activate_supervisor_subreaper(
        supervisor_pid=os.getpid()
    ) is True

    assert kernel.calls == [37, 37]


@pytest.mark.parametrize("pid", [
    None, True, 0, -1, "123",
])
def test_invalid_identity(kernel, pid):
    with pytest.raises(module.SubreaperError):
        module.activate_supervisor_subreaper(
            supervisor_pid=pid
        )

    assert kernel.calls == []


def test_foreign_pid_refused(kernel):
    with pytest.raises(module.SubreaperError):
        module.activate_supervisor_subreaper(
            supervisor_pid=os.getpid() + 1
        )

    assert kernel.calls == []


@pytest.mark.parametrize("operation", [36, 37])
def test_kernel_failure(kernel, operation):
    kernel.fail = operation

    with pytest.raises(module.SubreaperError):
        module.activate_supervisor_subreaper(
            supervisor_pid=os.getpid()
        )


def test_unconfirmed_activation(kernel):
    kernel.ignore_activation = True

    with pytest.raises(
        module.SubreaperError,
        match="activation not confirmed",
    ):
        module.activate_supervisor_subreaper(
            supervisor_pid=os.getpid()
        )


@pytest.mark.parametrize("state", [-1, 2])
def test_invalid_kernel_state(kernel, state):
    kernel.state = state

    with pytest.raises(module.SubreaperError):
        module.read_subreaper_state()


def test_non_linux_refused(monkeypatch):
    monkeypatch.setattr(
        module.platform, "system", lambda: "Windows"
    )

    loader = Mock()

    monkeypatch.setattr(
        module.ctypes, "CDLL", loader
    )

    with pytest.raises(module.SubreaperError):
        module.read_subreaper_state()

    loader.assert_not_called()


def test_missing_prctl_refused(monkeypatch):
    monkeypatch.setattr(
        module.platform, "system", lambda: "Linux"
    )

    monkeypatch.setattr(
        module.ctypes, "CDLL", lambda *a, **k: object()
    )

    with pytest.raises(module.SubreaperError):
        module.read_subreaper_state()
