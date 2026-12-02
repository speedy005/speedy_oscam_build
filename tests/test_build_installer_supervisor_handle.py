"""Offline installer supervisor handle regression."""

from dataclasses import replace
from threading import RLock
from types import SimpleNamespace

import pytest

from app.core import process_identity
from app.core.process_identity import ProcessIdentity
from app.core.process_handle import ProcessHandle
from app.core.process_supervisor_start import (
    ProtectedSupervisorStart,
)
from app.core.process_supervisor_registration import (
    RegisteredSupervisor,
)

from installer import process_supervisor_guard as guard


@pytest.fixture
def evidence(monkeypatch):
    identity = ProcessIdentity(
        pid=123456,
        parent_pid=123,
        process_group=123456,
        session_id=123456,
        start_ticks=987654,
        state="S",
        boot_id="12345678-1234-1234-1234-123456789abc",
        pid_namespace="pid:[123456]",
    )

    registration = SimpleNamespace(
        pid=identity.pid,
    )

    supervisor = ProtectedSupervisorStart()
    supervisor._state = "registered"

    supervisor.registered = RegisteredSupervisor(
        registration=registration,
        identity=identity,
    )

    supervisor.process = SimpleNamespace(
        pid=identity.pid,
        returncode=None,
    )

    # No real PIDFD acquisition.
    handle = object.__new__(ProcessHandle)
    handle._lock = RLock()
    handle._descriptor = 42
    handle.identity = identity

    supervisor.handle = handle

    preparation = object()
    capability = object()
    reservation = object()

    args = (
        preparation,
        capability,
        reservation,
        supervisor,
    )

    calls = []
    observations = []

    def verify(*actual):
        assert all(
            a is b
            for a, b in zip(actual, args)
        )
        calls.append(actual)
        return registration

    def observe(pid):
        assert pid == identity.pid
        observations.append(pid)
        return identity

    monkeypatch.setattr(
        guard,
        "verify_installer_supervisor_registration",
        verify,
    )

    monkeypatch.setattr(
        process_identity,
        "read_process_identity",
        observe,
    )

    kernel_calls = []

    def verify_kernel(descriptor, pid):
        assert descriptor == 42
        assert pid == identity.pid

        kernel_calls.append((descriptor, pid))

        return pid, (pid,)

    monkeypatch.setattr(
        guard,
        "verify_installer_pidfd_identity",
        verify_kernel,
    )

    yield SimpleNamespace(
        identity=identity,
        registration=registration,
        supervisor=supervisor,
        handle=handle,
        args=args,
        calls=calls,
        observations=observations,
        verify=verify,
        observe=observe,
    )

    # Synthetic descriptor must never be closed.
    handle._descriptor = None


def test_handle_success(evidence):
    result = guard.verify_installer_supervisor_handle(
        *evidence.args
    )

    assert result is evidence.registration
    assert len(evidence.calls) == 2
    assert len(evidence.observations) == 2
    assert evidence.handle._descriptor == 42
    assert evidence.supervisor.state == "registered"


@pytest.mark.parametrize(
    "kind",
    [
        "foreign_supervisor",
        "foreign_handle",
        "foreign_identity",
        "different_identity_object",
        "wrong_pid",
        "boolean_pid",
        "terminated",
        "nonleader",
        "closed_handle",
        "exited_process",
        "negative_descriptor",
        "standard_descriptor",
        "boolean_descriptor",
        "string_descriptor",
    ],
)
def test_handle_rejected(evidence, kind):
    e = evidence
    args = list(e.args)

    def set_identity(identity):
        e.supervisor.registered = RegisteredSupervisor(
            registration=e.registration,
            identity=identity,
        )
        e.handle.identity = identity

    if kind == "foreign_supervisor":
        args[-1] = SimpleNamespace()

    elif kind == "foreign_handle":
        e.supervisor.handle = SimpleNamespace()

    elif kind == "foreign_identity":
        set_identity(object())

    elif kind == "different_identity_object":
        e.handle.identity = replace(e.identity)

    elif kind == "wrong_pid":
        set_identity(replace(e.identity, pid=123457))

    elif kind == "boolean_pid":
        set_identity(replace(e.identity, pid=True))

    elif kind == "terminated":
        set_identity(replace(e.identity, state="Z"))

    elif kind == "nonleader":
        set_identity(
            replace(e.identity, session_id=123457)
        )

    elif kind == "closed_handle":
        e.handle._descriptor = None

    elif kind == "exited_process":
        e.supervisor.process.returncode = 0

    elif kind == "negative_descriptor":
        e.handle._descriptor = -1

    elif kind == "standard_descriptor":
        e.handle._descriptor = 2

    elif kind == "boolean_descriptor":
        e.handle._descriptor = True

    elif kind == "string_descriptor":
        e.handle._descriptor = "42"

    with pytest.raises(
        guard.InstallerSupervisorGuardError
    ):
        guard.verify_installer_supervisor_handle(*args)

    assert not e.observations


