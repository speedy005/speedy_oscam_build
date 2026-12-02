"""Persistent supervisor completion security tests."""

from threading import RLock
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.core import process_supervisor_persistence as module
from app.core.process_supervisor_finalization import (
    FinalizedSupervisor,
)
from app.core.process_supervisor_report_v2 import (
    ControlledSupervisorReport,
)


BUILD_ID = "a" * 32
TOKEN = "b" * 64
PID = 12345


@pytest.fixture
def environment(tmp_path, monkeypatch):
    reservation = SimpleNamespace(
        build_id=BUILD_ID,
        token=TOKEN,
    )

    registration = SimpleNamespace(
        build_id=BUILD_ID,
        token=TOKEN,
        pid=PID,
    )

    owner = SimpleNamespace(
        _lock=RLock(),
        _state="released",
        registered=SimpleNamespace(
            registration=registration
        ),
        process=SimpleNamespace(
            pid=PID,
            returncode=None,
        ),
    )

    class Owner:
        @property
        def state(self):
            return self._state

    actual_owner = Owner()
    actual_owner.__dict__.update(owner.__dict__)

    confirmed = SimpleNamespace(
        pid=PID,
        returncode=0,
    )

    report = ControlledSupervisorReport(
        supervisor_pid=PID,
        returncode=0,
        reaped_children=(),
        no_children_remaining=True,
        stop_reason=None,
    )

    finalized = FinalizedSupervisor(
        confirmed_exit=confirmed,
        report=report,
    )

    completion = SimpleNamespace(
        build_id=BUILD_ID,
        token=TOKEN,
        pid=PID,
        status="child_reaped",
        returncode=0,
        descendants_verified=False,
    )

    env = SimpleNamespace(
        root=tmp_path,
        reservation=reservation,
        registration=registration,
        owner=actual_owner,
        confirmed=confirmed,
        finalized=finalized,
        completion=completion,
    )

    def finalize(owner):
        owner._state = "completed"
        owner.process.returncode = 0
        return env.finalized

    env.finalize = Mock(side_effect=finalize)
    env.persist = Mock(return_value=completion)
    env.load = Mock(return_value=completion)

    monkeypatch.setattr(
        module, "finalize_supervisor", env.finalize
    )

    monkeypatch.setattr(
        module, "persist_completion", env.persist
    )

    monkeypatch.setattr(
        module, "load_completion", env.load
    )

    return env


def execute(env):
    return module.finalize_and_persist_supervisor(
        env.root,
        env.reservation,
        env.owner,
    )


def replace_report(env, **changes):
    from dataclasses import replace

    env.finalized = replace(
        env.finalized,
        report=replace(
            env.finalized.report,
            **changes,
        ),
    )


def test_successful_persistence(environment):
    result = execute(environment)

    assert result.publication_allowed
    assert result.completion is environment.completion
    assert environment.owner.state == "completed"

    environment.persist.assert_called_once_with(
        environment.root,
        environment.reservation,
        environment.registration,
        status="child_reaped",
        returncode=0,
    )

    environment.load.assert_called_once_with(
        environment.root, BUILD_ID
    )


@pytest.mark.parametrize("code", [
    1, 7, 125, 255, -9, -15,
])
def test_failed_build_not_publishable(environment, code):
    replace_report(environment, returncode=code)

    result = execute(environment)

    assert not result.publication_allowed

    # The journal records the supervisor, not the build.
    assert result.completion.returncode == 0
    assert result.finalized.report.returncode == code


@pytest.mark.parametrize("reason", [
    "cancelled", "shutdown", "timeout", "parent_lost",
])
def test_stopped_build_not_publishable(
    environment, reason
):
    replace_report(environment, stop_reason=reason)

    assert not execute(environment).publication_allowed


def test_adopted_children_block_publication(environment):
    replace_report(
        environment,
        reaped_children=((23456, -9),),
    )

    assert not execute(environment).publication_allowed


