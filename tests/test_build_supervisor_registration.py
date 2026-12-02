"""Protected supervisor registration tests."""

import os
from types import SimpleNamespace
from unittest.mock import Mock, MagicMock

import pytest

from app.core import process_supervisor_registration as module


PID = 12345
BUILD_ID = "a" * 32


@pytest.fixture
def environment(tmp_path, monkeypatch):
    reservation = SimpleNamespace(
        build_id=BUILD_ID,
        owner_pid=os.getpid(),
    )

    registration = SimpleNamespace(
        pid=PID,
        process_group=PID,
        session_id=PID,
        start_ticks=123456,
        boot_id="test-boot",
        pid_namespace="test-namespace",
    )

    process = SimpleNamespace(
        pid=PID,
        returncode=None,
    )

    load = Mock(return_value=reservation)
    register = Mock(return_value=registration)

    handle_factory = MagicMock()
    handle = handle_factory.return_value.__enter__.return_value
    handle.probe_group.return_value = True

    monkeypatch.setattr(
        module, "load_reservation", load
    )

    monkeypatch.setattr(
        module, "register_started_process", register
    )

    monkeypatch.setattr(
        module, "ProcessHandle", handle_factory
    )

    return SimpleNamespace(
        root=tmp_path,
        reservation=reservation,
        registration=registration,
        process=process,
        load=load,
        register=register,
        handle_factory=handle_factory,
        handle=handle,
    )


def register(environment):
    return module.register_supervisor(
        environment.root,
        environment.reservation,
        environment.process,
    )


def test_successful_registration(environment):
    result = register(environment)

    assert result.registration is environment.registration
    assert result.identity.pid == PID
    assert result.identity.parent_pid == os.getpid()
    assert result.identity.process_group == PID
    assert result.identity.session_id == PID

    environment.load.assert_called_once_with(
        environment.root, BUILD_ID
    )

    environment.register.assert_called_once_with(
        environment.root,
        environment.reservation,
        PID,
    )

    environment.handle_factory.assert_called_once_with(
        result.identity
    )

    environment.handle.probe_group.assert_called_once()


@pytest.mark.parametrize("pid", [
    0, -1, True, None, "12345", 1.5,
])
def test_invalid_process_pid(environment, pid):
    environment.process.pid = pid

    with pytest.raises(module.SupervisorRegistrationError):
        register(environment)

    environment.register.assert_not_called()


def test_self_registration_refused(environment):
    environment.process.pid = os.getpid()

    with pytest.raises(module.SupervisorRegistrationError):
        register(environment)

    environment.register.assert_not_called()


def test_wrong_reservation_owner(environment):
    environment.reservation.owner_pid = os.getpid() + 1

    with pytest.raises(module.SupervisorRegistrationError):
        register(environment)

    environment.register.assert_not_called()


def test_missing_reservation(environment):
    environment.load.return_value = None

    with pytest.raises(module.SupervisorRegistrationError):
        register(environment)

    environment.register.assert_not_called()


def test_changed_reservation(environment):
    environment.load.return_value = object()

    with pytest.raises(module.SupervisorRegistrationError):
        register(environment)

    environment.register.assert_not_called()


@pytest.mark.parametrize("code", [
    0, 1, -9, -15,
])
def test_terminated_supervisor_refused(environment, code):
    environment.process.returncode = code

    with pytest.raises(module.SupervisorRegistrationError):
        register(environment)

    environment.register.assert_not_called()


@pytest.mark.parametrize("attribute", [
    "pid",
    "process_group",
    "session_id",
])
def test_registration_identity_mismatch(
    environment, attribute
):
    setattr(
        environment.registration,
        attribute,
        PID + 1,
    )

    with pytest.raises(module.SupervisorRegistrationError):
        register(environment)

    environment.handle_factory.assert_not_called()


@pytest.mark.parametrize("result", [
    False, None, 0, 1,
])
def test_unconfirmed_group_refused(environment, result):
    environment.handle.probe_group.return_value = result

    with pytest.raises(module.SupervisorRegistrationError):
        register(environment)


def test_registration_failure_preserved(environment):
    error = OSError("Simulated registration failure")

    environment.register.side_effect = error

    with pytest.raises(OSError) as result:
        register(environment)

    assert result.value is error

    environment.handle_factory.assert_not_called()


def test_handle_failure_preserved(environment):
    error = RuntimeError("Simulated PIDFD failure")

    environment.handle_factory.side_effect = error

    with pytest.raises(RuntimeError) as result:
        register(environment)

    assert result.value is error


def test_probe_failure_preserved(environment):
    error = OSError("Simulated group probe failure")

    environment.handle.probe_group.side_effect = error

    with pytest.raises(OSError) as result:
        register(environment)

    assert result.value is error

    environment.handle_factory.return_value.__exit__.assert_called_once()


def test_registration_order(environment):
    calls = []

    def load(*args):
        calls.append("reservation")
        return environment.reservation

    def persist(*args):
        calls.append("registration")
        return environment.registration

    def probe():
        calls.append("probe")
        return True

    environment.load.side_effect = load
    environment.register.side_effect = persist
    environment.handle.probe_group.side_effect = probe

    register(environment)

    assert calls == [
        "reservation",
        "registration",
        "probe",
    ]


def test_registration_does_not_release_gate(environment):
    gate = Mock()

    register(environment)

    gate.release.assert_not_called()


def test_registered_identity_is_immutable(environment):
    result = register(environment)

    with pytest.raises(AttributeError):
        result.identity = None