@pytest.mark.parametrize("call_number", [1, 2])
@pytest.mark.parametrize(
    "kind",
    [
        "pid",
        "start_ticks",
        "boot_id",
        "namespace",
        "terminated",
        "invalid_type",
        "read_error",
    ],
)
def test_live_identity_rejected(
    evidence, monkeypatch, call_number, kind
):
    e = evidence

    def observe(pid):
        identity = e.observe(pid)

        if len(e.observations) != call_number:
            return identity

        if kind == "pid":
            return replace(identity, pid=123457)

        if kind == "start_ticks":
            return replace(
                identity,
                start_ticks=identity.start_ticks + 1,
            )

        if kind == "boot_id":
            return replace(
                identity,
                boot_id="87654321-1234-1234-1234-123456789abc",
            )

        if kind == "namespace":
            return replace(
                identity, pid_namespace="pid:[123457]"
            )

        if kind == "terminated":
            return replace(identity, state="Z")

        if kind == "invalid_type":
            return object()

        raise OSError("Simulated identity read failure")

    monkeypatch.setattr(
        process_identity,
        "read_process_identity",
        observe,
    )

    with pytest.raises(
        guard.InstallerSupervisorGuardError
    ):
        guard.verify_installer_supervisor_handle(
            *e.args
        )

    assert len(e.observations) == call_number


@pytest.mark.parametrize(
    "kind",
    [
        "registration",
        "registered",
        "registered_identity",
        "process",
        "handle",
        "handle_identity",
        "descriptor",
        "closed",
        "returncode",
    ],
)
def test_handle_evidence_changed(
    evidence, monkeypatch, kind
):
    e = evidence

    def verify(*args):
        result = e.verify(*args)

        if len(e.calls) != 2:
            return result

        if kind == "registration":
            return SimpleNamespace(pid=e.identity.pid)

        if kind == "registered":
            e.supervisor.registered = replace(
                e.supervisor.registered
            )

        elif kind == "registered_identity":
            e.supervisor.registered = replace(
                e.supervisor.registered,
                identity=replace(e.identity),
            )

        elif kind == "process":
            e.supervisor.process = SimpleNamespace(
                pid=e.identity.pid,
                returncode=None,
            )

        elif kind == "handle":
            e.supervisor.handle = object()

        elif kind == "handle_identity":
            e.handle.identity = replace(e.identity)

        elif kind == "descriptor":
            e.handle._descriptor = 43

        elif kind == "closed":
            e.handle._descriptor = None

        elif kind == "returncode":
            e.supervisor.process.returncode = 0

        return result

    monkeypatch.setattr(
        guard,
        "verify_installer_supervisor_registration",
        verify,
    )

    with pytest.raises(
        guard.InstallerSupervisorGuardError,
        match="Supervisor handle evidence changed",
    ):
        guard.verify_installer_supervisor_handle(
            *e.args
        )

    assert len(e.calls) == 2
    assert len(e.observations) == 1


