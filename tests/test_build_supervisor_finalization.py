"""Exclusive supervisor finalization tests."""

from threading import RLock
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.core import process_supervisor_finalization as module
from app.core.process_supervisor_report_v2 import (
    ControlledSupervisorReport,
)


PID = 12345


@pytest.fixture
def environment(monkeypatch):
    process = SimpleNamespace(
        pid=PID,
        returncode=None,
    )

    report = ControlledSupervisorReport(
        supervisor_pid=PID,
        returncode=0,
        reaped_children=(),
        no_children_remaining=True,
        stop_reason=None,
    )

    owner = SimpleNamespace(
        _lock=RLock(),
        state="released",
        _state="released",
        process=process,
        registered=SimpleNamespace(
            registration=SimpleNamespace(pid=PID),
            identity=SimpleNamespace(pid=PID),
        ),
        handle=SimpleNamespace(closed=False),
        receive_report=Mock(return_value=report),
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

    monkeypatch.setattr(
        module.os, "waitid", waitid
    )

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
        report=report,
        observed=observed,
        evidence=evidence,
        reaped=reaped,
        confirmed=confirmed,
        waitid=waitid,
        observe=observe,
        reap=reap,
        confirm=confirm,
    )


def finalize(environment):
    return module.finalize_supervisor(
        environment.owner
    )


def test_confirmed_finalization(environment):
    result = finalize(environment)

    assert result.confirmed_exit is environment.confirmed
    assert result.report is environment.report
    assert result.publication_allowed
    assert environment.process.returncode == 0

    environment.observe.assert_called_once_with(PID)
    environment.reap.assert_called_once_with(
        environment.evidence
    )

    environment.confirm.assert_called_once_with(
        environment.evidence,
        pid=PID,
        wait_returncode=0,
        process_returncode=0,
    )


@pytest.mark.parametrize("state", [
    "new",
    "preparing",
    "registered",
    "aborted",
    "failed",
    "completed",
    "closed",
])
def test_invalid_state(environment, state):
    environment.owner.state = state

    with pytest.raises(module.SupervisorFinalizationError):
        finalize(environment)

    environment.waitid.assert_not_called()


@pytest.mark.parametrize("attribute", [
    "process",
    "registered",
    "handle",
])
def test_missing_resources(environment, attribute):
    setattr(environment.owner, attribute, None)

    with pytest.raises(module.SupervisorFinalizationError):
        finalize(environment)

    environment.waitid.assert_not_called()


def test_closed_handle(environment):
    environment.owner.handle.closed = True

    with pytest.raises(module.SupervisorFinalizationError):
        finalize(environment)

    environment.waitid.assert_not_called()


@pytest.mark.parametrize("pid", [
    0, -1, True, None, "12345", PID + 1,
])
def test_invalid_process_identity(environment, pid):
    environment.process.pid = pid

    with pytest.raises(module.SupervisorFinalizationError):
        finalize(environment)

    environment.waitid.assert_not_called()


def test_registration_identity_mismatch(environment):
    environment.owner.registered.registration.pid += 1

    with pytest.raises(module.SupervisorFinalizationError):
        finalize(environment)

    environment.waitid.assert_not_called()


def test_handle_identity_mismatch(environment):
    environment.owner.registered.identity.pid += 1

    with pytest.raises(module.SupervisorFinalizationError):
        finalize(environment)

    environment.waitid.assert_not_called()


@pytest.mark.parametrize("code", [
    0, 1, -9, -15,
])
def test_already_reaped_refused(environment, code):
    environment.process.returncode = code

    with pytest.raises(module.SupervisorFinalizationError):
        finalize(environment)

    environment.waitid.assert_not_called()


def test_running_supervisor_refused(environment):
    environment.waitid.return_value = None

    with pytest.raises(module.SupervisorFinalizationError):
        finalize(environment)

    environment.reap.assert_not_called()
    environment.owner.receive_report.assert_not_called()

    assert environment.owner._state == "failed"


