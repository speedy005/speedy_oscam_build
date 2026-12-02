"""Emergency supervisor collection security tests."""

import os
from threading import RLock
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.core import process_supervisor_emergency as module


PID = 12345


@pytest.fixture
def environment(monkeypatch):
    process = SimpleNamespace(
        pid=PID,
        returncode=None,
        stdout=Mock(),
        poll=Mock(),
        wait=Mock(),
        communicate=Mock(),
        kill=Mock(),
        terminate=Mock(),
    )

    owner = SimpleNamespace(
        _lock=RLock(),
        process=process,
        close=Mock(),
    )

    observed = SimpleNamespace(si_pid=PID)
    evidence = SimpleNamespace(pid=PID)
    reaped = SimpleNamespace(returncode=0)
    confirmed = SimpleNamespace(
        pid=PID,
        returncode=0,
    )

    waitid = Mock(return_value=observed)
    observe = Mock(return_value=evidence)
    reap = Mock(return_value=reaped)
    confirm = Mock(return_value=confirmed)

    monkeypatch.setattr(module.os, "waitid", waitid)
    monkeypatch.setattr(
        module, "observe_child_exit", observe
    )
    monkeypatch.setattr(
        module, "reap_observed_child", reap
    )
    monkeypatch.setattr(
        module, "confirm_reaped_child", confirm
    )

    return SimpleNamespace(
        owner=owner,
        process=process,
        waitid=waitid,
        observe=observe,
        reap=reap,
        confirm=confirm,
        confirmed=confirmed,
        reaped=reaped,
    )


def collect(env, **kwargs):
    return module.collect_emergency_supervisor(
        env.owner, **kwargs
    )


def test_confirmed_emergency_collection(environment):
    result = collect(environment)

    assert result is environment.confirmed
    assert environment.process.returncode == 0

    environment.owner.close.assert_called_once()
    environment.process.stdout.close.assert_called_once()

    environment.waitid.assert_called_once_with(
        os.P_PID,
        PID,
        os.WEXITED | os.WNOHANG | os.WNOWAIT,
    )

    environment.observe.assert_called_once_with(PID)
    environment.reap.assert_called_once()
    environment.confirm.assert_called_once()


@pytest.mark.parametrize("code", [
    0, 1, 7, 125, 255, -9, -15,
])
def test_exit_codes_preserved(environment, code):
    environment.reaped.returncode = code
    environment.confirmed.returncode = code

    result = collect(environment)

    assert result.returncode == code
    assert environment.process.returncode == code


def test_no_legacy_process_operations(environment):
    collect(environment)

    for operation in (
        environment.process.poll,
        environment.process.wait,
        environment.process.communicate,
        environment.process.kill,
        environment.process.terminate,
    ):
        operation.assert_not_called()


def test_missing_process(environment):
    environment.owner.process = None

    assert collect(environment) is None

    environment.waitid.assert_not_called()


@pytest.mark.parametrize("pid", [
    None, True, 0, -1, "12345",
])
def test_invalid_pid(environment, pid):
    environment.process.pid = pid

    with pytest.raises(module.SupervisorEmergencyError):
        collect(environment)

    environment.waitid.assert_not_called()


def test_current_process_refused(environment):
    environment.process.pid = os.getpid()

    with pytest.raises(module.SupervisorEmergencyError):
        collect(environment)


@pytest.mark.parametrize("code", [0, 1, -9])
def test_already_reaped(environment, code):
    environment.process.returncode = code

    with pytest.raises(module.SupervisorEmergencyError):
        collect(environment)

    environment.waitid.assert_not_called()


@pytest.mark.parametrize("value", [
    None, True, 0, -1,
    float("inf"), float("nan"), "5",
])
@pytest.mark.parametrize("argument", [
    "timeout_seconds", "poll_seconds",
])
def test_invalid_intervals(environment, argument, value):
    with pytest.raises(ValueError):
        collect(environment, **{argument: value})

    environment.waitid.assert_not_called()


def test_wrong_wait_identity(environment):
    environment.waitid.return_value.si_pid += 1

    with pytest.raises(module.SupervisorEmergencyError):
        collect(environment)

    environment.reap.assert_not_called()


def test_wrong_exit_evidence(environment):
    environment.observe.return_value.pid += 1

    with pytest.raises(module.SupervisorEmergencyError):
        collect(environment)

    environment.reap.assert_not_called()


def test_external_reaping_failure(environment):
    environment.waitid.side_effect = ChildProcessError()

    with pytest.raises(ChildProcessError):
        collect(environment)

    environment.reap.assert_not_called()


def test_bounded_emergency_timeout(environment):
    environment.waitid.return_value = None

    now = [0.0]

    def clock():
        return now[0]

    def sleep(seconds):
        now[0] += seconds

    with pytest.raises(
        module.SupervisorEmergencyError,
        match="deadline",
    ):
        collect(
            environment,
            timeout_seconds=1.0,
            poll_seconds=0.25,
            clock=clock,
            sleep=sleep,
        )

    assert now[0] == 1.0
    assert environment.waitid.call_count == 4

    environment.reap.assert_not_called()


def test_resource_close_precedes_wait(environment):
    events = []

    environment.owner.close.side_effect = (
        lambda: events.append("close")
    )

    environment.process.stdout.close.side_effect = (
        lambda: events.append("stdout")
    )

    observed = environment.waitid.return_value

    def waitid(*args):
        events.append("observe")
        return observed

    environment.waitid.side_effect = waitid

    collect(environment)

    assert events == [
        "close",
        "stdout",
        "observe",
    ]


def test_close_failure_blocks_collection(environment):
    environment.owner.close.side_effect = OSError(
        "Resource cleanup failed"
    )

    with pytest.raises(OSError):
        collect(environment)

    environment.waitid.assert_not_called()


def test_missing_stdout_supported(environment):
    environment.process.stdout = None

    assert collect(environment) is environment.confirmed


def test_reaping_failure_preserved(environment):
    error = RuntimeError("Reaping failed")
    environment.reap.side_effect = error

    with pytest.raises(RuntimeError) as captured:
        collect(environment)

    assert captured.value is error
    assert environment.process.returncode is None

    environment.confirm.assert_not_called()