@pytest.mark.parametrize("call_number", [1, 2])
def test_registration_failure(
    evidence, monkeypatch, call_number
):
    e = evidence

    def verify(*args):
        result = e.verify(*args)

        if len(e.calls) == call_number:
            raise guard.InstallerSupervisorGuardError(
                "Simulated registration failure"
            )

        return result

    monkeypatch.setattr(
        guard,
        "verify_installer_supervisor_registration",
        verify,
    )

    with pytest.raises(
        guard.InstallerSupervisorGuardError,
        match="Simulated registration failure",
    ):
        guard.verify_installer_supervisor_handle(
            *e.args
        )

    assert len(e.calls) == call_number


def test_transient_process_state_allowed(
    evidence, monkeypatch
):
    e = evidence

    def observe(pid):
        identity = e.observe(pid)
        return replace(identity, state="R")

    monkeypatch.setattr(
        process_identity,
        "read_process_identity",
        observe,
    )

    assert (
        guard.verify_installer_supervisor_handle(
            *e.args
        )
        is e.registration
    )


def test_handle_requires_kernel_identity(evidence):
    e = evidence
    calls = []

    original = guard.verify_installer_pidfd_identity

    def verify(descriptor, pid):
        calls.append((descriptor, pid))
        return original(descriptor, pid)

    from unittest.mock import patch

    with patch.object(
        guard,
        "verify_installer_pidfd_identity",
        verify,
    ):
        assert (
            guard.verify_installer_supervisor_handle(
                *e.args
            )
            is e.registration
        )

    assert calls == [
        (42, e.identity.pid),
        (42, e.identity.pid),
    ]


@pytest.mark.parametrize("call_number", [1, 2])
def test_handle_kernel_failure(
    evidence, monkeypatch, call_number
):
    e = evidence
    calls = []

    def verify(descriptor, pid):
        calls.append((descriptor, pid))

        if len(calls) == call_number:
            raise guard.InstallerSupervisorGuardError(
                "Simulated kernel identity failure"
            )

        return pid, (pid,)

    monkeypatch.setattr(
        guard,
        "verify_installer_pidfd_identity",
        verify,
    )

    with pytest.raises(
        guard.InstallerSupervisorGuardError,
        match="Simulated kernel identity failure",
    ):
        guard.verify_installer_supervisor_handle(
            *e.args
        )

    assert len(calls) == call_number
    assert e.supervisor.state == "registered"
    assert e.handle._descriptor == 42


def test_handle_kernel_identity_changed(
    evidence, monkeypatch
):
    e = evidence
    calls = []

    def verify(descriptor, pid):
        calls.append((descriptor, pid))

        if len(calls) == 1:
            return pid, (pid,)

        return pid, (pid, 2)

    monkeypatch.setattr(
        guard,
        "verify_installer_pidfd_identity",
        verify,
    )

    with pytest.raises(
        guard.InstallerSupervisorGuardError,
        match="Supervisor PIDFD evidence changed",
    ):
        guard.verify_installer_supervisor_handle(
            *e.args
        )

    assert len(calls) == 2


@pytest.mark.parametrize(
    "kind",
    [
        "handle",
        "identity",
        "descriptor",
        "closed",
        "returncode",
    ],
)
def test_handle_changes_during_kernel_check(
    evidence, monkeypatch, kind
):
    e = evidence
    calls = []

    def verify(descriptor, pid):
        calls.append((descriptor, pid))

        if len(calls) == 2:

            if kind == "handle":
                e.supervisor.handle = object()

            elif kind == "identity":
                e.handle.identity = replace(
                    e.identity
                )

            elif kind == "descriptor":
                e.handle._descriptor = 43

            elif kind == "closed":
                e.handle._descriptor = None

            elif kind == "returncode":
                e.supervisor.process.returncode = 0

        return pid, (pid,)

    monkeypatch.setattr(
        guard,
        "verify_installer_pidfd_identity",
        verify,
    )

    with pytest.raises(
        guard.InstallerSupervisorGuardError,
        match="Supervisor PIDFD evidence changed",
    ):
        guard.verify_installer_supervisor_handle(
            *e.args
        )

    assert len(calls) == 2
