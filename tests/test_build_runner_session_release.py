"""Offline tests for serialized session journal release."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.services.build_engine import runner as module
from app.core.process_session_guard import ProcessSessionError


BUILD_ID = "a" * 32
OTHER_ID = "b" * 32


@pytest.fixture
def environment(tmp_path, monkeypatch):
    runner = module.BuildRunner(
        Mock(), process_root=tmp_path
    )

    entry = SimpleNamespace(
        build_id=BUILD_ID,
        status="child_reaped",
        descendants_verified=False,
    )

    report = SimpleNamespace(
        status="children_reaped",
        entries=(entry,),
        invalid_names=(),
        recovery_allowed=False,
    )

    inspect = Mock(return_value=report)
    release = Mock(return_value="verified-archive")
    check = Mock()

    monkeypatch.setattr(
        module, "inspect_process_recovery", inspect
    )
    monkeypatch.setattr(
        module, "release_completed_process", release
    )
    monkeypatch.setattr(
        module, "require_session_process_clear", check
    )

    return SimpleNamespace(
        runner=runner,
        root=tmp_path,
        entry=entry,
        report=report,
        inspect=inspect,
        release=release,
        check=check,
    )


def test_completed_session_release(environment):
    env = environment

    result = env.runner._release_session_process(BUILD_ID)

    assert result == "verified-archive"
    env.inspect.assert_called_once_with(env.root)
    env.release.assert_called_once_with(env.root, BUILD_ID)
    env.check.assert_called_once_with(env.root)
    assert not env.runner._signal_failures


@pytest.mark.parametrize("attribute,value", [
    ("_shutting_down", True),
    ("_starting", {BUILD_ID}),
    ("_processes", {BUILD_ID: object()}),
    ("_handles", {BUILD_ID: object()}),
    ("_cancelled", {BUILD_ID}),
    ("_signal_failures", {BUILD_ID: "failure"}),
    ("_unresolved_children", {BUILD_ID: object()}),
    ("_termination_deadlines", {BUILD_ID: 1}),
    ("_confirmed_child_exits", {BUILD_ID: object()}),
])
def test_busy_runner_refused(
    environment, attribute, value
):
    env = environment
    setattr(env.runner, attribute, value)

    with pytest.raises(ProcessSessionError):
        env.runner._release_session_process(BUILD_ID)

    env.inspect.assert_not_called()
    env.release.assert_not_called()


@pytest.mark.parametrize("attribute,value", [
    ("status", "unresolved"),
    ("status", "no_evidence"),
    ("invalid_names", ("invalid",)),
    ("recovery_allowed", True),
    ("entries", ()),
])
def test_invalid_report_refused(
    environment, attribute, value
):
    env = environment
    setattr(env.report, attribute, value)

    with pytest.raises(ProcessSessionError):
        env.runner._release_session_process(BUILD_ID)

    env.release.assert_not_called()
    assert BUILD_ID in env.runner._signal_failures


@pytest.mark.parametrize("attribute,value", [
    ("build_id", OTHER_ID),
    ("status", "unresolved"),
    ("descendants_verified", True),
])
def test_invalid_entry_refused(
    environment, attribute, value
):
    env = environment
    setattr(env.entry, attribute, value)

    with pytest.raises(ProcessSessionError):
        env.runner._release_session_process(BUILD_ID)

    env.release.assert_not_called()


def test_multiple_entries_refused(environment):
    env = environment
    env.report.entries = (env.entry, env.entry)

    with pytest.raises(ProcessSessionError):
        env.runner._release_session_process(BUILD_ID)

    env.release.assert_not_called()


def test_release_failure_blocks_future_admission(environment):
    env = environment
    env.release.side_effect = OSError("Archive failure")

    with pytest.raises(OSError):
        env.runner._release_session_process(BUILD_ID)

    assert BUILD_ID in env.runner._signal_failures

    env.runner._starting.add(OTHER_ID)

    with pytest.raises(ProcessSessionError):
        env.runner._reserve_session_process(OTHER_ID)


def test_final_inspection_failure_blocks_admission(environment):
    env = environment
    env.check.side_effect = ProcessSessionError(
        "Remaining process evidence"
    )

    with pytest.raises(ProcessSessionError):
        env.runner._release_session_process(BUILD_ID)

    env.release.assert_called_once()
    assert BUILD_ID in env.runner._signal_failures


def test_release_uses_runner_lock(environment):
    import threading

    env = environment
    calls = []

    def assert_locked(*args):
        result = []

        def probe():
            acquired = env.runner._lock.acquire(
                blocking=False
            )
            result.append(acquired)

            if acquired:
                env.runner._lock.release()

        worker = threading.Thread(target=probe)
        worker.start()
        worker.join(timeout=2)

        assert not worker.is_alive()
        assert result == [False]

    def inspect(root):
        assert_locked()
        calls.append("inspect")
        return env.report

    def release(root, build_id):
        assert_locked()
        calls.append("release")
        return "verified-archive"

    def check(root):
        assert_locked()
        calls.append("verify")

    env.inspect.side_effect = inspect
    env.release.side_effect = release
    env.check.side_effect = check

    env.runner._release_session_process(BUILD_ID)

    assert calls == ["inspect", "release", "verify"]


def test_legacy_runner_refused():
    runner = module.BuildRunner(Mock())

    with pytest.raises(ProcessSessionError):
        runner._release_session_process(BUILD_ID)