def test_unexpected_wait_identity(environment):
    environment.observed.si_pid += 1

    with pytest.raises(module.SupervisorFinalizationError):
        finalize(environment)

    environment.reap.assert_not_called()


def test_unexpected_exit_evidence(environment):
    environment.evidence.pid += 1

    with pytest.raises(module.SupervisorFinalizationError):
        finalize(environment)

    environment.reap.assert_not_called()


@pytest.mark.parametrize("stage", [
    "waitid", "observe", "reap", "confirm",
])
def test_kernel_failure_blocks_report(environment, stage):
    error = OSError("Simulated kernel failure")

    getattr(environment, stage).side_effect = error

    with pytest.raises(OSError) as result:
        finalize(environment)

    assert result.value is error
    assert environment.owner._state == "failed"

    environment.owner.receive_report.assert_not_called()


@pytest.mark.parametrize("code", [
    1, 7, 125, -9, -15,
])
def test_supervisor_failure_blocks_report(environment, code):
    environment.reaped.returncode = code
    environment.confirmed.returncode = code

    with pytest.raises(module.SupervisorFinalizationError):
        finalize(environment)

    assert environment.process.returncode == code
    assert environment.owner._state == "failed"

    environment.owner.receive_report.assert_not_called()


def test_confirmed_pid_mismatch(environment):
    environment.confirmed.pid += 1

    with pytest.raises(module.SupervisorFinalizationError):
        finalize(environment)

    environment.owner.receive_report.assert_not_called()


def test_invalid_report(environment):
    environment.owner.receive_report.return_value = object()

    with pytest.raises(module.SupervisorFinalizationError):
        finalize(environment)

    assert environment.owner._state == "failed"


def test_report_pid_mismatch(environment):
    from dataclasses import replace

    environment.owner.receive_report.return_value = replace(
        environment.report,
        supervisor_pid=PID + 1,
    )

    with pytest.raises(module.SupervisorFinalizationError):
        finalize(environment)


def test_unresolved_children_refused(environment):
    from dataclasses import replace

    environment.owner.receive_report.return_value = replace(
        environment.report,
        no_children_remaining=False,
    )

    with pytest.raises(module.SupervisorFinalizationError):
        finalize(environment)


def test_report_failure_preserved(environment):
    error = RuntimeError("Simulated report failure")

    environment.owner.receive_report.side_effect = error

    with pytest.raises(RuntimeError) as result:
        finalize(environment)

    assert result.value is error
    assert environment.owner._state == "failed"


@pytest.mark.parametrize("reason", [
    "cancelled",
    "shutdown",
    "parent_lost",
    "timeout",
])
def test_stopped_build_blocks_publication(environment, reason):
    from dataclasses import replace

    environment.owner.receive_report.return_value = replace(
        environment.report,
        stop_reason=reason,
    )

    assert not finalize(environment).publication_allowed


def test_failed_build_blocks_publication(environment):
    from dataclasses import replace

    environment.owner.receive_report.return_value = replace(
        environment.report,
        returncode=7,
    )

    assert not finalize(environment).publication_allowed


def test_adopted_children_block_publication(environment):
    from dataclasses import replace

    environment.owner.receive_report.return_value = replace(
        environment.report,
        reaped_children=((PID + 1, 0),),
    )

    assert not finalize(environment).publication_allowed


def test_finalization_order(environment):
    calls = []

    def stage(name, result):
        def execute(*args, **kwargs):
            calls.append(name)
            return result
        return execute

    environment.waitid.side_effect = stage(
        "waitid", environment.observed
    )

    environment.observe.side_effect = stage(
        "observe", environment.evidence
    )

    environment.reap.side_effect = stage(
        "reap", environment.reaped
    )

    environment.confirm.side_effect = stage(
        "confirm", environment.confirmed
    )

    environment.owner.receive_report.side_effect = stage(
        "report", environment.report
    )

    finalize(environment)

    assert calls == [
        "waitid",
        "observe",
        "reap",
        "confirm",
        "report",
    ]


def test_finalized_result_immutable(environment):
    result = finalize(environment)

    with pytest.raises(AttributeError):
        result.report = None