@pytest.mark.parametrize("state", [
    "new", "registered", "aborted",
    "completed", "failed", "closed",
])
def test_invalid_owner_state(environment, state):
    environment.owner._state = state

    with pytest.raises(module.SupervisorPersistenceError):
        execute(environment)

    environment.finalize.assert_not_called()
    environment.persist.assert_not_called()


def test_missing_registration(environment):
    environment.owner.registered = None

    with pytest.raises(module.SupervisorPersistenceError):
        execute(environment)

    environment.finalize.assert_not_called()


@pytest.mark.parametrize("attribute", [
    "build_id", "token",
])
def test_reservation_mismatch(environment, attribute):
    setattr(
        environment.registration,
        attribute,
        "wrong",
    )

    with pytest.raises(module.SupervisorPersistenceError):
        execute(environment)

    environment.finalize.assert_not_called()
    environment.persist.assert_not_called()


def test_finalization_failure_preserved(environment):
    error = RuntimeError("Finalization failed")

    environment.finalize.side_effect = error

    with pytest.raises(RuntimeError) as captured:
        execute(environment)

    assert captured.value is error
    assert environment.owner.state == "failed"

    environment.persist.assert_not_called()


def test_persistence_failure_preserved(environment):
    error = OSError("Journal write failed")

    environment.persist.side_effect = error

    with pytest.raises(OSError) as captured:
        execute(environment)

    assert captured.value is error
    assert environment.owner.state == "failed"

    environment.load.assert_not_called()


def test_verification_failure_preserved(environment):
    error = OSError("Journal read failed")

    environment.load.side_effect = error

    with pytest.raises(OSError) as captured:
        execute(environment)

    assert captured.value is error
    assert environment.owner.state == "failed"


def test_missing_persistent_record(environment):
    environment.load.return_value = None

    with pytest.raises(module.SupervisorPersistenceError):
        execute(environment)

    assert environment.owner.state == "failed"


@pytest.mark.parametrize("attribute,value", [
    ("build_id", "wrong"),
    ("token", "wrong"),
    ("pid", PID + 1),
    ("status", "unresolved"),
    ("returncode", 7),
    ("descendants_verified", True),
])
def test_invalid_persistent_record(
    environment, attribute, value
):
    setattr(
        environment.completion,
        attribute,
        value,
    )

    with pytest.raises(module.SupervisorPersistenceError):
        execute(environment)

    assert environment.owner.state == "failed"


def test_confirmed_pid_mismatch(environment):
    environment.confirmed.pid += 1

    with pytest.raises(module.SupervisorPersistenceError):
        execute(environment)

    environment.persist.assert_not_called()


def test_confirmed_exit_failure(environment):
    environment.confirmed.returncode = -9

    with pytest.raises(module.SupervisorPersistenceError):
        execute(environment)

    environment.persist.assert_not_called()


def test_report_pid_mismatch(environment):
    replace_report(
        environment,
        supervisor_pid=PID + 1,
    )

    with pytest.raises(module.SupervisorPersistenceError):
        execute(environment)

    environment.persist.assert_not_called()


def test_unconfirmed_descendants(environment):
    replace_report(
        environment,
        no_children_remaining=False,
    )

    with pytest.raises(module.SupervisorPersistenceError):
        execute(environment)

    environment.persist.assert_not_called()


def test_duplicate_completion_refused(environment):
    execute(environment)

    with pytest.raises(module.SupervisorPersistenceError):
        execute(environment)

    environment.finalize.assert_called_once()
    environment.persist.assert_called_once()


def test_persistence_order(environment):
    calls = []

    finalize = environment.finalize.side_effect

    def ordered_finalize(owner):
        calls.append("finalize")
        return finalize(owner)

    def ordered_persist(*args, **kwargs):
        calls.append("persist")
        return environment.completion

    def ordered_load(*args):
        calls.append("verify")
        return environment.completion

    environment.finalize.side_effect = ordered_finalize
    environment.persist.side_effect = ordered_persist
    environment.load.side_effect = ordered_load

    result = execute(environment)

    assert result.publication_allowed
    assert calls == [
        "finalize",
        "persist",
        "verify",
    ]
